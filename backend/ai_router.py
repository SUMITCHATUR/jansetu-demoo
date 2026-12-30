import logging
from pathlib import Path
import sys

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

import models
from database import get_db
from observability import observation, persist_and_flush_trace_run, workflow_trace

_AI_AGENTS_DIR = Path(__file__).resolve().parent.parent / "ai-agents"
if str(_AI_AGENTS_DIR) not in sys.path:
    sys.path.insert(0, str(_AI_AGENTS_DIR))

from intake_agent.gemini_client import (  # noqa: E402
    AIConfigurationError,
    AITimeoutError,
    AIUpstreamError,
)
from intake_agent.graph import IntakeAgentService, get_intake_service  # noqa: E402
from intake_agent.schemas import AIIntakeRequest, AIIntakeResponse  # noqa: E402
from intake_confirmation import begin_intake_revision, save_intake_draft  # noqa: E402
from policy_agent.importer import get_active_master_entries  # noqa: E402
from rate_limit import rate_limit_dependency  # noqa: E402


router = APIRouter(prefix="/ai", tags=["AI Intake Agent"])
logger = logging.getLogger("dragon_breath.ai_router")


@router.post(
    "/intake",
    response_model=AIIntakeResponse,
    dependencies=[Depends(rate_limit_dependency("ai_intake"))],
)
def ai_intake(
    request: AIIntakeRequest,
    service: IntakeAgentService = Depends(get_intake_service),
    db: Session = Depends(get_db),
) -> AIIntakeResponse:
    """
    Conversational multilingual intake endpoint powered by LangGraph + Gemini 3.8 Flash.
    Never registers a grievance directly; returns structured extraction and confirmation summary.
    """
    request.session_id = service.ensure_session_id(request.session_id)

    revision = begin_intake_revision(db, request.session_id)
    trace_run = None
    try:
        with workflow_trace(
            workflow_type="intake",
            trace_name="JanSetu AI Grievance Workflow",
            session_id=request.session_id,
            model_name=getattr(service, "_model_name", None),
        ) as trace_run:
            with observation(
                "Citizen Intake",
                metadata={
                    "workflow_type": "intake",
                    "session_id": trace_run.session_id,
                    "status": "STARTED",
                },
            ) as intake_observation:
                response = service.run(
                    request,
                    master_entries=get_active_master_entries(db, models),
                )
                if response.ready_for_confirmation and response.structured_draft is not None:
                    response.draft_version = save_intake_draft(
                        db,
                        response.session_id,
                        revision,
                        response.structured_draft.model_dump(mode="json"),
                    )
                    if response.draft_version is None:
                        raise HTTPException(
                            status_code=409,
                            detail="The intake draft changed while it was being prepared; request it again.",
                        )
                trace_run.model_name = response.model_used
                intake_observation.update(
                    metadata={
                        "model_name": response.model_used,
                        "language": response.detected_language,
                        "is_sensitive": response.is_sensitive,
                        "fields_present": len(
                            [
                                field
                                for field in (
                                    response.problem,
                                    response.location,
                                    response.duration,
                                )
                                if field
                            ]
                        ),
                        "status": (
                            "READY_FOR_CONFIRMATION"
                            if response.ready_for_confirmation
                            else "CLARIFICATION_REQUIRED"
                        ),
                        "ttft_ms": response.ttft_ms,
                        "total_latency_ms": response.total_ms,
                    }
                )
        if trace_run.trace_id:
            try:
                persist_and_flush_trace_run(db, models, trace_run)
            except Exception as exc:
                db.rollback()
                logger.warning(
                    "Could not persist intake observability reference (%s).",
                    type(exc).__name__,
                )
        return response
    except AIConfigurationError as exc:
        _persist_failed_trace(db, trace_run)
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except AITimeoutError as exc:
        _persist_failed_trace(db, trace_run)
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except AIUpstreamError as exc:
        _persist_failed_trace(db, trace_run)
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except Exception as exc:
        _persist_failed_trace(db, trace_run)
        logger.error("AI intake workflow failed (%s).", type(exc).__name__)
        raise


def _persist_failed_trace(db: Session, trace_run) -> None:
    if trace_run is None or not trace_run.trace_id:
        return
    try:
        db.rollback()
        persist_and_flush_trace_run(db, models, trace_run)
    except Exception as exc:
        db.rollback()
        logger.warning(
            "Could not persist failed intake trace reference (%s).",
            type(exc).__name__,
        )
