"""Extension 07: default escalation path, reopen tracking, queue indicators.

Isolated in-memory SQLite only; never touches PostgreSQL or jansetu_judging.
"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

import models  # noqa: E402
from database import Base  # noqa: E402
from default_escalation import (  # noqa: E402
    REPEAT_REOPEN_THRESHOLD,
    TRIGGER_DISPUTE,
    TRIGGER_MISSED_DEADLINE,
    attach_queue_indicators,
    evaluate_default_escalations,
    get_escalation_tier,
)
from policy_escalation import (  # noqa: E402
    LEVEL_HUMAN_INTERVENTION,
    LEVEL_SENIOR_OFFICER,
    LEVEL_SUPERVISOR,
)
from policy_registry import PolicyRegistryBase  # noqa: E402
from sla_monitoring import evaluate_sla_grievance  # noqa: E402
from versioned_policy_importer import activate_snapshot  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "extension01"
NOW = datetime(2026, 12, 29, 12, 0, 0, tzinfo=timezone.utc)


def _naive(dt: datetime) -> datetime:
    return dt.replace(tzinfo=None) if dt.tzinfo is not None else dt


def _load_version(version: str) -> dict[str, str]:
    directory = FIXTURES / version
    names = (
        "grievance_category_master.csv",
        "department_directory.csv",
        "local_rules.csv",
        "fields.csv",
    )
    if version == "V1":
        from versioned_policy_importer import build_v1_baseline_files

        return build_v1_baseline_files(
            (directory / "grievance_category_master.csv").read_text(encoding="utf-8-sig"),
            (directory / "department_directory.csv").read_text(encoding="utf-8-sig"),
        )
    return {name: (directory / name).read_text(encoding="utf-8-sig") for name in names}


def _activate_through(db, version: str) -> None:
    order = ["V1", "V2", "V3", "V4"]
    target = order.index(version) + 1
    for v in order[:target]:
        activate_snapshot(
            db,
            version=v,
            files=_load_version(v),
            activated_by="test.admin",
            idempotency_key=f"e07-seed-{v}",
        )
    db.commit()


@pytest.fixture()
def db(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'e07_test.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    PolicyRegistryBase.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    session = factory()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture()
def db_no_registry(tmp_path):
    """No policy registry tables at all -> treated as 'no active policy'."""
    engine = create_engine(
        f"sqlite:///{tmp_path / 'e07_noreg.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    session = factory()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _grievance(
    db,
    grievance_id: str,
    *,
    due_at: datetime | None = None,
    created_at: datetime = NOW - timedelta(days=2),
    status: str = "In Progress",
    reopen_count: int = 0,
    requires_human_review: bool = False,
    review_reason: str | None = None,
):
    sla_days = 4
    if due_at is None:
        due_at = created_at + timedelta(days=sla_days)
    row = models.Grievance(
        grievance_id=grievance_id,
        complaint_text="Synthetic extension-07 grievance text.",
        location="Main Road, Degloor",
        category="C001 — Roads and Infrastructure",
        department="Road Inspection Cell",
        status=status,
        category_id="C001",
        department_id="D021",
        sla_days=sla_days,
        due_at=due_at,
        requires_human_review=requires_human_review,
        review_reason=review_reason,
        sensitive=False,
        identity_hiding_required=False,
        tracking_credential_hash=f"hash-{grievance_id}",
        reopen_count=reopen_count,
        created_at=created_at,
    )
    db.add(row)
    db.flush()
    return row


def _reopen_history(db, grievance, when: datetime):
    db.add(
        models.StatusHistory(
            grievance_pk=grievance.id,
            old_status="Resolved",
            new_status="Reopened",
            changed_by="Citizen",
            note="dispute",
            changed_at=when,
        )
    )


def _escalation_levels(db, grievance_id):
    return {
        row.escalation_level
        for row in db.query(models.SLAEscalation)
        .filter(models.SLAEscalation.grievance_id == grievance_id)
        .all()
    }


# --- MISSED_DEADLINE default path ----------------------------------------------


def test_default_missed_deadline_top_level(db):
    """No active policy + 50h past due -> all default levels + human flag."""
    due = NOW - timedelta(hours=50)
    g = _grievance(db, "GRV-E07-D1", due_at=due)
    created = evaluate_default_escalations(db, g, NOW)
    levels = {row.escalation_level for row in created}
    assert levels == {
        f"DEFAULT_{LEVEL_SUPERVISOR}",
        f"DEFAULT_{LEVEL_SENIOR_OFFICER}",
        f"DEFAULT_{LEVEL_HUMAN_INTERVENTION}",
    }
    db.flush()
    assert g.requires_human_review is True
    assert "default_escalation_top_level" in (g.review_reason or "")
    # Original scheduling fields untouched.
    assert _naive(g.due_at) == _naive(due)
    assert g.status == "In Progress"


def test_default_missed_deadline_graduated_levels(db):
    """30h past due -> only SUPERVISOR (24h) checkpoint passed."""
    due = NOW - timedelta(hours=30)
    g = _grievance(db, "GRV-E07-D2", due_at=due)
    created = evaluate_default_escalations(db, g, NOW)
    assert {row.escalation_level for row in created} == {f"DEFAULT_{LEVEL_SUPERVISOR}"}


def test_default_no_escalation_before_first_threshold(db):
    due = NOW - timedelta(hours=10)
    g = _grievance(db, "GRV-E07-D3", due_at=due)
    assert evaluate_default_escalations(db, g, NOW) == []


def test_default_no_registry_tables_still_escalates(db_no_registry):
    due = NOW - timedelta(hours=50)
    g = _grievance(db_no_registry, "GRV-E07-D4", due_at=due)
    created = evaluate_default_escalations(db_no_registry, g, NOW)
    assert {row.escalation_level for row in created} >= {
        f"DEFAULT_{LEVEL_SUPERVISOR}",
        f"DEFAULT_{LEVEL_HUMAN_INTERVENTION}",
    }


# --- DISPUTE trigger + reopen_count threshold ----------------------------------


def test_dispute_not_escalated_below_reopen_threshold(db):
    """reopen_count=1 keeps the normal citizen dispute flow (no escalation)."""
    g = _grievance(
        db,
        "GRV-E07-R1",
        due_at=NOW + timedelta(days=2),
        reopen_count=1,
    )
    _reopen_history(db, g, NOW - timedelta(hours=50))
    db.flush()
    assert evaluate_default_escalations(db, g, NOW) == []


def test_dispute_escalates_at_reopen_threshold(db):
    g = _grievance(
        db,
        "GRV-E07-R2",
        due_at=NOW + timedelta(days=2),
        reopen_count=REPEAT_REOPEN_THRESHOLD,
    )
    _reopen_history(db, g, NOW - timedelta(hours=50))
    db.flush()
    created = evaluate_default_escalations(db, g, NOW)
    assert created
    assert all(TRIGGER_DISPUTE in row.idempotency_key for row in created)
    assert {row.escalation_level for row in created} == {
        f"DEFAULT_{LEVEL_SUPERVISOR}",
        f"DEFAULT_{LEVEL_SENIOR_OFFICER}",
        f"DEFAULT_{LEVEL_HUMAN_INTERVENTION}",
    }


def test_dispute_requires_reopen_history_anchor(db):
    """reopen_count>=2 but no Reopened history -> no DISPUTE anchor."""
    g = _grievance(
        db,
        "GRV-E07-R3",
        due_at=NOW + timedelta(days=2),
        reopen_count=5,
    )
    db.flush()
    assert evaluate_default_escalations(db, g, NOW) == []


# --- Idempotency ---------------------------------------------------------------


def test_repeated_evaluation_creates_no_duplicates(db):
    due = NOW - timedelta(hours=50)
    g = _grievance(db, "GRV-E07-I1", due_at=due, reopen_count=2)
    _reopen_history(db, g, NOW - timedelta(hours=50))
    db.flush()
    first = evaluate_default_escalations(db, g, NOW)
    second = evaluate_default_escalations(db, g, NOW)
    third = evaluate_default_escalations(db, g, NOW)
    assert len(first) == 6  # 3 levels x 2 triggers
    assert second == [] and third == []
    db.commit()
    rows = (
        db.query(models.SLAEscalation)
        .filter(models.SLAEscalation.grievance_id == "GRV-E07-I1")
        .all()
    )
    assert len(rows) == 6
    keys = [r.idempotency_key for r in rows]
    assert len(keys) == len(set(keys))
    notifications = (
        db.query(models.Notification)
        .filter(models.Notification.grievance_id == "GRV-E07-I1")
        .all()
    )
    nkeys = [n.idempotency_key for n in notifications]
    assert len(nkeys) == len(set(nkeys))
    audits = (
        db.query(models.AuditLog)
        .filter(models.AuditLog.entity_id == "GRV-E07-I1")
        .filter(models.AuditLog.action == "DEFAULT_ESCALATION_HUMAN_INTERVENTION")
        .all()
    )
    assert len(audits) == 2  # one per trigger, not per evaluation


def test_second_reopen_does_not_duplicate_same_trigger_level(db):
    """A repeated reopen re-anchors DISPUTE but cannot duplicate level rows."""
    g = _grievance(
        db,
        "GRV-E07-I2",
        due_at=NOW + timedelta(days=2),
        reopen_count=2,
    )
    _reopen_history(db, g, NOW - timedelta(hours=50))
    db.flush()
    first = evaluate_default_escalations(db, g, NOW)
    assert first
    # Second reopen event + higher reopen_count; same trigger+level keys.
    g.reopen_count = 3
    _reopen_history(db, g, NOW - timedelta(hours=10))
    db.flush()
    second = evaluate_default_escalations(db, g, NOW)
    assert second == []
    rows = _escalation_levels(db, "GRV-E07-I2")
    assert rows == {
        f"DEFAULT_{LEVEL_SUPERVISOR}",
        f"DEFAULT_{LEVEL_SENIOR_OFFICER}",
        f"DEFAULT_{LEVEL_HUMAN_INTERVENTION}",
    }


def test_human_review_flag_never_cleared_and_reason_preserved(db):
    g = _grievance(
        db,
        "GRV-E07-I3",
        due_at=NOW - timedelta(hours=50),
        requires_human_review=True,
        review_reason="pre-existing officer note",
    )
    evaluate_default_escalations(db, g, NOW)
    db.flush()
    assert g.requires_human_review is True
    assert "pre-existing officer note" in g.review_reason
    assert "default_escalation_top_level" in g.review_reason


# --- Policy ownership ----------------------------------------------------------


def test_default_path_noop_when_policy_active(db):
    _activate_through(db, "V4")
    due = NOW - timedelta(hours=50)
    g = _grievance(db, "GRV-E07-P1", due_at=due, reopen_count=2)
    _reopen_history(db, g, NOW - timedelta(hours=50))
    db.flush()
    assert evaluate_default_escalations(db, g, NOW) == []
    # Policy path remains the owner.
    from policy_escalation import evaluate_policy_escalations

    created = evaluate_policy_escalations(db, g, NOW)
    assert created
    assert all(row.escalation_level.startswith("POLICY_") for row in created)


def test_sla_evaluation_uses_default_path_without_policy(db):
    due = NOW - timedelta(hours=50)
    g = _grievance(db, "GRV-E07-P2", due_at=due)
    db.commit()
    evaluate_sla_grievance(db, g, NOW)
    db.commit()
    levels = _escalation_levels(db, "GRV-E07-P2")
    assert f"DEFAULT_{LEVEL_HUMAN_INTERVENTION}" in levels
    assert f"DEFAULT_{LEVEL_SUPERVISOR}" in levels


def test_resolved_grievance_not_default_escalated(db):
    due = NOW - timedelta(hours=50)
    g = _grievance(db, "GRV-E07-P3", due_at=due, status="Resolved")
    assert evaluate_default_escalations(db, g, NOW) == []


# --- Tier derivation -----------------------------------------------------------


def _add_escalation(db, grievance_id, level, key):
    db.add(
        models.SLAEscalation(
            grievance_id=grievance_id,
            escalation_level=level,
            recipient_name="Queue",
            notification_status="QUEUED_ADMIN_REVIEW",
            idempotency_key=key,
            action_result="test",
        )
    )
    db.flush()


def test_get_escalation_tier_ordering(db):
    g = _grievance(db, "GRV-E07-T1", due_at=NOW + timedelta(days=2))
    assert get_escalation_tier(db, g) == "NONE"
    _add_escalation(db, g.grievance_id, "RESPONSIBLE_OFFICER", "k1")
    assert get_escalation_tier(db, g) == "OFFICER"
    _add_escalation(db, g.grievance_id, "POLICY_SUPERVISOR", "k2")
    assert get_escalation_tier(db, g) == "SUPERVISOR"
    _add_escalation(db, g.grievance_id, "POLICY_SENIOR_OFFICER", "k3")
    assert get_escalation_tier(db, g) == "SENIOR_OFFICER"
    _add_escalation(db, g.grievance_id, "DEFAULT_HUMAN_INTERVENTION", "k4")
    assert get_escalation_tier(db, g) == "HUMAN_INTERVENTION"


# --- Response indicators -------------------------------------------------------


def test_attach_queue_indicators_populates_fields(db):
    g = _grievance(db, "GRV-E07-Q1", due_at=NOW + timedelta(days=2), reopen_count=2)
    _add_escalation(db, g.grievance_id, "DEFAULT_SUPERVISOR", "k-q1")
    db.flush()

    class _Resp:
        pass

    resp = _Resp()
    attach_queue_indicators(db, g, resp)
    assert resp.reopen_count == 2
    assert resp.escalation_tier == "SUPERVISOR"


def test_schemas_include_new_fields():
    from schemas import GrievanceResponse, OfficerGrievanceResponse

    assert "reopen_count" in GrievanceResponse.model_fields
    assert "escalation_tier" in GrievanceResponse.model_fields
    assert "reopen_count" in OfficerGrievanceResponse.model_fields
    assert "escalation_tier" in OfficerGrievanceResponse.model_fields


# --- Reopen endpoint: reopen_count increments, identity preserved --------------


@pytest.fixture()
def app_client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from database import get_db
    from main import app
    from models import AuthUser
    from auth import create_access_token

    monkeypatch.setenv("AUTH_TOKEN_SECRET", "test-only-e07-secret-with-enough-bytes")
    engine = create_engine(
        f"sqlite:///{tmp_path / 'e07_api.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    with factory() as session:
        session.add(
            AuthUser(
                id=1,
                username="app.admin",
                password_hash="unused",
                role="ADMIN",
                is_active=True,
            )
        )
        session.commit()

    def override_get_db():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    previous = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db
    client = TestClient(app)
    client.headers.update({"Authorization": f"Bearer {create_access_token(1)}"})
    try:
        yield client, factory
    finally:
        app.dependency_overrides.pop(get_db, None)
        if previous is not None:
            app.dependency_overrides[get_db] = previous
        engine.dispose()


def test_reopen_increments_count_and_preserves_identity(app_client):
    client, factory = app_client
    with factory() as session:
        g = _grievance(
            session,
            "GRV-E07-API1",
            status="Resolved",
            due_at=NOW - timedelta(days=1),
        )
        session.add(
            models.GrievanceEvidence(
                id="ev-e07-1",
                grievance_id=g.grievance_id,
                storage_name="abc123.png",
                content_type="image/png",
                file_size=10,
                sha256="sha-e07",
            )
        )
        session.commit()
        original_id = g.id
        original_created = g.created_at
        original_due = g.due_at

    # Reopen #1: Resolved -> Reopened (count 1).
    response = client.post(
        "/grievances/GRV-E07-API1/reopen",
        json={"reason": "still broken attempt 1"},
    )
    assert response.status_code == 200, response.text

    # Resolve again (test-only status reset), then reopen #2 (count 2).
    with factory() as session:
        g = session.query(models.Grievance).filter_by(grievance_id="GRV-E07-API1").one()
        g.status = "Resolved"
        session.commit()

    response = client.post(
        "/grievances/GRV-E07-API1/reopen",
        json={"reason": "still broken attempt 2"},
    )
    assert response.status_code == 200, response.text

    with factory() as session:
        g = session.query(models.Grievance).filter_by(grievance_id="GRV-E07-API1").one()
        assert g.id == original_id
        assert g.status == "Reopened"
        assert g.reopen_count == 2
        assert _naive(g.created_at) == _naive(original_created)
        assert _naive(g.due_at) == _naive(original_due)
        history = (
            session.query(models.StatusHistory)
            .filter(models.StatusHistory.grievance_pk == g.id)
            .filter(models.StatusHistory.new_status == "Reopened")
            .count()
        )
        assert history == 2
        evidence_count = (
            session.query(models.GrievanceEvidence)
            .filter(models.GrievanceEvidence.grievance_id == g.grievance_id)
            .count()
        )
        assert evidence_count == 1


def test_admin_list_includes_queue_indicators(app_client):
    client, factory = app_client
    with factory() as session:
        _grievance(
            session,
            "GRV-E07-API2",
            due_at=NOW + timedelta(days=2),
            reopen_count=2,
        )
        session.commit()

    response = client.get("/admin/grievances")
    assert response.status_code == 200, response.text
    row = next(r for r in response.json() if r["grievance_id"] == "GRV-E07-API2")
    assert row["reopen_count"] == 2
    assert row["escalation_tier"] == "NONE"
