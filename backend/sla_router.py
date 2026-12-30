import logging
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

import models
from auth import AuthenticatedPrincipal, AuthRole, require_admin, require_roles
from authz import get_authorized_grievance
from database import get_db
from observability import observation, persist_and_flush_trace_run, workflow_trace
from sla_monitoring import (
    get_sla_grievance_detail,
    get_sla_overview,
    list_sla_alerts,
    list_sla_escalations,
    run_sla_evaluations,
)


router = APIRouter(tags=["Phase 17 SLA Monitoring"])
logger = logging.getLogger("dragon_breath.sla_router")


def _collector_district_scope(principal: AuthenticatedPrincipal) -> str | None:
    if principal.role is not AuthRole.COLLECTOR:
        return None
    district_id = (principal.district_id or "").strip()
    if not district_id:
        raise HTTPException(
            status_code=401,
            detail="District association is required.",
        )
    return district_id


@router.get("/admin/sla/overview")
def sla_overview(
    department: str | None = None,
    status: str | None = None,
    risk_level: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    principal: AuthenticatedPrincipal = Depends(
        require_roles(AuthRole.ADMIN, AuthRole.COLLECTOR)
    ),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    district_id = _collector_district_scope(principal)
    result = get_sla_overview(
        db,
        department=department,
        status=status,
        risk_level=risk_level,
        date_from=date_from,
        date_to=date_to,
        district_id=district_id,
    )
    if principal.role is AuthRole.COLLECTOR:
        return {
            key: value
            for key, value in result.items()
            if key not in {"grievances", "upcoming_deadlines", "overdue_grievances"}
        }
    return result


@router.get("/admin/sla/alerts")
def sla_alerts(
    limit: int = 200,
    department: str | None = None,
    status: str | None = None,
    risk_level: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    principal: AuthenticatedPrincipal = Depends(
        require_roles(AuthRole.ADMIN, AuthRole.COLLECTOR)
    ),
    db: Session = Depends(get_db),
) -> Any:
    district_id = _collector_district_scope(principal)
    alerts = list_sla_alerts(
        db,
        limit=limit,
        department=department,
        status=status,
        risk_level=risk_level,
        date_from=date_from,
        date_to=date_to,
        district_id=district_id,
    )
    if principal.role is AuthRole.ADMIN:
        return alerts
    aggregates: dict[tuple[str, str, str], int] = {}
    for alert in alerts:
        key = (
            alert["department"] or "Unassigned",
            alert["alert_type"],
            alert["alert_status"],
        )
        aggregates[key] = aggregates.get(key, 0) + 1
    return [
        {
            "department": department,
            "alert_type": alert_type,
            "alert_status": alert_status,
            "count": count,
        }
        for (department, alert_type, alert_status), count in sorted(aggregates.items())
    ]


@router.get("/admin/sla/escalations")
def sla_escalations(
    limit: int = 200,
    department: str | None = None,
    status: str | None = None,
    risk_level: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    principal: AuthenticatedPrincipal = Depends(
        require_roles(AuthRole.ADMIN, AuthRole.COLLECTOR)
    ),
    db: Session = Depends(get_db),
) -> Any:
    district_id = _collector_district_scope(principal)
    escalations = list_sla_escalations(
        db,
        limit=limit,
        department=department,
        status=status,
        risk_level=risk_level,
        date_from=date_from,
        date_to=date_to,
        district_id=district_id,
    )
    if principal.role is AuthRole.ADMIN:
        return escalations
    aggregates: dict[tuple[str, str, str], int] = {}
    for escalation in escalations:
        key = (
            escalation["department"] or "Unassigned",
            escalation["escalation_level"],
            escalation["notification_status"],
        )
        aggregates[key] = aggregates.get(key, 0) + 1
    return [
        {
            "department": department,
            "escalation_level": level,
            "notification_status": notification_status,
            "count": count,
        }
        for (department, level, notification_status), count in sorted(aggregates.items())
    ]


@router.get(
    "/admin/sla/grievances/{grievance_id}",
)
def sla_grievance_detail(
    grievance_id: str,
    principal: AuthenticatedPrincipal = Depends(
        require_roles(AuthRole.ADMIN, AuthRole.DEPARTMENT_OFFICER)
    ),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    get_authorized_grievance(db, grievance_id, principal)
    result = get_sla_grievance_detail(
        db,
        grievance_id,
        department_id=(
            principal.department_id
            if (
                principal.role is AuthRole.DEPARTMENT_OFFICER
                and not principal.universal_department_access
            )
            else None
        ),
        district_id=(
            principal.district_id
            if (
                principal.role is AuthRole.COLLECTOR
                or (
                    principal.role is AuthRole.DEPARTMENT_OFFICER
                    and principal.universal_department_access
                )
            )
            else None
        ),
    )
    if result is None:
        raise HTTPException(status_code=404, detail="Grievance not found")
    if principal.role is AuthRole.DEPARTMENT_OFFICER:
        result.pop("assigned_officer", None)
        result["events"] = [
            {
                key: value
                for key, value in event.items()
                if key != "details"
            }
            for event in result["events"]
        ]
        result["alerts"] = [
            {
                key: value
                for key, value in alert.items()
                if key not in {"message", "acknowledged_by"}
            }
            for alert in result["alerts"]
        ]
        result["escalations"] = []
    return result


@router.post("/admin/sla/evaluate")
def evaluate_sla_now(
    _principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        with workflow_trace(
            workflow_type="sla_manual",
            trace_name="JanSetu AI SLA Evaluation",
        ) as trace_run:
            with observation("SLA Evaluation") as sla_observation:
                result = run_sla_evaluations(db)
                sla_observation.update(
                    metadata={
                        "record_count": result["evaluated_count"],
                        "sla_state": list(result["counts"].keys()),
                        "status": "COMPLETED",
                    }
                )
        if trace_run.trace_id:
            try:
                persist_and_flush_trace_run(db, models, trace_run)
            except Exception as exc:
                db.rollback()
                logger.warning(
                    "Could not persist SLA observability reference (%s).",
                    type(exc).__name__,
                )
        return result
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Manual SLA evaluation failed")
        raise HTTPException(status_code=500, detail="Unable to evaluate active SLA records") from exc


@router.post("/admin/sla/alerts/{alert_id}/acknowledge")
def acknowledge_sla_alert(
    alert_id: int,
    principal: AuthenticatedPrincipal = Depends(require_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    alert = (
        db.query(models.SLAAlert)
        .filter(models.SLAAlert.id == alert_id)
        .with_for_update()
        .first()
    )
    if alert is None:
        raise HTTPException(status_code=404, detail="SLA alert not found")
    if alert.alert_status != "ACKNOWLEDGED":
        alert.alert_status = "ACKNOWLEDGED"
        alert.acknowledged_by = principal.username
        alert.acknowledged_at = datetime.now(timezone.utc)
        db.add(
            models.AuditLog(
                action="SLA_ALERT_ACKNOWLEDGED",
                entity_type="sla_alert",
                entity_id=str(alert.id),
                performed_by=principal.username,
                details=f"grievance_id={alert.grievance_id}; alert_type={alert.alert_type}",
                status="SUCCESS",
            )
        )
    try:
        db.commit()
        db.refresh(alert)
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("SLA alert acknowledgement failed for alert %s", alert_id)
        raise HTTPException(status_code=500, detail="Unable to acknowledge SLA alert") from exc
    return {
        "id": alert.id,
        "grievance_id": alert.grievance_id,
        "alert_type": alert.alert_type,
        "alert_status": alert.alert_status,
        "acknowledged_by": alert.acknowledged_by,
        "acknowledged_at": alert.acknowledged_at,
    }
