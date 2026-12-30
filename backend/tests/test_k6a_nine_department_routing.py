from __future__ import annotations

from datetime import datetime, timezone

import pytest

from judging_policy_setup import (
    build_evaluation_category_records,
    build_evaluation_directory_records,
)
from policy_agent.engine import evaluate_policy
from policy_agent.schemas import (
    CategoryMasterRecordInput,
    DepartmentDirectoryPolicyEntry,
    PolicyEvaluationInput,
)


LOCATION = "Demo Village, Nanded district, Maharashtra"


def _records():
    categories = [
        CategoryMasterRecordInput.model_validate(record)
        for record in build_evaluation_category_records()
    ]
    directory = [
        DepartmentDirectoryPolicyEntry.model_validate(record)
        for record in build_evaluation_directory_records()
    ]
    return categories, directory


NINE_CASES = [
    (
        "Drinking water has not been supplied in Demo Village for five days.",
        "EVAL-CAT-WATER-001",
        "Water Supply",
        "Water Supply Interruption",
        "EVAL-DEPT-WATER",
        3,
    ),
    (
        "Multiple potholes have damaged the main road in Demo Village.",
        "EVAL-CAT-ROADS-001",
        "Roads & Public Works",
        "Potholes and road damage",
        "EVAL-DEPT-ROADS",
        5,
    ),
    (
        "Waste collection has stopped and garbage is accumulating in Demo Village.",
        "EVAL-CAT-SANITATION-001",
        "Sanitation",
        "Waste collection and dumping",
        "EVAL-DEPT-SANITATION",
        3,
    ),
    (
        "Repeated power supply interruptions are affecting households in Demo Village.",
        "EVAL-CAT-ELECTRICITY-001",
        "Electricity",
        "Power supply and electrical hazard",
        "EVAL-DEPT-ELECTRICITY",
        2,
    ),
    (
        "Farmers in Demo Village need agricultural extension and irrigation support.",
        "EVAL-CAT-AGRICULTURE-001",
        "Agriculture",
        "Agricultural extension and irrigation support",
        "EVAL-DEPT-AGRICULTURE",
        7,
    ),
    (
        "Residents of Demo Village are facing difficulty accessing public health facility services.",
        "EVAL-CAT-HEALTH-001",
        "Health",
        "Public health facility access",
        "EVAL-DEPT-HEALTH",
        5,
    ),
    (
        "The government school in Demo Village needs infrastructure maintenance.",
        "EVAL-CAT-EDUCATION-001",
        "Education",
        "School infrastructure and service",
        "EVAL-DEPT-EDUCATION",
        7,
    ),
    (
        "A blocked storm-water drain is causing water accumulation in Demo Village.",
        "EVAL-CAT-DRAINAGE-001",
        "Drainage",
        "Blocked drains and storm-water flooding",
        "EVAL-DEPT-DRAINAGE",
        3,
    ),
    (
        "Streetlights are not functioning on the main road in Demo Village.",
        "EVAL-CAT-STREETLIGHT-001",
        "Street Lighting",
        "Defective streetlight",
        "EVAL-DEPT-STREETLIGHT",
        4,
    ),
]


@pytest.mark.parametrize(
    (
        "complaint",
        "category_id",
        "category",
        "subcategory",
        "department_id",
        "sla_days",
    ),
    NINE_CASES,
)
def test_nine_department_routing(
    complaint,
    category_id,
    category,
    subcategory,
    department_id,
    sla_days,
):
    categories, directory = _records()
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint=complaint,
            location=LOCATION,
            suggested_category=category,
            citizen_confirmed=True,
            registration_timestamp=datetime.now(timezone.utc),
        ),
        categories,
        directory,
    )

    assert decision.category_id == category_id
    assert decision.validated_category == category
    assert decision.subcategory == subcategory
    assert decision.department_id == department_id
    assert decision.department_assigned is not None
    assert decision.policy_status == "APPROVED"
    assert decision.requires_human_review is False
    assert decision.sla_days == sla_days
    assert decision.due_at is not None


def test_unknown_category_remains_human_review():
    categories, directory = _records()
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="An entirely unfamiliar interplanetary civic complaint",
            location=LOCATION,
            suggested_category="Unrecognized Evaluation Category",
            citizen_confirmed=True,
        ),
        categories,
        directory,
    )
    assert decision.policy_status in {"CATEGORY_NOT_FOUND", "MASTER_DATA_UNAVAILABLE"}
    assert decision.requires_human_review is True


def test_out_of_jurisdiction_remains_human_review():
    categories, directory = _records()
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="The main road is damaged.",
            location="Ward 99, Outside Evaluation Jurisdiction",
            suggested_category="Roads & Public Works",
            citizen_confirmed=True,
        ),
        categories,
        directory,
    )
    assert decision.requires_human_review is True
    assert decision.policy_status in {
        "HUMAN_REVIEW_REQUIRED",
        "JURISDICTION_UNVERIFIED",
        "CATEGORY_NOT_FOUND",
    }
    assert decision.department_assigned is None


def test_ambiguous_multi_department_complaint_remains_human_review():
    categories, directory = _records()
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint=(
                "The school road has potholes, blocked drainage, and streetlights "
                "are not working in Demo Village."
            ),
            location=LOCATION,
            suggested_category="Roads & Public Works",
            citizen_confirmed=True,
        ),
        categories,
        directory,
    )
    assert decision.requires_human_review is True
    assert decision.policy_status in {
        "HUMAN_REVIEW_REQUIRED",
        "JURISDICTION_UNVERIFIED",
        "CATEGORY_NOT_FOUND",
    }


@pytest.mark.parametrize("is_sensitive", [True])
@pytest.mark.parametrize("identity_hiding", [True, False])
def test_sensitive_and_identity_protected_cases_remain_human_review(
    is_sensitive,
    identity_hiding,
):
    categories, directory = _records()
    categories = [
        record.model_copy(update={"identity_hiding_required": identity_hiding})
        if record.category_id == "EVAL-CAT-WATER-001"
        else record
        for record in categories
    ]
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="A confidential personal water service complaint.",
            location=LOCATION,
            suggested_category="Water Supply",
            is_sensitive=is_sensitive,
            citizen_confirmed=True,
        ),
        categories,
        directory,
    )
    assert decision.requires_human_review is True
    assert decision.policy_status == "HUMAN_REVIEW_REQUIRED"


def test_all_category_specific_slas(monkeypatch):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    monkeypatch.setenv("JUDGING_SLA_DAYS", "3")
    categories, directory = _records()
    expected = {
        "EVAL-CAT-WATER-001": 3,
        "EVAL-CAT-ROADS-001": 5,
        "EVAL-CAT-SANITATION-001": 3,
        "EVAL-CAT-ELECTRICITY-001": 2,
        "EVAL-CAT-AGRICULTURE-001": 7,
        "EVAL-CAT-HEALTH-001": 5,
        "EVAL-CAT-EDUCATION-001": 7,
        "EVAL-CAT-DRAINAGE-001": 3,
        "EVAL-CAT-STREETLIGHT-001": 4,
    }
    for category in categories:
        result = evaluate_policy(
            PolicyEvaluationInput(
                original_complaint=(
                    f"{category.subcategory} in "
                    f"{LOCATION}"
                ),
                location=LOCATION,
                suggested_category=category.category,
                citizen_confirmed=True,
            ),
            [category],
            directory,
        )
        assert result.category_id == category.category_id
        assert result.sla_days == expected[category.category_id]
        assert result.due_at is not None


def test_missing_category_sla_uses_global_fallback(monkeypatch):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    monkeypatch.setenv("JUDGING_SLA_DAYS", "9")
    entry = CategoryMasterRecordInput(
        category_id="FALLBACK-CAT",
        category="Roads & Public Works",
        subcategory="Potholes and road damage",
        department_id="EVAL-DEPT-ROADS",
        department="Roads & Public Works Evaluation Desk",
        jurisdiction=[LOCATION],
        sla_days=1,
        sensitive=False,
        identity_hiding_required=False,
        keywords=["pothole", "road damage"],
    )
    entry = entry.model_copy(update={"sla_days": 0})
    directory = DepartmentDirectoryPolicyEntry(
        department_id="EVAL-DEPT-ROADS",
        department="Roads & Public Works Evaluation Desk",
        jurisdiction=[LOCATION],
    )
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="Potholes have damaged the road in Demo Village.",
            location=LOCATION,
            suggested_category="Roads & Public Works",
            citizen_confirmed=True,
        ),
        [entry],
        [directory],
    )
    assert decision.sla_days == 9
    assert decision.due_at is not None
    assert any("FALLBACK" in item for item in decision.policy_evidence)


@pytest.mark.parametrize("invalid_sla", [None, 0, -1, 366])
def test_invalid_category_sla_without_valid_fallback_is_unavailable(
    monkeypatch,
    invalid_sla,
):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    monkeypatch.delenv("JUDGING_SLA_DAYS", raising=False)
    entry = CategoryMasterRecordInput.model_validate(
        {
            "category_id": "INVALID-SLA-CAT",
            "category": "Roads & Public Works",
            "subcategory": "Potholes and road damage",
            "department_id": "EVAL-DEPT-ROADS",
            "department": "Roads & Public Works Evaluation Desk",
            "jurisdiction": [LOCATION],
            "sla_days": 1,
            "sensitive": False,
            "identity_hiding_required": False,
            "keywords": ["pothole", "road damage"],
        }
    )
    entry = entry.model_copy(update={"sla_days": invalid_sla})
    directory = DepartmentDirectoryPolicyEntry(
        department_id="EVAL-DEPT-ROADS",
        department="Roads & Public Works Evaluation Desk",
        jurisdiction=[LOCATION],
    )
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="Potholes have damaged the road in Demo Village.",
            location=LOCATION,
            suggested_category="Roads & Public Works",
            citizen_confirmed=True,
        ),
        [entry],
        [directory],
    )
    assert decision.sla_days is None
    assert decision.due_at is None


@pytest.mark.parametrize(
    ("complaint", "suggested"),
    [
        (
            "Roads and exposed electricity wiring must be reviewed in Demo Village.",
            "Roads & Public Works",
        ),
        (
            "There is no drinking water and the drain is blocked in Demo Village.",
            "Water Supply",
        ),
    ],
)
def test_roads_electricity_and_water_drainage_remain_human_review(
    complaint,
    suggested,
):
    categories, directory = _records()
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint=complaint,
            location=LOCATION,
            suggested_category=suggested,
            citizen_confirmed=True,
        ),
        categories,
        directory,
    )
    assert decision.requires_human_review is True
    assert decision.department_assigned is None
    assert any(
        "multiple distinct departments" in evidence.lower()
        for evidence in (decision.policy_evidence or [])
    )


@pytest.mark.parametrize(
    ("complaint", "category"),
    [
        ("Potholes have damaged the road in Demo Village.", "Roads & Public Works"),
        ("Repeated power outages affect households in Demo Village.", "Electricity"),
    ],
)
def test_normal_single_department_cases_are_not_ambiguous(
    complaint,
    category,
):
    categories, directory = _records()
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint=complaint,
            location=LOCATION,
            suggested_category=category,
            citizen_confirmed=True,
        ),
        categories,
        directory,
    )
    assert decision.requires_human_review is False
    assert decision.policy_status == "APPROVED"
