from contextlib import asynccontextmanager
from pathlib import Path
import sys
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

import models  # noqa: E402
from auth import create_access_token  # noqa: E402
from conftest import post_confirmed_grievance  # noqa: E402
from database import Base, get_db  # noqa: E402
import migrations  # noqa: E402
from migrations import (  # noqa: E402
    TRACKING_CREDENTIALS_MIGRATION_VERSION,
    _apply_tracking_credentials_migration,
)
from tracking_credentials import hash_tracking_credential  # noqa: E402


@asynccontextmanager
async def _test_lifespan(_app):
    yield


@pytest.fixture
def tracking_environment(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "AUTH_TOKEN_SECRET",
        "test-only-rbac-phase-c-signing-secret-with-enough-bytes",
    )
    engine = create_engine(
        f"sqlite:///{tmp_path / 'tracking_credentials.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(
        autocommit=False,
        autoflush=False,
        bind=engine,
    )
    with session_factory() as db:
        db.add(
            models.AuthUser(
                id=1,
                username="tracking.test.admin",
                password_hash="test-only-unused-hash",
                role="ADMIN",
                department_id=None,
                is_active=True,
            )
        )
        db.commit()

    from main import app

    previous_overrides = app.dependency_overrides.copy()
    previous_lifespan = app.router.lifespan_context

    def override_get_db():
        with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = override_get_db
    app.router.lifespan_context = _test_lifespan
    try:
        with TestClient(app) as client:
            yield client, session_factory
    finally:
        app.router.lifespan_context = previous_lifespan
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)
        engine.dispose()


def _register(client, *, complaint="A pothole needs repair near Ward 4."):
    response = post_confirmed_grievance(
        client,
        {
            "complaint_text": complaint,
            "location": "Ward 4",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _tracking_headers(credential):
    return {"X-Citizen-Tracking-Credential": credential}


def test_registration_issues_unique_one_time_credential_and_persists_only_hash(
    tracking_environment, caplog
):
    client, session_factory = tracking_environment
    first = _register(client)
    second = _register(
        client,
        complaint="A broken streetlight needs repair near Ward 7.",
    )

    first_credential = first["tracking_credential"]
    second_credential = second["tracking_credential"]
    assert len(first_credential) >= 40
    assert first_credential != second_credential

    with session_factory() as db:
        first_row = (
            db.query(models.Grievance)
            .filter(models.Grievance.grievance_id == first["grievance_id"])
            .one()
        )
        assert first_row.tracking_credential_hash == hash_tracking_credential(
            first_credential
        )
        assert first_credential not in first_row.tracking_credential_hash
        assert (
            db.query(models.Grievance.tracking_credential_hash)
            .filter(
                models.Grievance.grievance_id == second["grievance_id"]
            )
            .scalar()
            == hash_tracking_credential(second_credential)
        )

    admin_headers = {
        "Authorization": f"Bearer {create_access_token(1)}",
    }
    admin_list = client.get("/admin/grievances", headers=admin_headers)
    admin_detail = client.get(
        f"/admin/grievances/{first['grievance_id']}",
        headers=admin_headers,
    )
    assert admin_list.status_code == 200
    assert admin_detail.status_code == 200
    for unrelated_response in (admin_list, admin_detail):
        assert first_credential not in unrelated_response.text
        assert hash_tracking_credential(first_credential) not in unrelated_response.text
    assert first_credential not in caplog.text


def test_tracking_requires_correct_credential_and_does_not_disclose_existence(
    tracking_environment,
):
    client, _ = tracking_environment
    first = _register(client)
    second = _register(
        client,
        complaint="A drain is blocked near Ward 6.",
    )
    path = f"/track/{first['grievance_id']}"

    missing = client.get(path)
    incorrect = client.get(path, headers=_tracking_headers("invalid-" * 8))
    cross_grievance = client.get(
        path,
        headers=_tracking_headers(second["tracking_credential"]),
    )
    unknown = client.get("/track/GRV-NONEXISTENT")
    assert [r.status_code for r in (missing, incorrect, cross_grievance, unknown)] == [
        404,
        404,
        404,
        404,
    ]
    assert {r.json()["detail"] for r in (missing, incorrect, cross_grievance, unknown)} == {
        "Tracking authorization failed."
    }

    permitted = client.get(
        path,
        headers=_tracking_headers(first["tracking_credential"]),
    )
    assert permitted.status_code == 200
    assert permitted.json()["grievance_id"] == first["grievance_id"]
    assert set(permitted.json()) == {
        "grievance_id",
        "current_status",
        "created_at",
        "timeline",
    }
    assert all(
        set(entry) == {"old_status", "new_status", "changed_at"}
        for entry in permitted.json()["timeline"]
    )
    assert first["tracking_credential"] not in permitted.text


def test_tracking_credential_authorizes_only_its_own_reopen(tracking_environment):
    client, session_factory = tracking_environment
    first = _register(client)
    second = _register(
        client,
        complaint="A damaged sidewalk needs repair near Ward 5.",
    )
    third = _register(
        client,
        complaint="A street sign is missing near Ward 3.",
    )
    with session_factory() as db:
        for grievance_id in (
            first["grievance_id"],
            second["grievance_id"],
            third["grievance_id"],
        ):
            grievance = (
                db.query(models.Grievance)
                .filter(models.Grievance.grievance_id == grievance_id)
                .one()
            )
            grievance.status = "Resolved"
        db.commit()

    url = f"/grievances/{first['grievance_id']}/reopen"
    payload = {"reason": "The reported issue is still unresolved."}
    missing = client.post(url, json=payload)
    incorrect = client.post(
        url,
        json=payload,
        headers=_tracking_headers("incorrect-" * 6),
    )
    other_citizen = client.post(
        url,
        json=payload,
        headers=_tracking_headers(second["tracking_credential"]),
    )
    assert [r.status_code for r in (missing, incorrect, other_citizen)] == [
        404,
        404,
        404,
    ]

    reopened = client.post(
        url,
        json=payload,
        headers=_tracking_headers(first["tracking_credential"]),
    )
    assert reopened.status_code == 200
    assert reopened.json()["current_status"] == "Reopened"
    assert first["tracking_credential"] not in reopened.text

    staff_reopened = client.post(
        f"/grievances/{second['grievance_id']}/reopen",
        json=payload,
        headers={"Authorization": f"Bearer {create_access_token(1)}"},
    )
    assert staff_reopened.status_code == 200


def test_legacy_grievance_without_tracking_hash_fails_closed(
    tracking_environment,
):
    client, session_factory = tracking_environment
    with session_factory() as db:
        grievance = models.Grievance(
            grievance_id="GRV-LEGACY-TRACKING",
            complaint_text="Private historic complaint narrative.",
            location="Private historic location",
            status="Resolved",
        )
        db.add(grievance)
        db.commit()
        grievance_id = grievance.grievance_id

    with session_factory() as db:
        legacy = (
            db.query(models.Grievance)
            .filter(models.Grievance.grievance_id == grievance_id)
            .one()
        )
        assert legacy.tracking_credential_hash is None

    tracked_without_credential = client.get(f"/track/{grievance_id}")
    tracked_with_unrelated_credential = client.get(
        f"/track/{grievance_id}",
        headers=_tracking_headers("unrelated-legacy-credential"),
    )
    assert [
        tracked_without_credential.status_code,
        tracked_with_unrelated_credential.status_code,
    ] == [404, 404]
    assert {
        tracked_without_credential.json()["detail"],
        tracked_with_unrelated_credential.json()["detail"],
    } == {"Tracking authorization failed."}
    assert "Private historic" not in tracked_without_credential.text

    reopened = client.post(
        f"/grievances/{grievance_id}/reopen",
        json={"reason": "Requesting another review."},
    )
    assert reopened.status_code == 404


def test_registration_still_requires_explicit_one_use_confirmation(
    tracking_environment,
):
    client, session_factory = tracking_environment
    response = client.post(
        "/grievances",
        json={
            "complaint_text": "A pothole needs repair near Ward 4.",
            "location": "Ward 4",
        },
    )
    assert response.status_code in {400, 401, 403}
    assert "tracking_credential" not in response.json()
    with session_factory() as db:
        assert db.query(models.Grievance).count() == 0


def test_tracking_credential_migration_adds_nullable_unique_column_preserving_rows(
    tmp_path,
):
    engine = create_engine(f"sqlite:///{tmp_path / 'tracking_migration.db'}")
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE grievances ("
                    "id INTEGER PRIMARY KEY, "
                    "grievance_id VARCHAR(30) NOT NULL UNIQUE, "
                    "complaint_text TEXT NOT NULL)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO grievances (grievance_id, complaint_text) "
                    "VALUES ('GRV-OLD', 'Existing record remains unchanged')"
                )
            )
            applied = []
            _apply_tracking_credentials_migration(conn, applied)
            repeated_applied = []
            _apply_tracking_credentials_migration(conn, repeated_applied)

        with engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT grievance_id, complaint_text, tracking_credential_hash "
                    "FROM grievances"
                )
            ).one()
            indexes = conn.exec_driver_sql(
                "PRAGMA index_list('grievances')"
            ).all()
        assert row == ("GRV-OLD", "Existing record remains unchanged", None)
        unique_indexes = [index for index in indexes if index[2] == 1]
        assert any(index[1] == "uq_grievances_tracking_credential_hash" for index in unique_indexes)
        assert applied == ["grievances.tracking_credential_hash"]
        assert repeated_applied == []
    finally:
        engine.dispose()


class _LedgerResult:
    def __init__(self, exists):
        self.exists = exists

    def first(self):
        return (1,) if self.exists else None


class _TrackingMigrationConnection:
    def __init__(self, *, fail_on=None):
        self.dialect = SimpleNamespace(name="postgresql")
        self.versions = set()
        self.fail_on = fail_on
        self.statements = []

    def execute(self, statement, params=None):
        sql = str(statement)
        self.statements.append(sql)
        if self.fail_on and self.fail_on in sql:
            raise RuntimeError("Simulated tracking migration failure")
        if sql.startswith("SELECT 1 FROM schema_migrations"):
            return _LedgerResult(params["v"] in self.versions)
        if sql.startswith("INSERT INTO schema_migrations"):
            self.versions.add(params["v"])
        return _LedgerResult(False)


def test_tracking_migration_records_version_only_after_schema_changes(monkeypatch):
    connection = _TrackingMigrationConnection()
    inspector = SimpleNamespace(
        get_columns=lambda _table: [],
    )
    monkeypatch.setattr(migrations, "inspect", lambda _connection: inspector)
    applied = []

    _apply_tracking_credentials_migration(connection, applied)

    index_sql = next(
        i
        for i, statement in enumerate(connection.statements)
        if statement.startswith("CREATE UNIQUE INDEX")
    )
    ledger_sql = next(
        i
        for i, statement in enumerate(connection.statements)
        if statement.startswith("INSERT INTO schema_migrations")
    )
    assert index_sql < ledger_sql
    assert connection.versions == {TRACKING_CREDENTIALS_MIGRATION_VERSION}
    assert applied[-1] == f"recorded:{TRACKING_CREDENTIALS_MIGRATION_VERSION}"


def test_tracking_migration_does_not_record_version_after_index_failure(monkeypatch):
    connection = _TrackingMigrationConnection(fail_on="CREATE UNIQUE INDEX")
    inspector = SimpleNamespace(
        get_columns=lambda _table: [],
    )
    monkeypatch.setattr(migrations, "inspect", lambda _connection: inspector)

    with pytest.raises(RuntimeError, match="Simulated tracking migration failure"):
        _apply_tracking_credentials_migration(connection, [])

    assert TRACKING_CREDENTIALS_MIGRATION_VERSION not in connection.versions
    assert not any(
        statement.startswith("INSERT INTO schema_migrations")
        for statement in connection.statements
    )
