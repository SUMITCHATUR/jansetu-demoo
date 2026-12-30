import csv
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
from pathlib import Path
import sys

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_AI_AGENTS_DIR = _BACKEND_DIR.parent / "ai-agents"
for _p in (str(_BACKEND_DIR), str(_AI_AGENTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import models  # noqa: E402
from action_agent.executor import ActionAgentExecutor  # noqa: E402
from action_agent.tools import (  # noqa: E402
    ActionPolicyViolationError,
    InvalidStatusTransitionError,
    assign_officer,
    trigger_webhook,
    update_grievance_status,
)
from database import Base, get_db  # noqa: E402
from conftest import (  # noqa: E402
    authorize_test_admin,
    get_admin_grievance,
    post_confirmed_grievance,
)
from main import app  # noqa: E402
from policy_agent.engine import verify_department_directory_mapping  # noqa: E402
from policy_agent.schemas import (  # noqa: E402
    CategoryMasterRecordInput,
    DepartmentDirectoryPolicyEntry,
    PolicyDecisionOutput,
    PolicyEvaluationInput,
)
from policy_agent.workflow import ConfirmedGrievanceWorkflow  # noqa: E402


def _synthetic_master_json() -> str:
    records = [
        {
            "category_id": "CAT001",
            "category": "Water Supply",
            "subcategory": "Pipeline & Supply",
            "department_id": "DEP001",
            "department": "Water Department",
            "jurisdiction": ["Ward 1", "Ward 4", "Ward 7"],
            "sla_days": 3,
            "sensitive": False,
            "identity_hiding_required": False,
            "keywords": ["water", "pipeline"],
        },
        {
            "category_id": "CAT003",
            "category": "Vigilance & Corruption",
            "department_id": "DEP003",
            "department": "District Vigilance Cell",
            "jurisdiction": ["All"],
            "sla_days": 2,
            "sensitive": True,
            "identity_hiding_required": True,
            "keywords": ["bribe", "corruption"],
        },
    ]
    return json.dumps(records)


def _synthetic_directory_json() -> str:
    return json.dumps(
        [
            {
                "officer_id": "OFF-101",
                "officer_name": "A. Deshmukh",
                "department_id": "DEP001",
                "department": "Water Department",
                "jurisdiction": ["Ward 4", "Ward 7"],
                "role": "Junior Water Engineer",
                "contact_channel": "DEV_MOCK_ADAPTER",
            }
        ]
    )


@pytest.fixture()
def isolated_env(tmp_path, monkeypatch):
    db_file = tmp_path / "test_action_agent.db"
    test_engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)
    Base.metadata.create_all(bind=test_engine)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    monkeypatch.setenv("ADMIN_API_KEY", "test-secret-admin-key")
    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            authorize_test_admin(client, TestingSessionLocal)
            yield client, TestingSessionLocal
    finally:
        app.dependency_overrides.clear()
        test_engine.dispose()


def _import_master_and_directory(client: TestClient, include_directory: bool = True) -> None:
    res_m = client.post(
        "/admin/policy/master/import",
        headers={"X-Admin-Key": "test-secret-admin-key"},
        json={
            "source_format": "json",
            "filename": "synthetic_master.json",
            "raw_content": _synthetic_master_json(),
            "uploaded_by": "TestAdmin",
        },
    )
    assert res_m.status_code == 201
    if include_directory:
        res_d = client.post(
            "/admin/directory/import",
            headers={"X-Admin-Key": "test-secret-admin-key"},
            json={
                "source_format": "json",
                "raw_content": _synthetic_directory_json(),
                "uploaded_by": "TestAdmin",
            },
        )
        assert res_d.status_code == 201


def _organizer_directory_csv() -> str:
    source_path = (
        Path(__file__).resolve().parents[2]
        / "datasets"
        / "organizer_pack"
        / "department_directory.csv"
    )
    return source_path.read_bytes().decode("utf-8")


def _synthetic_directory_payload() -> dict:
    return {
        "source_format": "csv",
        "raw_content": _organizer_directory_csv(),
        "uploaded_by": "HackFusion 4.0 Synthetic Demo (Not Official)",
        "synthetic_demo": True,
    }


def test_synthetic_directory_import_preserves_source_and_stays_idempotent(
    isolated_env, monkeypatch
):
    client, SessionLocal = isolated_env
    headers = {"X-Admin-Key": "test-secret-admin-key"}
    payload = _synthetic_directory_payload()

    imported = client.post("/admin/directory/import", headers=headers, json=payload)
    assert imported.status_code == 201, imported.text
    assert imported.json()["record_count"] == 20

    repeated = client.post("/admin/directory/import", headers=headers, json=payload)
    assert repeated.status_code == 201
    assert "no duplicate was created" in repeated.json()["message"]

    directory = client.get("/admin/directory").json()
    assert len(directory) == 20
    assert {item["department_id"] for item in directory} == {
        f"D{index:03d}" for index in range(1, 21)
    }
    assert all(
        item["officer_id"] == f"DEMO-OFFICER-{item['department_id']}"
        and item["officer_name"]
        == f"Synthetic Demo Routing Placeholder ({item['department_id']})"
        and item["role"] == "Synthetic Demo Routing Placeholder (non-human)"
        and item["contact_channel"] == "DEV_MOCK_ADAPTER"
        for item in directory
    )
    assert client.get("/admin/actions/overview").json()["directory_entries_count"] == 20

    source_rows = list(
        csv.DictReader(StringIO(payload["raw_content"].lstrip("\ufeff")))
    )
    first_source = source_rows[0]
    expected_jurisdictions = [
        value.strip()
        for value in first_source["jurisdiction_mapping"].split(":", 1)[1].split(";")
    ]

    with SessionLocal() as db:
        assert db.query(models.DepartmentDirectoryEntry).filter_by(is_active=True).count() == 20
        assert db.query(models.DepartmentDirectoryEntry).count() == 20
        row = (
            db.query(models.DepartmentDirectoryEntry)
            .filter_by(department_id="D001", is_active=True)
            .one()
        )
        assert row.jurisdiction == expected_jurisdictions
        assert row.source_metadata["is_synthetic"] is True
        assert row.source_metadata["synthetic_placeholder"] is True
        assert row.source_metadata["operational_contact"] is False
        assert row.source_metadata["source_fields"] == first_source
        assert row.source_metadata["source_fields"]["contact_email_demo"] == "demo-pwd@example.invalid"
        assert row.source_metadata["source_fields"]["mock_webhook_id"] == "MOCK-WEBHOOK-D001"
        assert row.source_metadata["source_fields"]["is_real_contact"] == "False"

        directory_entries = [
            DepartmentDirectoryPolicyEntry.model_validate(entry)
            for entry in db.query(models.DepartmentDirectoryEntry)
            .filter_by(is_active=True)
            .all()
        ]
        assert verify_department_directory_mapping(
            "D001", "Public Works Department", "Nanded", directory_entries
        )[0] is True
        assert verify_department_directory_mapping(
            "D001", "Public Works Department", "Unknown Ward", directory_entries
        )[0] is False
        assert verify_department_directory_mapping(
            "D099", "Unknown Department", "Nanded", directory_entries
        )[0] is False

        grievance = models.Grievance(
            grievance_id="GRV-DEMO-PLACEHOLDER",
            sensitive=False,
            identity_hiding_required=False,
            complaint_text="Synthetic directory officer assignment test.",
            location="Nanded",
            status="Registered",
            department="Public Works Department",
        )
        db.add(grievance)
        db.flush()
        decision = PolicyDecisionOutput(
            policy_status="APPROVED",
            category_id="C001",
            department_id="D001",
            department_assigned="Public Works Department",
            default_officer="Public Works Department - Duty Officer (Demo)",
            requires_human_review=False,
            decided_at=datetime.now(timezone.utc),
        )
        assignment = assign_officer(db, grievance, decision, models)
        assert assignment.status == "SKIPPED"
        assert grievance.department == "Public Works Department"
        assert grievance.assigned_officer is None
        assert grievance.officer_assignment_status == "PENDING_OFFICER_ASSIGNMENT"

        monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
        monkeypatch.setenv("ACTION_WEBHOOK_ENABLED", "true")
        monkeypatch.setenv("ACTION_WEBHOOK_URL", "https://demo.invalid/should-not-dispatch")
        dispatched = []
        webhook = trigger_webhook(
            db,
            grievance,
            event_name="grievance.assigned",
            payload={"grievance_id": grievance.grievance_id},
            models_module=models,
            webhook_url="https://demo.invalid/explicit-override",
            dispatcher=lambda url, body: dispatched.append((url, body)),
        )
        assert webhook.status == "SKIPPED"
        assert "disabled in demo mode" in webhook.details
        assert dispatched == []


def test_synthetic_directory_conflict_is_rejected_without_overwrite(isolated_env):
    client, SessionLocal = isolated_env
    with SessionLocal() as db:
        db.add(
            models.DepartmentDirectoryEntry(
                officer_id="EXISTING-OFFICER",
                officer_name="Existing Entry",
                department_id="D001",
                department="Conflicting Department",
                jurisdiction=["Nanded"],
                role="Existing",
                contact_channel="DEV_MOCK_ADAPTER",
                is_active=True,
            )
        )
        db.commit()

    response = client.post(
        "/admin/directory/import",
        headers={"X-Admin-Key": "test-secret-admin-key"},
        json=_synthetic_directory_payload(),
    )
    assert response.status_code == 400
    assert "conflict" in response.json()["detail"].lower()
    with SessionLocal() as db:
        existing = db.query(models.DepartmentDirectoryEntry).one()
        assert existing.is_active is True
        assert existing.department == "Conflicting Department"
# 1 & 2 & 8 & 9: Approved complaint routing, department & officer assignment, audit & notification
def test_approved_complaint_executes_full_action_pipeline(isolated_env):
    client, _ = isolated_env
    _import_master_and_directory(client, include_directory=True)

    res = post_confirmed_grievance(
        client,
        {
            "complaint_text": "Main water pipeline burst near Ward 4 market.",
            "location": "Ward 4",
            "suggested_category": "Water Supply",
        },
    )
    assert res.status_code == 201
    created = get_admin_grievance(client, res.json()["grievance_id"])
    gid = created["grievance_id"]

    assert created["policy_status"] == "APPROVED"
    assert created["department"] == "Water Department"
    assert created["assigned_officer"] == "A. Deshmukh"
    assert created["officer_assignment_status"] == "ASSIGNED"
    assert created["status"] == "Assigned"

    # Verify Action Executions & Notifications via API
    actions_res = client.get(f"/admin/grievances/{gid}/actions")
    assert actions_res.status_code == 200
    actions_body = actions_res.json()
    assert actions_body["assigned_officer"] == "A. Deshmukh"
    assert actions_body["failed_count"] == 0
    action_names = {a["action_name"] for a in actions_body["actions"]}
    assert {
        "assign_department",
        "assign_officer",
        "update_grievance_status",
        "create_notification",
        "trigger_webhook",
    }.issubset(action_names)

    assert len(actions_body["notifications"]) == 1
    notif = actions_body["notifications"][0]
    assert notif["channel"] == "DEV_MOCK_ADAPTER"
    assert notif["delivery_status"] == "DELIVERED_DEV_MOCK"
    assert notif["recipient_name"] == "A. Deshmukh"

    # Verify Audit Logs include actor, details, status
    logs_res = client.get(f"/admin/audit-logs/{gid}")
    assert logs_res.status_code == 200
    logs = logs_res.json()
    log_actions = {l["action"] for l in logs}
    assert {"GRIEVANCE_CREATED", "DEPARTMENT_ASSIGNED", "OFFICER_ASSIGNED", "STATUS_UPDATED", "NOTIFICATION_DISPATCHED", "POLICY_EVALUATED"}.issubset(log_actions)
    assert all(l["status"] == "SUCCESS" for l in logs)


# 3. Missing Department Directory -> leave department unassigned and require human review
def test_missing_department_directory_leaves_department_unassigned_for_review(isolated_env):
    client, _ = isolated_env
    _import_master_and_directory(client, include_directory=False)

    res = post_confirmed_grievance(
        client,
        {
            "complaint_text": "Pipeline leakage in Ward 4 since morning.",
            "location": "Ward 4",
            "suggested_category": "Water Supply",
        },
    )
    assert res.status_code == 201
    created = get_admin_grievance(client, res.json()["grievance_id"])
    assert created["department"] == "Pending Policy Check"
    assert created["assigned_officer"] is None
    assert created["officer_assignment_status"] == "HUMAN_REVIEW_PENDING"
    assert created["policy_status"] == "HUMAN_REVIEW_REQUIRED"
    assert created["requires_human_review"] is True
    assert "Department Directory" in created["review_reason"]
    assert created["status"] == "Under Review"

    overview = client.get("/admin/actions/overview").json()
    assert overview["human_review_pending_count"] == 1


def test_action_retry_rechecks_department_directory_before_assignment(isolated_env):
    _, SessionLocal = isolated_env
    with SessionLocal() as db:
        grievance = models.Grievance(
            grievance_id="GRV-DIRRECHECK1",
            complaint_text="Water pipeline burst near Ward 4.",
            location="Ward 4",
            status="Registered",
        )
        db.add(grievance)
        db.flush()

        decision = PolicyDecisionOutput(
            policy_status="APPROVED",
            category_id="CAT001",
            validated_category="Water Supply",
            department_id="DEP001",
            department_assigned="Water Department",
            sla_days=3,
            is_sensitive=False,
            identity_hiding_required=False,
            requires_human_review=False,
            policy_evidence=["Persisted approval from an earlier directory state."],
            decided_at=datetime.now(timezone.utc),
        )
        report = ActionAgentExecutor(
            max_attempts=1,
            sleep_fn=lambda _s: None,
        ).execute_for_decision(db, grievance, decision, models)
        db.commit()

        assert report.final_status == "Under Review"
        assert grievance.department == "Pending Policy Check"
        assert grievance.policy_status == "HUMAN_REVIEW_REQUIRED"
        assert grievance.requires_human_review is True
        assert "Department Directory" in (grievance.review_reason or "")


# 4. Missing Category Master -> unassigned & human review
def test_missing_category_master_routes_to_human_review_unassigned(isolated_env):
    client, _ = isolated_env

    res = post_confirmed_grievance(
        client,
        {
            "complaint_text": "No water supply in Ward 4 since yesterday.",
            "location": "Ward 4",
            "suggested_category": "Water Supply",
        },
    )
    assert res.status_code == 201
    created = get_admin_grievance(client, res.json()["grievance_id"])
    assert created["policy_status"] == "MASTER_DATA_UNAVAILABLE"
    assert created["department"] == "Pending Policy Check"
    assert created["assigned_officer"] is None
    assert created["officer_assignment_status"] == "HUMAN_REVIEW_PENDING"
    assert created["status"] == "Under Review"


# 5. Sensitive complaint remains in Human Review (never auto-closed/rejected)
def test_sensitive_complaint_remains_in_human_review(isolated_env):
    client, _ = isolated_env
    _import_master_and_directory(client, include_directory=True)

    res = post_confirmed_grievance(
        client,
        {
            "complaint_text": "Official demanded bribe in Ward 4 for connection.",
            "location": "Ward 4",
            "suggested_category": "Water Supply",
            "is_sensitive": True,
        },
    )
    assert res.status_code == 201
    created = get_admin_grievance(client, res.json()["grievance_id"])
    gid = created["grievance_id"]
    assert created["policy_status"] == "HUMAN_REVIEW_REQUIRED"
    assert created["status"] == "Under Review"
    assert created["officer_assignment_status"] == "HUMAN_REVIEW_PENDING"

    actions_body = client.get(f"/admin/grievances/{gid}/actions").json()
    assert len(actions_body["notifications"]) == 1
    assert actions_body["notifications"][0]["recipient_role"] == "HumanReviewDesk"


@pytest.mark.parametrize(
    ("flag", "value"),
    [
        ("sensitive", True),
        ("identity_hiding_required", True),
        ("requires_human_review", True),
    ],
)
def test_review_flagged_grievance_cannot_be_resolved_via_status_api(
    isolated_env, flag, value
):
    client, SessionLocal = isolated_env
    deadline = datetime.now(timezone.utc) + timedelta(days=3)
    grievance_values = {
        "grievance_id": f"GRV-BLOCK-{flag.upper()}",
        "complaint_text": "A verified test grievance requiring review.",
        "location": "Ward 4",
        "status": "In Progress",
        "due_at": deadline,
        flag: value,
    }

    with SessionLocal() as db:
        db.add(models.Grievance(**grievance_values))
        db.commit()

    response = client.patch(
        f"/officer/grievances/{grievance_values['grievance_id']}/status",
        json={
            "new_status": "Resolved",
            "changed_by": "Officer Test",
            "note": "Attempt resolution",
        },
    )

    assert response.status_code == 403
    assert "Authorized human review" in response.json()["detail"]
    assert "officer authentication" in response.json()["detail"]

    with SessionLocal() as db:
        grievance = db.query(models.Grievance).one()
        assert grievance.status == "In Progress"
        assert grievance.due_at.replace(tzinfo=timezone.utc) == deadline
        assert db.query(models.StatusHistory).count() == 0
        assert db.query(models.AuditLog).filter_by(action="STATUS_UPDATED").count() == 0


def test_permitted_status_transition_remains_available_and_preserves_deadline(isolated_env):
    client, SessionLocal = isolated_env
    deadline = datetime.now(timezone.utc) + timedelta(days=3)
    grievance = models.Grievance(
        grievance_id="GRV-STATUS-OK01",
        complaint_text="A standard test grievance with no review flags.",
        location="Ward 4",
        status="Assigned",
        due_at=deadline,
        sensitive=False,
        identity_hiding_required=False,
        requires_human_review=False,
    )
    with SessionLocal() as db:
        db.add(grievance)
        db.commit()

    response = client.patch(
        "/officer/grievances/GRV-STATUS-OK01/status",
        json={
            "new_status": "In Progress",
            "changed_by": "Officer Test",
            "note": "Work started",
        },
    )

    assert response.status_code == 200
    assert response.json()["current_status"] == "In Progress"
    with SessionLocal() as db:
        stored = db.query(models.Grievance).one()
        assert stored.status == "In Progress"
        assert stored.due_at.replace(tzinfo=timezone.utc) == deadline
        assert db.query(models.StatusHistory).count() == 1
        assert db.query(models.AuditLog).filter_by(action="STATUS_UPDATED").count() == 1


# 6 & 7. Action failure, bounded retry recovery, and idempotent execution
def test_action_failure_recovery_and_idempotency(isolated_env, monkeypatch):
    client, SessionLocal = isolated_env
    monkeypatch.delenv("JANSETU_DEMO_MODE", raising=False)
    monkeypatch.setenv("ACTION_WEBHOOK_ENABLED", "true")
    monkeypatch.delenv("ACTION_WEBHOOK_URL", raising=False)
    _import_master_and_directory(client, include_directory=True)

    with SessionLocal() as db:
        grievance = models.Grievance(
            grievance_id="GRV-FAILTEST1",
            sensitive=False,
            identity_hiding_required=False,
            complaint_text="Broken water main in Ward 4.",
            location="Ward 4",
            status="Registered",
            policy_status="APPROVED",
            category_id="CAT001",
            category="Water Supply",
            department_id="DEP001",
            sla_days=3,
            requires_human_review=False,
        )
        db.add(grievance)
        db.flush()

        decision = PolicyDecisionOutput(
            policy_status="APPROVED",
            category_id="CAT001",
            validated_category="Water Supply",
            department_id="DEP001",
            department_assigned="Water Department",
            sla_days=3,
            is_sensitive=False,
            identity_hiding_required=False,
            requires_human_review=False,
            policy_evidence=["Matched CAT001"],
            decided_at=grievance.created_at or __import__("datetime").datetime.now(__import__("datetime").timezone.utc),
        )

        # Simulate webhook always failing on initial execution
        def failing_webhook(_url, _payload):
            raise RuntimeError("Simulated webhook endpoint down")

        executor = ActionAgentExecutor(
            max_attempts=2,
            sleep_fn=lambda _s: None,
            webhook_dispatcher=failing_webhook,
        )
        report1 = executor.execute_for_decision(db, grievance, decision, models)
        db.commit()

        assert report1.final_status == "Assigned"
        assert report1.assigned_department == "Water Department"
        assert report1.assigned_officer == "A. Deshmukh"
        assert len(report1.failed_actions) == 1
        assert report1.failed_actions[0].action_name == "trigger_webhook"
        assert report1.failed_actions[0].attempt_count == 2

        audit_count_after_fail = (
            db.query(models.AuditLog)
            .filter(models.AuditLog.entity_id == "GRV-FAILTEST1")
            .count()
        )

    # Unauthenticated retry must be rejected (401)
    unauth_retry = client.post(
        "/admin/grievances/GRV-FAILTEST1/actions/retry",
        headers={"Authorization": ""},
    )
    assert unauth_retry.status_code == 401

    # The retry has no opt-in or URL, so webhook delivery remains skipped.
    monkeypatch.delenv("ACTION_WEBHOOK_ENABLED", raising=False)
    retry_res = client.post(
        "/admin/grievances/GRV-FAILTEST1/actions/retry",
        headers={
            "Authorization": client.headers["Authorization"],
            "X-Admin-Key": "test-secret-admin-key",
        },
    )
    assert retry_res.status_code == 200
    retry_body = retry_res.json()
    assert len(retry_body["failed_actions"]) == 0

    # Calling retry AGAIN must be completely idempotent (no duplicate notifications/status/audit)
    retry_res_2 = client.post(
        "/admin/grievances/GRV-FAILTEST1/actions/retry",
        headers={
            "Authorization": client.headers["Authorization"],
            "X-Admin-Key": "test-secret-admin-key",
        },
    )
    assert retry_res_2.status_code == 200

    with SessionLocal() as db:
        notif_count = (
            db.query(models.Notification)
            .filter(models.Notification.grievance_id == "GRV-FAILTEST1")
            .count()
        )
        history_count = (
            db.query(models.StatusHistory)
            .join(models.Grievance, models.StatusHistory.grievance_pk == models.Grievance.id)
            .filter(models.Grievance.grievance_id == "GRV-FAILTEST1")
            .count()
        )
        audit_count_final = (
            db.query(models.AuditLog)
            .filter(models.AuditLog.entity_id == "GRV-FAILTEST1")
            .count()
        )
        assert notif_count == 1
        assert history_count == 1
        assert audit_count_final == audit_count_after_fail + 2


# 10. Invalid status transition & automated Resolved prevention
def test_invalid_status_transition_and_no_auto_resolve(isolated_env):
    _, SessionLocal = isolated_env
    with SessionLocal() as db:
        grievance = models.Grievance(
            grievance_id="GRV-STAT01",
            complaint_text="Water pipe leakage in Ward 4.",
            location="Ward 4",
            status="Registered",
        )
        db.add(grievance)
        db.flush()

        # Action Agent cannot mark Resolved
        with pytest.raises(ActionPolicyViolationError):
            update_grievance_status(
                db, grievance, "Resolved", "Action Agent", "Auto-close attempt", models
            )

        # Invalid jump Registered -> In Progress rejected
        with pytest.raises(InvalidStatusTransitionError):
            update_grievance_status(
                db, grievance, "In Progress", "Action Agent", "Skip Assigned", models
            )


# 11. Citizen confirmation safety & protected directory import auth
def test_citizen_confirmation_safety_and_protected_directory_import(isolated_env):
    client, SessionLocal = isolated_env

    # Directory import without X-Admin-Key rejected
    unauth = client.post(
        "/admin/directory/import",
        headers={"Authorization": ""},
        json={"source_format": "json", "raw_content": _synthetic_directory_json()},
    )
    assert unauth.status_code == 401

    # Unconfirmed workflow halts at clarification_required and touches zero DB rows
    with SessionLocal() as db:
        workflow = ConfirmedGrievanceWorkflow()
        state = workflow.run(
            PolicyEvaluationInput(
                original_complaint="No water in Ward 4.",
                suggested_category="Water Supply",
                location="Ward 4",
                citizen_confirmed=False,
            ),
            [
                CategoryMasterRecordInput(
                    category_id="CAT001",
                    category="Water Supply",
                    department="Water Department",
                    sla_days=3,
                )
            ],
            db=db,
            grievance=None,
            models_module=models,
        )
        assert state["next_stage"] == "clarification_required"
        assert db.query(models.ActionExecution).count() == 0
        assert db.query(models.Notification).count() == 0


@pytest.mark.parametrize(
    ("execution_mode", "location", "sensitive", "identity_hiding",
     "decision_sensitive", "decision_identity_hiding", "expected"),
    [
        ("LOCAL_TEST_MODE", "\u0935\u093e\u0930\u094d\u0921 5, \u0936\u093f\u0935\u093e\u091c\u0940 \u0928\u0917\u0930 \u092c\u0938 \u0938\u094d\u091f\u0948\u0902\u0921 \u0915\u0947 \u092a\u093e\u0938", False, False, False, False, "ASSIGNED"),
        ("JUDGING_MODE", "\u0935\u093e\u0930\u094d\u0921 5, \u0936\u093f\u0935\u093e\u091c\u0940 \u0928\u0917\u0930 \u092c\u0938 \u0938\u094d\u091f\u0948\u0902\u0921 \u0915\u0947 \u092a\u093e\u0938", False, False, False, False, "PENDING_OFFICER_ASSIGNMENT"),
        ("LOCAL_TEST_MODE", "\u0935\u093e\u0930\u094d\u0921 5, \u0936\u093f\u0935\u093e\u091c\u0940 \u0928\u0917\u0930 \u092c\u0938 \u0938\u094d\u091f\u0948\u0902\u0921 \u0915\u0947 \u092a\u093e\u0938", True, False, False, False, "HUMAN_REVIEW_PENDING"),
        ("LOCAL_TEST_MODE", "\u0935\u093e\u0930\u094d\u0921 5, \u0936\u093f\u0935\u093e\u091c\u0940 \u0928\u0917\u0930 \u092c\u0938 \u0938\u094d\u091f\u0948\u0902\u0921 \u0915\u0947 \u092a\u093e\u0938", False, True, False, False, "HUMAN_REVIEW_PENDING"),
        ("LOCAL_TEST_MODE", "Unknown locality", False, False, False, False, "PENDING_OFFICER_ASSIGNMENT"),
        ("LOCAL_TEST_MODE", "Unknown locality", False, False, True, False, "HUMAN_REVIEW_PENDING"),
        ("LOCAL_TEST_MODE", "Unknown locality", False, False, False, True, "HUMAN_REVIEW_PENDING"),
    ],
)
def test_nanded_demo_synthetic_officer_assignment_is_strictly_gated(
    isolated_env,
    monkeypatch,
    execution_mode,
    location,
    sensitive,
    identity_hiding,
    decision_sensitive,
    decision_identity_hiding,
    expected,
):
    _, SessionLocal = isolated_env

    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", execution_mode)
    monkeypatch.setenv("JANSETU_DEMO_DISTRICT_ID", "DEMO-DISTRICT-NANDED")

    metadata = {
        "seeded_for": "isolated regression test",
        "source_file": "manual demo seed (jansetu_demo only)",
        "is_synthetic": True,
        "synthetic_origin": "Synthetic test identity; not a government employee.",
        "operational_contact": False,
        "synthetic_placeholder": False,
        "synthetic_demo_officer": True,
        "real_government_employee": False,
    }

    with SessionLocal() as db:
        grievance = models.Grievance(
            grievance_id=f"GRV-NANDED-GATE-{execution_mode}-{int(sensitive)}-{int(identity_hiding)}",
            complaint_text="Synthetic Ward 5 waste collection test.",
            location=location,
            status="Registered",
            department="Sanitation Department",
            department_id="D003",
            sensitive=sensitive,
            identity_hiding_required=identity_hiding,
            requires_human_review=False,
        )
        officer = models.DepartmentDirectoryEntry(
            officer_id="DEMO-OFFICER-D003-WARD5",
            officer_name="Demo Sanitation Officer - Ward 5 (Synthetic Test Identity)",
            department_id="D003",
            department="Sanitation Department",
            jurisdiction=["Nanded"],
            role="Synthetic Demo Test Officer",
            contact_channel="DEV_MOCK_ADAPTER",
            source_metadata=metadata,
            is_active=True,
        )
        db.add_all([grievance, officer])
        db.flush()

        decision = PolicyDecisionOutput(
            policy_status="APPROVED",
            category_id="C006",
            department_id="D003",
            department_assigned="Sanitation Department",
            is_sensitive=decision_sensitive,
            identity_hiding_required=decision_identity_hiding,
            requires_human_review=False,
            decided_at=datetime.now(timezone.utc),
        )

        result = assign_officer(db, grievance, decision, models)

        if expected == "ASSIGNED":
            assert result.status == "SUCCESS"
            assert grievance.officer_assignment_status == "ASSIGNED"
            assert grievance.assigned_officer == officer.officer_name
            assert "Synthetic Test Identity" in result.details
        else:
            assert result.status == "SKIPPED"
            assert grievance.officer_assignment_status == expected
            assert grievance.assigned_officer is None


def test_nanded_demo_organizer_placeholder_is_never_assignable(
    isolated_env, monkeypatch
):
    _, SessionLocal = isolated_env

    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")
    monkeypatch.setenv("JANSETU_DEMO_DISTRICT_ID", "DEMO-DISTRICT-NANDED")

    with SessionLocal() as db:
        grievance = models.Grievance(
            grievance_id="GRV-NANDED-PLACEHOLDER-GATE",
            complaint_text="Synthetic placeholder rejection test.",
            location="\u0935\u093e\u0930\u094d\u0921 5, \u0936\u093f\u0935\u093e\u091c\u0940 \u0928\u0917\u0930 \u092c\u0938 \u0938\u094d\u091f\u0948\u0902\u0921 \u0915\u0947 \u092a\u093e\u0938",
            status="Registered",
            department="Sanitation Department",
            department_id="D003",
            sensitive=False,
            identity_hiding_required=False,
            requires_human_review=False,
        )
        placeholder = models.DepartmentDirectoryEntry(
            officer_id="DEMO-OFFICER-D003",
            officer_name="Synthetic Demo Routing Placeholder (D003)",
            department_id="D003",
            department="Sanitation Department",
            jurisdiction=["Nanded"],
            role="Placeholder",
            contact_channel="DEV_MOCK_ADAPTER",
            source_metadata={
                "is_synthetic": True,
                "synthetic_placeholder": True,
                "operational_contact": False,
            },
            is_active=True,
        )
        db.add_all([grievance, placeholder])
        db.flush()

        decision = PolicyDecisionOutput(
            policy_status="APPROVED",
            category_id="C006",
            department_id="D003",
            department_assigned="Sanitation Department",
            requires_human_review=False,
            decided_at=datetime.now(timezone.utc),
        )

        result = assign_officer(db, grievance, decision, models)

        assert result.status == "SKIPPED"
        assert grievance.assigned_officer is None
        assert grievance.officer_assignment_status == "PENDING_OFFICER_ASSIGNMENT"
