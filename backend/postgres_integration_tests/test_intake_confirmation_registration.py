from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import importlib
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text


_ASSESSMENT = {
    "complaint_summary": "Water is unavailable in Ward 4.",
    "sentiment": "NEGATIVE",
    "ai_suggested_category": "Water supply",
    "category_confidence_estimate": 0.81,
}


def _new_confirmed_submission(session_factory):
    models = importlib.import_module("models")
    from intake_confirmation import (
        begin_intake_revision,
        establish_confirmation,
        save_intake_draft,
    )
    from schemas import GrievanceCreate

    session_id = f"PG-INTAKE-{uuid4().hex}"
    complaint_text = f"Water supply unavailable in Ward 4. Case {uuid4().hex}"
    submission = GrievanceCreate.model_validate(
        {
            "complaint_text": complaint_text,
            "location": "Ward 4",
            "suggested_category": "Water Supply",
            "is_sensitive": False,
            "intake_session_id": session_id,
        }
    )
    draft_payload = {
        "complaint_text": submission.complaint_text,
        "location": submission.location,
        "suggested_category": submission.suggested_category,
        "is_sensitive": submission.is_sensitive,
        **_ASSESSMENT,
    }

    with session_factory() as db:
        revision = begin_intake_revision(db, session_id)
        draft_version = save_intake_draft(
            db,
            session_id,
            revision,
            draft_payload,
        )
        if draft_version is None:
            raise AssertionError("Could not save the test intake draft.")
        _, token, _ = establish_confirmation(
            db,
            submission,
            draft_version=draft_version,
        )
        confirmation = db.get(models.IntakeDraftConfirmation, session_id)
        if confirmation is None or confirmation.ai_intake_assessment is None:
            raise AssertionError("The test confirmation assessment was not stored.")

    return {
        "submission": submission.model_dump(mode="json"),
        "session_id": session_id,
        "token": token,
    }


def _registration_payload(confirmed):
    return {
        **confirmed["submission"],
        "ai_intake_assessment": {
            "complaint_summary": "CLIENT-FORGED",
            "sentiment": "POSITIVE",
            "ai_suggested_category": "CLIENT-FORGED",
            "category_confidence_estimate": 1.0,
        },
    }


def _post_registration(client, confirmed):
    return client.post(
        "/grievances",
        json=_registration_payload(confirmed),
        headers={"X-Intake-Confirmation": confirmed["token"]},
    )


def _wait_for_request_backend_pids(registration_app, count, timeout):
    condition = registration_app.backend_pid_condition
    with condition:
        ready = condition.wait_for(
            lambda: len(registration_app.controls["request_backend_pids"]) >= count,
            timeout=timeout,
        )
        if not ready:
            raise AssertionError(
                f"Timed out waiting for {count} PostgreSQL request backend PID(s)."
            )
        return registration_app.controls["request_backend_pids"][:count]


def _wait_for_postgres_lock_block(
    engine,
    blocked_backend_pid,
    blocking_backend_pid,
    timeout=10,
):
    deadline = time.monotonic() + timeout
    with engine.connect() as observer:
        observer.execute(text("SET LOCAL statement_timeout = '2s'"))
        while time.monotonic() < deadline:
            activity = (
                observer.execute(
                    text(
                        """
                        SELECT state, wait_event_type, wait_event, query,
                               pg_blocking_pids(pid) AS blocking_pids
                        FROM pg_stat_activity
                        WHERE pid = :pid
                        """
                    ),
                    {"pid": blocked_backend_pid},
                )
                .mappings()
                .one_or_none()
            )
            if activity is None:
                raise AssertionError(
                    f"PostgreSQL backend {blocked_backend_pid} disappeared."
                )

            query = (activity["query"] or "").lower()
            if (
                activity["state"] == "active"
                and activity["wait_event_type"] == "Lock"
                and blocking_backend_pid in activity["blocking_pids"]
                and "intake_draft_confirmations" in query
                and "for update" in query
            ):
                return

            threading.Event().wait(min(0.05, max(0, deadline - time.monotonic())))

    raise AssertionError(
        "PostgreSQL did not report the second confirmation request blocked "
        f"by the first transaction (blocked PID {blocked_backend_pid}, "
        f"expected blocker PID {blocking_backend_pid}) within {timeout}s."
    )


def _rows_for_confirmation(session_factory, confirmed):
    models = importlib.import_module("models")
    with session_factory() as db:
        grievance_rows = (
            db.query(models.Grievance)
            .filter(
                models.Grievance.complaint_text
                == confirmed["submission"]["complaint_text"]
            )
            .all()
        )
        confirmation = db.get(
            models.IntakeDraftConfirmation,
            confirmed["session_id"],
        )
        return grievance_rows, confirmation


def test_concurrent_same_token_requests_register_once(registration_app):
    confirmed = _new_confirmed_submission(registration_app.session_factory)
    first_in_workflow = threading.Event()
    release_first = threading.Event()

    class BlockingWorkflow:
        def run(self, _policy_input, _master_entries, *, grievance, **_kwargs):
            first_in_workflow.set()
            if not release_first.wait(timeout=20):
                raise TimeoutError("Timed out waiting to release concurrent request.")
            return _successful_workflow_result(grievance)

    registration_app.controls["workflow"] = BlockingWorkflow()

    def send_request():
        with TestClient(
            registration_app.app,
            raise_server_exceptions=False,
        ) as client:
            return _post_registration(client, confirmed)

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(send_request)
            try:
                assert first_in_workflow.wait(timeout=10), (
                    "The first request did not reach the blocking workflow."
                )
                first_pid = _wait_for_request_backend_pids(
                    registration_app,
                    count=1,
                    timeout=5,
                )[0]
                second = pool.submit(send_request)
                first_and_second_pids = _wait_for_request_backend_pids(
                    registration_app,
                    count=2,
                    timeout=5,
                )
                assert first_and_second_pids[0] == first_pid
                second_pid = first_and_second_pids[1]
                assert second_pid != first_pid
                _wait_for_postgres_lock_block(
                    registration_app.engine,
                    blocked_backend_pid=second_pid,
                    blocking_backend_pid=first_pid,
                    timeout=10,
                )
            finally:
                release_first.set()
            responses = [first.result(timeout=20), second.result(timeout=20)]
    finally:
        release_first.set()

    assert sorted(response.status_code for response in responses) == [201, 409]
    grievances, confirmation = _rows_for_confirmation(
        registration_app.session_factory,
        confirmed,
    )
    assert len(grievances) == 1
    assert grievances[0].ai_intake_assessment == _ASSESSMENT
    assert confirmation is not None
    assert confirmation.consumed_at is not None
    assert confirmation.ai_intake_assessment is None


def test_evidence_failure_keeps_confirmation_retryable(registration_app, monkeypatch):
    main = importlib.import_module("main")
    confirmed = _new_confirmed_submission(registration_app.session_factory)
    submission_model = importlib.import_module("schemas").GrievanceCreate
    submission = submission_model.model_validate(confirmed["submission"])
    storage_calls = 0

    async def parse_submission(_request):
        return submission, [object()]

    def store_evidence(_items):
        nonlocal storage_calls
        storage_calls += 1
        if storage_calls == 1:
            raise OSError("Simulated evidence storage failure.")
        return []

    monkeypatch.setattr(main, "_parse_grievance_submission", parse_submission)
    monkeypatch.setattr(main, "store_prepared_evidence", store_evidence)

    failed = _post_registration(registration_app.client, confirmed)
    assert failed.status_code == 503
    grievances, confirmation = _rows_for_confirmation(
        registration_app.session_factory,
        confirmed,
    )
    assert grievances == []
    assert confirmation is not None
    assert confirmation.consumed_at is None
    assert confirmation.ai_intake_assessment == _ASSESSMENT

    retried = _post_registration(registration_app.client, confirmed)
    assert retried.status_code == 201
    grievances, confirmation = _rows_for_confirmation(
        registration_app.session_factory,
        confirmed,
    )
    assert len(grievances) == 1
    assert grievances[0].ai_intake_assessment == _ASSESSMENT
    assert confirmation is not None
    assert confirmation.consumed_at is not None
    assert confirmation.ai_intake_assessment is None


def test_workflow_failure_keeps_confirmation_retryable(registration_app):
    confirmed = _new_confirmed_submission(registration_app.session_factory)

    class FailsOnceWorkflow:
        calls = 0

        def run(self, _policy_input, _master_entries, *, grievance, **_kwargs):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("Simulated workflow failure.")
            return _successful_workflow_result(grievance)

    registration_app.controls["workflow"] = FailsOnceWorkflow()

    failed = _post_registration(registration_app.client, confirmed)
    assert failed.status_code == 500
    grievances, confirmation = _rows_for_confirmation(
        registration_app.session_factory,
        confirmed,
    )
    assert grievances == []
    assert confirmation is not None
    assert confirmation.consumed_at is None
    assert confirmation.ai_intake_assessment == _ASSESSMENT

    retried = _post_registration(registration_app.client, confirmed)
    assert retried.status_code == 201
    grievances, confirmation = _rows_for_confirmation(
        registration_app.session_factory,
        confirmed,
    )
    assert len(grievances) == 1
    assert grievances[0].ai_intake_assessment == _ASSESSMENT
    assert confirmation is not None
    assert confirmation.consumed_at is not None
    assert confirmation.ai_intake_assessment is None


def test_successful_registration_transfers_server_assessment(registration_app):
    confirmed = _new_confirmed_submission(registration_app.session_factory)

    response = _post_registration(registration_app.client, confirmed)

    assert response.status_code == 201, response.text
    grievances, _confirmation = _rows_for_confirmation(
        registration_app.session_factory,
        confirmed,
    )
    assert len(grievances) == 1
    assert grievances[0].ai_intake_assessment == _ASSESSMENT
    assert grievances[0].ai_intake_assessment["complaint_summary"] != "CLIENT-FORGED"


def test_confirmation_assessment_clears_after_successful_commit(registration_app):
    confirmed = _new_confirmed_submission(registration_app.session_factory)

    response = _post_registration(registration_app.client, confirmed)

    assert response.status_code == 201, response.text
    _grievances, confirmation = _rows_for_confirmation(
        registration_app.session_factory,
        confirmed,
    )
    assert confirmation is not None
    assert confirmation.consumed_at is not None
    assert confirmation.ai_intake_assessment is None


def test_replay_is_rejected_after_successful_registration(registration_app):
    confirmed = _new_confirmed_submission(registration_app.session_factory)
    first = _post_registration(registration_app.client, confirmed)
    replay = _post_registration(registration_app.client, confirmed)

    assert first.status_code == 201
    assert replay.status_code == 409
    grievances, _confirmation = _rows_for_confirmation(
        registration_app.session_factory,
        confirmed,
    )
    assert len(grievances) == 1


def test_precommit_failure_rolls_back_and_allows_retry(registration_app):
    confirmed = _new_confirmed_submission(registration_app.session_factory)
    registration_app.controls["commit_failure"] = "before"

    failed = _post_registration(registration_app.client, confirmed)
    assert failed.status_code == 500
    grievances, confirmation = _rows_for_confirmation(
        registration_app.session_factory,
        confirmed,
    )
    assert grievances == []
    assert confirmation is not None
    assert confirmation.consumed_at is None
    assert confirmation.ai_intake_assessment == _ASSESSMENT

    retried = _post_registration(registration_app.client, confirmed)
    assert retried.status_code == 201
    grievances, _confirmation = _rows_for_confirmation(
        registration_app.session_factory,
        confirmed,
    )
    assert len(grievances) == 1


def test_postcommit_acknowledgement_failure_does_not_duplicate_registration(
    registration_app,
):
    confirmed = _new_confirmed_submission(registration_app.session_factory)
    registration_app.controls["commit_failure"] = "after"

    uncertain = _post_registration(registration_app.client, confirmed)

    assert uncertain.status_code == 500
    grievances, confirmation = _rows_for_confirmation(
        registration_app.session_factory,
        confirmed,
    )
    assert len(grievances) == 1
    assert grievances[0].ai_intake_assessment == _ASSESSMENT
    assert confirmation is not None
    assert confirmation.consumed_at is not None
    assert confirmation.ai_intake_assessment is None

    replay = _post_registration(registration_app.client, confirmed)
    assert replay.status_code == 409
    grievances, _confirmation = _rows_for_confirmation(
        registration_app.session_factory,
        confirmed,
    )
    assert len(grievances) == 1


def test_refresh_failure_after_commit_leaves_registration_committed(registration_app):
    confirmed = _new_confirmed_submission(registration_app.session_factory)
    registration_app.controls["fail_refresh"] = True

    failed_response = _post_registration(registration_app.client, confirmed)

    assert failed_response.status_code == 500
    grievances, confirmation = _rows_for_confirmation(
        registration_app.session_factory,
        confirmed,
    )
    assert len(grievances) == 1
    assert grievances[0].ai_intake_assessment == _ASSESSMENT
    assert confirmation is not None
    assert confirmation.consumed_at is not None
    assert confirmation.ai_intake_assessment is None

    replay = _post_registration(registration_app.client, confirmed)
    assert replay.status_code == 409
    grievances, _confirmation = _rows_for_confirmation(
        registration_app.session_factory,
        confirmed,
    )
    assert len(grievances) == 1


def _successful_workflow_result(grievance):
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
