"""Extension 04: protected evidence field-verification endpoints.

Only authenticated ADMIN and DEPARTMENT_OFFICER principals with existing
grievance authorization can trigger or read verification results. Responses are
minimized: reason codes and comparison states are shown, while raw capture
coordinates and other grievances' identities are never returned.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from auth import AuthRole, AuthenticatedPrincipal, require_roles
from authz import get_authorized_grievance
from database import get_db
from evidence_verification import verification_message
from evidence_verification_schemas import (
    EvidenceVerificationRequest,
    EvidenceVerificationResponse,
)
from evidence_verification_service import (
    evaluate_grievance_evidence,
    list_verifications,
)

router = APIRouter(
    prefix="/admin/grievances",
    tags=["Evidence Field Verification (Extension 04)"],
)


def _serialize_assessment(
    assessment,
) -> EvidenceVerificationResponse:
    return EvidenceVerificationResponse(
        verification_id=assessment.id,
        grievance_id=assessment.grievance_id,
        before_evidence_id=assessment.before_evidence_id,
        after_evidence_id=assessment.after_evidence_id,
        outcome=assessment.outcome,
        reasons=list(assessment.reasons or []),
        message=verification_message(assessment.outcome),
        human_review_required=bool(assessment.requires_human_review),
        signals=dict(assessment.signals or {}),
        evaluated_by=assessment.evaluated_by,
        created_at=assessment.created_at,
    )


@router.post(
    "/{grievance_id}/evidence/verify",
    response_model=EvidenceVerificationResponse,
)
def verify_grievance_evidence(
    grievance_id: str,
    request: EvidenceVerificationRequest | None = None,
    principal: AuthenticatedPrincipal = Depends(
        require_roles(AuthRole.ADMIN, AuthRole.DEPARTMENT_OFFICER)
    ),
    db: Session = Depends(get_db),
) -> EvidenceVerificationResponse:
    """Run advisory E04 field verification and persist the audit record."""
    grievance = get_authorized_grievance(db, grievance_id, principal)
    payload = request or EvidenceVerificationRequest()
    assessment = evaluate_grievance_evidence(
        db,
        grievance,
        evaluated_by=principal.username,
        before_evidence_id=payload.before_evidence_id,
        after_evidence_id=payload.after_evidence_id,
    )
    return _serialize_assessment(assessment)


@router.get(
    "/{grievance_id}/evidence/verifications",
    response_model=list[EvidenceVerificationResponse],
)
def list_grievance_evidence_verifications(
    grievance_id: str,
    principal: AuthenticatedPrincipal = Depends(
        require_roles(AuthRole.ADMIN, AuthRole.DEPARTMENT_OFFICER)
    ),
    db: Session = Depends(get_db),
) -> list[EvidenceVerificationResponse]:
    """List private verification history, newest first, for authorized staff."""
    get_authorized_grievance(db, grievance_id, principal)
    assessments = list_verifications(db, grievance_id)
    return [_serialize_assessment(item) for item in assessments]
