from pathlib import Path
import sys

from fastapi.testclient import TestClient
import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_AI_AGENTS_DIR = _BACKEND_DIR.parent / "ai-agents"
for _p in (str(_BACKEND_DIR), str(_AI_AGENTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from intake_agent.gemini_client import (  # noqa: E402
    AIConfigurationError,
    AITimeoutError,
    AIUpstreamError,
)
from intake_agent.graph import IntakeAgentService  # noqa: E402
from intake_agent.schemas import (  # noqa: E402
    AIIntakeRequest,
    GeminiIntakeExtraction,
    IntakeHistoryTurn,
)
from main import app  # noqa: E402
from intake_agent.graph import get_intake_service  # noqa: E402
from auth import create_auth_user, create_access_token  # noqa: E402
from database import Base, get_db  # noqa: E402
from policy_agent.schemas import CategoryMasterRecordInput  # noqa: E402
from policy_agent.engine import match_category_entries  # noqa: E402
from schemas import AIIntakeAssessment
import models  # noqa: E402


@pytest.fixture()
def confirmation_api(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'intake_confirmation.db'}",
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
            yield client, session_factory
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)
        engine.dispose()


def _registration_counts(session_factory):
    with session_factory() as db:
        return {
            "grievances": db.query(models.Grievance).count(),
            "status_history": db.query(models.StatusHistory).count(),
            "audits": db.query(models.AuditLog).count(),
            "actions": db.query(models.ActionExecution).count(),
            "notifications": db.query(models.Notification).count(),
        }


def test_direct_registration_without_server_confirmation_is_rejected(confirmation_api):
    client, session_factory = confirmation_api
    response = client.post(
        "/grievances",
        json={
            "complaint_text": "Water supply is unavailable in Ward 4.",
            "location": "Ward 4",
            "citizen_confirmed": True,
        },
    )

    assert response.status_code == 403
    assert _registration_counts(session_factory) == {
        "grievances": 0,
        "status_history": 0,
        "audits": 0,
        "actions": 0,
        "notifications": 0,
    }


def test_server_confirmation_token_is_one_use_without_registration_workflow(
    confirmation_api,
):
    from fastapi import HTTPException

    from intake_confirmation import consume_confirmation, establish_confirmation
    from schemas import GrievanceCreate

    _, session_factory = confirmation_api
    submission = GrievanceCreate(
        complaint_text="Water supply issue in Ward 1.",
        location="Ward 1",
        suggested_category="Water Supply",
    )
    with session_factory() as db:
        _, token, _ = establish_confirmation(
            db,
            submission,
            draft_version=None,
        )
        consume_confirmation(db, submission, token)
        with pytest.raises(HTTPException) as replay_error:
            consume_confirmation(db, submission, token)

    assert replay_error.value.status_code == 409


def test_explicit_confirmation_retry_returns_the_original_registration(confirmation_api):
    client, session_factory = confirmation_api
    submission = {
        "complaint_text": "Water supply is unavailable in Ward 4.",
        "location": "Ward 4",
        "suggested_category": "Water Supply",
    }
    confirmation = client.post(
        "/grievances/confirm",
        json={"submission": submission},
    )
    assert confirmation.status_code == 200
    confirmation_data = confirmation.json()
    confirmed_submission = {
        **submission,
        "intake_session_id": confirmation_data["intake_session_id"],
    }
    headers = {
        "X-Intake-Confirmation": confirmation_data["confirmation_token"],
    }

    registered = client.post(
        "/grievances",
        json=confirmed_submission,
        headers=headers,
    )
    replayed = client.post(
        "/grievances",
        json=confirmed_submission,
        headers=headers,
    )

    assert registered.status_code == 201, registered.text
    assert replayed.status_code == 201, replayed.text
    assert replayed.json()["grievance_id"] == registered.json()["grievance_id"]
    assert replayed.json()["tracking_credential"] == confirmation_data["confirmation_token"]
    assert _registration_counts(session_factory)["grievances"] == 1
    with session_factory() as db:
        row = db.query(models.IntakeDraftConfirmation).one()
        assert row.consumed_at is not None
        assert row.ai_intake_assessment is None
        assert row.confirmation_token_hash != confirmation_data["confirmation_token"]
        assert row.draft_payload_hash
        assert row.confirmed_payload_hash
        admin = create_auth_user(
            db,
            username="legacy.assessment.admin",
            password="isolated-legacy-assessment-password",
            role="ADMIN",
        )
        db.add(admin)
        db.commit()
        admin_id = admin.id

    detail = client.get(
        f"/admin/grievances/{registered.json()['grievance_id']}",
        headers={"Authorization": f"Bearer {create_access_token(admin_id)}"},
    )
    assert detail.status_code == 200
    assert detail.json()["ai_intake_assessment"] is None


def test_expired_confirmation_is_rejected_without_registration(confirmation_api):
    from datetime import datetime, timedelta, timezone

    client, session_factory = confirmation_api
    submission = {
        "complaint_text": "Water supply is unavailable in Ward 4.",
        "location": "Ward 4",
    }
    confirmation = client.post(
        "/grievances/confirm",
        json={"submission": submission},
    )
    confirmation_data = confirmation.json()
    with session_factory() as db:
        row = db.query(models.IntakeDraftConfirmation).one()
        row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()

    response = client.post(
        "/grievances",
        json={
            **submission,
            "intake_session_id": confirmation_data["intake_session_id"],
        },
        headers={"X-Intake-Confirmation": confirmation_data["confirmation_token"]},
    )

    assert response.status_code == 410
    assert _registration_counts(session_factory) == {
        "grievances": 0,
        "status_history": 0,
        "audits": 0,
        "actions": 0,
        "notifications": 0,
    }


def test_changed_registration_payload_does_not_match_confirmation(confirmation_api):
    client, session_factory = confirmation_api
    submission = {
        "complaint_text": "Water supply is unavailable in Ward 4.",
        "location": "Ward 4",
    }
    confirmation = client.post(
        "/grievances/confirm",
        json={"submission": submission},
    )
    confirmation_data = confirmation.json()

    response = client.post(
        "/grievances",
        json={
            **submission,
            "location": "Ward 7",
            "intake_session_id": confirmation_data["intake_session_id"],
        },
        headers={"X-Intake-Confirmation": confirmation_data["confirmation_token"]},
    )

    assert response.status_code == 409
    assert _registration_counts(session_factory) == {
        "grievances": 0,
        "status_history": 0,
        "audits": 0,
        "actions": 0,
        "notifications": 0,
    }


def test_ai_draft_confirmation_workflow_registers_exact_draft(confirmation_api):
    client, session_factory = confirmation_api

    with session_factory() as db:
        dataset = models.CategoryMasterDataset(
            source_format="json",
            raw_content="[]",
            record_count=1,
            is_active=True,
            uploaded_by="isolated-test",
        )
        db.add(dataset)
        db.flush()
        db.add(
            models.CategoryMasterEntry(
                dataset_id=dataset.id,
                category_id="TEST-WATER-001",
                category="Water Supply",
                subcategory="No water supply",
                department_id="TEST-WATER-DEPT",
                department="Water Department",
                jurisdiction=["Ward 4"],
                sla_days=3,
                sensitive=False,
                identity_hiding_required=False,
                keywords=["no water"],
                is_active=True,
            )
        )
        db.commit()

    def extractor(_transcript):
        return GeminiIntakeExtraction(
            detected_language="English",
            original_complaint="No water supply in Ward 4.",
            problem="No water supply",
            duration=None,
            location="Ward 4",
            suggested_category="No water supply",
            sentiment="NEGATIVE",
            category_confidence_estimate=0.81,
            is_sensitive=False,
            missing_fields=[],
            requires_clarification=False,
            question=None,
            assistant_response="Please confirm the summary.",
            complaint_summary="No water supply in Ward 4.",
        )

    service = IntakeAgentService(extractor=extractor, model_name="test-model")
    app.dependency_overrides[get_intake_service] = lambda: service
    draft = client.post(
        "/ai/intake",
        json={
            "message": "No water supply in Ward 4.",
            "session_id": "INTAKE-UI-CONFIRMATION",
        },
    ).json()
    assert draft["draft_version"]
    submission = {
        "complaint_text": draft["structured_draft"]["complaint_text"],
        "location": draft["structured_draft"]["location"],
        "suggested_category": draft["structured_draft"]["tentative_category"],
        "is_sensitive": draft["structured_draft"]["is_sensitive"],
        "intake_session_id": draft["session_id"],
        "ai_intake_assessment": {
            "complaint_summary": "CLIENT-FORGED",
            "sentiment": "POSITIVE",
            "ai_suggested_category": "CLIENT-FORGED",
            "category_confidence_estimate": 1.0,
        },
    }

    confirmation = client.post(
        "/grievances/confirm",
        json={
            "submission": submission,
            "draft_version": draft["draft_version"],
        },
    )
    assert confirmation.status_code == 200
    confirmation_data = confirmation.json()
    registration = client.post(
        "/grievances",
        json=submission,
        headers={"X-Intake-Confirmation": confirmation_data["confirmation_token"]},
    )

    assert registration.status_code == 201, registration.text
    assert _registration_counts(session_factory)["grievances"] == 1
    with session_factory() as db:
        grievance = db.query(models.Grievance).one()
        assert grievance.ai_intake_assessment == {
            "complaint_summary": "No water supply in Ward 4.",
            "sentiment": "NEGATIVE",
            "ai_suggested_category": "No water supply",
            "category_confidence_estimate": 0.81,
        }
        admin = create_auth_user(
            db,
            username="assessment.admin",
            password="isolated-assessment-admin-password",
            role="ADMIN",
        )
        db.add(admin)
        db.commit()
        admin_id = admin.id

    from auth import create_access_token

    authorized_headers = {
        "Authorization": f"Bearer {create_access_token(admin_id)}",
    }
    detail = client.get(
        f"/admin/grievances/{registration.json()['grievance_id']}",
        headers=authorized_headers,
    )
    assert detail.status_code == 200
    assert detail.json()["ai_intake_assessment"]["sentiment"] == "NEGATIVE"
    assert detail.json()["ai_intake_assessment"]["complaint_summary"] == (
        "No water supply in Ward 4."
    )
    assert detail.json()["ai_intake_assessment"]["ai_suggested_category"] == (
        "No water supply"
    )
    assert detail.json()["ai_intake_assessment"]["category_confidence_estimate"] == 0.81
    list_response = client.get("/admin/grievances", headers=authorized_headers)
    assert list_response.status_code == 200
    assert "ai_intake_assessment" not in list_response.json()[0]


def test_policy_evidence_text_round_trips_confirm_and_register(confirmation_api):
    """Regression: policy_evidence_text must be bound into the draft hash and
    forwarded identically on confirm and register, otherwise registration 409s."""
    client, session_factory = confirmation_api

    with session_factory() as db:
        dataset = models.CategoryMasterDataset(
            source_format="json",
            raw_content="[]",
            record_count=1,
            is_active=True,
            uploaded_by="isolated-test",
        )
        db.add(dataset)
        db.flush()
        db.add(
            models.CategoryMasterEntry(
                dataset_id=dataset.id,
                category_id="TEST-DRAIN-001",
                category="Drainage and Flooding",
                subcategory="Blocked drainage",
                department_id="TEST-DRAIN-DEPT",
                department="Sanitation Department",
                jurisdiction=["Ward 4"],
                sla_days=4,
                sensitive=False,
                identity_hiding_required=False,
                keywords=["blocked drainage"],
                is_active=True,
            )
        )
        db.commit()

    def extractor(_transcript):
        return GeminiIntakeExtraction(
            detected_language="Marathi",
            original_complaint="नाले भरलेले आहेत, पाणी घरात शिरते.",
            problem="नाले भरलेले",
            duration=None,
            location="Ward 4",
            suggested_category="Blocked drainage",
            policy_evidence_text="blocked drainage",
            sentiment="NEGATIVE",
            is_sensitive=False,
            missing_fields=[],
            requires_clarification=False,
            question=None,
            assistant_response="Please confirm.",
            complaint_summary="Blocked drainage in Ward 4.",
        )

    service = IntakeAgentService(extractor=extractor, model_name="test-model")
    app.dependency_overrides[get_intake_service] = lambda: service
    draft = client.post(
        "/ai/intake",
        json={"message": "नाले भरलेले आहेत", "session_id": "INTAKE-PET-TEST"},
    ).json()
    assert draft["draft_version"]
    assert draft["structured_draft"]["policy_evidence_text"] == "blocked drainage"

    submission = {
        "complaint_text": draft["structured_draft"]["complaint_text"],
        "problem": draft["structured_draft"]["problem"],
        "location": draft["structured_draft"]["location"],
        "suggested_category": draft["structured_draft"]["tentative_category"],
        "policy_evidence_text": draft["structured_draft"]["policy_evidence_text"],
        "is_sensitive": draft["structured_draft"]["is_sensitive"],
        "intake_session_id": draft["session_id"],
    }

    # Tampered evidence text must fail draft binding, not silently register.
    tampered = dict(submission, policy_evidence_text="tampered evidence")
    bad_confirm = client.post(
        "/grievances/confirm",
        json={"submission": tampered, "draft_version": draft["draft_version"]},
    )
    assert bad_confirm.status_code == 409

    confirmation = client.post(
        "/grievances/confirm",
        json={"submission": submission, "draft_version": draft["draft_version"]},
    )
    assert confirmation.status_code == 200
    registration = client.post(
        "/grievances",
        json=submission,
        headers={"X-Intake-Confirmation": confirmation.json()["confirmation_token"]},
    )
    assert registration.status_code == 201, registration.text
    assert _registration_counts(session_factory)["grievances"] == 1


def test_intake_correction_invalidates_old_confirmation_and_draft_version(confirmation_api):
    client, session_factory = confirmation_api
    calls = []

    def extractor(_transcript):
        calls.append(True)
        location = "Ward 4" if len(calls) == 1 else "Ward 7"
        return GeminiIntakeExtraction(
            detected_language="English",
            original_complaint=f"No water supply in {location}.",
            problem="No water supply",
            duration=None,
            location=location,
            suggested_category="Water Supply",
            sentiment="NEGATIVE" if len(calls) == 1 else "NEUTRAL",
            category_confidence_estimate=0.9 if len(calls) == 1 else None,
            is_sensitive=False,
            missing_fields=[],
            requires_clarification=False,
            question=None,
            assistant_response="Please confirm the summary.",
            complaint_summary=f"No water supply in {location}.",
        )

    service = IntakeAgentService(extractor=extractor, model_name="test-model")
    app.dependency_overrides[get_intake_service] = lambda: service
    requested_session_id = "INTAKE-CONFIRMATION-CORRECTION"
    first = client.post(
        "/ai/intake",
        json={"message": "No water in Ward 4.", "session_id": requested_session_id},
    ).json()
    session_id = first["session_id"]
    first_submission = {
        "complaint_text": first["structured_draft"]["complaint_text"],
        "location": first["structured_draft"]["location"],
        "suggested_category": first["structured_draft"]["tentative_category"],
        "is_sensitive": first["structured_draft"]["is_sensitive"],
        "intake_session_id": session_id,
    }
    confirmation = client.post(
        "/grievances/confirm",
        json={
            "submission": first_submission,
            "draft_version": first["draft_version"],
        },
    )
    assert confirmation.status_code == 200
    confirmation_data = confirmation.json()

    corrected = client.post(
        "/ai/intake",
        json={
            "message": "Correction: use Ward 7 instead.",
            "session_id": session_id,
        },
    ).json()
    stale_confirmation = client.post(
        "/grievances",
        json=first_submission,
        headers={"X-Intake-Confirmation": confirmation_data["confirmation_token"]},
    )
    stale_version = client.post(
        "/grievances/confirm",
        json={
            "submission": first_submission,
            "draft_version": first["draft_version"],
        },
    )

    assert first["draft_version"] != corrected["draft_version"]
    assert corrected["structured_draft"]["location"] == "Ward 7"
    assert stale_confirmation.status_code == 403
    assert stale_version.status_code == 409
    assert _registration_counts(session_factory)["grievances"] == 0

    corrected_submission = {
        "complaint_text": corrected["structured_draft"]["complaint_text"],
        "location": corrected["structured_draft"]["location"],
        "suggested_category": corrected["structured_draft"]["tentative_category"],
        "is_sensitive": corrected["structured_draft"]["is_sensitive"],
        "intake_session_id": corrected["session_id"],
    }
    current_confirmation = client.post(
        "/grievances/confirm",
        json={
            "submission": corrected_submission,
            "draft_version": corrected["draft_version"],
        },
    )
    assert current_confirmation.status_code == 200
    current_registration = client.post(
        "/grievances",
        json=corrected_submission,
        headers={
            "X-Intake-Confirmation": current_confirmation.json()["confirmation_token"]
        },
    )
    assert current_registration.status_code == 201, current_registration.text
    with session_factory() as db:
        grievance = db.query(models.Grievance).one()
        assert grievance.ai_intake_assessment["sentiment"] == "NEUTRAL"
        assert grievance.ai_intake_assessment["complaint_summary"].endswith("Ward 7.")


def test_gemini_sentiment_and_confidence_validation():
    base = {
        "detected_language": "English",
        "original_complaint": "The water supply is interrupted in Ward 4.",
        "problem": "Water supply interruption",
        "location": "Ward 4",
        "suggested_category": "Water supply interruption",
        "requires_clarification": False,
        "assistant_response": "Please confirm the summary.",
        "complaint_summary": "Water supply interruption in Ward 4.",
    }
    valid = GeminiIntakeExtraction.model_validate(
        {
            **base,
            "sentiment": "NEGATIVE",
            "category_confidence_estimate": 0.72,
        }
    )
    assert valid.sentiment == "NEGATIVE"
    assert valid.category_confidence_estimate == 0.72
    assert GeminiIntakeExtraction.model_validate(
        {**base, "sentiment": "UNKNOWN", "category_confidence_estimate": 0.0}
    ).category_confidence_estimate == 0.0
    assert GeminiIntakeExtraction.model_validate(
        {**base, "sentiment": "POSITIVE", "category_confidence_estimate": 1.0}
    ).category_confidence_estimate == 1.0
    with pytest.raises(ValidationError):
        GeminiIntakeExtraction.model_validate({**base, "sentiment": "MIXED"})
    with pytest.raises(ValidationError):
        GeminiIntakeExtraction.model_validate(
            {**base, "category_confidence_estimate": 1.01}
        )
    with pytest.raises(ValidationError):
        GeminiIntakeExtraction.model_validate(
            {**base, "category_confidence_estimate": -0.01}
        )


def test_category_confidence_is_null_when_category_is_missing_or_ambiguous():
    def missing_category_extractor(_transcript):
        return GeminiIntakeExtraction(
            detected_language="English",
            original_complaint="Water supply issue in Ward 1.",
            problem="Water supply issue",
            location="Ward 1",
            suggested_category=None,
            sentiment="NEUTRAL",
            category_confidence_estimate=0.95,
            requires_clarification=False,
            assistant_response="Please confirm.",
            complaint_summary="Water supply issue in Ward 1.",
        )

    missing_category = IntakeAgentService(
        extractor=missing_category_extractor,
        model_name="test-model",
    ).run(
        AIIntakeRequest(message="Water supply issue in Ward 1."),
        master_entries=_water_category_entries(),
    )
    assert missing_category.category_confidence_estimate is None

    def unsupported_extractor(_transcript):
        return GeminiIntakeExtraction(
            detected_language="English",
            original_complaint="A civic problem in Ward 1.",
            problem="A civic problem",
            location="Ward 1",
            suggested_category="Unsupported category",
            sentiment="NEUTRAL",
            category_confidence_estimate=0.95,
            requires_clarification=False,
            assistant_response="Please confirm.",
            complaint_summary="A civic problem in Ward 1.",
        )

    unsupported = IntakeAgentService(
        extractor=unsupported_extractor,
        model_name="test-model",
    ).run(
        AIIntakeRequest(message="A civic problem in Ward 1."),
        master_entries=_water_category_entries(),
    )
    assert unsupported.category_confidence_estimate is None

    def ambiguous_extractor(_transcript):
        return GeminiIntakeExtraction(
            detected_language="English",
            original_complaint="Water supply issue in Ward 1.",
            problem="Water supply issue",
            location="Ward 1",
            suggested_category="Water Supply",
            sentiment="NEGATIVE",
            category_confidence_estimate=0.95,
            requires_clarification=False,
            assistant_response="Please clarify the category.",
            complaint_summary="Water supply issue in Ward 1.",
        )

    ambiguous = IntakeAgentService(
        extractor=ambiguous_extractor,
        model_name="test-model",
    ).run(
        AIIntakeRequest(message="Water supply issue in Ward 1."),
        master_entries=_water_category_entries(),
    )
    assert ambiguous.requires_clarification is True
    assert ambiguous.category_confidence_estimate is None


def test_supported_category_keeps_model_estimated_confidence():
    def extractor(_transcript):
        return GeminiIntakeExtraction(
            detected_language="English",
            original_complaint="Streetlight outage in Ward 2.",
            problem="Streetlight outage",
            location="Ward 2",
            suggested_category="Streetlight outage",
            sentiment="NEGATIVE",
            category_confidence_estimate=0.82,
            requires_clarification=False,
            assistant_response="Please confirm the summary.",
            complaint_summary="Streetlight outage in Ward 2.",
        )

    response = IntakeAgentService(
        extractor=extractor,
        model_name="test-model",
    ).run(
        AIIntakeRequest(message="Streetlight outage in Ward 2."),
        master_entries=_streetlight_category_entries(),
    )
    assert response.category_confidence_estimate == 0.82
    assert response.structured_draft is not None
    assert response.structured_draft.ai_suggested_category == "Streetlight outage"


def test_exact_subcategory_match_returns_only_matching_entry():
    entries = _streetlight_category_entries()

    matches, strategy = match_category_entries(
        suggested_category="Streetlight outage",
        complaint_text="The streetlight is not working in Ward 2.",
        problem="Streetlight outage",
        entries=entries,
    )

    assert [entry.category_id for entry in matches] == ["SL001"]
    assert "ambiguous" not in strategy


def test_unsupported_subcategory_match_returns_no_entries():
    matches, strategy = match_category_entries(
        suggested_category="Unsupported category",
        complaint_text="A civic problem in Ward 1.",
        problem="A civic problem",
        entries=_water_category_entries(),
    )

    assert matches == []
    assert strategy == "no_match"


def test_parent_category_match_remains_genuinely_ambiguous():
    matches, strategy = match_category_entries(
        suggested_category="Street Lighting",
        complaint_text="A streetlight problem in Ward 2.",
        problem="Streetlight problem",
        entries=_streetlight_category_entries(),
    )

    assert len(matches) == 2
    assert "ambiguous" in strategy


def test_exposed_electrical_wire_resolves_to_active_master_subcategory():
    entry = CategoryMasterRecordInput(
        category_id="C010",
        category="Street Lighting and Electricity",
        subcategory="Exposed wire / electrical hazard",
        department_id="D005",
        department="Electricity Distribution Department",
        sla_days=1,
        sensitive=True,
        identity_hiding_required=True,
        auto_resolution_allowed=False,
    )
    complaint = "An exposed electrical wire is hanging near a public path in Nanded."

    matches, strategy = match_category_entries(
        suggested_category="Electricity & Streetlights",
        complaint_text=complaint,
        problem="An exposed electrical wire",
        entries=[entry],
    )

    assert [match.category_id for match in matches] == ["C010"]
    assert "subcategory_complaint_evidence" in strategy

    response = IntakeAgentService(
        extractor=lambda _transcript: GeminiIntakeExtraction(
            detected_language="English",
            original_complaint=complaint,
            problem="An exposed electrical wire",
            location="Nanded",
            suggested_category="Electricity & Streetlights",
            is_sensitive=True,
            requires_clarification=False,
            assistant_response="Please review and confirm the summary.",
        ),
        model_name="test-model",
    ).run(
        AIIntakeRequest(message=complaint),
        master_entries=[entry],
    )

    assert response.original_complaint == complaint
    assert response.suggested_category == "Exposed wire / electrical hazard"
    assert response.structured_draft is not None
    assert response.structured_draft.tentative_category == (
        "Exposed wire / electrical hazard"
    )
    assert response.category_confidence_estimate is None


def test_intake_prompt_contains_only_the_active_category_options():
    entry = _streetlight_category_entries()[0]
    captured = {}

    def extractor(transcript: str) -> GeminiIntakeExtraction:
        captured["transcript"] = transcript
        return GeminiIntakeExtraction(
            detected_language="English",
            original_complaint="A streetlight is not working in Ward 2.",
            problem="Streetlight is not working",
            location="Ward 2",
            suggested_category="Streetlight outage",
            requires_clarification=False,
            assistant_response="Please confirm the summary.",
        )

    IntakeAgentService(extractor=extractor, model_name="test-model").run(
        AIIntakeRequest(message="A streetlight is not working in Ward 2."),
        master_entries=[entry],
    )

    assert '"category_id": "SL001"' in captured["transcript"]
    assert '"subcategory": "Streetlight outage"' in captured["transcript"]
    assert '"category_id": "C010"' not in captured["transcript"]


def test_broad_active_parent_suggestion_requires_intake_clarification():
    entries = [
        CategoryMasterRecordInput(
            category_id=category_id,
            category="Street Lighting and Electricity",
            subcategory=subcategory,
            department_id="D005",
            department="Electricity Distribution Department",
            sla_days=1,
            sensitive=sensitive,
            identity_hiding_required=identity_hiding_required,
            auto_resolution_allowed=auto_resolution_allowed,
        )
        for (
            category_id,
            subcategory,
            sensitive,
            identity_hiding_required,
            auto_resolution_allowed,
        ) in (
            ("C009", "Streetlight not working", False, False, True),
            ("C010", "Exposed wire / electrical hazard", True, True, False),
        )
    ]

    response = IntakeAgentService(
        extractor=lambda _transcript: GeminiIntakeExtraction(
            detected_language="English",
            original_complaint="A street lighting and electricity issue in Nanded.",
            problem="A street lighting and electricity issue",
            location="Nanded",
            suggested_category="Street Lighting and Electricity",
            requires_clarification=False,
            assistant_response="Please confirm the summary.",
        ),
        model_name="test-model",
    ).run(
        AIIntakeRequest(
            message="A street lighting and electricity issue in Nanded.",
        ),
        master_entries=entries,
    )

    assert response.requires_clarification is True
    assert response.ready_for_confirmation is False
    assert response.structured_draft is None
    assert "Streetlight not working" in (response.question or "")
    assert "Exposed wire / electrical hazard" in (response.question or "")


def test_ai_intake_assessment_schema_rejects_confidence_without_category():
    with pytest.raises(ValidationError):
        AIIntakeAssessment(
            complaint_summary="Summary",
            sentiment="NEGATIVE",
            category_confidence_estimate=0.8,
        )


def _make_test_client(extractor_fn):
    service = IntakeAgentService(extractor=extractor_fn, model_name="gemini-3.8-flash")
    app.dependency_overrides[get_intake_service] = lambda: service
    return TestClient(app)


def _water_category_entries():
    shared = {
        "category": "Water Supply",
        "department_id": "D002",
        "department": "Water Department",
        "jurisdiction": ["Ward 1"],
    }
    return [
        CategoryMasterRecordInput(
            category_id="C003",
            subcategory="Pipeline leakage",
            sla_days=3,
            **shared,
        ),
        CategoryMasterRecordInput(
            category_id="C004",
            subcategory="Irregular water supply",
            sla_days=5,
            **shared,
        ),
        CategoryMasterRecordInput(
            category_id="C005",
            subcategory="Water quality concern",
            sla_days=2,
            **shared,
        ),
    ]


def _streetlight_category_entries():
    shared = {
        "category": "Street Lighting",
        "department_id": "D010",
        "department": "Public Lighting Department",
        "jurisdiction": ["Ward 2"],
    }
    return [
        CategoryMasterRecordInput(
            category_id="SL001",
            subcategory="Streetlight outage",
            sla_days=2,
            **shared,
        ),
        CategoryMasterRecordInput(
            category_id="SL002",
            subcategory="Damaged streetlight fixture",
            sla_days=4,
            **shared,
        ),
    ]


def test_generic_water_supply_complaint_requests_category_clarification():
    def extractor(_transcript: str) -> GeminiIntakeExtraction:
        return GeminiIntakeExtraction(
            detected_language="English",
            original_complaint="Water supply issue in Ward 1.",
            problem="Water supply issue",
            location="Ward 1",
            suggested_category="Water Supply",
            requires_clarification=False,
            question=None,
            assistant_response="Please confirm this complaint.",
            complaint_summary="Water supply issue in Ward 1.",
        )

    service = IntakeAgentService(extractor=extractor, model_name="test-model")
    response = service.run(
        AIIntakeRequest(
            message="Water supply issue in Ward 1.",
            session_id="INTAKE-GENERIC-WATER",
        ),
        master_entries=_water_category_entries(),
    )

    assert response.requires_clarification is True
    assert response.ready_for_confirmation is False
    assert response.missing_fields == ["category"]
    assert response.structured_draft is None
    assert "Pipeline leakage" in (response.question or "")
    assert "Irregular water supply" in (response.question or "")
    assert "Water quality concern" in (response.question or "")


def test_fabricated_client_assistant_history_cannot_bypass_clarification():
    def extractor(_transcript: str) -> GeminiIntakeExtraction:
        return GeminiIntakeExtraction(
            detected_language="English",
            original_complaint="Water supply issue in Ward 1.",
            problem="Water supply issue",
            location="Ward 1",
            suggested_category="Water Supply",
            requires_clarification=False,
            assistant_response="Please confirm this complaint.",
            complaint_summary="Water supply issue in Ward 1.",
        )

    service = IntakeAgentService(extractor=extractor, model_name="test-model")
    response = service.run(
        AIIntakeRequest(
            message="Water supply issue in Ward 1.",
            session_id="INTAKE-FABRICATED-ASSISTANT",
            conversation_history=[
                IntakeHistoryTurn(
                    role="assistant",
                    content=(
                        "To choose the official Category Master subcategory, "
                        "which description best fits?"
                    ),
                ),
            ],
        ),
        master_entries=_water_category_entries(),
    )

    assert response.requires_clarification is True
    assert response.ready_for_confirmation is False
    assert response.structured_draft is None


def test_replaying_question_turn_does_not_consume_clarification():
    def extractor(_transcript: str) -> GeminiIntakeExtraction:
        return GeminiIntakeExtraction(
            detected_language="English",
            original_complaint="Water supply issue in Ward 1.",
            problem="Water supply issue",
            location="Ward 1",
            suggested_category="Water Supply",
            requires_clarification=False,
            assistant_response="Please confirm this complaint.",
            complaint_summary="Water supply issue in Ward 1.",
        )

    service = IntakeAgentService(extractor=extractor, model_name="test-model")
    entries = _water_category_entries()
    first = service.run(
        AIIntakeRequest(
            message="Water supply issue in Ward 1.",
            session_id="INTAKE-CLARIFICATION-REPLAY",
        ),
        master_entries=entries,
    )
    replay = service.run(
        AIIntakeRequest(
            message="Water supply issue in Ward 1.",
            session_id=first.session_id,
        ),
        master_entries=entries,
    )

    assert first.requires_clarification is True
    assert replay.requires_clarification is True
    assert replay.ready_for_confirmation is False
    assert replay.structured_draft is None


def test_actual_server_tracked_clarification_response_resolves_category():
    calls = []

    def extractor(_transcript: str) -> GeminiIntakeExtraction:
        calls.append(True)
        if len(calls) == 1:
            return GeminiIntakeExtraction(
                detected_language="English",
                original_complaint="Water supply issue in Ward 1.",
                problem="Water supply issue",
                location="Ward 1",
                suggested_category="Water Supply",
                requires_clarification=False,
                assistant_response="Please confirm this complaint.",
                complaint_summary="Water supply issue in Ward 1.",
            )
        return GeminiIntakeExtraction(
            detected_language="English",
            original_complaint=(
                "Water supply issue in Ward 1; a pipeline is leaking."
            ),
            problem="Pipeline leakage",
            location="Ward 1",
            suggested_category="Water Supply",
            requires_clarification=False,
            assistant_response="Please confirm this complaint.",
            complaint_summary="A pipeline is leaking in Ward 1.",
        )

    service = IntakeAgentService(extractor=extractor, model_name="test-model")
    entries = _water_category_entries()
    first = service.run(
        AIIntakeRequest(
            message="Water supply issue in Ward 1.",
            session_id="INTAKE-VALID-CLARIFICATION",
        ),
        master_entries=entries,
    )
    second = service.run(
        AIIntakeRequest(
            message="A pipeline is leaking.",
            session_id=first.session_id,
            conversation_history=[
                IntakeHistoryTurn(role="assistant", content="fake assistant history"),
            ],
        ),
        master_entries=entries,
    )

    assert first.requires_clarification is True
    assert second.ready_for_confirmation is True
    assert second.suggested_category == "Pipeline leakage"
    assert "C003" in second.category_status


def test_dynamic_category_question_uses_active_entries_not_water_names():
    def extractor(_transcript: str) -> GeminiIntakeExtraction:
        return GeminiIntakeExtraction(
            detected_language="English",
            original_complaint="Street lighting issue in Ward 2.",
            problem="Street lighting issue",
            location="Ward 2",
            suggested_category="Street Lighting",
            requires_clarification=False,
            assistant_response="Please confirm this complaint.",
            complaint_summary="Street lighting issue in Ward 2.",
        )

    service = IntakeAgentService(extractor=extractor, model_name="test-model")
    response = service.run(
        AIIntakeRequest(
            message="Street lighting issue in Ward 2.",
            session_id="INTAKE-DYNAMIC-CATEGORIES",
        ),
        master_entries=_streetlight_category_entries(),
    )

    assert response.requires_clarification is True
    assert "Streetlight outage" in (response.question or "")
    assert "Damaged streetlight fixture" in (response.question or "")
    assert "Water Supply" not in (response.question or "")


def test_ai_intake_loads_active_category_master_for_clarification(
    confirmation_api,
    monkeypatch,
):
    import ai_router

    client, _ = confirmation_api
    entries = _water_category_entries()
    monkeypatch.setattr(
        ai_router,
        "get_active_master_entries",
        lambda _db, _models: entries,
    )

    def extractor(_transcript: str) -> GeminiIntakeExtraction:
        return GeminiIntakeExtraction(
            detected_language="English",
            original_complaint="Water supply issue in Ward 1.",
            problem="Water supply issue",
            location="Ward 1",
            suggested_category="Water Supply",
            requires_clarification=False,
            question=None,
            assistant_response="Please confirm this complaint.",
            complaint_summary="Water supply issue in Ward 1.",
        )

    app.dependency_overrides[get_intake_service] = lambda: IntakeAgentService(
        extractor=extractor,
        model_name="test-model",
    )
    try:
        response = client.post(
            "/ai/intake",
            json={
                "message": "Water supply issue in Ward 1.",
                "session_id": "INTAKE-ROUTE-CATEGORY-MASTER",
            },
        )
    finally:
        app.dependency_overrides.pop(get_intake_service, None)

    assert response.status_code == 200
    assert response.json()["requires_clarification"] is True
    assert response.json()["draft_version"] is None


def test_unresolved_category_after_clarification_requires_human_review():
    def extractor(_transcript: str) -> GeminiIntakeExtraction:
        return GeminiIntakeExtraction(
            detected_language="English",
            original_complaint="Water supply issue in Ward 1.",
            problem="Water supply issue",
            location="Ward 1",
            suggested_category="Water Supply",
            requires_clarification=False,
            question=None,
            assistant_response="Please review and confirm the complaint.",
            complaint_summary="Water supply issue in Ward 1.",
        )

    service = IntakeAgentService(extractor=extractor, model_name="test-model")
    entries = _water_category_entries()
    first = service.run(
        AIIntakeRequest(
            message="Water supply issue in Ward 1.",
            session_id="INTAKE-UNRESOLVED-WATER",
        ),
        master_entries=entries,
    )
    second = service.run(
        AIIntakeRequest(
            message="I am not sure which one.",
            session_id=first.session_id,
        ),
        master_entries=entries,
    )

    assert first.requires_clarification is True
    assert second.requires_clarification is False
    assert second.ready_for_confirmation is True
    assert second.category_status.startswith("Category unresolved")
    assert second.structured_draft is not None
    assert "human policy review will be required" in second.assistant_response


def test_modified_complaint_invalidates_answered_clarification_state():
    calls = []

    def extractor(_transcript: str) -> GeminiIntakeExtraction:
        calls.append(True)
        original_complaints = [
            "Water supply issue in Ward 1.",
            "Water service issue remains unclear in Ward 1.",
            "The water service issue continues in Ward 1.",
        ]
        return GeminiIntakeExtraction(
            detected_language="English",
            original_complaint=original_complaints[min(len(calls) - 1, 2)],
            problem="Water service issue",
            location="Ward 1",
            suggested_category="Water Supply",
            requires_clarification=False,
            assistant_response="Please confirm this complaint.",
            complaint_summary=original_complaints[min(len(calls) - 1, 2)],
        )

    service = IntakeAgentService(extractor=extractor, model_name="test-model")
    entries = _water_category_entries()
    first = service.run(
        AIIntakeRequest(
            message="Water supply issue in Ward 1.",
            session_id="INTAKE-CLARIFICATION-REVISION",
        ),
        master_entries=entries,
    )
    answered = service.run(
        AIIntakeRequest(
            message="I am not sure which one.",
            session_id=first.session_id,
        ),
        master_entries=entries,
    )
    revised = service.run(
        AIIntakeRequest(
            message="The water service issue continues.",
            session_id=first.session_id,
        ),
        master_entries=entries,
    )

    assert first.requires_clarification is True
    assert answered.category_status.startswith("Category unresolved")
    assert revised.requires_clarification is True
    assert revised.category_status.startswith("Clarification required")
    assert revised.structured_draft is None


def test_actual_citizen_revision_invalidates_clarification_when_extraction_is_stale():
    extraction = GeminiIntakeExtraction(
        detected_language="English",
        original_complaint="Water supply issue in Ward 1.",
        problem="Water supply issue",
        location="Ward 1",
        suggested_category="Water Supply",
        requires_clarification=False,
        assistant_response="Please confirm this complaint.",
        complaint_summary="Water supply issue in Ward 1.",
    )
    service = IntakeAgentService(
        extractor=lambda _transcript: extraction,
        model_name="test-model",
    )
    entries = _water_category_entries()
    first = service.run(
        AIIntakeRequest(
            message="Water supply issue in Ward 1.",
            session_id="INTAKE-ACTUAL-REVISION",
        ),
        master_entries=entries,
    )
    answered = service.run(
        AIIntakeRequest(
            message="A pipeline is leaking.",
            session_id=first.session_id,
        ),
        master_entries=entries,
    )
    changed = service.run(
        AIIntakeRequest(
            message="The supplied water is contaminated.",
            session_id=first.session_id,
        ),
        master_entries=entries,
    )

    assert first.requires_clarification is True
    assert answered.category_status.startswith("Category unresolved")
    assert changed.requires_clarification is True
    assert changed.category_status.startswith("Clarification required")
    assert changed.suggested_category == "Water Supply"
    assert changed.structured_draft is None


def test_clarification_state_cannot_be_reused_across_sessions():
    def extractor(_transcript: str) -> GeminiIntakeExtraction:
        return GeminiIntakeExtraction(
            detected_language="English",
            original_complaint="Water supply issue in Ward 1.",
            problem="Water supply issue",
            location="Ward 1",
            suggested_category="Water Supply",
            requires_clarification=False,
            assistant_response="Please confirm this complaint.",
            complaint_summary="Water supply issue in Ward 1.",
        )

    service = IntakeAgentService(extractor=extractor, model_name="test-model")
    entries = _water_category_entries()
    session_a = service.ensure_session_id("client-selected-session-a")
    first = service.run(
        AIIntakeRequest(
            message="Water supply issue in Ward 1.",
            session_id=session_a,
        ),
        master_entries=entries,
    )
    session_b = service.ensure_session_id("client-selected-session-b")
    second = service.run(
        AIIntakeRequest(
            message="Water supply issue in Ward 1.",
            session_id=session_b,
            conversation_history=[
                IntakeHistoryTurn(role="assistant", content=first.question or "clarify"),
            ],
        ),
        master_entries=entries,
    )

    assert first.requires_clarification is True
    assert session_a != session_b
    assert second.requires_clarification is True
    assert second.ready_for_confirmation is False
    assert second.structured_draft is None


def test_hindi_missing_location_then_multiturn_confirmation():
    calls = []

    def fake_gemini(transcript: str) -> GeminiIntakeExtraction:
        calls.append(transcript)
        if len(calls) == 1:
            return GeminiIntakeExtraction(
                detected_language="Hindi",
                original_complaint="Mere area mein 4 din se paani nahi aa raha.",
                problem="Water supply unavailable",
                duration="4 days",
                location=None,
                suggested_category="Water Supply",
                is_sensitive=False,
                missing_fields=["location"],
                requires_clarification=True,
                question="कृपया अपने क्षेत्र या वार्ड का नाम बताएं ताकि मैं आपकी शिकायत तैयार कर सकूं।",
                assistant_response="कृपया अपने क्षेत्र या वार्ड का नाम बताएं ताकि मैं आपकी शिकायत तैयार कर सकूं।",
                complaint_summary=None,
            )
        return GeminiIntakeExtraction(
            detected_language="Hindi",
            original_complaint="Mere area mein 4 din se paani nahi aa raha. Area: Ward 7, Shastri Nagar",
            problem="Water supply unavailable for 4 days",
            duration="4 days",
            location="Ward 7, Shastri Nagar",
            suggested_category="Water Supply",
            is_sensitive=False,
            missing_fields=[],
            requires_clarification=False,
            question=None,
            assistant_response="आपकी शिकायत का सारांश तैयार है। कृपया पुष्टि करें।",
            complaint_summary="Ward 7, Shastri Nagar में 4 दिनों से पानी की आपूर्ति बंद है।",
        )

    client = _make_test_client(fake_gemini)
    try:
        # Turn 1: Missing location -> clarification requested, not ready for confirmation
        res1 = client.post(
            "/ai/intake",
            json={"message": "Mere area mein 4 din se paani nahi aa raha."},
        )
        assert res1.status_code == 200
        body1 = res1.json()
        assert body1["detected_language"] == "Hindi"
        assert body1["location"] is None
        assert body1["requires_clarification"] is True
        assert body1["ready_for_confirmation"] is False
        assert body1["missing_fields"] == ["location"]
        assert body1["structured_draft"] is None
        assert body1["department_assigned"] is None
        assert "Tentative" in body1["category_status"]

        session_id = body1["session_id"]

        # Turn 2: Citizen supplies location using session_id
        res2 = client.post(
            "/ai/intake",
            json={
                "session_id": session_id,
                "message": "Ward 7, Shastri Nagar",
            },
        )
        assert res2.status_code == 200
        body2 = res2.json()
        assert body2["location"] == "Ward 7, Shastri Nagar"
        assert body2["requires_clarification"] is False
        assert body2["ready_for_confirmation"] is True
        assert body2["complaint_summary"] is not None
        assert body2["structured_draft"]["location"] == "Ward 7, Shastri Nagar"
        assert "paani" in body2["structured_draft"]["complaint_text"].lower()
        assert "Latest Citizen Message:" in calls[1]
        assert "<citizen_message>" in calls[1]
        assert "Ward 7, Shastri Nagar" in calls[1]
        assert "Mere area mein 4 din se paani nahi aa raha." in calls[1]
    finally:
        app.dependency_overrides.pop(get_intake_service, None)


def test_marathi_complaint_with_location():
    def fake_gemini(_transcript: str) -> GeminiIntakeExtraction:
        return GeminiIntakeExtraction(
            detected_language="Marathi",
            original_complaint="प्रभाग ५ मध्ये गेल्या ३ दिवसांपासून पथदिवे बंद आहेत.",
            problem="Streetlights not working for 3 days",
            duration="3 days",
            location="प्रभाग ५",
            suggested_category="Electricity & Streetlights",
            is_sensitive=False,
            missing_fields=[],
            requires_clarification=False,
            question=None,
            assistant_response="तुमची तक्रार सारांश तयार आहे. कृपया नोंदणीसाठी पुष्टी करा.",
            complaint_summary="प्रभाग ५ मध्ये ३ दिवसांपासून पथदिवे बंद आहेत.",
        )

    client = _make_test_client(fake_gemini)
    try:
        res = client.post(
            "/ai/intake",
            json={"message": "प्रभाग ५ मध्ये गेल्या ३ दिवसांपासून पथदिवे बंद आहेत."},
        )
        assert res.status_code == 200
        data = res.json()
        assert data["detected_language"] == "Marathi"
        assert data["location"] == "प्रभाग ५"
        assert data["ready_for_confirmation"] is True
        assert data["department_assigned"] is None
    finally:
        app.dependency_overrides.pop(get_intake_service, None)


def test_english_placeholder_location_rejected_by_business_rules():
    def fake_gemini(_transcript: str) -> GeminiIntakeExtraction:
        # Even if model tries to fill placeholder "Unknown", rules must normalize to None
        return GeminiIntakeExtraction(
            detected_language="English",
            original_complaint="Garbage has not been collected for five days.",
            problem="Uncollected garbage for 5 days",
            duration="5 days",
            location="Unknown",
            suggested_category="Sanitation & Drainage",
            is_sensitive=False,
            missing_fields=[],
            requires_clarification=False,
            question=None,
            assistant_response="",
            complaint_summary="Uncollected garbage",
        )

    client = _make_test_client(fake_gemini)
    try:
        res = client.post(
            "/ai/intake",
            json={"message": "Garbage has not been collected for five days."},
        )
        assert res.status_code == 200
        data = res.json()
        assert data["location"] is None
        assert data["requires_clarification"] is True
        assert data["ready_for_confirmation"] is False
        assert "location" in data["missing_fields"]
        assert data["complaint_summary"] is None
        assert data["structured_draft"] is None
        assert data["question"] is not None
    finally:
        app.dependency_overrides.pop(get_intake_service, None)


def test_sensitive_complaint_flagged_not_rejected():
    def fake_gemini(_transcript: str) -> GeminiIntakeExtraction:
        return GeminiIntakeExtraction(
            detected_language="English",
            original_complaint="An official demanded a bribe for releasing water connection in Ward 2.",
            problem="Bribery demand during water connection processing",
            duration=None,
            location="Ward 2",
            suggested_category="Corruption / Vigilance",
            is_sensitive=True,
            sensitivity_reason="Allegation of bribery by public official",
            missing_fields=[],
            requires_clarification=False,
            question=None,
            assistant_response="I have prepared your complaint summary for confirmation. It will be routed for priority policy review.",
            complaint_summary="Bribery allegation at Ward 2.",
        )

    client = _make_test_client(fake_gemini)
    try:
        res = client.post(
            "/ai/intake",
            json={"message": "An official demanded a bribe for releasing water connection in Ward 2."},
        )
        assert res.status_code == 200
        data = res.json()
        assert data["is_sensitive"] is True
        assert data["sensitivity_notice"] is not None
        assert data["ready_for_confirmation"] is True
        assert data["structured_draft"]["is_sensitive"] is True
    finally:
        app.dependency_overrides.pop(get_intake_service, None)


def test_intake_never_registers_complaint_before_confirmation(monkeypatch):
    import main as main_module

    called = {"create_called": False}

    def fail_if_registered(*args, **kwargs):
        called["create_called"] = True
        raise AssertionError("create_grievance must NOT be called during /ai/intake")

    monkeypatch.setattr(main_module, "create_grievance", fail_if_registered)

    def fake_gemini(_transcript: str) -> GeminiIntakeExtraction:
        return GeminiIntakeExtraction(
            detected_language="English",
            original_complaint="Broken water main flooding Station Road since yesterday.",
            problem="Broken water main flooding road",
            duration="1 day",
            location="Station Road",
            suggested_category="Water Supply",
            is_sensitive=False,
            missing_fields=[],
            requires_clarification=False,
            question=None,
            assistant_response="Please confirm to register your complaint.",
            complaint_summary="Broken water main at Station Road.",
        )

    client = _make_test_client(fake_gemini)
    try:
        res = client.post(
            "/ai/intake",
            json={"message": "Broken water main flooding Station Road since yesterday."},
        )
        assert res.status_code == 200
        assert res.json()["ready_for_confirmation"] is True
        assert called["create_called"] is False
    finally:
        app.dependency_overrides.pop(get_intake_service, None)


def test_error_handling_missing_key_timeout_and_upstream():
    def raise_missing(_transcript: str):
        raise AIConfigurationError("GEMINI_API_KEY is not configured")

    client = _make_test_client(raise_missing)
    try:
        res = client.post("/ai/intake", json={"message": "Water issue in Ward 1"})
        assert res.status_code == 503
        assert "GEMINI_API_KEY" in res.json()["detail"]
    finally:
        app.dependency_overrides.pop(get_intake_service, None)

    def raise_timeout(_transcript: str):
        raise AITimeoutError("Gemini Intake Agent timed out after 60s.")

    client = _make_test_client(raise_timeout)
    try:
        res = client.post("/ai/intake", json={"message": "Water issue in Ward 1"})
        assert res.status_code == 504
        assert "timed out" in res.json()["detail"]
    finally:
        app.dependency_overrides.pop(get_intake_service, None)

    def raise_upstream(_transcript: str):
        raise AIUpstreamError("Gemini API request failed (status 500).")

    client = _make_test_client(raise_upstream)
    try:
        res = client.post("/ai/intake", json={"message": "Water issue in Ward 1"})
        assert res.status_code == 502
        assert "Gemini API request failed" in res.json()["detail"]
    finally:
        app.dependency_overrides.pop(get_intake_service, None)


def test_gemini_client_demo_default_model_matches_ui(monkeypatch):
    import intake_agent.gemini_client as gc

    monkeypatch.setattr(
        gc,
        "load_gemini_settings",
        lambda: ("", gc.DEFAULT_GEMINI_MODEL, gc.DEFAULT_TIMEOUT_SECONDS),
    )
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    monkeypatch.delenv("GEMINI_MODEL", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

    client = gc.GeminiIntakeClient(max_attempts=1, use_streaming=False)

    assert client.model == "gemini-3.5-flash-lite"
    assert client.api_key == ""


def test_gemini_client_timeout_is_60s_in_milliseconds_and_catches_httpx2_timeout(monkeypatch):
    import httpx2
    import pytest
    import intake_agent.gemini_client as gc

    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.delenv("GEMINI_TIMEOUT_SECONDS", raising=False)
    client = gc.GeminiIntakeClient(max_attempts=1, use_streaming=False)
    assert client.timeout_seconds == 60

    captured = {}

    class DummyModels:
        def generate_content(self, **kwargs):
            raise httpx2.ReadTimeout("read timed out")

    class DummyGenAIClient:
        def __init__(self, api_key, http_options):
            captured["timeout_ms"] = http_options.timeout
            self.models = DummyModels()

    monkeypatch.setattr(gc.genai, "Client", DummyGenAIClient)

    with pytest.raises(AITimeoutError, match="60s"):
        client.extract("Citizen: Water issue")

    assert captured["timeout_ms"] == 60000


def test_transient_retries_respect_retry_after_and_exponential_backoff(monkeypatch):
    import json
    from types import SimpleNamespace
    from google.genai import errors as genai_errors
    import intake_agent.gemini_client as gc

    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    sleep_calls = []

    valid_payload = json.dumps(
        {
            "detected_language": "English",
            "original_complaint": "No water in Ward 3 for 2 days.",
            "problem": "No water supply",
            "duration": "2 days",
            "location": "Ward 3",
            "suggested_category": "Water Supply",
            "is_sensitive": False,
            "sensitivity_reason": None,
            "missing_fields": [],
            "requires_clarification": False,
            "question": None,
            "assistant_response": "Please confirm your complaint.",
            "complaint_summary": "No water supply in Ward 3 for 2 days.",
        }
    )

    attempts = {"count": 0}

    class DummyModels:
        def generate_content(self, **kwargs):
            attempts["count"] += 1
            if attempts["count"] == 1:
                fake_resp = SimpleNamespace(headers={"Retry-After": "4", "Server-Timing": "gfet4t7; dur=150"})
                raise genai_errors.ClientError(429, {"error": {"message": "Rate limit"}}, fake_resp)
            if attempts["count"] == 2:
                fake_resp = SimpleNamespace(headers={"Server-Timing": "gfet4t7; dur=250"})
                raise genai_errors.ServerError(503, {"error": {"message": "Unavailable"}}, fake_resp)
            return SimpleNamespace(
                text=valid_payload,
                response_id="resp_123",
                usage_metadata={"prompt_token_count": 100, "candidates_token_count": 50, "total_token_count": 150},
                sdk_http_response=SimpleNamespace(headers={"Server-Timing": "gfet4t7; dur=320"}),
            )

    class DummyGenAIClient:
        def __init__(self, api_key, http_options):
            self.models = DummyModels()

    monkeypatch.setattr(gc.genai, "Client", DummyGenAIClient)

    client = gc.GeminiIntakeClient(
        max_attempts=3,
        timeout_seconds=60,
        use_streaming=False,
        sleep_fn=lambda s: sleep_calls.append(s),
    )
    extraction, metrics = client.extract_with_metrics("Citizen: No water in Ward 3")

    assert attempts["count"] == 3
    assert len(sleep_calls) == 2
    assert sleep_calls[0] == 4.0  # Respected Retry-After: 4
    assert sleep_calls[1] >= 2.0  # Exponential backoff on attempt 2 (base * 2^1)
    assert extraction.location == "Ward 3"
    assert metrics.response_id == "resp_123"
    assert metrics.server_timing == "gfet4t7; dur=320"
    assert metrics.usage_metadata["total_token_count"] == 150


def test_non_retryable_auth_error_never_retries(monkeypatch):
    from types import SimpleNamespace
    from google.genai import errors as genai_errors
    import pytest
    import intake_agent.gemini_client as gc

    monkeypatch.setenv("GEMINI_API_KEY", "invalid-key")
    attempts = {"count": 0}
    sleep_calls = []

    class DummyModels:
        def generate_content(self, **kwargs):
            attempts["count"] += 1
            raise genai_errors.ClientError(
                401,
                {"error": {"message": "API key not valid"}},
                SimpleNamespace(headers={}),
            )

    class DummyGenAIClient:
        def __init__(self, api_key, http_options):
            self.models = DummyModels()

    monkeypatch.setattr(gc.genai, "Client", DummyGenAIClient)

    client = gc.GeminiIntakeClient(
        max_attempts=3,
        use_streaming=False,
        sleep_fn=lambda s: sleep_calls.append(s),
    )
    with pytest.raises(AIConfigurationError):
        client.extract("Citizen: Water issue")

    assert attempts["count"] == 1
    assert sleep_calls == []


def test_streaming_measures_ttft_and_rejects_partial_invalid_json(monkeypatch):
    import json
    from types import SimpleNamespace
    import pytest
    import intake_agent.gemini_client as gc

    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")

    full_json = json.dumps(
        {
            "detected_language": "Hindi",
            "original_complaint": "Ward 5 mein kachra jama hai.",
            "problem": "Garbage accumulation",
            "duration": None,
            "location": "Ward 5",
            "suggested_category": "Sanitation & Drainage",
            "is_sensitive": False,
            "sensitivity_reason": None,
            "missing_fields": [],
            "requires_clarification": False,
            "question": None,
            "assistant_response": "कृपया पुष्टि करें।",
            "complaint_summary": "Ward 5 में कचरा जमा है।",
        }
    )
    half = len(full_json) // 2

    class DummyModelsSuccess:
        def generate_content_stream(self, **kwargs):
            yield SimpleNamespace(
                text=full_json[:half],
                response_id="stream_resp_1",
                usage_metadata=None,
                sdk_http_response=SimpleNamespace(headers={"Server-Timing": "gfet4t7; dur=90"}),
            )
            yield SimpleNamespace(
                text=full_json[half:],
                response_id="stream_resp_1",
                usage_metadata={"prompt_token_count": 80, "candidates_token_count": 40, "total_token_count": 120},
                sdk_http_response=SimpleNamespace(headers={"Server-Timing": "gfet4t7; dur=210"}),
            )

    class DummyClientSuccess:
        def __init__(self, api_key, http_options):
            self.models = DummyModelsSuccess()

    monkeypatch.setattr(gc.genai, "Client", DummyClientSuccess)
    client = gc.GeminiIntakeClient(max_attempts=1, use_streaming=True, use_response_schema=False)
    extraction, metrics = client.extract_with_metrics("Citizen: Ward 5 mein kachra jama hai.")
    assert extraction.detected_language == "Hindi"
    assert metrics.mode == "stream"
    assert metrics.ttft_ms is not None and metrics.ttft_ms >= 0
    assert metrics.total_ms >= metrics.ttft_ms
    assert metrics.response_id == "stream_resp_1"

    # Partial/invalid JSON chunk must raise AIUpstreamError (never register partial output)
    class DummyModelsPartial:
        def generate_content_stream(self, **kwargs):
            yield SimpleNamespace(
                text='{"detected_language": "English", "problem": "Broken',
                response_id="partial_1",
                usage_metadata=None,
                sdk_http_response=None,
            )

    class DummyClientPartial:
        def __init__(self, api_key, http_options):
            self.models = DummyModelsPartial()

    monkeypatch.setattr(gc.genai, "Client", DummyClientPartial)
    with pytest.raises(AIUpstreamError, match="structured JSON schema"):
        client.extract_with_metrics("Citizen: Broken pipe in Ward 1")


