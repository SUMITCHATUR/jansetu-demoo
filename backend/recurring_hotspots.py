from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
import unicodedata
from typing import Any


DEFAULT_LOOKBACK_DAYS = 1095
SAME_INCIDENT_WINDOW_DAYS = 14
MIN_RECURRENCE_SPAN_DAYS = 14


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _normalize(value: str | None) -> str:
    normalized = unicodedata.normalize("NFKC", value or "").casefold().strip()
    normalized = re.sub(r"\bward\s*(?:no\.?|number)\s*", "ward ", normalized)
    normalized = re.sub(r"[^\w\s]", " ", normalized, flags=re.UNICODE)
    return re.sub(r"\s+", " ", normalized).strip()


def _category_key(grievance: Any) -> tuple[str, str] | None:
    category = (getattr(grievance, "category", None) or "").strip()
    normalized = _normalize(category)
    if not normalized or normalized in {"pending classification", "unknown"}:
        return None
    category_id = (getattr(grievance, "category_id", None) or "").strip()
    return ("id", category_id) if category_id else ("name", normalized)


def _incident_events(
    records: list[dict[str, Any]],
    incident_group_by_grievance: dict[str, str],
) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    ungrouped: list[dict[str, Any]] = []
    for record in records:
        incident_group_id = incident_group_by_grievance.get(record["grievance_id"])
        if incident_group_id:
            grouped.setdefault(incident_group_id, []).append(record)
        else:
            ungrouped.append(record)

    events = [
        {
            "records": members,
            "basis": "HUMAN_CONFIRMED_INCIDENT_GROUP",
            "incident_group_ids": [group_id],
        }
        for group_id, members in grouped.items()
    ]

    ungrouped.sort(key=lambda item: (item["_timestamp"], item["grievance_id"]))
    windows: list[list[dict[str, Any]]] = []
    for record in ungrouped:
        if (
            not windows
            or record["_timestamp"] - windows[-1][0]["_timestamp"]
            > timedelta(days=SAME_INCIDENT_WINDOW_DAYS)
        ):
            windows.append([record])
        else:
            windows[-1].append(record)

    for window in windows:
        window_start = window[0]["_timestamp"]
        nearby_event = next(
            (
                event
                for event in events
                if min(
                    abs(window_start - record["_timestamp"])
                    for record in event["records"]
                )
                <= timedelta(days=SAME_INCIDENT_WINDOW_DAYS)
            ),
            None,
        )
        if nearby_event is None:
            events.append(
                {
                    "records": window,
                    "basis": "TIME_WINDOW_ONLY",
                    "incident_group_ids": [],
                }
            )
        else:
            nearby_event["records"].extend(window)
            nearby_event["basis"] = "CONFIRMED_GROUP_WITH_NEARBY_REPORTS"

    for event in events:
        event["records"].sort(
            key=lambda item: (item["_timestamp"], item["grievance_id"])
        )
        event["started_at"] = event["records"][0]["_timestamp"]
        event["ended_at"] = event["records"][-1]["_timestamp"]
    return sorted(events, key=lambda event: event["started_at"])


def analyze_recurring_hotspots(
    grievances: list[Any],
    incident_group_by_grievance: dict[str, str] | None = None,
    *,
    lookback_days: int = DEFAULT_LOOKBACK_DAYS,
    analyzed_at: datetime | None = None,
) -> dict[str, Any]:
    """Find repeated category/location episodes without changing any grievance."""
    groups: dict[tuple[tuple[str, str], str, str], list[dict[str, Any]]] = {}
    skipped_records = 0
    for grievance in grievances:
        category_key = _category_key(grievance)
        location = (getattr(grievance, "location", None) or "").strip()
        location_key = _normalize(location)
        district_id = (getattr(grievance, "district_id", None) or "").strip()
        created_at = getattr(grievance, "created_at", None)
        grievance_id = (getattr(grievance, "grievance_id", None) or "").strip()
        if (
            category_key is None
            or not location_key
            or created_at is None
            or not grievance_id
        ):
            skipped_records += 1
            continue

        created_at = _as_utc(created_at)
        groups.setdefault((category_key, location_key, district_id), []).append(
            {
                "grievance_id": grievance_id,
                "date": created_at.isoformat(),
                "category": (getattr(grievance, "category", None) or "").strip(),
                "location": location,
                "district_id": district_id or None,
                "_timestamp": created_at,
            }
        )

    confirmed_groups = incident_group_by_grievance or {}
    hotspots: list[dict[str, Any]] = []
    insufficient_evidence_groups = 0
    recurrence_threshold = timedelta(days=MIN_RECURRENCE_SPAN_DAYS)

    for (category_key, location_key, district_id), records in groups.items():
        events = _incident_events(records, confirmed_groups)
        total_span = (
            events[-1]["started_at"] - events[0]["started_at"]
            if len(events) > 1
            else timedelta(0)
        )
        if len(events) < 2 or total_span < recurrence_threshold:
            insufficient_evidence_groups += 1
            continue

        records.sort(key=lambda item: (item["_timestamp"], item["grievance_id"]))
        supporting_grievances = [
            {
                key: record[key]
                for key in (
                    "grievance_id",
                    "date",
                    "category",
                    "location",
                    "district_id",
                )
            }
            for record in records
        ]
        category = records[0]["category"]
        location = records[0]["location"]
        evidence_ids = [record["grievance_id"] for record in supporting_grievances]
        confidence = (
            "MODERATE"
            if len(events) >= 3 and len(supporting_grievances) >= 4
            else "LOW"
        )
        episode_summaries = [
            {
                "started_at": event["started_at"].isoformat(),
                "ended_at": event["ended_at"].isoformat(),
                "report_count": len(event["records"]),
                "grievance_ids": [
                    record["grievance_id"] for record in event["records"]
                ],
                "evidence_basis": event["basis"],
            }
            for event in events
        ]
        hotspots.append(
            {
                "category": category,
                "location": location,
                "district_id": district_id or None,
                "recurrence_start": events[0]["started_at"].isoformat(),
                "recurrence_end": events[-1]["ended_at"].isoformat(),
                "episode_count": len(events),
                "report_count": len(supporting_grievances),
                "confidence": confidence,
                "uncertainty_notice": (
                    "Time-separated reports suggest recurrence, but do not prove "
                    "that each episode was a distinct incident or establish a cause."
                ),
                "episodes": episode_summaries,
                "supporting_grievances": supporting_grievances,
                "possible_root_cause_hypotheses": [
                    {
                        "text": (
                            "A recurring site-level service or asset condition may "
                            "be involved."
                        ),
                        "confidence": "LOW",
                        "status": "UNVERIFIED_HYPOTHESIS",
                        "basis": (
                            "The same category and normalized location recur in "
                            "time-separated report episodes."
                        ),
                    }
                ],
                "preventive_inspection_recommendations": [
                    {
                        "text": (
                            "Schedule a preventive inspection of relevant service "
                            "assets at this location and review maintenance history; "
                            "document on-site findings before attributing a cause."
                        ),
                        "supporting_grievance_ids": evidence_ids,
                    }
                ],
            }
        )

    hotspots.sort(
        key=lambda item: (
            -item["episode_count"],
            -item["report_count"],
            item["location"].casefold(),
            (item["district_id"] or "").casefold(),
            item["category"].casefold(),
        )
    )
    if hotspots:
        analysis_status = "PATTERNS_FOUND"
    elif insufficient_evidence_groups:
        analysis_status = "INSUFFICIENT_EVIDENCE"
    else:
        analysis_status = "NO_RECURRING_PATTERN"

    anchor = _as_utc(analyzed_at or datetime.now(timezone.utc))
    return {
        "analysis_status": analysis_status,
        "lookback_days": lookback_days,
        "analyzed_at": anchor.isoformat(),
        "records_analyzed": len(grievances),
        "records_without_category_location_or_date": skipped_records,
        "insufficient_evidence_groups": insufficient_evidence_groups,
        "same_incident_window_days": SAME_INCIDENT_WINDOW_DAYS,
        "minimum_recurrence_span_days": MIN_RECURRENCE_SPAN_DAYS,
        "notice": (
            "Advisory analysis only. It does not merge grievances, change statuses, "
            "verify incidents, or determine root causes."
        ),
        "hotspots": hotspots,
    }
