"""Versioned four-file policy snapshot importer and atomic activation.

Extension 01 Phase 2. This module is separate from the legacy
``policy_agent.importer`` single-file path and never modifies it.

A policy snapshot consists of exactly four canonical CSV files:

- ``grievance_category_master.csv``
- ``department_directory.csv``
- ``local_rules.csv``
- ``fields.csv``

``policy_cases.csv`` is evaluation data, never policy configuration, and is
rejected. All four files are parsed and validated before any database write;
activation is staged through ``policy_registry`` so a failure anywhere rolls
back the complete operation and leaves the previously active version active.

V1 baseline compatibility
-------------------------
The organizer V1 pack documents only ``grievance_category_master.csv`` and
``department_directory.csv``. ``local_rules.csv`` and ``fields.csv`` did not
exist for V1: the master defaults applied to every jurisdiction and intake
used the fixed form fields. ``build_v1_baseline_files`` therefore pairs the
two documented V1 files with header-only rule/field files, which faithfully
represent "no local overrides" and "no dynamic intake fields" without
inventing or fabricating V1 data rows.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from policy_registry import (
    POLICY_SNAPSHOT_FILES,
    PolicyActivationHistory,
    PolicyRegistryError,
    PolicyVersionConflictError,
    activate_policy_version,
    get_active_policy,
    register_snapshot,
)


# ---------------------------------------------------------------------------
# Schema contracts
# ---------------------------------------------------------------------------

CATEGORY_REQUIRED_COLUMNS = frozenset(
    {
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
    }
)
# Present in V2+ snapshots; absent in the V1 baseline.
CATEGORY_OPTIONAL_COLUMNS = frozenset(
    {"required_fields", "evidence_mode", "escalation_hours"}
)

DIRECTORY_REQUIRED_COLUMNS = frozenset(
    {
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
    }
)

LOCAL_RULE_REQUIRED_COLUMNS = frozenset(
    {"category_id", "taluka", "department_id", "sla_days", "require_review"}
)

FIELD_REQUIRED_COLUMNS = frozenset({"field_id", "prompt", "type", "constraint"})

VALID_FIELD_TYPES = frozenset({"text", "integer", "boolean", "enum"})
VALID_PRIORITIES = frozenset({"LOW", "MEDIUM", "HIGH", "CRITICAL"})
VALID_EVIDENCE_MODES = frozenset({"before_after", "officer_note"})
VALID_BOOLEANS = frozenset({"true", "false", "1", "0", "yes", "no"})

_INT_RANGE_RE = re.compile(r"^(\d+)\.\.(\d+)$")
_ESCALATION_RE = re.compile(r"^(\d+)\|(\d+)$")
_VERSION_RE = re.compile(r"^V(\d+)$")

# Header-only stand-ins for the two files the documented V1 pack does not have.
V1_LOCAL_RULES_HEADER = "category_id,taluka,department_id,sla_days,require_review"
V1_FIELDS_HEADER = "field_id,prompt,type,constraint"


# ---------------------------------------------------------------------------
# Validation report
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SnapshotIssue:
    """A single row-level validation problem. Never contains citizen data."""

    file: str
    row: int
    column: str
    code: str
    message: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "file": self.file,
            "row": self.row,
            "column": self.column,
            "code": self.code,
            "message": self.message,
        }


@dataclass
class SnapshotValidationReport:
    valid: bool
    issues: list[SnapshotIssue] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "issue_count": len(self.issues),
            "issues": [issue.as_dict() for issue in self.issues],
        }


class SnapshotValidationError(PolicyRegistryError):
    """Raised when a snapshot fails validation; carries the full report."""

    def __init__(self, report: SnapshotValidationReport) -> None:
        super().__init__(
            f"Policy snapshot validation failed with {len(report.issues)} issue(s)."
        )
        self.report = report


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------


def _parse_csv(name: str, text: str) -> tuple[list[str], list[dict[str, str]], list[SnapshotIssue]]:
    issues: list[SnapshotIssue] = []
    try:
        reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
        if reader.fieldnames is None:
            issues.append(
                SnapshotIssue(name, 0, "", "MISSING_HEADER", "CSV has no header row.")
            )
            return [], [], issues
        fieldnames = [f.strip() for f in reader.fieldnames]
        rows: list[dict[str, str]] = []
        for line_no, raw in enumerate(reader, start=2):
            if None in raw:  # more cells than headers -> malformed row
                issues.append(
                    SnapshotIssue(
                        name,
                        line_no,
                        "",
                        "MALFORMED_ROW",
                        "Row has more values than the header defines.",
                    )
                )
                continue
            rows.append({key: (value or "") for key, value in raw.items()})
    except csv.Error as exc:
        issues.append(
            SnapshotIssue(name, 0, "", "MALFORMED_CSV", f"CSV parse error: {exc}")
        )
        return [], [], issues
    return fieldnames, rows, issues


def _cell(row: dict[str, str], column: str) -> str:
    return (row.get(column) or "").strip()


def _is_bool(value: str) -> bool:
    return value.strip().lower() in VALID_BOOLEANS


def _is_positive_int(value: str) -> bool:
    try:
        return int(value.strip()) > 0
    except (ValueError, TypeError):
        return False


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def validate_snapshot(files: dict[str, Any]) -> SnapshotValidationReport:
    """Validate all four policy files together. Pure; performs no DB writes."""
    issues: list[SnapshotIssue] = []

    if not isinstance(files, dict):
        return SnapshotValidationReport(
            valid=False,
            issues=[
                SnapshotIssue(
                    "", 0, "", "INVALID_INPUT", "Snapshot files must be a mapping."
                )
            ],
        )

    unexpected = sorted(set(files) - set(POLICY_SNAPSHOT_FILES))
    if unexpected:
        for name in unexpected:
            issues.append(
                SnapshotIssue(
                    name,
                    0,
                    "",
                    "UNSUPPORTED_FILE",
                    "Not a policy configuration file; policy_cases.csv is "
                    "evaluation data and must never be imported as policy.",
                )
            )

    parsed: dict[str, tuple[list[str], list[dict[str, str]]]] = {}
    for name in POLICY_SNAPSHOT_FILES:
        content = files.get(name)
        if content is None:
            issues.append(
                SnapshotIssue(name, 0, "", "MISSING_FILE", "Required policy file is missing.")
            )
            continue
        if not isinstance(content, str) or not content.strip():
            issues.append(
                SnapshotIssue(name, 0, "", "EMPTY_FILE", "Policy file is empty.")
            )
            continue
        fieldnames, rows, parse_issues = _parse_csv(name, content)
        issues.extend(parse_issues)
        if fieldnames:
            parsed[name] = (fieldnames, rows)

    if issues and not parsed:
        return SnapshotValidationReport(valid=False, issues=issues)

    # ---- fields.csv -------------------------------------------------------
    field_ids: set[str] = set()
    if "fields.csv" in parsed:
        fieldnames, rows = parsed["fields.csv"]
        missing_cols = FIELD_REQUIRED_COLUMNS - set(fieldnames)
        for col in sorted(missing_cols):
            issues.append(
                SnapshotIssue(
                    "fields.csv", 0, col, "MISSING_COLUMN", "Required column is absent."
                )
            )
        seen_fields: set[str] = set()
        for idx, row in enumerate(rows, start=2):
            fid = _cell(row, "field_id")
            ftype = _cell(row, "type").lower()
            constraint = _cell(row, "constraint")
            if not fid:
                issues.append(SnapshotIssue("fields.csv", idx, "field_id", "EMPTY_KEY", "field_id is required."))
            elif fid in seen_fields:
                issues.append(SnapshotIssue("fields.csv", idx, "field_id", "DUPLICATE_KEY", "Duplicate field_id."))
            else:
                seen_fields.add(fid)
                field_ids.add(fid)
            if not _cell(row, "prompt"):
                issues.append(SnapshotIssue("fields.csv", idx, "prompt", "EMPTY_VALUE", "prompt is required."))
            if ftype not in VALID_FIELD_TYPES:
                issues.append(SnapshotIssue("fields.csv", idx, "type", "INVALID_TYPE", "Field type must be text, integer, boolean or enum."))
                continue
            if ftype in ("text", "boolean"):
                if constraint:
                    issues.append(SnapshotIssue("fields.csv", idx, "constraint", "INVALID_CONSTRAINT", f"{ftype} fields must not declare a constraint."))
            elif ftype == "integer":
                match = _INT_RANGE_RE.match(constraint)
                if not match:
                    issues.append(SnapshotIssue("fields.csv", idx, "constraint", "INVALID_CONSTRAINT", "integer constraint must be 'min..max'."))
                else:
                    low, high = int(match.group(1)), int(match.group(2))
                    if not (1 <= low <= high):
                        issues.append(SnapshotIssue("fields.csv", idx, "constraint", "INVALID_RANGE", "integer range must satisfy 1 <= min <= max."))
            elif ftype == "enum":
                options = [o.strip() for o in constraint.split("|")]
                if not constraint or any(not o for o in options):
                    issues.append(SnapshotIssue("fields.csv", idx, "constraint", "INVALID_ENUM", "enum constraint must list non-empty options."))
                elif len(set(options)) != len(options):
                    issues.append(SnapshotIssue("fields.csv", idx, "constraint", "DUPLICATE_ENUM", "enum options must be unique."))

    # ---- department_directory.csv ----------------------------------------
    department_ids: set[str] = set()
    if "department_directory.csv" in parsed:
        fieldnames, rows = parsed["department_directory.csv"]
        missing_cols = DIRECTORY_REQUIRED_COLUMNS - set(fieldnames)
        for col in sorted(missing_cols):
            issues.append(
                SnapshotIssue(
                    "department_directory.csv", 0, col, "MISSING_COLUMN", "Required column is absent."
                )
            )
        seen_depts: set[str] = set()
        for idx, row in enumerate(rows, start=2):
            did = _cell(row, "department_id")
            if not did:
                issues.append(SnapshotIssue("department_directory.csv", idx, "department_id", "EMPTY_KEY", "department_id is required."))
            elif did in seen_depts:
                issues.append(SnapshotIssue("department_directory.csv", idx, "department_id", "DUPLICATE_KEY", "Duplicate department_id."))
            else:
                seen_depts.add(did)
                department_ids.add(did)
            if not _cell(row, "department_name"):
                issues.append(SnapshotIssue("department_directory.csv", idx, "department_name", "EMPTY_VALUE", "department_name is required."))
            if not _cell(row, "jurisdiction_type"):
                issues.append(SnapshotIssue("department_directory.csv", idx, "jurisdiction_type", "EMPTY_VALUE", "jurisdiction_type is required."))
            if not _cell(row, "jurisdiction_mapping"):
                issues.append(SnapshotIssue("department_directory.csv", idx, "jurisdiction_mapping", "EMPTY_VALUE", "jurisdiction_mapping is required."))
            real_flag = _cell(row, "is_real_contact")
            if real_flag:
                if not _is_bool(real_flag):
                    issues.append(SnapshotIssue("department_directory.csv", idx, "is_real_contact", "INVALID_BOOLEAN", "is_real_contact must be a boolean value."))
                elif real_flag.strip().lower() in {"true", "1", "yes"}:
                    issues.append(SnapshotIssue("department_directory.csv", idx, "is_real_contact", "REAL_CONTACT", "Demo directory entries must not be flagged as real contacts."))

    # ---- grievance_category_master.csv ------------------------------------
    category_ids: set[str] = set()
    category_rows: list[dict[str, str]] = []
    if "grievance_category_master.csv" in parsed:
        fieldnames, rows = parsed["grievance_category_master.csv"]
        missing_cols = CATEGORY_REQUIRED_COLUMNS - set(fieldnames)
        for col in sorted(missing_cols):
            issues.append(
                SnapshotIssue(
                    "grievance_category_master.csv", 0, col, "MISSING_COLUMN", "Required column is absent."
                )
            )
        seen_cats: set[str] = set()
        for idx, row in enumerate(rows, start=2):
            category_rows.append(row)
            cid = _cell(row, "category_id")
            if not cid:
                issues.append(SnapshotIssue("grievance_category_master.csv", idx, "category_id", "EMPTY_KEY", "category_id is required."))
            elif cid in seen_cats:
                issues.append(SnapshotIssue("grievance_category_master.csv", idx, "category_id", "DUPLICATE_KEY", "Duplicate category_id."))
            else:
                seen_cats.add(cid)
                category_ids.add(cid)
            dept = _cell(row, "responsible_department_id")
            if dept and department_ids and dept not in department_ids:
                issues.append(SnapshotIssue("grievance_category_master.csv", idx, "responsible_department_id", "UNKNOWN_DEPARTMENT", "responsible_department_id does not exist in department_directory.csv."))
            if not _is_positive_int(_cell(row, "sla_days")):
                issues.append(SnapshotIssue("grievance_category_master.csv", idx, "sla_days", "INVALID_SLA", "sla_days must be a positive integer."))
            for bool_col in ("sensitive", "identity_hiding", "auto_resolution_allowed"):
                if not _is_bool(_cell(row, bool_col)):
                    issues.append(SnapshotIssue("grievance_category_master.csv", idx, bool_col, "INVALID_BOOLEAN", f"{bool_col} must be a boolean value."))
            sensitive = _cell(row, "sensitive").lower() in {"true", "1", "yes"}
            identity = _cell(row, "identity_hiding").lower() in {"true", "1", "yes"}
            auto_resolve = _cell(row, "auto_resolution_allowed").lower() in {"true", "1", "yes"}
            if (sensitive or identity) and auto_resolve:
                issues.append(SnapshotIssue("grievance_category_master.csv", idx, "auto_resolution_allowed", "UNSAFE_CLOSURE", "Protected categories must never allow auto-resolution."))
            priority = _cell(row, "default_priority").upper()
            if priority and priority not in VALID_PRIORITIES:
                issues.append(SnapshotIssue("grievance_category_master.csv", idx, "default_priority", "INVALID_PRIORITY", "default_priority must be LOW, MEDIUM, HIGH or CRITICAL."))
            if "required_fields" in fieldnames:
                for ref in [f.strip() for f in _cell(row, "required_fields").split("|") if f.strip()]:
                    if field_ids and ref not in field_ids:
                        issues.append(SnapshotIssue("grievance_category_master.csv", idx, "required_fields", "UNKNOWN_FIELD", "required_fields references a field_id missing from fields.csv."))
            if "evidence_mode" in fieldnames:
                mode = _cell(row, "evidence_mode")
                if mode and mode not in VALID_EVIDENCE_MODES:
                    issues.append(SnapshotIssue("grievance_category_master.csv", idx, "evidence_mode", "INVALID_EVIDENCE_MODE", "evidence_mode must be before_after or officer_note."))
            if "escalation_hours" in fieldnames:
                hours = _cell(row, "escalation_hours")
                if hours:
                    match = _ESCALATION_RE.match(hours)
                    if not match or int(match.group(1)) <= 0 or int(match.group(2)) <= 0:
                        issues.append(SnapshotIssue("grievance_category_master.csv", idx, "escalation_hours", "INVALID_ESCALATION", "escalation_hours must be two positive integers separated by '|'."))

    # ---- local_rules.csv ----------------------------------------------------
    if "local_rules.csv" in parsed:
        fieldnames, rows = parsed["local_rules.csv"]
        missing_cols = LOCAL_RULE_REQUIRED_COLUMNS - set(fieldnames)
        for col in sorted(missing_cols):
            issues.append(
                SnapshotIssue(
                    "local_rules.csv", 0, col, "MISSING_COLUMN", "Required column is absent."
                )
            )
        seen_pairs: set[tuple[str, str]] = set()
        for idx, row in enumerate(rows, start=2):
            cid = _cell(row, "category_id")
            taluka = _cell(row, "taluka")
            dept = _cell(row, "department_id")
            pair = (cid, taluka)
            if cid and taluka:
                if pair in seen_pairs:
                    issues.append(SnapshotIssue("local_rules.csv", idx, "category_id", "DUPLICATE_KEY", "Duplicate (category_id, taluka) pair."))
                else:
                    seen_pairs.add(pair)
            elif not cid or not taluka:
                issues.append(SnapshotIssue("local_rules.csv", idx, "category_id", "EMPTY_KEY", "category_id and taluka are required."))
            if cid and category_ids and cid not in category_ids:
                issues.append(SnapshotIssue("local_rules.csv", idx, "category_id", "UNKNOWN_CATEGORY", "category_id does not exist in grievance_category_master.csv."))
            if dept and department_ids and dept not in department_ids:
                issues.append(SnapshotIssue("local_rules.csv", idx, "department_id", "UNKNOWN_DEPARTMENT", "department_id does not exist in department_directory.csv."))
            if not _is_positive_int(_cell(row, "sla_days")):
                issues.append(SnapshotIssue("local_rules.csv", idx, "sla_days", "INVALID_SLA", "sla_days must be a positive integer."))
            if not _is_bool(_cell(row, "require_review")):
                issues.append(SnapshotIssue("local_rules.csv", idx, "require_review", "INVALID_BOOLEAN", "require_review must be a boolean value."))

    return SnapshotValidationReport(valid=not issues, issues=issues)


# ---------------------------------------------------------------------------
# V1 baseline compatibility
# ---------------------------------------------------------------------------


def build_v1_baseline_files(
    category_master_text: str,
    department_directory_text: str,
) -> dict[str, str]:
    """Construct the V1 four-file snapshot from documented V1 data only.

    The organizer V1 pack documents only the category master and department
    directory. V1 had no local-rule overrides and no dynamic intake fields,
    so header-only stand-ins are used; no V1 data rows are invented.
    """
    return {
        "grievance_category_master.csv": category_master_text,
        "department_directory.csv": department_directory_text,
        "local_rules.csv": V1_LOCAL_RULES_HEADER + "\n",
        "fields.csv": V1_FIELDS_HEADER + "\n",
    }


# ---------------------------------------------------------------------------
# Atomic staged activation
# ---------------------------------------------------------------------------


def _version_number(version: str) -> int | None:
    match = _VERSION_RE.match(version.strip().upper())
    return int(match.group(1)) if match else None


def expected_next_version(active_version: str | None) -> str:
    """Return the only version allowed to activate next (no skipping)."""
    if active_version is None:
        return "V1"
    number = _version_number(active_version)
    if number is None:
        raise PolicyRegistryError(
            f"Active policy version '{active_version}' is not a valid V-series version."
        )
    return f"V{number + 1}"


def _find_activation_by_key(
    db: Session, idempotency_key: str
) -> PolicyActivationHistory | None:
    return (
        db.query(PolicyActivationHistory)
        .filter(PolicyActivationHistory.idempotency_key == idempotency_key.strip())
        .one_or_none()
    )


def activate_snapshot(
    db: Session,
    *,
    version: str,
    files: dict[str, Any],
    activated_by: str,
    idempotency_key: str,
) -> PolicyActivationHistory:
    """Validate, register and activate a complete snapshot atomically.

    Ordering guarantees:
    1. Idempotency replay is resolved first so a repeated activation never
       creates a second record and never re-validates stale input.
    2. Full four-file validation runs before any database write.
    3. Sequential versioning is enforced (V1 -> V2 -> V3 -> V4; no skipping).
    4. Snapshot registration and activation happen in one transaction; any
       failure rolls back so the previous active version is preserved.
    """
    normalized_version = version.strip().upper()
    key = (idempotency_key or "").strip()
    if not key:
        raise PolicyRegistryError("idempotency_key is required.")

    existing = _find_activation_by_key(db, key)
    if existing is not None:
        if existing.version != normalized_version:
            raise PolicyVersionConflictError(
                "Idempotency key was already used for a different policy version."
            )
        return existing

    report = validate_snapshot(files)
    if not report.valid:
        raise SnapshotValidationError(report)

    active = get_active_policy(db)
    active_version = active[0].active_version if active else None
    expected = expected_next_version(active_version)
    if normalized_version != expected:
        raise PolicyRegistryError(
            f"Version skipping is not allowed: expected next policy version "
            f"'{expected}' but got '{normalized_version}'."
        )

    try:
        register_snapshot(
            db,
            version=normalized_version,
            files=files,
            created_by=activated_by,
        )
        history = activate_policy_version(
            db,
            version=normalized_version,
            activated_by=activated_by,
            idempotency_key=key,
        )
        db.flush()
    except Exception:
        db.rollback()
        raise
    return history


def get_active_snapshot(db: Session) -> dict[str, Any] | None:
    """Return active version metadata plus snapshot manifest for API use."""
    active = get_active_policy(db)
    if active is None:
        return None
    pointer, snapshot = active
    return {
        "version": snapshot.version,
        "manifest_sha256": snapshot.manifest_sha256,
        "activated_at": pointer.activated_at,
        "activated_by": pointer.activated_by,
        "snapshot_created_at": snapshot.created_at,
        "snapshot_created_by": snapshot.created_by,
    }


def activation_history_payload(db: Session) -> list[dict[str, Any]]:
    from policy_registry import list_activation_history

    return [
        {
            "version": row.version,
            "previous_version": row.previous_version,
            "activated_at": row.activated_at,
            "activated_by": row.activated_by,
            "idempotency_key": row.idempotency_key,
            "snapshot_id": row.snapshot_id,
        }
        for row in list_activation_history(db)
    ]
