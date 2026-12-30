from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import os
from types import MappingProxyType
from typing import Mapping

from case_memory_agent.embeddings import EmbeddingProvider
from policy_agent.schemas import PolicyDecisionOutput

from .organizer_evidence import (
    OrganizerCanonicalSelectionError,
    OrganizerEvidenceBundle,
    OrganizerEvidenceError,
    OrganizerEvidenceRecord,
    OrganizerPackUnavailableError,
    build_organizer_evidence_bundle,
    is_trusted_organizer_evidence_bundle,
)
from .organizer_dataset import OrganizerDatasetOptInRequired


_EMPTY_HASHES: Mapping[str, str] = MappingProxyType({})


class OrganizerWorkflowStatus(str, Enum):
    DISABLED = "DISABLED"
    GATE_UNSATISFIED = "GATE_UNSATISFIED"
    PACK_UNAVAILABLE = "PACK_UNAVAILABLE"
    RETRIEVAL_UNAVAILABLE = "RETRIEVAL_UNAVAILABLE"
    NO_MATCHES = "NO_MATCHES"
    MATCHES_AVAILABLE = "MATCHES_AVAILABLE"


class OrganizerWorkflowIssueCode(str, Enum):
    EXECUTION_MODE_GATE_UNSATISFIED = "EXECUTION_MODE_GATE_UNSATISFIED"
    PACK_OPT_IN_GATE_UNSATISFIED = "PACK_OPT_IN_GATE_UNSATISFIED"
    EXPLICIT_OPT_IN_REQUIRED = "EXPLICIT_OPT_IN_REQUIRED"
    INVALID_CANONICAL_SELECTION = "INVALID_CANONICAL_SELECTION"
    DEPENDENCY_UNAVAILABLE = "DEPENDENCY_UNAVAILABLE"
    PACK_UNAVAILABLE = "PACK_UNAVAILABLE"
    RETRIEVAL_UNAVAILABLE = "RETRIEVAL_UNAVAILABLE"
    EVIDENCE_VALIDATION_FAILED = "EVIDENCE_VALIDATION_FAILED"


@dataclass(frozen=True)
class OrganizerWorkflowIssue:
    code: OrganizerWorkflowIssueCode


@dataclass(frozen=True)
class OrganizerWorkflowResult:
    status: OrganizerWorkflowStatus
    evidence_bundle: OrganizerEvidenceBundle | None = None
    issues: tuple[OrganizerWorkflowIssue, ...] = ()

    @property
    def records(self) -> tuple[OrganizerEvidenceRecord, ...]:
        return self.evidence_bundle.records if self.evidence_bundle is not None else ()

    @property
    def dataset_id(self) -> str | None:
        return self.evidence_bundle.dataset_id if self.evidence_bundle is not None else None

    @property
    def manifest_version(self) -> str | None:
        return (
            self.evidence_bundle.manifest_version
            if self.evidence_bundle is not None
            else None
        )

    @property
    def manifest_sha256(self) -> str | None:
        return (
            self.evidence_bundle.manifest_sha256
            if self.evidence_bundle is not None
            else None
        )

    @property
    def source_file_sha256(self) -> Mapping[str, str]:
        return (
            self.evidence_bundle.source_file_sha256
            if self.evidence_bundle is not None
            else _EMPTY_HASHES
        )

    @property
    def advisory_only(self) -> bool:
        return True

    @property
    def score_is_policy_confidence(self) -> bool:
        return False

    @property
    def government_verification_status(self) -> str:
        return "NOT_PERFORMED"


def retrieve_organizer_workflow_evidence(
    *,
    decision: PolicyDecisionOutput | None = None,
    embedder: EmbeddingProvider | None = None,
    enabled: bool = False,
    opt_in: bool = False,
) -> OrganizerWorkflowResult:
    try:
        return _retrieve_within_public_boundary(
            decision=decision,
            embedder=embedder,
            enabled=enabled,
            opt_in=opt_in,
        )
    except KeyboardInterrupt:
        raise
    except SystemExit:
        raise
    except Exception:
        return _unavailable(OrganizerWorkflowIssueCode.RETRIEVAL_UNAVAILABLE)


def _retrieve_within_public_boundary(
    *,
    decision: PolicyDecisionOutput | None,
    embedder: EmbeddingProvider | None,
    enabled: bool,
    opt_in: bool,
) -> OrganizerWorkflowResult:
    if enabled is False:
        return OrganizerWorkflowResult(status=OrganizerWorkflowStatus.DISABLED)
    if enabled is not True:
        return _unavailable(OrganizerWorkflowIssueCode.DEPENDENCY_UNAVAILABLE)

    gate_issue = _unsatisfied_gate(opt_in)
    if gate_issue is not None:
        return OrganizerWorkflowResult(
            status=OrganizerWorkflowStatus.GATE_UNSATISFIED,
            issues=(OrganizerWorkflowIssue(gate_issue),),
        )
    if embedder is None or not callable(getattr(embedder, "encode", None)):
        return _unavailable(OrganizerWorkflowIssueCode.DEPENDENCY_UNAVAILABLE)

    try:
        bundle = build_organizer_evidence_bundle(
            embedder=embedder,
            decision=decision,
            opt_in=opt_in,
        )
    except OrganizerDatasetOptInRequired:
        return OrganizerWorkflowResult(
            status=OrganizerWorkflowStatus.GATE_UNSATISFIED,
            issues=(
                OrganizerWorkflowIssue(
                    OrganizerWorkflowIssueCode.EXPLICIT_OPT_IN_REQUIRED
                ),
            ),
        )
    except OrganizerPackUnavailableError:
        return _unavailable(OrganizerWorkflowIssueCode.PACK_UNAVAILABLE)
    except OrganizerCanonicalSelectionError:
        return _unavailable(OrganizerWorkflowIssueCode.INVALID_CANONICAL_SELECTION)
    except OrganizerEvidenceError:
        return _unavailable(OrganizerWorkflowIssueCode.EVIDENCE_VALIDATION_FAILED)

    if not is_trusted_organizer_evidence_bundle(bundle):
        return _unavailable(OrganizerWorkflowIssueCode.EVIDENCE_VALIDATION_FAILED)
    status = (
        OrganizerWorkflowStatus.MATCHES_AVAILABLE
        if bundle.records
        else OrganizerWorkflowStatus.NO_MATCHES
    )
    return OrganizerWorkflowResult(status=status, evidence_bundle=bundle)


def _unsatisfied_gate(
    opt_in: object,
) -> OrganizerWorkflowIssueCode | None:
    if os.getenv("JANSETU_EXECUTION_MODE", "").strip().upper() != "JUDGING_MODE":
        return OrganizerWorkflowIssueCode.EXECUTION_MODE_GATE_UNSATISFIED
    if os.getenv("JUDGING_ORGANIZER_PACK_ENABLED", "").strip().lower() != "true":
        return OrganizerWorkflowIssueCode.PACK_OPT_IN_GATE_UNSATISFIED
    if opt_in is not True:
        return OrganizerWorkflowIssueCode.EXPLICIT_OPT_IN_REQUIRED
    return None


def _unavailable(
    code: OrganizerWorkflowIssueCode,
) -> OrganizerWorkflowResult:
    status = (
        OrganizerWorkflowStatus.PACK_UNAVAILABLE
        if code is OrganizerWorkflowIssueCode.PACK_UNAVAILABLE
        else OrganizerWorkflowStatus.RETRIEVAL_UNAVAILABLE
    )
    return OrganizerWorkflowResult(
        status=status,
        issues=(OrganizerWorkflowIssue(code),),
    )
