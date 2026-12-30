from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_AI_AGENTS_DIR = _BACKEND_DIR.parent / "ai-agents"
for _path in (str(_BACKEND_DIR), str(_AI_AGENTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import models  # noqa: E402
from action_agent.auto_resolution import (  # noqa: E402
    AutoResolutionFailure,
    SimulatedResolutionReceipt,
    SimulatedRoutineResolutionAction,
    assess_auto_resolution_eligibility,
    execute_simulated_auto_resolution,
)
from action_agent.tools import (  # noqa: E402
    ActionPolicyViolationError,
    update_grievance_status as execute_ai_status_update,
)
from auth import AuthRole, AuthenticatedPrincipal  # noqa: E402
from database import Base  # noqa: E402
from main import reopen_grievance, update_grievance_status  # noqa: E402
from policy_agent.engine import evaluate_policy  # noqa: E402
from policy_agent.importer import (  # noqa: E402
    get_active_master_provenance,
    parse_and_validate_dataset,
)
from policy_agent.schemas import (  # noqa: E402
    CategoryMasterRecordInput,
    DepartmentDirectoryPolicyEntry,
    PolicyEvaluationInput,
)
from schemas import GrievanceReopenRequest, GrievanceStatusUpdate  # noqa: E402


POLICY_SOURCE = "organizer-pack-test"
POLICY_VERSION = "test-version-1"
TRACKING_CREDENTIAL = "isolated-test-tracking-credential-value-012345"
NOW = datetime.now(timezone.utc)


@pytest.fixture
def auto_db(tmp_path):
    test_engine = create_engine(f"sqlite:///{tmp_path / 'auto-resolution-test.db'}")
    Base.metadata.create_all(bind=test_engine)
    test_session_factory = sessionmaker(bind=test_engine, autoflush=False)
    db = test_session_factory()
    try:
        yield db
    finally:
        db.close()
        test_engine.dispose()


def _category(**overrides):
    values = {
        "category_id": "C001",
        "category": "Roads and Infrastructure",
        "subcategory": "Pothole repair",
        "department_id": "D001",
        "department": "Public Works",
        "jurisdiction": ["Ward 4"],
        "sla_days": 7,
        "sensitive": False,
        "identity_hiding_required": False,
        "auto_resolution_allowed": True,
        "keywords": ["pothole"],
    }
    values.update(overrides)
    return CategoryMasterRecordInput(**values)


def _policy_input(**overrides):
    values = {
        "grievance_id": "GRV-AUTO-001",
        "original_complaint": "A pothole needs repair on the main road.",
        "problem": "Pothole repair",
        "suggested_category": "Pothole repair",
        "citizen_category": "Pothole repair",
        "location": "Ward 4",
        "is_sensitive": False,
        "citizen_confirmed": True,
        "registration_timestamp": NOW,
    }
    values.update(overrides)
    return PolicyEvaluationInput(**values)


def _approved_decision(*, entry=None, policy_input=None):
    policy_input = policy_input or _policy_input()
    entry = entry or _category()
    directory = DepartmentDirectoryPolicyEntry(
        department_id="D001",
        department="Public Works",
        jurisdiction=["Ward 4"],
    )
    return evaluate_policy(policy_input, [entry], [directory])


def test_sensitive_identity_hidden_category_cannot_auto_resolve():
    entry = CategoryMasterRecordInput(
        category_id="C010",
        category="Street Lighting and Electricity",
        subcategory="Exposed wire / electrical hazard",
        department_id="D005",
        department="Electricity Distribution Department",
        jurisdiction=None,
        sla_days=1,
        sensitive=True,
        identity_hiding_required=True,
        auto_resolution_allowed=False,
    )
    policy_input = _policy_input(
        original_complaint="An exposed electrical wire is hanging near a public path.",
        problem="An exposed electrical wire",
        suggested_category="Exposed wire / electrical hazard",
        citizen_category="Exposed wire / electrical hazard",
        location="Nanded",
        is_sensitive=True,
    )
    decision = evaluate_policy(
        policy_input,
        [entry],
        [
            DepartmentDirectoryPolicyEntry(
                department_id="D005",
                department="Electricity Distribution Department",
                jurisdiction=["Nanded"],
            )
        ],
    )
    grievance = type(
        "SensitiveGrievance",
        (),
        {
            "sensitive": True,
            "identity_hiding_required": True,
            "requires_human_review": True,
        },
    )()

    eligibility = assess_auto_resolution_eligibility(
        grievance=grievance,
        policy_input=policy_input,
        decision=decision,
        confirmation_consumed=True,
        duplicate_status="NO_DUPLICATE_FOUND",
        duplicate_candidate_count=0,
        synthetic=True,
        category_policy_source=POLICY_SOURCE,
        category_policy_version=POLICY_VERSION,
    )

    assert decision.requires_human_review is True
    assert decision.is_sensitive is True
    assert decision.identity_hiding_required is True
    assert decision.auto_resolution_allowed is False
    assert eligibility.status == "INELIGIBLE"


def _grievance(db, *, grievance_id="GRV-AUTO-001", **overrides):
    values = {
        "grievance_id": grievance_id,
        "tracking_credential_hash": "test-hash",
        "complaint_text": "A pothole needs repair on the main road.",
        "location": "Ward 4",
        "citizen_category": "Pothole repair",
        "category": "Roads and Infrastructure",
        "department": "Public Works",
        "status": "Registered",
        "data_origin": "SYNTHETIC_DEMO",
        "demo_scenario_key": "phase-h-routine-potholes-v2",
        "sensitive": False,
        "identity_hiding_required": False,
        "requires_human_review": False,
        "policy_status": "APPROVED",
        "category_id": "C001",
        "department_id": "D001",
        "sla_days": 7,
        "due_at": NOW + timedelta(days=7),
        "policy_decided_at": NOW,
    }
    values.update(overrides)
    grievance = models.Grievance(**values)
    db.add(grievance)
    db.flush()
    return grievance


def _execute(db, grievance, decision, **overrides):
    args = {
        "policy_input": _policy_input(),
        "decision": decision,
        "confirmation_consumed": True,
        "duplicate_status": "NO_DUPLICATE_FOUND",
        "duplicate_candidate_count": 0,
        "synthetic": True,
        "category_policy_source": POLICY_SOURCE,
        "category_policy_version": POLICY_VERSION,
    }
    args.update(overrides)
    return execute_simulated_auto_resolution(db, grievance, models, **args)


def test_eligible_non_sensitive_routine_grievance_resolves_with_evidence(auto_db):
    grievance = _grievance(auto_db)
    decision = _approved_decision()

    result = _execute(auto_db, grievance, decision)

    assert result.status == "RESOLVED"
    assert grievance.status == "Resolved"
    assert result.eligibility.classification == "SIMULATED_DEMO"
    evidence = auto_db.query(models.AutoResolutionEvidence).one()
    assert evidence.grievance_id == grievance.grievance_id
    assert evidence.actor == "AI_SYSTEM"
    assert evidence.classification == "SIMULATED_DEMO"
    assert evidence.category_policy_source == POLICY_SOURCE
    assert evidence.category_policy_version == POLICY_VERSION
    assert evidence.receipt_reference == result.receipt_reference
    assert auto_db.query(models.AuditLog).filter_by(
        action="AI_AUTO_RESOLUTION_COMPLETED",
        entity_id=grievance.grievance_id,
    ).one()
    notification = auto_db.query(models.Notification).one()
    assert notification.channel == "DEV_MOCK_ADAPTER"
    assert notification.delivery_status == "DELIVERED_DEV_MOCK"


def test_policy_workflow_runs_the_controlled_synthetic_resolution_path(
    auto_db,
    monkeypatch,
):
    from contextlib import contextmanager

    import policy_agent.workflow as policy_workflow
    from policy_agent.workflow import ConfirmedGrievanceWorkflow

    auto_db.add(
        models.DepartmentDirectoryEntry(
            officer_id="OFF-AUTO-TEST",
            officer_name="Synthetic Directory Entry",
            department_id="D001",
            department="Public Works",
            jurisdiction=["Ward 4"],
            is_active=True,
        )
    )
    grievance = _grievance(auto_db)

    def fake_case_memory(_self, _state):
        return {
            "case_memory_status": "HISTORY_DATA_UNAVAILABLE",
            "case_memory_report": None,
        }

    @contextmanager
    def fake_observation(*_args, **_kwargs):
        class NoopObservation:
            def update(self, **_updates):
                pass

        yield NoopObservation()

    def no_duplicate_match(_self, state):
        state["grievance"].duplicate_detection_status = "NO_DUPLICATE_FOUND"
        return {
            "duplicate_detection_status": "NO_DUPLICATE_FOUND",
            "duplicate_detection_report": {"candidates": []},
        }

    monkeypatch.setattr(ConfirmedGrievanceWorkflow, "_case_memory_node", fake_case_memory)
    monkeypatch.setattr(ConfirmedGrievanceWorkflow, "_duplicate_detection_node", no_duplicate_match)
    monkeypatch.setattr(policy_workflow, "observation", fake_observation)
    workflow = ConfirmedGrievanceWorkflow()

    result = workflow.run(
        _policy_input(),
        [_category()],
        db=auto_db,
        grievance=grievance,
        models_module=models,
        synthetic=True,
        confirmation_consumed=True,
        category_policy_source=POLICY_SOURCE,
        category_policy_version=POLICY_VERSION,
    )

    assert result["auto_resolution_status"] == "RESOLVED"
    assert result["assigned_status"] == "Resolved"
    assert result["decision"].auto_resolution_allowed
    assert grievance.status == "Resolved"


def test_sensitive_complaint_is_ineligible(auto_db):
    policy_input = _policy_input(is_sensitive=True)
    decision = _approved_decision(policy_input=policy_input).model_copy(
        update={"auto_resolution_allowed": True}
    )
    grievance = _grievance(auto_db, sensitive=True)

    eligibility = assess_auto_resolution_eligibility(
        grievance=grievance,
        policy_input=policy_input,
        decision=decision,
        confirmation_consumed=True,
        duplicate_status="NO_DUPLICATE_FOUND",
        duplicate_candidate_count=0,
        synthetic=True,
        category_policy_source=POLICY_SOURCE,
        category_policy_version=POLICY_VERSION,
    )

    assert eligibility.status == "INELIGIBLE"
    assert "SENSITIVE_CASE" in eligibility.reason_codes


def test_identity_hidden_case_is_ineligible(auto_db):
    policy_input = _policy_input()
    decision = _approved_decision(policy_input=policy_input).model_copy(
        update={"auto_resolution_allowed": True, "identity_hiding_required": True}
    )
    grievance = _grievance(auto_db, identity_hiding_required=True)

    eligibility = assess_auto_resolution_eligibility(
        grievance=grievance,
        policy_input=policy_input,
        decision=decision,
        confirmation_consumed=True,
        duplicate_status="NO_DUPLICATE_FOUND",
        duplicate_candidate_count=0,
        synthetic=True,
        category_policy_source=POLICY_SOURCE,
        category_policy_version=POLICY_VERSION,
    )

    assert eligibility.status == "INELIGIBLE"
    assert "IDENTITY_HIDING_REQUIRED" in eligibility.reason_codes


@pytest.mark.parametrize("value", [None, "yes", "1", "invalid", ""])
def test_missing_null_invalid_and_legacy_permission_values_default_false(value):
    row = {
        "category_id": "C001",
        "category": "Roads",
        "subcategory": "Pothole repair",
        "department_id": "D001",
        "department": "Public Works",
        "jurisdiction": "Ward 4",
        "sla_days": 7,
        "sensitive": False,
        "identity_hiding_required": False,
        "auto_resolution_allowed": value,
    }
    records, report = parse_and_validate_dataset(json.dumps([row]), "json")

    assert report.valid
    assert records[0].auto_resolution_allowed is False


def test_missing_auto_resolution_permission_defaults_false():
    category = _category().model_dump(exclude={"auto_resolution_allowed"})

    record = CategoryMasterRecordInput(**category)

    assert record.auto_resolution_allowed is False


def test_explicit_true_permission_requires_explicit_safe_flags():
    row = {
        "category_id": "C001",
        "category": "Roads",
        "subcategory": "Pothole repair",
        "department_id": "D001",
        "department": "Public Works",
        "jurisdiction": "Ward 4",
        "sla_days": 7,
        "sensitive": False,
        "identity_hiding_required": False,
        "auto_resolution_allowed": "true",
    }

    records, report = parse_and_validate_dataset(json.dumps([row]), "json")

    assert report.valid
    assert records[0].auto_resolution_allowed is True


def test_opted_in_category_without_explicit_safety_flags_is_rejected():
    row = {
        "category_id": "C001",
        "category": "Roads",
        "subcategory": "Pothole repair",
        "department_id": "D001",
        "department": "Public Works",
        "jurisdiction": "Ward 4",
        "sla_days": 7,
        "auto_resolution_allowed": "true",
    }

    records, report = parse_and_validate_dataset(json.dumps([row]), "json")

    assert not report.valid
    assert records == []
    assert "explicit value is required" in " ".join(
        report.errors[0].errors
    )


def test_active_category_master_source_and_version_are_preserved(auto_db):
    dataset = models.CategoryMasterDataset(
        filename="fallback-name.csv",
        source_format="csv",
        raw_content="",
        field_mapping={
            "_dataset_source": "organizer-pack/categories.csv",
            "_dataset_version": "2026.1",
        },
        record_count=1,
        uploaded_by="isolated-test",
        is_active=True,
    )
    auto_db.add(dataset)
    auto_db.flush()

    provenance = get_active_master_provenance(auto_db, models)

    assert provenance == {
        "source": "organizer-pack/categories.csv",
        "version": "2026.1",
    }


@pytest.mark.parametrize(
    "safety_flag",
    ["sensitive", "identity_hiding_required"],
)
def test_contradictory_sensitive_or_identity_hidden_permission_is_rejected(
    safety_flag,
):
    with pytest.raises(ValueError, match="Sensitive or identity-hidden"):
        _category(**{safety_flag: True})


def test_unverified_jurisdiction_is_not_approved_for_auto_resolution():
    policy_input = _policy_input(location="Unknown Block")
    decision = _approved_decision(policy_input=policy_input)

    assert decision.policy_status == "JURISDICTION_UNVERIFIED"
    assert not decision.auto_resolution_allowed


def test_ambiguous_category_is_sent_to_review():
    policy_input = _policy_input()
    first = _category()
    second = _category(
        category_id="C002",
        department_id="D002",
        department="Road Maintenance",
    )
    directories = [
        DepartmentDirectoryPolicyEntry(
            department_id="D001",
            department="Public Works",
            jurisdiction=["Ward 4"],
        ),
        DepartmentDirectoryPolicyEntry(
            department_id="D002",
            department="Road Maintenance",
            jurisdiction=["Ward 4"],
        ),
    ]

    decision = evaluate_policy(policy_input, [first, second], directories)

    assert decision.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert not decision.auto_resolution_allowed


def test_multiple_department_complaint_is_sent_to_review():
    policy_input = _policy_input(
        original_complaint=(
            "A pothole needs repair and a water leak needs attention in Ward 4."
        ),
        problem="Pothole repair and water leak",
    )
    second = _category(
        category_id="C002",
        category="Water Supply",
        subcategory="Water leak",
        department_id="D002",
        department="Water Department",
        keywords=["water leak"],
    )
    decision = evaluate_policy(
        policy_input,
        [_category(), second],
        [
            DepartmentDirectoryPolicyEntry(
                department_id="D001",
                department="Public Works",
                jurisdiction=["Ward 4"],
            ),
            DepartmentDirectoryPolicyEntry(
                department_id="D002",
                department="Water Department",
                jurisdiction=["Ward 4"],
            ),
        ],
    )

    assert decision.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert not decision.auto_resolution_allowed


@pytest.mark.parametrize(
    ("duplicate_status", "candidate_count"),
    [("DUPLICATE_CHECK_UNAVAILABLE", None), ("POSSIBLE_DUPLICATE", 1)],
)
def test_unavailable_or_possible_duplicate_routes_to_human_review(
    auto_db,
    duplicate_status,
    candidate_count,
):
    from policy_agent.workflow import ConfirmedGrievanceWorkflow

    workflow = ConfirmedGrievanceWorkflow()
    state = {
        "decision": _approved_decision(),
        "duplicate_detection_status": duplicate_status,
    }

    assert workflow._route_after_duplicate_detection(state) == "human_review_node"

    grievance = _grievance(auto_db)
    eligibility = assess_auto_resolution_eligibility(
        grievance=grievance,
        policy_input=_policy_input(),
        decision=_approved_decision(),
        confirmation_consumed=True,
        duplicate_status=duplicate_status,
        duplicate_candidate_count=candidate_count,
        synthetic=True,
        category_policy_source=POLICY_SOURCE,
        category_policy_version=POLICY_VERSION,
    )
    assert eligibility.status == "INELIGIBLE"
    assert "DUPLICATE_CHECK_NOT_EXPLICITLY_CLEAR" in eligibility.reason_codes


def test_action_execution_failure_keeps_grievance_under_human_review(
    auto_db,
    monkeypatch,
):
    grievance = _grievance(auto_db)
    decision = _approved_decision()

    def failed_execute(self, **_kwargs):
        raise AutoResolutionFailure("SIMULATED_ACTION_FAILED")

    monkeypatch.setattr(SimulatedRoutineResolutionAction, "execute", failed_execute)
    result = _execute(auto_db, grievance, decision)

    assert result.status == "FAILED"
    assert grievance.status == "Under Review"
    assert grievance.requires_human_review
    assert auto_db.query(models.AutoResolutionEvidence).count() == 0
    failed_action = auto_db.query(models.ActionExecution).one()
    assert failed_action.status == "FAILED"
    assert failed_action.error_message == "SIMULATED_ACTION_FAILED"


def test_invalid_receipt_keeps_grievance_under_human_review(auto_db, monkeypatch):
    grievance = _grievance(auto_db)
    decision = _approved_decision()

    def invalid_receipt(self, *, idempotency_reference, **_kwargs):
        return SimulatedResolutionReceipt(
            grievance_id="GRV-OTHER",
            action_id="demo.routine-resolution.v1",
            classification="SIMULATED_DEMO",
            action_result="SIMULATED_COMPLETION",
            receipt_reference="invalid-receipt",
            physical_work_performed=False,
        )

    monkeypatch.setattr(
        SimulatedRoutineResolutionAction,
        "execute",
        invalid_receipt,
    )
    result = _execute(auto_db, grievance, decision)

    assert result.status == "FAILED"
    assert grievance.status == "Under Review"
    assert grievance.sla_status != "RESOLVED"
    assert auto_db.query(models.AutoResolutionEvidence).count() == 0


def test_missing_resolution_evidence_keeps_grievance_under_human_review(auto_db):
    grievance = _grievance(auto_db)

    @event.listens_for(auto_db, "before_flush")
    def omit_evidence(session, _flush_context, _instances):
        for item in list(session.new):
            if isinstance(item, models.AutoResolutionEvidence):
                session.expunge(item)

    result = _execute(auto_db, grievance, _approved_decision())

    assert result.status == "FAILED"
    assert "RESOLUTION_EVIDENCE_NOT_PERSISTED" in result.eligibility.reason_codes
    assert grievance.status == "Under Review"
    assert auto_db.query(models.AutoResolutionEvidence).count() == 0


def test_missing_action_specific_information_is_ineligible(auto_db):
    grievance = _grievance(auto_db)

    result = _execute(
        auto_db,
        grievance,
        _approved_decision(),
        policy_input=_policy_input(problem=None),
    )

    assert result.status == "INELIGIBLE"
    assert "INCOMPLETE_COMPLAINT_OR_ACTION_INPUT" in result.eligibility.reason_codes


def test_unconsumed_citizen_confirmation_is_ineligible(auto_db):
    grievance = _grievance(auto_db)

    result = _execute(
        auto_db,
        grievance,
        _approved_decision(),
        confirmation_consumed=False,
    )

    assert result.status == "INELIGIBLE"
    assert "CITIZEN_CONFIRMATION_NOT_CONSUMED" in result.eligibility.reason_codes


def test_repeated_execution_reuses_prior_receipt_without_duplicate_action(auto_db):
    grievance = _grievance(auto_db)
    decision = _approved_decision()

    first = _execute(auto_db, grievance, decision)
    second = _execute(auto_db, grievance, decision)

    assert first.status == second.status == "RESOLVED"
    assert second.idempotent_reuse
    assert second.action_execution_id == first.action_execution_id
    assert auto_db.query(models.ActionExecution).filter_by(
        action_name="demo.routine-resolution.v1"
    ).count() == 1
    assert auto_db.query(models.AutoResolutionEvidence).count() == 1


def test_missing_policy_provenance_is_ineligible(auto_db):
    grievance = _grievance(auto_db)

    result = _execute(
        auto_db,
        grievance,
        _approved_decision(),
        category_policy_source=None,
        category_policy_version=None,
    )

    assert result.status == "INELIGIBLE"
    assert "CATEGORY_POLICY_PROVENANCE_UNAVAILABLE" in result.eligibility.reason_codes


def test_ai_resolved_reopen_requires_tracking_and_enters_human_review(auto_db):
    from tracking_credentials import hash_tracking_credential

    grievance = _grievance(
        auto_db,
        status="Resolved",
        tracking_credential_hash=hash_tracking_credential(TRACKING_CREDENTIAL),
    )
    action = models.ActionExecution(
        idempotency_key="GRV-AUTO-001:simulated-auto-resolution:demo.routine-resolution.v1:v1",
        grievance_id=grievance.grievance_id,
        action_name="demo.routine-resolution.v1",
        actor="AI_SYSTEM",
        status="SUCCESS",
        attempt_count=1,
        details="SIMULATED_DEMO only.",
    )
    auto_db.add(action)
    auto_db.flush()
    auto_db.add(
        models.AutoResolutionEvidence(
            grievance_id=grievance.grievance_id,
            action_execution_id=action.id,
            evidence_type="SIMULATED_ACTION_RECEIPT",
            classification="SIMULATED_DEMO",
            receipt_reference="SIM-RES-REOPEN",
            action_result={
                "action_id": "demo.routine-resolution.v1",
                "result": "SIMULATED_COMPLETION",
                "physical_work_performed": False,
            },
            actor="AI_SYSTEM",
            category_policy_source=POLICY_SOURCE,
            category_policy_version=POLICY_VERSION,
            idempotency_reference=action.idempotency_key,
        )
    )
    auto_db.commit()
    principal = AuthenticatedPrincipal(
        user_id=1,
        username="test.admin",
        role=AuthRole.ADMIN,
        department_id=None,
    )
    request = GrievanceReopenRequest(reason="The simulated resolution is disputed.")

    with pytest.raises(HTTPException) as error:
        reopen_grievance(
            grievance.grievance_id,
            request,
            principal=principal,
            db=auto_db,
            tracking_credential=None,
        )
    assert error.value.status_code == 404
    assert grievance.status == "Resolved"

    reopened = reopen_grievance(
        grievance.grievance_id,
        request,
        principal=principal,
        db=auto_db,
        tracking_credential=TRACKING_CREDENTIAL,
    )

    assert reopened["current_status"] == "Reopened"
    assert grievance.requires_human_review
    assert "human review" in grievance.review_reason.lower()
    assert auto_db.query(models.AuditLog).filter_by(
        action="AI_RESOLUTION_DISPUTED",
        entity_id=grievance.grievance_id,
    ).one()
    assert auto_db.query(models.StatusHistory).filter_by(
        grievance_pk=grievance.id,
        new_status="Reopened",
    ).one()

    retry = _execute(auto_db, grievance, _approved_decision())
    assert retry.status == "INELIGIBLE"
    assert retry.eligibility.route_to_human_review


def test_later_manual_resolution_keeps_existing_reopen_authorization(auto_db):
    grievance = _grievance(
        auto_db,
        status="Resolved",
        tracking_credential_hash="historical-ai-evidence-does-not-apply",
    )
    action = models.ActionExecution(
        idempotency_key="GRV-AUTO-001:historical-ai-resolution",
        grievance_id=grievance.grievance_id,
        action_name="demo.routine-resolution.v1",
        actor="AI_SYSTEM",
        status="SUCCESS",
        attempt_count=1,
        details="Historical simulated action.",
    )
    auto_db.add(action)
    auto_db.flush()
    auto_db.add(
        models.AutoResolutionEvidence(
            grievance_id=grievance.grievance_id,
            action_execution_id=action.id,
            evidence_type="SIMULATED_ACTION_RECEIPT",
            classification="SIMULATED_DEMO",
            receipt_reference="SIM-RES-HISTORICAL",
            action_result={
                "action_id": "demo.routine-resolution.v1",
                "result": "SIMULATED_COMPLETION",
                "physical_work_performed": False,
            },
            actor="AI_SYSTEM",
            category_policy_source=POLICY_SOURCE,
            category_policy_version=POLICY_VERSION,
            idempotency_reference=action.idempotency_key,
        )
    )
    auto_db.add(
        models.StatusHistory(
            grievance_pk=grievance.id,
            old_status="In Progress",
            new_status="Resolved",
            changed_by="water.officer",
            note="Manual resolution superseded historical evidence.",
        )
    )
    auto_db.commit()

    response = reopen_grievance(
        grievance.grievance_id,
        GrievanceReopenRequest(reason="The officer's resolution needs more review."),
        principal=AuthenticatedPrincipal(
            user_id=2,
            username="admin.user",
            role=AuthRole.ADMIN,
            department_id=None,
        ),
        db=auto_db,
        tracking_credential=None,
    )

    assert response["current_status"] == "Reopened"
    assert not grievance.requires_human_review
    assert auto_db.query(models.AuditLog).filter_by(
        action="GRIEVANCE_REOPENED",
        entity_id=grievance.grievance_id,
    ).one()


def test_manual_water_officer_resolution_remains_available(auto_db, monkeypatch):
    dataset = models.CategoryMasterDataset(
        filename="isolated-test.json",
        source_format="json",
        raw_content="[]",
        record_count=1,
        uploaded_by="test",
        is_active=True,
    )
    auto_db.add(dataset)
    auto_db.flush()
    auto_db.add(
        models.CategoryMasterEntry(
            dataset_id=dataset.id,
            category_id="C001",
            category="Roads and Infrastructure",
            subcategory="Pothole repair",
            department_id="D001",
            department="Public Works",
            jurisdiction=["Ward 4"],
            sla_days=7,
            sensitive=False,
            identity_hiding_required=False,
            auto_resolution_allowed=False,
            is_active=True,
        )
    )
    auto_db.add(
        models.DepartmentDirectoryEntry(
            officer_id="OFF-TEST",
            officer_name="Test Water Officer",
            department_id="D001",
            department="Public Works",
            jurisdiction=["Ward 4"],
            is_active=True,
        )
    )
    grievance = _grievance(
        auto_db,
        grievance_id="GRV-MANUAL-001",
        status="In Progress",
        demo_scenario_key=None,
    )

    class NoTrace:
        trace_id = None

    @contextmanager
    def fake_trace(*_args, **_kwargs):
        yield NoTrace()

    class NoopObservation:
        def update(self, **_kwargs):
            pass

    @contextmanager
    def fake_observation(*_args, **_kwargs):
        yield NoopObservation()

    monkeypatch.setattr("main.workflow_trace", fake_trace)
    monkeypatch.setattr("main.observation", fake_observation)
    monkeypatch.setattr("main.parent_grievance_trace_context", lambda *_args: None)
    monkeypatch.setattr("main._refresh_sla_monitoring", lambda *_args: None)

    principal = AuthenticatedPrincipal(
        user_id=2,
        username="water.officer",
        role=AuthRole.DEPARTMENT_OFFICER,
        department_id="D001",
    )
    response = update_grievance_status(
        grievance.grievance_id,
        GrievanceStatusUpdate(
            new_status="Resolved",
            note="Officer verified the outcome.",
        ),
        principal=principal,
        db=auto_db,
    )

    assert response["current_status"] == "Resolved"
    history = auto_db.query(models.StatusHistory).filter_by(
        grievance_pk=grievance.id,
        new_status="Resolved",
    ).one()
    assert history.changed_by == "water.officer"
    assert auto_db.query(models.AutoResolutionEvidence).count() == 0


def test_generic_ai_action_path_still_cannot_resolve(auto_db):
    grievance = _grievance(auto_db, status="In Progress")

    with pytest.raises(ActionPolicyViolationError):
        execute_ai_status_update(
            auto_db,
            grievance,
            "Resolved",
            "AI_SYSTEM",
            "attempted direct resolution",
            models,
        )

    assert grievance.status == "In Progress"


def test_auto_resolution_ineligibility_preserves_approved_policy_and_sla(
    auto_db,
    monkeypatch,
):
    from contextlib import contextmanager
    from types import SimpleNamespace

    import action_agent.auto_resolution as auto_resolution
    import policy_agent.workflow as policy_workflow
    from policy_agent.workflow import ConfirmedGrievanceWorkflow

    policy_input = _policy_input()
    decision = _approved_decision(policy_input=policy_input)
    grievance = _grievance(auto_db)
    original_due_at = grievance.due_at
    original_sla_days = grievance.sla_days

    @contextmanager
    def fake_observation(*_args, **_kwargs):
        class NoopObservation:
            def update(self, **_updates):
                pass

        yield NoopObservation()

    fake_result = SimpleNamespace(
        status="INELIGIBLE",
        eligibility=SimpleNamespace(
            status="INELIGIBLE",
            reason_codes=["INCOMPLETE_COMPLAINT_OR_ACTION_INPUT"],
            category_policy_version=POLICY_VERSION,
        ),
        evidence_id=None,
        receipt_reference=None,
        idempotent_reuse=False,
        notification_status=False,
        model_dump=lambda: {
            "status": "INELIGIBLE",
            "reason_codes": ["INCOMPLETE_COMPLAINT_OR_ACTION_INPUT"],
        },
    )

    def fake_execute(*_args, **_kwargs):
        return fake_result

    monkeypatch.setattr(
        auto_resolution,
        "execute_simulated_auto_resolution",
        fake_execute,
    )
    monkeypatch.setattr(policy_workflow, "observation", fake_observation)

    result = ConfirmedGrievanceWorkflow()._auto_resolution_node(
        {
            "decision": decision,
            "policy_input": policy_input,
            "grievance": grievance,
            "db": auto_db,
            "models_module": models,
            "confirmation_consumed": True,
            "duplicate_detection_status": "NO_DUPLICATE_FOUND",
            "duplicate_detection_report": {"candidates": []},
            "synthetic": True,
            "category_policy_source": POLICY_SOURCE,
            "category_policy_version": POLICY_VERSION,
        }
    )

    assert result["decision"] is decision
    assert result["decision"].policy_status == "APPROVED"
    assert result["decision"].requires_human_review is False
    assert result["decision"].review_reason is None
    assert result["next_stage"] == "action_agent"
    assert result["action_agent_ready"] is True
    assert result["auto_resolution_status"] == "INELIGIBLE"
    assert grievance.policy_status == "APPROVED"
    assert grievance.requires_human_review is False
    assert grievance.sla_days == original_sla_days
    assert grievance.due_at == original_due_at

