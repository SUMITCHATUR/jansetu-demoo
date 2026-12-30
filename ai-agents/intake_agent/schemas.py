from typing import Literal
from pydantic import BaseModel, Field


SupportedLanguage = Literal["English", "Hindi", "Marathi"]
SentimentLabel = Literal["POSITIVE", "NEUTRAL", "NEGATIVE", "UNKNOWN"]


class IntakeHistoryTurn(BaseModel):
    role: Literal["citizen", "assistant", "user", "model"]
    content: str = Field(min_length=1, max_length=5000)


class AIIntakeRequest(BaseModel):
    message: str = Field(min_length=1, max_length=5000)
    conversation_history: list[IntakeHistoryTurn] = Field(default_factory=list, max_length=30)
    session_id: str | None = Field(default=None, max_length=100)
    preferred_language: SupportedLanguage | None = None


class GeminiIntakeExtraction(BaseModel):
    """Structured JSON schema enforced directly on Gemini 3.8 Flash output."""

    detected_language: SupportedLanguage = Field(
        description="Primary language of the citizen's complaint: English, Hindi, or Marathi."
    )
    original_complaint: str = Field(
        description=(
            "Preserved original complaint wording from the citizen across the conversation, "
            "without erasing or inventing details."
        )
    )
    problem: str | None = Field(
        default=None,
        description="Clear concise summary of the civic problem described by the citizen, or null if unclear.",
    )
    duration: str | None = Field(
        default=None,
        description="How long the problem has persisted if explicitly mentioned by the citizen, otherwise null.",
    )
    location: str | None = Field(
        default=None,
        description=(
            "Area, street, landmark, ward, or village ONLY if explicitly provided by the citizen. "
            "Must be null if the citizen has not specified a location."
        ),
    )
    suggested_category: str | None = Field(
        default=None,
        description=(
            "Exact category_id or subcategory from the active Category Master options "
            "provided in the prompt. Return null if no specific active option is supported "
            "or if the category is ambiguous; never invent category labels."
        ),
    )
    sentiment: SentimentLabel = Field(
        default="UNKNOWN",
        description=(
            "The complaint's expressed emotional tone, not severity or urgency. "
            "Use UNKNOWN when no clear sentiment can be determined."
        ),
    )
    category_confidence_estimate: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description=(
            "Uncalibrated AI estimate for suggested_category, not a probability. "
            "Return null when the category is missing, ambiguous, unsupported, or uncertain."
        ),
    )
    policy_evidence_text: str | None = Field(
        default=None,
        max_length=2000,
        description=(
            "Optional concise English restatement of the concrete civic problem only, "
            "for downstream classification evidence. Never includes location, category "
            "names, or invented details."
        ),
    )
    is_sensitive: bool = Field(
        default=False,
        description=(
            "True if the complaint involves safety hazards, bribery/corruption, threats, violence, "
            "medical emergencies, harassment, or harm to vulnerable people."
        ),
    )
    sensitivity_reason: str | None = Field(
        default=None,
        description="Brief explanation if is_sensitive is true, otherwise null.",
    )
    missing_fields: list[str] = Field(
        default_factory=list,
        description="List of missing required fields such as 'problem' or 'location'.",
    )
    requires_clarification: bool = Field(
        description="True when problem or location is missing or too vague to register."
    )
    question: str | None = Field(
        default=None,
        description="Focused clarification question in the citizen's detected language if requires_clarification is true.",
    )
    assistant_response: str = Field(
        description=(
            "Polite, natural conversational response written strictly in the citizen's detected language "
            "(Marathi, Hindi, or English)."
        )
    )
    complaint_summary: str | None = Field(
        default=None,
        description=(
            "Complete structured summary for citizen confirmation when requires_clarification is false, "
            "otherwise null."
        ),
    )


class StructuredComplaintDraft(BaseModel):
    complaint_text: str = Field(min_length=10, max_length=5000)
    problem: str | None = Field(default=None, max_length=2000)
    location: str = Field(min_length=1, max_length=300)
    tentative_category: str | None = None
    duration: str | None = None
    is_sensitive: bool = False
    complaint_summary: str | None = None
    sentiment: SentimentLabel = "UNKNOWN"
    ai_suggested_category: str | None = None
    category_confidence_estimate: float | None = Field(default=None, ge=0.0, le=1.0)
    policy_evidence_text: str | None = Field(default=None, max_length=2000)


class AIIntakeResponse(BaseModel):
    session_id: str
    draft_version: str | None = None
    model_used: str
    ttft_ms: float | None = None
    total_ms: float | None = None
    original_complaint: str
    detected_language: SupportedLanguage
    problem: str | None = None
    duration: str | None = None
    location: str | None = None
    suggested_category: str | None = None
    category_status: str = "Tentative - Pending Category Master Verification"
    department_assigned: str | None = None
    is_sensitive: bool = False
    sensitivity_notice: str | None = None
    missing_fields: list[str] = Field(default_factory=list)
    requires_clarification: bool
    question: str | None = None
    assistant_response: str
    ready_for_confirmation: bool
    complaint_summary: str | None = None
    sentiment: SentimentLabel = "UNKNOWN"
    category_confidence_estimate: float | None = Field(default=None, ge=0.0, le=1.0)
    structured_draft: StructuredComplaintDraft | None = None
    injection_suspicion: str | None = Field(
        default=None,
        description=(
            "Deterministic prompt-injection screening severity for the citizen "
            "input (none/low/medium/high); None when no signals were found. "
            "Advisory only — never rejects or alters the grievance."
        ),
    )
