from __future__ import annotations

import copy
from dataclasses import dataclass
import hashlib
import json
import os
import re
from typing import Any, Iterable, Literal, Mapping, Sequence
import weakref

from case_memory_agent.organizer_dataset import OrganizerPack
from policy_agent.schemas import (
    CategoryMasterRecordInput,
    DepartmentDirectoryPolicyEntry,
)


_JURISDICTION_HEADER = re.compile(
    r"^All\s+16\s+sample\s+talukas\s*:\s*(.+)$",
    re.IGNORECASE,
)
_APPROVED_JURISDICTIONS = (
    "Nanded",
    "Ardhapur",
    "Mudkhed",
    "Bhokar",
    "Biloli",
    "Degloor",
    "Kandhar",
    "Loha",
    "Naigaon",
    "Hadgaon",
    "Kinwat",
    "Mahur",
    "Dharmabad",
    "Umri",
    "Himayatnagar",
    "Mukhed",
)
_APPROVED_JURISDICTION_KEYS = frozenset(
    " ".join(value.casefold().split()) for value in _APPROVED_JURISDICTIONS
)
_INVALID_JURISDICTION_VALUES = frozenset(
    {
        "",
        "?",
        "*",
        "%",
        "all",
        "all areas",
        "any",
        "anywhere",
        "district",
        "district-wide",
        "na",
        "n/a",
        "n.a.",
        "none",
        "null",
        "pending",
        "tbd",
        "unknown",
        "wildcard",
    }
)
_SUPPORTED_SIMULATED_CHANNEL = "DEV_MOCK_ADAPTER"
_EXPECTED_BASELINE_SIZE = 9
_JURISDICTION_SOURCE = (
    "manifest-authenticated datasets/organizer_pack/department_directory.csv"
)
_APPROVED_BASELINE_CATEGORIES = {
    "EVAL-CAT-WATER-001": (
        "Water Supply",
        "EVAL-DEPT-WATER",
        "Water Supply Evaluation Desk",
    ),
    "EVAL-CAT-ROADS-001": (
        "Roads & Public Works",
        "EVAL-DEPT-ROADS",
        "Roads & Public Works Evaluation Desk",
    ),
    "EVAL-CAT-SANITATION-001": (
        "Sanitation",
        "EVAL-DEPT-SANITATION",
        "Sanitation Evaluation Desk",
    ),
    "EVAL-CAT-ELECTRICITY-001": (
        "Electricity",
        "EVAL-DEPT-ELECTRICITY",
        "Electricity Evaluation Desk",
    ),
    "EVAL-CAT-AGRICULTURE-001": (
        "Agriculture",
        "EVAL-DEPT-AGRICULTURE",
        "Agriculture Evaluation Desk",
    ),
    "EVAL-CAT-HEALTH-001": (
        "Health",
        "EVAL-DEPT-HEALTH",
        "Health Evaluation Desk",
    ),
    "EVAL-CAT-EDUCATION-001": (
        "Education",
        "EVAL-DEPT-EDUCATION",
        "Education Evaluation Desk",
    ),
    "EVAL-CAT-DRAINAGE-001": (
        "Drainage",
        "EVAL-DEPT-DRAINAGE",
        "Drainage Evaluation Desk",
    ),
    "EVAL-CAT-STREETLIGHT-001": (
        "Street Lighting",
        "EVAL-DEPT-STREETLIGHT",
        "Street Lighting Evaluation Desk",
    ),
}
APPROVED_BASELINE_CATEGORY_IDS = frozenset(_APPROVED_BASELINE_CATEGORIES)
APPROVED_BASELINE_DEPARTMENT_IDS = frozenset(
    values[1] for values in _APPROVED_BASELINE_CATEGORIES.values()
)
_BASELINE_CATEGORY_FINGERPRINT_FIELDS = (
    "category_id",
    "category",
    "subcategory",
    "department_id",
    "department",
    "jurisdiction",
    "sla_days",
    "sensitive",
    "identity_hiding_required",
    "default_officer",
    "keywords",
)
_BASELINE_DEPARTMENT_FINGERPRINT_FIELDS = (
    "officer_id",
    "officer_name",
    "department_id",
    "department",
    "jurisdiction",
    "role",
    "contact_channel",
    "source_metadata",
)
_BASELINE_CATEGORY_FIELD_SET = frozenset(_BASELINE_CATEGORY_FINGERPRINT_FIELDS)
_BASELINE_DEPARTMENT_FIELD_SET = frozenset(
    _BASELINE_DEPARTMENT_FINGERPRINT_FIELDS
)
CounterpartStatus = Literal[
    "NOT_EVALUATED",
    "NO_BASELINE_COUNTERPART",
    "EXACT_ID_COUNTERPART",
    "NAME_COLLISION",
]
CompatibilityStatus = Literal["NOT_EVALUATED", "NO_CONFLICT", "CONFLICT"]


class OrganizerPolicyMappingError(ValueError):
    """Raised when an organizer policy mapping cannot be safely constructed."""


@dataclass(frozen=True)
class OrganizerPolicyCategory:
    policy_record: CategoryMasterRecordInput
    source_default_assignee: str
    source_default_priority: str
    source_policy_note: str
    jurisdiction_status: str
    destination_status: str
    category_counterpart_status: CounterpartStatus
    category_compatibility_status: CompatibilityStatus
    department_counterpart_status: CounterpartStatus
    department_compatibility_status: CompatibilityStatus
    routing_status: str
    review_reasons: tuple[str, ...]


@dataclass(frozen=True)
class OrganizerPolicyDepartment:
    policy_record: DepartmentDirectoryPolicyEntry
    jurisdiction_status: str
    destination_status: str
    department_counterpart_status: CounterpartStatus
    department_compatibility_status: CompatibilityStatus


@dataclass(frozen=True)
class CompatibilityConflict:
    entity: str
    organizer_id: str
    existing_id: str
    fields: tuple[str, ...]


@dataclass(frozen=True)
class OrganizerPolicyCompatibilityReport:
    organizer_category_count: int
    organizer_department_count: int
    existing_category_count: int
    existing_department_count: int
    unused_department_ids: tuple[str, ...]
    conflicts: tuple[CompatibilityConflict, ...]
    human_review_category_ids: tuple[str, ...]
    unsupported_destination_department_ids: tuple[str, ...]
    jurisdiction_source: str
    baseline_fingerprint_sha256: str

    @property
    def compatible(self) -> bool:
        return not self.conflicts

    @property
    def baseline_conflict_status(self) -> Literal[
        "NO_CONFLICTS", "CONFLICTS_PRESENT"
    ]:
        return "CONFLICTS_PRESENT" if self.conflicts else "NO_CONFLICTS"


@dataclass(frozen=True)
class OrganizerPolicyMapping:
    categories: tuple[OrganizerPolicyCategory, ...]
    departments: tuple[OrganizerPolicyDepartment, ...]
    report: OrganizerPolicyCompatibilityReport
    dataset_id: str
    manifest_sha256: str


_MAPPER_ORIGIN_REGISTRY: dict[
    int,
    tuple[
        weakref.ReferenceType[OrganizerPolicyMapping],
        OrganizerPolicyMapping,
    ],
] = {}


def _register_mapper_output(
    mapping: OrganizerPolicyMapping,
) -> OrganizerPolicyMapping:
    identity = id(mapping)
    snapshot = copy.deepcopy(mapping)

    def discard(reference: weakref.ReferenceType[OrganizerPolicyMapping]) -> None:
        entry = _MAPPER_ORIGIN_REGISTRY.get(identity)
        if entry is not None and entry[0] is reference:
            _MAPPER_ORIGIN_REGISTRY.pop(identity, None)

    _MAPPER_ORIGIN_REGISTRY[identity] = (weakref.ref(mapping, discard), snapshot)
    return mapping


def _is_mapper_output(mapping: object) -> bool:
    """Check internal origin; this registry is not a security boundary in-process."""
    entry = _MAPPER_ORIGIN_REGISTRY.get(id(mapping))
    return (
        entry is not None
        and entry[0]() is mapping
        and mapping == entry[1]
    )


def _read_field(record: Any, *names: str) -> Any:
    if isinstance(record, Mapping):
        for name in names:
            if name in record:
                return record[name]
        return None
    for name in names:
        if hasattr(record, name):
            return getattr(record, name)
    return None


def _normalized_text(value: Any) -> str:
    return " ".join(str(value or "").strip().casefold().split())


def _comparable_value(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value
    normalized = _normalized_text(value)
    return normalized or None


def _parse_jurisdiction(department: Any) -> tuple[str, tuple[str, ...]]:
    jurisdiction_type = _normalized_text(
        _read_field(department, "jurisdiction_type")
    )
    raw_mapping = str(_read_field(department, "jurisdiction_mapping") or "").strip()
    if not jurisdiction_type or not raw_mapping:
        return "MISSING", ()
    if jurisdiction_type != "district-wide":
        return "UNSUPPORTED", ()

    match = _JURISDICTION_HEADER.fullmatch(raw_mapping)
    if match is None:
        return "UNSUPPORTED", ()

    values = tuple(part.strip() for part in match.group(1).split(";"))
    if any(not value for value in values):
        return "UNSUPPORTED", ()

    normalized_values = tuple(_normalized_text(value) for value in values)
    if len(set(normalized_values)) != len(normalized_values):
        return "AMBIGUOUS", ()
    if any(
        value in _INVALID_JURISDICTION_VALUES
        or "*" in value
        or "%" in value
        or "?" in value
        for value in normalized_values
    ):
        return "UNSUPPORTED", ()
    if set(normalized_values) != _APPROVED_JURISDICTION_KEYS:
        return "UNSUPPORTED", ()
    return "ORGANIZER_DATASET_MATCHED", _APPROVED_JURISDICTIONS


def _destination_status(
    department: Any,
    approved_destinations: set[tuple[str, str]],
) -> str:
    is_real_contact = _read_field(department, "is_real_contact")
    contact_channel = str(_read_field(department, "contact_channel") or "").strip()
    destination_key = (
        _normalized_text(_read_field(department, "department_id")),
        _normalized_text(
            _read_field(department, "department_name", "department")
        ),
    )
    if (
        is_real_contact is False
        and contact_channel == _SUPPORTED_SIMULATED_CHANNEL
        and destination_key in approved_destinations
    ):
        return "SUPPORTED_SIMULATED_DESTINATION"
    return "UNSUPPORTED_DESTINATION"


def _validate_judging_baseline(
    categories: Sequence[Any],
    departments: Sequence[Any],
) -> set[tuple[str, str]]:
    if (
        len(categories) != _EXPECTED_BASELINE_SIZE
        or len(departments) != _EXPECTED_BASELINE_SIZE
    ):
        raise OrganizerPolicyMappingError(
            "The complete nine-category and nine-desk judging baseline is required."
        )
    if any(
        _baseline_record_fields(record) != _BASELINE_CATEGORY_FIELD_SET
        for record in categories
    ) or any(
        _baseline_record_fields(record) != _BASELINE_DEPARTMENT_FIELD_SET
        for record in departments
    ):
        raise OrganizerPolicyMappingError(
            "Judging baseline records contain missing or unexpected fields."
        )

    category_ids = [
        _normalized_text(_read_field(row, "category_id")) for row in categories
    ]
    department_ids = [
        _normalized_text(_read_field(row, "department_id")) for row in departments
    ]
    if (
        any(not value for value in category_ids + department_ids)
        or len(set(category_ids)) != _EXPECTED_BASELINE_SIZE
        or len(set(department_ids)) != _EXPECTED_BASELINE_SIZE
    ):
        raise OrganizerPolicyMappingError(
            "The judging baseline must contain unique, non-empty category and department IDs."
        )
    supplied_category_ids = {
        str(_read_field(row, "category_id") or "").strip()
        for row in categories
    }
    supplied_department_ids = {
        str(_read_field(row, "department_id") or "").strip()
        for row in departments
    }
    expected_department_ids = {
        values[1] for values in _APPROVED_BASELINE_CATEGORIES.values()
    }
    if (
        supplied_category_ids != set(_APPROVED_BASELINE_CATEGORIES)
        or supplied_department_ids != expected_department_ids
    ):
        raise OrganizerPolicyMappingError(
            "The supplied baseline is not the approved nine-category and nine-desk judging baseline."
        )

    departments_by_id = {
        _normalized_text(_read_field(row, "department_id")): row
        for row in departments
    }
    category_department_ids: set[str] = set()
    for category in categories:
        raw_category_id = str(_read_field(category, "category_id"))
        expected_category, expected_department_id, expected_department = (
            _APPROVED_BASELINE_CATEGORIES[raw_category_id]
        )
        department_id = _normalized_text(_read_field(category, "department_id"))
        department = departments_by_id.get(department_id)
        if department is None:
            raise OrganizerPolicyMappingError(
                "The judging baseline contains an unmapped category department."
            )
        if _normalized_text(_read_field(category, "department")) != _normalized_text(
            _read_field(department, "department", "department_name")
        ):
            raise OrganizerPolicyMappingError(
                "The judging baseline category department ID and name do not agree."
            )
        if (
            _normalized_text(_read_field(category, "category")) != _normalized_text(expected_category)
            or department_id != _normalized_text(expected_department_id)
            or _normalized_text(_read_field(department, "department", "department_name"))
            != _normalized_text(expected_department)
        ):
            raise OrganizerPolicyMappingError(
                "The supplied baseline category or department does not match the approved judging definition."
            )
        category_department_ids.add(department_id)

    if category_department_ids != set(departments_by_id):
        raise OrganizerPolicyMappingError(
            "The judging baseline must map all nine categories to its nine desks."
        )

    approved_destinations: set[tuple[str, str]] = set()
    for department in departments:
        metadata = _read_field(department, "source_metadata")
        if (
            str(_read_field(department, "contact_channel") or "").strip()
            != _SUPPORTED_SIMULATED_CHANNEL
            or not isinstance(metadata, Mapping)
            or metadata.get("simulated_evaluation_destination") is not True
            or metadata.get("operational_contact") is not False
            or metadata.get("synthetic_placeholder") is not False
            or metadata.get("environment") != "JUDGING_MODE"
            or metadata.get("not_official_government_policy") != "true"
        ):
            raise OrganizerPolicyMappingError(
                "A judging baseline desk lacks explicit simulated-destination approval."
            )
        approved_destinations.add(
            (
                _normalized_text(_read_field(department, "department_id")),
                _normalized_text(
                    _read_field(department, "department", "department_name")
                ),
            )
        )
    return approved_destinations


def _baseline_record_fields(record: Any) -> set[str]:
    if isinstance(record, Mapping):
        return set(record)
    model_fields = getattr(type(record), "model_fields", None)
    if isinstance(model_fields, Mapping):
        model_extra = getattr(record, "model_extra", None)
        if model_extra:
            raise OrganizerPolicyMappingError(
                "Pydantic judging baseline records cannot contain extra fields."
            )
        model_config = getattr(type(record), "model_config", None)
        if (
            not isinstance(model_config, Mapping)
            or model_config.get("extra") != "forbid"
        ):
            raise OrganizerPolicyMappingError(
                "Pydantic judging baseline models must forbid extra fields."
            )
        return set(model_fields)
    legacy_model_fields = getattr(type(record), "__fields__", None)
    if isinstance(legacy_model_fields, Mapping):
        legacy_config = getattr(type(record), "__config__", None)
        extra_policy = getattr(legacy_config, "extra", None)
        extra_policy = getattr(extra_policy, "value", extra_policy)
        extra_fields = set(vars(record)) - set(legacy_model_fields)
        if extra_fields:
            raise OrganizerPolicyMappingError(
                "Pydantic judging baseline records cannot contain extra fields."
            )
        if extra_policy != "forbid":
            raise OrganizerPolicyMappingError(
                "Pydantic judging baseline models must forbid extra fields."
            )
        return set(legacy_model_fields)
    try:
        return set(vars(record))
    except TypeError:
        return set()


def _canonical_json_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        if any(not isinstance(key, str) for key in value):
            raise OrganizerPolicyMappingError(
                "Judging baseline metadata keys must be strings."
            )
        return {
            key: _canonical_json_value(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_canonical_json_value(item) for item in value]
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    raise OrganizerPolicyMappingError(
        "Judging baseline contains a value that cannot be fingerprinted."
    )


def _baseline_fingerprint_sha256(
    categories: Sequence[Any],
    departments: Sequence[Any],
) -> str:
    def canonical_records(
        records: Sequence[Any],
        fields: Sequence[str],
        identifier_field: str,
    ) -> list[dict[str, Any]]:
        canonical = [
            {
                field: _canonical_json_value(_read_field(record, field))
                for field in fields
            }
            for record in records
        ]
        return sorted(
            canonical,
            key=lambda record: str(record[identifier_field]),
        )

    payload = {
        "categories": canonical_records(
            categories,
            _BASELINE_CATEGORY_FINGERPRINT_FIELDS,
            "category_id",
        ),
        "departments": canonical_records(
            departments,
            _BASELINE_DEPARTMENT_FINGERPRINT_FIELDS,
            "department_id",
        ),
    }
    try:
        serialized = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise OrganizerPolicyMappingError(
            "Judging baseline cannot be serialized for fingerprinting."
        ) from exc
    return hashlib.sha256(serialized).hexdigest()


def _counterpart_status(
    organizer_record: Any,
    existing_records: Sequence[Any],
    *,
    organizer_id_field: str,
    existing_id_field: str,
    organizer_name_field: str,
    existing_name_fields: Sequence[str],
) -> CounterpartStatus:
    organizer_id = str(_read_field(organizer_record, organizer_id_field) or "").strip()
    if any(
        str(_read_field(record, existing_id_field) or "").strip() == organizer_id
        for record in existing_records
    ):
        return "EXACT_ID_COUNTERPART"
    organizer_name = _normalized_text(
        _read_field(organizer_record, organizer_name_field)
    )
    if organizer_name and any(
        organizer_name
        == _normalized_text(_read_field(record, *existing_name_fields))
        for record in existing_records
    ):
        return "NAME_COLLISION"
    return "NO_BASELINE_COUNTERPART"


def _compatibility_status(
    counterpart_status: CounterpartStatus,
    has_conflict: bool,
) -> CompatibilityStatus:
    if counterpart_status == "NO_BASELINE_COUNTERPART":
        return "NOT_EVALUATED"
    if has_conflict or counterpart_status == "NAME_COLLISION":
        return "CONFLICT"
    return "NO_CONFLICT"


def _record_conflicts(
    entity: str,
    organizer_records: Iterable[Any],
    existing_records: Sequence[Any],
    *,
    field_aliases: Sequence[tuple[str, tuple[str, ...], tuple[str, ...]]],
    id_field: str,
    organizer_id_field: str,
    name_fields: Sequence[str],
    organizer_name_fields: Sequence[str],
) -> tuple[CompatibilityConflict, ...]:
    existing_by_id = {
        str(value): row
        for row in existing_records
        if (value := _read_field(row, id_field)) is not None
    }
    existing_by_name: dict[str, list[Any]] = {}
    for row in existing_records:
        name = _normalized_text(_read_field(row, *name_fields))
        if name:
            existing_by_name.setdefault(name, []).append(row)

    conflicts: list[CompatibilityConflict] = []
    for organizer in organizer_records:
        organizer_id = str(_read_field(organizer, organizer_id_field) or "")
        existing = existing_by_id.get(organizer_id)
        if existing is not None:
            changed_fields = tuple(
                report_field
                for report_field, organizer_fields, existing_fields in field_aliases
                if _comparable_value(_read_field(organizer, *organizer_fields))
                != _comparable_value(_read_field(existing, *existing_fields))
            )
            if changed_fields:
                conflicts.append(
                    CompatibilityConflict(
                        entity=entity,
                        organizer_id=organizer_id,
                        existing_id=str(_read_field(existing, id_field)),
                        fields=changed_fields,
                    )
                )
            continue

        organizer_name = _normalized_text(
            _read_field(organizer, *organizer_name_fields)
        )
        for existing_name_match in existing_by_name.get(organizer_name, []):
            existing_id = _read_field(existing_name_match, id_field)
            if existing_id is not None and str(existing_id) != organizer_id:
                conflicts.append(
                    CompatibilityConflict(
                        entity=entity,
                        organizer_id=organizer_id,
                        existing_id=str(existing_id),
                        fields=("name", "id"),
                    )
                )
    return tuple(conflicts)


def build_organizer_policy_mapping(
    pack: OrganizerPack,
    *,
    existing_categories: Sequence[Any],
    existing_departments: Sequence[Any],
    opt_in: bool = False,
) -> OrganizerPolicyMapping:
    """Map a judging-loader-authenticated pack in memory; no decisions are executed."""
    if os.getenv("JANSETU_EXECUTION_MODE", "").strip().upper() != "JUDGING_MODE":
        raise OrganizerPolicyMappingError(
            "Policy mapping requires JANSETU_EXECUTION_MODE=JUDGING_MODE."
        )
    if os.getenv("JUDGING_ORGANIZER_PACK_ENABLED", "").strip().lower() != "true":
        raise OrganizerPolicyMappingError(
            "Judging organizer policy mapping is disabled."
        )
    if opt_in is not True:
        raise OrganizerPolicyMappingError(
            "Policy mapping requires explicit opt-in."
        )
    if (
        not isinstance(pack, OrganizerPack)
        or not pack.approval_verified
        or not pack.judging_loader_verified
    ):
        raise OrganizerPolicyMappingError(
            "Policy mapping requires a pack produced by the judging-only loader."
        )
    approved_destinations = _validate_judging_baseline(
        existing_categories,
        existing_departments,
    )
    baseline_fingerprint = _baseline_fingerprint_sha256(
        existing_categories,
        existing_departments,
    )

    department_ids = [department.department_id for department in pack.departments]
    category_ids = [category.category_id for category in pack.categories]
    if len(set(department_ids)) != len(department_ids):
        raise OrganizerPolicyMappingError("Organizer department IDs are not unique.")
    if len(set(category_ids)) != len(category_ids):
        raise OrganizerPolicyMappingError("Organizer category IDs are not unique.")

    department_by_id = {row.department_id: row for row in pack.departments}
    department_validation = {
        row.department_id: _parse_jurisdiction(row)
        for row in pack.departments
    }
    destination_validation = {
        row.department_id: _destination_status(row, approved_destinations)
        for row in pack.departments
    }

    category_conflicts = _record_conflicts(
        "category",
        pack.categories,
        existing_categories,
        field_aliases=(
            ("category", ("category",), ("category",)),
            ("subcategory", ("subcategory",), ("subcategory",)),
            (
                "department_id",
                ("responsible_department_id",),
                ("department_id",),
            ),
            ("department", ("responsible_department",), ("department",)),
            ("sla_days", ("sla_days",), ("sla_days",)),
            ("sensitive", ("sensitive",), ("sensitive",)),
            (
                "identity_hiding_required",
                ("identity_hiding",),
                ("identity_hiding_required", "identity_hiding"),
            ),
            (
                "auto_resolution_allowed",
                ("auto_resolution_allowed",),
                ("auto_resolution_allowed",),
            ),
        ),
        id_field="category_id",
        organizer_id_field="category_id",
        name_fields=("category",),
        organizer_name_fields=("category",),
    )
    department_conflicts = _record_conflicts(
        "department",
        pack.departments,
        existing_departments,
        field_aliases=(
            ("department", ("department_name",), ("department", "department_name")),
            (
                "jurisdiction",
                ("jurisdiction_mapping",),
                ("jurisdiction",),
            ),
        ),
        id_field="department_id",
        organizer_id_field="department_id",
        name_fields=("department_name", "department"),
        organizer_name_fields=("department_name",),
    )
    conflicts = category_conflicts + department_conflicts
    conflicting_category_ids = {
        conflict.organizer_id
        for conflict in category_conflicts
    }
    conflicting_department_ids = {
        conflict.organizer_id
        for conflict in department_conflicts
    }
    category_counterpart_statuses = {
        row.category_id: _counterpart_status(
            row,
            existing_categories,
            organizer_id_field="category_id",
            existing_id_field="category_id",
            organizer_name_field="category",
            existing_name_fields=("category",),
        )
        for row in pack.categories
    }
    department_counterpart_statuses = {
        row.department_id: _counterpart_status(
            row,
            existing_departments,
            organizer_id_field="department_id",
            existing_id_field="department_id",
            organizer_name_field="department_name",
            existing_name_fields=("department", "department_name"),
        )
        for row in pack.departments
    }

    mapped_categories: list[OrganizerPolicyCategory] = []
    for category in pack.categories:
        department = department_by_id.get(category.responsible_department_id)
        if department is None:
            raise OrganizerPolicyMappingError(
                "Organizer category references an unknown department."
            )
        if _normalized_text(category.responsible_department) != _normalized_text(
            department.department_name
        ):
            raise OrganizerPolicyMappingError(
                "Organizer category department ID and name do not agree."
            )

        jurisdiction_status, jurisdiction_values = department_validation[
            department.department_id
        ]
        destination_status = destination_validation[department.department_id]
        reasons: list[str] = []
        if jurisdiction_status != "ORGANIZER_DATASET_MATCHED":
            reasons.append(f"JURISDICTION_{jurisdiction_status}")
        if destination_status != "SUPPORTED_SIMULATED_DESTINATION":
            reasons.append("UNSUPPORTED_DESTINATION")
        if category.sensitive:
            reasons.append("SENSITIVE_CATEGORY_REQUIRES_HUMAN_REVIEW")
        if category.identity_hiding:
            reasons.append("IDENTITY_HIDDEN_CATEGORY_REQUIRES_HUMAN_REVIEW")
        if category.category_id in conflicting_category_ids:
            reasons.append("BASELINE_CATEGORY_CONFLICT")
        if department.department_id in conflicting_department_ids:
            reasons.append("BASELINE_DEPARTMENT_CONFLICT")

        policy_record = CategoryMasterRecordInput(
            category_id=category.category_id,
            category=category.category,
            subcategory=category.subcategory or None,
            department_id=department.department_id,
            department=department.department_name,
            jurisdiction=list(jurisdiction_values) or None,
            sla_days=category.sla_days,
            sensitive=category.sensitive,
            identity_hiding_required=category.identity_hiding,
            auto_resolution_allowed=category.auto_resolution_allowed,
            default_officer=None,
        )
        mapped_categories.append(
            OrganizerPolicyCategory(
                policy_record=policy_record,
                source_default_assignee=category.default_assignee,
                source_default_priority=category.default_priority,
                source_policy_note=category.policy_note,
                jurisdiction_status=jurisdiction_status,
                destination_status=destination_status,
                category_counterpart_status=category_counterpart_statuses[
                    category.category_id
                ],
                category_compatibility_status=_compatibility_status(
                    category_counterpart_statuses[category.category_id],
                    category.category_id in conflicting_category_ids,
                ),
                department_counterpart_status=department_counterpart_statuses[
                    department.department_id
                ],
                department_compatibility_status=_compatibility_status(
                    department_counterpart_statuses[department.department_id],
                    department.department_id in conflicting_department_ids,
                ),
                routing_status=(
                    "HUMAN_REVIEW_REQUIRED" if reasons else "SIMULATED_ROUTE_VERIFIED"
                ),
                review_reasons=tuple(reasons),
            )
        )

    mapped_departments = tuple(
        OrganizerPolicyDepartment(
            policy_record=DepartmentDirectoryPolicyEntry(
                department_id=department.department_id,
                department=department.department_name,
                jurisdiction=list(
                    department_validation[department.department_id][1]
                )
                or None,
            ),
            jurisdiction_status=department_validation[department.department_id][0],
            destination_status=destination_validation[department.department_id],
            department_counterpart_status=department_counterpart_statuses[
                department.department_id
            ],
            department_compatibility_status=_compatibility_status(
                department_counterpart_statuses[department.department_id],
                department.department_id in conflicting_department_ids,
            ),
        )
        for department in pack.departments
    )

    referenced_department_ids = {
    category.responsible_department_id for category in pack.categories
    } | {
        record.department_id for record in pack.history
    }
    unused_department_ids = tuple(
        sorted(set(department_ids) - referenced_department_ids)
    )
    if tuple(sorted(pack.unused_department_ids)) != unused_department_ids:
        raise OrganizerPolicyMappingError(
            "Organizer pack unused-department report is inconsistent."
        )

    human_review_category_ids = tuple(
        sorted(
            category.policy_record.category_id
            for category in mapped_categories
            if category.routing_status == "HUMAN_REVIEW_REQUIRED"
        )
    )
    unsupported_destination_department_ids = tuple(
        sorted(
            department_id
            for department_id, status in destination_validation.items()
            if status != "SUPPORTED_SIMULATED_DESTINATION"
        )
    )
    report = OrganizerPolicyCompatibilityReport(
        organizer_category_count=len(pack.categories),
        organizer_department_count=len(pack.departments),
        existing_category_count=len(existing_categories),
        existing_department_count=len(existing_departments),
        unused_department_ids=unused_department_ids,
        conflicts=conflicts,
        human_review_category_ids=human_review_category_ids,
        unsupported_destination_department_ids=unsupported_destination_department_ids,
        jurisdiction_source=_JURISDICTION_SOURCE,
        baseline_fingerprint_sha256=baseline_fingerprint,
    )
    return _register_mapper_output(
        OrganizerPolicyMapping(
            categories=tuple(mapped_categories),
            departments=mapped_departments,
            report=report,
            dataset_id=pack.dataset_id,
            manifest_sha256=pack.manifest_sha256,
        )
    )
