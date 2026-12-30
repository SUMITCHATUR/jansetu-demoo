from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from citizen_followup import mark_urgent_human_review
from intake_confirmation import consume_confirmation
from schemas import GrievanceCreate


class CollectingSession:
    def __init__(self):
        self.added = []

    def add(self, item):
        self.added.append(item)


class FakeModel:
    def __init__(self, **values):
        self.__dict__.update(values)


def fake_models():
    return SimpleNamespace(
        StatusHistory=FakeModel,
        AuditLog=FakeModel,
        Notification=FakeModel,
    )


def test_urgent_citizen_report_routes_to_human_attention_without_resolving():
    db = CollectingSession()
    grievance = SimpleNamespace(
        priority_assessment={"urgency": {"value": 4}},
        review_reason=None,
        assigned_officer="Officer 1",
        officer_assignment_status="ASSIGNED",
        status="Assigned",
        id=7,
        grievance_id="GRV-E05-URGENT",
    )

    assert mark_urgent_human_review(db, fake_models(), grievance)
    assert grievance.requires_human_review is True
    assert grievance.status == "Under Review"
    assert grievance.assigned_officer is None
    assert grievance.officer_assignment_status == "HUMAN_REVIEW_PENDING"
    assert any(getattr(item, "action", None) == "URGENT_CITIZEN_REPORT_HUMAN_REVIEW" for item in db.added)
    assert any(getattr(item, "recipient_role", None) == "HumanReviewDesk" for item in db.added)


def test_urgent_case_remains_under_review_without_citizen_followup():
    db = CollectingSession()
    grievance = SimpleNamespace(
        priority_assessment={"urgency": {"value": 4}},
        review_reason=None,
        assigned_officer=None,
        officer_assignment_status=None,
        status="Registered",
        id=8,
        grievance_id="GRV-E05-SILENT",
    )

    mark_urgent_human_review(db, fake_models(), grievance)

    assert grievance.status == "Under Review"
    assert grievance.status != "Resolved"
    assert grievance.requires_human_review is True


def test_missing_confirmation_is_not_consent_to_register():
    submission = GrievanceCreate(
        complaint_text="A citizen report that has not been explicitly confirmed.",
        location="Ward 4",
    )

    with pytest.raises(HTTPException) as error:
        consume_confirmation(None, submission, None)

    assert error.value.status_code == 403
