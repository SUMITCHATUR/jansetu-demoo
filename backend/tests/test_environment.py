import os
from pathlib import Path

import pytest

from environment import load_application_environment, validate_demo_environment


def _write_demo_env(backend_dir: Path, **overrides: str) -> None:
    values = {
        "DB_USER": "demo-test-user",
        "DB_PASSWORD": "dummy-demo-db-password",
        "DB_HOST": "127.0.0.1",
        "DB_PORT": "5432",
        "DB_NAME": "jansetu_demo",
        "AUTH_TOKEN_SECRET": "dummy-demo-auth-secret-that-is-long-enough",
        "CHROMA_PERSIST_DIR": "./chroma_data_demo",
        "CHROMA_COLLECTION_NAME": "historical_grievances_synthetic",
        "SLA_SCHEDULER_ENABLED": "false",
    }
    values.update(overrides)
    (backend_dir / ".env.demo").write_text(
        "".join(f"{key}={value}\n" for key, value in values.items()),
        encoding="utf-8",
    )
    chroma_dir = backend_dir / "chroma_data_demo"
    chroma_dir.mkdir(exist_ok=True)
    (chroma_dir / "chroma.sqlite3").touch()


def test_demo_loader_discards_inherited_regular_service_settings(tmp_path):
    _write_demo_env(tmp_path)
    environ = {
        "JANSETU_DEMO_MODE": "true",
        "DB_NAME": "dragon_breath",
        "DB_PASSWORD": "dummy-regular-db-password",
        "GEMINI_API_KEY": "dummy-regular-gemini-key",
        "LANGFUSE_SECRET_KEY": "dummy-regular-observability-key",
        "CHROMA_PERSIST_DIR": "./chroma_data",
        "AUTH_TOKEN_SECRET": "dummy-regular-auth-secret",
    }

    assert load_application_environment(tmp_path, environ) is True
    assert environ["DB_NAME"] == "jansetu_demo"
    assert environ["DB_PASSWORD"] == "dummy-demo-db-password"
    assert environ["AUTH_TOKEN_SECRET"] == "dummy-demo-auth-secret-that-is-long-enough"
    assert "GEMINI_API_KEY" not in environ
    assert "LANGFUSE_SECRET_KEY" not in environ
    assert environ["CHROMA_PERSIST_DIR"] == "./chroma_data_demo"
    assert environ["JANSETU_DEMO_MODE"] == "true"
    assert "JANSETU_EXECUTION_MODE" not in environ


def test_demo_loader_preserves_explicit_local_mode_over_demo_file_value(tmp_path):
    _write_demo_env(tmp_path, JANSETU_EXECUTION_MODE="JUDGING_MODE")
    environ = {
        "JANSETU_DEMO_MODE": "true",
        "JANSETU_EXECUTION_MODE": " local_test_mode ",
    }

    assert load_application_environment(tmp_path, environ) is True
    assert environ["JANSETU_EXECUTION_MODE"] == "LOCAL_TEST_MODE"
    assert environ["JANSETU_DEMO_MODE"] == "true"
    assert environ["DB_NAME"] == "jansetu_demo"


def test_demo_loader_does_not_promote_demo_file_mode_when_mode_was_unset(tmp_path):
    _write_demo_env(tmp_path, JANSETU_EXECUTION_MODE="LOCAL_TEST_MODE")
    environ = {"JANSETU_DEMO_MODE": "true"}

    assert load_application_environment(tmp_path, environ) is True
    assert "JANSETU_EXECUTION_MODE" not in environ
    assert environ["JANSETU_DEMO_MODE"] == "true"


def test_demo_loader_rejects_unsupported_explicit_execution_mode(tmp_path):
    _write_demo_env(tmp_path)
    environ = {
        "JANSETU_DEMO_MODE": "true",
        "JANSETU_EXECUTION_MODE": "UNSUPPORTED_MODE",
    }

    with pytest.raises(RuntimeError, match="JANSETU_EXECUTION_MODE must be"):
        load_application_environment(tmp_path, environ)


def test_demo_loader_requires_demo_mode_to_be_selected_explicitly(tmp_path):
    _write_demo_env(tmp_path, DB_NAME="dragon_breath")
    (tmp_path / ".env").write_text("DB_NAME=regular_db\n", encoding="utf-8")
    environ = {"DB_NAME": "inherited_db"}

    assert load_application_environment(tmp_path, environ) is False
    assert environ["DB_NAME"] == "inherited_db"
    assert "JANSETU_DEMO_MODE" not in environ


def test_regular_env_cannot_implicitly_select_demo_mode(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text(
        "JANSETU_DEMO_MODE=true\nDB_NAME=jansetu_demo\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("JANSETU_DEMO_MODE", raising=False)

    saved_env = dict(os.environ)
    try:
        with pytest.raises(RuntimeError, match="Select demo mode explicitly"):
            load_application_environment(tmp_path)
    finally:
        # load_dotenv writes into os.environ directly, bypassing monkeypatch;
        # restore so JANSETU_DEMO_MODE cannot leak into later tests.
        os.environ.clear()
        os.environ.update(saved_env)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"DB_NAME": "dragon_breath"}, "DB_NAME=jansetu_demo"),
        ({"AUTH_TOKEN_SECRET": "short-dummy"}, "at least 32 UTF-8 bytes"),
        ({"SLA_SCHEDULER_ENABLED": "true", "DB_HOST": "10.0.0.5"}, "loopback DB and backend hosts"),
        ({"CHROMA_PERSIST_DIR": "./chroma_data"}, "backend/chroma_data_demo"),
    ],
)
def test_demo_loader_rejects_unsafe_demo_configuration(tmp_path, overrides, message):
    _write_demo_env(tmp_path, **overrides)
    environ = {"JANSETU_DEMO_MODE": "true"}

    with pytest.raises(RuntimeError, match=message):
        load_application_environment(tmp_path, environ)


def test_demo_loader_allows_loopback_demo_scheduler_and_blocks_non_loopback_backend(tmp_path):
    _write_demo_env(
        tmp_path,
        DB_HOST="127.0.0.1",
        SLA_SCHEDULER_ENABLED="true",
        SLA_CHECK_INTERVAL_MINUTES="1",
    )
    environ = {
        "JANSETU_DEMO_MODE": "true",
        "JANSETU_EXECUTION_MODE": "LOCAL_TEST_MODE",
    }
    assert load_application_environment(tmp_path, environ) is True
    assert environ["SLA_SCHEDULER_ENABLED"] == "true"
    assert environ["SLA_CHECK_INTERVAL_MINUTES"] == "1"

    non_loopback_environ = {
        "JANSETU_DEMO_MODE": "true",
        "JANSETU_EXECUTION_MODE": "LOCAL_TEST_MODE",
        "BACKEND_HOST": "0.0.0.0",
    }
    with pytest.raises(RuntimeError, match="loopback DB and backend hosts"):
        load_application_environment(tmp_path, non_loopback_environ)


def test_demo_runtime_rejects_engine_database_mismatch(tmp_path):
    _write_demo_env(tmp_path)
    environ = {"JANSETU_DEMO_MODE": "true"}
    load_application_environment(tmp_path, environ)

    with pytest.raises(RuntimeError, match="engine must target jansetu_demo"):
        validate_demo_environment(tmp_path, environ, engine_database="dragon_breath")


def test_demo_loader_requires_an_existing_chroma_store(tmp_path):
    _write_demo_env(tmp_path)
    (tmp_path / "chroma_data_demo" / "chroma.sqlite3").unlink()
    environ = {"JANSETU_DEMO_MODE": "true"}

    with pytest.raises(RuntimeError, match="pre-existing demo Chroma store"):
        load_application_environment(tmp_path, environ)


def test_demo_loader_does_not_echo_secret_when_required_setting_is_missing(tmp_path):
    _write_demo_env(tmp_path)
    demo_file = tmp_path / ".env.demo"
    demo_file.write_text(
        demo_file.read_text(encoding="utf-8").replace(
            "AUTH_TOKEN_SECRET=dummy-demo-auth-secret-that-is-long-enough\n", ""
        ),
        encoding="utf-8",
    )
    environ = {
        "JANSETU_DEMO_MODE": "true",
        "AUTH_TOKEN_SECRET": "dummy-inherited-secret-that-must-not-leak",
    }

    with pytest.raises(RuntimeError) as error:
        load_application_environment(tmp_path, environ)
    assert "AUTH_TOKEN_SECRET" in str(error.value)
    assert "dummy-inherited-secret-that-must-not-leak" not in str(error.value)
