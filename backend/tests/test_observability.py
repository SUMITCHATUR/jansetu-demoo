from contextlib import contextmanager
from pathlib import Path
import sys
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import chromadb
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_AI_AGENTS_DIR = _BACKEND_DIR.parent / "ai-agents"
for _path in (str(_BACKEND_DIR), str(_AI_AGENTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import models  # noqa: E402
import observability  # noqa: E402
from database import Base, get_db  # noqa: E402
from intake_agent.graph import IntakeAgentService  # noqa: E402
from intake_agent.schemas import AIIntakeRequest, GeminiIntakeExtraction  # noqa: E402
from observability_router import router as observability_router  # noqa: E402
from conftest import authorize_test_admin  # noqa: E402
from observability import observation, workflow_trace  # noqa: E402


class FakeSpan:
    def __init__(self, fail_updates=False, fail_close=False):
        self.updates = []
        self.fail_updates = fail_updates
        self.fail_close = fail_close

    def update(self, **kwargs):
        if self.fail_updates:
            raise RuntimeError("export failure")
        self.updates.append(kwargs)


class FakeScope:
    def __init__(self, span, fail_close=False):
        self.span = span
        self.fail_close = fail_close
        self.exit_args = None

    def __enter__(self):
        return self.span

    def __exit__(self, exc_type, exc, tb):
        self.exit_args = (exc_type, exc, tb)
        if self.fail_close:
            raise RuntimeError("export close failure")
        return False


class FakeClient:
    def __init__(self, fail_updates=False, fail_close=False):
        self.calls = []
        self.spans = []
        self._span_count = 0
        self.fail_updates = fail_updates
        self.fail_close = fail_close

    def start_as_current_observation(self, **kwargs):
        self.calls.append(kwargs)
        self._span_count += 1
        span = FakeSpan(self.fail_updates, self.fail_close)
        self.spans.append(span)
        return FakeScope(span, self.fail_close)

    def get_current_trace_id(self):
        return "trace-safe-001"

    def get_current_observation_id(self):
        return f"span-{self._span_count}"

    def auth_check(self):
        return True

    def get_trace_url(self, trace_id):
        return f"https://langfuse.example/project/traces/{trace_id}"

    def flush(self):
        return None

    def shutdown(self):
        return None


def _fake_attributes(**_kwargs):
    @contextmanager
    def scope():
        yield

    return scope()


def _make_db(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'observability.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    return engine, factory


def _fixture_extractor(_transcript):
    return GeminiIntakeExtraction(
        detected_language="English",
        original_complaint="Synthetic complaint about a road pothole near Ward 4.",
        problem="Road pothole",
        duration="2 days",
        location="Ward 4",
        suggested_category="Road Damage",
        is_sensitive=False,
        missing_fields=[],
        requires_clarification=False,
        question=None,
        assistant_response="Please confirm this synthetic complaint.",
        complaint_summary="Road pothole near Ward 4 for two days.",
    )


def _set_fake_client(monkeypatch, client):
    monkeypatch.setattr(observability, "_CLIENT", client)
    monkeypatch.setattr(observability, "_configured_values", lambda: ("secret", "public", "https://langfuse.example"))
    monkeypatch.setattr(observability, "propagate_attributes", _fake_attributes)


def test_missing_configuration_is_explicit_and_never_initializes_client(monkeypatch):
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_BASE_URL", raising=False)
    monkeypatch.setattr(observability, "_CLIENT", None)

    assert observability.get_langfuse_client() is None
    assert observability.connection_status() == ("LANGFUSE_NOT_CONFIGURED", None)


def test_missing_langfuse_sdk_keeps_workflow_tracing_optional(monkeypatch):
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "configured-secret")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "configured-public")
    monkeypatch.setenv("LANGFUSE_BASE_URL", "https://langfuse.example")
    monkeypatch.setattr(observability, "_CLIENT", None)
    monkeypatch.setattr(observability, "get_client", None)
    monkeypatch.setattr(observability, "propagate_attributes", None)

    with workflow_trace(
        workflow_type="grievance",
        trace_name="JanSetu AI Grievance Workflow",
    ) as run:
        with observation("Policy Evaluation") as span:
            span.update(metadata={"policy_decision": "APPROVED"})

    assert observability.get_langfuse_client() is None
    assert run.status == "SUCCESS"
    assert run.trace_id is None
    assert [item["name"] for item in run.observations] == [
        "JanSetu AI Grievance Workflow",
        "Policy Evaluation",
    ]


def test_langfuse_client_initializes_with_server_configuration(monkeypatch):
    client = FakeClient()
    calls = []
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "server-secret")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "server-public")
    monkeypatch.setenv("LANGFUSE_BASE_URL", "https://langfuse.example")
    monkeypatch.setattr(observability, "_CLIENT", None)

    def fake_get_client(*, public_key=None):
        calls.append(public_key)
        return client

    monkeypatch.setattr(observability, "get_client", fake_get_client)
    assert observability.get_langfuse_client() is client
    assert calls == ["server-public"]


def test_safe_trace_creation_and_correlated_intake_generation(monkeypatch):
    client = FakeClient()
    _set_fake_client(monkeypatch, client)
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "unit-test-secret")
    service = IntakeAgentService(
        extractor=_fixture_extractor,
        model_name="synthetic-gemini-fixture",
    )

    with workflow_trace(
        workflow_type="intake",
        trace_name="JanSetu AI Grievance Workflow",
        session_id="citizen@example.com",
        synthetic=True,
    ) as run:
        service.run(
            AIIntakeRequest(
                message="Synthetic complaint text that must not be traced, citizen@example.com",
                session_id="citizen@example.com",
            )
        )

    assert run.trace_id == "trace-safe-001"
    assert run.session_id.startswith("SESSION-")
    assert len(run.observations) == 3
    assert run.observations[0]["name"] == "JanSetu AI Grievance Workflow"
    assert run.observations[1]["name"] == "Gemini Inference"
    clarification = run.observations[2]
    assert clarification["name"] == "Citizen Clarification"
    assert clarification["metadata"]["requires_clarification"] is False
    serialized = repr(client.calls)
    assert "Synthetic complaint text" not in serialized
    assert "citizen@example.com" not in serialized
    assert "input" not in client.calls[0]
    assert client.calls[0]["metadata"]["synthetic"] is True
    assert client.calls[1]["metadata"]["provider_call"] is False


def test_gemini_generation_observation_records_safe_provider_metrics(monkeypatch):
    from intake_agent.gemini_client import GeminiCallMetrics
    import intake_agent.graph as intake_graph

    fake_client = FakeClient()
    _set_fake_client(monkeypatch, fake_client)
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "unit-test-secret")

    class FakeGeminiClient:
        model = "gemini-test-model"
        last_attempt_count = 2
        last_status_code = None
        last_error_code = None

        def extract_with_metrics(self, transcript):
            assert transcript == "private synthetic transcript"
            return _fixture_extractor(transcript), GeminiCallMetrics(
                model=self.model,
                mode="stream",
                utc_timestamp="2026-01-01T00:00:00+00:00",
                attempt=2,
                total_ms=321.5,
                ttft_ms=112.0,
                usage_metadata={
                    "prompt_token_count": 32,
                    "candidates_token_count": 45,
                    "total_token_count": 77,
                },
            )

    monkeypatch.setattr(intake_graph, "GeminiIntakeClient", FakeGeminiClient)
    service = IntakeAgentService(model_name="gemini-test-model")
    with workflow_trace(
        workflow_type="intake",
        trace_name="JanSetu AI Grievance Workflow",
        session_id="INTAKE-ABCDEF12",
    ) as run:
        service._extract_with_gemini(
            {"prompt_transcript": "private synthetic transcript"}
        )

    assert run.observations[1]["name"] == "Gemini Inference"
    assert "private synthetic transcript" not in repr(fake_client.calls)
    generation_call = fake_client.calls[1]
    assert generation_call["as_type"] == "generation"
    updates = fake_client.spans[1].updates
    metadata = updates[0]["metadata"]
    assert metadata["retry_count"] == 1
    assert metadata["ttft_ms"] == 112.0
    assert metadata["total_latency_ms"] == 321.5
    assert updates[0]["usage_details"] == {"input": 32, "output": 45, "total": 77}


def test_sensitive_content_is_excluded_and_common_pii_is_masked(monkeypatch):
    client = FakeClient()
    _set_fake_client(monkeypatch, client)
    secret = "Contact citizen@example.com or 9876543210; PAN ABCDE1234F; Aadhaar 1234 5678 9012."
    with workflow_trace(
        workflow_type="grievance",
        trace_name="JanSetu AI Grievance Workflow",
        grievance_id="GRV-TEST-001",
        synthetic=False,
    ):
        with observation(
            "Policy Evaluation",
            metadata={
                "is_sensitive": True,
                "complaint_text": secret,
                "model_name": secret,
            },
        ):
            pass

    traced = repr(client.calls)
    assert "complaint_text" not in traced
    assert "citizen@example.com" not in traced
    assert "9876543210" not in traced
    assert "ABCDE1234F" not in traced
    assert "1234 5678 9012" not in traced
    masked = observability.redact_pii(secret)
    assert "citizen@example.com" not in masked
    assert "[REDACTED_EMAIL]" in masked
    assert "[REDACTED_PAN]" in masked
    assert "[REDACTED_AADHAAR]" in masked


def test_trace_export_errors_are_isolated_from_application_work(monkeypatch):
    client = FakeClient(fail_updates=True, fail_close=True)
    _set_fake_client(monkeypatch, client)

    with workflow_trace(
        workflow_type="grievance",
        trace_name="JanSetu AI Grievance Workflow",
    ) as run:
        with observation("Action Agent Execution") as span:
            span.update(metadata={"tool_status": "SUCCESS"})

    assert run.status == "SUCCESS"
    assert run.trace_id == "trace-safe-001"


def test_exception_trace_contains_only_safe_error_code(monkeypatch):
    client = FakeClient()
    _set_fake_client(monkeypatch, client)
    secret_message = "Provider failed for citizen@example.com: 9876543210"

    with pytest.raises(RuntimeError, match="Provider failed"):
        with workflow_trace(
            workflow_type="grievance",
            trace_name="JanSetu AI Grievance Workflow",
        ):
            with observation("Policy Evaluation"):
                raise RuntimeError(secret_message)

    serialized = repr(client.calls + [span.updates for span in client.spans])
    assert "citizen@example.com" not in serialized
    assert "9876543210" not in serialized
    assert secret_message not in serialized
    assert client.spans[-1].updates[0]["status_message"] == "RUNTIMEERROR"


def test_trace_reference_persistence_and_intake_parent_correlation(tmp_path, monkeypatch):
    engine, factory = _make_db(tmp_path)
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "unit-test-secret")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "unit-test-public")
    monkeypatch.setenv("LANGFUSE_BASE_URL", "https://langfuse.example")
    try:
        with factory() as db:
            intake_run = observability.WorkflowTraceRun(
                workflow_type="intake",
                trace_name="JanSetu AI Grievance Workflow",
                session_id=observability.safe_session_id("INTAKE-ABCDEF12"),
                trace_id="trace-safe-002",
                root_observation_id="span-intake",
            )
            intake_run.finish("SUCCESS")
            observability.persist_trace_run(db, models, intake_run)
            db.commit()
            parent = observability.parent_trace_context(
                db, models, "INTAKE-ABCDEF12"
            )
            assert parent == {
                "trace_id": "trace-safe-002",
                "parent_span_id": "span-intake",
            }
            stored = db.query(models.AIWorkflowTrace).one()
            assert stored.workflow_type == "intake"
            assert stored.export_status == "QUEUED"
    finally:
        engine.dispose()


def test_admin_observability_requires_key_and_demo_uses_only_synthetic_data(
    tmp_path, monkeypatch
):
    engine, factory = _make_db(tmp_path)
    monkeypatch.setenv("ADMIN_API_KEY", "test-observability-key")
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_BASE_URL", raising=False)
    monkeypatch.setattr(observability, "_CLIENT", None)

    def reject_persistent_client(*_args, **_kwargs):
        raise AssertionError("The isolated observability demo must not open persistent Chroma.")

    monkeypatch.setattr(chromadb, "PersistentClient", reject_persistent_client)
    test_app = FastAPI()
    test_app.include_router(observability_router)

    def override_db():
        with factory() as db:
            yield db

    test_app.dependency_overrides[get_db] = override_db
    client = TestClient(test_app)
    try:
        auth_headers = authorize_test_admin(client, factory)
        assert client.get(
            "/admin/observability/status",
            headers={
                "X-Admin-Key": "test-observability-key",
                "Authorization": "",
            },
        ).status_code == 401
        headers = auth_headers
        status = client.get("/admin/observability/status", headers=headers)
        assert status.status_code == 200
        assert status.json()["status"] == "LANGFUSE_NOT_CONFIGURED"
        assert status.json()["total_traced_workflows"] is None

        # This test verifies behavior without Langfuse.
        # Prevent external SDK configuration from affecting this isolated test.
        monkeypatch.setattr(observability, "get_langfuse_client", lambda: None)

        demo = client.post("/admin/observability/demo", headers=headers)
        assert demo.status_code == 200, demo.text
        body = demo.json()
        assert body["synthetic"] is True
        assert body["database_result"] == "SYNTHETIC_IN_MEMORY_ONLY"
        assert body["trace_id"] is None
        assert body["workflow_status"] == "SUCCESS"
        assert {item["name"] for item in body["observations"]} >= {
            "Gemini Inference",
            "Case Memory Retrieval",
            "Policy Evaluation",
            "Duplicate Detection",
            "Human Review Routing",
            "Action Agent Execution",
            "SLA Evaluation",
        }
        case_memory = next(
            item
            for item in body["observations"]
            if item["name"] == "Case Memory Retrieval"
        )
        assert case_memory["metadata"]["retrieval_status"] == "RETRIEVED"
        assert case_memory["metadata"]["record_count"] == 3
        assert len(case_memory["metadata"]["source_references"]) == 3
        assert all(
            ref.startswith("SYNTH-HIST-")
            for ref in case_memory["metadata"]["source_references"]
        )
        assert len(case_memory["metadata"]["similarity_scores"]) == 3
        assert "Synthetic demonstration" not in repr(body["observations"])
        assert client.get("/admin/observability/traces", headers=headers).json()["traces"] == []
    finally:
        client.close()
        engine.dispose()


def test_synthetic_demo_observations_include_structured_outputs(
    tmp_path, monkeypatch
):
    engine, factory = _make_db(tmp_path)
    monkeypatch.setenv("ADMIN_API_KEY", "test-observability-key")
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_BASE_URL", raising=False)
    monkeypatch.setattr(observability, "_CLIENT", None)

    def reject_persistent_client(*_args, **_kwargs):
        raise AssertionError("The isolated observability demo must not open persistent Chroma.")

    monkeypatch.setattr(chromadb, "PersistentClient", reject_persistent_client)
    test_app = FastAPI()
    test_app.include_router(observability_router)

    def override_db():
        with factory() as db:
            yield db

    test_app.dependency_overrides[get_db] = override_db
    client = TestClient(test_app)
    try:
        headers = authorize_test_admin(client, factory)
        demo = client.post("/admin/observability/demo", headers=headers)
        assert demo.status_code == 200, demo.text
        observations = demo.json()["observations"]
        by_name = {item["name"]: item for item in observations}

        case_memory = by_name["Case Memory Retrieval"]
        assert case_memory["output"]["retrieval_status"] == "RETRIEVED"
        assert case_memory["output"]["history_status"] == "RETRIEVED"
        assert case_memory["output"]["record_count"] == 3
        assert case_memory["output"]["match_count"] == 3
        assert len(case_memory["output"]["source_references"]) == 3
        assert len(case_memory["output"]["similarity_scores"]) == 3
        assert case_memory["metadata"]["synthetic"] is True
        assert case_memory["metadata"]["embedding_model"]
        assert len(case_memory["metadata"]["resolution_summaries"]) == 3

        langgraph = by_name["LangGraph Workflow"]
        assert langgraph["output"]["workflow_status"] == "COMPLETED"
        assert langgraph["output"]["policy_decision"] == "APPROVED"
        assert "next_stage" in langgraph["output"]
        assert "duplicate_detection_status" in langgraph["output"]

        sla = by_name["SLA Evaluation"]
        assert sla["output"]["sla_status"] == "ON_TRACK"
        assert sla["output"]["deadline_status"] in {"SET", "UNSET"}

        assert "Synthetic demonstration" not in repr(observations)
    finally:
        client.close()
        engine.dispose()


def test_synthetic_retrieval_skips_chroma_even_in_judging_mode(monkeypatch):
    from types import SimpleNamespace

    from policy_agent.schemas import PolicyEvaluationInput
    from policy_agent.workflow import ConfirmedGrievanceWorkflow

    def reject_persistent_client(*_args, **_kwargs):
        raise AssertionError("Synthetic isolated retrieval must not open persistent Chroma.")

    monkeypatch.setattr(chromadb, "PersistentClient", reject_persistent_client)
    monkeypatch.setattr(observability, "get_langfuse_client", lambda: None)
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    grievance = SimpleNamespace(case_memory_status=None)
    result = ConfirmedGrievanceWorkflow()._case_memory_node(
        {
            "policy_input": PolicyEvaluationInput(
                grievance_id="SYNTHETIC-OBSERVABILITY-ONLY",
                original_complaint="Synthetic isolated test complaint.",
                suggested_category="Road Damage",
                location="Ward 4",
                is_sensitive=False,
                citizen_confirmed=True,
            ),
            "master_entries": [],
            "db": None,
            "grievance": grievance,
            "models_module": None,
            "synthetic": True,
            "retrieval_provider": None,
        }
    )
    assert result["case_memory_status"] == (
        "SKIPPED_SYNTHETIC_RETRIEVAL_UNAVAILABLE"
    )
    assert grievance.case_memory_status == result["case_memory_status"]


def test_real_langfuse_sdk_init_enables_tracing_and_supports_host_fallback(monkeypatch):
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-1234567890abcdef1234567890")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-1234567890abcdef1234567890")
    monkeypatch.delenv("LANGFUSE_BASE_URL", raising=False)
    monkeypatch.setenv("LANGFUSE_HOST", "https://cloud.langfuse.com")
    monkeypatch.setenv("LANGFUSE_TRACING_ENVIRONMENT", "judging")
    monkeypatch.setattr(observability, "_CLIENT", None)

    client = observability.get_langfuse_client()
    assert client is not None
    assert getattr(client, "_tracing_enabled", True) is True
    # Offline/fake key auth_check returns OBSERVABILITY_UNAVAILABLE rather than throwing
    assert observability.connection_status()[0] in {"OBSERVABILITY_UNAVAILABLE", "CONNECTED"}
    monkeypatch.setattr(client, "auth_check", lambda: True)
    assert observability.connection_status() == ("CONNECTED", client)
    assert observability.tracing_environment() == "judging"
    assert observability._configured_values() == (
        "sk-lf-1234567890abcdef1234567890",
        "pk-lf-1234567890abcdef1234567890",
        "https://cloud.langfuse.com",
    )

    try:
        if hasattr(client, "shutdown"):
            client.shutdown()
    except Exception:
        pass
    monkeypatch.setattr(observability, "_CLIENT", None)


def test_redact_pii_masks_credentials_tokens_and_personal_identifiers():
    raw = (
        "Citizen Ramesh Kumar phone +91 98765 43210 alt 98765-43210 email ramesh@example.org "
        "PAN ABCDE1234F Aadhaar 1234 5678 9012 "
        "Authorization: Bearer synthetic-test-token-not-real-00000000000000000000 "
        "sk-lf-abc1234567890 pk-lf-xyz1234567890 AIzaSyTestFixtureNotARealKey000000000000000000 "
        "tracking_credential=TRK-9911 password=MySecret99 confirmation_token=tok_abc123"
    )
    redacted = observability.redact_pii(raw)

    for forbidden in (
        "98765 43210",
        "98765-43210",
        "ramesh@example.org",
        "ABCDE1234F",
        "1234 5678 9012",
        "eyJhbGciOiJIUzI1NiJ9",
        "sk-lf-abc1234567890",
        "pk-lf-xyz1234567890",
        "AIzaSyTestFixtureNotARealKey000000000000000000",
        "TRK-9911",
        "MySecret99",
        "tok_abc123",
    ):
        assert forbidden not in redacted


def test_observation_handle_captures_metadata_output_error_and_blocks_private_payloads(monkeypatch):
    class _FakeSpan:
        def __init__(self, name):
            self.name = name
            self.updates = []
            self.id = "obs-1"

        def update(self, **kwargs):
            self.updates.append(kwargs)

    class _FakeCtx:
        def __init__(self, span):
            self._span = span

        def __enter__(self):
            return self._span

        def __exit__(self, exc_type, exc, tb):
            return False

    class _FakeClient:
        def __init__(self):
            self.public_called = False
            self.flushed = False
            self.spans = []

        def start_as_current_observation(self, **kwargs):
            span = _FakeSpan(kwargs.get("name"))
            self.spans.append(span)
            return _FakeCtx(span)

        def get_current_trace_id(self):
            return "trace-phase-k-001"

        def get_current_observation_id(self):
            return "obs-root-001"

        def get_trace_url(self, *, trace_id):
            return f"https://cloud.langfuse.com/project/demo/traces/{trace_id}"

        def set_current_trace_as_public(self, *args, **kwargs):
            self.public_called = True

        def flush(self):
            self.flushed = True

    fake = _FakeClient()
    _set_fake_client(monkeypatch, fake)

    with observability.workflow_trace(
        workflow_type="grievance_evaluation",
        trace_name="grievance_evaluation",
        grievance_id="GRV-OBS-TEST-1",
    ) as run:
        ctx = observability.active_trace_context()
        assert ctx["trace_id"] == "trace-phase-k-001"
        assert ctx["workflow_execution_id"] == run.workflow_execution_id
        with observability.observation(
            "Policy Evaluation",
            as_type="agent",
            model="gemini-2.5-flash",
            metadata={"actor": "AI_SYSTEM", "description": "private citizen text", "image_bytes": "binary"},
        ) as obs:
            obs.update(
                metadata={
                    "decision_status": "APPROVED",
                    "category_id": "EVAL-CAT-WATER-001",
                    "validated_category": "Water Supply",
                    "subcategory": "Water Supply Interruption",
                    "department_id": "EVAL-DEPT-WATER",
                    "department_assigned": "Water Supply Evaluation Desk",
                    "sla_days": 3,
                    "audit_event_reference": [101],
                    "thought": "never log reasoning",
                    "attachment": "secret-attachment.jpg",
                },
                output={"tool_status": "EXECUTED", "outcome": "ramesh@example.org 9876543210", "summary": "drop me"},
                usage_details={"input": 120, "output": 45, "total": 165},
                error_code="NONE",
            )

    assert fake.public_called is False
    assert observability.flush_pending_traces() is True
    assert fake.flushed is True
    assert run.trace_id == "trace-phase-k-001"
    # Root observation + Policy Evaluation
    captured = next(item for item in run.observations if item["name"] == "Policy Evaluation")
    assert captured["model"] == "gemini-2.5-flash"
    assert captured["started_at"] is not None
    assert captured["ended_at"] is not None
    assert captured["duration_ms"] is not None
    assert captured["status"] == "SUCCESS"
    assert captured["error_code"] == "NONE"
    assert captured["usage_details"] == {"input": 120, "output": 45, "total": 165}
    meta = captured["metadata"]
    assert meta["actor"] == "AI_SYSTEM"
    assert meta["decision_status"] == "APPROVED"
    assert meta["department_assigned"] == "Water Supply Evaluation Desk"
    assert meta["sla_days"] == 3
    assert meta["audit_event_reference"] == [101]
    assert "description" not in meta
    assert "image_bytes" not in meta
    assert "thought" not in meta
    assert "attachment" not in meta
    assert captured["output"]["tool_status"] == "EXECUTED"
    assert "summary" not in captured["output"]
    assert "ramesh@example.org" not in repr(captured["output"])
    assert "9876543210" not in repr(captured["output"])


def test_auto_resolution_metadata_is_synthetic_only_and_strictly_allowlisted(monkeypatch):
    fake = FakeClient()
    _set_fake_client(monkeypatch, fake)

    allowed = {
        "actor": "AI_SYSTEM",
        "classification": "SIMULATED_DEMO",
        "eligibility": "ELIGIBLE",
        "reason_codes": ["ALL_SIMULATED_DEMO_GATES_PASSED", "citizen@example.com"],
        "evidence_id": 42,
        "receipt_reference": "SIM-RES-0123456789abcdef0123",
        "action_result": {
            "action_id": "demo.routine-resolution.v1",
            "result": "SIMULATED_COMPLETION",
            "physical_work_performed": False,
        },
        "category_policy_version": "fixture-v1",
        "idempotency_outcome": "CREATED",
        "citizen_name": "Private Citizen",
        "narrative": "Private complaint text",
    }
    with observability.workflow_trace(
        workflow_type="grievance",
        trace_name="Synthetic grievance",
        synthetic=True,
    ) as run:
        with observability.observation(
            "Controlled Simulated Auto Resolution",
            controlled_auto_resolution=True,
        ) as span:
            span.update(metadata=allowed)

    captured = next(
        item
        for item in run.observations
        if item["name"] == "Controlled Simulated Auto Resolution"
    )
    metadata = captured["metadata"]
    assert metadata["actor"] == "AI_SYSTEM"
    assert metadata["classification"] == "SIMULATED_DEMO"
    assert metadata["eligibility"] == "ELIGIBLE"
    assert metadata["reason_codes"] == ["ALL_SIMULATED_DEMO_GATES_PASSED"]
    assert metadata["evidence_id"] == 42
    assert metadata["receipt_reference"] == "SIM-RES-0123456789abcdef0123"
    assert metadata["action_result"]["physical_work_performed"] is False
    assert metadata["category_policy_version"] == "fixture-v1"
    assert metadata["idempotency_outcome"] == "CREATED"
    assert "citizen_name" not in metadata
    assert "narrative" not in metadata

    with observability.workflow_trace(
        workflow_type="grievance",
        trace_name="Synthetic grievance with rejected metadata",
        synthetic=True,
    ) as rejected_run:
        with observability.observation(
            "Controlled Simulated Auto Resolution",
            controlled_auto_resolution=True,
        ) as span:
            span.update(
                metadata={
                    "actor": "HUMAN:Officer",
                    "classification": "REAL_SERVICE",
                    "eligibility": {"result": "ELIGIBLE"},
                    "reason_codes": ["SAFE_CODE", "private@example.com"],
                    "evidence_id": True,
                    "receipt_reference": "TRK-private",
                    "action_result": {
                        "action_id": "demo.routine-resolution.v1",
                        "result": "SIMULATED_COMPLETION",
                        "physical_work_performed": False,
                        "narrative": "Private text",
                    },
                    "category_policy_version": "v1 private narrative",
                    "idempotency_outcome": ["CREATED"],
                }
            )
    rejected_metadata = next(
        item
        for item in rejected_run.observations
        if item["name"] == "Controlled Simulated Auto Resolution"
    )["metadata"]
    assert rejected_metadata == {"reason_codes": ["SAFE_CODE"]}

    with observability.workflow_trace(
        workflow_type="grievance",
        trace_name="Non-synthetic grievance",
        synthetic=False,
    ) as non_synthetic_run:
        with observability.observation(
            "Controlled Simulated Auto Resolution",
            controlled_auto_resolution=True,
        ) as span:
            span.update(metadata=allowed)
    non_synthetic_metadata = next(
        item
        for item in non_synthetic_run.observations
        if item["name"] == "Controlled Simulated Auto Resolution"
    )["metadata"]
    assert not {
        "classification",
        "eligibility",
        "reason_codes",
        "evidence_id",
        "receipt_reference",
        "action_result",
        "category_policy_version",
        "idempotency_outcome",
    }.intersection(non_synthetic_metadata)


def _normalize_action_result_readback(metadata):
    allowed_fields = {
        "action_id",
        "result",
        "physical_work_performed",
    }
    if not isinstance(metadata, dict):
        return {}

    action_result = metadata.get("action_result")
    if not isinstance(action_result, dict):
        action_result = {
            field: metadata[f"action_result.{field}"]
            for field in allowed_fields
            if f"action_result.{field}" in metadata
        }

    return {
        field: action_result[field]
        for field in allowed_fields
        if field in action_result
    }


@pytest.mark.parametrize(
    ("parent_representation", "child_representation"),
    [("nested", "dotted"), ("dotted", "nested")],
)
def test_langfuse_observation_readback_handles_nested_and_dotted_action_result(
    parent_representation,
    child_representation,
):
    trace_id = "trace-readback-synthetic"
    expected_action_result = {
        "action_id": "demo.routine-resolution.v1",
        "result": "SIMULATED_COMPLETION",
        "physical_work_performed": False,
    }

    def make_metadata(representation):
        if representation == "nested":
            action_result = {
                **expected_action_result,
                "citizen_name": "Synthetic Private Citizen",
                "narrative": "Synthetic private complaint text",
            }
            return {
                "action_result": action_result,
                "narrative": "Synthetic private complaint text",
            }
        return {
            **{
                f"action_result.{field}": value
                for field, value in expected_action_result.items()
            },
            "action_result.citizen_name": "Synthetic Private Citizen",
            "action_result.narrative": "Synthetic private complaint text",
            "narrative": "Synthetic private complaint text",
        }

    parent = SimpleNamespace(
        trace_id=trace_id,
        id="observation-parent",
        parent_observation_id=None,
        name="Controlled Simulated Auto Resolution",
        metadata=make_metadata(parent_representation),
    )
    child = SimpleNamespace(
        trace_id=trace_id,
        id="observation-child",
        parent_observation_id=parent.id,
        name="Simulated Action Execution",
        metadata=make_metadata(child_representation),
    )

    class MockObservationsAPI:
        def __init__(self):
            self.calls = []

        def get_many(self, **kwargs):
            self.calls.append(kwargs)
            return SimpleNamespace(data=[parent, child])

    observations_api = MockObservationsAPI()
    mock_client = SimpleNamespace(
        api=SimpleNamespace(observations=observations_api)
    )
    response = mock_client.api.observations.get_many(
        trace_id=trace_id,
        fields="core,basic,metadata,trace_context",
        expand_metadata="action_result",
    )

    assert observations_api.calls == [
        {
            "trace_id": trace_id,
            "fields": "core,basic,metadata,trace_context",
            "expand_metadata": "action_result",
        }
    ]
    assert "input" not in observations_api.calls[0]["fields"].split(",")
    assert "output" not in observations_api.calls[0]["fields"].split(",")
    assert [item.name for item in response.data] == [
        "Controlled Simulated Auto Resolution",
        "Simulated Action Execution",
    ]
    assert parent.trace_id == child.trace_id == trace_id
    assert child.parent_observation_id == parent.id

    for item in response.data:
        action_result = _normalize_action_result_readback(item.metadata)
        assert action_result == expected_action_result
        assert isinstance(action_result["action_id"], str)
        assert isinstance(action_result["result"], str)
        assert type(action_result["physical_work_performed"]) is bool
        assert action_result["physical_work_performed"] is False
        assert "citizen_name" not in action_result
        assert "narrative" not in action_result


def test_trace_flush_state_is_not_remote_verification(tmp_path, monkeypatch):
    engine, factory = _make_db(tmp_path)
    successful_client = FakeClient()
    _set_fake_client(monkeypatch, successful_client)

    class FailedFlushClient(FakeClient):
        def flush(self):
            raise RuntimeError("offline fake failure")

    try:
        with factory() as db:
            run = observability.WorkflowTraceRun(
                workflow_type="grievance",
                trace_name="Synthetic grievance",
                trace_id="trace-flush-success",
                synthetic=True,
            )
            run.finish("SUCCESS")
            row = observability.persist_trace_run(db, models, run)
            db.commit()
            assert row.export_status == observability.TRACE_EXPORT_QUEUED

            assert observability.flush_pending_traces(
                db,
                models,
                workflow_execution_id=run.workflow_execution_id,
            )
            db.commit()
            db.refresh(row)
            assert (
                row.export_status
                == observability.TRACE_EXPORT_FLUSH_ATTEMPTED
            )
            assert row.export_status != observability.TRACE_EXPORT_REMOTE_VERIFIED
            with pytest.raises(ValueError):
                observability._mark_trace_export_status(
                    db,
                    models,
                    {run.workflow_execution_id},
                    observability.TRACE_EXPORT_REMOTE_VERIFIED,
                )

            failed_run = observability.WorkflowTraceRun(
                workflow_type="grievance",
                trace_name="Synthetic grievance",
                trace_id="trace-flush-failed",
                synthetic=True,
            )
            failed_run.finish("SUCCESS")
            failed_row = observability.persist_trace_run(db, models, failed_run)
            db.commit()
            _set_fake_client(monkeypatch, FailedFlushClient())
            assert not observability.flush_pending_traces(
                db,
                models,
                workflow_execution_id=failed_run.workflow_execution_id,
            )
            db.commit()
            db.refresh(failed_row)
            assert failed_row.export_status == observability.TRACE_EXPORT_FAILED
    finally:
        engine.dispose()


def test_audit_correlation_and_human_status_update_trace(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    import json
    import auth
    import main

    engine, factory = _make_db(tmp_path)

    def _override_get_db():
        with factory() as db:
            yield db

    main.app.dependency_overrides[get_db] = _override_get_db
    monkeypatch.setattr(observability, "get_langfuse_client", lambda: None)

    try:
        from action_agent.executor import import_department_directory
        from judging_policy_setup import (
            EVALUATION_CATEGORY_ID,
            EVALUATION_DEPARTMENT_ID,
            EVALUATION_LOCATION,
            build_category_master_import_request,
            build_directory_import_request,
        )
        from policy_agent.importer import import_category_master

        with factory() as db:
            import_category_master(db, build_category_master_import_request("admin.obs"), models)
            import_department_directory(db, build_directory_import_request("admin.obs"), models)
            admin = auth.create_auth_user(
                db,
                username="admin.obs",
                password="AdminPassword2026!",
                role=auth.AuthRole.ADMIN,
            )
            officer = auth.create_auth_user(
                db,
                username="officer.water",
                password="OfficerPassword2026!",
                role=auth.AuthRole.DEPARTMENT_OFFICER,
                department_id=EVALUATION_DEPARTMENT_ID,
            )
            db.add(admin)
            db.add(officer)
            db.add(
                models.Grievance(
                    grievance_id="GRV-OBS-CORR-1",
                    complaint_text="No drinking water for five days; Ramesh Kumar 9876543210.",
                    location=EVALUATION_LOCATION,
                    category="Water Supply",
                    category_id=EVALUATION_CATEGORY_ID,
                    department="Water Supply Evaluation Desk",
                    department_id=EVALUATION_DEPARTMENT_ID,
                    status="Assigned",
                    policy_status="APPROVED",
                    requires_human_review=False,
                    sensitive=False,
                    identity_hiding_required=False,
                )
            )
            ai_audit = models.AuditLog(
                entity_type="Grievance",
                entity_id="GRV-OBS-CORR-1",
                performed_by="AI_SYSTEM",
                action="AI_POLICY_DECISION",
                details=json.dumps(
                    {
                        "policy_status": "APPROVED",
                        "trace_id": "trace-corr-001",
                        "workflow_execution_id": "exec-corr-001",
                    }
                ),
            )
            db.add(ai_audit)
            db.flush()
            db.add(
                models.AIWorkflowTrace(
                    grievance_id="GRV-OBS-CORR-1",
                    trace_id="trace-corr-001",
                    workflow_execution_id="exec-corr-001",
                    workflow_type="grievance_evaluation",
                    workflow_status="SUCCESS",
                    started_at=datetime.now(timezone.utc),
                    observations_json=[
                        {
                            "name": "Policy Evaluation",
                            "as_type": "agent",
                            "started_at": "2026-12-13T10:00:00+00:00",
                            "ended_at": "2026-12-13T10:00:01+00:00",
                            "status": "SUCCESS",
                            "metadata": {
                                "actor": "AI_SYSTEM",
                                "decision_status": "APPROVED",
                                "audit_event_reference": [ai_audit.id],
                            },
                        }
                    ],
                    environment="judging",
                )
            )
            ai_audit_id = ai_audit.id
            db.commit()
            admin_id = admin.id
            officer_id = officer.id

        admin_token = auth.create_access_token(admin_id)
        officer_token = auth.create_access_token(officer_id)
        client = TestClient(main.app)

        patch_resp = client.patch(
            "/officer/grievances/GRV-OBS-CORR-1/status",
            headers={"Authorization": f"Bearer {officer_token}"},
            json={"new_status": "In Progress", "note": "Citizen contact 9876543210 verified on site"},
        )
        assert patch_resp.status_code == 200, patch_resp.text

        traces_resp = client.get(
            "/admin/observability/traces",
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        assert traces_resp.status_code == 200, traces_resp.text
        traces = traces_resp.json()["traces"]
        assert len(traces) == 1
        correlated = traces[0]["correlated_audit_logs"]
        assert str(ai_audit_id) in correlated["ai_system_audit_ids"]
        assert len(correlated["human_audit_ids"]) == 1
        actors = {entry["actor_type"] for entry in correlated["entries"]}
        assert {"AI_SYSTEM", "HUMAN"}.issubset(actors)
        human_entries = [entry for entry in correlated["entries"] if entry["actor_type"] == "HUMAN"]
        assert human_entries and all(entry["performed_by"] == "AUTHORIZED_STAFF" for entry in human_entries)

        # Ensure human status note PII never leaks into trace payload
        assert "9876543210" not in repr(traces)
        assert "Ramesh Kumar" not in repr(traces)
    finally:
        main.app.dependency_overrides.pop(get_db, None)
        engine.dispose()



def test_remote_verification_requires_actual_langfuse_observations(tmp_path, monkeypatch):
    engine, factory = _make_db(tmp_path)

    class EmptyRemoteClient(FakeClient):
        def __init__(self):
            super().__init__()
            self.api = SimpleNamespace(
                observations=SimpleNamespace(
                    get_many=lambda **_kwargs: SimpleNamespace(data=[])
                )
            )

    class VerifiedRemoteClient(FakeClient):
        def __init__(self):
            super().__init__()
            self.api = SimpleNamespace(
                observations=SimpleNamespace(
                    get_many=lambda **_kwargs: SimpleNamespace(
                        data=[SimpleNamespace(id="obs-remote-1", name="LangGraph Workflow")]
                    )
                )
            )

    try:
        with factory() as db:
            run = observability.WorkflowTraceRun(
                workflow_type="grievance",
                trace_name="JanSetu AI Grievance Workflow",
                grievance_id="GRV-VERIFY-1",
                trace_id="trace-verify-001",
                synthetic=False,
            )
            run.finish("SUCCESS")
            row = observability.persist_trace_run(db, models, run)
            db.commit()

            _set_fake_client(monkeypatch, EmptyRemoteClient())
            assert observability.flush_pending_traces(
                db, models, workflow_execution_id=run.workflow_execution_id
            )
            assert not observability.verify_trace_remotely(
                db, models, row.trace_id
            )
            db.commit()
            db.refresh(row)
            assert row.export_status == observability.TRACE_EXPORT_FLUSH_ATTEMPTED
            assert observability.export_state_label(row.export_status) == "FLUSHED"

            _set_fake_client(monkeypatch, VerifiedRemoteClient())
            assert observability.verify_trace_remotely(
                db, models, row.trace_id
            )
            db.commit()
            db.refresh(row)
            assert row.export_status == observability.TRACE_EXPORT_REMOTE_VERIFIED
            assert observability.export_state_label(row.export_status) == "VERIFIED"
    finally:
        engine.dispose()


def test_synthetic_demo_executes_mock_webhook_without_external_calls_or_failures(
    tmp_path, monkeypatch
):
    engine, factory = _make_db(tmp_path)
    monkeypatch.setenv("ADMIN_API_KEY", "test-observability-key")
    monkeypatch.setenv("ACTION_WEBHOOK_ENABLED", "true")
    monkeypatch.setenv("ACTION_WEBHOOK_URL", "https://external.invalid/should-never-be-called")
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_BASE_URL", raising=False)
    monkeypatch.setattr(observability, "_CLIENT", None)

    def reject_httpx(*_args, **_kwargs):
        raise AssertionError("Synthetic workflow must never make external HTTP webhook calls.")

    import action_agent.tools as action_tools

    monkeypatch.setattr(action_tools.httpx, "Client", reject_httpx)

    test_app = FastAPI()
    test_app.include_router(observability_router)
    test_app.dependency_overrides[get_db] = lambda: (yield from [factory()])

    def override_db():
        with factory() as db:
            yield db

    test_app.dependency_overrides[get_db] = override_db
    client = TestClient(test_app)
    try:
        headers = authorize_test_admin(client, factory)
        demo = client.post("/admin/observability/demo", headers=headers)
        assert demo.status_code == 200, demo.text
        body = demo.json()
        assert body["synthetic"] is True
        assert body["workflow_status"] == "SUCCESS"
        assert body["policy_decision"] == "APPROVED"
        assert body["department_routing"] == "Public Works Department"
        assert body["action_agent_result"] == "SUCCESS"
        assert body["mock_webhook_result"]["status"] == "ACCEPTED"
        assert body["mock_webhook_result"]["delivery_mode"] == "DEV_MOCK_ADAPTER"
        assert body["mock_webhook_result"]["receipt_id"].startswith("MOCK-RCPT-DEMO-GRV-")
        assert all(obs.get("error_code") is None for obs in body["observations"])
        assert all(
            obs["metadata"].get("tool_status") != "FAILED"
            for obs in body["observations"]
            if isinstance(obs.get("metadata"), dict)
        )
    finally:
        client.close()
        engine.dispose()


def test_observability_status_and_traces_categorize_and_verify(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    import observability_router as observability_router_mod

    engine, factory = _make_db(tmp_path)

    class RemoteClient(FakeClient):
        def __init__(self):
            super().__init__()
            self.api = SimpleNamespace(
                observations=SimpleNamespace(
                    get_many=lambda trace_id, **_kwargs: SimpleNamespace(
                        data=[SimpleNamespace(id="obs-1", name="Root")]
                        if trace_id == "trace-real-1"
                        else []
                    )
                )
            )

    remote_client = RemoteClient()
    _set_fake_client(monkeypatch, remote_client)

    test_app = FastAPI()
    test_app.include_router(observability_router)

    def override_db():
        with factory() as db:
            yield db

    test_app.dependency_overrides[get_db] = override_db
    client = TestClient(test_app)
    try:
        headers = authorize_test_admin(client, factory)
        with factory() as db:
            now = datetime.now(timezone.utc)
            db.add_all(
                [
                    models.AIWorkflowTrace(
                        workflow_execution_id="exec-real-intake-1",
                        trace_id="trace-real-1",
                        grievance_id=None,
                        workflow_type="intake",
                        workflow_status="SUCCESS",
                        environment="hackfusion-demo",
                        model_name="gemini-3.5-flash-lite",
                        synthetic=False,
                        started_at=now,
                        duration_ms=40.0,
                        export_status=observability.TRACE_EXPORT_FLUSH_ATTEMPTED,
                        observations_json=[],
                    ),
                    models.AIWorkflowTrace(
                        workflow_execution_id="exec-real-1",
                        trace_id="trace-real-1",
                        grievance_id="GRV-REAL-1",
                        workflow_type="grievance",
                        workflow_status="SUCCESS",
                        environment="hackfusion-demo",
                        model_name="gemini-3.5-flash-lite",
                        synthetic=False,
                        started_at=now,
                        duration_ms=120.0,
                        export_status=observability.TRACE_EXPORT_FLUSH_ATTEMPTED,
                        observations_json=[
                            {
                                "name": "Policy Evaluation",
                                "status": "SUCCESS",
                                "metadata": {
                                    "policy_decision": "APPROVED",
                                    "department_assigned": "Water Supply Department",
                                },
                            },
                            {
                                "name": "Action Agent Execution",
                                "status": "SUCCESS",
                                "metadata": {
                                    "tool_status": "SUCCESS",
                                    "webhook_status": "ACCEPTED",
                                    "receipt_id": "MOCK-RCPT-GRV-REAL-1-AAA11111",
                                },
                            },
                        ],
                    ),
                    models.AIWorkflowTrace(
                        workflow_execution_id="exec-syn-1",
                        trace_id=observability_router_mod.PUBLIC_JUDGE_TRACE_ID,
                        grievance_id="DEMO-GRV-8C2D893D",
                        workflow_type="synthetic_demo",
                        workflow_status="SUCCESS",
                        environment="hackfusion-demo",
                        model_name="synthetic-gemini-fixture",
                        synthetic=True,
                        started_at=now,
                        duration_ms=80.0,
                        export_status=observability.TRACE_EXPORT_REMOTE_VERIFIED,
                        observations_json=[
                            {
                                "name": "Policy Evaluation",
                                "status": "SUCCESS",
                                "metadata": {
                                    "policy_decision": "APPROVED",
                                    "department_assigned": "Public Works Department",
                                },
                            },
                            {
                                "name": "Action Agent Execution",
                                "status": "SUCCESS",
                                "metadata": {
                                    "tool_status": "SUCCESS",
                                    "webhook_status": "ACCEPTED",
                                    "receipt_id": "MOCK-RCPT-DEMO-GRV-8C2D893D-8DFB2A7D",
                                },
                            },
                        ],
                    ),
                    models.AIWorkflowTrace(
                        workflow_execution_id="exec-sla-1",
                        trace_id="trace-sla-1",
                        grievance_id=None,
                        workflow_type="sla_scheduler",
                        workflow_status="SUCCESS",
                        environment="hackfusion-demo",
                        model_name=None,
                        synthetic=False,
                        started_at=now,
                        duration_ms=25.0,
                        export_status=observability.TRACE_EXPORT_QUEUED,
                        observations_json=[],
                    ),
                ]
            )
            db.commit()

        status_resp = client.get("/admin/observability/status", headers=headers)
        assert status_resp.status_code == 200
        status_body = status_resp.json()
        assert status_body["status"] == "CONNECTED"
        assert status_body["trace_export_verified"] is True
        assert status_body["total_traced_workflows"] == 4
        assert status_body["unique_langfuse_traces"] == 3
        assert status_body["total_non_synthetic_traces"] == 2
        assert status_body["workflow_execution_counts"] == {
            "REAL_GRIEVANCE": 2,
            "SYNTHETIC_DEMO": 1,
            "SLA_SCHEDULER": 1,
        }
        assert status_body["unique_trace_counts"] == {
            "REAL_GRIEVANCE": 1,
            "SYNTHETIC_DEMO": 1,
            "SLA_SCHEDULER": 1,
        }
        latest_real = status_body["latest_real_grievance_trace"]
        assert latest_real["grievance_id"] == "GRV-REAL-1"
        assert latest_real["export_state"] == "VERIFIED"
        assert latest_real["summary"]["policy_decision"] == "APPROVED"
        assert latest_real["summary"]["department_routing"] == "Water Supply Department"
        assert latest_real["summary"]["action_agent_result"] == "SUCCESS"
        assert latest_real["summary"]["mock_webhook_result"]["receipt_id"] == "MOCK-RCPT-GRV-REAL-1-AAA11111"
        public_judge = status_body["public_judge_trace"]
        assert public_judge is not None
        assert public_judge["synthetic"] is True
        assert public_judge["access_scope"] == "PUBLIC_SYNTHETIC_ONLY"
        assert public_judge["trace_id"] == observability_router_mod.PUBLIC_JUDGE_TRACE_ID
        assert public_judge["summary"]["policy_decision"] == "APPROVED"
        assert public_judge["summary"]["department_routing"] == "Public Works Department"
        assert public_judge["summary"]["action_agent_result"] == "SUCCESS"
        assert public_judge["summary"]["mock_webhook_result"]["status"] == "ACCEPTED"

        traces_resp = client.get("/admin/observability/traces", headers=headers)
        assert traces_resp.status_code == 200
        traces_body = traces_resp.json()
        assert traces_body["category_counts"] == {
            "REAL_GRIEVANCE": 2,
            "SYNTHETIC_DEMO": 1,
            "SLA_SCHEDULER": 1,
        }
        assert traces_body["unique_trace_counts"] == {
            "REAL_GRIEVANCE": 1,
            "SYNTHETIC_DEMO": 1,
            "SLA_SCHEDULER": 1,
        }
        assert traces_body["total_workflow_executions"] == 4
        assert traces_body["unique_langfuse_traces"] == 3
        assert len(traces_body["categorized_traces"]["REAL_GRIEVANCE"]) == 2
        assert len(traces_body["categorized_traces"]["SYNTHETIC_DEMO"]) == 1
        assert len(traces_body["categorized_traces"]["SLA_SCHEDULER"]) == 1

        verify_resp = client.post("/admin/observability/verify", headers=headers)
        assert verify_resp.status_code == 200
        assert verify_resp.json()["status"] == "CONNECTED"
    finally:
        client.close()
        engine.dispose()
