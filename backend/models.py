from datetime import datetime
from typing import Any

from sqlalchemy import (
    Integer,
    Float,
    String,
    Text,
    Boolean,
    DateTime,
    ForeignKey,
    JSON,
    func,
    UniqueConstraint,
    Index,
    CheckConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from database import Base


# Main Grievance Table
class Grievance(Base):

    __tablename__ = "grievances"
    __table_args__ = (
        Index("uq_grievances_demo_scenario_key", "demo_scenario_key", unique=True),
        Index(
            "uq_grievances_tracking_credential_hash",
            "tracking_credential_hash",
            unique=True,
        ),
    )


    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True,
        index=True,
    )

    grievance_id: Mapped[str] = mapped_column(
        String(30),
        unique=True,
        index=True,
        nullable=False,
    )

    data_origin: Mapped[str | None] = mapped_column(String(30), nullable=True)

    demo_scenario_key: Mapped[str | None] = mapped_column(String(100), nullable=True)

    tracking_credential_hash: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )

    complaint_text: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    location: Mapped[str | None] = mapped_column(
        String(300),
        nullable=True,
    )

    landmark: Mapped[str | None] = mapped_column(
        String(300),
        nullable=True,
    )

    citizen_category: Mapped[str | None] = mapped_column(
        String(120),
        nullable=True,
    )

    category: Mapped[str] = mapped_column(
        String(100),
        default="Pending Classification",
    )

    department: Mapped[str] = mapped_column(
        String(100),
        default="Pending Policy Check",
    )

    status: Mapped[str] = mapped_column(
        String(50),
        default="Registered",
    )

    sensitive: Mapped[bool | None] = mapped_column(
        Boolean,
        nullable=True,
        default=None,
    )

    # Phase 13 Policy Agent persisted decision fields
    policy_status: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
        default=None,
    )

    category_id: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
        default=None,
    )

    department_id: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
        default=None,
    )

    district_id: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
        default=None,
        index=True,
    )

    sla_days: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
        default=None,
    )

    due_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
    )

    identity_hiding_required: Mapped[bool | None] = mapped_column(
        Boolean,
        nullable=True,
        default=None,
    )

    requires_human_review: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )

    review_reason: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        default=None,
    )

    policy_evidence: Mapped[list[str] | None] = mapped_column(
        JSON,
        nullable=True,
        default=None,
    )

    policy_decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        default=None,
    )

    # Phase 14 Action Agent persisted officer assignment fields
    assigned_officer: Mapped[str | None] = mapped_column(
        String(120),
        nullable=True,
        default=None,
    )

    officer_assignment_status: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
        default=None,
    )

    # Phase 15 RAG Case Memory status
    case_memory_status: Mapped[str | None] = mapped_column(
        String(40),
        nullable=True,
        default=None,
    )

    # Phase 16 duplicate detection outcome; independent of complaint status.
    duplicate_detection_status: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
        default=None,
    )

    # Phase 17 operational SLA state; deadline remains Policy Agent-owned.
    sla_status: Mapped[str | None] = mapped_column(
        String(30),
        nullable=True,
        default=None,
        index=True,
    )

    # Extension 07: count of citizen/staff reopen events; preserved across
    # reopens (never reset) and used by the default escalation threshold.
    reopen_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )

    # Extension 03: task mode for multi-department workflow.
    # SINGLE: legacy single-department grievance (default).
    # MULTI_TASK: grievance decomposed into multiple department tasks.
    task_mode: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="SINGLE",
        server_default="SINGLE",
    )

    priority_assessment: Mapped[dict[str, Any] | None] = mapped_column(
        JSON,
        nullable=True,
        default=None,
    )

    ai_intake_assessment: Mapped[dict[str, Any] | None] = mapped_column(
        JSON,
        nullable=True,
        default=None,
    )

    # Extension 01 Phase 4: citizen answers to the active policy's dynamic
    # intake fields. Validated against the active versioned snapshot.
    answers_json: Mapped[dict[str, Any] | None] = mapped_column(
        JSON,
        nullable=True,
        default=None,
    )

    # Extension 01 Phase 5: officer documentation note required by
    # evidence_mode=officer_note categories before resolution.
    officer_note: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        default=None,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class AuthUser(Base):
    __tablename__ = "auth_users"
    __table_args__ = (
        UniqueConstraint("username", name="uq_auth_users_username"),
        CheckConstraint(
            "role IN ('ADMIN', 'DEPARTMENT_OFFICER', 'COLLECTOR')",
            name="ck_auth_users_role",
        ),
        CheckConstraint(
            "("
            "role = 'DEPARTMENT_OFFICER' "
            "AND department_id IS NOT NULL "
            "AND length(trim(department_id)) > 0"
            ") OR ("
            "role IN ('ADMIN', 'COLLECTOR') "
            "AND department_id IS NULL"
            ")",
            name="ck_auth_users_department_by_role",
        ),
        CheckConstraint(
            "("
            "role = 'COLLECTOR' "
            "AND district_id IS NOT NULL "
            "AND length(trim(district_id)) > 0 "
            "AND department_id IS NULL"
            ") OR ("
            "role IN ('ADMIN', 'DEPARTMENT_OFFICER') "
            "AND district_id IS NULL"
            ")",
            name="ck_auth_users_district_by_role",
        ),
        Index("ix_auth_users_role_active", "role", "is_active"),
        Index("ix_auth_users_department_active", "department_id", "is_active"),
        Index("ix_auth_users_district_active", "district_id", "is_active"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(100), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    department_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    district_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("TRUE"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class IntakeDraftConfirmation(Base):
    """Short-lived server-side confirmation state for one version of a grievance draft."""

    __tablename__ = "intake_draft_confirmations"

    session_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    draft_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    draft_payload_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ai_intake_assessment: Mapped[dict[str, Any] | None] = mapped_column(
        JSON,
        nullable=True,
        default=None,
    )
    confirmation_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    confirmed_payload_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class GrievanceEvidence(Base):
    __tablename__ = "grievance_evidence"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    grievance_id: Mapped[str] = mapped_column(
        ForeignKey("grievances.grievance_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    storage_name: Mapped[str] = mapped_column(String(40), nullable=False, unique=True)
    content_type: Mapped[str] = mapped_column(String(50), nullable=False)
    file_size: Mapped[int] = mapped_column(Integer, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    # Extension 01 Phase 5: evidence phase for before_after pairing
    # ("before" | "after" | "general"); NULL treated as "general".
    evidence_role: Mapped[str | None] = mapped_column(
        String(20),
        nullable=True,
        default=None,
    )
    # Extension 04: validated, non-identifying capture metadata extracted at
    # upload time before image sanitization strips EXIF. Private staff-only
    # data; never returned verbatim by public or evidence-list endpoints.
    capture_metadata: Mapped[dict[str, Any] | None] = mapped_column(
        JSON,
        nullable=True,
        default=None,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class EvidenceVerificationAssessment(Base):
    """Extension 04: advisory before/after evidence verification record.

    Persisted immutable assessment history. Outcomes are advisory signals only:
    AI never declares a repair genuine or fraudulent and never changes
    grievance status. ``SUSPICIOUS`` and ``UNCERTAIN`` require human review
    before resolution; ``NEEDS_MORE_EVIDENCE`` blocks resolution until fresh
    evidence is evaluated. Only an authorized human can resolve a grievance.
    """

    __tablename__ = "evidence_verification_assessments"
    __table_args__ = (
        CheckConstraint(
            "outcome IN ('PLAUSIBLE', 'SUSPICIOUS', 'UNCERTAIN', 'NEEDS_MORE_EVIDENCE')",
            name="ck_evidence_verification_outcome",
        ),
        Index(
            "ix_evidence_verification_grievance_created",
            "grievance_id",
            "created_at",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    grievance_id: Mapped[str] = mapped_column(
        ForeignKey("grievances.grievance_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    before_evidence_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    after_evidence_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    outcome: Mapped[str] = mapped_column(String(30), nullable=False)
    reasons: Mapped[list[str] | None] = mapped_column(JSON, nullable=True, default=None)
    signals: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True, default=None)
    requires_human_review: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )
    evaluated_by: Mapped[str] = mapped_column(String(100), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class StatusHistory(Base):

    __tablename__ = "status_history"

    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True,
        index=True,
    )

    grievance_pk: Mapped[int] = mapped_column(
        ForeignKey("grievances.id"),
        nullable=False,
        index=True,
    )

    old_status: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    new_status: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    changed_by: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )

    note: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


# Audit Logs
class AuditLog(Base):

    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True,
        index=True,
    )

    action: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )

    entity_type: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )

    entity_id: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    performed_by: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )

    details: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    status: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        default="SUCCESS",
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

class CategoryMasterDataset(Base):

    __tablename__ = "category_master_datasets"

    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True,
        index=True,
    )

    filename: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
    )

    source_format: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
    )

    raw_content: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    field_mapping: Mapped[dict[str, Any] | None] = mapped_column(
        JSON,
        nullable=True,
    )

    record_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
    )

    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        index=True,
    )

    uploaded_by: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        default="Admin",
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

class CategoryMasterEntry(Base):

    __tablename__ = "category_master_entries"

    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True,
        index=True,
    )

    dataset_id: Mapped[int] = mapped_column(
        ForeignKey("category_master_datasets.id"),
        nullable=False,
        index=True,
    )

    category_id: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        index=True,
    )

    category: Mapped[str] = mapped_column(
        String(120),
        nullable=False,
    )

    subcategory: Mapped[str | None] = mapped_column(
        String(120),
        nullable=True,
    )

    department_id: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    department: Mapped[str] = mapped_column(
        String(120),
        nullable=False,
    )

    jurisdiction: Mapped[list[str] | None] = mapped_column(
        JSON,
        nullable=True,
    )

    sla_days: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

    sensitive: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )

    identity_hiding_required: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )

    auto_resolution_allowed: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )

    default_officer: Mapped[str | None] = mapped_column(
        String(120),
        nullable=True,
    )

    keywords: Mapped[list[str] | None] = mapped_column(
        JSON,
        nullable=True,
    )

    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        index=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

class DepartmentDirectoryEntry(Base):

    __tablename__ = "department_directory_entries"

    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True,
        index=True,
    )

    officer_id: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        index=True,
    )

    officer_name: Mapped[str] = mapped_column(
        String(120),
        nullable=False,
    )

    department_id: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    department: Mapped[str] = mapped_column(
        String(120),
        nullable=False,
        index=True,
    )

    jurisdiction: Mapped[list[str] | None] = mapped_column(
        JSON,
        nullable=True,
    )

    role: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )

    contact_channel: Mapped[str | None] = mapped_column(
        String(120),
        nullable=True,
    )

    source_metadata: Mapped[dict[str, Any] | None] = mapped_column(
        JSON,
        nullable=True,
    )

    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        index=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

class ActionExecution(Base):

    __tablename__ = "action_executions"

    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True,
        index=True,
    )

    idempotency_key: Mapped[str] = mapped_column(
        String(120),
        unique=True,
        index=True,
        nullable=False,
    )

    grievance_id: Mapped[str] = mapped_column(
        String(30),
        index=True,
        nullable=False,
    )

    action_name: Mapped[str] = mapped_column(
        String(80),
        nullable=False,
    )

    actor: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        default="Action Agent",
    )

    status: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        index=True,
    )

    attempt_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
    )

    details: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    error_message: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


class AutoResolutionEvidence(Base):
    __tablename__ = "auto_resolution_evidence"
    __table_args__ = (
        UniqueConstraint(
            "idempotency_reference",
            name="uq_auto_resolution_evidence_idempotency",
        ),
        UniqueConstraint(
            "receipt_reference",
            name="uq_auto_resolution_evidence_receipt",
        ),
        UniqueConstraint(
            "action_execution_id",
            name="uq_auto_resolution_evidence_action_execution",
        ),
        CheckConstraint(
            "classification IN ('SIMULATED_DEMO', 'REAL_VERIFIED')",
            name="ck_auto_resolution_evidence_classification",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    grievance_id: Mapped[str] = mapped_column(
        ForeignKey("grievances.grievance_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    action_execution_id: Mapped[int] = mapped_column(
        ForeignKey("action_executions.id"),
        nullable=False,
    )
    evidence_type: Mapped[str] = mapped_column(String(80), nullable=False)
    classification: Mapped[str] = mapped_column(String(30), nullable=False)
    receipt_reference: Mapped[str] = mapped_column(String(100), nullable=False)
    action_result: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    actor: Mapped[str] = mapped_column(String(100), nullable=False)
    category_policy_source: Mapped[str] = mapped_column(String(255), nullable=False)
    category_policy_version: Mapped[str] = mapped_column(String(120), nullable=False)
    idempotency_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


# Phase 14 Persisted Notification Events (Development Mock Adapter / Webhook)
class Notification(Base):

    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True,
        index=True,
    )

    idempotency_key: Mapped[str] = mapped_column(
        String(120),
        unique=True,
        index=True,
        nullable=False,
    )

    grievance_id: Mapped[str] = mapped_column(
        String(30),
        index=True,
        nullable=False,
    )

    recipient_role: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    recipient_name: Mapped[str] = mapped_column(
        String(120),
        nullable=False,
    )

    channel: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    delivery_status: Mapped[str] = mapped_column(
        String(40),
        nullable=False,
    )

    message: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    payload: Mapped[dict[str, Any] | None] = mapped_column(
        JSON,
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


# Phase 15 Historical Grievance Dataset Versions (Raw dataset preservation)
class HistoricalGrievanceDataset(Base):

    __tablename__ = "historical_grievance_datasets"

    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True,
        index=True,
    )

    dataset_name: Mapped[str] = mapped_column(
        String(150),
        nullable=False,
    )

    source_format: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
    )

    dataset_reference: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
    )

    record_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
    )

    indexed_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
    )

    embedding_model: Mapped[str | None] = mapped_column(
        String(200),
        nullable=True,
    )

    raw_payload: Mapped[list[dict[str, Any]] | dict[str, Any] | str | None] = mapped_column(
        JSON,
        nullable=True,
    )

    field_mapping: Mapped[dict[str, str] | None] = mapped_column(
        JSON,
        nullable=True,
    )

    imported_by: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        default="District Admin",
    )

    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


# Phase 15 Authoritative Historical Grievance Records
class HistoricalGrievanceRecord(Base):

    __tablename__ = "historical_grievance_records"

    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True,
        index=True,
    )

    dataset_id: Mapped[int] = mapped_column(
        ForeignKey("historical_grievance_datasets.id"),
        nullable=False,
        index=True,
    )

    source_grievance_id: Mapped[str] = mapped_column(
        String(80),
        unique=True,
        index=True,
        nullable=False,
    )

    complaint_text: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    masked_complaint_text: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    category: Mapped[str | None] = mapped_column(
        String(120),
        nullable=True,
        index=True,
    )

    subcategory: Mapped[str | None] = mapped_column(
        String(120),
        nullable=True,
    )

    department: Mapped[str | None] = mapped_column(
        String(120),
        nullable=True,
        index=True,
    )

    location: Mapped[str | None] = mapped_column(
        String(300),
        nullable=True,
    )

    submission_date: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    resolution_date: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    status: Mapped[str] = mapped_column(
        String(60),
        nullable=False,
        default="UNKNOWN",
    )

    resolution: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    masked_resolution: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    sensitive: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        index=True,
    )

    dataset_reference: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
    )

    language: Mapped[str | None] = mapped_column(
        String(40),
        nullable=True,
    )

    extra_metadata: Mapped[dict[str, Any] | None] = mapped_column(
        JSON,
        nullable=True,
    )

    indexed_in_chroma: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


# Phase 15 Persisted Case Memory Retrieval Audit / Snapshot per Grievance
class CaseMemoryRetrieval(Base):

    __tablename__ = "case_memory_retrievals"

    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True,
        index=True,
    )

    grievance_id: Mapped[str] = mapped_column(
        String(30),
        unique=True,
        index=True,
        nullable=False,
    )

    history_status: Mapped[str] = mapped_column(
        String(40),
        nullable=False,
        index=True,
    )

    query_text: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    query_language: Mapped[str | None] = mapped_column(
        String(40),
        nullable=True,
    )

    embedding_model: Mapped[str | None] = mapped_column(
        String(200),
        nullable=True,
    )

    similarity_threshold: Mapped[float] = mapped_column(
        Float,
        nullable=False,
        default=0.45,
    )

    top_k: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=3,
    )

    matched_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
    )

    sensitive_excluded_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
    )

    pii_masked: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
    )

    matches_json: Mapped[list[dict[str, Any]] | None] = mapped_column(
        JSON,
        nullable=True,
    )

    contextual_summary: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    summary_model: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


class IncidentGroup(Base):

    __tablename__ = "incident_groups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    group_id: Mapped[str] = mapped_column(String(40), unique=True, nullable=False, index=True)
    created_by: Mapped[str] = mapped_column(String(100), nullable=False, default="Duplicate Detection")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class DuplicateCandidate(Base):

    __tablename__ = "duplicate_candidates"
    __table_args__ = (
        UniqueConstraint("pair_key", name="uq_duplicate_candidates_pair_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    pair_key: Mapped[str] = mapped_column(String(70), nullable=False, index=True)
    original_grievance_id: Mapped[str] = mapped_column(
        ForeignKey("grievances.grievance_id"), nullable=False, index=True
    )
    matched_grievance_id: Mapped[str] = mapped_column(
        ForeignKey("grievances.grievance_id"), nullable=False, index=True
    )
    semantic_similarity: Mapped[float] = mapped_column(Float, nullable=False)
    location_match_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    time_proximity_score: Mapped[float] = mapped_column(Float, nullable=False)
    category_match_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    combined_heuristic_score: Mapped[float] = mapped_column(Float, nullable=False)
    embedding_model: Mapped[str] = mapped_column(String(200), nullable=False)
    review_status: Mapped[str] = mapped_column(
        String(50), nullable=False, default="POSSIBLE_DUPLICATE", index=True
    )
    detected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    reviewer_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    decision_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ComplaintIncidentRelation(Base):

    __tablename__ = "complaint_incident_relations"
    __table_args__ = (
        UniqueConstraint("grievance_id", name="uq_complaint_incident_grievance"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    incident_group_pk: Mapped[int] = mapped_column(
        ForeignKey("incident_groups.id"), nullable=False, index=True
    )
    grievance_id: Mapped[str] = mapped_column(
        ForeignKey("grievances.grievance_id"), nullable=False, index=True
    )
    related_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class SLAEvent(Base):

    __tablename__ = "sla_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    grievance_id: Mapped[str] = mapped_column(
        ForeignKey("grievances.grievance_id"), nullable=False, index=True
    )
    previous_status: Mapped[str | None] = mapped_column(String(30), nullable=True)
    current_status: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    verified_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    evaluation_timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    time_remaining_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(180), unique=True, nullable=False)
    details: Mapped[str | None] = mapped_column(Text, nullable=True)


class SLAAlert(Base):

    __tablename__ = "sla_alerts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    grievance_id: Mapped[str] = mapped_column(
        ForeignKey("grievances.grievance_id"), nullable=False, index=True
    )
    alert_type: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    alert_status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="OPEN", index=True
    )
    notification_status: Mapped[str] = mapped_column(String(40), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(180), unique=True, nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    acknowledged_by: Mapped[str | None] = mapped_column(String(100), nullable=True)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SLAEscalation(Base):

    __tablename__ = "sla_escalations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    grievance_id: Mapped[str] = mapped_column(
        ForeignKey("grievances.grievance_id"), nullable=False, index=True
    )
    escalation_level: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    recipient_name: Mapped[str] = mapped_column(String(120), nullable=False)
    notification_status: Mapped[str] = mapped_column(String(40), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(180), unique=True, nullable=False)
    action_result: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AIWorkflowTrace(Base):
    """Privacy-safe local reference to a Langfuse workflow trace."""

    __tablename__ = "ai_workflow_traces"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    workflow_execution_id: Mapped[str] = mapped_column(String(36), unique=True, nullable=False)
    trace_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    root_observation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    session_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    grievance_id: Mapped[str | None] = mapped_column(String(30), nullable=True, index=True)
    workflow_type: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    workflow_status: Mapped[str] = mapped_column(String(30), nullable=False)
    environment: Mapped[str] = mapped_column(String(80), nullable=False)
    model_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    synthetic: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    error_type: Mapped[str | None] = mapped_column(String(120), nullable=True)
    export_status: Mapped[str] = mapped_column(String(30), nullable=False, default="QUEUED")
    observations_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


# Extension 03: Department Task Model
class DepartmentTask(Base):
    """A department-specific task linked to a grievance for multi-department workflows."""

    __tablename__ = "department_tasks"
    __table_args__ = (
        Index("uq_department_tasks_task_id", "task_id", unique=True),
        # Note: Additional indexes (grievance_id, department_id, status, dependency_key)
        # are created by the migration for PostgreSQL only to avoid SQLite
        # IF NOT EXISTS errors in test fixtures.
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)

    grievance_id: Mapped[str] = mapped_column(
        String(30),
        ForeignKey("grievances.grievance_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    task_id: Mapped[str] = mapped_column(
        String(30),
        unique=True,
        nullable=False,
        index=True,
    )

    department_id: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
        index=True,
    )

    department_name: Mapped[str | None] = mapped_column(
        String(120),
        nullable=True,
    )

    category_id: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    category_name: Mapped[str | None] = mapped_column(
        String(120),
        nullable=True,
    )

    status: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default="PENDING",
        index=True,
    )

    assigned_officer: Mapped[str | None] = mapped_column(
        String(120),
        nullable=True,
    )

    officer_assignment_status: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    deadline: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    # Points to another task_id this task depends on (single prerequisite for simplicity).
    # For multiple prerequisites, a separate junction table would be needed; this
    # design supports the core requirement of dependent tasks waiting for completion.
    dependency_key: Mapped[str | None] = mapped_column(
        String(30),
        nullable=True,
        index=True,
    )

    hand_off_count: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )

    is_primary: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
    )


# Extension 03: Task Handoff History
class TaskHandoff(Base):
    """Preserves complete hand-off history for department tasks."""

    __tablename__ = "task_handoffs"
    __table_args__ = (
        Index("uq_task_handoffs_idempotency", "idempotency_key", unique=True),
        # Note: Index ix_task_handoffs_task_id is created by migration
        # for PostgreSQL only to avoid SQLite IF NOT EXISTS errors in test fixtures.
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)

    task_id: Mapped[str] = mapped_column(
        String(30),
        ForeignKey("department_tasks.task_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )

    from_department_id: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    from_department_name: Mapped[str | None] = mapped_column(
        String(120),
        nullable=True,
    )

    to_department_id: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    to_department_name: Mapped[str | None] = mapped_column(
        String(120),
        nullable=True,
    )

    hand_off_reason: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    performed_by: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )

    hand_offed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    idempotency_key: Mapped[str] = mapped_column(
        String(180),
        unique=True,
        nullable=False,
    )


# Extension 03 (redesign): Multi-prerequisite junction table
class TaskPrerequisite(Base):
    """Junction table recording that task_id requires prerequisite_task_id to complete first.

    A task may have many prerequisites (many-to-many via this table).
    A task is unblocked only when ALL its prerequisites reach COMPLETED status.
    """

    __tablename__ = "task_prerequisites"
    __table_args__ = (
        UniqueConstraint("task_id", "prerequisite_task_id", name="uq_task_prerequisites"),
        Index("ix_task_prerequisites_task_id", "task_id"),
        Index("ix_task_prerequisites_prereq_id", "prerequisite_task_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)

    task_id: Mapped[str] = mapped_column(
        String(30),
        ForeignKey("department_tasks.task_id", ondelete="CASCADE"),
        nullable=False,
    )

    prerequisite_task_id: Mapped[str] = mapped_column(
        String(30),
        ForeignKey("department_tasks.task_id", ondelete="CASCADE"),
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )


# Extension 03 (redesign): Explicitly configured dependency rules per category
class TaskDependencyRule(Base):
    """Explicitly configured multi-department task dependency rules per category.

    Only rules stored here may create multi-task decompositions.
    AI/heuristic dependency inference is not permitted.
    """

    __tablename__ = "task_dependency_rules"
    __table_args__ = (
        UniqueConstraint("category_id", "step_order", name="uq_task_dep_rules_cat_step"),
        Index("ix_task_dependency_rules_category_id", "category_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)

    # Category this rule applies to (must match CategoryMasterEntry.category_id)
    category_id: Mapped[str] = mapped_column(String(50), nullable=False)

    # Ordering within the category workflow; used to reference prerequisites
    step_order: Mapped[int] = mapped_column(Integer, nullable=False)

    department_id: Mapped[str] = mapped_column(String(50), nullable=False)
    department_name: Mapped[str] = mapped_column(String(120), nullable=False)

    # JSON list of step_order values that must COMPLETE before this step starts.
    # Empty list [] means no prerequisites (can run in parallel with others).
    prerequisite_step_orders: Mapped[list[int]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        server_default="[]",
    )

    is_primary: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )

    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=text("true"),
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

