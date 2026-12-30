from __future__ import annotations

from datetime import datetime, timedelta, timezone
from contextlib import asynccontextmanager

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import models
from auth import AuthRole, create_auth_user
from database import Base, get_db


@asynccontextmanager
async def _isolated_lifespan(_app):
    yield


@pytest.fixture
def collector_fixture(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "AUTH_TOKEN_SECRET",
        "test-only-k8-collector-signing-secret-with-enough-length",
    )
    monkeypatch.setenv("SLA_DAY_CONVENTION", "calendar_days")
    monkeypatch.setenv("AT_RISK_WINDOW_HOURS", "24")
    engine = create_engine(
        f"sqlite:///{tmp_path / 'k8_collector.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    now = datetime.now(timezone.utc)

    department_names = [
        "Water Supply Evaluation Desk",
        "Roads & Public Works Evaluation Desk",
        "Sanitation Evaluation Desk",
        "Electricity Evaluation Desk",
        "Agriculture Evaluation Desk",
        "Health Evaluation Desk",
        "Education Evaluation Desk",
        "Drainage Evaluation Desk",
        "Street Lighting Evaluation Desk",
    ]

    with factory() as db:
        collector = create_auth_user(
            db,
            username="district_collector",
            password="isolated-collector-password-2026",
            role=AuthRole.COLLECTOR,
            district_id="EVAL-DISTRICT-NANDED",
        )
        inactive = create_auth_user(
            db,
            username="inactive_collector",
            password="isolated-inactive-collector-2026",
            role=AuthRole.COLLECTOR,
            district_id="EVAL-DISTRICT-OTHER",
        )
        inactive.is_active = False
        db.add_all([collector, inactive])

        for index, department in enumerate(department_names, start=1):
            department_id = f"EVAL-DEPT-{index:02d}"
            status = (
                "Resolved"
                if index == 1
                else "In Progress"
                if index in {2, 3, 4, 5}
                else "Assigned"
                if index in {6, 8}
                else "Under Review"
            )
            requires_review = index in {7, 9}
            if index == 7:
                sla_status = "SLA_UNAVAILABLE"
                due_at = now + timedelta(days=3)
            elif index == 9:
                sla_status = "SLA_UNAVAILABLE"
                due_at = now + timedelta(hours=12)
            elif index == 8:
                sla_status = "ON_TRACK"
                due_at = now + timedelta(days=5)
            elif index == 1:
                sla_status = "RESOLVED"
                due_at = now - timedelta(days=1)
            elif index == 2:
                sla_status = "BREACHED"
                due_at = now - timedelta(hours=12)
            elif index == 6:
                sla_status = "AT_RISK"
                due_at = now + timedelta(hours=12)
            else:
                sla_status = "ON_TRACK"
                due_at = now + timedelta(days=5)

            db.add(
                models.Grievance(
                    grievance_id=f"K8-GRV-{index:02d}",
                    complaint_text=f"District fixture complaint for {department}.",
                    location="Demo Village, Nanded district, Maharashtra",
                    category=f"Category {index}",
                    department=department,
                    department_id=department_id,
                    district_id=(
                        "EVAL-DISTRICT-NANDED"
                        if index <= 8
                        else "EVAL-DISTRICT-OTHER"
                    ),
                    category_id=f"EVAL-CAT-{index:02d}",
                    policy_status=(
                        "HUMAN_REVIEW_REQUIRED"
                        if requires_review
                        else "APPROVED"
                    ),
                    status=status,
                    sensitive=index in {7, 9},
                    identity_hiding_required=index == 7,
                    requires_human_review=requires_review,
                    ai_intake_assessment=(
                        {
                            "complaint_summary": "Sensitive summary must not be disclosed.",
                            "sentiment": "NEGATIVE",
                            "ai_suggested_category": "Category 7",
                            "category_confidence_estimate": 0.91,
                        }
                        if index == 7
                        else None
                    ),
                    sla_days=3,
                    due_at=due_at,
                    sla_status=sla_status,
                )
            )
        db.commit()
        collector_id = collector.id

    from main import app

    previous_lifespan = app.router.lifespan_context
    previous_overrides = app.dependency_overrides.copy()
    app.router.lifespan_context = _isolated_lifespan

    def override_get_db():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = override_get_db

    try:
        with TestClient(app) as client:
            yield client, factory, collector_id
    finally:
        app.router.lifespan_context = previous_lifespan
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)
        engine.dispose()


def _collector_headers(client):
    response = client.post(
        "/auth/login",
        json={
            "username": "district_collector",
            "password": "isolated-collector-password-2026",
        },
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_collector_login_invalid_inactive_and_current_principal(collector_fixture):
    client, _factory, _collector_id = collector_fixture

    valid = client.post(
        "/auth/login",
        json={
            "username": "district_collector",
            "password": "isolated-collector-password-2026",
        },
    )
    assert valid.status_code == 200
    assert valid.json()["user"]["role"] == "COLLECTOR"
    assert valid.json()["user"]["department_id"] is None

    invalid = client.post(
        "/auth/login",
        json={
            "username": "district_collector",
            "password": "wrong-password",
        },
    )
    assert invalid.status_code == 401

    inactive = client.post(
        "/auth/login",
        json={
            "username": "inactive_collector",
            "password": "isolated-inactive-collector-2026",
        },
    )
    assert inactive.status_code == 401

    headers = {"Authorization": f"Bearer {valid.json()['access_token']}"}
    current = client.get("/auth/me", headers=headers)
    assert current.status_code == 200
    assert current.json()["role"] == "COLLECTOR"
    assert current.json()["department_id"] is None
    assert current.json()["district_id"] == "EVAL-DISTRICT-NANDED"


def test_collector_district_sla_aggregates(collector_fixture):
    client, factory, _collector_id = collector_fixture
    headers = _collector_headers(client)

    overview = client.get("/admin/sla/overview", headers=headers)
    assert overview.status_code == 200
    body = overview.json()

    assert body["total_grievances_count"] == 8
    assert body["active_grievances_count"] == 7
    assert body["counts"]["ON_TRACK"] == 4
    assert body["counts"]["AT_RISK"] == 1
    assert body["counts"]["BREACHED"] == 1
    assert body["counts"]["RESOLVED"] == 1
    assert body["counts"]["SLA_UNAVAILABLE"] == 1
    assert body["status_counts"]["Resolved"] == 1
    assert body["status_counts"]["In Progress"] == 4
    assert body["status_counts"]["Assigned"] == 2
    assert body["status_counts"]["Under Review"] == 1
    assert len(body["category_distribution"]) == 8
    assert sum(
        item["count"] for item in body["category_distribution"]
    ) == 8
    assert len(body["department_resolution_performance"]) == 8

    workload = {
        row["department"]: row
        for row in body["department_workload"]
    }
    assert len(workload) == 8
    assert workload["Water Supply Evaluation Desk"]["total"] == 1
    assert workload["Roads & Public Works Evaluation Desk"]["total"] == 1
    assert workload["Sanitation Evaluation Desk"]["total"] == 1
    assert workload["Electricity Evaluation Desk"]["total"] == 1
    assert workload["Agriculture Evaluation Desk"]["total"] == 1
    assert workload["Health Evaluation Desk"]["total"] == 1
    assert workload["Education Evaluation Desk"]["total"] == 1
    assert workload["Drainage Evaluation Desk"]["total"] == 1

    with factory() as db:
        assert db.query(models.Grievance).count() == 9
        assert sum(
            db.query(models.Grievance)
            .filter(models.Grievance.status == "Resolved")
            .count()
            for _ in (0,)
        ) == 1
        assert sum(
            db.query(models.Grievance)
            .filter(models.Grievance.status == "In Progress")
            .count()
            for _ in (0,)
        ) == 4
        assert sum(
            db.query(models.Grievance)
            .filter(models.Grievance.status == "Assigned")
            .count()
            for _ in (0,)
        ) == 2
        assert sum(
            db.query(models.Grievance)
            .filter(models.Grievance.status == "Under Review")
            .count()
            for _ in (0,)
        ) == 2


def test_collector_sla_alerts_and_escalations_are_district_aggregates(
    collector_fixture,
):
    client, factory, _collector_id = collector_fixture
    with factory() as db:
        db.add_all(
            [
                models.SLAAlert(
                    grievance_id="K8-GRV-02",
                    alert_type="BREACHED",
                    alert_status="OPEN",
                    notification_status="RECORDED",
                    idempotency_key="k8-nanded-alert",
                    message="Private grievance message must not be returned.",
                ),
                models.SLAAlert(
                    grievance_id="K8-GRV-09",
                    alert_type="BREACHED",
                    alert_status="OPEN",
                    notification_status="RECORDED",
                    idempotency_key="k8-other-alert",
                    message="Other district private message.",
                ),
                models.SLAEscalation(
                    grievance_id="K8-GRV-02",
                    escalation_level="ADMIN_QUEUE",
                    recipient_name="Private Recipient",
                    notification_status="QUEUED_ADMIN_REVIEW",
                    idempotency_key="k8-nanded-escalation",
                    action_result="Private grievance action result.",
                ),
                models.SLAEscalation(
                    grievance_id="K8-GRV-09",
                    escalation_level="ADMIN_QUEUE",
                    recipient_name="Other District Recipient",
                    notification_status="QUEUED_ADMIN_REVIEW",
                    idempotency_key="k8-other-escalation",
                    action_result="Other district action result.",
                ),
            ]
        )
        db.commit()

    headers = _collector_headers(client)
    alerts = client.get("/admin/sla/alerts", headers=headers)
    escalations = client.get("/admin/sla/escalations", headers=headers)

    assert alerts.status_code == 200
    assert alerts.json() == [
        {
            "department": "Roads & Public Works Evaluation Desk",
            "alert_type": "BREACHED",
            "alert_status": "OPEN",
            "count": 1,
        }
    ]
    assert escalations.status_code == 200
    assert escalations.json() == [
        {
            "department": "Roads & Public Works Evaluation Desk",
            "escalation_level": "ADMIN_QUEUE",
            "notification_status": "QUEUED_ADMIN_REVIEW",
            "count": 1,
        }
    ]


def test_collector_human_review_is_minimized_and_private_data_hidden(
    collector_fixture,
):
    client, _factory, _collector_id = collector_fixture
    headers = _collector_headers(client)

    reviews = client.get("/admin/grievances", headers=headers)
    assert reviews.status_code == 200
    rows = reviews.json()
    assert len(rows) == 1
    assert {row["grievance_id"] for row in rows} == {"K8-GRV-07"}
    assert rows[0]["sensitive"] is True
    assert rows[0]["identity_hiding_required"] is True
    assert rows[0]["policy_status"] == "HUMAN_REVIEW_REQUIRED"
    for row in rows:
        assert "complaint_text" not in row
        assert "location" not in row
        assert "evidence" not in row
        assert "tracking_credential" not in row
        assert "review_reason" not in row
        assert "policy_evidence" not in row

    detail = client.get("/admin/grievances/K8-GRV-07", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["grievance_id"] == "K8-GRV-07"
    assert "complaint_text" not in detail.json()
    assert "ai_intake_assessment" not in detail.json()

    other_district_detail = client.get(
        "/admin/grievances/K8-GRV-09",
        headers=headers,
    )
    assert other_district_detail.status_code == 404


def test_collector_authorization_denials(collector_fixture):
    client, _factory, _collector_id = collector_fixture
    headers = _collector_headers(client)

    assert client.patch(
        "/officer/grievances/K8-GRV-08/status",
        headers=headers,
        json={"new_status": "In Progress"},
    ).status_code == 403
    assert client.patch(
        "/officer/grievances/K8-GRV-01/status",
        headers=headers,
        json={"new_status": "Resolved"},
    ).status_code == 403
    assert client.get(
        "/admin/grievances/K8-GRV-01/evidence",
        headers=headers,
    ).status_code == 403
    assert client.get("/admin/directory", headers=headers).status_code == 403
    assert client.get(
        "/admin/audit-logs/K8-GRV-01",
        headers=headers,
    ).status_code == 403
    assert client.post(
        "/admin/sla/evaluate",
        headers=headers,
    ).status_code == 403


def test_collector_frontend_compatibility_fields(collector_fixture):
    client, _factory, _collector_id = collector_fixture
    headers = _collector_headers(client)

    overview = client.get("/admin/sla/overview", headers=headers)
    assert overview.status_code == 200
    body = overview.json()
    required = {
        "active_grievances_count",
        "total_grievances_count",
        "active_verified_sla_count",
        "counts",
        "department_workload",
    }
    assert required.issubset(body)

    reviews = client.get("/admin/grievances", headers=headers)
    assert reviews.status_code == 200
    assert all(
        {
            "grievance_id",
            "category",
            "department",
            "status",
            "sensitive",
            "identity_hiding_required",
            "policy_status",
            "requires_human_review",
            "created_at",
        }
        <= set(row)
        for row in reviews.json()
    )


def test_collector_problem_category_and_status_aggregate_limitations(
    collector_fixture,
):
    client, factory, _collector_id = collector_fixture
    headers = _collector_headers(client)

    overview = client.get("/admin/sla/overview", headers=headers)
    assert overview.status_code == 200
    body = overview.json()
    assert "problem_categories" not in body
    assert "pending_count" not in body
    assert "in_progress_count" not in body

    with factory() as db:
        categories = {
            row.category
            for row in db.query(models.Grievance).all()
        }
        assert len(categories) == 9


def test_missing_collector_district_fails_closed(collector_fixture):
    _client, factory, _collector_id = collector_fixture
    import pytest
    with factory() as db:
        with pytest.raises(ValueError, match="district association"):
            create_auth_user(
                db,
                username="missing_district",
                password="isolated-missing-district-password",
                role=AuthRole.COLLECTOR,
                district_id=None,
            )
