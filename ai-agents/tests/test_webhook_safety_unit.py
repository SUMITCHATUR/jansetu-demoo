import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

_REPOSITORY_DIR = Path(__file__).resolve().parents[2]
_AI_AGENTS_DIR = _REPOSITORY_DIR / "ai-agents"
_BACKEND_DIR = _REPOSITORY_DIR / "backend"
for _path in (str(_BACKEND_DIR), str(_AI_AGENTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)
_TOOLS_SPEC = importlib.util.spec_from_file_location(
    "action_agent_webhook_tools",
    _AI_AGENTS_DIR / "action_agent" / "tools.py",
)
if _TOOLS_SPEC is None or _TOOLS_SPEC.loader is None:
    raise ImportError("Could not load action-agent webhook tools.")
tools = importlib.util.module_from_spec(_TOOLS_SPEC)
_TOOLS_SPEC.loader.exec_module(tools)


@pytest.fixture
def webhook_fakes(monkeypatch):
    records = []
    audit_calls = []

    def record_execution(_db, **values):
        record = SimpleNamespace(
            status=values["status"],
            details=values["details"],
        )
        records.append(values)
        return record

    monkeypatch.setattr(tools, "_get_existing_execution", lambda *_args: None)
    monkeypatch.setattr(tools, "_record_execution", record_execution)
    monkeypatch.setattr(
        tools,
        "create_audit_log",
        lambda *args, **kwargs: audit_calls.append((args, kwargs)),
    )
    return SimpleNamespace(
        db=object(),
        grievance=SimpleNamespace(grievance_id="WEBHOOK-UNIT-001"),
        models=SimpleNamespace(),
        records=records,
        audit_calls=audit_calls,
    )


def _trigger(fakes, dispatcher, webhook_url=None):
    return tools.trigger_webhook(
        fakes.db,
        fakes.grievance,
        event_name="grievance.assigned",
        payload={"grievance_id": fakes.grievance.grievance_id},
        models_module=fakes.models,
        webhook_url=webhook_url,
        dispatcher=dispatcher,
    )


def test_demo_mode_disables_webhook_even_with_explicit_opt_in(
    monkeypatch,
    webhook_fakes,
):
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    monkeypatch.setenv("ACTION_WEBHOOK_ENABLED", "true")
    monkeypatch.setenv("ACTION_WEBHOOK_URL", "https://example.invalid/webhook")
    dispatched = []

    result = _trigger(
        webhook_fakes,
        lambda url, payload: dispatched.append((url, payload)),
        webhook_url="https://example.invalid/explicit-override",
    )

    assert result.status == "SKIPPED"
    assert "disabled in demo mode" in result.details
    assert dispatched == []


def test_missing_opt_in_disables_webhook_even_with_configured_url(
    monkeypatch,
    webhook_fakes,
):
    monkeypatch.delenv("JANSETU_DEMO_MODE", raising=False)
    monkeypatch.delenv("ACTION_WEBHOOK_ENABLED", raising=False)
    monkeypatch.setenv("ACTION_WEBHOOK_URL", "https://example.invalid/webhook")
    dispatched = []

    result = _trigger(
        webhook_fakes,
        lambda url, payload: dispatched.append((url, payload)),
        webhook_url="https://example.invalid/explicit-override",
    )

    assert result.status == "SKIPPED"
    assert "not explicitly enabled" in result.details
    assert dispatched == []


def test_explicit_non_demo_opt_in_preserves_dispatch_behavior(
    monkeypatch,
    webhook_fakes,
):
    monkeypatch.delenv("JANSETU_DEMO_MODE", raising=False)
    monkeypatch.setenv("ACTION_WEBHOOK_ENABLED", "true")
    monkeypatch.setenv("ACTION_WEBHOOK_URL", "https://example.invalid/webhook")
    dispatched = []

    result = _trigger(
        webhook_fakes,
        lambda url, payload: dispatched.append((url, payload)),
    )

    assert result.status == "SUCCESS"
    assert dispatched == [
        (
            "https://example.invalid/webhook",
            {"grievance_id": "WEBHOOK-UNIT-001"},
        )
    ]
    assert len(webhook_fakes.audit_calls) == 1


def test_demo_mode_mock_webhook_blocks_external_url_and_allows_local_mock(
    monkeypatch,
    webhook_fakes,
):
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    monkeypatch.setenv("ACTION_MOCK_WEBHOOK_ENABLED", "true")

    external_dispatched = []
    skipped = _trigger(
        webhook_fakes,
        lambda url, payload: external_dispatched.append((url, payload)),
        webhook_url="https://example.invalid/external",
    )
    assert skipped.status == "SKIPPED"
    assert "disabled in demo mode" in skipped.details
    assert external_dispatched == []

    local_received = []

    def local_mock_dispatcher(url, payload):
        local_received.append((url, payload))
        return {"status": "ACCEPTED", "receipt_id": "MOCK-RCPT-001"}

    success = _trigger(
        webhook_fakes,
        local_mock_dispatcher,
        webhook_url="http://127.0.0.1:8000/mock-webhook",
    )
    assert success.status == "SUCCESS"
    assert "[DEV_MOCK_ADAPTER]" in success.details
    assert "receipt_id=MOCK-RCPT-001" in success.details
    assert len(local_received) == 1
    assert local_received[0][0] == "http://127.0.0.1:8000/mock-webhook"
    assert local_received[0][1]["event"] == "grievance.assigned"
    assert local_received[0][1]["delivery_mode"] == "DEV_MOCK_ADAPTER"
    assert local_received[0][1]["grievance_id"] == "WEBHOOK-UNIT-001"
    assert len(webhook_fakes.audit_calls) == 1


def test_demo_mode_mock_webhook_failure_raises_cleanly(monkeypatch, webhook_fakes):
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    monkeypatch.setenv("ACTION_MOCK_WEBHOOK_ENABLED", "true")

    with pytest.raises(RuntimeError, match="Mock webhook delivery failed"):
        _trigger(
            webhook_fakes,
            lambda _url, _payload: {"status": "ERROR"},
            webhook_url="dev://mock-webhook",
        )



def test_synthetic_workflow_uses_deterministic_local_mock_without_external_calls(
    monkeypatch,
    webhook_fakes,
):
    monkeypatch.delenv("JANSETU_DEMO_MODE", raising=False)
    monkeypatch.setenv("ACTION_WEBHOOK_ENABLED", "true")
    monkeypatch.setenv("ACTION_WEBHOOK_URL", "https://external.invalid/never-call")

    def reject_http(*_args, **_kwargs):
        raise AssertionError("Synthetic workflow must not open HTTP clients.")

    monkeypatch.setattr(tools.httpx, "Client", reject_http)

    first = tools.trigger_webhook(
        webhook_fakes.db,
        webhook_fakes.grievance,
        event_name="grievance.assigned",
        payload={"grievance_id": webhook_fakes.grievance.grievance_id},
        models_module=webhook_fakes.models,
        synthetic=True,
    )
    second = tools.trigger_webhook(
        webhook_fakes.db,
        webhook_fakes.grievance,
        event_name="grievance.assigned",
        payload={"grievance_id": webhook_fakes.grievance.grievance_id},
        models_module=webhook_fakes.models,
        synthetic=True,
    )

    assert first.status == "SUCCESS"
    assert "[DEV_MOCK_ADAPTER]" in first.details
    assert "status=ACCEPTED" in first.details
    assert first.details == second.details
    assert len(webhook_fakes.audit_calls) == 2


def test_synthetic_workflow_does_not_falsify_failed_dispatcher(
    webhook_fakes,
):
    with pytest.raises(RuntimeError, match="Mock webhook delivery failed"):
        tools.trigger_webhook(
            webhook_fakes.db,
            webhook_fakes.grievance,
            event_name="grievance.assigned",
            payload={"grievance_id": webhook_fakes.grievance.grievance_id},
            models_module=webhook_fakes.models,
            dispatcher=lambda _url, _payload: {"status": "FAILED"},
            synthetic=True,
        )
