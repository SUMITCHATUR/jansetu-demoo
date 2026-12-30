"""Focused tests for the synthetic-only LangSmith exporter."""

from pathlib import Path
import sys
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_AI_AGENTS_DIR = _BACKEND_DIR.parent / "ai-agents"
for _path in (str(_BACKEND_DIR), str(_AI_AGENTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import langsmith  # noqa: E402
import langsmith_export  # noqa: E402
import models  # noqa: E402
import observability  # noqa: E402
from database import Base, get_db  # noqa: E402
from observability_router import router as observability_router  # noqa: E402
from conftest import authorize_test_admin  # noqa: E402


class FakeLangSmithClient:
    instances = []

    def __init__(self, fail_create=False, **_kwargs):
        self.calls = []
        self.flushed = False
        self.fail_create = fail_create
        FakeLangSmithClient.instances.append(self)

    def create_run(self, **kwargs):
        if self.fail_create:
            raise RuntimeError("langsmith unavailable")
        self.calls.append(kwargs)

    def flush(self, timeout=None):
        self.flushed = True


def _make_run(synthetic=True, workflow_type="synthetic_demo"):
    run = observability.WorkflowTraceRun(
        workflow_type=workflow_type,
        trace_name="JanSetu AI Grievance Workflow",
        grievance_id="DEMO-GRV-TEST",
        session_id="hashed-session",
        model_name="synthetic-gemini-fixture",
        synthetic=synthetic,
    )
    run.status = "SUCCESS"
    run.duration_ms = 12.5
    run.observations = [
        {
            "name": "JanSetu AI Grievance Workflow",
            "as_type": "chain",
            "started_at": "2026-12-20T10:00:00+00:00",
            "ended_at": "2026-12-20T10:00:01+00:00",
            "duration_ms": 12.5,
            "status": "SUCCESS",
            "metadata": {"workflow_type": "synthetic_demo", "synthetic": True},
        },
        {
            "name": "LangGraph Workflow",
            "as_type": "chain",
            "started_at": "2026-12-20T10:00:00.100000+00:00",
            "ended_at": "2026-12-20T10:00:00.900000+00:00",
            "duration_ms": 800.0,
            "status": "SUCCESS",
            "metadata": {"synthetic": True},
            "output": {
                "workflow_status": "COMPLETED",
                "policy_decision": "APPROVED",
                "next_stage": "ACTION_AGENT",
                "duplicate_detection_status": "NO_DUPLICATE",
            },
        },
        {
            "name": "Gemini Inference",
            "as_type": "generation",
            "started_at": "2026-12-20T10:00:00.200000+00:00",
            "ended_at": "2026-12-20T10:00:00.700000+00:00",
            "duration_ms": 500.0,
            "status": "SUCCESS",
            "metadata": {"synthetic": True},
            "output": {"language": "English"},
        },
    ]
    return run


def _configure_langsmith(monkeypatch):
    monkeypatch.setenv("LANGSMITH_API_KEY", "test-key-not-real")
    monkeypatch.setenv("LANGSMITH_ENDPOINT", "https://example.invalid")
    monkeypatch.setenv("LANGSMITH_AGENT_ID", "jansetu-ai-hackfusion-4")
    monkeypatch.setenv("LANGSMITH_AGENT_ENVIRONMENT", "local")
    monkeypatch.delenv("LANGSMITH_TRACING", raising=False)
    FakeLangSmithClient.instances = []
    monkeypatch.setattr(langsmith, "Client", FakeLangSmithClient)


def test_synthetic_trace_exports_root_and_children(monkeypatch):
    _configure_langsmith(monkeypatch)
    status = langsmith_export.export_synthetic_trace(_make_run())
    assert status == "EXPORTED"
    assert len(FakeLangSmithClient.instances) == 1
    client = FakeLangSmithClient.instances[0]
    assert client.flushed is True
    assert len(client.calls) == 3  # 1 root + 2 children

    root, child1, child2 = client.calls
    assert root["run_type"] == "chain"
    assert root["inputs"]["synthetic"] is True
    assert root["inputs"]["workflow_type"] == "synthetic_demo"
    assert root["outputs"]["workflow_status"] == "SUCCESS"
    assert root["tags"] == ["jansetu-ai", "synthetic_demo"]
    assert root["extra"]["metadata"]["synthetic"] is True
    assert root.get("address") is not None

    # dotted_order: UTC timestamp segment + run UUID; children nest under root.
    import re

    segment_re = re.compile(r"^\d{8}T\d{6}\d{6}Z[0-9a-fA-F-]{36}$")
    root_dotted = root["dotted_order"]
    assert segment_re.match(root_dotted)
    assert root_dotted.endswith(root["id"])
    for child in (child1, child2):
        assert child["dotted_order"].startswith(root_dotted + ".")
        tail = child["dotted_order"].rsplit(".", 1)[-1]
        assert segment_re.match(tail)
        assert tail.endswith(child["id"])

    assert child1["parent_run_id"] == root["trace_id"]
    assert child1["trace_id"] == root["trace_id"]
    assert child1["outputs"]["policy_decision"] == "APPROVED"
    assert child1["outputs"]["duplicate_detection_status"] == "NO_DUPLICATE"
    assert child2["run_type"] == "llm"
    assert child2["outputs"] == {"language": "English"}


def test_non_synthetic_trace_is_skipped(monkeypatch):
    _configure_langsmith(monkeypatch)
    status = langsmith_export.export_synthetic_trace(
        _make_run(synthetic=False)
    )
    assert status == "SKIPPED"
    assert FakeLangSmithClient.instances == []


def test_non_demo_workflow_type_is_skipped(monkeypatch):
    _configure_langsmith(monkeypatch)
    status = langsmith_export.export_synthetic_trace(
        _make_run(workflow_type="grievance")
    )
    assert status == "SKIPPED"
    assert FakeLangSmithClient.instances == []


def test_missing_api_key_disables_export(monkeypatch):
    monkeypatch.delenv("LANGSMITH_API_KEY", raising=False)
    monkeypatch.delenv("LANGSMITH_TRACING", raising=False)
    FakeLangSmithClient.instances = []
    monkeypatch.setattr(langsmith, "Client", FakeLangSmithClient)
    assert langsmith_export.export_synthetic_trace(_make_run()) == "DISABLED"
    assert FakeLangSmithClient.instances == []


def test_global_tracing_flag_disables_export(monkeypatch):
    _configure_langsmith(monkeypatch)
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    assert langsmith_export.export_synthetic_trace(_make_run()) == "DISABLED"
    assert FakeLangSmithClient.instances == []


def test_export_failure_never_raises(monkeypatch):
    _configure_langsmith(monkeypatch)
    monkeypatch.setattr(
        langsmith, "Client", lambda **kw: FakeLangSmithClient(fail_create=True)
    )
    assert langsmith_export.export_synthetic_trace(_make_run()) == "FAILED"


def test_sensitive_values_never_exported(monkeypatch):
    _configure_langsmith(monkeypatch)
    run = _make_run()
    run.observations[1]["metadata"] = {
        "synthetic": True,
        "original_complaint": "call me at 9876543210 about my grievance",
        "citizen_phone": "9876543210",
        "location": "12 Secret Street",
    }
    run.observations[1]["output"] = {
        "policy_decision": "APPROVED",
        "complaint_text": "leaked narrative",
        "contact": "9876543210",
    }
    run.observations.append(
        {
            "name": "Poisoned",
            "as_type": "tool",
            "started_at": "2026-12-20T10:00:00.300000+00:00",
            "metadata": {"password": "hunter2", "note": "free text"},
            "output": {"token": "sk-lf-abcdef123456"},
        }
    )
    status = langsmith_export.export_synthetic_trace(run)
    assert status == "EXPORTED"
    client = FakeLangSmithClient.instances[0]
    payload = repr(client.calls)
    for forbidden in (
        "9876543210",
        "Secret Street",
        "leaked narrative",
        "hunter2",
        "sk-lf-",
        "original_complaint",
        "citizen_phone",
        "complaint_text",
        "contact",
        "password",
        "token",
        "note",
    ):
        assert forbidden not in payload, forbidden
    # Approved values still flow through.
    assert "APPROVED" in payload


def _make_db(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'langsmith_export.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    return engine, factory


def test_demo_endpoint_exports_sanitized_langsmith_trace(
    tmp_path, monkeypatch
):
    engine, factory = _make_db(tmp_path)
    monkeypatch.setenv("ADMIN_API_KEY", "test-observability-key")
    for var in (
        "LANGFUSE_SECRET_KEY",
        "LANGFUSE_PUBLIC_KEY",
        "LANGFUSE_BASE_URL",
        "LANGSMITH_TRACING",
    ):
        monkeypatch.delenv(var, raising=False)
    _configure_langsmith(monkeypatch)
    monkeypatch.setattr(observability, "_CLIENT", None)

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
        body = demo.json()
        assert body["synthetic"] is True
        assert body["langsmith_export_status"] == "EXPORTED"

        assert len(FakeLangSmithClient.instances) == 1
        ls_client = FakeLangSmithClient.instances[0]
        assert ls_client.flushed is True
        assert len(ls_client.calls) >= 2  # root + at least one child
        root = ls_client.calls[0]
        assert root["inputs"]["synthetic"] is True
        assert root["inputs"]["workflow_type"] == "synthetic_demo"
        payload = repr(ls_client.calls)
        assert "Synthetic demonstration" not in payload
        assert "potholes are damaging" not in payload
        assert "Ward 4 market" not in payload
        for call in ls_client.calls[1:]:
            assert call["trace_id"] == root["trace_id"]
            assert call["parent_run_id"] == root["trace_id"]
    finally:
        client.close()
        engine.dispose()


def test_demo_endpoint_without_langsmith_key_still_succeeds(
    tmp_path, monkeypatch
):
    engine, factory = _make_db(tmp_path)
    monkeypatch.setenv("ADMIN_API_KEY", "test-observability-key")
    for var in (
        "LANGFUSE_SECRET_KEY",
        "LANGFUSE_PUBLIC_KEY",
        "LANGFUSE_BASE_URL",
        "LANGSMITH_API_KEY",
        "LANGSMITH_TRACING",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(observability, "_CLIENT", None)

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
        assert demo.json()["langsmith_export_status"] == "DISABLED"
    finally:
        client.close()
        engine.dispose()
