from datetime import datetime, timezone
import os
from pathlib import Path
import sys
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import ValidationError
from sqlalchemy.orm import Session

import models
from auth import AuthenticatedPrincipal, require_admin
from database import get_db
from environment import is_demo_mode
from execution_modes import JUDGING_MODE, execution_mode

_AI_AGENTS_DIR = Path(__file__).resolve().parent.parent / "ai-agents"
if str(_AI_AGENTS_DIR) not in sys.path:
    sys.path.insert(0, str(_AI_AGENTS_DIR))

from action_agent.executor import (  # noqa: E402
    DirectoryImportError,
    get_action_executor,
    import_department_directory,
)
from action_agent.tools import process_local_mock_webhook  # noqa: E402
from action_agent.schemas import (  # noqa: E402
    ActionExecutionSummary,
    ActionOverviewResponse,
    ActionRunReport,
    DepartmentDirectoryImportRequest,
    DepartmentDirectoryImportResponse,
    DepartmentDirectoryItem,
    GrievanceActionsResponse,
    NotificationSummary,
)
from policy_agent.schemas import PolicyDecisionOutput  # noqa: E402


router = APIRouter(tags=["Action Agent & Department Directory"])


@router.get("/admin/grievances/{grievance_id}/actions", response_model=GrievanceActionsResponse)
def get_grievance_actions(
    grievance_id: str,
    _principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> GrievanceActionsResponse:
    """Return Action Agent execution history and notification events for a grievance."""
    grievance = (
        db.query(models.Grievance)
        .filter(models.Grievance.grievance_id == grievance_id)
        .first()
    )
    if not grievance:
        raise HTTPException(status_code=404, detail="Grievance not found")

    actions = (
        db.query(models.ActionExecution)
        .filter(models.ActionExecution.grievance_id == grievance_id)
        .order_by(models.ActionExecution.id.asc())
        .all()
    )
    notifications = (
        db.query(models.Notification)
        .filter(models.Notification.grievance_id == grievance_id)
        .order_by(models.Notification.id.asc())
        .all()
    )
    failed_count = sum(1 for a in actions if a.status == "FAILED")

    return GrievanceActionsResponse(
        grievance_id=grievance.grievance_id,
        department=grievance.department,
        assigned_officer=grievance.assigned_officer,
        officer_assignment_status=grievance.officer_assignment_status,
        actions=[ActionExecutionSummary.model_validate(a) for a in actions],
        notifications=[NotificationSummary.model_validate(n) for n in notifications],
        failed_count=failed_count,
    )


@router.get("/admin/actions/overview", response_model=ActionOverviewResponse)
def get_actions_overview(
    _principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ActionOverviewResponse:
    """Return real database counts and recent Action Agent / Notification records."""
    total_actions = db.query(models.ActionExecution).count()
    failed_actions_count = (
        db.query(models.ActionExecution)
        .filter(models.ActionExecution.status == "FAILED")
        .count()
    )
    pending_officer_count = (
        db.query(models.Grievance)
        .filter(models.Grievance.officer_assignment_status == "PENDING_OFFICER_ASSIGNMENT")
        .count()
    )
    human_review_pending_count = (
        db.query(models.Grievance)
        .filter(models.Grievance.officer_assignment_status == "HUMAN_REVIEW_PENDING")
        .count()
    )
    total_notifications_count = db.query(models.Notification).count()
    directory_entries_count = (
        db.query(models.DepartmentDirectoryEntry)
        .filter(models.DepartmentDirectoryEntry.is_active.is_(True))
        .count()
    )

    recent_actions = (
        db.query(models.ActionExecution)
        .order_by(models.ActionExecution.updated_at.desc(), models.ActionExecution.id.desc())
        .limit(25)
        .all()
    )
    failed_actions = (
        db.query(models.ActionExecution)
        .filter(models.ActionExecution.status == "FAILED")
        .order_by(models.ActionExecution.updated_at.desc())
        .limit(25)
        .all()
    )
    recent_notifications = (
        db.query(models.Notification)
        .order_by(models.Notification.created_at.desc(), models.Notification.id.desc())
        .limit(25)
        .all()
    )

    return ActionOverviewResponse(
        total_actions=total_actions,
        failed_actions_count=failed_actions_count,
        pending_officer_assignments_count=pending_officer_count,
        human_review_pending_count=human_review_pending_count,
        total_notifications_count=total_notifications_count,
        directory_entries_count=directory_entries_count,
        recent_actions=[ActionExecutionSummary.model_validate(a) for a in recent_actions],
        failed_actions=[ActionExecutionSummary.model_validate(a) for a in failed_actions],
        recent_notifications=[
            NotificationSummary.model_validate(n) for n in recent_notifications
        ],
    )


@router.get("/admin/directory", response_model=list[DepartmentDirectoryItem])
def list_department_directory(
    _principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> list[DepartmentDirectoryItem]:
    """List active Department Directory officers."""
    rows = (
        db.query(models.DepartmentDirectoryEntry)
        .filter(models.DepartmentDirectoryEntry.is_active.is_(True))
        .order_by(models.DepartmentDirectoryEntry.department.asc())
        .all()
    )
    return [DepartmentDirectoryItem.model_validate(r) for r in rows]


@router.post(
    "/admin/directory/import",
    response_model=DepartmentDirectoryImportResponse,
    status_code=201,
)
def import_directory_endpoint(
    request: DepartmentDirectoryImportRequest,
    principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> DepartmentDirectoryImportResponse:
    """Protected administrative endpoint to import/reload Department Directory entries."""
    try:
        trusted_request = request.model_copy(update={"uploaded_by": principal.username})
        return import_department_directory(db, trusted_request, models)
    except DirectoryImportError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post(
    "/admin/grievances/{grievance_id}/actions/retry",
    response_model=ActionRunReport,
)
def retry_grievance_actions(
    grievance_id: str,
    principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ActionRunReport:
    """
    Protected administrative endpoint to idempotently retry failed/pending Action Agent steps
    for a grievance based on its persisted Policy Agent decision.
    """
    grievance = (
        db.query(models.Grievance)
        .filter(models.Grievance.grievance_id == grievance_id)
        .first()
    )
    if not grievance:
        raise HTTPException(status_code=404, detail="Grievance not found")

    decision = PolicyDecisionOutput(
        policy_status=(grievance.policy_status or "MASTER_DATA_UNAVAILABLE"),  # type: ignore[arg-type]
        category_id=grievance.category_id,
        validated_category=(
            grievance.category if grievance.category != "Pending Classification" else None
        ),
        department_id=grievance.department_id,
        department_assigned=(
            grievance.department if grievance.department != "Pending Policy Check" else None
        ),
        sla_days=grievance.sla_days,
        due_at=grievance.due_at,
        is_sensitive=bool(grievance.sensitive),
        identity_hiding_required=bool(grievance.identity_hiding_required),
        requires_human_review=bool(grievance.requires_human_review),
        review_reason=grievance.review_reason,
        policy_evidence=grievance.policy_evidence or [],
        decided_at=grievance.policy_decided_at or datetime.now(timezone.utc),
    )

    report = get_action_executor().execute_for_decision(
        db=db,
        grievance=grievance,
        decision=decision,
        models_module=models,
        actor="AI_SYSTEM",
    )
    db.add(
        models.AuditLog(
            action="ACTION_RETRY_REQUESTED",
            entity_type="grievance",
            entity_id=grievance_id,
            performed_by=principal.username,
            details="Administrative retry requested for Action Agent execution.",
            status="SUCCESS",
        )
    )
    db.commit()
    return report


@router.post("/admin/mock-webhook")
def receive_demo_mock_webhook(
    payload: dict[str, Any],
    _principal: AuthenticatedPrincipal = Depends(require_admin),
) -> dict[str, Any]:
    """Local demo-only mock webhook receiver for loopback verification."""
    mock_enabled = os.getenv("ACTION_MOCK_WEBHOOK_ENABLED", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }
    if not is_demo_mode() or execution_mode() == JUDGING_MODE or not mock_enabled:
        raise HTTPException(status_code=404, detail="Mock webhook receiver is unavailable.")
    try:
        return process_local_mock_webhook(payload)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=exc.errors()[0]["msg"]) from exc
