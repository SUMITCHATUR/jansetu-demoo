from contextlib import asynccontextmanager
from pathlib import Path
import sys

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

_AI_AGENTS_DIR = _BACKEND_DIR.parent / "ai-agents"
if str(_AI_AGENTS_DIR) not in sys.path:
    sys.path.insert(0, str(_AI_AGENTS_DIR))

import case_memory_agent.config as case_memory_config  # noqa: E402
from database import Base, get_db  # noqa: E402


def confirm_test_submission(client, submission, draft_version=None):
    response = client.post(
        "/grievances/confirm",
        json={
            "submission": submission,
            "draft_version": draft_version,
        },
    )
    assert response.status_code == 200, response.text
    confirmation = response.json()
    confirmed_submission = dict(submission)
    confirmed_submission["intake_session_id"] = confirmation["intake_session_id"]
    return confirmed_submission, {
        "X-Intake-Confirmation": confirmation["confirmation_token"]
    }


def post_confirmed_grievance(client, submission, *, draft_version=None, **request_kwargs):
    confirmed_submission, headers = confirm_test_submission(
        client,
        submission,
        draft_version=draft_version,
    )
    if "json" in request_kwargs:
        request_kwargs["json"] = confirmed_submission
    elif "data" in request_kwargs:
        request_kwargs["data"] = {
            **request_kwargs["data"],
            "intake_session_id": confirmed_submission["intake_session_id"],
        }
    else:
        request_kwargs["json"] = confirmed_submission
    request_kwargs["headers"] = {
        **request_kwargs.get("headers", {}),
        **headers,
    }
    return client.post("/grievances", **request_kwargs)


def authorize_test_admin(client, session_factory):
    from auth import create_access_token
    from models import AuthUser

    def ensure_test_user(db):
        user = db.get(AuthUser, 1)
        if user is None:
            db.add(
                AuthUser(
                    id=1,
                    username="test.admin",
                    password_hash="test-only-unused-hash",
                    role="ADMIN",
                    department_id=None,
                    is_active=True,
                )
            )
            db.commit()
    if callable(session_factory):
        with session_factory() as db:
            ensure_test_user(db)
    else:
        ensure_test_user(session_factory)
    headers = {"Authorization": f"Bearer {create_access_token(1)}"}
    client.headers.update(headers)
    return headers


def get_admin_grievance(client, grievance_id):
    response = client.get(f"/admin/grievances/{grievance_id}")
    assert response.status_code == 200, response.text
    return response.json()


@asynccontextmanager
async def _isolated_test_lifespan(_app):
    yield


@pytest.fixture(autouse=True)
def isolate_case_memory_storage_config(tmp_path, monkeypatch):
    backend_env = tmp_path / ".env.case-memory-test"
    backend_env.write_text(
        f"CHROMA_PERSIST_DIR={tmp_path / 'chroma_store'}\n"
        "CHROMA_COLLECTION_NAME=historical_grievances_test\n",
        encoding="utf-8",
    )
    demo_env = tmp_path / ".env.case-memory-demo-test"
    demo_env.write_text(
        "DB_NAME=jansetu_demo\n"
        f"CHROMA_PERSIST_DIR={case_memory_config.DEMO_CHROMA_DIR}\n"
        "CHROMA_COLLECTION_NAME=historical_grievances_synthetic\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(case_memory_config, "BACKEND_ENV_PATH", backend_env)
    monkeypatch.setattr(case_memory_config, "DEMO_ENV_PATH", demo_env)


@pytest.fixture(autouse=True)
def isolate_main_app_database(tmp_path, monkeypatch):
    from main import app

    monkeypatch.setenv(
        "AUTH_TOKEN_SECRET",
        "test-only-rbac-phase-b-signing-secret-with-enough-bytes",
    )
    test_engine = create_engine(
        f"sqlite:///{tmp_path / 'main_app_test.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=test_engine, checkfirst=True)
    test_session_factory = sessionmaker(
        autocommit=False,
        autoflush=False,
        bind=test_engine,
    )

    def override_get_db():
        with test_session_factory() as db:
            yield db

    previous_lifespan = app.router.lifespan_context
    previous_overrides = app.dependency_overrides.copy()
    app.router.lifespan_context = _isolated_test_lifespan
    app.dependency_overrides[get_db] = override_get_db
    try:
        yield
    finally:
        app.router.lifespan_context = previous_lifespan
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)
        test_engine.dispose()


@pytest.fixture(autouse=True)
def disable_rate_limits_for_tests(monkeypatch):
    """Extension 02: rate limits are disabled for the test suite by default.

    Tests that exercise rate limiting re-enable them explicitly via
    ``JANSETU_RATE_LIMIT_ENABLED=true`` plus ``reset_rate_limiters()``.
    """
    from rate_limit import reset_rate_limiters

    monkeypatch.setenv("JANSETU_RATE_LIMIT_ENABLED", "false")
    reset_rate_limiters()
    yield
    reset_rate_limiters()
