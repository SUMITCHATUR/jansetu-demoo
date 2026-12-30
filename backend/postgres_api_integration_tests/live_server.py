from __future__ import annotations

import argparse
from contextlib import asynccontextmanager, contextmanager
import importlib
import logging
import os
import sys
from types import SimpleNamespace
from uuid import uuid4

import uvicorn
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from . import conftest


class _DeterministicEmbedder:
    model_name = "synthetic-browser-embedding"

    def encode(self, texts):
        return [[1.0, 0.0, 0.0] for _ in texts]


class _BrowserIntakeService:
    _model_name = "synthetic-browser-intake"

    def ensure_session_id(self, requested_session_id):
        return requested_session_id or f"BROWSER-{uuid4().hex[:16].upper()}"

    def run(self, request, *, master_entries):
        from intake_agent.schemas import AIIntakeResponse, StructuredComplaintDraft

        message = request.message.strip()
        marker, separator, problem = message.partition("|")
        if marker.startswith("BROWSER_CATEGORY=") and separator:
            category = marker.removeprefix("BROWSER_CATEGORY=").strip()
            problem = problem.strip()
        else:
            category = f"Synthetic {message[:80]}"
            problem = message

        draft = StructuredComplaintDraft(
            complaint_text=message,
            problem=problem[:200],
            location="Ward 4",
            tentative_category=category,
            is_sensitive=False,
            complaint_summary=f"Synthetic browser intake: {problem[:120]}",
            sentiment="NEGATIVE",
            ai_suggested_category=category,
            category_confidence_estimate=0.8,
        )
        return AIIntakeResponse(
            session_id=request.session_id,
            model_used=self._model_name,
            original_complaint=message,
            detected_language=request.preferred_language or "English",
            problem=draft.problem,
            location=draft.location,
            suggested_category=category,
            requires_clarification=False,
            assistant_response="Synthetic browser-test response.",
            ready_for_confirmation=True,
            complaint_summary=draft.complaint_summary,
            sentiment=draft.sentiment,
            category_confidence_estimate=draft.category_confidence_estimate,
            structured_draft=draft,
        )


class _DeterministicPolicyWorkflow:
    def __init__(self, workflow):
        self._workflow = workflow

    def run(self, *args, **kwargs):
        kwargs.setdefault(
            "retrieval_provider",
            lambda **_context: SimpleNamespace(
                history_status="NO_MATCHING_CASES",
                matched_count=0,
            ),
        )
        return self._workflow.run(*args, **kwargs)


def _blocked_external_ai(*_args, **_kwargs):
    raise RuntimeError("External AI is blocked by the live test harness.")


def _blocked_chroma(*_args, **_kwargs):
    raise RuntimeError("Chroma access is blocked by the live test harness.")


def _no_duplicate_candidates(db, grievance, _models_module):
    grievance.duplicate_detection_status = "NO_DUPLICATE_FOUND"
    import models

    db.add(
        models.AuditLog(
            action="DUPLICATE_DETECTION_COMPLETED",
            entity_type="grievance",
            entity_id=grievance.grievance_id,
            performed_by="Duplicate Detection Agent",
            details="status=NO_DUPLICATE_FOUND; candidates=0",
            status="SUCCESS",
        )
    )
    return {
        "status": "NO_DUPLICATE_FOUND",
        "candidates": [],
        "time_window_days": 14,
        "candidate_threshold": 0.68,
    }


def _no_case_memory_result(query_text, **kwargs):
    from case_memory_agent.schemas import CaseMemoryResult

    return CaseMemoryResult(
        history_status="HISTORY_DATA_UNAVAILABLE",
        grievance_id=kwargs.get("grievance_id"),
        query_text=query_text,
        similarity_threshold=0.68,
        top_k=5,
        message="Synthetic test retrieval; no vector store was accessed.",
    )


def _case_memory_index_status(_db, _models_module):
    from case_memory_agent.schemas import CaseMemoryIndexStatusResponse

    return CaseMemoryIndexStatusResponse(
        history_available=False,
        history_status="HISTORY_DATA_UNAVAILABLE",
        active_datasets=0,
        total_historical_records=0,
        indexed_vector_count=0,
        sensitive_records_count=0,
        embedding_model="synthetic-browser-embedding",
        chroma_persist_dir="DISABLED",
        similarity_threshold=0.68,
        top_k=5,
        message="Case Memory is stubbed for isolated browser verification.",
    )


@contextmanager
def _test_district_configuration():
    key = "JANSETU_DEMO_DISTRICT_ID"
    previous = os.environ.get(key)
    os.environ[key] = conftest._TEST_DISTRICT_ID
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = previous


@asynccontextmanager
async def _no_op_lifespan(_app):
    yield


def _configure_app(database, migrations, target_url):
    import main

    app = main.app
    policy_workflow_factory = main.get_policy_workflow
    expected_engine = database.engine
    if expected_engine.url != target_url:
        raise RuntimeError("Application engine does not match the approved test URL.")
    if main.engine is not expected_engine:
        raise RuntimeError("Application imported a different database engine.")

    conftest._verify_migrated_test_database(expected_engine, migrations)
    session_factory = sessionmaker(
        bind=expected_engine,
        autocommit=False,
        autoflush=False,
    )

    def override_get_db():
        with session_factory() as session:
            yield session

    ai_router = importlib.import_module("ai_router")
    app.dependency_overrides[database.get_db] = override_get_db
    app.dependency_overrides[ai_router.get_intake_service] = (
        lambda: _BrowserIntakeService()
    )
    app.router.lifespan_context = _no_op_lifespan

    main.get_policy_workflow = lambda: _DeterministicPolicyWorkflow(
        policy_workflow_factory()
    )
    main.trusted_demo_scenario_key = (
        lambda _request: f"API-SYNTHETIC-BROWSER-{uuid4().hex}"
    )
    policy_workflow = importlib.import_module("policy_agent.workflow")

    def verified_test_district(decision):
        if not getattr(decision, "_jurisdiction_verified", False):
            return None
        return conftest._TEST_DISTRICT_ID

    policy_workflow._verified_deployment_district_id = verified_test_district

    detector = importlib.import_module("duplicate_detection_agent.detector")
    duplicate_router = importlib.import_module("duplicate_router")
    detector.check_duplicate_candidates = _no_duplicate_candidates
    duplicate_router.check_duplicate_candidates = _no_duplicate_candidates
    detector.get_embedding_provider = lambda *_args, **_kwargs: _DeterministicEmbedder()

    case_memory_rag = importlib.import_module("case_memory_agent.rag")
    case_memory_router = importlib.import_module("case_memory_router")
    case_memory_rag.get_embedding_provider = (
        lambda *_args, **_kwargs: _DeterministicEmbedder()
    )
    case_memory_rag.get_vector_store = _blocked_chroma
    case_memory_rag._generate_gemini_contextual_summary = (
        lambda *_args, **_kwargs: (
            "Synthetic browser-test summary.",
            "synthetic-browser-summary",
        )
    )
    case_memory_vector_store = importlib.import_module(
        "case_memory_agent.vector_store"
    )
    case_memory_vector_store.get_vector_store = _blocked_chroma
    case_memory_vector_store.ChromaCaseMemoryStore._get_client = _blocked_chroma
    case_memory_router.get_case_memory_index_status = _case_memory_index_status
    case_memory_router.retrieve_historical_cases = _no_case_memory_result

    gemini_client = importlib.import_module("intake_agent.gemini_client")
    gemini_client.GeminiIntakeClient = _blocked_external_ai
    intake_graph = importlib.import_module("intake_agent.graph")
    intake_graph.GeminiIntakeClient = _blocked_external_ai
    return app, expected_engine


def run_server(port: int = 8000) -> int:
    if port < 1 or port > 65535:
        raise RuntimeError("Port must be a valid TCP port.")

    target_url = conftest._validated_url()
    with conftest._isolated_environment(target_url):
        with _test_district_configuration():
            with conftest._disable_all_dotenv_loaders():
                with conftest._deny_non_loopback_network():
                    database = importlib.import_module("database")
                    migrations = importlib.import_module("migrations")
                    if database.engine.url != target_url:
                        raise RuntimeError(
                            "Database module did not use the approved test URL."
                        )
                    engine = database.engine
                    try:
                        app, _engine = _configure_app(
                            database,
                            migrations,
                            target_url,
                        )
                        uvicorn.Server(
                            uvicorn.Config(
                                app,
                                host="127.0.0.1",
                                port=port,
                                log_level="warning",
                                access_log=False,
                            )
                        ).run()
                    finally:
                        engine.dispose()
    return 0


def main_cli() -> int:
    parser = argparse.ArgumentParser(
        description="Run the isolated, test-only JanSetu API server."
    )
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    try:
        return run_server(args.port)
    except Exception as exc:
        logging.getLogger("janSetu.browser-test").error(
            "Isolated live server stopped: %s", type(exc).__name__
        )
        return 1


if __name__ == "__main__":
    sys.exit(main_cli())
