from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session, load_only

import models
from auth import AuthenticatedPrincipal, AuthRole, require_roles
from database import get_db
from recurring_hotspots import (
    DEFAULT_LOOKBACK_DAYS,
    analyze_recurring_hotspots,
)


router = APIRouter(tags=["Extension E06 Recurring Hotspots"])
_HOTSPOT_ROLES = require_roles(AuthRole.ADMIN, AuthRole.COLLECTOR)


def collector_district_scope(principal: AuthenticatedPrincipal) -> str | None:
    if principal.role is not AuthRole.COLLECTOR:
        return None
    district_id = (principal.district_id or "").strip()
    if not district_id:
        raise HTTPException(status_code=401, detail="District association is required.")
    return district_id


@router.get("/admin/recurring-hotspots")
def recurring_hotspots(
    lookback_days: int = Query(DEFAULT_LOOKBACK_DAYS, ge=30, le=3650),
    principal: AuthenticatedPrincipal = Depends(_HOTSPOT_ROLES),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    district_id = collector_district_scope(principal)
    cutoff = datetime.now(timezone.utc) - timedelta(days=lookback_days)
    query = (
        db.query(models.Grievance)
        .options(
            load_only(
                models.Grievance.grievance_id,
                models.Grievance.category,
                models.Grievance.category_id,
                models.Grievance.location,
                models.Grievance.district_id,
                models.Grievance.created_at,
            )
        )
        .filter(models.Grievance.created_at >= cutoff)
    )
    if district_id is not None:
        query = query.filter(
            models.Grievance.district_id == district_id,
            models.Grievance.sensitive.is_(False),
            models.Grievance.identity_hiding_required.is_(False),
        )
    grievances = query.order_by(models.Grievance.created_at.asc()).all()

    grievance_ids = [grievance.grievance_id for grievance in grievances]
    incident_group_by_grievance: dict[str, str] = {}
    if grievance_ids:
        relation_rows = (
            db.query(
                models.ComplaintIncidentRelation.grievance_id,
                models.IncidentGroup.group_id,
            )
            .join(
                models.IncidentGroup,
                models.IncidentGroup.id
                == models.ComplaintIncidentRelation.incident_group_pk,
            )
            .filter(models.ComplaintIncidentRelation.grievance_id.in_(grievance_ids))
            .all()
        )
        incident_group_by_grievance = {
            grievance_id: group_id for grievance_id, group_id in relation_rows
        }

    return analyze_recurring_hotspots(
        grievances,
        incident_group_by_grievance,
        lookback_days=lookback_days,
    )
