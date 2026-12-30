"""Phase 1: Versioned Policy Registry foundation tests.

Uses isolated in-memory SQLite databases only; never touches PostgreSQL.
"""
import ast
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

import models  # noqa: E402
import policy_registry as registry  # noqa: E402
from policy_registry import (  # noqa: E402
    PolicyActivePointer,
    PolicyActivationHistory,
    PolicyRegistryBase,
    PolicyRegistryError,
    PolicySnapshot,
    PolicyVersionConflictError,
    activate_policy_version,
    compute_manifest_sha256,
    get_active_policy,
    list_activation_history,
    list_snapshots,
    register_snapshot,
)

MIGRATIONS_PATH = _BACKEND_DIR / "migrations.py"


def _files(version_tag: str = "A") -> dict[str, str]:
    return {
        "grievance_category_master.csv": f"category_id,category\nC001,Water {version_tag}\n",
        "department_directory.csv": f"department_id,department_name\nD001,Water {version_tag}\n",
        "local_rules.csv": f"category_id,taluka\nC001,Nanded {version_tag}\n",
        "fields.csv": f"field_id,prompt\nF001,Location {version_tag}\n",
    }


@pytest.fixture()
def registry_db():
    engine = create_engine("sqlite:///:memory:")
    PolicyRegistryBase.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine)
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
        engine.dispose()


def _register(db, version="V1", tag="A"):
    return register_snapshot(
        db,
        version=version,
        files=_files(tag),
        created_by="test.admin",
    )


# --- Snapshot model structure -------------------------------------------------


def test_snapshot_model_structure():
    columns = {c.name for c in PolicySnapshot.__table__.columns}
    assert {
        "id",
        "version",
        "grievance_category_master_text",
        "department_directory_text",
        "local_rules_text",
        "fields_text",
        "manifest_sha256",
        "created_by",
        "created_at",
    } <= columns
    version_col = PolicySnapshot.__table__.c.version
    assert not version_col.nullable
    uniques = {
        c.name
        for c in PolicySnapshot.__table__.constraints
        if c.__class__.__name__ == "UniqueConstraint"
    }
    assert "uq_policy_snapshots_version" in uniques


def test_registry_tables_are_not_on_shared_metadata():
    shared_tables = set(models.Base.metadata.tables)
    registry_tables = set(PolicyRegistryBase.metadata.tables)
    assert registry_tables == {
        "policy_snapshots",
        "policy_active_pointer",
        "policy_activation_history",
        "policy_applications",
    }
    assert registry_tables.isdisjoint(shared_tables)


def test_register_snapshot_preserves_all_four_files(registry_db):
    files = _files()
    snapshot = _register(registry_db)
    registry_db.commit()

    assert snapshot.version == "V1"
    assert snapshot.grievance_category_master_text == files[
        "grievance_category_master.csv"
    ]
    assert snapshot.department_directory_text == files["department_directory.csv"]
    assert snapshot.local_rules_text == files["local_rules.csv"]
    assert snapshot.fields_text == files["fields.csv"]
    assert snapshot.manifest_sha256 == compute_manifest_sha256(files)
    assert len(snapshot.manifest_sha256) == 64
    assert snapshot.created_by == "test.admin"
    assert snapshot.created_at is not None


def test_snapshot_version_is_unique(registry_db):
    _register(registry_db, "V1")
    registry_db.commit()
    with pytest.raises(PolicyVersionConflictError):
        _register(registry_db, "V1", tag="B")
    # Service-level rejection happens before flush; DB constraint is a backstop.
    duplicate = PolicySnapshot(
        version="V1",
        grievance_category_master_text="a",
        department_directory_text="b",
        local_rules_text="c",
        fields_text="d",
        manifest_sha256="0" * 64,
        created_by="test.admin",
        created_at=registry.datetime.now(registry.timezone.utc),
    )
    registry_db.add(duplicate)
    with pytest.raises(IntegrityError):
        registry_db.commit()
    registry_db.rollback()


def test_snapshot_immutability_blocks_update_and_delete(registry_db):
    snapshot = _register(registry_db)
    registry_db.commit()

    snapshot.created_by = "mallory"
    with pytest.raises(RuntimeError, match="immutable"):
        registry_db.flush()
    registry_db.rollback()

    registry_db.delete(snapshot)
    with pytest.raises(RuntimeError, match="cannot be deleted"):
        registry_db.flush()
    registry_db.rollback()

    assert registry_db.get(PolicySnapshot, snapshot.id).created_by == "test.admin"


# --- File validation ------------------------------------------------------------


def test_policy_cases_csv_is_rejected(registry_db):
    files = _files()
    files["policy_cases.csv"] = "test_id,state\nT1,x\n"
    with pytest.raises(PolicyRegistryError, match="policy_cases"):
        register_snapshot(
            registry_db, version="V1", files=files, created_by="test.admin"
        )


def test_missing_and_empty_files_rejected(registry_db):
    files = _files()
    del files["local_rules.csv"]
    with pytest.raises(PolicyRegistryError, match="missing"):
        register_snapshot(
            registry_db, version="V1", files=files, created_by="test.admin"
        )

    files = _files()
    files["fields.csv"] = "   "
    with pytest.raises(PolicyRegistryError, match="non-empty"):
        register_snapshot(
            registry_db, version="V1", files=files, created_by="test.admin"
        )


@pytest.mark.parametrize("bad_version", ["", "v", "1", "V0", "VX", "V-1", None])
def test_invalid_versions_rejected(registry_db, bad_version):
    with pytest.raises(PolicyRegistryError):
        register_snapshot(
            registry_db,
            version=bad_version,
            files=_files(),
            created_by="test.admin",
        )


# --- Activation -----------------------------------------------------------------


def test_activation_creates_pointer_and_history(registry_db):
    _register(registry_db, "V1")
    _register(registry_db, "V2", tag="B")
    registry_db.commit()

    history = activate_policy_version(
        registry_db,
        version="V1",
        activated_by="admin.one",
        idempotency_key="act-1",
    )
    registry_db.commit()

    assert history.version == "V1"
    assert history.previous_version is None
    assert history.activated_by == "admin.one"
    assert history.idempotency_key == "act-1"
    assert history.activated_at is not None
    assert history.snapshot_id is not None

    active = get_active_policy(registry_db)
    assert active is not None
    pointer, snapshot = active
    assert pointer.active_version == "V1"
    assert snapshot.version == "V1"
    assert pointer.pointer_key == "ACTIVE"
    assert pointer.snapshot_id == snapshot.id

    # Switch to V2 records previous_version.
    history2 = activate_policy_version(
        registry_db,
        version="V2",
        activated_by="admin.two",
        idempotency_key="act-2",
    )
    registry_db.commit()
    assert history2.previous_version == "V1"
    assert get_active_policy(registry_db)[0].active_version == "V2"
    assert len(list_activation_history(registry_db)) == 2


def test_duplicate_activation_records_prevented(registry_db):
    _register(registry_db, "V1")
    registry_db.commit()

    first = activate_policy_version(
        registry_db,
        version="V1",
        activated_by="admin.one",
        idempotency_key="act-1",
    )
    registry_db.commit()

    # Same key + same version is an idempotent replay, not a duplicate row.
    replay = activate_policy_version(
        registry_db,
        version="V1",
        activated_by="admin.one",
        idempotency_key="act-1",
    )
    assert replay.id == first.id
    registry_db.commit()
    assert len(list_activation_history(registry_db)) == 1

    # Same key with a different version is rejected.
    _register(registry_db, "V2", tag="B")
    registry_db.commit()
    with pytest.raises(PolicyVersionConflictError):
        activate_policy_version(
            registry_db,
            version="V2",
            activated_by="admin.one",
            idempotency_key="act-1",
        )

    # DB-level backstop for a forged duplicate key.
    forged = PolicyActivationHistory(
        version="V2",
        snapshot_id=registry_db.query(PolicySnapshot)
        .filter_by(version="V2")
        .one()
        .id,
        previous_version="V1",
        activated_at=registry.datetime.now(registry.timezone.utc),
        activated_by="forged",
        idempotency_key="act-1",
    )
    registry_db.add(forged)
    with pytest.raises(IntegrityError):
        registry_db.commit()
    registry_db.rollback()


def test_duplicate_version_activation_rejected(registry_db):
    _register(registry_db, "V1")
    registry_db.commit()
    activate_policy_version(
        registry_db,
        version="V1",
        activated_by="admin.one",
        idempotency_key="act-1",
    )
    registry_db.commit()
    with pytest.raises(PolicyVersionConflictError, match="already active"):
        activate_policy_version(
            registry_db,
            version="V1",
            activated_by="admin.two",
            idempotency_key="act-2",
        )


def test_activation_requires_registered_snapshot(registry_db):
    with pytest.raises(PolicyRegistryError, match="unregistered"):
        activate_policy_version(
            registry_db,
            version="V9",
            activated_by="admin.one",
            idempotency_key="act-9",
        )


def test_activation_history_is_append_only(registry_db):
    _register(registry_db, "V1")
    registry_db.commit()
    activate_policy_version(
        registry_db,
        version="V1",
        activated_by="admin.one",
        idempotency_key="act-1",
    )
    registry_db.commit()

    row = list_activation_history(registry_db)[0]
    row.activated_by = "tampered"
    with pytest.raises(RuntimeError, match="append-only"):
        registry_db.flush()
    registry_db.rollback()


def test_list_snapshots_orders_by_version(registry_db):
    _register(registry_db, "V2", tag="B")
    _register(registry_db, "V1")
    registry_db.commit()
    assert [s.version for s in list_snapshots(registry_db)] == ["V1", "V2"]


# --- Migration safety ------------------------------------------------------------


def _migration_function(name: str) -> ast.FunctionDef:
    tree = ast.parse(MIGRATIONS_PATH.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"{name} not found in migrations.py")


def test_policy_registry_migration_is_demo_only():
    source = MIGRATIONS_PATH.read_text(encoding="utf-8")

    # Not part of the shared migration list used by every mode.
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "MIGRATION_VERSIONS":
                    versions = [
                        elt.value
                        for elt in node.value.elts
                        if isinstance(elt, ast.Constant)
                    ]
                    assert "018_policy_versioned_registry" not in versions

    # Dedicated version constant exists.
    assert 'POLICY_REGISTRY_DEMO_MIGRATION_VERSION = "018_policy_versioned_registry"' in source

    # The migration function records the version in schema_migrations.
    fn = _migration_function("_apply_policy_registry_demo_migration")
    fn_source = ast.get_source_segment(source, fn)
    assert "schema_migrations" in fn_source
    assert "PolicyRegistryBase" in fn_source

    # It is invoked only inside the demo_mode branch of run_additive_migrations.
    runner = _migration_function("run_additive_migrations")
    demo_sources = [
        ast.get_source_segment(source, node)
        for node in ast.walk(runner)
        if isinstance(node, ast.If) and ast.unparse(node.test) == "demo_mode"
    ]
    assert any(
        "_apply_policy_registry_demo_migration(conn, applied)" in segment
        for segment in demo_sources
    )

    # And never invoked unconditionally elsewhere in the runner.
    runner_source = ast.get_source_segment(source, runner)
    assert runner_source.count("_apply_policy_registry_demo_migration") == 1


def test_registry_tables_absent_from_shared_create_all_path():
    source = MIGRATIONS_PATH.read_text(encoding="utf-8")
    assert "policy_registry" in source  # imported lazily inside the demo fn
    # models.py must not define the registry tables on the shared Base.
    models_source = (_BACKEND_DIR / "models.py").read_text(encoding="utf-8")
    assert "policy_snapshots" not in models_source
    assert "policy_active_pointer" not in models_source
    assert "policy_activation_history" not in models_source


def test_migration_version_constant_ordering():
    """The registry version is recorded after the existing 017 version."""
    source = MIGRATIONS_PATH.read_text(encoding="utf-8")
    assert source.index('"017_ai_intake_assessment"') < source.index(
        '"018_policy_versioned_registry"'
    )
