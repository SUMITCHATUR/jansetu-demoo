import importlib
import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

_BACKEND_DIR = Path(__file__).resolve().parent
_AI_AGENTS_DIR = _BACKEND_DIR.parent / "ai-agents"
for _path in (str(_BACKEND_DIR), str(_AI_AGENTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

_TEST_ENV = {
    "JANSETU_EXECUTION_MODE": "LOCAL_TEST_MODE",
    "JANSETU_DEMO_MODE": "0",
    "DB_USER": "human_review_unit",
    "DB_PASSWORD": "never-used-test-value",
    "DB_HOST": "127.0.0.1",
    "DB_PORT": "5432",
    "DB_NAME": "human_review_unit_never_connect",
    "AUTH_TOKEN_SECRET": "human-review-unit-test-secret-not-used-for-auth",
}


@pytest.fixture(scope="module", autouse=True)
def load_application_modules():
    previous_env = {key: os.environ.get(key) for key in _TEST_ENV}
    if "database" not in sys.modules:
        os.environ.update(_TEST_ENV)
    try:
        modules = {
            "models": importlib.import_module("models"),
            "auth": importlib.import_module("auth"),
            "main": importlib.import_module("main"),
            "policy_router": importlib.import_module("policy_router"),
            "schemas": importlib.import_module("schemas"),
        }
        globals().update(
            {
                "models": modules["models"],
                "AuthRole": modules["auth"].AuthRole,
                "AuthenticatedPrincipal": modules["auth"].AuthenticatedPrincipal,
                "update_grievance_status": modules["main"].update_grievance_status,
                "complete_human_review": modules["policy_router"].complete_human_review,
                "GrievanceStatusUpdate": modules["schemas"].GrievanceStatusUpdate,
                "HumanReviewCompletionRequest": modules["schemas"].HumanReviewCompletionRequest,
            }
        )
    finally:
        for key, value in previous_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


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
    def __init__(self, grievance):
        self.query_result = FakeQuery(grievance)
        self.added = []
        self.commit_count = 0
        self.rollback_count = 0

    def query(self, model):
        assert model is models.Grievance
        return self.query_result

    def add(self, item):
        self.added.append(item)

    def commit(self):
        self.commit_count += 1

    def rollback(self):
        self.rollback_count += 1


def _principal(role):
    return AuthenticatedPrincipal(
        user_id=1,
        username=f"test.{role.value.lower()}",
        role=role,
        department_id=None,
        district_id="DISTRICT-TEST" if role is AuthRole.COLLECTOR else None,
    )


def _grievance(**overrides):
    values = {
        "id": 42,
        "grievance_id": "GRV-REVIEW-001",
        "status": "Under Review",
        "requires_human_review": True,
        "sensitive": False,
        "identity_hiding_required": False,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_admin_completes_review_with_audit_without_resolving_grievance():
    grievance = _grievance()
    db = FakeSession(grievance)

    response = complete_human_review(
        grievance.grievance_id,
        HumanReviewCompletionRequest(note="Reviewed and routed for follow-up."),
        principal=_principal(AuthRole.ADMIN),
        db=db,
    )

    assert response.review_state == "COMPLETED"
    assert response.requires_human_review is False
    assert response.status == "Under Review"
    assert grievance.requires_human_review is False
    assert grievance.status == "Under Review"
    assert db.query_result.lock_requested is True
    assert db.commit_count == 1
    audit = db.added[0]
    assert audit.action == "HUMAN_REVIEW_COMPLETED"
    assert audit.entity_id == grievance.grievance_id
    assert audit.performed_by == "test.admin"
    assert "Reviewed and routed for follow-up." in audit.details


@pytest.mark.parametrize(
    "role_name",
    ["DEPARTMENT_OFFICER", "COLLECTOR"],
)
def test_officer_and_collector_cannot_complete_review(role_name):
    role = AuthRole(role_name)
    grievance = _grievance(sensitive=True, identity_hiding_required=True)
    db = FakeSession(grievance)

    with pytest.raises(HTTPException) as error:
        complete_human_review(
            grievance.grievance_id,
            HumanReviewCompletionRequest(note="Reviewed."),
            principal=_principal(role),
            db=db,
        )

    assert error.value.status_code == 403
    assert grievance.requires_human_review is True
    assert db.added == []
    assert db.commit_count == 0
    assert db.query_result.lock_requested is False


@pytest.mark.parametrize(
    ("sensitive", "identity_hiding_required"),
    [(True, False), (False, True), (False, None)],
)
def test_review_completion_preserves_resolution_protections(
    sensitive,
    identity_hiding_required,
):
    grievance = _grievance(
        sensitive=sensitive,
        identity_hiding_required=identity_hiding_required,
    )
    db = FakeSession(grievance)
    admin = _principal(AuthRole.ADMIN)

    complete_human_review(
        grievance.grievance_id,
        HumanReviewCompletionRequest(note="Safety review completed."),
        principal=admin,
        db=db,
    )

    assert grievance.sensitive is sensitive
    assert grievance.identity_hiding_required is identity_hiding_required
    assert grievance.status == "Under Review"
    assert grievance.requires_human_review is False
    with pytest.raises(HTTPException) as error:
        update_grievance_status(
            grievance.grievance_id,
            GrievanceStatusUpdate(new_status="Resolved"),
            principal=admin,
            db=db,
        )

    assert error.value.status_code == 403
    assert grievance.status == "Under Review"


def test_non_pending_and_repeated_review_completion_are_rejected():
    grievance = _grievance(requires_human_review=False)
    db = FakeSession(grievance)
    admin = _principal(AuthRole.ADMIN)

    with pytest.raises(HTTPException) as error:
        complete_human_review(
            grievance.grievance_id,
            HumanReviewCompletionRequest(note="Reviewed."),
            principal=admin,
            db=db,
        )

    assert error.value.status_code == 409
    assert db.commit_count == 0
    assert db.added == []

    grievance.requires_human_review = True
    complete_human_review(
        grievance.grievance_id,
        HumanReviewCompletionRequest(note="Reviewed."),
        principal=admin,
        db=db,
    )
    with pytest.raises(HTTPException) as repeated:
        complete_human_review(
            grievance.grievance_id,
            HumanReviewCompletionRequest(note="Reviewed again."),
            principal=admin,
            db=db,
        )

    assert repeated.value.status_code == 409
    assert db.commit_count == 1
    assert len(db.added) == 1


def test_review_completion_requires_a_nonblank_bounded_note():
    with pytest.raises(ValidationError):
        HumanReviewCompletionRequest(note="   ")

    with pytest.raises(ValidationError):
        HumanReviewCompletionRequest(note="x" * 1001)
