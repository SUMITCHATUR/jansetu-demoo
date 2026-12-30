import csv
import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from starlette.requests import Request

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_AI_AGENTS_DIR = _BACKEND_DIR.parent / "ai-agents"
if str(_AI_AGENTS_DIR) not in sys.path:
    sys.path.insert(0, str(_AI_AGENTS_DIR))
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from action_agent.executor import _parse_jurisdiction  # noqa: E402
import models  # noqa: E402
from database import Base, get_db  # noqa: E402
from conftest import authorize_test_admin, post_confirmed_grievance  # noqa: E402
from main import (  # noqa: E402
    app,
    confirm_grievance_submission,
    create_grievance,
)
from migrations import run_additive_migrations  # noqa: E402
from phase_h_scenario_metadata import (  # noqa: E402
    PHASE_H_SCENARIO_KEYS,
    trusted_demo_scenario_key,
)
from phase_h_demo import (  # noqa: E402
    _build_scenarios,
    _existing_record_matches_scenario,
    _make_internal_registration_request,
)
from schemas import GrievanceConfirmationRequest, GrievanceCreate  # noqa: E402
from tracking_credentials import hash_tracking_credential  # noqa: E402
from policy_agent.engine import evaluate_policy  # noqa: E402
from policy_agent.schemas import (  # noqa: E402
    CategoryMasterRecordInput,
    DepartmentDirectoryPolicyEntry,
    PolicyEvaluationInput,
)
from policy_agent.workflow import ConfirmedGrievanceWorkflow  # noqa: E402


def test_routine_scenario_uses_a_configured_d001_taluka():
    categories = [
        SimpleNamespace(
            category_id="C001",
            sensitive=False,
            identity_hiding_required=False,
            auto_resolution_allowed=True,
            subcategory="Road damage",
        ),
        SimpleNamespace(
            category_id="C010",
            sensitive=True,
            identity_hiding_required=True,
            subcategory="Sensitive concern",
        ),
        SimpleNamespace(
            category_id="C006",
            sensitive=False,
            identity_hiding_required=False,
            subcategory="Waste collection",
            department_id="D003",
        ),
    ]

    scenarios = _build_scenarios(categories)

    assert scenarios["routine"][0]["location"] == "Nanded, Ward 4, Community Hall"
    assert scenarios["routine"][0]["problem"]
    assert scenarios["routine"][0]["key"] == "phase-h-routine-potholes-v2"
    assert "phase-h-routine-potholes" in PHASE_H_SCENARIO_KEYS
    assert scenarios["routine"][0]["key"] in PHASE_H_SCENARIO_KEYS


def test_duplicate_scenarios_use_d003_valid_versioned_locations_and_preserve_old_keys():
    categories = [
        SimpleNamespace(
            category_id="C001",
            sensitive=False,
            identity_hiding_required=False,
            auto_resolution_allowed=True,
            subcategory="Road damage",
            department_id="D001",
        ),
        SimpleNamespace(
            category_id="C010",
            sensitive=True,
            identity_hiding_required=True,
            subcategory="Sensitive concern",
            department_id="D004",
        ),
        SimpleNamespace(
            category_id="C006",
            sensitive=False,
            identity_hiding_required=False,
            subcategory="Missed waste collection",
            department_id="D003",
        ),
    ]
    first_scenarios = _build_scenarios(categories)["duplicate"]
    second_scenarios = _build_scenarios(categories)["duplicate"]

    assert [scenario["key"] for scenario in first_scenarios] == [
        "phase-h-duplicate-waste-a-v2",
        "phase-h-duplicate-waste-b-v2",
    ]
    assert [scenario["key"] for scenario in second_scenarios] == [
        scenario["key"] for scenario in first_scenarios
    ]
    assert all(
        scenario["location"] == "Nanded, Ward 3, Community Hall"
        for scenario in first_scenarios
    )
    assert {
        "phase-h-duplicate-waste-a",
        "phase-h-duplicate-waste-b",
        *(scenario["key"] for scenario in first_scenarios),
    }.issubset(PHASE_H_SCENARIO_KEYS)

    directory_path = (
        _BACKEND_DIR.parent
        / "datasets"
        / "organizer_pack"
        / "department_directory.csv"
    )
    with directory_path.open(encoding="utf-8-sig", newline="") as directory_file:
        d003_row = next(
            row
            for row in csv.DictReader(directory_file)
            if row["department_id"] == "D003"
        )
    d003 = DepartmentDirectoryPolicyEntry(
        department_id=d003_row["department_id"],
        department=d003_row["department_name"],
        jurisdiction=_parse_jurisdiction(d003_row["jurisdiction_mapping"]),
    )
    category = CategoryMasterRecordInput(
        category_id="C006",
        category="Sanitation and Waste",
        subcategory="Missed waste collection",
        department_id="D003",
        department="Sanitation Department",
        sla_days=2,
        keywords=["Missed waste collection"],
    )

    expected_status_by_key = {
        "phase-h-duplicate-waste-a-v2": "APPROVED",
        "phase-h-duplicate-waste-b-v2": "HUMAN_REVIEW_REQUIRED",
    }
    for scenario in first_scenarios:
        decision = evaluate_policy(
            PolicyEvaluationInput(
                grievance_id=scenario["key"],
                original_complaint=scenario["complaint_text"],
                suggested_category=category.subcategory,
                location=scenario["location"],
                citizen_confirmed=True,
            ),
            [category],
            [d003],
        )
        assert decision.policy_status == expected_status_by_key[scenario["key"]]
        if decision.policy_status == "APPROVED":
            assert decision.requires_human_review is False
            assert decision.department_assigned == "Sanitation Department"
            assert any(
                "Department Directory mapping verified" in item
                for item in decision.policy_evidence
            )
            next_stage = "action_agent"
            expected_route = "duplicate_detection_node"
        else:
            assert decision.requires_human_review is True
            assert decision.department_assigned is None
            assert "insufficiently specific" in decision.review_reason
            next_stage = "human_review"
            expected_route = "human_review_node"
        assert ConfirmedGrievanceWorkflow()._route_after_policy(
            {"next_stage": next_stage, "decision": decision}
        ) == expected_route


def test_duplicate_scenario_existing_record_payload_guard_remains_active():
    categories = [
        SimpleNamespace(
            category_id="C001",
            sensitive=False,
            identity_hiding_required=False,
            auto_resolution_allowed=True,
            subcategory="Road damage",
            department_id="D001",
        ),
        SimpleNamespace(
            category_id="C010",
            sensitive=True,
            identity_hiding_required=True,
            subcategory="Sensitive concern",
            department_id="D004",
        ),
        SimpleNamespace(
            category_id="C006",
            sensitive=False,
            identity_hiding_required=False,
            subcategory="Missed waste collection",
            department_id="D003",
        ),
    ]
    scenario = _build_scenarios(categories)["duplicate"][0]
    existing = SimpleNamespace(
        data_origin="SYNTHETIC_DEMO",
        complaint_text=scenario["complaint_text"],
        location=scenario["location"],
        category_id=scenario["entry"].category_id,
        department_id=scenario["entry"].department_id,
    )

    assert _existing_record_matches_scenario(existing, scenario)
    conflicting_scenario = {**scenario, "location": "Ward 3, Community Hall"}
    assert not _existing_record_matches_scenario(existing, conflicting_scenario)


@pytest.mark.parametrize(
    "scenario_key",
    ["phase-h-duplicate-waste-a", "phase-h-duplicate-waste-b"],
)
def test_existing_duplicate_scenario_keys_remain_trusted(monkeypatch, scenario_key):
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    monkeypatch.setenv("DB_NAME", "jansetu_demo")
    request = Request(
        {
            "type": "http",
            "headers": [],
            "state": {"_phase_h_demo_scenario_key": scenario_key},
        }
    )

    assert trusted_demo_scenario_key(request) == scenario_key


@pytest.fixture()
def phase_h_client(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'phase_h.db'}",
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


def test_citizen_payload_cannot_set_synthetic_demo_markers(phase_h_client):
    client, session_factory = phase_h_client
    response = post_confirmed_grievance(
        client,
        {
            "complaint_text": "A test report about a broken public water tap.",
            "location": "Ward 4",
            "data_origin": "SYNTHETIC_DEMO",
            "demo_scenario_key": "phase-h-routine-potholes",
        },
    )

    assert response.status_code == 201, response.text
    with session_factory() as db:
        grievance = db.query(models.Grievance).one()
        assert grievance.data_origin is None
        assert grievance.demo_scenario_key is None


def test_trusted_demo_runner_marks_only_confirmed_scenario_records(phase_h_client, monkeypatch):
    _, session_factory = phase_h_client
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    monkeypatch.setenv("DB_NAME", "jansetu_demo")
    submission = GrievanceCreate(
        complaint_text="A synthetic demo report about a broken public water tap.",
        location="Ward 4",
        intake_session_id="PHASE-H-TEST-CONFIRMATION",
    )
    with session_factory() as db:
        confirmation = confirm_grievance_submission(
            GrievanceConfirmationRequest(submission=submission),
            db,
        )
        request = _make_internal_registration_request(
            submission.model_dump(mode="json"),
            confirmation.confirmation_token,
            "phase-h-routine-potholes",
        )
        response = asyncio.run(create_grievance(request, db))
        grievance = (
            db.query(models.Grievance)
            .filter(models.Grievance.grievance_id == response.grievance_id)
            .one()
        )
        assert grievance.data_origin == "SYNTHETIC_DEMO"
        assert grievance.demo_scenario_key == "phase-h-routine-potholes"
        assert "data_origin" not in response.model_dump()
        assert "demo_scenario_key" not in response.model_dump()


def test_sensitive_public_responses_withhold_complaint_and_identity_location(phase_h_client):
    client, session_factory = phase_h_client
    dummy_tracking_credential = "phase-h-test-tracking-credential-0123456789"
    with session_factory() as db:
        grievance = models.Grievance(
            grievance_id="GRV-SENSITIVE",
            tracking_credential_hash=hash_tracking_credential(
                dummy_tracking_credential
            ),
            complaint_text="Private synthetic details about a safety concern.",
            location="Ward 7, Community Park",
            landmark="Private landmark",
            sensitive=True,
            identity_hiding_required=True,
            status="Under Review",
        )
        db.add(grievance)
        db.commit()
        grievance_id = grievance.grievance_id

    response = client.get(
        f"/track/{grievance_id}",
        headers={
            "Authorization": "",
            "X-Citizen-Tracking-Credential": dummy_tracking_credential,
        },
    )
    assert response.status_code == 200
    assert "Private synthetic details" not in response.text
    assert "Private landmark" not in response.text
    assert "complaint_text" not in response.json()
    assert "location" not in response.json()
    assert "landmark" not in response.json()


def test_trusted_scenario_metadata_requires_demo_mode_and_allowlisted_key(monkeypatch):
    request = Request(
        {
            "type": "http",
            "headers": [],
            "state": {"_phase_h_demo_scenario_key": "phase-h-routine-potholes"},
        }
    )
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    monkeypatch.setenv("DB_NAME", "jansetu_demo")
    assert trusted_demo_scenario_key(request) == "phase-h-routine-potholes"

    invalid_key_request = Request(
        {
            "type": "http",
            "headers": [],
            "state": {"_phase_h_demo_scenario_key": "citizen-chosen-key"},
        }
    )
    with pytest.raises(HTTPException, match="Unknown synthetic demo scenario"):
        trusted_demo_scenario_key(invalid_key_request)

    monkeypatch.setenv("JANSETU_DEMO_MODE", "false")
    with pytest.raises(HTTPException, match="available only in the isolated demo database"):
        trusted_demo_scenario_key(request)


def test_demo_scenario_key_is_unique_but_ordinary_records_remain_unmarked(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'scenario_unique.db'}")
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(bind=engine)
    with session_factory() as db:
        db.add_all(
            [
                models.Grievance(grievance_id="GRV-UNKNOWN-1", complaint_text="Existing record one."),
                models.Grievance(grievance_id="GRV-UNKNOWN-2", complaint_text="Existing record two."),
            ]
        )
        db.commit()
        assert db.query(models.Grievance).filter(
            models.Grievance.demo_scenario_key.is_(None)
        ).count() == 2
        db.add(
            models.Grievance(
                grievance_id="GRV-DEMO-1",
                complaint_text="Synthetic scenario record one.",
                data_origin="SYNTHETIC_DEMO",
                demo_scenario_key="phase-h-routine-potholes",
            )
        )
        db.commit()
        db.add(
            models.Grievance(
                grievance_id="GRV-DEMO-2",
                complaint_text="Synthetic scenario record two.",
                data_origin="SYNTHETIC_DEMO",
                demo_scenario_key="phase-h-routine-potholes",
            )
        )
        with pytest.raises(IntegrityError):
            db.flush()
    engine.dispose()


def test_phase_h_migration_rejects_non_postgresql_demo_targets_before_writing(
    tmp_path, monkeypatch
):
    engine = create_engine(f"sqlite:///{tmp_path / 'must_not_migrate.db'}")
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    monkeypatch.setenv("DB_NAME", "jansetu_demo")

    with pytest.raises(RuntimeError, match="Demo migration guard rejected a non-demo target"):
        run_additive_migrations(engine)
    assert inspect(engine).get_table_names() == []
    engine.dispose()
