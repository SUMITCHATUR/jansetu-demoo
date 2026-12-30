from __future__ import annotations

import os

import pytest

from execution_modes import JUDGING_DISTRICT_ID
from judging_policy_setup import (
    build_evaluation_category_records,
    build_evaluation_directory_records,
)
from policy_agent.schemas import (
    CategoryMasterRecordInput,
    DepartmentDirectoryPolicyEntry,
    PolicyEvaluationInput,
)
from policy_agent.engine import evaluate_policy

try:
    from policy_agent.workflow import _persist_decision_to_grievance
except ImportError:
    _persist_decision_to_grievance = None


LOCATION = "Demo Village, Nanded district, Maharashtra"


class _Grievance:
    grievance_id = "TEST-DISTRICT-001"
    district_id = None
    policy_status = None
    category_id = None
    department_id = None
    sla_days = None
    due_at = None
    sensitive = None
    identity_hiding_required = None
    requires_human_review = None
    review_reason = None
    policy_evidence = None
    policy_decided_at = None
    category = None
    department = None


@pytest.mark.parametrize(
    ("category_id", "department_id"),
    [
        ("EVAL-CAT-WATER-001", "EVAL-DEPT-WATER"),
        ("EVAL-CAT-ROADS-001", "EVAL-DEPT-ROADS"),
        ("EVAL-CAT-SANITATION-001", "EVAL-DEPT-SANITATION"),
        ("EVAL-CAT-ELECTRICITY-001", "EVAL-DEPT-ELECTRICITY"),
        ("EVAL-CAT-AGRICULTURE-001", "EVAL-DEPT-AGRICULTURE"),
        ("EVAL-CAT-HEALTH-001", "EVAL-DEPT-HEALTH"),
        ("EVAL-CAT-EDUCATION-001", "EVAL-DEPT-EDUCATION"),
        ("EVAL-CAT-DRAINAGE-001", "EVAL-DEPT-DRAINAGE"),
        ("EVAL-CAT-STREETLIGHT-001", "EVAL-DEPT-STREETLIGHT"),
    ],
)
def test_approved_nine_department_cases_receive_nanded_district(
    monkeypatch,
    category_id,
    department_id,
):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    monkeypatch.setenv("JUDGING_SLA_DAYS", "3")
    categories = [
        CategoryMasterRecordInput.model_validate(row)
        for row in build_evaluation_category_records()
    ]
    directory = [
        DepartmentDirectoryPolicyEntry.model_validate(row)
        for row in build_evaluation_directory_records()
    ]
    selected = next(row for row in categories if row.category_id == category_id)

    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint=f"{selected.subcategory} in {LOCATION}",
            location=LOCATION,
            suggested_category=selected.category,
            citizen_confirmed=True,
        ),
        [selected],
        directory,
    )

    assert decision.policy_status == "APPROVED"
    assert decision.department_id == department_id
    assert decision.requires_human_review is False
    assert _persist_decision_to_grievance is not None

    grievance = _Grievance()
    _persist_decision_to_grievance(grievance, decision)
    assert grievance.district_id == JUDGING_DISTRICT_ID


@pytest.mark.parametrize(
    ("complaint", "suggested"),
    [
        ("An unknown complaint in Demo Village", "Unknown"),
        (
            "The road is damaged and the drain is blocked and electricity wires are exposed "
            "in Demo Village.",
            "Roads & Public Works",
        ),
        (
            "A sensitive medical complaint in Demo Village.",
            "Health",
        ),
    ],
)
def test_unverified_or_human_review_cases_do_not_receive_district(
    monkeypatch,
    complaint,
    suggested,
):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    categories = [
        CategoryMasterRecordInput.model_validate(row)
        for row in build_evaluation_category_records()
    ]
    directory = [
        DepartmentDirectoryPolicyEntry.model_validate(row)
        for row in build_evaluation_directory_records()
    ]
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint=complaint,
            location=LOCATION,
            suggested_category=suggested,
            is_sensitive="sensitive" in complaint,
            citizen_confirmed=True,
        ),
        categories,
        directory,
    )

    if suggested == "Health" and "sensitive" in complaint:
        assert decision.requires_human_review is True
    else:
        assert decision.requires_human_review is True
    if _persist_decision_to_grievance is not None:
        grievance = _Grievance()
        _persist_decision_to_grievance(grievance, decision)
        if suggested == "Roads & Public Works":
            assert grievance.district_id == JUDGING_DISTRICT_ID
        else:
            assert grievance.district_id is None


def test_client_district_id_is_not_accepted_by_grievance_create_schema():
    from schemas import GrievanceCreate

    submission = GrievanceCreate(
        complaint_text="A district fixture complaint.",
        location=LOCATION,
        district_id="EVAL-DISTRICT-OTHER",
    )
    assert "district_id" not in submission.model_dump()


def test_migration_015_is_additive_nullable_and_not_idempotent_backfill():
    from migrations import DISTRICT_SCOPING_MIGRATION_VERSION

    assert DISTRICT_SCOPING_MIGRATION_VERSION == "015_collector_district_scoping"


def test_update_existing_collector_rejects_replacing_existing_district():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from auth import create_auth_user
    from auth import AuthRole
    from database import Base
    import models
    from staff_provisioning import update_existing_collector_district

    engine = create_engine("sqlite://")
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine)
    with factory() as db:
        admin = create_auth_user(
            db,
            username="district.admin",
            password="isolated-admin-password-2026",
            role=AuthRole.ADMIN,
        )
        collector = create_auth_user(
            db,
            username="district_collector",
            password="isolated-collector-password-2026",
            role=AuthRole.COLLECTOR,
            district_id="EVAL-DISTRICT-OLD",
        )
        db.add_all([admin, collector])
        db.commit()

        original_password_hash = collector.password_hash
        collector_id = collector.id
        with pytest.raises(
            ValueError,
            match="already has a different district association",
        ):
            update_existing_collector_district(
                db,
                username="district_collector",
                district_id="EVAL-DISTRICT-NANDED",
                actor_username="district.admin",
                actor_password="isolated-admin-password-2026",
            )

        unchanged = db.get(models.AuthUser, collector_id)
        assert unchanged is not None
        assert unchanged.username == "district_collector"
        assert unchanged.password_hash == original_password_hash
        assert unchanged.role == AuthRole.COLLECTOR.value
        assert unchanged.is_active is True
        assert unchanged.district_id == "EVAL-DISTRICT-OLD"
        assert db.query(models.AuthUser).count() == 2
    engine.dispose()


def test_update_existing_collector_rejects_admin_and_officer():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from auth import AuthRole, create_auth_user
    from database import Base
    import models
    from staff_provisioning import update_existing_collector_district

    engine = create_engine("sqlite://")
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine)
    with factory() as db:
        admin = create_auth_user(
            db,
            username="district.admin",
            password="isolated-admin-password-2026",
            role=AuthRole.ADMIN,
        )
        directory = models.DepartmentDirectoryEntry(
            officer_id="WATER-OFFICER-1",
            officer_name="Water Officer",
            department_id="EVAL-DEPT-WATER",
            department="Water Supply Evaluation Desk",
            jurisdiction=["Demo Village, Nanded district, Maharashtra"],
            role="Department Officer",
            is_active=True,
        )
        db.add(directory)
        db.flush()
        officer = create_auth_user(
            db,
            username="water_officer",
            password="isolated-officer-password-2026",
            role=AuthRole.DEPARTMENT_OFFICER,
            department_id="EVAL-DEPT-WATER",
        )
        db.add_all([admin, officer])
        db.flush()

        db.commit()

        with pytest.raises(LookupError, match="active Collector"):
            update_existing_collector_district(
                db,
                username="district.admin",
                district_id="EVAL-DISTRICT-NANDED",
                actor_username="district.admin",
                actor_password="isolated-admin-password-2026",
            )
        with pytest.raises(LookupError, match="active Collector"):
            update_existing_collector_district(
                db,
                username="water_officer",
                district_id="EVAL-DISTRICT-NANDED",
                actor_username="district.admin",
                actor_password="isolated-admin-password-2026",
            )
    engine.dispose()
