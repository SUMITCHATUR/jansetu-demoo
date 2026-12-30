from pathlib import Path
import sys

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_AI_AGENTS_DIR = _BACKEND_DIR.parent / "ai-agents"
for _path in (str(_BACKEND_DIR), str(_AI_AGENTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import models  # noqa: E402
from database import Base, get_db  # noqa: E402
from conftest import get_admin_grievance  # noqa: E402
from conftest import authorize_test_admin, post_confirmed_grievance  # noqa: E402
from main import app  # noqa: E402
from priority_agent.rules import (  # noqa: E402
    PriorityRubricConfig,
    assess_priority,
)


@pytest.fixture()
def priority_client(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'priority_assessment.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    def override_get_db():
        with session_factory() as db:
            yield db

    previous_overrides = app.dependency_overrides.copy()
    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            authorize_test_admin(client, session_factory)
            yield client, session_factory
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)
        engine.dispose()


@pytest.mark.parametrize(
    ("severity", "urgency", "population", "total", "band"),
    [
        (1, 1, 1, 3, "ROUTINE"),
        (2, 1, 1, 4, "ROUTINE"),
        (2, 2, 2, 6, "ELEVATED"),
        (3, 3, 3, 9, "HIGH"),
        (4, 4, 3, 11, "CRITICAL"),
        (4, 4, 4, 12, "CRITICAL"),
    ],
)
def test_priority_rubric_calculates_equal_weighted_factor_bands(
    severity, urgency, population, total, band
):
    result = assess_priority(
        reported_severity=severity,
        reported_urgency=urgency,
        reported_affected_population=population,
    )

    assert result["assessment_status"] == "COMPLETE"
    assert result["total_score"] == total
    assert result["priority_band"] == band
    assert result["advisory_only"] is True
    assert result["rubric_version"] == "PROPOSED_DEMO_V1"
    assert "severity + urgency + affected population" in result["calculation_method"]
    assert all(
        result[factor]["source"] == "CITIZEN_REPORTED"
        and "not independently verified" in result[factor]["reason"]
        for factor in ("severity", "urgency", "affected_population")
    )
    assert "confidence" not in result


@pytest.mark.parametrize(
    "missing_factor",
    ["severity", "urgency", "affected_population"],
)
def test_unknown_priority_factor_prevents_aggregate_score(missing_factor):
    values = {
        "severity": 2,
        "urgency": 2,
        "affected_population": 2,
    }
    values[missing_factor] = None

    result = assess_priority(
        reported_severity=values["severity"],
        reported_urgency=values["urgency"],
        reported_affected_population=values["affected_population"],
    )

    assert result["assessment_status"] == "INCOMPLETE"
    assert result["total_score"] is None
    assert result["priority_band"] is None
    assert result[missing_factor]["value"] is None
    assert result[missing_factor]["label"] == "UNKNOWN"
    assert result[missing_factor]["source"] == "NOT_PROVIDED"
    assert "remains unknown" in result[missing_factor]["reason"]


@pytest.mark.parametrize("value", [0, 5, True, "2"])
def test_priority_rule_rejects_non_rubric_factor_values(value):
    with pytest.raises(ValueError):
        assess_priority(
            reported_severity=value,
            reported_urgency=1,
            reported_affected_population=1,
        )


def test_priority_band_thresholds_are_configurable():
    rubric = PriorityRubricConfig(
        rubric_name="Approved Local Demo",
        version="LOCAL_DEMO_V2",
        bands=(
            (4, "ROUTINE"),
            (7, "ELEVATED"),
            (10, "HIGH"),
            (12, "CRITICAL"),
        ),
    )

    result = assess_priority(
        reported_severity=2,
        reported_urgency=2,
        reported_affected_population=1,
        rubric=rubric,
    )

    assert result["total_score"] == 5
    assert result["priority_band"] == "ELEVATED"
    assert result["rubric_name"] == "Approved Local Demo"
    assert result["rubric_version"] == "LOCAL_DEMO_V2"


def test_priority_assessment_is_persisted_without_changing_review_or_sla_state(
    priority_client,
):
    client, session_factory = priority_client
    response = post_confirmed_grievance(
        client,
        {
            "complaint_text": "A test report of a service interruption affecting one household.",
            "location": "Ward 4",
            "is_sensitive": True,
            "reported_severity": 2,
            "reported_urgency": 1,
            "reported_affected_population": 1,
        },
    )

    assert response.status_code == 201, response.text
    body = get_admin_grievance(client, response.json()["grievance_id"])
    assert body["status"] == "Under Review"
    assert body["requires_human_review"] is True
    assert body["sla_days"] is None
    assert body["due_at"] is None
    assert body["priority_assessment"]["assessment_status"] == "COMPLETE"
    assert body["priority_assessment"]["total_score"] == 4
    assert body["priority_assessment"]["priority_band"] == "ROUTINE"

    with session_factory() as db:
        grievance = db.query(models.Grievance).one()
        assert grievance.status == "Under Review"
        assert grievance.requires_human_review is True
        assert grievance.due_at is None
        assert grievance.priority_assessment["total_score"] == 4
        assert (
            db.query(models.AuditLog)
            .filter_by(
                action="PRIORITY_ASSESSMENT_CREATED",
                entity_id=grievance.grievance_id,
            )
            .count()
            == 1
        )

    detail = client.get(f"/grievances/{body['grievance_id']}")
    assert detail.status_code == 200
    assert detail.json()["priority_assessment"] == body["priority_assessment"]


def test_missing_priority_inputs_are_explicitly_unknown(priority_client):
    client, _ = priority_client
    response = post_confirmed_grievance(
        client,
        {
            "complaint_text": "A complaint without any reported impact assessment.",
            "location": "Ward 4",
        },
    )

    assert response.status_code == 201, response.text
    assessment = get_admin_grievance(
        client, response.json()["grievance_id"]
    )["priority_assessment"]
    assert assessment["assessment_status"] == "INCOMPLETE"
    assert assessment["total_score"] is None
    assert assessment["priority_band"] is None
    assert all(
        assessment[factor]["label"] == "UNKNOWN"
        and assessment[factor]["source"] == "NOT_PROVIDED"
        for factor in ("severity", "urgency", "affected_population")
    )


def test_legacy_grievance_is_returned_as_unknown_without_database_backfill(
    priority_client,
):
    client, session_factory = priority_client
    with session_factory() as db:
        db.add(
            models.Grievance(
                grievance_id="GRV-LEGACY-PRIORITY",
                complaint_text="A pre-existing grievance without priority data.",
                location="Ward 2",
            )
        )
        db.commit()

    response = client.get("/admin/grievances/GRV-LEGACY-PRIORITY")

    assert response.status_code == 200
    assessment = response.json()["priority_assessment"]
    assert assessment["assessment_status"] == "INCOMPLETE"
    assert assessment["total_score"] is None
    assert all(
        assessment[factor]["label"] == "UNKNOWN"
        for factor in ("severity", "urgency", "affected_population")
    )
    listed = client.get("/admin/grievances")
    assert listed.status_code == 200
    legacy_listed = next(
        row
        for row in listed.json()
        if row["grievance_id"] == "GRV-LEGACY-PRIORITY"
    )
    assert legacy_listed["priority_assessment"]["assessment_status"] == "INCOMPLETE"
    with session_factory() as db:
        grievance = db.query(models.Grievance).one()
        assert grievance.priority_assessment is None


def test_priority_inputs_outside_rubric_are_rejected(priority_client):
    client, session_factory = priority_client
    response = client.post(
        "/grievances",
        json={
            "complaint_text": "A complaint with an invalid priority factor.",
            "location": "Ward 4",
            "reported_severity": 5,
        },
    )

    assert response.status_code == 422
    with session_factory() as db:
        assert db.query(models.Grievance).count() == 0
