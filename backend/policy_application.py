"""Phase 3: apply active versioned policy snapshots to existing grievances.

Recomputes each open grievance's effective department, SLA deadline and
intake/evidence configuration under the currently active policy snapshot.

Guarantees:
- The deadline is always ``grievance.created_at + effective_sla_days``
  (calendar days) — never measured from activation time.
- Grievance ID, ``created_at``, tracking credential hash, complaint text and
  all prior status history are preserved; no replacement grievance is created.
- Master safety protections (sensitive / identity_hiding) always force human
  review; a local rule can add review but never remove master protections.
- Application is idempotent per (grievance_id, policy_version) and fully
  transactional — any failure rolls back the whole operation.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.orm import Session

import models
from policy_registry import (
    PolicyApplication,
    PolicySnapshot,
    get_active_policy,
)

logger = logging.getLogger(__name__)

TERMINAL_STATUS = "Resolved"
DEFAULT_ESCALATION_HOURS = "24|12"
MAX_BATCH_LIMIT = 200
DEFAULT_BATCH_LIMIT = 50
MAX_PREVIEW_ITEMS = 100

_CATEGORY_ID_RE = re.compile(r"\bC\d{3,}\b", re.IGNORECASE)


class PolicyApplicationError(RuntimeError):
    """Raised when policy application cannot proceed safely."""


# ---------------------------------------------------------------------------
# Snapshot parsing
# ---------------------------------------------------------------------------


def _read_csv(text: str) -> list[dict[str, str]]:
    reader = csv.DictReader(io.StringIO((text or "").lstrip("\ufeff")))
    return [
        {key: (value or "") for key, value in row.items() if key is not None}
        for row in reader
    ]


@dataclass
class SnapshotPolicy:
    """Parsed in-memory view of one immutable policy snapshot."""

    version: str
    categories: dict[str, dict[str, str]]
    departments: dict[str, dict[str, str]]
    local_rules: dict[tuple[str, str], dict[str, str]]
    fields: dict[str, dict[str, str]]
    talukas: frozenset[str]


def load_snapshot_policy(snapshot: PolicySnapshot) -> SnapshotPolicy:
    categories = {
        row["category_id"].strip(): row
        for row in _read_csv(snapshot.grievance_category_master_text)
        if row.get("category_id", "").strip()
    }
    departments = {
        row["department_id"].strip(): row
        for row in _read_csv(snapshot.department_directory_text)
        if row.get("department_id", "").strip()
    }
    local_rules: dict[tuple[str, str], dict[str, str]] = {}
    talukas: set[str] = set()
    for row in _read_csv(snapshot.local_rules_text):
        cid = row.get("category_id", "").strip()
        taluka = row.get("taluka", "").strip()
        if cid and taluka:
            local_rules[(cid, taluka.lower())] = row
            talukas.add(taluka)
    fields = {
        row["field_id"].strip(): row
        for row in _read_csv(snapshot.fields_text)
        if row.get("field_id", "").strip()
    }
    return SnapshotPolicy(
        version=snapshot.version,
        categories=categories,
        departments=departments,
        local_rules=local_rules,
        fields=fields,
        talukas=frozenset(talukas),
    )


# ---------------------------------------------------------------------------
# Effective policy resolution
# ---------------------------------------------------------------------------


@dataclass
class EffectivePolicy:
    category_id: str | None
    department_id: str | None
    department_name: str | None
    sla_days: int | None
    requires_human_review: bool
    review_reason: str | None
    required_fields: list[str]
    evidence_mode: str | None
    escalation_hours: str
    matched_local_rule: bool
    jurisdiction_verified: bool
    taluka: str | None
    issues: list[str] = field(default_factory=list)


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _resolve_category_id(grievance: models.Grievance, policy: SnapshotPolicy) -> str | None:
    direct = (getattr(grievance, "category_id", None) or "").strip()
    if direct and direct in policy.categories:
        return direct
    category_text = (getattr(grievance, "category", None) or "").strip()
    match = _CATEGORY_ID_RE.search(category_text)
    if match and match.group(0).upper() in {
        cid.upper() for cid in policy.categories
    }:
        for cid in policy.categories:
            if cid.upper() == match.group(0).upper():
                return cid
    normalized = category_text.lower()
    for cid, row in policy.categories.items():
        if (row.get("category") or "").strip().lower() == normalized:
            return cid
    return None


def extract_taluka(grievance: models.Grievance, policy: SnapshotPolicy) -> tuple[str | None, list[str]]:
    """Match the grievance location/landmark against known taluka names.

    Returns (canonical_taluka, issues). Exactly one match is required; zero or
    multiple matches yield no rule override and an explicit issue note.
    """
    text = " ".join(
        part
        for part in (
            (getattr(grievance, "location", None) or ""),
            (getattr(grievance, "landmark", None) or ""),
        )
        if part
    ).lower()
    if not text:
        return None, ["NO_LOCATION_TEXT"]
    matches = sorted(
        taluka for taluka in policy.talukas if re.search(rf"\b{re.escape(taluka.lower())}\b", text)
    )
    if len(matches) == 1:
        return matches[0], []
    if len(matches) > 1:
        return None, ["AMBIGUOUS_TALUKA"]
    return None, ["TALUKA_NOT_IDENTIFIED"]


def resolve_effective_policy(
    grievance: models.Grievance,
    policy: SnapshotPolicy,
) -> EffectivePolicy:
    issues: list[str] = []
    category_id = _resolve_category_id(grievance, policy)
    if category_id is None:
        issues.append("CATEGORY_NOT_FOUND")
        return EffectivePolicy(
            category_id=None,
            department_id=None,
            department_name=None,
            sla_days=None,
            requires_human_review=True,
            review_reason="Policy snapshot has no matching category; human review required.",
            required_fields=[],
            evidence_mode=None,
            escalation_hours=DEFAULT_ESCALATION_HOURS,
            matched_local_rule=False,
            jurisdiction_verified=False,
            taluka=None,
            issues=issues,
        )

    category = policy.categories[category_id]
    department_id = (category.get("responsible_department_id") or "").strip() or None
    department_name = (category.get("responsible_department") or "").strip() or None
    try:
        sla_days = int((category.get("sla_days") or "").strip())
        if sla_days <= 0:
            raise ValueError
    except (ValueError, TypeError):
        sla_days = None
        issues.append("INVALID_MASTER_SLA")

    taluka, taluka_issues = extract_taluka(grievance, policy)
    issues.extend(taluka_issues)

    matched_rule = False
    rule_require_review = False
    if taluka is not None:
        rule = policy.local_rules.get((category_id, taluka.lower()))
        if rule is not None:
            matched_rule = True
            department_id = (rule.get("department_id") or "").strip() or department_id
            try:
                rule_sla = int((rule.get("sla_days") or "").strip())
                if rule_sla > 0:
                    sla_days = rule_sla
                else:
                    issues.append("INVALID_RULE_SLA")
            except (ValueError, TypeError):
                issues.append("INVALID_RULE_SLA")
            rule_require_review = (rule.get("require_review") or "").strip().lower() in {
                "true", "1", "yes",
            }

    department = policy.departments.get(department_id or "")
    if department is None:
        issues.append("DEPARTMENT_NOT_FOUND")
        department_name = None
    else:
        department_name = (department.get("department_name") or "").strip() or department_name

    jurisdiction_verified = False
    if department is not None:
        jtype = (department.get("jurisdiction_type") or "").strip().lower()
        mapping = (department.get("jurisdiction_mapping") or "").lower()
        if "district" in jtype:
            jurisdiction_verified = True
        elif taluka is not None and taluka.lower() in mapping:
            jurisdiction_verified = True

    protected = (category.get("sensitive") or "").strip().lower() in {
        "true", "1", "yes",
    } or (category.get("identity_hiding") or "").strip().lower() in {
        "true", "1", "yes",
    }

    review_reasons: list[str] = []
    if protected:
        review_reasons.append("protected_category")
    if rule_require_review:
        review_reasons.append("local_rule_require_review")
    if not jurisdiction_verified:
        review_reasons.append("jurisdiction_unverified")
    if sla_days is None:
        review_reasons.append("sla_unavailable")
    if department is None:
        review_reasons.append("department_unresolved")

    requires_review = bool(review_reasons)
    review_reason = "; ".join(review_reasons) if review_reasons else None

    required_raw = (category.get("required_fields") or "").strip()
    required_fields = [f.strip() for f in required_raw.split("|") if f.strip()] if required_raw else []
    evidence_mode = (category.get("evidence_mode") or "").strip() or None
    escalation_hours = (category.get("escalation_hours") or "").strip() or DEFAULT_ESCALATION_HOURS

    return EffectivePolicy(
        category_id=category_id,
        department_id=department_id,
        department_name=department_name,
        sla_days=sla_days,
        requires_human_review=requires_review,
        review_reason=review_reason,
        required_fields=required_fields,
        evidence_mode=evidence_mode,
        escalation_hours=escalation_hours,
        matched_local_rule=matched_rule,
        jurisdiction_verified=jurisdiction_verified,
        taluka=taluka,
        issues=issues,
    )


# ---------------------------------------------------------------------------
# Application
# ---------------------------------------------------------------------------


def get_active_snapshot_for_application(db: Session) -> tuple[PolicySnapshot, SnapshotPolicy]:
    """Return the active snapshot and its parsed policy view."""
    active = get_active_policy(db)
    if active is None:
        raise PolicyApplicationError("No active policy version is registered.")
    _pointer, snapshot = active
    return snapshot, load_snapshot_policy(snapshot)


def preview_grievance(
    db: Session,
    grievance: models.Grievance,
    policy: SnapshotPolicy,
) -> dict[str, Any]:
    effective = resolve_effective_policy(grievance, policy)
    new_due_at = (
        _ensure_utc(grievance.created_at) + timedelta(days=effective.sla_days)
        if effective.sla_days
        else None
    )
    return {
        "grievance_id": grievance.grievance_id,
        "policy_version": policy.version,
        "current": {
            "category_id": getattr(grievance, "category_id", None),
            "department_id": getattr(grievance, "department_id", None),
            "department": getattr(grievance, "department", None),
            "sla_days": getattr(grievance, "sla_days", None),
            "due_at": grievance.due_at.isoformat() if grievance.due_at else None,
            "status": grievance.status,
        },
        "effective": {
            "category_id": effective.category_id,
            "department_id": effective.department_id,
            "department_name": effective.department_name,
            "sla_days": effective.sla_days,
            "due_at": new_due_at.isoformat() if new_due_at else None,
            "requires_human_review": effective.requires_human_review,
            "review_reason": effective.review_reason,
            "required_fields": effective.required_fields,
            "evidence_mode": effective.evidence_mode,
            "escalation_hours": effective.escalation_hours,
            "matched_local_rule": effective.matched_local_rule,
            "taluka": effective.taluka,
            "jurisdiction_verified": effective.jurisdiction_verified,
        },
        "issues": effective.issues,
        "terminal": grievance.status == TERMINAL_STATUS,
    }


def _existing_application(
    db: Session, grievance_id: str, version: str
) -> PolicyApplication | None:
    return (
        db.query(PolicyApplication)
        .filter(
            PolicyApplication.grievance_id == grievance_id,
            PolicyApplication.policy_version == version,
        )
        .one_or_none()
    )


def apply_policy_to_grievance(
    db: Session,
    grievance: models.Grievance,
    snapshot: PolicySnapshot,
    policy: SnapshotPolicy,
    *,
    applied_by: str,
    idempotency_key: str | None = None,
) -> PolicyApplication:
    """Apply the active snapshot to one grievance, idempotently.

    Caller owns the transaction; this function flushes but never commits.
    """
    existing = _existing_application(db, grievance.grievance_id, snapshot.version)
    if existing is not None:
        return existing

    effective = resolve_effective_policy(grievance, policy)
    now = datetime.now(timezone.utc)

    # Terminal records keep completed history intact: record the evaluation
    # but never mutate the grievance.
    if grievance.status == TERMINAL_STATUS:
        application = PolicyApplication(
            grievance_id=grievance.grievance_id,
            policy_version=snapshot.version,
            snapshot_id=snapshot.id,
            outcome="SKIPPED_TERMINAL",
            previous_department_id=getattr(grievance, "department_id", None),
            effective_department_id=effective.department_id,
            previous_sla_days=getattr(grievance, "sla_days", None),
            effective_sla_days=effective.sla_days,
            previous_due_at=grievance.due_at,
            new_due_at=None,
            requires_human_review=effective.requires_human_review,
            review_reason=effective.review_reason,
            effective_policy={
                "category_id": effective.category_id,
                "required_fields": effective.required_fields,
                "evidence_mode": effective.evidence_mode,
                "escalation_hours": effective.escalation_hours,
                "matched_local_rule": effective.matched_local_rule,
                "taluka": effective.taluka,
                "jurisdiction_verified": effective.jurisdiction_verified,
                "issues": effective.issues,
            },
            applied_by=applied_by,
            applied_at=now,
            idempotency_key=idempotency_key,
        )
        db.add(application)
        db.flush()
        return application
    created_at = _ensure_utc(grievance.created_at)
    new_due_at = (
        created_at + timedelta(days=effective.sla_days)
        if effective.sla_days
        else None
    )

    previous_department_id = getattr(grievance, "department_id", None)
    previous_sla_days = getattr(grievance, "sla_days", None)
    previous_due_at = grievance.due_at
    department_changed = (
        effective.department_id is not None
        and effective.department_id != previous_department_id
    )

    if grievance.status != TERMINAL_STATUS and effective.department_id is not None:
        grievance.department_id = effective.department_id
        if effective.department_name:
            grievance.department = effective.department_name
        grievance.category_id = effective.category_id or grievance.category_id

    if effective.sla_days is not None:
        grievance.sla_days = effective.sla_days
    if new_due_at is not None:
        grievance.due_at = new_due_at

    # Human-review requirements set by other subsystems (e.g. SLA/policy
    # escalation) must survive a policy application: the effective policy can
    # add a requirement but never clear an existing one.
    prior_requires_review = bool(getattr(grievance, "requires_human_review", False))
    prior_review_reason = (
        (getattr(grievance, "review_reason", None) or "").strip() or None
    )
    merged_requires_review = prior_requires_review or effective.requires_human_review

    grievance.requires_human_review = merged_requires_review
    grievance.review_reason = effective.review_reason or prior_review_reason
    grievance.policy_status = (
        "HUMAN_REVIEW_REQUIRED" if merged_requires_review else "APPROVED"
    )
    grievance.policy_decided_at = now
    evidence_note = (
        f"Applied policy {snapshot.version}: department="
        f"{effective.department_id}, sla_days={effective.sla_days}, "
        f"due_at={new_due_at.isoformat() if new_due_at else None}, "
        f"requires_human_review={effective.requires_human_review}"
    )
    existing_evidence = list(grievance.policy_evidence or [])
    if evidence_note not in existing_evidence:
        grievance.policy_evidence = existing_evidence + [evidence_note]

    old_status = grievance.status
    status_changed = False
    if (
        grievance.status != TERMINAL_STATUS
        and merged_requires_review
        and grievance.status != "Under Review"
    ):
        grievance.status = "Under Review"
        status_changed = True

    if department_changed:
        old_assignment = getattr(grievance, "assigned_officer", None)
        old_assignment_status = getattr(grievance, "officer_assignment_status", None)
        grievance.assigned_officer = None
        grievance.officer_assignment_status = (
            "HUMAN_REVIEW_PENDING"
            if merged_requires_review
            else "PENDING_OFFICER_ASSIGNMENT"
        )
        if grievance.status != "Under Review" and grievance.status != TERMINAL_STATUS:
            if not status_changed:
                old_status = grievance.status
            grievance.status = "Under Review"
            status_changed = True
        db.add(
            models.AuditLog(
                action="OFFICER_ASSIGNMENT_CLEARED",
                entity_type="grievance",
                entity_id=grievance.grievance_id,
                performed_by=applied_by,
                details=json.dumps(
                    {
                        "previous_officer": old_assignment,
                        "previous_assignment_status": old_assignment_status,
                        "new_assignment_status": grievance.officer_assignment_status,
                        "reason": "POLICY_VERSION_APPLICATION_DEPARTMENT_CHANGED",
                        "policy_version": snapshot.version,
                    },
                    ensure_ascii=False,
                ),
                status="SUCCESS",
            )
        )

    if status_changed:
        db.add(
            models.StatusHistory(
                grievance_pk=grievance.id,
                old_status=old_status,
                new_status="Under Review",
                changed_by=f"Policy Application {snapshot.version}",
                note=(
                    f"Policy {snapshot.version} application requires human review."
                    if effective.requires_human_review
                    else f"Policy {snapshot.version} changed department; "
                    "previous officer assignment cleared."
                ),
            )
        )

    outcome = "APPLIED"
    application = PolicyApplication(
        grievance_id=grievance.grievance_id,
        policy_version=snapshot.version,
        snapshot_id=snapshot.id,
        outcome=outcome,
        previous_department_id=previous_department_id,
        effective_department_id=effective.department_id,
        previous_sla_days=previous_sla_days,
        effective_sla_days=effective.sla_days,
        previous_due_at=previous_due_at,
        new_due_at=new_due_at,
        requires_human_review=effective.requires_human_review,
        review_reason=effective.review_reason,
        effective_policy={
            "category_id": effective.category_id,
            "required_fields": effective.required_fields,
            "evidence_mode": effective.evidence_mode,
            "escalation_hours": effective.escalation_hours,
            "matched_local_rule": effective.matched_local_rule,
            "taluka": effective.taluka,
            "jurisdiction_verified": effective.jurisdiction_verified,
            "issues": effective.issues,
        },
        applied_by=applied_by,
        applied_at=now,
        idempotency_key=idempotency_key,
    )
    db.add(application)
    db.flush()

    db.add(
        models.AuditLog(
            action="POLICY_VERSION_APPLIED",
            entity_type="grievance",
            entity_id=grievance.grievance_id,
            performed_by=applied_by,
            details=json.dumps(
                {
                    "policy_version": snapshot.version,
                    "application_id": application.id,
                    "previous_department_id": previous_department_id,
                    "effective_department_id": effective.department_id,
                    "previous_sla_days": previous_sla_days,
                    "effective_sla_days": effective.sla_days,
                    "requires_human_review": effective.requires_human_review,
                    "matched_local_rule": effective.matched_local_rule,
                },
                ensure_ascii=False,
            ),
            status="SUCCESS",
        )
    )
    return application


def get_grievance_for_update(db: Session, grievance_id: str) -> models.Grievance:
    grievance = (
        db.query(models.Grievance)
        .filter(models.Grievance.grievance_id == grievance_id)
        .with_for_update()
        .first()
    )
    if grievance is None:
        raise PolicyApplicationError(f"Grievance '{grievance_id}' not found.")
    return grievance


def open_grievances_query(db: Session):
    return (
        db.query(models.Grievance)
        .filter(models.Grievance.status != TERMINAL_STATUS)
        .order_by(models.Grievance.created_at.asc())
    )


def list_applications(
    db: Session,
    *,
    grievance_id: str | None = None,
    policy_version: str | None = None,
    limit: int = 200,
) -> list[PolicyApplication]:
    query = db.query(PolicyApplication)
    if grievance_id:
        query = query.filter(PolicyApplication.grievance_id == grievance_id)
    if policy_version:
        query = query.filter(PolicyApplication.policy_version == policy_version)
    return query.order_by(PolicyApplication.applied_at.desc()).limit(limit).all()
