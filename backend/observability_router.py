from __future__ import annotations

from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import sys
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import create_engine, func
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

import models
from auth import require_admin
from database import Base, get_db
from langsmith_export import export_synthetic_trace
from observability import (
    TRACE_EXPORT_FAILED,
    TRACE_EXPORT_FLUSH_ATTEMPTED,
    TRACE_EXPORT_QUEUED,
    TRACE_EXPORT_REMOTE_VERIFIED,
    connection_status,
    export_state_label,
    flush_pending_traces,
    is_langfuse_configured,
    observation,
    persist_trace_run,
    tracing_environment,
    verify_trace_remotely,
    workflow_trace,
)

_AI_AGENTS_DIR = Path(__file__).resolve().parent.parent / "ai-agents"
if str(_AI_AGENTS_DIR) not in sys.path:
    sys.path.insert(0, str(_AI_AGENTS_DIR))

from action_agent.tools import extract_webhook_trace_metadata  # noqa: E402
from case_memory_agent.synthetic_fixture import run_synthetic_case_memory_retrieval  # noqa: E402
from intake_agent.graph import IntakeAgentService  # noqa: E402
from intake_agent.schemas import AIIntakeRequest, GeminiIntakeExtraction  # noqa: E402
from policy_agent.importer import get_active_master_entries  # noqa: E402
from policy_agent.schemas import PolicyEvaluationInput  # noqa: E402
from policy_agent.workflow import get_policy_workflow  # noqa: E402
from sla_monitoring import evaluate_sla_grievance  # noqa: E402


logger = logging.getLogger("dragon_breath.observability_router")
router = APIRouter(tags=["Phase 18 AI Observability"])
_ADMIN_ACCESS = [Depends(require_admin)]


def _correlated_audits(db: Session | None, grievance_id: str | None) -> dict[str, Any]:
    if db is None or not grievance_id:
        return {
            "ai_system_audit_ids": [],
            "agent_audit_ids": [],
            "human_audit_ids": [],
            "entries": [],
        }
    rows = (
        db.query(models.AuditLog)
        .filter(models.AuditLog.entity_id == grievance_id)
        .order_by(models.AuditLog.id.asc())
        .all()
    )
    ai_ids: list[str] = []
    agent_ids: list[str] = []
    human_ids: list[str] = []
    entries: list[dict[str, Any]] = []
    system_actors = {
        "System",
        "Policy Agent",
        "Case Memory Agent",
        "Duplicate Detection Agent",
        "SLA Monitor",
        "Priority Assessment",
        "Phase H Demo Runner",
    }
    for row in rows:
        row_id = str(row.id)
        if row.performed_by == "AI_SYSTEM":
            actor_type = "AI_SYSTEM"
            ai_ids.append(row_id)
        elif row.performed_by in system_actors:
            actor_type = "AGENT_OR_SYSTEM"
            agent_ids.append(row_id)
        else:
            actor_type = "HUMAN"
            human_ids.append(row_id)
        entries.append(
            {
                "audit_id": row.id,
                "action": row.action,
                "actor_type": actor_type,
                "performed_by": (
                    row.performed_by
                    if actor_type != "HUMAN"
                    else "AUTHORIZED_STAFF"
                ),
                "status": row.status,
                "created_at": row.created_at,
            }
        )
    return {
        "ai_system_audit_ids": ai_ids,
        "agent_audit_ids": agent_ids,
        "human_audit_ids": human_ids,
        "entries": entries,
    }


_SLA_WORKFLOW_TYPES = ("sla_scheduler", "sla_manual")
_REAL_GRIEVANCE_WORKFLOW_TYPES = ("grievance", "grievance_evaluation")
PUBLIC_JUDGE_TRACE_ID = "8709707d5abc151cc146b8aabd34fcfa"


def _trace_category(row: Any) -> str:
    if bool(getattr(row, "synthetic", False)) or getattr(row, "workflow_type", None) == "synthetic_demo":
        return "SYNTHETIC_DEMO"
    if getattr(row, "workflow_type", None) in _SLA_WORKFLOW_TYPES:
        return "SLA_SCHEDULER"
    return "REAL_GRIEVANCE"


def _trace_summary(
    observations: list[dict[str, Any]],
    *,
    db: Session | None = None,
    grievance_id: str | None = None,
    synthetic: bool = False,
) -> dict[str, Any]:
    policy_decision: str | None = None
    department_routing: str | None = None
    action_agent_result: str | None = None
    case_memory_status: str | None = None
    duplicate_detection_status: str | None = None
    sla_state: str | None = None
    mock_webhook_result: dict[str, Any] | None = None

    for item in observations:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        meta = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        output = item.get("output") if isinstance(item.get("output"), dict) else {}

        if name == "Policy Evaluation":
            policy_decision = (
                meta.get("policy_decision")
                or meta.get("decision_status")
                or output.get("policy_decision")
                or policy_decision
            )
            department_routing = meta.get("department_assigned") or department_routing
        elif name == "Department Routing" and not department_routing:
            if meta.get("department_id"):
                department_routing = str(meta["department_id"])
            elif meta.get("status"):
                department_routing = str(meta["status"])
        elif name == "LangGraph Workflow":
            policy_decision = output.get("policy_decision") or policy_decision
            duplicate_detection_status = (
                output.get("duplicate_detection_status") or duplicate_detection_status
            )
        elif name == "Case Memory Retrieval":
            case_memory_status = (
                meta.get("retrieval_status")
                or output.get("retrieval_status")
                or case_memory_status
            )
        elif name == "Duplicate Detection":
            duplicate_detection_status = (
                meta.get("review_status")
                or output.get("review_status")
                or duplicate_detection_status
            )
        elif name == "SLA Evaluation":
            sla_state = (
                meta.get("sla_state")
                or output.get("sla_status")
                or sla_state
            )
        elif name == "Action Agent Execution":
            action_agent_result = (
                meta.get("tool_status")
                or output.get("action_status")
                or action_agent_result
            )
            if meta.get("webhook_status") or meta.get("receipt_id"):
                mock_webhook_result = {
                    "status": meta.get("webhook_status") or "UNKNOWN",
                    "receipt_id": meta.get("receipt_id"),
                    "mock_webhook_id": meta.get("mock_webhook_id"),
                    "delivery_mode": meta.get("delivery_mode"),
                }
        elif name == "Action Tool" and meta.get("tool_name") == "trigger_webhook":
            if meta.get("webhook_status") or meta.get("tool_status"):
                mock_webhook_result = {
                    "status": meta.get("webhook_status") or meta.get("tool_status"),
                    "receipt_id": meta.get("receipt_id"),
                    "mock_webhook_id": meta.get("mock_webhook_id"),
                    "delivery_mode": meta.get("delivery_mode"),
                }
        elif name == "Human Review Routing" and not action_agent_result:
            if meta.get("tool_status"):
                action_agent_result = str(meta["tool_status"])
            elif meta.get("human_review_required") is True:
                action_agent_result = "HUMAN_REVIEW"

    if db is not None and grievance_id and not synthetic:
        grievance = (
            db.query(
                models.Grievance.policy_status,
                models.Grievance.department,
                models.Grievance.sla_status,
            )
            .filter(models.Grievance.grievance_id == grievance_id)
            .first()
        )
        if grievance is not None:
            policy_decision = policy_decision or grievance.policy_status
            if not department_routing or department_routing == "ROUTED":
                department_routing = grievance.department
            sla_state = sla_state or grievance.sla_status

        if action_agent_result is None or mock_webhook_result is None or not mock_webhook_result.get("receipt_id"):
            action_rows = (
                db.query(
                    models.ActionExecution.action_name,
                    models.ActionExecution.status,
                    models.ActionExecution.details,
                )
                .filter(models.ActionExecution.grievance_id == grievance_id)
                .order_by(models.ActionExecution.id.asc())
                .all()
            )
            if action_rows and action_agent_result is None:
                if any(r.status == "FAILED" for r in action_rows):
                    action_agent_result = "FAILED"
                elif any(r.status == "SUCCESS" for r in action_rows):
                    action_agent_result = "SUCCESS"
                else:
                    action_agent_result = "SKIPPED"
            if mock_webhook_result is None or not mock_webhook_result.get("receipt_id"):
                wh_row = next(
                    (r for r in action_rows if r.action_name == "trigger_webhook"),
                    None,
                )
                if wh_row is not None:
                    wh_meta = extract_webhook_trace_metadata(wh_row)
                    existing = mock_webhook_result or {}
                    mock_webhook_result = {
                        "status": wh_meta.get("webhook_status") or existing.get("status") or wh_row.status,
                        "receipt_id": wh_meta.get("receipt_id") or existing.get("receipt_id"),
                        "mock_webhook_id": wh_meta.get("mock_webhook_id") or existing.get("mock_webhook_id"),
                        "delivery_mode": wh_meta.get("delivery_mode") or existing.get("delivery_mode"),
                    }

    return {
        "policy_decision": policy_decision,
        "department_routing": department_routing,
        "action_agent_result": action_agent_result,
        "mock_webhook_result": mock_webhook_result,
        "case_memory_status": case_memory_status,
        "duplicate_detection_status": duplicate_detection_status,
        "sla_state": sla_state,
    }


def _trace_payload(
    row: Any,
    client: Any | None,
    *,
    db: Session | None = None,
) -> dict[str, Any]:
    link = None
    if client is not None:
        try:
            link = client.get_trace_url(trace_id=row.trace_id)
        except Exception as exc:
            logger.warning("Langfuse trace URL lookup failed (%s).", type(exc).__name__)
    observations = row.observations_json or []
    export_status = row.export_status or TRACE_EXPORT_QUEUED
    return {
        "workflow_execution_id": row.workflow_execution_id,
        "trace_id": row.trace_id,
        "trace_url": link,
        "grievance_id": row.grievance_id,
        "session_id": row.session_id,
        "workflow_type": row.workflow_type,
        "trace_category": _trace_category(row),
        "workflow_status": row.workflow_status,
        "environment": row.environment,
        "model_name": row.model_name,
        "synthetic": row.synthetic,
        "started_at": row.started_at,
        "completed_at": row.completed_at,
        "duration_ms": row.duration_ms,
        "error_type": row.error_type,
        "export_status": export_status,
        "export_state": export_state_label(export_status),
        "export_verified": export_status == TRACE_EXPORT_REMOTE_VERIFIED,
        "summary": _trace_summary(
            observations,
            db=db,
            grievance_id=row.grievance_id,
            synthetic=bool(row.synthetic),
        ),
        "observations": observations,
        "correlated_audit_logs": _correlated_audits(db, row.grievance_id),
    }


def _export_state_counts(db: Session) -> dict[str, int]:
    rows = (
        db.query(
            models.AIWorkflowTrace.export_status,
            func.count(models.AIWorkflowTrace.id),
        )
        .group_by(models.AIWorkflowTrace.export_status)
        .all()
    )
    counts = {"QUEUED": 0, "FLUSHED": 0, "VERIFIED": 0, "FAILED": 0}
    for raw_status, count in rows:
        label = export_state_label(raw_status)
        counts[label] = counts.get(label, 0) + int(count or 0)
    return counts


def _trace_population_counts(db: Session) -> dict[str, Any]:
    """Compute both workflow execution row counts and unique Langfuse trace_id counts."""
    execution_counts: dict[str, int] = {}
    unique_trace_counts: dict[str, int] = {}
    for category in ("REAL_GRIEVANCE", "SYNTHETIC_DEMO", "SLA_SCHEDULER"):
        base_query = _apply_category_filter(db.query(models.AIWorkflowTrace), category)
        execution_counts[category] = int(
            base_query.with_entities(func.count(models.AIWorkflowTrace.id)).scalar() or 0
        )
        unique_trace_counts[category] = int(
            base_query.filter(models.AIWorkflowTrace.trace_id.is_not(None))
            .with_entities(func.count(func.distinct(models.AIWorkflowTrace.trace_id)))
            .scalar()
            or 0
        )
    total_executions = sum(execution_counts.values())
    total_unique_traces = int(
        db.query(func.count(func.distinct(models.AIWorkflowTrace.trace_id)))
        .filter(models.AIWorkflowTrace.trace_id.is_not(None))
        .scalar()
        or 0
    )
    non_synthetic_unique = int(
        db.query(func.count(func.distinct(models.AIWorkflowTrace.trace_id)))
        .filter(
            models.AIWorkflowTrace.synthetic.is_(False),
            models.AIWorkflowTrace.trace_id.is_not(None),
        )
        .scalar()
        or 0
    )
    return {
        "execution_counts": execution_counts,
        "total_executions": total_executions,
        "unique_trace_counts": unique_trace_counts,
        "total_unique_traces": total_unique_traces,
        "non_synthetic_unique_traces": non_synthetic_unique,
    }


def _public_judge_trace_payload(
    db: Session,
    client: Any | None,
) -> dict[str, Any] | None:
    """Return the single designated public synthetic demonstration trace, never real grievances."""
    row = (
        db.query(models.AIWorkflowTrace)
        .filter(
            models.AIWorkflowTrace.trace_id == PUBLIC_JUDGE_TRACE_ID,
            models.AIWorkflowTrace.synthetic.is_(True),
            models.AIWorkflowTrace.workflow_type == "synthetic_demo",
        )
        .first()
    )
    if row is None:
        return None
    payload = _trace_payload(row, client, db=db)
    payload["is_public_judge_demo"] = True
    payload["access_scope"] = "PUBLIC_SYNTHETIC_ONLY"
    return payload


@router.get("/admin/observability/status", dependencies=_ADMIN_ACCESS)
def observability_status(db: Session = Depends(get_db)) -> dict[str, Any]:
    status, client = connection_status()
    if status != "CONNECTED":
        return {
            "status": status,
            "environment": tracing_environment(),
            "configured": is_langfuse_configured(),
            "sdk_version": "5.3.0",
            "total_traced_workflows": None,
            "unique_langfuse_traces": None,
            "total_non_synthetic_traces": None,
            "total_real_grievance_traces": None,
            "total_synthetic_traces": None,
            "total_sla_scheduler_traces": None,
            "workflow_execution_counts": {},
            "unique_trace_counts": {},
            "latest_real_grievance_trace": None,
            "public_judge_trace": None,
            "latest_trace_references": [],
            "export_counts": {},
            "model_name": os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
            "trace_export_verified": False,
        }

    populations = _trace_population_counts(db)
    execution_counts = populations["execution_counts"]
    unique_counts = populations["unique_trace_counts"]
    latest_real_row = (
        db.query(models.AIWorkflowTrace)
        .filter(
            models.AIWorkflowTrace.synthetic.is_(False),
            models.AIWorkflowTrace.workflow_type.in_(_REAL_GRIEVANCE_WORKFLOW_TYPES),
            models.AIWorkflowTrace.trace_id.is_not(None),
        )
        .order_by(models.AIWorkflowTrace.started_at.desc())
        .first()
    )
    if (
        latest_real_row is not None
        and latest_real_row.export_status != TRACE_EXPORT_REMOTE_VERIFIED
    ):
        try:
            if verify_trace_remotely(
                db,
                models,
                latest_real_row.trace_id,
                client=client,
            ):
                db.commit()
                db.refresh(latest_real_row)
        except Exception:
            db.rollback()

    recent_rows = (
        db.query(models.AIWorkflowTrace)
        .order_by(models.AIWorkflowTrace.started_at.desc())
        .limit(10)
        .all()
    )
    latest_real_payload = (
        _trace_payload(latest_real_row, client, db=db)
        if latest_real_row is not None
        else None
    )
    public_judge_payload = _public_judge_trace_payload(db, client)
    return {
        "status": "CONNECTED",
        "environment": tracing_environment(),
        "configured": True,
        "sdk_version": "5.3.0",
        "total_traced_workflows": populations["total_executions"],
        "unique_langfuse_traces": populations["total_unique_traces"],
        "total_non_synthetic_traces": populations["non_synthetic_unique_traces"],
        "total_real_grievance_traces": unique_counts["REAL_GRIEVANCE"],
        "total_synthetic_traces": unique_counts["SYNTHETIC_DEMO"],
        "total_sla_scheduler_traces": unique_counts["SLA_SCHEDULER"],
        "workflow_execution_counts": execution_counts,
        "unique_trace_counts": unique_counts,
        "latest_real_grievance_trace": latest_real_payload,
        "public_judge_trace": public_judge_payload,
        "latest_trace_references": [
            _trace_payload(row, client, db=db) for row in recent_rows
        ],
        "export_counts": _export_state_counts(db),
        "model_name": os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
        "trace_export_verified": bool(
            latest_real_row is not None
            and latest_real_row.export_status == TRACE_EXPORT_REMOTE_VERIFIED
        ),
    }


def _apply_category_filter(query: Any, category: str | None) -> Any:
    if not category:
        return query
    normalized = category.strip().upper()
    if normalized == "SYNTHETIC_DEMO":
        return query.filter(
            (models.AIWorkflowTrace.synthetic.is_(True))
            | (models.AIWorkflowTrace.workflow_type == "synthetic_demo")
        )
    if normalized == "SLA_SCHEDULER":
        return query.filter(
            models.AIWorkflowTrace.synthetic.is_(False),
            models.AIWorkflowTrace.workflow_type.in_(_SLA_WORKFLOW_TYPES),
        )
    if normalized == "REAL_GRIEVANCE":
        return query.filter(
            models.AIWorkflowTrace.synthetic.is_(False),
            models.AIWorkflowTrace.workflow_type.notin_((*_SLA_WORKFLOW_TYPES, "synthetic_demo")),
        )
    return query


@router.get("/admin/observability/traces", dependencies=_ADMIN_ACCESS)
def observability_traces(
    grievance_id: str | None = None,
    category: str | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    status, client = connection_status()
    query = db.query(models.AIWorkflowTrace)
    if grievance_id:
        query = query.filter(models.AIWorkflowTrace.grievance_id == grievance_id)
    query = _apply_category_filter(query, category)
    rows = query.order_by(models.AIWorkflowTrace.started_at.desc()).limit(limit).all()

    populations = _trace_population_counts(db)
    execution_counts = populations["execution_counts"]

    categorized: dict[str, list[dict[str, Any]]] | None = None
    if not grievance_id and not category:
        real_rows = (
            _apply_category_filter(db.query(models.AIWorkflowTrace), "REAL_GRIEVANCE")
            .order_by(models.AIWorkflowTrace.started_at.desc())
            .limit(15)
            .all()
        )
        syn_rows = (
            _apply_category_filter(db.query(models.AIWorkflowTrace), "SYNTHETIC_DEMO")
            .order_by(models.AIWorkflowTrace.started_at.desc())
            .limit(15)
            .all()
        )
        sla_rows = (
            _apply_category_filter(db.query(models.AIWorkflowTrace), "SLA_SCHEDULER")
            .order_by(models.AIWorkflowTrace.started_at.desc())
            .limit(15)
            .all()
        )
        categorized = {
            "REAL_GRIEVANCE": [_trace_payload(r, client, db=db) for r in real_rows],
            "SYNTHETIC_DEMO": [_trace_payload(r, client, db=db) for r in syn_rows],
            "SLA_SCHEDULER": [_trace_payload(r, client, db=db) for r in sla_rows],
        }

    return {
        "status": status,
        "traces": [_trace_payload(row, client, db=db) for row in rows],
        "category_counts": execution_counts,
        "unique_trace_counts": populations["unique_trace_counts"],
        "total_workflow_executions": populations["total_executions"],
        "unique_langfuse_traces": populations["total_unique_traces"],
        "categorized_traces": categorized,
    }


@router.post("/admin/observability/verify", dependencies=_ADMIN_ACCESS)
def verify_observability_exports(
    limit: int = Query(default=15, ge=1, le=50),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Flush queued traces safely and verify trace existence on Langfuse via SDK readback."""
    status, client = connection_status()
    if status != "CONNECTED" or client is None:
        return {
            "status": status,
            "flushed": False,
            "verified_count": 0,
            "verified_trace_ids": [],
            "export_counts": _export_state_counts(db),
        }

    flushed = flush_pending_traces(db, models)
    queued_rows = (
        db.query(models.AIWorkflowTrace)
        .filter(models.AIWorkflowTrace.export_status == TRACE_EXPORT_QUEUED)
        .all()
    )
    if queued_rows:
        try:
            client.flush()
            flushed = True
            for row in queued_rows:
                row.export_status = TRACE_EXPORT_FLUSH_ATTEMPTED
        except Exception as exc:
            logger.warning("Langfuse batch flush failed (%s).", type(exc).__name__)
            for row in queued_rows:
                row.export_status = TRACE_EXPORT_FAILED
    db.commit()

    candidates = (
        db.query(models.AIWorkflowTrace)
        .filter(
            models.AIWorkflowTrace.trace_id.is_not(None),
            models.AIWorkflowTrace.export_status != TRACE_EXPORT_REMOTE_VERIFIED,
        )
        .order_by(
            models.AIWorkflowTrace.workflow_type.in_(_SLA_WORKFLOW_TYPES).asc(),
            models.AIWorkflowTrace.started_at.desc(),
        )
        .limit(limit)
        .all()
    )
    seen_trace_ids: set[str] = set()
    verified_trace_ids: list[str] = []
    for row in candidates:
        tid = row.trace_id
        if not tid or tid in seen_trace_ids:
            continue
        seen_trace_ids.add(tid)
        if verify_trace_remotely(db, models, tid, client=client):
            verified_trace_ids.append(tid)
    db.commit()

    return {
        "status": "CONNECTED",
        "flushed": flushed,
        "verified_count": len(verified_trace_ids),
        "verified_trace_ids": verified_trace_ids,
        "export_counts": _export_state_counts(db),
    }


def _synthetic_extraction(_transcript: str) -> GeminiIntakeExtraction:
    return GeminiIntakeExtraction(
        detected_language="English",
        original_complaint=(
            "Synthetic demonstration: potholes are damaging the road near Ward 4 market."
        ),
        problem="Potholes are damaging the road",
        duration="2 days",
        location="Ward 4 market",
        suggested_category="Road Damage",
        is_sensitive=False,
        sensitivity_reason=None,
        missing_fields=[],
        requires_clarification=False,
        question=None,
        assistant_response="Synthetic intake fixture prepared for citizen confirmation.",
        complaint_summary="Road damage near the Ward 4 market for 2 days.",
    )


def _synthetic_demo_retrieval_provider(
    *,
    db: Any,
    grievance: Any,
    policy_input: PolicyEvaluationInput,
) -> Any:
    if db is None:
        return None
    query_text = (
        getattr(grievance, "complaint_text", None) or policy_input.original_complaint
    )
    grievance_id = getattr(grievance, "grievance_id", None) or policy_input.grievance_id
    return run_synthetic_case_memory_retrieval(
        db=db,
        models_module=models,
        query_text=query_text,
        grievance_id=grievance_id,
        query_language=policy_input.detected_language or "English",
        location=policy_input.location,
    )


@router.post("/admin/observability/demo", dependencies=_ADMIN_ACCESS)
def run_observability_demo(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Run a privacy-safe synthetic workflow in a disposable in-memory database."""
    demo_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    DemoSession = sessionmaker(autocommit=False, autoflush=False, bind=demo_engine)
    trace_run = None
    grievance_id = f"DEMO-GRV-{uuid4().hex[:8].upper()}"
    session_id = f"INTAKE-{uuid4().hex[:8].upper()}"
    intake_service = IntakeAgentService(
        extractor=_synthetic_extraction,
        model_name="synthetic-gemini-fixture",
    )

    try:
        Base.metadata.create_all(bind=demo_engine)
        with DemoSession() as demo_db:
            dataset = models.CategoryMasterDataset(
                source_format="json",
                raw_content='[{"synthetic_fixture":true}]',
                record_count=1,
                uploaded_by="Synthetic Demo",
                is_active=True,
            )
            demo_db.add(dataset)
            demo_db.flush()
            demo_db.add(
                models.CategoryMasterEntry(
                    dataset_id=dataset.id,
                    category_id="DEMO-ROAD",
                    category="Road Damage",
                    subcategory="Potholes",
                    department_id="DEMO-PUBLIC-WORKS",
                    department="Public Works Department",
                    jurisdiction=["Ward 4"],
                    sla_days=7,
                    sensitive=False,
                    identity_hiding_required=False,
                    default_officer="Synthetic Officer",
                    keywords=["pothole", "road"],
                    is_active=True,
                )
            )
            demo_db.add(
                models.DepartmentDirectoryEntry(
                    officer_id="DEMO-OFF-01",
                    officer_name="Synthetic Officer",
                    department_id="DEMO-PUBLIC-WORKS",
                    department="Public Works Department",
                    jurisdiction=["Ward 4"],
                    role="Officer",
                    contact_channel="DEV_MOCK_ADAPTER",
                    is_active=True,
                )
            )
            demo_db.flush()

            with workflow_trace(
                workflow_type="synthetic_demo",
                trace_name="JanSetu AI Grievance Workflow",
                grievance_id=grievance_id,
                session_id=session_id,
                model_name="synthetic-gemini-fixture",
                synthetic=True,
            ) as trace_run:
                with observation(
                    "Citizen Intake",
                    metadata={
                        "workflow_type": "synthetic_demo",
                        "synthetic": True,
                        "status": "CONFIRMED",
                    },
                ):
                    intake_response = intake_service.run(
                        AIIntakeRequest(
                            message=(
                                "Synthetic demonstration: potholes are damaging the road "
                                "near Ward 4 market."
                            ),
                            session_id=session_id,
                        )
                    )
                draft = intake_response.structured_draft
                if draft is None:
                    raise RuntimeError("Synthetic intake fixture did not produce a draft.")

                with observation(
                    "Database Operations",
                    metadata={
                        "database_operation": "insert_synthetic_grievance",
                        "synthetic": True,
                    },
                ) as db_observation:
                    demo_grievance = models.Grievance(
                        grievance_id=grievance_id,
                        complaint_text=draft.complaint_text,
                        location=draft.location,
                        created_at=datetime.now(timezone.utc),
                    )
                    demo_db.add(demo_grievance)
                    demo_db.flush()
                    db_observation.update(metadata={"database_result": "INSERTED_IN_MEMORY"})

                with observation(
                    "LangGraph Workflow", as_type="chain"
                ) as workflow_observation:
                    decision_input = PolicyEvaluationInput(
                        grievance_id=grievance_id,
                        original_complaint=draft.complaint_text,
                        suggested_category=draft.tentative_category,
                        location=draft.location,
                        is_sensitive=False,
                        citizen_confirmed=True,
                        registration_timestamp=demo_grievance.created_at,
                    )
                    result = get_policy_workflow().run(
                        decision_input,
                        get_active_master_entries(demo_db, models),
                        db=demo_db,
                        grievance=demo_grievance,
                        models_module=models,
                        synthetic=True,
                        retrieval_provider=_synthetic_demo_retrieval_provider,
                    )
                    workflow_observation.update(
                        output={
                            "workflow_status": "COMPLETED",
                            "policy_decision": result["decision"].policy_status,
                            "next_stage": result.get("next_stage"),
                            "duplicate_detection_status": result.get(
                                "duplicate_detection_status"
                            ),
                        }
                    )

                with observation("SLA Evaluation") as sla_observation:
                    sla_state = evaluate_sla_grievance(
                        demo_db, demo_grievance, demo_grievance.created_at
                    )
                    sla_observation.update(
                        metadata={
                            "sla_state": sla_state,
                            "alert_generated": sla_state == "AT_RISK",
                            "escalation_created": sla_state == "BREACHED",
                        },
                        output={
                            "sla_status": sla_state,
                            "deadline_status": (
                                "SET" if demo_grievance.due_at else "UNSET"
                            ),
                        },
                    )
                with observation(
                    "Database Operations",
                    metadata={
                        "database_operation": "commit_synthetic_workflow",
                        "synthetic": True,
                    },
                ) as db_observation:
                    demo_db.commit()
                    db_observation.update(metadata={"database_result": "COMMITTED_IN_MEMORY"})
                    demo_actions = (
                        demo_db.query(models.ActionExecution)
                        .filter(models.ActionExecution.grievance_id == grievance_id)
                        .order_by(models.ActionExecution.id.asc())
                        .all()
                    )
                    webhook_row = next(
                        (a for a in demo_actions if a.action_name == "trigger_webhook"),
                        None,
                    )
                    webhook_meta = extract_webhook_trace_metadata(webhook_row)
                    action_failed = any(a.status == "FAILED" for a in demo_actions)
                    action_succeeded = any(a.status == "SUCCESS" for a in demo_actions)
                demo_result = {
                    "grievance_id": grievance_id,
                    "policy_decision": result["decision"].policy_status,
                    "department_routing": demo_grievance.department,
                    "action_agent_result": (
                        "FAILED"
                        if action_failed
                        else ("SUCCESS" if action_succeeded else "SKIPPED")
                    ),
                    "mock_webhook_result": (
                        {
                            "status": webhook_meta.get("webhook_status") or webhook_row.status,
                            "receipt_id": webhook_meta.get("receipt_id"),
                            "mock_webhook_id": webhook_meta.get("mock_webhook_id"),
                            "delivery_mode": webhook_meta.get("delivery_mode"),
                        }
                        if webhook_row is not None
                        else None
                    ),
                    "duplicate_detection_status": result.get(
                        "duplicate_detection_status", "NOT_RUN"
                    ),
                    "sla_state": demo_grievance.sla_status,
                    "final_status": demo_grievance.status,
                }

        if trace_run.trace_id:
            try:
                persist_trace_run(db, models, trace_run)
                db.commit()
            except Exception as exc:
                db.rollback()
                logger.warning(
                    "Could not persist synthetic observability reference (%s).",
                    type(exc).__name__,
                )

        status, client = connection_status()
        flushed = (
            flush_pending_traces(
                db,
                models,
                workflow_execution_id=trace_run.workflow_execution_id,
            )
            if trace_run.trace_id
            else False
        )
        verified = False
        if trace_run.trace_id and client is not None:
            if flushed:
                verified = verify_trace_remotely(
                    db,
                    models,
                    trace_run.trace_id,
                    client=client,
                )
            db.commit()
        trace_url = None
        if client is not None and trace_run.trace_id:
            try:
                trace_url = client.get_trace_url(trace_id=trace_run.trace_id)
            except Exception as exc:
                logger.warning("Synthetic Langfuse trace URL lookup failed (%s).", type(exc).__name__)

        langsmith_export_status = (
            export_synthetic_trace(trace_run) if trace_run is not None else "SKIPPED"
        )
        raw_export_status = (
            TRACE_EXPORT_REMOTE_VERIFIED
            if verified
            else (
                TRACE_EXPORT_FLUSH_ATTEMPTED
                if trace_run.trace_id and flushed
                else (
                    TRACE_EXPORT_FAILED
                    if trace_run.trace_id and client is not None
                    else (TRACE_EXPORT_QUEUED if trace_run.trace_id else status)
                )
            )
        )

        return {
            "status": status,
            "synthetic": True,
            "trace_id": trace_run.trace_id,
            "trace_url": trace_url,
            "trace_export_status": raw_export_status,
            "export_state": (
                export_state_label(raw_export_status)
                if trace_run.trace_id
                else status
            ),
            "workflow_execution_id": trace_run.workflow_execution_id,
            "workflow_status": trace_run.status,
            "model_name": "synthetic-gemini-fixture",
            **demo_result,
            "database_result": "SYNTHETIC_IN_MEMORY_ONLY",
            "observations": trace_run.observations,
            "trace_export_verified": verified,
            "langsmith_export_status": langsmith_export_status,
        }
    except Exception as exc:
        db.rollback()
        logger.exception("Synthetic observability workflow failed (%s).", type(exc).__name__)
        raise HTTPException(
            status_code=500,
            detail="Synthetic observability workflow failed",
        ) from exc
    finally:
        demo_engine.dispose()
