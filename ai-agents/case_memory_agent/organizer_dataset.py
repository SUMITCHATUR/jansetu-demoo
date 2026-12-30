from __future__ import annotations

import csv
from dataclasses import dataclass, field, replace
from datetime import date
import hashlib
import io
import json
import os
from pathlib import Path
import re
from types import MappingProxyType
from typing import Any, Mapping


MANIFEST_FILENAME = "approval_manifest.json"
APPROVED_MANIFEST_SHA256 = (
    "fc35c5271fcb33e9d44909e4f986e6eb5bbf90f14afc1a3f9a60822d85be8d73"
)
APPROVAL_STATUS = "APPROVED_FOR_ISOLATED_DEMO_CASE_MEMORY"
DATASET_ID = "hackfusion4-organizer-pack"
EXPECTED_ROW_COUNTS = MappingProxyType(
    {
        "grievance_category_master.csv": 30,
        "department_directory.csv": 20,
        "mock_grievance_history.csv": 800,
    }
)

CATEGORY_HEADERS = (
    "category_id",
    "category",
    "subcategory",
    "responsible_department_id",
    "responsible_department",
    "default_assignee",
    "sla_days",
    "sensitive",
    "identity_hiding",
    "default_priority",
    "auto_resolution_allowed",
    "policy_note",
)
DEPARTMENT_HEADERS = (
    "department_id",
    "department_name",
    "service_scope",
    "jurisdiction_type",
    "jurisdiction_mapping",
    "contact_email_demo",
    "contact_channel",
    "mock_webhook_id",
    "is_real_contact",
    "notes",
)
HISTORY_HEADERS = (
    "grievance_id",
    "complaint_text",
    "category_id",
    "category",
    "subcategory",
    "department_id",
    "broad_location_taluka",
    "broad_location_locality",
    "submission_date",
    "resolution_date",
    "status",
    "resolution_text",
    "citizen_feedback",
    "priority",
    "sla_days",
    "sensitive",
    "identity_hiding",
    "resolution_actor",
    "ai_auto_closed",
    "data_origin",
)

_REQUIRED_FILES = frozenset(EXPECTED_ROW_COUNTS)
_SHA256_PATTERN = re.compile(r"^[0-9a-fA-F]{64}$")
_APPROVAL_PROOF = object()
# Internal call-path marker only; Python does not isolate it from in-process code.
_JUDGING_LOADER_PROOF = object()
_PACK_DIR = (
    Path(__file__).resolve().parents[2]
    / "datasets"
    / "organizer_pack"
)


class OrganizerDatasetError(ValueError):
    """Raised when the organizer pack is not explicitly approved or valid."""


class OrganizerDatasetOptInRequired(OrganizerDatasetError):
    """Raised unless the caller explicitly opts into the organizer pack."""


@dataclass(frozen=True)
class OrganizerCategory:
    category_id: str
    category: str
    subcategory: str
    responsible_department_id: str
    responsible_department: str
    default_assignee: str
    sla_days: int
    sensitive: bool
    identity_hiding: bool
    default_priority: str
    auto_resolution_allowed: bool
    policy_note: str


@dataclass(frozen=True)
class OrganizerDepartment:
    department_id: str
    department_name: str
    service_scope: str
    jurisdiction_type: str
    jurisdiction_mapping: str
    contact_email_demo: str
    contact_channel: str
    mock_webhook_id: str
    is_real_contact: bool
    notes: str


@dataclass(frozen=True)
class OrganizerHistoryRecord:
    grievance_id: str
    complaint_text: str
    category_id: str
    category: str
    subcategory: str
    department_id: str
    broad_location_taluka: str
    broad_location_locality: str
    submission_date: str
    resolution_date: str | None
    status: str
    resolution_text: str | None
    citizen_feedback: str | None
    priority: str
    sla_days: int
    sensitive: bool
    identity_hiding: bool
    resolution_actor: str
    ai_auto_closed: bool
    data_origin: str

    @property
    def is_protected(self) -> bool:
        return self.sensitive or self.identity_hiding


@dataclass(frozen=True)
class OrganizerPack:
    dataset_id: str
    version: str
    manifest_sha256: str
    file_sha256: Mapping[str, str]
    categories: tuple[OrganizerCategory, ...]
    departments: tuple[OrganizerDepartment, ...]
    history: tuple[OrganizerHistoryRecord, ...]
    categories_by_id: Mapping[str, OrganizerCategory]
    departments_by_id: Mapping[str, OrganizerDepartment]
    unused_department_ids: tuple[str, ...]
    _approval_proof: object = field(repr=False, compare=False)
    _judging_loader_proof: object | None = field(default=None, repr=False, compare=False)

    @property
    def approval_verified(self) -> bool:
        return self._approval_proof is _APPROVAL_PROOF

    @property
    def judging_loader_verified(self) -> bool:
        return self._judging_loader_proof is _JUDGING_LOADER_PROOF

    @property
    def protected_history_count(self) -> int:
        return sum(record.is_protected for record in self.history)


def _require_explicit_opt_in(opt_in: bool, execution_mode: str | None) -> None:
    if opt_in is not True:
        raise OrganizerDatasetOptInRequired(
            "Organizer dataset use requires explicit opt-in."
        )
    modes = (
        os.getenv("JANSETU_EXECUTION_MODE", ""),
        execution_mode or "",
    )
    if any(str(mode).strip().upper() == "JUDGING_MODE" for mode in modes):
        raise OrganizerDatasetError(
            "Organizer dataset access is prohibited in JUDGING_MODE."
        )


def _require_judging_organizer_opt_in(opt_in: bool) -> None:
    if os.getenv("JANSETU_EXECUTION_MODE", "").strip().upper() != "JUDGING_MODE":
        raise OrganizerDatasetError(
            "The judging organizer loader requires JANSETU_EXECUTION_MODE=JUDGING_MODE."
        )
    if os.getenv("JUDGING_ORGANIZER_PACK_ENABLED", "").strip().lower() != "true":
        raise OrganizerDatasetOptInRequired(
            "Judging organizer pack integration is disabled."
        )
    if opt_in is not True:
        raise OrganizerDatasetOptInRequired(
            "Judging organizer pack loading requires explicit opt-in."
        )


def load_approved_organizer_pack(*, opt_in: bool = False) -> OrganizerPack:
    """Load only the digest-pinned organizer pack; no database or vector store is used."""
    _require_explicit_opt_in(opt_in, execution_mode=None)
    try:
        manifest_bytes = (_PACK_DIR / MANIFEST_FILENAME).read_bytes()
        _verify_approved_manifest_bytes(manifest_bytes)
        file_bytes = {
            filename: (_PACK_DIR / filename).read_bytes()
            for filename in _REQUIRED_FILES
        }
    except (OSError, json.JSONDecodeError) as exc:
        raise OrganizerDatasetError(
            "The approved organizer pack or its manifest could not be read."
        ) from exc
    return parse_approved_organizer_pack(
        file_bytes,
        manifest_bytes,
        opt_in=True,
        execution_mode=os.getenv("JANSETU_EXECUTION_MODE", ""),
    )


def load_approved_organizer_pack_for_judging(
    *, opt_in: bool = False
) -> OrganizerPack:
    """Load the authenticated organizer pack for explicitly enabled judging use."""
    _require_judging_organizer_opt_in(opt_in)
    try:
        manifest_bytes = (_PACK_DIR / MANIFEST_FILENAME).read_bytes()
        _verify_approved_manifest_bytes(manifest_bytes)
        file_bytes = {
            filename: (_PACK_DIR / filename).read_bytes()
            for filename in _REQUIRED_FILES
        }
    except OSError as exc:
        raise OrganizerDatasetError(
            "The approved organizer pack or its manifest could not be read."
        ) from exc
    pack = _parse_organizer_pack_bytes(file_bytes, manifest_bytes)
    return replace(
        pack,
        _judging_loader_proof=_JUDGING_LOADER_PROOF,
    )


def parse_approved_organizer_pack(
    file_bytes: Mapping[str, bytes],
    manifest_bytes: bytes,
    *,
    opt_in: bool = False,
    execution_mode: str | None = None,
) -> OrganizerPack:
    """Validate supplied bytes entirely in memory and return immutable typed records."""
    _require_explicit_opt_in(opt_in, execution_mode)
    return _parse_organizer_pack_bytes(file_bytes, manifest_bytes)


def _parse_organizer_pack_bytes(
    file_bytes: Mapping[str, bytes],
    manifest_bytes: bytes,
) -> OrganizerPack:
    manifest = _approved_manifest_from_bytes(manifest_bytes)
    _validate_manifest(manifest, file_bytes)

    rows_by_file = {
        filename: _read_csv(file_bytes[filename], filename)
        for filename in EXPECTED_ROW_COUNTS
    }
    categories = tuple(
        _parse_category(row, index)
        for index, row in enumerate(
            rows_by_file["grievance_category_master.csv"], start=2
        )
    )
    departments = tuple(
        _parse_department(row, index)
        for index, row in enumerate(rows_by_file["department_directory.csv"], start=2)
    )
    history = tuple(
        _parse_history(row, index)
        for index, row in enumerate(rows_by_file["mock_grievance_history.csv"], start=2)
    )

    categories_by_id = _unique_index(
        categories, lambda row: row.category_id, "category_id"
    )
    departments_by_id = _unique_index(
        departments, lambda row: row.department_id, "department_id"
    )
    _validate_relationships(categories, departments_by_id, history, categories_by_id)
    referenced_department_ids = {
        category.responsible_department_id for category in categories
    } | {record.department_id for record in history}
    unused_department_ids = tuple(
        department.department_id
        for department in departments
        if department.department_id not in referenced_department_ids
    )

    hashes = {
        filename: str(manifest["files"][filename]["sha256"]).lower()
        for filename in EXPECTED_ROW_COUNTS
    }
    return OrganizerPack(
        dataset_id=DATASET_ID,
        version=str(manifest["version"]),
        manifest_sha256=hashlib.sha256(manifest_bytes).hexdigest(),
        file_sha256=MappingProxyType(hashes),
        categories=categories,
        departments=departments,
        history=history,
        categories_by_id=MappingProxyType(categories_by_id),
        departments_by_id=MappingProxyType(departments_by_id),
        unused_department_ids=unused_department_ids,
        _approval_proof=_APPROVAL_PROOF,
    )


def _verify_approved_manifest_bytes(manifest_bytes: bytes) -> None:
    if not isinstance(manifest_bytes, bytes):
        raise OrganizerDatasetError("The approved manifest must be supplied as exact bytes.")
    actual_hash = hashlib.sha256(manifest_bytes).hexdigest()
    if actual_hash.casefold() != APPROVED_MANIFEST_SHA256:
        raise OrganizerDatasetError(
            "The approval manifest SHA-256 does not match the code-pinned digest."
        )


def _approved_manifest_from_bytes(manifest_bytes: bytes) -> Mapping[str, Any]:
    _verify_approved_manifest_bytes(manifest_bytes)
    try:
        manifest = json.loads(manifest_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OrganizerDatasetError("The approved manifest is not valid UTF-8 JSON.") from exc
    if not isinstance(manifest, Mapping):
        raise OrganizerDatasetError("The approved manifest must be a JSON object.")
    return manifest


def _validate_manifest(
    manifest: Mapping[str, Any], file_bytes: Mapping[str, bytes]
) -> None:
    if manifest.get("dataset_id") != DATASET_ID:
        raise OrganizerDatasetError("The organizer manifest dataset ID is not approved.")
    if manifest.get("approval_status") != APPROVAL_STATUS:
        raise OrganizerDatasetError("The organizer manifest is not explicitly approved.")
    if manifest.get("classification") != "SYNTHETIC_DEMO":
        raise OrganizerDatasetError("The organizer pack must be classified SYNTHETIC_DEMO.")
    if manifest.get("allow_judging_mode") is not False:
        raise OrganizerDatasetError("The organizer manifest must prohibit JUDGING_MODE.")
    version = manifest.get("version")
    if not isinstance(version, str) or not version.strip():
        raise OrganizerDatasetError("The organizer manifest version is missing.")
    manifest_files = manifest.get("files")
    if not isinstance(manifest_files, Mapping) or set(manifest_files) != _REQUIRED_FILES:
        raise OrganizerDatasetError("The organizer manifest file list is invalid.")
    if set(file_bytes) != _REQUIRED_FILES:
        raise OrganizerDatasetError("The supplied organizer pack file list is invalid.")

    for filename, expected_count in EXPECTED_ROW_COUNTS.items():
        entry = manifest_files[filename]
        if not isinstance(entry, Mapping):
            raise OrganizerDatasetError(f"Manifest entry is invalid for {filename}.")
        if type(entry.get("row_count")) is not int or entry["row_count"] != expected_count:
            raise OrganizerDatasetError(
                f"Manifest row count is not approved for {filename}."
            )
        expected_hash = entry.get("sha256")
        if not isinstance(expected_hash, str) or not _SHA256_PATTERN.fullmatch(expected_hash):
            raise OrganizerDatasetError(f"Manifest SHA-256 is invalid for {filename}.")
        payload = file_bytes[filename]
        if not isinstance(payload, bytes):
            raise OrganizerDatasetError(f"Organizer file content must be bytes: {filename}.")
        actual_hash = hashlib.sha256(payload).hexdigest()
        if actual_hash.casefold() != expected_hash.casefold():
            raise OrganizerDatasetError(f"SHA-256 verification failed for {filename}.")


def _read_csv(payload: bytes, filename: str) -> list[dict[str, str]]:
    expected_headers = {
        "grievance_category_master.csv": CATEGORY_HEADERS,
        "department_directory.csv": DEPARTMENT_HEADERS,
        "mock_grievance_history.csv": HISTORY_HEADERS,
    }[filename]
    try:
        text = payload.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text, newline=""))
        if tuple(reader.fieldnames or ()) != expected_headers:
            raise OrganizerDatasetError(f"CSV schema mismatch for {filename}.")
        rows: list[dict[str, str]] = []
        for line_number, row in enumerate(reader, start=2):
            if None in row or any(value is None for value in row.values()):
                raise OrganizerDatasetError(
                    f"Malformed CSV row {line_number} in {filename}."
                )
            rows.append({key: value.strip() for key, value in row.items()})
    except (UnicodeDecodeError, csv.Error) as exc:
        raise OrganizerDatasetError(f"Could not parse {filename} as UTF-8 CSV.") from exc

    expected_count = EXPECTED_ROW_COUNTS[filename]
    if len(rows) != expected_count:
        raise OrganizerDatasetError(
            f"Unexpected row count for {filename}: expected {expected_count}, got {len(rows)}."
        )
    return rows


def _required(row: Mapping[str, str], field: str, row_number: int) -> str:
    value = row[field].strip()
    if not value:
        raise OrganizerDatasetError(f"Missing {field} at CSV row {row_number}.")
    return value


def _optional(row: Mapping[str, str], field: str) -> str | None:
    value = row[field].strip()
    return value or None


def _boolean(row: Mapping[str, str], field: str, row_number: int) -> bool:
    value = row[field].strip().casefold()
    if value == "true":
        return True
    if value == "false":
        return False
    raise OrganizerDatasetError(
        f"Invalid boolean value for {field} at CSV row {row_number}."
    )


def _positive_int(row: Mapping[str, str], field: str, row_number: int) -> int:
    value = row[field].strip()
    try:
        parsed = int(value)
    except ValueError as exc:
        raise OrganizerDatasetError(
            f"Invalid integer value for {field} at CSV row {row_number}."
        ) from exc
    if str(parsed) != value or parsed <= 0 or parsed > 365:
        raise OrganizerDatasetError(
            f"Out-of-range value for {field} at CSV row {row_number}."
        )
    return parsed


def _iso_date(
    row: Mapping[str, str], field: str, row_number: int, *, optional: bool = False
) -> str | None:
    value = row[field].strip()
    if not value and optional:
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise OrganizerDatasetError(
            f"Invalid ISO date for {field} at CSV row {row_number}."
        ) from exc
    if parsed.isoformat() != value:
        raise OrganizerDatasetError(
            f"Invalid ISO date for {field} at CSV row {row_number}."
        )
    return value


def _parse_category(row: Mapping[str, str], row_number: int) -> OrganizerCategory:
    sensitive = _boolean(row, "sensitive", row_number)
    identity_hiding = _boolean(row, "identity_hiding", row_number)
    auto_resolution_allowed = _boolean(row, "auto_resolution_allowed", row_number)
    if (sensitive or identity_hiding) and auto_resolution_allowed:
        raise OrganizerDatasetError(
            f"Protected category allows auto-resolution at CSV row {row_number}."
        )
    return OrganizerCategory(
        category_id=_required(row, "category_id", row_number),
        category=_required(row, "category", row_number),
        subcategory=_required(row, "subcategory", row_number),
        responsible_department_id=_required(
            row, "responsible_department_id", row_number
        ),
        responsible_department=_required(row, "responsible_department", row_number),
        default_assignee=_required(row, "default_assignee", row_number),
        sla_days=_positive_int(row, "sla_days", row_number),
        sensitive=sensitive,
        identity_hiding=identity_hiding,
        default_priority=_required(row, "default_priority", row_number),
        auto_resolution_allowed=auto_resolution_allowed,
        policy_note=_required(row, "policy_note", row_number),
    )


def _parse_department(row: Mapping[str, str], row_number: int) -> OrganizerDepartment:
    is_real_contact = _boolean(row, "is_real_contact", row_number)
    if is_real_contact:
        raise OrganizerDatasetError(
            f"Real contacts are not permitted in organizer pack row {row_number}."
        )
    return OrganizerDepartment(
        department_id=_required(row, "department_id", row_number),
        department_name=_required(row, "department_name", row_number),
        service_scope=_required(row, "service_scope", row_number),
        jurisdiction_type=_required(row, "jurisdiction_type", row_number),
        jurisdiction_mapping=_required(row, "jurisdiction_mapping", row_number),
        contact_email_demo=_required(row, "contact_email_demo", row_number),
        contact_channel=_required(row, "contact_channel", row_number),
        mock_webhook_id=_required(row, "mock_webhook_id", row_number),
        is_real_contact=is_real_contact,
        notes=_required(row, "notes", row_number),
    )


def _parse_history(row: Mapping[str, str], row_number: int) -> OrganizerHistoryRecord:
    sensitive = _boolean(row, "sensitive", row_number)
    identity_hiding = _boolean(row, "identity_hiding", row_number)
    ai_auto_closed = _boolean(row, "ai_auto_closed", row_number)
    data_origin = _required(row, "data_origin", row_number)
    if data_origin != "SYNTHETIC_DEMO":
        raise OrganizerDatasetError(
            f"Unexpected data origin at CSV row {row_number}."
        )
    if (sensitive or identity_hiding) and ai_auto_closed:
        raise OrganizerDatasetError(
            f"Protected history record was AI-auto-closed at CSV row {row_number}."
        )

    submission_date = _iso_date(row, "submission_date", row_number)
    resolution_date = _iso_date(
        row, "resolution_date", row_number, optional=True
    )
    if resolution_date and submission_date and resolution_date < submission_date:
        raise OrganizerDatasetError(
            f"Resolution precedes submission at CSV row {row_number}."
        )

    return OrganizerHistoryRecord(
        grievance_id=_required(row, "grievance_id", row_number),
        complaint_text=_required(row, "complaint_text", row_number),
        category_id=_required(row, "category_id", row_number),
        category=_required(row, "category", row_number),
        subcategory=_required(row, "subcategory", row_number),
        department_id=_required(row, "department_id", row_number),
        broad_location_taluka=_required(
            row, "broad_location_taluka", row_number
        ),
        broad_location_locality=_required(
            row, "broad_location_locality", row_number
        ),
        submission_date=submission_date or "",
        resolution_date=resolution_date,
        status=_required(row, "status", row_number),
        resolution_text=_optional(row, "resolution_text"),
        citizen_feedback=_optional(row, "citizen_feedback"),
        priority=_required(row, "priority", row_number),
        sla_days=_positive_int(row, "sla_days", row_number),
        sensitive=sensitive,
        identity_hiding=identity_hiding,
        resolution_actor=_required(row, "resolution_actor", row_number),
        ai_auto_closed=ai_auto_closed,
        data_origin=data_origin,
    )


def _unique_index(
    records: tuple[Any, ...], key_fn: Any, field: str
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    seen_folded: set[str] = set()
    for record in records:
        key = key_fn(record)
        folded = key.casefold()
        if folded in seen_folded:
            raise OrganizerDatasetError(f"Duplicate {field}: {key}.")
        seen_folded.add(folded)
        result[key] = record
    return result


def _validate_relationships(
    categories: tuple[OrganizerCategory, ...],
    departments_by_id: Mapping[str, OrganizerDepartment],
    history: tuple[OrganizerHistoryRecord, ...],
    categories_by_id: Mapping[str, OrganizerCategory],
) -> None:
    for category in categories:
        department = departments_by_id.get(category.responsible_department_id)
        if department is None:
            raise OrganizerDatasetError(
                f"Category {category.category_id} references an unknown department."
            )
        if category.responsible_department != department.department_name:
            raise OrganizerDatasetError(
                f"Category {category.category_id} department name does not match its ID."
            )

    _unique_index(history, lambda row: row.grievance_id, "grievance_id")
    for record in history:
        category = categories_by_id.get(record.category_id)
        department = departments_by_id.get(record.department_id)
        if category is None:
            raise OrganizerDatasetError(
                f"History {record.grievance_id} references an unknown category."
            )
        if department is None:
            raise OrganizerDatasetError(
                f"History {record.grievance_id} references an unknown department."
            )
        if record.department_id != category.responsible_department_id:
            raise OrganizerDatasetError(
                f"History {record.grievance_id} department does not match its category."
            )
        if (
            record.category != category.category
            or record.subcategory != category.subcategory
            or record.sla_days != category.sla_days
            or record.sensitive != category.sensitive
            or record.identity_hiding != category.identity_hiding
        ):
            raise OrganizerDatasetError(
                f"History {record.grievance_id} policy fields do not match its category."
            )
