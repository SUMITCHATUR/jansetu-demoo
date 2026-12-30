"""Extension 03: Task router for multi-department workflow APIs.

Provides endpoints for:
- Listing tasks for a grievance (admin, collector, officer scoped)
- Creating task decomposition (admin only, explicit config rules)
- Getting task details with hand-off history
- Updating task status
- Handing off tasks between departments with loop detection and escalation
- Officer's authorized task queue
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

import models
import schemas
from auth import (
    AuthenticatedPrincipal,
    AuthRole,
    get_current_principal,
    require_admin,
)
from database import get_db
from task_dependencies import (
    TASK_STATUS_COMPLETED,
    attempt_handoff,
    check_all_tasks_completed,
    get_task_prerequisites,
    resolve_task_dependencies,
    unblock_dependent_tasks,
)

import sys
from pathlib import Path

_AI_AGENTS_DIR = Path(__file__).resolve().parent.parent / "ai-agents"
if str(_AI_AGENTS_DIR) not in sys.path:
    sys.path.insert(0, str(_AI_AGENTS_DIR))
from injection_screen import screen_text  # E02 injection screening

logger = logging.getLogger("dragon_breath.task_router")

router = APIRouter()


# ---------------------------------------------------------------------------
# Serialization helpers
# ---------------------------------------------------------------------------

def _serialize_task(task: models.DepartmentTask, db: Session) -> schemas.DepartmentTaskResponse:
    """Serialize a DepartmentTask to response schema, including multi-prerequisites."""
    prereq_ids = get_task_prerequisites(db, task.task_id)
    return schemas.DepartmentTaskResponse(
        task_id=task.task_id,
        grievance_id=task.grievance_id,
        department_id=task.department_id,
        department_name=task.department_name,
        category_id=task.category_id,
        category_name=task.category_name,
        status=task.status,
        assigned_officer=task.assigned_officer,
        officer_assignment_status=task.officer_assignment_status,
        deadline=task.deadline,
        created_at=task.created_at,
        completed_at=task.completed_at,
        dependency_key=task.dependency_key,
        prerequisite_task_ids=prereq_ids,
        hand_off_count=task.hand_off_count,
        is_primary=task.is_primary,
    )


def _serialize_task_detail(
    task: models.DepartmentTask,
    db: Session,
) -> schemas.DepartmentTaskDetailResponse:
    """Serialize a DepartmentTask to detailed response including hand-off history."""
    prereq_ids = get_task_prerequisites(db, task.task_id)
    handoffs = (
        db.query(models.TaskHandoff)
        .filter(models.TaskHandoff.task_id == task.task_id)
        .order_by(models.TaskHandoff.hand_offed_at)
        .all()
    )
    handoff_history = [
        schemas.TaskHandoffHistoryEntry(
            from_department_id=h.from_department_id,
            from_department_name=h.from_department_name,
            to_department_id=h.to_department_id,
            to_department_name=h.to_department_name,
            hand_off_reason=h.hand_off_reason,
            performed_by=h.performed_by,
            hand_offed_at=h.hand_offed_at,
        )
        for h in handoffs
    ]
    return schemas.DepartmentTaskDetailResponse(
        task_id=task.task_id,
        grievance_id=task.grievance_id,
        department_id=task.department_id,
        department_name=task.department_name,
        category_id=task.category_id,
        category_name=task.category_name,
        status=task.status,
        assigned_officer=task.assigned_officer,
        officer_assignment_status=task.officer_assignment_status,
        deadline=task.deadline,
        created_at=task.created_at,
        completed_at=task.completed_at,
        dependency_key=task.dependency_key,
        prerequisite_task_ids=prereq_ids,
        hand_off_count=task.hand_off_count,
        is_primary=task.is_primary,
        handoff_history=handoff_history,
    )


# ---------------------------------------------------------------------------
# Authorization & Security helpers
# ---------------------------------------------------------------------------

def _check_human_review_clearance(
    db: Session,
    grievance_id: str,
    current_user: AuthenticatedPrincipal,
    operation: str,
) -> None:
    """Block task mutations until the explicit human-review workflow is complete.

    E01 Integration: No role, including ADMIN, may create, update, or hand off
    tasks while the linked grievance requires human review. The existing
    admin-only complete-review endpoint is the explicit, auditable clearance
    workflow; read-only task inspection remains available to admins.

    Args:
        db: Database session
        grievance_id: Grievance ID to check
        current_user: Authenticated principal (kept for call-site context/auditing)
        operation: Operation name for error message

    Raises:
        HTTPException: 404 if grievance is missing; 403 if human review is pending
    """
    grievance = (
        db.query(models.Grievance)
        .filter(models.Grievance.grievance_id == grievance_id)
        .first()
    )
    if not grievance:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Grievance not found",
        )

    if grievance.requires_human_review:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                f"Task operation '{operation}' blocked: grievance requires human review clearance. "
                "An authorized admin must complete the explicit, auditable human-review workflow "
                "before task operations can proceed."
            ),
        )


def _get_authorized_task(
    db: Session,
    task_id: str,
    current_user: AuthenticatedPrincipal,
) -> models.DepartmentTask:
    """Get a task with role-based authorization checks.

    - Admin: global access
    - Department officer: only tasks in their own department
    - Collector: tasks in their district
    """
    task = (
        db.query(models.DepartmentTask)
        .filter(models.DepartmentTask.task_id == task_id)
        .first()
    )
    if not task:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")

    if current_user.role == AuthRole.ADMIN:
        return task

    if current_user.role == AuthRole.DEPARTMENT_OFFICER:
        if task.department_id != current_user.department_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Task not found or not authorized for your department",
            )
        return task

    if current_user.role == AuthRole.COLLECTOR:
        grievance = (
            db.query(models.Grievance)
            .filter(models.Grievance.grievance_id == task.grievance_id)
            .first()
        )
        if not grievance or grievance.district_id != current_user.district_id:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Task not found or not in your district",
            )
        return task

    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient permissions")


# ---------------------------------------------------------------------------
# Admin endpoints
# ---------------------------------------------------------------------------

@router.get("/admin/grievances/{grievance_id}/tasks", response_model=schemas.TaskListResponse)
def list_grievance_tasks(
    grievance_id: str,
    db: Session = Depends(get_db),
    current_user: AuthenticatedPrincipal = Depends(require_admin),
) -> schemas.TaskListResponse:
    """List all tasks for a grievance (admin only)."""
    grievance = (
        db.query(models.Grievance)
        .filter(models.Grievance.grievance_id == grievance_id)
        .first()
    )
    if not grievance:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Grievance not found")

    tasks = (
        db.query(models.DepartmentTask)
        .filter(models.DepartmentTask.grievance_id == grievance_id)
        .order_by(models.DepartmentTask.created_at)
        .all()
    )

    return schemas.TaskListResponse(
        tasks=[_serialize_task(t, db) for t in tasks],
        total_count=len(tasks),
        grievance_task_mode=grievance.task_mode,
    )


@router.post("/admin/grievances/{grievance_id}/tasks", response_model=schemas.TaskListResponse)
def decompose_grievance_into_tasks(
    grievance_id: str,
    db: Session = Depends(get_db),
    current_user: AuthenticatedPrincipal = Depends(require_admin),
) -> schemas.TaskListResponse:
    """Decompose a grievance into multiple department tasks (admin only).

    Only categories with explicitly configured TaskDependencyRule records
    can be decomposed. AI inference is not used.
    """
    grievance = (
        db.query(models.Grievance)
        .filter(models.Grievance.grievance_id == grievance_id)
        .first()
    )
    if not grievance:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Grievance not found")

    _check_human_review_clearance(
        db, grievance.grievance_id, current_user, "create_tasks"
    )

    if grievance.task_mode != "SINGLE":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Grievance is already in MULTI_TASK mode",
        )

    tasks = resolve_task_dependencies(db, grievance)

    if not tasks:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No dependency rules found for this category",
        )

    db.commit()

    return schemas.TaskListResponse(
        tasks=[_serialize_task(t, db) for t in tasks],
        total_count=len(tasks),
        grievance_task_mode=grievance.task_mode,
    )


@router.get("/admin/tasks/{task_id}", response_model=schemas.DepartmentTaskDetailResponse)
def get_task_details(
    task_id: str,
    db: Session = Depends(get_db),
    current_user: AuthenticatedPrincipal = Depends(require_admin),
) -> schemas.DepartmentTaskDetailResponse:
    """Get task details including hand-off history (admin)."""
    task = (
        db.query(models.DepartmentTask)
        .filter(models.DepartmentTask.task_id == task_id)
        .first()
    )
    if not task:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")

    return _serialize_task_detail(task, db)


@router.patch("/admin/tasks/{task_id}/status", response_model=schemas.DepartmentTaskResponse)
def update_task_status_admin(
    task_id: str,
    request: schemas.TaskStatusUpdateRequest,
    db: Session = Depends(get_db),
    current_user: AuthenticatedPrincipal = Depends(require_admin),
) -> schemas.DepartmentTaskResponse:
    """Update task status (admin)."""
    task = (
        db.query(models.DepartmentTask)
        .filter(models.DepartmentTask.task_id == task_id)
        .first()
    )
    if not task:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")

    _check_human_review_clearance(
        db, task.grievance_id, current_user, "update_task_status"
    )

    old_status = task.status
    task.status = request.new_status

    if request.new_status == TASK_STATUS_COMPLETED and old_status != TASK_STATUS_COMPLETED:
        task.completed_at = datetime.now(timezone.utc)
        unblocked = unblock_dependent_tasks(db, task)
        if unblocked:
            logger.info(
                "Unblocked %d dependent tasks after %s completed", len(unblocked), task_id
            )

    db.add(
        models.AuditLog(
            action="TASK_STATUS_UPDATED",
            entity_type="task",
            entity_id=task_id,
            performed_by=current_user.username,
            details=(
                f"Status changed from {old_status} to {request.new_status}. "
                f"Note: {request.note or 'None'}"
            ),
            status="SUCCESS",
        )
    )

    db.commit()
    db.refresh(task)
    return _serialize_task(task, db)


@router.post("/admin/tasks/{task_id}/handoff", response_model=schemas.TaskHandoffResponse)
def handoff_task_admin(
    task_id: str,
    request: schemas.TaskHandoffRequest,
    db: Session = Depends(get_db),
    current_user: AuthenticatedPrincipal = Depends(require_admin),
) -> schemas.TaskHandoffResponse:
    """Hand off a task to another department (admin).

    Performs loop detection and repeated hand-off threshold checks.
    Escalates to D020 if loops or threshold violations are detected.
    E02 injection screening applied to hand-off reason.
    """
    task = (
        db.query(models.DepartmentTask)
        .filter(models.DepartmentTask.task_id == task_id)
        .first()
    )
    if not task:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")

    _check_human_review_clearance(
        db, task.grievance_id, current_user, "handoff_task"
    )

    # E02 injection screening
    reason_check = screen_text(request.reason)
    if reason_check.severity == "high":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Hand-off reason contains unsafe content",
        )

    success, message, new_task = attempt_handoff(
        db=db,
        task=task,
        to_department_id=request.to_department_id,
        to_department_name=request.to_department_name,
        reason=request.reason,
        performed_by=current_user.username,
        models_module=models,
    )

    db.commit()

    new_task_id = new_task.task_id if new_task and success else None
    coord_task_id = (
        new_task.task_id
        if new_task and not success and new_task.department_id == "D020"
        else None
    )

    return schemas.TaskHandoffResponse(
        success=success,
        message=message,
        hand_off_count=task.hand_off_count if success else None,
        new_task_id=new_task_id,
        coordination_task_id=coord_task_id,
    )


# ---------------------------------------------------------------------------
# Officer endpoints
# ---------------------------------------------------------------------------

@router.get("/officer/tasks/queue", response_model=schemas.TaskListResponse)
def get_officer_task_queue(
    db: Session = Depends(get_db),
    current_user: AuthenticatedPrincipal = Depends(get_current_principal),
) -> schemas.TaskListResponse:
    """Get authorized task queue for the authenticated department officer.

    Returns all active (non-terminal) tasks assigned to the officer's department,
    excluding tasks for grievances that require human review.
    """
    if current_user.role != AuthRole.DEPARTMENT_OFFICER:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Department officer only"
        )

    # Get all department tasks, then filter out human-review-required grievances
    tasks = (
        db.query(models.DepartmentTask)
        .join(models.Grievance, models.DepartmentTask.grievance_id == models.Grievance.grievance_id)
        .filter(
            models.DepartmentTask.department_id == current_user.department_id,
            models.DepartmentTask.status.notin_(["HANDED_OFF", "ESCALATED"]),
            models.Grievance.requires_human_review == False,  # E01 integration: exclude flagged cases
        )
        .order_by(models.DepartmentTask.created_at)
        .all()
    )

    return schemas.TaskListResponse(
        tasks=[_serialize_task(t, db) for t in tasks],
        total_count=len(tasks),
        grievance_task_mode="MULTI_TASK",
    )


@router.get("/officer/tasks/{task_id}", response_model=schemas.DepartmentTaskDetailResponse)
def get_officer_task(
    task_id: str,
    db: Session = Depends(get_db),
    current_user: AuthenticatedPrincipal = Depends(get_current_principal),
) -> schemas.DepartmentTaskDetailResponse:
    """Get task details for authorized department officer."""
    if current_user.role != AuthRole.DEPARTMENT_OFFICER:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Department officer only"
        )

    task = _get_authorized_task(db, task_id, current_user)
    
    # E01 integration: block officer access to tasks for human-review-required grievances
    _check_human_review_clearance(db, task.grievance_id, current_user, "view_task")
    
    return _serialize_task_detail(task, db)


@router.patch("/officer/tasks/{task_id}/status", response_model=schemas.DepartmentTaskResponse)
def update_officer_task_status(
    task_id: str,
    request: schemas.TaskStatusUpdateRequest,
    db: Session = Depends(get_db),
    current_user: AuthenticatedPrincipal = Depends(get_current_principal),
) -> schemas.DepartmentTaskResponse:
    """Update task status for authorized department officer."""
    if current_user.role != AuthRole.DEPARTMENT_OFFICER:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Department officer only"
        )

    task = _get_authorized_task(db, task_id, current_user)
    
    # E01 integration: block officer updates on tasks for human-review-required grievances
    _check_human_review_clearance(db, task.grievance_id, current_user, "update_task_status")

    old_status = task.status
    task.status = request.new_status

    if request.new_status == TASK_STATUS_COMPLETED and old_status != TASK_STATUS_COMPLETED:
        task.completed_at = datetime.now(timezone.utc)
        unblocked = unblock_dependent_tasks(db, task)
        if unblocked:
            logger.info(
                "Unblocked %d dependent tasks after %s completed", len(unblocked), task_id
            )

    db.add(
        models.AuditLog(
            action="TASK_STATUS_UPDATED",
            entity_type="task",
            entity_id=task_id,
            performed_by=current_user.username,
            details=(
                f"Status changed from {old_status} to {request.new_status}. "
                f"Note: {request.note or 'None'}"
            ),
            status="SUCCESS",
        )
    )

    db.commit()
    db.refresh(task)
    return _serialize_task(task, db)


@router.post("/officer/tasks/{task_id}/handoff", response_model=schemas.TaskHandoffResponse)
def handoff_officer_task(
    task_id: str,
    request: schemas.TaskHandoffRequest,
    db: Session = Depends(get_db),
    current_user: AuthenticatedPrincipal = Depends(get_current_principal),
) -> schemas.TaskHandoffResponse:
    """Hand off a task to another department (officer with authorization).

    Performs loop detection and repeated hand-off threshold checks.
    Escalates to D020 if loops or threshold violations are detected.
    E02 injection screening applied to hand-off reason.
    """
    if current_user.role != AuthRole.DEPARTMENT_OFFICER:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Department officer only"
        )

    task = _get_authorized_task(db, task_id, current_user)
    
    # E01 integration: block officer handoffs on tasks for human-review-required grievances
    _check_human_review_clearance(db, task.grievance_id, current_user, "handoff_task")

    # E02 injection screening
    reason_check = screen_text(request.reason)
    if reason_check.severity == "high":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Hand-off reason contains unsafe content",
        )

    success, message, new_task = attempt_handoff(
        db=db,
        task=task,
        to_department_id=request.to_department_id,
        to_department_name=request.to_department_name,
        reason=request.reason,
        performed_by=current_user.username,
        models_module=models,
    )

    db.commit()

    new_task_id = new_task.task_id if new_task and success else None
    coord_task_id = (
        new_task.task_id
        if new_task and not success and new_task.department_id == "D020"
        else None
    )

    return schemas.TaskHandoffResponse(
        success=success,
        message=message,
        hand_off_count=task.hand_off_count if success else None,
        new_task_id=new_task_id,
        coordination_task_id=coord_task_id,
    )
