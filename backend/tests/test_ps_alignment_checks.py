from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_AI_AGENTS_DIR = _BACKEND_DIR.parent / "ai-agents"
for _path in (str(_BACKEND_DIR), str(_AI_AGENTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import models  # noqa: E402
from action_agent.executor import ActionAgentExecutor  # noqa: E402
from database import Base  # noqa: E402
from policy_agent.schemas import PolicyDecisionOutput  # noqa: E402
from sla_monitoring import get_sla_overview, run_sla_evaluations  # noqa: E402


@pytest.fixture()
def isolated_ps_db(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'ps_alignment.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    with factory() as db:
        yield db
    engine.dispose()


def test_pre_breach_sla_at_risk_alert_and_duplicate_prevention(isolated_ps_db, monkeypatch):
    monkeypatch.setenv("AT_RISK_WINDOW_HOURS", "24")
    now = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)

    dataset = models.CategoryMasterDataset(
        source_format="csv",
        raw_content="C003,Water Supply",
        record_count=1,
        is_active=True,
        uploaded_by="ps_test",
    )
    isolated_ps_db.add(dataset)
    isolated_ps_db.flush()
    isolated_ps_db.add(
        models.CategoryMasterEntry(
            dataset_id=dataset.id,
            category_id="C003",
            category="Water Supply",
            subcategory="Pipeline leakage",
            department_id="D002",
            department="Water Supply Department",
            jurisdiction=["Nanded"],
            sla_days=3,
            sensitive=False,
            identity_hiding_required=False,
            is_active=True,
        )
    )
    isolated_ps_db.add(
        models.DepartmentDirectoryEntry(
            officer_id="DEMO-OFFICER-D002-NANDED",
            officer_name="Demo Water Supply Department Officer - Nanded",
            department_id="D002",
            department="Water Supply Department",
            jurisdiction=["Nanded"],
            role="Department Officer",
            contact_channel="DEV_MOCK_ADAPTER",
            source_metadata={
                "source_fields": {"mock_webhook_id": "MOCK-WEBHOOK-D002"}
            },
            is_active=True,
        )
    )

    grievance = models.Grievance(
        grievance_id="GRV-PS-SLA-ATRISK",
        complaint_text="Water supply pipeline leak near Ward 4 Nanded.",
        location="Ward 4, Nanded",
        category="Water Supply",
        category_id="C003",
        department="Water Supply Department",
        department_id="D002",
        district_id="DEMO-DISTRICT-NANDED",
        status="Assigned",
        policy_status="APPROVED",
        sla_days=3,
        due_at=now + timedelta(hours=10),  # future deadline inside 24h AT_RISK window
        sla_status="ON_TRACK",
        assigned_officer="Demo Water Supply Department Officer - Nanded",
        officer_assignment_status="ASSIGNED",
        sensitive=False,
        identity_hiding_required=False,
        requires_human_review=False,
        created_at=now - timedelta(hours=62),
    )
    isolated_ps_db.add(grievance)
    isolated_ps_db.commit()

    # Run evaluator twice to confirm AT_RISK transition and idempotent alert generation
    first_run = run_sla_evaluations(isolated_ps_db, now=now)
    second_run = run_sla_evaluations(isolated_ps_db, now=now + timedelta(minutes=5))

    assert first_run["evaluated_count"] == 1
    assert first_run["counts"] == {"AT_RISK": 1}
    assert second_run["counts"] == {"AT_RISK": 1}

    isolated_ps_db.refresh(grievance)
    assert grievance.sla_status == "AT_RISK"

    alerts = isolated_ps_db.query(models.SLAAlert).filter_by(grievance_id=grievance.grievance_id).all()
    assert len(alerts) == 1
    assert alerts[0].alert_type == "AT_RISK"
    assert alerts[0].alert_status == "OPEN"
    assert alerts[0].notification_status == "DELIVERED_DEV_MOCK"

    notifications = (
        isolated_ps_db.query(models.Notification)
        .filter_by(grievance_id=grievance.grievance_id)
        .all()
    )
    assert len(notifications) == 1
    assert notifications[0].channel == "DEV_MOCK_ADAPTER"
    assert notifications[0].recipient_role == "DepartmentOfficer"
    assert notifications[0].recipient_name == "Demo Water Supply Department Officer - Nanded"

    events = (
        isolated_ps_db.query(models.SLAEvent)
        .filter_by(grievance_id=grievance.grievance_id)
        .all()
    )
    assert len(events) == 1
    assert events[0].previous_status == "ON_TRACK"
    assert events[0].current_status == "AT_RISK"

    status_audits = (
        isolated_ps_db.query(models.AuditLog)
        .filter_by(entity_id=grievance.grievance_id, action="SLA_STATUS_CHANGED")
        .all()
    )
    alert_audits = (
        isolated_ps_db.query(models.AuditLog)
        .filter_by(entity_id=grievance.grievance_id, action="SLA_AT_RISK")
        .all()
    )
    assert len(status_audits) == 1
    assert len(alert_audits) == 1
    assert alert_audits[0].performed_by == "SLA Monitor"

    overview = get_sla_overview(isolated_ps_db, now=now)
    assert overview["counts"]["AT_RISK"] == 1
    assert overview["department_workload"][0]["department"] == "Water Supply Department"
    assert overview["department_workload"][0]["AT_RISK"] == 1


def test_action_agent_local_mock_webhook_endpoint_and_failure_safety(
    isolated_ps_db,
    monkeypatch,
):
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    monkeypatch.setenv("ACTION_MOCK_WEBHOOK_ENABLED", "true")
    monkeypatch.setenv("ACTION_WEBHOOK_URL", "http://127.0.0.1:9999/mock-webhook")

    isolated_ps_db.add(
        models.DepartmentDirectoryEntry(
            officer_id="DEMO-OFFICER-D005-NANDED",
            officer_name="Demo Electricity Distribution Department Officer - Nanded",
            department_id="D005",
            department="Electricity Distribution Department",
            jurisdiction=["Nanded"],
            role="Department Officer",
            contact_channel="DEV_MOCK_ADAPTER",
            source_metadata={
                "source_fields": {"mock_webhook_id": "MOCK-WEBHOOK-D005"}
            },
            is_active=True,
        )
    )

    received_payloads: list[dict] = []
    mock_api = FastAPI()

    @mock_api.post("/mock-webhook")
    def receive_mock_webhook(payload: dict):
        received_payloads.append(payload)
        if payload.get("grievance_id") == "GRV-MOCK-FAIL":
            raise HTTPException(status_code=503, detail="Simulated local mock failure")
        return {
            "status": "ACCEPTED",
            "receipt_id": f"MOCK-RCPT-{payload['grievance_id']}",
            "mock_webhook_id": payload.get("mock_webhook_id"),
        }

    local_client = TestClient(mock_api)

    def in_process_dispatcher(url: str, body: dict):
        assert url == "http://127.0.0.1:9999/mock-webhook"
        response = local_client.post("/mock-webhook", json=body)
        response.raise_for_status()
        return response.json()

    now = datetime.now(timezone.utc)
    ok_grievance = models.Grievance(
        grievance_id="GRV-MOCK-OK",
        complaint_text="Streetlight outage in Ward 4 Nanded.",
        location="Ward 4, Nanded",
        category="Street Lighting and Electricity",
        category_id="C009",
        department="Electricity Distribution Department",
        department_id="D005",
        status="Registered",
        policy_status="APPROVED",
        sla_days=5,
        due_at=now + timedelta(days=5),
        sensitive=False,
        identity_hiding_required=False,
        requires_human_review=False,
    )
    isolated_ps_db.add(ok_grievance)
    isolated_ps_db.flush()

    decision = PolicyDecisionOutput(
        policy_status="APPROVED",
        category_id="C009",
        validated_category="Street Lighting and Electricity",
        department_id="D005",
        department_assigned="Electricity Distribution Department",
        sla_days=5,
        due_at=now + timedelta(days=5),
        is_sensitive=False,
        identity_hiding_required=False,
        requires_human_review=False,
        decided_at=now,
    )

    executor = ActionAgentExecutor(
        max_attempts=2,
        sleep_fn=lambda _s: None,
        webhook_dispatcher=in_process_dispatcher,
    )
    ok_report = executor.execute_for_decision(
        isolated_ps_db, ok_grievance, decision, models
    )
    isolated_ps_db.commit()

    assert ok_report.final_status == "Assigned"
    assert len(ok_report.failed_actions) == 0
    assert len(received_payloads) == 1
    assert received_payloads[0] == {
        "event": "grievance.assigned",
        "delivery_mode": "DEV_MOCK_ADAPTER",
        "mock_webhook_id": "MOCK-WEBHOOK-D005",
        "grievance_id": "GRV-MOCK-OK",
        "department": "Electricity Distribution Department",
        "assigned_officer": "Demo Electricity Distribution Department Officer - Nanded",
        "status": "Assigned",
    }

    webhook_exec = (
        isolated_ps_db.query(models.ActionExecution)
        .filter_by(grievance_id="GRV-MOCK-OK", action_name="trigger_webhook")
        .one()
    )
    assert webhook_exec.status == "SUCCESS"
    assert "[DEV_MOCK_ADAPTER]" in (webhook_exec.details or "")
    assert "MOCK-RCPT-GRV-MOCK-OK" in (webhook_exec.details or "")

    webhook_audit = (
        isolated_ps_db.query(models.AuditLog)
        .filter_by(entity_id="GRV-MOCK-OK", action="WEBHOOK_TRIGGERED")
        .one()
    )
    assert webhook_audit.status == "SUCCESS"
    assert webhook_audit.performed_by == "AI_SYSTEM"
    assert "MOCK-RCPT-GRV-MOCK-OK" in (webhook_audit.details or "")

    # Failed mock endpoint execution is retried and safely recorded without dropping grievance
    fail_grievance = models.Grievance(
        grievance_id="GRV-MOCK-FAIL",
        complaint_text="Transformer spark near Ward 4 Nanded.",
        location="Ward 4, Nanded",
        category="Street Lighting and Electricity",
        category_id="C009",
        department="Electricity Distribution Department",
        department_id="D005",
        status="Registered",
        policy_status="APPROVED",
        sla_days=5,
        due_at=now + timedelta(days=5),
        sensitive=False,
        identity_hiding_required=False,
        requires_human_review=False,
    )
    isolated_ps_db.add(fail_grievance)
    isolated_ps_db.flush()

    fail_report = executor.execute_for_decision(
        isolated_ps_db, fail_grievance, decision, models
    )
    isolated_ps_db.commit()

    assert fail_report.final_status == "Assigned"
    assert len(fail_report.failed_actions) == 1
    assert fail_report.failed_actions[0].action_name == "trigger_webhook"
    assert fail_report.failed_actions[0].status == "FAILED"
    assert fail_report.failed_actions[0].attempt_count == 2
    assert "Mock webhook delivery failed" in (fail_report.failed_actions[0].error_message or "")

    fail_audit = (
        isolated_ps_db.query(models.AuditLog)
        .filter_by(entity_id="GRV-MOCK-FAIL", action="ACTION_TRIGGER_WEBHOOK_FAILED")
        .one()
    )
    assert fail_audit.status == "FAILED"
    assert fail_audit.performed_by == "AI_SYSTEM"


def test_dev_scheme_mock_webhook_end_to_end_and_idempotent(isolated_ps_db, monkeypatch):
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    monkeypatch.setenv("ACTION_MOCK_WEBHOOK_ENABLED", "true")
    monkeypatch.setenv("ACTION_WEBHOOK_URL", "dev://mock-webhook")

    isolated_ps_db.add(
        models.DepartmentDirectoryEntry(
            officer_id="DEMO-OFFICER-D002-NANDED",
            officer_name="Demo Water Supply Officer - Nanded",
            department_id="D002",
            department="Water Supply Department",
            jurisdiction=["Nanded"],
            role="Department Officer",
            contact_channel="DEV_MOCK_ADAPTER",
            source_metadata={
                "source_fields": {"mock_webhook_id": "MOCK-WEBHOOK-D002"}
            },
            is_active=True,
        )
    )

    now = datetime.now(timezone.utc)
    grievance = models.Grievance(
        grievance_id="GRV-DEV-SCHEME-01",
        complaint_text="Water supply line burst in Ward 4 Nanded.",
        location="Ward 4, Nanded",
        category="Water Supply",
        category_id="C003",
        department="Water Supply Department",
        department_id="D002",
        status="Registered",
        policy_status="APPROVED",
        sla_days=3,
        due_at=now + timedelta(days=3),
        sensitive=False,
        identity_hiding_required=False,
        requires_human_review=False,
    )
    isolated_ps_db.add(grievance)
    isolated_ps_db.flush()

    decision = PolicyDecisionOutput(
        policy_status="APPROVED",
        category_id="C003",
        validated_category="Water Supply",
        department_id="D002",
        department_assigned="Water Supply Department",
        sla_days=3,
        due_at=now + timedelta(days=3),
        is_sensitive=False,
        identity_hiding_required=False,
        requires_human_review=False,
        decided_at=now,
    )
    executor = ActionAgentExecutor(max_attempts=2, sleep_fn=lambda _s: None)
    report1 = executor.execute_for_decision(isolated_ps_db, grievance, decision, models)
    isolated_ps_db.commit()
    report2 = executor.execute_for_decision(isolated_ps_db, grievance, decision, models)
    isolated_ps_db.commit()

    assert report1.final_status == "Assigned"
    assert not report1.failed_actions
    assert not report2.failed_actions

    wh_rows = (
        isolated_ps_db.query(models.ActionExecution)
        .filter_by(grievance_id="GRV-DEV-SCHEME-01", action_name="trigger_webhook")
        .all()
    )
    assert len(wh_rows) == 1
    assert wh_rows[0].status == "SUCCESS"
    assert "MOCK-RCPT-GRV-DEV-SCHEME-01-" in (wh_rows[0].details or "")
    assert "MOCK-WEBHOOK-D002" in (wh_rows[0].details or "")

    wh_audits = (
        isolated_ps_db.query(models.AuditLog)
        .filter_by(entity_id="GRV-DEV-SCHEME-01", action="WEBHOOK_TRIGGERED")
        .all()
    )
    assert len(wh_audits) == 1
    assert wh_audits[0].status == "SUCCESS"
