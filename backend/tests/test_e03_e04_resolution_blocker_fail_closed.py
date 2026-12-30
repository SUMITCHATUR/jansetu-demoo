from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError

import main
from auth import AuthRole, AuthenticatedPrincipal
from evidence_verification import resolution_blockers_for_outcome
from evidence_verification_service import (
    evidence_verification_resolution_blockers,
)


class FailingQuerySession:
    def __init__(self):
        self.rollback_count = 0

    def query(self, *_args, **_kwargs):
        raise SQLAlchemyError("isolated query failure")

    def rollback(self):
        self.rollback_count += 1


def _unresolved_grievance(*, requires_human_review=False, review_reason=None):
    return SimpleNamespace(
        grievance_id="GRV-TEST-EVIDENCE",
        status="In Progress",
        task_mode="SINGLE",
        sensitive=False,
        identity_hiding_required=False,
        requires_human_review=requires_human_review,
        review_reason=review_reason,
    )


def test_query_failure_raises_and_preserves_review():
    db = FailingQuerySession()
    grievance = _unresolved_grievance(
        requires_human_review=True,
        review_reason="E04 evidence verification requires human review.",
    )

    with pytest.raises(HTTPException) as error:
        evidence_verification_resolution_blockers(db, grievance)

    assert error.value.status_code == 503
    assert "Unable to verify evidence requirements" in error.value.detail
    assert db.rollback_count == 1
    assert grievance.requires_human_review is True
    assert grievance.review_reason == "E04 evidence verification requires human review."


@pytest.mark.parametrize(
    "evidence_outcome",
    [None, "NEEDS_MORE_EVIDENCE"],
)
def test_resolution_query_failure_never_resolves_without_review_flag(
    monkeypatch,
    evidence_outcome,
):
    db = FailingQuerySession()
    if evidence_outcome is not None:
        assert resolution_blockers_for_outcome(evidence_outcome, False)
    grievance = _unresolved_grievance()
    monkeypatch.setattr(
        main,
        "get_authorized_grievance",
        lambda _db, _grievance_id, _principal: grievance,
    )
    monkeypatch.setattr(
        main,
        "resolution_evidence_blockers",
        lambda _db, _grievance: [],
    )
    principal = AuthenticatedPrincipal(
        user_id=1,
        username="test.admin",
        role=AuthRole.ADMIN,
        department_id=None,
    )

    with pytest.raises(HTTPException) as error:
        main.update_grievance_status(
            grievance.grievance_id,
            main.GrievanceStatusUpdate(new_status="Resolved"),
            principal=principal,
            db=db,
        )

    assert error.value.status_code == 503
    assert grievance.status == "In Progress"
    assert grievance.requires_human_review is False
    assert db.rollback_count == 1
