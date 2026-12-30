"""Extension 03: Isolated Human Review Protection Tests.

These tests run exclusively against an in-memory SQLite database created with
``StaticPool``. They never call the application's original ``get_db``,
``SessionLocal``, or ``database.engine`` and never connect to PostgreSQL.

Security expectations covered here:
- Officer task queue/view/status/handoff are blocked for flagged grievances.
- Admin task creation/status/handoff are also blocked for flagged grievances.
- The admin-only, auditable ``complete-review`` endpoint is the explicit
  clearance workflow; after it succeeds, normal task operations resume.
- Existing resolution safeguards remain enforced while review is pending.
"""
from contextlib import asynccontextmanager

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import models
from auth import create_access_token
from database import Base, get_db


@asynccontextmanager
async def _isolated_test_lifespan(_app):
    """Disable the application's real lifespan during isolated tests."""
    yield


def _assert_sqlite_engine(engine) -> None:
    """Hard guard: fail immediately if the test engine is not SQLite."""
    dialect_name = engine.dialect.name
    backend_name = engine.url.get_backend_name()
    if dialect_name != "sqlite" or backend_name != "sqlite":
        raise RuntimeError(
            "E03 human-review tests require an SQLite test engine; "
            f"got dialect={dialect_name!r}, backend={backend_name!r}."
        )


@pytest.fixture
def sqlite_session_factory(monkeypatch):
    """One injected SQLite session factory for API requests and all fixtures."""
    from main import app

    test_engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    _assert_sqlite_engine(test_engine)
    Base.metadata.create_all(bind=test_engine, checkfirst=True)

    session_factory = sessionmaker(
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
        bind=test_engine,
    )

    def override_get_db():
        db = session_factory()
        try:
            _assert_sqlite_engine(db.get_bind())
            yield db
        finally:
            db.close()

    monkeypatch.setenv(
        "AUTH_TOKEN_SECRET",
        "e03-human-review-isolated-sqlite-test-secret-32-bytes-minimum",
    )

    previous_lifespan = app.router.lifespan_context
    previous_overrides = app.dependency_overrides.copy()
    app.router.lifespan_context = _isolated_test_lifespan
    app.dependency_overrides[get_db] = override_get_db
    try:
        yield session_factory
    finally:
        app.router.lifespan_context = previous_lifespan
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)
        test_engine.dispose()


@pytest.fixture
def client(sqlite_session_factory):
    """Test client using the isolated SQLite dependency override and no-op lifespan."""
    from main import app

    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def admin_user(sqlite_session_factory):
    """Create the isolated test admin."""
    with sqlite_session_factory() as db:
        user = db.query(models.AuthUser).filter(models.AuthUser.id == 10000).first()
        if user is not None:
            return user

        user = models.AuthUser(
            id=10000,
            username="test.admin.e03.hr.10000",
            password_hash="test-only-unused-hash",
            role="ADMIN",
            department_id=None,
            district_id=None,
            is_active=True,
        )
        db.add(user)
        db.commit()
        return user


@pytest.fixture
def officer_user(sqlite_session_factory):
    """Create an isolated D001 officer with an active department directory entry."""
    with sqlite_session_factory() as db:
        directory_entry = (
            db.query(models.DepartmentDirectoryEntry)
            .filter(
                models.DepartmentDirectoryEntry.department_id == "D001",
                models.DepartmentDirectoryEntry.is_active.is_(True),
            )
            .first()
        )

        if directory_entry is None:
            db.add(
                models.DepartmentDirectoryEntry(
                    officer_id="test.officer.d001.e03.hr.10001",
                    officer_name="Test D001 Officer",
                    department_id="D001",
                    department="Public Works",
                    jurisdiction=["Ward 1"],
                    role="DEPARTMENT_OFFICER",
                    is_active=True,
                )
            )

        user = db.query(models.AuthUser).filter(models.AuthUser.id == 10001).first()
        if user is None:
            user = models.AuthUser(
                id=10001,
                username="test.officer.d001.e03.hr.10001",
                password_hash="test-only-unused-hash",
                role="DEPARTMENT_OFFICER",
                department_id="D001",
                district_id=None,
                is_active=True,
            )
            db.add(user)

        db.commit()
        return user


@pytest.fixture
def admin_token(admin_user):
    return create_access_token(admin_user.id)


@pytest.fixture
def officer_token(officer_user):
    return create_access_token(officer_user.id)


@pytest.fixture
def human_review_grievance(sqlite_session_factory):
    """Grievance flagged for human review and eligible for task decomposition."""
    grievance = models.Grievance(
        grievance_id="GRV-E03-HR-001",
        complaint_text="Test grievance requiring human review",
        requires_human_review=True,
        review_reason="Potential injection attempt detected",
        task_mode="SINGLE",
        category_id="C003",
        category="Water Supply",
        department_id="D001",
        department="Public Works",
        status="Under Review",
        sensitive=False,
        identity_hiding_required=False,
    )
    with sqlite_session_factory() as db:
        db.add(grievance)
        db.commit()
    return grievance


@pytest.fixture
def normal_grievance(sqlite_session_factory):
    """Grievance without a pending human-review flag."""
    grievance = models.Grievance(
        grievance_id="GRV-E03-NORMAL-001",
        complaint_text="Regular water supply issue",
        requires_human_review=False,
        task_mode="SINGLE",
        category_id="C003",
        category="Water Supply",
        department_id="D001",
        department="Public Works",
        status="Assigned",
        sensitive=False,
        identity_hiding_required=False,
    )
    with sqlite_session_factory() as db:
        db.add(grievance)
        db.commit()
    return grievance


@pytest.fixture
def task_for_human_review_grievance(sqlite_session_factory, human_review_grievance):
    """Task belonging to a flagged grievance and the officer's department."""
    task = models.DepartmentTask(
        task_id="T-E03-HR-001-1",
        grievance_id=human_review_grievance.grievance_id,
        department_id="D001",
        department_name="Public Works",
        status="ASSIGNED",
        is_primary=True,
    )
    with sqlite_session_factory() as db:
        db.add(task)
        db.commit()
    return task


@pytest.fixture
def task_for_normal_grievance(sqlite_session_factory, normal_grievance):
    """Task belonging to a normal grievance and the officer's department."""
    task = models.DepartmentTask(
        task_id="T-E03-NORMAL-001-1",
        grievance_id=normal_grievance.grievance_id,
        department_id="D001",
        department_name="Public Works",
        status="ASSIGNED",
        is_primary=True,
    )
    with sqlite_session_factory() as db:
        db.add(task)
        db.commit()
    return task


# ---------------------------------------------------------------------------
# Officer queue and read behavior
# ---------------------------------------------------------------------------


def test_officer_queue_excludes_human_review_tasks(
    client,
    officer_token,
    human_review_grievance,
    normal_grievance,
    task_for_human_review_grievance,
    task_for_normal_grievance,
):
    """Officer task queue excludes tasks for flagged grievances."""
    response = client.get(
        "/officer/tasks/queue",
        headers={"Authorization": f"Bearer {officer_token}"},
    )

    assert response.status_code == 200, response.text
    task_ids = [t["task_id"] for t in response.json()["tasks"]]
    assert "T-E03-NORMAL-001-1" in task_ids
    assert "T-E03-HR-001-1" not in task_ids


def test_officer_cannot_view_task_for_human_review_grievance(
    client,
    officer_token,
    task_for_human_review_grievance,
):
    """Officer cannot view a task while its grievance requires review."""
    response = client.get(
        f"/officer/tasks/{task_for_human_review_grievance.task_id}",
        headers={"Authorization": f"Bearer {officer_token}"},
    )

    assert response.status_code == 403, response.text
    data = response.json()
    assert "requires human review clearance" in data["detail"].lower()
    assert "view_task" in data["detail"]


def test_officer_can_view_task_for_normal_grievance(
    client,
    officer_token,
    task_for_normal_grievance,
):
    response = client.get(
        f"/officer/tasks/{task_for_normal_grievance.task_id}",
        headers={"Authorization": f"Bearer {officer_token}"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["task_id"] == task_for_normal_grievance.task_id


# ---------------------------------------------------------------------------
# Officer mutations blocked while review is pending
# ---------------------------------------------------------------------------


def test_officer_cannot_update_task_status_for_human_review_grievance(
    client,
    officer_token,
    task_for_human_review_grievance,
    sqlite_session_factory,
):
    response = client.patch(
        f"/officer/tasks/{task_for_human_review_grievance.task_id}/status",
        json={"new_status": "IN_PROGRESS", "note": "Starting work"},
        headers={"Authorization": f"Bearer {officer_token}"},
    )

    assert response.status_code == 403, response.text
    data = response.json()
    assert "requires human review clearance" in data["detail"].lower()
    assert "update_task_status" in data["detail"]

    with sqlite_session_factory() as db:
        task = (
            db.query(models.DepartmentTask)
            .filter(models.DepartmentTask.task_id == task_for_human_review_grievance.task_id)
            .one()
        )
        grievance = (
            db.query(models.Grievance)
            .filter(models.Grievance.grievance_id == task.grievance_id)
            .one()
        )
        assert task.status == "ASSIGNED"
        assert grievance.requires_human_review is True


def test_officer_can_update_task_status_for_normal_grievance(
    client,
    officer_token,
    task_for_normal_grievance,
):
    response = client.patch(
        f"/officer/tasks/{task_for_normal_grievance.task_id}/status",
        json={"new_status": "IN_PROGRESS", "note": "Starting work"},
        headers={"Authorization": f"Bearer {officer_token}"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "IN_PROGRESS"


def test_officer_cannot_complete_task_for_human_review_grievance(
    client,
    officer_token,
    task_for_human_review_grievance,
    sqlite_session_factory,
):
    with sqlite_session_factory() as db:
        task = (
            db.query(models.DepartmentTask)
            .filter(models.DepartmentTask.task_id == task_for_human_review_grievance.task_id)
            .one()
        )
        task.status = "IN_PROGRESS"
        db.commit()

    response = client.patch(
        f"/officer/tasks/{task_for_human_review_grievance.task_id}/status",
        json={"new_status": "COMPLETED", "note": "Work finished"},
        headers={"Authorization": f"Bearer {officer_token}"},
    )

    assert response.status_code == 403, response.text
    assert "requires human review clearance" in response.json()["detail"].lower()

    with sqlite_session_factory() as db:
        task = (
            db.query(models.DepartmentTask)
            .filter(models.DepartmentTask.task_id == task_for_human_review_grievance.task_id)
            .one()
        )
        assert task.status == "IN_PROGRESS"
        assert task.completed_at is None


def test_officer_cannot_handoff_task_for_human_review_grievance(
    client,
    officer_token,
    task_for_human_review_grievance,
    sqlite_session_factory,
):
    response = client.post(
        f"/officer/tasks/{task_for_human_review_grievance.task_id}/handoff",
        json={
            "to_department_id": "D002",
            "to_department_name": "Water Operations",
            "reason": "Need specialized team",
        },
        headers={"Authorization": f"Bearer {officer_token}"},
    )

    assert response.status_code == 403, response.text
    data = response.json()
    assert "requires human review clearance" in data["detail"].lower()
    assert "handoff_task" in data["detail"]

    with sqlite_session_factory() as db:
        tasks = (
            db.query(models.DepartmentTask)
            .filter(
                models.DepartmentTask.grievance_id
                == task_for_human_review_grievance.grievance_id
            )
            .all()
        )
        assert [task.task_id for task in tasks] == [task_for_human_review_grievance.task_id]
        assert tasks[0].status == "ASSIGNED"
        assert tasks[0].hand_off_count == 0


def test_officer_can_handoff_task_for_normal_grievance(
    client,
    officer_token,
    task_for_normal_grievance,
):
    response = client.post(
        f"/officer/tasks/{task_for_normal_grievance.task_id}/handoff",
        json={
            "to_department_id": "D002",
            "to_department_name": "Water Operations",
            "reason": "Need specialized team",
        },
        headers={"Authorization": f"Bearer {officer_token}"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["success"] is True


def test_human_review_error_message_includes_guidance(
    client,
    officer_token,
    task_for_human_review_grievance,
):
    response = client.patch(
        f"/officer/tasks/{task_for_human_review_grievance.task_id}/status",
        json={"new_status": "IN_PROGRESS", "note": "Starting work"},
        headers={"Authorization": f"Bearer {officer_token}"},
    )

    assert response.status_code == 403, response.text
    error_msg = response.json()["detail"].lower()
    assert "task operation" in error_msg
    assert "blocked" in error_msg
    assert "requires human review" in error_msg
    assert "clearance" in error_msg
    assert "authorized admin" in error_msg


# ---------------------------------------------------------------------------
# Admin read allowed; admin task mutations blocked while review is pending
# ---------------------------------------------------------------------------


def test_admin_can_view_task_for_human_review_grievance(
    client,
    admin_token,
    task_for_human_review_grievance,
):
    response = client.get(
        f"/admin/tasks/{task_for_human_review_grievance.task_id}",
        headers={"Authorization": f"Bearer {admin_token}"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["task_id"] == task_for_human_review_grievance.task_id


def test_admin_cannot_update_task_status_for_human_review_grievance(
    client,
    admin_token,
    task_for_human_review_grievance,
    sqlite_session_factory,
):
    response = client.patch(
        f"/admin/tasks/{task_for_human_review_grievance.task_id}/status",
        json={"new_status": "IN_PROGRESS", "note": "Admin override attempt"},
        headers={"Authorization": f"Bearer {admin_token}"},
    )

    assert response.status_code == 403, response.text
    data = response.json()
    assert "requires human review clearance" in data["detail"].lower()
    assert "update_task_status" in data["detail"]

    with sqlite_session_factory() as db:
        task = (
            db.query(models.DepartmentTask)
            .filter(models.DepartmentTask.task_id == task_for_human_review_grievance.task_id)
            .one()
        )
        grievance = (
            db.query(models.Grievance)
            .filter(models.Grievance.grievance_id == task.grievance_id)
            .one()
        )
        assert task.status == "ASSIGNED"
        assert grievance.requires_human_review is True


def test_admin_cannot_handoff_task_for_human_review_grievance(
    client,
    admin_token,
    task_for_human_review_grievance,
    sqlite_session_factory,
):
    response = client.post(
        f"/admin/tasks/{task_for_human_review_grievance.task_id}/handoff",
        json={
            "to_department_id": "D002",
            "to_department_name": "Water Operations",
            "reason": "Need specialized team",
        },
        headers={"Authorization": f"Bearer {admin_token}"},
    )

    assert response.status_code == 403, response.text
    data = response.json()
    assert "requires human review clearance" in data["detail"].lower()
    assert "handoff_task" in data["detail"]

    with sqlite_session_factory() as db:
        tasks = (
            db.query(models.DepartmentTask)
            .filter(
                models.DepartmentTask.grievance_id
                == task_for_human_review_grievance.grievance_id
            )
            .all()
        )
        assert [task.task_id for task in tasks] == [task_for_human_review_grievance.task_id]
        assert tasks[0].status == "ASSIGNED"
        assert tasks[0].hand_off_count == 0


def test_admin_cannot_create_tasks_for_human_review_grievance(
    client,
    admin_token,
    human_review_grievance,
    sqlite_session_factory,
):
    response = client.post(
        f"/admin/grievances/{human_review_grievance.grievance_id}/tasks",
        headers={"Authorization": f"Bearer {admin_token}"},
    )

    assert response.status_code == 403, response.text
    data = response.json()
    assert "requires human review clearance" in data["detail"].lower()
    assert "create_tasks" in data["detail"]

    with sqlite_session_factory() as db:
        grievance = (
            db.query(models.Grievance)
            .filter(
                models.Grievance.grievance_id == human_review_grievance.grievance_id
            )
            .one()
        )
        task_count = (
            db.query(models.DepartmentTask)
            .filter(
                models.DepartmentTask.grievance_id
                == human_review_grievance.grievance_id
            )
            .count()
        )
        assert grievance.task_mode == "SINGLE"
        assert grievance.requires_human_review is True
        assert task_count == 0


def test_admin_cannot_resolve_grievance_while_human_review_pending(
    client,
    admin_token,
    human_review_grievance,
    task_for_human_review_grievance,
    sqlite_session_factory,
):
    """E01 resolution safeguard remains intact even if tasks are complete."""
    with sqlite_session_factory() as db:
        task = (
            db.query(models.DepartmentTask)
            .filter(models.DepartmentTask.task_id == task_for_human_review_grievance.task_id)
            .one()
        )
        task.status = "COMPLETED"
        db.commit()

    response = client.patch(
        f"/officer/grievances/{human_review_grievance.grievance_id}/status",
        json={"new_status": "Resolved", "note": "Admin override attempt"},
        headers={"Authorization": f"Bearer {admin_token}"},
    )

    assert response.status_code == 403, response.text
    assert "resolution is blocked" in response.json()["detail"].lower()


# ---------------------------------------------------------------------------
# Explicit, auditable complete-review clearance workflow
# ---------------------------------------------------------------------------


def test_admin_complete_review_clears_flag_with_audit_without_resolving(
    client,
    admin_token,
    admin_user,
    human_review_grievance,
    sqlite_session_factory,
):
    response = client.post(
        f"/admin/grievances/{human_review_grievance.grievance_id}/complete-review",
        json={"note": "Reviewed and cleared by admin"},
        headers={"Authorization": f"Bearer {admin_token}"},
    )

    assert response.status_code == 200, response.text
    data = response.json()
    assert data == {
        "grievance_id": human_review_grievance.grievance_id,
        "review_state": "COMPLETED",
        "requires_human_review": False,
        "status": "Under Review",
    }

    with sqlite_session_factory() as db:
        grievance = (
            db.query(models.Grievance)
            .filter(
                models.Grievance.grievance_id == human_review_grievance.grievance_id
            )
            .one()
        )
        assert grievance.requires_human_review is False
        assert grievance.status == "Under Review"
        audit = (
            db.query(models.AuditLog)
            .filter(
                models.AuditLog.action == "HUMAN_REVIEW_COMPLETED",
                models.AuditLog.entity_type == "grievance",
                models.AuditLog.entity_id == human_review_grievance.grievance_id,
            )
            .one()
        )
        assert audit.performed_by == admin_user.username
        assert audit.status == "SUCCESS"
        assert "Reviewed and cleared by admin" in audit.details


def test_officer_cannot_clear_human_review_flag(
    client,
    officer_token,
    human_review_grievance,
    sqlite_session_factory,
):
    response = client.post(
        f"/admin/grievances/{human_review_grievance.grievance_id}/complete-review",
        json={"note": "Officer attempt to clear review"},
        headers={"Authorization": f"Bearer {officer_token}"},
    )

    assert response.status_code == 403, response.text
    with sqlite_session_factory() as db:
        grievance = (
            db.query(models.Grievance)
            .filter(
                models.Grievance.grievance_id == human_review_grievance.grievance_id
            )
            .one()
        )
        audit_count = (
            db.query(models.AuditLog)
            .filter(
                models.AuditLog.action == "HUMAN_REVIEW_COMPLETED",
                models.AuditLog.entity_id == human_review_grievance.grievance_id,
            )
            .count()
        )
        assert grievance.requires_human_review is True
        assert audit_count == 0


def test_admin_can_create_tasks_after_complete_review(
    client,
    admin_token,
    human_review_grievance,
    sqlite_session_factory,
):
    clearance = client.post(
        f"/admin/grievances/{human_review_grievance.grievance_id}/complete-review",
        json={"note": "Clearance granted for task decomposition"},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert clearance.status_code == 200, clearance.text

    response = client.post(
        f"/admin/grievances/{human_review_grievance.grievance_id}/tasks",
        headers={"Authorization": f"Bearer {admin_token}"},
    )

    assert response.status_code == 200, response.text
    data = response.json()
    assert data["grievance_task_mode"] == "MULTI_TASK"
    assert data["total_count"] == 2
    assert {task["department_id"] for task in data["tasks"]} == {"D022", "D021"}

    with sqlite_session_factory() as db:
        grievance = (
            db.query(models.Grievance)
            .filter(
                models.Grievance.grievance_id == human_review_grievance.grievance_id
            )
            .one()
        )
        assert grievance.requires_human_review is False
        assert (
            db.query(models.DepartmentTask)
            .filter(
                models.DepartmentTask.grievance_id
                == human_review_grievance.grievance_id
            )
            .count()
            == 2
        )


def test_admin_can_update_and_handoff_task_after_complete_review(
    client,
    admin_token,
    human_review_grievance,
    task_for_human_review_grievance,
):
    clearance = client.post(
        f"/admin/grievances/{human_review_grievance.grievance_id}/complete-review",
        json={"note": "Clearance granted for task workflow"},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert clearance.status_code == 200, clearance.text

    update_response = client.patch(
        f"/admin/tasks/{task_for_human_review_grievance.task_id}/status",
        json={"new_status": "IN_PROGRESS", "note": "Cleared for work"},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert update_response.status_code == 200, update_response.text
    assert update_response.json()["status"] == "IN_PROGRESS"

    handoff_response = client.post(
        f"/admin/tasks/{task_for_human_review_grievance.task_id}/handoff",
        json={
            "to_department_id": "D002",
            "to_department_name": "Water Operations",
            "reason": "Need specialized team",
        },
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert handoff_response.status_code == 200, handoff_response.text
    assert handoff_response.json()["success"] is True


def test_officer_can_access_task_after_admin_complete_review(
    client,
    admin_token,
    officer_token,
    human_review_grievance,
    task_for_human_review_grievance,
    sqlite_session_factory,
):
    clearance = client.post(
        f"/admin/grievances/{human_review_grievance.grievance_id}/complete-review",
        json={"note": "Reviewed; officer may proceed"},
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    assert clearance.status_code == 200, clearance.text

    view_response = client.get(
        f"/officer/tasks/{task_for_human_review_grievance.task_id}",
        headers={"Authorization": f"Bearer {officer_token}"},
    )
    assert view_response.status_code == 200, view_response.text
    assert view_response.json()["task_id"] == task_for_human_review_grievance.task_id

    update_response = client.patch(
        f"/officer/tasks/{task_for_human_review_grievance.task_id}/status",
        json={"new_status": "IN_PROGRESS", "note": "Now cleared to work"},
        headers={"Authorization": f"Bearer {officer_token}"},
    )
    assert update_response.status_code == 200, update_response.text
    assert update_response.json()["status"] == "IN_PROGRESS"

    with sqlite_session_factory() as db:
        grievance = (
            db.query(models.Grievance)
            .filter(
                models.Grievance.grievance_id == human_review_grievance.grievance_id
            )
            .one()
        )
        assert grievance.requires_human_review is False
