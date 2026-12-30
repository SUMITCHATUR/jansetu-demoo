import asyncio
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_AI_AGENTS_DIR = _BACKEND_DIR.parent / "ai-agents"
for _path in (str(_BACKEND_DIR), str(_AI_AGENTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import authz  # noqa: E402
import main  # noqa: E402
import models  # noqa: E402
from intake_confirmation import (  # noqa: E402
    _digest,
    _submission_payload,
    consume_confirmation,
)
from schemas import (  # noqa: E402
    GrievanceCreate,
    GrievanceDetailResponse,
)


_ASSESSMENT = {
    "complaint_summary": "Water is unavailable in Ward 4; call 9876543210.",
    "sentiment": "NEGATIVE",
    "ai_suggested_category": "Water issue reported by 9876543210",
    "category_confidence_estimate": 0.81,
}
_TOKEN = "server-issued-test-confirmation-token"


def test_officer_assessment_omits_model_category_and_masks_summary():
    grievance = SimpleNamespace(
        grievance_id="PRIVACY-001",
        complaint_text="Water is unavailable in Ward 4.",
        location="Ward 4",
        category="Water Supply",
        status="Assigned",
        policy_status="APPROVED",
        category_id="WATER-001",
        department_id="WATER-DEPT",
        department="Water Department",
        sla_days=3,
        due_at=None,
        sla_status="ON_TRACK",
        created_at=datetime.now(timezone.utc),
        ai_intake_assessment=_ASSESSMENT,
    )

    response = authz.officer_grievance_detail_response(grievance)
    assessment = response.model_dump()["ai_intake_assessment"]

    assert assessment["sentiment"] == "NEGATIVE"
    assert assessment["category_confidence_estimate"] == 0.81
    assert "ai_suggested_category" not in assessment
    assert "9876543210" not in assessment["complaint_summary"]


def test_admin_assessment_schema_retains_original_category():
    response = GrievanceDetailResponse.model_validate(
        {
            "grievance_id": "ADMIN-001",
            "complaint_text": "Water is unavailable in Ward 4.",
            "location": "Ward 4",
            "category": "Water Supply",
            "department": "Water Department",
            "status": "Assigned",
            "sensitive": False,
            "created_at": datetime.now(timezone.utc),
            "ai_intake_assessment": _ASSESSMENT,
        }
    )
    assert response.ai_intake_assessment.model_dump()["ai_suggested_category"] == (
        "Water issue reported by 9876543210"
    )


class _MemoryQuery:
    def __init__(self, session, target):
        self.session = session
        self.target = target

    def filter(self, *_conditions):
        return self

    def with_for_update(self):
        self.session.row_lock_requested = True
        return self

    def one_or_none(self):
        if self.target is models.IntakeDraftConfirmation:
            return self.session.record
        return None

    def order_by(self, *_expressions):
        return self

    def first(self):
        return None


class _TransactionAwareSession:
    def __init__(self, record):
        self.record = record
        self.commit_count = 0
        self.rollback_count = 0
        self.row_lock_requested = False
        self.pending = []
        self.committed_grievances = []
        self._committed_confirmation = self._confirmation_state()

    def _confirmation_state(self):
        return {
            "consumed_at": self.record.consumed_at,
            "ai_intake_assessment": deepcopy(self.record.ai_intake_assessment),
        }

    def query(self, target):
        return _MemoryQuery(self, target)

    def add(self, item):
        self.pending.append(item)
        if isinstance(item, models.Grievance):
            item.id = len(self.committed_grievances) + 1
            item.created_at = item.created_at or datetime.now(timezone.utc)

    def flush(self):
        return None

    def refresh(self, _item):
        return None

    def commit(self):
        self.commit_count += 1
        self.committed_grievances.extend(
            item for item in self.pending if isinstance(item, models.Grievance)
        )
        self.pending.clear()
        self._committed_confirmation = self._confirmation_state()

    def rollback(self):
        self.rollback_count += 1
        self.record.consumed_at = self._committed_confirmation["consumed_at"]
        self.record.ai_intake_assessment = deepcopy(
            self._committed_confirmation["ai_intake_assessment"]
        )
        self.pending.clear()

    @contextmanager
    def begin_nested(self):
        yield self


class _Observation:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def update(self, **_kwargs):
        return None


class _Workflow:
    def __init__(self, *, fail_first=False):
        self.fail_first = fail_first
        self.calls = 0

    def run(self, _policy_input, _master_entries, *, grievance, **_kwargs):
        self.calls += 1
        if self.fail_first and self.calls == 1:
            raise RuntimeError("simulated policy workflow failure")

        grievance.category = "Water Supply"
        grievance.department = "Water Department"
        grievance.policy_status = "APPROVED"
        grievance.status = "Assigned"
        grievance.sensitive = False
        grievance.identity_hiding_required = False
        grievance.requires_human_review = False
        grievance.assigned_officer = None
        grievance.sla_days = 3
        return {
            "decision": SimpleNamespace(
                policy_status="APPROVED",
                requires_human_review=False,
            )
        }


def _confirmed_submission_and_session():
    submission = GrievanceCreate.model_validate(
        {
            "complaint_text": "Water is unavailable in Ward 4.",
            "location": "Ward 4",
            "suggested_category": "No water supply",
            "intake_session_id": "UNIT-INTAKE-001",
            "ai_intake_assessment": {
                "complaint_summary": "CLIENT-FORGED",
                "sentiment": "POSITIVE",
                "ai_suggested_category": "CLIENT-FORGED",
                "category_confidence_estimate": 1.0,
            },
        }
    )
    assert "ai_intake_assessment" not in submission.model_dump()

    record = SimpleNamespace(
        session_id=submission.intake_session_id,
        revision=4,
        draft_version="a" * 64,
        draft_payload_hash="b" * 64,
        confirmation_token_hash=_digest(_TOKEN),
        confirmed_payload_hash=_digest(_submission_payload(submission)),
        expires_at=datetime.now(timezone.utc) + timedelta(minutes=5),
        consumed_at=None,
        ai_intake_assessment=deepcopy(_ASSESSMENT),
    )
    return submission, record, _TransactionAwareSession(record)


def _install_registration_fakes(
    monkeypatch,
    submission,
    token,
    *,
    store_evidence,
    workflow,
):
    async def parse_submission(_request):
        return submission, []

    @contextmanager
    def fake_trace(**kwargs):
        yield SimpleNamespace(
            trace_id=None,
            workflow_execution_id=None,
            session_id=kwargs.get("session_id"),
            model_name=kwargs.get("model_name"),
        )

    def fake_workflow_factory():
        return workflow

    monkeypatch.setattr(main, "_parse_grievance_submission", parse_submission)
    monkeypatch.setattr(main, "trusted_demo_scenario_key", lambda _request: None)
    monkeypatch.setattr(main, "store_prepared_evidence", store_evidence)
    monkeypatch.setattr(main, "generate_tracking_credential", lambda: "tracking-token")
    monkeypatch.setattr(main, "hash_tracking_credential", lambda _value: "tracking-hash")
    monkeypatch.setattr(
        main,
        "assess_priority",
        lambda **_kwargs: {
            "rubric_version": "test",
            "assessment_status": "INCOMPLETE",
            "total_score": None,
            "priority_band": None,
        },
    )
    monkeypatch.setattr(main, "parent_trace_context", lambda *_args: None)
    monkeypatch.setattr(main, "workflow_trace", fake_trace)
    monkeypatch.setattr(main, "observation", lambda *_args, **_kwargs: _Observation())
    monkeypatch.setattr(main, "get_active_master_entries", lambda *_args: [])
    monkeypatch.setattr(main, "get_active_master_provenance", lambda *_args: {})
    monkeypatch.setattr(main, "get_policy_workflow", fake_workflow_factory)
    monkeypatch.setattr(main, "evaluate_sla_grievance", lambda *_args: "ON_TRACK")
    return SimpleNamespace(headers={"X-Intake-Confirmation": token})


def test_evidence_failure_rolls_back_consumption_and_allows_retry(monkeypatch):
    submission, record, session = _confirmed_submission_and_session()
    workflow = _Workflow()
    store_calls = 0

    def store_evidence(_items):
        nonlocal store_calls
        store_calls += 1
        if store_calls == 1:
            raise OSError("simulated private evidence storage failure")
        return []

    request = _install_registration_fakes(
        monkeypatch,
        submission,
        _TOKEN,
        store_evidence=store_evidence,
        workflow=workflow,
    )

    with pytest.raises(HTTPException) as storage_error:
        asyncio.run(main.create_grievance(request, session))

    assert storage_error.value.status_code == 503
    assert session.rollback_count == 1
    assert session.commit_count == 0
    assert record.consumed_at is None
    assert record.ai_intake_assessment == _ASSESSMENT
    assert session.committed_grievances == []

    registered = asyncio.run(main.create_grievance(request, session))
    assert registered.status == "Assigned"
    assert session.commit_count == 1
    assert len(session.committed_grievances) == 1
    assert session.committed_grievances[0].ai_intake_assessment == _ASSESSMENT
    assert record.consumed_at is not None
    assert record.ai_intake_assessment is None
    assert session.row_lock_requested

    with pytest.raises(HTTPException) as replay_error:
        asyncio.run(main.create_grievance(request, session))
    assert replay_error.value.status_code == 409
    assert len(session.committed_grievances) == 1


def test_workflow_failure_rolls_back_consumption_and_allows_retry(monkeypatch):
    submission, record, session = _confirmed_submission_and_session()
    workflow = _Workflow(fail_first=True)
    request = _install_registration_fakes(
        monkeypatch,
        submission,
        _TOKEN,
        store_evidence=lambda _items: [],
        workflow=workflow,
    )

    with pytest.raises(RuntimeError, match="simulated policy workflow failure"):
        asyncio.run(main.create_grievance(request, session))

    assert session.rollback_count == 1
    assert session.commit_count == 0
    assert record.consumed_at is None
    assert record.ai_intake_assessment == _ASSESSMENT
    assert session.committed_grievances == []

    registered = asyncio.run(main.create_grievance(request, session))
    assert registered.status == "Assigned"
    assert session.commit_count == 1
    assert len(session.committed_grievances) == 1
    assert session.committed_grievances[0].ai_intake_assessment == _ASSESSMENT
    assert record.consumed_at is not None
    assert record.ai_intake_assessment is None
