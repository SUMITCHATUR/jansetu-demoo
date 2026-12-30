"""Extension 03: Task dependency engine, hand-off loop detection, and escalation.

Provides:
- Task creation and linking to grievances
- Multi-prerequisite dependency resolution from TaskDependencyRule (explicit config only)
- Hand-off loop detection (A -> B -> A, A -> B -> C -> A)
- Repeated hand-off threshold escalation to D020
- Idempotent operations with proper AuditLog and Notification events
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy.orm import Session

import models

logger = logging.getLogger("dragon_breath.task_dependencies")

# Task status constants
TASK_STATUS_PENDING = "PENDING"
TASK_STATUS_ASSIGNED = "ASSIGNED"
TASK_STATUS_IN_PROGRESS = "IN_PROGRESS"
TASK_STATUS_BLOCKED = "BLOCKED"
TASK_STATUS_COMPLETED = "COMPLETED"
TASK_STATUS_HANDED_OFF = "HANDED_OFF"
TASK_STATUS_ESCALATED = "ESCALATED"

# Coordination department for escalation
COORDINATION_DEPARTMENT_ID = "D020"
COORDINATION_DEPARTMENT_NAME = "District Grievance Coordination Cell"

# Hand-off threshold (configurable via env in production)
DEFAULT_HANDOFF_THRESHOLD = 2

# Statuses that mean a task is still open/blocking grievance closure
_INCOMPLETE_STATUSES = frozenset({
    TASK_STATUS_PENDING,
    TASK_STATUS_ASSIGNED,
    TASK_STATUS_IN_PROGRESS,
    TASK_STATUS_BLOCKED,
})


def _get_handoff_threshold() -> int:
    """Get the repeated hand-off threshold from environment or default."""
    import os
    try:
        return max(1, min(10, int(os.getenv("TASK_HANDOFF_THRESHOLD", str(DEFAULT_HANDOFF_THRESHOLD)))))
    except ValueError:
        return DEFAULT_HANDOFF_THRESHOLD


def generate_task_id() -> str:
    """Generate a unique task identifier."""
    return f"TASK-{uuid4().hex[:8].upper()}"


def generate_handoff_idempotency_key(
    task_id: str,
    from_department_id: str | None,
    to_department_id: str | None,
    sequence: int,
) -> str:
    """Generate a deterministic idempotency key for a hand-off attempt."""
    parts = [task_id, from_department_id or "NULL", to_department_id or "NULL", str(sequence)]
    return f"handoff:{':'.join(parts)}"


# ---------------------------------------------------------------------------
# Multi-prerequisite management
# ---------------------------------------------------------------------------

def get_task_prerequisites(db: Session, task_id: str) -> list[str]:
    """Return ordered list of prerequisite task_ids for a given task."""
    rows = (
        db.query(models.TaskPrerequisite)
        .filter(models.TaskPrerequisite.task_id == task_id)
        .order_by(models.TaskPrerequisite.id)
        .all()
    )
    return [r.prerequisite_task_id for r in rows]


def add_task_prerequisites(
    db: Session,
    task_id: str,
    prerequisite_task_ids: list[str],
    models_module: Any = models,
) -> None:
    """Add prerequisite records for a task; also backfills dependency_key for compat."""
    for prereq_id in prerequisite_task_ids:
        existing = (
            db.query(models_module.TaskPrerequisite)
            .filter(
                models_module.TaskPrerequisite.task_id == task_id,
                models_module.TaskPrerequisite.prerequisite_task_id == prereq_id,
            )
            .first()
        )
        if existing is None:
            db.add(
                models_module.TaskPrerequisite(
                    task_id=task_id,
                    prerequisite_task_id=prereq_id,
                )
            )
    # Backfill dependency_key (first prerequisite for backward compat)
    task = (
        db.query(models_module.DepartmentTask)
        .filter(models_module.DepartmentTask.task_id == task_id)
        .first()
    )
    if task is not None and prerequisite_task_ids:
        task.dependency_key = prerequisite_task_ids[0]
    db.flush()


def check_all_prerequisites_completed(db: Session, task_id: str) -> bool:
    """Check if ALL prerequisites for a given task are COMPLETED.

    Returns True if the task has no prerequisites (independent task).
    """
    prereq_ids = get_task_prerequisites(db, task_id)
    if not prereq_ids:
        # Also check legacy dependency_key for backward compat
        task = (
            db.query(models.DepartmentTask)
            .filter(models.DepartmentTask.task_id == task_id)
            .first()
        )
        if task is not None and task.dependency_key:
            prereq = (
                db.query(models.DepartmentTask)
                .filter(models.DepartmentTask.task_id == task.dependency_key)
                .first()
            )
            if prereq is None or prereq.status != TASK_STATUS_COMPLETED:
                return False
        return True

    for prereq_id in prereq_ids:
        prereq = (
            db.query(models.DepartmentTask)
            .filter(models.DepartmentTask.task_id == prereq_id)
            .first()
        )
        if prereq is None or prereq.status != TASK_STATUS_COMPLETED:
            return False
    return True


# ---------------------------------------------------------------------------
# Dependency cycle detection (for proposed rule sets before saving)
# ---------------------------------------------------------------------------

def detect_dependency_cycle(rules: list[dict]) -> bool:
    """Detect cycles in a proposed set of dependency rules before saving.

    Args:
        rules: list of dicts, each with:
            - step_order (int)
            - prerequisite_step_orders (list[int])

    Returns True if a cycle is detected, False if the graph is acyclic.
    """
    # Build adjacency: step -> list[prerequisite steps it depends on]
    graph: dict[int, list[int]] = {}
    for rule in rules:
        step = rule["step_order"]
        prereqs = rule.get("prerequisite_step_orders") or []
        graph[step] = list(prereqs)

    # Three-color DFS cycle detection
    WHITE, GRAY, BLACK = 0, 1, 2
    color: dict[int, int] = {step: WHITE for step in graph}

    def dfs(node: int) -> bool:
        color[node] = GRAY
        for neighbor in graph.get(node, []):
            if color.get(neighbor, WHITE) == GRAY:
                return True  # back-edge -> cycle
            if color.get(neighbor, WHITE) == WHITE:
                if dfs(neighbor):
                    return True
        color[node] = BLACK
        return False

    for step in list(graph.keys()):
        if color[step] == WHITE:
            if dfs(step):
                return True
    return False


# ---------------------------------------------------------------------------
# Hand-off loop detection (for hand-off graph across tasks)
# ---------------------------------------------------------------------------

def detect_handoff_loop(
    db: Session,
    grievance_id: str,
    from_department_id: str | None,
    to_department_id: str | None,
) -> tuple[bool, list[str]]:
    """Detect if a hand-off would create a loop in the hand-off graph.

    Builds the directed graph from all existing TaskHandoff records for the
    grievance, adds the proposed edge, then checks for cycles using DFS.

    Returns:
        (is_loop, path_description)
        path_description: list of department IDs forming the cycle
    """
    rows = (
        db.query(
            models.TaskHandoff.from_department_id,
            models.TaskHandoff.to_department_id,
        )
        .join(models.DepartmentTask, models.TaskHandoff.task_id == models.DepartmentTask.task_id)
        .filter(models.DepartmentTask.grievance_id == grievance_id)
        .all()
    )

    # Build adjacency list: from -> list[to]
    graph: dict[str, list[str]] = {}
    for from_dept, to_dept in rows:
        if from_dept and to_dept:
            graph.setdefault(from_dept, []).append(to_dept)

    from_dept = from_department_id or "UNKNOWN"
    to_dept = to_department_id or "UNKNOWN"

    # Add the proposed edge temporarily
    temp_graph = {k: list(v) for k, v in graph.items()}
    temp_graph.setdefault(from_dept, []).append(to_dept)

    def dfs(
        node: str,
        visited: set[str],
        rec_stack: set[str],
        path: list[str],
    ) -> list[str] | None:
        visited.add(node)
        rec_stack.add(node)
        path.append(node)

        for neighbor in temp_graph.get(node, []):
            if neighbor not in visited:
                cycle = dfs(neighbor, visited, rec_stack, path)
                if cycle:
                    return cycle
            elif neighbor in rec_stack:
                # Back-edge: extract cycle path
                cycle_start = path.index(neighbor)
                return path[cycle_start:] + [neighbor]

        path.pop()
        rec_stack.remove(node)
        return None

    cycle = dfs(from_dept, set(), set(), [])
    if cycle:
        return True, cycle
    return False, []


def count_repeated_handoffs(
    db: Session,
    task_id: str,
    from_department_id: str | None,
    to_department_id: str | None,
) -> int:
    """Count existing hand-offs between the same department pair for this task."""
    return (
        db.query(models.TaskHandoff)
        .filter(
            models.TaskHandoff.task_id == task_id,
            models.TaskHandoff.from_department_id == from_department_id,
            models.TaskHandoff.to_department_id == to_department_id,
        )
        .count()
    )


# ---------------------------------------------------------------------------
# Escalation
# ---------------------------------------------------------------------------

def escalate_to_coordination(
    db: Session,
    task: models.DepartmentTask,
    reason: str,
    performed_by: str,
    models_module: Any = models,
) -> models.DepartmentTask | None:
    """Escalate a task to the District Grievance Coordination Cell (D020).

    Creates a new task under D020 for the same grievance, marks the original
    task as ESCALATED, and records audit and notification events.
    Idempotent: returns existing coordination task if one is already open.
    """
    existing_coord_task = (
        db.query(models.DepartmentTask)
        .filter(
            models.DepartmentTask.grievance_id == task.grievance_id,
            models.DepartmentTask.department_id == COORDINATION_DEPARTMENT_ID,
            models.DepartmentTask.status.in_(
                [TASK_STATUS_PENDING, TASK_STATUS_ASSIGNED, TASK_STATUS_IN_PROGRESS]
            ),
        )
        .first()
    )
    if existing_coord_task:
        logger.info(
            "Coordination task already exists for grievance %s; skipping escalation.",
            task.grievance_id,
        )
        return existing_coord_task

    # Mark original task as escalated (preserves history, does not delete)
    task.status = TASK_STATUS_ESCALATED
    task.completed_at = datetime.now(timezone.utc)

    # Create coordination task
    coord_task_id = generate_task_id()
    coord_task = models_module.DepartmentTask(
        grievance_id=task.grievance_id,
        task_id=coord_task_id,
        department_id=COORDINATION_DEPARTMENT_ID,
        department_name=COORDINATION_DEPARTMENT_NAME,
        category_id=task.category_id,
        category_name=task.category_name,
        status=TASK_STATUS_ASSIGNED,
        officer_assignment_status="HUMAN_REVIEW_PENDING",
        deadline=task.deadline,  # Inherit deadline; do not reset original grievance due_at
        dependency_key=None,
        hand_off_count=0,
        is_primary=False,
    )
    db.add(coord_task)

    # Record hand-off to coordination in hand-off history
    handoff_idem = generate_handoff_idempotency_key(
        task.task_id, task.department_id, COORDINATION_DEPARTMENT_ID, task.hand_off_count + 1
    )
    handoff = models_module.TaskHandoff(
        task_id=task.task_id,
        from_department_id=task.department_id,
        from_department_name=task.department_name,
        to_department_id=COORDINATION_DEPARTMENT_ID,
        to_department_name=COORDINATION_DEPARTMENT_NAME,
        hand_off_reason=reason,
        performed_by=performed_by,
        idempotency_key=handoff_idem,
    )
    db.add(handoff)

    # Audit log
    db.add(
        models_module.AuditLog(
            action="TASK_COORDINATION_ESCALATION",
            entity_type="task",
            entity_id=task.task_id,
            performed_by=performed_by,
            details=f"Escalated to {COORDINATION_DEPARTMENT_NAME}. Reason: {reason}",
            status="SUCCESS",
        )
    )

    # Notification to coordination (dev mock adapter)
    db.add(
        models_module.Notification(
            idempotency_key=f"task-escalation-notification:{task.task_id}",
            grievance_id=task.grievance_id,
            recipient_role="COORDINATION_OFFICER",
            recipient_name=COORDINATION_DEPARTMENT_NAME,
            channel="DEV_MOCK_ADAPTER",
            delivery_status="DELIVERED_DEV_MOCK",
            message=(
                f"[DEV MOCK] Task {task.task_id} escalated to coordination. "
                f"Reason: {reason}"
            ),
        )
    )

    db.flush()
    return coord_task


# ---------------------------------------------------------------------------
# Task creation
# ---------------------------------------------------------------------------

def create_department_task(
    db: Session,
    grievance_id: str,
    department_id: str | None,
    department_name: str | None,
    category_id: str | None,
    category_name: str | None,
    deadline: datetime | None,
    dependency_key: str | None = None,
    is_primary: bool = False,
    models_module: Any = models,
) -> models.DepartmentTask:
    """Create a department task linked to a grievance.

    deadline is derived from grievance.due_at (policy/SLA-owned); never invented.
    """
    task_id = generate_task_id()
    task = models_module.DepartmentTask(
        grievance_id=grievance_id,
        task_id=task_id,
        department_id=department_id,
        department_name=department_name,
        category_id=category_id,
        category_name=category_name,
        status=TASK_STATUS_PENDING,
        officer_assignment_status="PENDING_OFFICER_ASSIGNMENT",
        deadline=deadline,
        dependency_key=dependency_key,
        hand_off_count=0,
        is_primary=is_primary,
    )
    db.add(task)
    db.flush()

    db.add(
        models_module.AuditLog(
            action="TASK_CREATED",
            entity_type="task",
            entity_id=task_id,
            performed_by="Task Engine",
            details=f"Created task for {department_name or department_id}. Primary: {is_primary}",
            status="SUCCESS",
        )
    )
    db.flush()

    return task


# ---------------------------------------------------------------------------
# Hand-off
# ---------------------------------------------------------------------------

def attempt_handoff(
    db: Session,
    task: models.DepartmentTask,
    to_department_id: str | None,
    to_department_name: str | None,
    reason: str,
    performed_by: str,
    models_module: Any = models,
) -> tuple[bool, str, models.DepartmentTask | None]:
    """Attempt to hand off a task to another department.

    Returns:
        (success, message, new_task_or_none)
        - success=True: hand-off succeeded; new_task_or_none is the new task
        - success=False, loop detected: escalated; new_task_or_none is coordination task
        - success=False, threshold: escalated; new_task_or_none is coordination task
    """
    from_dept = task.department_id
    to_dept = to_department_id

    # 1. Detect loop
    is_loop, cycle_path = detect_handoff_loop(db, task.grievance_id, from_dept, to_dept)
    if is_loop:
        logger.warning(
            "Hand-off loop detected for grievance %s: %s",
            task.grievance_id,
            " -> ".join(cycle_path),
        )
        coord_task = escalate_to_coordination(
            db,
            task,
            f"Hand-off loop detected: {' -> '.join(cycle_path)}",
            performed_by,
            models_module,
        )
        return (
            False,
            f"Hand-off blocked: loop detected ({' -> '.join(cycle_path)}). Escalated to coordination.",
            coord_task,
        )

    # 2. Repeated hand-off threshold check
    repeat_count = count_repeated_handoffs(db, task.task_id, from_dept, to_dept)
    threshold = _get_handoff_threshold()
    if repeat_count >= threshold:
        logger.warning(
            "Repeated hand-off threshold exceeded for task %s: %s -> %s (%d times)",
            task.task_id,
            from_dept,
            to_dept,
            repeat_count,
        )
        coord_task = escalate_to_coordination(
            db,
            task,
            f"Repeated hand-off threshold exceeded: {from_dept} -> {to_dept} ({repeat_count} times)",
            performed_by,
            models_module,
        )
        return (
            False,
            f"Hand-off blocked: threshold exceeded ({repeat_count}/{threshold}). Escalated to coordination.",
            coord_task,
        )

    # 3. Perform hand-off atomically
    task.status = TASK_STATUS_HANDED_OFF
    task.hand_off_count += 1
    task.completed_at = datetime.now(timezone.utc)

    new_task = create_department_task(
        db=db,
        grievance_id=task.grievance_id,
        department_id=to_dept,
        department_name=to_department_name,
        category_id=task.category_id,
        category_name=task.category_name,
        deadline=task.deadline,
        dependency_key=None,
        is_primary=False,
        models_module=models_module,
    )

    # Record hand-off history
    handoff_idem = generate_handoff_idempotency_key(
        task.task_id, from_dept, to_dept, task.hand_off_count
    )
    handoff = models_module.TaskHandoff(
        task_id=task.task_id,
        from_department_id=from_dept,
        from_department_name=task.department_name,
        to_department_id=to_dept,
        to_department_name=to_department_name,
        hand_off_reason=reason,
        performed_by=performed_by,
        idempotency_key=handoff_idem,
    )
    db.add(handoff)

    db.add(
        models_module.AuditLog(
            action="TASK_HANDED_OFF",
            entity_type="task",
            entity_id=task.task_id,
            performed_by=performed_by,
            details=(
                f"Handed off from {task.department_name or from_dept} to "
                f"{to_department_name or to_dept}. Reason: {reason}"
            ),
            status="SUCCESS",
        )
    )

    db.flush()
    return (
        True,
        f"Hand-off succeeded: {task.department_name or from_dept} -> {to_department_name or to_dept}",
        new_task,
    )


# ---------------------------------------------------------------------------
# Dependency resolution from Category Master rules
# ---------------------------------------------------------------------------

def resolve_task_dependencies(
    db: Session,
    grievance: models.Grievance,
    policy_snapshot: dict[str, Any] | None = None,
) -> list[models.DepartmentTask]:
    """Resolve task dependencies and create tasks from TaskDependencyRule records.

    Checks the TaskDependencyRule table first; falls back to hardcoded demo
    rules for C003 only when no DB rules exist.

    Rules are validated for cycles before task creation. Never uses AI or
    heuristic inference to infer dependencies.

    Deadlines are derived from grievance.due_at (SLA/policy-owned); original
    grievance.created_at and grievance.due_at are never modified here.
    """
    category_id = grievance.category_id
    if not category_id:
        return []

    # --- DB rules first ---
    db_rules = (
        db.query(models.TaskDependencyRule)
        .filter(
            models.TaskDependencyRule.category_id == category_id,
            models.TaskDependencyRule.is_active.is_(True),
        )
        .order_by(models.TaskDependencyRule.step_order)
        .all()
    )

    if db_rules:
        rule_dicts = [
            {
                "step_order": r.step_order,
                "prerequisite_step_orders": r.prerequisite_step_orders or [],
            }
            for r in db_rules
        ]
        if detect_dependency_cycle(rule_dicts):
            logger.error(
                "Cycle detected in TaskDependencyRule for category %s; aborting decomposition.",
                category_id,
            )
            return []  # Leave grievance in SINGLE mode; do not modify it

        grievance.task_mode = "MULTI_TASK"
        step_to_task: dict[int, models.DepartmentTask] = {}
        tasks: list[models.DepartmentTask] = []

        for rule in db_rules:
            task = create_department_task(
                db=db,
                grievance_id=grievance.grievance_id,
                department_id=rule.department_id,
                department_name=rule.department_name,
                category_id=category_id,
                category_name=grievance.category,
                deadline=grievance.due_at,  # Always inherited; never invented
                dependency_key=None,
                is_primary=rule.is_primary,
                models_module=models,
            )
            step_to_task[rule.step_order] = task
            tasks.append(task)

        # Wire prerequisites via junction table
        for rule in db_rules:
            task = step_to_task[rule.step_order]
            prereq_ids = [
                step_to_task[s].task_id
                for s in (rule.prerequisite_step_orders or [])
                if s in step_to_task
            ]
            if prereq_ids:
                add_task_prerequisites(db, task.task_id, prereq_ids)
                task.status = TASK_STATUS_BLOCKED  # Blocked until all prereqs done

        db.add(
            models.AuditLog(
                action="TASK_DECOMPOSITION",
                entity_type="grievance",
                entity_id=grievance.grievance_id,
                performed_by="Task Engine",
                details=(
                    f"Decomposed into {len(tasks)} tasks for category {category_id} "
                    "(from configured DB rules)"
                ),
                status="SUCCESS",
            )
        )
        db.flush()
        return tasks

    # --- Demo fallback: only for C003 ---
    if category_id != "C003":
        return []

    # Hardcoded demo rule set for water leakage (parallel, no dependencies)
    demo_rules = [
        {
            "department_id": "D022",
            "department_name": "Water Operations Cell",
            "is_primary": True,
            "prereq_task_ids": [],
        },
        {
            "department_id": "D021",
            "department_name": "Road Inspection Cell",
            "is_primary": False,
            "prereq_task_ids": [],
        },
    ]

    grievance.task_mode = "MULTI_TASK"
    tasks = []
    for rule in demo_rules:
        task = create_department_task(
            db=db,
            grievance_id=grievance.grievance_id,
            department_id=rule["department_id"],
            department_name=rule.get("department_name"),
            category_id=category_id,
            category_name=grievance.category,
            deadline=grievance.due_at,
            dependency_key=None,
            is_primary=rule.get("is_primary", False),
            models_module=models,
        )
        if rule.get("prereq_task_ids"):
            add_task_prerequisites(db, task.task_id, rule["prereq_task_ids"])
            task.status = TASK_STATUS_BLOCKED
        tasks.append(task)

    db.add(
        models.AuditLog(
            action="TASK_DECOMPOSITION",
            entity_type="grievance",
            entity_id=grievance.grievance_id,
            performed_by="Task Engine",
            details=(
                f"Decomposed into {len(tasks)} tasks for category {category_id} "
                "(demo fallback rules)"
            ),
            status="SUCCESS",
        )
    )
    db.flush()
    return tasks


# ---------------------------------------------------------------------------
# Grievance lifecycle helpers
# ---------------------------------------------------------------------------

def check_all_tasks_completed(db: Session, grievance_id: str) -> bool:
    """Check if all required tasks for a grievance are completed.

    Main grievance remains open while any task is incomplete or blocked.
    Returns True if there are no tasks (single-department flow continues normally).
    """
    incomplete_count = (
        db.query(models.DepartmentTask)
        .filter(
            models.DepartmentTask.grievance_id == grievance_id,
            models.DepartmentTask.status.in_(list(_INCOMPLETE_STATUSES)),
        )
        .count()
    )
    return incomplete_count == 0


def unblock_dependent_tasks(
    db: Session,
    completed_task: models.DepartmentTask,
) -> list[models.DepartmentTask]:
    """Unblock tasks that were waiting for completed_task as a prerequisite.

    A task is unblocked only when ALL its prerequisites are COMPLETED.
    Uses TaskPrerequisite junction table first; falls back to dependency_key
    column for backward compatibility with single-prerequisite tasks.
    """
    grievance_id = completed_task.grievance_id
    completed_task_id = completed_task.task_id

    # Find BLOCKED tasks that have this task as a prerequisite (junction table)
    blocked_via_junction = (
        db.query(models.DepartmentTask)
        .join(
            models.TaskPrerequisite,
            models.TaskPrerequisite.task_id == models.DepartmentTask.task_id,
        )
        .filter(
            models.DepartmentTask.grievance_id == grievance_id,
            models.TaskPrerequisite.prerequisite_task_id == completed_task_id,
            models.DepartmentTask.status == TASK_STATUS_BLOCKED,
        )
        .all()
    )

    # Find BLOCKED tasks using legacy dependency_key (backward compat)
    blocked_via_legacy = (
        db.query(models.DepartmentTask)
        .filter(
            models.DepartmentTask.grievance_id == grievance_id,
            models.DepartmentTask.dependency_key == completed_task_id,
            models.DepartmentTask.status == TASK_STATUS_BLOCKED,
        )
        .all()
    )

    # Merge and deduplicate
    seen_ids: set[str] = set()
    candidate_tasks: list[models.DepartmentTask] = []
    for t in blocked_via_junction + blocked_via_legacy:
        if t.task_id not in seen_ids:
            seen_ids.add(t.task_id)
            candidate_tasks.append(t)

    unblocked: list[models.DepartmentTask] = []
    for task in candidate_tasks:
        # Only unblock when ALL prerequisites are now COMPLETED
        if check_all_prerequisites_completed(db, task.task_id):
            task.status = TASK_STATUS_PENDING
            db.add(
                models.AuditLog(
                    action="TASK_UNBLOCKED",
                    entity_type="task",
                    entity_id=task.task_id,
                    performed_by="Task Engine",
                    details=f"Unblocked after prerequisite {completed_task_id} completed",
                    status="SUCCESS",
                )
            )
            unblocked.append(task)

    if unblocked:
        db.flush()

    return unblocked
