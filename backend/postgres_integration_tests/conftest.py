from __future__ import annotations

from contextlib import asynccontextmanager, contextmanager
import importlib
import os
from pathlib import Path
import sys
from threading import Condition, Lock
from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker


_TEST_DATABASE_NAME = "jansetu_intake_tx_test"
_TEST_DATABASE_URL_ENV = "JANSETU_POSTGRES_TEST_URL"


def _validate_test_configuration() -> URL:
    raw_url = os.environ.get(_TEST_DATABASE_URL_ENV, "").strip()
    if not raw_url:
        raise RuntimeError(
            "Set JANSETU_POSTGRES_TEST_URL to the dedicated local PostgreSQL test database."
        )
    try:
        database_url = make_url(raw_url)
    except Exception:
        raise RuntimeError("JANSETU_POSTGRES_TEST_URL is invalid.") from None

    if (
        database_url.drivername != "postgresql+psycopg"
        or database_url.host != "127.0.0.1"
        or database_url.database != _TEST_DATABASE_NAME
        or database_url.port is None
        or not database_url.username
        or not database_url.password
        or database_url.query
    ):
        raise RuntimeError(
            "The PostgreSQL test URL must use postgresql+psycopg, "
            "127.0.0.1, and database jansetu_intake_tx_test."
        )

    if os.environ.get("DATABASE_URL"):
        raise RuntimeError("DATABASE_URL is not accepted by the PostgreSQL test suite.")

    expected_database_settings = {
        "DB_USER": database_url.username,
        "DB_PASSWORD": database_url.password,
        "DB_HOST": database_url.host,
        "DB_PORT": str(database_url.port),
        "DB_NAME": database_url.database,
    }
    for key, expected in expected_database_settings.items():
        existing = os.environ.get(key)
        if existing is not None and existing != expected:
            raise RuntimeError(f"{key} conflicts with JANSETU_POSTGRES_TEST_URL.")

    for key, expected in (
        ("PGHOST", database_url.host),
        ("PGDATABASE", database_url.database),
        ("PGUSER", database_url.username),
        ("PGPORT", str(database_url.port)),
    ):
        existing = os.environ.get(key)
        if existing is not None and existing != expected:
            raise RuntimeError(f"{key} conflicts with JANSETU_POSTGRES_TEST_URL.")
    if (
        os.environ.get("PGHOSTADDR")
        or os.environ.get("PGSERVICE")
        or os.environ.get("PGSERVICEFILE")
    ):
        raise RuntimeError("PostgreSQL service-file configuration is not accepted.")
    pg_password = os.environ.get("PGPASSWORD")
    if pg_password is not None and pg_password != database_url.password:
        raise RuntimeError("PGPASSWORD conflicts with JANSETU_POSTGRES_TEST_URL.")

    execution_mode = os.environ.get("JANSETU_EXECUTION_MODE", "").strip().upper()
    if execution_mode not in {"", "LOCAL_TEST_MODE"}:
        raise RuntimeError("The PostgreSQL test suite requires LOCAL_TEST_MODE.")

    demo_mode = os.environ.get("JANSETU_DEMO_MODE", "").strip().lower()
    if demo_mode not in {"", "0", "false", "no"}:
        raise RuntimeError("The PostgreSQL test suite rejects demo mode.")

    return database_url


_TEST_DATABASE_URL = _validate_test_configuration()
_TEST_DATABASE_SETTINGS = {
    "DB_USER": _TEST_DATABASE_URL.username,
    "DB_PASSWORD": _TEST_DATABASE_URL.password,
    "DB_HOST": _TEST_DATABASE_URL.host,
    "DB_PORT": str(_TEST_DATABASE_URL.port),
    "DB_NAME": _TEST_DATABASE_URL.database,
    "JANSETU_EXECUTION_MODE": "LOCAL_TEST_MODE",
    "JANSETU_DEMO_MODE": "false",
}
_ENVIRONMENT_UNSET = object()

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_AI_AGENTS_DIR = _BACKEND_DIR.parent / "ai-agents"
for _module_path in (str(_BACKEND_DIR), str(_AI_AGENTS_DIR)):
    if _module_path not in sys.path:
        sys.path.insert(0, _module_path)


@contextmanager
def _isolated_test_database_environment():
    original_values = {
        key: os.environ.get(key, _ENVIRONMENT_UNSET)
        for key in _TEST_DATABASE_SETTINGS
    }
    os.environ.update(_TEST_DATABASE_SETTINGS)
    try:
        yield
    finally:
        for key, value in original_values.items():
            if value is _ENVIRONMENT_UNSET:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


@contextmanager
def _suppress_dotenv_loading():
    environment = importlib.import_module("environment")
    original_load_dotenv = environment.load_dotenv
    environment.load_dotenv = lambda *_args, **_kwargs: False
    try:
        yield
    finally:
        environment.load_dotenv = original_load_dotenv


def _import_database_without_loading_dotenv():
    with _suppress_dotenv_loading():
        return importlib.import_module("database")


def _prepare_pre_017_schema(engine, migrations) -> None:
    auth_table = migrations.models.AuthUser.__table__
    migrations.Base.metadata.create_all(
        bind=engine,
        tables=[
            table
            for table in migrations.Base.metadata.sorted_tables
            if table is not auth_table
        ],
    )

    with engine.begin() as connection:
        for table_name in ("grievances", "intake_draft_confirmations"):
            columns = {
                column["name"]
                for column in inspect(connection).get_columns(table_name)
            }
            if "ai_intake_assessment" not in columns:
                raise RuntimeError(
                    f"Model metadata did not create the expected column on {table_name}."
                )
            connection.execute(
                text(
                    f"ALTER TABLE {table_name} "
                    "DROP COLUMN ai_intake_assessment"
                )
            )

    with engine.connect() as connection:
        if "schema_migrations" in inspect(connection).get_table_names():
            raise RuntimeError(
                "The pre-017 test schema unexpectedly contains migration records."
            )
        for table_name in ("grievances", "intake_draft_confirmations"):
            columns = {
                column["name"]
                for column in inspect(connection).get_columns(table_name)
            }
            if "ai_intake_assessment" in columns:
                raise RuntimeError(
                    f"Could not prepare the pre-017 schema for {table_name}."
                )


@pytest.fixture(scope="session")
def postgres_test_engine():
    engine = create_engine(_TEST_DATABASE_URL, pool_pre_ping=True)
    try:
        if engine.dialect.name != "postgresql":
            raise RuntimeError("The integration tests require PostgreSQL.")
        if engine.url.drivername != "postgresql+psycopg":
            raise RuntimeError("The integration tests require the psycopg driver.")

        with engine.connect() as connection:
            current_database = connection.execute(
                text("SELECT current_database()")
            ).scalar_one()
            if current_database != _TEST_DATABASE_NAME:
                raise RuntimeError("Connected database does not match the test database.")
            if inspect(connection).get_table_names():
                raise RuntimeError(
                    "The disposable PostgreSQL test database must be empty before migrations."
                )

        with _isolated_test_database_environment():
            application_database = _import_database_without_loading_dotenv()
            with _suppress_dotenv_loading():
                migrations = importlib.import_module("migrations")
            if application_database.engine.url != _TEST_DATABASE_URL:
                raise RuntimeError(
                    "The global application engine is not bound to the validated test URL."
                )
            if application_database.engine is engine:
                raise RuntimeError("Migrations must not use the global application engine.")

            _prepare_pre_017_schema(engine, migrations)
            migrations.run_additive_migrations(engine)

            required_migrations = set(migrations.MIGRATION_VERSIONS) | {
                migrations.AUTHENTICATION_MIGRATION_VERSION,
                migrations.TRACKING_CREDENTIALS_MIGRATION_VERSION,
                migrations.DISTRICT_SCOPING_MIGRATION_VERSION,
                migrations.AUTO_RESOLUTION_MIGRATION_VERSION,
                migrations.AI_INTAKE_ASSESSMENT_MIGRATION_VERSION,
            }
            demo_migrations = {
                migrations.PHASE_H_DEMO_MIGRATION_VERSION,
                migrations.PHASE_I_B_DEMO_MIGRATION_VERSION,
            }
            with engine.connect() as connection:
                migration_records = set(
                    connection.execute(
                        text("SELECT version FROM schema_migrations")
                    ).scalars()
                )
                if not required_migrations.issubset(migration_records):
                    raise RuntimeError(
                        "Required pre-017 and intake assessment migrations "
                        "were not recorded."
                    )
                if migration_records.intersection(demo_migrations):
                    raise RuntimeError("Demo-only migrations must not be applied.")
                for table_name in ("grievances", "intake_draft_confirmations"):
                    columns = {
                        column["name"]
                        for column in inspect(connection).get_columns(table_name)
                    }
                    if "ai_intake_assessment" not in columns:
                        raise RuntimeError(
                            f"Required assessment column is missing from {table_name}."
                        )

        yield engine
    finally:
        engine.dispose()


@pytest.fixture(scope="session")
def postgres_session_factory(postgres_test_engine):
    # These model application-visible outcomes, not driver or network failures.
    class FaultInjectingSession(Session):
        def commit(self) -> None:
            failure = self.info.pop("commit_failure", None)
            if failure == "before":
                # The driver has not received a COMMIT in this mode.
                raise SQLAlchemyError("Injected pre-commit failure.")
            super().commit()
            if failure == "after":
                # PostgreSQL has committed; only the application acknowledgement is lost.
                raise SQLAlchemyError("Injected post-commit acknowledgement failure.")

        def refresh(self, instance: Any, *args: Any, **kwargs: Any) -> None:
            if self.info.pop("fail_refresh", False):
                # Inject before Session.refresh issues its SELECT.
                raise RuntimeError("Injected post-commit refresh failure.")
            super().refresh(instance, *args, **kwargs)

    return sessionmaker(
        bind=postgres_test_engine,
        class_=FaultInjectingSession,
        autocommit=False,
        autoflush=False,
    )


@pytest.fixture
def registration_app(monkeypatch, postgres_test_engine, postgres_session_factory):
    with _isolated_test_database_environment():
        with _suppress_dotenv_loading():
            database = importlib.import_module("database")
            main = importlib.import_module("main")

        controls = {
            "commit_failure": None,
            "fail_refresh": False,
            "workflow": None,
            "request_backend_pids": [],
        }
        controls_lock = Lock()
        backend_pid_condition = Condition()

        def override_get_db():
            db = postgres_session_factory()
            with controls_lock:
                db.info["commit_failure"] = controls["commit_failure"]
                controls["commit_failure"] = None
                db.info["fail_refresh"] = controls["fail_refresh"]
                controls["fail_refresh"] = False
            try:
                backend_pid = db.execute(text("SELECT pg_backend_pid()")).scalar_one()
                with backend_pid_condition:
                    controls["request_backend_pids"].append(backend_pid)
                    backend_pid_condition.notify_all()
                yield db
            finally:
                db.close()

        @asynccontextmanager
        async def no_op_lifespan(_app):
            yield

        @contextmanager
        def no_op_workflow_trace(**kwargs):
            yield SimpleNamespace(
                trace_id=None,
                workflow_execution_id=None,
                session_id=kwargs.get("session_id"),
                model_name=kwargs.get("model_name"),
            )

        class NoOpObservation:
            def update(self, **_kwargs):
                return None

        @contextmanager
        def no_op_observation(*_args, **_kwargs):
            yield NoOpObservation()

        class SuccessfulWorkflow:
            def run(self, _policy_input, _master_entries, *, grievance, **_kwargs):
                grievance.category = "Water Supply"
                grievance.department = "Water Department"
                grievance.policy_status = "APPROVED"
                grievance.status = "Assigned"
                grievance.sensitive = False
                grievance.identity_hiding_required = False
                grievance.requires_human_review = False
                grievance.assigned_officer = None
                grievance.sla_days = 3
                return {
                    "decision": SimpleNamespace(
                        policy_status="APPROVED",
                        requires_human_review=False,
                    )
                }

        controls["workflow"] = SuccessfulWorkflow()

        monkeypatch.setattr(main, "trusted_demo_scenario_key", lambda _request: None)
        monkeypatch.setattr(main, "parent_trace_context", lambda *_args: None)
        monkeypatch.setattr(main, "workflow_trace", no_op_workflow_trace)
        monkeypatch.setattr(main, "observation", no_op_observation)
        monkeypatch.setattr(main, "get_active_master_entries", lambda *_args: [])
        monkeypatch.setattr(main, "get_active_master_provenance", lambda *_args: {})
        monkeypatch.setattr(main, "get_policy_workflow", lambda: controls["workflow"])
        monkeypatch.setattr(main, "evaluate_sla_grievance", lambda *_args: "ON_TRACK")
        monkeypatch.setattr(
            main,
            "assess_priority",
            lambda **_kwargs: {
                "rubric_version": "test",
                "assessment_status": "INCOMPLETE",
                "total_score": None,
                "priority_band": None,
            },
        )

        app = main.app
        previous_lifespan = app.router.lifespan_context
        previous_overrides = app.dependency_overrides.copy()
        app.router.lifespan_context = no_op_lifespan
        app.dependency_overrides[database.get_db] = override_get_db
        try:
            with TestClient(app, raise_server_exceptions=False) as client:
                yield SimpleNamespace(
                    app=app,
                    client=client,
                    controls=controls,
                    engine=postgres_test_engine,
                    session_factory=postgres_session_factory,
                    backend_pid_condition=backend_pid_condition,
                )
        finally:
            app.router.lifespan_context = previous_lifespan
            app.dependency_overrides.clear()
            app.dependency_overrides.update(previous_overrides)
