import json
from datetime import datetime
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class GrievanceCreate(BaseModel):

    complaint_text: str = Field(
        min_length=10,
        max_length=5000,
    )

    problem: str | None = Field(
        default=None,
        max_length=2000,
    )

    location: str | None = Field(
        default=None,
        max_length=300,
    )

    landmark: str | None = Field(
        default=None,
        max_length=300,
    )

    citizen_category: str | None = Field(
        default=None,
        max_length=120,
    )

    # Optional tentative hint from AI Intake Agent; never trusted for official routing directly
    suggested_category: str | None = Field(
        default=None,
        max_length=120,
    )

    is_sensitive: bool = False

    policy_evidence_text: str | None = Field(
        default=None,
        max_length=2000,
        description=(
            "Optional English-normalized problem restatement from AI intake, used "
            "only as supplementary classification evidence. The original complaint "
            "text is always preserved and evaluated alongside it."
        ),
    )

    intake_session_id: str | None = Field(
        default=None,
        max_length=100,
    )

    reported_severity: int | None = Field(
        default=None,
        ge=1,
        le=4,
        description="Citizen-reported severity level under the proposed advisory rubric.",
    )
    reported_urgency: int | None = Field(
        default=None,
        ge=1,
        le=4,
        description="Citizen-reported urgency level under the proposed advisory rubric.",
    )
    reported_affected_population: int | None = Field(
        default=None,
        ge=1,
        le=4,
        description=(
            "Explicitly reported affected-population scope; never inferred from complaint volume."
        ),
    )

    answers_json: dict[str, Any] | None = Field(
        default=None,
        description=(
            "Structured citizen answers to the active policy snapshot's dynamic "
            "intake fields. Validated server-side against the active versioned "
            "policy; never used for department or SLA decisions."
        ),
    )

    @field_validator("answers_json", mode="before")
    @classmethod
    def _parse_answers_json(cls, value: Any) -> Any:
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return None
            try:
                return json.loads(text)
            except ValueError as exc:
                raise ValueError("answers_json must be a valid JSON object.") from exc
        return value

    @field_validator("answers_json")
    @classmethod
    def _answers_json_must_be_object(cls, value: Any) -> Any:
        if value is not None and not isinstance(value, dict):
            raise ValueError("answers_json must be a JSON object.")
        return value


class GrievanceConfirmationRequest(BaseModel):
    submission: GrievanceCreate
    draft_version: str | None = Field(default=None, min_length=64, max_length=64)


class GrievanceConfirmationResponse(BaseModel):
    intake_session_id: str
    confirmation_token: str
    expires_at: datetime


class GrievanceRegistrationResponse(BaseModel):
    grievance_id: str
    category: str
    department: str | None = None
    status: str
    created_at: datetime
    tracking_credential: str


class CitizenTrackingTimelineEntry(BaseModel):
    old_status: str | None = None
    new_status: str
    changed_at: datetime


class CitizenTrackingResponse(BaseModel):
    grievance_id: str
    current_status: str
    created_at: datetime
    timeline: list[CitizenTrackingTimelineEntry]


class TrackingCredentialReissueRequest(BaseModel):
    reason: str = Field(min_length=5, max_length=1000)

    @field_validator("reason")
    @classmethod
    def _require_nonblank_reissue_reason(cls, value: str) -> str:
        normalized = value.strip()
        if len(normalized) < 5:
            raise ValueError("A reissue reason of at least five characters is required.")
        return normalized


class TrackingCredentialReissueResponse(BaseModel):
    grievance_id: str
    tracking_credential: str


class PriorityFactorAssessment(BaseModel):
    value: int | None = Field(default=None, ge=1, le=4)
    label: str
    reason: str
    source: Literal["CITIZEN_REPORTED", "NOT_PROVIDED"]


class PriorityAssessment(BaseModel):
    rubric_name: str
    rubric_version: str
    assessment_status: Literal["COMPLETE", "INCOMPLETE"]
    total_score: int | None = Field(default=None, ge=3, le=12)
    priority_band: Literal["ROUTINE", "ELEVATED", "HIGH", "CRITICAL"] | None = None
    calculation_method: str
    advisory_only: bool = True
    notice: str
    severity: PriorityFactorAssessment
    urgency: PriorityFactorAssessment
    affected_population: PriorityFactorAssessment


class AIIntakeAssessment(BaseModel):
    complaint_summary: str | None = None
    sentiment: Literal["POSITIVE", "NEUTRAL", "NEGATIVE", "UNKNOWN"]
    ai_suggested_category: str | None = None
    category_confidence_estimate: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description=(
            "Uncalibrated AI estimate for the suggested category; not a calibrated probability."
        ),
    )

    @model_validator(mode="after")
    def _confidence_requires_category(self) -> "AIIntakeAssessment":
        if self.category_confidence_estimate is not None and not self.ai_suggested_category:
            raise ValueError("Category confidence requires an AI-suggested category.")
        return self


class GrievanceResponse(BaseModel):

    model_config = ConfigDict(from_attributes=True)

    grievance_id: str
    complaint_text: str
    location: str | None
    landmark: str | None = None
    citizen_category: str | None = None
    category: str
    subcategory: str | None = None
    department: str
    status: str
    sensitive: bool | None
    policy_status: str | None = None
    category_id: str | None = None
    department_id: str | None = None
    sla_days: int | None = None
    due_at: datetime | None = None
    identity_hiding_required: bool | None = None
    requires_human_review: bool = False
    review_reason: str | None = None
    policy_evidence: list[str] | None = None
    policy_decided_at: datetime | None = None
    priority_assessment: PriorityAssessment | None = None
    assigned_officer: str | None = None
    officer_assignment_status: str | None = None
    case_memory_status: str | None = None
    duplicate_detection_status: str | None = None
    sla_status: str | None = None
    routing_classification: str | None = None
    evaluation_jurisdiction: list[str] | None = None
    sla_label: str | None = None
    answers_json: dict[str, Any] | None = None
    reopen_count: int = 0
    escalation_tier: str | None = None
    created_at: object


class OfficerStatusHistoryEntry(BaseModel):
    old_status: str | None = None
    new_status: str
    changed_by: str
    note: str | None = None
    changed_at: datetime


class OfficerGrievanceResponse(BaseModel):
    grievance_id: str
    complaint_text: str
    location: str | None = None
    category: str
    subcategory: str | None = None
    status: str
    policy_status: str
    category_id: str
    department_id: str
    department: str
    assigned_officer: str | None = None
    officer_assignment_status: str | None = None
    duplicate_detection_status: str | None = None
    sla_days: int | None = None
    due_at: datetime | None = None
    sla_status: str | None = None
    routing_classification: str | None = None
    evaluation_jurisdiction: list[str] | None = None
    sla_label: str | None = None
    reopen_count: int = 0
    escalation_tier: str | None = None
    created_at: datetime


class GrievanceDetailResponse(GrievanceResponse):
    ai_intake_assessment: AIIntakeAssessment | None = None


class OfficerAIIntakeAssessment(BaseModel):
    complaint_summary: str | None = None
    sentiment: Literal["POSITIVE", "NEUTRAL", "NEGATIVE", "UNKNOWN"]
    category_confidence_estimate: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description=(
            "Uncalibrated AI estimate for the suggested category; not a calibrated probability."
        ),
    )


class OfficerGrievanceDetailResponse(OfficerGrievanceResponse):
    ai_intake_assessment: OfficerAIIntakeAssessment | None = None
    policy_evidence: list[str] | None = None
    status_history: list[OfficerStatusHistoryEntry] = Field(default_factory=list)


class CollectorReviewSummary(BaseModel):
    grievance_id: str
    category: str
    department: str
    status: str
    sensitive: bool | None = None
    identity_hiding_required: bool | None = None
    policy_status: str | None = None
    requires_human_review: bool
    created_at: datetime


class GrievanceStatusUpdate(BaseModel):

    new_status: Literal[
        "Assigned",
        "In Progress",
        "Resolved",
        "Under Review",
    ]

    note: str | None = None


class HumanReviewCompletionRequest(BaseModel):
    note: str = Field(min_length=1, max_length=1000)

    @field_validator("note")
    @classmethod
    def _require_nonblank_note(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("A review completion note is required.")
        return normalized


class HumanReviewCompletionResponse(BaseModel):
    grievance_id: str
    review_state: Literal["COMPLETED"]
    requires_human_review: Literal[False] = False
    status: str


class GrievanceReopenRequest(BaseModel):

    reason: str = Field(
        min_length=5,
        max_length=1000,
    )


# Extension 03: Task-related schemas
class DepartmentTaskResponse(BaseModel):
    task_id: str
    grievance_id: str
    department_id: str | None
    department_name: str | None
    category_id: str | None
    category_name: str | None
    status: str
    assigned_officer: str | None
    officer_assignment_status: str | None
    deadline: datetime | None
    created_at: datetime
    completed_at: datetime | None
    dependency_key: str | None
    prerequisite_task_ids: list[str] = Field(default_factory=list)
    hand_off_count: int
    is_primary: bool


class TaskHandoffRequest(BaseModel):
    to_department_id: str = Field(min_length=1, max_length=50)
    to_department_name: str = Field(min_length=1, max_length=120)
    reason: str = Field(min_length=5, max_length=1000)


class TaskHandoffResponse(BaseModel):
    success: bool
    message: str
    hand_off_count: int | None = None
    new_task_id: str | None = None
    coordination_task_id: str | None = None


class TaskStatusUpdateRequest(BaseModel):
    new_status: str = Field(min_length=1, max_length=50)
    note: str | None = Field(default=None, max_length=1000)


class TaskListResponse(BaseModel):
    tasks: list[DepartmentTaskResponse]
    total_count: int
    grievance_task_mode: str


class TaskHandoffHistoryEntry(BaseModel):
    from_department_id: str | None
    from_department_name: str | None
    to_department_id: str | None
    to_department_name: str | None
    hand_off_reason: str | None
    performed_by: str
    hand_offed_at: datetime


class DepartmentTaskDetailResponse(DepartmentTaskResponse):
    handoff_history: list[TaskHandoffHistoryEntry] = Field(default_factory=list)
