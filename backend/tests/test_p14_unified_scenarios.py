import asyncio
from contextlib import contextmanager
from itertools import count
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
import chromadb
from fastapi import HTTPException
from sqlalchemy.orm import Session

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_AI_AGENTS_DIR = _BACKEND_DIR.parent / "ai-agents"
for _path in (str(_BACKEND_DIR), str(_AI_AGENTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import case_memory_agent.embeddings as embeddings  # noqa: E402
import duplicate_router  # noqa: E402
import main as main_module  # noqa: E402
import models  # noqa: E402
import observability  # noqa: E402
from action_agent.auto_resolution import (  # noqa: E402
    SIMULATED_ROUTINE_ACTION_ID,
    execute_simulated_auto_resolution,
)
from auth import AuthRole, AuthenticatedPrincipal  # noqa: E402
from authz import collector_review_response, get_authorized_grievance  # noqa: E402
from database import get_db  # noqa: E402
from duplicate_detection_agent.detector import (  # noqa: E402
    CONFIRMED_RELATED_INCIDENT,
)
from phase_h_demo import (  # noqa: E402
    _make_internal_registration_request,
    _build_scenarios,
    _confirm_and_register,
)
from phase_h_scenario_metadata import PHASE_H_SCENARIO_KEYS  # noqa: E402
from intake_agent.graph import IntakeAgentService  # noqa: E402
from intake_agent.schemas import AIIntakeRequest, GeminiIntakeExtraction  # noqa: E402
from policy_agent.engine import evaluate_policy  # noqa: E402
from policy_agent.importer import (  # noqa: E402
    get_active_master_entries,
    get_active_master_provenance,
)
from policy_agent.schemas import PolicyEvaluationInput  # noqa: E402
from schemas import GrievanceConfirmationRequest, GrievanceCreate  # noqa: E402


class DeterministicSyntheticEmbedder:
    model_name = "p14-deterministic-synthetic-embedder"

    def encode(self, texts):
        vectors = []
        for text in texts:
            lowered = str(text).casefold()
            if "pothole" in lowered or "road damage" in lowered:
                vectors.append([1.0, 0.0, 0.0, 0.0])
            elif "electrical" in lowered or "exposed wire" in lowered:
                vectors.append([0.0, 1.0, 0.0, 0.0])
            elif "water" in lowered or "supply" in lowered:
                vectors.append([0.0, 0.0, 1.0, 0.0])
            else:
                vectors.append([0.0, 0.0, 0.0, 1.0])
        return vectors


class _P14TraceScope:
    def __init__(self, client, trace_id, observation_id):
        self.client = client
        self.trace_id = trace_id
        self.observation_id = observation_id

    def __enter__(self):
        self.client.stack.append(self)
        return self

    def __exit__(self, exc_type, exc, tb):
        self.client.stack.pop()
        return False

    def update(self, **_kwargs):
        pass


class _P14TraceClient:
    def __init__(self):
        self.calls = []
        self.stack = []
        self.counter = count(1)

    def start_as_current_observation(self, **kwargs):
        index = next(self.counter)
        context = kwargs.get("trace_context") or {}
        trace_id = (
            self.stack[-1].trace_id
            if self.stack
            else context.get("trace_id") or f"p14-trace-{index}"
        )
        observation_id = f"p14-span-{index}"
        self.calls.append(
            {
                **kwargs,
                "trace_id": trace_id,
                "observation_id": observation_id,
            }
        )
        return _P14TraceScope(self, trace_id, observation_id)

    def get_current_trace_id(self):
        return self.stack[-1].trace_id

    def get_current_observation_id(self):
        return self.stack[-1].observation_id


def _p14_trace_attributes(**_kwargs):
    @contextmanager
    def context():
        yield

    return context()


def _seed_policy_and_directory(db: Session) -> None:
    dataset = models.CategoryMasterDataset(
        filename="p14-synthetic-category-master.json",
        source_format="json",
        raw_content="SIMULATED_DEMO fixture; no organizer data imported.",
        field_mapping={
            "_dataset_source": "p14-temporary-synthetic-fixture",
            "_dataset_version": "p14-fixture-v1",
        },
        record_count=4,
        uploaded_by="p14-isolated-test",
        is_active=True,
    )
    db.add(dataset)
    db.flush()

    entries = [
        {
            "category_id": "C001",
            "category": "Roads and Infrastructure",
            "subcategory": "Pothole repair",
            "department_id": "D001",
            "department": "Public Works",
            "jurisdiction": ["Ward 4"],
            "sla_days": 7,
            "sensitive": False,
            "identity_hiding_required": False,
            "auto_resolution_allowed": True,
            "keywords": ["pothole", "road damage"],
        },
        {
            "category_id": "C010",
            "category": "Street Lighting and Electricity",
            "subcategory": "Exposed wire / electrical hazard",
            "department_id": "D005",
            "department": "Electricity Distribution Department",
            "jurisdiction": ["Ward 4", "Ward 7"],
            "sla_days": 1,
            "sensitive": True,
            "identity_hiding_required": True,
            "auto_resolution_allowed": False,
            "keywords": ["exposed wire", "electrical hazard"],
        },
        {
            "category_id": "C004",
            "category": "Water Supply",
            "subcategory": "Water supply interruption",
            "department_id": "D002",
            "department": "Water Supply Department",
            "jurisdiction": ["Ward 4", "Ward 9"],
            "sla_days": 3,
            "sensitive": False,
            "identity_hiding_required": False,
            "auto_resolution_allowed": False,
            "keywords": ["water supply", "interruption"],
        },
        {
            "category_id": "C006",
            "category": "Sanitation and Waste",
            "subcategory": "Missed waste collection",
            "department_id": "D003",
            "department": "Sanitation Department",
            "jurisdiction": ["Ward 3"],
            "sla_days": 2,
            "sensitive": False,
            "identity_hiding_required": False,
            "auto_resolution_allowed": False,
            "keywords": ["waste collection"],
        },
    ]
    for entry in entries:
        db.add(
            models.CategoryMasterEntry(
                dataset_id=dataset.id,
                is_active=True,
                **entry,
            )
        )

    directories = [
        ("D001", "Public Works", ["Ward 4"]),
        ("D005", "Electricity Distribution Department", ["Ward 4", "Ward 7"]),
        ("D002", "Water Supply Department", ["Ward 4", "Ward 9"]),
        ("D003", "Sanitation Department", ["Ward 3"]),
    ]
    for index, (department_id, department, jurisdiction) in enumerate(
        directories, start=1
    ):
        db.add(
            models.DepartmentDirectoryEntry(
                officer_id=f"P14-OFFICER-{index}",
                officer_name=f"SIMULATED_DEMO Desk {index}",
                department_id=department_id,
                department=department,
                jurisdiction=jurisdiction,
                contact_channel="DEV_MOCK_ADAPTER",
                source_metadata={"operational_contact": False},
                is_active=True,
            )
        )
    db.commit()


def _register_confirmed_submission(db, scenario, scenario_key):
    session_id = f"P14-{scenario_key}"
    intake_service = IntakeAgentService(
        extractor=lambda _transcript: GeminiIntakeExtraction(
            detected_language="English",
            original_complaint=scenario["complaint_text"],
            problem=scenario["problem"],
            duration="2 days",
            location=scenario["location"],
            suggested_category=scenario["entry"].subcategory,
            is_sensitive=scenario.get("is_sensitive", False),
            sensitivity_reason=None,
            missing_fields=[],
            requires_clarification=False,
            question=None,
            assistant_response="Synthetic intake fixture prepared for confirmation.",
            complaint_summary="Synthetic complaint summary.",
        ),
        model_name="p14-deterministic-intake",
    )
    with observability.workflow_trace(
        workflow_type="intake",
        trace_name="JanSetu AI Grievance Workflow",
        session_id=session_id,
        synthetic=True,
    ) as intake_run:
        with observability.observation(
            "Citizen Intake",
            metadata={"workflow_type": "intake", "status": "STARTED"},
        ):
            intake_service.run(
                AIIntakeRequest(
                    message=scenario["complaint_text"],
                    session_id=session_id,
                )
            )
    assert intake_run.trace_id is not None
    assert observability.persist_trace_run(db, models, intake_run) is not None
    db.commit()

    submission = GrievanceCreate(
        complaint_text=f"SIMULATED_DEMO: {scenario['complaint_text']}",
        problem=scenario["problem"],
        location=scenario["location"],
        citizen_category=scenario["entry"].subcategory,
        suggested_category=scenario["entry"].subcategory,
        is_sensitive=scenario.get("is_sensitive", False),
        intake_session_id=session_id,
    )
    confirmation = main_module.confirm_grievance_submission(
        GrievanceConfirmationRequest(submission=submission),
        db,
    )
    registration_request = _make_internal_registration_request(
        submission.model_dump(mode="json"),
        confirmation.confirmation_token,
        scenario_key,
    )
    response = asyncio.run(
        main_module.create_grievance(registration_request, db)
    )
    return response


def test_all_mandatory_scenarios_share_one_isolated_sqlite_database(
    tmp_path,
    monkeypatch,
):
    assert {
        "phase-h-routine-potholes-v2",
        "phase-h-sensitive-hazard",
        "phase-h-duplicate-water-ward4-a-v1",
        "phase-h-duplicate-water-ward4-b-v1",
        "phase-h-duplicate-water-ward9-control-v1",
    }.issubset(PHASE_H_SCENARIO_KEYS)

    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    monkeypatch.setenv("DB_NAME", "jansetu_demo")
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")
    monkeypatch.setenv("DUPLICATE_TIME_WINDOW_DAYS", "14")
    monkeypatch.setenv("DUPLICATE_CANDIDATE_THRESHOLD", "0.68")
    monkeypatch.setenv("DUPLICATE_MAX_CANDIDATES", "100")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "p14-isolated-test-secret")
    tracing_client = _P14TraceClient()
    monkeypatch.setattr(observability, "_CLIENT", tracing_client)
    monkeypatch.setattr(
        observability,
        "_configured_values",
        lambda: (
            "p14-isolated-test-secret",
            "p14-isolated-test-public",
            "https://langfuse.invalid",
        ),
    )
    monkeypatch.setattr(
        observability,
        "propagate_attributes",
        _p14_trace_attributes,
    )
    monkeypatch.setattr(
        observability,
        "get_langfuse_client",
        lambda: tracing_client,
    )

    def reject_persistent_chroma(*_args, **_kwargs):
        raise AssertionError("PersistentClient must not be used by this isolated test.")

    monkeypatch.setattr(chromadb, "PersistentClient", reject_persistent_chroma)

    db_generator = main_module.app.dependency_overrides[get_db]()
    db = next(db_generator)
    try:
        engine = db.get_bind()
        assert engine.dialect.name == "sqlite"
        database_path = Path(engine.url.database).resolve()
        assert database_path.is_relative_to(tmp_path.resolve())

        _seed_policy_and_directory(db)
        assert get_active_master_provenance(db, models) == {
            "source": "p14-temporary-synthetic-fixture",
            "version": "p14-fixture-v1",
        }

        counter = count(1)

        def deterministic_uuid():
            return SimpleNamespace(
                hex=f"{next(counter):08x}" + ("0" * 24)
            )

        monkeypatch.setattr(main_module, "uuid4", deterministic_uuid)
        monkeypatch.setattr(
            embeddings,
            "_CUSTOM_PROVIDER_OVERRIDE",
            DeterministicSyntheticEmbedder(),
        )

        entries = get_active_master_entries(db, models)
        scenarios = _build_scenarios(entries)
        routine_scenario = scenarios["routine"][0]
        assert routine_scenario["entry"].category_id == "C001"
        assert routine_scenario["entry"].auto_resolution_allowed is True
        assert routine_scenario["problem"]

        routine_id = _confirm_and_register(db, routine_scenario)
        db.expire_all()
        routine = (
            db.query(models.Grievance)
            .filter_by(grievance_id=routine_id)
            .one()
        )
        assert routine.data_origin == "SYNTHETIC_DEMO"
        assert routine.demo_scenario_key == "phase-h-routine-potholes-v2"
        assert routine.duplicate_detection_status == "NO_DUPLICATE_FOUND"
        assert routine.case_memory_status == "SKIPPED_SYNTHETIC_RETRIEVAL_UNAVAILABLE"
        assert routine.status == "Resolved"
        assert routine.policy_status == "APPROVED"
        assert routine.category_id == "C001"
        assert routine.sensitive is False
        assert routine.identity_hiding_required is False

        action = (
            db.query(models.ActionExecution)
            .filter_by(
                grievance_id=routine_id,
                action_name=SIMULATED_ROUTINE_ACTION_ID,
            )
            .one()
        )
        evidence = (
            db.query(models.AutoResolutionEvidence)
            .filter_by(grievance_id=routine_id)
            .one()
        )
        assert action.status == "SUCCESS"
        assert action.actor == "AI_SYSTEM"
        assert evidence.action_execution_id == action.id
        assert evidence.evidence_type == "SIMULATED_ACTION_RECEIPT"
        assert evidence.classification == "SIMULATED_DEMO"
        assert evidence.actor == "AI_SYSTEM"
        assert evidence.action_result["physical_work_performed"] is False
        assert evidence.receipt_reference.startswith("SIM-RES-")
        assert evidence.grievance_id == routine_id
        assert evidence.category_policy_source == "p14-temporary-synthetic-fixture"
        assert evidence.category_policy_version == "p14-fixture-v1"

        routine_history = (
            db.query(models.StatusHistory)
            .filter_by(grievance_pk=routine.id)
            .order_by(models.StatusHistory.id.asc())
            .all()
        )
        assert [row.new_status for row in routine_history][-3:] == [
            "Assigned",
            "In Progress",
            "Resolved",
        ]
        assert routine_history[-1].changed_by == "AI_SYSTEM"
        assert "SIMULATED_DEMO" in routine_history[-1].note
        assert routine.sla_status == "RESOLVED"
        completion_audit = db.query(models.AuditLog).filter_by(
            action="AI_AUTO_RESOLUTION_COMPLETED",
            entity_id=routine_id,
            performed_by="AI_SYSTEM",
            status="SUCCESS",
        ).one()
        assert evidence.receipt_reference in completion_audit.details
        notification = db.query(models.Notification).filter_by(
            grievance_id=routine_id
        ).one()
        assert notification.channel == "DEV_MOCK_ADAPTER"
        assert notification.delivery_status == "DELIVERED_DEV_MOCK"
        assert notification.payload["classification"] == "SIMULATED_DEMO"
        assert notification.payload["receipt_reference"] == evidence.receipt_reference
        assert "no physical repair" in notification.message.lower()

        routine_input = PolicyEvaluationInput(
            grievance_id=routine_id,
            original_complaint=routine.complaint_text,
            problem=routine_scenario["problem"],
            suggested_category=routine_scenario["entry"].subcategory,
            citizen_category=routine_scenario["entry"].subcategory,
            location=routine_scenario["location"],
            is_sensitive=False,
            citizen_confirmed=True,
            registration_timestamp=routine.created_at,
        )
        routine_directory = (
            db.query(models.DepartmentDirectoryEntry)
            .filter_by(department_id="D001", is_active=True)
            .one()
        )
        from policy_agent.schemas import DepartmentDirectoryPolicyEntry

        routine_decision = evaluate_policy(
            routine_input,
            entries,
            [
                DepartmentDirectoryPolicyEntry.model_validate(
                    routine_directory
                )
            ],
        )
        repeated = execute_simulated_auto_resolution(
            db,
            routine,
            models,
            policy_input=routine_input,
            decision=routine_decision,
            confirmation_consumed=True,
            duplicate_status="NO_DUPLICATE_FOUND",
            duplicate_candidate_count=0,
            synthetic=True,
            category_policy_source="p14-temporary-synthetic-fixture",
            category_policy_version="p14-fixture-v1",
        )
        assert repeated.status == "RESOLVED"
        assert repeated.idempotent_reuse is True
        assert repeated.receipt_reference == evidence.receipt_reference
        assert db.query(models.AutoResolutionEvidence).filter_by(
            grievance_id=routine_id
        ).count() == 1
        assert db.query(models.ActionExecution).filter_by(
            grievance_id=routine_id,
            action_name=SIMULATED_ROUTINE_ACTION_ID,
        ).count() == 1

        sensitive_scenario = scenarios["sensitive"][0]
        sensitive_scenario = {
            **sensitive_scenario,
            "problem": "An exposed electrical wire requires confidential review.",
            "is_sensitive": True,
        }
        sensitive_response = _register_confirmed_submission(
            db,
            sensitive_scenario,
            "phase-h-sensitive-hazard",
        )
        sensitive = (
            db.query(models.Grievance)
            .filter_by(grievance_id=sensitive_response.grievance_id)
            .one()
        )
        assert sensitive_response.category == "Confidential case under human review"
        assert sensitive.data_origin == "SYNTHETIC_DEMO"
        assert sensitive.sensitive is True
        assert sensitive.identity_hiding_required is True
        assert sensitive.status == "Under Review"
        assert sensitive.requires_human_review is True
        assert "sensitive" in sensitive.review_reason.lower()
        assert "identity" in sensitive.review_reason.lower()
        assert db.query(models.AutoResolutionEvidence).filter_by(
            grievance_id=sensitive.grievance_id
        ).count() == 0
        assert db.query(models.ActionExecution).filter_by(
            grievance_id=sensitive.grievance_id,
            action_name=SIMULATED_ROUTINE_ACTION_ID,
        ).count() == 0
        assert db.query(models.StatusHistory).filter_by(
            grievance_pk=sensitive.id,
            new_status="Resolved",
            changed_by="AI_SYSTEM",
        ).count() == 0
        assert db.query(models.AuditLog).filter_by(
            action="AI_POLICY_DECISION",
            entity_id=sensitive.grievance_id,
            performed_by="AI_SYSTEM",
        ).one()
        assert db.query(models.StatusHistory).filter_by(
            grievance_pk=sensitive.id,
            new_status="Under Review",
        ).one()

        officer = AuthenticatedPrincipal(
            user_id=901,
            username="p14-synthetic-officer",
            role=AuthRole.DEPARTMENT_OFFICER,
            department_id="D005",
        )
        with pytest.raises(HTTPException) as officer_error:
            get_authorized_grievance(db, sensitive.grievance_id, officer)
        assert officer_error.value.status_code == 404
        collector_summary = collector_review_response(sensitive).model_dump()
        assert collector_summary["grievance_id"] == sensitive.grievance_id
        assert collector_summary["status"] == "Under Review"
        assert "complaint_text" not in collector_summary
        assert "location" not in collector_summary
        assert "tracking_credential_hash" not in collector_summary

        water_entry = next(entry for entry in entries if entry.category_id == "C004")
        water_scenarios = [
            {
                "complaint_text": (
                    "Water supply stopped at the Ward 4 community hall; "
                    "the same fictional outage affects nearby residents."
                ),
                "problem": "Water supply interruption at Ward 4 community hall.",
                "location": "Ward 4, Community Hall",
            },
            {
                "complaint_text": (
                    "The Ward 4 community hall has no water supply; "
                    "this appears to be the same fictional outage."
                ),
                "problem": "Water supply interruption at Ward 4 community hall.",
                "location": "Ward 4, Community Hall",
            },
            {
                "complaint_text": (
                    "Water supply stopped at the Ward 9 community hall; "
                    "similar wording, but this is a separate fictional location."
                ),
                "problem": "Water supply interruption at Ward 9 community hall.",
                "location": "Ward 9, Community Hall",
            },
        ]
        water_keys = (
            "phase-h-duplicate-water-ward4-a-v1",
            "phase-h-duplicate-water-ward4-b-v1",
            "phase-h-duplicate-water-ward9-control-v1",
        )
        water_responses = []
        for scenario, scenario_key in zip(water_scenarios, water_keys):
            water_responses.append(
                _register_confirmed_submission(
                    db,
                    {
                        **scenario,
                        "entry": water_entry,
                        "is_sensitive": False,
                    },
                    scenario_key,
                )
            )
        water_a, water_b, water_ward9 = [
            db.query(models.Grievance)
            .filter_by(grievance_id=response.grievance_id)
            .one()
            for response in water_responses
        ]
        assert all(row.data_origin == "SYNTHETIC_DEMO" for row in (
            water_a,
            water_b,
            water_ward9,
        ))
        assert water_b.duplicate_detection_status == "POSSIBLE_DUPLICATE"
        candidate = (
            db.query(models.DuplicateCandidate)
            .filter_by(
                original_grievance_id=water_b.grievance_id,
                matched_grievance_id=water_a.grievance_id,
                review_status="POSSIBLE_DUPLICATE",
            )
            .one()
        )
        assert candidate.location_match_score == pytest.approx(1.0)
        assert db.query(models.IncidentGroup).count() == 0
        assert db.query(models.ComplaintIncidentRelation).count() == 0
        assert water_ward9.duplicate_detection_status == "NO_DUPLICATE_FOUND"
        assert db.query(models.DuplicateCandidate).filter(
            models.DuplicateCandidate.original_grievance_id
            == water_ward9.grievance_id
        ).count() == 0

        principal = AuthenticatedPrincipal(
            user_id=1,
            username="p14-synthetic-admin",
            role=AuthRole.ADMIN,
            department_id=None,
        )
        decision = duplicate_router.confirm_duplicate_candidate(
            candidate.id,
            duplicate_router.DuplicateDecisionRequest(
                reason="SIMULATED_DEMO: same fictional Ward 4 water interruption."
            ),
            principal=principal,
            db=db,
        )
        assert decision["candidate"]["review_status"] == CONFIRMED_RELATED_INCIDENT
        group_ids = set(decision["incident_group"]["grievance_ids"])
        assert group_ids == {water_a.grievance_id, water_b.grievance_id}
        assert water_ward9.grievance_id not in group_ids
        assert db.query(models.AuditLog).filter_by(
            action="DUPLICATE_RELATIONSHIP_CONFIRMED",
            entity_id=str(candidate.id),
            performed_by=principal.username,
            status="SUCCESS",
        ).one()
        assert db.query(models.ComplaintIncidentRelation).count() == 2
        assert water_a.status != "Resolved"
        assert water_b.status == "Under Review"
        assert water_ward9.status != "Resolved"

        expected_ids = {
            routine.grievance_id,
            sensitive.grievance_id,
            water_a.grievance_id,
            water_b.grievance_id,
            water_ward9.grievance_id,
        }
        grievances = db.query(models.Grievance).all()
        assert len(grievances) == len(expected_ids) == 5
        assert {row.grievance_id for row in grievances} == expected_ids
        assert len({row.tracking_credential_hash for row in grievances}) == 5
        assert {
            row.grievance_id
            for row in grievances
            if row.status == "Resolved"
        } == {routine.grievance_id}

        group = db.query(models.IncidentGroup).one()
        assert set(
            row.grievance_id
            for row in db.query(models.ComplaintIncidentRelation)
            .filter_by(incident_group_pk=group.id)
            .all()
        ) == {water_a.grievance_id, water_b.grievance_id}
        for grievance in grievances:
            history = db.query(models.StatusHistory).filter_by(
                grievance_pk=grievance.id
            ).all()
            assert history
            assert all(row.grievance_pk == grievance.id for row in history)
            assert db.query(models.AuditLog).filter_by(
                action="GRIEVANCE_CREATED",
                entity_id=grievance.grievance_id,
            ).one()
            assert db.query(models.AuditLog).filter_by(
                action="DEMO_SCENARIO_CREATED",
                entity_id=grievance.grievance_id,
            ).one()

        assert db.query(models.AutoResolutionEvidence).count() == 1
        assert db.query(models.DuplicateCandidate).filter_by(
            review_status=CONFIRMED_RELATED_INCIDENT
        ).count() == 1

        sensitive_session = observability.safe_session_id(
            "P14-phase-h-sensitive-hazard"
        )
        sensitive_trace_rows = (
            db.query(models.AIWorkflowTrace)
            .filter(models.AIWorkflowTrace.session_id == sensitive_session)
            .order_by(models.AIWorkflowTrace.id.asc())
            .all()
        )
        assert [row.workflow_type for row in sensitive_trace_rows] == [
            "intake",
            "citizen_confirmation",
            "grievance",
        ]
        assert len({row.trace_id for row in sensitive_trace_rows}) == 1
        intake_observation_names = {
            item["name"] for item in sensitive_trace_rows[0].observations_json
        }
        confirmation_observation_names = {
            item["name"] for item in sensitive_trace_rows[1].observations_json
        }
        assert "Citizen Clarification" in intake_observation_names
        assert "Citizen Confirmation" in confirmation_observation_names

        confirmation_root = next(
            call
            for call in tracing_client.calls
            if call["name"] == "JanSetu AI Citizen Confirmation"
            and call["metadata"].get("session_id") == sensitive_session
        )
        grievance_root = next(
            call
            for call in tracing_client.calls
            if call["name"] == "JanSetu AI Grievance Workflow"
            and call["metadata"].get("workflow_type") == "grievance"
            and call["metadata"].get("session_id") == sensitive_session
        )
        assert confirmation_root["trace_context"] == {
            "trace_id": sensitive_trace_rows[0].trace_id,
            "parent_span_id": sensitive_trace_rows[0].root_observation_id,
        }
        assert grievance_root["trace_context"] == {
            "trace_id": sensitive_trace_rows[1].trace_id,
            "parent_span_id": sensitive_trace_rows[1].root_observation_id,
        }

        routine_trace_rows = (
            db.query(models.AIWorkflowTrace)
            .filter(
                models.AIWorkflowTrace.grievance_id == routine_id,
                models.AIWorkflowTrace.workflow_type == "grievance",
            )
            .all()
        )
        assert len(routine_trace_rows) == 1

        routine_observations = routine_trace_rows[0].observations_json
        routine_observation_names = {
            item["name"] for item in routine_observations
        }
        assert {
            "Citizen Intake",
            "Case Memory Retrieval",
            "Policy Evaluation",
            "Jurisdiction Verification",
            "Department Routing",
            "Duplicate Detection",
            "Controlled Simulated Auto Resolution",
            "Controlled Auto-Resolution Eligibility",
            "Simulated Action Execution",
            "Resolution Evidence Validation",
            "Notification Dispatch",
        }.issubset(routine_observation_names)
        auto_resolution_metadata = next(
            item["metadata"]
            for item in routine_observations
            if item["name"] == "Controlled Simulated Auto Resolution"
        )
        assert auto_resolution_metadata["classification"] == "SIMULATED_DEMO"
        assert auto_resolution_metadata["eligibility"] == "ELIGIBLE"
        assert auto_resolution_metadata["actor"] == "AI_SYSTEM"
        assert auto_resolution_metadata["action_result"] == {
            "action_id": SIMULATED_ROUTINE_ACTION_ID,
            "result": "SIMULATED_COMPLETION",
            "physical_work_performed": False,
        }
        assert auto_resolution_metadata["notification_status"] == (
            "DEV_MOCK/SIMULATED_DEMO"
        )
        assert auto_resolution_metadata["idempotency_outcome"] == "CREATED"
        assert "SIMULATED_DEMO: " not in repr(routine_observations)

        sensitive_trace = sensitive_trace_rows[2]
        sensitive_observations = sensitive_trace.observations_json
        sensitive_rag = next(
            item
            for item in sensitive_observations
            if item["name"] == "Case Memory Retrieval"
        )
        assert sensitive_rag["metadata"]["retrieval_status"] == (
            "SKIPPED_SENSITIVE_OR_IDENTITY_PROTECTED"
        )
        assert any(
            item["name"] == "Human Review Decision"
            for item in sensitive_observations
        )
    finally:
        db.close()
        db_generator.close()
