from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import models
from database import Base, get_db
from action_agent.executor import import_department_directory
from intake_agent.graph import IntakeAgentService
from intake_agent.schemas import GeminiIntakeExtraction
from judging_policy_setup import (
    build_category_master_import_request,
    build_directory_import_request,
)
from policy_agent.importer import import_category_master
from policy_agent.engine import evaluate_policy
from policy_agent.schemas import (
    DepartmentDirectoryPolicyEntry,
    PolicyEvaluationInput,
)
from policy_agent.importer import get_active_master_entries


LOCATION = "Demo Village, Nanded district, Maharashtra"


class FakeEmbedder:
    model_name = "isolated-k6c-embedder"

    def encode(self, texts):
        return [[1.0, 0.0] for _ in texts]


class EmptyVectorStore:
    def upsert_records(self, records, embedder=None):
        return len(records)

    def query(self, *args, **kwargs):
        return []


@asynccontextmanager
async def _isolated_lifespan(_app):
    yield


@pytest.fixture
def citizen_api(tmp_path, monkeypatch):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    monkeypatch.setenv("JUDGING_SLA_DAYS", "3")
    monkeypatch.setenv("AUTH_TOKEN_SECRET", "k6c-isolated-auth-secret-with-enough-length")
    monkeypatch.setenv("SLA_SCHEDULER_ENABLED", "false")

    import case_memory_agent.rag as rag
    import duplicate_detection_agent.detector as duplicate_detector

    monkeypatch.setattr(rag, "get_vector_store", lambda *_: EmptyVectorStore())
    monkeypatch.setattr(rag, "get_embedding_provider", lambda *_: FakeEmbedder())
    monkeypatch.setattr(
        duplicate_detector,
        "get_embedding_provider",
        lambda *_: FakeEmbedder(),
    )

    engine = create_engine(
        f"sqlite:///{tmp_path / 'k6c_citizen.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    with factory() as db:
        import_category_master(
            db,
            build_category_master_import_request("isolated-test-admin"),
            models,
        )
        import_department_directory(
            db,
            build_directory_import_request("isolated-test-admin"),
            models,
        )

    def override_get_db():
        with factory() as db:
            yield db

    from main import app
    from intake_agent.graph import get_intake_service

    previous_lifespan = app.router.lifespan_context
    previous_overrides = app.dependency_overrides.copy()
    app.router.lifespan_context = _isolated_lifespan
    app.dependency_overrides[get_db] = override_get_db

    try:
        with TestClient(app) as client:
            yield client, factory
    finally:
        app.router.lifespan_context = previous_lifespan
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)
        app.dependency_overrides.pop(get_intake_service, None)
        engine.dispose()


FIVE_CASES = [
    (
        "Drinking water has not been supplied in Demo Village for five days.",
        "Drinking water not supplied",
        "Water Supply",
        "EVAL-CAT-WATER-001",
        "EVAL-DEPT-WATER",
        "Water Supply Evaluation Desk",
        3,
    ),
    (
        "Multiple potholes have damaged the main road in Demo Village.",
        "Potholes damaged the main road",
        "Roads & Public Works",
        "EVAL-CAT-ROADS-001",
        "EVAL-DEPT-ROADS",
        "Roads & Public Works Evaluation Desk",
        5,
    ),
    (
        "Repeated power supply interruptions are affecting households in Demo Village.",
        "Repeated power interruptions",
        "Electricity",
        "EVAL-CAT-ELECTRICITY-001",
        "EVAL-DEPT-ELECTRICITY",
        "Electricity Evaluation Desk",
        2,
    ),
    (
        "Farmers in Demo Village need agricultural extension and irrigation support.",
        "Agricultural extension and irrigation support",
        "Agriculture",
        "EVAL-CAT-AGRICULTURE-001",
        "EVAL-DEPT-AGRICULTURE",
        "Agriculture Evaluation Desk",
        7,
    ),
    (
        "Residents of Demo Village are facing difficulty accessing public health facility services.",
        "Difficulty accessing public health facilities",
        "Health",
        "EVAL-CAT-HEALTH-001",
        "EVAL-DEPT-HEALTH",
        "Health Evaluation Desk",
        5,
    ),
    (
        "Waste collection has stopped and garbage is accumulating in Demo Village.",
        "Waste collection and garbage accumulation",
        "Sanitation",
        "EVAL-CAT-SANITATION-001",
        "EVAL-DEPT-SANITATION",
        "Sanitation Evaluation Desk",
        3,
    ),
    (
        "The government school in Demo Village needs infrastructure maintenance.",
        "School infrastructure maintenance",
        "Education",
        "EVAL-CAT-EDUCATION-001",
        "EVAL-DEPT-EDUCATION",
        "Education Evaluation Desk",
        7,
    ),
    (
        "A blocked storm-water drain is causing water accumulation in Demo Village.",
        "Blocked drain causing water accumulation",
        "Drainage",
        "EVAL-CAT-DRAINAGE-001",
        "EVAL-DEPT-DRAINAGE",
        "Drainage Evaluation Desk",
        3,
    ),
    (
        "Streetlights are not functioning on the main road in Demo Village.",
        "Streetlights not functioning",
        "Street Lighting",
        "EVAL-CAT-STREETLIGHT-001",
        "EVAL-DEPT-STREETLIGHT",
        "Street Lighting Evaluation Desk",
        4,
    ),
]


@pytest.mark.parametrize(
    (
        "complaint",
        "problem",
        "suggested_category",
        "category_id",
        "department_id",
        "department_name",
        "sla_days",
    ),
    FIVE_CASES,
)
def test_citizen_to_department_integration(
    citizen_api,
    complaint,
    problem,
    suggested_category,
    category_id,
    department_id,
    department_name,
    sla_days,
):
    client, factory = citizen_api
    from main import app
    from intake_agent.graph import get_intake_service

    def fake_gemini(_transcript):
        return GeminiIntakeExtraction(
            detected_language="English",
            original_complaint=f"{complaint} {LOCATION}",
            problem=problem,
            duration=None,
            location=LOCATION,
            suggested_category=suggested_category,
            is_sensitive=False,
            missing_fields=[],
            requires_clarification=False,
            question=None,
            assistant_response="Please review and confirm your complaint.",
            complaint_summary=f"{problem}. Location: {LOCATION}",
        )

    app.dependency_overrides[get_intake_service] = lambda: IntakeAgentService(
        extractor=fake_gemini,
        model_name="isolated-k6c-model",
    )

    try:
        intake_response = client.post(
            "/ai/intake",
            json={"message": complaint},
        )
    finally:
        app.dependency_overrides.pop(get_intake_service, None)

    assert intake_response.status_code == 200, intake_response.text
    intake = intake_response.json()
    assert intake["requires_clarification"] is False
    assert intake["ready_for_confirmation"] is True
    assert intake["structured_draft"]["location"] == LOCATION
    assert intake["department_assigned"] is None

    from conftest import post_confirmed_grievance

    before = client.get("/health").status_code
    assert before == 200

    registration = post_confirmed_grievance(
        client,
        {
            "complaint_text": intake["structured_draft"]["complaint_text"],
            "problem": intake["structured_draft"]["problem"],
            "location": intake["structured_draft"]["location"],
            "suggested_category": intake["structured_draft"]["tentative_category"],
            "is_sensitive": False,
            "intake_session_id": intake["session_id"],
        },
        draft_version=intake["draft_version"],
    )
    assert registration.status_code == 201, registration.text
    registered = registration.json()

    assert registered["category"] == suggested_category
    assert registered["department"] == department_name
    assert registered["status"] == "Assigned"
    assert registered["tracking_credential"]

    tracking = client.get(
        f"/track/{registered['grievance_id']}",
        headers={
            "X-Citizen-Tracking-Credential": registered["tracking_credential"],
        },
    )
    assert tracking.status_code == 200, tracking.text
    assert tracking.json()["grievance_id"] == registered["grievance_id"]
    assert tracking.json()["current_status"] == "Assigned"

    with factory() as db:
        grievance = db.query(models.Grievance).filter_by(
            grievance_id=registered["grievance_id"]
        ).one()
        assert grievance.category_id == category_id
        assert grievance.department_id == department_id
        assert grievance.department == department_name
        assert grievance.sla_days == sla_days
        assert grievance.due_at is not None
        assert grievance.sla_status == "ON_TRACK"


def test_confirmation_replay_returns_original_grievance(citizen_api):
    client, factory = citizen_api
    submission = {
        "complaint_text": "Water supply is unavailable in Demo Village.",
        "location": LOCATION,
        "suggested_category": "Water Supply",
        "is_sensitive": False,
    }
    confirmation = client.post("/grievances/confirm", json={"submission": submission})
    assert confirmation.status_code == 200, confirmation.text
    confirmed = confirmation.json()
    confirmed_submission = dict(submission)
    confirmed_submission["intake_session_id"] = confirmed["intake_session_id"]
    headers = {"X-Intake-Confirmation": confirmed["confirmation_token"]}

    first = client.post(
        "/grievances",
        json=confirmed_submission,
        headers=headers,
    )
    assert first.status_code == 201, first.text

    replay = client.post(
        "/grievances",
        json=confirmed_submission,
        headers=headers,
    )
    assert replay.status_code == 201, replay.text
    assert replay.json()["grievance_id"] == first.json()["grievance_id"]
    with factory() as db:
        assert db.query(models.Grievance).count() == 1


def test_direct_registration_is_rejected_without_confirmation(citizen_api):
    client, factory = citizen_api
    response = client.post(
        "/grievances",
        json={
            "complaint_text": "No drinking water in Demo Village.",
            "location": LOCATION,
            "suggested_category": "Water Supply",
            "is_sensitive": False,
        },
    )
    assert response.status_code == 403
    with factory() as db:
        assert db.query(models.Grievance).count() == 0


def test_policy_safety_regressions(citizen_api):
    _client, factory = citizen_api
    with factory() as db:
        categories = get_active_master_entries(db, models)
        directory = [
            DepartmentDirectoryPolicyEntry.model_validate(row)
            for row in db.query(models.DepartmentDirectoryEntry).all()
        ]

    unknown = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="An unfamiliar interplanetary service complaint",
            location=LOCATION,
            suggested_category="Unknown",
            citizen_confirmed=True,
        ),
        categories,
        directory,
    )
    assert unknown.requires_human_review is True

    out_of_jurisdiction = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="Potholes damaged the main road",
            location="Ward 99 Outside",
            suggested_category="Roads & Public Works",
            citizen_confirmed=True,
        ),
        categories,
        directory,
    )
    assert out_of_jurisdiction.requires_human_review is True

    ambiguous = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint=(
                "Roads and exposed electricity wiring need review, and "
                "the school drainage is blocked in Demo Village."
            ),
            location=LOCATION,
            suggested_category="Roads & Public Works",
            citizen_confirmed=True,
        ),
        categories,
        directory,
    )
    assert ambiguous.requires_human_review is True
    assert ambiguous.department_assigned is None

    sensitive = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="A confidential water service complaint.",
            location=LOCATION,
            suggested_category="Water Supply",
            is_sensitive=True,
            citizen_confirmed=True,
        ),
        categories,
        directory,
    )
    assert sensitive.requires_human_review is True

    identity_hidden = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="A confidential water service complaint.",
            location=LOCATION,
            suggested_category="Water Supply",
            citizen_confirmed=True,
        ),
        [
            record.model_copy(update={"identity_hiding_required": True})
            if record.category_id == "EVAL-CAT-WATER-001"
            else record
            for record in categories
        ],
        directory,
    )
    assert identity_hidden.requires_human_review is True
