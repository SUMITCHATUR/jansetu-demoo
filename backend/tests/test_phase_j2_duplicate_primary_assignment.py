from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import models
from conftest import authorize_test_admin
from database import Base, get_db
from duplicate_detection_agent.detector import CONFIRMED_RELATED_INCIDENT


@pytest.fixture
def phase_j2_environment(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'phase_j2.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(
        autocommit=False,
        autoflush=False,
        bind=engine,
    )
    from main import app

    def override_get_db():
        with session_factory() as db:
            yield db

    previous_lifespan = app.router.lifespan_context
    previous_overrides = app.dependency_overrides.copy()
    app.router.lifespan_context = lambda _app: _isolated_lifespan()
    app.dependency_overrides[get_db] = override_get_db
    monkeypatch.setenv("AUTH_TOKEN_SECRET", "test-only-phase-j2-signing-secret")
    try:
        with TestClient(app) as client:
            yield client, session_factory
    finally:
        app.router.lifespan_context = previous_lifespan
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)
        engine.dispose()


from contextlib import asynccontextmanager


@asynccontextmanager
async def _isolated_lifespan():
    yield


def _seed_group(
    db,
    *,
    primary_sensitive=False,
    identity_hidden=False,
    category_jurisdiction=("Evaluation Ward",),
):
    now = datetime.now(timezone.utc)
    grievances = [
        models.Grievance(
            grievance_id="GRV-BEAB8579",
            complaint_text="Fresh water interruption in evaluation ward",
            location="Evaluation Ward",
            category="Water Supply",
            department="Water Supply Evaluation Desk",
            department_id="EVAL-DEPT-WATER",
            category_id="CAT-WATER-INTERRUPTION",
            policy_status="APPROVED",
            sla_days=3,
            due_at=now + timedelta(days=3),
            sla_status="ON_TRACK",
            status="Under Review",
            requires_human_review=True,
            sensitive=primary_sensitive,
            identity_hiding_required=identity_hidden,
            review_reason="Possible related grievance(s) require officer review.",
        ),
        models.Grievance(
            grievance_id="GRV-DF83DD75",
            complaint_text="Fresh water interruption nearby",
            location="Evaluation Ward",
            category="Water Supply",
            department="Water Supply Evaluation Desk",
            department_id="EVAL-DEPT-WATER",
            category_id="CAT-WATER-INTERRUPTION",
            policy_status="APPROVED",
            sla_days=3,
            due_at=now + timedelta(days=3),
            sla_status="ON_TRACK",
            status="Under Review",
            requires_human_review=True,
            sensitive=False,
            identity_hiding_required=False,
            review_reason="Possible related grievance(s) require officer review.",
        ),
        models.Grievance(
            grievance_id="GRV-F72A9139",
            complaint_text="Fresh water supply disruption nearby",
            location="Evaluation Ward",
            category="Water Supply",
            department="Water Supply Evaluation Desk",
            department_id="EVAL-DEPT-WATER",
            category_id="CAT-WATER-INTERRUPTION",
            policy_status="APPROVED",
            sla_days=3,
            due_at=now + timedelta(days=3),
            sla_status="ON_TRACK",
            status="Under Review",
            requires_human_review=True,
            sensitive=False,
            identity_hiding_required=False,
            review_reason="Possible related grievance(s) require officer review.",
        ),
    ]
    db.add_all(grievances)

    dataset = models.CategoryMasterDataset(
        filename="evaluation.json",
        source_format="json",
        raw_content='[]',
        record_count=1,
        is_active=True,
        uploaded_by="evaluation-admin",
    )
    db.add(dataset)
    db.flush()
    db.add(
        models.CategoryMasterEntry(
            dataset_id=dataset.id,
            category_id="CAT-WATER-INTERRUPTION",
            category="Water Supply",
            subcategory="Water Supply Interruption",
            department_id="EVAL-DEPT-WATER",
            department="Water Supply Evaluation Desk",
            jurisdiction=list(category_jurisdiction) if category_jurisdiction is not None else None,
            sla_days=3,
            sensitive=False,
            identity_hiding_required=False,
            is_active=True,
        )
    )
    db.add(
        models.DepartmentDirectoryEntry(
            officer_id="EVAL-OFFICER-WATER",
            officer_name="Evaluation Water Desk",
            department_id="EVAL-DEPT-WATER",
            department="Water Supply Evaluation Desk",
            jurisdiction=["Evaluation Ward"],
            role="Department Officer",
            contact_channel="DEV_MOCK_ADAPTER",
            is_active=True,
        )
    )

    group = models.IncidentGroup(
        group_id="INC-489C47C0",
        created_by="test.admin",
    )
    db.add(group)
    db.flush()
    for grievance_id in (
        "GRV-BEAB8579",
        "GRV-DF83DD75",
        "GRV-F72A9139",
    ):
        db.add(
            models.ComplaintIncidentRelation(
                incident_group_pk=group.id,
                grievance_id=grievance_id,
            )
        )
    db.add(
        models.DuplicateCandidate(
            pair_key="GRV-BEAB8579|GRV-DF83DD75",
            original_grievance_id="GRV-BEAB8579",
            matched_grievance_id="GRV-DF83DD75",
            semantic_similarity=0.95,
            location_match_score=1.0,
            time_proximity_score=0.9,
            category_match_score=1.0,
            combined_heuristic_score=0.96,
            embedding_model="isolated-test-model",
            review_status=CONFIRMED_RELATED_INCIDENT,
            reviewer_id="test.admin",
            decision_reason="Confirmed evaluation incident.",
            decided_at=now,
        )
    )
    db.add(
        models.DuplicateCandidate(
            pair_key="GRV-BEAB8579|GRV-F72A9139",
            original_grievance_id="GRV-BEAB8579",
            matched_grievance_id="GRV-F72A9139",
            semantic_similarity=0.94,
            location_match_score=1.0,
            time_proximity_score=0.9,
            category_match_score=1.0,
            combined_heuristic_score=0.95,
            embedding_model="isolated-test-model",
            review_status=CONFIRMED_RELATED_INCIDENT,
            reviewer_id="test.admin",
            decision_reason="Confirmed evaluation incident.",
            decided_at=now,
        )
    )
    db.commit()
    return group.group_id


def _select_primary(client, session_factory, grievance_id="GRV-BEAB8579"):
    with session_factory() as db:
        _seed_group(db)
    authorize_test_admin(client, session_factory)
    response = client.post(
        "/admin/incident-groups/INC-489C47C0/select-primary",
        json={
            "primary_grievance_id": grievance_id,
            "reason": "Primary complaint has the earliest complete incident record.",
        },
    )
    assert response.status_code == 200, response.text
    return response


def _complete_primary_review(client, grievance_id="GRV-BEAB8579"):
    response = client.post(
        f"/admin/grievances/{grievance_id}/complete-review",
        json={"note": "Explicit human review completed for primary assignment."},
    )
    assert response.status_code == 200, response.text
    return response


def test_confirmed_primary_selection_and_assignment_only_primary(phase_j2_environment):
    client, session_factory = phase_j2_environment
    _select_primary(client, session_factory)
    _complete_primary_review(client)
    response = client.post(
        "/admin/incident-groups/INC-489C47C0/assign-primary",
        json={
            "primary_grievance_id": "GRV-BEAB8579",
            "reason": "Confirmed duplicate review complete; execute primary assignment.",
        },
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["primary_grievance"]["grievance_id"] == "GRV-BEAB8579"
    assert payload["primary_grievance"]["status"] == "Assigned"
    assert payload["primary_grievance"]["department"] == "Water Supply Evaluation Desk"
    assert payload["primary_grievance"]["sla_days"] == 3
    assert set(payload["related_grievance_ids"]) == {
        "GRV-DF83DD75",
        "GRV-F72A9139",
    }
    with session_factory() as db:
        primary = db.query(models.Grievance).filter_by(
            grievance_id="GRV-BEAB8579"
        ).one()
        related = db.query(models.Grievance).filter(
            models.Grievance.grievance_id.in_(payload["related_grievance_ids"])
        ).all()
        assert primary.status == "Assigned"
        assert "Possible related grievance(s) require officer review." in primary.review_reason
        assert all(row.status == "Under Review" for row in related)
        assert all(row.tracking_credential_hash is None or row.tracking_credential_hash for row in related)
        primary_actions = db.query(models.ActionExecution).filter_by(
            grievance_id="GRV-BEAB8579"
        ).count()
        related_actions = db.query(models.ActionExecution).filter(
            models.ActionExecution.grievance_id.in_(payload["related_grievance_ids"])
        ).count()
        assert primary_actions > 0
        assert related_actions == 0
        ai_audits = db.query(models.AuditLog).filter(
            models.AuditLog.action.in_((
                "DEPARTMENT_ASSIGNED",
                "STATUS_UPDATED",
                "NOTIFICATION_DISPATCHED",
            )),
            models.AuditLog.entity_id == "GRV-BEAB8579",
        ).all()
        assert ai_audits
        assert all(row.performed_by == "AI_SYSTEM" for row in ai_audits)


def test_primary_selection_allows_category_without_jurisdiction_restriction(
    phase_j2_environment,
):
    client, session_factory = phase_j2_environment
    with session_factory() as db:
        _seed_group(db, category_jurisdiction=None)
    authorize_test_admin(client, session_factory)
    selected = client.post(
        "/admin/incident-groups/INC-489C47C0/select-primary",
        json={
            "primary_grievance_id": "GRV-BEAB8579",
            "reason": "Category Master has no additional jurisdiction restriction.",
        },
    )
    assert selected.status_code == 200, selected.text
    _complete_primary_review(client)
    assigned = client.post(
        "/admin/incident-groups/INC-489C47C0/assign-primary",
        json={
            "primary_grievance_id": "GRV-BEAB8579",
            "reason": "Execute confirmed primary assignment.",
        },
    )
    assert assigned.status_code == 200, assigned.text
    assert assigned.json()["primary_grievance"]["status"] == "Assigned"


def test_sensitive_and_identity_hidden_primary_selection_rejected(phase_j2_environment):
    client, session_factory = phase_j2_environment
    with session_factory() as db:
        _seed_group(db, primary_sensitive=True, identity_hidden=False)
    authorize_test_admin(client, session_factory)
    response = client.post(
        "/admin/incident-groups/INC-489C47C0/select-primary",
        json={
            "primary_grievance_id": "GRV-BEAB8579",
            "reason": "Sensitive case must remain protected.",
        },
    )
    assert response.status_code == 409

    with session_factory() as db:
        db.query(models.Grievance).filter_by(
            grievance_id="GRV-BEAB8579"
        ).one().sensitive = False
        db.query(models.Grievance).filter_by(
            grievance_id="GRV-BEAB8579"
        ).one().identity_hiding_required = True
        db.commit()
    response = client.post(
        "/admin/incident-groups/INC-489C47C0/select-primary",
        json={
            "primary_grievance_id": "GRV-BEAB8579",
            "reason": "Identity-hidden case must remain protected.",
        },
    )
    assert response.status_code == 409


def test_assignment_requires_primary_selection_and_confirmed_group(phase_j2_environment):
    client, session_factory = phase_j2_environment
    with session_factory() as db:
        _seed_group(db)
    authorize_test_admin(client, session_factory)
    response = client.post(
        "/admin/incident-groups/INC-489C47C0/assign-primary",
        json={
            "primary_grievance_id": "GRV-BEAB8579",
            "reason": "Assignment attempted before primary selection.",
        },
    )
    assert response.status_code == 409
    assert "Select the primary complaint" in response.text

    with session_factory() as db:
        db.query(models.DuplicateCandidate).update(
            {models.DuplicateCandidate.review_status: "POSSIBLE_DUPLICATE"},
            synchronize_session=False,
        )
        db.commit()


def test_assignment_is_idempotent_and_preserves_sla(phase_j2_environment):
    client, session_factory = phase_j2_environment
    _select_primary(client, session_factory)
    _complete_primary_review(client)
    payload = {
        "primary_grievance_id": "GRV-BEAB8579",
        "reason": "Execute confirmed primary assignment once.",
    }
    first = client.post(
        "/admin/incident-groups/INC-489C47C0/assign-primary",
        json=payload,
    )
    second = client.post(
        "/admin/incident-groups/INC-489C47C0/assign-primary",
        json=payload,
    )
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    with session_factory() as db:
        primary = db.query(models.Grievance).filter_by(
            grievance_id="GRV-BEAB8579"
        ).one()
        assert primary.status == "Assigned"
        assert primary.sla_days == 3
        assert primary.due_at is not None
        assert primary.review_reason.count("Duplicate incident group") == 1
        assert db.query(models.ActionExecution).filter_by(
            grievance_id="GRV-BEAB8579",
            action_name="assign_department",
        ).count() == 1


def _assert_primary_assignment_preserves_review_hold(
    client,
    session_factory,
    review_reason,
):
    _select_primary(client, session_factory)
    with session_factory() as db:
        primary = db.query(models.Grievance).filter_by(
            grievance_id="GRV-BEAB8579"
        ).one()
        primary.requires_human_review = True
        primary.review_reason = review_reason
        db.commit()

    response = client.post(
        "/admin/incident-groups/INC-489C47C0/assign-primary",
        json={
            "primary_grievance_id": "GRV-BEAB8579",
            "reason": "Assignment must preserve pending review.",
        },
    )
    assert response.status_code == 409, response.text

    with session_factory() as db:
        primary = db.query(models.Grievance).filter_by(
            grievance_id="GRV-BEAB8579"
        ).one()
        assert primary.requires_human_review is True
        assert primary.review_reason == review_reason
        assert db.query(models.ActionExecution).filter_by(
            grievance_id="GRV-BEAB8579",
            action_name="assign_department",
        ).count() == 0


def test_assignment_preserves_unrelated_human_review_flag(phase_j2_environment):
    client, session_factory = phase_j2_environment
    _assert_primary_assignment_preserves_review_hold(
        client,
        session_factory,
        "Security review required by unrelated policy.",
    )


def test_assignment_preserves_e04_evidence_review_flag(phase_j2_environment):
    client, session_factory = phase_j2_environment
    _assert_primary_assignment_preserves_review_hold(
        client,
        session_factory,
        "E04 evidence verification requires human review.",
    )


def test_explicit_human_review_completion_allows_primary_assignment(
    phase_j2_environment,
):
    client, session_factory = phase_j2_environment
    _select_primary(client, session_factory)
    evidence_review_reason = "E04 evidence verification requires human review."
    with session_factory() as db:
        primary = db.query(models.Grievance).filter_by(
            grievance_id="GRV-BEAB8579"
        ).one()
        primary.requires_human_review = True
        primary.review_reason = evidence_review_reason
        db.commit()

    rejected = client.post(
        "/admin/incident-groups/INC-489C47C0/assign-primary",
        json={
            "primary_grievance_id": "GRV-BEAB8579",
            "reason": "Must not bypass pending evidence review.",
        },
    )
    assert rejected.status_code == 409, rejected.text

    completed = _complete_primary_review(client)
    assert completed.json()["requires_human_review"] is False
    with session_factory() as db:
        primary = db.query(models.Grievance).filter_by(
            grievance_id="GRV-BEAB8579"
        ).one()
        assert primary.requires_human_review is False
        assert primary.review_reason == evidence_review_reason

    assigned = client.post(
        "/admin/incident-groups/INC-489C47C0/assign-primary",
        json={
            "primary_grievance_id": "GRV-BEAB8579",
            "reason": "Assign after explicit human review completion.",
        },
    )
    assert assigned.status_code == 200, assigned.text
    assert assigned.json()["primary_grievance"]["grievance_id"] == "GRV-BEAB8579"
    with session_factory() as db:
        primary = db.query(models.Grievance).filter_by(
            grievance_id="GRV-BEAB8579"
        ).one()
        assert primary.requires_human_review is False
        assert evidence_review_reason in primary.review_reason


def test_unauthorized_assignment_is_rejected(phase_j2_environment):
    client, _ = phase_j2_environment
    response = client.post(
        "/admin/incident-groups/INC-489C47C0/select-primary",
        json={
            "primary_grievance_id": "GRV-BEAB8579",
            "reason": "Unauthorized selection attempt.",
        },
    )
    assert response.status_code == 401
