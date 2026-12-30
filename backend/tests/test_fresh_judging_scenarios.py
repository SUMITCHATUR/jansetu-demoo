from datetime import timezone

import os

import pytest

from policy_agent.engine import evaluate_policy
from policy_agent.schemas import (
    CategoryMasterRecordInput,
    DepartmentDirectoryPolicyEntry,
    PolicyEvaluationInput,
)


def _entry(
    *,
    jurisdiction=None,
    sensitive=False,
    department_id="DEPT-1",
    sla_days=7,
):
    return CategoryMasterRecordInput(
        category_id="FRESH-CAT",
        category="Road Damage",
        subcategory="Road Blockage",
        department_id=department_id,
        department="Fresh Department",
        jurisdiction=jurisdiction,
        sla_days=sla_days,
        sensitive=sensitive,
        identity_hiding_required=False,
        keywords=["road", "blockage", "road blockage"],
    )


def _directory(jurisdiction):
    return DepartmentDirectoryPolicyEntry(
        department_id="DEPT-1",
        department="Fresh Department",
        jurisdiction=jurisdiction,
    )


def _input(text, location, *, sensitive=False, suggested_category="Road Damage"):
    return PolicyEvaluationInput(
        original_complaint=text,
        location=location,
        is_sensitive=sensitive,
        citizen_confirmed=True,
        suggested_category=suggested_category,
    )


def test_fresh_routine_approved_decision_requires_exact_policy_coverage():
    decision = evaluate_policy(
        _input("Fresh road blockage reported by the evaluation judge", "Fresh Ward"),
        [_entry(jurisdiction=["Fresh Ward"])],
        [_directory(["Fresh Ward"])],
    )
    assert decision.policy_status == "APPROVED"
    assert decision.requires_human_review is False


def test_fresh_sensitive_decision_remains_human_review():
    decision = evaluate_policy(
        _input("Fresh safety threat involving a private person", "Fresh Ward", sensitive=True),
        [_entry(jurisdiction=["Fresh Ward"], sensitive=True)],
        [_directory(["Fresh Ward"])],
    )
    assert decision.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert decision.requires_human_review is True


def test_identity_hidden_decision_requires_human_review():
    decision = evaluate_policy(
        _input("A citizen requests identity protection for a fresh complaint", "Fresh Ward"),
        [
            _entry(
                jurisdiction=["Fresh Ward"],
            ).model_copy(update={"identity_hiding_required": True})
        ],
        [_directory(["Fresh Ward"])],
    )
    assert decision.requires_human_review is True


def test_unrecognized_and_missing_jurisdiction_categories_fail_closed():
    unknown = evaluate_policy(
        _input("Completely unfamiliar phenomenon in an unseen location", "Fresh Ward"),
        [],
        [_directory(["Fresh Ward"])],
    )
    missing_category_jurisdiction = evaluate_policy(
        _input("Fresh road blockage complaint", "Fresh Ward"),
        [_entry(jurisdiction=None)],
        [_directory(["Fresh Ward"])],
    )
    unverified_directory_jurisdiction = evaluate_policy(
        _input("Fresh road blockage complaint", "Fresh Ward"),
        [_entry(jurisdiction=None)],
        [_directory(["Other Ward"])],
    )
    assert unknown.policy_status == "MASTER_DATA_UNAVAILABLE"
    assert unknown.requires_human_review is True
    assert missing_category_jurisdiction.policy_status == "APPROVED"
    assert missing_category_jurisdiction.requires_human_review is False
    assert missing_category_jurisdiction.department_assigned == "Fresh Department"
    assert unverified_directory_jurisdiction.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert unverified_directory_jurisdiction.requires_human_review is True
    assert unverified_directory_jurisdiction.department_assigned is None


def test_ambiguous_department_and_unexpected_multilingual_complaints_fail_closed():
    ambiguous = evaluate_policy(
        _input(
            "पाण्याची नवी तक्रार -- Fresh Ward या ठिकाणी",
            "Fresh Ward",
            suggested_category=None,
        ),
        [
            _entry(jurisdiction=["Fresh Ward"]),
            _entry(jurisdiction=["Fresh Ward"]).model_copy(
                update={
                    "category_id": "FRESH-CAT-2",
                    "category": "Fresh Alternative",
                    "department_id": "DEPT-2",
                    "department": "Alternative Department",
                }
            ),
        ],
        [
            _directory(["Fresh Ward"]),
            DepartmentDirectoryPolicyEntry(
                department_id="DEPT-2",
                department="Alternative Department",
                jurisdiction=["Fresh Ward"],
            ),
        ],
    )
    assert ambiguous.policy_status in {
        "CATEGORY_NOT_FOUND",
        "JURISDICTION_UNVERIFIED",
        "HUMAN_REVIEW_REQUIRED",
        "MASTER_DATA_UNAVAILABLE",
    }
    assert ambiguous.requires_human_review is True


def test_empty_judging_policy_marks_ai_category_without_department(monkeypatch):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    decision = evaluate_policy(
        _input(
            "Fresh multilingual safety concern",
            "Unseen locality",
            suggested_category="Road Safety Concern",
        ),
        [],
        [],
    )

    assert decision.policy_status == "MASTER_DATA_UNAVAILABLE"
    assert decision.validated_category == "AI-generated: Road Safety Concern"
    assert decision.department_id is None
    assert decision.department_assigned is None
    assert decision.requires_human_review is True
    assert any("not an official Category Master match" in item for item in decision.policy_evidence)


def test_missing_judging_sla_reports_unavailable(monkeypatch):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    monkeypatch.delenv("JUDGING_SLA_DAYS", raising=False)
    # Simulate a legacy Category Master row with no usable SLA value.
    entry_without_sla = _entry(jurisdiction=["Fresh Ward"]).model_copy(
        update={"sla_days": None}
    )
    decision = evaluate_policy(
        _input("Fresh road blockage", "Fresh Ward"),
        [entry_without_sla],
        [_directory(["Fresh Ward"])],
    )

    assert decision.policy_status == "APPROVED"
    assert decision.sla_days is None
    assert decision.due_at is None
    assert any("SLA_UNAVAILABLE" in item for item in decision.policy_evidence)


def test_valid_category_master_sla_precedes_judging_fallback(monkeypatch):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    monkeypatch.setenv("JUDGING_SLA_DAYS", "14")
    decision = evaluate_policy(
        _input("Fresh road blockage", "Fresh Ward"),
        [_entry(jurisdiction=["Fresh Ward"], sla_days=7)],
        [_directory(["Fresh Ward"])],
    )

    assert decision.policy_status == "APPROVED"
    assert decision.sla_days == 7
    assert any("CATEGORY_MASTER_SLA: 7" in item for item in decision.policy_evidence)



@pytest.mark.parametrize(
    "connector",
    [
        "and",
        "\u0914\u0930",       # Hindi: aur
        "\u0906\u0923\u093f", # Marathi: ani
    ],
    ids=["english", "hindi", "marathi"],
)
def test_multilingual_cross_department_complaints_require_human_review(connector):
    roads = _entry(jurisdiction=["Fresh Ward"]).model_copy(
        update={
            "category_id": "FRESH-ROADS",
            "category": "Roads & Public Works",
            "subcategory": "Potholes and road damage",
            "department_id": "DEPT-ROADS",
            "department": "Roads Department",
            "keywords": ["road damage", "pothole"],
        }
    )
    electricity = _entry(jurisdiction=["Fresh Ward"]).model_copy(
        update={
            "category_id": "FRESH-ELECTRICITY",
            "category": "Electricity",
            "subcategory": "Power supply and electrical hazard",
            "department_id": "DEPT-ELECTRICITY",
            "department": "Electricity Department",
            "keywords": ["exposed wire", "electricity"],
        }
    )

    decision = evaluate_policy(
        _input(
            f"Road {connector} exposed wire reported in Fresh Ward",
            "Fresh Ward",
            suggested_category="Roads & Public Works",
        ),
        [roads, electricity],
        [
            DepartmentDirectoryPolicyEntry(
                department_id="DEPT-ROADS",
                department="Roads Department",
                jurisdiction=["Fresh Ward"],
            ),
            DepartmentDirectoryPolicyEntry(
                department_id="DEPT-ELECTRICITY",
                department="Electricity Department",
                jurisdiction=["Fresh Ward"],
            ),
        ],
    )

    assert decision.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert decision.requires_human_review is True
    assert decision.department_assigned is None
    assert any(
        "multiple distinct departments" in item.lower()
        for item in (decision.policy_evidence or [])
    )
def test_duplicate_detection_compares_only_judging_session_grievances(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    import models
    from database import Base
    from duplicate_detection_agent.detector import check_duplicate_candidates

    engine = create_engine(f"sqlite:///{tmp_path / 'judging_duplicate.db'}")
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    import duplicate_detection_agent.detector as detector
    monkeypatch.setattr(
        detector,
        "get_case_memory_config",
        lambda: SimpleNamespace(embedding_model_name="isolated-test-model"),
    )

    class FakeEmbedder:
        model_name = "isolated-test-model"
        def encode(self, texts):
            return [[1.0, 0.0] for _ in texts]

    with factory() as db:
        first = models.Grievance(
            grievance_id="JDG-FIRST",
            complaint_text="Fresh water pipe leak at Evaluation Ward",
            location="Evaluation Ward",
            category="Fresh Category",
            department="Pending Policy Check",
            status="Registered",
        )
        second = models.Grievance(
            grievance_id="JDG-SECOND",
            complaint_text="Fresh water pipe leak at Evaluation Ward",
            location="Evaluation Ward",
            category="Fresh Category",
            department="Pending Policy Check",
            status="Registered",
        )
        db.add_all([first, second])
        db.commit()
        db.refresh(second)

        result = check_duplicate_candidates(
            db,
            second,
            models,
            embedder=FakeEmbedder(),
        )

        assert result["status"] == "POSSIBLE_DUPLICATE"
        assert {candidate.matched_grievance_id for candidate in result["candidates"]} == {
            "JDG-FIRST"
        }
