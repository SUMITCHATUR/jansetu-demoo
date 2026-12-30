from __future__ import annotations

from typing import Any


URGENT_REPORTED_LEVEL = 4


def mark_urgent_human_review(db: Any, models_module: Any, grievance: Any) -> bool:
    if getattr(grievance, "priority_assessment", None) is None:
        return False
    urgency = grievance.priority_assessment.get("urgency", {})
    if urgency.get("value") != URGENT_REPORTED_LEVEL:
        return False

    reason = (
        "Citizen-reported immediate danger requires human attention; "
        "this report is advisory and not independently verified."
    )
    previous_reason = grievance.review_reason
    grievance.requires_human_review = True
    grievance.review_reason = (
        f"{previous_reason}; {reason}" if previous_reason else reason
    )
    if grievance.assigned_officer:
        grievance.assigned_officer = None
        grievance.officer_assignment_status = "HUMAN_REVIEW_PENDING"

    old_status = grievance.status
    if old_status != "Under Review":
        grievance.status = "Under Review"
        db.add(
            models_module.StatusHistory(
                grievance_pk=grievance.id,
                old_status=old_status,
                new_status="Under Review",
                changed_by="Extension E05",
                note=reason,
            )
        )

    db.add(
        models_module.AuditLog(
            action="URGENT_CITIZEN_REPORT_HUMAN_REVIEW",
            entity_type="grievance",
            entity_id=grievance.grievance_id,
            performed_by="Extension E05",
            details=reason,
            status="SUCCESS",
        )
    )
    db.add(
        models_module.Notification(
            idempotency_key=f"e05-urgent-human-review:{grievance.grievance_id}",
            grievance_id=grievance.grievance_id,
            recipient_role="HumanReviewDesk",
            recipient_name="District Human Review Queue",
            channel="IN_APP",
            delivery_status="DELIVERED_DEV_MOCK",
            message=f"[DEV MOCK] Urgent citizen report {grievance.grievance_id} requires human attention.",
            payload={
                "trigger": "CITIZEN_REPORTED_IMMEDIATE_URGENCY",
                "human_review_required": True,
            },
        )
    )
    return True
