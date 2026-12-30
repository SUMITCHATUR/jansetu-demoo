from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import models
from auth import AuthRole, create_auth_user, create_access_token
from database import Base, get_db


@pytest.fixture
def officer_fixture(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "AUTH_TOKEN_SECRET",
        "test-only-k7-officer-signing-secret-with-enough-length",
    )
    engine = create_engine(
        f"sqlite:///{tmp_path / 'k7_officer.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    with factory() as db:
        dataset = models.CategoryMasterDataset(
            source_format="json",
            raw_content="[]",
            record_count=2,
            is_active=True,
            uploaded_by="isolated-test",
        )
        db.add(dataset)
        db.flush()

        db.add_all(
            [
                models.DepartmentDirectoryEntry(
                    officer_id="WATER-OFFICER",
                    officer_name="Water Officer",
                    department_id="EVAL-DEPT-WATER",
                    department="Water Supply Evaluation Desk",
                    jurisdiction=["Demo Village, Nanded district, Maharashtra"],
                    role="Department Officer",
                    contact_channel="DEV_MOCK_ADAPTER",
                    is_active=True,
                ),
                models.DepartmentDirectoryEntry(
                    officer_id="ROADS-OFFICER",
                    officer_name="Roads Officer",
                    department_id="EVAL-DEPT-ROADS",
                    department="Roads & Public Works Evaluation Desk",
                    jurisdiction=["Demo Village, Nanded district, Maharashtra"],
                    role="Department Officer",
                    contact_channel="DEV_MOCK_ADAPTER",
                    is_active=True,
                ),
            ]
        )
        for department_id, department, category_id in (
            (
                "EVAL-DEPT-WATER",
                "Water Supply Evaluation Desk",
                "EVAL-CAT-WATER-001",
            ),
            (
                "EVAL-DEPT-ROADS",
                "Roads & Public Works Evaluation Desk",
                "EVAL-CAT-ROADS-001",
            ),
        ):
            db.add(
                models.CategoryMasterEntry(
                    dataset_id=dataset.id,
                    category_id=category_id,
                    category=(
                        "Water Supply"
                        if department_id == "EVAL-DEPT-WATER"
                        else "Roads & Public Works"
                    ),
                    subcategory=(
                        "Water Supply Interruption"
                        if department_id == "EVAL-DEPT-WATER"
                        else "Potholes and road damage"
                    ),
                    department_id=department_id,
                    department=department,
                    jurisdiction=["Demo Village, Nanded district, Maharashtra"],
                    sla_days=3 if department_id == "EVAL-DEPT-WATER" else 5,
                    sensitive=False,
                    identity_hiding_required=False,
                    is_active=True,
                )
            )
        db.flush()

        water_officer = create_auth_user(
            db,
            username="water_officer",
            password="isolated-water-password-2026",
            role=AuthRole.DEPARTMENT_OFFICER,
            department_id="EVAL-DEPT-WATER",
        )
        inactive_officer = create_auth_user(
            db,
            username="inactive_officer",
            password="isolated-inactive-password-2026",
            role=AuthRole.DEPARTMENT_OFFICER,
            department_id="EVAL-DEPT-WATER",
        )
        inactive_officer.is_active = False
        collector = create_auth_user(
            db,
            username="district_collector",
            password="isolated-collector-password-2026",
            role=AuthRole.COLLECTOR,
            district_id="EVAL-DISTRICT-NANDED",
        )
        admin = create_auth_user(
            db,
            username="jansetu_admin",
            password="isolated-admin-password-2026",
            role=AuthRole.ADMIN,
        )
        db.add_all([water_officer, inactive_officer, collector, admin])
        db.flush()

        now = datetime.now(timezone.utc)
        water = models.Grievance(
            grievance_id="K7-WATER-001",
            complaint_text="No drinking water in Demo Village.",
            location="Demo Village, Nanded district, Maharashtra",
            category="Water Supply",
            department="Water Supply Evaluation Desk",
            category_id="EVAL-CAT-WATER-001",
            department_id="EVAL-DEPT-WATER",
            policy_status="APPROVED",
            status="Assigned",
            sensitive=False,
            identity_hiding_required=False,
            requires_human_review=False,
            ai_intake_assessment={
                "complaint_summary": "Water interruption reported by 9876543210.",
                "sentiment": "NEGATIVE",
                "ai_suggested_category": "Water Supply Interruption",
                "category_confidence_estimate": 0.73,
            },
            sla_days=3,
            due_at=now + timedelta(days=3),
            sla_status="ON_TRACK",
        )
        roads = models.Grievance(
            grievance_id="K7-ROADS-001",
            complaint_text="Potholes damage the main road.",
            location="Demo Village, Nanded district, Maharashtra",
            category="Roads & Public Works",
            department="Roads & Public Works Evaluation Desk",
            category_id="EVAL-CAT-ROADS-001",
            department_id="EVAL-DEPT-ROADS",
            policy_status="APPROVED",
            status="Assigned",
            sensitive=False,
            identity_hiding_required=False,
            requires_human_review=False,
            sla_days=5,
            due_at=now + timedelta(days=5),
            sla_status="ON_TRACK",
        )
        sensitive = models.Grievance(
            grievance_id="K7-SENSITIVE-001",
            complaint_text="Sensitive Water Supply complaint.",
            location="Demo Village, Nanded district, Maharashtra",
            category="Water Supply",
            department="Water Supply Evaluation Desk",
            category_id="EVAL-CAT-WATER-001",
            department_id="EVAL-DEPT-WATER",
            policy_status="APPROVED",
            status="Under Review",
            sensitive=True,
            identity_hiding_required=True,
            requires_human_review=True,
            sla_days=None,
            due_at=None,
            sla_status="SLA_UNAVAILABLE",
        )
        db.add_all([water, roads, sensitive])
        db.flush()

        db.add_all(
            [
                models.StatusHistory(
                    grievance_pk=water.id,
                    old_status=None,
                    new_status="Registered",
                    changed_by="System",
                    note="Registered in isolated fixture.",
                ),
                models.StatusHistory(
                    grievance_pk=water.id,
                    old_status="Registered",
                    new_status="Assigned",
                    changed_by="AI_SYSTEM",
                    note="Assigned in isolated fixture.",
                ),
                models.ActionExecution(
                    idempotency_key="K7-WATER-001:assign_department",
                    grievance_id="K7-WATER-001",
                    action_name="assign_department",
                    actor="AI_SYSTEM",
                    status="SUCCESS",
                    attempt_count=1,
                    details="Assigned isolated Water Supply department.",
                ),
                models.AuditLog(
                    action="DEPARTMENT_ASSIGNED",
                    entity_type="grievance",
                    entity_id="K7-WATER-001",
                    performed_by="AI_SYSTEM",
                    details="Assigned EVAL-DEPT-WATER.",
                    status="SUCCESS",
                ),
            ]
        )
        db.commit()

        ids = {
            "water_officer": water_officer.id,
            "inactive_officer": inactive_officer.id,
            "collector": collector.id,
            "admin": admin.id,
        }

    from main import app

    previous_lifespan = app.router.lifespan_context
    previous_overrides = app.dependency_overrides.copy()

    from conftest import _isolated_test_lifespan

    app.router.lifespan_context = _isolated_test_lifespan

    def override_get_db():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            yield client, factory, ids
    finally:
        app.router.lifespan_context = previous_lifespan
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)
        engine.dispose()


def _officer_headers(client):
    response = client.post(
        "/auth/login",
        json={
            "username": "water_officer",
            "password": "isolated-water-password-2026",
        },
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_officer_login_valid_invalid_and_inactive(officer_fixture):
    client, _factory, _ids = officer_fixture

    valid = client.post(
        "/auth/login",
        json={
            "username": "water_officer",
            "password": "isolated-water-password-2026",
        },
    )
    assert valid.status_code == 200
    assert valid.json()["user"]["role"] == "DEPARTMENT_OFFICER"
    assert valid.json()["user"]["department_id"] == "EVAL-DEPT-WATER"

    invalid = client.post(
        "/auth/login",
        json={
            "username": "water_officer",
            "password": "wrong-password",
        },
    )
    assert invalid.status_code == 401

    inactive = client.post(
        "/auth/login",
        json={
            "username": "inactive_officer",
            "password": "isolated-inactive-password-2026",
        },
    )
    assert inactive.status_code == 401

    headers = {"Authorization": f"Bearer {valid.json()['access_token']}"}
    current = client.get("/auth/me", headers=headers)
    assert current.status_code == 200
    assert current.json()["department_id"] == "EVAL-DEPT-WATER"


def test_missing_bearer_token_is_rejected(officer_fixture):
    client, _factory, _ids = officer_fixture
    assert client.get("/grievances").status_code == 401
    assert client.patch(
        "/officer/grievances/K7-WATER-001/status",
        json={"new_status": "In Progress"},
    ).status_code == 401


def test_officer_list_detail_cross_department_and_evidence(officer_fixture):
    client, _factory, _ids = officer_fixture
    headers = _officer_headers(client)

    listing = client.get("/grievances", headers=headers)
    assert listing.status_code == 200
    assert [row["grievance_id"] for row in listing.json()] == ["K7-WATER-001"]
    assert "ai_intake_assessment" not in listing.json()[0]

    detail = client.get("/grievances/K7-WATER-001", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["department_id"] == "EVAL-DEPT-WATER"
    assessment = detail.json()["ai_intake_assessment"]
    assert assessment["sentiment"] == "NEGATIVE"
    assert assessment["category_confidence_estimate"] == 0.73
    assert "ai_suggested_category" not in assessment
    assert "9876543210" not in assessment["complaint_summary"]

    admin_detail_route = client.get(
        "/admin/grievances/K7-WATER-001",
        headers=headers,
    )
    assert admin_detail_route.status_code == 200
    assert admin_detail_route.json()["ai_intake_assessment"] == assessment

    cross = client.get("/grievances/K7-ROADS-001", headers=headers)
    assert cross.status_code == 404

    evidence = client.get(
        "/admin/grievances/K7-WATER-001/evidence",
        headers=headers,
    )
    assert evidence.status_code == 200
    assert evidence.json() == []


def test_status_updates_audit_history_and_invalid_transition(officer_fixture):
    client, factory, _ids = officer_fixture
    headers = _officer_headers(client)

    changed = client.patch(
        "/officer/grievances/K7-WATER-001/status",
        headers=headers,
        json={
            "new_status": "In Progress",
            "changed_by": "spoofed-actor",
            "note": "Officer began work.",
        },
    )
    assert changed.status_code == 200
    assert changed.json()["current_status"] == "In Progress"

    invalid = client.patch(
        "/officer/grievances/K7-WATER-001/status",
        headers=headers,
        json={
            "new_status": "Assigned",
            "note": "Invalid backwards transition.",
        },
    )
    assert invalid.status_code == 400

    with factory() as db:
        grievance = db.query(models.Grievance).filter_by(
            grievance_id="K7-WATER-001"
        ).one()
        latest_history = (
            db.query(models.StatusHistory)
            .join(models.Grievance)
            .filter(models.Grievance.grievance_id == "K7-WATER-001")
            .order_by(models.StatusHistory.id.desc())
            .first()
        )
        assert grievance.status == "In Progress"
        assert latest_history.changed_by == "water_officer"

        audit = (
            db.query(models.AuditLog)
            .filter(
                models.AuditLog.entity_id == "K7-WATER-001",
                models.AuditLog.action == "STATUS_UPDATED",
            )
            .order_by(models.AuditLog.id.desc())
            .first()
        )
        assert audit is not None
        assert audit.performed_by == "water_officer"


def test_action_history_and_audit_history_endpoints(officer_fixture):
    client, _factory, _ids = officer_fixture
    officer_headers = _officer_headers(client)

    assert client.get(
        "/admin/grievances/K7-WATER-001/actions",
        headers=officer_headers,
    ).status_code == 403
    assert client.get(
        "/admin/audit-logs/K7-WATER-001",
        headers=officer_headers,
    ).status_code == 403

    login = client.post(
        "/auth/login",
        json={
            "username": "jansetu_admin",
            "password": "isolated-admin-password-2026",
        },
    )
    assert login.status_code == 200
    admin_headers = {
        "Authorization": f"Bearer {login.json()['access_token']}"
    }

    actions = client.get(
        "/admin/grievances/K7-WATER-001/actions",
        headers=admin_headers,
    )
    assert actions.status_code == 200
    assert actions.json()["grievance_id"] == "K7-WATER-001"
    assert any(
        action["action_name"] == "assign_department"
        for action in actions.json()["actions"]
    )

    audit = client.get(
        "/admin/audit-logs/K7-WATER-001",
        headers=admin_headers,
    )
    assert audit.status_code == 200
    assert any(
        row["action"] == "DEPARTMENT_ASSIGNED"
        for row in audit.json()
    )


def test_human_review_and_sensitive_cases_remain_protected(officer_fixture):
    client, _factory, _ids = officer_fixture
    headers = _officer_headers(client)

    detail = client.get(
        "/grievances/K7-SENSITIVE-001",
        headers=headers,
    )
    assert detail.status_code == 404

    resolved = client.patch(
        "/officer/grievances/K7-SENSITIVE-001/status",
        headers=headers,
        json={"new_status": "Resolved"},
    )
    assert resolved.status_code == 404


def test_role_rejections_and_sla_visibility(officer_fixture):
    client, factory, ids = officer_fixture
    headers = _officer_headers(client)

    assert client.get("/admin/directory", headers=headers).status_code == 403
    assert client.get("/admin/sla/overview", headers=headers).status_code == 403
    assert client.get(
        "/admin/audit-logs/K7-WATER-001",
        headers=headers,
    ).status_code == 403
    assert client.patch(
        "/officer/grievances/K7-ROADS-001/status",
        headers=headers,
        json={"new_status": "In Progress"},
    ).status_code == 404

    sla = client.get(
        "/admin/sla/grievances/K7-WATER-001",
        headers=headers,
    )
    assert sla.status_code == 200
    assert sla.json()["sla_days"] == 3
    assert sla.json()["due_at"] is not None

    collector_login = client.post(
        "/auth/login",
        json={
            "username": "district_collector",
            "password": "isolated-collector-password-2026",
        },
    )
    assert collector_login.status_code == 200
    collector_headers = {
        "Authorization": f"Bearer {collector_login.json()['access_token']}"
    }
    assert client.patch(
        "/officer/grievances/K7-WATER-001/status",
        headers=collector_headers,
        json={"new_status": "In Progress"},
    ).status_code == 403

    admin_login = client.post(
        "/auth/login",
        json={
            "username": "jansetu_admin",
            "password": "isolated-admin-password-2026",
        },
    )
    assert admin_login.status_code == 200
    admin_headers = {
        "Authorization": f"Bearer {admin_login.json()['access_token']}"
    }
    assert client.get("/admin/directory", headers=admin_headers).status_code == 200


def test_reopen_preserves_original_sla_deadline(officer_fixture):
    client, factory, _ids = officer_fixture
    headers = _officer_headers(client)

    in_progress = client.patch(
        "/officer/grievances/K7-WATER-001/status",
        headers=headers,
        json={"new_status": "In Progress", "note": "Work started."},
    )
    assert in_progress.status_code == 200

    resolved = client.patch(
        "/officer/grievances/K7-WATER-001/status",
        headers=headers,
        json={"new_status": "Resolved", "note": "Isolated resolution."},
    )
    assert resolved.status_code == 200

    with factory() as db:
        original = db.query(models.Grievance).filter_by(
            grievance_id="K7-WATER-001"
        ).one().due_at
        original_iso = original.isoformat()

    reopened = client.post(
        "/grievances/K7-WATER-001/reopen",
        headers=headers,
        json={"reason": "Citizen-equivalent isolated reopen."},
    )
    assert reopened.status_code == 200

    with factory() as db:
        grievance = db.query(models.Grievance).filter_by(
            grievance_id="K7-WATER-001"
        ).one()
        assert grievance.status == "Reopened"
        assert grievance.due_at.isoformat() == original_iso
