from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

import pytest


_ROOT = Path(__file__).resolve().parents[2]
_AI_AGENTS = _ROOT / "ai-agents"
for _path in (_AI_AGENTS, _ROOT / "backend"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))


@contextmanager
def _observation(*_args, **_kwargs):
    yield SimpleNamespace(update=lambda **_values: None)


_observability_stub = ModuleType("observability")
_observability_stub.observation = _observation
_observability_stub.active_trace_context = lambda: {}
_had_observability = "observability" in sys.modules
_original_observability = sys.modules.get("observability")
sys.modules["observability"] = _observability_stub
try:
    from policy_agent import workflow as policy_workflow
    from policy_agent.engine import (
        evaluate_policy,
        is_trusted_policy_decision_output,
    )
    from policy_agent.organizer_mapping import _parse_jurisdiction
    from policy_agent.schemas import (
        CategoryMasterRecordInput,
        DepartmentDirectoryPolicyEntry,
        PolicyEvaluationInput,
    )
finally:
    if _had_observability:
        sys.modules["observability"] = _original_observability
    else:
        sys.modules.pop("observability", None)


class FakeOfflineEmbedder:
    model_name = "fake-offline-organizer-embedder"

    def __init__(self) -> None:
        self.encoded_texts: list[str] = []

    def encode(self, texts):
        self.encoded_texts.extend(texts)
        return [[1.0, 0.0] for _ in texts]


class NoMatchOfflineEmbedder(FakeOfflineEmbedder):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def encode(self, texts):
        self.calls += 1
        self.encoded_texts.extend(texts)
        is_query = self.calls > 1
        return [[0.0, 1.0] if is_query else [1.0, 0.0] for _ in texts]


class FailingOfflineEmbedder(FakeOfflineEmbedder):
    def encode(self, _texts):
        raise RuntimeError("private embedding failure detail")


def _policy_inputs(monkeypatch, *, protected: bool = False, location: str | None = None):
    from case_memory_agent.organizer_dataset import (
        load_approved_organizer_pack_for_judging,
    )

    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    monkeypatch.setenv("JUDGING_ORGANIZER_PACK_ENABLED", "true")
    pack = load_approved_organizer_pack_for_judging(opt_in=True)
    if protected:
        category = next(
            item
            for item in pack.categories
            if item.sensitive or item.identity_hiding
        )
    else:
        category = next(
            item
            for item in pack.categories
            if item.category == "Water Supply"
            and item.subcategory == "Pipeline leakage"
            and not item.sensitive
            and not item.identity_hiding
        )
    department = pack.departments_by_id[category.responsible_department_id]
    jurisdiction_status, jurisdiction = _parse_jurisdiction(department)
    assert jurisdiction_status == "ORGANIZER_DATASET_MATCHED"
    master_entry = CategoryMasterRecordInput(
        category_id=category.category_id,
        category=category.category,
        subcategory=category.subcategory,
        department_id=department.department_id,
        department=department.department_name,
        jurisdiction=list(jurisdiction),
        sla_days=category.sla_days,
        sensitive=category.sensitive,
        identity_hiding_required=category.identity_hiding,
        auto_resolution_allowed=category.auto_resolution_allowed,
    )
    directory_entry = DepartmentDirectoryPolicyEntry(
        department_id=department.department_id,
        department=department.department_name,
        jurisdiction=list(jurisdiction),
    )
    policy_input = PolicyEvaluationInput(
        original_complaint="A pipeline is leaking in Nanded.",
        suggested_category=category.category,
        citizen_category=category.category,
        location=location or jurisdiction[0],
        is_sensitive=False,
        citizen_confirmed=True,
    )
    return policy_input, [master_entry], [directory_entry]


def _run(
    policy_input,
    master_entries,
    directory_entries,
    *,
    enabled: bool = False,
    opt_in: bool = False,
    embedder=None,
):
    return policy_workflow.ConfirmedGrievanceWorkflow().run(
        policy_input,
        master_entries,
        department_directory_entries=directory_entries,
        organizer_evidence_enabled=enabled,
        organizer_evidence_opt_in=opt_in,
        organizer_evidence_embedder=embedder,
    )


def test_judging_uses_genuine_policy_decision_and_keeps_evidence_advisory(monkeypatch):
    from case_memory_agent.organizer_evidence import (
        is_trusted_organizer_evidence_bundle,
    )
    from case_memory_agent.organizer_workflow_adapter import OrganizerWorkflowStatus

    policy_input, master_entries, directory_entries = _policy_inputs(monkeypatch)
    embedder = FakeOfflineEmbedder()
    evaluations = []
    observations = []
    actual_evaluate_policy = policy_workflow.evaluate_policy

    def capture_evaluation(*args, **kwargs):
        decision = actual_evaluate_policy(*args, **kwargs)
        evaluations.append((decision, decision.model_dump()))
        return decision

    @contextmanager
    def capture_observation(name, *_args, **kwargs):
        observations.append((name, kwargs))
        yield SimpleNamespace(
            update=lambda **updates: observations.append((name, updates))
        )

    monkeypatch.setattr(policy_workflow, "evaluate_policy", capture_evaluation)
    monkeypatch.setattr(policy_workflow, "observation", capture_observation)
    result = _run(
        policy_input,
        master_entries,
        directory_entries,
        enabled=True,
        opt_in=True,
        embedder=embedder,
    )

    decision, original_decision = evaluations[0]
    bundle = result["organizer_evidence_report"]
    assert result["decision"] is decision
    assert is_trusted_policy_decision_output(decision)
    assert decision.model_dump() == original_decision
    assert result["organizer_evidence_status"] == OrganizerWorkflowStatus.MATCHES_AVAILABLE.value
    assert bundle is not None
    assert is_trusted_organizer_evidence_bundle(bundle)
    assert bundle.advisory_only is True
    assert bundle.government_verification_status == "NOT_PERFORMED"
    assert all(record.score_is_policy_confidence is False for record in bundle.records)
    assert result["duplicate_detection_status"] == "DUPLICATE_CHECK_UNAVAILABLE"
    assert result["assigned_status"] == "Under Review"
    assert not any("pipeline is leaking" in text for text in embedder.encoded_texts)
    assert not any("Nanded" in text for text in embedder.encoded_texts)
    telemetry_payload = repr(observations)
    for record in bundle.records:
        assert record.source_grievance_id not in telemetry_payload
        assert record.record_key not in telemetry_payload
    assert "organizer_evidence_report" not in telemetry_payload


def test_default_off_and_production_mode_never_invoke_adapter(monkeypatch):
    from case_memory_agent import organizer_workflow_adapter

    policy_input, master_entries, directory_entries = _policy_inputs(monkeypatch)
    calls = []

    def forbidden_adapter(**_kwargs):
        calls.append(True)
        pytest.fail("The organizer adapter must not be invoked.")

    monkeypatch.setattr(
        organizer_workflow_adapter,
        "retrieve_organizer_workflow_evidence",
        forbidden_adapter,
    )
    judging_default = _run(policy_input, master_entries, directory_entries)
    assert "organizer_evidence_status" not in judging_default

    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")
    production = _run(
        policy_input,
        master_entries,
        directory_entries,
        enabled=True,
        opt_in=True,
        embedder=FakeOfflineEmbedder(),
    )

    assert "organizer_evidence_status" not in production
    assert calls == []


@pytest.mark.parametrize(
    ("pack_enabled", "opt_in"),
    [("false", True), ("true", False)],
)
def test_adapter_gates_prevent_retrieval(monkeypatch, pack_enabled, opt_in):
    from case_memory_agent.organizer_workflow_adapter import OrganizerWorkflowStatus

    policy_input, master_entries, directory_entries = _policy_inputs(monkeypatch)
    monkeypatch.setenv("JUDGING_ORGANIZER_PACK_ENABLED", pack_enabled)
    embedder = FakeOfflineEmbedder()

    result = _run(
        policy_input,
        master_entries,
        directory_entries,
        enabled=True,
        opt_in=opt_in,
        embedder=embedder,
    )

    assert result["organizer_evidence_status"] == OrganizerWorkflowStatus.GATE_UNSATISFIED.value
    assert result["organizer_evidence_report"] is None
    assert embedder.encoded_texts == []
    assert result["assigned_status"] == "Under Review"


@pytest.mark.parametrize(
    ("protected", "location"),
    [(True, None), (False, "Unverified District")],
)
def test_sensitive_or_review_required_decisions_skip_evidence(
    monkeypatch, protected, location
):
    from case_memory_agent import organizer_workflow_adapter

    policy_input, master_entries, directory_entries = _policy_inputs(
        monkeypatch,
        protected=protected,
        location=location,
    )
    calls = []
    monkeypatch.setattr(
        organizer_workflow_adapter,
        "retrieve_organizer_workflow_evidence",
        lambda **_kwargs: calls.append(True),
    )

    result = _run(
        policy_input,
        master_entries,
        directory_entries,
        enabled=True,
        opt_in=True,
        embedder=FakeOfflineEmbedder(),
    )

    assert result["decision"].requires_human_review
    assert result["assigned_status"] == "Under Review"
    assert "organizer_evidence_status" not in result
    assert calls == []


@pytest.mark.parametrize(
    ("embedder_type", "expected_status"),
    [
        ("no_match", "NO_MATCHES"),
        ("failure", "RETRIEVAL_UNAVAILABLE"),
    ],
)
def test_empty_or_failed_retrieval_preserves_existing_review_routing(
    monkeypatch, embedder_type, expected_status
):
    from case_memory_agent.organizer_evidence import (
        is_trusted_organizer_evidence_bundle,
    )

    policy_input, master_entries, directory_entries = _policy_inputs(monkeypatch)
    embedder = (
        NoMatchOfflineEmbedder()
        if embedder_type == "no_match"
        else FailingOfflineEmbedder()
    )
    result = _run(
        policy_input,
        master_entries,
        directory_entries,
        enabled=True,
        opt_in=True,
        embedder=embedder,
    )

    assert result["organizer_evidence_status"] == expected_status
    assert result["decision"].policy_status == "APPROVED"
    assert result["decision"].requires_human_review is False
    assert result["duplicate_detection_status"] == "DUPLICATE_CHECK_UNAVAILABLE"
    assert result["assigned_status"] == "Under Review"
    if expected_status == "NO_MATCHES":
        assert is_trusted_organizer_evidence_bundle(
            result["organizer_evidence_report"]
        )
        assert result["organizer_evidence_report"].records == ()
    else:
        assert result["organizer_evidence_report"] is None


def test_organizer_state_does_not_change_duplicate_or_auto_resolution_routing(
    monkeypatch,
):
    policy_input, master_entries, directory_entries = _policy_inputs(monkeypatch)
    decision = evaluate_policy(policy_input, master_entries, directory_entries)
    workflow = policy_workflow.ConfirmedGrievanceWorkflow()

    for evidence_status in ("MATCHES_AVAILABLE", "NO_MATCHES", "RETRIEVAL_UNAVAILABLE"):
        state = {
            "decision": decision,
            "duplicate_detection_status": "POSSIBLE_DUPLICATE",
            "organizer_evidence_status": evidence_status,
            "organizer_evidence_report": object(),
        }
        assert workflow._route_after_duplicate_detection(state) == "human_review_node"

    state_with_clear_duplicates = {
        "decision": decision,
        "duplicate_detection_status": "NO_DUPLICATE_FOUND",
        "organizer_evidence_status": "MATCHES_AVAILABLE",
        "organizer_evidence_report": object(),
    }
    state_without_evidence = {
        "decision": decision,
        "duplicate_detection_status": "NO_DUPLICATE_FOUND",
    }
    assert workflow._route_after_duplicate_detection(
        state_with_clear_duplicates
    ) == workflow._route_after_duplicate_detection(state_without_evidence)
