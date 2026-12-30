"""Extension 01 Phase 4: citizen-facing dynamic intake endpoints.

Read-only schema lookup plus supplementary answers for existing grievances.
These endpoints expose only citizen-safe field definitions — never admin
configuration, department routing internals or SLA decisions.
"""
from __future__ import annotations

import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

import models
from database import get_db
from intake_fields import (
    IntakeFieldError,
    get_active_intake_policy,
    merge_answers,
    missing_required_fields,
    public_field_schema,
    resolve_category_id_for_text,
    resolve_submission_category,
    stored_answers,
    validate_answers_against_policy,
)
from policy_application import resolve_effective_policy
from tracking_credentials import verify_tracking_credential

logger = logging.getLogger(__name__)

intake_fields_router = APIRouter(prefix="/intake", tags=["intake-fields"])

TERMINAL_STATUS = "Resolved"


class IntakeFieldConstraint(BaseModel):
    min: int | None = None
    max: int | None = None
    options: list[str] | None = None


class IntakeFieldSpec(BaseModel):
    field_id: str
    label: str
    type: str
    required: bool = True
    constraint: IntakeFieldConstraint = Field(default_factory=IntakeFieldConstraint)


class IntakeFieldErrorItem(BaseModel):
    field: str
    code: str
    message: str


class IntakeFieldSchemaResponse(BaseModel):
    active_policy: bool
    policy_version: str | None = None
    category_id: str | None = None
    category_name: str | None = None
    fields: list[IntakeFieldSpec] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    evidence_mode: str | None = None
    escalation_hours: str | None = None


class IntakeAnswersPayload(BaseModel):
    answers: dict[str, Any] = Field(default_factory=dict)


class IntakeAnswersResponse(BaseModel):
    grievance_id: str
    answers_json: dict[str, Any]
    missing_fields: list[str] = Field(default_factory=list)
    policy_version: str | None = None


def _tracking_grievance_or_404(
    db: Session,
    grievance_id: str,
    credential: str | None,
) -> models.Grievance:
    grievance = (
        db.query(models.Grievance)
        .filter(models.Grievance.grievance_id == grievance_id)
        .first()
    )
    if grievance is None or grievance.tracking_credential_hash is None:
        raise HTTPException(status_code=404, detail="Tracking authorization failed.")
    if not verify_tracking_credential(grievance.tracking_credential_hash, credential):
        raise HTTPException(status_code=404, detail="Tracking authorization failed.")
    return grievance


def _field_error_detail(exc: IntakeFieldError) -> dict[str, Any]:
    return {
        "message": "Answers do not satisfy the active policy intake fields.",
        "field_errors": exc.errors,
    }


@intake_fields_router.get("/policy-fields", response_model=IntakeFieldSchemaResponse)
def get_intake_policy_fields(
    category_id: str | None = Query(default=None, max_length=50),
    category: str | None = Query(default=None, max_length=200),
    db: Session = Depends(get_db),
) -> IntakeFieldSchemaResponse:
    """Return the active snapshot's dynamic field schema for one category."""
    active = get_active_intake_policy(db)
    if active is None:
        return IntakeFieldSchemaResponse(active_policy=False)
    _pointer, snapshot, policy = active

    resolved_id = (category_id or "").strip() or None
    if resolved_id is not None and resolved_id not in policy.categories:
        resolved_id = None
    if resolved_id is None and category:
        resolved_id = resolve_category_id_for_text(policy, category)
    if resolved_id is None:
        raise HTTPException(status_code=404, detail="Unknown grievance category.")

    schema = public_field_schema(policy, resolved_id)
    fields = [
        IntakeFieldSpec(
            field_id=item["field_id"],
            label=item["label"],
            type=item["type"],
            required=item["required"],
            constraint=IntakeFieldConstraint(**item["constraint"]),
        )
        for item in schema["fields"]
    ]
    return IntakeFieldSchemaResponse(
        active_policy=True,
        policy_version=snapshot.version,
        category_id=schema["category_id"],
        category_name=schema["category_name"],
        fields=fields,
        evidence_mode=schema["evidence_mode"],
        escalation_hours=schema["escalation_hours"],
    )


@intake_fields_router.get(
    "/grievances/{grievance_id}/fields",
    response_model=IntakeFieldSchemaResponse,
)
def get_grievance_intake_fields(
    grievance_id: str,
    tracking_credential: str | None = Header(
        default=None,
        alias="X-Citizen-Tracking-Credential",
    ),
    db: Session = Depends(get_db),
) -> IntakeFieldSchemaResponse:
    """Return missing required fields for an existing grievance (credential-bound)."""
    grievance = _tracking_grievance_or_404(db, grievance_id, tracking_credential)
    active = get_active_intake_policy(db)
    if active is None:
        return IntakeFieldSchemaResponse(active_policy=False)
    _pointer, snapshot, policy = active

    category_id = resolve_submission_category(policy, grievance)
    if category_id is None:
        raise HTTPException(status_code=404, detail="Unknown grievance category.")
    schema = public_field_schema(policy, category_id)
    required = [item["field_id"] for item in schema["fields"]]
    fields = [
        IntakeFieldSpec(
            field_id=item["field_id"],
            label=item["label"],
            type=item["type"],
            required=item["required"],
            constraint=IntakeFieldConstraint(**item["constraint"]),
        )
        for item in schema["fields"]
    ]
    return IntakeFieldSchemaResponse(
        active_policy=True,
        policy_version=snapshot.version,
        category_id=schema["category_id"],
        category_name=schema["category_name"],
        fields=fields,
        missing_fields=missing_required_fields(required, stored_answers(grievance)),
        evidence_mode=schema["evidence_mode"],
        escalation_hours=schema["escalation_hours"],
    )


@intake_fields_router.post(
    "/grievances/{grievance_id}/answers",
    response_model=IntakeAnswersResponse,
)
def submit_supplementary_answers(
    grievance_id: str,
    payload: IntakeAnswersPayload,
    tracking_credential: str | None = Header(
        default=None,
        alias="X-Citizen-Tracking-Credential",
    ),
    db: Session = Depends(get_db),
) -> IntakeAnswersResponse:
    """Append citizen answers to an existing grievance (same ID, audit-logged)."""
    grievance = _tracking_grievance_or_404(db, grievance_id, tracking_credential)
    if grievance.status == TERMINAL_STATUS:
        raise HTTPException(
            status_code=409,
            detail="This grievance is resolved; additional answers can no longer be submitted.",
        )

    active = get_active_intake_policy(db)
    if active is None:
        raise HTTPException(
            status_code=409,
            detail="No active policy snapshot; dynamic answers are not available.",
        )
    _pointer, snapshot, policy = active
    category_id = resolve_submission_category(policy, grievance)

    try:
        normalized = validate_answers_against_policy(
            policy, category_id, payload.answers, partial=True
        )
    except IntakeFieldError as exc:
        raise HTTPException(status_code=422, detail=_field_error_detail(exc)) from exc

    merged = merge_answers(stored_answers(grievance), normalized)
    grievance.answers_json = merged

    if category_id is not None:
        required = resolve_effective_policy(grievance, policy).required_fields
    else:
        required = []

    db.add(
        models.AuditLog(
            action="GRIEVANCE_ANSWERS_SUPPLEMENTED",
            entity_type="grievance",
            entity_id=grievance.grievance_id,
            performed_by="Citizen",
            details=json.dumps(
                {
                    "submitted_fields": sorted(normalized.keys()),
                    "policy_version": snapshot.version,
                },
                ensure_ascii=False,
            ),
            status="SUCCESS",
        )
    )
    db.commit()
    db.refresh(grievance)

    return IntakeAnswersResponse(
        grievance_id=grievance.grievance_id,
        answers_json=merged,
        missing_fields=missing_required_fields(required, merged),
        policy_version=snapshot.version,
    )
