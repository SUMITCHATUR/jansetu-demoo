"""Extension 01 Phase 2: versioned four-file policy importer tests.

Isolated in-memory SQLite only; never touches PostgreSQL or jansetu_judging.
Fixtures are read-only copies of the supplied organizer V1-V4 snapshots and
the four invalid_V3 corruption cases.
"""
import ast
import csv
import io
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from policy_registry import (  # noqa: E402
    PolicyActivationHistory,
    PolicyRegistryBase,
    PolicySnapshot,
    get_active_policy,
    list_activation_history,
    list_snapshots,
)
from versioned_policy_importer import (  # noqa: E402
    SnapshotValidationError,
    activate_snapshot,
    build_v1_baseline_files,
    expected_next_version,
    get_active_snapshot,
    validate_snapshot,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "extension01"
MIGRATIONS_PATH = _BACKEND_DIR / "migrations.py"
IMPORTER_PATH = _BACKEND_DIR / "versioned_policy_importer.py"
ROUTER_PATH = _BACKEND_DIR / "policy_registry_router.py"


def _load_version(version: str) -> dict[str, str]:
    directory = FIXTURES / version
    return {
        name: (directory / name).read_text(encoding="utf-8-sig")
        for name in (
            "grievance_category_master.csv",
            "department_directory.csv",
            "local_rules.csv",
            "fields.csv",
        )
    }


def _load_v1() -> dict[str, str]:
    directory = FIXTURES / "V1"
    return build_v1_baseline_files(
        (directory / "grievance_category_master.csv").read_text(encoding="utf-8-sig"),
        (directory / "department_directory.csv").read_text(encoding="utf-8-sig"),
    )


def _v3_with_master(master_name: str) -> dict[str, str]:
    files = _load_version("V3")
    files["grievance_category_master.csv"] = (
        FIXTURES / "invalid_V3" / master_name
    ).read_text(encoding="utf-8-sig")
    return files


def _rewrite_csv(text: str, mutate) -> str:
    """Apply mutate(row_dict, row_index) to each data row; returns CSV text."""
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    fieldnames = reader.fieldnames
    rows = []
    for idx, row in enumerate(reader):
        mutate(row, idx)
        rows.append(row)
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=fieldnames)
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


@pytest.fixture()
def policy_db():
    engine = create_engine("sqlite:///:memory:")
    PolicyRegistryBase.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine)
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
        engine.dispose()


def _activate_v1(db):
    return activate_snapshot(
        db,
        version="V1",
        files=_load_v1(),
        activated_by="test.admin",
        idempotency_key="act-v1",
    )


def _through_v2(db):
    _activate_v1(db)
    activate_snapshot(
        db,
        version="V2",
        files=_load_version("V2"),
        activated_by="test.admin",
        idempotency_key="act-v2",
    )
    db.commit()


# --- Happy path: sequential activation ----------------------------------------


def test_v1_baseline_files_validate(policy_db):
    files = _load_v1()
    assert set(files) == {
        "grievance_category_master.csv",
        "department_directory.csv",
        "local_rules.csv",
        "fields.csv",
    }
    # Header-only stand-ins: no fabricated V1 rows.
    assert files["local_rules.csv"].strip() == (
        "category_id,taluka,department_id,sla_days,require_review"
    )
    assert files["fields.csv"].strip() == "field_id,prompt,type,constraint"
    report = validate_snapshot(files)
    assert report.valid, [i.as_dict() for i in report.issues]


def test_v1_activation_then_v2_v3_v4_sequence(policy_db):
    history = _activate_v1(policy_db)
    policy_db.commit()
    assert history.version == "V1"
    assert history.previous_version is None
    assert get_active_policy(policy_db)[0].active_version == "V1"

    for version, key in (("V2", "act-v2"), ("V3", "act-v3"), ("V4", "act-v4")):
        history = activate_snapshot(
            policy_db,
            version=version,
            files=_load_version(version),
            activated_by="test.admin",
            idempotency_key=key,
        )
        policy_db.commit()
        assert history.version == version
        assert history.previous_version == f"V{int(version[1]) - 1}"
        assert get_active_policy(policy_db)[0].active_version == version

    history_rows = list_activation_history(policy_db)
    assert [h.version for h in history_rows] == ["V1", "V2", "V3", "V4"]
    assert [s.version for s in list_snapshots(policy_db)] == ["V1", "V2", "V3", "V4"]
    assert len({s.manifest_sha256 for s in list_snapshots(policy_db)}) == 4


def test_expected_next_version_sequence():
    assert expected_next_version(None) == "V1"
    assert expected_next_version("V1") == "V2"
    assert expected_next_version("V4") == "V5"


# --- File-level validation failures --------------------------------------------


def test_missing_file_fails_validation(policy_db):
    files = _load_version("V2")
    del files["fields.csv"]
    report = validate_snapshot(files)
    assert not report.valid
    assert any(i.code == "MISSING_FILE" and i.file == "fields.csv" for i in report.issues)
    with pytest.raises(SnapshotValidationError):
        activate_snapshot(
            policy_db, version="V1", files=files,
            activated_by="t", idempotency_key="k-missing",
        )


def test_empty_file_fails_validation():
    files = _load_version("V2")
    files["local_rules.csv"] = "   \n"
    report = validate_snapshot(files)
    assert not report.valid
    assert any(i.code == "EMPTY_FILE" for i in report.issues)


def test_malformed_csv_fails_validation():
    files = _load_version("V2")
    files["fields.csv"] = "wrong_header_only\n"
    report = validate_snapshot(files)
    assert not report.valid
    assert any(i.code == "MISSING_COLUMN" for i in report.issues)


def test_policy_cases_csv_never_accepted():
    files = _load_version("V2")
    files["policy_cases.csv"] = "test_id,state\nT1,x\n"
    report = validate_snapshot(files)
    assert not report.valid
    assert any(i.code == "UNSUPPORTED_FILE" for i in report.issues)


# --- Row-level validation: organizer invalid_V3 cases ---------------------------


def _assert_invalid(files, code, file_name=None):
    report = validate_snapshot(files)
    assert not report.valid
    matches = [i for i in report.issues if i.code == code]
    assert matches, [i.as_dict() for i in report.issues]
    if file_name:
        assert any(i.file == file_name for i in matches)
    return report


def test_duplicate_category_id_rejected():
    _assert_invalid(_v3_with_master("duplicate_id.csv"), "DUPLICATE_KEY", "grievance_category_master.csv")


def test_unknown_department_rejected():
    _assert_invalid(_v3_with_master("unknown_department.csv"), "UNKNOWN_DEPARTMENT", "grievance_category_master.csv")


def test_unknown_field_rejected():
    _assert_invalid(_v3_with_master("unknown_field.csv"), "UNKNOWN_FIELD", "grievance_category_master.csv")


def test_unsafe_closure_rejected():
    _assert_invalid(_v3_with_master("unsafe_closure.csv"), "UNSAFE_CLOSURE", "grievance_category_master.csv")


# --- Crafted row-level failures -------------------------------------------------


def test_duplicate_department_id_rejected():
    files = _load_version("V2")
    files["department_directory.csv"] = _rewrite_csv(
        files["department_directory.csv"],
        lambda row, idx: row.update(department_id="D001") if idx == 1 else None,
    )
    _assert_invalid(files, "DUPLICATE_KEY", "department_directory.csv")


def test_broken_local_rule_reference_rejected():
    files = _load_version("V2")
    files["local_rules.csv"] = _rewrite_csv(
        files["local_rules.csv"],
        lambda row, idx: row.update(category_id="C999") if idx == 0 else None,
    )
    _assert_invalid(files, "UNKNOWN_CATEGORY", "local_rules.csv")


def test_nonpositive_sla_rejected():
    files = _load_version("V2")
    files["grievance_category_master.csv"] = _rewrite_csv(
        files["grievance_category_master.csv"],
        lambda row, idx: row.update(sla_days="0") if idx == 0 else None,
    )
    _assert_invalid(files, "INVALID_SLA", "grievance_category_master.csv")

    files2 = _load_version("V2")
    files2["local_rules.csv"] = _rewrite_csv(
        files2["local_rules.csv"],
        lambda row, idx: row.update(sla_days="-3") if idx == 0 else None,
    )
    _assert_invalid(files2, "INVALID_SLA", "local_rules.csv")


def test_invalid_field_type_rejected():
    files = _load_version("V2")
    files["fields.csv"] = _rewrite_csv(
        files["fields.csv"],
        lambda row, idx: row.update(type="float") if idx == 0 else None,
    )
    _assert_invalid(files, "INVALID_TYPE", "fields.csv")


def test_invalid_enum_rejected():
    files = _load_version("V3")
    files["fields.csv"] = _rewrite_csv(
        files["fields.csv"],
        lambda row, idx: row.update(constraint="single|single")
        if row["field_id"] == "impact"
        else None,
    )
    _assert_invalid(files, "DUPLICATE_ENUM", "fields.csv")


def test_real_contact_flag_rejected():
    files = _load_version("V2")
    files["department_directory.csv"] = _rewrite_csv(
        files["department_directory.csv"],
        lambda row, idx: row.update(is_real_contact="True") if idx == 0 else None,
    )
    _assert_invalid(files, "REAL_CONTACT", "department_directory.csv")


# --- Atomicity and sequencing ----------------------------------------------------


def test_failed_validation_leaves_previous_version_active(policy_db):
    _through_v2(policy_db)
    bad = _v3_with_master("unsafe_closure.csv")
    with pytest.raises(SnapshotValidationError):
        activate_snapshot(
            policy_db, version="V3", files=bad,
            activated_by="t", idempotency_key="act-bad-v3",
        )
    policy_db.commit()
    assert get_active_policy(policy_db)[0].active_version == "V2"
    assert [s.version for s in list_snapshots(policy_db)] == ["V1", "V2"]
    assert len(list_activation_history(policy_db)) == 2


def test_atomic_rollback_on_activation_failure(policy_db, monkeypatch):
    import versioned_policy_importer as importer

    _through_v2(policy_db)

    def boom(*args, **kwargs):
        raise RuntimeError("simulated activation failure")

    monkeypatch.setattr(importer, "activate_policy_version", boom)
    with pytest.raises(RuntimeError, match="simulated"):
        activate_snapshot(
            policy_db, version="V3", files=_load_version("V3"),
            activated_by="t", idempotency_key="act-v3",
        )
    # register_snapshot ran before the patched failure; rollback must undo it.
    assert [s.version for s in list_snapshots(policy_db)] == ["V1", "V2"]
    assert get_active_policy(policy_db)[0].active_version == "V2"
    assert len(list_activation_history(policy_db)) == 2


def test_duplicate_activation_idempotent(policy_db):
    _through_v2(policy_db)
    files = _load_version("V3")
    first = activate_snapshot(
        policy_db, version="V3", files=files,
        activated_by="t", idempotency_key="act-v3",
    )
    policy_db.commit()
    replay = activate_snapshot(
        policy_db, version="V3", files=files,
        activated_by="t", idempotency_key="act-v3",
    )
    policy_db.commit()
    assert replay.id == first.id
    assert len(list_activation_history(policy_db)) == 3


def test_idempotency_key_reuse_for_other_version_fails(policy_db):
    _through_v2(policy_db)
    activate_snapshot(
        policy_db, version="V3", files=_load_version("V3"),
        activated_by="t", idempotency_key="shared-key",
    )
    policy_db.commit()
    # Roll active back is impossible; reuse the key while V4 is expected.
    with pytest.raises(Exception, match="different policy version"):
        activate_snapshot(
            policy_db, version="V4", files=_load_version("V4"),
            activated_by="t", idempotency_key="shared-key",
        )
    assert get_active_policy(policy_db)[0].active_version == "V3"


def test_version_skipping_rejected(policy_db):
    _activate_v1(policy_db)
    policy_db.commit()
    with pytest.raises(Exception, match="[Ss]kipping|expected next"):
        activate_snapshot(
            policy_db, version="V3", files=_load_version("V3"),
            activated_by="t", idempotency_key="act-skip",
        )
    # Cannot start the sequence at V2 either: V1 baseline comes first.
    policy_db.rollback()
    policy_db2_engine = create_engine("sqlite:///:memory:")
    PolicyRegistryBase.metadata.create_all(bind=policy_db2_engine)
    db2 = sessionmaker(bind=policy_db2_engine)()
    try:
        with pytest.raises(Exception, match="expected next policy version 'V1'"):
            activate_snapshot(
                db2, version="V2", files=_load_version("V2"),
                activated_by="t", idempotency_key="act-first-v2",
            )
    finally:
        db2.close()
        policy_db2_engine.dispose()


def test_already_active_version_handled_safely(policy_db):
    _through_v2(policy_db)
    # Same version, new key: rejected by sequence rule (expected V3).
    with pytest.raises(Exception):
        activate_snapshot(
            policy_db, version="V2", files=_load_version("V2"),
            activated_by="t", idempotency_key="act-v2-again",
        )
    assert get_active_policy(policy_db)[0].active_version == "V2"
    assert len(list_activation_history(policy_db)) == 2


# --- Isolation guarantees --------------------------------------------------------


def test_legacy_importer_unchanged():
    """The legacy single-file importer still parses the organizer CSV."""
    import sys as _sys
    from pathlib import Path as _P

    ai_agents = _P(__file__).resolve().parents[2] / "ai-agents"
    if str(ai_agents) not in _sys.path:
        _sys.path.insert(0, str(ai_agents))
    from policy_agent.importer import parse_and_validate_dataset

    field_mapping = {
        "category": "category",
        "sla_days": "sla_days",
        "sensitive": "sensitive",
        "department": "responsible_department",
        "category_id": "category_id",
        "subcategory": "subcategory",
        "department_id": "responsible_department_id",
        "default_officer": "default_assignee",
        "auto_resolution_allowed": "auto_resolution_allowed",
        "identity_hiding_required": "identity_hiding",
    }
    raw = (FIXTURES / "V1" / "grievance_category_master.csv").read_text(
        encoding="utf-8-sig"
    )
    records, report = parse_and_validate_dataset(raw, "csv", field_mapping)
    assert report.valid
    assert len(records) == 30


def test_importer_does_not_touch_legacy_policy_engine():
    tree = ast.parse(IMPORTER_PATH.read_text(encoding="utf-8"))
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    assert not any("policy_agent" in name for name in imported)
    assert "versioned_policy_importer" not in str(imported)


def test_registry_tables_still_absent_from_shared_metadata():
    import models

    shared = set(models.Base.metadata.tables)
    registry_tables = set(PolicyRegistryBase.metadata.tables)
    assert registry_tables.isdisjoint(shared)


def test_migrations_demo_only_and_judging_unchanged():
    source = MIGRATIONS_PATH.read_text(encoding="utf-8")
    assert '"018_policy_versioned_registry"' in source
    # Registry migration remains outside the shared MIGRATION_VERSIONS list.
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "MIGRATION_VERSIONS":
                    versions = [
                        elt.value for elt in node.value.elts
                        if isinstance(elt, ast.Constant)
                    ]
                    assert "018_policy_versioned_registry" not in versions


def test_router_is_admin_protected_and_judging_guarded():
    source = ROUTER_PATH.read_text(encoding="utf-8")
    assert "require_admin" in source
    assert "JUDGING_MODE" in source
    tree = ast.parse(source)
    route_functions = [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name.startswith(("validate_", "import_", "get_"))
    ]
    assert route_functions
    for fn in route_functions:
        args = ast.unparse(fn.args)
        assert "require_admin" in args, fn.name


# --- API endpoint tests ------------------------------------------------------------


@pytest.fixture()
def registry_client(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from database import Base, get_db
    from main import app
    from models import AuthUser
    from auth import create_access_token
    from policy_registry import PolicyRegistryBase as PRB

    monkeypatch.setenv(
        "AUTH_TOKEN_SECRET",
        "test-only-registry-secret-with-enough-bytes-32",
    )
    engine = create_engine(
        f"sqlite:///{tmp_path / 'registry_api_test.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    PRB.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    with factory() as db:
        db.add(
            AuthUser(
                id=1,
                username="registry.admin",
                password_hash="unused",
                role="ADMIN",
                is_active=True,
            )
        )
        db.commit()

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


def _payload(version, files, key=None):
    body = {"version": version, "files": files}
    if key:
        body["idempotency_key"] = key
    return body


def test_admin_endpoints_validate_import_active_history(registry_client):
    client = registry_client

    # Validate without activating.
    response = client.post(
        "/admin/policy-registry/validate",
        json=_payload("V1", _load_v1()),
    )
    assert response.status_code == 200, response.text
    assert response.json()["valid"] is True

    # Nothing active yet.
    assert client.get("/admin/policy-registry/active").status_code == 404

    # Import + activate V1.
    response = client.post(
        "/admin/policy-registry/import",
        json=_payload("V1", _load_v1(), "api-act-v1"),
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["version"] == "V1"
    assert body["previous_version"] is None
    assert len(body["manifest_sha256"]) == 64

    active = client.get("/admin/policy-registry/active")
    assert active.status_code == 200
    assert active.json()["version"] == "V1"

    history = client.get("/admin/policy-registry/history")
    assert history.status_code == 200
    assert [row["version"] for row in history.json()] == ["V1"]

    # Invalid snapshot -> 422 (validation runs before any write), V1 stays active.
    bad = _v3_with_master("unknown_department.csv")
    response = client.post(
        "/admin/policy-registry/import",
        json=_payload("V3", bad, "api-act-bad"),
    )
    assert response.status_code == 422, response.text
    assert client.get("/admin/policy-registry/active").json()["version"] == "V1"


def test_admin_endpoints_require_admin(registry_client):
    registry_client.headers.clear()
    response = registry_client.get("/admin/policy-registry/active")
    assert response.status_code in (401, 403)
