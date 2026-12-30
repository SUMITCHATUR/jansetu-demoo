"""Extension 07: default escalation path when no versioned policy is active.

Runs inside the existing SLA evaluation pass (no parallel scheduler) and only
when ``get_active_policy`` returns ``None`` — i.e. there is no active
versioned policy snapshot. When a snapshot (V1–V4+) is active,
``policy_escalation.evaluate_policy_escalations`` remains the sole owner and
this module is a no-op.

Triggers:
- ``MISSED_DEADLINE``: anchored at the grievance's original ``due_at``.
- ``DISPUTE``: anchored at the latest recorded reopen; only evaluated once
  ``reopen_count >= REPEAT_REOPEN_THRESHOLD`` (2). The first reopen keeps the
  existing normal citizen dispute flow.

Levels mirror the policy path: ``SUPERVISOR`` then ``SENIOR_OFFICER`` at the
cumulative checkpoints of ``DEFAULT_ESCALATION_HOURS`` ("24|12"), and a
``HUMAN_INTERVENTION`` flag once the top checkpoint is reached while the
grievance is still unresolved.

Guarantees:
- ``created_at``, ``due_at``, grievance ID, evidence and status history are
  never modified; overall age is never reset.
- Every escalation/notification/audit uses deterministic idempotency keys
  prefixed ``default-escalation:`` so repeated evaluations — including
  repeated reopens for the same trigger+level — cannot duplicate records.
- All work happens inside a nested savepoint; failures roll back only this
  evaluation and never affect legacy SLA state.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

import models
import sla_monitoring
from policy_application import DEFAULT_ESCALATION_HOURS
from policy_escalation import (
    LEVEL_HUMAN_INTERVENTION,
    LEVEL_SENIOR_OFFICER,
    LEVEL_SUPERVISOR,
    _ensure_utc,
    _level_specs,
    parse_escalation_hours,
)
from policy_registry import get_active_policy

logger = logging.getLogger(__name__)

TRIGGER_MISSED_DEADLINE = "MISSED_DEADLINE"
TRIGGER_DISPUTE = "DISPUTE"
REPEAT_REOPEN_THRESHOLD = 2

TERMINAL_STATUS = "Resolved"
ADMIN_QUEUE_RECIPIENT = "District SLA Admin Queue"
DEFAULT_POLICY_LABEL = "default(no active policy)"

# Read-only escalation-tier derivation from existing sla_escalations rows.
_TIER_RANK = {
    "OFFICER": 1,
    "SUPERVISOR": 2,
    "SENIOR_OFFICER": 3,
    "HUMAN_INTERVENTION": 4,
}
_TIER_KEYWORDS = (
    ("HUMAN_INTERVENTION", ("HUMAN_INTERVENTION",)),
    ("SENIOR_OFFICER", ("SENIOR_OFFICER",)),
    ("SUPERVISOR", ("SUPERVISOR",)),
    ("OFFICER", ("RESPONSIBLE_OFFICER", "ADMIN_QUEUE")),
)


def _active_policy_exists(db: Session) -> bool:
    """True when a versioned policy snapshot is active.

    Registry tables may be absent on non-demo databases; any failure is
    treated as "no active policy" inside the caller's savepoint.
    """
    try:
        return get_active_policy(db) is not None
    except SQLAlchemyError:
        return False


def _dispute_anchor(db: Session, grievance: models.Grievance) -> datetime | None:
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
        TRIGGER_DISPUTE: None,
    }
    due_at = _ensure_utc(getattr(grievance, "due_at", None))
    if due_at is not None and due_at < now:
        anchors[TRIGGER_MISSED_DEADLINE] = due_at
    if (getattr(grievance, "reopen_count", 0) or 0) >= REPEAT_REOPEN_THRESHOLD:
        anchors[TRIGGER_DISPUTE] = _dispute_anchor(db, grievance)
    return anchors


def _recipient_for_level(
    db: Session, grievance: models.Grievance, level: str
) -> tuple[str, str, str]:
    if level == LEVEL_SUPERVISOR:
        contact = sla_monitoring._directory_contact(
            db, grievance, prefer_supervisor=True
        )
        if contact is not None:
            return ("Supervisor", contact.officer_name, "DELIVERED_DEV_MOCK")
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
) -> models.SLAEscalation | None:
    idempotency_key = (
        f"default-escalation:{grievance.grievance_id}:{trigger}:{level}"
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
        f"[DEV MOCK] Default escalation {level} ({trigger}) for grievance "
        f"{grievance.grievance_id}: {hours_elapsed:.1f} hour(s) since "
        f"{anchor.isoformat()}; no active versioned policy ({DEFAULT_POLICY_LABEL})."
    )
    notification = sla_monitoring._create_notification(
        db,
        grievance,
        alert_type=f"DEFAULT_ESC_{trigger}_{level}",
        recipient_role=recipient_role,
        recipient_name=recipient_name,
        message=message,
    )
    if notification_status != "QUEUED_ADMIN_REVIEW":
        notification_status = notification.delivery_status

    escalation = models.SLAEscalation(
        grievance_id=grievance.grievance_id,
        escalation_level=f"DEFAULT_{level}",
        recipient_name=recipient_name,
        notification_status=notification_status,
        idempotency_key=idempotency_key,
        action_result=(
            f"trigger={trigger}; level={level}; anchor={anchor.isoformat()}; "
            f"policy_version={DEFAULT_POLICY_LABEL}; "
            f"reopen_count={getattr(grievance, 'reopen_count', 0) or 0}; "
            f"evaluated_at={now.isoformat()}"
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


def _flag_human_intervention(
    db: Session,
    grievance: models.Grievance,
    *,
    trigger: str,
    anchor: datetime,
    elapsed_hours: float,
    now: datetime,
) -> models.SLAEscalation | None:
    idempotency_key = (
        f"default-escalation:{grievance.grievance_id}:{trigger}:{LEVEL_HUMAN_INTERVENTION}"
    )
    existing = (
        db.query(models.SLAEscalation)
        .filter(models.SLAEscalation.idempotency_key == idempotency_key)
        .first()
    )
    if existing is not None:
        return None

    reason = (
        f"default_escalation_top_level: trigger={trigger} unresolved after "
        f"{elapsed_hours:.1f} hour(s) (no active policy)"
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
            action="DEFAULT_ESCALATION_HUMAN_INTERVENTION",
            entity_type="grievance",
            entity_id=grievance.grievance_id,
            performed_by="Default Escalation",
            details=(
                f"trigger={trigger}; anchor={anchor.isoformat()}; "
                f"elapsed_hours={elapsed_hours:.2f}; reopen_count="
                f"{getattr(grievance, 'reopen_count', 0) or 0}"
            ),
            status="SUCCESS",
        )
    )

    recipient_role, recipient_name, _ = _recipient_for_level(
        db, grievance, LEVEL_HUMAN_INTERVENTION
    )
    message = (
        f"[DEV MOCK] Human intervention required for grievance "
        f"{grievance.grievance_id}: default escalation top level reached "
        f"({trigger}, {elapsed_hours:.1f} hour(s) since {anchor.isoformat()})."
    )
    notification = sla_monitoring._create_notification(
        db,
        grievance,
        alert_type=f"DEFAULT_ESC_{trigger}_{LEVEL_HUMAN_INTERVENTION}",
        recipient_role=recipient_role,
        recipient_name=recipient_name,
        message=message,
    )
    escalation = models.SLAEscalation(
        grievance_id=grievance.grievance_id,
        escalation_level=f"DEFAULT_{LEVEL_HUMAN_INTERVENTION}",
        recipient_name=recipient_name,
        notification_status=notification.delivery_status,
        idempotency_key=idempotency_key,
        action_result=(
            f"trigger={trigger}; level={LEVEL_HUMAN_INTERVENTION}; "
            f"anchor={anchor.isoformat()}; policy_version={DEFAULT_POLICY_LABEL}; "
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


def evaluate_default_escalations(
    db: Session,
    grievance: models.Grievance,
    now: datetime,
) -> list[models.SLAEscalation]:
    """Evaluate default escalation levels for one grievance.

    No-op when a versioned policy snapshot is active or the grievance is
    resolved. Safe inside the SLA evaluation transaction: all work happens in
    a nested savepoint and any failure is contained.
    """
    current_time = _ensure_utc(now) or datetime.now(timezone.utc)
    created: list[models.SLAEscalation] = []
    try:
        with db.begin_nested():
            if _active_policy_exists(db):
                return []
            if grievance.status == TERMINAL_STATUS:
                return []
            checkpoints = parse_escalation_hours(DEFAULT_ESCALATION_HOURS)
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
                    )
                    if record is not None:
                        created.append(record)
                if elapsed_hours >= top_hours:
                    flag = _flag_human_intervention(
                        db,
                        grievance,
                        trigger=trigger,
                        anchor=anchor,
                        elapsed_hours=elapsed_hours,
                        now=current_time,
                    )
                    if flag is not None:
                        created.append(flag)
    except SQLAlchemyError:
        logger.debug("Default escalation evaluation skipped (unavailable).")
        return []
    return created


def get_escalation_tier(db: Session, grievance: models.Grievance) -> str:
    """Derive the highest active escalation tier from existing records.

    Read-only; covers legacy SLA escalations, policy escalations and default
    escalations. Returns one of OFFICER / SUPERVISOR / SENIOR_OFFICER /
    HUMAN_INTERVENTION / NONE.
    """
    rows = (
        db.query(models.SLAEscalation.escalation_level)
        .filter(models.SLAEscalation.grievance_id == grievance.grievance_id)
        .all()
    )
    best = "NONE"
    best_rank = 0
    for (level,) in rows:
        level_name = level or ""
        for tier, keywords in _TIER_KEYWORDS:
            if any(keyword in level_name for keyword in keywords):
                rank = _TIER_RANK[tier]
                if rank > best_rank:
                    best = tier
                    best_rank = rank
                break
    return best


def attach_queue_indicators(
    db: Session,
    grievance: models.Grievance,
    response: Any,
) -> None:
    """Populate reopen_count/escalation_tier on officer/admin responses."""
    response.reopen_count = getattr(grievance, "reopen_count", 0) or 0
    response.escalation_tier = get_escalation_tier(db, grievance)
