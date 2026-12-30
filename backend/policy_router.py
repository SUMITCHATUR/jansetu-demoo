from pathlib import Path
import json
import logging
import math
import re
import sys

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

import models
from auth import AuthenticatedPrincipal, AuthRole, require_admin, require_roles
from execution_modes import JUDGING_MODE, execution_mode
from authz import (
    collector_review_response,
    filter_authorized_department_grievances,
    get_authorized_grievance,
    minimize_sensitive_grievance_list_response,
    officer_grievance_detail_response,
    officer_grievance_response,
    resolve_grievance_display_context,
)
from database import get_db
from default_escalation import attach_queue_indicators, get_escalation_tier
from sla_monitoring import get_current_sla_status
from schemas import (
    CollectorReviewSummary,
    GrievanceDetailResponse,
    GrievanceResponse,
    HumanReviewCompletionRequest,
    HumanReviewCompletionResponse,
    OfficerGrievanceDetailResponse,
    OfficerGrievanceResponse,
    PriorityAssessment,
)

_AI_AGENTS_DIR = Path(__file__).resolve().parent.parent / "ai-agents"
if str(_AI_AGENTS_DIR) not in sys.path:
    sys.path.insert(0, str(_AI_AGENTS_DIR))

from policy_agent.engine import evaluate_policy  # noqa: E402
from duplicate_detection_agent.detector import check_duplicate_candidates  # noqa: E402
from policy_agent.importer import (  # noqa: E402
    DatasetImportError,
    get_active_master_entries,
    get_master_status,
    import_category_master,
    parse_and_validate_dataset,
)
from policy_agent.schemas import (  # noqa: E402
    CategoryMasterImportRequest,
    CategoryMasterImportResponse,
    CategoryMasterStatusResponse,
    CategoryMasterValidationReport,
    DepartmentDirectoryPolicyEntry,
    PolicyDecisionOutput,
    PolicyEvaluationInput,
)
from priority_agent.rules import assess_priority  # noqa: E402
from case_memory_agent.organizer_dataset import DATASET_ID  # noqa: E402
from case_memory_agent.organizer_evidence import (  # noqa: E402
    _ALLOWED_ISSUE_CODES,
    _ALLOWED_REVIEW_REASONS,
)
from case_memory_agent.organizer_workflow_adapter import (  # noqa: E402
    OrganizerWorkflowIssueCode,
    OrganizerWorkflowStatus,
)


router = APIRouter(tags=["Policy Agent & Category Master"])
logger = logging.getLogger(__name__)

_ORGANIZER_EVIDENCE_AUDIT_ACTION = "ORGANIZER_EVIDENCE_RETRIEVED"
_ORGANIZER_EVIDENCE_AUDIT_SCHEMA = "organizer-evidence-audit-v1"
_ORGANIZER_EVIDENCE_STATUSES = frozenset(
    status.value for status in OrganizerWorkflowStatus
)
_ORGANIZER_WORKFLOW_ISSUE_CODES = frozenset(
    issue.value for issue in OrganizerWorkflowIssueCode
)
_ORGANIZER_SCORE_SEMANTICS = "clamped_cosine_similarity_ranking_only"
_ORGANIZER_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_ORGANIZER_MAX_TEXT_LENGTH = 200


def _is_bounded_text(value: object) -> bool:
    return (
        isinstance(value, str)
        and bool(value.strip())
        and len(value) <= _ORGANIZER_MAX_TEXT_LENGTH
    )


def _sanitize_evidence_issue(
    item: object,
    allowed_codes: frozenset[str],
) -> dict[str, object] | None:
    if not isinstance(item, dict):
        return None
    code = item.get("code")
    if not isinstance(code, str) or code not in allowed_codes:
        return None
    result_index = item.get("result_index")
    return {
        "code": code,
        "result_index": result_index if type(result_index) is int else None,
    }


def _sanitize_evidence_record(record: object) -> dict[str, object] | None:
    if not isinstance(record, dict):
        return None
    record_key = record.get("record_key")
    category_id = record.get("category_id")
    score = record.get("similarity_score")
    review_reasons = record.get("review_reasons")
    if (
        not _is_bounded_text(record_key)
        or not _is_bounded_text(category_id)
        or isinstance(score, bool)
        or not isinstance(score, (int, float))
        or not math.isfinite(score)
        or not 0.0 <= score <= 1.0
        or not isinstance(review_reasons, list)
        or any(
            not isinstance(reason, str) or reason not in _ALLOWED_REVIEW_REASONS
            for reason in review_reasons
        )
    ):
        return None
    return {
        "record_key": record_key,
        "category_id": category_id,
        "similarity_score": score,
        "review_reasons": list(review_reasons),
    }


def _sanitize_organizer_evidence_entry(
    details: object,
    created_at: object,
) -> dict[str, object] | None:
    try:
        payload = json.loads(details) if isinstance(details, str) else None
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    status = payload.get("status")
    if (
        payload.get("schema") != _ORGANIZER_EVIDENCE_AUDIT_SCHEMA
        or status not in _ORGANIZER_EVIDENCE_STATUSES
        or payload.get("advisory_only") is not True
        or payload.get("government_verification_status") != "NOT_PERFORMED"
    ):
        return None
    issues: list[dict[str, object]] = []
    raw_issues = payload.get("issues")
    if raw_issues is not None:
        if not isinstance(raw_issues, list):
            return None
        for item in raw_issues:
            sanitized = _sanitize_evidence_issue(
                item, _ORGANIZER_WORKFLOW_ISSUE_CODES
            )
            if sanitized is None:
                return None
            issues.append(sanitized)
    has_bundle = (
        "dataset_id" in payload
        or "manifest_version" in payload
        or "manifest_sha256" in payload
        or "score_semantics" in payload
        or "records" in payload
        or "evidence_issues" in payload
    )
    dataset_id = manifest_version = manifest_sha256 = score_semantics = None
    records: list[dict[str, object]] = []
    evidence_issues: list[dict[str, object]] = []
    if has_bundle:
        dataset_id = payload.get("dataset_id")
        manifest_version = payload.get("manifest_version")
        manifest_sha256 = payload.get("manifest_sha256")
        score_semantics = payload.get("score_semantics")
        if (
            dataset_id != DATASET_ID
            or not _is_bounded_text(manifest_version)
            or not isinstance(manifest_sha256, str)
            or _ORGANIZER_SHA256_PATTERN.fullmatch(manifest_sha256) is None
            or score_semantics != _ORGANIZER_SCORE_SEMANTICS
        ):
            return None
        raw_records = payload.get("records")
        if not isinstance(raw_records, list):
            return None
        for record in raw_records:
            sanitized_record = _sanitize_evidence_record(record)
            if sanitized_record is None:
                return None
            records.append(sanitized_record)
        raw_evidence_issues = payload.get("evidence_issues")
        if raw_evidence_issues is not None:
            if not isinstance(raw_evidence_issues, list):
                return None
            for item in raw_evidence_issues:
                sanitized = _sanitize_evidence_issue(item, _ALLOWED_ISSUE_CODES)
                if sanitized is None:
                    return None
                evidence_issues.append(sanitized)
    return {
        "status": status,
        "advisory_only": True,
        "government_verification_status": "NOT_PERFORMED",
        "dataset_id": dataset_id,
        "manifest_version": manifest_version,
        "manifest_sha256": manifest_sha256,
        "score_semantics": score_semantics,
        "records": records,
        "issues": issues,
        "evidence_issues": evidence_issues,
        "created_at": (
            created_at.isoformat()
            if hasattr(created_at, "isoformat")
            else created_at
        ),
    }


@router.get(
    "/policy/master/status",
    response_model=CategoryMasterStatusResponse,
    dependencies=[Depends(require_admin)],
)
def policy_master_status(db: Session = Depends(get_db)) -> CategoryMasterStatusResponse:
    """Return active Grievance Category Master availability and metadata."""
    return get_master_status(db, models)


@router.post("/policy/evaluate", response_model=PolicyDecisionOutput)
def policy_evaluate(
    payload: PolicyEvaluationInput,
    _principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> PolicyDecisionOutput:
    """
    Deterministic read-only policy evaluation against official category and directory data.
    Ignores any client-supplied department or SLA assumptions.
    """
    master_entries = get_active_master_entries(db, models)
    directory_rows = (
        db.query(models.DepartmentDirectoryEntry)
        .filter(models.DepartmentDirectoryEntry.is_active.is_(True))
        .order_by(models.DepartmentDirectoryEntry.id.asc())
        .all()
    )
    directory_entries = [
        DepartmentDirectoryPolicyEntry.model_validate(row) for row in directory_rows
    ]
    return evaluate_policy(payload, master_entries, directory_entries)


@router.post(
    "/admin/grievances/{grievance_id}/re-evaluate-policy",
    response_model=PolicyDecisionOutput,
)
def re_evaluate_grievance_policy(
    grievance_id: str,
    principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> PolicyDecisionOutput:
    """Re-evaluate a registered grievance using trusted persisted intake fields."""
    if execution_mode() == JUDGING_MODE:
        raise HTTPException(status_code=404, detail="Not found")

    grievance = (
        db.query(models.Grievance)
        .filter(models.Grievance.grievance_id == grievance_id)
        .with_for_update()
        .first()
    )
    if grievance is None:
        raise HTTPException(status_code=404, detail="Grievance not found")

    payload = PolicyEvaluationInput(
        grievance_id=grievance.grievance_id,
        original_complaint=grievance.complaint_text,
        citizen_category=grievance.citizen_category,
        location=grievance.location,
        is_sensitive=bool(grievance.sensitive),
        citizen_confirmed=True,
        registration_timestamp=grievance.created_at,
    )

    master_entries = get_active_master_entries(db, models)
    directory_rows = (
        db.query(models.DepartmentDirectoryEntry)
        .filter(models.DepartmentDirectoryEntry.is_active.is_(True))
        .order_by(models.DepartmentDirectoryEntry.id.asc())
        .all()
    )
    directory_entries = [
        DepartmentDirectoryPolicyEntry.model_validate(row)
        for row in directory_rows
    ]

    decision = evaluate_policy(payload, master_entries, directory_entries)

    from policy_agent.workflow import _persist_decision_to_grievance

    previous_status = grievance.policy_status
    previous_department_id = grievance.department_id
    previous_district_id = getattr(grievance, "district_id", None)
    previous_assigned_officer = getattr(grievance, "assigned_officer", None)

    try:
        _persist_decision_to_grievance(grievance, decision)

        # Re-evaluation must not erase an already trusted district assignment.
        if (
            previous_district_id is not None
            and getattr(grievance, "district_id", None) is None
        ):
            grievance.district_id = previous_district_id

        decision_requires_review = (
            decision.policy_status != "APPROVED"
            or bool(decision.requires_human_review)
            or bool(getattr(decision, "is_sensitive", False))
            or bool(getattr(decision, "identity_hiding_required", False))
        )
        department_changed_with_assignment = (
            previous_assigned_officer is not None
            and previous_department_id != decision.department_id
        )

        if decision_requires_review or department_changed_with_assignment:
            old_grievance_status = grievance.status
            old_assignment_status = getattr(
                grievance, "officer_assignment_status", None
            )

            grievance.assigned_officer = None
            grievance.officer_assignment_status = (
                "HUMAN_REVIEW_PENDING"
                if decision_requires_review
                else "PENDING_OFFICER_ASSIGNMENT"
            )

            if grievance.status != "Under Review":
                grievance.status = "Under Review"
                db.add(models.StatusHistory(
                    grievance_pk=grievance.id,
                    old_status=old_grievance_status,
                    new_status="Under Review",
                    changed_by="Admin Policy Reevaluation",
                    note=(
                        "Policy reevaluation requires human review."
                        if decision_requires_review
                        else "Department changed; previous officer assignment was cleared."
                    ),
                ))

            db.add(models.AuditLog(
                action="OFFICER_ASSIGNMENT_CLEARED",
                entity_type="grievance",
                entity_id=grievance.grievance_id,
                performed_by=principal.username,
                details=json.dumps({
                    "previous_officer": previous_assigned_officer,
                    "previous_assignment_status": old_assignment_status,
                    "new_assignment_status": grievance.officer_assignment_status,
                    "reason": (
                        "POLICY_REQUIRES_HUMAN_REVIEW"
                        if decision_requires_review
                        else "DEPARTMENT_CHANGED"
                    ),
                }, ensure_ascii=False),
                status="SUCCESS",
            ))

        db.add(models.AuditLog(
            action="POLICY_REEVALUATED",
            entity_type="grievance",
            entity_id=grievance.grievance_id,
            performed_by=principal.username,
            details=json.dumps({
                "previous_policy_status": previous_status,
                "new_policy_status": decision.policy_status,
                "previous_department_id": previous_department_id,
                "new_department_id": decision.department_id,
                "requires_human_review": decision.requires_human_review,
                "reason": "ADMIN_REQUESTED_POLICY_REEVALUATION",
            }, ensure_ascii=False),
            status="SUCCESS",
        ))

        completed_duplicate_statuses = {
            "NO_DUPLICATE_FOUND",
            "POSSIBLE_DUPLICATE",
        }
        duplicate_check_eligible = (
            decision.policy_status == "APPROVED"
            and not bool(decision.requires_human_review)
            and not bool(getattr(decision, "is_sensitive", False))
            and not bool(getattr(decision, "identity_hiding_required", False))
            and not bool(getattr(grievance, "sensitive", False))
            and not bool(getattr(grievance, "identity_hiding_required", False))
            and not bool(getattr(grievance, "requires_human_review", False))
            and getattr(grievance, "duplicate_detection_status", None)
                not in completed_duplicate_statuses
        )

        if duplicate_check_eligible:
            duplicate_result = None
            try:
                with db.begin_nested():
                    duplicate_result = check_duplicate_candidates(
                        db, grievance, models
                    )
            except Exception:
                logger.exception(
                    "Duplicate detection unavailable after policy reevaluation for %s",
                    grievance.grievance_id,
                )
                grievance.duplicate_detection_status = "DUPLICATE_CHECK_UNAVAILABLE"
                duplicate_result = {
                    "status": "DUPLICATE_CHECK_UNAVAILABLE",
                    "candidates": [],
                }

            duplicate_status = (
                duplicate_result.get("status")
                if isinstance(duplicate_result, dict)
                else "DUPLICATE_CHECK_UNAVAILABLE"
            )

            if duplicate_status not in {"NO_DUPLICATE_FOUND", "POSSIBLE_DUPLICATE"}:
                duplicate_status = "DUPLICATE_CHECK_UNAVAILABLE"

            grievance.duplicate_detection_status = duplicate_status

            if duplicate_status != "NO_DUPLICATE_FOUND":
                candidates = (
                    duplicate_result.get("candidates", [])
                    if isinstance(duplicate_result, dict)
                    else []
                )
                candidate_ids = [
                    str(candidate.matched_grievance_id)
                    for candidate in candidates
                    if getattr(candidate, "matched_grievance_id", None)
                ]

                if duplicate_status == "POSSIBLE_DUPLICATE":
                    duplicate_reason = (
                        "Possible related grievance(s) require officer review: "
                        + ", ".join(candidate_ids)
                    )
                    audit_action = "DUPLICATE_REVIEW_REQUIRED"
                    audit_status = "SUCCESS"
                else:
                    duplicate_reason = (
                        "Duplicate detection was unavailable or inconclusive; "
                        "manual review is required."
                    )
                    audit_action = "DUPLICATE_CHECK_UNAVAILABLE"
                    audit_status = "FAILED"

                review_reason = "; ".join(
                    item for item in (
                        getattr(decision, "review_reason", None),
                        duplicate_reason,
                    ) if item
                )
                old_grievance_status = grievance.status
                grievance.status = "Under Review"
                grievance.requires_human_review = True
                grievance.review_reason = review_reason

                if old_grievance_status != "Under Review":
                    db.add(models.StatusHistory(
                        grievance_pk=grievance.id,
                        old_status=old_grievance_status,
                        new_status="Under Review",
                        changed_by="Duplicate Detection Agent",
                        note=review_reason,
                    ))
                db.add(models.AuditLog(
                    action=audit_action,
                    entity_type="grievance",
                    entity_id=grievance.grievance_id,
                    performed_by="Duplicate Detection Agent",
                    details=review_reason,
                    status=audit_status,
                ))

        db.flush()
        db.commit()
    except Exception:
        db.rollback()
        raise

    return decision


@router.get(
    "/policy/decisions/{grievance_id}",
    response_model=PolicyDecisionOutput,
)
def get_policy_decision(
    grievance_id: str,
    principal: AuthenticatedPrincipal = Depends(
        require_roles(AuthRole.ADMIN, AuthRole.DEPARTMENT_OFFICER)
    ),
    db: Session = Depends(get_db),
) -> PolicyDecisionOutput:
    """Retrieve persisted Policy Agent decision for an existing grievance."""
    grievance = get_authorized_grievance(db, grievance_id, principal)

    if not grievance.policy_status:
        return PolicyDecisionOutput(
            policy_status="MASTER_DATA_UNAVAILABLE",
            is_sensitive=bool(grievance.sensitive),
            identity_hiding_required=bool(grievance.identity_hiding_required),
            requires_human_review=bool(grievance.requires_human_review),
            review_reason=grievance.review_reason
            or "No persisted policy decision found for this legacy record.",
            policy_evidence=grievance.policy_evidence or [],
            decided_at=grievance.created_at,
        )

    context = resolve_grievance_display_context(db, grievance)
    if principal.role is AuthRole.DEPARTMENT_OFFICER:
        from policy_agent.engine import mask_sensitive_pii

        return PolicyDecisionOutput(
            policy_status=grievance.policy_status,  # type: ignore[arg-type]
            category_id=grievance.category_id,
            validated_category=grievance.category,
            subcategory=context["subcategory"],  # type: ignore[arg-type]
            department_id=grievance.department_id,
            department_assigned=grievance.department,
            sla_days=grievance.sla_days,
            due_at=grievance.due_at,
            is_sensitive=False,
            identity_hiding_required=False,
            requires_human_review=False,
            policy_evidence=[
                masked
                for item in (grievance.policy_evidence or [])
                if (masked := mask_sensitive_pii(str(item)))
            ],
            decided_at=grievance.policy_decided_at or grievance.created_at,
        )

    department_recommended = None
    directory_verified = any(
        "Department Directory mapping verified" in str(item)
        for item in (grievance.policy_evidence or [])
    )
    jurisdiction_verified = any(
        "matches configured jurisdiction" in str(item).lower()
        or "falls within configured jurisdiction" in str(item).lower()
        or "district-wide jurisdiction" in str(item).lower()
        for item in (grievance.policy_evidence or [])
    )
    if (
        grievance.policy_status == "HUMAN_REVIEW_REQUIRED"
        and grievance.requires_human_review
        and directory_verified
        and jurisdiction_verified
        and grievance.category_id
        and grievance.department_id
    ):
        master_rows = (
            db.query(models.CategoryMasterEntry)
            .filter(
                models.CategoryMasterEntry.category_id == grievance.category_id,
                models.CategoryMasterEntry.is_active.is_(True),
            )
            .order_by(models.CategoryMasterEntry.id.desc())
            .all()
        )
        if (
            len(master_rows) == 1
            and master_rows[0].department_id == grievance.department_id
        ):
            master_row = master_rows[0]
            department_recommended = master_row.department

    return PolicyDecisionOutput(
        policy_status=grievance.policy_status,  # type: ignore[arg-type]
        category_id=grievance.category_id,
        validated_category=grievance.category
        if grievance.category != "Pending Classification"
        else None,
        subcategory=context["subcategory"]  # type: ignore[arg-type]
        if grievance.category != "Pending Classification"
        else None,
        department_id=grievance.department_id,
        department_assigned=grievance.department
        if grievance.department != "Pending Policy Check"
        else None,
        department_recommended=department_recommended,
        sla_days=grievance.sla_days,
        due_at=grievance.due_at,
        is_sensitive=bool(grievance.sensitive),
        identity_hiding_required=bool(grievance.identity_hiding_required),
        requires_human_review=bool(grievance.requires_human_review),
        review_reason=grievance.review_reason,
        policy_evidence=grievance.policy_evidence or [],
        decided_at=grievance.policy_decided_at or grievance.created_at,
    )


@router.post(
    "/admin/grievances/{grievance_id}/complete-review",
    response_model=HumanReviewCompletionResponse,
)
def complete_human_review(
    grievance_id: str,
    request: HumanReviewCompletionRequest,
    principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> HumanReviewCompletionResponse:
    """Explicitly complete a pending review without changing grievance status."""
    if principal.role is not AuthRole.ADMIN:
        raise HTTPException(status_code=403, detail="Insufficient permissions.")

    try:
        grievance = (
            db.query(models.Grievance)
            .filter(models.Grievance.grievance_id == grievance_id)
            .with_for_update()
            .first()
        )
        if grievance is None:
            raise HTTPException(status_code=404, detail="Grievance not found.")
        if not grievance.requires_human_review:
            raise HTTPException(
                status_code=409,
                detail="Grievance has no pending human review.",
            )

        grievance.requires_human_review = False
        db.add(
            models.AuditLog(
                action="HUMAN_REVIEW_COMPLETED",
                entity_type="grievance",
                entity_id=grievance.grievance_id,
                performed_by=principal.username,
                details=f"Human review completed. Note: {request.note}",
                status="SUCCESS",
            )
        )
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Human review completion failed.")
        raise HTTPException(
            status_code=500,
            detail="Unable to complete human review.",
        ) from exc

    return HumanReviewCompletionResponse(
        grievance_id=grievance.grievance_id,
        review_state="COMPLETED",
        status=grievance.status,
    )


@router.get("/admin/grievances/{grievance_id}/organizer-evidence")
def get_grievance_organizer_evidence(
    grievance_id: str,
    _principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Judging-mode-only read of persisted organizer evidence audit snapshots."""
    if execution_mode() != JUDGING_MODE:
        raise HTTPException(status_code=404, detail="Grievance not found.")
    rows = (
        db.query(models.AuditLog)
        .filter(
            models.AuditLog.action == _ORGANIZER_EVIDENCE_AUDIT_ACTION,
            models.AuditLog.entity_type == "grievance",
            models.AuditLog.entity_id == grievance_id,
        )
        .order_by(models.AuditLog.id.asc())
        .all()
    )
    entries = [
        entry
        for row in rows
        if (
            entry := _sanitize_organizer_evidence_entry(
                row.details,
                row.created_at,
            )
        )
        is not None
    ]
    if not entries:
        raise HTTPException(status_code=404, detail="Organizer evidence not found.")
    return {"grievance_id": grievance_id, "entries": entries}


@router.post(
    "/admin/policy/master/validate",
    response_model=CategoryMasterValidationReport,
    dependencies=[Depends(require_admin)],
)
def validate_master_dataset(
    request: CategoryMasterImportRequest,
) -> CategoryMasterValidationReport:
    """Validate CSV or JSON Category Master dataset with configurable field mapping."""
    try:
        _, report = parse_and_validate_dataset(
            raw_content=request.raw_content,
            source_format=request.source_format,
            field_mapping=request.field_mapping,
        )
        return report
    except DatasetImportError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post(
    "/admin/policy/master/import",
    response_model=CategoryMasterImportResponse,
    status_code=201,
    dependencies=[Depends(require_admin)],
)
def import_master_dataset(
    request: CategoryMasterImportRequest,
    principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> CategoryMasterImportResponse:
    """
    Protected administrative endpoint to validate, archive raw content, and reload
    the official Grievance Category Master dataset.
    """
    try:
        trusted_request = request.model_copy(update={"uploaded_by": principal.username})
        return import_category_master(db, trusted_request, models)
    except DatasetImportError as exc:
        db.rollback()
        detail = (
            {"message": str(exc), "report": exc.report.model_dump()}
            if exc.report
            else str(exc)
        )
        raise HTTPException(status_code=400, detail=detail) from exc


@router.get(
    "/admin/grievances",
    response_model=list[
        GrievanceResponse | OfficerGrievanceResponse | CollectorReviewSummary
    ],
)
def admin_list_grievances(
    principal: AuthenticatedPrincipal = Depends(
        require_roles(
            AuthRole.ADMIN,
            AuthRole.DEPARTMENT_OFFICER,
            AuthRole.COLLECTOR,
        )
    ),
    db: Session = Depends(get_db),
):
    """Officer/Admin view returning all grievances with full policy metadata."""
    if principal.role is AuthRole.COLLECTOR:
        if not principal.district_id:
            raise HTTPException(status_code=401, detail="District association is required.")
        rows = (
            db.query(models.Grievance)
            .filter(
                models.Grievance.district_id == principal.district_id,
                models.Grievance.requires_human_review.is_(True),
            )
            .order_by(models.Grievance.created_at.desc())
            .all()
        )
        return [collector_review_response(row) for row in rows]
    if principal.role is AuthRole.DEPARTMENT_OFFICER:
        responses = []
        for row in filter_authorized_department_grievances(db, principal):
            response = officer_grievance_response(row, db=db)
            attach_queue_indicators(db, row, response)
            responses.append(response)
        return responses
    grievances = (
        db.query(models.Grievance)
        .order_by(models.Grievance.created_at.desc())
        .all()
    )
    return [
        _grievance_response_with_priority(
            grievance,
            db=db,
            minimize_sensitive_content=True,
        )
        for grievance in grievances
    ]


@router.get(
    "/admin/grievances/{grievance_id}",
    response_model=GrievanceDetailResponse
    | OfficerGrievanceDetailResponse
    | CollectorReviewSummary,
)
def admin_get_grievance(
    grievance_id: str,
    principal: AuthenticatedPrincipal = Depends(
        require_roles(
            AuthRole.ADMIN,
            AuthRole.DEPARTMENT_OFFICER,
            AuthRole.COLLECTOR,
        )
    ),
    db: Session = Depends(get_db),
):
    """Officer/Admin detail view returning unmasked grievance and policy metadata."""
    if principal.role is AuthRole.COLLECTOR:
        if not principal.district_id:
            raise HTTPException(status_code=401, detail="District association is required.")
        grievance = (
            db.query(models.Grievance)
            .filter(
                models.Grievance.grievance_id == grievance_id,
                models.Grievance.district_id == principal.district_id,
                models.Grievance.requires_human_review.is_(True),
            )
            .first()
        )
        if grievance is None:
            raise HTTPException(status_code=404, detail="Grievance not found")
        return collector_review_response(grievance)
    grievance = get_authorized_grievance(db, grievance_id, principal)
    if principal.role is AuthRole.DEPARTMENT_OFFICER:
        response = officer_grievance_detail_response(grievance, db=db)
        attach_queue_indicators(db, grievance, response)
        return response
    response = _grievance_response_with_priority(grievance, db=db)
    return GrievanceDetailResponse.model_validate(
        {
            **response.model_dump(),
            "ai_intake_assessment": grievance.ai_intake_assessment,
        }
    )


def _grievance_response_with_priority(
    grievance: models.Grievance,
    *,
    db: Session | None = None,
    minimize_sensitive_content: bool = False,
) -> GrievanceResponse:
    response = GrievanceResponse.model_validate(grievance)
    context = resolve_grievance_display_context(db, grievance)
    updates: dict[str, object] = {
        "subcategory": context["subcategory"],
        "routing_classification": context["routing_classification"],
        "evaluation_jurisdiction": context["evaluation_jurisdiction"],
        "sla_label": context["sla_label"],
        "sla_status": get_current_sla_status(grievance),
        "escalation_tier": (
            get_escalation_tier(db, grievance) if db is not None else None
        ),
    }
    if response.priority_assessment is None:
        updates["priority_assessment"] = PriorityAssessment.model_validate(
            assess_priority(
                reported_severity=None,
                reported_urgency=None,
                reported_affected_population=None,
            )
        )
    response = response.model_copy(update=updates)
    if minimize_sensitive_content:
        return minimize_sensitive_grievance_list_response(grievance, response)
    return response
