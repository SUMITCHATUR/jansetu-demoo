from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import inspect
import json
import sys
from types import ModuleType, SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy.sql import operators


_ROOT = Path(__file__).resolve().parents[2]
_AI_AGENTS = _ROOT / "ai-agents"
for _path in (_AI_AGENTS, _ROOT / "backend"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))


@contextmanager
def _observation(*_args, **_kwargs):
    yield SimpleNamespace(update=lambda **_values: None)


_observability_stub = ModuleType("observability")
_observability_stub.observation = _observation
_observability_stub.active_trace_context = lambda: {}
_had_observability = "observability" in sys.modules
_original_observability = sys.modules.get("observability")
sys.modules["observability"] = _observability_stub
try:
    import models
    import policy_router
    from auth import (
        AuthenticatedPrincipal,
        AuthRole,
        _is_public_request,
        _resolve_principal,
        require_admin,
    )
    from case_memory_agent.organizer_workflow_adapter import (
        OrganizerWorkflowIssue,
        OrganizerWorkflowIssueCode,
        OrganizerWorkflowResult,
        OrganizerWorkflowStatus,
    )
    from policy_agent import workflow as policy_workflow
    from policy_agent.engine import evaluate_policy
    from policy_agent.organizer_mapping import _parse_jurisdiction
    from policy_agent.schemas import (
        CategoryMasterRecordInput,
        DepartmentDirectoryPolicyEntry,
        PolicyEvaluationInput,
    )
finally:
    if _had_observability:
        sys.modules["observability"] = _original_observability
    else:
        sys.modules.pop("observability", None)


_ORGANIZER_AUDIT_ACTION = "ORGANIZER_EVIDENCE_RETRIEVED"
_GRIEVANCE_ID = "G-ORGANIZER-TEST-1"


class FakeOfflineEmbedder:
    model_name = "fake-offline-organizer-embedder"

    def __init__(self) -> None:
        self.encoded_texts: list[str] = []

    def encode(self, texts):
        self.encoded_texts.extend(texts)
        return [[1.0, 0.0] for _ in texts]


class NoMatchOfflineEmbedder(FakeOfflineEmbedder):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def encode(self, texts):
        self.calls += 1
        self.encoded_texts.extend(texts)
        is_query = self.calls > 1
        return [[0.0, 1.0] if is_query else [1.0, 0.0] for _ in texts]


class FailingOfflineEmbedder(FakeOfflineEmbedder):
    def encode(self, _texts):
        raise RuntimeError("private embedding failure detail")


def _clause_matches(row: object, clause: object) -> bool:
    left = getattr(clause, "left", None)
    key = getattr(left, "key", None) or getattr(left, "name", None)
    if key is None:
        return True
    operator = getattr(clause, "operator", None)
    right = getattr(clause, "right", None)
    right = getattr(right, "value", right)
    value = getattr(row, key, None)
    if operator is operators.eq:
        return value == right
    try:
        return bool(operator(value, right))
    except Exception:
        return False


class _FakeQuery:
    def __init__(self, rows: list[object]) -> None:
        self._rows = rows
        self._clauses: list[object] = []

    def filter(self, *clauses: object) -> "_FakeQuery":
        self._clauses.extend(clauses)
        return self

    def order_by(self, *_args: object) -> "_FakeQuery":
        return self

    def _matches(self, row: object) -> bool:
        return all(_clause_matches(row, clause) for clause in self._clauses)

    def all(self) -> list[object]:
        return [row for row in self._rows if self._matches(row)]

    def first(self) -> object | None:
        rows = self.all()
        return rows[0] if rows else None


class _FakeSavepoint:
    def __init__(self, db: "_FakeDB") -> None:
        self._db = db

    def __enter__(self) -> "_FakeSavepoint":
        self._db.events.append("savepoint_begin")
        return self

    def __exit__(self, exc_type, _exc, _tb) -> bool:
        self._db.events.append(
            "savepoint_rollback" if exc_type is not None else "savepoint_release"
        )
        return False


class _FakeDB:
    def __init__(self) -> None:
        self.rows: list[object] = []
        self.events: list[str] = []
        self.fail_next_flush = False

    def query(self, _model: object) -> _FakeQuery:
        self.events.append("query")
        return _FakeQuery(self.rows)

    def add(self, obj: object) -> None:
        self.events.append("add")
        self.rows.append(obj)

    def flush(self) -> None:
        self.events.append("flush")
        if self.fail_next_flush:
            self.fail_next_flush = False
            raise RuntimeError("simulated flush failure")

    def begin_nested(self) -> _FakeSavepoint:
        return _FakeSavepoint(self)

    def rollback(self) -> None:
        self.events.append("outer_rollback")


def _policy_inputs(monkeypatch, *, protected: bool = False):
    from case_memory_agent.organizer_dataset import (
        load_approved_organizer_pack_for_judging,
    )

    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    monkeypatch.setenv("JUDGING_ORGANIZER_PACK_ENABLED", "true")
    pack = load_approved_organizer_pack_for_judging(opt_in=True)
    if protected:
        category = next(
            item
            for item in pack.categories
            if item.sensitive or item.identity_hiding
        )
    else:
        category = next(
            item
            for item in pack.categories
            if item.category == "Water Supply"
            and item.subcategory == "Pipeline leakage"
            and not item.sensitive
            and not item.identity_hiding
        )
    department = pack.departments_by_id[category.responsible_department_id]
    jurisdiction_status, jurisdiction = _parse_jurisdiction(department)
    assert jurisdiction_status == "ORGANIZER_DATASET_MATCHED"
    master_entry = CategoryMasterRecordInput(
        category_id=category.category_id,
        category=category.category,
        subcategory=category.subcategory,
        department_id=department.department_id,
        department=department.department_name,
        jurisdiction=list(jurisdiction),
        sla_days=category.sla_days,
        sensitive=category.sensitive,
        identity_hiding_required=category.identity_hiding,
        auto_resolution_allowed=category.auto_resolution_allowed,
    )
    directory_entry = DepartmentDirectoryPolicyEntry(
        department_id=department.department_id,
        department=department.department_name,
        jurisdiction=list(jurisdiction),
    )
    policy_input = PolicyEvaluationInput(
        original_complaint="A pipeline is leaking in Nanded.",
        suggested_category=category.category,
        citizen_category=category.category,
        location=jurisdiction[0],
        is_sensitive=False,
        citizen_confirmed=True,
    )
    return policy_input, [master_entry], [directory_entry]


def _trusted_decision(policy_input, master_entries, directory_entries):
    decision = evaluate_policy(policy_input, master_entries, directory_entries)
    return decision


def _state(*, decision, db, embedder=None, enabled=True, opt_in=True):
    return {
        "decision": decision,
        "db": db,
        "models_module": models,
        "grievance": SimpleNamespace(
            grievance_id=_GRIEVANCE_ID,
            status="Registered",
        ),
        "organizer_evidence_enabled": enabled,
        "organizer_evidence_opt_in": opt_in,
        "organizer_evidence_embedder": (
            embedder if embedder is not None else FakeOfflineEmbedder()
        ),
    }


def _organizer_rows(db: _FakeDB) -> list[object]:
    return [
        row
        for row in db.rows
        if getattr(row, "action", None) == _ORGANIZER_AUDIT_ACTION
    ]


def _run_evidence_node(monkeypatch, db, *, embedder=None, enabled=True, opt_in=True):
    policy_input, master_entries, directory_entries = _policy_inputs(monkeypatch)
    decision = _trusted_decision(policy_input, master_entries, directory_entries)
    state = _state(
        decision=decision,
        db=db,
        embedder=embedder,
        enabled=enabled,
        opt_in=opt_in,
    )
    update = policy_workflow.ConfirmedGrievanceWorkflow()._organizer_evidence_node(
        state
    )
    return update, state


def _admin_principal() -> AuthenticatedPrincipal:
    return AuthenticatedPrincipal(
        user_id=1,
        username="admin",
        role=AuthRole.ADMIN,
        department_id=None,
    )


def test_trusted_evidence_persists_allowlisted_snapshot(monkeypatch):
    db = _FakeDB()
    update, state = _run_evidence_node(monkeypatch, db)

    assert update["organizer_evidence_status"] == "MATCHES_AVAILABLE"
    rows = _organizer_rows(db)
    assert len(rows) == 1
    row = rows[0]
    assert row.entity_type == "grievance"
    assert row.entity_id == _GRIEVANCE_ID
    assert row.performed_by == "AI_SYSTEM"
    assert row.status == "SUCCESS"

    payload = json.loads(row.details)
    assert payload["schema"] == "organizer-evidence-audit-v1"
    assert payload["status"] == "MATCHES_AVAILABLE"
    assert payload["advisory_only"] is True
    assert payload["government_verification_status"] == "NOT_PERFORMED"
    assert payload["dataset_id"]
    assert payload["manifest_version"]
    assert payload["manifest_sha256"]
    assert payload["score_semantics"]
    assert payload["records"], "expected persisted evidence records"
    for record in payload["records"]:
        assert set(record) == {
            "record_key",
            "category_id",
            "similarity_score",
            "review_reasons",
        }
        assert isinstance(record["review_reasons"], list)
        assert all(isinstance(reason, str) for reason in record["review_reasons"])

    details_text = row.details
    for forbidden in (
        "pipeline is leaking",
        "Nanded",
        "source_grievance_id",
        "source_file_sha256",
        "dataset_reference",
        "complaint",
        "location",
    ):
        assert forbidden not in details_text

    # Persistence must not alter the trusted decision or workflow state keys.
    decision = state["decision"]
    assert set(update) == {
        "organizer_evidence_status",
        "organizer_evidence_report",
    }
    assert decision.model_dump()["policy_status"] == "APPROVED"


def test_retry_does_not_create_duplicate_audit_entries(monkeypatch):
    db = _FakeDB()
    policy_input, master_entries, directory_entries = _policy_inputs(monkeypatch)
    decision = _trusted_decision(policy_input, master_entries, directory_entries)
    state = _state(decision=decision, db=db)
    workflow = policy_workflow.ConfirmedGrievanceWorkflow()

    workflow._organizer_evidence_node(state)
    workflow._organizer_evidence_node(state)
    workflow._organizer_evidence_node(state)

    assert len(_organizer_rows(db)) == 1


@pytest.mark.parametrize(
    "gate",
    ["disabled", "pack_flag_off", "opt_in_off", "non_judging_mode"],
)
def test_disabled_gates_do_not_persist(monkeypatch, gate):
    db = _FakeDB()
    enabled = True
    opt_in = True
    if gate == "disabled":
        enabled = False
    elif gate == "pack_flag_off":
        pass
    elif gate == "opt_in_off":
        opt_in = False
    elif gate == "non_judging_mode":
        pass

    policy_input, master_entries, directory_entries = _policy_inputs(monkeypatch)
    if gate == "pack_flag_off":
        monkeypatch.setenv("JUDGING_ORGANIZER_PACK_ENABLED", "false")
    elif gate == "non_judging_mode":
        monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")
    decision = _trusted_decision(policy_input, master_entries, directory_entries)
    state = _state(
        decision=decision,
        db=db,
        enabled=enabled,
        opt_in=opt_in,
    )

    update = policy_workflow.ConfirmedGrievanceWorkflow()._organizer_evidence_node(
        state
    )

    assert update["organizer_evidence_status"] in {
        "DISABLED",
        "GATE_UNSATISFIED",
    }
    assert _organizer_rows(db) == []


def test_sensitive_review_and_untrusted_decisions_do_not_persist(monkeypatch):
    workflow = policy_workflow.ConfirmedGrievanceWorkflow()

    # Sensitive/protected decision -> organizer node unreachable.
    protected_input, protected_master, protected_directory = _policy_inputs(
        monkeypatch, protected=True
    )
    protected_decision = _trusted_decision(
        protected_input, protected_master, protected_directory
    )
    assert protected_decision.is_sensitive or protected_decision.identity_hiding_required
    route_state = {
        "decision": protected_decision,
        "next_stage": "human_review",
        "organizer_evidence_enabled": True,
    }
    assert (
        workflow._route_after_policy_evidence(route_state)
        != "organizer_evidence_node"
    )

    # Untrusted mutated decision -> organizer node unreachable.
    policy_input, master_entries, directory_entries = _policy_inputs(monkeypatch)
    decision = _trusted_decision(policy_input, master_entries, directory_entries)
    tampered = decision.model_copy(update={"sla_days": 9999})
    route_state = {
        "decision": tampered,
        "next_stage": "action_agent",
        "organizer_evidence_enabled": True,
    }
    assert (
        workflow._route_after_policy_evidence(route_state)
        != "organizer_evidence_node"
    )

    # Even if the node were invoked directly, the persist helper refuses
    # untrusted decisions.
    db = _FakeDB()
    state = _state(decision=tampered, db=db)
    policy_workflow._persist_organizer_evidence_audit(
        state,
        OrganizerWorkflowResult(status=OrganizerWorkflowStatus.MATCHES_AVAILABLE),
    )
    assert _organizer_rows(db) == []


def test_tampered_bundle_is_not_persisted(monkeypatch):
    db = _FakeDB()
    policy_input, master_entries, directory_entries = _policy_inputs(monkeypatch)
    decision = _trusted_decision(policy_input, master_entries, directory_entries)
    state = _state(decision=decision, db=db)

    for bundle in (object(), SimpleNamespace(records=())):
        policy_workflow._persist_organizer_evidence_audit(
            state,
            OrganizerWorkflowResult(
                status=OrganizerWorkflowStatus.MATCHES_AVAILABLE,
                evidence_bundle=bundle,
            ),
        )
    assert _organizer_rows(db) == []


@pytest.mark.parametrize(
    ("embedder", "expected_status"),
    [
        (NoMatchOfflineEmbedder(), "NO_MATCHES"),
        (FailingOfflineEmbedder(), "RETRIEVAL_UNAVAILABLE"),
    ],
)
def test_no_matches_and_failures_persist_only_controlled_statuses(
    monkeypatch, embedder, expected_status
):
    db = _FakeDB()
    update, _state_obj = _run_evidence_node(monkeypatch, db, embedder=embedder)

    assert update["organizer_evidence_status"] == expected_status
    rows = _organizer_rows(db)
    assert len(rows) == 1
    payload = json.loads(rows[0].details)
    assert payload["schema"] == "organizer-evidence-audit-v1"
    assert payload["status"] == expected_status
    assert payload["advisory_only"] is True
    assert payload["government_verification_status"] == "NOT_PERFORMED"
    assert "private embedding failure detail" not in rows[0].details
    if expected_status == "NO_MATCHES":
        assert payload["records"] == []
    else:
        assert "records" not in payload
        assert payload["issues"]
        assert all(
            set(issue) == {"code"}
            for issue in payload["issues"]
        )


def _persisted_db(monkeypatch, db=None):
    db = db or _FakeDB()
    _run_evidence_node(monkeypatch, db)
    return db


def test_admin_can_read_evidence_in_judging_mode(monkeypatch):
    db = _persisted_db(monkeypatch)

    result = policy_router.get_grievance_organizer_evidence(
        _GRIEVANCE_ID,
        _principal=_admin_principal(),
        db=db,
    )

    assert result["grievance_id"] == _GRIEVANCE_ID
    assert len(result["entries"]) == 1
    entry = result["entries"][0]
    assert entry["status"] == "MATCHES_AVAILABLE"
    assert entry["advisory_only"] is True
    assert entry["government_verification_status"] == "NOT_PERFORMED"
    assert entry["dataset_id"]
    assert entry["manifest_sha256"]
    assert entry["records"]
    for record in entry["records"]:
        assert set(record) == {
            "record_key",
            "category_id",
            "similarity_score",
            "review_reasons",
        }
    assert "created_at" in entry
    response_text = json.dumps(result)
    for forbidden in (
        "pipeline is leaking",
        "Nanded",
        "source_grievance_id",
        "source_file_sha256",
        "dataset_reference",
    ):
        assert forbidden not in response_text


def test_endpoint_returns_404_outside_judging_mode_and_without_evidence(
    monkeypatch,
):
    db = _persisted_db(monkeypatch)

    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")
    with pytest.raises(HTTPException) as outside_mode:
        policy_router.get_grievance_organizer_evidence(
            _GRIEVANCE_ID,
            _principal=_admin_principal(),
            db=db,
        )
    assert outside_mode.value.status_code == 404

    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    with pytest.raises(HTTPException) as missing:
        policy_router.get_grievance_organizer_evidence(
            "G-NO-EVIDENCE",
            _principal=_admin_principal(),
            db=db,
        )
    assert missing.value.status_code == 404


def test_endpoint_rejects_officer_collector_and_unauthenticated(monkeypatch):
    _policy_inputs(monkeypatch)

    officer = AuthenticatedPrincipal(
        user_id=2,
        username="officer",
        role=AuthRole.DEPARTMENT_OFFICER,
        department_id="D-1",
    )
    collector = AuthenticatedPrincipal(
        user_id=3,
        username="collector",
        role=AuthRole.COLLECTOR,
        department_id=None,
        district_id="EVAL-DISTRICT-NANDED",
    )
    for principal in (officer, collector):
        with pytest.raises(HTTPException) as exc:
            require_admin(principal)
        assert exc.value.status_code == 403

    # Citizens/unauthenticated callers have no bearer token -> 401.
    with pytest.raises(HTTPException) as unauthenticated:
        _resolve_principal(None, _FakeDB())
    assert unauthenticated.value.status_code == 401

    signature = inspect.signature(
        policy_router.get_grievance_organizer_evidence
    )
    dependency = signature.parameters["_principal"].default
    assert getattr(dependency, "dependency", None) is require_admin

    from starlette.requests import Request

    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/admin/grievances/G-1/organizer-evidence",
            "headers": [],
            "query_string": b"",
        }
    )
    assert _is_public_request(request) is False


def test_tampered_audit_payload_is_rejected_or_stripped(monkeypatch):
    _policy_inputs(monkeypatch)
    db = _FakeDB()

    forged = models.AuditLog(
        action=_ORGANIZER_AUDIT_ACTION,
        entity_type="grievance",
        entity_id="G-FORGED",
        performed_by="ATTACKER",
        details=json.dumps(
            {
                "schema": "wrong-schema",
                "status": "MATCHES_AVAILABLE",
                "records": [{"record_key": "forged"}],
            }
        ),
        status="SUCCESS",
    )
    db.add(forged)
    with pytest.raises(HTTPException) as invalid:
        policy_router.get_grievance_organizer_evidence(
            "G-FORGED",
            _principal=_admin_principal(),
            db=db,
        )
    assert invalid.value.status_code == 404

    smuggled = models.AuditLog(
        action=_ORGANIZER_AUDIT_ACTION,
        entity_type="grievance",
        entity_id="G-SMUGGLED",
        performed_by="ATTACKER",
        details=json.dumps(
            {
                "schema": "organizer-evidence-audit-v1",
                "status": "NO_MATCHES",
                "advisory_only": True,
                "government_verification_status": "NOT_PERFORMED",
                "dataset_id": "hackfusion4-organizer-pack",
                "manifest_version": "1",
                "manifest_sha256": "a" * 64,
                "score_semantics": "clamped_cosine_similarity_ranking_only",
                "records": [
                    {
                        "record_key": "rk-1",
                        "category_id": "cat-1",
                        "similarity_score": 0.9,
                        "review_reasons": ["JURISDICTION_MISSING"],
                        "complaint_text": "SECRET COMPLAINT",
                        "location": "Nanded",
                        "citizen_phone": "9999999999",
                    }
                ],
                "unexpected_field": "DROP ME",
            }
        ),
        status="SUCCESS",
    )
    db.add(smuggled)
    result = policy_router.get_grievance_organizer_evidence(
        "G-SMUGGLED",
        _principal=_admin_principal(),
        db=db,
    )
    response_text = json.dumps(result)
    for forbidden in (
        "SECRET COMPLAINT",
        "Nanded",
        "9999999999",
        "complaint_text",
        "citizen_phone",
        "unexpected_field",
        "DROP ME",
    ):
        assert forbidden not in response_text
    record = result["entries"][0]["records"][0]
    assert set(record) == {
        "record_key",
        "category_id",
        "similarity_score",
        "review_reasons",
    }


def _unavailable_result(
    status: OrganizerWorkflowStatus,
    code: OrganizerWorkflowIssueCode,
) -> OrganizerWorkflowResult:
    return OrganizerWorkflowResult(
        status=status,
        issues=(OrganizerWorkflowIssue(code),),
    )


def _persist_result(state_db_decision, result) -> None:
    db, decision = state_db_decision
    state = _state(decision=decision, db=db)
    policy_workflow._persist_organizer_evidence_audit(state, result)


def _decision_for(monkeypatch):
    policy_input, master_entries, directory_entries = _policy_inputs(monkeypatch)
    return _trusted_decision(policy_input, master_entries, directory_entries)


def test_audit_write_runs_inside_savepoint(monkeypatch):
    db = _FakeDB()
    _run_evidence_node(monkeypatch, db)

    events = db.events
    begin = events.index("savepoint_begin")
    query_at = events.index("query")
    add_at = events.index("add")
    flush_at = events.index("flush")
    release_at = events.index("savepoint_release")
    assert begin < query_at < add_at < flush_at < release_at
    assert "savepoint_rollback" not in events
    assert "outer_rollback" not in events


def test_flush_failure_rolls_back_savepoint_and_never_rolls_back_outer(
    monkeypatch, caplog
):
    # NOTE: the fake session cannot reproduce real PostgreSQL transaction
    # semantics; this verifies ordering only — savepoint rollback is recorded
    # before the exception is swallowed, and the outer transaction is never
    # rolled back. Real isolation is established by db.begin_nested() usage.
    db = _FakeDB()
    db.fail_next_flush = True

    update, _state_obj = _run_evidence_node(monkeypatch, db)

    assert update["organizer_evidence_status"] == "MATCHES_AVAILABLE"
    assert "savepoint_rollback" in db.events
    assert "savepoint_release" not in db.events
    assert "outer_rollback" not in db.events
    assert "Organizer evidence audit persistence failed" in caplog.text


def test_transient_failure_then_success_updates_existing_row(monkeypatch):
    db = _FakeDB()
    decision = _decision_for(monkeypatch)
    workflow = policy_workflow.ConfirmedGrievanceWorkflow()

    workflow._organizer_evidence_node(
        _state(decision=decision, db=db, embedder=FailingOfflineEmbedder())
    )
    rows = _organizer_rows(db)
    assert len(rows) == 1
    assert json.loads(rows[0].details)["status"] == "RETRIEVAL_UNAVAILABLE"

    update = workflow._organizer_evidence_node(
        _state(decision=decision, db=db, embedder=FakeOfflineEmbedder())
    )

    assert update["organizer_evidence_status"] == "MATCHES_AVAILABLE"
    rows = _organizer_rows(db)
    assert len(rows) == 1
    payload = json.loads(rows[0].details)
    assert payload["status"] == "MATCHES_AVAILABLE"
    assert payload["records"]


def test_no_matches_then_success_updates_existing_row(monkeypatch):
    db = _FakeDB()
    decision = _decision_for(monkeypatch)
    workflow = policy_workflow.ConfirmedGrievanceWorkflow()

    workflow._organizer_evidence_node(
        _state(decision=decision, db=db, embedder=NoMatchOfflineEmbedder())
    )
    assert json.loads(_organizer_rows(db)[0].details)["status"] == "NO_MATCHES"

    workflow._organizer_evidence_node(
        _state(decision=decision, db=db, embedder=FakeOfflineEmbedder())
    )

    rows = _organizer_rows(db)
    assert len(rows) == 1
    assert json.loads(rows[0].details)["status"] == "MATCHES_AVAILABLE"


def test_pack_unavailable_then_success_updates_existing_row(monkeypatch):
    db = _FakeDB()
    decision = _decision_for(monkeypatch)

    _persist_result(
        (db, decision),
        _unavailable_result(
            OrganizerWorkflowStatus.PACK_UNAVAILABLE,
            OrganizerWorkflowIssueCode.PACK_UNAVAILABLE,
        ),
    )
    assert json.loads(_organizer_rows(db)[0].details)["status"] == (
        "PACK_UNAVAILABLE"
    )

    _persist_result(
        (db, decision),
        _unavailable_result(
            OrganizerWorkflowStatus.MATCHES_AVAILABLE,
            OrganizerWorkflowIssueCode.DEPENDENCY_UNAVAILABLE,
        ),
    )
    # A MATCHES result without a trusted bundle is rejected outright.
    assert json.loads(_organizer_rows(db)[0].details)["status"] == (
        "PACK_UNAVAILABLE"
    )

    update = policy_workflow.ConfirmedGrievanceWorkflow()._organizer_evidence_node(
        _state(decision=decision, db=db, embedder=FakeOfflineEmbedder())
    )
    assert update["organizer_evidence_status"] == "MATCHES_AVAILABLE"
    rows = _organizer_rows(db)
    assert len(rows) == 1
    assert json.loads(rows[0].details)["status"] == "MATCHES_AVAILABLE"


def test_success_then_transient_failure_preserves_successful_evidence(
    monkeypatch,
):
    db = _FakeDB()
    decision = _decision_for(monkeypatch)
    workflow = policy_workflow.ConfirmedGrievanceWorkflow()

    workflow._organizer_evidence_node(
        _state(decision=decision, db=db, embedder=FakeOfflineEmbedder())
    )
    successful_details = _organizer_rows(db)[0].details
    assert json.loads(successful_details)["status"] == "MATCHES_AVAILABLE"

    _persist_result(
        (db, decision),
        _unavailable_result(
            OrganizerWorkflowStatus.RETRIEVAL_UNAVAILABLE,
            OrganizerWorkflowIssueCode.RETRIEVAL_UNAVAILABLE,
        ),
    )
    _persist_result(
        (db, decision),
        _unavailable_result(
            OrganizerWorkflowStatus.NO_MATCHES,
            OrganizerWorkflowIssueCode.DEPENDENCY_UNAVAILABLE,
        ),
    )

    rows = _organizer_rows(db)
    assert len(rows) == 1
    assert rows[0].details == successful_details


def test_new_matches_snapshot_replaces_previous_row(monkeypatch):
    db = _FakeDB()
    decision = _decision_for(monkeypatch)

    stale_payload = {
        "schema": "organizer-evidence-audit-v1",
        "status": "MATCHES_AVAILABLE",
        "advisory_only": True,
        "government_verification_status": "NOT_PERFORMED",
        "dataset_id": "hackfusion4-organizer-pack",
        "manifest_version": "old-manifest",
        "manifest_sha256": "b" * 64,
        "score_semantics": "clamped_cosine_similarity_ranking_only",
        "records": [],
        "evidence_issues": [],
    }
    db.add(
        models.AuditLog(
            action=_ORGANIZER_AUDIT_ACTION,
            entity_type="grievance",
            entity_id=_GRIEVANCE_ID,
            performed_by="AI_SYSTEM",
            details=json.dumps(stale_payload),
            status="SUCCESS",
        )
    )

    update = policy_workflow.ConfirmedGrievanceWorkflow()._organizer_evidence_node(
        _state(decision=decision, db=db, embedder=FakeOfflineEmbedder())
    )

    assert update["organizer_evidence_status"] == "MATCHES_AVAILABLE"
    rows = _organizer_rows(db)
    assert len(rows) == 1
    payload = json.loads(rows[0].details)
    assert payload["status"] == "MATCHES_AVAILABLE"
    assert payload["manifest_sha256"] != "b" * 64
    assert payload["manifest_sha256"] == (
        update["organizer_evidence_report"].manifest_sha256
    )
    assert payload["records"]


def test_identical_retry_skips_write(monkeypatch):
    db = _FakeDB()
    _run_evidence_node(monkeypatch, db)
    flushes_after_first = db.events.count("flush")
    assert flushes_after_first == 1

    policy_input, master_entries, directory_entries = _policy_inputs(monkeypatch)
    decision = _trusted_decision(policy_input, master_entries, directory_entries)
    policy_workflow.ConfirmedGrievanceWorkflow()._organizer_evidence_node(
        _state(decision=decision, db=db)
    )

    assert len(_organizer_rows(db)) == 1
    assert db.events.count("flush") == flushes_after_first


def _valid_sanitizer_payload(**overrides):
    payload = {
        "schema": "organizer-evidence-audit-v1",
        "status": "MATCHES_AVAILABLE",
        "advisory_only": True,
        "government_verification_status": "NOT_PERFORMED",
        "dataset_id": "hackfusion4-organizer-pack",
        "manifest_version": "v1",
        "manifest_sha256": "a" * 64,
        "score_semantics": "clamped_cosine_similarity_ranking_only",
        "records": [
            {
                "record_key": "rk-1",
                "category_id": "cat-1",
                "similarity_score": 0.5,
                "review_reasons": ["JURISDICTION_MISSING"],
            }
        ],
        "issues": [],
        "evidence_issues": [],
    }
    payload.update(overrides)
    return payload


def _plant_audit_row(db: _FakeDB, entity_id: str, payload: dict) -> None:
    db.add(
        models.AuditLog(
            action=_ORGANIZER_AUDIT_ACTION,
            entity_type="grievance",
            entity_id=entity_id,
            performed_by="AI_SYSTEM",
            details=json.dumps(payload),
            status="SUCCESS",
        )
    )


def _endpoint_404(entity_id: str, db: _FakeDB) -> None:
    with pytest.raises(HTTPException) as exc:
        policy_router.get_grievance_organizer_evidence(
            entity_id,
            _principal=_admin_principal(),
            db=db,
        )
    assert exc.value.status_code == 404


@pytest.mark.parametrize(
    "payload",
    [
        _valid_sanitizer_payload(government_verification_status="VERIFIED"),
        _valid_sanitizer_payload(advisory_only=False),
        _valid_sanitizer_payload(dataset_id="other-dataset"),
        _valid_sanitizer_payload(manifest_sha256="not-a-sha"),
        _valid_sanitizer_payload(manifest_sha256="A" * 64),
        _valid_sanitizer_payload(manifest_version=""),
        _valid_sanitizer_payload(manifest_version=123),
        _valid_sanitizer_payload(manifest_version="x" * 201),
        _valid_sanitizer_payload(score_semantics="other_semantics"),
        _valid_sanitizer_payload(records="not-a-list"),
        _valid_sanitizer_payload(
            records=[
                {
                    "record_key": 123,
                    "category_id": "cat-1",
                    "similarity_score": 0.5,
                    "review_reasons": [],
                }
            ]
        ),
        _valid_sanitizer_payload(
            records=[
                {
                    "record_key": "",
                    "category_id": "cat-1",
                    "similarity_score": 0.5,
                    "review_reasons": [],
                }
            ]
        ),
        _valid_sanitizer_payload(
            records=[
                {
                    "record_key": "rk",
                    "category_id": None,
                    "similarity_score": 0.5,
                    "review_reasons": [],
                }
            ]
        ),
        _valid_sanitizer_payload(
            records=[
                {
                    "record_key": "rk",
                    "category_id": "cat",
                    "similarity_score": 1.5,
                    "review_reasons": [],
                }
            ]
        ),
        _valid_sanitizer_payload(
            records=[
                {
                    "record_key": "rk",
                    "category_id": "cat",
                    "similarity_score": True,
                    "review_reasons": [],
                }
            ]
        ),
        _valid_sanitizer_payload(
            records=[
                {
                    "record_key": "rk",
                    "category_id": "cat",
                    "similarity_score": "0.5",
                    "review_reasons": [],
                }
            ]
        ),
        _valid_sanitizer_payload(
            records=[
                {
                    "record_key": "rk",
                    "category_id": "cat",
                    "similarity_score": 0.5,
                    "review_reasons": ["NOT_AN_ALLOWED_REASON"],
                }
            ]
        ),
        _valid_sanitizer_payload(
            records=[
                {
                    "record_key": "rk",
                    "category_id": "cat",
                    "similarity_score": 0.5,
                    "review_reasons": "JURISDICTION_MISSING",
                }
            ]
        ),
        _valid_sanitizer_payload(issues=[{"code": "NOT_A_WORKFLOW_CODE"}]),
        _valid_sanitizer_payload(
            evidence_issues=[{"code": "NOT_AN_EVIDENCE_CODE"}]
        ),
        _valid_sanitizer_payload(evidence_issues="not-a-list"),
    ],
)
def test_strict_sanitizer_rejects_invalid_entries(monkeypatch, payload):
    _policy_inputs(monkeypatch)
    db = _FakeDB()
    _plant_audit_row(db, "G-INVALID", payload)
    _endpoint_404("G-INVALID", db)


def test_strict_sanitizer_accepts_valid_minimal_and_bundle_entries(
    monkeypatch,
):
    _policy_inputs(monkeypatch)
    db = _FakeDB()
    _plant_audit_row(db, "G-VALID", _valid_sanitizer_payload())
    _plant_audit_row(
        db,
        "G-VALID-MINIMAL",
        {
            "schema": "organizer-evidence-audit-v1",
            "status": "RETRIEVAL_UNAVAILABLE",
            "advisory_only": True,
            "government_verification_status": "NOT_PERFORMED",
            "issues": [
                {"code": "RETRIEVAL_UNAVAILABLE", "result_index": None}
            ],
        },
    )

    full = policy_router.get_grievance_organizer_evidence(
        "G-VALID",
        _principal=_admin_principal(),
        db=db,
    )
    assert full["entries"][0]["status"] == "MATCHES_AVAILABLE"
    assert full["entries"][0]["records"][0]["record_key"] == "rk-1"

    minimal = policy_router.get_grievance_organizer_evidence(
        "G-VALID-MINIMAL",
        _principal=_admin_principal(),
        db=db,
    )
    entry = minimal["entries"][0]
    assert entry["status"] == "RETRIEVAL_UNAVAILABLE"
    assert entry["records"] == []
    assert entry["dataset_id"] is None
    assert entry["issues"] == [
        {"code": "RETRIEVAL_UNAVAILABLE", "result_index": None}
    ]
