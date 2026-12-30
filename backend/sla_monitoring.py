from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import logging
import os
import re
from pathlib import Path
import sys
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import and_, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import models
from observability import observation

_AI_AGENTS_DIR = Path(__file__).resolve().parent.parent / "ai-agents"
if str(_AI_AGENTS_DIR) not in sys.path:
    sys.path.insert(0, str(_AI_AGENTS_DIR))

from policy_agent.engine import _verify_jurisdiction  # noqa: E402
from sla_agent.rules import (  # noqa: E402
    calculate_time_remaining,
    evaluate_sla_status,
)


logger = logging.getLogger("dragon_breath.sla_monitoring")
SLA_STATES = {"ON_TRACK", "AT_RISK", "BREACHED", "SLA_UNAVAILABLE", "RESOLVED"}


@dataclass(frozen=True)
class SLAMonitoringConfig:
    at_risk_window_hours: float
    check_interval_minutes: int
    display_timezone: str


def get_sla_monitoring_config() -> SLAMonitoringConfig:
    try:
        warning_hours = max(
            0.0, min(24 * 365, float(os.getenv("AT_RISK_WINDOW_HOURS", "24")))
        )
    except ValueError:
        warning_hours = 24.0
    try:
        interval = max(1, min(1440, int(os.getenv("SLA_CHECK_INTERVAL_MINUTES", "5"))))
    except ValueError:
        interval = 5
    display_timezone = (os.getenv("SLA_DISPLAY_TIMEZONE") or "Asia/Kolkata").strip()
    try:
        ZoneInfo(display_timezone)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"Unknown SLA_DISPLAY_TIMEZONE: {display_timezone}") from exc
    return SLAMonitoringConfig(
        at_risk_window_hours=warning_hours,
        check_interval_minutes=interval,
        display_timezone=display_timezone,
    )


def ensure_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso_utc(value: datetime | None) -> str | None:
    resolved = ensure_utc(value)
    return resolved.isoformat() if resolved else None


def _has_verified_policy_sla(grievance: models.Grievance) -> bool:
    """Verify the persisted Policy Agent SLA evidence matches the stored deadline."""
    if not getattr(grievance, "category_id", None):
        return False
    if not getattr(grievance, "requires_human_review", False):
        return False

    sla_days = getattr(grievance, "sla_days", None)
    due_at = getattr(grievance, "due_at", None)
    if sla_days is None or not 0 < sla_days <= 365:
        return False
    if due_at is None:
        return False

    evidence = getattr(grievance, "policy_evidence", None)
    if not isinstance(evidence, (list, tuple)):
        return False

    pattern = re.compile(
        r"^SLA duration verified:\s*(\d+)\s+"
        r"(calendar_days|business_days)\s+\(due_at=(.+)\)\.$"
    )
    matches = []
    for item in evidence:
        if not isinstance(item, str):
            continue
        match = pattern.fullmatch(item.strip())
        if match:
            matches.append(match)

    # Ambiguous or duplicate provenance is not accepted.
    if len(matches) != 1:
        return False

    match = matches[0]
    try:
        evidence_days = int(match.group(1))
        evidence_deadline = datetime.fromisoformat(
            match.group(3).replace("Z", "+00:00")
        )
    except (TypeError, ValueError):
        return False

    return (
        evidence_days == sla_days
        and ensure_utc(evidence_deadline) == ensure_utc(due_at)
    )


def get_current_sla_status(
    grievance: models.Grievance,
    now: datetime | None = None,
    *,
    at_risk_window_hours: float | None = None,
) -> str:
    config = get_sla_monitoring_config()
    current_time = ensure_utc(now) or datetime.now(timezone.utc)
    return evaluate_sla_status(
        policy_status=grievance.policy_status,
        sla_days=grievance.sla_days,
        due_at=grievance.due_at,
        grievance_status=grievance.status,
        sla_verified=_has_verified_policy_sla(grievance),
        now=current_time,
        at_risk_window_hours=(
            config.at_risk_window_hours
            if at_risk_window_hours is None
            else at_risk_window_hours
        ),
    )


def _normalized_name(value: str | None) -> str:
    return " ".join((value or "").casefold().split())


def _directory_contact(db: Session, grievance: models.Grievance, prefer_supervisor: bool):
    if not grievance.department or not grievance.location:
        return None
    rows = (
        db.query(models.DepartmentDirectoryEntry)
        .filter(
            models.DepartmentDirectoryEntry.is_active.is_(True),
            models.DepartmentDirectoryEntry.department == grievance.department,
        )
        .order_by(models.DepartmentDirectoryEntry.id.asc())
        .all()
    )
    eligible = [
        row
        for row in rows
        if _verify_jurisdiction(grievance.location, row.jurisdiction)[0]
    ]
    if not eligible:
        return None
    if prefer_supervisor:
        supervisor = next(
            (
                row
                for row in eligible
                if any(term in _normalized_name(row.role) for term in ("supervisor", "manager", "in-charge"))
            ),
            None,
        )
        if supervisor:
            return supervisor
    if grievance.assigned_officer:
        assigned = next(
            (
                row
                for row in eligible
                if _normalized_name(row.officer_name)
                == _normalized_name(grievance.assigned_officer)
            ),
            None,
        )
        if assigned:
            return assigned
    return eligible[0]


def _create_notification(
    db: Session,
    grievance: models.Grievance,
    *,
    alert_type: str,
    recipient_role: str,
    recipient_name: str,
    message: str,
) -> models.Notification:
    with observation(
        "Notification Event",
        metadata={"tool_name": "sla_notification", "outcome": alert_type},
    ) as trace:
        idempotency_key = f"sla-notification:{grievance.grievance_id}:{alert_type}"
        existing = (
            db.query(models.Notification)
            .filter(models.Notification.idempotency_key == idempotency_key)
            .first()
        )
        if existing:
            trace.update(
                metadata={
                    "notification_status": existing.delivery_status,
                    "idempotent_reuse": True,
                }
            )
            return existing
        notification = models.Notification(
            idempotency_key=idempotency_key,
            grievance_id=grievance.grievance_id,
            recipient_role=recipient_role,
            recipient_name=recipient_name,
            channel="DEV_MOCK_ADAPTER",
            delivery_status="DELIVERED_DEV_MOCK",
            message=message,
            payload={
                "event": alert_type,
                "grievance_id": grievance.grievance_id,
                "due_at": _iso_utc(grievance.due_at),
            },
        )
        try:
            with db.begin_nested():
                db.add(notification)
                db.flush()
        except IntegrityError:
            existing = (
                db.query(models.Notification)
                .filter(models.Notification.idempotency_key == idempotency_key)
                .first()
            )
            if existing is None:
                raise
            trace.update(
                metadata={
                    "notification_status": existing.delivery_status,
                    "idempotent_reuse": True,
                }
            )
            return existing
        trace.update(
            metadata={
                "notification_status": notification.delivery_status,
                "idempotent_reuse": False,
            }
        )
        return notification


def generate_sla_alert(
    db: Session,
    grievance: models.Grievance,
    alert_type: str,
    now: datetime,
    *,
    prefer_supervisor: bool = False,
) -> models.SLAAlert:
    if alert_type not in {"AT_RISK", "BREACHED"}:
        raise ValueError(f"Unsupported SLA alert type: {alert_type}")
    idempotency_key = f"sla-alert:{grievance.grievance_id}:{alert_type}"
    existing = (
        db.query(models.SLAAlert)
        .filter(models.SLAAlert.idempotency_key == idempotency_key)
        .first()
    )
    if existing:
        return existing

    contact = (
        None
        if grievance.requires_human_review
        else _directory_contact(db, grievance, prefer_supervisor)
    )
    queued_for_admin = contact is None
    recipient_role = (
        "AdminEscalationQueue"
        if queued_for_admin
        else ("Supervisor" if prefer_supervisor else "DepartmentOfficer")
    )
    recipient_name = "District SLA Admin Queue" if queued_for_admin else contact.officer_name
    remaining = calculate_time_remaining(grievance.due_at, now)
    if alert_type == "AT_RISK":
        time_left = (
            f"{max(0, int(remaining.total_seconds() // 3600))} hour(s)"
            if remaining is not None
            else "unknown"
        )
        message = (
            f"[DEV MOCK] SLA warning: grievance {grievance.grievance_id} is due at "
            f"{_iso_utc(grievance.due_at)} ({time_left} remaining)."
        )
    else:
        message = (
            f"[DEV MOCK] SLA breach: grievance {grievance.grievance_id} passed its verified "
            f"deadline {_iso_utc(grievance.due_at)}."
        )

    notification = _create_notification(
        db,
        grievance,
        alert_type=alert_type,
        recipient_role=recipient_role,
        recipient_name=recipient_name,
        message=message,
    )
    notification_status = (
        "QUEUED_ADMIN_REVIEW" if queued_for_admin else notification.delivery_status
    )
    alert = models.SLAAlert(
        grievance_id=grievance.grievance_id,
        alert_type=alert_type,
        alert_status="OPEN",
        notification_status=notification_status,
        idempotency_key=idempotency_key,
        message=message,
    )
    try:
        with db.begin_nested():
            db.add(alert)
            db.flush()
    except IntegrityError:
        existing = (
            db.query(models.SLAAlert)
            .filter(models.SLAAlert.idempotency_key == idempotency_key)
            .first()
        )
        if existing is None:
            raise
        return existing

    audit_action = "SLA_AT_RISK" if alert_type == "AT_RISK" else "SLA_BREACHED"
    db.add(
        models.AuditLog(
            action=audit_action,
            entity_type="grievance",
            entity_id=grievance.grievance_id,
            performed_by="SLA Monitor",
            details=(
                f"due_at={_iso_utc(grievance.due_at)}; "
                f"recipient={recipient_role}:{recipient_name}; "
                f"notification={notification_status}"
            ),
            status="SUCCESS",
        )
    )

    if queued_for_admin:
        escalation_key = (
            f"sla-escalation:{grievance.grievance_id}:DIRECTORY_UNAVAILABLE"
        )
        existing_escalation = (
            db.query(models.SLAEscalation)
            .filter(models.SLAEscalation.idempotency_key == escalation_key)
            .first()
        )
        if existing_escalation is None:
            db.add(
                models.SLAEscalation(
                    grievance_id=grievance.grievance_id,
                    escalation_level="ADMIN_QUEUE",
                    recipient_name="District SLA Admin Queue",
                    notification_status="QUEUED_ADMIN_REVIEW",
                    idempotency_key=escalation_key,
                    action_result=(
                        "No active responsible officer/supervisor is verified for this "
                        "department and jurisdiction; queued for administrative assignment."
                    ),
                )
            )
            db.add(
                models.AuditLog(
                    action="SLA_DIRECTORY_ASSIGNMENT_WARNING",
                    entity_type="grievance",
                    entity_id=grievance.grievance_id,
                    performed_by="SLA Monitor",
                    details="No verified department directory contact; created admin queue item.",
                    status="SUCCESS",
                )
            )
    return alert


def escalate_breached_grievance(
    db: Session,
    grievance: models.Grievance,
    now: datetime,
) -> models.SLAEscalation:
    alert = generate_sla_alert(
        db, grievance, "BREACHED", now, prefer_supervisor=True
    )
    contact = (
        None
        if grievance.requires_human_review
        else _directory_contact(db, grievance, prefer_supervisor=True)
    )
    if contact is None:
        escalation_key = (
            f"sla-escalation:{grievance.grievance_id}:DIRECTORY_UNAVAILABLE"
        )
        db.flush()
    else:
        escalation_key = f"sla-escalation:{grievance.grievance_id}:BREACHED"
    existing = (
        db.query(models.SLAEscalation)
        .filter(models.SLAEscalation.idempotency_key == escalation_key)
        .first()
    )
    if existing is None and contact is None:
        existing = (
            db.query(models.SLAEscalation)
            .filter(
                models.SLAEscalation.idempotency_key
                == f"sla-escalation:{grievance.grievance_id}:BREACHED"
            )
            .first()
        )
    if existing:
        return existing

    if contact is None:
        recipient = "District SLA Admin Queue"
        level = "ADMIN_QUEUE"
        notification_status = "QUEUED_ADMIN_REVIEW"
        result = (
            "Deadline breached; no verified department directory contact was available. "
            "Queued for authorized administrator review; no contact details were invented."
        )
    else:
        recipient = contact.officer_name
        level = (
            "SUPERVISOR"
            if any(
                term in _normalized_name(contact.role)
                for term in ("supervisor", "manager", "in-charge")
            )
            else "RESPONSIBLE_OFFICER"
        )
        notification_status = alert.notification_status
        result = (
            f"Deadline breached; development mock notification recorded for "
            f"{contact.officer_name} ({contact.officer_id})."
        )

    escalation = models.SLAEscalation(
        grievance_id=grievance.grievance_id,
        escalation_level=level,
        recipient_name=recipient,
        notification_status=notification_status,
        idempotency_key=escalation_key,
        action_result=result,
    )
    try:
        with db.begin_nested():
            db.add(escalation)
            db.flush()
    except IntegrityError:
        existing = (
            db.query(models.SLAEscalation)
            .filter(models.SLAEscalation.idempotency_key == escalation_key)
            .first()
        )
        if existing is None:
            raise
        return existing
    db.add(
        models.AuditLog(
            action="SLA_ESCALATION_CREATED",
            entity_type="grievance",
            entity_id=grievance.grievance_id,
            performed_by="SLA Monitor",
            details=f"level={level}; recipient={recipient}; notification={notification_status}",
            status="SUCCESS",
        )
    )
    return escalation


def evaluate_sla_grievance(
    db: Session,
    grievance: models.Grievance,
    now: datetime,
    *,
    at_risk_window_hours: float | None = None,
) -> str:
    current_time = ensure_utc(now) or datetime.now(timezone.utc)
    current_status = get_current_sla_status(
        grievance,
        now=current_time,
        at_risk_window_hours=at_risk_window_hours,
    )
    previous_status = grievance.sla_status
    remaining = calculate_time_remaining(grievance.due_at, current_time)

    if previous_status != current_status:
        minute_bucket = int(current_time.timestamp() // 60)
        previous_key = previous_status or "INITIAL"
        db.add(
            models.SLAEvent(
                grievance_id=grievance.grievance_id,
                previous_status=previous_status,
                current_status=current_status,
                verified_due_at=grievance.due_at,
                evaluation_timestamp=current_time,
                time_remaining_seconds=(
                    remaining.total_seconds() if remaining is not None else None
                ),
                idempotency_key=(
                    f"sla-event:{grievance.grievance_id}:{previous_key}:"
                    f"{current_status}:{minute_bucket}"
                ),
                details=(
                    "State calculated from persisted Policy Agent approval and due_at."
                    if current_status != "SLA_UNAVAILABLE"
                    else "No verified Policy Agent SLA deadline is available."
                ),
            )
        )
        grievance.sla_status = current_status
        db.add(
            models.AuditLog(
                action="SLA_STATUS_CHANGED",
                entity_type="grievance",
                entity_id=grievance.grievance_id,
                performed_by="SLA Monitor",
                details=f"previous={previous_key}; current={current_status}",
                status="SUCCESS",
            )
        )

    if current_status == "AT_RISK":
        generate_sla_alert(db, grievance, "AT_RISK", current_time)
    elif current_status == "BREACHED":
        escalate_breached_grievance(db, grievance, current_time)

    # Extension 01 Phase 5: versioned-policy escalation levels run inside the
    # same evaluation pass (no parallel scheduler). No-op without an active
    # policy snapshot; failures never affect legacy SLA state.
    try:
        from policy_escalation import evaluate_policy_escalations

        evaluate_policy_escalations(db, grievance, current_time)
    except Exception:  # noqa: BLE001 - escalation must never break SLA evaluation
        logger.debug("Policy escalation evaluation skipped for %s.", grievance.grievance_id)

    # Extension 07: default escalation path owns DISPUTE/MISSED_DEADLINE only
    # when no versioned policy snapshot is active; otherwise a no-op.
    try:
        from default_escalation import evaluate_default_escalations

        evaluate_default_escalations(db, grievance, current_time)
    except Exception:  # noqa: BLE001 - escalation must never break SLA evaluation
        logger.debug("Default escalation evaluation skipped for %s.", grievance.grievance_id)
    return current_status


def run_sla_evaluations(
    db: Session,
    *,
    now: datetime | None = None,
    department: str | None = None,
) -> dict[str, Any]:
    current_time = ensure_utc(now) or datetime.now(timezone.utc)
    query = db.query(models.Grievance).filter(
        or_(
            models.Grievance.status != "Resolved",
            and_(
                models.Grievance.status == "Resolved",
                models.Grievance.sla_status.is_(None),
            ),
        )
    )
    if department:
        query = query.filter(models.Grievance.department == department)
    grievances = query.order_by(models.Grievance.created_at.asc()).with_for_update().all()
    counts: dict[str, int] = defaultdict(int)
    for grievance in grievances:
        with db.begin_nested():
            status = evaluate_sla_grievance(db, grievance, current_time)
        counts[status] += 1
    db.commit()
    return {
        "evaluated_count": len(grievances),
        "evaluated_at": current_time,
        "counts": dict(counts),
    }


def _sla_row(grievance: models.Grievance, now: datetime, warning_hours: float) -> dict[str, Any]:
    status = get_current_sla_status(
        grievance,
        now=now,
        at_risk_window_hours=warning_hours,
    )
    remaining = calculate_time_remaining(grievance.due_at, now)
    return {
        "grievance_id": grievance.grievance_id,
        "department": grievance.department,
        "category": grievance.category,
        "grievance_status": grievance.status,
        "policy_status": grievance.policy_status,
        "sla_status": status,
        "sla_days": grievance.sla_days if status != "SLA_UNAVAILABLE" else None,
        "due_at": _iso_utc(grievance.due_at),
        "time_remaining_seconds": (
            remaining.total_seconds() if remaining is not None else None
        ),
        "sensitive": bool(grievance.sensitive),
        "assigned_officer": grievance.assigned_officer,
        "created_at": _iso_utc(grievance.created_at),
    }


def _date_matches(
    value: str | None,
    date_from: datetime | None,
    date_to: datetime | None,
) -> bool:
    if date_from is None and date_to is None:
        return True
    if value is None:
        return False
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    stamp = ensure_utc(stamp)
    if date_from is not None and stamp < ensure_utc(date_from):
        return False
    if date_to is not None and stamp > ensure_utc(date_to):
        return False
    return True


def _filter_sla_rows(
    rows: list[dict[str, Any]],
    *,
    department: str | None,
    status: str | None,
    risk_level: str | None,
    date_from: datetime | None,
    date_to: datetime | None,
) -> list[dict[str, Any]]:
    return [
        row
        for row in rows
        if (not department or row["department"] == department)
        and (not status or row["grievance_status"] == status)
        and (not risk_level or row["sla_status"] == risk_level)
        and _date_matches(row["due_at"], date_from, date_to)
    ]


def _historical_statistics(db: Session) -> dict[str, Any]:
    records = (
        db.query(models.HistoricalGrievanceRecord)
        .filter(
            models.HistoricalGrievanceRecord.sensitive.is_(False),
            models.HistoricalGrievanceRecord.resolution_date.is_not(None),
            models.HistoricalGrievanceRecord.submission_date.is_not(None),
        )
        .all()
    )
    if not records:
        return {
            "status": "HISTORICAL_DATA_UNAVAILABLE",
            "message": "No validated resolved historical records are currently available.",
            "category_comparisons": [],
            "department_comparisons": [],
            "historical_case_count": 0,
            "historical_delayed_count": 0,
            "historical_average_days": None,
        }

    master_rows = (
        db.query(models.CategoryMasterEntry)
        .filter(models.CategoryMasterEntry.is_active.is_(True))
        .all()
    )
    master_by_category = {
        _normalized_name(row.category): row for row in master_rows
    }
    aggregate: dict[tuple[str, str], list[int]] = defaultdict(list)
    department_aggregate: dict[str, list[tuple[int, int]]] = defaultdict(list)

    def parse_date(value: str) -> date | None:
        cleaned = value.strip()
        try:
            return datetime.fromisoformat(cleaned.replace("Z", "+00:00")).date()
        except ValueError:
            for format_string in ("%d/%m/%Y", "%d-%m-%Y"):
                try:
                    return datetime.strptime(cleaned, format_string).date()
                except ValueError:
                    continue
        return None

    for record in records:
        category = master_by_category.get(_normalized_name(record.category))
        submitted = parse_date(record.submission_date or "")
        resolved = parse_date(record.resolution_date or "")
        if category is None or submitted is None or resolved is None:
            continue
        elapsed_days = (resolved - submitted).days
        if elapsed_days < 0:
            continue
        aggregate[(category.category, category.department)].append(elapsed_days)
        department_aggregate[category.department].append((elapsed_days, category.sla_days))

    comparisons = []
    historical_durations = []
    delayed_count = 0
    for (category_name, department), durations in sorted(aggregate.items()):
        master = master_by_category[_normalized_name(category_name)]
        average_days = sum(durations) / len(durations)
        historical_durations.extend(durations)
        category_delayed_count = sum(1 for duration in durations if duration > master.sla_days)
        delayed_count += category_delayed_count
        comparisons.append(
            {
                "category": category_name,
                "department": department,
                "sample_count": len(durations),
                "configured_sla_days": master.sla_days,
                "average_historical_resolution_days": round(average_days, 2),
                "records_over_configured_sla": category_delayed_count,
                "duration_basis": "calendar days between validated submission/resolution dates",
            }
        )
    department_comparisons = []
    for department, values in sorted(department_aggregate.items()):
        durations = [duration for duration, _ in values]
        department_comparisons.append(
            {
                "department": department,
                "sample_count": len(durations),
                "average_historical_resolution_days": round(
                    sum(durations) / len(durations), 2
                ),
                "records_over_configured_sla": sum(
                    duration > configured_days
                    for duration, configured_days in values
                ),
            }
        )
    return {
        "status": "AVAILABLE" if comparisons else "NO_COMPARABLE_HISTORICAL_RECORDS",
        "message": (
            "Historical comparisons are descriptive only; they are not predictive risk scores."
            if comparisons
            else "Historical records are present, but none match active Category Master entries."
        ),
        "category_comparisons": comparisons,
        "department_comparisons": department_comparisons,
        "historical_case_count": len(historical_durations),
        "historical_delayed_count": delayed_count,
        "historical_average_days": (
            round(sum(historical_durations) / len(historical_durations), 2)
            if historical_durations
            else None
        ),
    }


_HISTORICAL_RISK_MIN_SAMPLES = 3


def _historical_risk_context(
    row: dict[str, Any],
    hist_by_category: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Explainable historical-risk context for an open SLA row.

    This is a deterministic descriptive comparison against resolved historical
    records for the same category — explicitly NOT a predictive probability.
    """
    base = {
        "status": "UNAVAILABLE",
        "basis": "Descriptive historical comparison only; not a predictive probability.",
    }
    if row.get("sla_status") not in {"ON_TRACK", "AT_RISK"}:
        base["status"] = "NOT_APPLICABLE"
        base["reason"] = (
            "Historical breach-risk context applies only to open cases still "
            "within their SLA window."
        )
        return base
    remaining_seconds = row.get("time_remaining_seconds")
    if remaining_seconds is None:
        return base
    category_key = _normalized_name(row.get("category"))
    candidates = hist_by_category.get(f"{category_key}|*")
    if not candidates:
        single = hist_by_category.get(category_key)
        candidates = [single] if single is not None else []
    if not candidates:
        base["reason"] = "No comparable resolved historical records for this category."
        return base
    comparison = candidates[0]
    if row.get("department") and len(candidates) > 1:
        # Prefer the comparison for the grievance's own department when the
        # category has records across multiple departments.
        for candidate in candidates:
            if _normalized_name(candidate.get("department")) == _normalized_name(
                row.get("department")
            ):
                comparison = candidate
                break

    sample_count = comparison.get("sample_count") or 0
    avg_days = comparison.get("average_historical_resolution_days")
    context = {
        "status": "AVAILABLE",
        "basis": "Descriptive historical comparison only; not a predictive probability.",
        "category": comparison["category"],
        "department": comparison["department"],
        "sample_count": sample_count,
        "configured_sla_days": comparison["configured_sla_days"],
        "average_historical_resolution_days": avg_days,
        "records_over_configured_sla": comparison["records_over_configured_sla"],
        "remaining_days": round(remaining_seconds / 86400, 2),
    }
    if sample_count < _HISTORICAL_RISK_MIN_SAMPLES or avg_days is None:
        context["assessment"] = "INSUFFICIENT_HISTORY"
        context["explanation"] = (
            f"Only {sample_count} comparable resolved historical record(s) exist for "
            f"this category; at least {_HISTORICAL_RISK_MIN_SAMPLES} are required."
        )
        return context

    remaining_days = remaining_seconds / 86400
    delay_rate = comparison["records_over_configured_sla"] / sample_count
    context["historical_delay_rate"] = round(delay_rate, 4)
    over_sla = comparison["records_over_configured_sla"]
    if avg_days > remaining_days:
        context["assessment"] = "HIGH"
        context["explanation"] = (
            f"Historical average resolution time ({avg_days} days) already exceeds the "
            f"{context['remaining_days']} days remaining; {over_sla} of {sample_count} "
            "comparable historical cases exceeded the configured SLA."
        )
    elif delay_rate >= 0.5:
        context["assessment"] = "MODERATE"
        context["explanation"] = (
            f"{over_sla} of {sample_count} comparable historical cases exceeded the "
            f"configured SLA ({comparison['configured_sla_days']} days); average "
            f"resolution took {avg_days} days versus {context['remaining_days']} "
            "days remaining."
        )
    else:
        context["assessment"] = "LOW"
        context["explanation"] = (
            f"Historical cases for this category resolved in {avg_days} days on "
            f"average with {over_sla} of {sample_count} exceeding the configured "
            f"SLA; {context['remaining_days']} days remain."
        )
    return context


def _unavailable_district_historical_statistics() -> dict[str, Any]:
    return {
        "status": "HISTORICAL_DATA_UNAVAILABLE",
        "message": (
            "Historical records do not have a verified district association; "
            "they are withheld from district-scoped summaries."
        ),
        "category_comparisons": [],
        "department_comparisons": [],
        "historical_case_count": 0,
        "historical_delayed_count": 0,
        "historical_average_days": None,
    }


def get_sla_overview(
    db: Session,
    *,
    now: datetime | None = None,
    department: str | None = None,
    status: str | None = None,
    risk_level: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    district_id: str | None = None,
) -> dict[str, Any]:
    current_time = ensure_utc(now) or datetime.now(timezone.utc)
    config = get_sla_monitoring_config()
    grievance_query = db.query(models.Grievance)
    if district_id:
        grievance_query = grievance_query.filter(
            models.Grievance.district_id == district_id
        )
    grievances = grievance_query.order_by(
        models.Grievance.due_at.asc().nullslast()
    ).all()
    all_rows = [
        _sla_row(grievance, current_time, config.at_risk_window_hours)
        for grievance in grievances
    ]
    rows = _filter_sla_rows(
        all_rows,
        department=department,
        status=status,
        risk_level=risk_level,
        date_from=date_from,
        date_to=date_to,
    )
    counts = {state: sum(row["sla_status"] == state for row in rows) for state in SLA_STATES}
    status_counts = {
        state: sum(grievance.status == state for grievance in grievances)
        for state in (
            "Registered",
            "Assigned",
            "In Progress",
            "Under Review",
            "Reopened",
            "Resolved",
        )
    }
    category_counts: dict[str, int] = {}
    department_resolution: dict[str, dict[str, int]] = {}
    for grievance in grievances:
        category_name = grievance.category or "Unassigned"
        category_counts[category_name] = category_counts.get(category_name, 0) + 1
        department_name = grievance.department or "Unassigned"
        department_stats = department_resolution.setdefault(
            department_name,
            {"total": 0, "resolved": 0},
        )
        department_stats["total"] += 1
        if grievance.status == "Resolved":
            department_stats["resolved"] += 1
    verified_count = sum(
        row["sla_status"] in {"ON_TRACK", "AT_RISK", "BREACHED"} for row in rows
    )
    departments = sorted({row["department"] for row in all_rows if row["department"]})
    workload: dict[str, dict[str, Any]] = {}
    for row in rows:
        department_name = row["department"] or "Unassigned"
        item = workload.setdefault(
            department_name,
            {"department": department_name, "total": 0, "ON_TRACK": 0, "AT_RISK": 0, "BREACHED": 0, "SLA_UNAVAILABLE": 0},
        )
        item["total"] += 1
        item[row["sla_status"]] = item.get(row["sla_status"], 0) + 1
    upcoming = sorted(
        [
            row for row in rows
            if row["sla_status"] in {"ON_TRACK", "AT_RISK"}
            and row["due_at"] is not None
            and ensure_utc(datetime.fromisoformat(row["due_at"])) >= current_time
        ],
        key=lambda row: row["due_at"],
    )[:100]
    overdue = sorted(
        [row for row in rows if row["sla_status"] == "BREACHED"],
        key=lambda row: row["due_at"] or "",
    )[:100]
    historical_statistics = (
        _unavailable_district_historical_statistics()
        if district_id
        else _historical_statistics(db)
    )
    if district_id:
        for row in rows:
            row["historical_risk"] = {
                "status": "UNAVAILABLE",
                "basis": "Descriptive historical comparison only; not a predictive probability.",
                "reason": (
                    "Historical records lack verified district association and are "
                    "withheld from district-scoped summaries."
                ),
            }
    else:
        hist_by_category: dict[str, Any] = {}
        for item in historical_statistics.get("category_comparisons", []):
            category_key = _normalized_name(item["category"])
            hist_by_category.setdefault(category_key, item)
            hist_by_category.setdefault(f"{category_key}|*", []).append(item)
        for row in rows:
            row["historical_risk"] = _historical_risk_context(row, hist_by_category)
    judging_mode = os.getenv("JANSETU_EXECUTION_MODE", "").strip().upper() == "JUDGING_MODE"
    configured_judging_sla_days: int | None = None
    if judging_mode:
        raw_judging_sla = (os.getenv("JUDGING_SLA_DAYS") or "").strip()
        if raw_judging_sla:
            try:
                parsed = int(raw_judging_sla)
                if parsed > 0:
                    configured_judging_sla_days = parsed
            except ValueError:
                configured_judging_sla_days = None

    return {
        "evaluated_at": _iso_utc(current_time),
        "display_timezone": config.display_timezone,
        "at_risk_window_hours": config.at_risk_window_hours,
        "day_convention": os.getenv("SLA_DAY_CONVENTION", "calendar_days"),
        "execution_mode": "JUDGING_MODE" if judging_mode else "LOCAL_TEST_MODE",
        "configured_judging_sla_days": configured_judging_sla_days,
        "sla_policy_label": (
            "APPLICATION-CONFIGURED EVALUATION SLA — NOT OFFICIAL GOVERNMENT SLA"
            if judging_mode and configured_judging_sla_days is not None
            else ("SLA_UNAVAILABLE" if judging_mode else None)
        ),
        "active_grievances_count": sum(
            row["grievance_status"] != "Resolved" for row in rows
        ),
        "total_grievances_count": len(rows),
        "active_verified_sla_count": verified_count,
        "counts": counts,
        "status_counts": status_counts,
        "category_distribution": [
            {"category": category, "count": count}
            for category, count in sorted(category_counts.items())
        ],
        "department_resolution_performance": [
            {
                "department": department,
                "total": stats["total"],
                "resolved": stats["resolved"],
                "resolution_rate": (
                    round(stats["resolved"] / stats["total"], 4)
                    if stats["total"]
                    else 0.0
                ),
            }
            for department, stats in sorted(department_resolution.items())
        ],
        "grievances": rows,
        "departments": departments,
        "department_workload": list(workload.values()),
        "upcoming_deadlines": upcoming,
        "overdue_grievances": overdue,
        "historical_statistics": historical_statistics,
        "methodology": "Rule-based status derived from verified due_at; historical_risk is a descriptive comparison, not a predictive probability.",
    }


def list_sla_alerts(
    db: Session,
    *,
    limit: int = 200,
    district_id: str | None = None,
    department: str | None = None,
    status: str | None = None,
    risk_level: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
) -> list[dict[str, Any]]:
    query = (
        db.query(models.SLAAlert, models.Grievance)
        .join(models.Grievance, models.Grievance.grievance_id == models.SLAAlert.grievance_id)
    )
    if department:
        query = query.filter(models.Grievance.department == department)
    if district_id:
        query = query.filter(models.Grievance.district_id == district_id)
    if status:
        query = query.filter(models.Grievance.status == status)
    if risk_level:
        query = query.filter(models.SLAAlert.alert_type == risk_level)
    if date_from:
        query = query.filter(
            models.SLAAlert.created_at >= ensure_utc(date_from)
        )
    if date_to:
        query = query.filter(
            models.SLAAlert.created_at <= ensure_utc(date_to)
        )
    rows = query.order_by(models.SLAAlert.created_at.desc()).limit(
        max(1, min(1000, limit))
    ).all()
    result = []
    for alert, grievance in rows:
        created_at = _iso_utc(alert.created_at)
        if not _date_matches(created_at, date_from, date_to):
            continue
        result.append(
            {
                "id": alert.id,
                "grievance_id": grievance.grievance_id,
                "department": grievance.department,
                "grievance_status": grievance.status,
                "sla_status": grievance.sla_status,
                "alert_type": alert.alert_type,
                "alert_status": alert.alert_status,
                "notification_status": alert.notification_status,
                "message": alert.message,
                "created_at": created_at,
                "acknowledged_by": alert.acknowledged_by,
                "acknowledged_at": _iso_utc(alert.acknowledged_at),
            }
        )
    return result


def list_sla_escalations(
    db: Session,
    *,
    limit: int = 200,
    district_id: str | None = None,
    department: str | None = None,
    department_id: str | None = None,
    status: str | None = None,
    risk_level: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
) -> list[dict[str, Any]]:
    query = (
        db.query(models.SLAEscalation, models.Grievance)
        .join(
            models.Grievance,
            models.Grievance.grievance_id == models.SLAEscalation.grievance_id,
        )
    )
    if department:
        query = query.filter(models.Grievance.department == department)
    if department_id:
        query = query.filter(models.Grievance.department_id == department_id)
    if district_id:
        query = query.filter(models.Grievance.district_id == district_id)
    if status:
        query = query.filter(models.Grievance.status == status)
    if risk_level:
        query = query.filter(models.Grievance.sla_status == risk_level)
    if date_from:
        query = query.filter(
            models.SLAEscalation.created_at >= ensure_utc(date_from)
        )
    if date_to:
        query = query.filter(
            models.SLAEscalation.created_at <= ensure_utc(date_to)
        )
    rows = query.order_by(models.SLAEscalation.created_at.desc()).limit(
        max(1, min(1000, limit))
    ).all()
    result = []
    for escalation, grievance in rows:
        created_at = _iso_utc(escalation.created_at)
        if not _date_matches(created_at, date_from, date_to):
            continue
        result.append(
            {
                "id": escalation.id,
                "grievance_id": grievance.grievance_id,
                "department": grievance.department,
                "grievance_status": grievance.status,
                "sla_status": grievance.sla_status,
                "escalation_level": escalation.escalation_level,
                "recipient_name": escalation.recipient_name,
                "notification_status": escalation.notification_status,
                "action_result": escalation.action_result,
                "created_at": created_at,
            }
        )
    return result


def get_sla_grievance_detail(
    db: Session,
    grievance_id: str,
    *,
    department_id: str | None = None,
    district_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    grievance_query = db.query(models.Grievance).filter(
        models.Grievance.grievance_id == grievance_id
    )
    if department_id:
        grievance_query = grievance_query.filter(
            models.Grievance.department_id == department_id
        )
    if district_id:
        grievance_query = grievance_query.filter(
            models.Grievance.district_id == district_id
        )
    grievance = grievance_query.first()
    if grievance is None:
        return None
    config = get_sla_monitoring_config()
    current_time = ensure_utc(now) or datetime.now(timezone.utc)
    events = (
        db.query(models.SLAEvent)
        .filter(models.SLAEvent.grievance_id == grievance_id)
        .order_by(models.SLAEvent.evaluation_timestamp.desc())
        .limit(100)
        .all()
    )
    return {
        **_sla_row(grievance, current_time, config.at_risk_window_hours),
        "events": [
            {
                "previous_status": event.previous_status,
                "current_status": event.current_status,
                "verified_due_at": _iso_utc(event.verified_due_at),
                "evaluation_timestamp": _iso_utc(event.evaluation_timestamp),
                "time_remaining_seconds": event.time_remaining_seconds,
                "details": event.details,
            }
            for event in events
        ],
        "alerts": [
            {
                "id": alert.id,
                "grievance_id": alert.grievance_id,
                "alert_type": alert.alert_type,
                "alert_status": alert.alert_status,
                "notification_status": alert.notification_status,
                "message": alert.message,
                "created_at": _iso_utc(alert.created_at),
                "acknowledged_by": alert.acknowledged_by,
                "acknowledged_at": _iso_utc(alert.acknowledged_at),
            }
            for alert in (
                db.query(models.SLAAlert)
                .filter(models.SLAAlert.grievance_id == grievance_id)
                .order_by(models.SLAAlert.created_at.desc())
                .limit(100)
                .all()
            )
        ],
        "escalations": [
            event
            for event in list_sla_escalations(
                db,
                limit=100,
                department_id=department_id,
            )
            if event["grievance_id"] == grievance_id
        ],
    }
