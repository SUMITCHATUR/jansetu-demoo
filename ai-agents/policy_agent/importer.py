import csv
from io import StringIO
import json
import os
from datetime import datetime, timezone
import re
from typing import Any

from pydantic import ValidationError

from .schemas import (
    CategoryMasterImportRequest,
    CategoryMasterImportResponse,
    CategoryMasterRecordInput,
    CategoryMasterStatusResponse,
    CategoryMasterValidationErrorItem,
    CategoryMasterValidationReport,
)


CANONICAL_FIELDS = (
    "category_id",
    "category",
    "subcategory",
    "department_id",
    "department",
    "jurisdiction",
    "sla_days",
    "sensitive",
    "identity_hiding_required",
    "auto_resolution_allowed",
    "default_officer",
    "keywords",
)

FIELD_ALIASES = {
    "identity_hiding_required": ("identity_hiding",),
}


class DatasetImportError(Exception):
    """Raised when uploaded Category Master data is invalid or malformed."""

    def __init__(self, message: str, report: CategoryMasterValidationReport | None = None) -> None:
        super().__init__(message)
        self.report = report


def _coerce_bool(value: Any) -> Any:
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


def _coerce_auto_resolution_permission(value: Any) -> bool:
    if value is True:
        return True
    return isinstance(value, str) and value.strip().casefold() == "true"


def _coerce_string_list(value: Any) -> list[str] | None:
    if value is None:
        return None
    if isinstance(value, list):
        items = [str(item).strip() for item in value if str(item).strip()]
        return items or None
    text = str(value).strip()
    if not text or text.lower() in {"null", "none"}:
        return None
    parts = [p.strip() for p in re.split(r"[,;|]", text) if p.strip()]
    return parts or None


def _coerce_int(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("sla_days must be an integer, not boolean")
    if isinstance(value, int):
        return value
    if value is None or str(value).strip() == "":
        raise ValueError("sla_days is required")
    return int(str(value).strip())


def _apply_field_mapping(raw_row: dict[str, Any], field_mapping: dict[str, str] | None) -> dict[str, Any]:
    normalized_lookup = {str(k).strip().lower(): v for k, v in raw_row.items()}
    mapping = field_mapping or {}
    mapped: dict[str, Any] = {}

    for canonical in CANONICAL_FIELDS:
        source_key = mapping.get(canonical)
        if source_key:
            if source_key in raw_row:
                val = raw_row[source_key]
            else:
                val = normalized_lookup.get(source_key.strip().lower())
        else:
            if canonical in raw_row:
                val = raw_row[canonical]
            else:
                val = normalized_lookup.get(canonical.lower())
                if val is None:
                    for alias in FIELD_ALIASES.get(canonical, ()):
                        if alias in normalized_lookup:
                            val = normalized_lookup[alias]
                            break
        mapped[canonical] = val

    return mapped


def _has_explicit_source_value(
    raw_row: dict[str, Any],
    canonical: str,
    field_mapping: dict[str, str] | None,
) -> bool:
    normalized_lookup = {str(k).strip().lower(): v for k, v in raw_row.items()}
    source_key = (field_mapping or {}).get(canonical)
    candidates = (source_key,) if source_key else (canonical, *FIELD_ALIASES.get(canonical, ()))
    for candidate in candidates:
        if candidate is None:
            continue
        value = normalized_lookup.get(candidate.strip().lower())
        if value is not None and str(value).strip() != "":
            return True
    return False


def _parse_raw_rows(raw_content: str, source_format: str) -> list[dict[str, Any]]:
    if source_format == "csv":
        reader = csv.DictReader(StringIO(raw_content.lstrip("\ufeff")))
        if not reader.fieldnames:
            raise DatasetImportError("CSV dataset has no header row.")
        rows = [dict(row) for row in reader]
        return rows

    if source_format == "json":
        try:
            parsed = json.loads(raw_content)
        except json.JSONDecodeError as exc:
            raise DatasetImportError(f"Invalid JSON dataset: {exc.msg}") from exc
        if isinstance(parsed, dict) and isinstance(parsed.get("records"), list):
            parsed = parsed["records"]
        if not isinstance(parsed, list):
            raise DatasetImportError("JSON dataset must be a list of objects or {'records': [...]}.")
        if not all(isinstance(item, dict) for item in parsed):
            raise DatasetImportError("Every entry in JSON dataset must be an object.")
        return parsed

    raise DatasetImportError(f"Unsupported dataset format: {source_format}")


def parse_and_validate_dataset(
    raw_content: str,
    source_format: str,
    field_mapping: dict[str, str] | None = None,
) -> tuple[list[CategoryMasterRecordInput], CategoryMasterValidationReport]:
    raw_rows = _parse_raw_rows(raw_content, source_format)
    if not raw_rows:
        report = CategoryMasterValidationReport(
            valid=False,
            source_format=source_format,  # type: ignore[arg-type]
            total_rows=0,
            valid_count=0,
            error_count=1,
            errors=[
                CategoryMasterValidationErrorItem(
                    row_number=0,
                    errors=["Dataset contains zero records."],
                )
            ],
        )
        return [], report

    valid_records: list[CategoryMasterRecordInput] = []
    errors: list[CategoryMasterValidationErrorItem] = []
    seen_ids: set[str] = set()

    for idx, raw_row in enumerate(raw_rows, start=1):
        mapped = _apply_field_mapping(raw_row, field_mapping)
        row_errors: list[str] = []

        try:
            mapped["sla_days"] = _coerce_int(mapped.get("sla_days"))
        except (ValueError, TypeError) as exc:
            row_errors.append(f"sla_days: {exc}")

        for bool_field in ("sensitive", "identity_hiding_required"):
            try:
                mapped[bool_field] = _coerce_bool(mapped.get(bool_field))
            except ValueError as exc:
                row_errors.append(f"{bool_field}: {exc}")
        for safety_field in ("sensitive", "identity_hiding_required"):
            if not _has_explicit_source_value(raw_row, safety_field, field_mapping):
                row_errors.append(
                    f"{safety_field}: an explicit value is required for policy safety."
                )
        mapped["auto_resolution_allowed"] = _coerce_auto_resolution_permission(
            mapped.get("auto_resolution_allowed")
        )

        mapped["jurisdiction"] = _coerce_string_list(mapped.get("jurisdiction"))
        mapped["keywords"] = _coerce_string_list(mapped.get("keywords"))

        if row_errors:
            errors.append(CategoryMasterValidationErrorItem(row_number=idx, errors=row_errors))
            continue

        try:
            record = CategoryMasterRecordInput.model_validate(mapped)
        except ValidationError as exc:
            msgs = [f"{'.'.join(str(x) for x in err['loc'])}: {err['msg']}" for err in exc.errors()]
            errors.append(CategoryMasterValidationErrorItem(row_number=idx, errors=msgs))
            continue

        norm_id = record.category_id.upper()
        if norm_id in seen_ids:
            errors.append(
                CategoryMasterValidationErrorItem(
                    row_number=idx,
                    errors=[f"Duplicate category_id '{record.category_id}' in uploaded dataset."],
                )
            )
            continue

        seen_ids.add(norm_id)
        valid_records.append(record)

    report = CategoryMasterValidationReport(
        valid=len(errors) == 0 and len(valid_records) > 0,
        source_format=source_format,  # type: ignore[arg-type]
        total_rows=len(raw_rows),
        valid_count=len(valid_records),
        error_count=len(errors),
        errors=errors,
        normalized_preview=valid_records[:10],
    )
    return valid_records, report


def import_category_master(
    db: Any,
    request: CategoryMasterImportRequest,
    models_module: Any,
) -> CategoryMasterImportResponse:
    judging_mode = os.getenv("JANSETU_EXECUTION_MODE", "").strip().upper() == "JUDGING_MODE"
    if judging_mode:
        filename_hint = (request.filename or "").strip().casefold()
        if (
            "organizer_pack" in filename_hint
            or "grievance_category_master" in filename_hint
            or "synthetic" in filename_hint
        ):
            raise DatasetImportError(
                "Organizer synthetic Category Master CSV access is prohibited in JUDGING_MODE."
            )
    records, report = parse_and_validate_dataset(
        raw_content=request.raw_content,
        source_format=request.source_format,
        field_mapping=request.field_mapping,
    )
    if not report.valid:
        raise DatasetImportError(
            f"Category Master validation failed with {report.error_count} invalid row(s).",
            report=report,
        )

    field_mapping_metadata = dict(request.field_mapping or {})
    if (request.dataset_source or "").strip():
        field_mapping_metadata["_dataset_source"] = request.dataset_source.strip()
    if (request.dataset_version or "").strip():
        field_mapping_metadata["_dataset_version"] = request.dataset_version.strip()
    if judging_mode:
        field_mapping_metadata["_approved_evaluation_dataset"] = True
        field_mapping_metadata["_synthetic_organizer_pack"] = False
    normalized_field_mapping = field_mapping_metadata or None

    active_datasets = (
        db.query(models_module.CategoryMasterDataset)
        .filter(models_module.CategoryMasterDataset.is_active.is_(True))
        .all()
    )
    if len(active_datasets) == 1:
        active_dataset = active_datasets[0]
        if (
            active_dataset.filename == request.filename
            and active_dataset.source_format == request.source_format
            and active_dataset.raw_content == request.raw_content
            and active_dataset.field_mapping == normalized_field_mapping
            and active_dataset.uploaded_by == request.uploaded_by
            and active_dataset.record_count == len(records)
        ):
            active_entries = (
                db.query(models_module.CategoryMasterEntry)
                .filter(
                    models_module.CategoryMasterEntry.dataset_id == active_dataset.id,
                    models_module.CategoryMasterEntry.is_active.is_(True),
                )
                .all()
            )
            entries_by_id = {entry.category_id: entry for entry in active_entries}
            records_by_id = {record.category_id: record for record in records}
            all_active_entries = (
                db.query(models_module.CategoryMasterEntry)
                .filter(models_module.CategoryMasterEntry.is_active.is_(True))
                .count()
            )
            if (
                len(entries_by_id) == len(records)
                and all_active_entries == len(records)
                and set(entries_by_id) == set(records_by_id)
                and all(
                    entries_by_id[record.category_id].category == record.category
                    and entries_by_id[record.category_id].subcategory == record.subcategory
                    and entries_by_id[record.category_id].department_id == record.department_id
                    and entries_by_id[record.category_id].department == record.department
                    and entries_by_id[record.category_id].jurisdiction == record.jurisdiction
                    and entries_by_id[record.category_id].sla_days == record.sla_days
                    and entries_by_id[record.category_id].sensitive == record.sensitive
                    and entries_by_id[record.category_id].identity_hiding_required
                    == record.identity_hiding_required
                    and entries_by_id[record.category_id].auto_resolution_allowed
                    == record.auto_resolution_allowed
                    and entries_by_id[record.category_id].default_officer == record.default_officer
                    and entries_by_id[record.category_id].keywords == record.keywords
                    for record in records
                )
            ):
                return CategoryMasterImportResponse(
                    message="Identical Category Master dataset is already active; no duplicate was created.",
                    dataset_id=active_dataset.id,
                    filename=active_dataset.filename,
                    source_format=request.source_format,
                    record_count=active_dataset.record_count,
                    is_active=True,
                    uploaded_by=active_dataset.uploaded_by,
                    created_at=active_dataset.created_at,
                )

    # Deactivate previous active master dataset safely (never delete historical datasets)
    db.query(models_module.CategoryMasterEntry).filter(
        models_module.CategoryMasterEntry.is_active.is_(True)
    ).update({"is_active": False}, synchronize_session=False)

    db.query(models_module.CategoryMasterDataset).filter(
        models_module.CategoryMasterDataset.is_active.is_(True)
    ).update({"is_active": False}, synchronize_session=False)

    dataset = models_module.CategoryMasterDataset(
        filename=request.filename,
        source_format=request.source_format,
        raw_content=request.raw_content,
        field_mapping=normalized_field_mapping,
        record_count=len(records),
        is_active=True,
        uploaded_by=request.uploaded_by,
    )
    db.add(dataset)
    db.flush()

    for rec in records:
        db.add(
            models_module.CategoryMasterEntry(
                dataset_id=dataset.id,
                category_id=rec.category_id,
                category=rec.category,
                subcategory=rec.subcategory,
                department_id=rec.department_id,
                department=rec.department,
                jurisdiction=rec.jurisdiction,
                sla_days=rec.sla_days,
                sensitive=rec.sensitive,
                identity_hiding_required=rec.identity_hiding_required,
                auto_resolution_allowed=rec.auto_resolution_allowed,
                default_officer=rec.default_officer,
                keywords=rec.keywords,
                is_active=True,
            )
        )

    db.add(
        models_module.AuditLog(
            action="CATEGORY_MASTER_IMPORTED",
            entity_type="category_master",
            entity_id=f"DATASET-{dataset.id}",
            performed_by=request.uploaded_by,
            details=(
                f"Imported {len(records)} Category Master record(s) from "
                f"{request.filename or request.source_format}."
            ),
        )
    )

    db.commit()
    db.refresh(dataset)

    return CategoryMasterImportResponse(
        message="Category Master dataset imported and activated successfully.",
        dataset_id=dataset.id,
        filename=dataset.filename,
        source_format=dataset.source_format,
        record_count=dataset.record_count,
        is_active=dataset.is_active,
        uploaded_by=dataset.uploaded_by,
        created_at=dataset.created_at,
    )


def get_active_master_entries(db: Any, models_module: Any) -> list[CategoryMasterRecordInput]:
    rows = (
        db.query(models_module.CategoryMasterEntry)
        .filter(models_module.CategoryMasterEntry.is_active.is_(True))
        .order_by(models_module.CategoryMasterEntry.id.asc())
        .all()
    )
    return [
        CategoryMasterRecordInput(
            category_id=row.category_id,
            category=row.category,
            subcategory=row.subcategory,
            department_id=row.department_id,
            department=row.department,
            jurisdiction=row.jurisdiction,
            sla_days=row.sla_days,
            sensitive=bool(row.sensitive),
            identity_hiding_required=bool(row.identity_hiding_required),
            auto_resolution_allowed=bool(row.auto_resolution_allowed),
            default_officer=row.default_officer,
            keywords=row.keywords,
        )
        for row in rows
    ]


def get_active_master_provenance(db: Any, models_module: Any) -> dict[str, str] | None:
    active_dataset = (
        db.query(models_module.CategoryMasterDataset)
        .filter(models_module.CategoryMasterDataset.is_active.is_(True))
        .order_by(models_module.CategoryMasterDataset.id.desc())
        .first()
    )
    if active_dataset is None:
        return None

    metadata = active_dataset.field_mapping or {}
    dataset_id = str(active_dataset.id)
    return {
        "source": str(
            metadata.get("_dataset_source")
            or metadata.get("source")
            or active_dataset.filename
            or f"dataset-id:{dataset_id}"
        ),
        "version": str(
            metadata.get("_dataset_version")
            or metadata.get("version")
            or f"dataset-id:{dataset_id}"
        ),
    }


def _configured_judging_sla_days() -> int | None:
    if os.getenv("JANSETU_EXECUTION_MODE", "").strip().upper() != "JUDGING_MODE":
        return None
    raw = (os.getenv("JUDGING_SLA_DAYS") or "").strip()
    if not raw:
        return None
    try:
        parsed = int(raw)
        return parsed if parsed > 0 else None
    except ValueError:
        return None


def get_master_status(db: Any, models_module: Any) -> CategoryMasterStatusResponse:
    judging_sla_days = _configured_judging_sla_days()
    active_dataset = (
        db.query(models_module.CategoryMasterDataset)
        .filter(models_module.CategoryMasterDataset.is_active.is_(True))
        .order_by(models_module.CategoryMasterDataset.id.desc())
        .first()
    )
    if not active_dataset:
        return CategoryMasterStatusResponse(
            available=False,
            record_count=0,
            message=(
                "No official Grievance Category Master dataset is loaded. "
                "Confirmed grievances will enter manual policy review."
            ),
            judging_sla_days=judging_sla_days,
        )

    active_rows = (
        db.query(models_module.CategoryMasterEntry)
        .filter(
            models_module.CategoryMasterEntry.dataset_id == active_dataset.id,
            models_module.CategoryMasterEntry.is_active.is_(True),
        )
        .all()
    )
    active_count = len(active_rows)
    meta = active_dataset.field_mapping or {}
    classification = meta.get("classification") or (
        "APPLICATION_CONFIGURED_EVALUATION"
        if meta.get("_approved_evaluation_dataset")
        else None
    )
    jurisdictions = sorted(
        {
            str(item).strip()
            for row in active_rows
            for item in (row.jurisdiction or [])
            if str(item).strip()
        }
    )
    return CategoryMasterStatusResponse(
        available=active_count > 0,
        active_dataset_id=active_dataset.id,
        filename=active_dataset.filename,
        source_format=active_dataset.source_format,
        record_count=active_count,
        uploaded_by=active_dataset.uploaded_by,
        loaded_at=active_dataset.created_at,
        message=f"Active Category Master loaded ({active_count} validated entries).",
        dataset_source=meta.get("source") or meta.get("_dataset_source"),
        dataset_version=meta.get("version") or meta.get("_dataset_version"),
        classification=classification,
        environment=meta.get("environment"),
        evaluation_notice=meta.get("evaluation_notice"),
        jurisdictions=jurisdictions,
        judging_sla_days=judging_sla_days,
    )
