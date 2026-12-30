from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


AI_SYSTEM_ACTOR = "AI_SYSTEM"


def build_ai_audit_record(
    *,
    action: str,
    entity_type: str,
    entity_id: str,
    model_identifier: str | None,
    timestamp: datetime | None = None,
    confidence: float | dict[str, Any] | None = None,
    structured_decision: dict[str, Any] | None = None,
    policy_evidence: list[str] | None = None,
    actual_action: str,
    human_review_reason: str | None = None,
) -> dict[str, Any]:
    """Build a public-safe structured audit payload without model chain-of-thought."""
    if confidence is not None:
        if isinstance(confidence, float) and not (0.0 <= confidence <= 1.0):
            raise ValueError("Confidence must be between zero and one.")

    payload: dict[str, Any] = {
        "model_identifier": model_identifier,
        "timestamp": (timestamp or datetime.now(timezone.utc)).isoformat(),
        "confidence": confidence,
        "structured_decision": structured_decision or {},
        "policy_evidence": list(policy_evidence or []),
        "actual_action": actual_action,
        "human_review_reason": human_review_reason,
    }
    return {
        "actor": AI_SYSTEM_ACTOR,
        "action": action,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "details": payload,
        "status": "SUCCESS",
    }
