import importlib
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, Response
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

_BACKEND_DIR = Path(__file__).resolve().parent
_AI_AGENTS_DIR = _BACKEND_DIR.parent / "ai-agents"
for _path in (str(_BACKEND_DIR), str(_AI_AGENTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

_TEST_ENV = {
    "JANSETU_EXECUTION_MODE": "LOCAL_TEST_MODE",
    "JANSETU_DEMO_MODE": "false",
    "DB_USER": "tracking_reissue_unit",
    "DB_PASSWORD": "never-used-test-value",
    "DB_HOST": "127.0.0.1",
    "DB_PORT": "5432",
    "DB_NAME": "tracking_reissue_unit_never_connect",
    "AUTH_TOKEN_SECRET": "tracking-reissue-unit-test-secret-not-used-for-auth",
}
_previous_env = {key: os.environ.get(key) for key in _TEST_ENV}
os.environ.update(_TEST_ENV)

try:
    environment = importlib.import_module("environment")
    original_environment_loader = environment.load_application_environment
    environment.load_application_environment = lambda *_args, **_kwargs: False
    models = importlib.import_module("models")
    auth = importlib.import_module("auth")
    main = importlib.import_module("main")
    schemas = importlib.import_module("schemas")
    tracking_credentials = importlib.import_module("tracking_credentials")
finally:
    if "original_environment_loader" in globals():
        environment.load_application_environment = original_environment_loader
    for key, value in _previous_env.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value

AuthRole = auth.AuthRole
AuthenticatedPrincipal = auth.AuthenticatedPrincipal
TrackingCredentialReissueRequest = schemas.TrackingCredentialReissueRequest


class FakeQuery:
    def __init__(self, grievance):
        self.grievance = grievance
        self.lock_requested = False

    def filter(self, *_conditions):
        return self

    def with_for_update(self):
        self.lock_requested = True
        return self

    def first(self):
        return self.grievance


class FakeSession:
    def __init__(self, grievance, *, fail_commit=False):
        self.query_result = FakeQuery(grievance)
        self.grievance = grievance
        self.previous_hash = grievance.tracking_credential_hash
        self.added = []
        self.commit_count = 0
        self.rollback_count = 0
        self.fail_commit = fail_commit

    def query(self, model):
        assert model is models.Grievance
        return self.query_result

    def add(self, item):
        self.added.append(item)

    def commit(self):
        self.commit_count += 1
        if self.fail_commit:
            raise SQLAlchemyError("simulated commit failure")

    def rollback(self):
        self.rollback_count += 1
        self.grievance.tracking_credential_hash = self.previous_hash
        self.added.clear()


def _principal(role=AuthRole.ADMIN):
    return AuthenticatedPrincipal(
        user_id=1,
        username=f"test.{role.value.lower()}",
        role=role,
        department_id=None,
        district_id=None,
    )


def _grievance(tracking_hash=None):
    return SimpleNamespace(
        id=42,
        grievance_id="GRV-B8B294F0",
        tracking_credential_hash=tracking_hash,
        status="Under Review",
        complaint_text="Fictional complaint text must remain unchanged.",
        policy_status="HUMAN_REVIEW_REQUIRED",
        requires_human_review=True,
        sensitive=True,
        identity_hiding_required=True,
    )


def _call_reissue(db, *, reason="Citizen requested a new tracking credential."):
    response = Response()
    result = main.reissue_tracking_credential(
        "GRV-B8B294F0",
        TrackingCredentialReissueRequest(reason=reason),
        response=response,
        principal=_principal(),
        db=db,
    )
    return result, response


def _post_reissue_request(reason, db):
    original_overrides = main.app.dependency_overrides.copy()
    main.app.dependency_overrides.update(
        {
            auth.get_current_principal: lambda: _principal(),
            auth.require_authenticated_by_default: lambda: None,
            main.case_memory_mode_request_guard: lambda: None,
            main.get_db: lambda: db,
        }
    )
    try:
        client = TestClient(main.app)
        return client.post(
            "/admin/grievances/GRV-B8B294F0/tracking-credential/reissue",
            json={"reason": reason},
        )
    finally:
        main.app.dependency_overrides.clear()
        main.app.dependency_overrides.update(original_overrides)


def test_route_requires_admin_dependency_and_rejects_other_staff_roles():
    from fastapi.routing import APIRoute

    route = next(
        route
        for route in main.app.routes
        if isinstance(route, APIRoute)
        and route.path == "/admin/grievances/{grievance_id}/tracking-credential/reissue"
    )
    assert any(
        dependency.call is auth.require_admin
        for dependency in route.dependant.dependencies
    )
    assert route.include_in_schema is False

    assert auth.require_admin(_principal(AuthRole.ADMIN)) == _principal(AuthRole.ADMIN)
    for role in (AuthRole.DEPARTMENT_OFFICER, AuthRole.COLLECTOR):
        with pytest.raises(HTTPException) as error:
            auth.require_admin(_principal(role))
        assert error.value.status_code == 403


def test_route_registration_gate_requires_explicit_local_demo_mode(monkeypatch):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    assert main._tracking_credential_reissue_enabled() is True

    monkeypatch.delenv("JANSETU_EXECUTION_MODE")
    assert main._tracking_credential_reissue_enabled() is False

    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "UNSUPPORTED_MODE")
    assert main._tracking_credential_reissue_enabled() is False


@pytest.mark.parametrize(
    ("mode", "demo_mode"),
    [
        ("", "true"),
        ("JUDGING_MODE", "true"),
        ("LOCAL_TEST_MODE", "false"),
        ("LOCAL_TEST_MODE", "1"),
        ("UNSUPPORTED_MODE", "true"),
    ],
)
def test_environment_guard_fails_closed_outside_explicit_demo_mode(
    monkeypatch,
    mode,
    demo_mode,
):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", mode)
    monkeypatch.setenv("JANSETU_DEMO_MODE", demo_mode)
    grievance = _grievance("old-hash")
    db = FakeSession(grievance)

    with pytest.raises(HTTPException) as error:
        _call_reissue(db)

    assert error.value.status_code == 404
    assert db.query_result.lock_requested is False
    assert db.commit_count == 0
    assert db.added == []


def test_demo_admin_reissue_invalidates_old_credential_and_audits_without_secrets(
    monkeypatch,
):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    old_credential = tracking_credentials.generate_tracking_credential()
    old_hash = tracking_credentials.hash_tracking_credential(old_credential)
    grievance = _grievance(old_hash)
    before = (
        grievance.status,
        grievance.complaint_text,
        grievance.policy_status,
        grievance.requires_human_review,
        grievance.sensitive,
        grievance.identity_hiding_required,
    )
    db = FakeSession(grievance)

    result, response = _call_reissue(db)

    new_credential = result.tracking_credential
    assert tracking_credentials.verify_tracking_credential(
        grievance.tracking_credential_hash,
        new_credential,
    )
    assert not tracking_credentials.verify_tracking_credential(
        grievance.tracking_credential_hash,
        old_credential,
    )
    assert grievance.tracking_credential_hash == (
        tracking_credentials.hash_tracking_credential(new_credential)
    )
    assert db.query_result.lock_requested is True
    assert db.commit_count == 1
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Pragma"] == "no-cache"
    assert result.grievance_id == "GRV-B8B294F0"
    assert (
        grievance.status,
        grievance.complaint_text,
        grievance.policy_status,
        grievance.requires_human_review,
        grievance.sensitive,
        grievance.identity_hiding_required,
    ) == before

    assert len(db.added) == 1
    audit = db.added[0]
    audit_details = json.loads(audit.details)
    assert audit.action == "TRACKING_CREDENTIAL_REISSUED"
    assert audit.entity_type == "grievance"
    assert audit.entity_id == "GRV-B8B294F0"
    assert audit.performed_by == "test.admin"
    assert audit_details == {"reason": "Citizen requested a new tracking credential."}
    assert new_credential not in audit.details
    assert old_credential not in audit.details
    assert (
        tracking_credentials.hash_tracking_credential(new_credential)
        not in audit.details
    )
    assert old_hash not in audit.details


def test_reissue_reason_cannot_store_a_known_credential_or_hash(monkeypatch):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    old_credential = tracking_credentials.generate_tracking_credential()
    old_hash = tracking_credentials.hash_tracking_credential(old_credential)
    grievance = _grievance(old_hash)
    db = FakeSession(grievance)

    for reason in (
        f"Reissue after credential loss: {old_credential}",
        f"Reissue after hash loss: {old_hash}",
    ):
        with pytest.raises(HTTPException) as error:
            _call_reissue(db, reason=reason)
        assert error.value.status_code == 422

    assert grievance.tracking_credential_hash == old_hash
    assert db.commit_count == 0
    assert db.added == []


def test_failed_atomic_commit_rolls_back_hash_and_audit(monkeypatch):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    old_hash = tracking_credentials.hash_tracking_credential(
        tracking_credentials.generate_tracking_credential()
    )
    grievance = _grievance(old_hash)
    db = FakeSession(grievance, fail_commit=True)

    with pytest.raises(HTTPException) as error:
        _call_reissue(db)

    assert error.value.status_code == 503
    assert grievance.tracking_credential_hash == old_hash
    assert db.commit_count == 1
    assert db.rollback_count == 1
    assert db.added == []


@pytest.mark.parametrize("reason", ["", "    ", "abcd", "x" * 1001])
def test_reissue_requires_a_bounded_nonblank_reason(reason):
    with pytest.raises(ValidationError):
        TrackingCredentialReissueRequest(reason=reason)


def test_blank_reason_returns_generic_validation_error(monkeypatch, caplog):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    db = FakeSession(_grievance())

    response = _post_reissue_request("   ", db)

    assert response.status_code == 422
    assert response.json() == {
        "detail": "Invalid tracking credential reissue request."
    }
    assert "input" not in response.text
    assert "   " not in caplog.text
    assert db.commit_count == 0


def test_overlong_reason_is_not_echoed_in_response_or_logs(monkeypatch, caplog):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    marker = "SYNTHETIC-PRIVATE-REASON-MARKER"
    reason = marker + ("x" * (1001 - len(marker)))
    db = FakeSession(_grievance())

    response = _post_reissue_request(reason, db)

    assert response.status_code == 422
    assert response.json() == {
        "detail": "Invalid tracking credential reissue request."
    }
    assert marker not in response.text
    assert marker not in caplog.text
    assert db.commit_count == 0


def test_sensitive_invalid_reason_does_not_leak_credential_or_hash(
    monkeypatch,
    caplog,
):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    credential = tracking_credentials.generate_tracking_credential()
    credential_hash = tracking_credentials.hash_tracking_credential(credential)
    reason = f"Credential lost: {credential}; prior hash: {credential_hash}"
    db = FakeSession(_grievance(credential_hash))

    response = _post_reissue_request(reason, db)

    assert response.status_code == 422
    assert response.json() == {
        "detail": "The reissue reason must not contain tracking credential data."
    }
    for sensitive_value in (credential, credential_hash):
        assert sensitive_value not in response.text
        assert sensitive_value not in caplog.text
    assert db.commit_count == 0
    assert db.added == []
