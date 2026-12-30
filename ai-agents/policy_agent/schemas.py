from datetime import datetime
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    field_validator,
    model_validator,
)


PolicyStatus = Literal[
    "APPROVED",
    "HUMAN_REVIEW_REQUIRED",
    "MASTER_DATA_UNAVAILABLE",
    "CATEGORY_NOT_FOUND",
    "JURISDICTION_UNVERIFIED",
]


class CategoryMasterRecordInput(BaseModel):
    category_id: str = Field(min_length=1, max_length=50)
    category: str = Field(min_length=1, max_length=120)
    subcategory: str | None = Field(default=None, max_length=120)
    department_id: str | None = Field(default=None, max_length=50)
    department: str = Field(min_length=1, max_length=120)
    jurisdiction: list[str] | None = None
    sla_days: int = Field(gt=0, le=365)
    sensitive: bool = False
    identity_hiding_required: bool = False
    auto_resolution_allowed: bool = False
    default_officer: str | None = Field(default=None, max_length=120)
    keywords: list[str] | None = None

    @field_validator("category_id", "category", "department", mode="before")
    @classmethod
    def _strip_required_strings(cls, value: Any) -> str:
        if value is None:
            raise ValueError("Field is required")
        cleaned = str(value).strip()
        if not cleaned or cleaned.lower() in {"null", "none", "n/a", "na"}:
            raise ValueError("Field cannot be empty or placeholder")
        return cleaned

    @field_validator("subcategory", "department_id", "default_officer", mode="before")
    @classmethod
    def _strip_optional_strings(cls, value: Any) -> str | None:
        if value is None:
            return None
        cleaned = str(value).strip()
        if not cleaned or cleaned.lower() in {"null", "none"}:
            return None
        return cleaned

    @field_validator("auto_resolution_allowed", mode="before")
    @classmethod
    def _default_missing_auto_resolution_permission(cls, value: Any) -> bool:
        if value is True:
            return True
        if isinstance(value, str) and value.strip().casefold() == "true":
            return True
        return False

    @model_validator(mode="after")
    def _validate_auto_resolution_permission(self) -> "CategoryMasterRecordInput":
        if not self.auto_resolution_allowed:
            return self
        missing_safety_flags = {
            "sensitive",
            "identity_hiding_required",
        }.difference(self.model_fields_set)
        if missing_safety_flags:
            raise ValueError(
                "Auto-resolution requires explicit sensitivity and identity-hiding flags."
            )
        if self.sensitive or self.identity_hiding_required:
            raise ValueError(
                "Sensitive or identity-hidden categories cannot allow auto-resolution."
            )
        return self


class DepartmentDirectoryPolicyEntry(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    department_id: str | None = None
    department: str
    jurisdiction: list[str] | None = None
    is_active: bool = True
    source_metadata: dict[str, Any] | None = None


class CategoryMasterImportRequest(BaseModel):
    source_format: Literal["csv", "json"]
    raw_content: str = Field(min_length=1, max_length=2_000_000)
    filename: str | None = Field(default=None, max_length=255)
    field_mapping: dict[str, str] | None = None
    uploaded_by: str = Field(default="Admin", min_length=2, max_length=100)
    dataset_source: str | None = Field(default=None, max_length=255)
    dataset_version: str | None = Field(default=None, max_length=100)


class CategoryMasterValidationErrorItem(BaseModel):
    row_number: int
    errors: list[str]


class CategoryMasterValidationReport(BaseModel):
    valid: bool
    source_format: Literal["csv", "json"]
    total_rows: int
    valid_count: int
    error_count: int
    errors: list[CategoryMasterValidationErrorItem] = Field(default_factory=list)
    normalized_preview: list[CategoryMasterRecordInput] = Field(default_factory=list)


class CategoryMasterImportResponse(BaseModel):
    message: str
    dataset_id: int
    filename: str | None = None
    source_format: Literal["csv", "json"]
    record_count: int
    is_active: bool
    uploaded_by: str
    created_at: datetime


class CategoryMasterStatusResponse(BaseModel):
    available: bool
    active_dataset_id: int | None = None
    filename: str | None = None
    source_format: str | None = None
    record_count: int = 0
    uploaded_by: str | None = None
    loaded_at: datetime | None = None
    message: str
    dataset_source: str | None = None
    dataset_version: str | None = None
    classification: str | None = None
    environment: str | None = None
    evaluation_notice: str | None = None
    jurisdictions: list[str] = Field(default_factory=list)
    judging_sla_days: int | None = None


class PolicyEvaluationInput(BaseModel):
    """
    Structured intake payload evaluated by the deterministic Policy Agent.
    Frontend-supplied department or SLA values are intentionally not accepted.
    """

    grievance_id: str | None = None
    original_complaint: str = Field(min_length=1, max_length=5000)
    problem: str | None = Field(default=None, max_length=2000)
    suggested_category: str | None = Field(default=None, max_length=120)
    citizen_category: str | None = Field(default=None, max_length=120)
    location: str | None = Field(default=None, max_length=300)
    duration: str | None = Field(default=None, max_length=120)
    detected_language: str | None = Field(default=None, max_length=40)
    policy_evidence_text: str | None = Field(
        default=None,
        max_length=2000,
        description=(
            "Optional English-normalized restatement of the concrete problem produced "
            "by intake for classification evidence only. The original complaint is "
            "always preserved and evaluated alongside it; this text alone can never "
            "satisfy subcategory evidence requirements."
        ),
    )
    is_sensitive: bool = False
    citizen_confirmed: bool = False
    registration_timestamp: datetime | None = None


class PolicyDecisionOutput(BaseModel):
    _jurisdiction_verified: bool = PrivateAttr(default=False)

    policy_status: PolicyStatus
    category_id: str | None = None
    validated_category: str | None = None
    subcategory: str | None = None
    department_id: str | None = None
    department_assigned: str | None = None
    department_recommended: str | None = None
    default_officer: str | None = None
    auto_resolution_allowed: bool = False
    match_assurance: Literal["UNIQUE_EXPLICIT_CITIZEN_CATEGORY"] | None = None
    sla_days: int | None = None
    due_at: datetime | None = None
    is_sensitive: bool = False
    identity_hiding_required: bool = False
    requires_human_review: bool = False
    review_reason: str | None = None
    policy_evidence: list[str] = Field(default_factory=list)
    decided_at: datetime
