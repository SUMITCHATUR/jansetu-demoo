"""Extension 03: Task workflow, dependency engine, and hand-off loop detection tests.

Isolated tests for:
- Task creation and linking to grievances
- Dependency resolution
- Hand-off loop detection (A → B → A, A → B → C → A)
- Repeated hand-off threshold escalation
- Task status transitions
- Idempotency keys
- AuditLog and Notification events
"""
import pytest
from datetime import datetime, timezone
from uuid import uuid4
from pathlib import Path
import sys

from sqlalchemy import text, create_engine
from sqlalchemy.orm import sessionmaker

from database import Base
import models
from task_dependencies import (
    TASK_STATUS_PENDING,
    TASK_STATUS_ASSIGNED,
    TASK_STATUS_IN_PROGRESS,
    TASK_STATUS_BLOCKED,
    TASK_STATUS_COMPLETED,
    TASK_STATUS_HANDED_OFF,
    TASK_STATUS_ESCALATED,
    COORDINATION_DEPARTMENT_ID,
    COORDINATION_DEPARTMENT_NAME,
    generate_task_id,
    generate_handoff_idempotency_key,
    detect_handoff_loop,
    count_repeated_handoffs,
    escalate_to_coordination,
    create_department_task,
    attempt_handoff,
    resolve_task_dependencies,
    check_all_tasks_completed,
    unblock_dependent_tasks,
)

_BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_BACKEND_DIR))


@pytest.fixture
def db(tmp_path):
    """Database fixture for isolated task tests."""
    engine = create_engine(
        f"sqlite:///{tmp_path / 'task_workflow_test.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine, checkfirst=True)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    with session_factory() as session:
        yield session

    engine.dispose()


@pytest.fixture
def sample_grievance(db):
    """Create a sample grievance for testing."""
    gid = f"GRV-{uuid4().hex[:8].upper()}"
    grievance = models.Grievance(
        grievance_id=gid,
        tracking_credential_hash="hash123",
        complaint_text="Test complaint for task workflow",
        location="Test Location",
        category="Water Supply",
        department="Water Operations Cell",
        status="Registered",
        policy_status="APPROVED",
        category_id="C003",
        department_id="D022",
        sla_days=3,
        due_at=datetime.now(timezone.utc),
        requires_human_review=False,
        task_mode="SINGLE",
    )
    db.add(grievance)
    db.commit()
    db.refresh(grievance)
    yield grievance
    # Cleanup
    db.delete(grievance)
    db.commit()


class TestTaskIDGeneration:
    """Test task ID generation."""

    def test_generate_task_id_format(self):
        """Task IDs should have format TASK-XXXXXXXX."""
        task_id = generate_task_id()
        assert task_id.startswith("TASK-")
        assert len(task_id) == 13  # TASK- + 8 hex chars
        assert task_id[5:].isalnum() and task_id[5:].isupper()


class TestHandoffIdempotencyKey:
    """Test hand-off idempotency key generation."""

    def test_generate_handoff_idempotency_key(self):
        """Keys should be deterministic and include sequence number."""
        key1 = generate_handoff_idempotency_key("TASK-ABC123", "D001", "D002", 1)
        key2 = generate_handoff_idempotency_key("TASK-ABC123", "D001", "D002", 1)
        key3 = generate_handoff_idempotency_key("TASK-ABC123", "D001", "D002", 2)

        assert key1 == key2  # Same inputs produce same key
        assert key1 != key3  # Different sequence produces different key
        assert key1.startswith("handoff:")
        assert "TASK-ABC123" in key1
        assert "D001" in key1
        assert "D002" in key1


class TestCreateDepartmentTask:
    """Test department task creation."""

    def test_create_task_basic(self, db, sample_grievance):
        """Create a basic task linked to a grievance."""
        task = create_department_task(
            db=db,
            grievance_id=sample_grievance.grievance_id,
            department_id="D022",
            department_name="Water Operations Cell",
            category_id="C003",
            category_name="Water Supply",
            deadline=sample_grievance.due_at,
            is_primary=True,
        )

        assert task.task_id.startswith("TASK-")
        assert task.grievance_id == sample_grievance.grievance_id
        assert task.department_id == "D022"
        assert task.department_name == "Water Operations Cell"
        assert task.status == TASK_STATUS_PENDING
        assert task.officer_assignment_status == "PENDING_OFFICER_ASSIGNMENT"
        assert task.hand_off_count == 0
        assert task.is_primary is True

        # Verify audit log
        audit = (
            db.query(models.AuditLog)
            .filter(
                models.AuditLog.entity_id == task.task_id,
                models.AuditLog.action == "TASK_CREATED",
            )
            .first()
        )
        assert audit is not None
        assert audit.status == "SUCCESS"

        # Cleanup
        db.delete(task)
        db.commit()

    def test_create_task_with_dependency(self, db, sample_grievance):
        """Create a task with a dependency on another task."""
        prerequisite_task_id = "TASK-PREREQ"
        task = create_department_task(
            db=db,
            grievance_id=sample_grievance.grievance_id,
            department_id="D021",
            department_name="Road Inspection Cell",
            category_id="C001",
            category_name="Roads",
            deadline=sample_grievance.due_at,
            dependency_key=prerequisite_task_id,
            is_primary=False,
        )

        assert task.dependency_key == prerequisite_task_id
        assert task.is_primary is False

        # Cleanup
        db.delete(task)
        db.commit()


class TestHandoffLoopDetection:
    """Test hand-off loop detection."""

    def test_no_loop_detection(self, db, sample_grievance):
        """No loop when hand-off graph is acyclic."""
        # Create task A and hand-off to B
        task_a = create_department_task(
            db=db,
            grievance_id=sample_grievance.grievance_id,
            department_id="D001",
            department_name="Dept A",
            category_id="C001",
            category_name="Category A",
            deadline=sample_grievance.due_at,
            is_primary=True,
        )

        handoff = models.TaskHandoff(
            task_id=task_a.task_id,
            from_department_id="D001",
            from_department_name="Dept A",
            to_department_id="D002",
            to_department_name="Dept B",
            hand_off_reason="Test",
            performed_by="TestUser",
            idempotency_key="test-handoff-1",
        )
        db.add(handoff)
        db.commit()

        # Detect loop A → C (no edge exists, should be safe)
        is_loop, path = detect_handoff_loop(db, sample_grievance.grievance_id, "D001", "D003")
        assert is_loop is False
        assert path == []

        # Cleanup
        db.delete(handoff)
        db.delete(task_a)
        db.commit()

    def test_detect_direct_loop_a_to_b_to_a(self, db, sample_grievance):
        """Detect direct loop A → B → A."""
        # Create task A with hand-off to B
        task_a = create_department_task(
            db=db,
            grievance_id=sample_grievance.grievance_id,
            department_id="D001",
            department_name="Dept A",
            category_id="C001",
            category_name="Category A",
            deadline=sample_grievance.due_at,
            is_primary=True,
        )

        handoff_a_to_b = models.TaskHandoff(
            task_id=task_a.task_id,
            from_department_id="D001",
            from_department_name="Dept A",
            to_department_id="D002",
            to_department_name="Dept B",
            hand_off_reason="Test",
            performed_by="TestUser",
            idempotency_key="test-handoff-a-b",
        )
        db.add(handoff_a_to_b)
        db.commit()

        # Create task B with hand-off to A
        task_b = create_department_task(
            db=db,
            grievance_id=sample_grievance.grievance_id,
            department_id="D002",
            department_name="Dept B",
            category_id="C002",
            category_name="Category B",
            deadline=sample_grievance.due_at,
            is_primary=False,
        )

        handoff_b_to_a = models.TaskHandoff(
            task_id=task_b.task_id,
            from_department_id="D002",
            from_department_name="Dept B",
            to_department_id="D001",
            to_department_name="Dept A",
            hand_off_reason="Test",
            performed_by="TestUser",
            idempotency_key="test-handoff-b-a",
        )
        db.add(handoff_b_to_a)
        db.commit()

        # Detect loop B → A (should detect A → B → A)
        is_loop, path = detect_handoff_loop(db, sample_grievance.grievance_id, "D002", "D001")
        assert is_loop is True
        assert "D002" in path or "D001" in path

        # Cleanup
        db.delete(handoff_b_to_a)
        db.delete(task_b)
        db.delete(handoff_a_to_b)
        db.delete(task_a)
        db.commit()

    def test_detect_longer_loop_a_to_b_to_c_to_a(self, db, sample_grievance):
        """Detect longer loop A → B → C → A."""
        # Create hand-offs A → B, B → C
        task_a = create_department_task(
            db=db,
            grievance_id=sample_grievance.grievance_id,
            department_id="D001",
            department_name="Dept A",
            category_id="C001",
            category_name="Category A",
            deadline=sample_grievance.due_at,
            is_primary=True,
        )

        handoff_a_to_b = models.TaskHandoff(
            task_id=task_a.task_id,
            from_department_id="D001",
            from_department_name="Dept A",
            to_department_id="D002",
            to_department_name="Dept B",
            hand_off_reason="Test",
            performed_by="TestUser",
            idempotency_key="test-handoff-a-b",
        )
        db.add(handoff_a_to_b)

        task_b = create_department_task(
            db=db,
            grievance_id=sample_grievance.grievance_id,
            department_id="D002",
            department_name="Dept B",
            category_id="C002",
            category_name="Category B",
            deadline=sample_grievance.due_at,
            is_primary=False,
        )

        handoff_b_to_c = models.TaskHandoff(
            task_id=task_b.task_id,
            from_department_id="D002",
            from_department_name="Dept B",
            to_department_id="D003",
            to_department_name="Dept C",
            hand_off_reason="Test",
            performed_by="TestUser",
            idempotency_key="test-handoff-b-c",
        )
        db.add(handoff_b_to_c)
        db.commit()

        # Detect loop C → A (should detect A → B → C → A)
        is_loop, path = detect_handoff_loop(db, sample_grievance.grievance_id, "D003", "D001")
        assert is_loop is True
        assert len(path) >= 3

        # Cleanup
        db.delete(handoff_b_to_c)
        db.delete(task_b)
        db.delete(handoff_a_to_b)
        db.delete(task_a)
        db.commit()


class TestRepeatedHandoffThreshold:
    """Test repeated hand-off threshold escalation."""

    def test_count_repeated_handoffs(self, db, sample_grievance):
        """Count hand-offs between the same department pair."""
        task = create_department_task(
            db=db,
            grievance_id=sample_grievance.grievance_id,
            department_id="D001",
            department_name="Dept A",
            category_id="C001",
            category_name="Category A",
            deadline=sample_grievance.due_at,
            is_primary=True,
        )

        # Add two hand-offs D001 → D002
        for i in range(2):
            handoff = models.TaskHandoff(
                task_id=task.task_id,
                from_department_id="D001",
                from_department_name="Dept A",
                to_department_id="D002",
                to_department_name="Dept B",
                hand_off_reason=f"Test {i}",
                performed_by="TestUser",
                idempotency_key=f"test-handoff-{i}",
            )
            db.add(handoff)
        db.commit()

        count = count_repeated_handoffs(db, task.task_id, "D001", "D002")
        assert count == 2

        # Cleanup
        db.query(models.TaskHandoff).filter(models.TaskHandoff.task_id == task.task_id).delete()
        db.delete(task)
        db.commit()


class TestEscalateToCoordination:
    """Test escalation to District Grievance Coordination Cell."""

    def test_escalate_creates_coordination_task(self, db, sample_grievance):
        """Escalation creates a new task under D020."""
        task = create_department_task(
            db=db,
            grievance_id=sample_grievance.grievance_id,
            department_id="D001",
            department_name="Dept A",
            category_id="C001",
            category_name="Category A",
            deadline=sample_grievance.due_at,
            is_primary=True,
        )

        coord_task = escalate_to_coordination(
            db, task, "Test escalation reason", "TestUser", models
        )

        assert coord_task is not None
        assert coord_task.department_id == COORDINATION_DEPARTMENT_ID
        assert coord_task.department_name == COORDINATION_DEPARTMENT_NAME
        assert coord_task.status == TASK_STATUS_ASSIGNED
        assert coord_task.grievance_id == sample_grievance.grievance_id

        # Original task should be marked as escalated
        assert task.status == TASK_STATUS_ESCALATED
        assert task.completed_at is not None

        # Verify audit log
        audit = (
            db.query(models.AuditLog)
            .filter(
                models.AuditLog.entity_id == task.task_id,
                models.AuditLog.action == "TASK_COORDINATION_ESCALATION",
            )
            .first()
        )
        assert audit is not None

        # Verify notification
        notif = (
            db.query(models.Notification)
            .filter(
                models.Notification.grievance_id == sample_grievance.grievance_id,
                models.Notification.recipient_role == "COORDINATION_OFFICER",
            )
            .first()
        )
        assert notif is not None

        # Cleanup
        db.query(models.TaskHandoff).filter(models.TaskHandoff.task_id == task.task_id).delete()
        db.delete(coord_task)
        db.delete(task)
        db.commit()

    def test_escalate_idempotent_on_existing_coord_task(self, db, sample_grievance):
        """Second escalation attempt returns existing coordination task."""
        # Create first coordination task directly
        coord_task_1 = create_department_task(
            db=db,
            grievance_id=sample_grievance.grievance_id,
            department_id=COORDINATION_DEPARTMENT_ID,
            department_name=COORDINATION_DEPARTMENT_NAME,
            category_id="C001",
            category_name="Category A",
            deadline=sample_grievance.due_at,
            is_primary=False,
        )
        coord_task_1.status = TASK_STATUS_ASSIGNED
        db.commit()

        task = create_department_task(
            db=db,
            grievance_id=sample_grievance.grievance_id,
            department_id="D001",
            department_name="Dept A",
            category_id="C001",
            category_name="Category A",
            deadline=sample_grievance.due_at,
            is_primary=True,
        )

        coord_task_2 = escalate_to_coordination(
            db, task, "Test escalation reason", "TestUser", models
        )

        # Should return the existing coordination task
        assert coord_task_2 is not None
        assert coord_task_2.task_id == coord_task_1.task_id

        # Cleanup
        db.delete(task)
        db.delete(coord_task_1)
        db.commit()


class TestAttemptHandoff:
    """Test hand-off attempt logic."""

    def test_successful_handoff(self, db, sample_grievance):
        """Successful hand-off creates new task and records history."""
        task = create_department_task(
            db=db,
            grievance_id=sample_grievance.grievance_id,
            department_id="D001",
            department_name="Dept A",
            category_id="C001",
            category_name="Category A",
            deadline=sample_grievance.due_at,
            is_primary=True,
        )

        success, message, new_task = attempt_handoff(
            db,
            task,
            to_department_id="D002",
            to_department_name="Dept B",
            reason="Test hand-off",
            performed_by="TestUser",
            models_module=models,
        )

        assert success is True
        assert "succeeded" in message.lower()
        assert new_task is not None
        assert new_task.department_id == "D002"
        assert new_task.department_name == "Dept B"

        # Original task should be marked as handed off
        assert task.status == TASK_STATUS_HANDED_OFF
        assert task.hand_off_count == 1

        # Verify hand-off history
        handoff = (
            db.query(models.TaskHandoff)
            .filter(models.TaskHandoff.task_id == task.task_id)
            .first()
        )
        assert handoff is not None
        assert handoff.to_department_id == "D002"

        # Cleanup
        db.query(models.TaskHandoff).filter(models.TaskHandoff.task_id == task.task_id).delete()
        db.delete(new_task)
        db.delete(task)
        db.commit()

    def test_handoff_blocked_by_loop(self, db, sample_grievance):
        """Hand-off blocked when loop detected."""
        # Create existing hand-off B → A
        task_b = create_department_task(
            db=db,
            grievance_id=sample_grievance.grievance_id,
            department_id="D002",
            department_name="Dept B",
            category_id="C002",
            category_name="Category B",
            deadline=sample_grievance.due_at,
            is_primary=False,
        )

        handoff_b_to_a = models.TaskHandoff(
            task_id=task_b.task_id,
            from_department_id="D002",
            from_department_name="Dept B",
            to_department_id="D001",
            to_department_name="Dept A",
            hand_off_reason="Test",
            performed_by="TestUser",
            idempotency_key="test-handoff-b-a",
        )
        db.add(handoff_b_to_a)
        db.commit()

        # Now try hand-off A → B (would create loop)
        task_a = create_department_task(
            db=db,
            grievance_id=sample_grievance.grievance_id,
            department_id="D001",
            department_name="Dept A",
            category_id="C001",
            category_name="Category A",
            deadline=sample_grievance.due_at,
            is_primary=True,
        )

        success, message, coord_task = attempt_handoff(
            db,
            task_a,
            to_department_id="D002",
            to_department_name="Dept B",
            reason="Test hand-off",
            performed_by="TestUser",
            models_module=models,
        )

        assert success is False
        assert "loop" in message.lower()
        assert coord_task is not None  # Escalated to coordination
        assert coord_task.department_id == COORDINATION_DEPARTMENT_ID

        # Original task should not be handed off
        assert task_a.status != TASK_STATUS_HANDED_OFF

        # Cleanup
        db.delete(handoff_b_to_a)
        db.delete(task_b)
        db.query(models.TaskHandoff).filter(models.TaskHandoff.task_id == task_a.task_id).delete()
        db.delete(coord_task)
        db.delete(task_a)
        db.commit()


class TestResolveTaskDependencies:
    """Test task dependency resolution from Category Master rules."""

    def test_no_rules_returns_empty(self, db, sample_grievance):
        """Categories without dependency rules return empty task list."""
        sample_grievance.category_id = "C999"  # Non-existent category
        db.commit()

        tasks = resolve_task_dependencies(db, sample_grievance)
        assert tasks == []
        assert sample_grievance.task_mode == "SINGLE"

    def test_demo_rule_creates_multiple_tasks(self, db, sample_grievance):
        """Demo rules for C003 create multiple tasks."""
        sample_grievance.category_id = "C003"
        sample_grievance.category = "Water Supply"
        db.commit()

        tasks = resolve_task_dependencies(db, sample_grievance)

        assert len(tasks) == 2
        assert sample_grievance.task_mode == "MULTI_TASK"

        # Verify one primary task
        primary_tasks = [t for t in tasks if t.is_primary]
        assert len(primary_tasks) == 1

        # Verify all tasks linked to grievance
        for task in tasks:
            assert task.grievance_id == sample_grievance.grievance_id

        # Cleanup
        for task in tasks:
            db.query(models.TaskHandoff).filter(models.TaskHandoff.task_id == task.task_id).delete()
            db.delete(task)
        db.commit()


class TestCheckAllTasksCompleted:
    """Test grievance completion check based on tasks."""

    def test_no_tasks_considered_completed(self, db, sample_grievance):
        """Grievance with no tasks is considered completed."""
        assert check_all_tasks_completed(db, sample_grievance.grievance_id) is True

    def test_incomplete_task_blocks_completion(self, db, sample_grievance):
        """Incomplete task blocks grievance completion."""
        task = create_department_task(
            db=db,
            grievance_id=sample_grievance.grievance_id,
            department_id="D001",
            department_name="Dept A",
            category_id="C001",
            category_name="Category A",
            deadline=sample_grievance.due_at,
            is_primary=True,
        )

        assert check_all_tasks_completed(db, sample_grievance.grievance_id) is False

        # Cleanup
        db.delete(task)
        db.commit()

    def test_all_completed_tasks_allow_completion(self, db, sample_grievance):
        """All completed tasks allow grievance completion."""
        task1 = create_department_task(
            db=db,
            grievance_id=sample_grievance.grievance_id,
            department_id="D001",
            department_name="Dept A",
            category_id="C001",
            category_name="Category A",
            deadline=sample_grievance.due_at,
            is_primary=True,
        )
        task1.status = TASK_STATUS_COMPLETED
        task1.completed_at = datetime.now(timezone.utc)

        task2 = create_department_task(
            db=db,
            grievance_id=sample_grievance.grievance_id,
            department_id="D002",
            department_name="Dept B",
            category_id="C002",
            category_name="Category B",
            deadline=sample_grievance.due_at,
            is_primary=False,
        )
        task2.status = TASK_STATUS_COMPLETED
        task2.completed_at = datetime.now(timezone.utc)

        db.commit()

        assert check_all_tasks_completed(db, sample_grievance.grievance_id) is True

        # Cleanup
        db.delete(task1)
        db.delete(task2)
        db.commit()


class TestUnblockDependentTasks:
    """Test unblocking tasks when prerequisites complete."""

    def test_unblock_single_dependent_task(self, db, sample_grievance):
        """Completing a prerequisite unblocks dependent tasks."""
        # Create prerequisite task
        prereq = create_department_task(
            db=db,
            grievance_id=sample_grievance.grievance_id,
            department_id="D001",
            department_name="Dept A",
            category_id="C001",
            category_name="Category A",
            deadline=sample_grievance.due_at,
            is_primary=True,
        )

        # Create dependent task blocked on prerequisite
        dependent = create_department_task(
            db=db,
            grievance_id=sample_grievance.grievance_id,
            department_id="D002",
            department_name="Dept B",
            category_id="C002",
            category_name="Category B",
            deadline=sample_grievance.due_at,
            dependency_key=prereq.task_id,
            is_primary=False,
        )
        dependent.status = TASK_STATUS_BLOCKED
        db.commit()

        # Complete prerequisite
        prereq.status = TASK_STATUS_COMPLETED
        prereq.completed_at = datetime.now(timezone.utc)
        db.commit()

        # Unblock dependent tasks
        unblocked = unblock_dependent_tasks(db, prereq)

        assert len(unblocked) == 1
        assert unblocked[0].task_id == dependent.task_id
        assert unblocked[0].status == TASK_STATUS_PENDING

        # Verify audit log
        audit = (
            db.query(models.AuditLog)
            .filter(
                models.AuditLog.entity_id == dependent.task_id,
                models.AuditLog.action == "TASK_UNBLOCKED",
            )
            .first()
        )
        assert audit is not None

        # Cleanup
        db.delete(dependent)
        db.delete(prereq)
        db.commit()

    def test_no_dependent_tasks_returns_empty(self, db, sample_grievance):
        """Task with no dependents returns empty list."""
        task = create_department_task(
            db=db,
            grievance_id=sample_grievance.grievance_id,
            department_id="D001",
            department_name="Dept A",
            category_id="C001",
            category_name="Category A",
            deadline=sample_grievance.due_at,
            is_primary=True,
        )

        unblocked = unblock_dependent_tasks(db, task)
        assert unblocked == []

        # Cleanup
        db.delete(task)
        db.commit()


# ---------------------------------------------------------------------------
# New tests for multi-prerequisite and TaskDependencyRule
# ---------------------------------------------------------------------------

class TestMultiPrerequisite:
    """Test multi-prerequisite task blocking and unblocking."""

    def test_add_multiple_prerequisites(self, db, sample_grievance):
        """A task can have multiple prerequisites."""
        from task_dependencies import add_task_prerequisites, get_task_prerequisites

        prereq1 = create_department_task(
            db=db,
            grievance_id=sample_grievance.grievance_id,
            department_id="D001",
            department_name="Dept A",
            category_id="C001",
            category_name="Category A",
            deadline=sample_grievance.due_at,
            is_primary=True,
        )
        prereq2 = create_department_task(
            db=db,
            grievance_id=sample_grievance.grievance_id,
            department_id="D002",
            department_name="Dept B",
            category_id="C001",
            category_name="Category A",
            deadline=sample_grievance.due_at,
            is_primary=False,
        )
        dependent = create_department_task(
            db=db,
            grievance_id=sample_grievance.grievance_id,
            department_id="D003",
            department_name="Dept C",
            category_id="C001",
            category_name="Category A",
            deadline=sample_grievance.due_at,
            is_primary=False,
        )
        dependent.status = TASK_STATUS_BLOCKED

        add_task_prerequisites(db, dependent.task_id, [prereq1.task_id, prereq2.task_id])
        db.commit()

        prereq_ids = get_task_prerequisites(db, dependent.task_id)
        assert len(prereq_ids) == 2
        assert prereq1.task_id in prereq_ids
        assert prereq2.task_id in prereq_ids

        # Cleanup
        db.query(models.TaskPrerequisite).filter(models.TaskPrerequisite.task_id == dependent.task_id).delete()
        db.delete(dependent)
        db.delete(prereq1)
        db.delete(prereq2)
        db.commit()

    def test_task_not_unblocked_until_all_prerequisites_complete(self, db, sample_grievance):
        """Dependent task stays BLOCKED until ALL prerequisites are COMPLETED."""
        from task_dependencies import add_task_prerequisites, check_all_prerequisites_completed

        prereq1 = create_department_task(
            db=db,
            grievance_id=sample_grievance.grievance_id,
            department_id="D001",
            department_name="Dept A",
            category_id="C001",
            category_name="Category A",
            deadline=sample_grievance.due_at,
            is_primary=True,
        )
        prereq2 = create_department_task(
            db=db,
            grievance_id=sample_grievance.grievance_id,
            department_id="D002",
            department_name="Dept B",
            category_id="C001",
            category_name="Category A",
            deadline=sample_grievance.due_at,
            is_primary=False,
        )
        dependent = create_department_task(
            db=db,
            grievance_id=sample_grievance.grievance_id,
            department_id="D003",
            department_name="Dept C",
            category_id="C001",
            category_name="Category A",
            deadline=sample_grievance.due_at,
            is_primary=False,
        )
        dependent.status = TASK_STATUS_BLOCKED

        add_task_prerequisites(db, dependent.task_id, [prereq1.task_id, prereq2.task_id])
        db.commit()

        # Complete only prereq1 — dependent should stay blocked
        prereq1.status = TASK_STATUS_COMPLETED
        prereq1.completed_at = datetime.now(timezone.utc)
        db.commit()

        unblocked = unblock_dependent_tasks(db, prereq1)
        assert len(unblocked) == 0, "Should not unblock until ALL prerequisites complete"
        db.refresh(dependent)
        assert dependent.status == TASK_STATUS_BLOCKED

        # Now complete prereq2 — dependent should unblock
        prereq2.status = TASK_STATUS_COMPLETED
        prereq2.completed_at = datetime.now(timezone.utc)
        db.commit()

        unblocked = unblock_dependent_tasks(db, prereq2)
        assert len(unblocked) == 1
        db.refresh(dependent)
        assert dependent.status == TASK_STATUS_PENDING

        # Cleanup
        db.query(models.TaskPrerequisite).filter(models.TaskPrerequisite.task_id == dependent.task_id).delete()
        db.delete(dependent)
        db.delete(prereq1)
        db.delete(prereq2)
        db.commit()


class TestDetectDependencyCycle:
    """Test cycle detection for proposed dependency rules."""

    def test_no_cycle_linear(self):
        """Linear chain A -> B -> C has no cycle."""
        from task_dependencies import detect_dependency_cycle
        rules = [
            {"step_order": 1, "prerequisite_step_orders": []},
            {"step_order": 2, "prerequisite_step_orders": [1]},
            {"step_order": 3, "prerequisite_step_orders": [2]},
        ]
        assert detect_dependency_cycle(rules) is False

    def test_no_cycle_parallel(self):
        """Two parallel tasks with no interdependency has no cycle."""
        from task_dependencies import detect_dependency_cycle
        rules = [
            {"step_order": 1, "prerequisite_step_orders": []},
            {"step_order": 2, "prerequisite_step_orders": []},
            {"step_order": 3, "prerequisite_step_orders": [1, 2]},
        ]
        assert detect_dependency_cycle(rules) is False

    def test_detect_direct_cycle(self):
        """Direct cycle A -> B -> A detected."""
        from task_dependencies import detect_dependency_cycle
        rules = [
            {"step_order": 1, "prerequisite_step_orders": [2]},
            {"step_order": 2, "prerequisite_step_orders": [1]},
        ]
        assert detect_dependency_cycle(rules) is True

    def test_detect_longer_cycle(self):
        """Longer cycle A -> B -> C -> A detected."""
        from task_dependencies import detect_dependency_cycle
        rules = [
            {"step_order": 1, "prerequisite_step_orders": [3]},
            {"step_order": 2, "prerequisite_step_orders": [1]},
            {"step_order": 3, "prerequisite_step_orders": [2]},
        ]
        assert detect_dependency_cycle(rules) is True


class TestTaskDependencyRuleResolution:
    """Test dependency resolution using TaskDependencyRule records."""

    def test_db_rules_take_precedence_over_demo(self, db, sample_grievance):
        """When DB rules exist for a category, demo fallback is not used."""
        # Insert DB rules for C003
        rule1 = models.TaskDependencyRule(
            category_id="C003",
            step_order=1,
            department_id="D099",
            department_name="Custom Dept A",
            prerequisite_step_orders=[],
            is_primary=True,
            is_active=True,
        )
        rule2 = models.TaskDependencyRule(
            category_id="C003",
            step_order=2,
            department_id="D098",
            department_name="Custom Dept B",
            prerequisite_step_orders=[1],
            is_primary=False,
            is_active=True,
        )
        db.add(rule1)
        db.add(rule2)
        db.commit()

        sample_grievance.category_id = "C003"
        sample_grievance.task_mode = "SINGLE"
        db.commit()

        tasks = resolve_task_dependencies(db, sample_grievance)

        assert len(tasks) == 2
        assert sample_grievance.task_mode == "MULTI_TASK"
        dept_ids = {t.department_id for t in tasks}
        assert "D099" in dept_ids
        assert "D098" in dept_ids

        # task from step 2 should be BLOCKED (depends on step 1)
        step2_task = next(t for t in tasks if t.department_id == "D098")
        assert step2_task.status == TASK_STATUS_BLOCKED

        # Cleanup
        for task in tasks:
            db.query(models.TaskPrerequisite).filter(
                models.TaskPrerequisite.task_id == task.task_id
            ).delete()
            db.delete(task)
        db.query(models.TaskDependencyRule).filter(
            models.TaskDependencyRule.category_id == "C003"
        ).delete()
        db.commit()

    def test_cycle_in_db_rules_aborts_decomposition(self, db, sample_grievance):
        """If DB rules contain a cycle, decomposition is aborted (returns empty)."""
        rule1 = models.TaskDependencyRule(
            category_id="C099",
            step_order=1,
            department_id="D001",
            department_name="Dept A",
            prerequisite_step_orders=[2],
            is_primary=True,
            is_active=True,
        )
        rule2 = models.TaskDependencyRule(
            category_id="C099",
            step_order=2,
            department_id="D002",
            department_name="Dept B",
            prerequisite_step_orders=[1],
            is_primary=False,
            is_active=True,
        )
        db.add(rule1)
        db.add(rule2)
        db.commit()

        sample_grievance.category_id = "C099"
        sample_grievance.task_mode = "SINGLE"
        db.commit()

        tasks = resolve_task_dependencies(db, sample_grievance)

        assert tasks == [], "Cyclic DB rules should abort decomposition"
        # task_mode should not change to MULTI_TASK
        assert sample_grievance.task_mode == "SINGLE"

        # Cleanup
        db.query(models.TaskDependencyRule).filter(
            models.TaskDependencyRule.category_id == "C099"
        ).delete()
        db.commit()

