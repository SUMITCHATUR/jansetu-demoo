from __future__ import annotations

import ast
from contextlib import contextmanager
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

import pytest


_AI_AGENTS_DIR = Path(__file__).resolve().parent
_REPOSITORY_ROOT = _AI_AGENTS_DIR.parent
_BACKEND_DIR = _REPOSITORY_ROOT / "backend"
for _path in (_AI_AGENTS_DIR, _BACKEND_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))


@contextmanager
def _observation(*_args, **_kwargs):
    yield SimpleNamespace(update=lambda **_values: None)


def _new_observability_stub():
    stub = ModuleType("observability")
    stub.observation = _observation
    stub.active_trace_context = lambda: {}
    return stub


@pytest.fixture(autouse=True)
def _scoped_observability_stub(monkeypatch):
    prefixes = ("case_memory_agent", "policy_agent", "case_memory_router")
    original_modules = {
        name: module
        for name, module in sys.modules.items()
        if any(name == prefix or name.startswith(f"{prefix}.") for prefix in prefixes)
    }
    original_observability = sys.modules.get("observability")
    had_observability = "observability" in sys.modules
    stub = _new_observability_stub()

    try:
        with monkeypatch.context() as scoped:
            scoped.setitem(sys.modules, "observability", stub)
            for name in list(sys.modules):
                if any(
                    name == prefix or name.startswith(f"{prefix}.")
                    for prefix in prefixes
                ):
                    sys.modules.pop(name, None)
            yield stub
    finally:
        for name in list(sys.modules):
            if any(name == prefix or name.startswith(f"{prefix}.") for prefix in prefixes):
                sys.modules.pop(name, None)
        sys.modules.update(original_modules)
        if had_observability:
            sys.modules["observability"] = original_observability
        else:
            sys.modules.pop("observability", None)
        assert sys.modules.get("observability") is not stub


def test_observability_stub_is_restored_after_test(_scoped_observability_stub):
    assert sys.modules["observability"] is _scoped_observability_stub


def _install_router_dependency_spies(monkeypatch, calls):
    auth_module = ModuleType("auth")

    class AuthenticatedPrincipal:
        pass

    def require_admin():
        calls.append("authentication")
        return AuthenticatedPrincipal()

    def require_authenticated_by_default():
        calls.append("global_authentication_database")
        return None

    auth_module.AuthenticatedPrincipal = AuthenticatedPrincipal
    auth_module.require_admin = require_admin
    auth_module.require_authenticated_by_default = require_authenticated_by_default

    database_module = ModuleType("database")

    def get_db():
        calls.append("database")
        yield object()

    database_module.get_db = get_db

    monkeypatch.setitem(sys.modules, "auth", auth_module)
    monkeypatch.setitem(sys.modules, "database", database_module)
    monkeypatch.setitem(sys.modules, "models", ModuleType("models"))
    return auth_module


def test_judging_retrieval_stops_before_database_embedding_or_chroma(monkeypatch):
    from case_memory_agent import rag

    calls = []

    def forbidden(name):
        def fail(*_args, **_kwargs):
            calls.append(name)
            pytest.fail(f"Judging-mode retrieval accessed {name}.")

        return fail

    class NeverQuery:
        def query(self, *_args, **_kwargs):
            calls.append("database")
            pytest.fail("Judging-mode retrieval queried the database.")

    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    monkeypatch.setattr(rag, "get_case_memory_config", forbidden("configuration"))
    monkeypatch.setattr(rag, "get_embedding_provider", forbidden("embedder"))
    monkeypatch.setattr(rag, "get_vector_store", forbidden("chroma"))

    with pytest.raises(rag.CaseMemoryDisabledInJudgingMode):
        rag.retrieve_historical_cases(
            db=NeverQuery(),
            models_module=object(),
            query_text="Private citizen complaint",
            location="Private citizen location",
        )

    assert calls == []


def test_judging_persistence_stops_before_model_or_database_access(monkeypatch):
    from case_memory_agent import rag

    class NeverAccess:
        def __getattr__(self, _name):
            pytest.fail("Judging-mode persistence accessed a model or database.")

    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")

    with pytest.raises(rag.CaseMemoryDisabledInJudgingMode):
        rag.persist_case_memory_retrieval(
            db=NeverAccess(),
            models_module=NeverAccess(),
            grievance_id="GRV-TEST",
            result=SimpleNamespace(
                query_text="Private citizen complaint",
                matches=[],
            ),
        )


def test_judging_mode_case_memory_routes_guard_before_data_access():
    source_path = _REPOSITORY_ROOT / "backend" / "case_memory_router.py"
    module = ast.parse(source_path.read_text(encoding="utf-8"))
    functions = {
        node.name: node
        for node in module.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }

    guarded_endpoints = (
        "case_memory_status",
        "import_historical_data",
        "reindex_historical_data",
        "search_case_memory_admin",
        "case_memory_overview",
        "get_grievance_case_memory",
    )
    for name in guarded_endpoints:
        body = functions[name].body
        first_statement = body[0]
        assert isinstance(first_statement, ast.Expr)
        assert isinstance(first_statement.value, ast.Call)
        assert isinstance(first_statement.value.func, ast.Name)
        assert first_statement.value.func.id == "_require_generic_case_memory_enabled"

    guard = functions["_require_generic_case_memory_enabled"]
    http_errors = [
        node.exc
        for node in ast.walk(guard)
        if isinstance(node, ast.Raise)
        and isinstance(node.exc, ast.Call)
        and isinstance(node.exc.func, ast.Name)
        and node.exc.func.id == "HTTPException"
    ]
    assert len(http_errors) == 1
    keyword_values = {item.arg: item.value for item in http_errors[0].keywords}
    assert ast.literal_eval(keyword_values["status_code"]) == 409
    assert ast.literal_eval(keyword_values["detail"]) == (
        "Generic Case Memory is disabled in JUDGING_MODE."
    )

    for name in guarded_endpoints:
        route_decorators = [
            decorator
            for decorator in functions[name].decorator_list
            if isinstance(decorator, ast.Call)
            and isinstance(decorator.func, ast.Attribute)
            and isinstance(decorator.func.value, ast.Name)
            and decorator.func.value.id == "router"
        ]
        assert route_decorators
        for decorator in route_decorators:
            dependencies = next(
                keyword.value
                for keyword in decorator.keywords
                if keyword.arg == "dependencies"
            )
            assert any(
                isinstance(dependency, ast.Call)
                and isinstance(dependency.func, ast.Name)
                and dependency.func.id == "Depends"
                and isinstance(dependency.args[0], ast.Name)
                and dependency.args[0].id == "_require_generic_case_memory_enabled"
                for dependency in dependencies.elts
            )

    main_source = _REPOSITORY_ROOT / "backend" / "main.py"
    main_module = ast.parse(main_source.read_text(encoding="utf-8"))
    app_assignment = next(
        node
        for node in main_module.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "app" for target in node.targets)
        and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Name)
        and node.value.func.id == "FastAPI"
    )
    app_dependencies = next(
        keyword.value
        for keyword in app_assignment.value.keywords
        if keyword.arg == "dependencies"
    )
    app_dependency_names = [
        dependency.args[0].id
        for dependency in app_dependencies.elts
    ]
    assert app_dependency_names[:2] == [
        "case_memory_mode_request_guard",
        "require_authenticated_by_default",
    ]


def test_judging_router_dependency_precedes_auth_and_database(monkeypatch):
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient

    calls = []
    auth_module = _install_router_dependency_spies(monkeypatch, calls)
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")

    import case_memory_router

    standalone_app = FastAPI()
    standalone_app.include_router(case_memory_router.router)
    query_text = "private citizen search text"
    with TestClient(standalone_app) as client:
        standalone_response = client.post(
            "/case-memory/search",
            json={"query_text": query_text},
        )

    assert standalone_response.status_code == 409
    assert standalone_response.json() == {
        "detail": "Generic Case Memory is disabled in JUDGING_MODE."
    }
    assert query_text not in standalone_response.text
    assert calls == []

    app = FastAPI(
        dependencies=[
            Depends(case_memory_router.case_memory_mode_request_guard),
            Depends(auth_module.require_authenticated_by_default),
        ]
    )
    app.include_router(case_memory_router.router)
    with TestClient(app) as client:
        response = client.post(
            "/case-memory/search",
            json={"query_text": query_text},
        )

    assert response.status_code == 409
    assert response.json() == {
        "detail": "Generic Case Memory is disabled in JUDGING_MODE."
    }
    assert query_text not in response.text
    assert calls == []


def test_nonjudging_router_guard_is_noop_and_keeps_admin_dependency(monkeypatch):
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient

    calls = []
    auth_module = _install_router_dependency_spies(monkeypatch, calls)
    monkeypatch.delenv("JANSETU_EXECUTION_MODE", raising=False)

    import case_memory_router

    result = case_memory_router.CaseMemoryResult(
        history_status="NO_MATCHING_CASES",
        query_text="safe test response",
        similarity_threshold=0.25,
        top_k=3,
    )
    monkeypatch.setattr(
        case_memory_router,
        "retrieve_historical_cases",
        lambda **_kwargs: result,
    )

    app = FastAPI(
        dependencies=[
            Depends(case_memory_router.case_memory_mode_request_guard),
            Depends(auth_module.require_authenticated_by_default),
        ]
    )
    app.include_router(case_memory_router.router)
    with TestClient(app) as client:
        response = client.post(
            "/case-memory/search",
            json={"query_text": "production search"},
        )

    assert response.status_code == 200
    assert response.json()["query_text"] == "safe test response"
    assert sorted(calls) == [
        "authentication",
        "database",
        "global_authentication_database",
    ]


def test_judging_mode_leaves_pure_validation_available(monkeypatch):
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient

    calls = []
    auth_module = _install_router_dependency_spies(monkeypatch, calls)
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")

    import case_memory_router

    app = FastAPI(
        dependencies=[
            Depends(case_memory_router.case_memory_mode_request_guard),
            Depends(auth_module.require_authenticated_by_default),
        ]
    )
    app.include_router(case_memory_router.router)
    with TestClient(app) as client:
        response = client.post(
            "/admin/case-memory/validate",
            json={
                "dataset_name": "Offline validation",
                "records": [
                    {
                        "source_grievance_id": "HIST-TEST-1",
                        "complaint_text": "A valid historical complaint.",
                    }
                ],
            },
        )

    assert response.status_code == 200
    assert response.json()["valid"] is True
    assert "database" not in calls
    assert "global_authentication_database" in calls
    assert "authentication" in calls


def test_judging_workflow_skips_generic_case_memory(monkeypatch):
    from policy_agent.workflow import ConfirmedGrievanceWorkflow

    order = []

    def forbidden_case_memory(_self, _state):
        pytest.fail("JUDGING_MODE invoked the generic Case Memory node.")

    def policy_node(_self, _state):
        order.append("policy")
        return {
            "decision": SimpleNamespace(policy_status="HUMAN_REVIEW_REQUIRED"),
            "next_stage": "human_review",
        }

    def human_review_node(_self, _state):
        order.append("human_review")
        return {"assigned_status": "Under Review"}

    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    monkeypatch.setattr(
        ConfirmedGrievanceWorkflow,
        "_case_memory_node",
        forbidden_case_memory,
    )
    monkeypatch.setattr(
        ConfirmedGrievanceWorkflow,
        "_policy_agent_node",
        policy_node,
    )
    monkeypatch.setattr(
        ConfirmedGrievanceWorkflow,
        "_human_review_node",
        human_review_node,
    )

    result = ConfirmedGrievanceWorkflow().run(
        policy_input=SimpleNamespace(citizen_confirmed=True),
        master_entries=[],
    )

    assert order == ["policy", "human_review"]
    assert result["case_memory_status"] == "SKIPPED_JUDGING_MODE_ISOLATION"
    assert result["case_memory_report"] is None


def test_production_workflow_keeps_generic_case_memory_order(monkeypatch):
    from policy_agent.workflow import ConfirmedGrievanceWorkflow

    order = []

    def case_memory_node(_self, _state):
        order.append("case_memory")
        return {
            "case_memory_status": "RETRIEVED",
            "case_memory_report": SimpleNamespace(matches=[]),
        }

    def policy_node(_self, _state):
        order.append("policy")
        return {
            "decision": SimpleNamespace(policy_status="HUMAN_REVIEW_REQUIRED"),
            "next_stage": "human_review",
        }

    def human_review_node(_self, _state):
        order.append("human_review")
        return {"assigned_status": "Under Review"}

    monkeypatch.delenv("JANSETU_EXECUTION_MODE", raising=False)
    monkeypatch.setattr(
        ConfirmedGrievanceWorkflow,
        "_case_memory_node",
        case_memory_node,
    )
    monkeypatch.setattr(
        ConfirmedGrievanceWorkflow,
        "_policy_agent_node",
        policy_node,
    )
    monkeypatch.setattr(
        ConfirmedGrievanceWorkflow,
        "_human_review_node",
        human_review_node,
    )

    result = ConfirmedGrievanceWorkflow().run(
        policy_input=SimpleNamespace(citizen_confirmed=True),
        master_entries=[],
    )

    assert order == ["case_memory", "policy", "human_review"]
    assert result["case_memory_status"] == "RETRIEVED"


def test_generic_case_memory_persistence_remains_enabled_outside_judging_mode(
    monkeypatch,
):
    from case_memory_agent.rag import persist_case_memory_retrieval

    class RetrievalRow:
        grievance_id = object()

        def __init__(self, **values):
            self.__dict__.update(values)

    class FakeQuery:
        def filter(self, *_args, **_kwargs):
            return self

        def first(self):
            return None

    class FakeDatabase:
        def __init__(self):
            self.added = []

        def query(self, _model):
            return FakeQuery()

        def add(self, row):
            self.added.append(row)

        def flush(self):
            pass

    monkeypatch.delenv("JANSETU_EXECUTION_MODE", raising=False)
    database = FakeDatabase()
    result = SimpleNamespace(
        history_status="NO_MATCHING_CASES",
        matches=[],
        query_text="Production complaint query",
        query_language=None,
        embedding_model="test-embedding",
        similarity_threshold=0.25,
        top_k=3,
        matched_count=0,
        sensitive_excluded_count=0,
        pii_masked=True,
        contextual_summary=None,
        summary_model=None,
    )

    row = persist_case_memory_retrieval(
        db=database,
        models_module=SimpleNamespace(CaseMemoryRetrieval=RetrievalRow),
        grievance_id="GRV-PROD",
        result=result,
    )

    assert row.query_text == "Production complaint query"
    assert database.added == [row]
