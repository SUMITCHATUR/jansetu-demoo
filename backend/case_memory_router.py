from pathlib import Path
import sys
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

import models
from auth import AuthenticatedPrincipal, require_admin
from database import get_db

_AI_AGENTS_DIR = Path(__file__).resolve().parent.parent / "ai-agents"
if str(_AI_AGENTS_DIR) not in sys.path:
    sys.path.insert(0, str(_AI_AGENTS_DIR))

from case_memory_agent.config import get_case_memory_config  # noqa: E402
from case_memory_agent.importer import HistoricalDatasetImportError  # noqa: E402
from case_memory_agent.rag import (  # noqa: E402
    CaseMemoryDisabledInJudgingMode,
    ensure_generic_case_memory_enabled,
    get_case_memory_index_status,
    import_historical_dataset,
    persist_case_memory_retrieval,
    reindex_historical_records,
    retrieve_historical_cases,
    validate_historical_dataset,
)
from case_memory_agent.schemas import (  # noqa: E402
    CaseMemoryIndexStatusResponse,
    CaseMemoryMatch,
    CaseMemoryResult,
    HistoricalDatasetImportRequest,
    HistoricalDatasetImportResponse,
    HistoricalSearchRequest,
    HistoricalValidationReport,
)
from policy_agent.engine import mask_sensitive_pii  # noqa: E402


router = APIRouter(tags=["Phase 15 Case Memory RAG"])


def _require_generic_case_memory_enabled() -> None:
    try:
        ensure_generic_case_memory_enabled()
    except CaseMemoryDisabledInJudgingMode as exc:
        raise HTTPException(
            status_code=409,
            detail="Generic Case Memory is disabled in JUDGING_MODE.",
        ) from exc


def case_memory_mode_request_guard(request: Request) -> None:
    path_segments = [segment for segment in request.url.path.split("/") if segment]
    is_case_memory_endpoint = (
        len(path_segments) == 2
        and path_segments[0] == "case-memory"
    ) or (
        len(path_segments) == 3
        and path_segments[:2] == ["admin", "case-memory"]
        and path_segments[2] != "validate"
    )
    if is_case_memory_endpoint:
        _require_generic_case_memory_enabled()


def _mask_case_memory_result(result: CaseMemoryResult) -> CaseMemoryResult:
    safe_matches = [
        match.model_copy(
            update={
                "complaint_details": mask_sensitive_pii(match.complaint_details) or "",
                "previous_resolution": mask_sensitive_pii(match.previous_resolution),
                "location": mask_sensitive_pii(match.location),
            }
        )
        for match in result.matches
    ]
    return result.model_copy(
        update={
            "query_text": mask_sensitive_pii(result.query_text) or "",
            "contextual_summary": mask_sensitive_pii(result.contextual_summary),
            "matches": safe_matches,
            "pii_masked": True,
        }
    )


@router.get(
    "/case-memory/status",
    response_model=CaseMemoryIndexStatusResponse,
    dependencies=[Depends(_require_generic_case_memory_enabled)],
)
@router.get(
    "/admin/case-memory/status",
    response_model=CaseMemoryIndexStatusResponse,
    dependencies=[Depends(_require_generic_case_memory_enabled)],
)
def case_memory_status(
    _principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
):
    _require_generic_case_memory_enabled()
    return get_case_memory_index_status(db, models)


@router.post(
    "/admin/case-memory/validate",
    response_model=HistoricalValidationReport,
)
def validate_historical_data(
    payload: HistoricalDatasetImportRequest,
    _principal: AuthenticatedPrincipal = Depends(require_admin),
):
    try:
        return validate_historical_dataset(payload)
    except HistoricalDatasetImportError as exc:
        raise HTTPException(
            status_code=400,
            detail={
                "message": str(exc),
                "report": exc.report.model_dump() if exc.report else None,
            },
        ) from exc


@router.post(
    "/admin/case-memory/import",
    response_model=HistoricalDatasetImportResponse,
    status_code=201,
    dependencies=[Depends(_require_generic_case_memory_enabled)],
)
def import_historical_data(
    payload: HistoricalDatasetImportRequest,
    principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
):
    _require_generic_case_memory_enabled()
    try:
        trusted_payload = payload.model_copy(update={"imported_by": principal.username})
        return import_historical_dataset(db, models, trusted_payload)
    except HistoricalDatasetImportError as exc:
        raise HTTPException(
            status_code=400,
            detail={
                "message": str(exc),
                "report": exc.report.model_dump() if exc.report else None,
            },
        ) from exc


@router.post(
    "/admin/case-memory/reindex",
    dependencies=[Depends(_require_generic_case_memory_enabled)],
)
def reindex_historical_data(
    principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
):
    _require_generic_case_memory_enabled()
    return reindex_historical_records(
        db, models, performed_by=principal.username
    )


@router.post(
    "/case-memory/search",
    response_model=CaseMemoryResult,
    dependencies=[Depends(_require_generic_case_memory_enabled)],
)
@router.post(
    "/admin/case-memory/search",
    response_model=CaseMemoryResult,
    dependencies=[Depends(_require_generic_case_memory_enabled)],
)
def search_case_memory_admin(
    payload: HistoricalSearchRequest,
    _principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
):
    _require_generic_case_memory_enabled()
    return retrieve_historical_cases(
        db=db,
        models_module=models,
        query_text=payload.query_text,
        query_language=payload.query_language,
        category=payload.category,
        location=payload.location,
        top_k=payload.top_k,
        similarity_threshold=payload.similarity_threshold,
        include_sensitive=bool(payload.include_sensitive),
        generate_summary=payload.generate_summary,
    )


@router.get(
    "/admin/case-memory/overview",
    dependencies=[Depends(_require_generic_case_memory_enabled)],
)
def case_memory_overview(
    limit: int = 50,
    _principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _require_generic_case_memory_enabled()
    index_status = get_case_memory_index_status(db, models)
    datasets = (
        db.query(models.HistoricalGrievanceDataset)
        .order_by(models.HistoricalGrievanceDataset.created_at.desc())
        .limit(20)
        .all()
    )
    retrievals = (
        db.query(models.CaseMemoryRetrieval)
        .order_by(models.CaseMemoryRetrieval.created_at.desc())
        .limit(max(1, min(200, limit)))
        .all()
    )

    grievance_ids = [r.grievance_id for r in retrievals]
    grievances_by_id: dict[str, models.Grievance] = {}
    if grievance_ids:
        rows = (
            db.query(models.Grievance)
            .filter(models.Grievance.grievance_id.in_(grievance_ids))
            .all()
        )
        grievances_by_id = {g.grievance_id: g for g in rows}

    recent_items = []
    for item in retrievals:
        g = grievances_by_id.get(item.grievance_id)
        safe_matches = [
            m
            for m in (item.matches_json or [])
            if not bool(m.get("sensitive", False))
            and not bool(m.get("identity_hiding", False))
        ]
        recent_items.append(
            {
                "grievance_id": item.grievance_id,
                "grievance_category": g.category if g else None,
                "grievance_department": g.department if g else None,
                "grievance_status": g.status if g else None,
                "policy_status": g.policy_status if g else None,
                "history_status": item.history_status,
                "matched_count": len(safe_matches),
                "sensitive_excluded_count": item.sensitive_excluded_count,
                "pii_masked": item.pii_masked,
                "similarity_threshold": item.similarity_threshold,
                "embedding_model": item.embedding_model,
                "contextual_summary": item.contextual_summary,
                "summary_model": item.summary_model,
                "matches": safe_matches,
                "created_at": item.created_at,
            }
        )

    return {
        "index_status": index_status.model_dump(),
        "datasets": [
            {
                "id": d.id,
                "dataset_name": d.dataset_name,
                "source_format": d.source_format,
                "dataset_reference": d.dataset_reference,
                "record_count": d.record_count,
                "indexed_count": d.indexed_count,
                "embedding_model": d.embedding_model,
                "imported_by": d.imported_by,
                "is_active": d.is_active,
                "created_at": d.created_at,
            }
            for d in datasets
        ],
        "recent_retrievals": recent_items,
    }


@router.get(
    "/case-memory/{grievance_id}",
    response_model=CaseMemoryResult,
    dependencies=[Depends(_require_generic_case_memory_enabled)],
)
@router.get(
    "/admin/case-memory/{grievance_id}",
    response_model=CaseMemoryResult,
    dependencies=[Depends(_require_generic_case_memory_enabled)],
)
def get_grievance_case_memory(
    grievance_id: str,
    refresh: bool = False,
    _principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
):
    _require_generic_case_memory_enabled()
    grievance = (
        db.query(models.Grievance)
        .filter(models.Grievance.grievance_id == grievance_id)
        .first()
    )
    if not grievance:
        raise HTTPException(status_code=404, detail="Grievance not found")

    stored = (
        db.query(models.CaseMemoryRetrieval)
        .filter(models.CaseMemoryRetrieval.grievance_id == grievance_id)
        .first()
    )
    if stored is not None and not refresh:
        matches = [
            CaseMemoryMatch.model_validate(m)
            for m in (stored.matches_json or [])
            if not bool(m.get("sensitive", False))
            and not bool(m.get("identity_hiding", False))
        ]
        return _mask_case_memory_result(CaseMemoryResult(
            history_status=stored.history_status,  # type: ignore[arg-type]
            grievance_id=stored.grievance_id,
            query_text=stored.query_text,
            query_language=stored.query_language,
            embedding_model=stored.embedding_model,
            similarity_threshold=stored.similarity_threshold,
            top_k=stored.top_k,
            matched_count=len(matches),
            sensitive_excluded_count=stored.sensitive_excluded_count,
            pii_masked=stored.pii_masked,
            matches=matches,
            contextual_summary=stored.contextual_summary,
            summary_model=stored.summary_model,
            advisory_only=True,
            message=(
                f"Loaded persisted Case Memory snapshot ({stored.history_status})."
            ),
            retrieved_at=stored.created_at,
        ))

    config = get_case_memory_config()
    result = retrieve_historical_cases(
        db=db,
        models_module=models,
        query_text=grievance.complaint_text,
        grievance_id=grievance.grievance_id,
        location=grievance.location,
        top_k=config.top_k,
        similarity_threshold=config.similarity_threshold,
        include_sensitive=False,
    )
    result = _mask_case_memory_result(result)
    grievance.case_memory_status = result.history_status
    persist_case_memory_retrieval(db, models, grievance.grievance_id, result)
    db.commit()
    return result
