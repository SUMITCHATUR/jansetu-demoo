from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import secrets
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

import models
from schemas import AIIntakeAssessment, GrievanceCreate


# A citizen has ten minutes to submit the exact payload they confirmed.
CONFIRMATION_TTL = timedelta(minutes=10)


def _digest(value: Any) -> str:
    serialized = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _submission_payload(submission: GrievanceCreate) -> dict[str, Any]:
    return submission.model_dump(mode="json")


def _bound_draft_payload(submission: GrievanceCreate) -> dict[str, Any]:
    payload = _submission_payload(submission)
    return {
        field: payload.get(field)
        for field in (
            "complaint_text",
            "location",
            "suggested_category",
            "is_sensitive",
            "policy_evidence_text",
        )
    }


def registration_idempotency_key(session_id: str) -> str:
    return _digest({"intake_session_id": session_id})


def find_registered_retry(
    db: Session,
    submission: GrievanceCreate,
    token: str | None,
    evidence_digests: list[str] | None = None,
) -> models.Grievance | None:
    """Return the committed grievance for an exact retry of a consumed confirmation."""
    session_id = (submission.intake_session_id or "").strip()
    if not session_id or not token:
        return None

    idempotency_key = registration_idempotency_key(session_id)
    audit = (
        db.query(models.AuditLog.entity_id)
        .filter(
            models.AuditLog.action == "GRIEVANCE_CREATED",
            models.AuditLog.details
            == f"New grievance registered; idempotency_key={idempotency_key}",
        )
        .one_or_none()
    )
    if audit is None:
        return None

    record = (
        db.query(models.IntakeDraftConfirmation)
        .filter(models.IntakeDraftConfirmation.session_id == session_id)
        .one_or_none()
    )
    if (
        record is None
        or record.consumed_at is None
        or not record.confirmation_token_hash
        or not hmac.compare_digest(record.confirmation_token_hash, _digest(token))
        or not record.confirmed_payload_hash
        or not hmac.compare_digest(
            record.confirmed_payload_hash, _digest(_submission_payload(submission))
        )
    ):
        return None

    grievance = (
        db.query(models.Grievance)
        .filter(models.Grievance.grievance_id == audit[0])
        .one_or_none()
    )
    if grievance is None:
        return None
    persisted_digests = [
        row[0]
        for row in db.query(models.GrievanceEvidence.sha256)
        .filter(models.GrievanceEvidence.grievance_id == grievance.grievance_id)
        .all()
    ]
    if sorted(persisted_digests) != sorted(evidence_digests or []):
        return None
    return grievance


def begin_intake_revision(db: Session, session_id: str) -> int:
    record = (
        db.query(models.IntakeDraftConfirmation)
        .filter(models.IntakeDraftConfirmation.session_id == session_id)
        .with_for_update()
        .one_or_none()
    )
    if record is None:
        record = models.IntakeDraftConfirmation(session_id=session_id, revision=0)
        db.add(record)
    elif record.consumed_at is not None:
        raise HTTPException(
            status_code=409,
            detail="This intake session has already been used to register a grievance.",
        )

    record.revision += 1
    record.draft_version = None
    record.draft_payload_hash = None
    record.ai_intake_assessment = None
    record.confirmation_token_hash = None
    record.confirmed_payload_hash = None
    record.expires_at = None
    record.consumed_at = None
    db.commit()
    return record.revision


def save_intake_draft(
    db: Session,
    session_id: str,
    revision: int,
    draft_payload: dict[str, Any],
) -> str | None:
    record = (
        db.query(models.IntakeDraftConfirmation)
        .filter(models.IntakeDraftConfirmation.session_id == session_id)
        .with_for_update()
        .one_or_none()
    )
    if record is None or record.revision != revision or record.consumed_at is not None:
        return None

    version = _digest(
        {"session_id": session_id, "revision": revision, "draft": draft_payload}
    )
    record.draft_version = version
    normalized_draft = {
        "complaint_text": draft_payload.get("complaint_text"),
        "location": draft_payload.get("location"),
        "suggested_category": draft_payload.get(
            "suggested_category", draft_payload.get("tentative_category")
        ),
        "is_sensitive": draft_payload.get("is_sensitive", False),
        "policy_evidence_text": draft_payload.get("policy_evidence_text"),
    }
    record.draft_payload_hash = _digest(normalized_draft)
    record.ai_intake_assessment = AIIntakeAssessment(
        complaint_summary=draft_payload.get("complaint_summary"),
        sentiment=draft_payload.get("sentiment", "UNKNOWN"),
        ai_suggested_category=draft_payload.get("ai_suggested_category"),
        category_confidence_estimate=draft_payload.get(
            "category_confidence_estimate"
        ),
    ).model_dump(mode="json")
    db.commit()
    return version


def establish_confirmation(
    db: Session,
    submission: GrievanceCreate,
    *,
    draft_version: str | None,
) -> tuple[str, str, datetime]:
    session_id = (submission.intake_session_id or "").strip()
    record = (
        db.query(models.IntakeDraftConfirmation)
        .filter(models.IntakeDraftConfirmation.session_id == session_id)
        .with_for_update()
        .one_or_none()
        if session_id
        else None
    )

    if draft_version is not None:
        if record is None or record.consumed_at is not None:
            raise HTTPException(status_code=409, detail="The intake draft is no longer available.")
        if not record.draft_version or not hmac.compare_digest(
            record.draft_version, draft_version
        ):
            raise HTTPException(status_code=409, detail="The intake draft has changed; review it again.")
        if not record.draft_payload_hash or not hmac.compare_digest(
            record.draft_payload_hash, _digest(_bound_draft_payload(submission))
        ):
            raise HTTPException(
                status_code=409,
                detail="The submitted grievance does not match the reviewed intake draft.",
            )
    else:
        if record is not None and record.draft_version is not None:
            raise HTTPException(
                status_code=409,
                detail="An intake draft confirmation must include its current draft version.",
            )
        if record is not None and record.consumed_at is not None:
            raise HTTPException(status_code=409, detail="This intake session was already used.")
        if not session_id:
            session_id = f"CONFIRM-{secrets.token_hex(16).upper()}"
            submission.intake_session_id = session_id
        if record is None:
            record = models.IntakeDraftConfirmation(session_id=session_id, revision=1)
            db.add(record)
        record.ai_intake_assessment = None
        record.draft_payload_hash = _digest(_bound_draft_payload(submission))
        record.draft_version = _digest(
            {
                "session_id": session_id,
                "revision": record.revision,
                "submission": _bound_draft_payload(submission),
            }
        )

    token = secrets.token_urlsafe(32)
    expires_at = datetime.now(timezone.utc) + CONFIRMATION_TTL
    record.confirmation_token_hash = _digest(token)
    record.confirmed_payload_hash = _digest(_submission_payload(submission))
    record.expires_at = expires_at
    record.consumed_at = None
    db.commit()
    return session_id, token, expires_at


def consume_confirmation(
    db: Session,
    submission: GrievanceCreate,
    token: str | None,
) -> dict[str, Any] | None:
    """Stage single-use consumption in the caller's grievance transaction."""
    session_id = (submission.intake_session_id or "").strip()
    if not session_id or not token:
        raise HTTPException(
            status_code=403,
            detail="A valid server-issued citizen confirmation is required before registration.",
        )

    record = (
        db.query(models.IntakeDraftConfirmation)
        .filter(models.IntakeDraftConfirmation.session_id == session_id)
        .with_for_update()
        .one_or_none()
    )
    now = datetime.now(timezone.utc)
    if record is None or record.confirmation_token_hash is None:
        raise HTTPException(status_code=403, detail="Confirmation is missing or invalid.")
    if record.consumed_at is not None:
        raise HTTPException(status_code=409, detail="This confirmation has already been used.")
    expires_at = record.expires_at
    if expires_at is None:
        raise HTTPException(status_code=403, detail="Confirmation is missing or invalid.")
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= now:
        raise HTTPException(status_code=410, detail="Confirmation expired; review and confirm again.")

    payload_hash = _digest(_submission_payload(submission))
    if not hmac.compare_digest(record.confirmation_token_hash, _digest(token)):
        raise HTTPException(status_code=403, detail="Confirmation is missing or invalid.")
    if not record.confirmed_payload_hash or not hmac.compare_digest(
        record.confirmed_payload_hash, payload_hash
    ):
        raise HTTPException(
            status_code=409,
            detail="The submitted grievance differs from the confirmed payload.",
        )

    assessment = (
        dict(record.ai_intake_assessment)
        if record.ai_intake_assessment is not None
        else None
    )
    record.consumed_at = now
    record.ai_intake_assessment = None
    return assessment
