from __future__ import annotations

from pathlib import Path
import sys

from fastapi import HTTPException
from sqlalchemy.orm import Query, Session

import models
from auth import AuthRole, AuthenticatedPrincipal
from execution_modes import JUDGING_MODE, execution_mode

_AI_AGENTS_DIR = Path(__file__).resolve().parent.parent / "ai-agents"
if str(_AI_AGENTS_DIR) not in sys.path:
    sys.path.insert(0, str(_AI_AGENTS_DIR))

from policy_agent.engine import (
    _verify_jurisdiction,
    verify_department_directory_mapping,
)
from policy_agent.schemas import DepartmentDirectoryPolicyEntry
from sla_monitoring import get_current_sla_status
from schemas import (
    CollectorReviewSummary,
    GrievanceDetailResponse,
    GrievanceResponse,
    OfficerGrievanceDetailResponse,
    OfficerGrievanceResponse,
    OfficerStatusHistoryEntry,
)


EVALUATION_SLA_LABEL = "APPLICATION-CONFIGURED EVALUATION SLA — NOT OFFICIAL GOVERNMENT SLA"


def resolve_grievance_display_context(
    db: Session | None,
    grievance: models.Grievance,
) -> dict[str, object]:
    """Resolve optional evaluation classification, jurisdiction, subcategory, and SLA display labels."""
    routing_classification: str | None = None
    evaluation_jurisdiction: list[str] | None = None
    subcategory: str | None = None

    if db is not None:
        active_dataset = (
            db.query(models.CategoryMasterDataset)
            .filter(models.CategoryMasterDataset.is_active.is_(True))
            .order_by(models.CategoryMasterDataset.id.desc())
            .first()
        )
        if active_dataset and isinstance(active_dataset.field_mapping, dict):
            meta = active_dataset.field_mapping
            if meta.get("classification"):
                routing_classification = str(meta["classification"])
            elif meta.get("_approved_evaluation_dataset"):
                routing_classification = "APPLICATION_CONFIGURED_EVALUATION"

        if grievance.category_id:
            master_row = (
                db.query(models.CategoryMasterEntry)
                .filter(
                    models.CategoryMasterEntry.category_id == grievance.category_id,
                    models.CategoryMasterEntry.is_active.is_(True),
                )
                .first()
            )
            if master_row is None:
                master_row = (
                    db.query(models.CategoryMasterEntry)
                    .filter(models.CategoryMasterEntry.category_id == grievance.category_id)
                    .order_by(models.CategoryMasterEntry.id.desc())
                    .first()
                )
            if master_row:
                if master_row.jurisdiction:
                    evaluation_jurisdiction = list(master_row.jurisdiction)
                if grievance.category != "Pending Classification":
                    subcategory = master_row.subcategory
        if evaluation_jurisdiction is None and grievance.department_id:
            dir_row = (
                db.query(models.DepartmentDirectoryEntry)
                .filter(
                    models.DepartmentDirectoryEntry.department_id == grievance.department_id,
                    models.DepartmentDirectoryEntry.is_active.is_(True),
                )
                .first()
            )
            if dir_row and dir_row.jurisdiction:
                evaluation_jurisdiction = list(dir_row.jurisdiction)

    in_judging_or_eval = (
        execution_mode() == JUDGING_MODE
        or routing_classification == "APPLICATION_CONFIGURED_EVALUATION"
    )
    sla_label: str | None = None
    if in_judging_or_eval:
        sla_label = (
            EVALUATION_SLA_LABEL
            if (
                grievance.policy_status == "APPROVED"
                and grievance.sla_days is not None
                and grievance.due_at is not None
            )
            else "SLA_UNAVAILABLE"
        )

    return {
        "routing_classification": routing_classification,
        "evaluation_jurisdiction": evaluation_jurisdiction,
        "subcategory": subcategory,
        "sla_label": sla_label,
    }


def _officer_grievance_filter(
    query: Query,
    principal: AuthenticatedPrincipal,
) -> Query:
    if principal.role is not AuthRole.DEPARTMENT_OFFICER:
        raise HTTPException(status_code=403, detail="Insufficient permissions.")

    if principal.universal_department_access:
        if not principal.district_id:
            raise HTTPException(status_code=403, detail="Insufficient permissions.")
        query = query.filter(
            models.Grievance.district_id == principal.district_id,
        )
    else:
        if not principal.department_id:
            raise HTTPException(status_code=403, detail="Insufficient permissions.")
        query = query.filter(
            models.Grievance.department_id == principal.department_id,
        )

    return query.filter(
        models.Grievance.department_id.is_not(None),
        models.Grievance.category_id.is_not(None),
        models.Grievance.policy_status == "APPROVED",
        models.Grievance.requires_human_review.is_(False),
        models.Grievance.sensitive.is_(False),
        models.Grievance.identity_hiding_required.is_(False),
    )


def _directory_mapping_is_verified(
    db: Session,
    grievance: models.Grievance,
    *,
    category_master: bool,
) -> bool:
    if not grievance.location or not grievance.department_id or not grievance.category_id:
        return False

    if category_master:
        rows = (
            db.query(models.CategoryMasterEntry)
            .filter(
                models.CategoryMasterEntry.category_id == grievance.category_id,
                models.CategoryMasterEntry.department_id == grievance.department_id,
                models.CategoryMasterEntry.department == grievance.department,
                models.CategoryMasterEntry.is_active.is_(True),
            )
            .all()
        )
        if not rows:
            return False
        for row in rows:
            if not row.jurisdiction:
                return True
            jurisdiction_verified, _ = _verify_jurisdiction(
                grievance.location,
                row.jurisdiction,
            )
            if jurisdiction_verified:
                return True
        return False
    else:
        rows = (
            db.query(models.DepartmentDirectoryEntry)
            .filter(
                models.DepartmentDirectoryEntry.department_id == grievance.department_id,
                models.DepartmentDirectoryEntry.department == grievance.department,
                models.DepartmentDirectoryEntry.is_active.is_(True),
            )
            .all()
        )

    entries = [
        DepartmentDirectoryPolicyEntry(
            department_id=row.department_id,
            department=row.department,
            jurisdiction=row.jurisdiction,
            is_active=row.is_active,
            source_metadata=row.source_metadata,
        )
        for row in rows
    ]
    verified, _ = verify_department_directory_mapping(
        grievance.department_id,
        grievance.department,
        grievance.location,
        entries,
    )
    return verified


def is_authorized_department_grievance(
    db: Session,
    grievance: models.Grievance,
    principal: AuthenticatedPrincipal,
) -> bool:
    if principal.role is not AuthRole.DEPARTMENT_OFFICER:
        return False

    if principal.universal_department_access:
        if (
            not principal.district_id
            or grievance.district_id != principal.district_id
        ):
            return False
    elif (
        not principal.department_id
        or grievance.department_id != principal.department_id
    ):
        return False

    if (
        not grievance.department_id
        or grievance.policy_status != "APPROVED"
        or grievance.requires_human_review
        or grievance.sensitive is not False
        or grievance.identity_hiding_required is not False
        or not grievance.category_id
    ):
        return False
    return _directory_mapping_is_verified(
        db, grievance, category_master=True
    ) and _directory_mapping_is_verified(db, grievance, category_master=False)



def is_authorized_duplicate_review_grievance(
    db: Session,
    grievance: models.Grievance,
    principal: AuthenticatedPrincipal,
) -> bool:
    """Allow narrowly scoped officer review of approved pending duplicates."""
    if is_authorized_department_grievance(db, grievance, principal):
        return True

    if principal.role is not AuthRole.DEPARTMENT_OFFICER:
        return False

    if principal.universal_department_access:
        if (
            not principal.district_id
            or grievance.district_id != principal.district_id
        ):
            return False
    elif (
        not principal.department_id
        or grievance.department_id != principal.department_id
    ):
        return False

    if (
        grievance.policy_status != "APPROVED"
        or grievance.requires_human_review is not True
        or grievance.duplicate_detection_status != "POSSIBLE_DUPLICATE"
        or grievance.sensitive is not False
        or grievance.identity_hiding_required is not False
        or not grievance.department_id
        or not grievance.category_id
    ):
        return False

    return (
        _directory_mapping_is_verified(db, grievance, category_master=True)
        and _directory_mapping_is_verified(db, grievance, category_master=False)
    )


def get_authorized_duplicate_review_grievance(
    db: Session,
    grievance_id: str,
    principal: AuthenticatedPrincipal,
) -> models.Grievance:
    if principal.role is AuthRole.ADMIN:
        return get_authorized_grievance(db, grievance_id, principal)

    if principal.role is not AuthRole.DEPARTMENT_OFFICER:
        raise HTTPException(status_code=403, detail="Insufficient permissions.")

    grievance = (
        db.query(models.Grievance)
        .filter(models.Grievance.grievance_id == grievance_id)
        .first()
    )
    if grievance is None or not is_authorized_duplicate_review_grievance(
        db, grievance, principal
    ):
        raise HTTPException(status_code=404, detail="Grievance not found.")

    return grievance


def department_grievance_query(
    db: Session,
    principal: AuthenticatedPrincipal,
) -> Query:
    return _officer_grievance_filter(db.query(models.Grievance), principal)


def get_authorized_grievance(
    db: Session,
    grievance_id: str,
    principal: AuthenticatedPrincipal,
) -> models.Grievance:
    if principal.role is AuthRole.ADMIN:
        grievance = (
            db.query(models.Grievance)
            .filter(models.Grievance.grievance_id == grievance_id)
            .first()
        )
    elif principal.role is AuthRole.DEPARTMENT_OFFICER:
        grievance = (
            department_grievance_query(db, principal)
            .filter(models.Grievance.grievance_id == grievance_id)
            .first()
        )
    else:
        raise HTTPException(status_code=403, detail="Insufficient permissions.")

    if grievance is None:
        raise HTTPException(status_code=404, detail="Grievance not found.")
    if principal.role is AuthRole.DEPARTMENT_OFFICER and not is_authorized_department_grievance(
        db, grievance, principal
    ):
        raise HTTPException(status_code=404, detail="Grievance not found.")
    return grievance


def filter_authorized_department_grievances(
    db: Session,
    principal: AuthenticatedPrincipal,
) -> list[models.Grievance]:
    return [
        grievance
        for grievance in department_grievance_query(db, principal)
        .order_by(models.Grievance.created_at.desc())
        .all()
        if is_authorized_department_grievance(db, grievance, principal)
    ]


def officer_grievance_response(
    grievance: models.Grievance,
    db: Session | None = None,
) -> OfficerGrievanceResponse:
    from policy_agent.engine import mask_sensitive_pii

    context = resolve_grievance_display_context(db, grievance)
    return OfficerGrievanceResponse(
        grievance_id=grievance.grievance_id,
        complaint_text=mask_sensitive_pii(grievance.complaint_text)
        or "Complaint details withheld.",
        location=mask_sensitive_pii(grievance.location),
        category=grievance.category,
        subcategory=context["subcategory"],  # type: ignore[arg-type]
        status=grievance.status,
        policy_status=grievance.policy_status or "MASTER_DATA_UNAVAILABLE",
        category_id=grievance.category_id or "",
        department_id=grievance.department_id or "",
        department=grievance.department,
        assigned_officer=getattr(grievance, "assigned_officer", None),
        officer_assignment_status=getattr(
            grievance, "officer_assignment_status", None
        ),
        duplicate_detection_status=getattr(
            grievance, "duplicate_detection_status", None
        ),
        sla_days=grievance.sla_days,
        due_at=grievance.due_at,
        sla_status=get_current_sla_status(grievance),
        routing_classification=context["routing_classification"],  # type: ignore[arg-type]
        evaluation_jurisdiction=context["evaluation_jurisdiction"],  # type: ignore[arg-type]
        sla_label=context["sla_label"],  # type: ignore[arg-type]
        created_at=grievance.created_at,
    )


def officer_grievance_detail_response(
    grievance: models.Grievance,
    db: Session | None = None,
) -> OfficerGrievanceDetailResponse:
    from policy_agent.engine import mask_sensitive_pii

    response = officer_grievance_response(grievance, db=db).model_dump()
    stored_assessment = grievance.ai_intake_assessment
    assessment = None
    if stored_assessment is not None:
        assessment = {
            "sentiment": stored_assessment.get("sentiment"),
            "category_confidence_estimate": stored_assessment.get(
                "category_confidence_estimate"
            ),
            "complaint_summary": mask_sensitive_pii(
                stored_assessment.get("complaint_summary")
            ),
        }
    raw_evidence = getattr(grievance, "policy_evidence", None)
    masked_evidence = (
        [
            masked
            for item in raw_evidence
            if (masked := mask_sensitive_pii(str(item)))
        ]
        if raw_evidence
        else None
    )
    history_entries: list[dict[str, object]] = []
    if db is not None:
        history_rows = (
            db.query(models.StatusHistory)
            .filter(models.StatusHistory.grievance_pk == grievance.id)
            .order_by(models.StatusHistory.changed_at.asc(), models.StatusHistory.id.asc())
            .all()
        )
        history_entries = [
            OfficerStatusHistoryEntry(
                old_status=entry.old_status,
                new_status=entry.new_status,
                changed_by=entry.changed_by,
                note=mask_sensitive_pii(entry.note),
                changed_at=entry.changed_at,
            ).model_dump()
            for entry in history_rows
        ]
    return OfficerGrievanceDetailResponse.model_validate(
        {
            **response,
            "ai_intake_assessment": assessment,
            "policy_evidence": masked_evidence,
            "status_history": history_entries,
        }
    )


def collector_review_response(grievance: models.Grievance) -> CollectorReviewSummary:
    return CollectorReviewSummary(
        grievance_id=grievance.grievance_id,
        category=grievance.category,
        department=grievance.department,
        status=grievance.status,
        sensitive=grievance.sensitive,
        identity_hiding_required=grievance.identity_hiding_required,
        policy_status=grievance.policy_status,
        requires_human_review=True,
        created_at=grievance.created_at,
    )


def minimize_sensitive_grievance_list_response(
    grievance: models.Grievance,
    response: GrievanceResponse,
) -> GrievanceResponse:
    if grievance.sensitive is False and grievance.identity_hiding_required is False:
        return response
    return response.model_copy(
        update={
            "complaint_text": "Sensitive case; open authorized review details.",
            "location": None,
            "landmark": None,
            "citizen_category": None,
        }
    )
