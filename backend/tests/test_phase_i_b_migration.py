from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from migrations import (  # noqa: E402
    PHASE_I_B_DEMO_MIGRATION_VERSION,
    _apply_phase_i_b_demo_migration,
    _validate_demo_database_identity,
)


class _MigrationResult:
    def __init__(self, exists):
        self.exists = exists

    def first(self):
        return (1,) if self.exists else None


class _MigrationConnection:
    def __init__(self, versions=None, fail_on=None):
        self.versions = set(versions or ())
        self.fail_on = fail_on
        self.statements = []

    def execute(self, statement, params=None):
        sql = str(statement)
        self.statements.append(sql)
        if self.fail_on and self.fail_on in sql:
            raise RuntimeError("Simulated DDL failure")
        if sql.startswith("SELECT 1 FROM schema_migrations"):
            return _MigrationResult(
                params["v"] in self.versions
            )
        if sql.startswith("INSERT INTO schema_migrations"):
            self.versions.add(params["v"])
        return _MigrationResult(False)


class _DemoEngine:
    def __init__(self, database="jansetu_demo", resolved_database="jansetu_demo"):
        self.url = SimpleNamespace(database=database)
        self.dialect = SimpleNamespace(name="postgresql")
        self.resolved_database = resolved_database
        self.connect_calls = 0

    def connect(self):
        self.connect_calls += 1
        return _DatabaseIdentityConnection(self.resolved_database)


class _DatabaseIdentityConnection:
    def __init__(self, database):
        self.database = database

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def execute(self, statement):
        assert str(statement) == "SELECT current_database()"
        return SimpleNamespace(scalar_one=lambda: self.database)


def test_phase_i_b_migration_applies_once_and_records_only_after_ddl():
    connection = _MigrationConnection()
    applied = []

    _apply_phase_i_b_demo_migration(connection, applied)

    ddl = [
        statement
        for statement in connection.statements
        if statement.startswith(("ALTER TABLE", "CREATE UNIQUE INDEX"))
    ]
    assert ddl == [
        "ALTER TABLE grievances ADD COLUMN IF NOT EXISTS data_origin VARCHAR(30)",
        (
            "ALTER TABLE grievances "
            "ADD COLUMN IF NOT EXISTS demo_scenario_key VARCHAR(100)"
        ),
        (
            "CREATE UNIQUE INDEX IF NOT EXISTS "
            "uq_grievances_demo_scenario_key ON grievances(demo_scenario_key)"
        ),
    ]
    assert connection.statements[-1].startswith("INSERT INTO schema_migrations")
    assert connection.versions == {PHASE_I_B_DEMO_MIGRATION_VERSION}
    assert applied[-1] == f"recorded:{PHASE_I_B_DEMO_MIGRATION_VERSION}"
    assert all(
        not any(word in statement.upper() for word in ("DROP", "TRUNCATE", "DELETE"))
        for statement in connection.statements
    )

    statement_count = len(connection.statements)
    _apply_phase_i_b_demo_migration(connection, applied)

    assert len(connection.statements) == statement_count + 1
    assert connection.versions == {PHASE_I_B_DEMO_MIGRATION_VERSION}


def test_phase_i_b_migration_does_not_record_version_after_ddl_failure():
    connection = _MigrationConnection(fail_on="CREATE UNIQUE INDEX")

    with pytest.raises(RuntimeError, match="Simulated DDL failure"):
        _apply_phase_i_b_demo_migration(connection, [])

    assert PHASE_I_B_DEMO_MIGRATION_VERSION not in connection.versions
    assert not any(
        statement.startswith("INSERT INTO schema_migrations")
        for statement in connection.statements
    )


def test_demo_identity_guard_rejects_non_demo_configured_database(monkeypatch):
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    monkeypatch.setenv("DB_NAME", "dragon_breath")
    engine = _DemoEngine()

    with pytest.raises(RuntimeError, match="configured database"):
        _validate_demo_database_identity(engine)

    assert engine.connect_calls == 0


def test_demo_identity_guard_rejects_production_engine_before_connecting(monkeypatch):
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    monkeypatch.setenv("DB_NAME", "jansetu_demo")
    engine = _DemoEngine(database="dragon_breath")

    with pytest.raises(RuntimeError, match="non-demo target"):
        _validate_demo_database_identity(engine)

    assert engine.connect_calls == 0


def test_demo_identity_guard_rejects_resolved_production_database(monkeypatch):
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    monkeypatch.setenv("DB_NAME", "jansetu_demo")
    engine = _DemoEngine(resolved_database="dragon_breath")

    with pytest.raises(RuntimeError, match="resolved database"):
        _validate_demo_database_identity(engine)

    assert engine.connect_calls == 1
