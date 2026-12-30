import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_AI_AGENTS_DIR = _BACKEND_DIR.parent / "ai-agents"
for _path in (str(_BACKEND_DIR), str(_AI_AGENTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import models  # noqa: E402
from database import Base, get_db  # noqa: E402
from conftest import authorize_test_admin  # noqa: E402
from migrations import run_additive_migrations  # noqa: E402
from policy_agent.engine import evaluate_policy  # noqa: E402
from policy_agent.schemas import (  # noqa: E402
    CategoryMasterRecordInput,
    PolicyEvaluationInput,
)
from sla_agent.rules import (  # noqa: E402
    calculate_sla_deadline,
    calculate_time_remaining,
    evaluate_sla_status,
)
from sla_monitoring import (  # noqa: E402
    evaluate_sla_grievance,
    get_current_sla_status,
    get_sla_overview,
    run_sla_evaluations,
)
from sla_router import router as sla_router  # noqa: E402
from sla_scheduler import SLAMonitorScheduler  # noqa: E402


@pytest.fixture()
def db_session(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'sla_monitoring.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    session = session_factory()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _grievance(
    grievance_id="GRV-SLA-001",
    *,
    now=None,
    status="Assigned",
    due_in=timedelta(hours=12),
    sla_days=2,
    policy_status="APPROVED",
    department="Water Department",
    location="Ward 4",
    assigned_officer="Officer A",
):
    current = now or datetime(2026, 5, 5, 12, tzinfo=timezone.utc)
    return models.Grievance(
        grievance_id=grievance_id,
        complaint_text="Synthetic test complaint",
        location=location,
        category="Water Supply",
        department=department,
        status=status,
        policy_status=policy_status,
        sla_days=sla_days,
        due_at=current + due_in if due_in is not None else None,
        assigned_officer=assigned_officer,
        created_at=current - timedelta(hours=12),
        sensitive=False,
        identity_hiding_required=False,
    )


def test_sla_deadlines_and_statuses_are_timezone_safe_and_rule_based():
    start = datetime(2026, 5, 8, 15, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    assert calculate_sla_deadline(start, 1, "calendar_days") == datetime(
        2026, 5, 9, 9, 30, tzinfo=timezone.utc
    )
    assert calculate_sla_deadline(start, 1, "business_days") == datetime(
        2026, 5, 11, 9, 30, tzinfo=timezone.utc
    )
    assert calculate_time_remaining(
        datetime(2026, 5, 6, 0, tzinfo=timezone.utc),
        datetime(2026, 5, 5, 12, tzinfo=timezone.utc),
    ) == timedelta(hours=12)

    now = datetime(2026, 5, 5, 12, tzinfo=timezone.utc)
    common = {
        "policy_status": "APPROVED",
        "sla_days": 2,
        "grievance_status": "Assigned",
        "now": now,
    }
    assert evaluate_sla_status(
        **common, due_at=now + timedelta(days=2), at_risk_window_hours=24
    ) == "ON_TRACK"
    assert evaluate_sla_status(
        **common, due_at=now + timedelta(hours=24), at_risk_window_hours=24
    ) == "AT_RISK"
    assert evaluate_sla_status(**common, due_at=now - timedelta(seconds=1)) == "BREACHED"
    assert evaluate_sla_status(
        **{**common, "grievance_status": "Resolved"},
        due_at=now - timedelta(days=1),
    ) == "RESOLVED"
    assert evaluate_sla_status(
        **{**common, "policy_status": "PENDING"},
        due_at=now + timedelta(hours=2),
    ) == "SLA_UNAVAILABLE"
    with pytest.raises(ValueError):
        calculate_sla_deadline(start, 2, "unknown")


@pytest.mark.parametrize("naive_deadline", [False, True])
def test_current_sla_status_handles_aware_and_naive_deadlines(naive_deadline):
    now = datetime(2026, 5, 5, 12, tzinfo=timezone.utc)
    grievance = _grievance(now=now, due_in=timedelta(days=-1))
    if naive_deadline:
        grievance.due_at = grievance.due_at.replace(tzinfo=None)

    assert get_current_sla_status(grievance, now=now) == "BREACHED"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("policy_status", "PENDING"),
        ("sla_days", None),
        ("due_at", None),
    ],
)
def test_current_sla_status_fails_closed_when_sla_data_is_unavailable(field, value):
    grievance = _grievance()
    setattr(grievance, field, value)

    assert get_current_sla_status(grievance) == "SLA_UNAVAILABLE"


@pytest.mark.parametrize(
    ("due_in", "expected"),
    [
        (timedelta(hours=12), "AT_RISK"),
        (timedelta(days=2), "ON_TRACK"),
        (timedelta(seconds=-1), "BREACHED"),
    ],
)
def test_human_review_uses_matching_verified_category_sla_evidence(due_in, expected):
    now = datetime(2026, 5, 5, 12, tzinfo=timezone.utc)
    grievance = _grievance(
        now=now,
        due_in=due_in,
        policy_status="HUMAN_REVIEW_REQUIRED",
        sla_days=2,
    )
    grievance.requires_human_review = True
    grievance.category_id = "CAT-WATER"
    grievance.policy_evidence = [
        "Department mapping verified: Water Department.",
        "SLA duration verified: 2 calendar_days "
        f"(due_at={grievance.due_at.isoformat()}).",
    ]

    assert get_current_sla_status(grievance, now=now) == expected


@pytest.mark.parametrize(
    "evidence",
    [
        [],
        ["SLA duration verified: 3 calendar_days (due_at=2026-05-06T00:00:00+00:00)."],
        ["SLA duration verified: 2 calendar_days (due_at=not-a-date)."],
    ],
)
def test_human_review_sla_fails_closed_without_matching_evidence(evidence):
    grievance = _grievance(policy_status="HUMAN_REVIEW_REQUIRED")
    grievance.requires_human_review = True
    grievance.category_id = "CAT-WATER"
    grievance.policy_evidence = evidence

    assert get_current_sla_status(grievance) == "SLA_UNAVAILABLE"


def test_human_review_sla_alert_is_queued_for_admin_not_department_officer(db_session):
    now = datetime(2026, 5, 5, 12, tzinfo=timezone.utc)
    grievance = _grievance(
        now=now,
        policy_status="HUMAN_REVIEW_REQUIRED",
        due_in=timedelta(hours=12),
    )
    grievance.requires_human_review = True
    grievance.category_id = "CAT-WATER"
    grievance.policy_evidence = [
        "SLA duration verified: 2 calendar_days "
        f"(due_at={grievance.due_at.isoformat()}).",
    ]
    db_session.add(grievance)
    db_session.add(
        models.DepartmentDirectoryEntry(
            officer_id="OFF-A",
            officer_name="Officer A",
            department="Water Department",
            jurisdiction=["Ward 4"],
            role="Officer",
            contact_channel="DEV_MOCK",
            is_active=True,
        )
    )
    db_session.commit()

    assert evaluate_sla_grievance(db_session, grievance, now) == "AT_RISK"
    db_session.commit()

    notification = db_session.query(models.Notification).one()
    assert notification.recipient_role == "AdminEscalationQueue"
    assert notification.recipient_name == "District SLA Admin Queue"


def test_policy_sla_deadline_uses_selected_day_convention(monkeypatch):
    monkeypatch.setenv("SLA_DAY_CONVENTION", "business_days")
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="Water pipeline outage in Ward 4",
            suggested_category="Water Supply",
            location="Ward 4",
            citizen_confirmed=True,
            registration_timestamp=datetime(2026, 5, 8, 9, tzinfo=timezone.utc),
        ),
        [
            CategoryMasterRecordInput(
                category_id="CAT-WATER",
                category="Water Supply",
                subcategory="Pipeline",
                department_id="DEP-WATER",
                department="Water Department",
                jurisdiction=["Ward 4"],
                sla_days=1,
                sensitive=False,
                identity_hiding_required=False,
                keywords=["water"],
            )
        ],
    )
    assert decision.due_at == datetime(2026, 5, 11, 9, tzinfo=timezone.utc)


def test_at_risk_alerts_notifications_and_status_events_are_idempotent(db_session):
    now = datetime(2026, 5, 5, 12, tzinfo=timezone.utc)
    grievance = _grievance(now=now)
    db_session.add(grievance)
    db_session.add(
        models.DepartmentDirectoryEntry(
            officer_id="OFF-A",
            officer_name="Officer A",
            department="Water Department",
            jurisdiction=["Ward 4"],
            role="Officer",
            contact_channel="DEV_MOCK",
            is_active=True,
        )
    )
    db_session.commit()

    assert evaluate_sla_grievance(db_session, grievance, now) == "AT_RISK"
    db_session.commit()
    assert evaluate_sla_grievance(db_session, grievance, now) == "AT_RISK"
    db_session.commit()

    assert db_session.query(models.SLAEvent).count() == 1
    assert db_session.query(models.SLAAlert).count() == 1
    assert db_session.query(models.Notification).count() == 1
    assert db_session.query(models.AuditLog).filter_by(action="SLA_AT_RISK").count() == 1
    notification = db_session.query(models.Notification).one()
    assert notification.channel == "DEV_MOCK_ADAPTER"
    assert notification.payload["due_at"] == grievance.due_at.replace(
        tzinfo=timezone.utc
    ).isoformat()


def test_breach_without_verified_directory_contact_reuses_admin_queue_once(db_session):
    now = datetime(2026, 5, 5, 12, tzinfo=timezone.utc)
    grievance = _grievance(
        now=now,
        due_in=timedelta(seconds=-1),
        department="Unknown Department",
        location="Ward 99",
        assigned_officer=None,
    )
    db_session.add(grievance)
    db_session.commit()

    assert evaluate_sla_grievance(db_session, grievance, now) == "BREACHED"
    db_session.commit()
    assert evaluate_sla_grievance(db_session, grievance, now) == "BREACHED"
    db_session.commit()

    alert = db_session.query(models.SLAAlert).one()
    assert alert.notification_status == "QUEUED_ADMIN_REVIEW"
    notifications = db_session.query(models.Notification).all()
    assert len(notifications) == 1
    assert notifications[0].recipient_name == "District SLA Admin Queue"
    escalations = db_session.query(models.SLAEscalation).all()
    assert len(escalations) == 1
    assert escalations[0].escalation_level == "ADMIN_QUEUE"
    assert (
        escalations[0].idempotency_key
        == "sla-escalation:GRV-SLA-001:DIRECTORY_UNAVAILABLE"
    )
    assert db_session.query(models.AuditLog).filter_by(action="SLA_BREACHED").count() == 1
    assert (
        db_session.query(models.AuditLog)
        .filter_by(action="SLA_DIRECTORY_ASSIGNMENT_WARNING")
        .count()
        == 1
    )


def test_breach_with_verified_contact_escalates_to_officer_once(db_session):
    now = datetime(2026, 5, 5, 12, tzinfo=timezone.utc)
    grievance = _grievance(
        now=now,
        due_in=timedelta(seconds=-1),
        assigned_officer=None,
    )
    db_session.add(grievance)
    db_session.add(
        models.DepartmentDirectoryEntry(
            officer_id="OFF-VERIFIED",
            officer_name="Verified Officer",
            department="Water Department",
            jurisdiction=["Ward 4"],
            role="Department Officer",
            contact_channel="DEV_MOCK",
            is_active=True,
        )
    )
    db_session.commit()

    assert evaluate_sla_grievance(db_session, grievance, now) == "BREACHED"
    db_session.commit()
    assert evaluate_sla_grievance(db_session, grievance, now) == "BREACHED"
    db_session.commit()

    escalations = db_session.query(models.SLAEscalation).all()
    assert len(escalations) == 1
    assert escalations[0].escalation_level == "RESPONSIBLE_OFFICER"
    assert escalations[0].recipient_name == "Verified Officer"
    assert escalations[0].idempotency_key == "sla-escalation:GRV-SLA-001:BREACHED"
    notifications = db_session.query(models.Notification).all()
    assert len(notifications) == 1
    assert notifications[0].recipient_name == "Verified Officer"
    assert db_session.query(models.AuditLog).filter_by(action="SLA_BREACHED").count() == 1
    assert (
        db_session.query(models.AuditLog)
        .filter_by(action="SLA_ESCALATION_CREATED")
        .count()
        == 1
    )


def test_reopen_preserves_deadline_and_resolved_state_does_not_create_new_deadline(db_session):
    now = datetime(2026, 5, 5, 12, tzinfo=timezone.utc)
    grievance = _grievance(now=now, status="Resolved")
    original_deadline = grievance.due_at.replace(tzinfo=timezone.utc)
    db_session.add(grievance)
    db_session.commit()

    assert evaluate_sla_grievance(db_session, grievance, now) == "RESOLVED"
    db_session.commit()
    grievance.status = "Reopened"
    assert evaluate_sla_grievance(db_session, grievance, now) == "AT_RISK"
    db_session.commit()

    assert grievance.due_at.replace(tzinfo=timezone.utc) == original_deadline
    assert grievance.sla_days == 2
    assert [row.current_status for row in db_session.query(models.SLAEvent).order_by(
        models.SLAEvent.id
    ).all()] == ["RESOLVED", "AT_RISK"]


def test_sla_status_route_updates_resolution_state_without_resetting_deadline(tmp_path):
    from main import reopen_grievance, update_grievance_status
    from schemas import GrievanceReopenRequest, GrievanceStatusUpdate
    from auth import AuthRole, AuthenticatedPrincipal

    engine = create_engine(
        f"sqlite:///{tmp_path / 'sla_status_route.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    session = session_factory()
    now = datetime.now(timezone.utc)
    grievance = _grievance(
        grievance_id="GRV-STATUS-ROUTE",
        now=now,
        status="In Progress",
        due_in=timedelta(days=2),
    )
    session.add(grievance)
    session.commit()
    original_deadline = grievance.due_at.replace(tzinfo=timezone.utc)

    try:
        response = update_grievance_status(
            grievance.grievance_id,
            GrievanceStatusUpdate(
                new_status="Resolved",
                note="Synthetic test resolution",
            ),
            principal=AuthenticatedPrincipal(
                user_id=1,
                username="test.admin",
                role=AuthRole.ADMIN,
                department_id=None,
            ),
            db=session,
        )
        assert response["current_status"] == "Resolved"
        assert session.query(models.Grievance).one().sla_status == "RESOLVED"
        reopened = reopen_grievance(
            grievance.grievance_id,
            GrievanceReopenRequest(reason="Synthetic test reopen"),
            principal=AuthenticatedPrincipal(
                user_id=1,
                username="test.admin",
                role=AuthRole.ADMIN,
                department_id=None,
            ),
            db=session,
        )
        assert reopened["current_status"] == "Reopened"
        stored = session.query(models.Grievance).one()
        assert stored.status == "Reopened"
        assert stored.sla_status == "ON_TRACK"
        assert stored.due_at.replace(tzinfo=timezone.utc) == original_deadline
    finally:
        session.close()
        engine.dispose()


def test_overview_exposes_live_records_without_fake_historical_records(db_session):
    now = datetime(2026, 5, 5, 12, tzinfo=timezone.utc)
    grievance = _grievance(now=now, grievance_id="GRV-LIVE-001")
    grievance.sla_status = "ON_TRACK"
    db_session.add(grievance)
    db_session.commit()

    result = run_sla_evaluations(db_session, now=now)
    assert result["evaluated_count"] == 1
    assert result["counts"] == {"AT_RISK": 1}
    overview = get_sla_overview(db_session, now=now)
    assert overview["active_grievances_count"] == 1
    assert overview["counts"]["AT_RISK"] == 1
    assert overview["historical_statistics"]["status"] == "HISTORICAL_DATA_UNAVAILABLE"
    assert overview["historical_statistics"]["category_comparisons"] == []


def test_sla_api_requires_admin_key_and_acknowledgement_is_audited_once(
    db_session, monkeypatch
):
    monkeypatch.setenv("ADMIN_API_KEY", "sla-test-key")
    monkeypatch.setenv(
        "AUTH_TOKEN_SECRET",
        "test-only-sla-api-auth-secret-with-enough-length",
    )
    now = datetime.now(timezone.utc)
    grievance = _grievance(
        grievance_id="GRV-API-SLA",
        now=now,
        due_in=timedelta(hours=1),
    )
    db_session.add(grievance)
    db_session.commit()
    evaluate_sla_grievance(db_session, grievance, now)
    db_session.commit()
    alert = db_session.query(models.SLAAlert).one()

    def override_get_db():
        yield db_session

    app = FastAPI()
    app.include_router(sla_router)
    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            authorize_test_admin(client, db_session)
            assert client.get(
                "/admin/sla/overview",
                headers={"Authorization": ""},
            ).status_code == 401
            headers = client.headers
            overview = client.get("/admin/sla/overview", headers=headers)
            assert overview.status_code == 200
            assert overview.json()["counts"]["AT_RISK"] == 1
            response = client.post(
                f"/admin/sla/alerts/{alert.id}/acknowledge",
                headers=headers,
                json={"acknowledged_by": "spoofed-officer"},
            )
            assert response.status_code == 200
            repeated = client.post(
                f"/admin/sla/alerts/{alert.id}/acknowledge",
                headers=headers,
                json={"acknowledged_by": "different-spoof"},
            )
            assert repeated.status_code == 200
            assert repeated.json()["acknowledged_by"] == "test.admin"
    finally:
        app.dependency_overrides.clear()

    assert db_session.query(models.AuditLog).filter_by(
        action="SLA_ALERT_ACKNOWLEDGED"
    ).count() == 1


def test_scheduler_start_stop_and_disabled_mode(monkeypatch):
    from types import SimpleNamespace
    import sla_scheduler as scheduler_mod

    class FakeConn:
        def __init__(self, resolved_db: str):
            self._resolved_db = resolved_db

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, _stmt):
            return SimpleNamespace(scalar_one=lambda: self._resolved_db)

    class FakeEngine:
        def __init__(self, db_name: str = "jansetu_demo", dialect: str = "postgresql", resolved: str = "jansetu_demo"):
            self.dialect = SimpleNamespace(name=dialect)
            self.url = SimpleNamespace(database=db_name)
            self._resolved = resolved

        def connect(self):
            return FakeConn(self._resolved)

    async def verify_lifecycle():
        # Disabled by default outside explicitly opted-in local demo mode
        monkeypatch.delenv("SLA_SCHEDULER_ENABLED", raising=False)
        monkeypatch.delenv("JANSETU_DEMO_MODE", raising=False)
        scheduler = SLAMonitorScheduler()
        assert await scheduler.start() is False

        # All 6 local demo loopback conditions satisfied
        monkeypatch.setenv("SLA_SCHEDULER_ENABLED", "true")
        monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
        monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")
        monkeypatch.setenv("DB_NAME", "jansetu_demo")
        monkeypatch.setenv("DB_HOST", "127.0.0.1")
        monkeypatch.setenv("BACKEND_HOST", "127.0.0.1")
        monkeypatch.setattr(scheduler_mod, "engine", FakeEngine())

        assert await scheduler.start() is True
        assert scheduler.running is True
        # Duplicate start on same instance and second instance are both prevented
        assert await scheduler.start() is False
        second_scheduler = SLAMonitorScheduler()
        assert await second_scheduler.start() is False
        assert second_scheduler.running is False

        await scheduler.shutdown()
        assert scheduler.running is False

        # Disabled when any condition fails
        for env_key, bad_val in (
            ("SLA_SCHEDULER_ENABLED", "false"),
            ("JANSETU_DEMO_MODE", "false"),
            ("JANSETU_EXECUTION_MODE", "JUDGING_MODE"),
            ("DB_NAME", "jansetu_judging"),
            ("DB_HOST", "10.0.0.5"),
            ("BACKEND_HOST", "0.0.0.0"),
        ):
            with monkeypatch.context() as ctx:
                ctx.setenv(env_key, bad_val)
                assert await scheduler.start() is False
                await scheduler.shutdown()

        with monkeypatch.context() as ctx:
            ctx.setattr(scheduler_mod, "engine", FakeEngine(resolved="jansetu_judging"))
            assert await scheduler.start() is False
            await scheduler.shutdown()

    asyncio.run(verify_lifecycle())


def test_additive_migration_preserves_existing_grievance_and_adds_sla_index(
    tmp_path,
    monkeypatch,
):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")
    monkeypatch.setenv("JANSETU_DEMO_MODE", "false")
    monkeypatch.setenv("DB_NAME", "isolated_k9_no_database")
    monkeypatch.setenv("DB_USER", "test")
    monkeypatch.setenv("DB_PASSWORD", "test")
    monkeypatch.setenv("DB_HOST", "127.0.0.1")
    monkeypatch.setenv("DB_PORT", "1")

    engine = create_engine(f"sqlite:///{tmp_path / 'sla_migration.db'}")
    try:
        assert engine.dialect.name == "sqlite"
        with engine.begin() as connection:
            connection.exec_driver_sql(
                """
                CREATE TABLE grievances (
                    id INTEGER PRIMARY KEY,
                    grievance_id VARCHAR(30) NOT NULL UNIQUE,
                    complaint_text TEXT NOT NULL,
                    created_at DATETIME NOT NULL
                )
                """
            )
            connection.exec_driver_sql(
                "INSERT INTO grievances (grievance_id, complaint_text, created_at) "
                "VALUES ('GRV-EXISTING', 'Existing record', '2026-01-01 00:00:00')"
            )

        run_additive_migrations(engine)
        inspector = inspect(engine)
        columns = {column["name"] for column in inspector.get_columns("grievances")}
        indexes = {index["name"] for index in inspector.get_indexes("grievances")}
        with engine.connect() as connection:
            existing = connection.exec_driver_sql(
                "SELECT grievance_id, complaint_text FROM grievances"
            ).one()
        assert "sla_status" in columns
        assert "priority_assessment" in columns
        assert "ix_grievances_sla_status" in indexes
        assert existing == ("GRV-EXISTING", "Existing record")
    finally:
        engine.dispose()


def _risk_row(**overrides):
    row = {
        "grievance_id": "GRV-RISK-001",
        "category": "Water Supply",
        "department": "Water Department",
        "sla_status": "AT_RISK",
        "time_remaining_seconds": 12 * 3600,
    }
    row.update(overrides)
    return row


def _comparison(**overrides):
    item = {
        "category": "Water Supply",
        "department": "Water Department",
        "sample_count": 10,
        "configured_sla_days": 2,
        "average_historical_resolution_days": 6.0,
        "records_over_configured_sla": 8,
    }
    item.update(overrides)
    return item


def test_historical_risk_context_is_explainable_and_not_predictive():
    from sla_monitoring import _historical_risk_context

    hist = {"water supply": _comparison()}
    context = _historical_risk_context(_risk_row(), hist)
    assert context["status"] == "AVAILABLE"
    assert context["assessment"] == "HIGH"
    assert context["sample_count"] == 10
    assert context["remaining_days"] == 0.5
    assert "not a predictive probability" in context["basis"]
    assert "6.0 days" in context["explanation"]


def test_historical_risk_context_moderate_low_and_insufficient():
    from sla_monitoring import _historical_risk_context

    moderate = _historical_risk_context(
        _risk_row(),
        {"water supply": _comparison(
            average_historical_resolution_days=0.4,
            records_over_configured_sla=6,
        )},
    )
    assert moderate["assessment"] == "MODERATE"

    low = _historical_risk_context(
        _risk_row(time_remaining_seconds=10 * 86400),
        {"water supply": _comparison(
            average_historical_resolution_days=1.0,
            records_over_configured_sla=1,
        )},
    )
    assert low["assessment"] == "LOW"

    insufficient = _historical_risk_context(
        _risk_row(),
        {"water supply": _comparison(sample_count=2)},
    )
    assert insufficient["assessment"] == "INSUFFICIENT_HISTORY"
    assert "at least 3" in insufficient["explanation"]


def test_historical_risk_context_department_match_and_unavailable():
    from sla_monitoring import _historical_risk_context

    other_dept = _comparison(
        department="Other Department",
        sample_count=20,
        average_historical_resolution_days=9.0,
        records_over_configured_sla=20,
    )
    own_dept = _comparison(
        department="Water Department",
        sample_count=4,
        average_historical_resolution_days=0.4,
        records_over_configured_sla=0,
    )
    context = _historical_risk_context(
        _risk_row(),
        {
            "water supply": other_dept,
            "water supply|*": [other_dept, own_dept],
        },
    )
    assert context["department"] == "Water Department"
    assert context["assessment"] == "LOW"

    resolved = _historical_risk_context(
        _risk_row(sla_status="RESOLVED"), {"water supply": _comparison()}
    )
    assert resolved["status"] == "NOT_APPLICABLE"

    missing = _historical_risk_context(_risk_row(), {})
    assert missing["status"] == "UNAVAILABLE"


def test_overview_annotates_historical_risk_and_withholds_for_district(db_session):
    now = datetime(2026, 5, 5, 12, tzinfo=timezone.utc)
    grievance = _grievance(now=now, due_in=timedelta(hours=30))
    grievance.district_id = "DEMO-DISTRICT"
    db_session.add(grievance)
    db_session.commit()

    overview = get_sla_overview(db_session, now=now)
    row = overview["grievances"][0]
    assert "historical_risk" in row
    assert row["historical_risk"]["status"] in {
        "AVAILABLE", "UNAVAILABLE", "NOT_APPLICABLE",
    }

    district = get_sla_overview(db_session, now=now, district_id="DEMO-DISTRICT")
    district_row = district["grievances"][0]
    assert district_row["historical_risk"]["status"] == "UNAVAILABLE"
