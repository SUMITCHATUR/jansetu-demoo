from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import sys
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
import pytest
from fastapi.testclient import TestClient

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_AI_AGENTS_DIR = _BACKEND_DIR.parent / "ai-agents"
for _path in (str(_BACKEND_DIR), str(_AI_AGENTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import models  # noqa: E402
import duplicate_router  # noqa: E402
import observability  # noqa: E402
from auth import AuthRole, AuthenticatedPrincipal, get_current_principal  # noqa: E402
from case_memory_agent.embeddings import set_embedding_provider_override  # noqa: E402
from database import Base  # noqa: E402
from database import get_db  # noqa: E402
from duplicate_detection_agent.detector import (  # noqa: E402
    CONFIRMED_RELATED_INCIDENT,
    DISMISSED_DUPLICATE_CANDIDATE,
    DuplicateDetectionConfig,
    check_duplicate_candidates,
    confirm_related_incident,
    dismiss_candidate,
)
from policy_agent.schemas import (  # noqa: E402
    CategoryMasterRecordInput,
    DepartmentDirectoryPolicyEntry,
    PolicyEvaluationInput,
)
from policy_agent.workflow import ConfirmedGrievanceWorkflow  # noqa: E402
from main import app  # noqa: E402
from conftest import authorize_test_admin  # noqa: E402


def _sanitation_policy_state(location):
    grievance = SimpleNamespace(
        grievance_id="GRV-POLICY-TEST",
        id=1,
        department="Pending Policy Check",
        category="Pending Classification",
        policy_status=None,
        category_id=None,
        department_id=None,
        sla_days=None,
        due_at=None,
        sensitive=False,
        identity_hiding_required=False,
        requires_human_review=False,
        review_reason=None,
        policy_evidence=None,
        policy_decided_at=None,
        status="Registered",
        assigned_officer=None,
    )
    state = {
        "policy_input": PolicyEvaluationInput(
            grievance_id=grievance.grievance_id,
            original_complaint="Waste collection has been missed near the community hall.",
            suggested_category="Missed waste collection",
            location=location,
            citizen_confirmed=True,
        ),
        "master_entries": [
            CategoryMasterRecordInput(
                category_id="C006",
                category="Sanitation and Waste",
                subcategory="Missed waste collection",
                department_id="D003",
                department="Sanitation Department",
                jurisdiction=["Nanded"],
                sla_days=2,
            )
        ],
        "department_directory_entries": [
            DepartmentDirectoryPolicyEntry(
                department_id="D003",
                department="Sanitation Department",
                jurisdiction=["Nanded"],
            )
        ],
        "db": None,
        "grievance": grievance,
        "models_module": None,
    }
    return grievance, state


class SyntheticMultilingualEmbedder:
    model_name = "synthetic-test-only-multilingual-embeddings"

    CONCEPTS = (
        ("pothole", "potholes", "road damage", "main road", "सड़क", "गड्ढ", "रस्ता", "खड्ड"),
        ("garbage", "trash", "कचरा", "कचरा"),
        ("water", "pipeline", "पानी", "पाणी", "पाइप", "नळ"),
        ("electricity", "streetlight", "बिजली", "वीज", "दिवा"),
    )

    def __init__(self):
        self.calls = 0

    def encode(self, texts):
        self.calls += 1
        vectors = []
        for text in texts:
            lowered = str(text).casefold()
            vector = [0.0] * 8
            for idx, terms in enumerate(self.CONCEPTS):
                if any(term in lowered for term in terms):
                    vector[idx] = 1.0
            if not any(vector):
                vector[4 + sum(map(ord, lowered)) % 4] = 1.0
            norm = math.sqrt(sum(value * value for value in vector))
            vectors.append([value / norm for value in vector])
        return vectors


@pytest.fixture()
def duplicate_db(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'duplicate_detection.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    db = session_factory()
    try:
        yield db
    finally:
        db.close()
        engine.dispose()


def _config(**overrides):
    values = {
        "time_window_days": 14,
        "candidate_threshold": 0.68,
        "max_candidates": 100,
        "semantic_weight": 0.55,
        "location_weight": 0.25,
        "time_weight": 0.15,
        "category_weight": 0.05,
    }
    values.update(overrides)
    return DuplicateDetectionConfig(**values)


def _grievance(
    grievance_id,
    text,
    *,
    location="Ward 4, Main Road",
    created_at=None,
    category_id="CAT-ROAD",
):
    return models.Grievance(
        grievance_id=grievance_id,
        complaint_text=text,
        location=location,
        category="Roads & Potholes",
        department="Public Works",
        status="Registered",
        policy_status="APPROVED",
        category_id=category_id,
        created_at=created_at or datetime.now(timezone.utc),
    )


def _simulated_water_grievance(
    grievance_id,
    text,
    *,
    location,
    created_at,
    tracking_hash,
):
    return models.Grievance(
        grievance_id=grievance_id,
        data_origin="SIMULATED_DEMO",
        demo_scenario_key=f"p13-{grievance_id.lower()}",
        tracking_credential_hash=tracking_hash,
        complaint_text=f"SIMULATED_DEMO: {text}",
        location=location,
        category="Water Supply",
        department="Water Supply Department",
        status="Registered",
        policy_status="APPROVED",
        category_id="CAT-WATER-SUPPLY",
        sensitive=False,
        identity_hiding_required=False,
        requires_human_review=False,
        created_at=created_at,
    )


def _add_initial_status_history(db, grievance):
    db.add(
        models.StatusHistory(
            grievance_pk=grievance.id,
            old_status=None,
            new_status=grievance.status,
            changed_by="SIMULATED_CITIZEN",
            note="SIMULATED_DEMO initial status.",
        )
    )


def _add_duplicate_decision_scope(
    db,
    *,
    department_id,
    department,
    category_id,
    category_jurisdiction=("Ward 4",),
    directory_jurisdiction=("Ward 4",),
):
    dataset = models.CategoryMasterDataset(
        source_format="test",
        raw_content="synthetic duplicate authorization fixture",
        uploaded_by="test",
    )
    db.add(dataset)
    db.flush()
    db.add_all(
        [
            models.CategoryMasterEntry(
                dataset_id=dataset.id,
                category_id=category_id,
                category="Roads & Potholes",
                subcategory="Road damage",
                department_id=department_id,
                department=department,
                jurisdiction=list(category_jurisdiction),
                sla_days=3,
            ),
            models.DepartmentDirectoryEntry(
                officer_id=f"OFF-{department_id}",
                officer_name=f"{department} Officer",
                department_id=department_id,
                department=department,
                jurisdiction=list(directory_jurisdiction),
            ),
        ]
    )
    db.flush()


def _duplicate_decision_grievance(
    grievance_id,
    *,
    department_id,
    department,
    category_id,
    tracking_hash,
    location="Ward 4 Community Hall",
    sensitive=False,
):
    grievance = _grievance(
        grievance_id,
        "SIMULATED_DEMO: road damage at the Ward 4 community hall.",
        location=location,
        category_id=category_id,
    )
    grievance.department_id = department_id
    grievance.department = department
    grievance.data_origin = "SIMULATED_DEMO"
    grievance.tracking_credential_hash = tracking_hash
    grievance.sensitive = sensitive
    grievance.identity_hiding_required = False
    grievance.requires_human_review = False
    return grievance


def _duplicate_decision_candidate(original_grievance_id, matched_grievance_id):
    return models.DuplicateCandidate(
        pair_key="|".join(sorted((original_grievance_id, matched_grievance_id))),
        original_grievance_id=original_grievance_id,
        matched_grievance_id=matched_grievance_id,
        semantic_similarity=0.9,
        location_match_score=1.0,
        time_proximity_score=0.9,
        category_match_score=1.0,
        combined_heuristic_score=0.94,
        embedding_model="synthetic-test-only",
        review_status="POSSIBLE_DUPLICATE",
    )


def _capture_duplicate_decision_traces(monkeypatch):
    captured_runs = []

    class FakeObservation:
        def __init__(self):
            self.updates = []

        def update(self, **kwargs):
            self.updates.append(kwargs)

    class FakeObservationScope:
        def __init__(self, observation):
            self.observation = observation

        def __enter__(self):
            return self.observation

        def __exit__(self, *_args):
            return False

    class FakeLangfuseClient:
        def __init__(self):
            self.calls = []
            self.observations = []

        def start_as_current_observation(self, **kwargs):
            observation = FakeObservation()
            self.calls.append(kwargs)
            self.observations.append((kwargs, observation))
            return FakeObservationScope(observation)

        def get_current_trace_id(self):
            return "trace-duplicate-decision-mock"

        def get_current_observation_id(self):
            return f"duplicate-observation-{len(self.observations)}"

    fake_client = FakeLangfuseClient()

    @contextmanager
    def fake_workflow_trace(**kwargs):
        run = observability.WorkflowTraceRun(
            workflow_type=kwargs["workflow_type"],
            trace_name=kwargs["trace_name"],
            grievance_id=kwargs.get("grievance_id"),
            synthetic=kwargs.get("synthetic", False),
            trace_id=f"trace-duplicate-decision-{len(captured_runs) + 1}",
        )
        token = observability._ACTIVE_RUN.set(run)
        try:
            yield run
        finally:
            run.finish("SUCCESS")
            observability._ACTIVE_RUN.reset(token)
            captured_runs.append(run)

    monkeypatch.setattr(duplicate_router, "workflow_trace", fake_workflow_trace)
    monkeypatch.setattr(
        duplicate_router,
        "parent_grievance_trace_context",
        lambda *_args: None,
    )
    monkeypatch.setattr(observability, "get_langfuse_client", lambda: fake_client)
    return captured_runs, fake_client


def _mocked_observation_metadata(client, name, candidate_id=None):
    kwargs, observation = next(
        (call, span)
        for call, span in client.observations
        if call["name"] == name
        and (
            candidate_id is None
            or (call.get("metadata") or {}).get("candidate_id") == candidate_id
        )
    )
    metadata = dict(kwargs.get("metadata") or {})
    for update in observation.updates:
        metadata.update(update.get("metadata") or {})
    return metadata


def _assert_duplicate_decision_metadata(
    metadata,
    *,
    grievance_id,
    related_grievance_id,
    candidate_id,
    decision,
    reason_code,
    review_status,
    actor_role,
    audit_event_id,
    synthetic,
    incident_group_id=None,
):
    assert metadata["grievance_id"] == grievance_id
    assert metadata["related_grievance_id"] == related_grievance_id
    assert metadata["candidate_id"] == candidate_id
    assert metadata["decision"] == decision
    assert metadata["decision_reason_code"] == reason_code
    assert metadata["review_status"] == review_status
    assert metadata["actor"] == f"HUMAN:{actor_role}"
    assert metadata["actor_role"] == actor_role
    assert metadata["audit_event_reference"] == [str(audit_event_id)]
    assert metadata["synthetic"] is synthetic
    assert metadata["environment"] == observability.tracing_environment()
    if incident_group_id is None:
        assert "incident_group_id" not in metadata
    else:
        assert metadata["incident_group_id"] == incident_group_id
    assert "decision_reason" not in metadata
    assert "narrative" not in metadata


def _duplicate_decision_test_client(principal, db):
    test_app = FastAPI()
    test_app.include_router(duplicate_router.router)
    test_app.dependency_overrides[get_current_principal] = lambda: principal
    test_app.dependency_overrides[get_db] = lambda: db
    return TestClient(test_app)


@pytest.mark.parametrize(
    ("existing_text", "new_text", "location_existing", "location_new"),
    [
        (
            "Potholes are damaging the main road.",
            "मुख्य सड़क पर बहुत गड्ढे हैं।",
            "Ward No. 4, Main Road",
            "ward 4 main road",
        ),
        (
            "सड़क पर बहुत गड्ढे हैं।",
            "मुख्य रस्त्यावर खूप खड्डे आहेत.",
            "Ward 4 Main Road",
            "ward 4, main road",
        ),
    ],
)
def test_multilingual_similarity_and_candidate_idempotency(
    duplicate_db, existing_text, new_text, location_existing, location_new
):
    now = datetime.now(timezone.utc)
    existing = _grievance(
        "GRV-OLD", existing_text, location=location_existing, created_at=now - timedelta(hours=2)
    )
    current = _grievance(
        "GRV-NEW", new_text, location=location_new, created_at=now
    )
    duplicate_db.add_all([existing, current])
    duplicate_db.flush()
    embedder = SyntheticMultilingualEmbedder()

    first = check_duplicate_candidates(
        duplicate_db, current, models, embedder=embedder, config=_config()
    )
    second = check_duplicate_candidates(
        duplicate_db, current, models, embedder=embedder, config=_config()
    )

    assert first["status"] == "POSSIBLE_DUPLICATE"
    assert first["candidates"][0].matched_grievance_id == "GRV-OLD"
    assert first["candidates"][0].semantic_similarity == pytest.approx(1.0)
    assert first["candidates"][0].location_match_score == pytest.approx(1.0)
    assert first["candidates"][0].combined_heuristic_score > 0.68
    assert second["candidates"][0].id == first["candidates"][0].id
    assert duplicate_db.query(models.DuplicateCandidate).count() == 1


def test_different_locations_unrelated_issues_time_window_and_missing_location(duplicate_db):
    now = datetime.now(timezone.utc)
    current = _grievance("GRV-CURRENT", "Potholes on the main road.", created_at=now)
    duplicate_db.add(current)
    duplicate_db.flush()
    embedder = SyntheticMultilingualEmbedder()

    different_location = _grievance(
        "GRV-OTHER-AREA",
        "Severe potholes on the main road.",
        location="Ward 9, Main Road",
        created_at=now - timedelta(hours=1),
    )
    duplicate_db.add(different_location)
    duplicate_db.flush()
    result = check_duplicate_candidates(
        duplicate_db, current, models, embedder=embedder, config=_config()
    )
    assert result["status"] == "NO_DUPLICATE_FOUND"
    assert not result["candidates"]

    duplicate_db.query(models.Grievance).filter_by(grievance_id="GRV-OTHER-AREA").delete()
    unrelated = _grievance(
        "GRV-UNRELATED", "Garbage collection has stopped.", created_at=now - timedelta(hours=1)
    )
    duplicate_db.add(unrelated)
    duplicate_db.flush()
    result = check_duplicate_candidates(
        duplicate_db, current, models, embedder=embedder, config=_config()
    )
    assert result["status"] == "NO_DUPLICATE_FOUND"

    duplicate_db.query(models.Grievance).filter_by(grievance_id="GRV-UNRELATED").delete()
    old = _grievance(
        "GRV-OLD-WINDOW",
        "Potholes on the main road.",
        created_at=now - timedelta(days=15),
    )
    duplicate_db.add(old)
    duplicate_db.flush()
    result = check_duplicate_candidates(
        duplicate_db, current, models, embedder=embedder, config=_config()
    )
    assert result["status"] == "NO_DUPLICATE_FOUND"

    duplicate_db.query(models.Grievance).filter_by(grievance_id="GRV-OLD-WINDOW").delete()
    missing_location = _grievance(
        "GRV-NO-LOCATION",
        "Potholes on the main road.",
        location=None,
        created_at=now - timedelta(minutes=10),
    )
    current.location = None
    duplicate_db.add(missing_location)
    duplicate_db.flush()
    result = check_duplicate_candidates(
        duplicate_db, current, models, embedder=embedder, config=_config()
    )
    assert result["status"] == "POSSIBLE_DUPLICATE"
    assert result["candidates"][0].location_match_score is None


def test_no_matches_and_missing_embedding_are_not_reported_as_no_match(duplicate_db):
    now = datetime.now(timezone.utc)
    current = _grievance("GRV-SOLO", "A new road complaint.", created_at=now)
    duplicate_db.add(current)
    duplicate_db.flush()
    no_rows = check_duplicate_candidates(
        duplicate_db, current, models, embedder=SyntheticMultilingualEmbedder(), config=_config()
    )
    assert no_rows["status"] == "NO_DUPLICATE_FOUND"

    duplicate_db.add(
        _grievance(
            "GRV-EXISTING",
            "Road damage has started.",
            created_at=now - timedelta(minutes=1),
        )
    )
    duplicate_db.flush()

    class UnavailableEmbedder:
        model_name = "unavailable-test-embedder"

        def encode(self, texts):
            raise RuntimeError("model unavailable")

    with pytest.raises(RuntimeError, match="model unavailable"):
        check_duplicate_candidates(
            duplicate_db,
            current,
            models,
            embedder=UnavailableEmbedder(),
            config=_config(),
        )


def test_time_distance_reduces_score_without_automatically_grouping(duplicate_db):
    now = datetime.now(timezone.utc)
    current = _grievance(
        "GRV-TIME-CURRENT",
        "SIMULATED_DEMO: water supply interruption near the community hall.",
        location="Ward 4, Community Hall",
        created_at=now,
        category_id="CAT-WATER",
    )
    recent = _grievance(
        "GRV-TIME-RECENT",
        "SIMULATED_DEMO: water supply interruption near the community hall.",
        location="Ward 4, Community Hall",
        created_at=now - timedelta(hours=2),
        category_id="CAT-WATER",
    )
    older = _grievance(
        "GRV-TIME-OLDER",
        "SIMULATED_DEMO: water supply interruption near the community hall.",
        location="Ward 4, Community Hall",
        created_at=now - timedelta(days=12),
        category_id="CAT-WATER",
    )
    duplicate_db.add_all([current, recent, older])
    duplicate_db.flush()

    result = check_duplicate_candidates(
        duplicate_db,
        current,
        models,
        embedder=SyntheticMultilingualEmbedder(),
        config=_config(),
    )

    scores = {
        candidate.matched_grievance_id: candidate
        for candidate in result["candidates"]
    }
    assert result["status"] == "POSSIBLE_DUPLICATE"
    assert scores["GRV-TIME-RECENT"].time_proximity_score > (
        scores["GRV-TIME-OLDER"].time_proximity_score
    )
    assert scores["GRV-TIME-RECENT"].combined_heuristic_score > (
        scores["GRV-TIME-OLDER"].combined_heuristic_score
    )
    assert duplicate_db.query(models.IncidentGroup).count() == 0
    assert duplicate_db.query(models.ComplaintIncidentRelation).count() == 0


def test_category_mismatch_is_scored_and_ambiguous_candidates_stay_unmerged(
    duplicate_db,
):
    now = datetime.now(timezone.utc)
    current = _grievance(
        "GRV-AMB-CURRENT",
        "SIMULATED_DEMO: water supply interruption near the community hall.",
        location="Ward 4, Community Hall",
        created_at=now,
        category_id="CAT-WATER",
    )
    compatible = _grievance(
        "GRV-AMB-COMPATIBLE",
        "SIMULATED_DEMO: water supply interruption near the community hall.",
        location="Ward 4, Community Hall",
        created_at=now - timedelta(minutes=10),
        category_id="CAT-WATER",
    )
    category_mismatch = _grievance(
        "GRV-AMB-CATEGORY-MISMATCH",
        "SIMULATED_DEMO: water supply interruption near the community hall.",
        location="Ward 4, Community Hall",
        created_at=now - timedelta(minutes=10),
        category_id="CAT-OTHER",
    )
    duplicate_db.add_all([current, compatible, category_mismatch])
    duplicate_db.flush()

    result = check_duplicate_candidates(
        duplicate_db,
        current,
        models,
        embedder=SyntheticMultilingualEmbedder(),
        config=_config(),
    )

    scores = {
        candidate.matched_grievance_id: candidate
        for candidate in result["candidates"]
    }
    assert result["status"] == "POSSIBLE_DUPLICATE"
    assert set(scores) == {
        "GRV-AMB-COMPATIBLE",
        "GRV-AMB-CATEGORY-MISMATCH",
    }
    assert scores["GRV-AMB-COMPATIBLE"].category_match_score == 1.0
    assert scores["GRV-AMB-CATEGORY-MISMATCH"].category_match_score == 0.0
    assert (
        scores["GRV-AMB-COMPATIBLE"].combined_heuristic_score
        > scores["GRV-AMB-CATEGORY-MISMATCH"].combined_heuristic_score
    )
    assert duplicate_db.query(models.IncidentGroup).count() == 0
    assert duplicate_db.query(models.ComplaintIncidentRelation).count() == 0
    assert all(
        row.status == "Registered"
        for row in duplicate_db.query(models.Grievance).all()
    )


def test_officer_confirmation_and_dismissal_preserve_grievance_records(
    duplicate_db,
    monkeypatch,
):
    first = _grievance("GRV-101", "Potholes on the main road.")
    second = _grievance("GRV-102", "Road damage near the market.")
    third = _grievance("GRV-103", "Road damage near the bus stop.")
    duplicate_db.add_all([first, second, third])
    duplicate_db.flush()
    confirmed = models.DuplicateCandidate(
        pair_key="GRV-101|GRV-102",
        original_grievance_id="GRV-101",
        matched_grievance_id="GRV-102",
        semantic_similarity=0.9,
        location_match_score=1.0,
        time_proximity_score=0.9,
        category_match_score=1.0,
        combined_heuristic_score=0.94,
        embedding_model="synthetic-test-only",
        review_status="POSSIBLE_DUPLICATE",
    )
    dismissed = models.DuplicateCandidate(
        pair_key="GRV-101|GRV-103",
        original_grievance_id="GRV-101",
        matched_grievance_id="GRV-103",
        semantic_similarity=0.8,
        location_match_score=1.0,
        time_proximity_score=0.9,
        category_match_score=1.0,
        combined_heuristic_score=0.88,
        embedding_model="synthetic-test-only",
        review_status="POSSIBLE_DUPLICATE",
    )
    duplicate_db.add_all([confirmed, dismissed])
    duplicate_db.flush()

    captured_runs = []

    @contextmanager
    def fake_workflow_trace(**kwargs):
        run = observability.WorkflowTraceRun(
            workflow_type=kwargs["workflow_type"],
            trace_name=kwargs["trace_name"],
            grievance_id=kwargs.get("grievance_id"),
            trace_id=f"trace-duplicate-{len(captured_runs) + 1}",
        )
        token = observability._ACTIVE_RUN.set(run)
        try:
            yield run
        finally:
            run.finish("SUCCESS")
            observability._ACTIVE_RUN.reset(token)
            captured_runs.append(run)

    monkeypatch.setattr(duplicate_router, "workflow_trace", fake_workflow_trace)
    monkeypatch.setattr(
        duplicate_router,
        "parent_grievance_trace_context",
        lambda *_args: None,
    )
    monkeypatch.setattr(observability, "get_langfuse_client", lambda: None)
    principal = AuthenticatedPrincipal(
        user_id=7,
        username="officer-7",
        role=AuthRole.ADMIN,
        department_id=None,
    )
    duplicate_router.confirm_duplicate_candidate(
        confirmed.id,
        duplicate_router.DuplicateDecisionRequest(
            reason="Same road segment and current damage."
        ),
        principal=principal,
        db=duplicate_db,
    )
    confirm_related_incident(
        duplicate_db,
        models,
        confirmed,
        reviewer_id="Officer 7",
        reason="Repeated confirmation is idempotent.",
    )
    duplicate_router.dismiss_duplicate_candidate(
        dismissed.id,
        duplicate_router.DuplicateDecisionRequest(
            reason="Different point on the road."
        ),
        principal=principal,
        db=duplicate_db,
    )

    assert confirmed.review_status == CONFIRMED_RELATED_INCIDENT
    assert dismissed.review_status == DISMISSED_DUPLICATE_CANDIDATE
    assert len(captured_runs) == 2
    for run, expected_status, expected_code in (
        (
            captured_runs[0],
            "CONFIRMED_RELATED_INCIDENT",
            "ADMIN_CONFIRMED",
        ),
        (
            captured_runs[1],
            "DISMISSED_DUPLICATE_CANDIDATE",
            "ADMIN_DISMISSED",
        ),
    ):
        decision = next(
            item
            for item in run.observations
            if item["name"] == "Human Review Decision"
        )
        assert decision["metadata"]["review_status"] == expected_status
        assert decision["metadata"]["decision_reason_code"] == expected_code
        assert "Same road segment" not in repr(decision["metadata"])
        assert "Different point" not in repr(decision["metadata"])
    assert duplicate_db.query(models.IncidentGroup).count() == 1
    assert duplicate_db.query(models.ComplaintIncidentRelation).count() == 2
    assert duplicate_db.query(models.Grievance).count() == 3
    assert {row.grievance_id for row in duplicate_db.query(models.Grievance).all()} == {
        "GRV-101",
        "GRV-102",
        "GRV-103",
    }
    assert duplicate_db.query(models.AuditLog).filter_by(
        action="DUPLICATE_RELATIONSHIP_CONFIRMED"
    ).count() == 2


def test_duplicate_detector_failure_routes_to_human_review_without_action(duplicate_db):
    now = datetime.now(timezone.utc)
    existing = _grievance(
        "GRV-EXISTING", "Potholes on the main road.", created_at=now - timedelta(minutes=10)
    )
    current = _grievance(
        "GRV-CURRENT", "Main road has potholes.", created_at=now
    )
    duplicate_db.add_all([existing, current])
    duplicate_db.flush()
    duplicate_db.add(
        models.DepartmentDirectoryEntry(
            officer_id="OFF-PW-TEST",
            officer_name="Test Public Works Officer",
            department_id="DEP-PW",
            department="Public Works",
            jurisdiction=["All"],
        )
    )
    duplicate_db.flush()

    class UnavailableEmbedder:
        model_name = "unavailable-test-embedder"

        def encode(self, texts):
            raise RuntimeError("synthetic embedding outage")

    set_embedding_provider_override(UnavailableEmbedder())
    try:
        result = ConfirmedGrievanceWorkflow().run(
            PolicyEvaluationInput(
                grievance_id=current.grievance_id,
                original_complaint=current.complaint_text,
                suggested_category="Roads & Potholes",
                location=current.location,
                citizen_confirmed=True,
                registration_timestamp=now,
            ),
            [
                CategoryMasterRecordInput(
                    category_id="CAT-ROAD",
                    category="Roads & Potholes",
                    subcategory="Potholes",
                    department_id="DEP-PW",
                    department="Public Works",
                    jurisdiction=["All"],
                    sla_days=5,
                    keywords=["pothole", "road damage"],
                )
            ],
            department_directory_entries=[
                DepartmentDirectoryPolicyEntry(
                    department_id="DEP-PW",
                    department="Public Works",
                    jurisdiction=["All"],
                )
            ],
            db=duplicate_db,
            grievance=current,
            models_module=models,
        )
    finally:
        set_embedding_provider_override(None)
    duplicate_db.commit()

    assert result["decision"].policy_status == "APPROVED"
    assert result["case_memory_status"] == "HISTORY_DATA_UNAVAILABLE"
    assert result["duplicate_detection_status"] == "DUPLICATE_CHECK_UNAVAILABLE"
    assert result["action_agent_ready"] is False
    assert current.duplicate_detection_status == "DUPLICATE_CHECK_UNAVAILABLE"
    assert current.status == "Under Review"
    assert current.requires_human_review is True
    assert "manual review is required" in current.review_reason.lower()
    assert duplicate_db.query(models.ActionExecution).filter_by(
        grievance_id=current.grievance_id
    ).count() == 0
    assert duplicate_db.query(models.AutoResolutionEvidence).filter_by(
        grievance_id=current.grievance_id
    ).count() == 0
    assert duplicate_db.query(models.StatusHistory).filter_by(
        grievance_pk=current.id,
        new_status="Under Review",
        changed_by="Duplicate Detection Agent",
    ).count() == 1
    assert duplicate_db.query(models.StatusHistory).filter_by(
        grievance_pk=current.id,
        new_status="Resolved",
        changed_by="AI_SYSTEM",
    ).count() == 0
    assert duplicate_db.query(models.AuditLog).filter_by(
        action="DUPLICATE_DETECTION_COMPLETED", status="FAILED"
    ).count() == 1


def test_policy_approved_match_routes_to_human_review_before_action(duplicate_db):
    now = datetime.now(timezone.utc)
    existing = _grievance(
        "GRV-301",
        "Potholes are damaging the main road.",
        created_at=now - timedelta(minutes=10),
    )
    current = _grievance(
        "GRV-302",
        "There are deep potholes on the main road.",
        created_at=now,
    )
    duplicate_db.add_all([existing, current])
    duplicate_db.flush()
    duplicate_db.add(
        models.DepartmentDirectoryEntry(
            officer_id="OFF-PW-TEST",
            officer_name="Test Public Works Officer",
            department_id="DEP-PW",
            department="Public Works",
            jurisdiction=["All"],
        )
    )
    duplicate_db.flush()
    set_embedding_provider_override(SyntheticMultilingualEmbedder())
    try:
        result = ConfirmedGrievanceWorkflow().run(
            PolicyEvaluationInput(
                grievance_id=current.grievance_id,
                original_complaint=current.complaint_text,
                suggested_category="Roads & Potholes",
                location=current.location,
                citizen_confirmed=True,
                registration_timestamp=now,
            ),
            [
                CategoryMasterRecordInput(
                    category_id="CAT-ROAD",
                    category="Roads & Potholes",
                    subcategory="Potholes",
                    department_id="DEP-PW",
                    department="Public Works",
                    jurisdiction=["All"],
                    sla_days=5,
                    keywords=["pothole", "road damage"],
                )
            ],
            department_directory_entries=[
                DepartmentDirectoryPolicyEntry(
                    department_id="DEP-PW",
                    department="Public Works",
                    jurisdiction=["All"],
                )
            ],
            db=duplicate_db,
            grievance=current,
            models_module=models,
        )
    finally:
        set_embedding_provider_override(None)
    duplicate_db.commit()

    assert result["decision"].policy_status == "APPROVED"
    assert result["duplicate_detection_status"] == "POSSIBLE_DUPLICATE"
    assert result["action_agent_ready"] is False
    assert current.status == "Under Review"
    assert current.requires_human_review is True
    assert current.department == "Public Works"
    assert duplicate_db.query(models.ActionExecution).filter_by(
        grievance_id=current.grievance_id
    ).count() == 0
    assert duplicate_db.query(models.StatusHistory).filter_by(
        grievance_pk=current.id, new_status="Under Review"
    ).count() == 1


def test_approved_duplicate_review_keeps_verified_department_and_human_review():
    grievance, state = _sanitation_policy_state("Nanded, Ward 3, Community Hall")
    workflow = ConfirmedGrievanceWorkflow()
    policy_state = workflow._policy_agent_node(state)

    assert policy_state["decision"].policy_status == "APPROVED"
    assert grievance.department == "Sanitation Department"

    added_rows = []
    audit_rows = []
    flush_calls = []

    def create_audit_log(**values):
        audit = SimpleNamespace(id=None, **values)
        audit_rows.append(audit)
        return audit

    def flush():
        flush_calls.append(True)
        for audit_id, audit in enumerate(audit_rows, start=1):
            audit.id = audit_id

    review_state = {
        **state,
        **policy_state,
        "db": SimpleNamespace(
            add=added_rows.append,
            flush=flush,
        ),
        "models_module": SimpleNamespace(
            StatusHistory=lambda **values: SimpleNamespace(**values),
            AuditLog=create_audit_log,
        ),
        "duplicate_detection_status": "POSSIBLE_DUPLICATE",
        "duplicate_detection_report": {
            "candidates": [
                SimpleNamespace(matched_grievance_id="GRV-EXISTING")
            ]
        },
    }

    result = workflow._human_review_node(review_state)

    assert result["assigned_department"] == "Sanitation Department"
    assert result["assigned_status"] == "Under Review"
    assert result["action_agent_ready"] is False
    assert grievance.status == "Under Review"
    assert grievance.requires_human_review is True
    assert grievance.assigned_officer is None
    assert len(added_rows) == 2
    assert flush_calls == [True]
    assert audit_rows[0].id == 1


def test_unapproved_policy_preserves_pending_department_display():
    grievance, state = _sanitation_policy_state("Ward 3, Community Hall")
    result = ConfirmedGrievanceWorkflow()._policy_agent_node(state)

    assert result["decision"].policy_status == "JURISDICTION_UNVERIFIED"
    assert result["next_stage"] == "human_review"
    assert grievance.department == "Pending Policy Check"


def test_officer_review_endpoints_require_key_and_audit_decisions(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'duplicate_routes.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    with session_factory() as db:
        db.add_all(
            [
                _grievance("GRV-201", "Potholes near the market."),
                _grievance("GRV-202", "Road damage near the market."),
                _grievance("GRV-203", "Road damage near the school."),
            ]
        )
        db.flush()
        db.add_all(
            [
                models.DuplicateCandidate(
                    pair_key="GRV-201|GRV-202",
                    original_grievance_id="GRV-201",
                    matched_grievance_id="GRV-202",
                    semantic_similarity=0.9,
                    location_match_score=1.0,
                    time_proximity_score=0.9,
                    category_match_score=1.0,
                    combined_heuristic_score=0.94,
                    embedding_model="synthetic-test-only",
                ),
                models.DuplicateCandidate(
                    pair_key="GRV-201|GRV-203",
                    original_grievance_id="GRV-201",
                    matched_grievance_id="GRV-203",
                    semantic_similarity=0.8,
                    location_match_score=1.0,
                    time_proximity_score=0.9,
                    category_match_score=1.0,
                    combined_heuristic_score=0.88,
                    embedding_model="synthetic-test-only",
                ),
            ]
        )
        db.commit()
        candidate_ids = [
            row.id
            for row in db.query(models.DuplicateCandidate).order_by(models.DuplicateCandidate.id).all()
        ]

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    monkeypatch.setenv("ADMIN_API_KEY", "duplicate-test-key")
    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            authorize_test_admin(client, session_factory)
            unauthenticated = client.post(
                f"/officer/duplicate-candidates/{candidate_ids[0]}/confirm",
                headers={"Authorization": ""},
                json={"reviewer_id": "Officer 1", "reason": "Same segment verified."},
            )
            assert unauthenticated.status_code == 401

            confirmed = client.post(
                f"/officer/duplicate-candidates/{candidate_ids[0]}/confirm",
                headers={"X-Admin-Key": "duplicate-test-key"},
                json={
                    "reviewer_id": "spoofed-reviewer",
                    "reason": "Same segment verified.",
                },
            )
            assert confirmed.status_code == 200
            assert confirmed.json()["candidate"]["reviewer_id"] == "test.admin"
            assert confirmed.json()["incident_group"]["grievance_ids"] == [
                "GRV-201",
                "GRV-202",
            ]

            dismissed = client.post(
                f"/officer/duplicate-candidates/{candidate_ids[1]}/dismiss",
                headers={"X-Admin-Key": "duplicate-test-key"},
                json={"reviewer_id": "Officer 1", "reason": "Locations are distinct."},
            )
            assert dismissed.status_code == 200
            assert dismissed.json()["candidate"]["review_status"] == DISMISSED_DUPLICATE_CANDIDATE

            groups = client.get("/admin/incident-groups")
            assert groups.status_code == 200
            assert len(groups.json()) == 1
            relations = client.get("/admin/duplicate-relationships/GRV-201")
            assert relations.status_code == 200
            assert relations.json()["incident_group"]["grievance_ids"] == [
                "GRV-201",
                "GRV-202",
            ]
            with session_factory() as db:
                dismissed_row = db.query(models.DuplicateCandidate).filter_by(
                    id=candidate_ids[1]
                ).one()
                assert dismissed_row.review_status == DISMISSED_DUPLICATE_CANDIDATE
                assert db.query(models.ComplaintIncidentRelation).filter_by(
                    grievance_id="GRV-203"
                ).count() == 0
                assert db.query(models.AuditLog).filter_by(
                    action="DUPLICATE_CANDIDATE_DISMISSED",
                    entity_id=str(candidate_ids[1]),
                    performed_by="test.admin",
                ).one()
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_department_officer_confirmation_is_scoped_and_preserves_grievance_histories(
    duplicate_db,
    monkeypatch,
):
    _add_duplicate_decision_scope(
        duplicate_db,
        department_id="DEP-WATER",
        department="Water Supply Department",
        category_id="CAT-WATER",
    )
    first = _duplicate_decision_grievance(
        "GRV-OFFICER-CONFIRM-A",
        department_id="DEP-WATER",
        department="Water Supply Department",
        category_id="CAT-WATER",
        tracking_hash="a" * 64,
    )
    second = _duplicate_decision_grievance(
        "GRV-OFFICER-CONFIRM-B",
        department_id="DEP-WATER",
        department="Water Supply Department",
        category_id="CAT-WATER",
        tracking_hash="b" * 64,
    )
    duplicate_db.add_all([first, second])
    duplicate_db.flush()
    _add_initial_status_history(duplicate_db, first)
    _add_initial_status_history(duplicate_db, second)
    candidate = _duplicate_decision_candidate(first.grievance_id, second.grievance_id)
    duplicate_db.add(candidate)
    duplicate_db.flush()

    principal = AuthenticatedPrincipal(
        user_id=41,
        username="officer.water",
        role=AuthRole.DEPARTMENT_OFFICER,
        department_id="DEP-WATER",
    )
    traces, langfuse_client = _capture_duplicate_decision_traces(monkeypatch)
    with _duplicate_decision_test_client(principal, duplicate_db) as client:
        response = client.post(
            f"/officer/duplicate-candidates/{candidate.id}/confirm",
            json={"reason": "Same synthetic incident verified."},
        )
    assert response.status_code == 200, response.text
    result = response.json()

    assert result["candidate"]["review_status"] == CONFIRMED_RELATED_INCIDENT
    assert set(result["incident_group"]["grievance_ids"]) == {
        first.grievance_id,
        second.grievance_id,
    }
    group = duplicate_db.query(models.IncidentGroup).one()
    memberships = duplicate_db.query(models.ComplaintIncidentRelation).filter_by(
        incident_group_pk=group.id
    ).all()
    assert {row.grievance_id for row in memberships} == {
        first.grievance_id,
        second.grievance_id,
    }
    persisted_grievances = duplicate_db.query(models.Grievance).order_by(
        models.Grievance.grievance_id
    ).all()
    assert [row.grievance_id for row in persisted_grievances] == [
        first.grievance_id,
        second.grievance_id,
    ]
    assert [row.tracking_credential_hash for row in persisted_grievances] == [
        "a" * 64,
        "b" * 64,
    ]
    assert all(row.status == "Registered" for row in persisted_grievances)
    assert {
        row.grievance_id: duplicate_db.query(models.StatusHistory)
        .filter_by(grievance_pk=row.id)
        .count()
        for row in persisted_grievances
    } == {
        first.grievance_id: 1,
        second.grievance_id: 1,
    }

    audit = duplicate_db.query(models.AuditLog).filter_by(
        action="DUPLICATE_RELATIONSHIP_CONFIRMED",
        entity_type="duplicate_candidate",
        entity_id=str(candidate.id),
    ).one()
    assert audit.performed_by == principal.username
    decision = next(
        observation
        for observation in traces[0].observations
        if observation["name"] == "Human Review Decision"
    )
    assert decision["metadata"]["actor"] == "HUMAN:DEPARTMENT_OFFICER"
    assert decision["metadata"]["decision_reason_code"] == "OFFICER_CONFIRMED"
    assert decision["metadata"]["audit_event_reference"] == [str(audit.id)]
    expected_metadata = {
        "grievance_id": first.grievance_id,
        "related_grievance_id": second.grievance_id,
        "candidate_id": candidate.id,
        "decision": "CONFIRMED",
        "decision_reason_code": "OFFICER_CONFIRMED",
        "review_status": CONFIRMED_RELATED_INCIDENT,
        "actor_role": "DEPARTMENT_OFFICER",
        "audit_event_reference": [str(audit.id)],
        "synthetic": True,
        "environment": observability.tracing_environment(),
        "incident_group_id": group.group_id,
    }
    assert all(
        decision["metadata"][key] == value
        for key, value in expected_metadata.items()
    )
    mocked_metadata = _mocked_observation_metadata(
        langfuse_client,
        "Human Review Decision",
        candidate.id,
    )
    assert all(mocked_metadata[key] == value for key, value in expected_metadata.items())
    database_metadata = _mocked_observation_metadata(
        langfuse_client,
        "Database Operations",
        candidate.id,
    )
    assert all(
        database_metadata[key] == value
        for key, value in expected_metadata.items()
    )
    assert [call["name"] for call, _span in langfuse_client.observations] == [
        "Human Review Decision",
        "Database Operations",
    ]


def test_department_officer_dismissal_does_not_create_group_membership(
    duplicate_db,
    monkeypatch,
):
    _add_duplicate_decision_scope(
        duplicate_db,
        department_id="DEP-WATER",
        department="Water Supply Department",
        category_id="CAT-WATER",
    )
    first = _duplicate_decision_grievance(
        "GRV-OFFICER-DISMISS-A",
        department_id="DEP-WATER",
        department="Water Supply Department",
        category_id="CAT-WATER",
        tracking_hash="c" * 64,
    )
    second = _duplicate_decision_grievance(
        "GRV-OFFICER-DISMISS-B",
        department_id="DEP-WATER",
        department="Water Supply Department",
        category_id="CAT-WATER",
        tracking_hash="d" * 64,
    )
    duplicate_db.add_all([first, second])
    duplicate_db.flush()
    _add_initial_status_history(duplicate_db, first)
    _add_initial_status_history(duplicate_db, second)
    candidate = _duplicate_decision_candidate(first.grievance_id, second.grievance_id)
    duplicate_db.add(candidate)
    duplicate_db.flush()

    principal = AuthenticatedPrincipal(
        user_id=42,
        username="officer.water",
        role=AuthRole.DEPARTMENT_OFFICER,
        department_id="DEP-WATER",
    )
    traces, langfuse_client = _capture_duplicate_decision_traces(monkeypatch)
    with _duplicate_decision_test_client(principal, duplicate_db) as client:
        response = client.post(
            f"/officer/duplicate-candidates/{candidate.id}/dismiss",
            json={"reason": "Different synthetic locations."},
        )
    assert response.status_code == 200, response.text
    result = response.json()

    assert result["candidate"]["review_status"] == DISMISSED_DUPLICATE_CANDIDATE
    assert duplicate_db.query(models.IncidentGroup).count() == 0
    assert duplicate_db.query(models.ComplaintIncidentRelation).count() == 0
    assert duplicate_db.query(models.Grievance).count() == 2
    assert all(
        row.status == "Registered"
        for row in duplicate_db.query(models.Grievance).all()
    )
    assert duplicate_db.query(models.StatusHistory).count() == 2
    audit = duplicate_db.query(models.AuditLog).filter_by(
        action="DUPLICATE_CANDIDATE_DISMISSED",
        entity_type="duplicate_candidate",
        entity_id=str(candidate.id),
    ).one()
    assert audit.performed_by == principal.username
    decision = next(
        observation
        for observation in traces[0].observations
        if observation["name"] == "Human Review Decision"
    )
    assert decision["metadata"]["actor"] == "HUMAN:DEPARTMENT_OFFICER"
    assert decision["metadata"]["decision_reason_code"] == "OFFICER_DISMISSED"
    assert decision["metadata"]["audit_event_reference"] == [str(audit.id)]
    _assert_duplicate_decision_metadata(
        decision["metadata"],
        grievance_id=first.grievance_id,
        related_grievance_id=second.grievance_id,
        candidate_id=candidate.id,
        decision="DISMISSED",
        reason_code="OFFICER_DISMISSED",
        review_status=DISMISSED_DUPLICATE_CANDIDATE,
        actor_role="DEPARTMENT_OFFICER",
        audit_event_id=audit.id,
        synthetic=True,
    )
    mocked_metadata = _mocked_observation_metadata(
        langfuse_client,
        "Human Review Decision",
        candidate.id,
    )
    _assert_duplicate_decision_metadata(
        mocked_metadata,
        grievance_id=first.grievance_id,
        related_grievance_id=second.grievance_id,
        candidate_id=candidate.id,
        decision="DISMISSED",
        reason_code="OFFICER_DISMISSED",
        review_status=DISMISSED_DUPLICATE_CANDIDATE,
        actor_role="DEPARTMENT_OFFICER",
        audit_event_id=audit.id,
        synthetic=True,
    )
    database_metadata = _mocked_observation_metadata(
        langfuse_client,
        "Database Operations",
        candidate.id,
    )
    _assert_duplicate_decision_metadata(
        database_metadata,
        grievance_id=first.grievance_id,
        related_grievance_id=second.grievance_id,
        candidate_id=candidate.id,
        decision="DISMISSED",
        reason_code="OFFICER_DISMISSED",
        review_status=DISMISSED_DUPLICATE_CANDIDATE,
        actor_role="DEPARTMENT_OFFICER",
        audit_event_id=audit.id,
        synthetic=True,
    )
    assert [call["name"] for call, _span in langfuse_client.observations] == [
        "Human Review Decision",
        "Database Operations",
    ]


@pytest.mark.parametrize("decision", ["confirm", "dismiss"])
def test_department_officer_cannot_decide_cross_department_candidate(
    duplicate_db,
    decision,
):
    for department_id, department, category_id in (
        ("DEP-WATER", "Water Supply Department", "CAT-WATER"),
        ("DEP-ROADS", "Roads Department", "CAT-ROADS"),
    ):
        _add_duplicate_decision_scope(
            duplicate_db,
            department_id=department_id,
            department=department,
            category_id=category_id,
        )
    first = _duplicate_decision_grievance(
        "GRV-CROSS-DEPT-A",
        department_id="DEP-WATER",
        department="Water Supply Department",
        category_id="CAT-WATER",
        tracking_hash="e" * 64,
    )
    second = _duplicate_decision_grievance(
        "GRV-CROSS-DEPT-B",
        department_id="DEP-ROADS",
        department="Roads Department",
        category_id="CAT-ROADS",
        tracking_hash="f" * 64,
    )
    duplicate_db.add_all([first, second])
    duplicate_db.flush()
    candidate = _duplicate_decision_candidate(first.grievance_id, second.grievance_id)
    duplicate_db.add(candidate)
    duplicate_db.flush()
    principal = AuthenticatedPrincipal(
        user_id=43,
        username="officer.water",
        role=AuthRole.DEPARTMENT_OFFICER,
        department_id="DEP-WATER",
    )

    with pytest.raises(HTTPException) as error:
        if decision == "confirm":
            duplicate_router.confirm_duplicate_candidate(
                candidate.id,
                duplicate_router.DuplicateDecisionRequest(
                    reason="Cross-department decision attempt."
                ),
                principal=principal,
                db=duplicate_db,
            )
        else:
            duplicate_router.dismiss_duplicate_candidate(
                candidate.id,
                duplicate_router.DuplicateDecisionRequest(
                    reason="Cross-department decision attempt."
                ),
                principal=principal,
                db=duplicate_db,
            )

    assert error.value.status_code == 404
    assert candidate.review_status == "POSSIBLE_DUPLICATE"
    assert duplicate_db.query(models.IncidentGroup).count() == 0
    assert duplicate_db.query(models.ComplaintIncidentRelation).count() == 0


def test_department_officer_cannot_decide_outside_authorized_jurisdiction(
    duplicate_db,
):
    _add_duplicate_decision_scope(
        duplicate_db,
        department_id="DEP-WATER",
        department="Water Supply Department",
        category_id="CAT-WATER",
        category_jurisdiction=("Ward 4",),
        directory_jurisdiction=("Ward 9",),
    )
    first = _duplicate_decision_grievance(
        "GRV-UNAUTHORIZED-JURISDICTION-A",
        department_id="DEP-WATER",
        department="Water Supply Department",
        category_id="CAT-WATER",
        tracking_hash="1" * 64,
    )
    second = _duplicate_decision_grievance(
        "GRV-UNAUTHORIZED-JURISDICTION-B",
        department_id="DEP-WATER",
        department="Water Supply Department",
        category_id="CAT-WATER",
        tracking_hash="2" * 64,
    )
    duplicate_db.add_all([first, second])
    duplicate_db.flush()
    candidate = _duplicate_decision_candidate(first.grievance_id, second.grievance_id)
    duplicate_db.add(candidate)
    duplicate_db.flush()
    principal = AuthenticatedPrincipal(
        user_id=44,
        username="officer.water",
        role=AuthRole.DEPARTMENT_OFFICER,
        department_id="DEP-WATER",
    )

    with pytest.raises(HTTPException) as error:
        duplicate_router.confirm_duplicate_candidate(
            candidate.id,
            duplicate_router.DuplicateDecisionRequest(
                reason="Unauthorized jurisdiction decision attempt."
            ),
            principal=principal,
            db=duplicate_db,
        )

    assert error.value.status_code == 404
    assert candidate.review_status == "POSSIBLE_DUPLICATE"
    assert duplicate_db.query(models.IncidentGroup).count() == 0
    assert duplicate_db.query(models.ComplaintIncidentRelation).count() == 0


@pytest.mark.parametrize("decision", ["confirm", "dismiss"])
def test_department_officer_cannot_decide_sensitive_candidate(
    duplicate_db,
    decision,
):
    _add_duplicate_decision_scope(
        duplicate_db,
        department_id="DEP-WATER",
        department="Water Supply Department",
        category_id="CAT-WATER",
    )
    first = _duplicate_decision_grievance(
        "GRV-SENSITIVE-A",
        department_id="DEP-WATER",
        department="Water Supply Department",
        category_id="CAT-WATER",
        tracking_hash="3" * 64,
    )
    second = _duplicate_decision_grievance(
        "GRV-SENSITIVE-B",
        department_id="DEP-WATER",
        department="Water Supply Department",
        category_id="CAT-WATER",
        tracking_hash="4" * 64,
        sensitive=True,
    )
    duplicate_db.add_all([first, second])
    duplicate_db.flush()
    candidate = _duplicate_decision_candidate(first.grievance_id, second.grievance_id)
    duplicate_db.add(candidate)
    duplicate_db.flush()
    principal = AuthenticatedPrincipal(
        user_id=45,
        username="officer.water",
        role=AuthRole.DEPARTMENT_OFFICER,
        department_id="DEP-WATER",
    )

    with pytest.raises(HTTPException) as error:
        if decision == "confirm":
            duplicate_router.confirm_duplicate_candidate(
                candidate.id,
                duplicate_router.DuplicateDecisionRequest(
                    reason="Sensitive-case decision attempt."
                ),
                principal=principal,
                db=duplicate_db,
            )
        else:
            duplicate_router.dismiss_duplicate_candidate(
                candidate.id,
                duplicate_router.DuplicateDecisionRequest(
                    reason="Sensitive-case decision attempt."
                ),
                principal=principal,
                db=duplicate_db,
            )

    assert error.value.status_code == 404
    assert candidate.review_status == "POSSIBLE_DUPLICATE"
    assert duplicate_db.query(models.IncidentGroup).count() == 0
    assert duplicate_db.query(models.ComplaintIncidentRelation).count() == 0


def test_duplicate_decision_metadata_rejects_missing_or_invalid_values(duplicate_db):
    assert duplicate_db.bind.dialect.name == "sqlite"
    safe = observability._safe_metadata(
        {
            "grievance_id": "GRV-METADATA-1",
            "candidate_id": True,
            "incident_group_id": "untrusted-group",
            "decision": {"decision": "CONFIRMED"},
            "actor_role": ["ADMIN"],
            "decision_reason_code": "reason contains private details",
            "review_status": "CONFIRMED_RELATED_INCIDENT",
            "audit_event_reference": ["101"],
            "synthetic": True,
            "environment": "test",
            "narrative": "Private complaint contents.",
        }
    )

    assert safe == {
        "grievance_id": "GRV-METADATA-1",
        "review_status": "CONFIRMED_RELATED_INCIDENT",
        "audit_event_reference": ["101"],
        "synthetic": True,
        "environment": "test",
    }


def test_officer_cannot_merge_group_members_outside_authorized_scope(duplicate_db):
    _add_duplicate_decision_scope(
        duplicate_db,
        department_id="DEP-WATER",
        department="Water Supply Department",
        category_id="CAT-WATER",
    )
    _add_duplicate_decision_scope(
        duplicate_db,
        department_id="DEP-ROADS",
        department="Roads Department",
        category_id="CAT-ROADS",
    )
    first = _duplicate_decision_grievance(
        "GRV-GROUP-SCOPE-A",
        department_id="DEP-WATER",
        department="Water Supply Department",
        category_id="CAT-WATER",
        tracking_hash="5" * 64,
    )
    second = _duplicate_decision_grievance(
        "GRV-GROUP-SCOPE-B",
        department_id="DEP-WATER",
        department="Water Supply Department",
        category_id="CAT-WATER",
        tracking_hash="6" * 64,
    )
    other_department_member = _duplicate_decision_grievance(
        "GRV-GROUP-SCOPE-OTHER",
        department_id="DEP-ROADS",
        department="Roads Department",
        category_id="CAT-ROADS",
        tracking_hash="7" * 64,
    )
    duplicate_db.add_all([first, second, other_department_member])
    duplicate_db.flush()
    existing_group = models.IncidentGroup(
        group_id="INC-CROSS-SCOPE",
        created_by="admin.duplicate",
    )
    duplicate_db.add(existing_group)
    duplicate_db.flush()
    duplicate_db.add(
        models.ComplaintIncidentRelation(
            incident_group_pk=existing_group.id,
            grievance_id=first.grievance_id,
        )
    )
    duplicate_db.add(
        models.ComplaintIncidentRelation(
            incident_group_pk=existing_group.id,
            grievance_id=other_department_member.grievance_id,
        )
    )
    candidate = _duplicate_decision_candidate(first.grievance_id, second.grievance_id)
    duplicate_db.add(candidate)
    duplicate_db.flush()
    principal = AuthenticatedPrincipal(
        user_id=47,
        username="officer.water",
        role=AuthRole.DEPARTMENT_OFFICER,
        department_id="DEP-WATER",
    )

    with pytest.raises(HTTPException) as error:
        duplicate_router.confirm_duplicate_candidate(
            candidate.id,
            duplicate_router.DuplicateDecisionRequest(
                reason="Attempt to merge an out-of-scope group."
            ),
            principal=principal,
            db=duplicate_db,
        )

    assert error.value.status_code == 404
    assert candidate.review_status == "POSSIBLE_DUPLICATE"
    assert duplicate_db.query(models.IncidentGroup).count() == 1
    assert {
        row.grievance_id
        for row in duplicate_db.query(models.ComplaintIncidentRelation).all()
    } == {first.grievance_id, other_department_member.grievance_id}
    assert duplicate_db.query(models.AuditLog).filter_by(
        action="DUPLICATE_RELATIONSHIP_CONFIRMED"
    ).count() == 0


def test_admin_retains_duplicate_decision_permissions(duplicate_db, monkeypatch):
    grievances = [
        _grievance(f"GRV-ADMIN-{suffix}", "Synthetic admin-reviewed road issue.")
        for suffix in ("CONFIRM-A", "CONFIRM-B", "DISMISS-A", "DISMISS-B")
    ]
    duplicate_db.add_all(grievances)
    duplicate_db.flush()
    confirm_candidate = _duplicate_decision_candidate(
        grievances[0].grievance_id,
        grievances[1].grievance_id,
    )
    dismiss_candidate = _duplicate_decision_candidate(
        grievances[2].grievance_id,
        grievances[3].grievance_id,
    )
    duplicate_db.add_all([confirm_candidate, dismiss_candidate])
    duplicate_db.flush()
    principal = AuthenticatedPrincipal(
        user_id=46,
        username="admin.duplicate",
        role=AuthRole.ADMIN,
        department_id=None,
    )
    traces, langfuse_client = _capture_duplicate_decision_traces(monkeypatch)
    with _duplicate_decision_test_client(principal, duplicate_db) as client:
        confirmed_response = client.post(
            f"/officer/duplicate-candidates/{confirm_candidate.id}/confirm",
            json={"reason": "Admin verified the synthetic relationship."},
        )
        dismissed_response = client.post(
            f"/officer/duplicate-candidates/{dismiss_candidate.id}/dismiss",
            json={"reason": "Admin verified separate synthetic incidents."},
        )
    assert confirmed_response.status_code == 200, confirmed_response.text
    assert dismissed_response.status_code == 200, dismissed_response.text
    confirmed_result = confirmed_response.json()
    dismissed_result = dismissed_response.json()

    assert confirmed_result["candidate"]["review_status"] == CONFIRMED_RELATED_INCIDENT
    assert set(confirmed_result["incident_group"]["grievance_ids"]) == {
        grievances[0].grievance_id,
        grievances[1].grievance_id,
    }
    assert dismissed_result["candidate"]["review_status"] == DISMISSED_DUPLICATE_CANDIDATE
    assert duplicate_db.query(models.IncidentGroup).count() == 1
    assert duplicate_db.query(models.ComplaintIncidentRelation).count() == 2
    for run, candidate, pair, decision, reason_code, status in (
        (
            traces[0],
            confirm_candidate,
            grievances[:2],
            "CONFIRMED",
            "ADMIN_CONFIRMED",
            CONFIRMED_RELATED_INCIDENT,
        ),
        (
            traces[1],
            dismiss_candidate,
            grievances[2:],
            "DISMISSED",
            "ADMIN_DISMISSED",
            DISMISSED_DUPLICATE_CANDIDATE,
        ),
    ):
        decision_span = next(
            item
            for item in run.observations
            if item["name"] == "Human Review Decision"
        )
        audit_action = (
            "DUPLICATE_RELATIONSHIP_CONFIRMED"
            if decision == "CONFIRMED"
            else "DUPLICATE_CANDIDATE_DISMISSED"
        )
        audit = duplicate_db.query(models.AuditLog).filter_by(
            action=audit_action,
            entity_type="duplicate_candidate",
            entity_id=str(candidate.id),
            performed_by=principal.username,
        ).one()
        group_id = (
            confirmed_result["incident_group"]["group_id"]
            if decision == "CONFIRMED"
            else None
        )
        _assert_duplicate_decision_metadata(
            decision_span["metadata"],
            grievance_id=pair[0].grievance_id,
            related_grievance_id=pair[1].grievance_id,
            candidate_id=candidate.id,
            decision=decision,
            reason_code=reason_code,
            review_status=status,
            actor_role="ADMIN",
            audit_event_id=audit.id,
            synthetic=False,
            incident_group_id=group_id,
        )
        mocked_metadata = _mocked_observation_metadata(
            langfuse_client,
            "Human Review Decision",
            candidate.id,
        )
        _assert_duplicate_decision_metadata(
            mocked_metadata,
            grievance_id=pair[0].grievance_id,
            related_grievance_id=pair[1].grievance_id,
            candidate_id=candidate.id,
            decision=decision,
            reason_code=reason_code,
            review_status=status,
            actor_role="ADMIN",
            audit_event_id=audit.id,
            synthetic=False,
            incident_group_id=group_id,
        )
        database_metadata = _mocked_observation_metadata(
            langfuse_client,
            "Database Operations",
            candidate.id,
        )
        _assert_duplicate_decision_metadata(
            database_metadata,
            grievance_id=pair[0].grievance_id,
            related_grievance_id=pair[1].grievance_id,
            candidate_id=candidate.id,
            decision=decision,
            reason_code=reason_code,
            review_status=status,
            actor_role="ADMIN",
            audit_event_id=audit.id,
            synthetic=False,
            incident_group_id=group_id,
        )


def test_simulated_water_incident_requires_human_confirmation_and_preserves_lifecycles(
    tmp_path,
    monkeypatch,
):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'p13-water-incident.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    now = datetime.now(timezone.utc)
    grievances = [
        _simulated_water_grievance(
            "GRV-P13-WATER-A",
            "Water supply interruption near the community hall in Ward 4.",
            location="Ward 4, Community Hall",
            created_at=now - timedelta(hours=2),
            tracking_hash="a" * 64,
        ),
        _simulated_water_grievance(
            "GRV-P13-WATER-B",
            "Water service has stopped by the Ward 4 community hall.",
            location="Ward 4, Community Hall",
            created_at=now - timedelta(hours=1),
            tracking_hash="b" * 64,
        ),
        _simulated_water_grievance(
            "GRV-P13-WATER-OTHER-LOCATION",
            "Water supply interruption near the community hall in Ward 9.",
            location="Ward 9, Community Hall",
            created_at=now - timedelta(minutes=30),
            tracking_hash="c" * 64,
        ),
    ]
    with session_factory() as db:
        db.add_all(grievances)
        db.flush()
        for grievance in grievances:
            _add_initial_status_history(db, grievance)
        db.commit()

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    previous_overrides = app.dependency_overrides.copy()
    app.dependency_overrides[get_db] = override_get_db
    monkeypatch.setenv("DUPLICATE_TIME_WINDOW_DAYS", "14")
    monkeypatch.setenv("DUPLICATE_CANDIDATE_THRESHOLD", "0.68")
    monkeypatch.setenv("DUPLICATE_MAX_CANDIDATES", "100")
    set_embedding_provider_override(SyntheticMultilingualEmbedder())
    try:
        with TestClient(app) as client:
            authorize_test_admin(client, session_factory)
            detection = client.post(
                "/officer/grievances/GRV-P13-WATER-B/duplicates/check"
            )
            assert detection.status_code == 200, detection.text
            detection_payload = detection.json()
            assert detection_payload["status"] == "POSSIBLE_DUPLICATE"
            assert len(detection_payload["candidates"]) == 1
            candidate = detection_payload["candidates"][0]
            assert candidate["matched_grievance_id"] == "GRV-P13-WATER-A"
            assert candidate["location_match_score"] == pytest.approx(1.0)

            with session_factory() as db:
                assert db.query(models.IncidentGroup).count() == 0
                assert db.query(models.ComplaintIncidentRelation).count() == 0

            confirmation = client.post(
                f"/officer/duplicate-candidates/{candidate['id']}/confirm",
                json={"reason": "Same fictional outage and verified location."},
            )
            assert confirmation.status_code == 200, confirmation.text
            confirmed_payload = confirmation.json()
            assert confirmed_payload["candidate"]["review_status"] == (
                CONFIRMED_RELATED_INCIDENT
            )
            assert set(confirmed_payload["incident_group"]["grievance_ids"]) == {
                "GRV-P13-WATER-A",
                "GRV-P13-WATER-B",
            }

            different_location = client.post(
                "/officer/grievances/GRV-P13-WATER-OTHER-LOCATION/duplicates/check"
            )
            assert different_location.status_code == 200, different_location.text
            assert different_location.json()["status"] == "NO_DUPLICATE_FOUND"
            assert different_location.json()["candidates"] == []

            unavailable_grievance = _simulated_water_grievance(
                "GRV-P13-WATER-UNAVAILABLE",
                "Water supply interruption near the community hall in Ward 4.",
                location="Ward 4, Community Hall",
                created_at=now,
                tracking_hash="d" * 64,
            )
            with session_factory() as db:
                db.add(unavailable_grievance)
                db.flush()
                _add_initial_status_history(db, unavailable_grievance)
                db.commit()

            class UnavailableEmbedder:
                model_name = "synthetic-unavailable-embedder"

                def encode(self, _texts):
                    raise RuntimeError("synthetic embedding outage")

            set_embedding_provider_override(UnavailableEmbedder())
            unavailable = client.post(
                "/officer/grievances/GRV-P13-WATER-UNAVAILABLE/duplicates/check"
            )
            assert unavailable.status_code == 200, unavailable.text
            assert unavailable.json()["status"] == "DUPLICATE_CHECK_UNAVAILABLE"
            assert unavailable.json()["candidates"] == []
    finally:
        set_embedding_provider_override(None)
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)
        engine.dispose()

    with session_factory() as db:
        all_grievances = (
            db.query(models.Grievance)
            .order_by(models.Grievance.grievance_id.asc())
            .all()
        )
        assert len(all_grievances) == 4
        assert all(row.data_origin == "SIMULATED_DEMO" for row in all_grievances)
        assert all(row.status == "Registered" for row in all_grievances)
        assert len({row.tracking_credential_hash for row in all_grievances}) == 4
        assert {
            row.grievance_id: db.query(models.StatusHistory)
            .filter_by(grievance_pk=row.id)
            .count()
            for row in all_grievances
        } == {row.grievance_id: 1 for row in all_grievances}

        group = db.query(models.IncidentGroup).one()
        relation_ids = {
            row.grievance_id
            for row in db.query(models.ComplaintIncidentRelation)
            .filter_by(incident_group_pk=group.id)
            .all()
        }
        assert relation_ids == {"GRV-P13-WATER-A", "GRV-P13-WATER-B"}
        assert db.query(models.ComplaintIncidentRelation).count() == 2
        assert db.query(models.DuplicateCandidate).filter_by(
            review_status=CONFIRMED_RELATED_INCIDENT
        ).count() == 1
        assert db.query(models.AuditLog).filter_by(
            action="DUPLICATE_RELATIONSHIP_CONFIRMED",
            entity_id=str(confirmed_payload["candidate"]["id"]),
            performed_by="test.admin",
        ).one()
        assert db.query(models.AuditLog).filter_by(
            action="DUPLICATE_DETECTION_COMPLETED",
            entity_id="GRV-P13-WATER-UNAVAILABLE",
            status="FAILED",
        ).one()


def test_confirmation_adds_member_without_losing_existing_group_or_primary(
    duplicate_db,
):
    now = datetime.now(timezone.utc)
    first = _simulated_water_grievance(
        "GRV-P13-GROUP-A",
        "SIMULATED_DEMO water interruption at Ward 4.",
        location="Ward 4",
        created_at=now - timedelta(hours=2),
        tracking_hash="e" * 64,
    )
    second = _simulated_water_grievance(
        "GRV-P13-GROUP-B",
        "SIMULATED_DEMO water interruption at Ward 4.",
        location="Ward 4",
        created_at=now - timedelta(hours=1),
        tracking_hash="f" * 64,
    )
    existing_member = _simulated_water_grievance(
        "GRV-P13-GROUP-EXISTING",
        "SIMULATED_DEMO water interruption at Ward 4.",
        location="Ward 4",
        created_at=now - timedelta(hours=3),
        tracking_hash="g" * 64,
    )
    duplicate_db.add_all([first, second, existing_member])
    duplicate_db.flush()
    group = models.IncidentGroup(
        group_id="INC-P13-PRESERVED",
        created_by="synthetic-reviewer",
    )
    duplicate_db.add(group)
    duplicate_db.flush()
    duplicate_db.add_all(
        [
            models.ComplaintIncidentRelation(
                incident_group_pk=group.id,
                grievance_id=first.grievance_id,
            ),
            models.ComplaintIncidentRelation(
                incident_group_pk=group.id,
                grievance_id=existing_member.grievance_id,
            ),
            models.AuditLog(
                action="INCIDENT_GROUP_PRIMARY_SELECTED",
                entity_type="incident_group",
                entity_id=group.group_id,
                performed_by="synthetic-reviewer",
                details=json.dumps(
                    {
                        "primary_grievance_id": first.grievance_id,
                        "reason": "Preserve the original primary.",
                    }
                ),
                status="SUCCESS",
            ),
        ]
    )
    candidate = models.DuplicateCandidate(
        pair_key="GRV-P13-GROUP-A|GRV-P13-GROUP-B",
        original_grievance_id=first.grievance_id,
        matched_grievance_id=second.grievance_id,
        semantic_similarity=0.98,
        location_match_score=1.0,
        time_proximity_score=0.9,
        category_match_score=1.0,
        combined_heuristic_score=0.98,
        embedding_model="synthetic-test-only",
        review_status="POSSIBLE_DUPLICATE",
    )
    duplicate_db.add(candidate)
    duplicate_db.flush()

    confirm_related_incident(
        duplicate_db,
        models,
        candidate,
        reviewer_id="synthetic-reviewer",
        reason="Human verified the shared water incident.",
    )
    duplicate_db.flush()

    member_ids = {
        row.grievance_id
        for row in duplicate_db.query(models.ComplaintIncidentRelation)
        .filter_by(incident_group_pk=group.id)
        .all()
    }
    primary_audit = duplicate_db.query(models.AuditLog).filter_by(
        action="INCIDENT_GROUP_PRIMARY_SELECTED",
        entity_id=group.group_id,
    ).one()
    primary_record = json.loads(primary_audit.details)

    assert group.group_id == "INC-P13-PRESERVED"
    assert member_ids == {
        first.grievance_id,
        second.grievance_id,
        existing_member.grievance_id,
    }
    assert primary_record["primary_grievance_id"] == first.grievance_id
    assert duplicate_db.query(models.IncidentGroup).count() == 1
    assert duplicate_db.query(models.Grievance).count() == 3
    assert all(
        row.status == "Registered"
        for row in duplicate_db.query(models.Grievance).all()
    )
