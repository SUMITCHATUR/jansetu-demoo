"""Extension 01 Phase 3: apply versioned policy snapshots to grievances.

Isolated in-memory SQLite only; never touches PostgreSQL or jansetu_judging.
"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

import models  # noqa: E402
from database import Base  # noqa: E402
from policy_application import (  # noqa: E402
    PolicyApplicationError,
    apply_policy_to_grievance,
    get_active_snapshot_for_application,
    list_applications,
    preview_grievance,
)
from policy_registry import (  # noqa: E402
    PolicyApplication,
    PolicyRegistryBase,
)
from versioned_policy_importer import activate_snapshot  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "extension01"
MIGRATIONS_PATH = _BACKEND_DIR / "migrations.py"
MAIN_PATH = _BACKEND_DIR / "main.py"
ROUTER_PATH = _BACKEND_DIR / "policy_registry_router.py"

CREATED_AT = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)


def _load_version(version: str) -> dict[str, str]:
    directory = FIXTURES / version
    names = (
        "grievance_category_master.csv",
        "department_directory.csv",
        "local_rules.csv",
        "fields.csv",
    )
    if version == "V1":
        from versioned_policy_importer import build_v1_baseline_files

        return build_v1_baseline_files(
            (directory / "grievance_category_master.csv").read_text(encoding="utf-8-sig"),
            (directory / "department_directory.csv").read_text(encoding="utf-8-sig"),
        )
    return {name: (directory / name).read_text(encoding="utf-8-sig") for name in names}


@pytest.fixture()
def app_db(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'policy_app_test.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    PolicyRegistryBase.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    db = factory()
    try:
        yield db, factory
    finally:
        db.close()
        engine.dispose()


def _activate_through(db, version: str) -> None:
    """Activate V1..version sequentially (idempotent per session)."""
    order = ["V1", "V2", "V3", "V4"]
    target = order.index(version) + 1
    for v in order[:target]:
        activate_snapshot(
            db,
            version=v,
            files=_load_version(v),
            activated_by="test.admin",
            idempotency_key=f"seed-{v}",
        )
    db.commit()


def _grievance(
    db,
    grievance_id: str,
    *,
    category_id: str = "C001",
    category: str = "C001 — Roads",
    department_id: str = "D001",
    department: str = "Public Works Department",
    sla_days: int = 5,
    status: str = "Registered",
    location: str | None = "Main Road near bus stand",
    landmark: str | None = None,
    created_at: datetime = CREATED_AT,
):
    due_at = created_at + timedelta(days=sla_days)
    row = models.Grievance(
        grievance_id=grievance_id,
        complaint_text="Synthetic test grievance for policy application.",
        location=location,
        landmark=landmark,
        category=category,
        department=department,
        status=status,
        category_id=category_id,
        department_id=department_id,
        sla_days=sla_days,
        due_at=due_at,
        tracking_credential_hash=f"hash-{grievance_id}",
        created_at=created_at,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


# --- Core acceptance -------------------------------------------------------------


def test_v1_to_v2_transfers_c001_to_d021_and_sla_5_to_4(app_db):
    db, _ = app_db
    _activate_through(db, "V1")
    grievance = _grievance(db, "GRV-P3-001")

    snapshot, policy = get_active_snapshot_for_application(db)
    assert snapshot.version == "V1"
    # Under V1 the master keeps D001/5d.
    preview = preview_grievance(db, grievance, policy)
    assert preview["effective"]["department_id"] == "D001"
    assert preview["effective"]["sla_days"] == 5

    _activate_through(db, "V2")
    snapshot, policy = get_active_snapshot_for_application(db)
    application = apply_policy_to_grievance(
        db, grievance, snapshot, policy, applied_by="test.admin"
    )
    db.commit()

    assert application.outcome == "APPLIED"
    assert application.effective_department_id == "D021"
    assert application.effective_sla_days == 4
    assert grievance.department_id == "D021"
    assert grievance.department == "Road Inspection Cell"
    assert grievance.sla_days == 4
    # Deadline = original created_at + 4 calendar days, never activation time.
    assert grievance.due_at.replace(tzinfo=timezone.utc) == CREATED_AT + timedelta(days=4)
    # Identity and history preserved.
    assert grievance.grievance_id == "GRV-P3-001"
    assert grievance.created_at.replace(tzinfo=timezone.utc) == CREATED_AT
    assert grievance.tracking_credential_hash == "hash-GRV-P3-001"
    assert any("Applied policy V2" in e for e in (grievance.policy_evidence or []))


def test_application_is_idempotent(app_db):
    db, _ = app_db
    _activate_through(db, "V2")
    grievance = _grievance(db, "GRV-P3-002")
    snapshot, policy = get_active_snapshot_for_application(db)

    first = apply_policy_to_grievance(
        db, grievance, snapshot, policy, applied_by="t", idempotency_key="k1"
    )
    db.commit()
    dept_after_first = grievance.department_id
    second = apply_policy_to_grievance(
        db, grievance, snapshot, policy, applied_by="t", idempotency_key="k1"
    )
    db.commit()
    assert second.id == first.id
    assert grievance.department_id == dept_after_first
    assert db.query(PolicyApplication).count() == 1
    assert db.query(models.AuditLog).filter_by(
        action="POLICY_VERSION_APPLIED", entity_id="GRV-P3-002"
    ).count() == 1


def test_v3_and_v4_apply_fields_evidence_and_escalation(app_db):
    db, _ = app_db
    _activate_through(db, "V4")
    grievance = _grievance(db, "GRV-P3-003", sla_days=5)

    snapshot, policy = get_active_snapshot_for_application(db)
    assert snapshot.version == "V4"
    application = apply_policy_to_grievance(
        db, grievance, snapshot, policy, applied_by="t"
    )
    db.commit()
    eff = application.effective_policy
    assert eff["required_fields"] == ["landmark", "access_blocked", "days_seen"]
    assert eff["evidence_mode"] == "before_after"
    assert eff["escalation_hours"] == "12|6"
    assert application.effective_sla_days == 3
    assert grievance.due_at.replace(tzinfo=timezone.utc) == CREATED_AT + timedelta(days=3)


def test_local_rule_overrides_master(app_db):
    db, _ = app_db
    _activate_through(db, "V2")
    # C001/Bhokar local rule -> D001, sla 3, no review.
    grievance = _grievance(db, "GRV-P3-004", location="Bhokar main road")
    snapshot, policy = get_active_snapshot_for_application(db)
    application = apply_policy_to_grievance(
        db, grievance, snapshot, policy, applied_by="t"
    )
    db.commit()
    assert application.effective_department_id == "D001"
    assert application.effective_sla_days == 3
    assert application.effective_policy["matched_local_rule"] is True
    assert application.effective_policy["taluka"] == "Bhokar"

    # C001/Hadgaon local rule -> D001, sla 3, require_review=True.
    grievance2 = _grievance(db, "GRV-P3-005", location="Hadgaon bus stand")
    app2 = apply_policy_to_grievance(
        db, grievance2, snapshot, policy, applied_by="t"
    )
    db.commit()
    assert app2.requires_human_review is True
    assert "local_rule_require_review" in (app2.review_reason or "")
    assert grievance2.status == "Under Review"


def test_missing_taluka_uses_master_defaults(app_db):
    db, _ = app_db
    _activate_through(db, "V2")
    grievance = _grievance(db, "GRV-P3-006", location="Unknown locality")
    snapshot, policy = get_active_snapshot_for_application(db)
    application = apply_policy_to_grievance(
        db, grievance, snapshot, policy, applied_by="t"
    )
    db.commit()
    assert application.effective_department_id == "D021"
    assert application.effective_sla_days == 4
    assert application.effective_policy["matched_local_rule"] is False


def test_resolved_grievance_history_left_intact(app_db):
    db, _ = app_db
    _activate_through(db, "V2")
    grievance = _grievance(db, "GRV-P3-007", status="Resolved")
    snapshot, policy = get_active_snapshot_for_application(db)
    application = apply_policy_to_grievance(
        db, grievance, snapshot, policy, applied_by="t"
    )
    db.commit()
    assert application.outcome == "SKIPPED_TERMINAL"
    assert grievance.department_id == "D001"
    assert grievance.sla_days == 5


def test_failed_application_rolls_back_completely(app_db, monkeypatch):
    db, _ = app_db
    _activate_through(db, "V2")
    grievance = _grievance(db, "GRV-P3-008")
    snapshot, policy = get_active_snapshot_for_application(db)

    class _Boom:
        def __init__(self, *a, **k):
            raise RuntimeError("simulated audit failure")

    monkeypatch.setattr(models, "AuditLog", _Boom)
    with pytest.raises(RuntimeError, match="simulated audit failure"):
        apply_policy_to_grievance(
            db, grievance, snapshot, policy, applied_by="t"
        )
    db.rollback()
    db.refresh(grievance)
    assert grievance.department_id == "D001"
    assert grievance.sla_days == 5
    assert db.query(PolicyApplication).count() == 0
    assert db.query(models.StatusHistory).count() == 0


def test_application_requires_active_policy(app_db):
    db, _ = app_db
    with pytest.raises(PolicyApplicationError, match="No active policy"):
        get_active_snapshot_for_application(db)


def test_unknown_category_requires_review(app_db):
    db, _ = app_db
    _activate_through(db, "V2")
    grievance = _grievance(db, "GRV-P3-009", category_id="C999", category="C999 — Unknown")
    snapshot, policy = get_active_snapshot_for_application(db)
    application = apply_policy_to_grievance(
        db, grievance, snapshot, policy, applied_by="t"
    )
    db.commit()
    assert application.requires_human_review is True
    assert "CATEGORY_NOT_FOUND" in (application.review_reason or "") or application.effective_policy["issues"]


def test_sensitive_category_stays_under_review(app_db):
    db, _ = app_db
    _activate_through(db, "V2")
    # Find a sensitive category in V2.
    import csv, io as _io
    rows = list(csv.DictReader(_io.StringIO(_load_version("V2")["grievance_category_master.csv"].lstrip("\ufeff"))))
    sensitive = next(r for r in rows if r["sensitive"] == "True")
    grievance = _grievance(
        db, "GRV-P3-010",
        category_id=sensitive["category_id"],
        category=sensitive["category"],
        department_id=sensitive["responsible_department_id"],
        department=sensitive["responsible_department"],
    )
    snapshot, policy = get_active_snapshot_for_application(db)
    application = apply_policy_to_grievance(
        db, grievance, snapshot, policy, applied_by="t"
    )
    db.commit()
    assert application.requires_human_review is True
    assert "protected_category" in (application.review_reason or "")


# --- Safety / regression ----------------------------------------------------------


def test_no_grievance_created_during_application(app_db):
    db, _ = app_db
    _activate_through(db, "V2")
    _grievance(db, "GRV-P3-011")
    before = db.query(models.Grievance).count()
    snapshot, policy = get_active_snapshot_for_application(db)
    grievance = db.query(models.Grievance).filter_by(grievance_id="GRV-P3-011").one()
    apply_policy_to_grievance(db, grievance, snapshot, policy, applied_by="t")
    db.commit()
    assert db.query(models.Grievance).count() == before


def test_application_history_listing(app_db):
    db, _ = app_db
    _activate_through(db, "V2")
    _grievance(db, "GRV-P3-012")
    _grievance(db, "GRV-P3-013")
    snapshot, policy = get_active_snapshot_for_application(db)
    for gid in ("GRV-P3-012", "GRV-P3-013"):
        g = db.query(models.Grievance).filter_by(grievance_id=gid).one()
        apply_policy_to_grievance(db, g, snapshot, policy, applied_by="t")
    db.commit()
    rows = list_applications(db, policy_version="V2")
    assert {r.grievance_id for r in rows} == {"GRV-P3-012", "GRV-P3-013"}
    filtered = list_applications(db, grievance_id="GRV-P3-012")
    assert len(filtered) == 1


def test_application_migration_is_demo_only():
    import ast

    source = MIGRATIONS_PATH.read_text(encoding="utf-8")
    assert '"019_policy_applications_demo"' in source
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "MIGRATION_VERSIONS":
                    versions = [
                        elt.value for elt in node.value.elts
                        if isinstance(elt, ast.Constant)
                    ]
                    assert "019_policy_applications_demo" not in versions
    # Called only inside a demo_mode-gated block.
    runner = next(
        n for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef) and n.name == "run_additive_migrations"
    )
    runner_src = ast.get_source_segment(source, runner)
    assert runner_src.count("_apply_policy_applications_demo_migration") == 1


def test_no_startup_auto_application():
    """Policy application must never run automatically at startup."""
    main_src = MAIN_PATH.read_text(encoding="utf-8")
    assert "apply_policy_to_grievance" not in main_src
    assert "policy_application" not in main_src


def test_router_endpoints_admin_guarded():
    source = ROUTER_PATH.read_text(encoding="utf-8")
    assert "/admin/policy-registry/preview" in source
    assert "/admin/policy-registry/apply" in source
    assert "/admin/policy-registry/apply-batch" in source
    assert "/admin/policy-registry/applications" in source
    assert source.count("require_admin") >= 8


# --- API endpoint tests ---------------------------------------------------------


@pytest.fixture()
def app_client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from database import get_db
    from main import app
    from models import AuthUser
    from auth import create_access_token

    monkeypatch.setenv(
        "AUTH_TOKEN_SECRET",
        "test-only-policy-app-secret-with-enough-bytes",
    )
    engine = create_engine(
        f"sqlite:///{tmp_path / 'policy_app_api.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    PolicyRegistryBase.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    with factory() as db:
        db.add(
            AuthUser(
                id=1,
                username="app.admin",
                password_hash="unused",
                role="ADMIN",
                is_active=True,
            )
        )
        db.commit()
        # Seed V1 -> V2 activation and two open grievances.
        _activate_through(db, "V2")
        _grievance(db, "GRV-API-001")
        _grievance(db, "GRV-API-002", location="Bhokar road")

    def override_get_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    previous = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db
    client = TestClient(app)
    client.headers.update({"Authorization": f"Bearer {create_access_token(1)}"})
    try:
        yield client
    finally:
        app.dependency_overrides.pop(get_db, None)
        if previous is not None:
            app.dependency_overrides[get_db] = previous
        engine.dispose()


def test_preview_endpoint_is_dry_run(app_client):
    response = app_client.post(
        "/admin/policy-registry/preview",
        json={"grievance_ids": ["GRV-API-001"], "open_only": True},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["policy_version"] == "V2"
    assert body["count"] == 1
    item = body["items"][0]
    assert item["effective"]["department_id"] == "D021"
    assert item["effective"]["sla_days"] == 4
    # Dry run: no application rows were created.
    history = app_client.get("/admin/policy-registry/applications")
    assert history.json() == []


def test_apply_single_and_history_endpoints(app_client):
    response = app_client.post(
        "/admin/policy-registry/apply",
        json={"grievance_id": "GRV-API-001", "idempotency_key": "api-key-1"},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["policy_version"] == "V2"
    assert body["effective_department_id"] == "D021"
    assert body["effective_sla_days"] == 4

    # Idempotent replay via API returns the same application.
    replay = app_client.post(
        "/admin/policy-registry/apply",
        json={"grievance_id": "GRV-API-001", "idempotency_key": "api-key-1"},
    )
    assert replay.status_code == 201
    assert replay.json()["id"] == body["id"]

    history = app_client.get(
        "/admin/policy-registry/applications", params={"grievance_id": "GRV-API-001"}
    )
    assert history.status_code == 200
    assert len(history.json()) == 1


def test_batch_apply_is_bounded(app_client):
    response = app_client.post(
        "/admin/policy-registry/apply-batch", json={"limit": 1}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["policy_version"] == "V2"
    assert body["processed"] == 1
    # Second batch picks up the remaining open grievance.
    response2 = app_client.post(
        "/admin/policy-registry/apply-batch", json={"limit": 50}
    )
    assert response2.json()["processed"] == 1
    history = app_client.get("/admin/policy-registry/applications")
    assert len(history.json()) == 2


def test_application_endpoints_require_admin(app_client):
    app_client.headers.clear()
    for method, url, payload in (
        ("post", "/admin/policy-registry/preview", {"limit": 1}),
        ("post", "/admin/policy-registry/apply", {"grievance_id": "GRV-API-001"}),
        ("post", "/admin/policy-registry/apply-batch", {"limit": 1}),
        ("get", "/admin/policy-registry/applications", None),
    ):
        response = getattr(app_client, method)(url, json=payload) if payload else getattr(app_client, method)(url)
        assert response.status_code in (401, 403), (url, response.status_code)


# --- Human-review preservation (escalation flag regression) --------------------

ESCALATION_REASON = (
    "policy_escalation_top_level: trigger=MISSED_DEADLINE unresolved after "
    "128.5 hour(s) (policy V4)"
)


def test_apply_preserves_existing_human_review_flag_and_reason(app_db):
    """A+B: prior requires_human_review=True + reason must survive an apply
    whose effective policy requires no review."""
    db, _ = app_db
    _activate_through(db, "V4")
    grievance = _grievance(db, "GRV-P3-REV1", status="In Progress")
    grievance.requires_human_review = True
    grievance.review_reason = ESCALATION_REASON

    snapshot, policy = get_active_snapshot_for_application(db)
    application = apply_policy_to_grievance(
        db, grievance, snapshot, policy, applied_by="t"
    )
    db.commit()

    assert grievance.requires_human_review is True
    assert grievance.review_reason == ESCALATION_REASON
    assert grievance.policy_status == "HUMAN_REVIEW_REQUIRED"
    # The preserved flag still routes the case to human review.
    assert grievance.status == "Under Review"
    # The application row still records what the policy itself required.
    assert application.requires_human_review is False


def test_apply_without_prior_review_stays_clean(app_db):
    """C: no prior flag + effective policy without review -> stays False."""
    db, _ = app_db
    _activate_through(db, "V4")
    grievance = _grievance(db, "GRV-P3-REV2", status="In Progress")
    grievance.requires_human_review = False
    grievance.review_reason = None

    snapshot, policy = get_active_snapshot_for_application(db)
    apply_policy_to_grievance(db, grievance, snapshot, policy, applied_by="t")
    db.commit()

    assert grievance.requires_human_review is False
    assert grievance.review_reason is None
    assert grievance.policy_status == "APPROVED"


def test_apply_effective_review_sets_flag(app_db):
    """D: effective policy requiring review sets flag True with its reason,
    even when no prior review existed."""
    db, _ = app_db
    _activate_through(db, "V2")
    # C001/Hadgaon local rule -> require_review=True.
    grievance = _grievance(db, "GRV-P3-REV3", location="Hadgaon bus stand")
    grievance.requires_human_review = False
    grievance.review_reason = None

    snapshot, policy = get_active_snapshot_for_application(db)
    apply_policy_to_grievance(db, grievance, snapshot, policy, applied_by="t")
    db.commit()

    assert grievance.requires_human_review is True
    assert "local_rule_require_review" in (grievance.review_reason or "")
    assert grievance.status == "Under Review"
