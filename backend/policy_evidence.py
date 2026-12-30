"""Extension 01 Phase 5: policy-driven evidence handling.

Resolves the active snapshot's ``evidence_mode`` for a grievance's category
and enforces resolution-time evidence requirements:

- ``before_after``: at least one "before" and one "after" photo must be
  attached to the grievance before it can be resolved.
- ``officer_note``: a non-empty officer note must be recorded.
- Any other/absent mode (including V1/V2 or no active policy): no extra
  requirement — legacy behavior is preserved.

Uploaded photos are private evidence only; they are never sent to any AI
model. Missing evidence never silently resolves a grievance: resolution
attempts are rejected with explicit field-level blockers.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

import models
from intake_fields import get_active_intake_policy, resolve_submission_category
from policy_application import resolve_effective_policy

EVIDENCE_ROLE_BEFORE = "before"
EVIDENCE_ROLE_AFTER = "after"
EVIDENCE_ROLE_GENERAL = "general"
VALID_EVIDENCE_ROLES = frozenset(
    {EVIDENCE_ROLE_BEFORE, EVIDENCE_ROLE_AFTER, EVIDENCE_ROLE_GENERAL}
)

EVIDENCE_MODE_BEFORE_AFTER = "before_after"
EVIDENCE_MODE_OFFICER_NOTE = "officer_note"


def get_active_evidence_mode(db: Session, grievance: models.Grievance) -> str | None:
    """Return the active snapshot's evidence_mode for this grievance's category.

    Returns None when no versioned policy is active, the category cannot be
    resolved, or the category defines no evidence_mode.
    """
    try:
        active = get_active_intake_policy(db)
    except SQLAlchemyError:
        db.rollback()
        return None
    if active is None:
        return None
    _pointer, _snapshot, policy = active
    category_id = resolve_submission_category(policy, grievance)
    if category_id is None:
        return None
    return resolve_effective_policy(grievance, policy).evidence_mode


def evidence_role_for_registration(db: Session, grievance: Any) -> str | None:
    """Role to stamp on citizen-uploaded photos at registration time.

    before_after categories treat complaint-time photos as "before" evidence;
    every other mode leaves the role unset (general evidence).
    """
    mode = get_active_evidence_mode(db, grievance)
    if mode == EVIDENCE_MODE_BEFORE_AFTER:
        return EVIDENCE_ROLE_BEFORE
    return None


def resolution_evidence_blockers(db: Session, grievance: models.Grievance) -> list[str]:
    """Return machine-readable codes for unmet policy evidence requirements.

    Empty list means resolution is not blocked by evidence policy (including
    when no versioned policy is active).
    """
    try:
        active = get_active_intake_policy(db)
    except SQLAlchemyError:
        db.rollback()
        return []
    if active is None:
        return []
    _pointer, _snapshot, policy = active
    category_id = resolve_submission_category(policy, grievance)
    if category_id is None:
        return []
    mode = resolve_effective_policy(grievance, policy).evidence_mode

    blockers: list[str] = []
    if mode == EVIDENCE_MODE_BEFORE_AFTER:
        roles = {
            row[0]
            for row in db.query(models.GrievanceEvidence.evidence_role)
            .filter(models.GrievanceEvidence.grievance_id == grievance.grievance_id)
            .all()
        }
        if EVIDENCE_ROLE_BEFORE not in roles:
            blockers.append("EVIDENCE_BEFORE_MISSING")
        if EVIDENCE_ROLE_AFTER not in roles:
            blockers.append("EVIDENCE_AFTER_MISSING")
    elif mode == EVIDENCE_MODE_OFFICER_NOTE:
        note = (getattr(grievance, "officer_note", None) or "").strip()
        if not note:
            blockers.append("OFFICER_NOTE_MISSING")
    return blockers
