"""Extension 04: API schemas for evidence field verification."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

VerificationOutcome = Literal[
    "PLAUSIBLE",
    "SUSPICIOUS",
    "UNCERTAIN",
    "NEEDS_MORE_EVIDENCE",
]


class EvidenceVerificationRequest(BaseModel):
    """Optionally pin a specific before/after pair; otherwise latest roles are used."""

    before_evidence_id: str | None = Field(default=None, min_length=1, max_length=32)
    after_evidence_id: str | None = Field(default=None, min_length=1, max_length=32)

    @field_validator("before_evidence_id", "after_evidence_id")
    @classmethod
    def _trim_optional_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("Evidence IDs cannot be blank.")
        return normalized


class EvidenceVerificationResponse(BaseModel):
    """Private, minimized verification result for authorized staff only."""

    verification_id: int
    grievance_id: str
    before_evidence_id: str | None = None
    after_evidence_id: str | None = None
    outcome: VerificationOutcome
    reasons: list[str] = Field(default_factory=list)
    message: str
    human_review_required: bool
    signals: dict[str, Any] = Field(default_factory=dict)
    evaluated_by: str
    created_at: datetime
    advisory_only: bool = True
    disclaimer: str = (
        "Advisory evidence verification only. AI does not declare a repair genuine "
        "or fraudulent and never changes grievance status. Human review remains final."
    )
