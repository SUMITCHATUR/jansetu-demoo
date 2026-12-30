import logging
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import asyncio
import json
import os
from pathlib import Path
import re
import sys
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Depends, Header, Request, Response
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile

from auth import (
    AuthenticatedPrincipal,
    AuthRole,
    require_admin,
    require_authenticated_by_default,
    get_optional_principal,
    require_roles,
)
from authz import (
    filter_authorized_department_grievances,
    get_authorized_grievance,
    minimize_sensitive_grievance_list_response,
    officer_grievance_detail_response,
    officer_grievance_response,
    resolve_grievance_display_context,
)
import models

from database import DEMO_MODE, engine, get_db
from environment import is_demo_mode, validate_demo_environment
from execution_modes import JUDGING_MODE, LOCAL_TEST_MODE, execution_mode
from evidence_storage import (
    MAX_EVIDENCE_FILES,
    MAX_EVIDENCE_REQUEST_SIZE_BYTES,
    EvidenceRequestSizeLimitMiddleware,
    PreparedEvidence,
    StoredEvidence,
    get_evidence_path,
    prepare_evidence_uploads,
    remove_stored_evidence,
    store_prepared_evidence,
)
from migrations import run_additive_migrations

from schemas import (
    GrievanceCreate,
    GrievanceConfirmationRequest,
    GrievanceConfirmationResponse,
    CitizenTrackingResponse,
    TrackingCredentialReissueRequest,
    TrackingCredentialReissueResponse,
    GrievanceRegistrationResponse,
    GrievanceResponse,
    GrievanceDetailResponse,
    OfficerGrievanceDetailResponse,
    OfficerGrievanceResponse,
    GrievanceStatusUpdate,
    GrievanceReopenRequest,
)
from ai_router import router as ai_intake_router
from auth_router import router as auth_router
from policy_router import router as policy_router
from policy_registry_router import router as policy_registry_router
from action_router import router as action_router
from case_memory_router import (
    case_memory_mode_request_guard,
    router as case_memory_router,
)
from duplicate_router import router as duplicate_router
from evidence_verification_router import router as evidence_verification_router
from evidence_verification_service import evidence_verification_resolution_blockers
from recurring_hotspots_router import router as recurring_hotspots_router
from sla_router import router as sla_router
from sla_scheduler import sla_scheduler
from task_router import router as task_router
from default_escalation import attach_queue_indicators, get_escalation_tier
from sla_monitoring import evaluate_sla_grievance, get_current_sla_status
from tracking_credentials import (
    generate_tracking_credential,
    hash_tracking_credential,
    verify_tracking_credential,
)
from observability import (
    flush_langfuse,
    observation,
    parent_grievance_trace_context,
    parent_trace_context,
    persist_and_flush_trace_run,
    workflow_trace,
)

_AI_AGENTS_DIR = Path(__file__).resolve().parent.parent / "ai-agents"
if str(_AI_AGENTS_DIR) not in sys.path:
    sys.path.insert(0, str(_AI_AGENTS_DIR))

from policy_agent.importer import (  # noqa: E402
    get_active_master_entries,
    get_active_master_provenance,
)
from policy_agent.schemas import PolicyEvaluationInput  # noqa: E402
from policy_agent.workflow import get_policy_workflow  # noqa: E402
from injection_screen import review_reason_suffix, screen_many  # noqa: E402
from priority_agent.rules import assess_priority  # noqa: E402
from intake_confirmation import (  # noqa: E402
    consume_confirmation,
    establish_confirmation,
    find_registered_retry,
    registration_idempotency_key,
)
from intake_fields import IntakeFieldError, validate_submission_answers  # noqa: E402
from intake_fields_router import intake_fields_router  # noqa: E402
from rate_limit import rate_limit_dependency  # noqa: E402
from policy_evidence import (  # noqa: E402
    VALID_EVIDENCE_ROLES,
    evidence_role_for_registration,
    resolution_evidence_blockers,
)
from phase_h_scenario_metadata import trusted_demo_scenario_key  # noqa: E402
from citizen_followup import mark_urgent_human_review  # noqa: E402


logger = logging.getLogger("uvicorn.error")


def _warmup_demo_case_memory() -> None:
    """Warm embedding model and demo Chroma client at startup without blocking on failure."""
    if execution_mode() == JUDGING_MODE or not DEMO_MODE:
        return
    if (os.getenv("JANSETU_WARMUP_EMBEDDINGS") or "true").strip().lower() not in {
        "1",
        "true",
        "yes",
    }:
        return
    try:
        from case_memory_agent.config import get_case_memory_config
        from case_memory_agent.embeddings import warmup_embedding_provider
        from case_memory_agent.vector_store import warmup_vector_store

        config = get_case_memory_config()
        embed_info = warmup_embedding_provider(config.embedding_model_name)
        vector_count = warmup_vector_store(config.chroma_persist_dir)
        logger.info(
            "Case Memory startup warm-up complete: model=%s duration_ms=%s vectors=%s",
            embed_info.get("model_name"),
            embed_info.get("duration_ms"),
            vector_count,
        )
    except Exception as exc:
        logger.warning(
            "Case Memory startup warm-up skipped (%s).",
            type(exc).__name__,
        )


# Create database tables and apply safe additive migrations
@asynccontextmanager
async def lifespan(app: FastAPI):
    if execution_mode() == JUDGING_MODE:
        validate_demo_environment(engine_database=engine.url.database)
        await sla_scheduler.start()
        try:
            yield
        finally:
            await sla_scheduler.shutdown()
            await asyncio.to_thread(flush_langfuse)
        return
    if is_demo_mode() != DEMO_MODE:
        raise RuntimeError(
            "Demo mode must be selected before the application is imported."
        )
    if DEMO_MODE:
        validate_demo_environment(engine_database=engine.url.database)
    run_additive_migrations(engine)
    if DEMO_MODE:
        await asyncio.to_thread(_warmup_demo_case_memory)
    await sla_scheduler.start()
    try:
        yield
    finally:
        await sla_scheduler.shutdown()
        await asyncio.to_thread(flush_langfuse)


app = FastAPI(
    title="JanSetu AI API",
    description="AI-Powered District Grievance Redressal System",
    version="1.0.0",
    lifespan=lifespan,
    dependencies=[
        Depends(case_memory_mode_request_guard),
        Depends(require_authenticated_by_default),
    ],
)


@app.exception_handler(RequestValidationError)
async def handle_request_validation_error(
    request: Request,
    exc: RequestValidationError,
) -> Response:
    route = request.scope.get("route")
    if getattr(route, "path", None) == (
        "/admin/grievances/{grievance_id}/tracking-credential/reissue"
    ):
        return JSONResponse(
            status_code=422,
            content={"detail": "Invalid tracking credential reissue request."},
        )
    return await request_validation_exception_handler(request, exc)


app.add_middleware(
    EvidenceRequestSizeLimitMiddleware,
    max_body_size=MAX_EVIDENCE_REQUEST_SIZE_BYTES,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:4173",
        "http://127.0.0.1:4173",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(ai_intake_router)
app.include_router(auth_router)
app.include_router(policy_router)
app.include_router(policy_registry_router)
app.include_router(intake_fields_router)
app.include_router(action_router)
app.include_router(case_memory_router)
app.include_router(duplicate_router)
app.include_router(recurring_hotspots_router)
app.include_router(sla_router)
app.include_router(task_router)
app.include_router(evidence_verification_router)
from observability_router import router as observability_router  # noqa: E402

app.include_router(observability_router)


# Allowed Status Transitions
ALLOWED_TRANSITIONS = {
    "Registered": {"Assigned", "Under Review"},
    "Assigned": {"In Progress", "Under Review"},
    "In Progress": {"Resolved", "Under Review"},
    "Under Review": {"Assigned", "In Progress"},
    "Reopened": {"Assigned", "In Progress", "Under Review"},
    "Resolved": set()
}


# Home
@app.get("/")
def home():

    return {
        "message": "Welcome to JanSetu AI API!",
        "status": "Running Successfully"
    }


# Health Check
@app.get("/health")
def health_check():

    return {
        "status": "Healthy",
        "project": "JanSetu AI"
    }


# Database Health
@app.get("/db-health", dependencies=[Depends(require_admin)])
def database_health():

    try:

        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))

        return {
            "status": "Connected",
            "database": "PostgreSQL",
            "project": "JanSetu AI"
        }

    except SQLAlchemyError:

        logger.exception("Database connection failed")

        raise HTTPException(
            status_code=503,
            detail="Database connection failed"
        )


# Create New Complaint
async def _parse_grievance_submission(
    request: Request,
) -> tuple[GrievanceCreate, list[PreparedEvidence]]:
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type == "application/json":
        try:
            payload = await request.json()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON request body.") from exc
        prepared_evidence = []
    elif content_type == "multipart/form-data":
        async with request.form(
            max_files=MAX_EVIDENCE_FILES + 1,
            max_fields=15,
            max_part_size=64 * 1024,
        ) as form:
            def optional_text(field: str) -> str | None:
                value = form.get(field)
                return value.strip() or None if isinstance(value, str) else value

            payload = {
                "complaint_text": form.get("complaint_text"),
                "problem": optional_text("problem"),
                "location": optional_text("location"),
                "landmark": optional_text("landmark"),
                "citizen_category": optional_text("citizen_category"),
                "suggested_category": optional_text("suggested_category"),
                "policy_evidence_text": optional_text("policy_evidence_text"),
                "is_sensitive": form.get("is_sensitive", "false"),
                "intake_session_id": optional_text("intake_session_id"),
                "reported_severity": optional_text("reported_severity"),
                "reported_urgency": optional_text("reported_urgency"),
                "reported_affected_population": optional_text(
                    "reported_affected_population"
                ),
                "answers_json": optional_text("answers_json"),
            }
            photo_values = form.getlist("photos")
            uploads = [value for value in photo_values if isinstance(value, UploadFile)]
            if len(uploads) != len(photo_values):
                raise HTTPException(status_code=422, detail="Photo fields must contain image files.")
            if len(uploads) > MAX_EVIDENCE_FILES:
                raise HTTPException(
                    status_code=413,
                    detail=f"A maximum of {MAX_EVIDENCE_FILES} photos may be uploaded.",
                )
            prepared_evidence = await prepare_evidence_uploads(uploads)
    else:
        raise HTTPException(
            status_code=415,
            detail="Use application/json or multipart/form-data to submit a grievance.",
        )

    try:
        grievance = GrievanceCreate.model_validate(payload)
    except ValidationError as exc:
        raise RequestValidationError(exc.errors()) from exc
    return grievance, prepared_evidence


@app.post(
    "/grievances/confirm",
    response_model=GrievanceConfirmationResponse,
    dependencies=[Depends(rate_limit_dependency("grievance_confirm"))],
)
def confirm_grievance_submission(
    payload: GrievanceConfirmationRequest,
    db: Session = Depends(get_db),
) -> GrievanceConfirmationResponse:
    """Establish explicit, payload-bound citizen confirmation, valid for ten minutes."""
    try:
        validate_submission_answers(db, payload.submission)
    except IntakeFieldError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "message": "Submitted answers do not satisfy the active policy intake fields.",
                "field_errors": exc.errors,
            },
        ) from exc
    session_id, token, expires_at = establish_confirmation(
        db,
        payload.submission,
        draft_version=payload.draft_version,
    )
    trace_run = None
    with workflow_trace(
        workflow_type="citizen_confirmation",
        trace_name="JanSetu AI Citizen Confirmation",
        session_id=session_id,
        parent_trace_context=parent_trace_context(db, models, session_id),
    ) as trace_run:
        with observation(
            "Citizen Confirmation",
            metadata={
                "workflow_type": "citizen_confirmation",
                "status": "CONFIRMED",
            },
        ):
            pass
    if trace_run.trace_id:
        try:
            persist_and_flush_trace_run(db, models, trace_run)
        except Exception as exc:
            db.rollback()
            logger.warning(
                "Could not persist citizen confirmation trace reference (%s).",
                type(exc).__name__,
            )
    return GrievanceConfirmationResponse(
        intake_session_id=session_id,
        confirmation_token=token,
        expires_at=expires_at,
    )


def _cleanup_unreferenced_evidence(
    db: Session,
    stored_evidence: list[StoredEvidence],
) -> None:
    if not stored_evidence:
        return
    storage_names = [item.storage_name for item in stored_evidence]
    try:
        referenced = (
            db.query(models.GrievanceEvidence.id)
            .filter(models.GrievanceEvidence.storage_name.in_(storage_names))
            .first()
        )
    except SQLAlchemyError as exc:
        logger.warning(
            "Could not check for unreferenced evidence files (%s).",
            type(exc).__name__,
        )
        return
    if not referenced:
        remove_stored_evidence(stored_evidence)


@app.post(
    "/grievances",
    response_model=GrievanceRegistrationResponse,
    status_code=201,
    dependencies=[Depends(rate_limit_dependency("grievance_create"))],
)
async def create_grievance(
    request: Request,
    db: Session = Depends(get_db)
):
    grievance, prepared_evidence = await _parse_grievance_submission(request)
    confirmation_token = request.headers.get("X-Intake-Confirmation")
    existing_registration = find_registered_retry(
        db,
        grievance,
        confirmation_token,
        [item.sha256 for item in prepared_evidence],
    )
    if existing_registration is not None:
        sensitive_case = (
            existing_registration.sensitive is not False
            or existing_registration.identity_hiding_required is not False
        )
        return GrievanceRegistrationResponse(
            grievance_id=existing_registration.grievance_id,
            category=(
                "Confidential case under human review"
                if sensitive_case
                else existing_registration.category
            ),
            department=None if sensitive_case else existing_registration.department,
            status=existing_registration.status,
            created_at=existing_registration.created_at,
            tracking_credential=confirmation_token,
        )
    scenario_key = trusted_demo_scenario_key(request)
    try:
        normalized_answers = validate_submission_answers(db, grievance)
    except IntakeFieldError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "message": "Submitted answers do not satisfy the active policy intake fields.",
                "field_errors": exc.errors,
            },
        ) from exc
    # Extension 01 Phase 5: stamp the evidence phase implied by the active
    # policy snapshot (before_after -> "before"); None preserves legacy rows.
    citizen_evidence_role = evidence_role_for_registration(db, grievance)
    try:
        ai_intake_assessment = consume_confirmation(
            db,
            grievance,
            confirmation_token,
        )
    except HTTPException as exc:
        if exc.status_code == 409:
            existing_registration = find_registered_retry(
                db,
                grievance,
                confirmation_token,
                [item.sha256 for item in prepared_evidence],
            )
            if existing_registration is not None:
                sensitive_case = (
                    existing_registration.sensitive is not False
                    or existing_registration.identity_hiding_required is not False
                )
                return GrievanceRegistrationResponse(
                    grievance_id=existing_registration.grievance_id,
                    category=(
                        "Confidential case under human review"
                        if sensitive_case
                        else existing_registration.category
                    ),
                    department=None if sensitive_case else existing_registration.department,
                    status=existing_registration.status,
                    created_at=existing_registration.created_at,
                    tracking_credential=confirmation_token,
                )
        raise
    confirmation_consumed = True
    tracking_credential = confirmation_token
    try:
        stored_evidence = store_prepared_evidence(prepared_evidence)
    except OSError as exc:
        db.rollback()
        logger.error("Private evidence storage failed (%s).", type(exc).__name__)
        raise HTTPException(
            status_code=503,
            detail="Photo evidence storage is unavailable; the complaint was not registered.",
        ) from exc

    grievance_id = f"GRV-{uuid4().hex[:8].upper()}"
    session_id = grievance.intake_session_id or f"INTAKE-{uuid4().hex[:8].upper()}"
    new_grievance = models.Grievance(
        grievance_id=grievance_id,
        tracking_credential_hash=hash_tracking_credential(tracking_credential),
        complaint_text=grievance.complaint_text,
        location=grievance.location,
        landmark=grievance.landmark,
        citizen_category=grievance.citizen_category,
        data_origin="SYNTHETIC_DEMO" if scenario_key else None,
        demo_scenario_key=scenario_key,
        ai_intake_assessment=ai_intake_assessment,
        answers_json=normalized_answers,
        priority_assessment=assess_priority(
            reported_severity=grievance.reported_severity,
            reported_urgency=grievance.reported_urgency,
            reported_affected_population=grievance.reported_affected_population,
        ),
    )

    trace_run = None
    try:
        inherited_trace = parent_trace_context(
            db, models, grievance.intake_session_id
        )
        with workflow_trace(
            workflow_type="grievance",
            trace_name="JanSetu AI Grievance Workflow",
            grievance_id=new_grievance.grievance_id,
            session_id=session_id,
            model_name=os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite"),
            synthetic=bool(scenario_key),
            parent_trace_context=inherited_trace,
        ) as trace_run:
            with observation(
                "Citizen Intake",
                metadata={
                    "workflow_type": "grievance",
                    "grievance_id": new_grievance.grievance_id,
                    "is_sensitive": bool(grievance.is_sensitive),
                    "status": "CONFIRMED",
                    "evidence_count": len(stored_evidence),
                },
            ):
                pass

            with observation(
                "Database Operations",
                metadata={
                    "database_operation": "insert_grievance",
                    "grievance_id": new_grievance.grievance_id,
                },
            ) as db_observation:
                db.add(new_grievance)
                db.flush()
                db.add(models.StatusHistory(
                    grievance_pk=new_grievance.id,
                    old_status=None,
                    new_status="Registered",
                    changed_by="System",
                    note="Complaint successfully registered"
                ))
                db.add(models.AuditLog(
                    action="GRIEVANCE_CREATED",
                    entity_type="grievance",
                    entity_id=new_grievance.grievance_id,
                    performed_by="System",
                    details=(
                        "New grievance registered; idempotency_key="
                        f"{registration_idempotency_key(grievance.intake_session_id or '')}"
                    ),
                ))
                if scenario_key:
                    db.add(
                        models.AuditLog(
                            action="DEMO_SCENARIO_CREATED",
                            entity_type="grievance",
                            entity_id=new_grievance.grievance_id,
                            performed_by="Phase H Demo Runner",
                            details=(
                                f"data_origin=SYNTHETIC_DEMO; "
                                f"demo_scenario_key={scenario_key}"
                            ),
                            status="SUCCESS",
                        )
                    )
                for item in stored_evidence:
                    db.add(
                        models.GrievanceEvidence(
                            id=uuid4().hex,
                            grievance_id=new_grievance.grievance_id,
                            storage_name=item.storage_name,
                            content_type=item.content_type,
                            file_size=item.file_size,
                            sha256=item.sha256,
                            evidence_role=citizen_evidence_role,
                            capture_metadata=item.capture_metadata or None,
                        )
                    )
                if stored_evidence:
                    db.add(
                        models.AuditLog(
                            action="GRIEVANCE_EVIDENCE_UPLOADED",
                            entity_type="grievance",
                            entity_id=new_grievance.grievance_id,
                            performed_by="Citizen",
                            details=f"Photo evidence attached; count={len(stored_evidence)}.",
                        )
                    )
                db_observation.update(metadata={"database_result": "INSERTED"})

            with observation("LangGraph Workflow", as_type="chain") as workflow_observation:
                master_entries = get_active_master_entries(db, models)
                master_provenance = get_active_master_provenance(db, models)
                reg_ts = new_grievance.created_at or datetime.now(timezone.utc)
                policy_input = PolicyEvaluationInput(
                    grievance_id=new_grievance.grievance_id,
                    original_complaint=new_grievance.complaint_text,
                    problem=grievance.problem,
                    suggested_category=grievance.suggested_category,
                    citizen_category=grievance.citizen_category,
                    # Only trust intake-produced evidence text when it arrived via a
                    # verified intake draft; manual submissions cannot inject it.
                    policy_evidence_text=(
                        grievance.policy_evidence_text if ai_intake_assessment else None
                    ),
                    location=new_grievance.location,
                    is_sensitive=bool(grievance.is_sensitive),
                    citizen_confirmed=True,
                    registration_timestamp=reg_ts,
                )
                workflow_result = get_policy_workflow().run(
                    policy_input,
                    master_entries,
                    db=db,
                    grievance=new_grievance,
                    models_module=models,
                    synthetic=bool(scenario_key),
                    confirmation_consumed=confirmation_consumed,
                    category_policy_source=(
                        master_provenance.get("source")
                        if master_provenance
                        else None
                    ),
                    category_policy_version=(
                        master_provenance.get("version")
                        if master_provenance
                        else None
                    ),
                )
                workflow_observation.update(
                    output={
                        "workflow_status": "COMPLETED",
                        "policy_decision": workflow_result["decision"].policy_status,
                        "next_stage": workflow_result.get("next_stage"),
                        "duplicate_detection_status": workflow_result.get(
                            "duplicate_detection_status"
                        ),
                    }
                )
            decision = workflow_result["decision"]
            mark_urgent_human_review(db, models, new_grievance)

            # Extension 02: deterministic injection screening of citizen text.
            # High-confidence attempts force human review (reason merged, never
            # cleared) and revoke any automated officer assignment; medium
            # suspicion is audit-annotated only; low/none pass untouched.
            # The grievance is never rejected for suspicious text.
            injection_texts = [
                grievance.complaint_text,
                grievance.problem,
                grievance.policy_evidence_text,
                (
                    json.dumps(grievance.answers_json, ensure_ascii=False)
                    if grievance.answers_json
                    else None
                ),
            ]
            injection_screen_result = screen_many(injection_texts)
            if injection_screen_result.severity == "high":
                injection_reason = review_reason_suffix(injection_screen_result)
                new_grievance.requires_human_review = True
                new_grievance.review_reason = (
                    f"{injection_reason}; {new_grievance.review_reason}"
                    if new_grievance.review_reason
                    else injection_reason
                )
                if new_grievance.officer_assignment_status in {
                    "ASSIGNED",
                    "PENDING_OFFICER_ASSIGNMENT",
                }:
                    new_grievance.assigned_officer = None
                    new_grievance.officer_assignment_status = "HUMAN_REVIEW_PENDING"
                db.add(
                    models.AuditLog(
                        action="INPUT_INJECTION_HUMAN_REVIEW",
                        entity_type="grievance",
                        entity_id=new_grievance.grievance_id,
                        performed_by="Input Safety Screen",
                        details=injection_screen_result.describe(),
                        status="SUCCESS",
                    )
                )
            elif injection_screen_result.severity == "medium":
                db.add(
                    models.AuditLog(
                        action="INPUT_INJECTION_FLAGGED",
                        entity_type="grievance",
                        entity_id=new_grievance.grievance_id,
                        performed_by="Input Safety Screen",
                        details=injection_screen_result.describe(),
                        status="SUCCESS",
                    )
                )

            with observation(
                "SLA Evaluation",
                metadata={"workflow_type": "grievance"},
            ) as sla_observation:
                try:
                    with db.begin_nested():
                        sla_status = evaluate_sla_grievance(
                            db,
                            new_grievance,
                            datetime.now(timezone.utc),
                        )
                    db.flush()
                    sla_audit = (
                        db.query(models.AuditLog.id)
                        .filter(
                            models.AuditLog.entity_id == new_grievance.grievance_id,
                            models.AuditLog.action == "SLA_STATUS_CHANGED",
                        )
                        .order_by(models.AuditLog.id.desc())
                        .first()
                    )
                    sla_observation.update(
                        metadata={
                            "sla_state": sla_status,
                            "sla_days": (
                                new_grievance.sla_days
                                if new_grievance.policy_status == "APPROVED"
                                and sla_status != "SLA_UNAVAILABLE"
                                else None
                            ),
                            "alert_generated": sla_status == "AT_RISK",
                            "escalation_created": sla_status == "BREACHED",
                            "audit_event_reference": [str(sla_audit[0])] if sla_audit else [],
                        },
                        output={
                            "sla_status": sla_status,
                            "deadline_status": (
                                "SET" if new_grievance.due_at else "UNSET"
                            ),
                        },
                    )
                except Exception:
                    sla_observation.update(error_code="SLA_EVALUATION_FAILED")
                    logger.exception(
                        "Initial SLA evaluation failed for grievance %s",
                        new_grievance.grievance_id,
                    )
                    new_grievance.sla_status = "SLA_UNAVAILABLE"
                    db.add(
                        models.AuditLog(
                            action="SLA_MONITORING_UNAVAILABLE",
                            entity_type="grievance",
                            entity_id=new_grievance.grievance_id,
                            performed_by="SLA Monitor",
                            details="Initial monitoring evaluation failed; deadline was not changed.",
                            status="FAILED",
                        )
                    )

            db.add(models.AuditLog(
                action="POLICY_EVALUATED",
                entity_type="grievance",
                entity_id=new_grievance.grievance_id,
                performed_by="Policy Agent",
                details=(
                    f"policy_status={decision.policy_status}; "
                    f"category={new_grievance.category}; "
                    f"department={new_grievance.department}; "
                    f"assigned_officer={new_grievance.assigned_officer or 'Pending'}; "
                    f"requires_human_review={decision.requires_human_review}"
                    + (
                        f"; trace_id={trace_run.trace_id}; "
                        f"workflow_execution_id={trace_run.workflow_execution_id}"
                        if trace_run.trace_id
                        else ""
                    )
                ),
                status="SUCCESS",
            ))
            priority_assessment = new_grievance.priority_assessment
            db.add(models.AuditLog(
                action="PRIORITY_ASSESSMENT_CREATED",
                entity_type="grievance",
                entity_id=new_grievance.grievance_id,
                performed_by="Priority Assessment",
                details=(
                    f"rubric={priority_assessment['rubric_version']}; "
                    f"assessment_status={priority_assessment['assessment_status']}; "
                    f"total_score={priority_assessment['total_score']}; "
                    f"priority_band={priority_assessment['priority_band']}; "
                    "advisory_only=true"
                ),
                status="SUCCESS",
            ))

            with observation(
                "Database Operations",
                metadata={
                    "database_operation": "commit_grievance_workflow",
                    "grievance_id": new_grievance.grievance_id,
                },
            ) as db_observation:
                db.commit()
                db.refresh(new_grievance)
                db_observation.update(metadata={"database_result": "COMMITTED"})

        if trace_run.trace_id:
            try:
                persist_and_flush_trace_run(db, models, trace_run)
            except Exception as exc:
                db.rollback()
                logger.warning(
                    "Could not persist observability reference (%s).",
                    type(exc).__name__,
                )
        sensitive_case = (
            new_grievance.sensitive is not False
            or new_grievance.identity_hiding_required is not False
        )
        return GrievanceRegistrationResponse(
            grievance_id=new_grievance.grievance_id,
            category=(
                "Confidential case under human review"
                if sensitive_case
                else new_grievance.category
            ),
            department=(
                None
                if sensitive_case
                else new_grievance.department
            ),
            status=new_grievance.status,
            created_at=new_grievance.created_at,
            tracking_credential=tracking_credential,
        )

    except SQLAlchemyError:
        db.rollback()
        _cleanup_unreferenced_evidence(db, stored_evidence)
        logger.exception("Complaint registration failed")
        _persist_error_trace_reference(db, trace_run)
        raise HTTPException(
            status_code=500,
            detail="Unable to register complaint"
        )
    except Exception as exc:
        db.rollback()
        _cleanup_unreferenced_evidence(db, stored_evidence)
        logger.error(
            "Confirmed grievance workflow failed (%s).",
            type(exc).__name__,
        )
        _persist_error_trace_reference(db, trace_run)
        raise


def _persist_error_trace_reference(db: Session, trace_run) -> None:
    if trace_run is None or not trace_run.trace_id:
        return
    try:
        persist_and_flush_trace_run(db, models, trace_run)
    except Exception as exc:
        db.rollback()
        logger.warning(
            "Could not persist failed workflow trace reference (%s).",
            type(exc).__name__,
        )


def _refresh_sla_monitoring(db: Session, grievance: models.Grievance) -> None:
    try:
        with db.begin_nested():
            evaluate_sla_grievance(db, grievance, datetime.now(timezone.utc))
    except Exception:
        logger.exception(
            "SLA evaluation failed for grievance %s after status change",
            grievance.grievance_id,
        )
        grievance.sla_status = "SLA_UNAVAILABLE"
        db.add(
            models.AuditLog(
                action="SLA_MONITORING_UNAVAILABLE",
                entity_type="grievance",
                entity_id=grievance.grievance_id,
                performed_by="SLA Monitor",
                details="Status changed, but SLA status could not be refreshed; verified deadline was not changed.",
                status="FAILED",
            )
        )


# Get All Complaints
@app.get(
    "/grievances",
    response_model=list[GrievanceResponse | OfficerGrievanceResponse],
)
def get_all_grievances(
    principal: AuthenticatedPrincipal = Depends(
        require_roles(AuthRole.ADMIN, AuthRole.DEPARTMENT_OFFICER)
    ),
    db: Session = Depends(get_db),
):
    if principal.role is AuthRole.ADMIN:
        rows = (
            db.query(models.Grievance)
            .order_by(models.Grievance.created_at.desc())
            .all()
        )
        responses = []
        for row in rows:
            ctx = resolve_grievance_display_context(db, row)
            response = GrievanceResponse.model_validate(row).model_copy(
                update={
                    "subcategory": ctx["subcategory"],
                    "routing_classification": ctx["routing_classification"],
                    "evaluation_jurisdiction": ctx["evaluation_jurisdiction"],
                    "sla_label": ctx["sla_label"],
                    "sla_status": get_current_sla_status(row),
                    "escalation_tier": get_escalation_tier(db, row),
                }
            )
            responses.append(
                minimize_sensitive_grievance_list_response(row, response)
            )
        return responses
    officer_rows = filter_authorized_department_grievances(db, principal)
    responses = []
    for row in officer_rows:
        response = officer_grievance_response(row, db=db)
        attach_queue_indicators(db, row, response)
        responses.append(response)
    return responses


# Get Single Complaint
@app.get(
    "/grievances/{grievance_id}",
    response_model=GrievanceDetailResponse | OfficerGrievanceDetailResponse,
)
def get_grievance(
    grievance_id: str,
    principal: AuthenticatedPrincipal = Depends(
        require_roles(AuthRole.ADMIN, AuthRole.DEPARTMENT_OFFICER)
    ),
    db: Session = Depends(get_db),
):
    grievance = get_authorized_grievance(db, grievance_id, principal)
    if principal.role is AuthRole.DEPARTMENT_OFFICER:
        response = officer_grievance_detail_response(grievance, db=db)
        attach_queue_indicators(db, grievance, response)
        return response
    ctx = resolve_grievance_display_context(db, grievance)
    return GrievanceDetailResponse.model_validate(grievance).model_copy(
        update={
            "subcategory": ctx["subcategory"],
            "routing_classification": ctx["routing_classification"],
            "evaluation_jurisdiction": ctx["evaluation_jurisdiction"],
            "sla_label": ctx["sla_label"],
            "sla_status": get_current_sla_status(grievance),
            "escalation_tier": get_escalation_tier(db, grievance),
        }
    )


@app.get(
    "/admin/grievances/{grievance_id}/evidence",
)
def list_grievance_evidence(
    grievance_id: str,
    principal: AuthenticatedPrincipal = Depends(
        require_roles(AuthRole.ADMIN, AuthRole.DEPARTMENT_OFFICER)
    ),
    db: Session = Depends(get_db),
):
    grievance = get_authorized_grievance(db, grievance_id, principal)

    evidence = (
        db.query(models.GrievanceEvidence)
        .filter(models.GrievanceEvidence.grievance_id == grievance_id)
        .order_by(models.GrievanceEvidence.created_at, models.GrievanceEvidence.id)
        .all()
    )
    return [
        {
            "evidence_id": item.id,
            "content_type": item.content_type,
            "file_size": item.file_size,
            "evidence_role": item.evidence_role or "general",
            "created_at": item.created_at,
        }
        for item in evidence
    ]


@app.get(
    "/admin/grievances/{grievance_id}/evidence/{evidence_id}",
)
def get_grievance_evidence_image(
    grievance_id: str,
    evidence_id: str,
    principal: AuthenticatedPrincipal = Depends(
        require_roles(AuthRole.ADMIN, AuthRole.DEPARTMENT_OFFICER)
    ),
    db: Session = Depends(get_db),
):
    get_authorized_grievance(db, grievance_id, principal)
    evidence = (
        db.query(models.GrievanceEvidence)
        .filter(
            models.GrievanceEvidence.grievance_id == grievance_id,
            models.GrievanceEvidence.id == evidence_id,
        )
        .first()
    )
    if not evidence:
        raise HTTPException(status_code=404, detail="Evidence not found.")
    try:
        path = get_evidence_path(evidence.storage_name)
    except FileNotFoundError as exc:
        logger.error("Private evidence file is missing for evidence ID %s.", evidence.id)
        raise HTTPException(status_code=503, detail="Photo evidence is unavailable.") from exc

    return FileResponse(
        path,
        media_type=evidence.content_type,
        filename=f"evidence-{evidence.id}{path.suffix}",
        content_disposition_type="inline",
        headers={
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
        },
    )


@app.post("/officer/grievances/{grievance_id}/evidence")
async def upload_officer_evidence(
    grievance_id: str,
    request: Request,
    principal: AuthenticatedPrincipal = Depends(
        require_roles(AuthRole.ADMIN, AuthRole.DEPARTMENT_OFFICER)
    ),
    db: Session = Depends(get_db),
):
    """Attach officer evidence (e.g. "after" photos) or an officer note.

    Extension 01 Phase 5: supports before_after pairing and officer_note
    evidence modes defined by the active versioned policy snapshot. Photos
    go through the same size/type/content validation as citizen uploads and
    are never sent to any AI model.
    """
    grievance = get_authorized_grievance(db, grievance_id, principal)
    if grievance.status == "Resolved":
        raise HTTPException(
            status_code=409,
            detail="Evidence cannot be added to a resolved grievance.",
        )

    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "multipart/form-data":
        raise HTTPException(
            status_code=415,
            detail="Use multipart/form-data to upload evidence.",
        )

    async with request.form(
        max_files=MAX_EVIDENCE_FILES + 1,
        max_fields=10,
        max_part_size=64 * 1024,
    ) as form:
        role_value = form.get("evidence_role")
        evidence_role = (
            role_value.strip().lower()
            if isinstance(role_value, str) and role_value.strip()
            else "general"
        )
        if evidence_role not in VALID_EVIDENCE_ROLES:
            raise HTTPException(
                status_code=422,
                detail="evidence_role must be one of: before, after, general.",
            )
        note_value = form.get("officer_note")
        officer_note = (
            note_value.strip()
            if isinstance(note_value, str) and note_value.strip()
            else None
        )
        if officer_note is not None and len(officer_note) > 2000:
            raise HTTPException(
                status_code=422,
                detail="officer_note must be 2000 characters or fewer.",
            )
        photo_values = form.getlist("photos")
        uploads = [value for value in photo_values if isinstance(value, UploadFile)]
        if len(uploads) != len(photo_values):
            raise HTTPException(status_code=422, detail="Photo fields must contain image files.")
        if not uploads and officer_note is None:
            raise HTTPException(
                status_code=422,
                detail="Provide at least one photo or an officer note.",
            )
        prepared_evidence = await prepare_evidence_uploads(uploads)

    stored_evidence = store_prepared_evidence(prepared_evidence)
    try:
        evidence_ids = []
        for item in stored_evidence:
            evidence_id = uuid4().hex
            db.add(
                models.GrievanceEvidence(
                    id=evidence_id,
                    grievance_id=grievance.grievance_id,
                    storage_name=item.storage_name,
                    content_type=item.content_type,
                    file_size=item.file_size,
                    sha256=item.sha256,
                    evidence_role=evidence_role if uploads else None,
                    capture_metadata=item.capture_metadata or None,
                )
            )
            evidence_ids.append(evidence_id)
        if stored_evidence:
            db.add(
                models.AuditLog(
                    action="GRIEVANCE_EVIDENCE_UPLOADED",
                    entity_type="grievance",
                    entity_id=grievance.grievance_id,
                    performed_by=principal.username,
                    details=(
                        f"Officer evidence attached; count={len(stored_evidence)}; "
                        f"role={evidence_role}."
                    ),
                )
            )
        if officer_note is not None:
            grievance.officer_note = officer_note
            db.add(
                models.AuditLog(
                    action="OFFICER_NOTE_RECORDED",
                    entity_type="grievance",
                    entity_id=grievance.grievance_id,
                    performed_by=principal.username,
                    details="Officer note recorded for policy evidence requirements.",
                )
            )
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        remove_stored_evidence(stored_evidence)
        logger.exception("Officer evidence upload failed")
        raise HTTPException(status_code=500, detail="Unable to store evidence.")

    return {
        "grievance_id": grievance.grievance_id,
        "evidence_ids": evidence_ids,
        "evidence_role": evidence_role if uploads else None,
        "officer_note_recorded": officer_note is not None,
        "uploaded_count": len(stored_evidence),
    }


# Officer Updates Complaint Status
@app.patch("/officer/grievances/{grievance_id}/status")
def update_grievance_status(
    grievance_id: str,
    update: GrievanceStatusUpdate,
    principal: AuthenticatedPrincipal = Depends(
        require_roles(AuthRole.ADMIN, AuthRole.DEPARTMENT_OFFICER)
    ),
    db: Session = Depends(get_db),
):
    grievance = get_authorized_grievance(db, grievance_id, principal)

    if update.new_status == "Resolved" and (
        grievance.sensitive is not False
        or grievance.identity_hiding_required is not False
        or grievance.requires_human_review
    ):
        raise HTTPException(
            status_code=403,
            detail=(
                "Resolution is blocked for sensitive, identity-hidden, or human-review-required "
                "grievances through this status endpoint. Authorized human review and a secure "
                "resolution workflow with officer authentication are required."
            ),
        )

    if update.new_status == "Resolved":
        # Extension 01 Phase 5: active policy evidence_mode may require
        # before/after photo pairs or an officer note. Missing evidence must
        # never silently resolve a grievance.
        evidence_blockers = resolution_evidence_blockers(db, grievance)
        verification_blockers = evidence_verification_resolution_blockers(db, grievance)
        if evidence_blockers or verification_blockers:
            detail = {
                "message": (
                    "Policy or field-verification evidence requirements are not met; "
                    "resolution is blocked."
                ),
                "evidence_blockers": evidence_blockers,
            }
            if verification_blockers:
                detail["verification_blockers"] = verification_blockers
            raise HTTPException(status_code=409, detail=detail)

        # Extension 03: main grievance must remain open while any required task
        # is incomplete or blocked. Completing one task must never resolve the
        # entire grievance; all tasks must be COMPLETED first.
        if grievance.task_mode == "MULTI_TASK":
            from task_dependencies import check_all_tasks_completed
            if not check_all_tasks_completed(db, grievance.grievance_id):
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "Resolution blocked: not all department tasks for this grievance "
                        "are completed. All tasks must be COMPLETED before the grievance "
                        "can be resolved."
                    ),
                )

    old_status = grievance.status

    allowed = ALLOWED_TRANSITIONS.get(old_status, set())

    if update.new_status not in allowed:

        raise HTTPException(
            status_code=400,
            detail=f"Cannot change status from {old_status} to {update.new_status}"
        )

    status_trace_run = None
    try:
        with workflow_trace(
            workflow_type="human_status_update",
            trace_name="JanSetu AI Human Status Update",
            grievance_id=grievance.grievance_id,
            parent_trace_context=parent_grievance_trace_context(
                db, models, grievance.grievance_id
            ),
        ) as status_trace_run:
            with observation(
                "Human Review Decision",
                as_type="tool",
                metadata={
                    "actor": f"HUMAN:{principal.role.value}",
                    "tool_name": "update_grievance_status",
                    "decision_status": update.new_status,
                },
            ) as status_obs:
                grievance.status = update.new_status

                db.add(models.StatusHistory(
                    grievance_pk=grievance.id,
                    old_status=old_status,
                    new_status=update.new_status,
                    changed_by=principal.username,
                    note=update.note
                ))

                status_audit = models.AuditLog(
                    action="STATUS_UPDATED",
                    entity_type="grievance",
                    entity_id=grievance.grievance_id,
                    performed_by=principal.username,
                    details=f"Status changed from {old_status} to {update.new_status}. {update.note or ''}"
                )
                db.add(status_audit)

                _refresh_sla_monitoring(db, grievance)
                db.flush()
                status_obs.update(
                    metadata={
                        "actor": f"HUMAN:{principal.role.value}",
                        "tool_status": "SUCCESS",
                        "decision_status": update.new_status,
                        "sla_state": grievance.sla_status,
                        "audit_event_reference": [str(status_audit.id)],
                    }
                )
                db.commit()

                db.refresh(grievance)

        if status_trace_run.trace_id:
            try:
                persist_and_flush_trace_run(db, models, status_trace_run)
            except Exception as exc:
                db.rollback()
                logger.warning(
                    "Could not persist status update trace reference (%s).",
                    type(exc).__name__,
                )

        return {
            "message": "Complaint status updated successfully",
            "grievance_id": grievance.grievance_id,
            "old_status": old_status,
            "current_status": grievance.status
        }

    except SQLAlchemyError:

        db.rollback()
        _persist_error_trace_reference(db, status_trace_run)

        logger.exception("Status update failed")

        raise HTTPException(
            status_code=500,
            detail="Unable to update complaint status"
        )


# Citizen Complaint Tracking
@app.get(
    "/track/{grievance_id}",
    response_model=CitizenTrackingResponse,
    dependencies=[Depends(rate_limit_dependency("tracking"))],
)
def track_grievance(
    grievance_id: str,
    tracking_credential: str | None = Header(
        default=None,
        alias="X-Citizen-Tracking-Credential",
    ),
    db: Session = Depends(get_db)
):

    grievance = db.query(models.Grievance).filter(
        models.Grievance.grievance_id == grievance_id
    ).first()

    if not grievance:

        raise HTTPException(
            status_code=404,
            detail="Tracking authorization failed."
        )

    if grievance.tracking_credential_hash is None or not verify_tracking_credential(
        grievance.tracking_credential_hash, tracking_credential
    ):
        raise HTTPException(
            status_code=404,
            detail="Tracking authorization failed.",
        )

    history = (
        db.query(models.StatusHistory)
        .filter(
            models.StatusHistory.grievance_pk == grievance.id
        )
        .order_by(models.StatusHistory.changed_at.asc())
        .all()
    )

    return {
        "grievance_id": grievance.grievance_id,
        "current_status": grievance.status,
        "created_at": grievance.created_at,
        "timeline": [
            {
                "old_status": item.old_status,
                "new_status": item.new_status,
                "changed_at": item.changed_at,
            }
            for item in history
        ]
    }


def _tracking_credential_reissue_enabled() -> bool:
    try:
        return (
            os.getenv("JANSETU_EXECUTION_MODE", "").strip().upper() == LOCAL_TEST_MODE
            and execution_mode() == LOCAL_TEST_MODE
            and os.getenv("JANSETU_DEMO_MODE", "").strip().lower() == "true"
        )
    except RuntimeError:
        return False


def _reason_contains_tracking_secret(
    reason: str,
    *,
    previous_hash: str | None,
    new_credential: str,
    new_hash: str,
) -> bool:
    normalized_reason = reason.casefold()
    if any(
        secret and secret.casefold() in normalized_reason
        for secret in (previous_hash, new_credential, new_hash)
    ):
        return True

    possible_credentials = re.findall(r"[A-Za-z0-9_-]{40,128}", reason)
    return any(
        verify_tracking_credential(previous_hash, candidate)
        for candidate in possible_credentials
    )


@app.post(
    "/admin/grievances/{grievance_id}/tracking-credential/reissue",
    response_model=TrackingCredentialReissueResponse,
    include_in_schema=_tracking_credential_reissue_enabled(),
)
def reissue_tracking_credential(
    grievance_id: str,
    request: TrackingCredentialReissueRequest,
    response: Response,
    principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
):
    if not _tracking_credential_reissue_enabled():
        raise HTTPException(status_code=404, detail="Not found.")

    normalized_grievance_id = grievance_id.strip()
    if not normalized_grievance_id:
        raise HTTPException(status_code=404, detail="Grievance not found.")

    grievance = (
        db.query(models.Grievance)
        .filter(models.Grievance.grievance_id == normalized_grievance_id)
        .with_for_update()
        .first()
    )
    if grievance is None:
        raise HTTPException(status_code=404, detail="Grievance not found.")

    credential = generate_tracking_credential()
    credential_hash = hash_tracking_credential(credential)
    if _reason_contains_tracking_secret(
        request.reason,
        previous_hash=grievance.tracking_credential_hash,
        new_credential=credential,
        new_hash=credential_hash,
    ):
        raise HTTPException(
            status_code=422,
            detail="The reissue reason must not contain tracking credential data.",
        )

    grievance.tracking_credential_hash = credential_hash
    db.add(
        models.AuditLog(
            action="TRACKING_CREDENTIAL_REISSUED",
            entity_type="grievance",
            entity_id=normalized_grievance_id,
            performed_by=principal.username,
            details=json.dumps({"reason": request.reason}, separators=(",", ":")),
            status="SUCCESS",
        )
    )
    try:
        db.commit()
    except SQLAlchemyError as exc:
        db.rollback()
        logger.error(
            "Tracking credential reissue failed (%s).",
            type(exc).__name__,
        )
        raise HTTPException(
            status_code=503,
            detail="Tracking credential reissue could not be completed.",
        ) from exc

    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return TrackingCredentialReissueResponse(
        grievance_id=normalized_grievance_id,
        tracking_credential=credential,
    )


# Citizen Reopens Complaint
@app.post(
    "/grievances/{grievance_id}/reopen",
    dependencies=[Depends(rate_limit_dependency("grievance_reopen"))],
)
def reopen_grievance(
    grievance_id: str,
    request: GrievanceReopenRequest,
    principal: AuthenticatedPrincipal | None = Depends(get_optional_principal),
    db: Session = Depends(get_db),
    tracking_credential: str | None = Header(
        default=None,
        alias="X-Citizen-Tracking-Credential",
    ),
):
    if principal is not None and principal.role in {
        AuthRole.ADMIN,
        AuthRole.DEPARTMENT_OFFICER,
    }:
        grievance = get_authorized_grievance(db, grievance_id, principal)
        actor = principal.username
    elif principal is not None and principal.role is AuthRole.COLLECTOR:
        raise HTTPException(status_code=403, detail="Insufficient permissions.")
    else:
        grievance = (
            db.query(models.Grievance)
            .filter(models.Grievance.grievance_id == grievance_id)
            .first()
        )
        if grievance is None or not verify_tracking_credential(
            grievance.tracking_credential_hash,
            tracking_credential,
        ):
            raise HTTPException(
                status_code=404,
                detail="Tracking authorization failed.",
            )
        actor = "Citizen"

    auto_resolution_evidence = (
        db.query(models.AutoResolutionEvidence)
        .filter(
            models.AutoResolutionEvidence.grievance_id == grievance_id,
            models.AutoResolutionEvidence.classification == "SIMULATED_DEMO",
            models.AutoResolutionEvidence.actor == "AI_SYSTEM",
        )
        .first()
    )
    latest_resolution = (
        db.query(models.StatusHistory)
        .filter(
            models.StatusHistory.grievance_pk == grievance.id,
            models.StatusHistory.new_status == "Resolved",
        )
        .order_by(models.StatusHistory.id.desc())
        .first()
    )
    ai_resolution_is_current = (
        auto_resolution_evidence is not None
        and (latest_resolution is None or latest_resolution.changed_by == "AI_SYSTEM")
    )
    if ai_resolution_is_current:
        if not verify_tracking_credential(
            grievance.tracking_credential_hash,
            tracking_credential,
        ):
            raise HTTPException(
                status_code=404,
                detail="Tracking authorization failed.",
            )
        actor = "Citizen"

    if grievance.status != "Resolved":

        raise HTTPException(
            status_code=400,
            detail="Only resolved complaints can be reopened"
        )

    try:

        old_status = grievance.status

        grievance.status = "Reopened"
        grievance.reopen_count = (grievance.reopen_count or 0) + 1
        if ai_resolution_is_current:
            grievance.requires_human_review = True
            grievance.review_reason = (
                "Citizen disputed a SIMULATED_DEMO AI resolution; "
                "human review is required."
            )

        db.add(models.StatusHistory(
            grievance_pk=grievance.id,
            old_status=old_status,
            new_status="Reopened",
            changed_by=actor,
            note=(
                f"SIMULATED_DEMO AI resolution disputed: {request.reason}"
                if ai_resolution_is_current
                else request.reason
            ),
        ))

        db.add(models.AuditLog(
            action=(
                "AI_RESOLUTION_DISPUTED"
                if ai_resolution_is_current
                else "GRIEVANCE_REOPENED"
            ),
            entity_type="grievance",
            entity_id=grievance.grievance_id,
            performed_by=actor,
            details=(
                f"classification=SIMULATED_DEMO; reason={request.reason}; "
                f"reopen_count={grievance.reopen_count}"
                if ai_resolution_is_current
                else f"{request.reason}; reopen_count={grievance.reopen_count}"
            ),
        ))

        _refresh_sla_monitoring(db, grievance)
        db.commit()

        db.refresh(grievance)

        return {
            "message": "Reopen request submitted successfully",
            "grievance_id": grievance.grievance_id,
            "current_status": grievance.status
        }

    except SQLAlchemyError:

        db.rollback()

        logger.exception("Reopen request failed")

        raise HTTPException(
            status_code=500,
            detail="Unable to reopen complaint"
        )


# Admin Audit Logs
@app.get("/admin/audit-logs/{grievance_id}")
def get_audit_logs(
    grievance_id: str,
    _principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db)
):

    logs = (
        db.query(models.AuditLog)
        .filter(
            models.AuditLog.entity_id == grievance_id
        )
        .order_by(models.AuditLog.created_at.asc())
        .all()
    )

    return logs