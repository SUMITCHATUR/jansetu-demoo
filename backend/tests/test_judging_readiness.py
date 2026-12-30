import os
from pathlib import Path

import pytest
from execution_modes import JUDGING_DB_NAME, JUDGING_CHROMA_DIR
from policy_agent.schemas import CategoryMasterImportRequest
from action_agent.schemas import DepartmentDirectoryImportRequest

from ai_audit import build_ai_audit_record
from execution_modes import (
    JUDGING_DB_NAME,
    JUDGING_CHROMA_COLLECTION,
    JUDGING_CHROMA_DIR,
    execution_mode,
    validate_judging_target,
)


def test_execution_modes_are_explicit():
    assert execution_mode({"JANSETU_EXECUTION_MODE": "LOCAL_TEST_MODE"}) == "LOCAL_TEST_MODE"
    assert execution_mode({"JANSETU_EXECUTION_MODE": "JUDGING_MODE"}) == "JUDGING_MODE"
    assert execution_mode({}) == "LOCAL_TEST_MODE"
    with pytest.raises(RuntimeError, match="LOCAL_TEST_MODE or JUDGING_MODE"):
        execution_mode({"JANSETU_EXECUTION_MODE": "UNKNOWN"})


def test_judging_target_requires_separate_database_and_chroma():
    validate_judging_target(
        configured_database=JUDGING_DB_NAME,
        engine_database=JUDGING_DB_NAME,
        chroma_persist_dir=JUDGING_CHROMA_DIR,
        chroma_collection_name=JUDGING_CHROMA_COLLECTION,
    )
    with pytest.raises(RuntimeError, match="jansetu_judging"):
        validate_judging_target(
            configured_database="jansetu_demo",
            engine_database="jansetu_demo",
            chroma_persist_dir=JUDGING_CHROMA_DIR,
            chroma_collection_name=JUDGING_CHROMA_COLLECTION,
        )
    with pytest.raises(RuntimeError, match="chroma_data_judging"):
        validate_judging_target(
            configured_database=JUDGING_DB_NAME,
            engine_database=JUDGING_DB_NAME,
            chroma_persist_dir="./chroma_data_demo",
            chroma_collection_name=JUDGING_CHROMA_COLLECTION,
        )


def test_judging_historical_import_is_source_guarded(monkeypatch):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    from case_memory_agent import rag

    class Request:
        pass

    with pytest.raises(rag.HistoricalDatasetImportError, match="synthetic historical data"):
        rag.import_historical_dataset(
            db=None,
            models_module=None,
            request=Request(),
        )


def test_judging_phase_h_synthetic_scenarios_are_blocked(monkeypatch, capsys):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    from phase_h_demo import main

    assert main() == 2
    assert "synthetic demo" in capsys.readouterr().err.lower()


def test_judging_rejects_synthetic_category_filename(monkeypatch):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    from policy_agent.importer import DatasetImportError, import_category_master
    from policy_agent.schemas import CategoryMasterImportRequest

    request = CategoryMasterImportRequest(
        source_format="csv",
        raw_content="category_id,category\nCAT-1,Test\n",
        filename="datasets/organizer_pack/grievance_category_master.csv",
    )
    with pytest.raises(DatasetImportError, match="synthetic Category Master"):
        import_category_master(db=None, request=request, models_module=None)


def test_ai_system_audit_record_is_structured_and_no_chain_of_thought():
    record = build_ai_audit_record(
        action="POLICY_DECISION",
        entity_type="grievance",
        entity_id="FRESH-001",
        model_identifier="gemini-3.5-flash-lite",
        confidence=None,
        structured_decision={"policy_status": "HUMAN_REVIEW_REQUIRED"},
        policy_evidence=["Sensitive complaint; human review is mandatory."],
        actual_action="Routed to human review.",
        human_review_reason="Sensitive complaint.",
    )

    assert record["actor"] == "AI_SYSTEM"
    assert record["details"]["confidence"] is None
    assert record["details"]["model_identifier"] == "gemini-3.5-flash-lite"
    assert "chain_of_thought" not in str(record)
    assert record["details"]["actual_action"] == "Routed to human review."


def test_observability_covers_mandatory_judging_workflow_names():
    workflow_files = [
        Path(__file__).resolve().parents[2] / "backend/ai_router.py",
        Path(__file__).resolve().parents[2] / "ai-agents/policy_agent/workflow.py",
        Path(__file__).resolve().parents[2] / "ai-agents/action_agent/executor.py",
        Path(__file__).resolve().parents[2] / "backend/sla_monitoring.py",
    ]
    text = "\n".join(path.read_text(encoding="utf-8") for path in workflow_files)

    for required in (
        "Intake",
        "Case Memory Retrieval",
        "Policy Evaluation",
        "Action Tool",
        "Human Review Routing",
        "SLA",
    ):
        assert required in text


def test_evaluation_policy_import_does_not_require_external_dataset():
    category_request = CategoryMasterImportRequest(
        source_format="json",
        raw_content="[]",
        filename="approved.json",
    )
    assert category_request.dataset_source is None
    assert category_request.dataset_version is None

    directory_request = DepartmentDirectoryImportRequest(
        source_format="json",
        raw_content="[]",
        dataset_source=None,
        dataset_version=None,
    )
    assert directory_request.dataset_source is None
    assert directory_request.dataset_version is None


def test_judging_rag_is_disabled_before_storage_access(monkeypatch):
    import case_memory_agent.rag as rag

    class NeverQuery:
        def query(self, *_args, **_kwargs):
            pytest.fail("Judging-mode generic Case Memory queried the database.")

    def forbidden(*_args, **_kwargs):
        pytest.fail("Judging-mode generic Case Memory accessed a storage dependency.")

    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    monkeypatch.setattr(rag, "get_case_memory_config", forbidden)
    monkeypatch.setattr(rag, "get_embedding_provider", forbidden)
    monkeypatch.setattr(rag, "get_vector_store", forbidden)

    with pytest.raises(rag.CaseMemoryDisabledInJudgingMode):
        rag.retrieve_historical_cases(
            db=NeverQuery(),
            models_module=object(),
            query_text="Private citizen complaint",
            location="Private citizen location",
        )
