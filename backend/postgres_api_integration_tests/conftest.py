from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, contextmanager
import importlib
import ipaddress
import os
from pathlib import Path
import socket
import sys
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import sessionmaker


_DATABASE_NAME = "jansetu_api_e2e_test_r2_20261217"
_ROLE_NAME = "jansetu_api_e2e_test_role_r2"
_TEST_DISTRICT_ID = "API-BROWSER-TEST-DISTRICT"
_URL_ENV = "JANSETU_POSTGRES_API_TEST_URL"
_ENV_UNSET = object()
_BACKEND_DIR = Path(__file__).resolve().parents[1]
_AI_AGENTS_DIR = _BACKEND_DIR.parent / "ai-agents"
for _module_path in (str(_BACKEND_DIR), str(_AI_AGENTS_DIR)):
    if _module_path not in sys.path:
        sys.path.insert(0, _module_path)


def _validated_url() -> URL:
    raw_url = os.environ.get(_URL_ENV, "").strip()
    if not raw_url:
        raise RuntimeError(
            f"{_URL_ENV} must explicitly target the dedicated API test database."
        )
    try:
        url = make_url(raw_url)
    except Exception:
        raise RuntimeError(f"{_URL_ENV} is invalid.") from None

    if (
        url.drivername != "postgresql+psycopg"
        or url.host != "127.0.0.1"
        or url.port != 5432
        or url.database != _DATABASE_NAME
        or url.username != _ROLE_NAME
        or not url.password
        or url.query
    ):
        raise RuntimeError(
            f"{_URL_ENV} must use postgresql+psycopg on 127.0.0.1:5432, "
            f"database {_DATABASE_NAME}, and owner role {_ROLE_NAME}."
        )
    if os.environ.get("DATABASE_URL"):
        raise RuntimeError("DATABASE_URL is not accepted by this test harness.")
    if os.environ.get("JANSETU_POSTGRES_TEST_URL"):
        raise RuntimeError(
            "The original PostgreSQL test URL is not accepted by this harness."
        )

    expected = {
        "DB_USER": url.username,
        "DB_PASSWORD": url.password,
        "DB_HOST": url.host,
        "DB_PORT": str(url.port),
        "DB_NAME": url.database,
    }
    for key, value in expected.items():
        existing = os.environ.get(key)
        if existing is not None and existing != value:
            raise RuntimeError(f"{key} conflicts with {_URL_ENV}.")

    for key, value in (
        ("PGHOST", url.host),
        ("PGDATABASE", url.database),
        ("PGUSER", url.username),
        ("PGPORT", str(url.port)),
    ):
        existing = os.environ.get(key)
        if existing is not None and existing != value:
            raise RuntimeError(f"{key} conflicts with {_URL_ENV}.")
    if any(
        os.environ.get(key)
        for key in ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE")
    ):
        raise RuntimeError("PostgreSQL service-file configuration is not accepted.")
    pg_password = os.environ.get("PGPASSWORD")
    if pg_password is not None and pg_password != url.password:
        raise RuntimeError("PGPASSWORD conflicts with the explicit test URL.")

    execution_mode = os.environ.get("JANSETU_EXECUTION_MODE", "").strip().upper()
    if execution_mode not in {"", "LOCAL_TEST_MODE"}:
        raise RuntimeError("The API test harness requires LOCAL_TEST_MODE.")
    demo_mode = os.environ.get("JANSETU_DEMO_MODE", "").strip().lower()
    if demo_mode not in {"", "0", "false", "no"}:
        raise RuntimeError("The API test harness rejects demo mode.")
    return url


def _required_migrations(migrations) -> set[str]:
    return set(migrations.MIGRATION_VERSIONS) | {
        migrations.AUTHENTICATION_MIGRATION_VERSION,
        migrations.TRACKING_CREDENTIALS_MIGRATION_VERSION,
        migrations.DISTRICT_SCOPING_MIGRATION_VERSION,
        migrations.AUTO_RESOLUTION_MIGRATION_VERSION,
        migrations.AI_INTAKE_ASSESSMENT_MIGRATION_VERSION,
    }


def _verify_migrated_test_database(engine, migrations) -> None:
    if engine.dialect.name != "postgresql":
        raise RuntimeError("The API integration harness requires PostgreSQL.")

    with engine.connect() as connection:
        identity = connection.execute(
            text(
                """
                SELECT current_database(),
                       current_user,
                       pg_get_userbyid(database.datdba)
                FROM pg_database AS database
                WHERE database.datname = current_database()
                """
            )
        ).one()
        if identity[0] != _DATABASE_NAME:
            raise RuntimeError("Connected database does not match the approved target.")
        if identity[1] != _ROLE_NAME:
            raise RuntimeError("Connected role is not the dedicated API test role.")
        if identity[2] != _ROLE_NAME:
            raise RuntimeError("Database owner is not the dedicated API test role.")

        non_public_schemas = connection.execute(
            text(
                """
                SELECT count(*)
                FROM pg_namespace
                WHERE nspname NOT IN ('pg_catalog', 'information_schema', 'public')
                  AND nspname NOT LIKE 'pg_toast%'
                """
            )
        ).scalar_one()
        if non_public_schemas:
            raise RuntimeError("Unexpected non-public schema in the API test database.")

        tables = set(inspect(connection).get_table_names(schema="public"))
        required_tables = {
            "auth_users",
            "audit_logs",
            "category_master_datasets",
            "category_master_entries",
            "department_directory_entries",
            "grievances",
            "intake_draft_confirmations",
            "notifications",
            "schema_migrations",
            "sla_escalations",
            "status_history",
        }
        if not required_tables.issubset(tables):
            raise RuntimeError("The dedicated API test schema is incomplete.")

        applied = set(
            connection.execute(
                text("SELECT version FROM schema_migrations")
            ).scalars()
        )
        required = _required_migrations(migrations)
        demo_only = {
            migrations.PHASE_H_DEMO_MIGRATION_VERSION,
            migrations.PHASE_I_B_DEMO_MIGRATION_VERSION,
        }
        if not required.issubset(applied):
            raise RuntimeError("Required API test migrations are missing.")
        if applied - required:
            raise RuntimeError("Unexpected migration versions in the API test database.")
        if applied.intersection(demo_only):
            raise RuntimeError("Demo-only migrations are not accepted by the API harness.")

        for table_name in ("grievances", "intake_draft_confirmations"):
            columns = {
                column["name"]
                for column in inspect(connection).get_columns(
                    table_name,
                    schema="public",
                )
            }
            if "ai_intake_assessment" not in columns:
                raise RuntimeError("The API test schema is missing the current assessment column.")


@contextmanager
def _isolated_environment(url: URL):
    settings = {
        "DB_USER": url.username,
        "DB_PASSWORD": url.password,
        "DB_HOST": url.host,
        "DB_PORT": str(url.port),
        "DB_NAME": url.database,
        "JANSETU_EXECUTION_MODE": "LOCAL_TEST_MODE",
        "JANSETU_DEMO_MODE": "false",
        "AUTH_TOKEN_SECRET": "isolated-api-test-signing-secret-not-for-production",
        "SLA_SCHEDULER_ENABLED": "false",
        "ACTION_WEBHOOK_ENABLED": "false",
        "ACTION_WEBHOOK_URL": "",
        "GEMINI_API_KEY": "",
        "GOOGLE_API_KEY": "",
        "OPENAI_API_KEY": "",
        "RAG_USE_GEMINI_SUMMARY": "false",
        "LANGFUSE_SECRET_KEY": "",
        "LANGFUSE_PUBLIC_KEY": "",
        "LANGFUSE_BASE_URL": "",
        "LANGFUSE_HOST": "",
    }
    previous = {
        key: os.environ.get(key, _ENV_UNSET)
        for key in settings
    }
    os.environ.update(settings)
    try:
        yield
    finally:
        for key, value in previous.items():
            if value is _ENV_UNSET:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


@contextmanager
def _disable_all_dotenv_loaders():
    dotenv = importlib.import_module("dotenv")
    original_loader = dotenv.load_dotenv
    dotenv.load_dotenv = lambda *_args, **_kwargs: False
    try:
        yield
    finally:
        dotenv.load_dotenv = original_loader


@contextmanager
def _deny_non_loopback_network():
    original_getaddrinfo = socket.getaddrinfo
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex

    def is_loopback(host: Any) -> bool:
        if isinstance(host, bytes):
            host = host.decode("ascii", errors="ignore")
        if not isinstance(host, str):
            return False
        if host.casefold() == "localhost":
            return True
        try:
            return ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
        except ValueError:
            return False

    def guarded_getaddrinfo(host, *args, **kwargs):
        if not is_loopback(host):
            raise OSError("Non-loopback network access is blocked in API tests.")
        return original_getaddrinfo(host, *args, **kwargs)

    def guarded_connect(sock, address):
        host = address[0] if isinstance(address, tuple) and address else address
        if not is_loopback(host):
            raise OSError("Non-loopback network access is blocked in API tests.")
        return original_connect(sock, address)

    def guarded_connect_ex(sock, address):
        host = address[0] if isinstance(address, tuple) and address else address
        if not is_loopback(host):
            raise OSError("Non-loopback network access is blocked in API tests.")
        return original_connect_ex(sock, address)

    socket.getaddrinfo = guarded_getaddrinfo
    socket.socket.connect = guarded_connect
    socket.socket.connect_ex = guarded_connect_ex
    try:
        yield
    finally:
        socket.getaddrinfo = original_getaddrinfo
        socket.socket.connect = original_connect
        socket.socket.connect_ex = original_connect_ex


@pytest.fixture(scope="session", autouse=True)
def deny_non_loopback_network():
    with _deny_non_loopback_network():
        yield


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
                    f"Expected current metadata column missing from {table_name}."
                )
            connection.execute(
                text(
                    f"ALTER TABLE {table_name} "
                    "DROP COLUMN ai_intake_assessment"
                )
            )
    with engine.connect() as connection:
        if "schema_migrations" in inspect(connection).get_table_names():
            raise RuntimeError("Fresh schema unexpectedly has migration records.")
        for table_name in ("grievances", "intake_draft_confirmations"):
            columns = {
                column["name"]
                for column in inspect(connection).get_columns(table_name)
            }
            if "ai_intake_assessment" in columns:
                raise RuntimeError(f"Could not prepare {table_name} before migration 017.")


@pytest.fixture(scope="session")
def postgres_api_database(deny_non_loopback_network):
    url = _validated_url()
    forbidden_imports = {"database", "migrations", "main"}
    already_imported = forbidden_imports.intersection(sys.modules)
    if already_imported:
        raise RuntimeError(
            "Run this suite in a fresh pytest process; application modules were imported early."
        )

    preflight_engine = create_engine(
        url,
        pool_pre_ping=True,
        hide_parameters=True,
    )
    schema_is_empty = False
    try:
        if preflight_engine.dialect.name != "postgresql":
            raise RuntimeError("The API integration suite requires PostgreSQL.")
        with preflight_engine.connect() as connection:
            current_database = connection.execute(
                text("SELECT current_database()")
            ).scalar_one()
            if current_database != _DATABASE_NAME:
                raise RuntimeError("Connected database does not match the approved target.")
            current_user = connection.execute(
                text("SELECT current_user")
            ).scalar_one()
            if current_user != _ROLE_NAME:
                raise RuntimeError("Connected PostgreSQL role is not the dedicated owner.")
            database_owner = connection.execute(
                text(
                    """
                    SELECT pg_get_userbyid(datdba)
                    FROM pg_database
                    WHERE datname = current_database()
                    """
                )
            ).scalar_one()
            if database_owner != _ROLE_NAME:
                raise RuntimeError("The target database owner is not the dedicated test role.")
            non_public_schemas = connection.execute(
                text(
                    """
                    SELECT count(*)
                    FROM pg_namespace
                    WHERE nspname NOT IN ('pg_catalog', 'information_schema', 'public')
                      AND nspname NOT LIKE 'pg_toast%'
                    """
                )
            ).scalar_one()
            non_system_relations = connection.execute(
                text(
                    """
                    SELECT count(*)
                    FROM pg_class AS relation
                    JOIN pg_namespace AS namespace
                      ON namespace.oid = relation.relnamespace
                    WHERE namespace.nspname NOT IN (
                        'pg_catalog',
                        'information_schema'
                    )
                      AND namespace.nspname NOT LIKE 'pg_toast%'
                      AND relation.relkind IN ('r', 'p', 'v', 'm', 'S', 'f')
                    """
                )
            ).scalar_one()
            if non_public_schemas or non_system_relations:
                if non_public_schemas:
                    raise RuntimeError(
                        "Unexpected non-public schema found in the dedicated test database."
                    )
                schema_is_empty = False
            else:
                schema_is_empty = True
    finally:
        preflight_engine.dispose()

    with _isolated_environment(url):
        with _disable_all_dotenv_loaders():
            database = importlib.import_module("database")
            migrations = importlib.import_module("migrations")
            main = importlib.import_module("main")

        if database.engine.url != url:
            raise RuntimeError("Application engine does not match the explicit API test URL.")
        if database.DEMO_MODE:
            raise RuntimeError("Application unexpectedly imported in demo mode.")
        if main.sla_scheduler.running:
            raise RuntimeError("SLA scheduler started before controlled app startup.")

        if not schema_is_empty:
            required_tables = {
                "auth_users",
                "audit_logs",
                "category_master_datasets",
                "category_master_entries",
                "department_directory_entries",
                "grievances",
                "intake_draft_confirmations",
                "notifications",
                "schema_migrations",
                "sla_escalations",
                "status_history",
            }
            with database.engine.connect() as connection:
                available_tables = set(
                    inspect(connection).get_table_names(schema="public")
                )
            if not required_tables.issubset(available_tables):
                raise RuntimeError(
                    "Existing API test schema is incomplete; migrations were not run."
                )

        if schema_is_empty:
            _prepare_pre_017_schema(database.engine, migrations)

            async def run_application_startup():
                async with main.lifespan(main.app):
                    if main.sla_scheduler.running:
                        raise RuntimeError("SLA scheduler must remain disabled in API tests.")

            asyncio.run(run_application_startup())

        with database.engine.connect() as connection:
            current_database = connection.execute(
                text("SELECT current_database()")
            ).scalar_one()
            if current_database != _DATABASE_NAME:
                raise RuntimeError("Application startup connected to an unexpected database.")
            records = set(
                connection.execute(
                    text("SELECT version FROM schema_migrations")
                ).scalars()
            )
            required = set(migrations.MIGRATION_VERSIONS) | {
                migrations.AUTHENTICATION_MIGRATION_VERSION,
                migrations.TRACKING_CREDENTIALS_MIGRATION_VERSION,
                migrations.DISTRICT_SCOPING_MIGRATION_VERSION,
                migrations.AUTO_RESOLUTION_MIGRATION_VERSION,
                migrations.AI_INTAKE_ASSESSMENT_MIGRATION_VERSION,
            }
            demo_only = {
                migrations.PHASE_H_DEMO_MIGRATION_VERSION,
                migrations.PHASE_I_B_DEMO_MIGRATION_VERSION,
            }
            if not required.issubset(records):
                raise RuntimeError("Required local migrations were not recorded.")
            if records.intersection(demo_only):
                raise RuntimeError("Demo-only migrations were applied to the API test database.")
            if not schema_is_empty and records - required:
                raise RuntimeError(
                    "The existing test database contains unexpected migration versions."
                )
            for table_name in ("grievances", "intake_draft_confirmations"):
                columns = {
                    column["name"]
                    for column in inspect(connection).get_columns(table_name)
                }
                if "ai_intake_assessment" not in columns:
                    raise RuntimeError(
                        f"Migration 017 did not create the assessment column on {table_name}."
                    )

        if main.sla_scheduler.running:
            raise RuntimeError("SLA scheduler remained active after app startup.")

        yield {
            "database": database,
            "migrations": migrations,
            "main": main,
            "engine": database.engine,
            "session_factory": sessionmaker(
                bind=database.engine,
                autocommit=False,
                autoflush=False,
            ),
        }
        database.engine.dispose()


@asynccontextmanager
async def _no_op_lifespan(_app):
    yield


class _DeterministicIntakeService:
    _model_name = "synthetic-intake-test-double"

    def ensure_session_id(self, requested_session_id: str | None) -> str:
        return requested_session_id or f"INTAKE-{uuid4().hex[:16].upper()}"

    def run(self, request, *, master_entries):
        from intake_agent.schemas import AIIntakeResponse, StructuredComplaintDraft

        category = f"Synthetic {request.message[:80]}"
        draft = StructuredComplaintDraft(
            complaint_text=request.message,
            problem=request.message[:200],
            location="Ward 4",
            tentative_category=category,
            is_sensitive=False,
            complaint_summary=f"Synthetic intake summary: {request.message[:120]}",
            sentiment="NEGATIVE",
            ai_suggested_category=category,
            category_confidence_estimate=0.8,
        )
        return AIIntakeResponse(
            session_id=request.session_id,
            model_used=self._model_name,
            original_complaint=request.message,
            detected_language=request.preferred_language or "English",
            problem=draft.problem,
            location=draft.location,
            suggested_category=draft.tentative_category,
            requires_clarification=False,
            assistant_response="Synthetic intake response; review before confirmation.",
            ready_for_confirmation=True,
            complaint_summary=draft.complaint_summary,
            sentiment=draft.sentiment,
            category_confidence_estimate=draft.category_confidence_estimate,
            structured_draft=draft,
        )


class _DeterministicPolicyWorkflow:
    def __init__(self, workflow) -> None:
        self._workflow = workflow

    def run(self, *args, **kwargs):
        kwargs.setdefault(
            "retrieval_provider",
            lambda **_context: SimpleNamespace(
                history_status="NO_MATCHING_CASES",
                matched_count=0,
            ),
        )
        return self._workflow.run(*args, **kwargs)


@pytest.fixture
def postgres_api(postgres_api_database, monkeypatch):
    from fastapi.testclient import TestClient

    database = postgres_api_database["database"]
    app = postgres_api_database["main"].app
    session_factory = postgres_api_database["session_factory"]
    ai_router = importlib.import_module("ai_router")
    case_memory_config = importlib.import_module("case_memory_agent.config")
    gemini_client = importlib.import_module("intake_agent.gemini_client")
    detector = importlib.import_module("duplicate_detection_agent.detector")
    duplicate_router = importlib.import_module("duplicate_router")

    def override_get_db():
        with session_factory() as db:
            yield db

    def no_duplicate_candidates(db, grievance, models_module):
        grievance.duplicate_detection_status = "NO_DUPLICATE_FOUND"
        return {
            "status": "NO_DUPLICATE_FOUND",
            "candidates": [],
            "time_window_days": 14,
            "candidate_threshold": 0.68,
        }

    previous_lifespan = app.router.lifespan_context
    previous_overrides = app.dependency_overrides.copy()
    app.router.lifespan_context = _no_op_lifespan
    app.dependency_overrides[database.get_db] = override_get_db
    app.dependency_overrides[ai_router.get_intake_service] = (
        lambda: _DeterministicIntakeService()
    )

    import main
    import environment

    policy_workflow_factory = main.get_policy_workflow
    monkeypatch.setattr(
        main,
        "trusted_demo_scenario_key",
        lambda _request: f"API-SYNTHETIC-{uuid4().hex}",
    )
    monkeypatch.setattr(
        main,
        "get_policy_workflow",
        lambda: _DeterministicPolicyWorkflow(policy_workflow_factory()),
    )
    monkeypatch.setattr(environment, "load_dotenv", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(
        case_memory_config,
        "load_dotenv",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(
        gemini_client,
        "load_dotenv",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(
        detector,
        "check_duplicate_candidates",
        no_duplicate_candidates,
    )
    monkeypatch.setattr(
        duplicate_router,
        "check_duplicate_candidates",
        no_duplicate_candidates,
    )
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            yield {
                **postgres_api_database,
                "client": client,
            }
    finally:
        app.router.lifespan_context = previous_lifespan
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)
