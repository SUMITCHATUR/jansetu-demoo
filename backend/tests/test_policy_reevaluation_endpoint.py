from datetime import datetime, timezone
from contextlib import nullcontext
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

BACKEND_DIR = Path(__file__).resolve().parents[1]
AI_AGENTS_DIR = BACKEND_DIR.parent / "ai-agents"

for path in (str(BACKEND_DIR), str(AI_AGENTS_DIR)):
    if path not in sys.path:
        sys.path.insert(0, path)

import models
import policy_router
import policy_agent.workflow as policy_workflow


class FakeQuery:
    def __init__(self, result):
        self.result = result

    def filter(self, *_args):
        return self

    def with_for_update(self):
        return self

    def order_by(self, *_args):
        return self

    def first(self):
        return self.result

    def all(self):
        return self.result


class FakeDB:
    def __init__(self, grievance):
        self.grievance = grievance
        self.query_count = 0
        self.added = []
        self.committed = False
        self.rolled_back = False

    def query(self, model):
        self.query_count += 1
        if model is models.Grievance:
            return FakeQuery(self.grievance)
        if model is models.DepartmentDirectoryEntry:
            return FakeQuery([])
        raise AssertionError(f"Unexpected query model: {model}")

    def begin_nested(self):
        return nullcontext()

    def add(self, item):
        self.added.append(item)

    def flush(self):
        pass

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True


def make_grievance():
    return SimpleNamespace(
        grievance_id="GRV-TEST-001",
        complaint_text="Ward 5 garbage collection missed for four days.",
        citizen_category="Sanitation",
        location="Ward 5, Shivaji Nagar",
        sensitive=False,
        created_at=datetime.now(timezone.utc),
        policy_status="HUMAN_REVIEW_REQUIRED",
        department_id=None,
        department="Human Review",
        status="Under Review",
        assigned_officer=None,
        officer_assignment_status="PENDING",
    )


def test_admin_policy_reevaluation_persists_decision_and_audit(monkeypatch):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")

    grievance = make_grievance()
    db = FakeDB(grievance)
    principal = SimpleNamespace(username="test.admin")
    monkeypatch.setattr(
        policy_router,
        "check_duplicate_candidates",
        lambda *_: {"status": "NO_DUPLICATE_FOUND", "candidates": []},
    )

    decision = SimpleNamespace(
        policy_status="APPROVED",
        department_id="D003",
        requires_human_review=False,
    )

    captured = {}

    monkeypatch.setattr(
        policy_router,
        "get_active_master_entries",
        lambda *_args: [],
    )
    monkeypatch.setattr(
        policy_router,
        "evaluate_policy",
        lambda payload, *_args: captured.setdefault("payload", payload) or decision,
    )

    # Return the intended decision while recording the input.
    def fake_evaluate(payload, *_args):
        captured["payload"] = payload
        return decision

    monkeypatch.setattr(policy_router, "evaluate_policy", fake_evaluate)

    def fake_persist(target, result):
        assert target is grievance
        assert result is decision
        target.policy_status = result.policy_status
        target.department_id = result.department_id
        target.requires_human_review = result.requires_human_review

    monkeypatch.setattr(
        policy_workflow,
        "_persist_decision_to_grievance",
        fake_persist,
    )

    result = policy_router.re_evaluate_grievance_policy(
        "GRV-TEST-001",
        principal,
        db,
    )

    assert result is decision
    assert captured["payload"].original_complaint == grievance.complaint_text
    assert captured["payload"].citizen_confirmed is True
    assert grievance.policy_status == "APPROVED"
    assert grievance.department_id == "D003"

    # Re-evaluation must not resolve or assign the grievance.
    assert grievance.status == "Under Review"
    assert grievance.assigned_officer is None
    assert grievance.officer_assignment_status == "PENDING"

    assert db.committed is True
    assert db.rolled_back is False
    assert len(db.added) == 1
    assert db.added[0].action == "POLICY_REEVALUATED"
    assert db.added[0].entity_id == "GRV-TEST-001"


def test_policy_reevaluation_is_blocked_in_judging_mode(monkeypatch):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")

    db = FakeDB(make_grievance())
    principal = SimpleNamespace(username="test.admin")

    with pytest.raises(HTTPException) as exc:
        policy_router.re_evaluate_grievance_policy(
            "GRV-TEST-001",
            principal,
            db,
        )

    assert exc.value.status_code == 404
    assert db.query_count == 0
    assert db.committed is False



def test_reevaluation_runs_duplicate_detection_for_approved_safe_grievance(monkeypatch):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")

    grievance = make_grievance()
    grievance.id = 101
    grievance.identity_hiding_required = False
    grievance.requires_human_review = False
    grievance.duplicate_detection_status = None

    db = FakeDB(grievance)
    decision = SimpleNamespace(
        policy_status="APPROVED",
        department_id="D003",
        requires_human_review=False,
        is_sensitive=False,
        identity_hiding_required=False,
        review_reason=None,
    )
    calls = []

    monkeypatch.setattr(policy_router, "get_active_master_entries", lambda *_: [])
    monkeypatch.setattr(
        policy_router,
        "evaluate_policy",
        lambda *_: decision,
    )
    monkeypatch.setattr(
        policy_workflow,
        "_persist_decision_to_grievance",
        lambda target, result: (
            setattr(target, "policy_status", result.policy_status),
            setattr(target, "department_id", result.department_id),
            setattr(target, "requires_human_review", result.requires_human_review),
            setattr(target, "identity_hiding_required", result.identity_hiding_required),
            setattr(target, "sensitive", result.is_sensitive),
        ),
    )

    def fake_duplicate_check(session, target, models_module):
        calls.append((session, target, models_module))
        target.duplicate_detection_status = "NO_DUPLICATE_FOUND"
        return {"status": "NO_DUPLICATE_FOUND", "candidates": []}

    monkeypatch.setattr(
        policy_router,
        "check_duplicate_candidates",
        fake_duplicate_check,
        raising=False,
    )

    result = policy_router.re_evaluate_grievance_policy(
        "GRV-TEST-001",
        SimpleNamespace(username="test.admin"),
        db,
    )

    assert result is decision
    assert calls == [(db, grievance, models)]
    assert grievance.duplicate_detection_status == "NO_DUPLICATE_FOUND"
    assert grievance.status == "Under Review"
    assert grievance.assigned_officer is None
    assert grievance.officer_assignment_status == "PENDING"


def test_reevaluation_routes_possible_duplicate_to_human_review(monkeypatch):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")

    grievance = make_grievance()
    grievance.id = 102
    grievance.identity_hiding_required = False
    grievance.requires_human_review = False
    grievance.duplicate_detection_status = None

    db = FakeDB(grievance)
    decision = SimpleNamespace(
        policy_status="APPROVED",
        department_id="D003",
        requires_human_review=False,
        is_sensitive=False,
        identity_hiding_required=False,
        review_reason=None,
    )

    monkeypatch.setattr(policy_router, "get_active_master_entries", lambda *_: [])
    monkeypatch.setattr(policy_router, "evaluate_policy", lambda *_: decision)

    def fake_persist(target, result):
        target.policy_status = result.policy_status
        target.department_id = result.department_id
        target.requires_human_review = result.requires_human_review
        target.identity_hiding_required = result.identity_hiding_required
        target.sensitive = result.is_sensitive

    monkeypatch.setattr(
        policy_workflow,
        "_persist_decision_to_grievance",
        fake_persist,
    )
    monkeypatch.setattr(
        policy_router,
        "check_duplicate_candidates",
        lambda *_: {
            "status": "POSSIBLE_DUPLICATE",
            "candidates": [
                SimpleNamespace(matched_grievance_id="GRV-MATCH-001")
            ],
        },
        raising=False,
    )

    policy_router.re_evaluate_grievance_policy(
        "GRV-TEST-001",
        SimpleNamespace(username="test.admin"),
        db,
    )

    assert grievance.duplicate_detection_status == "POSSIBLE_DUPLICATE"
    assert grievance.status == "Under Review"
    assert grievance.requires_human_review is True
    assert "GRV-MATCH-001" in grievance.review_reason
    # Already Under Review: avoid creating a duplicate status transition.
    assert not any(
        isinstance(item, models.StatusHistory)
        and item.new_status == "Under Review"
        for item in db.added
    )
    assert any(
        isinstance(item, models.AuditLog)
        and item.action == "DUPLICATE_REVIEW_REQUIRED"
        for item in db.added
    )
    assert grievance.assigned_officer is None
    assert grievance.officer_assignment_status == "PENDING"


def test_reevaluation_does_not_repeat_completed_duplicate_check(monkeypatch):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")

    grievance = make_grievance()
    grievance.identity_hiding_required = False
    grievance.requires_human_review = False
    grievance.duplicate_detection_status = "NO_DUPLICATE_FOUND"

    db = FakeDB(grievance)
    decision = SimpleNamespace(
        policy_status="APPROVED",
        department_id="D003",
        requires_human_review=False,
        is_sensitive=False,
        identity_hiding_required=False,
        review_reason=None,
    )

    monkeypatch.setattr(policy_router, "get_active_master_entries", lambda *_: [])
    monkeypatch.setattr(policy_router, "evaluate_policy", lambda *_: decision)
    monkeypatch.setattr(
        policy_workflow,
        "_persist_decision_to_grievance",
        lambda target, result: None,
    )

    def unexpected_duplicate_check(*_args):
        pytest.fail("Completed duplicate detection must not run again.")

    monkeypatch.setattr(
        policy_router,
        "check_duplicate_candidates",
        unexpected_duplicate_check,
        raising=False,
    )

    policy_router.re_evaluate_grievance_policy(
        "GRV-TEST-001",
        SimpleNamespace(username="test.admin"),
        db,
    )

    assert grievance.duplicate_detection_status == "NO_DUPLICATE_FOUND"


@pytest.mark.parametrize(
    ("policy_status", "requires_human_review", "department_assigned", "expected"),
    [
        ("APPROVED", False, "Water Department", "Water Department"),
        ("HUMAN_REVIEW_REQUIRED", True, None, "Pending Policy Check"),
        ("APPROVED", True, "Sanitation Department", "Pending Policy Check"),
        ("APPROVED", False, None, "Pending Policy Check"),
    ],
)
def test_policy_reevaluation_persistence_updates_department_display(
    monkeypatch,
    policy_status,
    requires_human_review,
    department_assigned,
    expected,
):
    monkeypatch.setattr(
        policy_workflow,
        "is_trusted_policy_decision_output",
        lambda _decision: True,
    )
    monkeypatch.setattr(
        policy_workflow,
        "_verified_deployment_district_id",
        lambda _decision: None,
    )

    grievance = SimpleNamespace(department="Old Department")
    decision = SimpleNamespace(
        policy_status=policy_status,
        category_id="C006",
        department_id="D003",
        department_assigned=department_assigned,
        sla_days=None,
        due_at=None,
        is_sensitive=False,
        identity_hiding_required=False,
        requires_human_review=requires_human_review,
        review_reason=None,
        policy_evidence=[],
        decided_at=datetime.now(timezone.utc),
        validated_category="Sanitation and Waste",
    )

    policy_workflow._persist_decision_to_grievance(grievance, decision)

    assert grievance.department == expected
    assert grievance.department_id == "D003"

def test_reevaluation_preserves_existing_district_when_new_decision_has_none(monkeypatch):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")

    grievance = make_grievance()
    grievance.id = 201
    grievance.district_id = "DEMO-DISTRICT-NANDED"
    grievance.requires_human_review = False
    grievance.identity_hiding_required = False
    grievance.duplicate_detection_status = "NO_DUPLICATE_FOUND"

    db = FakeDB(grievance)
    decision = SimpleNamespace(
        policy_status="HUMAN_REVIEW_REQUIRED",
        department_id=None,
        requires_human_review=True,
        is_sensitive=True,
        identity_hiding_required=True,
        review_reason="Sensitive complaint requires human review.",
    )

    monkeypatch.setattr(policy_router, "get_active_master_entries", lambda *_: [])
    monkeypatch.setattr(policy_router, "evaluate_policy", lambda *_: decision)

    def fake_persist(target, result):
        target.district_id = None
        target.policy_status = result.policy_status
        target.department_id = result.department_id
        target.requires_human_review = result.requires_human_review
        target.sensitive = result.is_sensitive
        target.identity_hiding_required = result.identity_hiding_required

    monkeypatch.setattr(policy_workflow, "_persist_decision_to_grievance", fake_persist)

    policy_router.re_evaluate_grievance_policy(
        "GRV-TEST-001", SimpleNamespace(username="test.admin"), db
    )

    assert grievance.district_id == "DEMO-DISTRICT-NANDED"
    assert grievance.status == "Under Review"
    assert grievance.assigned_officer is None
    assert grievance.officer_assignment_status == "HUMAN_REVIEW_PENDING"
    assert any(
        isinstance(item, models.AuditLog)
        and item.action == "OFFICER_ASSIGNMENT_CLEARED"
        for item in db.added
    )


def test_reevaluation_clears_old_officer_when_department_changes(monkeypatch):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")

    grievance = make_grievance()
    grievance.id = 202
    grievance.policy_status = "APPROVED"
    grievance.department_id = "D001"
    grievance.status = "Assigned"
    grievance.assigned_officer = "Old Department Officer"
    grievance.officer_assignment_status = "ASSIGNED"
    grievance.requires_human_review = False
    grievance.identity_hiding_required = False
    grievance.duplicate_detection_status = "NO_DUPLICATE_FOUND"

    db = FakeDB(grievance)
    decision = SimpleNamespace(
        policy_status="APPROVED",
        department_id="D003",
        requires_human_review=False,
        is_sensitive=False,
        identity_hiding_required=False,
        review_reason=None,
    )

    monkeypatch.setattr(policy_router, "get_active_master_entries", lambda *_: [])
    monkeypatch.setattr(policy_router, "evaluate_policy", lambda *_: decision)

    def fake_persist(target, result):
        target.policy_status = result.policy_status
        target.department_id = result.department_id
        target.requires_human_review = result.requires_human_review
        target.sensitive = result.is_sensitive
        target.identity_hiding_required = result.identity_hiding_required

    monkeypatch.setattr(policy_workflow, "_persist_decision_to_grievance", fake_persist)

    policy_router.re_evaluate_grievance_policy(
        "GRV-TEST-001", SimpleNamespace(username="test.admin"), db
    )

    assert grievance.department_id == "D003"
    assert grievance.assigned_officer is None
    assert grievance.officer_assignment_status == "PENDING_OFFICER_ASSIGNMENT"
    assert grievance.status == "Under Review"
    assert any(
        isinstance(item, models.StatusHistory)
        and item.changed_by == "Admin Policy Reevaluation"
        for item in db.added
    )
