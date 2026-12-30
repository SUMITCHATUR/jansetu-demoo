from __future__ import annotations

from datetime import datetime, timezone

import pytest

import case_memory_agent.organizer_workflow_adapter as adapter
from case_memory_agent.organizer_evidence import (
    OrganizerCanonicalSelectionError,
    OrganizerEvidenceError,
    OrganizerPackUnavailableError,
)
from case_memory_agent.organizer_workflow_adapter import (
    OrganizerWorkflowIssueCode,
    OrganizerWorkflowStatus,
    retrieve_organizer_workflow_evidence,
)
from policy_agent.schemas import PolicyDecisionOutput


class CustomProviderFailure(Exception):
    pass


class FakeEmbeddingProvider:
    model_name = "fake-categorical-embedder"

    def encode(self, texts):
        return [[1.0, 0.0] for _ in texts]


def _decision(**overrides) -> PolicyDecisionOutput:
    fields = {
        "policy_status": "APPROVED",
        "category_id": "C-00",
        "validated_category": "Water Supply",
        "subcategory": "Pipeline Leakage",
        "decided_at": datetime.now(timezone.utc),
    }
    fields.update(overrides)
    return PolicyDecisionOutput(**fields)


def _retrieve(**overrides):
    values = {
        "decision": _decision(),
        "embedder": FakeEmbeddingProvider(),
        "enabled": True,
        "opt_in": True,
    }
    values.update(overrides)
    return retrieve_organizer_workflow_evidence(**values)


def _raise_failure(failure):
    def raise_error(**_kwargs):
        raise failure

    return raise_error


def test_feature_is_off_by_default(monkeypatch):
    monkeypatch.setattr(
        adapter,
        "build_organizer_evidence_bundle",
        lambda **_kwargs: pytest.fail("Disabled feature must not load the pack."),
    )

    result = retrieve_organizer_workflow_evidence()

    assert result.status is OrganizerWorkflowStatus.DISABLED
    assert result.evidence_bundle is None
    assert result.records == ()
    assert result.advisory_only is True
    assert result.score_is_policy_confidence is False
    assert result.government_verification_status == "NOT_PERFORMED"


@pytest.mark.parametrize(
    ("mode", "pack_enabled", "opt_in", "issue_code"),
    [
        ("LOCAL_TEST_MODE", "true", True, "EXECUTION_MODE_GATE_UNSATISFIED"),
        ("JUDGING_MODE", "false", True, "PACK_OPT_IN_GATE_UNSATISFIED"),
        ("JUDGING_MODE", "true", False, "EXPLICIT_OPT_IN_REQUIRED"),
    ],
)
def test_each_opt_in_gate_precedes_pack_loading(
    monkeypatch, mode, pack_enabled, opt_in, issue_code
):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", mode)
    monkeypatch.setenv("JUDGING_ORGANIZER_PACK_ENABLED", pack_enabled)
    monkeypatch.setattr(
        adapter,
        "build_organizer_evidence_bundle",
        lambda **_kwargs: pytest.fail("An unsatisfied gate must stop first."),
    )

    result = _retrieve(opt_in=opt_in)

    assert result.status is OrganizerWorkflowStatus.GATE_UNSATISFIED
    assert [issue.code.value for issue in result.issues] == [issue_code]
    assert result.evidence_bundle is None


@pytest.mark.parametrize(
    "failure",
    [
        KeyError("private PII path c:\\private\\secret"),
        RuntimeError("private token 123456"),
        CustomProviderFailure("private provider traceback"),
    ],
)
def test_unexpected_provider_failures_are_sanitized_at_public_boundary(
    monkeypatch, failure
):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    monkeypatch.setenv("JUDGING_ORGANIZER_PACK_ENABLED", "true")

    def raise_failure(**_kwargs):
        raise failure

    monkeypatch.setattr(adapter, "build_organizer_evidence_bundle", raise_failure)

    result = _retrieve()

    assert result.status is OrganizerWorkflowStatus.RETRIEVAL_UNAVAILABLE
    assert result.issues[0].code is OrganizerWorkflowIssueCode.RETRIEVAL_UNAVAILABLE
    assert str(failure) not in repr(result)
    assert "private" not in repr(result)
    assert "123456" not in repr(result)


def test_pack_unavailable_is_a_typed_failure(monkeypatch):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    monkeypatch.setenv("JUDGING_ORGANIZER_PACK_ENABLED", "true")
    monkeypatch.setattr(
        adapter,
        "build_organizer_evidence_bundle",
        _raise_failure(OrganizerPackUnavailableError("private pack path")),
    )

    result = _retrieve()

    assert result.status is OrganizerWorkflowStatus.PACK_UNAVAILABLE
    assert result.issues[0].code is OrganizerWorkflowIssueCode.PACK_UNAVAILABLE
    assert "private pack path" not in repr(result)


def test_invalid_selection_and_evidence_validation_are_typed(monkeypatch):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    monkeypatch.setenv("JUDGING_ORGANIZER_PACK_ENABLED", "true")

    monkeypatch.setattr(
        adapter,
        "build_organizer_evidence_bundle",
        _raise_failure(OrganizerCanonicalSelectionError("private category")),
    )
    invalid = _retrieve()
    assert invalid.status is OrganizerWorkflowStatus.RETRIEVAL_UNAVAILABLE
    assert invalid.issues[0].code is OrganizerWorkflowIssueCode.INVALID_CANONICAL_SELECTION

    monkeypatch.setattr(
        adapter,
        "build_organizer_evidence_bundle",
        _raise_failure(OrganizerEvidenceError("private detail")),
    )
    invalid_evidence = _retrieve()
    assert invalid_evidence.status is OrganizerWorkflowStatus.RETRIEVAL_UNAVAILABLE
    assert invalid_evidence.issues[0].code is (
        OrganizerWorkflowIssueCode.EVIDENCE_VALIDATION_FAILED
    )
    assert "private" not in repr(invalid) + repr(invalid_evidence)


def test_untrusted_bundle_is_not_exposed(monkeypatch):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    monkeypatch.setenv("JUDGING_ORGANIZER_PACK_ENABLED", "true")
    monkeypatch.setattr(
        adapter,
        "build_organizer_evidence_bundle",
        lambda **_kwargs: object(),
    )
    monkeypatch.setattr(adapter, "is_trusted_organizer_evidence_bundle", lambda _bundle: False)

    result = _retrieve()

    assert result.status is OrganizerWorkflowStatus.RETRIEVAL_UNAVAILABLE
    assert result.issues[0].code is OrganizerWorkflowIssueCode.EVIDENCE_VALIDATION_FAILED
    assert result.evidence_bundle is None


@pytest.mark.parametrize("failure", [KeyboardInterrupt(), SystemExit()])
def test_process_control_exceptions_are_not_caught(monkeypatch, failure):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    monkeypatch.setenv("JUDGING_ORGANIZER_PACK_ENABLED", "true")

    def raise_failure(**_kwargs):
        raise failure

    monkeypatch.setattr(adapter, "build_organizer_evidence_bundle", raise_failure)

    with pytest.raises(type(failure)):
        _retrieve()


def test_caller_cannot_inject_a_catalog_or_retrieval_callback(monkeypatch):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    monkeypatch.setenv("JUDGING_ORGANIZER_PACK_ENABLED", "true")

    with pytest.raises(TypeError):
        _retrieve(
            canonical_policy_selections=(),
            pack_loader=lambda **_kwargs: pytest.fail("Must not load a caller pack."),
        )
