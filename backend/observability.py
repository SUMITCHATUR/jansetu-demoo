from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import hmac
import logging
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Iterator, TypedDict
from uuid import uuid4

from environment import load_application_environment

try:
    from langfuse import Langfuse, get_client, propagate_attributes
    from langfuse.types import TraceContext
except ImportError:
    Langfuse = None
    get_client = None
    propagate_attributes = None

    class TraceContext(TypedDict, total=False):
        trace_id: str
        parent_span_id: str


_SDK_GET_CLIENT = get_client


logger = logging.getLogger("dragon_breath.observability")
load_application_environment(Path(__file__).resolve().parent)

_CLIENT_LOCK = threading.Lock()
_CLIENT: Any | None = None
_TRACE_EXPORT_LOCK = threading.Lock()
_PENDING_WORKFLOW_EXECUTIONS: set[str] = set()
_ACTIVE_RUN: ContextVar["WorkflowTraceRun | None"] = ContextVar(
    "dragon_breath_workflow_trace", default=None
)
TRACE_EXPORT_QUEUED = "QUEUED"
TRACE_EXPORT_FLUSH_ATTEMPTED = "FLUSH_ATTEMPTED"
TRACE_EXPORT_REMOTE_VERIFIED = "REMOTE_VERIFIED"
TRACE_EXPORT_FAILED = "FAILED"
_AUTO_RESOLUTION_METADATA_KEYS = {
    "classification",
    "eligibility",
    "reason_codes",
    "evidence_id",
    "receipt_reference",
    "action_result",
    "category_policy_version",
    "idempotency_outcome",
}
_PLACEHOLDER_VALUES = {
    "",
    "your_langfuse_secret_key_here",
    "your_langfuse_public_key_here",
    "your_langfuse_base_url",
}
_SAFE_METADATA_KEYS = {
    "workflow_type",
    "workflow_execution_id",
    "grievance_id",
    "related_grievance_id",
    "candidate_id",
    "incident_group_id",
    "decision",
    "actor_role",
    "session_id",
    "trace_id",
    "synthetic",
    "environment",
    "model_name",
    "model_identifier",
    "provider",
    "provider_call",
    "mode",
    "attempt",
    "retry_count",
    "attempt_limit",
    "http_status",
    "error_type",
    "error_code",
    "duration_ms",
    "ttft_ms",
    "total_latency_ms",
    "usage_available",
    "input_tokens",
    "output_tokens",
    "total_tokens",
    "is_sensitive",
    "language",
    "detected_language",
    "requires_clarification",
    "fields_present",
    "status",
    "outcome",
    "retrieval_status",
    "record_count",
    "match_count",
    "source_references",
    "similarity_scores",
    "resolution_summaries",
    "embedding_model",
    "similarity_threshold",
    "policy_decision",
    "decision_status",
    "category_id",
    "validated_category",
    "subcategory",
    "department_id",
    "department_assigned",
    "sla_days",
    "master_data_available",
    "department_directory_available",
    "human_review_required",
    "decision_reason_code",
    "candidate_count",
    "time_window_days",
    "text_similarity",
    "location_outcome",
    "time_window_result",
    "review_status",
    "sla_state",
    "alert_generated",
    "escalation_created",
    "tool_name",
    "tool_status",
    "idempotent_reuse",
    "audit_event_reference",
    "audit_action",
    "audit_log_id",
    "audit_log_ids",
    "actor",
    "performed_by",
    "correlation_id",
    "notification_status",
    "database_operation",
    "database_result",
    "final_status",
    "workflow_status",
    "observation_name",
    "observability_status",
    "source_trace_id",
    "history_status",
    "next_stage",
    "duplicate_detection_status",
    "sla_status",
    "deadline_status",
    "action_status",
    "tool_count",
    "webhook_status",
    "mock_webhook_id",
    "receipt_id",
    "delivery_mode",
}
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PAN_RE = re.compile(r"(?i)\b[A-Z]{5}\d{4}[A-Z]\b")
_AADHAAR_RE = re.compile(r"(?<!\d)(?:\d[\s-]?){11}\d(?!\d)")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?!\d)|(?<!\d)(?:\+?\d[\d\s-]{8,13}\d)(?!\d)")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}")
_API_KEY_RE = re.compile(r"\b(?:AIza[0-9A-Za-z_-]{20,}|(?:sk|pk)-lf-[0-9A-Za-z_-]{8,}|sk-[0-9A-Za-z_-]{16,})\b")
_SECRET_ASSIGN_RE = re.compile(
    r"(?i)\b(password|passwd|secret|api[_-]?key|tracking[_-]?credential|confirmation[_-]?token|authorization)\s*[:=]\s*([^\s,;]+)"
)


def redact_pii(value: str) -> str:
    """Mask common Indian identifiers and secrets. Complaint text is never included in observations."""
    masked = _BEARER_RE.sub("Bearer [REDACTED_TOKEN]", value)
    masked = _API_KEY_RE.sub("[REDACTED_KEY]", masked)
    masked = _SECRET_ASSIGN_RE.sub(lambda m: f"{m.group(1)}=[REDACTED_SECRET]", masked)
    masked = _EMAIL_RE.sub("[REDACTED_EMAIL]", masked)
    masked = _PAN_RE.sub("[REDACTED_PAN]", masked)
    masked = _AADHAAR_RE.sub("[REDACTED_AADHAAR]", masked)
    return _PHONE_RE.sub("[REDACTED_PHONE]", masked)


def _configured_values() -> tuple[str, str, str] | None:
    secret = (os.getenv("LANGFUSE_SECRET_KEY") or "").strip()
    public = (os.getenv("LANGFUSE_PUBLIC_KEY") or "").strip()
    base_url = (
        (os.getenv("LANGFUSE_BASE_URL") or os.getenv("LANGFUSE_HOST") or "")
        .strip()
        .rstrip("/")
    )
    values = (secret, public, base_url)
    if any(not value or value.casefold() in _PLACEHOLDER_VALUES for value in values):
        return None
    return values


def tracing_environment() -> str:
    return (os.getenv("LANGFUSE_TRACING_ENVIRONMENT") or "development").strip() or "development"


def get_langfuse_client() -> Any | None:
    global _CLIENT
    configured = _configured_values()
    if configured is None or get_client is None:
        return None
    with _CLIENT_LOCK:
        if _CLIENT is not None:
            return _CLIENT
        try:
            if Langfuse is not None and get_client is _SDK_GET_CLIENT:
                _CLIENT = Langfuse(
                    secret_key=configured[0],
                    public_key=configured[1],
                    base_url=configured[2],
                    environment=tracing_environment(),
                )
            else:
                _CLIENT = get_client(public_key=configured[1])
            return _CLIENT
        except Exception as exc:
            logger.warning("Langfuse client initialization failed (%s).", type(exc).__name__)
            return None


def is_langfuse_configured() -> bool:
    return _configured_values() is not None


def safe_session_id(session_id: str | None) -> str | None:
    if not session_id:
        return None
    cleaned = session_id.strip()
    if not cleaned:
        return None
    if re.fullmatch(r"INTAKE-[A-Fa-f0-9]{8,32}", cleaned):
        return cleaned.upper()
    key = (os.getenv("LANGFUSE_SECRET_KEY") or "").encode("utf-8")
    if not key:
        return None
    digest = hmac.new(key, cleaned.encode("utf-8"), hashlib.sha256).hexdigest()[:32]
    return f"SESSION-{digest}"


def _safe_metadata(
    metadata: dict[str, Any] | None,
    *,
    allow_auto_resolution_fields: bool = False,
) -> dict[str, Any]:
    if not metadata:
        return {}
    safe: dict[str, Any] = {}
    for key, value in metadata.items():
        if value is None:
            continue
        if key == "actor" and allow_auto_resolution_fields:
            if value == "AI_SYSTEM":
                safe[key] = value
            continue
        if key in _AUTO_RESOLUTION_METADATA_KEYS:
            if not allow_auto_resolution_fields:
                continue
            if key == "classification":
                if value == "SIMULATED_DEMO":
                    safe[key] = value
            elif key == "eligibility":
                if isinstance(value, str) and value in {"ELIGIBLE", "INELIGIBLE"}:
                    safe[key] = value
            elif key == "reason_codes":
                if isinstance(value, (list, tuple)):
                    safe[key] = [
                        code
                        for code in value[:20]
                        if isinstance(code, str)
                        and re.fullmatch(r"[A-Z0-9_]{1,80}", code)
                    ]
            elif key == "evidence_id":
                if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                    safe[key] = value
            elif key == "receipt_reference":
                if isinstance(value, str) and re.fullmatch(
                    r"SIM-RES-[A-Fa-f0-9]{20}", value
                ):
                    safe[key] = value
            elif key == "action_result":
                if isinstance(value, dict) and set(value).issubset(
                    {"action_id", "result", "physical_work_performed"}
                ):
                    action_id = value.get("action_id")
                    result = value.get("result")
                    physical_work_performed = value.get("physical_work_performed")
                    if (
                        action_id == "demo.routine-resolution.v1"
                        and result == "SIMULATED_COMPLETION"
                        and physical_work_performed is False
                    ):
                        safe[key] = {
                            "action_id": action_id,
                            "result": result,
                            "physical_work_performed": False,
                        }
            elif key == "category_policy_version":
                if isinstance(value, str) and re.fullmatch(
                    r"[A-Za-z0-9_.:-]{1,120}", value
                ):
                    safe[key] = value
            elif key == "idempotency_outcome":
                if isinstance(value, str) and value in {
                    "CREATED",
                    "REUSED",
                    "FAILED",
                    "NOT_ATTEMPTED",
                }:
                    safe[key] = value
            continue
        if key not in _SAFE_METADATA_KEYS:
            continue
        if key == "candidate_id":
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                safe[key] = value
            continue
        if key == "incident_group_id":
            if isinstance(value, str) and re.fullmatch(r"INC-[A-Z0-9-]{1,36}", value):
                safe[key] = value
            continue
        if key == "decision":
            if isinstance(value, str) and value in {"CONFIRMED", "DISMISSED"}:
                safe[key] = value
            continue
        if key == "decision_reason_code":
            if isinstance(value, str) and re.fullmatch(r"[A-Z0-9_]{1,80}", value):
                safe[key] = value
            continue
        if key == "actor_role":
            if isinstance(value, str) and value in {"ADMIN", "DEPARTMENT_OFFICER"}:
                safe[key] = value
            continue
        if isinstance(value, bool):
            safe[key] = value
        elif isinstance(value, int):
            safe[key] = value
        elif isinstance(value, float):
            if value == value and abs(value) != float("inf"):
                safe[key] = value
        elif isinstance(value, str):
            safe[key] = redact_pii(value[:256])
        elif isinstance(value, (list, tuple)):
            safe[key] = [
                redact_pii(item[:256]) if isinstance(item, str) else item
                for item in value[:50]
                if isinstance(item, (str, int, float, bool))
            ]
    return safe


@dataclass
class WorkflowTraceRun:
    workflow_type: str
    trace_name: str
    grievance_id: str | None = None
    session_id: str | None = None
    model_name: str | None = None
    synthetic: bool = False
    workflow_execution_id: str = field(default_factory=lambda: str(uuid4()))
    trace_id: str | None = None
    root_observation_id: str | None = None
    status: str = "RUNNING"
    error_type: str | None = None
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    completed_at: datetime | None = None
    duration_ms: float | None = None
    observations: list[dict[str, Any]] = field(default_factory=list)
    _started_clock: float = field(default_factory=time.perf_counter, repr=False)

    def finish(self, status: str, error_type: str | None = None) -> None:
        self.completed_at = datetime.now(timezone.utc)
        self.duration_ms = round((time.perf_counter() - self._started_clock) * 1000, 2)
        self.status = status
        self.error_type = error_type

    def record_root_observation(self) -> None:
        self.observations.insert(
            0,
            {
                "name": self.trace_name,
                "observation_id": self.root_observation_id,
                "started_at": self.started_at.isoformat(),
                "ended_at": self.completed_at.isoformat() if self.completed_at else None,
                "duration_ms": self.duration_ms,
                "status": self.status,
                "error_type": self.error_type,
                "metadata": _safe_metadata(
                    {
                        "workflow_type": self.workflow_type,
                        "workflow_execution_id": self.workflow_execution_id,
                        "grievance_id": self.grievance_id,
                        "session_id": self.session_id,
                        "model_name": self.model_name,
                        "synthetic": self.synthetic,
                        "environment": tracing_environment(),
                    }
                ),
            },
        )


class ObservationHandle:
    def __init__(
        self,
        observation: Any | None,
        local_record: dict[str, Any] | None = None,
        *,
        allow_auto_resolution_fields: bool = False,
    ):
        self._observation = observation
        self._local_record = local_record
        self._allow_auto_resolution_fields = allow_auto_resolution_fields

    def update(
        self,
        *,
        metadata: dict[str, Any] | None = None,
        output: dict[str, Any] | None = None,
        usage_details: dict[str, int] | None = None,
        error_code: str | None = None,
    ) -> None:
        values: dict[str, Any] = {}
        safe_meta = (
            _safe_metadata(
                metadata,
                allow_auto_resolution_fields=self._allow_auto_resolution_fields,
            )
            if metadata
            else {}
        )
        if safe_meta:
            values["metadata"] = safe_meta
        safe_out = _safe_metadata(output) if output else {}
        if safe_out:
            values["output"] = safe_out
        clean_usage = (
            {
                key: value
                for key, value in usage_details.items()
                if key in {"input", "output", "total"} and isinstance(value, int) and value >= 0
            }
            if usage_details
            else {}
        )
        if clean_usage:
            values["usage_details"] = clean_usage
        clean_error_code = None
        if error_code:
            clean_error_code = re.sub(r"[^A-Z0-9_]", "", error_code.upper())[:80]
            values.setdefault("metadata", {}).update(
                _safe_metadata({"error_code": clean_error_code})
            )
            values["level"] = "ERROR"
            values["status_message"] = clean_error_code

        if self._local_record is not None:
            if values.get("metadata"):
                self._local_record.setdefault("metadata", {}).update(values["metadata"])
            if safe_out:
                self._local_record.setdefault("output", {}).update(safe_out)
            if clean_usage:
                self._local_record["usage_details"] = clean_usage
            if clean_error_code:
                self._local_record["error_code"] = clean_error_code

        if self._observation is None or not values:
            return
        try:
            self._observation.update(**values)
        except Exception as exc:
            logger.warning("Langfuse observation update failed (%s).", type(exc).__name__)


def active_trace_context() -> dict[str, str | None]:
    run = _ACTIVE_RUN.get()
    if run is None:
        return {"trace_id": None, "workflow_execution_id": None}
    return {
        "trace_id": run.trace_id,
        "workflow_execution_id": run.workflow_execution_id,
    }


@contextmanager
def observation(
    name: str,
    *,
    as_type: str = "span",
    metadata: dict[str, Any] | None = None,
    model: str | None = None,
    trace_context: TraceContext | None = None,
    controlled_auto_resolution: bool = False,
) -> Iterator[ObservationHandle]:
    run = _ACTIVE_RUN.get()
    started_at = datetime.now(timezone.utc)
    started_clock = time.perf_counter()
    allow_auto_resolution_fields = bool(
        controlled_auto_resolution
        and run is not None
        and run.synthetic
        and run.workflow_type == "grievance"
    )
    safe_values = _safe_metadata(
        metadata,
        allow_auto_resolution_fields=allow_auto_resolution_fields,
    )
    safe_model = redact_pii(model[:120]) if isinstance(model, str) and model.strip() else None
    client = get_langfuse_client()
    scope = None
    current_observation = None
    observation_id = None

    if client is not None:
        try:
            scope = client.start_as_current_observation(
                name=name,
                as_type=as_type,
                model=safe_model,
                metadata=safe_values or None,
                trace_context=trace_context,
            )
            current_observation = scope.__enter__()
            if run is not None:
                run.trace_id = run.trace_id or client.get_current_trace_id()
            observation_id = client.get_current_observation_id()
        except Exception as exc:
            logger.warning("Langfuse observation start failed (%s).", type(exc).__name__)
            if scope is not None:
                try:
                    scope.__exit__(None, None, None)
                except Exception as close_exc:
                    logger.warning(
                        "Langfuse observation cleanup failed (%s).",
                        type(close_exc).__name__,
                    )
            scope = None
            current_observation = None

    local_record: dict[str, Any] = {
        "name": name,
        "as_type": as_type,
        "model": safe_model,
        "observation_id": observation_id,
        "started_at": started_at.isoformat(),
        "metadata": dict(safe_values),
    }
    handle = ObservationHandle(
        current_observation,
        local_record=local_record,
        allow_auto_resolution_fields=allow_auto_resolution_fields,
    )
    error_type = None
    try:
        yield handle
    except BaseException as exc:
        error_type = type(exc).__name__
        handle.update(error_code=error_type)
        if scope is not None:
            try:
                scope.__exit__(None, None, None)
            except Exception as export_exc:
                logger.warning("Langfuse observation close failed (%s).", type(export_exc).__name__)
            scope = None
        raise
    finally:
        ended_at = datetime.now(timezone.utc)
        duration_ms = round((time.perf_counter() - started_clock) * 1000, 2)
        if scope is not None:
            try:
                scope.__exit__(None, None, None)
            except Exception as exc:
                logger.warning("Langfuse observation close failed (%s).", type(exc).__name__)
        if run is not None:
            local_record["ended_at"] = ended_at.isoformat()
            local_record["duration_ms"] = duration_ms
            local_record["status"] = "ERROR" if error_type else "SUCCESS"
            local_record["error_type"] = error_type
            run.observations.append(local_record)


@contextmanager
def workflow_trace(
    *,
    workflow_type: str,
    trace_name: str,
    grievance_id: str | None = None,
    session_id: str | None = None,
    model_name: str | None = None,
    synthetic: bool = False,
    parent_trace_context: TraceContext | None = None,
) -> Iterator[WorkflowTraceRun]:
    run = WorkflowTraceRun(
        workflow_type=workflow_type,
        trace_name=trace_name,
        grievance_id=grievance_id,
        session_id=safe_session_id(session_id),
        model_name=model_name,
        synthetic=synthetic,
    )
    token = _ACTIVE_RUN.set(run)
    attributes_scope = None
    root_scope = None
    root_observation = None
    client = get_langfuse_client()
    try:
        if client is not None:
            try:
                attributes_scope = propagate_attributes(
                    session_id=run.session_id,
                    environment=tracing_environment(),
                    trace_name=trace_name,
                    metadata=_safe_metadata(
                        {
                            "workflow_type": workflow_type,
                            "workflow_execution_id": run.workflow_execution_id,
                            "grievance_id": grievance_id,
                            "session_id": run.session_id,
                            "synthetic": synthetic,
                            "model_name": model_name,
                        }
                    ),
                    tags=[
                        "jansetu-ai",
                        workflow_type,
                        "synthetic" if synthetic else "real",
                    ],
                )
                attributes_scope.__enter__()
            except Exception as exc:
                logger.warning("Langfuse trace attributes failed (%s).", type(exc).__name__)
                attributes_scope = None
            try:
                root_scope = client.start_as_current_observation(
                    name=trace_name,
                    as_type="chain",
                    trace_context=parent_trace_context,
                    metadata=_safe_metadata(
                        {
                            "workflow_type": workflow_type,
                            "workflow_execution_id": run.workflow_execution_id,
                            "grievance_id": grievance_id,
                            "session_id": run.session_id,
                            "synthetic": synthetic,
                            "environment": tracing_environment(),
                            "model_name": model_name,
                        }
                    ),
                )
                root_observation = root_scope.__enter__()
                run.trace_id = client.get_current_trace_id()
                run.root_observation_id = client.get_current_observation_id()
            except Exception as exc:
                logger.warning("Langfuse root trace start failed (%s).", type(exc).__name__)
                if root_scope is not None:
                    try:
                        root_scope.__exit__(None, None, None)
                    except Exception as close_exc:
                        logger.warning(
                            "Langfuse root trace cleanup failed (%s).",
                            type(close_exc).__name__,
                        )
                root_scope = None
                root_observation = None
        try:
            yield run
        except BaseException as exc:
            run.finish("ERROR", type(exc).__name__)
            run.record_root_observation()
            ObservationHandle(root_observation).update(
                output={"workflow_status": run.status},
                error_code=run.error_type,
            )
            if root_scope is not None:
                try:
                    root_scope.__exit__(None, None, None)
                except Exception as close_exc:
                    logger.warning("Langfuse root trace close failed (%s).", type(close_exc).__name__)
                root_scope = None
            raise
        else:
            run.finish("SUCCESS")
            run.record_root_observation()
            ObservationHandle(root_observation).update(
                output={"workflow_status": run.status, "duration_ms": run.duration_ms}
            )
            if root_scope is not None:
                try:
                    root_scope.__exit__(None, None, None)
                except Exception as close_exc:
                    logger.warning("Langfuse root trace close failed (%s).", type(close_exc).__name__)
                root_scope = None
    finally:
        if root_scope is not None:
            try:
                root_scope.__exit__(None, None, None)
            except Exception as exc:
                logger.warning("Langfuse root trace close failed (%s).", type(exc).__name__)
        if attributes_scope is not None:
            try:
                attributes_scope.__exit__(None, None, None)
            except Exception as exc:
                logger.warning("Langfuse trace attribute close failed (%s).", type(exc).__name__)
        _ACTIVE_RUN.reset(token)


def parent_trace_context(db: Any, models_module: Any, session_id: str | None) -> TraceContext | None:
    if not is_langfuse_configured():
        return None
    telemetry_session_id = safe_session_id(session_id)
    if not telemetry_session_id:
        return None
    try:
        previous = (
            db.query(models_module.AIWorkflowTrace)
            .filter(
                models_module.AIWorkflowTrace.session_id == telemetry_session_id,
                models_module.AIWorkflowTrace.workflow_type.in_(
                    ("intake", "citizen_confirmation")
                ),
                models_module.AIWorkflowTrace.trace_id.is_not(None),
            )
            .order_by(models_module.AIWorkflowTrace.id.desc())
            .first()
        )
    except Exception as exc:
        try:
            db.rollback()
        except Exception as rollback_exc:
            logger.warning(
                "Could not recover session after trace context lookup (%s).",
                type(rollback_exc).__name__,
            )
        logger.warning("Could not retrieve intake trace context (%s).", type(exc).__name__)
        return None
    if previous is None:
        return None
    context: TraceContext = {"trace_id": previous.trace_id}
    if previous.root_observation_id:
        context["parent_span_id"] = previous.root_observation_id
    return context


def parent_grievance_trace_context(
    db: Any,
    models_module: Any,
    grievance_id: str | None,
) -> TraceContext | None:
    if not is_langfuse_configured() or not grievance_id:
        return None
    try:
        previous = (
            db.query(models_module.AIWorkflowTrace)
            .filter(
                models_module.AIWorkflowTrace.grievance_id == grievance_id,
                models_module.AIWorkflowTrace.trace_id.is_not(None),
            )
            .order_by(models_module.AIWorkflowTrace.id.desc())
            .first()
        )
    except Exception as exc:
        try:
            db.rollback()
        except Exception as rollback_exc:
            logger.warning(
                "Could not recover session after grievance trace lookup (%s).",
                type(rollback_exc).__name__,
            )
        logger.warning(
            "Could not retrieve grievance trace context (%s).",
            type(exc).__name__,
        )
        return None
    if previous is None:
        return None
    context: TraceContext = {"trace_id": previous.trace_id}
    if previous.root_observation_id:
        context["parent_span_id"] = previous.root_observation_id
    return context


def persist_trace_run(db: Any, models_module: Any, run: WorkflowTraceRun) -> Any | None:
    if not run.trace_id:
        return None
    row = models_module.AIWorkflowTrace(
        workflow_execution_id=run.workflow_execution_id,
        trace_id=run.trace_id,
        root_observation_id=run.root_observation_id,
        session_id=run.session_id,
        grievance_id=run.grievance_id,
        workflow_type=run.workflow_type,
        workflow_status=run.status,
        environment=tracing_environment(),
        model_name=run.model_name,
        synthetic=run.synthetic,
        started_at=run.started_at,
        completed_at=run.completed_at,
        duration_ms=run.duration_ms,
        error_type=run.error_type,
        export_status=TRACE_EXPORT_QUEUED,
        observations_json=run.observations,
    )
    db.add(row)
    db.flush()
    with _TRACE_EXPORT_LOCK:
        _PENDING_WORKFLOW_EXECUTIONS.add(run.workflow_execution_id)
    return row


def export_state_label(export_status: str | None) -> str:
    """Map persisted DB export_status to standardized UI display states."""
    if export_status == TRACE_EXPORT_REMOTE_VERIFIED:
        return "VERIFIED"
    if export_status == TRACE_EXPORT_FLUSH_ATTEMPTED:
        return "FLUSHED"
    if export_status == TRACE_EXPORT_FAILED:
        return "FAILED"
    return "QUEUED"


def persist_and_flush_trace_run(
    db: Any,
    models_module: Any,
    run: WorkflowTraceRun,
) -> Any | None:
    """Persist a workflow trace reference and safely flush pending spans to Langfuse."""
    if not getattr(run, "trace_id", None):
        return None
    row = persist_trace_run(db, models_module, run)
    db.commit()
    try:
        flushed = flush_pending_traces(
            db,
            models_module,
            workflow_execution_id=run.workflow_execution_id,
        )
        if flushed or row.export_status != TRACE_EXPORT_QUEUED:
            db.commit()
    except Exception as exc:
        try:
            db.rollback()
        except Exception:
            pass
        logger.warning("Langfuse post-persist flush failed (%s).", type(exc).__name__)
    return row


def verify_trace_remotely(
    db: Any | None,
    models_module: Any | None,
    trace_id: str | None,
    *,
    client: Any | None = None,
) -> bool:
    """Verify trace existence on the configured Langfuse server via SDK readback API.

    Never marks a trace REMOTE_VERIFIED merely because a flush was attempted;
    only marks REMOTE_VERIFIED when Langfuse returns at least one remote observation
    for the exact trace_id.
    """
    if not trace_id:
        return False
    active_client = client or _CLIENT
    if active_client is None:
        active_client = get_langfuse_client()
    if active_client is None:
        return False
    api = getattr(active_client, "api", None)
    observations_api = getattr(api, "observations", None)
    get_many = getattr(observations_api, "get_many", None)
    if not callable(get_many):
        return False
    try:
        response = get_many(
            trace_id=trace_id,
            fields="core,basic",
            limit=5,
        )
        remote_items = getattr(response, "data", None) or []
        if not remote_items:
            return False
    except Exception as exc:
        logger.warning(
            "Langfuse remote trace verification failed (%s).",
            type(exc).__name__,
        )
        return False

    if db is not None and models_module is not None:
        rows = (
            db.query(models_module.AIWorkflowTrace)
            .filter(models_module.AIWorkflowTrace.trace_id == trace_id)
            .all()
        )
        for row in rows:
            row.export_status = TRACE_EXPORT_REMOTE_VERIFIED
        db.flush()
    return True


def connection_status() -> tuple[str, Any | None]:
    if not is_langfuse_configured():
        return "LANGFUSE_NOT_CONFIGURED", None
    client = get_langfuse_client()
    if client is None:
        return "OBSERVABILITY_UNAVAILABLE", None
    try:
        return ("CONNECTED", client) if client.auth_check() else ("OBSERVABILITY_UNAVAILABLE", None)
    except Exception as exc:
        logger.warning("Langfuse connection check failed (%s).", type(exc).__name__)
        return "OBSERVABILITY_UNAVAILABLE", None


def _pending_workflow_execution_ids() -> set[str]:
    with _TRACE_EXPORT_LOCK:
        return set(_PENDING_WORKFLOW_EXECUTIONS)


def _mark_trace_export_status(
    db: Any,
    models_module: Any,
    workflow_execution_ids: set[str],
    status: str,
) -> None:
    if status not in {TRACE_EXPORT_FLUSH_ATTEMPTED, TRACE_EXPORT_FAILED}:
        raise ValueError("Only flush-attempt states can be recorded without remote verification.")
    if not workflow_execution_ids:
        return
    rows = (
        db.query(models_module.AIWorkflowTrace)
        .filter(
            models_module.AIWorkflowTrace.workflow_execution_id.in_(
                workflow_execution_ids
            )
        )
        .all()
    )
    for row in rows:
        current = row.export_status or TRACE_EXPORT_QUEUED
        if current == TRACE_EXPORT_REMOTE_VERIFIED:
            continue
        if status == TRACE_EXPORT_FLUSH_ATTEMPTED and current in {
            TRACE_EXPORT_QUEUED,
            TRACE_EXPORT_FLUSH_ATTEMPTED,
            TRACE_EXPORT_FAILED,
        }:
            row.export_status = TRACE_EXPORT_FLUSH_ATTEMPTED
        elif status == TRACE_EXPORT_FAILED and current in {
            TRACE_EXPORT_FLUSH_ATTEMPTED,
            TRACE_EXPORT_FAILED,
        }:
            row.export_status = TRACE_EXPORT_FAILED


def flush_pending_traces(
    db: Any | None = None,
    models_module: Any | None = None,
    *,
    workflow_execution_id: str | None = None,
) -> bool:
    client = _CLIENT
    if client is None:
        return False
    workflow_execution_ids = (
        {workflow_execution_id}
        if workflow_execution_id
        else _pending_workflow_execution_ids()
    )
    if db is not None and workflow_execution_ids:
        if models_module is None:
            raise ValueError("models_module is required to persist trace export state.")
        _mark_trace_export_status(
            db,
            models_module,
            workflow_execution_ids,
            TRACE_EXPORT_FLUSH_ATTEMPTED,
        )
        db.flush()
    try:
        client.flush()
    except Exception as exc:
        if db is not None and workflow_execution_ids:
            _mark_trace_export_status(
                db,
                models_module,
                workflow_execution_ids,
                TRACE_EXPORT_FAILED,
            )
            db.flush()
        logger.warning("Langfuse flush failed (%s).", type(exc).__name__)
        return False
    with _TRACE_EXPORT_LOCK:
        _PENDING_WORKFLOW_EXECUTIONS.difference_update(workflow_execution_ids)
    return True


def flush_langfuse(db: Any | None = None, models_module: Any | None = None) -> str:
    client = _CLIENT
    if client is None:
        return TRACE_EXPORT_QUEUED
    workflow_execution_ids = _pending_workflow_execution_ids()
    if db is not None and workflow_execution_ids:
        if models_module is None:
            raise ValueError("models_module is required to persist trace export state.")
        _mark_trace_export_status(
            db,
            models_module,
            workflow_execution_ids,
            TRACE_EXPORT_FLUSH_ATTEMPTED,
        )
        db.flush()
    flush_succeeded = False
    try:
        client.flush()
        flush_succeeded = True
    except Exception as exc:
        if db is not None and workflow_execution_ids:
            _mark_trace_export_status(
                db,
                models_module,
                workflow_execution_ids,
                TRACE_EXPORT_FAILED,
            )
            db.flush()
        logger.warning("Langfuse flush failed during shutdown (%s).", type(exc).__name__)
    if flush_succeeded:
        with _TRACE_EXPORT_LOCK:
            _PENDING_WORKFLOW_EXECUTIONS.difference_update(workflow_execution_ids)
    try:
        client.shutdown()
    except Exception as exc:
        logger.warning("Langfuse shutdown failed (%s).", type(exc).__name__)
    return (
        TRACE_EXPORT_FLUSH_ATTEMPTED
        if flush_succeeded
        else TRACE_EXPORT_FAILED
    )
