import logging
import json
from pathlib import Path
import sys
from typing import Any
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import and_, or_
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, aliased

import models
from auth import AuthenticatedPrincipal, AuthRole, require_admin, require_roles
from authz import get_authorized_grievance, get_authorized_duplicate_review_grievance
from database import get_db
from observability import (
    observation,
    parent_grievance_trace_context,
    persist_and_flush_trace_run,
    tracing_environment,
    workflow_trace,
)

_AI_AGENTS_DIR = Path(__file__).resolve().parent.parent / "ai-agents"
if str(_AI_AGENTS_DIR) not in sys.path:
    sys.path.insert(0, str(_AI_AGENTS_DIR))

from duplicate_detection_agent.detector import (  # noqa: E402
    CONFIRMED_RELATED_INCIDENT,
    DISMISSED_DUPLICATE_CANDIDATE,
    check_duplicate_candidates,
    confirm_related_incident,
    dismiss_candidate,
    get_duplicate_detection_config,
)

from policy_agent.schemas import PolicyDecisionOutput  # noqa: E402
from action_agent.executor import get_action_executor  # noqa: E402
from policy_agent.engine import (
    _verify_category_jurisdiction,
    verify_department_directory_mapping,
)  # noqa: E402
from policy_agent.schemas import DepartmentDirectoryPolicyEntry  # noqa: E402


router = APIRouter(tags=["Phase 16 Duplicate Detection"])
logger = logging.getLogger("dragon_breath.duplicate_router")
_DUPLICATE_DECISION_PRINCIPAL = require_roles(
    AuthRole.ADMIN,
    AuthRole.DEPARTMENT_OFFICER,
)


class DuplicateDecisionRequest(BaseModel):
    reason: str = Field(min_length=5, max_length=1000)


class IncidentPrimarySelectionRequest(BaseModel):
    primary_grievance_id: str = Field(min_length=5, max_length=30)
    reason: str = Field(min_length=5, max_length=1000)


def _candidate_payload(candidate: Any) -> dict[str, Any]:
    return {
        "id": candidate.id,
        "original_grievance_id": candidate.original_grievance_id,
        "matched_grievance_id": candidate.matched_grievance_id,
        "semantic_similarity": candidate.semantic_similarity,
        "location_match_score": candidate.location_match_score,
        "time_proximity_score": candidate.time_proximity_score,
        "category_match_score": candidate.category_match_score,
        "combined_heuristic_score": candidate.combined_heuristic_score,
        "embedding_model": candidate.embedding_model,
        "detected_at": candidate.detected_at,
        "review_status": candidate.review_status,
        "reviewer_id": candidate.reviewer_id,
        "decision_reason": candidate.decision_reason,
        "decided_at": candidate.decided_at,
    }


def _authorize_duplicate_candidate_decision(
    db: Session,
    candidate: models.DuplicateCandidate,
    principal: AuthenticatedPrincipal,
) -> None:
    if principal.role is AuthRole.ADMIN:
        return
    if principal.role is not AuthRole.DEPARTMENT_OFFICER:
        raise HTTPException(status_code=403, detail="Insufficient permissions.")

    grievance_ids = {
        candidate.original_grievance_id,
        candidate.matched_grievance_id,
    }
    group_ids = [
        row[0]
        for row in (
            db.query(models.ComplaintIncidentRelation.incident_group_pk)
            .filter(models.ComplaintIncidentRelation.grievance_id.in_(grievance_ids))
            .distinct()
            .all()
        )
    ]
    if group_ids:
        grievance_ids.update(
            row[0]
            for row in (
                db.query(models.ComplaintIncidentRelation.grievance_id)
                .filter(
                    models.ComplaintIncidentRelation.incident_group_pk.in_(group_ids)
                )
                .all()
            )
        )

    candidate_grievance_ids = {
        candidate.original_grievance_id,
        candidate.matched_grievance_id,
    }
    for grievance_id in sorted(candidate_grievance_ids):
        get_authorized_duplicate_review_grievance(
            db, grievance_id, principal
        )

    for grievance_id in sorted(grievance_ids - candidate_grievance_ids):
        get_authorized_grievance(db, grievance_id, principal)


# Grievance.data_origin values that mark synthetic/demo submissions.
# "SYNTHETIC_DEMO" is written by create_grievance for trusted demo scenarios;
# "SIMULATED_DEMO" is accepted for legacy/test fixtures using that marker.
# Genuine portal submissions have data_origin NULL and stay synthetic=False.
_SYNTHETIC_DATA_ORIGINS = frozenset({"SYNTHETIC_DEMO", "SIMULATED_DEMO"})


def _duplicate_decision_metadata(
    db: Session,
    candidate: models.DuplicateCandidate,
    principal: AuthenticatedPrincipal,
    *,
    decision: str,
) -> dict[str, Any]:
    grievance_ids = (
        candidate.original_grievance_id,
        candidate.matched_grievance_id,
    )
    origins = (
        db.query(models.Grievance.data_origin)
        .filter(models.Grievance.grievance_id.in_(grievance_ids))
        .all()
    )
    is_synthetic = len(origins) == 2 and all(
        row[0] in _SYNTHETIC_DATA_ORIGINS for row in origins
    )
    actor_role = principal.role.value
    group_id = _incident_group_id_for_grievance(db, candidate.original_grievance_id)
    return {
        "grievance_id": candidate.original_grievance_id,
        "related_grievance_id": candidate.matched_grievance_id,
        "candidate_id": candidate.id,
        "incident_group_id": group_id,
        "decision": decision,
        "decision_reason_code": f"{'OFFICER' if principal.role is AuthRole.DEPARTMENT_OFFICER else 'ADMIN'}_{decision}",
        "review_status": (
            CONFIRMED_RELATED_INCIDENT
            if decision == "CONFIRMED"
            else DISMISSED_DUPLICATE_CANDIDATE
        ),
        "actor": f"HUMAN:{actor_role}",
        "actor_role": actor_role,
        "synthetic": is_synthetic,
        "environment": tracing_environment(),
    }


def _incident_group_id_for_grievance(
    db: Session,
    grievance_id: str,
) -> str | None:
    relation = (
        db.query(models.ComplaintIncidentRelation)
        .filter(models.ComplaintIncidentRelation.grievance_id == grievance_id)
        .first()
    )
    if relation is None:
        return None
    return (
        db.query(models.IncidentGroup.group_id)
        .filter(models.IncidentGroup.id == relation.incident_group_pk)
        .scalar()
    )


def _incident_is_confirmed(db: Session, group: models.IncidentGroup) -> bool:
    member_ids = [
        row[0]
        for row in (
            db.query(models.ComplaintIncidentRelation.grievance_id)
            .filter(models.ComplaintIncidentRelation.incident_group_pk == group.id)
            .all()
        )
    ]
    if len(member_ids) < 2:
        return False
    confirmed = (
        db.query(models.DuplicateCandidate)
        .filter(
            models.DuplicateCandidate.review_status
            == CONFIRMED_RELATED_INCIDENT,
            or_(
                and_(
                    models.DuplicateCandidate.original_grievance_id.in_(member_ids),
                    models.DuplicateCandidate.matched_grievance_id.in_(member_ids),
                ),
            ),
        )
        .first()
    )
    return confirmed is not None


def _primary_selection(db: Session, group: models.IncidentGroup) -> dict[str, Any] | None:
    row = (
        db.query(models.AuditLog)
        .filter(
            models.AuditLog.action == "INCIDENT_GROUP_PRIMARY_SELECTED",
            models.AuditLog.entity_type == "incident_group",
            models.AuditLog.entity_id == group.group_id,
        )
        .order_by(models.AuditLog.id.desc())
        .first()
    )
    if row is None:
        return None
    try:
        payload = json.loads(row.details or "{}")
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    return {
        "primary_grievance_id": payload.get("primary_grievance_id"),
        "selected_by": row.performed_by,
        "reason": payload.get("reason"),
        "selected_at": row.created_at,
    }


def _group_payload(db: Session, group: models.IncidentGroup) -> dict[str, Any]:
    grievance_ids = [
        row[0]
        for row in (
            db.query(models.ComplaintIncidentRelation.grievance_id)
            .filter(models.ComplaintIncidentRelation.incident_group_pk == group.id)
            .order_by(models.ComplaintIncidentRelation.related_at.asc())
            .all()
        )
    ]
    return {
        "group_id": group.group_id,
        "grievance_ids": grievance_ids,
        "created_by": group.created_by,
        "created_at": group.created_at,
        "confirmed": _incident_is_confirmed(db, group),
        "primary": _primary_selection(db, group),
    }


@router.post(
    "/officer/grievances/{grievance_id}/duplicates/check",
)
def check_grievance_duplicates(
    grievance_id: str,
    _principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    grievance = (
        db.query(models.Grievance)
        .filter(models.Grievance.grievance_id == grievance_id)
        .first()
    )
    if grievance is None:
        raise HTTPException(status_code=404, detail="Grievance not found")
    if grievance.sensitive or grievance.requires_human_review:
        raise HTTPException(
            status_code=409,
            detail="Duplicate detection is skipped for grievances already requiring sensitive-case review.",
        )
    try:
        result = check_duplicate_candidates(db, grievance, models)
    except Exception:
        db.rollback()
        logger.exception("Duplicate check unavailable for grievance %s", grievance_id)
        grievance = (
            db.query(models.Grievance)
            .filter(models.Grievance.grievance_id == grievance_id)
            .first()
        )
        if grievance is None:
            raise HTTPException(status_code=404, detail="Grievance not found")
        grievance.duplicate_detection_status = "DUPLICATE_CHECK_UNAVAILABLE"
        db.add(
            models.AuditLog(
                action="DUPLICATE_DETECTION_COMPLETED",
                entity_type="grievance",
                entity_id=grievance_id,
                performed_by="Duplicate Detection Agent",
                details="status=DUPLICATE_CHECK_UNAVAILABLE; reason=embedding_or_scoring_error",
                status="FAILED",
            )
        )
        try:
            db.commit()
        except SQLAlchemyError as exc:
            db.rollback()
            raise HTTPException(
                status_code=500, detail="Unable to persist duplicate check status"
            ) from exc
        return {
            "grievance_id": grievance_id,
            "status": "DUPLICATE_CHECK_UNAVAILABLE",
            "time_window_days": get_duplicate_detection_config().time_window_days,
            "candidate_threshold": None,
            "candidates": [],
        }
    try:
        db.commit()
        db.refresh(grievance)
    except SQLAlchemyError as exc:
        db.rollback()
        raise HTTPException(status_code=500, detail="Unable to check duplicate candidates") from exc
    return {
        "grievance_id": grievance.grievance_id,
        "status": result["status"],
        "time_window_days": result.get("time_window_days"),
        "candidate_threshold": result.get("candidate_threshold"),
        "candidates": [_candidate_payload(row) for row in result["candidates"]],
    }


@router.get("/admin/duplicate-detection")
def duplicate_detection_overview(
    limit: int = 200,
    _principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    bounded_limit = max(1, min(1000, limit))
    candidates = (
        db.query(models.DuplicateCandidate)
        .order_by(models.DuplicateCandidate.detected_at.desc())
        .limit(bounded_limit)
        .all()
    )
    groups = (
        db.query(models.IncidentGroup)
        .order_by(models.IncidentGroup.created_at.desc())
        .all()
    )
    return {
        "candidates": [_candidate_payload(candidate) for candidate in candidates],
        "incident_groups": [_group_payload(db, group) for group in groups],
        "time_window_days": get_duplicate_detection_config().time_window_days,
        "score_note": "Combined score is a configurable heuristic, not a calibrated probability.",
    }


@router.get("/admin/incident-groups")
def list_incident_groups(
    _principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    groups = (
        db.query(models.IncidentGroup)
        .order_by(models.IncidentGroup.created_at.desc())
        .all()
    )
    return [_group_payload(db, group) for group in groups]


@router.get("/admin/incident-groups/{group_id}")
def get_incident_group(
    group_id: str,
    _principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    group = (
        db.query(models.IncidentGroup)
        .filter(models.IncidentGroup.group_id == group_id)
        .first()
    )
    if group is None:
        raise HTTPException(status_code=404, detail="Incident group not found")
    result = _group_payload(db, group)
    candidate_ids = (
        db.query(models.DuplicateCandidate)
        .join(
            models.ComplaintIncidentRelation,
            models.DuplicateCandidate.original_grievance_id
            == models.ComplaintIncidentRelation.grievance_id,
        )
        .filter(models.ComplaintIncidentRelation.incident_group_pk == group.id)
        .order_by(models.DuplicateCandidate.detected_at.asc())
        .all()
    )
    result["relationships"] = [
        _candidate_payload(candidate)
        for candidate in candidate_ids
        if candidate.review_status == CONFIRMED_RELATED_INCIDENT
    ]
    return result


@router.get("/admin/duplicate-relationships/{grievance_id}")
def get_grievance_duplicate_relationships(
    grievance_id: str,
    principal: AuthenticatedPrincipal = Depends(
        require_roles(AuthRole.ADMIN, AuthRole.DEPARTMENT_OFFICER)
    ),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    grievance = get_authorized_duplicate_review_grievance(
        db, grievance_id, principal
    )
    candidates = (
        db.query(models.DuplicateCandidate)
        .filter(
            (models.DuplicateCandidate.original_grievance_id == grievance_id)
            | (models.DuplicateCandidate.matched_grievance_id == grievance_id)
        )
        .order_by(models.DuplicateCandidate.detected_at.desc())
        .all()
    )
    relation = (
        db.query(models.ComplaintIncidentRelation)
        .filter(models.ComplaintIncidentRelation.grievance_id == grievance_id)
        .first()
    )
    group = (
        db.query(models.IncidentGroup)
        .filter(models.IncidentGroup.id == relation.incident_group_pk)
        .first()
    ) if relation else None
    if principal.role is AuthRole.DEPARTMENT_OFFICER:
        visible_candidates = []
        for candidate in candidates:
            other_grievance_id = (
                candidate.matched_grievance_id
                if candidate.original_grievance_id == grievance_id
                else candidate.original_grievance_id
            )
            try:
                get_authorized_duplicate_review_grievance(
                    db, other_grievance_id, principal
                )
            except HTTPException:
                continue
            visible_candidates.append(
                {
                    "id": candidate.id,
                    "related_grievance_id": other_grievance_id,
                    "review_status": candidate.review_status,
                    "combined_heuristic_score": candidate.combined_heuristic_score,
                    "detected_at": candidate.detected_at,
                }
            )
        candidates_payload = visible_candidates
        group_payload = None
        if group is not None:
            group_query = (
                db.query(models.ComplaintIncidentRelation.grievance_id)
                .join(
                    models.Grievance,
                    models.Grievance.grievance_id
                    == models.ComplaintIncidentRelation.grievance_id,
                )
                .filter(
                    models.ComplaintIncidentRelation.incident_group_pk == group.id
                )
            )
            if principal.universal_department_access:
                group_query = group_query.filter(
                    models.Grievance.district_id == principal.district_id
                )
            else:
                group_query = group_query.filter(
                    models.Grievance.department_id == principal.department_id
                )
            group_ids = [row[0] for row in group_query.all()]
            try:
                for group_grievance_id in group_ids:
                    get_authorized_grievance(db, group_grievance_id, principal)
            except HTTPException:
                pass
            else:
                group_payload = {
                    "group_id": group.group_id,
                    "grievance_ids": group_ids,
                    "created_at": group.created_at,
                }
    else:
        candidates_payload = [_candidate_payload(candidate) for candidate in candidates]
        group_payload = _group_payload(db, group) if group else None
    return {
        "grievance_id": grievance_id,
        "duplicate_detection_status": grievance.duplicate_detection_status,
        "incident_group": group_payload,
        "relationships": candidates_payload,
    }


def _get_incident_group(db: Session, group_id: str) -> models.IncidentGroup:
    group = (
        db.query(models.IncidentGroup)
        .filter(models.IncidentGroup.group_id == group_id)
        .first()
    )
    if group is None:
        raise HTTPException(status_code=404, detail="Incident group not found.")
    if not _incident_is_confirmed(db, group):
        raise HTTPException(
            status_code=409,
            detail="Incident group duplicate review is not confirmed.",
        )
    return group


def _validate_primary_assignment_safety(
    db: Session,
    group: models.IncidentGroup,
    primary_grievance_id: str,
) -> models.Grievance:
    relation = (
        db.query(models.ComplaintIncidentRelation)
        .filter(
            models.ComplaintIncidentRelation.incident_group_pk == group.id,
            models.ComplaintIncidentRelation.grievance_id == primary_grievance_id,
        )
        .first()
    )
    if relation is None:
        raise HTTPException(
            status_code=409,
            detail="Primary complaint is not a member of the confirmed incident group.",
        )

    grievance = (
        db.query(models.Grievance)
        .filter(models.Grievance.grievance_id == primary_grievance_id)
        .first()
    )
    if grievance is None:
        raise HTTPException(status_code=404, detail="Primary grievance not found.")
    if grievance.policy_status != "APPROVED":
        raise HTTPException(
            status_code=409,
            detail="Primary grievance policy approval is unavailable.",
        )
    if grievance.sensitive:
        raise HTTPException(
            status_code=409,
            detail="Sensitive primary complaints cannot receive automated assignment.",
        )
    if grievance.identity_hiding_required:
        raise HTTPException(
            status_code=409,
            detail="Identity-hidden primary complaints cannot receive automated assignment.",
        )
    if not grievance.location or not grievance.department_id or not grievance.category_id:
        raise HTTPException(
            status_code=409,
            detail="Primary grievance jurisdiction or routing verification is incomplete.",
        )

    category_rows = (
        db.query(models.CategoryMasterEntry)
        .filter(
            models.CategoryMasterEntry.category_id == grievance.category_id,
            models.CategoryMasterEntry.department_id == grievance.department_id,
            models.CategoryMasterEntry.department == grievance.department,
            models.CategoryMasterEntry.is_active.is_(True),
        )
        .all()
    )
    category_entries = [
        DepartmentDirectoryPolicyEntry(
            department_id=row.department_id,
            department=row.department,
            jurisdiction=row.jurisdiction,
        )
        for row in category_rows
    ]
    if category_entries:
        category_verified = any(
            _verify_category_jurisdiction(
                grievance.location,
                entry.jurisdiction,
            )[0]
            for entry in category_entries
        )
    else:
        category_verified = False
    if not category_verified:
        raise HTTPException(
            status_code=409,
            detail="Primary grievance jurisdiction and category mapping could not be reverified.",
        )

    directory_rows = (
        db.query(models.DepartmentDirectoryEntry)
        .filter(
            models.DepartmentDirectoryEntry.department_id == grievance.department_id,
            models.DepartmentDirectoryEntry.department == grievance.department,
            models.DepartmentDirectoryEntry.is_active.is_(True),
        )
        .all()
    )
    directory_entries = [
        DepartmentDirectoryPolicyEntry(
            department_id=row.department_id,
            department=row.department,
            jurisdiction=row.jurisdiction,
        )
        for row in directory_rows
    ]
    directory_verified, directory_reason = verify_department_directory_mapping(
        grievance.department_id,
        grievance.department,
        grievance.location,
        directory_entries,
    )
    if not directory_verified:
        raise HTTPException(
            status_code=409,
            detail=f"Department Directory could not verify the primary complaint: {directory_reason}",
        )
    return grievance


@router.post("/admin/incident-groups/{group_id}/select-primary")
def select_incident_primary(
    group_id: str,
    payload: IncidentPrimarySelectionRequest,
    principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    group = _get_incident_group(db, group_id)
    grievance = _validate_primary_assignment_safety(
        db,
        group,
        payload.primary_grievance_id,
    )
    db.add(
        models.AuditLog(
            action="INCIDENT_GROUP_PRIMARY_SELECTED",
            entity_type="incident_group",
            entity_id=group.group_id,
            performed_by=principal.username,
            details=json.dumps(
                {
                    "primary_grievance_id": grievance.grievance_id,
                    "reason": payload.reason,
                    "group_id": group.group_id,
                    "selection_timestamp": datetime.now(timezone.utc).isoformat(),
                },
                ensure_ascii=False,
            ),
            status="SUCCESS",
        )
    )
    db.commit()
    return {
        "incident_group": _group_payload(db, group),
        "message": "Primary complaint selected. Assignment has not yet been executed.",
    }


@router.post("/admin/incident-groups/{group_id}/assign-primary")
def assign_confirmed_incident_primary(
    group_id: str,
    payload: IncidentPrimarySelectionRequest,
    principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    group = _get_incident_group(db, group_id)
    primary_selection = _primary_selection(db, group)
    if (
        primary_selection is None
        or primary_selection["primary_grievance_id"] != payload.primary_grievance_id
    ):
        raise HTTPException(
            status_code=409,
            detail="Select the primary complaint before assignment.",
        )
    grievance = _validate_primary_assignment_safety(
        db,
        group,
        payload.primary_grievance_id,
    )

    if grievance.requires_human_review:
        raise HTTPException(
            status_code=409,
            detail=(
                "The primary grievance has pending human review. Complete the "
                "authorized human-review workflow before assignment."
            ),
        )

    decision = PolicyDecisionOutput(
        policy_status="APPROVED",
        category_id=grievance.category_id,
        validated_category=grievance.category,
        subcategory=None,
        department_id=grievance.department_id,
        department_assigned=grievance.department,
        sla_days=grievance.sla_days,
        due_at=grievance.due_at,
        is_sensitive=False,
        identity_hiding_required=False,
        requires_human_review=grievance.requires_human_review,
        review_reason=grievance.review_reason,
        policy_evidence=[
            *(grievance.policy_evidence or []),
            f"Confirmed incident group {group.group_id}; primary selected by {principal.username}.",
        ],
        decided_at=grievance.policy_decided_at or datetime.now(timezone.utc),
    )

    assignment_review_note = (
        f"Duplicate incident group {group.group_id} confirmed; "
        f"primary complaint selected by {principal.username}: {payload.reason}"
    )
    existing_review_reason = (grievance.review_reason or "").strip()
    if assignment_review_note not in existing_review_reason:
        grievance.review_reason = (
            f"{existing_review_reason} | {assignment_review_note}"
            if existing_review_reason
            else assignment_review_note
        )
    db.add(
        models.AuditLog(
            action="INCIDENT_GROUP_PRIMARY_ASSIGNMENT_REQUESTED",
            entity_type="incident_group",
            entity_id=group.group_id,
            performed_by=principal.username,
            details=json.dumps(
                {
                    "primary_grievance_id": grievance.grievance_id,
                    "reason": payload.reason,
                    "department_id": grievance.department_id,
                    "department": grievance.department,
                    "sla_days": grievance.sla_days,
                    "due_at": grievance.due_at.isoformat() if grievance.due_at else None,
                },
                ensure_ascii=False,
            ),
            status="SUCCESS",
        )
    )

    report = get_action_executor().execute_for_decision(
        db=db,
        grievance=grievance,
        decision=decision,
        models_module=models,
        actor="AI_SYSTEM",
        webhook_dispatcher=(lambda _url, _payload: None),
    )
    db.commit()
    db.refresh(grievance)
    return {
        "incident_group": _group_payload(db, group),
        "primary_grievance": {
            "grievance_id": grievance.grievance_id,
            "status": grievance.status,
            "department_id": grievance.department_id,
            "department": grievance.department,
            "sla_days": grievance.sla_days,
            "due_at": grievance.due_at,
            "requires_human_review": grievance.requires_human_review,
        },
        "related_grievance_ids": [
            grievance_id
            for grievance_id in _group_payload(db, group)["grievance_ids"]
            if grievance_id != grievance.grievance_id
        ],
        "action_report": report.model_dump(),
    }


@router.post(
    "/officer/duplicate-candidates/{candidate_id}/confirm",
)
def confirm_duplicate_candidate(
    candidate_id: int,
    payload: DuplicateDecisionRequest,
    principal: AuthenticatedPrincipal = Depends(_DUPLICATE_DECISION_PRINCIPAL),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    candidate = (
        db.query(models.DuplicateCandidate)
        .filter(models.DuplicateCandidate.id == candidate_id)
        .with_for_update()
        .first()
    )
    if candidate is None:
        raise HTTPException(status_code=404, detail="Duplicate candidate not found")
    _authorize_duplicate_candidate_decision(db, candidate, principal)
    decision_metadata = _duplicate_decision_metadata(
        db,
        candidate,
        principal,
        decision="CONFIRMED",
    )
    trace_run = None
    try:
        with workflow_trace(
            workflow_type="duplicate_review",
            trace_name="JanSetu AI Duplicate Review",
            grievance_id=candidate.original_grievance_id,
            synthetic=decision_metadata["synthetic"],
            parent_trace_context=parent_grievance_trace_context(
                db, models, candidate.original_grievance_id
            ),
        ) as trace_run:
            with observation(
                "Human Review Decision",
                as_type="tool",
                metadata={
                    **decision_metadata,
                    "tool_name": "confirm_related_incident",
                    "candidate_count": 1,
                    "text_similarity": candidate.semantic_similarity,
                    "location_outcome": (
                        "MATCH"
                        if candidate.location_match_score == 1
                        else "UNKNOWN"
                    ),
                    "time_window_result": "WITHIN_CONFIGURED_WINDOW",
                },
            ) as decision_observation:
                confirm_related_incident(
                    db,
                    models,
                    candidate,
                    reviewer_id=principal.username,
                    reason=payload.reason,
                )
                with observation(
                    "Database Operations",
                    metadata={
                        **decision_metadata,
                        "database_operation": "confirm_related_incident",
                    },
                ) as database_observation:
                    db.flush()
                    latest_dup_audit = (
                        db.query(models.AuditLog.id)
                        .filter(
                            models.AuditLog.action
                            == "DUPLICATE_RELATIONSHIP_CONFIRMED",
                            models.AuditLog.entity_type == "duplicate_candidate",
                            models.AuditLog.entity_id == str(candidate.id),
                            models.AuditLog.performed_by == principal.username,
                        )
                        .order_by(models.AuditLog.id.desc())
                        .first()
                    )
                    if latest_dup_audit is None:
                        raise SQLAlchemyError(
                            "Duplicate confirmation audit event was not persisted."
                        )
                    incident_group_id = _incident_group_id_for_grievance(
                        db,
                        candidate.original_grievance_id,
                    )
                    if incident_group_id is None:
                        raise SQLAlchemyError(
                            "Confirmed duplicate incident group was not persisted."
                        )
                    db.commit()
                    database_observation.update(
                        metadata={
                            "actor": f"HUMAN:{principal.role.value}",
                            "actor_role": principal.role.value,
                            "incident_group_id": incident_group_id,
                            "decision": "CONFIRMED",
                            "review_status": CONFIRMED_RELATED_INCIDENT,
                            "decision_reason_code": decision_metadata[
                                "decision_reason_code"
                            ],
                            "synthetic": decision_metadata["synthetic"],
                            "environment": decision_metadata["environment"],
                            "tool_status": "SUCCESS",
                            "audit_event_reference": [str(latest_dup_audit[0])],
                        }
                    )
                decision_observation.update(
                    metadata={
                        "actor": f"HUMAN:{principal.role.value}",
                        "actor_role": principal.role.value,
                        "incident_group_id": incident_group_id,
                        "decision": "CONFIRMED",
                        "review_status": CONFIRMED_RELATED_INCIDENT,
                        "decision_reason_code": decision_metadata[
                            "decision_reason_code"
                        ],
                        "synthetic": decision_metadata["synthetic"],
                        "environment": decision_metadata["environment"],
                        "tool_status": "SUCCESS",
                        "audit_event_reference": [str(latest_dup_audit[0])],
                    }
                )
    except ValueError as exc:
        db.rollback()
        _persist_decision_trace(db, trace_run)
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        _persist_decision_trace(db, trace_run)
        raise HTTPException(status_code=500, detail="Unable to confirm incident relationship") from exc
    _persist_decision_trace(db, trace_run)

    relation = (
        db.query(models.ComplaintIncidentRelation)
        .filter(models.ComplaintIncidentRelation.grievance_id == candidate.original_grievance_id)
        .first()
    )
    group = db.query(models.IncidentGroup).filter(
        models.IncidentGroup.id == relation.incident_group_pk
    ).first() if relation else None
    return {
        "candidate": _candidate_payload(candidate),
        "incident_group": _group_payload(db, group) if group else None,
        "message": "Related incident confirmed; both grievance IDs remain independently trackable.",
    }


@router.post(
    "/officer/duplicate-candidates/{candidate_id}/dismiss",
)
def dismiss_duplicate_candidate(
    candidate_id: int,
    payload: DuplicateDecisionRequest,
    principal: AuthenticatedPrincipal = Depends(_DUPLICATE_DECISION_PRINCIPAL),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    candidate = (
        db.query(models.DuplicateCandidate)
        .filter(models.DuplicateCandidate.id == candidate_id)
        .with_for_update()
        .first()
    )
    if candidate is None:
        raise HTTPException(status_code=404, detail="Duplicate candidate not found")
    _authorize_duplicate_candidate_decision(db, candidate, principal)
    decision_metadata = _duplicate_decision_metadata(
        db,
        candidate,
        principal,
        decision="DISMISSED",
    )
    trace_run = None
    try:
        with workflow_trace(
            workflow_type="duplicate_review",
            trace_name="JanSetu AI Duplicate Review",
            grievance_id=candidate.original_grievance_id,
            synthetic=decision_metadata["synthetic"],
            parent_trace_context=parent_grievance_trace_context(
                db, models, candidate.original_grievance_id
            ),
        ) as trace_run:
            with observation(
                "Human Review Decision",
                as_type="tool",
                metadata={
                    **decision_metadata,
                    "tool_name": "dismiss_duplicate_candidate",
                    "candidate_count": 1,
                    "text_similarity": candidate.semantic_similarity,
                    "location_outcome": (
                        "MATCH"
                        if candidate.location_match_score == 1
                        else "UNKNOWN"
                    ),
                    "time_window_result": "WITHIN_CONFIGURED_WINDOW",
                },
            ) as decision_observation:
                dismiss_candidate(
                    candidate,
                    models,
                    reviewer_id=principal.username,
                    reason=payload.reason,
                )
                dismiss_audit = models.AuditLog(
                    action="DUPLICATE_CANDIDATE_DISMISSED",
                    entity_type="duplicate_candidate",
                    entity_id=str(candidate.id),
                    performed_by=principal.username,
                    details=payload.reason,
                    status="SUCCESS",
                )
                db.add(dismiss_audit)
                with observation(
                    "Database Operations",
                    metadata={
                        **decision_metadata,
                        "database_operation": "dismiss_duplicate_candidate",
                    },
                ) as database_observation:
                    db.flush()
                    db.commit()
                    database_observation.update(
                        metadata={
                            "actor": f"HUMAN:{principal.role.value}",
                            "actor_role": principal.role.value,
                            "incident_group_id": decision_metadata["incident_group_id"],
                            "decision": "DISMISSED",
                            "review_status": DISMISSED_DUPLICATE_CANDIDATE,
                            "decision_reason_code": decision_metadata[
                                "decision_reason_code"
                            ],
                            "synthetic": decision_metadata["synthetic"],
                            "environment": decision_metadata["environment"],
                            "tool_status": "SUCCESS",
                            "audit_event_reference": [str(dismiss_audit.id)],
                        }
                    )
                decision_observation.update(
                    metadata={
                        "actor": f"HUMAN:{principal.role.value}",
                        "actor_role": principal.role.value,
                        "incident_group_id": decision_metadata["incident_group_id"],
                        "decision": "DISMISSED",
                        "review_status": DISMISSED_DUPLICATE_CANDIDATE,
                        "decision_reason_code": decision_metadata[
                            "decision_reason_code"
                        ],
                        "synthetic": decision_metadata["synthetic"],
                        "environment": decision_metadata["environment"],
                        "tool_status": "SUCCESS",
                        "audit_event_reference": [str(dismiss_audit.id)],
                    }
                )
    except ValueError as exc:
        db.rollback()
        _persist_decision_trace(db, trace_run)
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        _persist_decision_trace(db, trace_run)
        raise HTTPException(status_code=500, detail="Unable to dismiss duplicate candidate") from exc
    _persist_decision_trace(db, trace_run)
    return {
        "candidate": _candidate_payload(candidate),
        "message": "Suggestion dismissed; neither grievance was modified or closed.",
    }


def _persist_decision_trace(db: Session, trace_run) -> None:
    if trace_run is None or not trace_run.trace_id:
        return
    try:
        persist_and_flush_trace_run(db, models, trace_run)
    except Exception as exc:
        db.rollback()
        logger.warning(
            "Could not persist duplicate decision trace reference (%s).",
            type(exc).__name__,
        )
