"""Extension 01 Phase 5: policy-driven escalation workflow.

Evaluates configured ``escalation_hours`` (e.g. V4 ``"12|6"``) for grievances
under the active versioned policy snapshot. Runs inside the existing SLA
evaluation pass — no parallel scheduler is created.

Triggers (each counted at most once per grievance):
- ``MISSED_DEADLINE``: anchored at the grievance's original ``due_at``.
- ``DISPUTE``: anchored at the latest recorded reopen (dispute) event.

Levels:
- Level 1 ``SUPERVISOR`` after the first configured hour count.
- Level 2 ``SENIOR_OFFICER`` after the cumulative hour counts.
- ``HUMAN_INTERVENTION`` flag once the top configured level is reached and
  the grievance is still unresolved.

Guarantees:
- Grievance ``created_at`` and ``due_at`` are never modified; overall age is
  never reset.
- Every escalation/notification uses a deterministic idempotency key, so
  repeated evaluations cannot duplicate records or notifications.
- When no versioned policy is active (or registry tables are absent), this is
  a no-op and legacy SLA behavior is fully preserved.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

import models
import sla_monitoring
from intake_fields import resolve_submission_category
from policy_application import (
    DEFAULT_ESCALATION_HOURS,
    load_snapshot_policy,
    resolve_effective_policy,
)
from policy_registry import get_active_policy

logger = logging.getLogger(__name__)

TRIGGER_MISSED_DEADLINE = "MISSED_DEADLINE"
TRIGGER_DISPUTE = "DISPUTE"

LEVEL_SUPERVISOR = "SUPERVISOR"
LEVEL_SENIOR_OFFICER = "SENIOR_OFFICER"
LEVEL_HUMAN_INTERVENTION = "HUMAN_INTERVENTION"

TERMINAL_STATUS = "Resolved"
ADMIN_QUEUE_RECIPIENT = "District SLA Admin Queue"
_ESCALATION_HOURS_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*\|\s*(\d+(?:\.\d+)?)\s*$")


def parse_escalation_hours(value: str | None) -> list[float]:
    """Parse ``"H1|H2"`` into cumulative-hour checkpoints [h1, h1+h2]."""
    if not value:
        return []
    match = _ESCALATION_HOURS_RE.fullmatch(value)
    if not match:
        return []
    first, second = float(match.group(1)), float(match.group(2))
    if first <= 0 or second <= 0:
        return []
    return [first, first + second]


def _ensure_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _dispute_anchor(db: Session, grievance: models.Grievance) -> datetime | None:
    """Latest recorded reopen/dispute timestamp for this grievance."""
    row = (
        db.query(models.StatusHistory.changed_at)
        .filter(
            models.StatusHistory.grievance_pk == grievance.id,
            models.StatusHistory.new_status == "Reopened",
        )
        .order_by(models.StatusHistory.id.desc())
        .first()
    )
    return _ensure_utc(row[0]) if row else None


def _trigger_anchors(
    db: Session, grievance: models.Grievance, now: datetime
) -> dict[str, datetime | None]:
    anchors: dict[str, datetime | None] = {
        TRIGGER_MISSED_DEADLINE: None,
        TRIGGER_DISPUTE: _dispute_anchor(db, grievance),
    }
    due_at = _ensure_utc(getattr(grievance, "due_at", None))
    if due_at is not None and due_at < now:
        anchors[TRIGGER_MISSED_DEADLINE] = due_at
    return anchors


def _level_specs(checkpoints: list[float]) -> list[tuple[str, float]]:
    """Map cumulative-hour checkpoints to named escalation levels."""
    names = [LEVEL_SUPERVISOR, LEVEL_SENIOR_OFFICER]
    return [
        (names[index] if index < len(names) else f"LEVEL_{index + 1}", hours)
        for index, hours in enumerate(checkpoints)
    ]


def _recipient_for_level(
    db: Session, grievance: models.Grievance, level: str
) -> tuple[str, str, str]:
    """Return (recipient_role, recipient_name, notification_status)."""
    if level == LEVEL_SUPERVISOR:
        contact = sla_monitoring._directory_contact(
            db, grievance, prefer_supervisor=True
        )
        if contact is not None:
            return (
                "Supervisor",
                contact.officer_name,
                "DELIVERED_DEV_MOCK",
            )
        return ("AdminEscalationQueue", ADMIN_QUEUE_RECIPIENT, "QUEUED_ADMIN_REVIEW")
    if level == LEVEL_SENIOR_OFFICER:
        return ("SeniorOfficerQueue", ADMIN_QUEUE_RECIPIENT, "QUEUED_ADMIN_REVIEW")
    return ("HumanInterventionQueue", ADMIN_QUEUE_RECIPIENT, "QUEUED_ADMIN_REVIEW")


def _record_escalation(
    db: Session,
    grievance: models.Grievance,
    *,
    trigger: str,
    level: str,
    hours_elapsed: float,
    anchor: datetime,
    now: datetime,
    policy_version: str,
) -> models.SLAEscalation | None:
    idempotency_key = (
        f"policy-escalation:{grievance.grievance_id}:{trigger}:{level}"
    )
    existing = (
        db.query(models.SLAEscalation)
        .filter(models.SLAEscalation.idempotency_key == idempotency_key)
        .first()
    )
    if existing is not None:
        return None

    recipient_role, recipient_name, notification_status = _recipient_for_level(
        db, grievance, level
    )
    message = (
        f"[DEV MOCK] Policy escalation {level} ({trigger}) for grievance "
        f"{grievance.grievance_id}: {hours_elapsed:.1f} hour(s) since "
        f"{anchor.isoformat()} under policy {policy_version}."
    )
    notification = sla_monitoring._create_notification(
        db,
        grievance,
        alert_type=f"POLICY_ESC_{trigger}_{level}",
        recipient_role=recipient_role,
        recipient_name=recipient_name,
        message=message,
    )
    if notification_status != "QUEUED_ADMIN_REVIEW":
        notification_status = notification.delivery_status

    escalation = models.SLAEscalation(
        grievance_id=grievance.grievance_id,
        escalation_level=f"POLICY_{level}",
        recipient_name=recipient_name,
        notification_status=notification_status,
        idempotency_key=idempotency_key,
        action_result=(
            f"trigger={trigger}; level={level}; anchor={anchor.isoformat()}; "
            f"policy_version={policy_version}; evaluated_at={now.isoformat()}"
        ),
    )
    try:
        with db.begin_nested():
            db.add(escalation)
            db.flush()
    except IntegrityError:
        existing = (
            db.query(models.SLAEscalation)
            .filter(models.SLAEscalation.idempotency_key == idempotency_key)
            .first()
        )
        if existing is None:
            raise
        return None
    return escalation


def evaluate_policy_escalations(
    db: Session,
    grievance: models.Grievance,
    now: datetime,
) -> list[models.SLAEscalation]:
    """Evaluate configured escalation levels for one grievance.

    Safe to call inside the SLA evaluation transaction: all work happens in a
    nested savepoint and any failure (including missing registry tables)
    rolls back only this evaluation.
    """
    current_time = _ensure_utc(now) or datetime.now(timezone.utc)
    created: list[models.SLAEscalation] = []
    try:
        with db.begin_nested():
            # Query the registry directly: get_active_intake_policy() calls
            # db.rollback() when registry tables are absent, which would
            # destroy the caller's outer transaction (e.g. grievance
            # creation). Inside this savepoint a SQLAlchemyError is contained.
            active = get_active_policy(db)
            if active is None:
                return []
            _pointer, snapshot = active
            policy = load_snapshot_policy(snapshot)
            if grievance.status == TERMINAL_STATUS:
                return []
            category_id = resolve_submission_category(policy, grievance)
            if category_id is None:
                return []
            effective = resolve_effective_policy(grievance, policy)
            checkpoints = parse_escalation_hours(effective.escalation_hours)
            if not checkpoints:
                return []

            anchors = _trigger_anchors(db, grievance, current_time)
            levels = _level_specs(checkpoints)
            top_hours = checkpoints[-1]

            for trigger, anchor in anchors.items():
                if anchor is None:
                    continue
                elapsed_hours = (current_time - anchor).total_seconds() / 3600.0
                if elapsed_hours < 0:
                    continue
                for level, threshold in levels:
                    if elapsed_hours < threshold:
                        continue
                    record = _record_escalation(
                        db,
                        grievance,
                        trigger=trigger,
                        level=level,
                        hours_elapsed=elapsed_hours,
                        anchor=anchor,
                        now=current_time,
                        policy_version=snapshot.version,
                    )
                    if record is not None:
                        created.append(record)
                # Top level reached and grievance still unresolved: flag
                # human intervention once (idempotent via escalation key).
                if elapsed_hours >= top_hours:
                    flag = _flag_human_intervention(
                        db,
                        grievance,
                        trigger=trigger,
                        anchor=anchor,
                        elapsed_hours=elapsed_hours,
                        now=current_time,
                        policy_version=snapshot.version,
                    )
                    if flag is not None:
                        created.append(flag)
    except SQLAlchemyError:
        logger.debug("Policy escalation evaluation skipped (unavailable).")
        return []
    return created


def _flag_human_intervention(
    db: Session,
    grievance: models.Grievance,
    *,
    trigger: str,
    anchor: datetime,
    elapsed_hours: float,
    now: datetime,
    policy_version: str,
) -> models.SLAEscalation | None:
    idempotency_key = (
        f"policy-escalation:{grievance.grievance_id}:{trigger}:{LEVEL_HUMAN_INTERVENTION}"
    )
    existing = (
        db.query(models.SLAEscalation)
        .filter(models.SLAEscalation.idempotency_key == idempotency_key)
        .first()
    )
    if existing is not None:
        return None

    reason = (
        f"policy_escalation_top_level: trigger={trigger} unresolved after "
        f"{elapsed_hours:.1f} hour(s) (policy {policy_version})"
    )
    if not grievance.requires_human_review:
        grievance.requires_human_review = True
    existing_reason = (grievance.review_reason or "").strip()
    if reason not in existing_reason:
        grievance.review_reason = (
            f"{existing_reason}; {reason}" if existing_reason else reason
        )
    db.add(
        models.AuditLog(
            action="POLICY_ESCALATION_HUMAN_INTERVENTION",
            entity_type="grievance",
            entity_id=grievance.grievance_id,
            performed_by="Policy Escalation",
            details=(
                f"trigger={trigger}; anchor={anchor.isoformat()}; "
                f"elapsed_hours={elapsed_hours:.2f}; policy_version={policy_version}"
            ),
            status="SUCCESS",
        )
    )

    recipient_role, recipient_name, notification_status = _recipient_for_level(
        db, grievance, LEVEL_HUMAN_INTERVENTION
    )
    message = (
        f"[DEV MOCK] Human intervention required for grievance "
        f"{grievance.grievance_id}: policy escalation top level reached "
        f"({trigger}, {elapsed_hours:.1f} hour(s) since {anchor.isoformat()})."
    )
    notification = sla_monitoring._create_notification(
        db,
        grievance,
        alert_type=f"POLICY_ESC_{trigger}_{LEVEL_HUMAN_INTERVENTION}",
        recipient_role=recipient_role,
        recipient_name=recipient_name,
        message=message,
    )
    escalation = models.SLAEscalation(
        grievance_id=grievance.grievance_id,
        escalation_level=f"POLICY_{LEVEL_HUMAN_INTERVENTION}",
        recipient_name=recipient_name,
        notification_status=notification.delivery_status,
        idempotency_key=idempotency_key,
        action_result=(
            f"trigger={trigger}; level={LEVEL_HUMAN_INTERVENTION}; "
            f"anchor={anchor.isoformat()}; policy_version={policy_version}; "
            f"requires_human_review set at {now.isoformat()}"
        ),
    )
    try:
        with db.begin_nested():
            db.add(escalation)
            db.flush()
    except IntegrityError:
        existing = (
            db.query(models.SLAEscalation)
            .filter(models.SLAEscalation.idempotency_key == idempotency_key)
            .first()
        )
        if existing is None:
            raise
        return None
    return escalation
