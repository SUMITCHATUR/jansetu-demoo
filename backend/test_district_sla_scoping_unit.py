import importlib
import os
from pathlib import Path
import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

_BACKEND_DIR = Path(__file__).resolve().parent
_AI_AGENTS_DIR = _BACKEND_DIR.parent / "ai-agents"
for _path in (str(_BACKEND_DIR), str(_AI_AGENTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

_TEST_ENV = {
    "JANSETU_EXECUTION_MODE": "LOCAL_TEST_MODE",
    "JANSETU_DEMO_MODE": "0",
    "DB_USER": "district_sla_unit",
    "DB_PASSWORD": "never-used-test-value",
    "DB_HOST": "127.0.0.1",
    "DB_PORT": "5432",
    "DB_NAME": "district_sla_unit_never_connect",
}


@pytest.fixture(scope="module", autouse=True)
def load_application_modules():
    previous_env = {key: os.environ.get(key) for key in _TEST_ENV}
    if "database" not in sys.modules:
        os.environ.update(_TEST_ENV)
    try:
        modules = {
            "models": importlib.import_module("models"),
            "policy_workflow": importlib.import_module("policy_agent.workflow"),
            "policy_schemas": importlib.import_module("policy_agent.schemas"),
            "policy_engine": importlib.import_module("policy_agent.engine"),
            "sla_monitoring": importlib.import_module("sla_monitoring"),
            "sla_router": importlib.import_module("sla_router"),
            "auth": importlib.import_module("auth"),
        }
        globals().update(
            {
                "models": modules["models"],
                "_persist_decision_to_grievance": (
                    modules["policy_workflow"]._persist_decision_to_grievance
                ),
                "CategoryMasterRecordInput": (
                    modules["policy_schemas"].CategoryMasterRecordInput
                ),
                "DepartmentDirectoryPolicyEntry": (
                    modules["policy_schemas"].DepartmentDirectoryPolicyEntry
                ),
                "PolicyEvaluationInput": modules["policy_schemas"].PolicyEvaluationInput,
                "evaluate_policy": modules["policy_engine"].evaluate_policy,
                "sla_monitoring": modules["sla_monitoring"],
                "sla_router": modules["sla_router"],
                "AuthRole": modules["auth"].AuthRole,
                "AuthenticatedPrincipal": modules["auth"].AuthenticatedPrincipal,
            }
        )
    finally:
        for key, value in previous_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _approved_decision(jurisdictions=None, location="Ward 4"):
    category = CategoryMasterRecordInput(
        category_id="CAT-ROAD-01",
        category="Road Repair",
        subcategory="Pothole",
        department_id="DEP-ROAD-01",
        department="Roads Department",
        jurisdiction=jurisdictions or ["Ward 4"],
        sla_days=3,
        sensitive=False,
        identity_hiding_required=False,
    )
    directory = DepartmentDirectoryPolicyEntry(
        department_id="DEP-ROAD-01",
        department="Roads Department",
        jurisdiction=["Ward 4"],
    )
    return evaluate_policy(
        PolicyEvaluationInput(
            original_complaint=f"A pothole needs repair in {location}.",
            problem="Pothole",
            suggested_category="Pothole",
            citizen_category="Pothole",
            location=location,
            citizen_confirmed=True,
        ),
        [category],
        [directory],
    )


def test_normal_demo_uses_explicit_configured_district(monkeypatch):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    monkeypatch.setenv("JANSETU_DEMO_DISTRICT_ID", "DEMO-DISTRICT-01")
    decision = _approved_decision()
    grievance = SimpleNamespace()

    assert decision.policy_status == "APPROVED"
    assert decision._jurisdiction_verified is True
    _persist_decision_to_grievance(grievance, decision)

    assert grievance.district_id == "DEMO-DISTRICT-01"


@pytest.mark.parametrize(
    "district_id",
    [None, "", "unknown", "*", "x" * 51],
)
def test_demo_missing_or_unusable_district_fails_closed(monkeypatch, district_id):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    if district_id is None:
        monkeypatch.delenv("JANSETU_DEMO_DISTRICT_ID", raising=False)
    else:
        monkeypatch.setenv("JANSETU_DEMO_DISTRICT_ID", district_id)
    grievance = SimpleNamespace()

    _persist_decision_to_grievance(grievance, _approved_decision())

    assert grievance.district_id is None


def test_ambiguous_jurisdiction_and_free_text_do_not_assign_district(monkeypatch):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    monkeypatch.setenv("JANSETU_DEMO_DISTRICT_ID", "DEMO-DISTRICT-01")
    decision = _approved_decision(
        ["Ward 4", "Ward 4, Demo District"],
        location="Ward 4, Demo District",
    )
    grievance = SimpleNamespace(location="Ward 4, Demo District")

    assert decision._jurisdiction_verified is False
    _persist_decision_to_grievance(grievance, decision)

    assert grievance.district_id is None


def test_local_non_demo_mode_does_not_use_demo_district(monkeypatch):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")
    monkeypatch.setenv("JANSETU_DEMO_MODE", "false")
    monkeypatch.setenv("JANSETU_DEMO_DISTRICT_ID", "DEMO-DISTRICT-01")
    grievance = SimpleNamespace()

    _persist_decision_to_grievance(grievance, _approved_decision())

    assert grievance.district_id is None


class _GrievanceQuery:
    def __init__(self, records):
        self.records = records
        self.district_filter = None

    def filter(self, *criteria):
        for criterion in criteria:
            if getattr(criterion.left, "key", None) == "district_id":
                self.district_filter = criterion.right.value
        return self

    def order_by(self, *_ordering):
        return self

    def all(self):
        if self.district_filter is None:
            return list(self.records)
        return [
            row
            for row in self.records
            if row.district_id == self.district_filter
        ]


class _FakeSession:
    def __init__(self, records):
        self.query_result = _GrievanceQuery(records)

    def query(self, model):
        assert model is models.Grievance
        return self.query_result


def _live_grievance(grievance_id, district_id):
    now = datetime(2026, 12, 16, tzinfo=timezone.utc)
    return models.Grievance(
        grievance_id=grievance_id,
        district_id=district_id,
        complaint_text="Synthetic district-scope test complaint.",
        category="Road Repair",
        department="Roads Department",
        status="Assigned",
        policy_status="APPROVED",
        sla_days=3,
        due_at=now + timedelta(days=2),
        sensitive=False,
        assigned_officer=None,
        created_at=now - timedelta(hours=1),
    )


def _collector(district_id="DISTRICT-A"):
    return AuthenticatedPrincipal(
        user_id=2,
        username="test.collector",
        role=AuthRole.COLLECTOR,
        department_id=None,
        district_id=district_id,
    )


def test_collector_live_sla_overview_uses_only_authorized_district(monkeypatch):
    records = [
        _live_grievance("GRV-DISTRICT-A", "DISTRICT-A"),
        _live_grievance("GRV-DISTRICT-B", "DISTRICT-B"),
    ]
    db = _FakeSession(records)
    monkeypatch.setattr(
        sla_monitoring,
        "_historical_statistics",
        lambda _db: pytest.fail("Collector path queried global historical records"),
    )

    result = sla_router.sla_overview(
        principal=_collector(),
        db=db,
    )

    assert db.query_result.district_filter == "DISTRICT-A"
    assert result["total_grievances_count"] == 1
    assert result["historical_statistics"]["status"] == "HISTORICAL_DATA_UNAVAILABLE"
    assert result["historical_statistics"]["category_comparisons"] == []


def test_collector_without_district_fails_closed():
    with pytest.raises(HTTPException) as error:
        sla_router.sla_overview(
            principal=_collector(district_id=None),
            db=_FakeSession([]),
        )

    assert error.value.status_code == 401


def test_admin_historical_statistics_and_officer_access_are_unchanged(monkeypatch):
    global_statistics = {
        "status": "AVAILABLE",
        "category_comparisons": [{"category": "Global admin comparison"}],
    }
    calls = {}

    def fake_overview(_db, **kwargs):
        calls.update(kwargs)
        return {"historical_statistics": global_statistics, "grievances": []}

    monkeypatch.setattr(sla_router, "get_sla_overview", fake_overview)
    admin = AuthenticatedPrincipal(
        user_id=1,
        username="test.admin",
        role=AuthRole.ADMIN,
        department_id=None,
    )
    result = sla_router.sla_overview(principal=admin, db=object())

    assert calls["district_id"] is None
    assert result["historical_statistics"] is global_statistics

    from fastapi.routing import APIRoute

    route = next(
        route
        for route in sla_router.router.routes
        if isinstance(route, APIRoute)
        and route.path == "/admin/sla/overview"
    )
    role_dependency = next(
        dependency.call
        for dependency in route.dependant.dependencies
        if hasattr(dependency.call, "__allowed_roles__")
    )
    assert role_dependency.__allowed_roles__ == frozenset(
        {AuthRole.ADMIN, AuthRole.COLLECTOR}
    )
