"""Extension 01 Phase 4: dynamic citizen intake driven by the active policy.

Exposes the active versioned snapshot's per-category field definitions to the
citizen portal and strictly validates citizen-supplied ``answers_json`` before
a grievance is registered or supplementary answers are appended.

Guarantees:
- When no versioned policy snapshot is active (or the registry tables are
  absent), intake behaves exactly as before: answers are stored but not
  schema-validated.
- Validation is strict: text/integer/boolean/enum values are checked against
  the active snapshot's ``fields.csv`` definitions; invalid values are never
  silently coerced.
- Department, SLA and routing decisions are never accepted from the citizen;
  only the field IDs defined by the snapshot are accepted.
- No admin-only configuration or internal metadata is exposed to citizens.
"""
from __future__ import annotations

import json
import re
from types import SimpleNamespace
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

import models
from policy_application import (
    SnapshotPolicy,
    _resolve_category_id,
    get_active_snapshot_for_application,
    load_snapshot_policy,
)
from policy_registry import get_active_policy

FIELD_TYPES = ("text", "integer", "boolean", "enum")
MAX_ANSWER_VALUE_LENGTH = 500
MAX_ANSWERS = 32


class IntakeFieldError(ValueError):
    """Raised when citizen answers fail active-policy validation."""

    def __init__(self, errors: list[dict[str, str]]):
        self.errors = errors
        super().__init__("; ".join(f"{e['field']}: {e['code']}" for e in errors))


def get_active_intake_policy(db: Session) -> tuple[Any, Any, SnapshotPolicy] | None:
    """Return (pointer, snapshot, parsed policy) or None when unavailable.

    Registry tables may not exist outside demo mode; treat that the same as
    "no active policy" so legacy intake is preserved.
    """
    try:
        # Contain registry lookup failures in a savepoint: a plain
        # db.rollback() here would destroy the caller's outer transaction
        # (e.g. grievance creation or SLA evaluation).
        with db.begin_nested():
            active = get_active_policy(db)
    except SQLAlchemyError:
        return None
    if active is None:
        return None
    pointer, snapshot = active
    return pointer, snapshot, load_snapshot_policy(snapshot)


def resolve_category_id_for_text(
    policy: SnapshotPolicy,
    *texts: str | None,
) -> str | None:
    """Resolve a citizen-facing category hint (id token or name) to a category_id."""
    for text in texts:
        if not text or not text.strip():
            continue
        probe = SimpleNamespace(category_id=None, category=text.strip())
        resolved = _resolve_category_id(probe, policy)
        if resolved is not None:
            return resolved
    return None


def resolve_submission_category(
    policy: SnapshotPolicy,
    grievance: models.Grievance | Any,
) -> str | None:
    """Resolve the category for a submission or stored grievance."""
    return resolve_category_id_for_text(
        policy,
        getattr(grievance, "category_id", None),
        getattr(grievance, "suggested_category", None),
        getattr(grievance, "citizen_category", None),
        getattr(grievance, "category", None),
    )


def _parse_constraint(field_row: dict[str, str]) -> dict[str, Any]:
    constraint = (field_row.get("constraint") or "").strip()
    field_type = (field_row.get("type") or "").strip().lower()
    parsed: dict[str, Any] = {}
    if field_type == "integer" and constraint:
        match = re.fullmatch(r"\s*(-?\d+)\s*\.\.\s*(-?\d+)\s*", constraint)
        if match:
            parsed["min"] = int(match.group(1))
            parsed["max"] = int(match.group(2))
    elif field_type == "enum" and constraint:
        options = [opt.strip() for opt in re.split(r"[|,]", constraint) if opt.strip()]
        if options:
            parsed["options"] = options
    return parsed


def public_field_schema(policy: SnapshotPolicy, category_id: str) -> dict[str, Any]:
    """Citizen-safe view of one category's required fields."""
    category = policy.categories.get(category_id)
    if category is None:
        return {}
    required_raw = (category.get("required_fields") or "").strip()
    required = [f.strip() for f in required_raw.split("|") if f.strip()] if required_raw else []
    fields = []
    for field_id in required:
        row = policy.fields.get(field_id)
        if row is None:
            continue
        field_type = (row.get("type") or "").strip().lower()
        if field_type not in FIELD_TYPES:
            continue
        fields.append(
            {
                "field_id": field_id,
                "label": (row.get("prompt") or field_id).strip(),
                "type": field_type,
                "required": True,
                "constraint": _parse_constraint(row),
            }
        )
    return {
        "category_id": category_id,
        "category_name": (category.get("category") or "").strip() or None,
        "fields": fields,
        "evidence_mode": (category.get("evidence_mode") or "").strip() or None,
        "escalation_hours": (category.get("escalation_hours") or "").strip() or None,
    }


def category_required_fields(policy: SnapshotPolicy, category_id: str) -> list[str]:
    category = policy.categories.get(category_id)
    if category is None:
        return []
    required_raw = (category.get("required_fields") or "").strip()
    return [f.strip() for f in required_raw.split("|") if f.strip()] if required_raw else []


def missing_required_fields(
    required_fields: list[str], answers: dict[str, Any] | None
) -> list[str]:
    """Required field IDs that have no non-empty answer."""
    provided = answers or {}
    missing = []
    for field_id in required_fields:
        value = provided.get(field_id)
        if value is None:
            missing.append(field_id)
            continue
        if isinstance(value, str) and not value.strip():
            missing.append(field_id)
    return missing


# ---------------------------------------------------------------------------
# Strict answer validation
# ---------------------------------------------------------------------------


def _err(field_id: str, code: str, message: str) -> dict[str, str]:
    return {"field": field_id, "code": code, "message": message}


def _validate_single(field_id: str, value: Any, field_row: dict[str, str]) -> tuple[Any, dict[str, str] | None]:
    """Return (normalized_value, error). Strict: no silent coercion."""
    field_type = (field_row.get("type") or "").strip().lower()
    if field_type == "text":
        if not isinstance(value, str):
            return None, _err(field_id, "INVALID_TYPE", "Expected a text answer.")
        normalized = value.strip()
        if not normalized:
            return None, _err(field_id, "EMPTY_VALUE", "Answer cannot be empty.")
        if len(normalized) > MAX_ANSWER_VALUE_LENGTH:
            return None, _err(field_id, "TOO_LONG", "Answer is too long.")
        return normalized, None

    if field_type == "integer":
        parsed: int | None = None
        if isinstance(value, bool):
            return None, _err(field_id, "INVALID_TYPE", "Expected a whole number.")
        if isinstance(value, int):
            parsed = value
        elif isinstance(value, str):
            candidate = value.strip()
            if re.fullmatch(r"[+-]?\d+", candidate):
                parsed = int(candidate)
            else:
                return None, _err(field_id, "INVALID_INTEGER", "Expected a whole number.")
        else:
            return None, _err(field_id, "INVALID_TYPE", "Expected a whole number.")
        constraint = _parse_constraint(field_row)
        minimum = constraint.get("min")
        maximum = constraint.get("max")
        if minimum is not None and parsed < minimum:
            return None, _err(field_id, "BELOW_MINIMUM", f"Value must be at least {minimum}.")
        if maximum is not None and parsed > maximum:
            return None, _err(field_id, "ABOVE_MAXIMUM", f"Value must be at most {maximum}.")
        return parsed, None

    if field_type == "boolean":
        if isinstance(value, bool):
            return value, None
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered == "true":
                return True, None
            if lowered == "false":
                return False, None
        return None, _err(field_id, "INVALID_BOOLEAN", "Expected true or false.")

    if field_type == "enum":
        if not isinstance(value, str):
            return None, _err(field_id, "INVALID_TYPE", "Expected one of the listed options.")
        options = _parse_constraint(field_row).get("options") or []
        candidate = value.strip()
        if options and candidate not in options:
            return None, _err(
                field_id,
                "INVALID_OPTION",
                f"Expected one of: {', '.join(options)}.",
            )
        if not candidate:
            return None, _err(field_id, "EMPTY_VALUE", "Answer cannot be empty.")
        return candidate, None

    return None, _err(field_id, "UNSUPPORTED_TYPE", "Unsupported field type.")


def validate_answers_against_policy(
    policy: SnapshotPolicy,
    category_id: str | None,
    answers: Any,
    *,
    partial: bool = False,
) -> dict[str, Any]:
    """Validate citizen answers for one category.

    ``partial=True`` is used for supplementary answers on an existing
    grievance: only supplied keys are validated; required-field enforcement is
    the caller's job (computed against the merged answer set).

    Returns normalized answers dict. Raises IntakeFieldError on any problem.
    """
    if answers is None:
        answers = {}
    if not isinstance(answers, dict):
        raise IntakeFieldError(
            [_err("answers_json", "INVALID_TYPE", "Answers must be a JSON object.")]
        )
    if len(answers) > MAX_ANSWERS:
        raise IntakeFieldError(
            [_err("answers_json", "TOO_MANY", "Too many answers were provided.")]
        )

    errors: list[dict[str, str]] = []
    normalized: dict[str, Any] = {}

    if category_id is None:
        # Category unresolved: accept answers verbatim so legacy behavior is
        # preserved; the policy engine will route the grievance to review.
        return dict(answers)

    known_field_ids = set(category_required_fields(policy, category_id))
    field_defs = {
        fid: policy.fields.get(fid)
        for fid in known_field_ids
        if policy.fields.get(fid) is not None
    }

    for field_id, value in answers.items():
        if not isinstance(field_id, str) or field_id not in field_defs:
            errors.append(
                _err(str(field_id), "UNKNOWN_FIELD", "This question is not part of the active policy.")
            )
            continue
        normalized_value, error = _validate_single(field_id, value, field_defs[field_id])
        if error is not None:
            errors.append(error)
        else:
            normalized[field_id] = normalized_value

    if not partial:
        for field_id in known_field_ids:
            if field_id not in answers:
                errors.append(
                    _err(field_id, "MISSING_REQUIRED", "This required answer is missing.")
                )
            elif isinstance(answers.get(field_id), str) and not str(answers[field_id]).strip():
                # Already reported as EMPTY_VALUE/INVALID by _validate_single;
                # avoid double-reporting.
                if not any(e["field"] == field_id for e in errors):
                    errors.append(_err(field_id, "MISSING_REQUIRED", "This required answer is missing."))

    if errors:
        raise IntakeFieldError(errors)
    return normalized


def validate_submission_answers(
    db: Session,
    submission: models.Grievance | Any,
) -> dict[str, Any] | None:
    """Validate ``submission.answers_json`` against the active snapshot.

    Returns the normalized answers dict to persist, or None when the payload
    carried no answers. Returns the raw dict unchanged when no policy is
    active. Raises IntakeFieldError on validation failure.
    """
    answers = getattr(submission, "answers_json", None)
    active = get_active_intake_policy(db)
    if active is None:
        # No active versioned policy: preserve legacy intake behavior exactly.
        if answers is None:
            return None
        return dict(answers) if isinstance(answers, dict) else answers
    _pointer, _snapshot, policy = active
    category_id = resolve_submission_category(policy, submission)
    # A missing answers_json is treated as an empty answer set so required
    # policy fields cannot be bypassed by omitting the key entirely.
    return validate_answers_against_policy(policy, category_id, answers)


def stored_answers(grievance: models.Grievance) -> dict[str, Any]:
    value = getattr(grievance, "answers_json", None)
    return dict(value) if isinstance(value, dict) else {}


def merge_answers(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    merged = dict(existing)
    merged.update(incoming)
    return merged
