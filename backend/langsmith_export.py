"""Synthetic-only LangSmith trace exporter.

Exports the already-sanitized observation records produced by
``observability.workflow_trace`` / ``observability.observation`` for the
synthetic demo workflow to a registered LangSmith agent address.

Privacy contract:
- Only ``synthetic=True`` runs with ``workflow_type="synthetic_demo"`` are
  eligible; every other workflow returns ``SKIPPED`` without touching the
  network.
- Inputs/outputs/metadata are built exclusively from the persisted local
  observation records, which have already passed ``_safe_metadata`` /
  ``redact_pii``. No workflow state, complaint text, citizen identity,
  prompts, ORM objects or DB sessions are ever serialized.
- ``LANGSMITH_TRACING`` must remain unset/false; if it is ever enabled this
  exporter disables itself so global auto-tracing cannot be combined with
  explicit export.
- All failures are swallowed and reported as a status string; export can
  never break the demo workflow.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from observability import _SAFE_METADATA_KEYS, redact_pii

logger = logging.getLogger("dragon_breath.langsmith_export")

_SYNTHETIC_WORKFLOW_TYPE = "synthetic_demo"
_MAX_STRING = 256

# Only keys already approved by the Langfuse safe-metadata allowlist (plus a
# small set of structural fields) may ever leave the process for LangSmith.
_EXPORTABLE_KEYS = frozenset(_SAFE_METADATA_KEYS) | {
    "observation",
    "sequence",
    "duration_ms",
    "synthetic",
    "workflow_type",
    "model_name",
    "workflow_execution_id",
    "environment",
    "jansetu",
    "synthetic_demo",
    "sequence",
    "metadata",
}

_OBSERVATION_RUN_TYPES = {
    "chain": "chain",
    "span": "chain",
    "generation": "llm",
    "llm": "llm",
    "tool": "tool",
    "retriever": "retriever",
    "event": "event",
}


def _env_flag(name: str) -> bool:
    return os.getenv(name, "").strip().lower() == "true"


def is_langsmith_export_configured() -> bool:
    """True only when an API key exists and global auto-tracing is off."""
    if _env_flag("LANGSMITH_TRACING"):
        logger.warning(
            "LANGSMITH_TRACING is enabled; synthetic LangSmith export disabled."
        )
        return False
    return bool(os.getenv("LANGSMITH_API_KEY", "").strip())


def _clean_value(value: Any, *, depth: int = 0) -> Any:
    """Defense-in-depth sanitizer: scalars only, strings redacted/capped."""
    if depth > 4:
        return None
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value
    if isinstance(value, str):
        return redact_pii(value)[:_MAX_STRING]
    if isinstance(value, dict):
        return {
            str(k)[:64]: _clean_value(v, depth=depth + 1)
            for k, v in list(value.items())[:50]
            if k in _EXPORTABLE_KEYS
        }
    if isinstance(value, (list, tuple)):
        return [_clean_value(v, depth=depth + 1) for v in list(value)[:50]]
    return None


def _clean_metadata(metadata: Any) -> dict[str, Any]:
    if not isinstance(metadata, dict):
        return {}
    filtered = {
        key: value for key, value in metadata.items() if key in _EXPORTABLE_KEYS
    }
    cleaned = _clean_value(filtered)
    return cleaned if isinstance(cleaned, dict) else {}


def _parse_ts(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _dotted_segment(start_time: datetime | None, run_id: str) -> str:
    """One dotted_order segment: UTC timestamp + run UUID.

    Mirrors ``langsmith.run_trees._create_current_dotted_order`` so the SDK
    selects the tracing multipart ingestion path (``/runs/multipart``),
    which is the only ingestion API scoped to ``lsv2_tr_`` tracing keys.
    """
    stamp = (start_time or datetime.now(timezone.utc)).strftime(
        "%Y%m%dT%H%M%S%fZ"
    )
    return f"{stamp}{run_id}"


def _agent_address() -> dict[str, str] | None:
    agent_id = os.getenv("LANGSMITH_AGENT_ID", "").strip()
    environment = os.getenv("LANGSMITH_AGENT_ENVIRONMENT", "").strip()
    if not agent_id or not environment:
        return None
    try:
        from langsmith.address import agent_address

        return agent_address(agent_id, environment)
    except Exception as exc:
        logger.warning(
            "Invalid LangSmith agent address config (%s).", type(exc).__name__
        )
        return None


def export_synthetic_trace(trace_run: Any) -> str:
    """Export one sanitized synthetic workflow trace to LangSmith.

    Returns a status string: ``DISABLED``, ``SKIPPED``, ``EXPORTED`` or
    ``FAILED``. Never raises.
    """
    try:
        if getattr(trace_run, "synthetic", False) is not True:
            return "SKIPPED"
        if getattr(trace_run, "workflow_type", None) != _SYNTHETIC_WORKFLOW_TYPE:
            return "SKIPPED"
        if not is_langsmith_export_configured():
            return "DISABLED"

        from langsmith import Client

        client = Client(
            api_key=os.environ["LANGSMITH_API_KEY"],
            api_url=os.getenv("LANGSMITH_ENDPOINT") or None,
        )
        address = _agent_address()

        observations = list(getattr(trace_run, "observations", None) or [])
        if not observations:
            return "SKIPPED"

        root_record = observations[0]
        child_records = observations[1:]

        root_run_id = str(uuid4())
        trace_started = _parse_ts(root_record.get("started_at")) or datetime.now(
            timezone.utc
        )
        trace_ended = _parse_ts(root_record.get("ended_at"))
        root_dotted_order = _dotted_segment(trace_started, root_run_id)

        root_inputs = _clean_metadata(
            {
                "workflow_type": _SYNTHETIC_WORKFLOW_TYPE,
                "synthetic": True,
                "model_name": getattr(trace_run, "model_name", None),
            }
        )
        root_outputs = _clean_metadata(
            {
                "workflow_status": getattr(trace_run, "status", None),
                "duration_ms": getattr(trace_run, "duration_ms", None),
            }
        )
        root_extra = _clean_metadata(
            {
                "metadata": {
                    "workflow_type": _SYNTHETIC_WORKFLOW_TYPE,
                    "workflow_execution_id": getattr(
                        trace_run, "workflow_execution_id", None
                    ),
                    "synthetic": True,
                    "grievance_id": getattr(trace_run, "grievance_id", None),
                    "session_id": getattr(trace_run, "session_id", None),
                    "environment": os.getenv(
                        "LANGSMITH_AGENT_ENVIRONMENT", "local"
                    ),
                },
                "jansetu": {"synthetic_demo": True},
            }
        )

        run_kwargs: dict[str, Any] = {}
        if address is not None:
            run_kwargs["address"] = address

        client.create_run(
            id=root_run_id,
            name=str(root_record.get("name") or "JanSetu AI Synthetic Workflow"),
            run_type="chain",
            inputs=root_inputs,
            outputs=root_outputs,
            start_time=trace_started,
            end_time=trace_ended,
            trace_id=root_run_id,
            parent_run_id=None,
            dotted_order=root_dotted_order,
            extra=root_extra,
            tags=["jansetu-ai", "synthetic_demo"],
            error=(
                str(getattr(trace_run, "error_type", None) or "")[:80] or None
            ),
            **run_kwargs,
        )

        for index, record in enumerate(child_records):
            if not isinstance(record, dict):
                continue
            run_id = str(uuid4())
            started = _parse_ts(record.get("started_at"))
            ended = _parse_ts(record.get("ended_at"))
            as_type = str(record.get("as_type") or "span")
            run_type = _OBSERVATION_RUN_TYPES.get(as_type, "chain")
            outputs = _clean_metadata(record.get("output") or {})
            child_inputs = _clean_metadata(
                {"observation": str(record.get("name") or "")[:120]}
            )
            child_extra = _clean_metadata(
                {
                    "metadata": record.get("metadata") or {},
                    "jansetu": {
                        "synthetic_demo": True,
                        "sequence": index,
                        "duration_ms": record.get("duration_ms"),
                        "status": record.get("status"),
                    },
                }
            )
            error_value = record.get("error_type") or record.get("error_code")
            client.create_run(
                id=run_id,
                name=str(record.get("name") or f"observation-{index}")[:200],
                run_type=run_type,
                inputs=child_inputs,
                outputs=outputs,
                start_time=started,
                end_time=ended,
                trace_id=root_run_id,
                parent_run_id=root_run_id,
                dotted_order=(
                    f"{root_dotted_order}."
                    f"{_dotted_segment(started, run_id)}"
                ),
                extra=child_extra,
                tags=["jansetu-ai", "synthetic_demo"],
                error=(
                    str(error_value)[:80] if error_value else None
                ),
                **run_kwargs,
            )

        client.flush()
        return "EXPORTED"
    except Exception as exc:
        logger.warning(
            "LangSmith synthetic export failed (%s).", type(exc).__name__
        )
        return "FAILED"
