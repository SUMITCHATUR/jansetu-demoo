from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class DepartmentDirectoryRecordInput(BaseModel):
    officer_id: str = Field(min_length=1, max_length=50)
    officer_name: str = Field(min_length=2, max_length=120)
    department_id: str | None = Field(default=None, max_length=50)
    department: str = Field(min_length=2, max_length=120)
    jurisdiction: list[str] | None = None
    role: str | None = Field(default=None, max_length=100)
    contact_channel: str | None = Field(default="DEV_MOCK_ADAPTER", max_length=120)
    source_metadata: dict[str, Any] | None = None

    @field_validator("officer_id", "officer_name", "department", mode="before")
    @classmethod
    def _strip_required(cls, value: Any) -> str:
        if value is None:
            raise ValueError("Field is required")
        cleaned = str(value).strip()
        if not cleaned or cleaned.lower() in {"null", "none", "n/a", "na"}:
            raise ValueError("Field cannot be empty")
        return cleaned


class DepartmentDirectoryImportRequest(BaseModel):
    source_format: Literal["csv", "json"]
    raw_content: str = Field(min_length=1, max_length=1_000_000)
    uploaded_by: str = Field(default="Admin", min_length=2, max_length=100)
    synthetic_demo: bool = False
    dataset_source: str | None = Field(default=None, max_length=255)
    dataset_version: str | None = Field(default=None, max_length=100)


class DepartmentDirectoryImportResponse(BaseModel):
    message: str
    record_count: int
    uploaded_by: str


class DepartmentDirectoryItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    officer_id: str
    officer_name: str
    department_id: str | None = None
    department: str
    jurisdiction: list[str] | None = None
    role: str | None = None
    contact_channel: str | None = None
    is_active: bool
    created_at: datetime


class ActionExecutionSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    idempotency_key: str
    grievance_id: str
    action_name: str
    actor: str
    status: str
    attempt_count: int
    details: str | None = None
    error_message: str | None = None
    created_at: datetime
    updated_at: datetime


class NotificationSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    idempotency_key: str
    grievance_id: str
    recipient_role: str
    recipient_name: str
    channel: str
    delivery_status: str
    message: str
    payload: dict[str, Any] | None = None
    created_at: datetime


class ActionRunReport(BaseModel):
    grievance_id: str
    policy_status: str
    assigned_department: str
    assigned_officer: str | None = None
    officer_assignment_status: str | None = None
    final_status: str
    executed_actions: list[ActionExecutionSummary] = Field(default_factory=list)
    notifications: list[NotificationSummary] = Field(default_factory=list)
    failed_actions: list[ActionExecutionSummary] = Field(default_factory=list)


class GrievanceActionsResponse(BaseModel):
    grievance_id: str
    department: str
    assigned_officer: str | None = None
    officer_assignment_status: str | None = None
    actions: list[ActionExecutionSummary] = Field(default_factory=list)
    notifications: list[NotificationSummary] = Field(default_factory=list)
    failed_count: int = 0


class ActionOverviewResponse(BaseModel):
    total_actions: int = 0
    failed_actions_count: int = 0
    pending_officer_assignments_count: int = 0
    human_review_pending_count: int = 0
    total_notifications_count: int = 0
    directory_entries_count: int = 0
    recent_actions: list[ActionExecutionSummary] = Field(default_factory=list)
    failed_actions: list[ActionExecutionSummary] = Field(default_factory=list)
    recent_notifications: list[NotificationSummary] = Field(default_factory=list)
