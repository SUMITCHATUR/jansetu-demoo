from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os


SLA_DAY_CONVENTIONS = {"calendar_days", "business_days"}


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def get_sla_day_convention() -> str:
    convention = (os.getenv("SLA_DAY_CONVENTION") or "calendar_days").strip().lower()
    if convention not in SLA_DAY_CONVENTIONS:
        raise ValueError(
            "SLA_DAY_CONVENTION must be 'calendar_days' or 'business_days'."
        )
    return convention


def calculate_sla_deadline(
    registration_timestamp: datetime,
    sla_days: int,
    convention: str | None = None,
) -> datetime:
    """Calculate an official SLA deadline using the configured day-count convention."""
    if sla_days <= 0:
        raise ValueError("Verified SLA days must be a positive integer.")
    resolved_convention = (convention or get_sla_day_convention()).strip().lower()
    if resolved_convention not in SLA_DAY_CONVENTIONS:
        raise ValueError(
            "SLA convention must be either 'calendar_days' or 'business_days'."
        )
    start = _utc(registration_timestamp)
    if resolved_convention == "calendar_days":
        return start + timedelta(days=sla_days)

    deadline = start
    added_days = 0
    while added_days < sla_days:
        deadline += timedelta(days=1)
        if deadline.weekday() < 5:
            added_days += 1
    return deadline


def calculate_time_remaining(
    due_at: datetime | None,
    now: datetime | None = None,
) -> timedelta | None:
    if due_at is None:
        return None
    current = _utc(now or datetime.now(timezone.utc))
    return _utc(due_at) - current


def evaluate_sla_status(
    *,
    policy_status: str | None,
    sla_days: int | None,
    due_at: datetime | None,
    grievance_status: str,
    now: datetime | None = None,
    at_risk_window_hours: float = 24,
    sla_verified: bool = False,
) -> str:
    """Return a deterministic operational state; no probabilistic risk score is produced."""
    policy_allows_sla = policy_status == "APPROVED" or (
        policy_status in {"HUMAN_REVIEW_REQUIRED", "JURISDICTION_UNVERIFIED"}
        and sla_verified
    )
    verified_sla = (
        policy_allows_sla
        and sla_days is not None
        and 0 < sla_days <= 365
        and due_at is not None
    )
    if not verified_sla:
        return "SLA_UNAVAILABLE"
    if grievance_status == "Resolved":
        return "RESOLVED"

    remaining = calculate_time_remaining(due_at, now)
    if remaining is None:
        return "SLA_UNAVAILABLE"
    if remaining.total_seconds() < 0:
        return "BREACHED"
    if remaining <= timedelta(hours=max(0, at_risk_window_hours)):
        return "AT_RISK"
    return "ON_TRACK"
