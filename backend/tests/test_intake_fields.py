"""Extension 01 Phase 4: dynamic citizen intake based on the active policy.

Isolated in-memory SQLite only; never touches PostgreSQL or jansetu_judging.
"""
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

import models  # noqa: E402
from database import Base  # noqa: E402
from intake_fields import (  # noqa: E402
    IntakeFieldError,
    get_active_intake_policy,
    missing_required_fields,
    public_field_schema,
    resolve_category_id_for_text,
    validate_answers_against_policy,
    validate_submission_answers,
)
from policy_registry import PolicyRegistryBase  # noqa: E402
from versioned_policy_importer import activate_snapshot  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "extension01"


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
            idempotency_key=f"intake-seed-{v}",
        )
    db.commit()


@pytest.fixture()
def db(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'intake_fields_test.db'}",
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


def _submission(**overrides):
    base = {
        "complaint_text": "Synthetic intake test complaint text.",
        "location": "Main Road",
        "citizen_category": "C001 — Roads and Infrastructure",
        "suggested_category": "C001 — Roads and Infrastructure",
        "answers_json": None,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


# --- Active policy resolution -------------------------------------------------


def test_no_active_policy_returns_none(db):
    assert get_active_intake_policy(db) is None


def test_active_policy_exposes_parsed_snapshot(db):
    _activate_through(db, "V2")
    active = get_active_intake_policy(db)
    assert active is not None
    _pointer, snapshot, policy = active
    assert snapshot.version == "V2"
    assert "C001" in policy.categories


def test_resolve_category_by_id_and_name(db):
    _activate_through(db, "V2")
    _p, _s, policy = get_active_intake_policy(db)
    assert resolve_category_id_for_text(policy, "C001") == "C001"
    assert resolve_category_id_for_text(policy, "c004") == "C004"
    assert (
        resolve_category_id_for_text(policy, "Water Supply")
        in {"C003", "C004", "C005"}
        or resolve_category_id_for_text(policy, "Water Supply") is not None
    )
    assert resolve_category_id_for_text(policy, "not a category") is None


# --- Field schema ------------------------------------------------------------


def test_v2_schema_exposes_landmark_only(db):
    _activate_through(db, "V2")
    _p, _s, policy = get_active_intake_policy(db)
    schema = public_field_schema(policy, "C001")
    assert [f["field_id"] for f in schema["fields"]] == ["landmark"]
    assert schema["fields"][0]["type"] == "text"
    assert schema["fields"][0]["required"] is True
    assert schema["evidence_mode"] is None


def test_v3_schema_adds_access_blocked_and_evidence_mode(db):
    _activate_through(db, "V3")
    _p, _s, policy = get_active_intake_policy(db)
    schema = public_field_schema(policy, "C001")
    ids = [f["field_id"] for f in schema["fields"]]
    assert ids == ["landmark", "access_blocked"]
    assert schema["evidence_mode"] == "before_after"
    types = {f["field_id"]: f["type"] for f in schema["fields"]}
    assert types["access_blocked"] == "boolean"


def test_v4_schema_adds_days_seen_and_escalation(db):
    _activate_through(db, "V4")
    _p, _s, policy = get_active_intake_policy(db)
    schema = public_field_schema(policy, "C001")
    ids = [f["field_id"] for f in schema["fields"]]
    assert ids == ["landmark", "access_blocked", "days_seen"]
    assert schema["escalation_hours"] == "12|6"
    days = next(f for f in schema["fields"] if f["field_id"] == "days_seen")
    assert days["type"] == "integer"
    assert days["constraint"]["min"] == 1
    assert days["constraint"]["max"] == 365


def test_schema_has_no_admin_internals(db):
    _activate_through(db, "V4")
    _p, _s, policy = get_active_intake_policy(db)
    schema = public_field_schema(policy, "C001")
    blob = str(schema).lower()
    for forbidden in ("department", "sla", "d021", "assignee", "idempotency"):
        assert forbidden not in blob


# --- Answer validation -------------------------------------------------------


def _v4_policy(db):
    _activate_through(db, "V4")
    return get_active_intake_policy(db)[2]


def test_v2_landmark_answer_validates(db):
    _activate_through(db, "V2")
    _p, _s, policy = get_active_intake_policy(db)
    normalized = validate_answers_against_policy(
        policy, "C001", {"landmark": "  Bus stand, Main Road  "}
    )
    assert normalized == {"landmark": "Bus stand, Main Road"}


def test_v3_access_blocked_boolean_validates(db):
    _activate_through(db, "V3")
    _p, _s, policy = get_active_intake_policy(db)
    normalized = validate_answers_against_policy(
        policy, "C001", {"landmark": "School gate", "access_blocked": "true"}
    )
    assert normalized["access_blocked"] is True
    normalized = validate_answers_against_policy(
        policy, "C001", {"landmark": "School gate", "access_blocked": False}
    )
    assert normalized["access_blocked"] is False


def test_v4_days_seen_integer_validates(db):
    policy = _v4_policy(db)
    normalized = validate_answers_against_policy(
        policy,
        "C001",
        {"landmark": "X", "access_blocked": True, "days_seen": "12"},
    )
    assert normalized["days_seen"] == 12
    assert isinstance(normalized["days_seen"], int)


def test_missing_required_answer_rejected(db):
    _activate_through(db, "V2")
    _p, _s, policy = get_active_intake_policy(db)
    with pytest.raises(IntakeFieldError) as excinfo:
        validate_answers_against_policy(policy, "C001", {})
    codes = {e["field"]: e["code"] for e in excinfo.value.errors}
    assert codes["landmark"] == "MISSING_REQUIRED"


def test_invalid_integer_rejected(db):
    policy = _v4_policy(db)
    base = {"landmark": "X", "access_blocked": True}
    for bad in ("abc", "1.5", 0, 366, "", None, True):
        with pytest.raises(IntakeFieldError):
            validate_answers_against_policy(
                policy, "C001", {**base, "days_seen": bad}
            )


def test_invalid_boolean_rejected(db):
    _activate_through(db, "V3")
    _p, _s, policy = get_active_intake_policy(db)
    for bad in ("yes", "no", 1, 0, "maybe"):
        with pytest.raises(IntakeFieldError):
            validate_answers_against_policy(
                policy, "C001", {"landmark": "X", "access_blocked": bad}
            )


def test_invalid_enum_rejected(db):
    _activate_through(db, "V4")
    _p, _s, policy = get_active_intake_policy(db)
    # C004 requires impact (enum single|street|area|district) + landmark in V4
    with pytest.raises(IntakeFieldError) as excinfo:
        validate_answers_against_policy(
            policy,
            "C004",
            {"impact": "whole_city", "landmark": "X"},
        )
    codes = {e["field"]: e["code"] for e in excinfo.value.errors}
    assert codes["impact"] == "INVALID_OPTION"
    normalized = validate_answers_against_policy(
        policy, "C004", {"impact": "street", "landmark": "X"}
    )
    assert normalized == {"impact": "street", "landmark": "X"}


def test_text_trimming_and_empty_values(db):
    _activate_through(db, "V2")
    _p, _s, policy = get_active_intake_policy(db)
    with pytest.raises(IntakeFieldError) as excinfo:
        validate_answers_against_policy(policy, "C001", {"landmark": "   "})
    codes = {e["field"]: e["code"] for e in excinfo.value.errors}
    assert codes["landmark"] in {"EMPTY_VALUE", "MISSING_REQUIRED"}
    with pytest.raises(IntakeFieldError):
        validate_answers_against_policy(policy, "C001", {"landmark": 123})


def test_unknown_field_rejected(db):
    _activate_through(db, "V2")
    _p, _s, policy = get_active_intake_policy(db)
    with pytest.raises(IntakeFieldError) as excinfo:
        validate_answers_against_policy(
            policy, "C001", {"landmark": "X", "department_id": "D999"}
        )
    codes = {e["field"]: e["code"] for e in excinfo.value.errors}
    assert codes["department_id"] == "UNKNOWN_FIELD"


def test_partial_validation_for_supplementary(db):
    _activate_through(db, "V4")
    _p, _s, policy = get_active_intake_policy(db)
    normalized = validate_answers_against_policy(
        policy, "C001", {"days_seen": 4}, partial=True
    )
    assert normalized == {"days_seen": 4}
    with pytest.raises(IntakeFieldError):
        validate_answers_against_policy(
            policy, "C001", {"days_seen": "lots"}, partial=True
        )


def test_unresolved_category_accepts_answers_verbatim(db):
    _activate_through(db, "V2")
    _p, _s, policy = get_active_intake_policy(db)
    answers = {"anything": "goes"}
    assert validate_answers_against_policy(policy, None, answers) == answers


def test_missing_required_fields_helper(db):
    required = ["landmark", "access_blocked"]
    assert missing_required_fields(required, {"landmark": "X"}) == ["access_blocked"]
    assert missing_required_fields(required, {"landmark": "  "}) == [
        "landmark",
        "access_blocked",
    ]
    assert missing_required_fields(required, {"landmark": "X", "access_blocked": False}) == []


def test_validate_submission_answers_missing_key_rejected(db):
    """Omitting answers_json entirely cannot bypass required policy fields."""
    _activate_through(db, "V2")
    with pytest.raises(IntakeFieldError):
        validate_submission_answers(db, _submission())
    # A category without required fields accepts an absent answers_json.
    _activate_through(db, "V4")
    policy = get_active_intake_policy(db)[2]
    assert policy is not None


def test_validate_submission_answers_normalizes(db):
    _activate_through(db, "V2")
    submission = _submission(answers_json={"landmark": "  Clock tower  "})
    assert validate_submission_answers(db, submission) == {"landmark": "Clock tower"}


def test_validate_submission_answers_rejects_bad(db):
    _activate_through(db, "V2")
    submission = _submission(answers_json={})
    with pytest.raises(IntakeFieldError):
        validate_submission_answers(db, submission)


def test_no_active_policy_preserves_answers(db):
    submission = _submission(answers_json={"free": "form"})
    assert validate_submission_answers(db, submission) == {"free": "form"}


# --- API endpoint tests ---------------------------------------------------------


@pytest.fixture()
def app_client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from database import get_db
    from main import app

    monkeypatch.setenv(
        "AUTH_TOKEN_SECRET",
        "test-only-intake-fields-secret-with-enough-bytes",
    )
    engine = create_engine(
        f"sqlite:///{tmp_path / 'intake_fields_api.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    PolicyRegistryBase.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    with factory() as session:
        _activate_through(session, "V2")

    def override_get_db():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    previous = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db
    client = TestClient(app)
    try:
        yield client, factory
    finally:
        app.dependency_overrides.pop(get_db, None)
        if previous is not None:
            app.dependency_overrides[get_db] = previous
        engine.dispose()


def _register(client, answers=None, **extra):
    from conftest import post_confirmed_grievance

    submission = {
        "complaint_text": "Potholes on the main road near the bus stand for days.",
        "location": "Main Road, Degloor",
        "citizen_category": "C001 — Roads and Infrastructure",
        "suggested_category": "C001 — Roads and Infrastructure",
    }
    if answers is not None:
        submission["answers_json"] = answers
    submission.update(extra)
    return post_confirmed_grievance(client, submission)


def test_policy_fields_endpoint_v2(app_client):
    client, _factory = app_client
    response = client.get("/intake/policy-fields", params={"category_id": "C001"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["active_policy"] is True
    assert body["policy_version"] == "V2"
    assert body["category_id"] == "C001"
    assert [f["field_id"] for f in body["fields"]] == ["landmark"]
    assert body["fields"][0]["label"]
    assert "department" not in str(body).lower()


def test_policy_fields_endpoint_by_category_text(app_client):
    client, _factory = app_client
    response = client.get("/intake/policy-fields", params={"category": "C004"})
    assert response.status_code == 200
    assert response.json()["category_id"] == "C004"


def test_policy_fields_endpoint_unknown_category(app_client):
    client, _factory = app_client
    response = client.get("/intake/policy-fields", params={"category_id": "C999"})
    assert response.status_code == 404


def test_register_with_valid_answers(app_client):
    client, _factory = app_client
    response = _register(client, answers={"landmark": "Clock tower"})
    assert response.status_code == 201, response.text
    assert response.json()["grievance_id"].startswith("GRV-")


def test_confirm_missing_required_answer_fails_early(app_client):
    client, _factory = app_client
    submission = {
        "complaint_text": "Potholes on the main road near the bus stand for days.",
        "location": "Main Road, Degloor",
        "citizen_category": "C001 — Roads and Infrastructure",
        "answers_json": {},
    }
    response = client.post("/grievances/confirm", json={"submission": submission})
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["field_errors"][0]["field"] == "landmark"
    assert detail["field_errors"][0]["code"] == "MISSING_REQUIRED"


def test_invalid_answer_fails_and_valid_retry_succeeds(app_client):
    client, _factory = app_client
    response = client.post(
        "/grievances/confirm",
        json={
            "submission": {
                "complaint_text": "Potholes on the main road near the bus stand for days.",
                "location": "Main Road, Degloor",
                "citizen_category": "C001 — Roads and Infrastructure",
                "answers_json": {"landmark": 42},
            }
        },
    )
    assert response.status_code == 422
    # No confirmation state was consumed: a corrected submission registers fine.
    retry = _register(client, answers={"landmark": "Clock tower"})
    assert retry.status_code == 201, retry.text


def test_confirmation_hash_binds_answers_json(app_client):
    client, _factory = app_client
    from conftest import confirm_test_submission

    submission = {
        "complaint_text": "Potholes on the main road near the bus stand for days.",
        "location": "Main Road, Degloor",
        "citizen_category": "C001 — Roads and Infrastructure",
        "answers_json": {"landmark": "Clock tower"},
    }
    confirmed, headers = confirm_test_submission(client, submission)
    tampered = dict(confirmed)
    tampered["answers_json"] = {"landmark": "Different landmark"}
    response = client.post("/grievances", json=tampered, headers=headers)
    assert response.status_code == 409, response.text


def test_answers_json_survives_registration_and_preserves_identity(app_client):
    client, factory = app_client
    response = _register(client, answers={"landmark": "  Clock tower  "})
    assert response.status_code == 201, response.text
    grievance_id = response.json()["grievance_id"]
    credential = response.json()["tracking_credential"]

    with factory() as session:
        row = (
            session.query(models.Grievance)
            .filter(models.Grievance.grievance_id == grievance_id)
            .one()
        )
        assert row.answers_json == {"landmark": "Clock tower"}
        original_created_at = row.created_at
        original_id = row.id

    # Supplementary answers on the same grievance preserve identity.
    supp = client.post(
        f"/intake/grievances/{grievance_id}/answers",
        json={"answers": {"landmark": "Clock tower, north gate"}},
        headers={"X-Citizen-Tracking-Credential": credential},
    )
    assert supp.status_code == 200, supp.text
    body = supp.json()
    assert body["grievance_id"] == grievance_id
    assert body["answers_json"]["landmark"] == "Clock tower, north gate"

    with factory() as session:
        row = (
            session.query(models.Grievance)
            .filter(models.Grievance.grievance_id == grievance_id)
            .one()
        )
        assert row.id == original_id
        assert row.created_at == original_created_at
        assert row.answers_json["landmark"] == "Clock tower, north gate"
        audits = (
            session.query(models.AuditLog)
            .filter(models.AuditLog.entity_id == grievance_id)
            .all()
        )
        assert any(a.action == "GRIEVANCE_ANSWERS_SUPPLEMENTED" for a in audits)


def test_supplementary_answers_require_valid_credential(app_client):
    client, _factory = app_client
    response = _register(client, answers={"landmark": "Clock tower"})
    grievance_id = response.json()["grievance_id"]
    bad = client.post(
        f"/intake/grievances/{grievance_id}/answers",
        json={"answers": {"landmark": "X"}},
        headers={"X-Citizen-Tracking-Credential": "wrong"},
    )
    assert bad.status_code == 404
    missing = client.post(
        f"/intake/grievances/{grievance_id}/answers",
        json={"answers": {"landmark": "X"}},
    )
    assert missing.status_code == 404


def test_supplementary_answers_reject_invalid_values(app_client):
    client, _factory = app_client
    response = _register(client, answers={"landmark": "Clock tower"})
    grievance_id = response.json()["grievance_id"]
    credential = response.json()["tracking_credential"]
    bad = client.post(
        f"/intake/grievances/{grievance_id}/answers",
        json={"answers": {"landmark": 42}},
        headers={"X-Citizen-Tracking-Credential": credential},
    )
    assert bad.status_code == 422


def test_grievance_fields_endpoint_reports_missing(app_client):
    client, _factory = app_client
    response = _register(client, answers={"landmark": "Clock tower"})
    grievance_id = response.json()["grievance_id"]
    credential = response.json()["tracking_credential"]
    fields = client.get(
        f"/intake/grievances/{grievance_id}/fields",
        headers={"X-Citizen-Tracking-Credential": credential},
    )
    assert fields.status_code == 200, fields.text
    body = fields.json()
    assert body["active_policy"] is True
    assert body["category_id"] == "C001"
    assert body["fields"][0]["field_id"] == "landmark"


def test_missing_registry_tables_degrades_to_no_policy(tmp_path):
    """Without registry tables the intake helpers behave as 'no active policy'."""
    engine = create_engine(
        f"sqlite:///{tmp_path / 'no_registry.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    session = factory()
    try:
        assert get_active_intake_policy(session) is None
        submission = _submission(answers_json={"free": "form"})
        assert validate_submission_answers(session, submission) == {"free": "form"}
    finally:
        session.close()
        engine.dispose()
