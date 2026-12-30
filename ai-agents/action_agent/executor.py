import csv
from io import StringIO
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
import re
import sys
import time
from typing import Any, Callable

from pydantic import ValidationError

from observability import observation

_AI_AGENTS_DIR = Path(__file__).resolve().parents[1]
if str(_AI_AGENTS_DIR) not in sys.path:
    sys.path.insert(0, str(_AI_AGENTS_DIR))

from policy_agent.engine import verify_department_directory_mapping  # noqa: E402
from policy_agent.schemas import (  # noqa: E402
    DepartmentDirectoryPolicyEntry,
    PolicyDecisionOutput,
)

from .schemas import (  # noqa: E402
    ActionExecutionSummary,
    ActionRunReport,
    DepartmentDirectoryImportRequest,
    DepartmentDirectoryImportResponse,
    DepartmentDirectoryRecordInput,
    NotificationSummary,
)
from .tools import (  # noqa: E402
    assign_department,
    assign_officer,
    create_audit_log,
    create_notification,
    extract_webhook_trace_metadata,
    trigger_webhook,
    update_grievance_status,
)


logger = logging.getLogger("dragon_breath.action_agent")


class DirectoryImportError(Exception):
    """Raised when Department Directory CSV/JSON input is invalid."""


def _parse_jurisdiction(value: Any) -> list[str] | None:
    if value is None:
        return None
    if isinstance(value, list):
        cleaned = [str(v).strip() for v in value if str(v).strip()]
        return cleaned or None
    text = str(value).strip()
    if not text or text.lower() in {"null", "none"}:
        return None
    text = re.sub(r"^all\s+\d+\s+sample talukas\s*:\s*", "", text, flags=re.IGNORECASE)
    parts = [p.strip() for p in re.split(r"[,;|]", text) if p.strip()]
    return parts or None


def _parse_boolean(value: Any, field_name: str) -> bool:
    if isinstance(value, bool):
        return value
    text = "" if value is None else str(value).strip().lower()
    if text in {"true", "1", "yes", "y"}:
        return True
    if text in {"false", "0", "no", "n"}:
        return False
    raise DirectoryImportError(f"{field_name} must be a valid boolean value.")


def import_department_directory(
    db: Any,
    request: DepartmentDirectoryImportRequest,
    models_module: Any,
) -> DepartmentDirectoryImportResponse:
    judging_mode = os.getenv("JANSETU_EXECUTION_MODE", "").strip().upper() == "JUDGING_MODE"
    if judging_mode:
        if request.synthetic_demo:
            raise DirectoryImportError(
                "Synthetic Department Directory import is prohibited in JUDGING_MODE."
            )
    raw_rows: list[dict[str, Any]]
    if request.source_format == "csv":
        reader = csv.DictReader(StringIO(request.raw_content.lstrip("\ufeff")))
        if not reader.fieldnames:
            raise DirectoryImportError("CSV directory file has no header row.")
        raw_rows = [dict(r) for r in reader]
    else:
        try:
            parsed = json.loads(request.raw_content)
        except json.JSONDecodeError as exc:
            raise DirectoryImportError(f"Invalid JSON directory payload: {exc.msg}") from exc
        if isinstance(parsed, dict) and isinstance(parsed.get("records"), list):
            parsed = parsed["records"]
        if not isinstance(parsed, list) or not all(isinstance(r, dict) for r in parsed):
            raise DirectoryImportError("JSON directory payload must be a list of objects.")
        raw_rows = parsed

    if not raw_rows:
        raise DirectoryImportError("Department Directory dataset contains zero records.")

    validated: list[DepartmentDirectoryRecordInput] = []
    seen_officer_ids: set[str] = set()
    seen_department_ids: set[str] = set()
    synthetic_source_fields = {
        "department_id",
        "department_name",
        "service_scope",
        "jurisdiction_type",
        "jurisdiction_mapping",
        "contact_email_demo",
        "contact_channel",
        "mock_webhook_id",
        "is_real_contact",
        "notes",
    }
    import hashlib

    directory_csv_sha256 = hashlib.sha256(
        request.raw_content.lstrip("\ufeff").encode("utf-8")
    ).hexdigest().upper()

    verified_demo_organizer_csv = (
        request.synthetic_demo
        and os.getenv("JANSETU_DEMO_MODE", "").strip().lower()
        in {"1", "true", "yes"}
        and os.getenv("JANSETU_EXECUTION_MODE", "").strip().upper()
        != "JUDGING_MODE"
        and directory_csv_sha256
        == "B4D2BE047F36AD622DB6FDEDD98284B4C3B20996321DF671A4A9E21B162938B1"
    )

    for idx, row in enumerate(raw_rows, start=1):
        norm = {str(k).strip().lower(): v for k, v in row.items()}
        if request.synthetic_demo:
            missing_fields = synthetic_source_fields.difference(norm)
            if missing_fields:
                raise DirectoryImportError(
                    f"Row {idx} missing required synthetic source field(s): "
                    f"{', '.join(sorted(missing_fields))}."
                )
            if any(not str(norm[field] or "").strip() for field in synthetic_source_fields):
                raise DirectoryImportError(f"Row {idx} has an empty synthetic source field.")

            department_id = str(norm["department_id"]).strip()
            if not re.fullmatch(r"D\d{3}", department_id):
                raise DirectoryImportError(
                    f"Row {idx} has an invalid synthetic department_id."
                )
            if _parse_boolean(norm["is_real_contact"], "is_real_contact"):
                raise DirectoryImportError(
                    f"Row {idx} identifies a real contact; synthetic import rejected."
                )
            source_metadata = {
                "source_file": "datasets/organizer_pack/department_directory.csv",
                "is_synthetic": True,
                "synthetic_placeholder": True,
                "synthetic_origin": (
                    "Organizer-provided synthetic hackathon data; not a verified "
                    "government department directory."
                ),
                "operational_contact": False,
                "organizer_pack_verified": verified_demo_organizer_csv,
                "organizer_pack_dataset_id": "hackfusion4-organizer-pack",
                "organizer_pack_manifest_sha256": (
                    "fc35c5271fcb33e9d44909e4f986e6eb5bbf90f14afc1a3f9a60822d85be8d73"
                    if verified_demo_organizer_csv else None
                ),
                "department_directory_sha256": (
                    directory_csv_sha256 if verified_demo_organizer_csv else None
                ),
                "source_fields": dict(row),
            }
            jurisdiction_mapping = str(norm["jurisdiction_mapping"]).strip()
            payload = {
                "officer_id": f"DEMO-OFFICER-{department_id}",
                "officer_name": f"Synthetic Demo Routing Placeholder ({department_id})",
                "department_id": department_id,
                "department": norm["department_name"],
                "jurisdiction": _parse_jurisdiction(jurisdiction_mapping),
                "role": "Synthetic Demo Routing Placeholder (non-human)",
                "contact_channel": "DEV_MOCK_ADAPTER",
                "source_metadata": source_metadata,
            }
        else:
            payload = {
                "officer_id": norm.get("officer_id"),
                "officer_name": norm.get("officer_name"),
                "department_id": norm.get("department_id"),
                "department": norm.get("department"),
                "jurisdiction": _parse_jurisdiction(norm.get("jurisdiction")),
                "role": norm.get("role"),
                "contact_channel": norm.get("contact_channel") or "DEV_MOCK_ADAPTER",
                "source_metadata": (
                    {
                        **(
                            norm.get("source_metadata")
                            if isinstance(norm.get("source_metadata"), dict)
                            else {}
                        ),
                        "_dataset_source": request.dataset_source,
                        "_dataset_version": request.dataset_version,
                        "_import_timestamp": datetime.now(timezone.utc).isoformat(),
                        "_approved_evaluation_dataset": True,
                        "_synthetic_organizer_pack": False,
                    }
                    if judging_mode
                    else norm.get("source_metadata")
                ),
            }
        try:
            record = DepartmentDirectoryRecordInput.model_validate(payload)
        except ValidationError as exc:
            raise DirectoryImportError(f"Row {idx} invalid: {exc.errors()[0]['msg']}") from exc
        if record.officer_id in seen_officer_ids:
            raise DirectoryImportError(f"Row {idx} duplicates officer_id '{record.officer_id}'.")
        seen_officer_ids.add(record.officer_id)
        if request.synthetic_demo:
            if record.department_id in seen_department_ids:
                raise DirectoryImportError(
                    f"Row {idx} duplicates department_id '{record.department_id}'."
                )
            seen_department_ids.add(record.department_id)
        validated.append(record)

    if request.synthetic_demo:
        directory_model = models_module.DepartmentDirectoryEntry
        active_entries = (
            db.query(directory_model)
            .filter(directory_model.is_active.is_(True))
            .all()
        )
        if active_entries:
            incoming_by_officer = {record.officer_id: record for record in validated}
            existing_by_officer = {entry.officer_id: entry for entry in active_entries}
            if (
                len(active_entries) == len(validated)
                and len(existing_by_officer) == len(validated)
                and set(existing_by_officer) == set(incoming_by_officer)
                and all(
                    existing_by_officer[record.officer_id].department_id == record.department_id
                    and existing_by_officer[record.officer_id].department == record.department
                    and existing_by_officer[record.officer_id].officer_name == record.officer_name
                    and existing_by_officer[record.officer_id].jurisdiction == record.jurisdiction
                    and existing_by_officer[record.officer_id].role == record.role
                    and existing_by_officer[record.officer_id].contact_channel
                    == record.contact_channel
                    and existing_by_officer[record.officer_id].source_metadata
                    == record.source_metadata
                    for record in validated
                )
            ):
                return DepartmentDirectoryImportResponse(
                    message=(
                        "Identical synthetic Department Directory is already active; "
                        "no duplicate was created."
                    ),
                    record_count=len(validated),
                    uploaded_by=request.uploaded_by,
                )
            raise DirectoryImportError(
                "Active Department Directory records conflict with the synthetic import; "
                "no records were changed."
            )

        department_ids = [record.department_id for record in validated]
        officer_ids = [record.officer_id for record in validated]
        historical_conflicts = (
            db.query(directory_model)
            .filter(
                (directory_model.department_id.in_(department_ids))
                | (directory_model.officer_id.in_(officer_ids))
            )
            .count()
        )
        if historical_conflicts:
            raise DirectoryImportError(
                "Existing Department Directory records conflict with the synthetic import; "
                "no records were changed."
            )
    else:
        directory_model = models_module.DepartmentDirectoryEntry
        active_entries = (
            db.query(directory_model)
            .filter(directory_model.is_active.is_(True))
            .all()
        )
        if active_entries:
            def _strip_import_ts(meta: Any) -> dict[str, Any]:
                if not isinstance(meta, dict):
                    return {}
                return {k: v for k, v in meta.items() if k != "_import_timestamp"}

            incoming_by_officer = {record.officer_id: record for record in validated}
            existing_by_officer = {entry.officer_id: entry for entry in active_entries}
            if (
                len(active_entries) == len(validated)
                and len(existing_by_officer) == len(validated)
                and set(existing_by_officer) == set(incoming_by_officer)
                and all(
                    existing_by_officer[record.officer_id].department_id == record.department_id
                    and existing_by_officer[record.officer_id].department == record.department
                    and existing_by_officer[record.officer_id].officer_name == record.officer_name
                    and existing_by_officer[record.officer_id].jurisdiction == record.jurisdiction
                    and existing_by_officer[record.officer_id].role == record.role
                    and existing_by_officer[record.officer_id].contact_channel == record.contact_channel
                    and _strip_import_ts(existing_by_officer[record.officer_id].source_metadata)
                    == _strip_import_ts(record.source_metadata)
                    for record in validated
                )
            ):
                return DepartmentDirectoryImportResponse(
                    message=(
                        "Identical Department Directory is already active; "
                        "no duplicate was created."
                    ),
                    record_count=len(validated),
                    uploaded_by=request.uploaded_by,
                )

    db.query(models_module.DepartmentDirectoryEntry).filter(
        models_module.DepartmentDirectoryEntry.is_active.is_(True)
    ).update({"is_active": False}, synchronize_session=False)

    for rec in validated:
        db.add(
            models_module.DepartmentDirectoryEntry(
                officer_id=rec.officer_id,
                officer_name=rec.officer_name,
                department_id=rec.department_id,
                department=rec.department,
                jurisdiction=rec.jurisdiction,
                role=rec.role,
                contact_channel=rec.contact_channel,
                source_metadata=rec.source_metadata,
                is_active=True,
            )
        )

    create_audit_log(
        db,
        action="DEPARTMENT_DIRECTORY_IMPORTED",
        entity_id="DIRECTORY",
        entity_type="department_directory",
        performed_by=request.uploaded_by,
        details=f"Imported {len(validated)} Department Directory officer record(s).",
        models_module=models_module,
        status="SUCCESS",
    )

    db.commit()
    return DepartmentDirectoryImportResponse(
        message="Department Directory imported and activated successfully.",
        record_count=len(validated),
        uploaded_by=request.uploaded_by,
    )


class ActionAgentExecutor:
    """
    Executes controlled post-policy backend tools with savepoints, bounded retries,
    idempotency keys, audit logging, and safe failure recovery.
    """

    def __init__(
        self,
        max_attempts: int = 3,
        sleep_fn: Callable[[float], None] = time.sleep,
        webhook_dispatcher: Callable[[str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.max_attempts = max(1, min(5, max_attempts))
        self._sleep = sleep_fn
        self._webhook_dispatcher = webhook_dispatcher

    @staticmethod
    def _latest_audit_event_reference(
        db: Any,
        *,
        grievance_id: str,
        models_module: Any,
    ) -> str | None:
        audit_event = (
            db.query(models_module.AuditLog)
            .filter(models_module.AuditLog.entity_id == grievance_id)
            .order_by(models_module.AuditLog.id.desc())
            .first()
        )
        return str(audit_event.id) if audit_event else None

    def _run_step_with_retry(
        self,
        db: Any,
        *,
        grievance_id: str,
        action_name: str,
        idempotency_key: str,
        models_module: Any,
        fn: Callable[[], Any],
        actor: str = "AI_SYSTEM",
        allow_skipped_retry: bool = False,
    ) -> tuple[bool, Any]:
        existing = (
            db.query(models_module.ActionExecution)
            .filter(models_module.ActionExecution.idempotency_key == idempotency_key)
            .first()
        )
        if existing and (
            existing.status == "SUCCESS"
            or (existing.status == "SKIPPED" and not allow_skipped_retry)
        ):
            audit_ref = self._latest_audit_event_reference(
                db,
                grievance_id=grievance_id,
                models_module=models_module,
            )
            with observation(
                "Action Tool",
                as_type="tool",
                metadata={
                    "tool_name": action_name,
                    "actor": actor,
                    "tool_status": existing.status,
                    "idempotent_reuse": True,
                    "retry_count": max(0, existing.attempt_count - 1),
                    "audit_event_reference": [audit_ref] if audit_ref else [],
                },
            ):
                pass
            return True, existing

        last_exc: Exception | None = None
        for attempt in range(1, self.max_attempts + 1):
            with observation(
                "Action Tool",
                as_type="tool",
                metadata={
                    "tool_name": action_name,
                    "actor": actor,
                    "attempt": attempt,
                    "retry_count": attempt - 1,
                    "idempotent_reuse": False,
                },
            ) as trace:
                try:
                    with db.begin_nested():
                        res = fn()
                    row = (
                        db.query(models_module.ActionExecution)
                        .filter(models_module.ActionExecution.idempotency_key == idempotency_key)
                        .first()
                    )
                    if row and attempt > 1:
                        row.attempt_count = attempt
                        row.details = f"{row.details or ''} (Recovered on attempt {attempt})".strip()
                    audit_ref = self._latest_audit_event_reference(
                        db,
                        grievance_id=grievance_id,
                        models_module=models_module,
                    )
                    extra_meta: dict[str, Any] = {}
                    if action_name == "trigger_webhook" and row is not None:
                        extra_meta.update(extract_webhook_trace_metadata(row))
                    trace.update(
                        metadata={
                            "actor": actor,
                            "tool_status": row.status if row else "SUCCESS",
                            "audit_event_reference": [audit_ref] if audit_ref else [],
                            **extra_meta,
                        }
                    )
                    return True, res
                except Exception as exc:
                    last_exc = exc
                    trace.update(
                        metadata={"tool_status": "FAILED", "error_type": type(exc).__name__},
                        error_code="ACTION_TOOL_FAILED",
                    )
                    logger.warning(
                        "Action step '%s' failed for %s on attempt %d/%d: %s",
                        action_name,
                        grievance_id,
                        attempt,
                        self.max_attempts,
                        exc,
                    )
                    if attempt < self.max_attempts:
                        self._sleep(0.1 * (2 ** (attempt - 1)))

        # Record failure cleanly without crashing transaction or dropping grievance
        error_msg = str(last_exc) if last_exc else "Unknown action error"
        with db.begin_nested():
            failed_row = (
                db.query(models_module.ActionExecution)
                .filter(models_module.ActionExecution.idempotency_key == idempotency_key)
                .first()
            )
            if failed_row:
                failed_row.status = "FAILED"
                failed_row.attempt_count = self.max_attempts
                failed_row.error_message = error_msg
            else:
                failed_row = models_module.ActionExecution(
                    idempotency_key=idempotency_key,
                    grievance_id=grievance_id,
                    action_name=action_name,
                    actor=actor,
                    status="FAILED",
                    attempt_count=self.max_attempts,
                    details=f"Action '{action_name}' failed after {self.max_attempts} attempt(s).",
                    error_message=error_msg,
                )
                db.add(failed_row)
            db.flush()

            db.add(
                models_module.AuditLog(
                    action=f"ACTION_{action_name.upper()}_FAILED",
                    entity_type="grievance",
                    entity_id=grievance_id,
                    performed_by=actor,
                    details=error_msg,
                    status="FAILED",
                )
            )
            db.flush()

        return False, failed_row

    def execute_for_decision(
        self,
        db: Any,
        grievance: Any,
        decision: PolicyDecisionOutput,
        models_module: Any,
        *,
        actor: str = "AI_SYSTEM",
        webhook_dispatcher: Callable[[str, dict[str, Any]], None] | None = None,
        synthetic: bool = False,
    ) -> ActionRunReport:
        gid = grievance.grievance_id
        dispatcher = webhook_dispatcher or self._webhook_dispatcher

        if decision.policy_status == "APPROVED" and not decision.requires_human_review:
            directory_rows = (
                db.query(models_module.DepartmentDirectoryEntry)
                .filter(models_module.DepartmentDirectoryEntry.is_active.is_(True))
                .order_by(models_module.DepartmentDirectoryEntry.id.asc())
                .all()
            )
            directory_entries = [
                DepartmentDirectoryPolicyEntry.model_validate(row)
                for row in directory_rows
            ]
            mapping_verified, mapping_reason = verify_department_directory_mapping(
                decision.department_id,
                decision.department_assigned or "",
                grievance.location or "",
                directory_entries,
            )
            if not mapping_verified:
                grievance.policy_status = "HUMAN_REVIEW_REQUIRED"
                grievance.requires_human_review = True
                grievance.review_reason = mapping_reason
                grievance.policy_evidence = [
                    *(grievance.policy_evidence or []),
                    mapping_reason,
                ]
                decision = decision.model_copy(
                    update={
                        "policy_status": "HUMAN_REVIEW_REQUIRED",
                        "department_assigned": None,
                        "requires_human_review": True,
                        "review_reason": mapping_reason,
                        "policy_evidence": [*decision.policy_evidence, mapping_reason],
                    }
                )

        if decision.policy_status == "APPROVED" and not decision.requires_human_review:
            # 1. Assign Department
            self._run_step_with_retry(
                db,
                grievance_id=gid,
                action_name="assign_department",
                idempotency_key=f"{gid}:assign_department",
                models_module=models_module,
                actor=actor,
                allow_skipped_retry=True,
                fn=lambda: assign_department(db, grievance, decision, models_module, actor=actor),
            )

            # 2. Assign Officer from Department Directory (or flag PENDING_OFFICER_ASSIGNMENT)
            self._run_step_with_retry(
                db,
                grievance_id=gid,
                action_name="assign_officer",
                idempotency_key=f"{gid}:assign_officer",
                models_module=models_module,
                actor=actor,
                allow_skipped_retry=True,
                fn=lambda: assign_officer(db, grievance, decision, models_module, actor=actor),
            )

            # 3. Transition status Registered -> Assigned (never auto-Resolved)
            target_status = "Assigned"
            self._run_step_with_retry(
                db,
                grievance_id=gid,
                action_name="update_grievance_status",
                idempotency_key=f"{gid}:status_route:{target_status}",
                models_module=models_module,
                actor=actor,
                fn=lambda: update_grievance_status(
                    db,
                    grievance,
                    target_status,
                    actor,
                    f"Policy approved: routed to {grievance.department}",
                    models_module,
                ),
            )

            # 4. Create Notification (dev mock adapter)
            recipient_name = grievance.assigned_officer or grievance.department
            recipient_role = (
                "DepartmentOfficer" if grievance.assigned_officer else "DepartmentQueue"
            )
            self._run_step_with_retry(
                db,
                grievance_id=gid,
                action_name="create_notification",
                idempotency_key=f"{gid}:create_notification:{recipient_role}",
                models_module=models_module,
                actor=actor,
                fn=lambda: self._create_notification_observed(
                    db,
                    grievance,
                    recipient_role=recipient_role,
                    recipient_name=recipient_name,
                    message=(
                        f"[DEV MOCK] Grievance {gid} assigned to {grievance.department}"
                        + (
                            f" (Officer: {grievance.assigned_officer})"
                            if grievance.assigned_officer
                            else " (Pending Officer Assignment)"
                        )
                    ),
                    models_module=models_module,
                    payload={
                        "grievance_id": gid,
                        "department": grievance.department,
                        "assigned_officer": grievance.assigned_officer,
                        "sla_days": decision.sla_days,
                        "due_at": decision.due_at.isoformat() if decision.due_at else None,
                    },
                    actor=actor,
                ),
            )

            # 5. Optional Webhook
            self._run_step_with_retry(
                db,
                grievance_id=gid,
                action_name="trigger_webhook",
                idempotency_key=f"{gid}:webhook:grievance.assigned",
                models_module=models_module,
                actor=actor,
                fn=lambda: trigger_webhook(
                    db,
                    grievance,
                    event_name="grievance.assigned",
                    payload={
                        "grievance_id": gid,
                        "department": grievance.department,
                        "assigned_officer": grievance.assigned_officer,
                        "status": grievance.status,
                    },
                    models_module=models_module,
                    dispatcher=dispatcher,
                    actor=actor,
                    synthetic=synthetic,
                ),
            )
        else:
            # HUMAN REVIEW PATH — never auto-reject, never auto-close, never invent department/officer
            self._run_step_with_retry(
                db,
                grievance_id=gid,
                action_name="assign_department",
                idempotency_key=f"{gid}:assign_department",
                models_module=models_module,
                actor=actor,
                fn=lambda: assign_department(db, grievance, decision, models_module, actor=actor),
            )

            self._run_step_with_retry(
                db,
                grievance_id=gid,
                action_name="assign_officer",
                idempotency_key=f"{gid}:assign_officer",
                models_module=models_module,
                actor=actor,
                fn=lambda: assign_officer(db, grievance, decision, models_module, actor=actor),
            )

            target_status = "Under Review"
            self._run_step_with_retry(
                db,
                grievance_id=gid,
                action_name="update_grievance_status",
                idempotency_key=f"{gid}:status_route:{target_status}",
                models_module=models_module,
                actor=actor,
                fn=lambda: update_grievance_status(
                    db,
                    grievance,
                    target_status,
                    actor,
                    decision.review_reason or f"Policy status: {decision.policy_status}",
                    models_module,
                ),
            )

            self._run_step_with_retry(
                db,
                grievance_id=gid,
                action_name="create_notification",
                idempotency_key=f"{gid}:create_notification:HumanReviewDesk",
                models_module=models_module,
                actor=actor,
                fn=lambda: self._create_notification_observed(
                    db,
                    grievance,
                    recipient_role="HumanReviewDesk",
                    recipient_name="District Human Review Queue",
                    message=(
                        f"[DEV MOCK] Grievance {gid} routed to Human Review "
                        f"({decision.policy_status}): {decision.review_reason or ''}"
                    ).strip(),
                    models_module=models_module,
                    payload={
                        "grievance_id": gid,
                        "policy_status": decision.policy_status,
                        "is_sensitive": decision.is_sensitive,
                        "identity_hiding_required": decision.identity_hiding_required,
                    },
                    actor=actor,
                ),
            )

        actions = (
            db.query(models_module.ActionExecution)
            .filter(models_module.ActionExecution.grievance_id == gid)
            .order_by(models_module.ActionExecution.id.asc())
            .all()
        )
        notifs = (
            db.query(models_module.Notification)
            .filter(models_module.Notification.grievance_id == gid)
            .order_by(models_module.Notification.id.asc())
            .all()
        )
        failed = [a for a in actions if a.status == "FAILED"]

        return ActionRunReport(
            grievance_id=gid,
            policy_status=decision.policy_status,
            assigned_department=grievance.department,
            assigned_officer=grievance.assigned_officer,
            officer_assignment_status=grievance.officer_assignment_status,
            final_status=grievance.status,
            executed_actions=[ActionExecutionSummary.model_validate(a) for a in actions],
            notifications=[NotificationSummary.model_validate(n) for n in notifs],
            failed_actions=[ActionExecutionSummary.model_validate(a) for a in failed],
        )

    @staticmethod
    def _create_notification_observed(
        db: Any,
        grievance: Any,
        *,
        recipient_role: str,
        recipient_name: str,
        message: str,
        models_module: Any,
        payload: dict[str, Any],
        actor: str,
    ):
        with observation(
            "Notification Event",
            metadata={
                "notification_status": "STARTED",
                "tool_name": "create_notification",
            },
        ) as trace:
            notification = create_notification(
                db,
                grievance,
                recipient_role=recipient_role,
                recipient_name=recipient_name,
                message=message,
                models_module=models_module,
                payload=payload,
                actor=actor,
            )
            trace.update(
                metadata={
                    "notification_status": notification.delivery_status,
                    "tool_status": "SUCCESS",
                    "actor": actor,
                }
            )
            return notification


_default_executor: ActionAgentExecutor | None = None


def get_action_executor() -> ActionAgentExecutor:
    global _default_executor
    if _default_executor is None:
        _default_executor = ActionAgentExecutor()
    return _default_executor
