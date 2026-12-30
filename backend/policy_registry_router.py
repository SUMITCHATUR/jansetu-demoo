"""Admin endpoints for the versioned policy registry (Extension 01).

Separate from the legacy ``/admin/policy/master/*`` endpoints, which remain
unchanged. All routes require ADMIN and are disabled under JUDGING_MODE,
mirroring the existing re-evaluation guard.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

import models
from auth import AuthenticatedPrincipal, require_admin
from database import get_db
from execution_modes import JUDGING_MODE, execution_mode
from policy_registry import (
    PolicyApplication,
    PolicyRegistryError,
    PolicySnapshot,
    PolicyVersionConflictError,
)
from versioned_policy_importer import (
    SnapshotValidationError,
    activate_snapshot,
    activation_history_payload,
    get_active_snapshot,
    validate_snapshot,
)
from policy_application import (  # noqa: E402
    DEFAULT_BATCH_LIMIT,
    MAX_BATCH_LIMIT,
    MAX_PREVIEW_ITEMS,
    PolicyApplicationError,
    apply_policy_to_grievance,
    get_active_snapshot_for_application,
    get_grievance_for_update,
    list_applications,
    load_snapshot_policy,
    open_grievances_query,
    preview_grievance,
)

router = APIRouter(tags=["Versioned Policy Registry"])
logger = logging.getLogger(__name__)


class SnapshotFilesRequest(BaseModel):
    version: str = Field(min_length=2, max_length=20)
    files: dict[str, str]


class SnapshotImportRequest(SnapshotFilesRequest):
    idempotency_key: str = Field(min_length=8, max_length=180)


class SnapshotIssueResponse(BaseModel):
    file: str
    row: int
    column: str
    code: str
    message: str


class SnapshotValidationResponse(BaseModel):
    valid: bool
    issue_count: int
    issues: list[SnapshotIssueResponse]


class ActivationResponse(BaseModel):
    version: str
    previous_version: str | None
    activated_at: datetime
    activated_by: str
    idempotency_key: str
    manifest_sha256: str


class ActivePolicyResponse(BaseModel):
    version: str
    manifest_sha256: str
    activated_at: datetime
    activated_by: str
    snapshot_created_at: datetime
    snapshot_created_by: str


class ActivationHistoryItem(BaseModel):
    version: str
    previous_version: str | None
    activated_at: datetime
    activated_by: str
    idempotency_key: str
    snapshot_id: int


class PolicyPreviewRequest(BaseModel):
    grievance_ids: list[str] | None = Field(default=None, max_length=MAX_PREVIEW_ITEMS)
    open_only: bool = True
    limit: int = Field(default=MAX_PREVIEW_ITEMS, ge=1, le=MAX_PREVIEW_ITEMS)


class PolicyApplyRequest(BaseModel):
    grievance_id: str = Field(min_length=1, max_length=30)
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=180)


class PolicyBatchApplyRequest(BaseModel):
    limit: int = Field(default=DEFAULT_BATCH_LIMIT, ge=1, le=MAX_BATCH_LIMIT)
    grievance_ids: list[str] | None = Field(default=None, max_length=MAX_BATCH_LIMIT)


class PolicyApplicationItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    grievance_id: str
    policy_version: str
    outcome: str
    previous_department_id: str | None
    effective_department_id: str | None
    previous_sla_days: int | None
    effective_sla_days: int | None
    previous_due_at: datetime | None
    new_due_at: datetime | None
    requires_human_review: bool
    review_reason: str | None
    applied_by: str
    applied_at: datetime
    idempotency_key: str | None


def _registry_unavailable(exc: SQLAlchemyError) -> HTTPException:
    logger.warning("Policy registry unavailable (%s).", type(exc).__name__)
    return HTTPException(
        status_code=503,
        detail="Policy registry is not available in this environment.",
    )


def _guard_judging() -> None:
    if execution_mode() == JUDGING_MODE:
        raise HTTPException(status_code=404, detail="Not found")


@router.post(
    "/admin/policy-registry/validate",
    response_model=SnapshotValidationResponse,
)
def validate_policy_snapshot(
    payload: SnapshotFilesRequest,
    principal: AuthenticatedPrincipal = Depends(require_admin),
) -> SnapshotValidationResponse:
    """Validate a complete four-file snapshot without touching the database."""
    _guard_judging()
    report = validate_snapshot(payload.files)
    return SnapshotValidationResponse(**report.as_dict())


@router.post(
    "/admin/policy-registry/import",
    response_model=ActivationResponse,
    status_code=201,
)
def import_and_activate_policy_snapshot(
    payload: SnapshotImportRequest,
    principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ActivationResponse:
    """Validate, register and atomically activate a complete snapshot."""
    _guard_judging()
    try:
        history = activate_snapshot(
            db,
            version=payload.version,
            files=payload.files,
            activated_by=principal.username,
            idempotency_key=payload.idempotency_key,
        )
        snapshot = (
            db.query(PolicySnapshot)
            .filter(PolicySnapshot.id == history.snapshot_id)
            .one()
        )
        manifest_sha256 = snapshot.manifest_sha256
        db.commit()
    except SnapshotValidationError as exc:
        db.rollback()
        raise HTTPException(
            status_code=422,
            detail={"message": str(exc), "issues": exc.report.as_dict()["issues"]},
        ) from exc
    except PolicyVersionConflictError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PolicyRegistryError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _registry_unavailable(exc) from exc

    return ActivationResponse(
        version=history.version,
        previous_version=history.previous_version,
        activated_at=history.activated_at,
        activated_by=history.activated_by,
        idempotency_key=history.idempotency_key,
        manifest_sha256=manifest_sha256,
    )


@router.get(
    "/admin/policy-registry/active",
    response_model=ActivePolicyResponse,
)
def get_active_policy_version(
    principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ActivePolicyResponse:
    """Return the currently active policy version, or 404 if none."""
    _guard_judging()
    try:
        active = get_active_snapshot(db)
    except SQLAlchemyError as exc:
        raise _registry_unavailable(exc) from exc
    if active is None:
        raise HTTPException(status_code=404, detail="No active policy version.")
    return ActivePolicyResponse(**active)


@router.get(
    "/admin/policy-registry/history",
    response_model=list[ActivationHistoryItem],
)
def get_policy_activation_history(
    principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> list[ActivationHistoryItem]:
    """Return the append-only policy activation history."""
    _guard_judging()
    try:
        return [ActivationHistoryItem(**row) for row in activation_history_payload(db)]
    except SQLAlchemyError as exc:
        raise _registry_unavailable(exc) from exc


# ---------------------------------------------------------------------------
# Phase 3: apply active policy to existing grievances
# ---------------------------------------------------------------------------


def _active_policy_or_409(db: Session):
    try:
        return get_active_snapshot_for_application(db)
    except PolicyApplicationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        raise _registry_unavailable(exc) from exc


@router.post(
    "/admin/policy-registry/preview",
    response_model=dict,
)
def preview_policy_application(
    payload: PolicyPreviewRequest,
    principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Dry-run: show effective policy per grievance without any writes."""
    _guard_judging()
    snapshot, policy = _active_policy_or_409(db)
    try:
        if payload.grievance_ids:
            grievances = [
                get_grievance_for_update(db, gid) for gid in payload.grievance_ids
            ]
        elif payload.open_only:
            grievances = open_grievances_query(db).limit(payload.limit).all()
        else:
            grievances = (
                db.query(models.Grievance)
                .order_by(models.Grievance.created_at.asc())
                .limit(payload.limit)
                .all()
            )
    except PolicyApplicationError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        raise _registry_unavailable(exc) from exc

    return {
        "policy_version": snapshot.version,
        "count": len(grievances),
        "items": [preview_grievance(db, g, policy) for g in grievances],
    }


@router.post(
    "/admin/policy-registry/apply",
    response_model=PolicyApplicationItem,
    status_code=201,
)
def apply_policy_single(
    payload: PolicyApplyRequest,
    principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> PolicyApplicationItem:
    """Apply the active policy snapshot to one grievance (idempotent)."""
    _guard_judging()
    snapshot, policy = _active_policy_or_409(db)
    try:
        grievance = get_grievance_for_update(db, payload.grievance_id)
        application = apply_policy_to_grievance(
            db,
            grievance,
            snapshot,
            policy,
            applied_by=principal.username,
            idempotency_key=payload.idempotency_key,
        )
        db.commit()
        db.refresh(application)
    except PolicyApplicationError as exc:
        db.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _registry_unavailable(exc) from exc
    return PolicyApplicationItem.model_validate(application)


@router.post(
    "/admin/policy-registry/apply-batch",
    response_model=dict,
)
def apply_policy_batch(
    payload: PolicyBatchApplyRequest,
    principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Bounded batch application over open grievances (or explicit IDs)."""
    _guard_judging()
    snapshot, policy = _active_policy_or_409(db)
    try:
        if payload.grievance_ids:
            grievances = [
                get_grievance_for_update(db, gid)
                for gid in payload.grievance_ids[: payload.limit]
            ]
        else:
            # Batch applies only pending cases: grievances already evaluated
            # under this policy version are skipped, keeping repeated
            # open-case batches idempotent.
            already_applied = {
                row[0]
                for row in db.query(PolicyApplication.grievance_id)
                .filter(PolicyApplication.policy_version == snapshot.version)
                .all()
            }
            grievances = [
                g
                for g in open_grievances_query(db).limit(payload.limit * 4).all()
                if g.grievance_id not in already_applied
            ][: payload.limit]

        results = []
        for grievance in grievances:
            application = apply_policy_to_grievance(
                db,
                grievance,
                snapshot,
                policy,
                applied_by=principal.username,
            )
            results.append(
                {
                    "grievance_id": grievance.grievance_id,
                    "application_id": application.id,
                    "outcome": application.outcome,
                    "effective_department_id": application.effective_department_id,
                    "effective_sla_days": application.effective_sla_days,
                    "requires_human_review": application.requires_human_review,
                }
            )
        db.commit()
    except PolicyApplicationError as exc:
        db.rollback()
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SQLAlchemyError as exc:
        db.rollback()
        raise _registry_unavailable(exc) from exc

    return {
        "policy_version": snapshot.version,
        "processed": len(results),
        "results": results,
    }


@router.get(
    "/admin/policy-registry/applications",
    response_model=list[PolicyApplicationItem],
)
def get_policy_applications(
    grievance_id: str | None = None,
    policy_version: str | None = None,
    limit: int = 200,
    principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> list[PolicyApplicationItem]:
    """Return policy application history (newest first)."""
    _guard_judging()
    try:
        rows = list_applications(
            db,
            grievance_id=grievance_id,
            policy_version=policy_version,
            limit=min(limit, 500),
        )
    except SQLAlchemyError as exc:
        raise _registry_unavailable(exc) from exc
    return [PolicyApplicationItem.model_validate(row) for row in rows]
