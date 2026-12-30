from __future__ import annotations

import csv
import json
from pathlib import Path
import re
import sys
from typing import Any


_AI_AGENTS_DIR = Path(__file__).resolve().parent.parent / "ai-agents"
if str(_AI_AGENTS_DIR) not in sys.path:
    sys.path.insert(0, str(_AI_AGENTS_DIR))

from policy_agent.engine import _WILDCARD_JURISDICTIONS, _norm


_INVALID_VALUES = {"", "na", "n/a", "none", "null", "unknown", "tbd", "pending"}


def load_dataset(path: Path) -> list[dict[str, Any]]:
    source = Path(path)
    if source.suffix.lower() == ".csv":
        with source.open("r", encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            if not reader.fieldnames:
                raise ValueError(f"{source.name} has no CSV header.")
            return [dict(row) for row in reader]
    if source.suffix.lower() == ".json":
        with source.open("r", encoding="utf-8") as stream:
            parsed = json.load(stream)
        if isinstance(parsed, dict) and isinstance(parsed.get("records"), list):
            parsed = parsed["records"]
        if not isinstance(parsed, list) or not all(
            isinstance(row, dict) for row in parsed
        ):
            raise ValueError(f"{source.name} must contain a list of JSON objects.")
        return parsed
    raise ValueError("Dataset format must be CSV or JSON.")


def parse_jurisdictions(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        values = [str(item).strip() for item in value]
    else:
        text_value = str(value).strip()
        if not text_value or text_value.casefold() in _INVALID_VALUES:
            return []
        if text_value.startswith("["):
            try:
                parsed = json.loads(text_value)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, list):
                values = [str(item).strip() for item in parsed]
            else:
                values = re.split(r"[,;|]", text_value)
        else:
            values = re.split(r"[,;|]", text_value)
    return [
        item
        for item in (str(value).strip() for value in values)
        if item and item.casefold() not in _INVALID_VALUES
    ]


def _first_raw_value(row: dict[str, Any], *names: str) -> Any:
    lowered = {str(key).strip().casefold(): value for key, value in row.items()}
    for name in names:
        value = lowered.get(name.casefold())
        if value is not None and str(value).strip():
            return value
    return None


def _first_value(row: dict[str, Any], *names: str) -> str:
    value = _first_raw_value(row, *names)
    return str(value).strip() if value is not None else ""


def _has_phrase(location: str, phrase: str) -> bool:
    return bool(
        phrase
        and (
            location == phrase
            or re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", location)
        )
    )


def _ambiguous_pairs(values: list[str]) -> list[tuple[str, str]]:
    normalized = [_norm(value) for value in values]
    pairs: list[tuple[str, str]] = []
    for index, left in enumerate(normalized):
        for right in normalized[index + 1 :]:
            if left == right or _has_phrase(left, right) or _has_phrase(right, left):
                pairs.append((left, right))
    return pairs


def validate_jurisdiction_datasets(
    category_rows: list[dict[str, Any]],
    directory_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    issues: list[dict[str, Any]] = []

    def add_issue(
        code: str,
        dataset: str,
        row_number: int,
        identifier: str,
        message: str,
    ) -> None:
        issues.append(
            {
                "code": code,
                "dataset": dataset,
                "row": row_number,
                "identifier": identifier or None,
                "message": message,
            }
        )

    directory_by_id: dict[str, list[dict[str, Any]]] = {}
    directory_by_name: dict[str, list[dict[str, Any]]] = {}
    explicit_directory_wide = 0

    for row_number, row in enumerate(directory_rows, start=1):
        department_id = _first_value(row, "department_id")
        department = _first_value(row, "department", "department_name")
        jurisdictions = parse_jurisdictions(
            _first_raw_value(row, "jurisdiction", "jurisdiction_mapping")
        )
        if not department_id and not department:
            add_issue(
                "missing_department_identity",
                "department_directory",
                row_number,
                "",
                "A department ID or department name is required to match coverage.",
            )
        if not jurisdictions:
            add_issue(
                "missing_jurisdiction",
                "department_directory",
                row_number,
                department_id or department,
                "Department Directory jurisdiction coverage is missing.",
            )
        wildcard_values = [
            _norm(value)
            for value in jurisdictions
            if _norm(value) in _WILDCARD_JURISDICTIONS
        ]
        if wildcard_values:
            explicit_directory_wide += 1
            if len(jurisdictions) != 1:
                add_issue(
                    "invalid_district_wide",
                    "department_directory",
                    row_number,
                    department_id or department,
                    "A district-wide wildcard must be the sole jurisdiction value.",
                )
        if _ambiguous_pairs(jurisdictions):
            add_issue(
                "ambiguous_jurisdiction",
                "department_directory",
                row_number,
                department_id or department,
                "Coverage contains duplicate or lexically overlapping jurisdiction labels.",
            )

        entry = {
            "department_id": department_id,
            "department": department,
            "jurisdictions": jurisdictions,
        }
        if department_id:
            directory_by_id.setdefault(_norm(department_id), []).append(entry)
        if department:
            directory_by_name.setdefault(_norm(department), []).append(entry)

    explicit_category_wide = 0
    for row_number, row in enumerate(category_rows, start=1):
        category_id = _first_value(row, "category_id")
        department_id = _first_value(
            row, "department_id", "responsible_department_id"
        )
        department = _first_value(
            row, "department", "department_name", "responsible_department"
        )
        jurisdictions = parse_jurisdictions(
            _first_raw_value(row, "jurisdiction")
        )
        if not jurisdictions:
            add_issue(
                "missing_jurisdiction",
                "category_master",
                row_number,
                category_id,
                "Category Master jurisdiction coverage is missing.",
            )
        wildcard_values = [
            _norm(value)
            for value in jurisdictions
            if _norm(value) in _WILDCARD_JURISDICTIONS
        ]
        if wildcard_values:
            explicit_category_wide += 1
            if len(jurisdictions) != 1:
                add_issue(
                    "invalid_district_wide",
                    "category_master",
                    row_number,
                    category_id,
                    "A district-wide wildcard must be the sole jurisdiction value.",
                )
        if _ambiguous_pairs(jurisdictions):
            add_issue(
                "ambiguous_jurisdiction",
                "category_master",
                row_number,
                category_id,
                "Coverage contains duplicate or lexically overlapping jurisdiction labels.",
            )

        matching_directories = (
            directory_by_id.get(_norm(department_id), [])
            if department_id
            else directory_by_name.get(_norm(department), [])
        )
        if department_id and matching_directories and department:
            named_matches = [
                entry
                for entry in matching_directories
                if _norm(entry["department"]) == _norm(department)
            ]
            if named_matches:
                matching_directories = named_matches
            else:
                add_issue(
                    "unmatched_department",
                    "category_master",
                    row_number,
                    category_id,
                    "Department ID matches, but the department name does not.",
                )
                continue
        if not matching_directories:
            add_issue(
                "unmatched_department",
                "category_master",
                row_number,
                category_id,
                "No Department Directory entry matches this category's department.",
            )
            continue

        directory_coverage = {
            _norm(value)
            for entry in matching_directories
            for value in entry["jurisdictions"]
        }
        directory_wide = bool(directory_coverage & _WILDCARD_JURISDICTIONS)
        category_wide = bool(
            {_norm(value) for value in jurisdictions}
            & _WILDCARD_JURISDICTIONS
        )
        if category_wide and not directory_wide:
            add_issue(
                "unmatched_jurisdiction",
                "category_master",
                row_number,
                category_id,
                "District-wide category coverage lacks explicit district-wide Directory coverage.",
            )
        elif not category_wide and not directory_wide:
            missing = [
                value
                for value in jurisdictions
                if _norm(value) not in directory_coverage
            ]
            if missing:
                add_issue(
                    "unmatched_jurisdiction",
                    "category_master",
                    row_number,
                    category_id,
                    "Category jurisdiction is not explicitly covered by its department Directory.",
                )

    issue_counts: dict[str, int] = {}
    for issue in issues:
        issue_counts[issue["code"]] = issue_counts.get(issue["code"], 0) + 1

    return {
        "valid": not issues and bool(category_rows) and bool(directory_rows),
        "category_record_count": len(category_rows),
        "department_directory_record_count": len(directory_rows),
        "explicit_district_wide_category_records": explicit_category_wide,
        "explicit_district_wide_directory_records": explicit_directory_wide,
        "issue_counts": issue_counts,
        "issues": issues,
        "read_only": True,
    }


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(
        description="Read-only jurisdiction coverage validation for two CSV/JSON datasets."
    )
    parser.add_argument("--categories", required=True, type=Path)
    parser.add_argument("--departments", required=True, type=Path)
    args = parser.parse_args()

    report = validate_jurisdiction_datasets(
        load_dataset(args.categories),
        load_dataset(args.departments),
    )
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
