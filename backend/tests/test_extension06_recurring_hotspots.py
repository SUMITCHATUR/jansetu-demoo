from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from auth import AuthRole, AuthenticatedPrincipal
from recurring_hotspots import analyze_recurring_hotspots
from recurring_hotspots_router import collector_district_scope, router


START = datetime(2026, 1, 1, tzinfo=timezone.utc)


def grievance(
    grievance_id,
    days,
    *,
    category="Water Supply",
    location="Ward 4",
    district_id="district-1",
):
    return SimpleNamespace(
        grievance_id=grievance_id,
        created_at=START + timedelta(days=days),
        category=category,
        category_id=None,
        location=location,
        district_id=district_id,
    )


def analyze(rows, incident_groups=None):
    return analyze_recurring_hotspots(
        rows,
        incident_groups,
        analyzed_at=START + timedelta(days=365),
    )


def test_multiple_reports_in_confirmed_incident_are_not_recurring_events():
    rows = [grievance("G-1", 0), grievance("G-2", 120)]

    result = analyze(rows, {"G-1": "INCIDENT-1", "G-2": "INCIDENT-1"})

    assert result["hotspots"] == []
    assert result["insufficient_evidence_groups"] == 1


def test_reports_of_one_nearby_unconfirmed_event_are_one_episode():
    result = analyze([grievance("G-1", 0), grievance("G-2", 4)])

    assert result["hotspots"] == []
    assert result["insufficient_evidence_groups"] == 1


def test_time_separated_incidents_are_reported_as_possible_recurrence():
    result = analyze(
        [grievance("G-1", 0), grievance("G-2", 120)],
        {"G-1": "INCIDENT-1", "G-2": "INCIDENT-2"},
    )

    assert len(result["hotspots"]) == 1
    hotspot = result["hotspots"][0]
    assert hotspot["episode_count"] == 2
    assert [episode["evidence_basis"] for episode in hotspot["episodes"]] == [
        "HUMAN_CONFIRMED_INCIDENT_GROUP",
        "HUMAN_CONFIRMED_INCIDENT_GROUP",
    ]


def test_same_category_in_different_locations_does_not_form_one_hotspot():
    result = analyze(
        [
            grievance("G-1", 0, location="Ward 4"),
            grievance("G-2", 120, location="Ward 5"),
        ]
    )

    assert result["hotspots"] == []


def test_different_categories_in_same_location_do_not_form_one_hotspot():
    result = analyze(
        [
            grievance("G-1", 0, category="Water Supply"),
            grievance("G-2", 120, category="Street Lighting"),
        ]
    )

    assert result["hotspots"] == []


def test_same_location_label_in_different_districts_does_not_form_one_hotspot():
    result = analyze(
        [
            grievance("G-1", 0, district_id="district-1"),
            grievance("G-2", 120, district_id="district-2"),
        ]
    )

    assert result["hotspots"] == []


def test_insufficient_evidence_is_explicit():
    result = analyze([grievance("G-1", 0)])

    assert result["analysis_status"] == "INSUFFICIENT_EVIDENCE"
    assert result["hotspots"] == []


def test_cause_hypothesis_and_inspection_are_explicitly_uncertain():
    result = analyze([grievance("G-1", 0), grievance("G-2", 120)])
    hotspot = result["hotspots"][0]

    assert hotspot["possible_root_cause_hypotheses"][0]["status"] == (
        "UNVERIFIED_HYPOTHESIS"
    )
    assert hotspot["possible_root_cause_hypotheses"][0]["confidence"] == "LOW"
    assert hotspot["preventive_inspection_recommendations"][0][
        "supporting_grievance_ids"
    ] == ["G-1", "G-2"]


def test_individual_grievance_ids_and_dates_are_preserved_in_evidence():
    result = analyze([grievance("G-1", 0), grievance("G-2", 120)])
    evidence = result["hotspots"][0]["supporting_grievances"]

    assert [record["grievance_id"] for record in evidence] == ["G-1", "G-2"]
    assert [record["date"] for record in evidence] == [
        (START + timedelta(days=0)).isoformat(),
        (START + timedelta(days=120)).isoformat(),
    ]


def test_hotspot_route_is_limited_to_admin_and_collector():
    route = next(
        route
        for route in router.routes
        if getattr(route, "path", None) == "/admin/recurring-hotspots"
    )
    role_check = next(
        dependency.call
        for dependency in route.dependant.dependencies
        if hasattr(dependency.call, "__allowed_roles__")
    )
    assert role_check.__allowed_roles__ == frozenset(
        {AuthRole.ADMIN, AuthRole.COLLECTOR}
    )
    officer = AuthenticatedPrincipal(
        user_id=3,
        username="officer",
        role=AuthRole.DEPARTMENT_OFFICER,
        department_id="water",
    )
    with pytest.raises(HTTPException) as error:
        role_check(principal=officer)
    assert error.value.status_code == 403


def test_collector_scope_is_limited_to_assigned_district():
    collector = AuthenticatedPrincipal(
        user_id=2,
        username="collector",
        role=AuthRole.COLLECTOR,
        department_id=None,
        district_id="district-7",
    )
    assert collector_district_scope(collector) == "district-7"

    unassigned_collector = AuthenticatedPrincipal(
        user_id=4,
        username="unassigned",
        role=AuthRole.COLLECTOR,
        department_id=None,
    )
    with pytest.raises(HTTPException) as error:
        collector_district_scope(unassigned_collector)
    assert error.value.status_code == 401
