from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class HistoricalGrievanceRecordInput(BaseModel):
    source_grievance_id: str = Field(..., min_length=1, max_length=80)
    complaint_text: str = Field(..., min_length=5, max_length=10000)
    category: str | None = Field(default=None, max_length=120)
    subcategory: str | None = Field(default=None, max_length=120)
    department: str | None = Field(default=None, max_length=120)
    location: str | None = Field(default=None, max_length=300)
    submission_date: str | None = Field(default=None, max_length=50)
    resolution_date: str | None = Field(default=None, max_length=50)
    status: str = Field(default="UNKNOWN", min_length=1, max_length=60)
    resolution: str | None = Field(default=None, max_length=10000)
    sensitive: bool = False
    dataset_reference: str | None = Field(default=None, max_length=255)
    language: str | None = Field(default=None, max_length=40)
    extra_metadata: dict[str, Any] | None = None


class HistoricalValidationErrorItem(BaseModel):
    row_index: int
    source_grievance_id: str | None = None
    field: str
    message: str


class HistoricalValidationReport(BaseModel):
    valid: bool
    total_rows: int
    valid_rows: int
    duplicate_ids: list[str] = Field(default_factory=list)
    errors: list[HistoricalValidationErrorItem] = Field(default_factory=list)


class HistoricalDatasetImportRequest(BaseModel):
    dataset_name: str = Field(..., min_length=2, max_length=150)
    source_format: Literal["json", "csv"] = "json"
    dataset_reference: str | None = Field(default=None, max_length=255)
    field_mapping: dict[str, str] | None = None
    imported_by: str = Field(default="District Admin", min_length=2, max_length=100)
    replace_existing: bool = False
    index_in_chroma: bool = True
    reject_existing_id_conflicts: bool = False
    require_iso_dates: bool = False
    records: list[dict[str, Any]] | None = None
    raw_text: str | None = None


class HistoricalDatasetImportResponse(BaseModel):
    dataset_id: int
    dataset_name: str
    dataset_reference: str | None = None
    imported_count: int
    skipped_duplicates: int
    indexed_count: int
    embedding_model: str | None = None
    message: str


class HistoricalSearchRequest(BaseModel):
    query_text: str = Field(..., min_length=3, max_length=5000)
    query_language: str | None = None
    category: str | None = None
    location: str | None = None
    top_k: int | None = Field(default=None, ge=1, le=20)
    similarity_threshold: float | None = Field(default=None, ge=0.0, le=1.0)
    include_sensitive: bool = False
    generate_summary: bool | None = None


class CaseMemoryMatch(BaseModel):
    historical_grievance_id: str
    dataset_reference: str | None = None
    similarity_score: float = Field(..., ge=0.0, le=1.0)
    complaint_details: str
    previous_resolution: str | None = None
    category: str | None = None
    subcategory: str | None = None
    department: str | None = None
    location: str | None = None
    submission_date: str | None = None
    resolution_date: str | None = None
    status: str | None = None
    language: str | None = None
    sensitive: bool = False
    identity_hiding: bool = False
    injection_suspicion: str | None = Field(
        default=None,
        description=(
            "Deterministic prompt-injection screening severity for this "
            "historical record's text (none/low/medium/high); advisory only."
        ),
    )


class CaseMemoryResult(BaseModel):
    history_status: Literal["RETRIEVED", "NO_MATCHING_CASES", "HISTORY_DATA_UNAVAILABLE"]
    grievance_id: str | None = None
    query_text: str
    query_language: str | None = None
    embedding_model: str | None = None
    similarity_threshold: float
    top_k: int
    matched_count: int = 0
    sensitive_excluded_count: int = 0
    pii_masked: bool = True
    matches: list[CaseMemoryMatch] = Field(default_factory=list)
    contextual_summary: str | None = None
    summary_model: str | None = None
    advisory_only: bool = True
    message: str = ""
    retrieved_at: datetime | None = None


class CaseMemoryIndexStatusResponse(BaseModel):
    history_available: bool
    history_status: Literal["AVAILABLE", "HISTORY_DATA_UNAVAILABLE"]
    active_datasets: int
    total_historical_records: int
    indexed_vector_count: int
    sensitive_records_count: int
    embedding_model: str
    chroma_persist_dir: str
    similarity_threshold: float
    top_k: int
    message: str
