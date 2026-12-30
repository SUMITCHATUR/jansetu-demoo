from __future__ import annotations

from collections import Counter
from dataclasses import InitVar, dataclass, fields as dataclass_fields
import math
import re
from types import MappingProxyType
from typing import Literal, Mapping
import weakref

from case_memory_agent.embeddings import EmbeddingProvider
from case_memory_agent.organizer_dataset import (
    APPROVED_MANIFEST_SHA256,
    DATASET_ID,
    EXPECTED_ROW_COUNTS,
    OrganizerDatasetError,
    OrganizerDatasetOptInRequired,
    OrganizerPack,
    load_approved_organizer_pack_for_judging,
)
from case_memory_agent.organizer_judging_provider import (
    DEFAULT_SIMILARITY_THRESHOLD,
    DEFAULT_TOP_K,
    OrganizerJudgingCaseMemoryProvider,
    OrganizerMemoryMatch,
    OrganizerMemoryResult,
    _is_provider_result,
)
from policy_agent.organizer_mapping import (
    APPROVED_BASELINE_CATEGORY_IDS,
    APPROVED_BASELINE_DEPARTMENT_IDS,
    CompatibilityConflict,
    OrganizerPolicyCategory,
    OrganizerPolicyDepartment,
    OrganizerPolicyMapping,
    _is_mapper_output,
    _parse_jurisdiction,
)
from policy_agent.schemas import PolicyDecisionOutput
from policy_agent.engine import is_trusted_policy_decision_output


_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_APPROVED_STATUSES = {
    "closed": "Closed",
    "in progress": "In Progress",
    "resolved": "Resolved",
    "submitted": "Submitted",
}
_APPROVED_PRIORITIES = {
    "critical": "CRITICAL",
    "high": "HIGH",
    "low": "LOW",
    "medium": "MEDIUM",
}
_ALLOWED_REVIEW_REASONS = frozenset(
    {
        "JURISDICTION_MISSING",
        "JURISDICTION_AMBIGUOUS",
        "JURISDICTION_UNSUPPORTED",
        "UNSUPPORTED_DESTINATION",
        "SENSITIVE_CATEGORY_REQUIRES_HUMAN_REVIEW",
        "IDENTITY_HIDDEN_CATEGORY_REQUIRES_HUMAN_REVIEW",
        "BASELINE_CATEGORY_CONFLICT",
        "BASELINE_DEPARTMENT_CONFLICT",
    }
)
_ALLOWED_COUNTERPART_STATUSES = frozenset(
    {
        "NOT_EVALUATED",
        "NO_BASELINE_COUNTERPART",
        "EXACT_ID_COUNTERPART",
        "NAME_COLLISION",
    }
)
_ALLOWED_COMPATIBILITY_STATUSES = frozenset(
    {"NOT_EVALUATED", "NO_CONFLICT", "CONFLICT"}
)
_ALLOWED_DESTINATION_STATUSES = frozenset(
    {
        "NOT_EVALUATED",
        "SUPPORTED_SIMULATED_DESTINATION",
        "UNSUPPORTED_DESTINATION",
    }
)
_ALLOWED_ISSUE_CODES = frozenset(
    {
        "INVALID_PROVIDER_MATCH",
        "INVALID_SOURCE_REFERENCE",
        "DUPLICATE_SOURCE_RECORD",
        "SOURCE_RECORD_NOT_FOUND",
        "PROTECTED_SOURCE_RECORD",
        "RECORD_KEY_MISMATCH",
        "DATASET_ATTRIBUTION_MISMATCH",
        "CATEGORY_METADATA_MISMATCH",
        "DEPARTMENT_REFERENCE_MISMATCH",
        "NON_ADVISORY_RESULT",
        "INVALID_SIMILARITY_SCORE",
        "MAPPING_PROVENANCE_MISMATCH",
    }
)
_ALLOWED_CONFLICT_FIELDS = {
    "category": frozenset(
        {
            "id",
            "name",
            "category",
            "subcategory",
            "department_id",
            "department",
            "sla_days",
            "sensitive",
            "identity_hiding_required",
            "auto_resolution_allowed",
        }
    ),
    "department": frozenset({"id", "name", "department", "jurisdiction"}),
}

CounterpartStatus = Literal[
    "NOT_EVALUATED",
    "NO_BASELINE_COUNTERPART",
    "EXACT_ID_COUNTERPART",
    "NAME_COLLISION",
]
CompatibilityStatus = Literal["NOT_EVALUATED", "NO_CONFLICT", "CONFLICT"]
DestinationSupportStatus = Literal[
    "NOT_EVALUATED",
    "SUPPORTED_SIMULATED_DESTINATION",
    "UNSUPPORTED_DESTINATION",
]
BaselineConflictStatus = Literal[
    "NOT_EVALUATED",
    "NO_CONFLICTS",
    "CONFLICTS_PRESENT",
]
EvidenceIssueCode = Literal[
    "INVALID_PROVIDER_MATCH",
    "INVALID_SOURCE_REFERENCE",
    "DUPLICATE_SOURCE_RECORD",
    "SOURCE_RECORD_NOT_FOUND",
    "PROTECTED_SOURCE_RECORD",
    "RECORD_KEY_MISMATCH",
    "DATASET_ATTRIBUTION_MISMATCH",
    "CATEGORY_METADATA_MISMATCH",
    "DEPARTMENT_REFERENCE_MISMATCH",
    "NON_ADVISORY_RESULT",
    "INVALID_SIMILARITY_SCORE",
    "MAPPING_PROVENANCE_MISMATCH",
]


class OrganizerEvidenceError(ValueError):
    """Raised when authenticated organizer evidence cannot be constructed."""


class OrganizerPackUnavailableError(OrganizerEvidenceError):
    """Raised when the approved organizer pack cannot be loaded."""


class OrganizerCanonicalSelectionError(OrganizerEvidenceError):
    """Raised when a policy decision does not select an exact approved pack row."""


@dataclass(frozen=True)
class _CanonicalOrganizerSelection:
    category_id: str
    category: str
    subcategory: str


_EVIDENCE_BUILD_TOKEN = object()


def _require_text(value: object, field_name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string.")


@dataclass(frozen=True)
class OrganizerMappingProvenance:
    mapping_component: Literal["policy_agent.organizer_mapping"]
    baseline_fingerprint_sha256: str | None
    baseline_conflict_status: BaselineConflictStatus
    conflicts: tuple[CompatibilityConflict, ...]

    def __post_init__(self) -> None:
        if self.mapping_component != "policy_agent.organizer_mapping":
            raise ValueError("Unsupported mapping component.")
        if self.baseline_conflict_status not in {
            "NOT_EVALUATED",
            "NO_CONFLICTS",
            "CONFLICTS_PRESENT",
        }:
            raise ValueError("Invalid baseline conflict status.")
        if type(self.conflicts) is not tuple:
            raise TypeError("Mapping conflicts must be a tuple.")
        if self.baseline_fingerprint_sha256 is None:
            if self.baseline_conflict_status != "NOT_EVALUATED" or self.conflicts:
                raise ValueError("Unevaluated mapping provenance cannot contain results.")
        elif (
            not isinstance(self.baseline_fingerprint_sha256, str)
            or _SHA256_PATTERN.fullmatch(self.baseline_fingerprint_sha256) is None
            or self.baseline_conflict_status
            != ("CONFLICTS_PRESENT" if self.conflicts else "NO_CONFLICTS")
        ):
            raise ValueError("Mapping fingerprint and conflict status disagree.")

        normalized_conflicts: list[CompatibilityConflict] = []
        for conflict in self.conflicts:
            if (
                not isinstance(conflict, CompatibilityConflict)
                or conflict.entity not in _ALLOWED_CONFLICT_FIELDS
                or not isinstance(conflict.organizer_id, str)
                or not conflict.organizer_id
                or not isinstance(conflict.existing_id, str)
                or not conflict.existing_id
                or type(conflict.fields) is not tuple
                or not conflict.fields
                or any(
                    not isinstance(field_name, str)
                    or field_name not in _ALLOWED_CONFLICT_FIELDS[conflict.entity]
                    for field_name in conflict.fields
                )
            ):
                raise ValueError("Invalid or mutable mapping conflict.")
            normalized_conflicts.append(
                CompatibilityConflict(
                    entity=conflict.entity,
                    organizer_id=conflict.organizer_id,
                    existing_id=conflict.existing_id,
                    fields=tuple(conflict.fields),
                )
            )
        object.__setattr__(self, "conflicts", tuple(normalized_conflicts))


@dataclass(frozen=True)
class OrganizerEvidenceIssue:
    code: EvidenceIssueCode
    result_index: int | None

    def __post_init__(self) -> None:
        if not isinstance(self.code, str) or self.code not in _ALLOWED_ISSUE_CODES:
            raise ValueError("Unknown evidence issue code.")
        if self.result_index is not None and (
            type(self.result_index) is not int or self.result_index < 0
        ):
            raise ValueError("Evidence result index must be a non-negative integer.")


@dataclass(frozen=True)
class OrganizerEvidenceRecord:
    record_key: str
    source_grievance_id: str
    dataset_reference: str
    category_id: str
    category: str
    subcategory: str
    department_id: str
    department: str
    status: str
    priority: str
    semantic_similarity_score: float
    score_is_policy_confidence: Literal[False]
    category_counterpart_status: CounterpartStatus
    category_compatibility_status: CompatibilityStatus
    department_counterpart_status: CounterpartStatus
    department_compatibility_status: CompatibilityStatus
    simulated_destination_support_status: DestinationSupportStatus
    review_reasons: tuple[str, ...]
    advisory_only: Literal[True]
    _builder_token: InitVar[object] = None

    def __post_init__(self, _builder_token: object) -> None:
        for field_name in (
            "record_key",
            "source_grievance_id",
            "dataset_reference",
            "category_id",
            "category",
            "subcategory",
            "department_id",
            "department",
            "status",
            "priority",
        ):
            _require_text(getattr(self, field_name), field_name)
        if (
            isinstance(self.semantic_similarity_score, bool)
            or not isinstance(self.semantic_similarity_score, (int, float))
            or not math.isfinite(self.semantic_similarity_score)
            or not 0.0 <= self.semantic_similarity_score <= 1.0
        ):
            raise ValueError("Similarity score must be finite and between 0 and 1.")
        if self.score_is_policy_confidence is not False or self.advisory_only is not True:
            raise ValueError("Organizer evidence must remain advisory and non-confidence.")
        if self.status not in _APPROVED_STATUSES.values():
            raise ValueError("Unsupported evidence status.")
        if self.priority not in _APPROVED_PRIORITIES.values():
            raise ValueError("Unsupported evidence priority.")
        if (
            not isinstance(self.category_counterpart_status, str)
            or self.category_counterpart_status not in _ALLOWED_COUNTERPART_STATUSES
        ):
            raise ValueError("Invalid category counterpart status.")
        if (
            not isinstance(self.department_counterpart_status, str)
            or self.department_counterpart_status not in _ALLOWED_COUNTERPART_STATUSES
        ):
            raise ValueError("Invalid department counterpart status.")
        if (
            not isinstance(self.category_compatibility_status, str)
            or self.category_compatibility_status not in _ALLOWED_COMPATIBILITY_STATUSES
        ):
            raise ValueError("Invalid category compatibility status.")
        if (
            not isinstance(self.department_compatibility_status, str)
            or self.department_compatibility_status
            not in _ALLOWED_COMPATIBILITY_STATUSES
        ):
            raise ValueError("Invalid department compatibility status.")
        if (
            not isinstance(self.simulated_destination_support_status, str)
            or self.simulated_destination_support_status
            not in _ALLOWED_DESTINATION_STATUSES
        ):
            raise ValueError("Invalid simulated destination support status.")
        if type(self.review_reasons) is not tuple or any(
            not isinstance(reason, str) or reason not in _ALLOWED_REVIEW_REASONS
            for reason in self.review_reasons
        ):
            raise ValueError("Review reasons must be an allowlisted tuple.")
        object.__setattr__(
            self,
            "semantic_similarity_score",
            float(self.semantic_similarity_score),
        )
        object.__setattr__(self, "review_reasons", tuple(self.review_reasons))
        if _builder_token is not _EVIDENCE_BUILD_TOKEN:
            raise OrganizerEvidenceError(
                "Evidence records must be created by the authenticated evidence builder."
            )


@dataclass(frozen=True)
class OrganizerEvidenceBundle:
    schema_version: Literal["organizer-evidence-v1"]
    source_kind: Literal["organizer_historical_dataset"]
    dataset_id: str
    manifest_version: str
    manifest_sha256: str
    source_file_sha256: Mapping[str, str]
    mapping_provenance: OrganizerMappingProvenance
    records: tuple[OrganizerEvidenceRecord, ...]
    issues: tuple[OrganizerEvidenceIssue, ...]
    score_semantics: Literal["clamped_cosine_similarity_ranking_only"]
    government_verification_status: Literal["NOT_PERFORMED"]
    advisory_only: Literal[True]
    _builder_token: InitVar[object] = None

    def __post_init__(self, _builder_token: object) -> None:
        if (
            self.schema_version != "organizer-evidence-v1"
            or self.source_kind != "organizer_historical_dataset"
            or self.score_semantics != "clamped_cosine_similarity_ranking_only"
            or self.government_verification_status != "NOT_PERFORMED"
            or self.advisory_only is not True
        ):
            raise ValueError("Organizer evidence bundle has invalid fixed semantics.")
        if self.dataset_id != DATASET_ID:
            raise ValueError("Unexpected organizer dataset ID.")
        _require_text(self.manifest_version, "manifest_version")
        if (
            not isinstance(self.manifest_sha256, str)
            or _SHA256_PATTERN.fullmatch(self.manifest_sha256) is None
        ):
            raise ValueError("Manifest SHA-256 is invalid.")
        if not isinstance(self.source_file_sha256, Mapping):
            raise TypeError("Source-file hashes must be a mapping.")
        file_hashes = dict(self.source_file_sha256)
        if set(file_hashes) != set(EXPECTED_ROW_COUNTS) or any(
            not isinstance(digest, str)
            or _SHA256_PATTERN.fullmatch(digest) is None
            for digest in file_hashes.values()
        ):
            raise ValueError("Source-file hashes are incomplete or invalid.")
        if (
            not isinstance(self.mapping_provenance, OrganizerMappingProvenance)
            or type(self.records) is not tuple
            or type(self.issues) is not tuple
            or any(not isinstance(record, OrganizerEvidenceRecord) for record in self.records)
            or any(not isinstance(issue, OrganizerEvidenceIssue) for issue in self.issues)
        ):
            raise TypeError("Evidence records, issues, and provenance must be immutable types.")
        seen_ids: set[str] = set()
        for record in self.records:
            if (
                record.source_grievance_id in seen_ids
                or record.record_key
                != f"organizer:{self.dataset_id}:{record.source_grievance_id}"
                or record.dataset_reference
                != f"{self.dataset_id}:{self.manifest_version}"
            ):
                raise ValueError("Evidence record attribution is inconsistent.")
            seen_ids.add(record.source_grievance_id)
        object.__setattr__(self, "source_file_sha256", MappingProxyType(file_hashes))
        object.__setattr__(self, "records", tuple(self.records))
        object.__setattr__(self, "issues", tuple(self.issues))
        if _builder_token is not _EVIDENCE_BUILD_TOKEN:
            raise OrganizerEvidenceError(
                "Evidence bundles must be created by the authenticated evidence builder."
            )
        if any(not _is_trusted_evidence_record(record) for record in self.records):
            raise OrganizerEvidenceError(
                "Evidence bundles require builder-produced evidence records."
            )


_EVIDENCE_RECORDS: dict[
    int, tuple[weakref.ReferenceType[OrganizerEvidenceRecord], tuple[object, ...]]
] = {}
_EVIDENCE_BUNDLES: dict[
    int, tuple[weakref.ReferenceType[OrganizerEvidenceBundle], tuple[object, ...]]
] = {}


def _record_snapshot(record: OrganizerEvidenceRecord) -> tuple[object, ...]:
    return tuple(getattr(record, item.name) for item in dataclass_fields(record))


def _bundle_snapshot(bundle: OrganizerEvidenceBundle) -> tuple[object, ...]:
    provenance = bundle.mapping_provenance
    conflicts = tuple(
        (item.entity, item.organizer_id, item.existing_id, tuple(item.fields))
        for item in provenance.conflicts
    )
    return (
        bundle.schema_version,
        bundle.source_kind,
        bundle.dataset_id,
        bundle.manifest_version,
        bundle.manifest_sha256,
        tuple(sorted(bundle.source_file_sha256.items())),
        (
            provenance.mapping_component,
            provenance.baseline_fingerprint_sha256,
            provenance.baseline_conflict_status,
            conflicts,
        ),
        tuple(_record_snapshot(record) for record in bundle.records),
        tuple((issue.code, issue.result_index) for issue in bundle.issues),
        bundle.score_semantics,
        bundle.government_verification_status,
        bundle.advisory_only,
    )


def _register_evidence_record(
    record: OrganizerEvidenceRecord,
) -> OrganizerEvidenceRecord:
    identity = id(record)
    snapshot = _record_snapshot(record)

    def discard(reference: weakref.ReferenceType[OrganizerEvidenceRecord]) -> None:
        entry = _EVIDENCE_RECORDS.get(identity)
        if entry is not None and entry[0] is reference:
            _EVIDENCE_RECORDS.pop(identity, None)

    _EVIDENCE_RECORDS[identity] = (weakref.ref(record, discard), snapshot)
    return record


def _is_trusted_evidence_record(record: object) -> bool:
    entry = _EVIDENCE_RECORDS.get(id(record))
    return (
        isinstance(record, OrganizerEvidenceRecord)
        and entry is not None
        and entry[0]() is record
        and _record_snapshot(record) == entry[1]
    )


def _register_evidence_bundle(
    bundle: OrganizerEvidenceBundle,
) -> OrganizerEvidenceBundle:
    identity = id(bundle)
    snapshot = _bundle_snapshot(bundle)

    def discard(reference: weakref.ReferenceType[OrganizerEvidenceBundle]) -> None:
        entry = _EVIDENCE_BUNDLES.get(identity)
        if entry is not None and entry[0] is reference:
            _EVIDENCE_BUNDLES.pop(identity, None)

    _EVIDENCE_BUNDLES[identity] = (weakref.ref(bundle, discard), snapshot)
    return bundle


def is_trusted_organizer_evidence_bundle(bundle: object) -> bool:
    """Check builder origin and integrity; this is not a same-process security boundary."""
    entry = _EVIDENCE_BUNDLES.get(id(bundle))
    if (
        not isinstance(bundle, OrganizerEvidenceBundle)
        or entry is None
        or entry[0]() is not bundle
    ):
        return False
    try:
        return (
            _bundle_snapshot(bundle) == entry[1]
            and all(_is_trusted_evidence_record(record) for record in bundle.records)
        )
    except (AttributeError, TypeError, ValueError):
        return False

def _validate_pack(pack: OrganizerPack) -> None:
    if (
        not isinstance(pack, OrganizerPack)
        or not pack.approval_verified
        or not pack.judging_loader_verified
        or pack.manifest_sha256 != APPROVED_MANIFEST_SHA256
    ):
        raise OrganizerEvidenceError(
            "Evidence requires the authenticated judging-only organizer pack."
        )
    if (
        set(pack.file_sha256) != set(EXPECTED_ROW_COUNTS)
        or any(
            not isinstance(digest, str)
            or _SHA256_PATTERN.fullmatch(digest) is None
            for digest in pack.file_sha256.values()
        )
    ):
        raise OrganizerEvidenceError(
            "Evidence requires authenticated organizer source-file hashes."
        )


def _validate_mapping(
    mapping: OrganizerPolicyMapping,
    pack: OrganizerPack,
) -> tuple[
    dict[str, OrganizerPolicyCategory],
    dict[str, OrganizerPolicyDepartment],
]:
    if (
        not isinstance(mapping, OrganizerPolicyMapping)
        or not _is_mapper_output(mapping)
        or mapping.dataset_id != pack.dataset_id
        or mapping.manifest_sha256 != pack.manifest_sha256
        or not isinstance(mapping.report.baseline_fingerprint_sha256, str)
        or _SHA256_PATTERN.fullmatch(
            mapping.report.baseline_fingerprint_sha256
        )
        is None
    ):
        raise ValueError

    if (
        type(mapping.categories) is not tuple
        or type(mapping.departments) is not tuple
        or type(mapping.report.conflicts) is not tuple
    ):
        raise ValueError
    category_source_ids = set(pack.categories_by_id)
    department_source_ids = set(pack.departments_by_id)
    category_conflict_ids: set[str] = set()
    department_conflict_ids: set[str] = set()
    allowed_conflict_fields = {
        "category": {
            "id",
            "name",
            "category",
            "subcategory",
            "department_id",
            "department",
            "sla_days",
            "sensitive",
            "identity_hiding_required",
            "auto_resolution_allowed",
        },
        "department": {"id", "name", "department", "jurisdiction"},
    }
    for conflict in mapping.report.conflicts:
        if not isinstance(conflict, CompatibilityConflict):
            raise ValueError
        if conflict.entity == "category":
            valid_ids = (
                conflict.organizer_id in category_source_ids
                and conflict.existing_id in APPROVED_BASELINE_CATEGORY_IDS
            )
            category_conflict_ids.add(conflict.organizer_id)
        elif conflict.entity == "department":
            valid_ids = (
                conflict.organizer_id in department_source_ids
                and conflict.existing_id in APPROVED_BASELINE_DEPARTMENT_IDS
            )
            department_conflict_ids.add(conflict.organizer_id)
        else:
            raise ValueError
        if (
            not valid_ids
            or not isinstance(conflict.organizer_id, str)
            or not isinstance(conflict.existing_id, str)
            or type(conflict.fields) is not tuple
            or not conflict.fields
            or any(
                not isinstance(field, str)
                or field not in allowed_conflict_fields[conflict.entity]
                for field in conflict.fields
            )
        ):
            raise ValueError

    def expected_compatibility(
        counterpart_status: str,
        has_conflict: bool,
    ) -> str:
        if counterpart_status == "NO_BASELINE_COUNTERPART":
            return "NOT_EVALUATED"
        if counterpart_status == "NAME_COLLISION" or has_conflict:
            return "CONFLICT"
        if counterpart_status == "EXACT_ID_COUNTERPART":
            return "NO_CONFLICT"
        raise ValueError

    mapped_department_rows = {
        row.policy_record.department_id: row for row in mapping.departments
    }
    mapped_categories: dict[str, OrganizerPolicyCategory] = {}
    for mapped in mapping.categories:
        policy_record = mapped.policy_record
        category_id = policy_record.category_id
        source = pack.categories_by_id.get(category_id)
        source_department = (
            pack.departments_by_id.get(source.responsible_department_id)
            if source is not None
            else None
        )
        mapped_department = (
            mapped_department_rows.get(source.responsible_department_id)
            if source is not None
            else None
        )
        jurisdiction_status, jurisdiction_values = (
            _parse_jurisdiction(source_department)
            if source_department is not None
            else ("MISSING", ())
        )
        if (
            source is None
            or source_department is None
            or mapped_department is None
            or category_id in mapped_categories
            or policy_record.category != source.category
            or policy_record.subcategory != source.subcategory
            or policy_record.department_id != source.responsible_department_id
            or policy_record.department != source.responsible_department
            or policy_record.sla_days != source.sla_days
            or policy_record.sensitive is not source.sensitive
            or policy_record.identity_hiding_required is not source.identity_hiding
            or policy_record.auto_resolution_allowed is not source.auto_resolution_allowed
            or policy_record.default_officer is not None
            or policy_record.jurisdiction != (list(jurisdiction_values) or None)
            or mapped.source_default_assignee != source.default_assignee
            or mapped.source_default_priority != source.default_priority
            or mapped.source_policy_note != source.policy_note
            or mapped.jurisdiction_status != jurisdiction_status
            or mapped.destination_status != mapped_department.destination_status
            or mapped.department_counterpart_status
            != mapped_department.department_counterpart_status
            or mapped.department_compatibility_status
            != mapped_department.department_compatibility_status
            or type(mapped.review_reasons) is not tuple
            or mapped.category_counterpart_status
            not in {
                "NO_BASELINE_COUNTERPART",
                "EXACT_ID_COUNTERPART",
                "NAME_COLLISION",
            }
            or mapped.category_compatibility_status
            not in {"NOT_EVALUATED", "NO_CONFLICT", "CONFLICT"}
            or mapped.department_counterpart_status
            not in {
                "NO_BASELINE_COUNTERPART",
                "EXACT_ID_COUNTERPART",
                "NAME_COLLISION",
            }
            or mapped.department_compatibility_status
            not in {"NOT_EVALUATED", "NO_CONFLICT", "CONFLICT"}
            or any(
                reason not in _ALLOWED_REVIEW_REASONS
                for reason in mapped.review_reasons
            )
            or mapped.category_compatibility_status
            != expected_compatibility(
                mapped.category_counterpart_status,
                category_id in category_conflict_ids,
            )
            or mapped.department_compatibility_status
            != expected_compatibility(
                mapped.department_counterpart_status,
                policy_record.department_id in department_conflict_ids,
            )
            or any(
                not isinstance(reason, str)
                or reason not in _ALLOWED_REVIEW_REASONS
                for reason in mapped.review_reasons
            )
            or mapped.routing_status
            != (
                "HUMAN_REVIEW_REQUIRED"
                if mapped.review_reasons
                else "SIMULATED_ROUTE_VERIFIED"
            )
        ):
            raise ValueError
        mapped_categories[category_id] = mapped

    mapped_departments: dict[str, OrganizerPolicyDepartment] = {}
    for mapped in mapping.departments:
        policy_record = mapped.policy_record
        department_id = policy_record.department_id
        source = pack.departments_by_id.get(department_id)
        jurisdiction_status, jurisdiction_values = (
            _parse_jurisdiction(source) if source is not None else ("MISSING", ())
        )
        if (
            source is None
            or department_id in mapped_departments
            or policy_record.department != source.department_name
            or policy_record.jurisdiction != (list(jurisdiction_values) or None)
            or mapped.jurisdiction_status != jurisdiction_status
            or mapped.department_counterpart_status
            not in {
                "NO_BASELINE_COUNTERPART",
                "EXACT_ID_COUNTERPART",
                "NAME_COLLISION",
            }
            or mapped.department_compatibility_status
            not in {"NOT_EVALUATED", "NO_CONFLICT", "CONFLICT"}
            or mapped.destination_status
            not in {
                "SUPPORTED_SIMULATED_DESTINATION",
                "UNSUPPORTED_DESTINATION",
            }
            or mapped.department_compatibility_status
            != expected_compatibility(
                mapped.department_counterpart_status,
                department_id in department_conflict_ids,
            )
        ):
            raise ValueError
        mapped_departments[department_id] = mapped

    if set(mapped_categories) != set(pack.categories_by_id) or set(
        mapped_departments
    ) != set(pack.departments_by_id):
        raise ValueError
    return mapped_categories, mapped_departments


def build_organizer_evidence_bundle(
    *,
    embedder: EmbeddingProvider,
    decision: PolicyDecisionOutput | None,
    status: str | None = None,
    priority: str | None = None,
    opt_in: bool = False,
    top_k: int = DEFAULT_TOP_K,
    similarity_threshold: float = DEFAULT_SIMILARITY_THRESHOLD,
    mapping: OrganizerPolicyMapping | None = None,
) -> OrganizerEvidenceBundle:
    """Bind policy output to the approved pack before retrieving evidence."""
    if not is_trusted_policy_decision_output(decision):
        raise OrganizerCanonicalSelectionError(
            "Organizer evidence requires an unmodified policy-evaluator decision."
        )
    try:
        pack = load_approved_organizer_pack_for_judging(opt_in=opt_in)
    except OrganizerDatasetOptInRequired:
        raise
    except OrganizerDatasetError as exc:
        raise OrganizerPackUnavailableError(
            "The approved organizer pack is unavailable."
        ) from exc
    _validate_pack(pack)
    selection = _canonical_selection_from_decision(decision, pack)
    provider = OrganizerJudgingCaseMemoryProvider(
        embedder=embedder,
        opt_in=opt_in,
        top_k=top_k,
        similarity_threshold=similarity_threshold,
    )
    retrieval = provider.retrieve(
        category_id=selection.category_id,
        category=selection.category,
        subcategory=selection.subcategory,
        status=status,
        priority=priority,
        top_k=top_k,
    )
    bundle = _build_organizer_evidence_bundle_from_provider_result(
        pack,
        retrieval,
        selection=selection,
        mapping=mapping,
    )
    if not is_trusted_organizer_evidence_bundle(bundle):
        raise OrganizerEvidenceError(
            "The evidence builder returned an untrusted evidence bundle."
        )
    return bundle


def _canonical_selection_from_decision(
    decision: object,
    pack: OrganizerPack,
) -> _CanonicalOrganizerSelection:
    if (
        not is_trusted_policy_decision_output(decision)
        or decision.policy_status != "APPROVED"
        or decision.requires_human_review is not False
        or decision.is_sensitive is not False
        or decision.identity_hiding_required is not False
    ):
        raise OrganizerCanonicalSelectionError(
            "Organizer evidence requires an approved, non-sensitive policy decision."
        )

    category_id = decision.category_id
    category = decision.validated_category
    subcategory = decision.subcategory
    if (
        not isinstance(category_id, str)
        or not category_id.strip()
        or not isinstance(category, str)
        or not category.strip()
        or not isinstance(subcategory, str)
        or not subcategory.strip()
    ):
        raise OrganizerCanonicalSelectionError(
            "The policy decision does not contain a complete canonical selection."
        )

    pack_category = pack.categories_by_id.get(category_id)
    if (
        pack_category is None
        or pack_category.category != category
        or pack_category.subcategory != subcategory
        or pack_category.sensitive
        or pack_category.identity_hiding
    ):
        raise OrganizerCanonicalSelectionError(
            "The policy selection does not exactly match an eligible approved pack category."
        )
    return _CanonicalOrganizerSelection(
        category_id=category_id,
        category=category,
        subcategory=subcategory,
    )


def _build_organizer_evidence_bundle_from_provider_result(
    pack: OrganizerPack,
    retrieval: OrganizerMemoryResult,
    *,
    selection: _CanonicalOrganizerSelection,
    mapping: OrganizerPolicyMapping | None = None,
) -> OrganizerEvidenceBundle:
    """Build privacy-safe evidence using exact organizer source identifiers only."""
    _validate_pack(pack)
    if not isinstance(selection, _CanonicalOrganizerSelection):
        raise OrganizerEvidenceError(
            "Evidence construction requires a canonical selection from the approved pack."
        )
    selected_category = pack.categories_by_id.get(selection.category_id)
    if (
        selected_category is None
        or selected_category.category != selection.category
        or selected_category.subcategory != selection.subcategory
        or selected_category.sensitive
        or selected_category.identity_hiding
    ):
        raise OrganizerEvidenceError(
            "Evidence construction requires a canonical selection from the approved pack."
        )
    if not isinstance(retrieval, OrganizerMemoryResult) or not _is_provider_result(
        retrieval
    ):
        raise OrganizerEvidenceError(
            "Evidence requires an unaltered result from the organizer judging provider."
        )
    if (
        retrieval.category_id != selection.category_id
        or retrieval.category != selection.category
        or retrieval.subcategory != selection.subcategory
        or any(
            match.category_id != selection.category_id
            or match.category != selection.category
            or match.subcategory != selection.subcategory
            for match in retrieval.matches
        )
    ):
        raise OrganizerEvidenceError(
            "Provider results do not match the canonical policy selection."
        )

    issues: list[OrganizerEvidenceIssue] = []
    mapping_categories: dict[str, OrganizerPolicyCategory] = {}
    mapping_departments: dict[str, OrganizerPolicyDepartment] = {}
    valid_mapping: OrganizerPolicyMapping | None = None
    if mapping is not None:
        try:
            mapping_categories, mapping_departments = _validate_mapping(mapping, pack)
        except (AttributeError, TypeError, ValueError):
            issues.append(
                OrganizerEvidenceIssue(
                    code="MAPPING_PROVENANCE_MISMATCH",
                    result_index=None,
                )
            )
        else:
            valid_mapping = mapping

    history_by_id = {record.grievance_id: record for record in pack.history}
    ids = [
        match.source_grievance_id
        for match in retrieval.matches
        if isinstance(match, OrganizerMemoryMatch)
        and isinstance(match.source_grievance_id, str)
    ]
    duplicate_ids = {
        source_id
        for source_id, count in Counter(ids).items()
        if count > 1
    }
    record_keys = [
        match.record_key
        for match in retrieval.matches
        if isinstance(match, OrganizerMemoryMatch)
        and isinstance(match.record_key, str)
    ]
    duplicate_keys = {
        key for key, count in Counter(record_keys).items() if count > 1
    }

    evidence_records: list[OrganizerEvidenceRecord] = []
    for result_index, match in enumerate(retrieval.matches):
        if not isinstance(match, OrganizerMemoryMatch):
            issues.append(
                OrganizerEvidenceIssue("INVALID_PROVIDER_MATCH", result_index)
            )
            continue
        source_id = match.source_grievance_id
        if not isinstance(source_id, str) or not source_id:
            issues.append(
                OrganizerEvidenceIssue("INVALID_SOURCE_REFERENCE", result_index)
            )
            continue
        if source_id in duplicate_ids or match.record_key in duplicate_keys:
            issues.append(
                OrganizerEvidenceIssue("DUPLICATE_SOURCE_RECORD", result_index)
            )
            continue
        source = history_by_id.get(source_id)
        if source is None:
            issues.append(
                OrganizerEvidenceIssue("SOURCE_RECORD_NOT_FOUND", result_index)
            )
            continue
        category = pack.categories_by_id.get(source.category_id)
        department = pack.departments_by_id.get(source.department_id)
        if category is None:
            issues.append(
                OrganizerEvidenceIssue("CATEGORY_METADATA_MISMATCH", result_index)
            )
            continue
        if (
            source.category_id != selection.category_id
            or source.category != selection.category
            or source.subcategory != selection.subcategory
        ):
            raise OrganizerEvidenceError(
                "Provider source records do not match the canonical policy selection."
            )
        if department is None or (
            category.responsible_department_id != source.department_id
            or category.responsible_department != department.department_name
        ):
            issues.append(
                OrganizerEvidenceIssue("DEPARTMENT_REFERENCE_MISMATCH", result_index)
            )
            continue
        if source.is_protected or category.sensitive or category.identity_hiding:
            issues.append(
                OrganizerEvidenceIssue("PROTECTED_SOURCE_RECORD", result_index)
            )
            continue
        if (
            match.category != source.category
            or match.subcategory != source.subcategory
            or source.category != category.category
            or source.subcategory != category.subcategory
        ):
            issues.append(
                OrganizerEvidenceIssue("CATEGORY_METADATA_MISMATCH", result_index)
            )
            continue
        if match.record_key != (
            f"organizer:{pack.dataset_id}:{source.grievance_id}"
        ):
            issues.append(
                OrganizerEvidenceIssue("RECORD_KEY_MISMATCH", result_index)
            )
            continue
        if match.dataset_reference != f"{pack.dataset_id}:{pack.version}":
            issues.append(
                OrganizerEvidenceIssue(
                    "DATASET_ATTRIBUTION_MISMATCH",
                    result_index,
                )
            )
            continue
        if match.advisory_only is not True or retrieval.advisory_only is not True:
            issues.append(
                OrganizerEvidenceIssue("NON_ADVISORY_RESULT", result_index)
            )
            continue
        score = match.similarity_score
        if (
            isinstance(score, bool)
            or not isinstance(score, (int, float))
            or not math.isfinite(score)
            or not 0.0 <= score <= 1.0
        ):
            issues.append(
                OrganizerEvidenceIssue("INVALID_SIMILARITY_SCORE", result_index)
            )
            continue
        expected_status = _APPROVED_STATUSES.get(source.status.casefold())
        expected_priority = _APPROVED_PRIORITIES.get(source.priority.casefold())
        if (
            expected_status is None
            or expected_priority is None
            or match.status != expected_status
            or match.priority != expected_priority
        ):
            issues.append(
                OrganizerEvidenceIssue("CATEGORY_METADATA_MISMATCH", result_index)
            )
            continue

        mapped_category = (
            mapping_categories.get(source.category_id)
            if valid_mapping is not None
            else None
        )
        mapped_department = (
            mapping_departments.get(source.department_id)
            if valid_mapping is not None
            else None
        )
        evidence_record = OrganizerEvidenceRecord(
            record_key=match.record_key,
            source_grievance_id=source.grievance_id,
            dataset_reference=match.dataset_reference,
            category_id=source.category_id,
            category=source.category,
            subcategory=source.subcategory,
            department_id=source.department_id,
            department=department.department_name,
            status=expected_status,
            priority=expected_priority,
            semantic_similarity_score=float(score),
            score_is_policy_confidence=False,
            category_counterpart_status=(
                mapped_category.category_counterpart_status
                if mapped_category is not None
                else "NOT_EVALUATED"
            ),
            category_compatibility_status=(
                mapped_category.category_compatibility_status
                if mapped_category is not None
                else "NOT_EVALUATED"
            ),
            department_counterpart_status=(
                mapped_department.department_counterpart_status
                if mapped_department is not None
                else "NOT_EVALUATED"
            ),
            department_compatibility_status=(
                mapped_department.department_compatibility_status
                if mapped_department is not None
                else "NOT_EVALUATED"
            ),
            simulated_destination_support_status=(
                mapped_department.destination_status
                if mapped_department is not None
                else "NOT_EVALUATED"
            ),
            review_reasons=(
                mapped_category.review_reasons
                if mapped_category is not None
                else ()
            ),
            advisory_only=True,
            _builder_token=_EVIDENCE_BUILD_TOKEN,
        )
        evidence_records.append(_register_evidence_record(evidence_record))

    if valid_mapping is None:
        mapping_provenance = OrganizerMappingProvenance(
            mapping_component="policy_agent.organizer_mapping",
            baseline_fingerprint_sha256=None,
            baseline_conflict_status="NOT_EVALUATED",
            conflicts=(),
        )
    else:
        mapping_provenance = OrganizerMappingProvenance(
            mapping_component="policy_agent.organizer_mapping",
            baseline_fingerprint_sha256=(
                valid_mapping.report.baseline_fingerprint_sha256
            ),
            baseline_conflict_status=valid_mapping.report.baseline_conflict_status,
            conflicts=tuple(valid_mapping.report.conflicts),
        )

    evidence_records.sort(
        key=lambda record: (-record.semantic_similarity_score, record.record_key)
    )
    return _register_evidence_bundle(
        OrganizerEvidenceBundle(
            schema_version="organizer-evidence-v1",
            source_kind="organizer_historical_dataset",
            dataset_id=pack.dataset_id,
            manifest_version=pack.version,
            manifest_sha256=pack.manifest_sha256,
            source_file_sha256=MappingProxyType(dict(pack.file_sha256)),
            mapping_provenance=mapping_provenance,
            records=tuple(evidence_records),
            issues=tuple(issues),
            score_semantics="clamped_cosine_similarity_ranking_only",
            government_verification_status="NOT_PERFORMED",
            advisory_only=True,
            _builder_token=_EVIDENCE_BUILD_TOKEN,
        )
    )
