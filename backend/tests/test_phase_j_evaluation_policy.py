from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_AI_AGENTS_DIR = _BACKEND_DIR.parent / "ai-agents"
for _p in (str(_BACKEND_DIR), str(_AI_AGENTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import models  # noqa: E402
from action_agent.executor import import_department_directory  # noqa: E402
from auth import AuthRole, create_access_token, create_auth_user  # noqa: E402
from conftest import post_confirmed_grievance  # noqa: E402
from database import Base, get_db  # noqa: E402
from judging_policy_setup import (  # noqa: E402
    EVALUATION_CATEGORY_NAME,
    EVALUATION_CLASSIFICATION,
    EVALUATION_DEPARTMENT_ID,
    EVALUATION_DEPARTMENT_NAME,
    EVALUATION_DESK_OFFICER_NAME,
    EVALUATION_LOCATION,
    build_category_master_import_request,
    build_directory_import_request,
    build_evaluation_category_records,
    build_evaluation_directory_records,
    validate_evaluation_policy_definition,
)
from main import app  # noqa: E402
from policy_agent.engine import evaluate_policy  # noqa: E402
from policy_agent.importer import get_active_master_entries, get_master_status, import_category_master  # noqa: E402
from policy_agent.schemas import (  # noqa: E402
    CategoryMasterRecordInput,
    DepartmentDirectoryPolicyEntry,
    PolicyEvaluationInput,
)
from sla_monitoring import evaluate_sla_grievance, get_sla_overview  # noqa: E402


@asynccontextmanager
async def _phase_j_isolated_lifespan(_app):
    yield


@pytest.fixture()
def phase_j_env(tmp_path, monkeypatch):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    monkeypatch.setenv("JUDGING_SLA_DAYS", "3")
    monkeypatch.setenv("AT_RISK_WINDOW_HOURS", "24")
    monkeypatch.setenv("SLA_DAY_CONVENTION", "calendar_days")
    monkeypatch.setenv("CHROMA_PERSIST_DIR", "./chroma_data_judging")
    monkeypatch.setenv("CHROMA_COLLECTION_NAME", "historical_grievances_evaluation")
    monkeypatch.setenv("SLA_SCHEDULER_ENABLED", "false")
    monkeypatch.setenv(
        "AUTH_TOKEN_SECRET",
        "phase-j-isolated-test-auth-secret-32plus-bytes",
    )

    import case_memory_agent.config as cm_config
    import case_memory_agent.rag as rag

    judging_env = tmp_path / ".env.judging"
    judging_env.write_text(
        "JANSETU_EXECUTION_MODE=JUDGING_MODE\n"
        "JANSETU_DEMO_MODE=true\n"
        "DB_NAME=jansetu_judging\n"
        f"CHROMA_PERSIST_DIR={cm_config.JUDGING_CHROMA_DIR}\n"
        "CHROMA_COLLECTION_NAME=historical_grievances_evaluation\n"
        "SLA_SCHEDULER_ENABLED=false\n"
        "JUDGING_SLA_DAYS=3\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(cm_config, "JUDGING_ENV_PATH", judging_env)

    class EmptyEmbedder:
        model_name = "isolated-phase-j-embedder"

        def encode(self, texts):
            return [[1.0, 0.0] for _ in texts]

    class EmptyStore:
        def upsert_records(self, records, embedder=None):
            return len(records)

        def query(self, *args, **kwargs):
            return []

    monkeypatch.setattr(rag, "get_vector_store", lambda *_: EmptyStore())
    monkeypatch.setattr(rag, "get_embedding_provider", lambda *_: EmptyEmbedder())

    db_file = tmp_path / "phase_j_judging.db"
    test_engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)
    Base.metadata.create_all(bind=test_engine)

    with TestingSessionLocal() as db:
        # Preserve an existing GRV-F72A9139 record from before policy import
        db.add(
            models.Grievance(
                grievance_id="GRV-F72A9139",
                complaint_text="Initial complaint before policy load.",
                location=EVALUATION_LOCATION,
                category="AI-generated: Water Supply",
                department="Pending Policy Check",
                status="Under Review",
                policy_status="MASTER_DATA_UNAVAILABLE",
                requires_human_review=True,
                review_reason="Official Grievance Category Master is unavailable.",
                sla_status="SLA_UNAVAILABLE",
            )
        )
        admin = create_auth_user(
            db,
            username="judging.admin",
            password="JudgingAdminPassword2026!",
            role=AuthRole.ADMIN,
        )
        db.add(admin)
        db.commit()
        db.refresh(admin)
        admin_id = admin.id

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    previous_lifespan = app.router.lifespan_context
    app.router.lifespan_context = _phase_j_isolated_lifespan
    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            client.headers.update({"Authorization": f"Bearer {create_access_token(admin_id)}"})
            yield client, TestingSessionLocal
    finally:
        app.router.lifespan_context = previous_lifespan
        app.dependency_overrides.clear()
        test_engine.dispose()


def _import_phase_j_policy(db) -> None:
    import_category_master(db, build_category_master_import_request("judging.admin"), models)
    import_department_directory(db, build_directory_import_request("judging.admin"), models)


def test_phase_j_policy_definition_and_idempotent_import(phase_j_env):
    client, SessionLocal = phase_j_env
    validation = validate_evaluation_policy_definition()
    assert validation["valid_categories"] == 9
    assert validation["valid_departments"] == 9
    assert validation["water_supply_preserved"] is True
    assert len(validation["category_ids"]) == 9
    assert len(validation["department_ids"]) == 9
    assert validation["jurisdiction_report"]["explicit_district_wide_category_records"] == 0
    assert validation["jurisdiction_report"]["explicit_district_wide_directory_records"] == 0

    with SessionLocal() as db:
        first_cat = import_category_master(
            db, build_category_master_import_request("judging.admin"), models
        )
        second_cat = import_category_master(
            db, build_category_master_import_request("judging.admin"), models
        )
        first_dir = import_department_directory(
            db, build_directory_import_request("judging.admin"), models
        )
        second_dir = import_department_directory(
            db, build_directory_import_request("judging.admin"), models
        )
        assert "already active" in second_cat.message
        assert "already active" in second_dir.message
        assert first_cat.dataset_id == second_cat.dataset_id
        assert db.query(models.CategoryMasterDataset).count() == 1
        assert db.query(models.CategoryMasterEntry).count() == 9
        assert db.query(models.DepartmentDirectoryEntry).count() == 9

        # Existing historical complaint GRV-F72A9139 remains untouched
        legacy = (
            db.query(models.Grievance)
            .filter(models.Grievance.grievance_id == "GRV-F72A9139")
            .one()
        )
        assert legacy.policy_status == "MASTER_DATA_UNAVAILABLE"
        assert legacy.sla_status == "SLA_UNAVAILABLE"
        assert legacy.department == "Pending Policy Check"

    status_resp = client.get("/policy/master/status")
    assert status_resp.status_code == 200
    status_data = status_resp.json()
    assert status_data["available"] is True
    assert status_data["classification"] == EVALUATION_CLASSIFICATION
    assert status_data["dataset_source"] == "JanSetu AI Application Evaluation Policy"
    assert status_data["dataset_version"] == "1.0.0"
    assert status_data["jurisdictions"] == [EVALUATION_LOCATION]
    assert status_data["judging_sla_days"] == 3


def test_nine_category_configuration_preserves_water_supply():
    categories = build_evaluation_category_records()
    directory = build_evaluation_directory_records()

    assert len(categories) == 9
    assert len(directory) == 9
    water = next(row for row in categories if row["category_id"] == "EVAL-CAT-WATER-001")
    assert water["category"] == "Water Supply"
    assert water["subcategory"] == "Water Supply Interruption"
    assert water["department_id"] == "EVAL-DEPT-WATER"
    assert water["department"] == "Water Supply Evaluation Desk"
    assert water["sla_days"] == 3


def test_duplicate_category_and_department_ids_are_rejected(monkeypatch):
    import judging_policy_setup

    categories = build_evaluation_category_records()
    duplicate_categories = list(categories)
    duplicate_categories[1] = dict(duplicate_categories[1])
    duplicate_categories[1]["category_id"] = duplicate_categories[0]["category_id"]
    monkeypatch.setattr(
        judging_policy_setup,
        "build_evaluation_category_records",
        lambda: duplicate_categories,
    )
    with pytest.raises(RuntimeError, match="category IDs must be unique"):
        judging_policy_setup.validate_evaluation_policy_definition()

    monkeypatch.setattr(
        judging_policy_setup,
        "build_evaluation_category_records",
        build_evaluation_category_records,
    )
    directory = build_evaluation_directory_records()
    duplicate_directory = list(directory)
    duplicate_directory[1] = dict(duplicate_directory[1])
    duplicate_directory[1]["department_id"] = duplicate_directory[0]["department_id"]
    monkeypatch.setattr(
        judging_policy_setup,
        "build_evaluation_directory_records",
        lambda: duplicate_directory,
    )
    with pytest.raises(RuntimeError, match="department IDs must be unique"):
        judging_policy_setup.validate_evaluation_policy_definition()


def test_missing_department_reference_is_rejected(monkeypatch):
    import judging_policy_setup

    categories = build_evaluation_category_records()
    categories = [dict(row) for row in categories]
    categories[1]["department_id"] = "EVAL-DEPT-NOT-LISTED"
    monkeypatch.setattr(
        judging_policy_setup,
        "build_evaluation_category_records",
        lambda: categories,
    )
    with pytest.raises(RuntimeError, match="mappings are inconsistent"):
        judging_policy_setup.validate_evaluation_policy_definition()


@pytest.mark.parametrize(
    ("field", "bad_value", "message"),
    [
        ("jurisdiction", ["Another Jurisdiction"], "consistent evaluation jurisdiction"),
        ("sla_days", 0, "SLA must be between"),
        ("sla_days", 366, "SLA must be between"),
    ],
)
def test_category_jurisdiction_and_sla_validation(monkeypatch, field, bad_value, message):
    import judging_policy_setup

    categories = [dict(row) for row in build_evaluation_category_records()]
    categories[1][field] = bad_value
    monkeypatch.setattr(
        judging_policy_setup,
        "build_evaluation_category_records",
        lambda: categories,
    )
    with pytest.raises(RuntimeError, match=message):
        judging_policy_setup.validate_evaluation_policy_definition()


def test_directory_jurisdiction_and_mock_adapter_validation(monkeypatch):
    import judging_policy_setup

    directory = [dict(row) for row in build_evaluation_directory_records()]
    directory[1]["jurisdiction"] = ["Another Jurisdiction"]
    monkeypatch.setattr(
        judging_policy_setup,
        "build_evaluation_directory_records",
        lambda: directory,
    )
    with pytest.raises(RuntimeError, match="consistent evaluation jurisdiction"):
        judging_policy_setup.validate_evaluation_policy_definition()

    directory = [dict(row) for row in build_evaluation_directory_records()]
    directory[1]["contact_channel"] = "EXTERNAL_WEBHOOK"
    monkeypatch.setattr(
        judging_policy_setup,
        "build_evaluation_directory_records",
        lambda: directory,
    )
    with pytest.raises(RuntimeError, match="DEV_MOCK_ADAPTER"):
        judging_policy_setup.validate_evaluation_policy_definition()


def test_validation_reports_replacement_and_dry_run_is_pure():
    validation = validate_evaluation_policy_definition()
    assert "replaces all active" in validation["replacement_warning"]


def test_run_dry_run_reports_existing_state_without_writes(phase_j_env, monkeypatch):
    import judging_policy_setup

    _client, session_factory = phase_j_env
    monkeypatch.setattr(
        judging_policy_setup,
        "_verify_judging_database_identity",
        lambda _db, _engine: "jansetu_judging",
    )

    class DummyEngine:
        pass

    with session_factory() as db:
        before_categories = db.query(models.CategoryMasterEntry).count()
        before_directories = db.query(models.DepartmentDirectoryEntry).count()
        before_grievances = db.query(models.Grievance).count()
        summary = judging_policy_setup.run_dry_run(db, DummyEngine())
        assert db.query(models.CategoryMasterEntry).count() == before_categories
        assert db.query(models.DepartmentDirectoryEntry).count() == before_directories
        assert db.query(models.Grievance).count() == before_grievances
        assert summary["category_count"] == 9
        assert summary["department_count"] == 9


def test_phase_j_valid_water_supply_match_routes_sla_and_audits_ai_system(
    phase_j_env, monkeypatch
):
    client, SessionLocal = phase_j_env
    with SessionLocal() as db:
        _import_phase_j_policy(db)
        officer = create_auth_user(
            db,
            username="water.eval.officer",
            password="OfficerPassword2026!",
            role=AuthRole.DEPARTMENT_OFFICER,
            department_id=EVALUATION_DEPARTMENT_ID,
        )
        db.add(officer)
        db.commit()
        db.refresh(officer)
        officer_headers = {"Authorization": f"Bearer {create_access_token(officer.id)}"}

    # Ensure no external HTTP requests are made
    import httpx

    def forbid_http(*args, **kwargs):
        raise AssertionError("External HTTP call is forbidden in JUDGING_MODE")

    monkeypatch.setattr(httpx.Client, "post", forbid_http)

    # 1 & 2. Valid Water Supply match in Demo Village -> Assigned + ON_TRACK + DEV_MOCK_ADAPTER
    reg_resp = post_confirmed_grievance(
        client,
        {
            "complaint_text": "There has been no drinking water supply for three days in Demo Village.",
            "location": EVALUATION_LOCATION,
            "suggested_category": EVALUATION_CATEGORY_NAME,
            "is_sensitive": False,
        },
    )
    assert reg_resp.status_code == 201, reg_resp.text
    reg = reg_resp.json()
    gid = reg["grievance_id"]
    assert reg["category"] == EVALUATION_CATEGORY_NAME
    assert reg["department"] == EVALUATION_DEPARTMENT_NAME
    assert reg["status"] == "Assigned"

    with SessionLocal() as db:
        grievance = db.query(models.Grievance).filter_by(grievance_id=gid).one()
        assert grievance.policy_status == "APPROVED"
        assert grievance.requires_human_review is False
        assert grievance.department == EVALUATION_DEPARTMENT_NAME
        assert grievance.assigned_officer == EVALUATION_DESK_OFFICER_NAME
        assert grievance.officer_assignment_status == "ASSIGNED"
        assert grievance.sla_days == 3
        assert grievance.due_at is not None
        assert grievance.sla_status == "ON_TRACK"
        created_utc = grievance.created_at.replace(tzinfo=timezone.utc) if grievance.created_at.tzinfo is None else grievance.created_at.astimezone(timezone.utc)
        due_utc = grievance.due_at.replace(tzinfo=timezone.utc) if grievance.due_at.tzinfo is None else grievance.due_at.astimezone(timezone.utc)
        assert abs((due_utc - created_utc).total_seconds() - 3 * 86400) < 5

        # 11. AI_SYSTEM action audit
        audit_rows = (
            db.query(models.AuditLog)
            .filter(models.AuditLog.entity_id == gid)
            .all()
        )
        ai_actions = {row.action for row in audit_rows if row.performed_by == "AI_SYSTEM"}
        assert {
            "AI_POLICY_DECISION",
            "DEPARTMENT_ASSIGNED",
            "OFFICER_ASSIGNED",
            "STATUS_UPDATED",
            "NOTIFICATION_DISPATCHED",
        }.issubset(ai_actions)

        # 12. No actual external notifications; DEV_MOCK_ADAPTER only & webhook SKIPPED
        notifs = db.query(models.Notification).filter_by(grievance_id=gid).all()
        assert len(notifs) == 1
        assert notifs[0].channel == "DEV_MOCK_ADAPTER"
        assert notifs[0].delivery_status == "DELIVERED_DEV_MOCK"
        webhook_exec = (
            db.query(models.ActionExecution)
            .filter_by(grievance_id=gid, action_name="trigger_webhook")
            .one()
        )
        assert webhook_exec.status == "SKIPPED"
        assert "DEV_WEBHOOK_DISABLED" in (webhook_exec.details or "")

    # Admin & Officer inspection returns explicit evaluation metadata & SLA status
    admin_detail = client.get(f"/admin/grievances/{gid}").json()
    assert admin_detail["sla_status"] == "ON_TRACK"
    assert admin_detail["routing_classification"] == EVALUATION_CLASSIFICATION
    assert admin_detail["evaluation_jurisdiction"] == [EVALUATION_LOCATION]
    assert admin_detail["sla_label"] == "APPLICATION-CONFIGURED EVALUATION SLA — NOT OFFICIAL GOVERNMENT SLA"

    officer_detail = client.get(f"/admin/grievances/{gid}", headers=officer_headers).json()
    assert officer_detail["department"] == EVALUATION_DEPARTMENT_NAME
    assert officer_detail["sla_status"] == "ON_TRACK"
    assert officer_detail["routing_classification"] == EVALUATION_CLASSIFICATION
    assert officer_detail["evaluation_jurisdiction"] == [EVALUATION_LOCATION]
    assert officer_detail["sla_label"] == "APPLICATION-CONFIGURED EVALUATION SLA — NOT OFFICIAL GOVERNMENT SLA"


def test_phase_j_fallbacks_missing_unmatched_ambiguous_sensitive_and_identity_hidden(
    phase_j_env,
):
    client, SessionLocal = phase_j_env
    with SessionLocal() as db:
        _import_phase_j_policy(db)
        entries = get_active_master_entries(db, models)
        dir_entries = [
            DepartmentDirectoryPolicyEntry.model_validate(row)
            for row in db.query(models.DepartmentDirectoryEntry).all()
        ]

    # 3. Missing jurisdiction -> HUMAN REVIEW
    missing = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="No water supply for two days.",
            location=None,
            suggested_category=EVALUATION_CATEGORY_NAME,
            citizen_confirmed=True,
        ),
        entries,
        dir_entries,
    )
    assert missing.policy_status == "JURISDICTION_UNVERIFIED"
    assert missing.requires_human_review is True
    assert missing.department_assigned is None

    # 4. Unmatched jurisdiction -> HUMAN REVIEW
    unmatched = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="No water supply in nearby village.",
            location="Other Village, Nanded district, Maharashtra",
            suggested_category=EVALUATION_CATEGORY_NAME,
            citizen_confirmed=True,
        ),
        entries,
        dir_entries,
    )
    assert unmatched.policy_status == "JURISDICTION_UNVERIFIED"
    assert unmatched.requires_human_review is True
    assert unmatched.department_assigned is None

    # 5. Ambiguous match -> HUMAN REVIEW
    ambiguous_entry = CategoryMasterRecordInput(
        **{
            **build_evaluation_category_records()[0],
            "jurisdiction": ["Demo Village, Nanded district, Maharashtra", "Demo Village"],
        }
    )
    ambiguous_dir = DepartmentDirectoryPolicyEntry(
        department_id=EVALUATION_DEPARTMENT_ID,
        department=EVALUATION_DEPARTMENT_NAME,
        jurisdiction=["Demo Village, Nanded district, Maharashtra", "Demo Village"],
    )
    ambiguous = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="Water supply stopped at main tap.",
            location=EVALUATION_LOCATION,
            suggested_category=EVALUATION_CATEGORY_NAME,
            citizen_confirmed=True,
        ),
        [ambiguous_entry],
        [ambiguous_dir],
    )
    assert ambiguous.policy_status == "JURISDICTION_UNVERIFIED"
    assert ambiguous.requires_human_review is True

    # 6. Sensitive complaint protection -> HUMAN REVIEW (and hidden from officer)
    sensitive_resp = post_confirmed_grievance(
        client,
        {
            "complaint_text": "Threatening behavior around water supply tanker in Demo Village.",
            "location": EVALUATION_LOCATION,
            "suggested_category": EVALUATION_CATEGORY_NAME,
            "is_sensitive": True,
        },
    )
    assert sensitive_resp.status_code == 201
    sensitive_data = sensitive_resp.json()
    assert sensitive_data["status"] == "Under Review"
    assert sensitive_data["department"] is None

    # 7. Identity-hidden complaint protection -> HUMAN REVIEW
    identity_entry = entries[0].model_copy(update={"identity_hiding_required": True})
    identity_decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="Confidential water supply whistleblower report.",
            location=EVALUATION_LOCATION,
            suggested_category=EVALUATION_CATEGORY_NAME,
            citizen_confirmed=True,
        ),
        [identity_entry],
        dir_entries,
    )
    assert identity_decision.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert identity_decision.identity_hiding_required is True
    assert identity_decision.requires_human_review is True


def test_phase_j_sla_unavailable_and_status_transitions(phase_j_env, monkeypatch):
    client, SessionLocal = phase_j_env
    with SessionLocal() as db:
        _import_phase_j_policy(db)
        entries = get_active_master_entries(db, models)
        dir_entries = [
            DepartmentDirectoryPolicyEntry.model_validate(row)
            for row in db.query(models.DepartmentDirectoryEntry).all()
        ]

    # 9. Valid Category Master SLA remains authoritative when JUDGING_SLA_DAYS is absent.
    monkeypatch.delenv("JUDGING_SLA_DAYS", raising=False)
    no_sla_decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="Drinking water supply has stopped near school.",
            location=EVALUATION_LOCATION,
            suggested_category=EVALUATION_CATEGORY_NAME,
            citizen_confirmed=True,
        ),
        entries,
        dir_entries,
    )
    assert no_sla_decision.policy_status == "APPROVED"
    assert no_sla_decision.sla_days == 3
    assert no_sla_decision.due_at is not None
    assert any("CATEGORY_MASTER_SLA" in item for item in no_sla_decision.policy_evidence)

    # Restore JUDGING_SLA_DAYS=3 for SLA lifecycle transitions
    monkeypatch.setenv("JUDGING_SLA_DAYS", "3")
    reg_resp = post_confirmed_grievance(
        client,
        {
            "complaint_text": "No water supply in Demo Village today.",
            "location": EVALUATION_LOCATION,
            "suggested_category": EVALUATION_CATEGORY_NAME,
            "is_sensitive": False,
        },
    )
    gid = reg_resp.json()["grievance_id"]

    # 10. SLA status transitions: ON_TRACK -> AT_RISK -> BREACHED -> RESOLVED
    with SessionLocal() as db:
        grievance = db.query(models.Grievance).filter_by(grievance_id=gid).one()
        legacy = db.query(models.Grievance).filter_by(grievance_id="GRV-F72A9139").one()
        due_utc = grievance.due_at.replace(tzinfo=timezone.utc) if grievance.due_at.tzinfo is None else grievance.due_at.astimezone(timezone.utc)

        assert grievance.sla_status == "ON_TRACK"
        # Within 24h warning window -> AT_RISK
        assert evaluate_sla_grievance(db, grievance, due_utc - timedelta(hours=6)) == "AT_RISK"
        # Past due_at -> BREACHED
        assert evaluate_sla_grievance(db, grievance, due_utc + timedelta(minutes=5)) == "BREACHED"
        # Unsupported GRV-F72A9139 never falsely breached
        assert evaluate_sla_grievance(db, legacy, due_utc + timedelta(days=30)) == "SLA_UNAVAILABLE"

        # Officer resolves grievance -> RESOLVED
        grievance.status = "Resolved"
        assert evaluate_sla_grievance(db, grievance, due_utc + timedelta(minutes=10)) == "RESOLVED"
        db.commit()

        overview = get_sla_overview(db, now=due_utc + timedelta(minutes=10))
        assert overview["sla_policy_label"] == (
            "APPLICATION-CONFIGURED EVALUATION SLA — NOT OFFICIAL GOVERNMENT SLA"
        )
        assert overview["configured_judging_sla_days"] == 3
        assert overview["counts"]["RESOLVED"] >= 1
        assert overview["counts"]["SLA_UNAVAILABLE"] >= 1


def test_phase_j_local_test_mode_unaffected(monkeypatch):
    # 13. LOCAL_TEST_MODE continues to use Category Master entry.sla_days directly
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")
    monkeypatch.delenv("JUDGING_SLA_DAYS", raising=False)

    entry = CategoryMasterRecordInput(
        category_id="LOCAL-CAT-1",
        category="Water Supply",
        subcategory="Irregular water supply",
        department_id="LOCAL-DEPT-1",
        department="Local Water Dept",
        jurisdiction=["Ward 4"],
        sla_days=7,
        sensitive=False,
        identity_hiding_required=False,
        keywords=["water supply"],
    )
    directory = DepartmentDirectoryPolicyEntry(
        department_id="LOCAL-DEPT-1",
        department="Local Water Dept",
        jurisdiction=["Ward 4"],
    )
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="No water supply in Ward 4.",
            location="Ward 4",
            suggested_category="Water Supply",
            citizen_confirmed=True,
        ),
        [entry],
        [directory],
    )
    assert decision.policy_status == "APPROVED"
    assert decision.sla_days == 7
    assert decision.due_at is not None


def _legacy_db_water_entry() -> CategoryMasterRecordInput:
    """Represents the pre-existing EVAL-CAT-WATER-001 row stored in jansetu_judging."""
    return CategoryMasterRecordInput(
        category_id="EVAL-CAT-WATER-001",
        category="Water Supply",
        subcategory="Water Supply Interruption",
        department_id="EVAL-DEPT-WATER",
        department="Water Supply Evaluation Desk",
        jurisdiction=[EVALUATION_LOCATION],
        sla_days=3,
        sensitive=False,
        identity_hiding_required=False,
        default_officer=EVALUATION_DESK_OFFICER_NAME,
        keywords=[
            "water supply",
            "no water",
            "water shortage",
            "drinking water",
            "tap water",
            "water pipeline",
            "water leak",
            "water leakage",
            "pipe burst",
            "dirty water",
            "contaminated water",
            "water problem",
            "water issue",
            "water stopped",
            "water unavailable",
            "leakage",
            "leak",
            "pipeline",
            "pipe",
            "shortage",
            "scarcity",
            "interruption",
            "outage",
            "irregular",
            "contaminated",
            "dirty",
            "tap",
            "tanker",
            "pani",
            "paani",
        ],
    )


def test_phase_j_live_drinking_water_interruption_end_to_end_and_regressions(
    phase_j_env, monkeypatch
):
    from intake_agent.graph import IntakeAgentService, get_intake_service
    from intake_agent.schemas import GeminiIntakeExtraction
    import httpx

    client, SessionLocal = phase_j_env
    with SessionLocal() as db:
        _import_phase_j_policy(db)
        officer = create_auth_user(
            db,
            username="water.eval.regression.officer",
            password="OfficerPassword2026!",
            role=AuthRole.DEPARTMENT_OFFICER,
            department_id=EVALUATION_DEPARTMENT_ID,
        )
        db.add(officer)
        db.commit()
        db.refresh(officer)
        officer_headers = {"Authorization": f"Bearer {create_access_token(officer.id)}"}
        entries = get_active_master_entries(db, models)
        dir_entries = [
            DepartmentDirectoryPolicyEntry.model_validate(row)
            for row in db.query(models.DepartmentDirectoryEntry).all()
        ]

    def forbid_http(*args, **kwargs):
        raise AssertionError("External HTTP call is forbidden in JUDGING_MODE")

    monkeypatch.setattr(httpx.Client, "post", forbid_http)

    live_complaint = (
        "Our village has not received drinking water for the last five days. "
        "Citizens are facing serious difficulties. Please investigate the issue."
    )

    # 1. Intake extraction -> recognizes Water Supply Interruption tentatively without auto-registering
    def fake_gemini(_transcript: str) -> GeminiIntakeExtraction:
        return GeminiIntakeExtraction(
            detected_language="English",
            original_complaint=f"{live_complaint} {EVALUATION_LOCATION}",
            problem="Drinking water not received for five days",
            duration="5 days",
            location=EVALUATION_LOCATION,
            suggested_category="Water Supply",
            is_sensitive=False,
            missing_fields=[],
            requires_clarification=False,
            question=None,
            assistant_response="Please review and confirm your complaint.",
            complaint_summary=f"{live_complaint} Location: {EVALUATION_LOCATION}",
        )

    app.dependency_overrides[get_intake_service] = lambda: IntakeAgentService(
        extractor=fake_gemini, model_name="gemini-3.5-flash-lite"
    )
    try:
        intake_resp = client.post(
            "/ai/intake",
            json={"message": f"{live_complaint} {EVALUATION_LOCATION}"},
        )
        assert intake_resp.status_code == 200, intake_resp.text
        intake_data = intake_resp.json()
        assert intake_data["requires_clarification"] is False
        assert intake_data["ready_for_confirmation"] is True
        assert intake_data["suggested_category"] == "Water Supply Interruption"
        assert "EVAL-CAT-WATER-001" in intake_data["category_status"]
        assert intake_data["department_assigned"] is None
        assert intake_data["structured_draft"]["problem"] == "Drinking water not received for five days"

        # 1b. Confirmed registration using the reviewed intake draft
        reg_resp = post_confirmed_grievance(
            client,
            {
                "complaint_text": intake_data["structured_draft"]["complaint_text"],
                "problem": intake_data["structured_draft"]["problem"],
                "location": intake_data["structured_draft"]["location"],
                "suggested_category": intake_data["structured_draft"]["tentative_category"],
                "is_sensitive": False,
                "intake_session_id": intake_data["session_id"],
            },
            draft_version=intake_data["draft_version"],
        )
    finally:
        app.dependency_overrides.pop(get_intake_service, None)

    assert reg_resp.status_code == 201, reg_resp.text
    reg = reg_resp.json()
    gid = reg["grievance_id"]
    assert reg["category"] == EVALUATION_CATEGORY_NAME
    assert reg["department"] == EVALUATION_DEPARTMENT_NAME
    assert reg["status"] == "Assigned"

    # 1c. Policy evaluation with only parent suggested_category ("Water Supply") also approves cleanly
    parent_hint_decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint=live_complaint,
            location=EVALUATION_LOCATION,
            suggested_category="Water Supply",
            citizen_confirmed=True,
        ),
        entries,
        dir_entries,
    )
    assert parent_hint_decision.policy_status == "APPROVED"
    assert parent_hint_decision.category_id == "EVAL-CAT-WATER-001"
    assert parent_hint_decision.validated_category == EVALUATION_CATEGORY_NAME
    assert parent_hint_decision.subcategory == "Water Supply Interruption"
    assert parent_hint_decision.department_assigned == EVALUATION_DEPARTMENT_NAME

    # 10, 11, 12. Desk assignment via ActionAgentExecutor, 3-day calendar SLA, DEV_MOCK_ADAPTER, AI_SYSTEM audits
    with SessionLocal() as db:
        grievance = db.query(models.Grievance).filter_by(grievance_id=gid).one()
        assert grievance.policy_status == "APPROVED"
        assert grievance.category_id == "EVAL-CAT-WATER-001"
        assert grievance.category == "Water Supply"
        assert grievance.department_id == EVALUATION_DEPARTMENT_ID
        assert grievance.department == EVALUATION_DEPARTMENT_NAME
        assert grievance.assigned_officer == EVALUATION_DESK_OFFICER_NAME
        assert grievance.officer_assignment_status == "ASSIGNED"
        assert grievance.status == "Assigned"
        assert grievance.sla_days == 3
        assert grievance.sla_status == "ON_TRACK"
        assert grievance.due_at is not None

        created_utc = (
            grievance.created_at.replace(tzinfo=timezone.utc)
            if grievance.created_at.tzinfo is None
            else grievance.created_at.astimezone(timezone.utc)
        )
        due_utc = (
            grievance.due_at.replace(tzinfo=timezone.utc)
            if grievance.due_at.tzinfo is None
            else grievance.due_at.astimezone(timezone.utc)
        )
        assert abs((due_utc - created_utc).total_seconds() - 3 * 86400) < 5

        audit_rows = db.query(models.AuditLog).filter_by(entity_id=gid).all()
        ai_actions = {row.action for row in audit_rows if row.performed_by == "AI_SYSTEM"}
        assert {
            "AI_POLICY_DECISION",
            "DEPARTMENT_ASSIGNED",
            "OFFICER_ASSIGNED",
            "STATUS_UPDATED",
            "NOTIFICATION_DISPATCHED",
        }.issubset(ai_actions)

        notifs = db.query(models.Notification).filter_by(grievance_id=gid).all()
        assert len(notifs) == 1
        assert notifs[0].channel == "DEV_MOCK_ADAPTER"
        assert notifs[0].delivery_status == "DELIVERED_DEV_MOCK"

    # Admin, policy decision, and officer views expose both category & subcategory
    admin_detail = client.get(f"/admin/grievances/{gid}").json()
    assert admin_detail["category"] == "Water Supply"
    assert admin_detail["subcategory"] == "Water Supply Interruption"
    assert admin_detail["department"] == EVALUATION_DEPARTMENT_NAME
    assert admin_detail["sla_days"] == 3
    assert admin_detail["sla_label"] == "APPLICATION-CONFIGURED EVALUATION SLA — NOT OFFICIAL GOVERNMENT SLA"

    policy_detail = client.get(f"/policy/decisions/{gid}").json()
    assert policy_detail["validated_category"] == "Water Supply"
    assert policy_detail["subcategory"] == "Water Supply Interruption"

    officer_detail = client.get(f"/admin/grievances/{gid}", headers=officer_headers).json()
    assert officer_detail["category"] == "Water Supply"
    assert officer_detail["subcategory"] == "Water Supply Interruption"

    # Also works when suggested_category is omitted AND against legacy DB keywords
    legacy_entries = [_legacy_db_water_entry()]
    no_hint_decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint=live_complaint,
            location=EVALUATION_LOCATION,
            suggested_category=None,
            citizen_confirmed=True,
        ),
        legacy_entries,
        dir_entries,
    )
    assert no_hint_decision.policy_status == "APPROVED"
    assert no_hint_decision.category_id == "EVAL-CAT-WATER-001"
    assert no_hint_decision.subcategory == "Water Supply Interruption"

    # 2. Parent category without sufficient evidence -> HUMAN_REVIEW_REQUIRED (even with legacy keywords)
    for generic_text in (
        "Water supply issue in Demo Village.",
        "There is a drinking water problem in our village.",
    ):
        broad = evaluate_policy(
            PolicyEvaluationInput(
                original_complaint=generic_text,
                location=EVALUATION_LOCATION,
                suggested_category="Water Supply",
                citizen_confirmed=True,
            ),
            legacy_entries,
            dir_entries,
        )
        assert broad.policy_status == "HUMAN_REVIEW_REQUIRED"
        assert broad.category_id is None
        assert broad.validated_category is None
        assert broad.department_assigned is None
        assert broad.requires_human_review is True

    # 3. Low water pressure -> must NOT falsely match Water Supply Interruption
    low_pressure = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="Residents have very low water pressure in taps in Demo Village.",
            location=EVALUATION_LOCATION,
            suggested_category="Water Supply",
            citizen_confirmed=True,
        ),
        legacy_entries,
        dir_entries,
    )
    assert low_pressure.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert low_pressure.category_id is None
    assert low_pressure.department_assigned is None

    # 4. Contaminated water -> must NOT falsely match Water Supply Interruption
    contaminated = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="The drinking water supplied to Demo Village is dirty and contaminated.",
            location=EVALUATION_LOCATION,
            suggested_category="Water Supply",
            citizen_confirmed=True,
        ),
        legacy_entries,
        dir_entries,
    )
    assert contaminated.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert contaminated.category_id is None
    assert contaminated.department_assigned is None

    # 5. Ambiguous water complaint -> HUMAN_REVIEW_REQUIRED
    ambiguous = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint=(
                "Our village has not received drinking water regularly and the tap water "
                "is dirty and contaminated."
            ),
            location=EVALUATION_LOCATION,
            suggested_category="Water Supply",
            citizen_confirmed=True,
        ),
        legacy_entries,
        dir_entries,
    )
    assert ambiguous.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert ambiguous.category_id is None
    assert ambiguous.department_assigned is None

    # 6. Missing location -> JURISDICTION_UNVERIFIED
    missing_loc = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint=live_complaint,
            location=None,
            suggested_category="Water Supply",
            citizen_confirmed=True,
        ),
        entries,
        dir_entries,
    )
    assert missing_loc.policy_status == "JURISDICTION_UNVERIFIED"
    assert missing_loc.department_assigned is None
    assert missing_loc.requires_human_review is True

    # 7. Unmatched jurisdiction -> JURISDICTION_UNVERIFIED (and API reports SLA_UNAVAILABLE)
    unmatched_resp = post_confirmed_grievance(
        client,
        {
            "complaint_text": live_complaint,
            "location": "Other Village, Nanded district, Maharashtra",
            "suggested_category": "Water Supply",
            "is_sensitive": False,
        },
    )
    assert unmatched_resp.status_code == 201
    unmatched_gid = unmatched_resp.json()["grievance_id"]
    unmatched_detail = client.get(f"/admin/grievances/{unmatched_gid}").json()
    assert unmatched_detail["policy_status"] == "JURISDICTION_UNVERIFIED"
    assert unmatched_detail["department"] == "Pending Policy Check"
    assert unmatched_detail["sla_label"] == "SLA_UNAVAILABLE"

    # 8. Sensitive complaint -> HUMAN_REVIEW_REQUIRED, never routed to department
    sensitive_resp = post_confirmed_grievance(
        client,
        {
            "complaint_text": f"Official demanded a bribe before restoring drinking water: {live_complaint}",
            "location": EVALUATION_LOCATION,
            "suggested_category": "Water Supply",
            "is_sensitive": True,
        },
    )
    assert sensitive_resp.status_code == 201
    sensitive_reg = sensitive_resp.json()
    assert sensitive_reg["category"] == "Confidential case under human review"
    assert sensitive_reg["department"] is None
    assert sensitive_reg["status"] == "Under Review"
    sensitive_detail = client.get(f"/admin/grievances/{sensitive_reg['grievance_id']}").json()
    assert sensitive_detail["policy_status"] == "HUMAN_REVIEW_REQUIRED"
    assert sensitive_detail["sla_label"] == "SLA_UNAVAILABLE"

    # 9. Identity-hidden complaint -> HUMAN_REVIEW_REQUIRED, never routed to department
    id_hidden_entry = entries[0].model_copy(update={"identity_hiding_required": True})
    id_hidden = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint=live_complaint,
            location=EVALUATION_LOCATION,
            suggested_category="Water Supply",
            citizen_confirmed=True,
        ),
        [id_hidden_entry],
        dir_entries,
    )
    assert id_hidden.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert id_hidden.identity_hiding_required is True
    assert id_hidden.requires_human_review is True

    # Historical GRV-F72A9139 remains preserved and untouched
    with SessionLocal() as db:
        preserved = db.query(models.Grievance).filter_by(grievance_id="GRV-F72A9139").one()
        assert preserved.policy_status == "MASTER_DATA_UNAVAILABLE"
        assert preserved.status == "Under Review"
        assert preserved.sla_status == "SLA_UNAVAILABLE"
