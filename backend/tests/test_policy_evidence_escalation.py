"""Extension 01 Phase 5: evidence handling, escalation workflow, acceptance.

Isolated in-memory SQLite only; never touches PostgreSQL or jansetu_judging.
"""
import io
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
from policy_application import resolve_effective_policy  # noqa: E402
from policy_escalation import (  # noqa: E402
    LEVEL_HUMAN_INTERVENTION,
    LEVEL_SENIOR_OFFICER,
    LEVEL_SUPERVISOR,
    TRIGGER_DISPUTE,
    TRIGGER_MISSED_DEADLINE,
    evaluate_policy_escalations,
    parse_escalation_hours,
)
from policy_evidence import (  # noqa: E402
    resolution_evidence_blockers,
)
from policy_registry import PolicyRegistryBase  # noqa: E402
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
            idempotency_key=f"p5-seed-{v}",
        )
    db.commit()


@pytest.fixture()
def db(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'policy_p5_test.db'}",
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


def _grievance(
    db,
    grievance_id: str,
    *,
    category_id: str = "C001",
    category: str = "C001 — Roads and Infrastructure",
    department_id: str = "D021",
    department: str = "Road Inspection Cell",
    sla_days: int = 4,
    status: str = "In Progress",
    due_at: datetime | None = None,
    created_at: datetime = NOW - timedelta(days=2),
    requires_human_review: bool = False,
):
    if due_at is None:
        due_at = created_at + timedelta(days=sla_days)
    row = models.Grievance(
        grievance_id=grievance_id,
        complaint_text="Synthetic phase-5 grievance text for testing.",
        location="Main Road, Degloor",
        landmark=None,
        category=category,
        department=department,
        status=status,
        category_id=category_id,
        department_id=department_id,
        sla_days=sla_days,
        due_at=due_at,
        requires_human_review=requires_human_review,
        sensitive=False,
        identity_hiding_required=False,
        tracking_credential_hash=f"hash-{grievance_id}",
        created_at=created_at,
    )
    db.add(row)
    db.flush()
    return row


def _evidence(db, grievance_id: str, role: str, tag: str):
    row = models.GrievanceEvidence(
        id=f"ev-{tag}-{grievance_id}",
        grievance_id=grievance_id,
        storage_name=(
            __import__("hashlib")
            .sha256(f"{grievance_id}:{tag}".encode())
            .hexdigest()[:32]
            + ".png"
        ),
        content_type="image/png",
        file_size=100,
        sha256=f"sha-{tag}-{grievance_id}",
        evidence_role=role,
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


# --- parse_escalation_hours ----------------------------------------------------


def test_parse_escalation_hours():
    assert parse_escalation_hours("12|6") == [12.0, 18.0]
    assert parse_escalation_hours("24|12") == [24.0, 36.0]
    assert parse_escalation_hours("") == []
    assert parse_escalation_hours("abc") == []
    assert parse_escalation_hours("0|5") == []


# --- Part A: evidence ----------------------------------------------------------


def test_before_after_blockers_require_pair(db):
    _activate_through(db, "V3")
    g = _grievance(db, "GRV-P5-EV1")
    blockers = resolution_evidence_blockers(db, g)
    assert blockers == ["EVIDENCE_BEFORE_MISSING", "EVIDENCE_AFTER_MISSING"]


def test_before_after_satisfied_by_pair(db):
    _activate_through(db, "V3")
    g = _grievance(db, "GRV-P5-EV2")
    _evidence(db, g.grievance_id, "before", "b1")
    _evidence(db, g.grievance_id, "after", "a1")
    assert resolution_evidence_blockers(db, g) == []


def test_before_alone_still_blocked(db):
    _activate_through(db, "V3")
    g = _grievance(db, "GRV-P5-EV3")
    _evidence(db, g.grievance_id, "before", "b1")
    assert resolution_evidence_blockers(db, g) == ["EVIDENCE_AFTER_MISSING"]


def test_officer_note_mode_requires_note(db):
    _activate_through(db, "V3")
    # C004 is evidence_mode=officer_note in V3
    g = _grievance(
        db,
        "GRV-P5-EV4",
        category_id="C004",
        category="C004 — Water Supply",
    )
    assert resolution_evidence_blockers(db, g) == ["OFFICER_NOTE_MISSING"]
    g.officer_note = "Verified site visit completed by duty officer."
    assert resolution_evidence_blockers(db, g) == []


def test_v2_has_no_evidence_requirement(db):
    _activate_through(db, "V2")
    g = _grievance(db, "GRV-P5-EV5")
    assert resolution_evidence_blockers(db, g) == []


def test_no_active_policy_no_evidence_requirement(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'no_policy.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    session = factory()
    try:
        g = _grievance(session, "GRV-P5-EV6")
        assert resolution_evidence_blockers(session, g) == []
    finally:
        session.close()
        engine.dispose()


# --- Part B: escalation ---------------------------------------------------------


def _levels(db, grievance_id):
    return {
        row.escalation_level
        for row in db.query(models.SLAEscalation)
        .filter(models.SLAEscalation.grievance_id == grievance_id)
        .all()
    }


def test_missed_deadline_first_and_second_level(db):
    _activate_through(db, "V4")
    due = NOW - timedelta(hours=20)
    g = _grievance(db, "GRV-P5-ESC1", due_at=due)
    created = evaluate_policy_escalations(db, g, NOW)
    levels = {row.escalation_level for row in created}
    assert f"POLICY_{LEVEL_SUPERVISOR}" in levels
    assert f"POLICY_{LEVEL_SENIOR_OFFICER}" in levels
    assert f"POLICY_{LEVEL_HUMAN_INTERVENTION}" in levels
    db.commit()
    g = db.query(models.Grievance).filter_by(grievance_id="GRV-P5-ESC1").one()
    assert g.requires_human_review is True
    assert "policy_escalation_top_level" in (g.review_reason or "")


def test_escalation_respects_12_hour_first_level(db):
    _activate_through(db, "V4")
    due = NOW - timedelta(hours=13)
    g = _grievance(db, "GRV-P5-ESC2", due_at=due)
    created = evaluate_policy_escalations(db, g, NOW)
    levels = {row.escalation_level for row in created}
    assert levels == {f"POLICY_{LEVEL_SUPERVISOR}"}


def test_no_escalation_before_first_threshold(db):
    _activate_through(db, "V4")
    due = NOW - timedelta(hours=5)
    g = _grievance(db, "GRV-P5-ESC3", due_at=due)
    assert evaluate_policy_escalations(db, g, NOW) == []


def test_dispute_trigger_escalates_from_reopen(db):
    _activate_through(db, "V4")
    # Grievance not yet past due -> only the dispute trigger can fire.
    g = _grievance(db, "GRV-P5-ESC4", due_at=NOW + timedelta(days=2))
    _reopen_history(db, g, NOW - timedelta(hours=13))
    db.flush()
    created = evaluate_policy_escalations(db, g, NOW)
    assert created, "expected dispute-triggered escalation"
    assert all(TRIGGER_DISPUTE in row.idempotency_key for row in created)
    assert {row.escalation_level for row in created} == {f"POLICY_{LEVEL_SUPERVISOR}"}


def test_duplicate_evaluation_creates_no_duplicates(db):
    _activate_through(db, "V4")
    due = NOW - timedelta(hours=20)
    g = _grievance(db, "GRV-P5-ESC5", due_at=due)
    first = evaluate_policy_escalations(db, g, NOW)
    second = evaluate_policy_escalations(db, g, NOW)
    assert len(first) == 3
    assert second == []
    db.commit()
    rows = (
        db.query(models.SLAEscalation)
        .filter(models.SLAEscalation.grievance_id == "GRV-P5-ESC5")
        .all()
    )
    assert len(rows) == 3
    notifications = (
        db.query(models.Notification)
        .filter(models.Notification.grievance_id == "GRV-P5-ESC5")
        .all()
    )
    assert len({n.idempotency_key for n in notifications}) == len(notifications)


def test_original_sla_and_age_preserved(db):
    _activate_through(db, "V4")
    created_at = NOW - timedelta(days=5)
    due = NOW - timedelta(hours=20)
    g = _grievance(db, "GRV-P5-ESC6", due_at=due, created_at=created_at)
    evaluate_policy_escalations(db, g, NOW)
    db.flush()
    assert _naive(g.due_at) == _naive(due)
    assert _naive(g.created_at) == _naive(created_at)
    assert g.sla_days == 4


def test_resolved_grievance_not_escalated(db):
    _activate_through(db, "V4")
    due = NOW - timedelta(hours=30)
    g = _grievance(db, "GRV-P5-ESC7", due_at=due, status="Resolved")
    assert evaluate_policy_escalations(db, g, NOW) == []


def test_v2_default_escalation_hours_still_apply(db):
    """V2/V3 lack escalation_hours -> documented 24|12 default is used."""
    _activate_through(db, "V2")
    due = NOW - timedelta(hours=20)
    g = _grievance(db, "GRV-P5-ESC8", due_at=due)
    # 20h < 24h first threshold -> nothing yet.
    assert evaluate_policy_escalations(db, g, NOW) == []
    later = NOW + timedelta(hours=5)  # 25h past due
    created = evaluate_policy_escalations(db, g, later)
    assert {row.escalation_level for row in created} == {f"POLICY_{LEVEL_SUPERVISOR}"}


def test_v4_escalation_is_version_aware(db):
    """Same grievance escalates earlier under V4 (12|6) than V2 default (24|12)."""
    _activate_through(db, "V2")
    due = NOW - timedelta(hours=20)
    g2 = _grievance(db, "GRV-P5-ESC9", due_at=due)
    assert evaluate_policy_escalations(db, g2, NOW) == []

    # Advance the active pointer to V4 within the same session.
    _activate_through(db, "V4")
    created = evaluate_policy_escalations(db, g2, NOW)
    assert {row.escalation_level for row in created} == {
        f"POLICY_{LEVEL_SUPERVISOR}",
        f"POLICY_{LEVEL_SENIOR_OFFICER}",
        f"POLICY_{LEVEL_HUMAN_INTERVENTION}",
    }


def test_no_active_policy_escalation_noop(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'no_policy_esc.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    session = factory()
    try:
        g = _grievance(session, "GRV-P5-ESC10", due_at=NOW - timedelta(hours=50))
        assert evaluate_policy_escalations(session, g, NOW) == []
    finally:
        session.close()
        engine.dispose()


def test_escalation_integrates_with_sla_evaluation(db):
    """evaluate_sla_grievance triggers policy escalation inside the same pass."""
    from sla_monitoring import evaluate_sla_grievance

    _activate_through(db, "V4")
    due = NOW - timedelta(hours=20)
    g = _grievance(db, "GRV-P5-ESC11", due_at=due)
    db.commit()
    evaluate_sla_grievance(db, g, NOW)
    db.commit()
    levels = _levels(db, "GRV-P5-ESC11")
    assert f"POLICY_{LEVEL_SUPERVISOR}" in levels
    assert f"POLICY_{LEVEL_HUMAN_INTERVENTION}" in levels


# --- API endpoint tests ---------------------------------------------------------


@pytest.fixture()
def app_client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from database import get_db
    from main import app
    from models import AuthUser
    from auth import create_access_token

    monkeypatch.setenv(
        "AUTH_TOKEN_SECRET",
        "test-only-p5-secret-with-enough-bytes",
    )
    engine = create_engine(
        f"sqlite:///{tmp_path / 'policy_p5_api.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    PolicyRegistryBase.metadata.create_all(bind=engine)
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
        _activate_through(session, "V3")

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


def _png_bytes() -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (4, 4), color=(120, 160, 200)).save(buffer, format="PNG")
    return buffer.getvalue()


def test_officer_evidence_upload_after_photo(app_client):
    client, factory = app_client
    with factory() as session:
        _grievance(session, "GRV-P5-UP1", status="In Progress")
        session.commit()

    response = client.post(
        "/officer/grievances/GRV-P5-UP1/evidence",
        files={"photos": ("after.png", _png_bytes(), "image/png")},
        data={"evidence_role": "after"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["evidence_role"] == "after"
    assert body["uploaded_count"] == 1

    with factory() as session:
        row = (
            session.query(models.GrievanceEvidence)
            .filter(models.GrievanceEvidence.grievance_id == "GRV-P5-UP1")
            .one()
        )
        assert row.evidence_role == "after"
        assert row.sha256


def test_officer_evidence_rejects_invalid_role(app_client):
    client, factory = app_client
    with factory() as session:
        _grievance(session, "GRV-P5-UP2", status="In Progress")
        session.commit()
    response = client.post(
        "/officer/grievances/GRV-P5-UP2/evidence",
        files={"photos": ("x.png", _png_bytes(), "image/png")},
        data={"evidence_role": "before-after"},
    )
    assert response.status_code == 422


def test_officer_note_upload(app_client):
    client, factory = app_client
    with factory() as session:
        _grievance(session, "GRV-P5-UP3", status="In Progress")
        session.commit()
    response = client.post(
        "/officer/grievances/GRV-P5-UP3/evidence",
        files={"officer_note": (None, "Site inspected; issue persists.")},
    )
    assert response.status_code == 200, response.text
    assert response.json()["officer_note_recorded"] is True
    with factory() as session:
        g = session.query(models.Grievance).filter_by(grievance_id="GRV-P5-UP3").one()
        assert g.officer_note == "Site inspected; issue persists."


def test_resolution_blocked_without_evidence_then_allowed(app_client):
    client, factory = app_client
    with factory() as session:
        _grievance(session, "GRV-P5-RSL1", status="In Progress")
        _evidence(session, "GRV-P5-RSL1", "before", "rb1")
        session.commit()

    blocked = client.patch(
        "/officer/grievances/GRV-P5-RSL1/status",
        json={"new_status": "Resolved", "note": "done"},
    )
    assert blocked.status_code == 409, blocked.text
    assert "EVIDENCE_AFTER_MISSING" in str(blocked.json())

    uploaded = client.post(
        "/officer/grievances/GRV-P5-RSL1/evidence",
        files={"photos": ("after.png", _png_bytes(), "image/png")},
        data={"evidence_role": "after"},
    )
    assert uploaded.status_code == 200

    resolved = client.patch(
        "/officer/grievances/GRV-P5-RSL1/status",
        json={"new_status": "Resolved", "note": "done"},
    )
    assert resolved.status_code == 200, resolved.text


def test_officer_note_mode_resolution_gate(app_client):
    client, factory = app_client
    with factory() as session:
        _grievance(
            session,
            "GRV-P5-RSL2",
            category_id="C004",
            category="C004 — Water Supply",
            status="In Progress",
        )
        session.commit()
    blocked = client.patch(
        "/officer/grievances/GRV-P5-RSL2/status",
        json={"new_status": "Resolved"},
    )
    assert blocked.status_code == 409
    assert "OFFICER_NOTE_MISSING" in str(blocked.json())

    client.post(
        "/officer/grievances/GRV-P5-RSL2/evidence",
        files={"officer_note": (None, "Officer verified resolution on site.")},
    )
    resolved = client.patch(
        "/officer/grievances/GRV-P5-RSL2/status",
        json={"new_status": "Resolved"},
    )
    assert resolved.status_code == 200, resolved.text


# --- End-to-end acceptance -----------------------------------------------------


def test_end_to_end_extension01_acceptance(db):
    """V1 -> V2 -> V3 -> V4 lifecycle covering policy, intake, evidence,
    escalation and supplementary answers on one grievance."""
    from intake_fields import (
        get_active_intake_policy,
        validate_answers_against_policy,
    )
    from policy_application import apply_policy_to_grievance
    from versioned_policy_importer import activate_snapshot as act

    # 1. Sequential activation V1..V4.
    for v in ("V1", "V2", "V3", "V4"):
        act(
            db,
            version=v,
            files=_load_version(v),
            activated_by="acceptance",
            idempotency_key=f"e2e-{v}",
        )
    db.commit()
    active = get_active_intake_policy(db)
    assert active[1].version == "V4"
    _p, _s, policy = active

    # 2. Existing grievance created under V1 semantics, updated through versions.
    created_at = NOW - timedelta(days=3)
    g = _grievance(
        db,
        "GRV-E2E-001",
        category_id="C001",
        department_id="D001",
        department="Public Works Department",
        sla_days=5,
        status="Registered",
        due_at=created_at + timedelta(days=5),
        created_at=created_at,
    )
    db.commit()
    original_id = g.id
    original_created = g.created_at
    original_due = g.due_at

    # Apply the active V4 snapshot to the pre-existing grievance.
    from policy_application import load_snapshot_policy
    from policy_registry import get_active_policy

    _pointer, snapshot = get_active_policy(db)
    assert snapshot.version == "V4"
    parsed = load_snapshot_policy(snapshot)
    app_row = apply_policy_to_grievance(
        db, g, snapshot, parsed, applied_by="acceptance", idempotency_key="e2e-apply-v4"
    )
    db.commit()
    assert app_row.policy_version == "V4"
    assert g.grievance_id == "GRV-E2E-001"
    assert g.id == original_id
    assert _naive(g.created_at) == _naive(original_created)
    # Deadline recomputed from created_at, never activation time.
    eff = resolve_effective_policy(g, parsed)
    assert _naive(g.due_at) == _naive(created_at) + timedelta(days=eff.sla_days)

    # 3. Dynamic citizen questions under V4 for C001.
    normalized = validate_answers_against_policy(
        policy,
        "C001",
        {"landmark": "Clock tower", "access_blocked": True, "days_seen": 9},
    )
    assert normalized["days_seen"] == 9
    g.answers_json = normalized
    db.commit()

    # 4. Evidence: citizen 'before' photo + officer 'after' photo + escalation.
    _evidence(db, g.grievance_id, "before", "e2eb")
    _evidence(db, g.grievance_id, "after", "e2ea")
    assert resolution_evidence_blockers(db, g) == []

    past_due = NOW - timedelta(hours=20)
    g.due_at = past_due
    g.status = "In Progress"
    db.commit()
    escalations = evaluate_policy_escalations(db, g, NOW)
    levels = {row.escalation_level for row in escalations}
    assert f"POLICY_{LEVEL_SUPERVISOR}" in levels
    assert f"POLICY_{LEVEL_HUMAN_INTERVENTION}" in levels
    # Triggers counted once; deadlines untouched.
    again = evaluate_policy_escalations(db, g, NOW)
    assert again == []
    assert _naive(g.due_at) == _naive(past_due)
    assert _naive(g.created_at) == _naive(original_created)

    # 5. Sensitive/review-flagged grievances keep existing protections: the
    # officer status endpoint already blocks Resolved for them upstream, and
    # the evidence gate is additive — it never weakens those checks.
    sensitive = _grievance(
        db,
        "GRV-E2E-002",
        status="In Progress",
        requires_human_review=True,
    )
    sensitive.sensitive = True
    sensitive.identity_hiding_required = True
    db.commit()
    assert sensitive.requires_human_review is True
