from __future__ import annotations

from pathlib import Path
import sys
from types import SimpleNamespace

import pytest


_ROOT = Path(__file__).resolve().parents[2]
for _path in (_ROOT / "ai-agents", _ROOT / "backend"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))


import observability  # noqa: E402
from auth import AuthRole, AuthenticatedPrincipal  # noqa: E402
import duplicate_router  # noqa: E402


def _principal() -> AuthenticatedPrincipal:
    return AuthenticatedPrincipal(
        user_id=1,
        username="admin_demo",
        role=AuthRole.ADMIN,
        department_id=None,
        district_id=None,
    )


def _candidate() -> SimpleNamespace:
    return SimpleNamespace(
        id=7,
        original_grievance_id="GRV-AAA11111",
        matched_grievance_id="GRV-BBB22222",
    )


class _FakeQuery:
    def __init__(self, rows):
        self._rows = rows

    def filter(self, *_args, **_kwargs):
        return self

    def all(self):
        return self._rows

    def first(self):
        return None

    def scalar(self):
        return None


class _FakeDB:
    """Returns configured data_origin rows for the synthetic check and
    no incident relation for the group lookup."""

    def __init__(self, origins):
        self._origins = origins

    def query(self, *_args, **_kwargs):
        return _FakeQuery(self._origins)


@pytest.mark.parametrize(
    "origins,expected",
    [
        ([("SYNTHETIC_DEMO",), ("SYNTHETIC_DEMO",)], True),
        ([("SIMULATED_DEMO",), ("SIMULATED_DEMO",)], True),
        ([("SYNTHETIC_DEMO",), (None,)], False),
        ([(None,), (None,)], False),
        ([("SYNTHETIC_DEMO",)], False),
    ],
)
def test_duplicate_decision_metadata_synthetic_flag(origins, expected):
    metadata = duplicate_router._duplicate_decision_metadata(
        _FakeDB(origins),
        _candidate(),
        _principal(),
        decision="CONFIRMED",
    )
    assert metadata["synthetic"] is expected


def test_duplicate_decision_metadata_genuine_portal_submission():
    metadata = duplicate_router._duplicate_decision_metadata(
        _FakeDB([(None,), (None,)]),
        _candidate(),
        _principal(),
        decision="DISMISSED",
    )
    assert metadata["synthetic"] is False
    assert metadata["decision"] == "DISMISSED"


# --- Structured trace output allowlist -------------------------------------

_APPROVED_OUTPUT = {
    "retrieval_status": "RETRIEVED",
    "record_count": 3,
    "history_status": "RETRIEVED",
    "next_stage": "human_review",
    "duplicate_detection_status": "NO_DUPLICATE_FOUND",
    "sla_status": "ON_TRACK",
    "deadline_status": "SET",
    "action_status": "SUCCESS",
    "tool_count": 2,
    "workflow_status": "COMPLETED",
    "policy_decision": "APPROVED",
    "review_status": "NO_DUPLICATE_FOUND",
    "candidate_count": 0,
    "time_window_result": "NO_MATCH",
}


def test_safe_metadata_retains_approved_structured_output():
    safe = observability._safe_metadata(dict(_APPROVED_OUTPUT))
    for key, value in _APPROVED_OUTPUT.items():
        assert safe[key] == value


def test_safe_metadata_drops_non_allowlisted_and_sensitive_keys():
    safe = observability._safe_metadata(
        {
            "complaint_text": "free text narrative must never be traced",
            "citizen_phone": "9876543210",
            "prompt": "raw prompt",
            "output_text": "arbitrary model output",
            "nested": {"a": 1},
            "retrieval_status": "RETRIEVED",
        }
    )
    assert safe == {"retrieval_status": "RETRIEVED"}


def test_safe_metadata_redacts_pii_inside_allowlisted_strings():
    safe = observability._safe_metadata(
        {"status": "CALL 9876543210 OR a@b.com NOW"}
    )
    assert "9876543210" not in safe["status"]
    assert "a@b.com" not in safe["status"]
    assert "REDACTED" in safe["status"]


def test_observation_handle_output_uses_safe_metadata():
    handle = observability.ObservationHandle(None, local_record={})
    handle.update(
        output={
            "retrieval_status": "RETRIEVED",
            "record_count": 2,
            "complaint_text": "must not persist",
            "history_status": "RETRIEVED",
        }
    )
    assert handle._local_record["output"] == {
        "retrieval_status": "RETRIEVED",
        "record_count": 2,
        "history_status": "RETRIEVED",
    }
