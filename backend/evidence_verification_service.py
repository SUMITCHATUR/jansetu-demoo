"""Extension 04: persistence and workflow integration for evidence verification.

Keeps E04 database access in one module. The pure decision logic lives in
``evidence_verification.py``. This layer loads stored private evidence, runs the
advisory evaluation, records an immutable assessment, updates the existing
human-review flag when required, and writes audit events. It never changes
grievance status and never clears an existing human-review flag.
"""
from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

import models
from evidence_storage import get_evidence_path
from evidence_verification import (
    EvidenceSignal,
    VerificationDecision,
    apply_human_review_requirement,
    build_evidence_signal,
    evaluate_field_verification,
    resolution_blockers_for_outcome,
)

EVIDENCE_ROLE_BEFORE = "before"
EVIDENCE_ROLE_AFTER = "after"


def _load_signal(evidence: models.GrievanceEvidence | None) -> EvidenceSignal | None:
    if evidence is None:
        return None
    image_bytes: bytes | None
    try:
        image_bytes = get_evidence_path(evidence.storage_name).read_bytes()
    except (FileNotFoundError, OSError):
        image_bytes = None
    return build_evidence_signal(
        evidence_id=evidence.id,
        role=evidence.evidence_role or "general",
        sha256=evidence.sha256,
        capture_metadata=evidence.capture_metadata,
        image_bytes=image_bytes,
    )


def _resolve_evidence(
    db: Session,
    grievance_id: str,
    evidence_id: str | None,
    expected_role: str,
) -> models.GrievanceEvidence | None:
    if evidence_id:
        evidence = (
            db.query(models.GrievanceEvidence)
            .filter(
                models.GrievanceEvidence.grievance_id == grievance_id,
                models.GrievanceEvidence.id == evidence_id,
            )
            .first()
        )
        if evidence is None:
            raise HTTPException(
                status_code=404,
                detail=f"{expected_role.capitalize()} evidence was not found for this grievance.",
            )
        if (evidence.evidence_role or "general") != expected_role:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Evidence {evidence_id} is not marked as {expected_role} evidence."
                ),
            )
        return evidence

    return (
        db.query(models.GrievanceEvidence)
        .filter(
            models.GrievanceEvidence.grievance_id == grievance_id,
            models.GrievanceEvidence.evidence_role == expected_role,
        )
        .order_by(
            models.GrievanceEvidence.created_at.desc(),
            models.GrievanceEvidence.id.desc(),
        )
        .first()
    )


def _has_reuse_of_other_record(
    db: Session,
    selected: list[models.GrievanceEvidence],
) -> bool:
    hashes = [item.sha256 for item in selected if item.sha256]
    if not hashes:
        return False
    selected_ids = [item.id for item in selected]
    query = db.query(models.GrievanceEvidence.id).filter(
        models.GrievanceEvidence.sha256.in_(hashes)
    )
    if selected_ids:
        query = query.filter(~models.GrievanceEvidence.id.in_(selected_ids))
    return query.first() is not None


def apply_decision_to_grievance(
    grievance: models.Grievance,
    decision: VerificationDecision,
) -> bool:
    """Raise the existing human-review flag for suspicious/uncertain evidence."""
    return apply_human_review_requirement(grievance, decision)


def evaluate_grievance_evidence(
    db: Session,
    grievance: models.Grievance,
    *,
    evaluated_by: str,
    before_evidence_id: str | None = None,
    after_evidence_id: str | None = None,
) -> models.EvidenceVerificationAssessment:
    """Evaluate before/after evidence, persist the assessment, and audit it."""
    before = _resolve_evidence(
        db,
        grievance.grievance_id,
        before_evidence_id,
        EVIDENCE_ROLE_BEFORE,
    )
    after = _resolve_evidence(
        db,
        grievance.grievance_id,
        after_evidence_id,
        EVIDENCE_ROLE_AFTER,
    )

    selected = [item for item in (before, after) if item is not None]
    reused_from_other_record = _has_reuse_of_other_record(db, selected)
    decision = evaluate_field_verification(
        _load_signal(before),
        _load_signal(after),
        reused_from_other_record=reused_from_other_record,
    )
    flag_raised = apply_decision_to_grievance(grievance, decision)

    assessment = models.EvidenceVerificationAssessment(
        grievance_id=grievance.grievance_id,
        before_evidence_id=before.id if before is not None else None,
        after_evidence_id=after.id if after is not None else None,
        outcome=decision.outcome,
        reasons=list(decision.reasons),
        signals=dict(decision.signals),
        requires_human_review=decision.human_review_required,
        evaluated_by=evaluated_by,
    )

    try:
        db.add(assessment)
        db.add(
            models.AuditLog(
                action="EVIDENCE_VERIFICATION_COMPLETED",
                entity_type="grievance",
                entity_id=grievance.grievance_id,
                performed_by=evaluated_by,
                details=(
                    f"outcome={decision.outcome}; "
                    f"human_review_required={str(decision.human_review_required).lower()}; "
                    f"human_review_flag_raised={str(flag_raised).lower()}; "
                    f"reasons={','.join(decision.reasons) or 'NONE'}; "
                    f"before_evidence_id={assessment.before_evidence_id or 'NONE'}; "
                    f"after_evidence_id={assessment.after_evidence_id or 'NONE'}"
                ),
                status="SUCCESS",
            )
        )
        if flag_raised:
            db.add(
                models.AuditLog(
                    action="EVIDENCE_VERIFICATION_HUMAN_REVIEW_REQUIRED",
                    entity_type="grievance",
                    entity_id=grievance.grievance_id,
                    performed_by=evaluated_by,
                    details=(
                        f"outcome={decision.outcome}; "
                        f"reasons={','.join(decision.reasons) or 'NONE'}; "
                        "human review required before resolution; "
                        "no fraud determination has been made."
                    ),
                    status="SUCCESS",
                )
            )
        db.commit()
        db.refresh(assessment)
    except SQLAlchemyError as exc:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail="Unable to persist evidence verification result.",
        ) from exc
    return assessment


def get_latest_verification(
    db: Session, grievance_id: str
) -> models.EvidenceVerificationAssessment | None:
    return (
        db.query(models.EvidenceVerificationAssessment)
        .filter(models.EvidenceVerificationAssessment.grievance_id == grievance_id)
        .order_by(
            models.EvidenceVerificationAssessment.created_at.desc(),
            models.EvidenceVerificationAssessment.id.desc(),
        )
        .first()
    )


def list_verifications(
    db: Session,
    grievance_id: str,
    *,
    limit: int = 25,
) -> list[models.EvidenceVerificationAssessment]:
    return (
        db.query(models.EvidenceVerificationAssessment)
        .filter(models.EvidenceVerificationAssessment.grievance_id == grievance_id)
        .order_by(
            models.EvidenceVerificationAssessment.created_at.desc(),
            models.EvidenceVerificationAssessment.id.desc(),
        )
        .limit(max(1, min(limit, 100)))
        .all()
    )


def evidence_verification_resolution_blockers(
    db: Session,
    grievance: models.Grievance,
) -> list[str]:
    """Return E04 blockers for the latest verification outcome."""
    try:
        latest = get_latest_verification(db, grievance.grievance_id)
    except SQLAlchemyError as exc:
        db.rollback()
        raise HTTPException(
            status_code=503,
            detail="Unable to verify evidence requirements for resolution.",
        ) from exc
    if latest is None:
        return []
    return resolution_blockers_for_outcome(
        latest.outcome,
        bool(grievance.requires_human_review),
    )
