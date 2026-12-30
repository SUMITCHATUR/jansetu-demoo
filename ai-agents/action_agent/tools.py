from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import sys
from typing import Any, Callable, Literal
from urllib.parse import urlparse
from uuid import uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

_AI_AGENTS_DIR = Path(__file__).resolve().parents[1]
if str(_AI_AGENTS_DIR) not in sys.path:
    sys.path.insert(0, str(_AI_AGENTS_DIR))

from policy_agent.engine import (  # noqa: E402
    _is_verified_nanded_demo_locality,
    _verify_jurisdiction,
)
from policy_agent.schemas import PolicyDecisionOutput  # noqa: E402


ALLOWED_STATUS_TRANSITIONS = {
    "Registered": {"Assigned", "Under Review"},
    "Assigned": {"In Progress", "Under Review"},
    "In Progress": {"Resolved", "Under Review"},
    "Under Review": {"Assigned", "In Progress"},
    "Reopened": {"Assigned", "In Progress", "Under Review"},
    "Resolved": set(),
}


class InvalidStatusTransitionError(Exception):
    """Raised when an invalid grievance status transition is attempted."""


class ActionPolicyViolationError(Exception):
    """Raised when an automated action attempts to violate policy boundaries."""


def _norm(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", text.strip().lower())


def _get_existing_execution(db: Any, idempotency_key: str, models_module: Any):
    return (
        db.query(models_module.ActionExecution)
        .filter(models_module.ActionExecution.idempotency_key == idempotency_key)
        .first()
    )


def _record_execution(
    db: Any,
    *,
    idempotency_key: str,
    grievance_id: str,
    action_name: str,
    actor: str,
    status: str,
    attempt_count: int,
    details: str | None,
    error_message: str | None,
    models_module: Any,
):
    existing = _get_existing_execution(db, idempotency_key, models_module)
    if existing:
        existing.status = status
        existing.attempt_count = max(existing.attempt_count, attempt_count)
        existing.details = details
        existing.error_message = error_message
        return existing

    row = models_module.ActionExecution(
        idempotency_key=idempotency_key,
        grievance_id=grievance_id,
        action_name=action_name,
        actor=actor,
        status=status,
        attempt_count=attempt_count,
        details=details,
        error_message=error_message,
    )
    db.add(row)
    db.flush()
    return row


def create_audit_log(
    db: Any,
    *,
    action: str,
    entity_id: str,
    performed_by: str,
    details: str | None,
    models_module: Any,
    status: str = "SUCCESS",
    entity_type: str = "grievance",
    idempotency_key: str | None = None,
):
    """Persist an audit log entry with actor, details, timestamp, and success/failure status."""
    if idempotency_key:
        existing = _get_existing_execution(db, idempotency_key, models_module)
        if existing and existing.status == "SUCCESS":
            return None

    log_entry = models_module.AuditLog(
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        performed_by=performed_by,
        details=details,
        status=status,
    )
    db.add(log_entry)
    db.flush()

    if idempotency_key:
        _record_execution(
            db,
            idempotency_key=idempotency_key,
            grievance_id=entity_id,
            action_name=f"audit:{action}",
            actor=performed_by,
            status="SUCCESS",
            attempt_count=1,
            details=details,
            error_message=None,
            models_module=models_module,
        )
    return log_entry


def assign_department(
    db: Any,
    grievance: Any,
    decision: PolicyDecisionOutput,
    models_module: Any,
    actor: str = "AI_SYSTEM",
):
    """
    Assign department ONLY when Policy Agent approved against Category Master.
    Never invents department names.
    """
    idem_key = f"{grievance.grievance_id}:assign_department"
    existing = _get_existing_execution(db, idem_key, models_module)
    if existing and existing.status == "SUCCESS":
        return existing

    if (
        decision.policy_status != "APPROVED"
        or decision.requires_human_review
        or not decision.department_assigned
    ):
        grievance.department = "Pending Policy Check"
        details = (
            f"Department assignment withheld (policy_status={decision.policy_status}, "
            f"requires_human_review={decision.requires_human_review}). "
            f"{decision.review_reason or ''}"
        )
        exe = _record_execution(
            db,
            idempotency_key=idem_key,
            grievance_id=grievance.grievance_id,
            action_name="assign_department",
            actor=actor,
            status="SKIPPED",
            attempt_count=1,
            details=details,
            error_message=None,
            models_module=models_module,
        )
        create_audit_log(
            db,
            action="DEPARTMENT_ASSIGNMENT_SKIPPED",
            entity_id=grievance.grievance_id,
            performed_by=actor,
            details=details,
            models_module=models_module,
            status="SUCCESS",
            idempotency_key=f"{grievance.grievance_id}:audit_dept_skipped",
        )
        return exe

    grievance.department = decision.department_assigned
    if decision.validated_category:
        grievance.category = decision.validated_category
    details = (
        f"Assigned verified department '{decision.department_assigned}' "
        f"(department_id={decision.department_id}, category={decision.validated_category}, "
        f"category_id={decision.category_id})."
    )
    exe = _record_execution(
        db,
        idempotency_key=idem_key,
        grievance_id=grievance.grievance_id,
        action_name="assign_department",
        actor=actor,
        status="SUCCESS",
        attempt_count=1,
        details=details,
        error_message=None,
        models_module=models_module,
    )
    create_audit_log(
        db,
        action="DEPARTMENT_ASSIGNED",
        entity_id=grievance.grievance_id,
        performed_by=actor,
        details=details,
        models_module=models_module,
        status="SUCCESS",
        idempotency_key=f"{grievance.grievance_id}:audit_dept_assigned",
    )
    return exe


def assign_officer(
    db: Any,
    grievance: Any,
    decision: PolicyDecisionOutput,
    models_module: Any,
    actor: str = "AI_SYSTEM",
):
    """
    Assign an officer from the Department Directory after verifying department and jurisdiction.
    Never invents officer names; flags PENDING_OFFICER_ASSIGNMENT when unavailable.
    """
    idem_key = f"{grievance.grievance_id}:assign_officer"
    existing = _get_existing_execution(db, idem_key, models_module)
    if existing and existing.status == "SUCCESS":
        return existing

    if (
        decision.policy_status != "APPROVED"
        or decision.requires_human_review
        or getattr(grievance, "sensitive", None) is not False
        or getattr(grievance, "identity_hiding_required", None) is not False
        or getattr(decision, "is_sensitive", False)
        or getattr(decision, "identity_hiding_required", False)
    ):
        grievance.assigned_officer = None
        grievance.officer_assignment_status = "HUMAN_REVIEW_PENDING"
        details = "Officer assignment withheld pending human policy review."
        return _record_execution(
            db,
            idempotency_key=idem_key,
            grievance_id=grievance.grievance_id,
            action_name="assign_officer",
            actor=actor,
            status="SKIPPED",
            attempt_count=1,
            details=details,
            error_message=None,
            models_module=models_module,
        )

    target_dept = _norm(grievance.department)
    directory_rows = (
        db.query(models_module.DepartmentDirectoryEntry)
        .filter(models_module.DepartmentDirectoryEntry.is_active.is_(True))
        .order_by(models_module.DepartmentDirectoryEntry.id.asc())
        .all()
    )

    matched_officer = None
    location_clean = (grievance.location or "").strip()
    for row in directory_rows:
        if _norm(row.department) != target_dept:
            continue
        source_metadata = getattr(row, "source_metadata", None) or {}

        # Organizer-pack placeholders are never assignable officers.
        if source_metadata.get("synthetic_placeholder") is True:
            continue

        if not location_clean:
            continue

        # Narrow exception for the explicitly seeded Nanded demo test identity.
        # This is not an official government officer or operational contact.
        demo_officer_eligible = (
            os.getenv("JANSETU_DEMO_MODE", "").strip().lower()
            in {"1", "true", "yes"}
            and os.getenv("JANSETU_EXECUTION_MODE", "").strip().upper()
            == "LOCAL_TEST_MODE"
            and os.getenv("JANSETU_DEMO_DISTRICT_ID", "").strip()
            == "DEMO-DISTRICT-NANDED"
            and _norm(grievance.department_id) == "d003"
            and _norm(decision.department_id) == "d003"
            and _norm(row.department_id) == "d003"
            and _norm(row.department) == "sanitation department"
            and source_metadata.get("synthetic_demo_officer") is True
            and source_metadata.get("synthetic_placeholder") is False
            and source_metadata.get("real_government_employee") is False
            and source_metadata.get("operational_contact") is False
            and source_metadata.get("source_file")
            == "manual demo seed (jansetu_demo only)"
            and getattr(grievance, "sensitive", None) is False
            and getattr(grievance, "identity_hiding_required", None) is False
            and getattr(grievance, "requires_human_review", None) is False
            and not decision.requires_human_review
            and _is_verified_nanded_demo_locality(location_clean)
        )

        if demo_officer_eligible:
            matched_officer = row
            break

        ok, _ = _verify_jurisdiction(location_clean, row.jurisdiction)
        if ok:
            matched_officer = row
            break

    if not matched_officer:
        grievance.assigned_officer = None
        grievance.officer_assignment_status = "PENDING_OFFICER_ASSIGNMENT"
        details = (
            f"No verified officer in Department Directory for department='{grievance.department}' "
            f"and location='{grievance.location or 'N/A'}'. Flagged PENDING_OFFICER_ASSIGNMENT."
        )
        exe = _record_execution(
            db,
            idempotency_key=idem_key,
            grievance_id=grievance.grievance_id,
            action_name="assign_officer",
            actor=actor,
            status="SKIPPED",
            attempt_count=1,
            details=details,
            error_message=None,
            models_module=models_module,
        )
        create_audit_log(
            db,
            action="OFFICER_ASSIGNMENT_PENDING",
            entity_id=grievance.grievance_id,
            performed_by=actor,
            details=details,
            models_module=models_module,
            status="SUCCESS",
            idempotency_key=f"{grievance.grievance_id}:audit_officer_pending",
        )
        return exe

    grievance.assigned_officer = matched_officer.officer_name
    grievance.officer_assignment_status = "ASSIGNED"
    details = (
        f"Assigned officer '{matched_officer.officer_name}' ({matched_officer.officer_id}) "
        f"for department '{grievance.department}'."
    )
    exe = _record_execution(
        db,
        idempotency_key=idem_key,
        grievance_id=grievance.grievance_id,
        action_name="assign_officer",
        actor=actor,
        status="SUCCESS",
        attempt_count=1,
        details=details,
        error_message=None,
        models_module=models_module,
    )
    create_audit_log(
        db,
        action="OFFICER_ASSIGNED",
        entity_id=grievance.grievance_id,
        performed_by=actor,
        details=details,
        models_module=models_module,
        status="SUCCESS",
        idempotency_key=f"{grievance.grievance_id}:audit_officer_assigned",
    )
    return exe


def update_grievance_status(
    db: Any,
    grievance: Any,
    new_status: str,
    changed_by: str,
    note: str | None,
    models_module: Any,
    *,
    allow_resolved: bool = False,
):
    """
    Controlled status transition helper enforcing ALLOWED_STATUS_TRANSITIONS.
    Automated Action Agent actors cannot mark grievances 'Resolved'.
    """
    if new_status == "Resolved" and not allow_resolved:
        raise ActionPolicyViolationError(
            "Automated Action Agent cannot mark a grievance Resolved; "
            "only an authorized officer may record ground-level resolution."
        )

    idem_key = f"{grievance.grievance_id}:status:{grievance.status}->{new_status}"
    existing = _get_existing_execution(db, idem_key, models_module)
    if existing and existing.status == "SUCCESS":
        return existing

    old_status = grievance.status
    if old_status == new_status:
        return _record_execution(
            db,
            idempotency_key=idem_key,
            grievance_id=grievance.grievance_id,
            action_name="update_grievance_status",
            actor=changed_by,
            status="SUCCESS",
            attempt_count=1,
            details=f"Status already '{new_status}' (idempotent).",
            error_message=None,
            models_module=models_module,
        )

    allowed = ALLOWED_STATUS_TRANSITIONS.get(old_status, set())
    if new_status not in allowed:
        raise InvalidStatusTransitionError(
            f"Cannot change status from {old_status} to {new_status}"
        )

    grievance.status = new_status
    db.add(
        models_module.StatusHistory(
            grievance_pk=grievance.id,
            old_status=old_status,
            new_status=new_status,
            changed_by=changed_by,
            note=note,
        )
    )
    details = f"Status changed from {old_status} to {new_status}. {note or ''}".strip()
    exe = _record_execution(
        db,
        idempotency_key=idem_key,
        grievance_id=grievance.grievance_id,
        action_name="update_grievance_status",
        actor=changed_by,
        status="SUCCESS",
        attempt_count=1,
        details=details,
        error_message=None,
        models_module=models_module,
    )
    create_audit_log(
        db,
        action="STATUS_UPDATED",
        entity_id=grievance.grievance_id,
        performed_by=changed_by,
        details=details,
        models_module=models_module,
        status="SUCCESS",
        idempotency_key=f"{grievance.grievance_id}:audit_status:{old_status}->{new_status}",
    )
    return exe


def create_notification(
    db: Any,
    grievance: Any,
    *,
    recipient_role: str,
    recipient_name: str,
    message: str,
    models_module: Any,
    payload: dict[str, Any] | None = None,
    channel: str = "DEV_MOCK_ADAPTER",
    actor: str = "AI_SYSTEM",
):
    """
    Persist a notification event through the clearly labelled development mock adapter.
    Never claims real email/SMS delivery.
    """
    notif_idem = f"{grievance.grievance_id}:notify:{recipient_role}"
    existing = (
        db.query(models_module.Notification)
        .filter(models_module.Notification.idempotency_key == notif_idem)
        .first()
    )
    if existing:
        return existing

    notif = models_module.Notification(
        idempotency_key=notif_idem,
        grievance_id=grievance.grievance_id,
        recipient_role=recipient_role,
        recipient_name=recipient_name,
        channel=channel,
        delivery_status="DELIVERED_DEV_MOCK",
        message=message,
        payload=payload,
    )
    db.add(notif)
    db.flush()

    _record_execution(
        db,
        idempotency_key=f"{grievance.grievance_id}:create_notification:{recipient_role}",
        grievance_id=grievance.grievance_id,
        action_name="create_notification",
        actor=actor,
        status="SUCCESS",
        attempt_count=1,
        details=f"[{channel}] Notification recorded for {recipient_role} ({recipient_name}).",
        error_message=None,
        models_module=models_module,
    )
    create_audit_log(
        db,
        action="NOTIFICATION_DISPATCHED",
        entity_id=grievance.grievance_id,
        performed_by=actor,
        details=f"[{channel}] Target={recipient_role}:{recipient_name}",
        models_module=models_module,
        status="SUCCESS",
        idempotency_key=f"{grievance.grievance_id}:audit_notify:{recipient_role}",
    )
    return notif


def _is_local_mock_target(url: str) -> bool:
    cleaned = (url or "").strip()
    if not cleaned:
        return True
    parsed = urlparse(cleaned)
    if parsed.scheme == "dev":
        return True
    if parsed.scheme in {"http", "https"}:
        return (parsed.hostname or "").lower() in {"127.0.0.1", "localhost", "::1"}
    return False


def _resolve_mock_webhook_id(db: Any, grievance: Any, models_module: Any) -> str:
    department_id = getattr(grievance, "department_id", None)
    directory_model = getattr(models_module, "DepartmentDirectoryEntry", None)
    if db is not None and directory_model is not None and department_id:
        rows = (
            db.query(directory_model)
            .filter(
                directory_model.department_id == department_id,
                directory_model.is_active.is_(True),
            )
            .order_by(directory_model.id.asc())
            .all()
        )
        for row in rows:
            meta = getattr(row, "source_metadata", None) or {}
            source_fields = meta.get("source_fields") if isinstance(meta, dict) else None
            if isinstance(source_fields, dict) and source_fields.get("mock_webhook_id"):
                return str(source_fields["mock_webhook_id"])
    if department_id:
        return f"MOCK-WEBHOOK-{department_id}"
    return "DEV-MOCK-WEBHOOK"


class MockWebhookPayload(BaseModel):
    model_config = ConfigDict(extra="allow")

    event: str = Field(min_length=1, max_length=120)
    delivery_mode: Literal["DEV_MOCK_ADAPTER"]
    mock_webhook_id: str = Field(min_length=1, max_length=120)
    grievance_id: str = Field(min_length=1, max_length=64)
    department: str | None = None
    assigned_officer: str | None = None
    status: str | None = None


class MockWebhookReceipt(BaseModel):
    model_config = ConfigDict(extra="allow")

    ok: bool = True
    status: Literal["ACCEPTED", "DELIVERED_DEV_MOCK", "OK"]
    receipt_id: str | None = Field(default=None, min_length=1, max_length=120)
    mock_webhook_id: str | None = Field(default=None, max_length=120)


def deterministic_mock_receipt_id(
    grievance_id: str,
    event: str,
    mock_webhook_id: str,
) -> str:
    """Return a deterministic mock webhook receipt identifier for fixture workflows."""
    digest = hashlib.sha256(
        f"{grievance_id}|{event}|{mock_webhook_id}".encode("utf-8")
    ).hexdigest()[:8].upper()
    return f"MOCK-RCPT-{grievance_id}-{digest}"


def extract_webhook_trace_metadata(action_row: Any) -> dict[str, Any]:
    """Extract safe, allowlisted mock-webhook fields from an ActionExecution record."""
    if action_row is None:
        return {}
    status = getattr(action_row, "status", None)
    details = str(getattr(action_row, "details", None) or "")
    meta: dict[str, Any] = {}
    if status:
        meta["webhook_status"] = str(status)
    if "DEV_MOCK_ADAPTER" in details:
        meta["delivery_mode"] = "DEV_MOCK_ADAPTER"
    receipt_match = re.search(r"receipt_id=([A-Za-z0-9_-]+)", details)
    if receipt_match:
        meta["receipt_id"] = receipt_match.group(1)
    webhook_id_match = re.search(r"mock_webhook_id=([A-Za-z0-9_-]+)", details)
    if webhook_id_match:
        meta["mock_webhook_id"] = webhook_id_match.group(1)
    if "status=ACCEPTED" in details and status == "SUCCESS":
        meta["webhook_status"] = "ACCEPTED"
    return meta


def process_local_mock_webhook(
    payload: dict[str, Any],
    *,
    deterministic: bool = False,
) -> dict[str, Any]:
    """Validate and acknowledge a local demo webhook payload without external delivery."""
    validated = MockWebhookPayload.model_validate(payload)
    receipt_id = (
        deterministic_mock_receipt_id(
            validated.grievance_id,
            validated.event,
            validated.mock_webhook_id,
        )
        if deterministic
        else f"MOCK-RCPT-{validated.grievance_id}-{uuid4().hex[:8].upper()}"
    )
    response: dict[str, Any] = {
        "ok": True,
        "status": "ACCEPTED",
        "delivery_mode": validated.delivery_mode,
        "adapter": "DEV_MOCK_ADAPTER",
        "mock_webhook_id": validated.mock_webhook_id,
        "event": validated.event,
        "grievance_id": validated.grievance_id,
        "receipt_id": receipt_id,
        "received_at": datetime.now(timezone.utc).isoformat(),
    }
    if payload.get("synthetic") is True:
        response["synthetic_fixture"] = True
    return response


def _process_mock_webhook_response(raw_response: Any) -> str:
    if isinstance(raw_response, dict):
        if raw_response.get("ok") is False:
            raise RuntimeError("Mock webhook endpoint returned ok=false.")
        resp_status = str(raw_response.get("status") or "").strip().upper()
        if resp_status in {"FAILED", "ERROR", "REJECTED"}:
            raise RuntimeError(f"Mock webhook endpoint returned status={resp_status}.")
        if "status" in raw_response:
            validated = MockWebhookReceipt.model_validate(
                {**raw_response, "status": resp_status}
            )
            parts = [f"status={validated.status}"]
            if validated.receipt_id:
                parts.append(f"receipt_id={validated.receipt_id}")
            if validated.mock_webhook_id:
                parts.append(f"mock_webhook_id={validated.mock_webhook_id}")
            return "; ".join(parts)
        status_code = raw_response.get("status_code")
        if isinstance(status_code, int):
            if status_code >= 400:
                raise RuntimeError(f"Mock webhook endpoint returned HTTP {status_code}.")
            return f"http_status={status_code}"
        raise RuntimeError("Mock webhook response lacked a recognized status.")
    status_code = getattr(raw_response, "status_code", None)
    if isinstance(status_code, int):
        if status_code >= 400:
            raise RuntimeError(f"Mock webhook endpoint returned HTTP {status_code}.")
        return f"http_status={status_code}"
    raise RuntimeError("Mock webhook endpoint returned an invalid response.")


def trigger_webhook(
    db: Any,
    grievance: Any,
    *,
    event_name: str,
    payload: dict[str, Any],
    models_module: Any,
    webhook_url: str | None = None,
    dispatcher: Callable[[str, dict[str, Any]], Any] | None = None,
    actor: str = "AI_SYSTEM",
    synthetic: bool = False,
):
    """
    Trigger a development webhook after explicit opt-in.
    In demo mode, external webhooks remain strictly disabled; only explicit
    local/in-process mock webhook execution via ACTION_MOCK_WEBHOOK_ENABLED=true
    with a local dev://, loopback, or in-process target is permitted.
    Synthetic workflows always route exclusively through the fixture-only
    in-process mock webhook receiver and never make external HTTP calls.
    """
    idem_key = f"{grievance.grievance_id}:webhook:{event_name}"
    existing = _get_existing_execution(db, idem_key, models_module)
    if existing and existing.status == "SUCCESS":
        return existing

    if synthetic:
        target_url = "dev://synthetic-mock-webhook"
        mock_webhook_id = _resolve_mock_webhook_id(db, grievance, models_module)
        try:
            validated_payload = MockWebhookPayload.model_validate(
                {
                    "event": event_name,
                    "delivery_mode": "DEV_MOCK_ADAPTER",
                    "mock_webhook_id": mock_webhook_id,
                    "grievance_id": grievance.grievance_id,
                    "synthetic": True,
                    **payload,
                }
            )
            outbound_payload = validated_payload.model_dump()
        except ValidationError as exc:
            raise RuntimeError(
                f"Invalid mock webhook payload: {exc.errors()[0]['msg']}"
            ) from None
        try:
            if dispatcher is not None:
                raw_response = dispatcher(target_url, outbound_payload)
            else:
                raw_response = process_local_mock_webhook(
                    outbound_payload,
                    deterministic=True,
                )
            response_summary = _process_mock_webhook_response(raw_response)
        except Exception as exc:
            raise RuntimeError(f"Mock webhook delivery failed: {exc}") from None

        exe = _record_execution(
            db,
            idempotency_key=idem_key,
            grievance_id=grievance.grievance_id,
            action_name="trigger_webhook",
            actor=actor,
            status="SUCCESS",
            attempt_count=1,
            details=(
                f"[DEV_MOCK_ADAPTER] Synthetic fixture mock webhook '{event_name}' "
                f"processed via {target_url} ({response_summary})."
            ),
            error_message=None,
            models_module=models_module,
        )
        create_audit_log(
            db,
            action="WEBHOOK_TRIGGERED",
            entity_id=grievance.grievance_id,
            performed_by=actor,
            details=(
                f"[DEV_MOCK_ADAPTER] Synthetic fixture Event={event_name}; "
                f"target={target_url}; {response_summary}"
            ),
            models_module=models_module,
            status="SUCCESS",
            idempotency_key=f"{grievance.grievance_id}:audit_webhook:{event_name}",
        )
        return exe

    judging_mode = os.getenv("JANSETU_EXECUTION_MODE", "").strip().upper() == "JUDGING_MODE"
    demo_mode = os.getenv("JANSETU_DEMO_MODE", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }
    webhook_enabled = os.getenv("ACTION_WEBHOOK_ENABLED", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }
    mock_webhook_enabled = os.getenv("ACTION_MOCK_WEBHOOK_ENABLED", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }

    if judging_mode:
        target_url = ""
        dispatcher = None
        disabled_reason = (
            "DEV_WEBHOOK_DISABLED: Webhook delivery is disabled in JUDGING_MODE."
        )
    elif demo_mode:
        if not mock_webhook_enabled:
            target_url = ""
            dispatcher = None
            disabled_reason = (
                "DEV_WEBHOOK_DISABLED: External webhook delivery is disabled in demo mode."
            )
        else:
            candidate_url = (
                webhook_url
                if webhook_url is not None
                else (os.getenv("ACTION_WEBHOOK_URL") or "").strip()
            )
            if not _is_local_mock_target(candidate_url):
                target_url = ""
                dispatcher = None
                disabled_reason = (
                    "DEV_WEBHOOK_DISABLED: External webhook delivery is disabled in demo mode."
                )
            else:
                target_url = candidate_url or "dev://mock-webhook"
                disabled_reason = None
    elif not webhook_enabled:
        target_url = ""
        dispatcher = None
        disabled_reason = (
            "DEV_WEBHOOK_DISABLED: External webhook delivery is not explicitly enabled."
        )
    else:
        target_url = (
            webhook_url
            if webhook_url is not None
            else (os.getenv("ACTION_WEBHOOK_URL") or "").strip()
        )
        disabled_reason = None

    if disabled_reason or (not target_url and dispatcher is None):
        return _record_execution(
            db,
            idempotency_key=idem_key,
            grievance_id=grievance.grievance_id,
            action_name="trigger_webhook",
            actor=actor,
            status="SKIPPED",
            attempt_count=1,
            details=disabled_reason
            or "DEV_WEBHOOK_DISABLED: No ACTION_WEBHOOK_URL configured.",
            error_message=None,
            models_module=models_module,
        )

    if demo_mode:
        mock_webhook_id = _resolve_mock_webhook_id(db, grievance, models_module)
        try:
            validated_payload = MockWebhookPayload.model_validate(
                {
                    "event": event_name,
                    "delivery_mode": "DEV_MOCK_ADAPTER",
                    "mock_webhook_id": mock_webhook_id,
                    "grievance_id": grievance.grievance_id,
                    **payload,
                }
            )
            outbound_payload = validated_payload.model_dump()
        except ValidationError as exc:
            raise RuntimeError(f"Invalid mock webhook payload: {exc.errors()[0]['msg']}") from None
        try:
            if dispatcher is not None:
                raw_response = dispatcher(target_url, outbound_payload)
            elif target_url.startswith("dev://"):
                raw_response = process_local_mock_webhook(outbound_payload)
            else:
                with httpx.Client(timeout=5.0) as client:
                    resp = client.post(target_url, json=outbound_payload)
                    resp.raise_for_status()
                    try:
                        raw_response = resp.json()
                    except ValueError:
                        raw_response = {"status_code": resp.status_code}
            response_summary = _process_mock_webhook_response(raw_response)
        except Exception as exc:
            raise RuntimeError(f"Mock webhook delivery failed: {exc}") from None

        exe = _record_execution(
            db,
            idempotency_key=idem_key,
            grievance_id=grievance.grievance_id,
            action_name="trigger_webhook",
            actor=actor,
            status="SUCCESS",
            attempt_count=1,
            details=(
                f"[DEV_MOCK_ADAPTER] Mock webhook '{event_name}' processed via "
                f"{target_url} ({response_summary})."
            ),
            error_message=None,
            models_module=models_module,
        )
        create_audit_log(
            db,
            action="WEBHOOK_TRIGGERED",
            entity_id=grievance.grievance_id,
            performed_by=actor,
            details=f"[DEV_MOCK_ADAPTER] Event={event_name}; target={target_url}; {response_summary}",
            models_module=models_module,
            status="SUCCESS",
            idempotency_key=f"{grievance.grievance_id}:audit_webhook:{event_name}",
        )
        return exe

    try:
        if dispatcher is not None:
            dispatcher(target_url or "dev://mock-webhook", payload)
        else:
            with httpx.Client(timeout=5.0) as client:
                resp = client.post(target_url, json={"event": event_name, **payload})
                resp.raise_for_status()
    except Exception:
        raise RuntimeError("Webhook delivery failed.") from None

    exe = _record_execution(
        db,
        idempotency_key=idem_key,
        grievance_id=grievance.grievance_id,
        action_name="trigger_webhook",
        actor=actor,
        status="SUCCESS",
        attempt_count=1,
        details=f"Webhook '{event_name}' delivered to development endpoint.",
        error_message=None,
        models_module=models_module,
    )
    create_audit_log(
        db,
        action="WEBHOOK_TRIGGERED",
        entity_id=grievance.grievance_id,
        performed_by=actor,
        details=f"Event={event_name}",
        models_module=models_module,
        status="SUCCESS",
        idempotency_key=f"{grievance.grievance_id}:audit_webhook:{event_name}",
    )
    return exe
