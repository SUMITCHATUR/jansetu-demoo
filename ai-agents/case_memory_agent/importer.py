import csv
from datetime import date
from io import StringIO
import json
import re
from typing import Any

from pydantic import ValidationError

from .schemas import (
    HistoricalDatasetImportRequest,
    HistoricalGrievanceRecordInput,
    HistoricalValidationErrorItem,
    HistoricalValidationReport,
)


CANONICAL_FIELDS = (
    "source_grievance_id",
    "complaint_text",
    "category",
    "subcategory",
    "department",
    "location",
    "submission_date",
    "resolution_date",
    "status",
    "resolution",
    "sensitive",
    "dataset_reference",
    "language",
)

# Common aliases so CSV/JSON exports from various portals map cleanly even without manual field_mapping
DEFAULT_ALIASES: dict[str, tuple[str, ...]] = {
    "source_grievance_id": ("grievance_id", "case_id", "id", "complaint_id", "ticket_id"),
    "complaint_text": ("complaint_details", "description", "grievance_text", "text", "issue"),
    "category": ("category_name", "grievance_category"),
    "subcategory": ("sub_category", "subcategory_name"),
    "department": ("department_name", "responsible_department"),
    "location": ("ward", "area", "address", "district_location"),
    "submission_date": ("submitted_at", "created_at", "date_filed"),
    "resolution_date": ("resolved_at", "closed_at", "date_resolved"),
    "status": ("current_status", "grievance_status"),
    "resolution": ("resolution_notes", "previous_resolution", "action_taken", "remarks"),
    "sensitive": ("is_sensitive", "confidential"),
    "dataset_reference": ("source_file", "source_ref", "dataset_ref"),
    "language": ("detected_language", "lang"),
}


class HistoricalDatasetImportError(Exception):
    """Raised when uploaded historical grievance dataset is invalid or malformed."""

    def __init__(self, message: str, report: HistoricalValidationReport | None = None) -> None:
        super().__init__(message)
        self.report = report


def _coerce_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"", "false", "0", "no", "n"}:
        return False
    if text in {"true", "1", "yes", "y"}:
        return True
    raise ValueError(f"Invalid boolean value: {value!r}")


def _clean_optional_str(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in {"null", "none", "nan"}:
        return None
    return text


def normalize_historical_status(value: Any) -> str:
    return _clean_optional_str(value) or "UNKNOWN"


def mask_historical_pii(text: str | None) -> str | None:
    """
    Mask Indian phone numbers, email addresses, Aadhaar/PAN-like numbers, and explicit citizen names
    before storing/displaying historical retrieval snippets.
    """
    if text is None:
        return None
    masked = text
    # Email addresses
    masked = re.sub(
        r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b",
        "[EMAIL_REDACTED]",
        masked,
    )
    # 12-digit Aadhaar-style numbers (e.g. 1234 5678 9012 or 123456789012)
    masked = re.sub(
        r"(?<!\d)\d{4}[\s-]?\d{4}[\s-]?\d{4}(?!\d)",
        "[ID_REDACTED]",
        masked,
    )
    # PAN-style identifiers (ABCDE1234F)
    masked = re.sub(
        r"\b[A-Z]{5}\d{4}[A-Z]\b",
        "[PAN_REDACTED]",
        masked,
    )
    # Indian phone numbers (+91 or 10 digits starting with 6-9)
    masked = re.sub(
        r"(?:\+?91[\s-]?)?[6-9]\d{9}\b",
        "[PHONE_REDACTED]",
        masked,
    )
    # Generic 10+ digit sequences (account numbers, mobile numbers)
    masked = re.sub(
        r"(?<!\d)\d{10,16}(?!\d)",
        "[NUMBER_REDACTED]",
        masked,
    )
    # Explicit citizen / applicant label patterns
    masked = re.sub(
        r"\b(?:Citizen|Applicant|Complainant|Name)\s*:\s*([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})",
        lambda m: m.group(0).split(":")[0] + ": [NAME_REDACTED]",
        masked,
        flags=re.IGNORECASE,
    )
    return masked


def parse_raw_historical_payload(request: HistoricalDatasetImportRequest) -> list[dict[str, Any]]:
    if request.records is not None:
        if not isinstance(request.records, list):
            raise HistoricalDatasetImportError("`records` must be a JSON array of objects.")
        return request.records

    raw_text = (request.raw_text or "").strip()
    if not raw_text:
        raise HistoricalDatasetImportError("Provide either `records` or non-empty `raw_text`.")

    if request.source_format == "json":
        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError as exc:
            raise HistoricalDatasetImportError(f"Invalid JSON dataset: {exc}") from exc
        if isinstance(parsed, dict) and isinstance(parsed.get("records"), list):
            return parsed["records"]
        if not isinstance(parsed, list):
            raise HistoricalDatasetImportError(
                "JSON historical dataset must be an array of objects or an object with a `records` list."
            )
        return parsed

    if request.source_format == "csv":
        reader = csv.DictReader(StringIO(raw_text))
        if not reader.fieldnames:
            raise HistoricalDatasetImportError("CSV dataset has no header row.")
        return [dict(row) for row in reader]

    raise HistoricalDatasetImportError(f"Unsupported source_format: {request.source_format}")


def _apply_field_mapping(
    raw_row: dict[str, Any],
    field_mapping: dict[str, str] | None,
    default_dataset_reference: str | None = None,
) -> dict[str, Any]:
    mapped: dict[str, Any] = {}
    extra_metadata: dict[str, Any] = {}
    used_raw_keys: set[str] = set()

    if field_mapping:
        for canonical_key, raw_key in field_mapping.items():
            if raw_key in raw_row:
                mapped[canonical_key] = raw_row[raw_key]
                used_raw_keys.add(raw_key)

    for canonical_key in CANONICAL_FIELDS:
        if canonical_key in mapped:
            continue
        if canonical_key in raw_row:
            mapped[canonical_key] = raw_row[canonical_key]
            used_raw_keys.add(canonical_key)
            continue
        for alias in DEFAULT_ALIASES.get(canonical_key, ()):
            if alias in raw_row and raw_row[alias] not in (None, ""):
                mapped[canonical_key] = raw_row[alias]
                used_raw_keys.add(alias)
                break

    for key, value in raw_row.items():
        if key not in used_raw_keys and key not in CANONICAL_FIELDS and value not in (None, ""):
            extra_metadata[str(key)] = value

    if not mapped.get("location"):
        broad_location = [
            cleaned
            for cleaned in (
                _clean_optional_str(raw_row.get("broad_location_taluka")),
                _clean_optional_str(raw_row.get("broad_location_locality")),
            )
            if cleaned
        ]
        if broad_location:
            mapped["location"] = ", ".join(broad_location)

    if "status" in raw_row:
        extra_metadata["source_status"] = raw_row["status"]

    for source_flag in ("sensitive", "identity_hiding", "identity_hiding_required", "ai_auto_closed"):
        if source_flag not in raw_row:
            continue
        extra_metadata[f"source_{source_flag}"] = raw_row[source_flag]
        if source_flag == "sensitive":
            continue
        normalized_flag = "identity_hiding" if source_flag == "identity_hiding_required" else source_flag
        extra_metadata[normalized_flag] = _coerce_bool(raw_row[source_flag])

    for opt_field in (
        "category",
        "subcategory",
        "department",
        "location",
        "submission_date",
        "resolution_date",
        "resolution",
        "dataset_reference",
        "language",
    ):
        if opt_field in mapped:
            mapped[opt_field] = _clean_optional_str(mapped[opt_field])

    if not mapped.get("dataset_reference") and default_dataset_reference:
        mapped["dataset_reference"] = default_dataset_reference

    mapped["status"] = normalize_historical_status(mapped.get("status"))

    if "source_grievance_id" in mapped and mapped["source_grievance_id"] is not None:
        mapped["source_grievance_id"] = str(mapped["source_grievance_id"]).strip()

    if "complaint_text" in mapped and mapped["complaint_text"] is not None:
        mapped["complaint_text"] = str(mapped["complaint_text"]).strip()

    if "sensitive" in mapped:
        mapped["sensitive"] = _coerce_bool(mapped["sensitive"])

    if extra_metadata:
        mapped["extra_metadata"] = extra_metadata

    return mapped


def validate_historical_rows(
    raw_rows: list[dict[str, Any]],
    field_mapping: dict[str, str] | None = None,
    default_dataset_reference: str | None = None,
    require_iso_dates: bool = False,
) -> tuple[list[HistoricalGrievanceRecordInput], HistoricalValidationReport]:
    if not raw_rows:
        report = HistoricalValidationReport(
            valid=False,
            total_rows=0,
            valid_rows=0,
            duplicate_ids=[],
            errors=[
                HistoricalValidationErrorItem(
                    row_index=0,
                    field="dataset",
                    message="Dataset contains zero historical records.",
                )
            ],
        )
        return [], report

    valid_records: list[HistoricalGrievanceRecordInput] = []
    errors: list[HistoricalValidationErrorItem] = []
    seen_ids: set[str] = set()
    duplicate_ids: list[str] = []

    for idx, raw_row in enumerate(raw_rows, start=1):
        if not isinstance(raw_row, dict):
            errors.append(
                HistoricalValidationErrorItem(
                    row_index=idx,
                    field="row",
                    message="Each record must be a JSON object or CSV row.",
                )
            )
            continue

        try:
            normalized = _apply_field_mapping(
                raw_row,
                field_mapping=field_mapping,
                default_dataset_reference=default_dataset_reference,
            )
            record = HistoricalGrievanceRecordInput.model_validate(normalized)
        except ValidationError as exc:
            raw_gid = str(raw_row.get("source_grievance_id") or raw_row.get("grievance_id") or "").strip() or None
            for err in exc.errors():
                loc = ".".join(str(part) for part in err.get("loc", ())) or "row"
                errors.append(
                    HistoricalValidationErrorItem(
                        row_index=idx,
                        source_grievance_id=raw_gid,
                        field=loc,
                        message=str(err.get("msg", "Validation error")),
                    )
                )
            continue
        except ValueError as exc:
            errors.append(
                HistoricalValidationErrorItem(
                    row_index=idx,
                    source_grievance_id=str(raw_row.get("source_grievance_id") or "").strip() or None,
                    field="field_coercion",
                    message=str(exc),
                )
            )
            continue

        if require_iso_dates:
            invalid_date_fields = [
                field
                for field in ("submission_date", "resolution_date")
                if getattr(record, field)
                and (
                    not _is_iso_date(getattr(record, field))
                )
            ]
            if invalid_date_fields:
                errors.extend(
                    HistoricalValidationErrorItem(
                        row_index=idx,
                        source_grievance_id=record.source_grievance_id,
                        field=field,
                        message="Date must use the ISO YYYY-MM-DD format.",
                    )
                    for field in invalid_date_fields
                )
                continue

        if record.source_grievance_id in seen_ids:
            if record.source_grievance_id not in duplicate_ids:
                duplicate_ids.append(record.source_grievance_id)
            continue
        seen_ids.add(record.source_grievance_id)
        valid_records.append(record)

    report = HistoricalValidationReport(
        valid=len(errors) == 0 and len(valid_records) > 0,
        total_rows=len(raw_rows),
        valid_rows=len(valid_records),
        duplicate_ids=duplicate_ids,
        errors=errors,
    )
    return valid_records, report


def _is_iso_date(value: str) -> bool:
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False
