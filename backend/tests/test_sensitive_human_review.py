from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sys

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_AI_AGENTS_DIR = _BACKEND_DIR.parent / "ai-agents"
for _path in (str(_BACKEND_DIR), str(_AI_AGENTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import models  # noqa: E402
from auth import AuthRole, AuthenticatedPrincipal  # noqa: E402
from authz import (  # noqa: E402
    collector_review_response,
    get_authorized_grievance,
)
from database import Base  # noqa: E402
from main import get_all_grievances  # noqa: E402
from policy_agent.engine import evaluate_policy  # noqa: E402
from policy_agent.importer import (  # noqa: E402
    get_active_master_provenance,
    parse_and_validate_dataset,
)
from policy_agent.schemas import (  # noqa: E402
    CategoryMasterRecordInput,
    DepartmentDirectoryPolicyEntry,
    PolicyEvaluationInput,
)
from policy_agent.workflow import ConfirmedGrievanceWorkflow  # noqa: E402
from policy_router import (  # noqa: E402
    admin_get_grievance,
    admin_list_grievances,
    get_policy_decision,
)


NOW = datetime.now(timezone.utc)
GRIEVANCE_ID = "GRV-P12-SYNTH-001"
SAFE_POLICY_SOURCE = "organizer-pack/grievance_category_master.csv"
SAFE_POLICY_VERSION = "organizer-pack-v1"
SIMULATED_COMPLAINT = (
    "SIMULATED_DEMO: exposed electrical wire beside a public walkway in Ward 4; "
    "no person or personal details."
)


@pytest.fixture
def sensitive_db(tmp_path):
    test_engine = create_engine(
        f"sqlite:///{tmp_path / 'sensitive-human-review-test.db'}"
    )
    Base.metadata.create_all(bind=test_engine)
    test_db = sessionmaker(bind=test_engine, autoflush=False)()
    try:
        yield test_db
    finally:
        test_db.close()
        test_engine.dispose()


def _organizer_sensitive_category(*, sensitive=True, identity_hiding=True):
    return CategoryMasterRecordInput(
        category_id="C010",
        category="Street Lighting and Electricity",
        subcategory="Exposed wire / electrical hazard",
        department_id="D005",
        department="Electricity Distribution Department",
        jurisdiction=["Ward 4"],
        sla_days=1,
        sensitive=sensitive,
        identity_hiding_required=identity_hiding,
        auto_resolution_allowed=False,
        keywords=["exposed wire", "electrical hazard"],
    )


def _contradictory_category():
    return CategoryMasterRecordInput.model_construct(
        category_id="C010",
        category="Street Lighting and Electricity",
        subcategory="Exposed wire / electrical hazard",
        department_id="D005",
        department="Electricity Distribution Department",
        jurisdiction=["Ward 4"],
        sla_days=1,
        sensitive=True,
        identity_hiding_required=True,
        auto_resolution_allowed=True,
        keywords=["exposed wire", "electrical hazard"],
    )


def _policy_input(*, location="Ward 4", is_sensitive=False):
    return PolicyEvaluationInput(
        grievance_id=GRIEVANCE_ID,
        original_complaint=SIMULATED_COMPLAINT,
        problem="Exposed electrical wire",
        suggested_category="Exposed wire / electrical hazard",
        citizen_category="Exposed wire / electrical hazard",
        location=location,
        is_sensitive=is_sensitive,
        citizen_confirmed=True,
        registration_timestamp=NOW,
    )


def _directory_entry():
    return DepartmentDirectoryPolicyEntry(
        department_id="D005",
        department="Electricity Distribution Department",
        jurisdiction=["Ward 4"],
    )


def _seed_sensitive_fixture(db, *, sensitive=True, identity_hiding=True):
    dataset = models.CategoryMasterDataset(
        filename="grievance_category_master.csv",
        source_format="csv",
        raw_content="synthetic test fixture only",
        field_mapping={
            "_dataset_source": SAFE_POLICY_SOURCE,
            "_dataset_version": SAFE_POLICY_VERSION,
        },
        record_count=1,
        uploaded_by="isolated-test",
        is_active=True,
    )
    db.add(dataset)
    db.flush()
    db.add(
        models.CategoryMasterEntry(
            dataset_id=dataset.id,
            category_id="C010",
            category="Street Lighting and Electricity",
            subcategory="Exposed wire / electrical hazard",
            department_id="D005",
            department="Electricity Distribution Department",
            jurisdiction=["Ward 4"],
            sla_days=1,
            sensitive=sensitive,
            identity_hiding_required=identity_hiding,
            auto_resolution_allowed=False,
            keywords=["exposed wire", "electrical hazard"],
            is_active=True,
        )
    )
    db.add(
        models.DepartmentDirectoryEntry(
            officer_id="OFF-SYNTHETIC-REVIEW",
            officer_name="Synthetic Review Desk",
            department_id="D005",
            department="Electricity Distribution Department",
            jurisdiction=["Ward 4"],
            is_active=True,
        )
    )
    grievance = models.Grievance(
        grievance_id=GRIEVANCE_ID,
        complaint_text=SIMULATED_COMPLAINT,
        location="Ward 4",
        citizen_category="Exposed wire / electrical hazard",
        category="Pending Classification",
        department="Pending Policy Check",
        status="Registered",
        data_origin="SIMULATED_DEMO",
        demo_scenario_key="phase-p12-sensitive-review-v1",
        sensitive=False,
        identity_hiding_required=False,
        requires_human_review=False,
        policy_status=None,
        created_at=NOW,
        district_id="DISTRICT-SYNTHETIC",
    )
    db.add(grievance)
    db.add(
        models.AuditLog(
            action="DEMO_SCENARIO_CREATED",
            entity_type="grievance",
            entity_id=GRIEVANCE_ID,
            performed_by="isolated-test-fixture",
            details=(
                "classification=SIMULATED_DEMO; data_origin=SIMULATED_DEMO; "
                "scenario=phase-p12-sensitive-review-v1"
            ),
        )
    )
    db.flush()
    return grievance


def _no_op_observation(*_args, **_kwargs):
    @contextmanager
    def context():
        class NoopObservation:
            def update(self, **_updates):
                pass

        yield NoopObservation()

    return context()


@pytest.mark.parametrize(
    ("sensitive", "identity_hiding", "expected_sensitive", "expected_identity"),
    [
        (True, False, True, False),
        (False, True, False, True),
        (True, True, True, True),
    ],
)
def test_sensitive_and_identity_protection_flags_route_to_human_review(
    sensitive,
    identity_hiding,
    expected_sensitive,
    expected_identity,
):
    decision = evaluate_policy(
        _policy_input(),
        [
            _organizer_sensitive_category(
                sensitive=sensitive,
                identity_hiding=identity_hiding,
            )
        ],
        [_directory_entry()],
    )

    assert decision.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert decision.requires_human_review
    assert decision.is_sensitive is expected_sensitive
    assert decision.identity_hiding_required is expected_identity
    assert not decision.auto_resolution_allowed


def test_contradictory_auto_resolution_permission_fails_closed():
    decision = evaluate_policy(
        _policy_input(),
        [_contradictory_category()],
        [_directory_entry()],
    )

    assert decision.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert decision.requires_human_review
    assert decision.is_sensitive
    assert decision.identity_hiding_required
    assert not decision.auto_resolution_allowed


@pytest.mark.parametrize("missing_flag", ["sensitive", "identity_hiding"])
def test_missing_sensitivity_metadata_is_rejected(missing_flag):
    row = {
        "category_id": "C010",
        "category": "Street Lighting and Electricity",
        "subcategory": "Exposed wire / electrical hazard",
        "department_id": "D005",
        "department": "Electricity Distribution Department",
        "sla_days": 1,
        "sensitive": "True",
        "identity_hiding": "True",
    }
    row.pop(missing_flag)

    records, report = parse_and_validate_dataset(
        json.dumps([row]),
        "json",
    )

    assert records == []
    assert not report.valid
    assert f"{'identity_hiding_required' if missing_flag == 'identity_hiding' else 'sensitive'}" in (
        " ".join(report.errors[0].errors)
    )


@pytest.mark.parametrize(
    ("field", "value"),
    [("sensitive", "not-a-boolean"), ("identity_hiding", "unknown")],
)
def test_invalid_sensitivity_metadata_is_rejected(field, value):
    row = {
        "category_id": "C010",
        "category": "Street Lighting and Electricity",
        "subcategory": "Exposed wire / electrical hazard",
        "department_id": "D005",
        "department": "Electricity Distribution Department",
        "sla_days": 1,
        "sensitive": "True",
        "identity_hiding": "True",
    }
    row[field] = value

    records, report = parse_and_validate_dataset(
        json.dumps([row]),
        "json",
    )

    assert records == []
    assert not report.valid
    assert report.errors


def test_active_policy_source_and_version_are_available_for_review(sensitive_db):
    dataset = models.CategoryMasterDataset(
        filename="legacy-name.csv",
        source_format="csv",
        raw_content="synthetic only",
        field_mapping={
            "_dataset_source": SAFE_POLICY_SOURCE,
            "_dataset_version": SAFE_POLICY_VERSION,
        },
        record_count=1,
        uploaded_by="isolated-test",
        is_active=True,
    )
    sensitive_db.add(dataset)
    sensitive_db.flush()

    assert get_active_master_provenance(sensitive_db, models) == {
        "source": SAFE_POLICY_SOURCE,
        "version": SAFE_POLICY_VERSION,
    }


@pytest.mark.parametrize(
    "duplicate_status",
    ["POSSIBLE_DUPLICATE", "NO_DUPLICATE_FOUND"],
)
def test_sensitive_case_never_becomes_auto_eligible_with_duplicate_outcomes(
    sensitive_db,
    duplicate_status,
):
    from action_agent.auto_resolution import assess_auto_resolution_eligibility

    grievance = _seed_sensitive_fixture(sensitive_db)
    policy_input = _policy_input()
    decision = evaluate_policy(
        policy_input,
        [_contradictory_category()],
        [_directory_entry()],
    )

    eligibility = assess_auto_resolution_eligibility(
        grievance=grievance,
        policy_input=policy_input,
        decision=decision.model_copy(update={"auto_resolution_allowed": True}),
        confirmation_consumed=True,
        duplicate_status=duplicate_status,
        duplicate_candidate_count=1 if duplicate_status == "POSSIBLE_DUPLICATE" else 0,
        synthetic=True,
        category_policy_source=SAFE_POLICY_SOURCE,
        category_policy_version=SAFE_POLICY_VERSION,
    )

    assert eligibility.status == "INELIGIBLE"
    assert eligibility.route_to_human_review
    assert "SENSITIVE_CASE" in eligibility.reason_codes
    assert "IDENTITY_HIDING_REQUIRED" in eligibility.reason_codes


def test_sensitive_case_with_unverified_jurisdiction_stays_in_review():
    decision = evaluate_policy(
        _policy_input(location="Unknown Block"),
        [_organizer_sensitive_category()],
        [_directory_entry()],
    )

    assert decision.policy_status == "JURISDICTION_UNVERIFIED"
    assert decision.requires_human_review
    assert decision.is_sensitive
    assert decision.identity_hiding_required
    assert not decision.auto_resolution_allowed


def test_sensitive_synthetic_fixture_skips_rag_and_remains_in_human_review(
    sensitive_db,
    monkeypatch,
):
    import observability
    import policy_agent.workflow as policy_workflow

    grievance = _seed_sensitive_fixture(sensitive_db)
    sensitive_entries = [_organizer_sensitive_category()]
    monkeypatch.setattr(policy_workflow, "observation", _no_op_observation)
    monkeypatch.setattr(observability, "get_langfuse_client", lambda: None)

    def duplicate_check_must_not_run(_self, _state):
        raise AssertionError("Sensitive cases must route before duplicate processing.")

    monkeypatch.setattr(
        ConfirmedGrievanceWorkflow,
        "_duplicate_detection_node",
        duplicate_check_must_not_run,
    )
    workflow = ConfirmedGrievanceWorkflow()
    result = workflow.run(
        _policy_input(),
        sensitive_entries,
        db=sensitive_db,
        grievance=grievance,
        models_module=models,
        synthetic=True,
        confirmation_consumed=True,
        category_policy_source=SAFE_POLICY_SOURCE,
        category_policy_version=SAFE_POLICY_VERSION,
    )

    assert result["case_memory_status"] == (
        "SKIPPED_SENSITIVE_OR_IDENTITY_PROTECTED"
    )
    assert result["decision"].policy_status == "HUMAN_REVIEW_REQUIRED"
    assert result["assigned_status"] == "Under Review"
    assert grievance.status == "Under Review"
    assert grievance.requires_human_review
    assert grievance.sensitive is True
    assert grievance.identity_hiding_required is True
    assert "sensitive" in grievance.review_reason.lower()
    assert "identity" in grievance.review_reason.lower()
    assert "Duplicate detection was unavailable" not in grievance.review_reason
    assert sensitive_db.query(models.AutoResolutionEvidence).count() == 0
    assert sensitive_db.query(models.ActionExecution).filter_by(
        action_name="demo.routine-resolution.v1"
    ).count() == 0
    assert sensitive_db.query(models.StatusHistory).filter_by(
        grievance_pk=grievance.id,
        new_status="Resolved",
    ).count() == 0
    assert sensitive_db.query(models.AuditLog).filter_by(
        action="STATUS_UPDATED",
        entity_id=GRIEVANCE_ID,
    ).one()
    assert result["decision"].review_reason == grievance.review_reason
    persisted_decision = get_policy_decision(
        GRIEVANCE_ID,
        principal=AuthenticatedPrincipal(
            user_id=1,
            username="isolated.admin",
            role=AuthRole.ADMIN,
            department_id=None,
        ),
        db=sensitive_db,
    )
    assert persisted_decision.department_assigned is None
    assert (
        persisted_decision.department_recommended
        == "Electricity Distribution Department"
    )

def test_officer_cannot_access_sensitive_human_review_case(sensitive_db):
    grievance = _seed_sensitive_fixture(sensitive_db)
    grievance.status = "Under Review"
    grievance.sensitive = True
    grievance.identity_hiding_required = True
    sensitive_db.flush()

    officer = AuthenticatedPrincipal(
        user_id=5,
        username="isolated.officer",
        role=AuthRole.DEPARTMENT_OFFICER,
        department_id="D005",
    )

    with pytest.raises(HTTPException) as error:
        get_authorized_grievance(sensitive_db, grievance.grievance_id, officer)

    assert error.value.status_code == 404


def test_unknown_identity_protection_flag_denies_officer_access(sensitive_db):
    grievance = _seed_sensitive_fixture(
        sensitive_db,
        sensitive=False,
        identity_hiding=False,
    )
    grievance.policy_status = "APPROVED"
    grievance.category_id = "C010"
    grievance.department_id = "D005"
    grievance.department = "Pending Policy Check"
    grievance.policy_evidence = [
        "Location 'Ward 4' matches configured jurisdiction 'ward 4'.",
        "Department Directory mapping verified for 'Electricity Distribution Department'.",
    ]
    grievance.sensitive = False
    grievance.identity_hiding_required = None
    sensitive_db.flush()
    officer = AuthenticatedPrincipal(
        user_id=6,
        username="isolated.officer",
        role=AuthRole.DEPARTMENT_OFFICER,
        department_id="D005",
    )

    with pytest.raises(HTTPException) as error:
        get_authorized_grievance(sensitive_db, grievance.grievance_id, officer)

    assert error.value.status_code == 404


def test_collector_review_response_contains_no_sensitive_details(sensitive_db):
    grievance = _seed_sensitive_fixture(sensitive_db)
    grievance.status = "Under Review"
    grievance.sensitive = True
    grievance.identity_hiding_required = True
    grievance.requires_human_review = True
    grievance.policy_status = "HUMAN_REVIEW_REQUIRED"

    response = collector_review_response(grievance).model_dump()

    assert response["grievance_id"] == GRIEVANCE_ID
    assert response["status"] == "Under Review"
    assert response["sensitive"] is True
    assert response["identity_hiding_required"] is True
    assert response["policy_status"] == "HUMAN_REVIEW_REQUIRED"
    assert response["requires_human_review"] is True
    assert "complaint_text" not in response
    assert "location" not in response
    assert "tracking_credential" not in response


def test_admin_review_list_is_minimized_and_detail_has_required_review_metadata(
    sensitive_db,
):
    grievance = _seed_sensitive_fixture(sensitive_db)
    grievance.status = "Under Review"
    grievance.sensitive = True
    grievance.identity_hiding_required = True
    grievance.requires_human_review = True
    grievance.policy_status = "HUMAN_REVIEW_REQUIRED"
    grievance.review_reason = (
        "Sensitive electrical hazard; identity protection requires human review."
    )
    grievance.category_id = "C010"
    grievance.department_id = "D005"
    grievance.category = "Street Lighting and Electricity"
    grievance.department = "Pending Policy Check"
    grievance.policy_evidence = [
        "Location 'Ward 4' matches configured jurisdiction 'ward 4'.",
        "Department Directory mapping verified for 'Electricity Distribution Department'.",
    ]
    sensitive_db.add(
        models.StatusHistory(
            grievance_pk=grievance.id,
            old_status="Registered",
            new_status="Under Review",
            changed_by="AI_SYSTEM",
            note=grievance.review_reason,
        )
    )
    sensitive_db.flush()
    admin = AuthenticatedPrincipal(
        user_id=1,
        username="isolated.admin",
        role=AuthRole.ADMIN,
        department_id=None,
    )

    main_list = get_all_grievances(principal=admin, db=sensitive_db)
    admin_list = admin_list_grievances(principal=admin, db=sensitive_db)
    detail = admin_get_grievance(
        grievance.grievance_id,
        principal=admin,
        db=sensitive_db,
    )
    policy_decision = get_policy_decision(
        grievance.grievance_id,
        principal=admin,
        db=sensitive_db,
    )

    for row in (main_list[0], admin_list[0]):
        assert row.grievance_id == GRIEVANCE_ID
        assert row.status == "Under Review"
        assert "SIMULATED_DEMO" in row.complaint_text or "Sensitive case" in row.complaint_text
        assert SIMULATED_COMPLAINT not in row.complaint_text
        assert row.location is None

    assert detail.grievance_id == GRIEVANCE_ID
    assert detail.category == "Street Lighting and Electricity"
    assert detail.department == "Pending Policy Check"
    assert detail.status == "Under Review"
    assert detail.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert detail.review_reason == grievance.review_reason
    assert detail.sensitive is True
    assert detail.identity_hiding_required is True
    assert policy_decision.department_assigned is None
    assert (
        policy_decision.department_recommended
        == "Electricity Distribution Department"
    )


def test_ambiguous_active_category_mappings_hide_department_recommendation(
    sensitive_db,
):
    grievance = _seed_sensitive_fixture(sensitive_db)
    grievance.status = "Under Review"
    grievance.sensitive = True
    grievance.identity_hiding_required = True
    grievance.requires_human_review = True
    grievance.policy_status = "HUMAN_REVIEW_REQUIRED"
    grievance.category_id = "C010"
    grievance.department_id = "D005"
    grievance.policy_evidence = [
        "Location 'Ward 4' matches configured jurisdiction 'ward 4'.",
        "Department Directory mapping verified for 'Electricity Distribution Department'.",
    ]
    dataset_id = (
        sensitive_db.query(models.CategoryMasterDataset.id)
        .filter_by(is_active=True)
        .one()[0]
    )
    sensitive_db.add(
        models.CategoryMasterEntry(
            dataset_id=dataset_id,
            category_id="C010",
            category="Street Lighting and Electricity",
            subcategory="Exposed wire / electrical hazard",
            department_id="D006",
            department="Conflicting Review Department",
            jurisdiction=["Ward 4"],
            sla_days=1,
            sensitive=True,
            identity_hiding_required=True,
            auto_resolution_allowed=False,
            keywords=["exposed wire"],
            is_active=True,
        )
    )
    sensitive_db.flush()
    admin = AuthenticatedPrincipal(
        user_id=1,
        username="isolated.admin",
        role=AuthRole.ADMIN,
        department_id=None,
    )

    decision = get_policy_decision(
        grievance.grievance_id,
        principal=admin,
        db=sensitive_db,
    )

    assert decision.department_assigned is None
    assert decision.department_recommended is None
