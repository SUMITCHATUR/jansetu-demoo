from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys

import pytest

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_PROJECT_ROOT = _BACKEND_DIR.parent
_AI_AGENTS_DIR = _PROJECT_ROOT / "ai-agents"
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))
if str(_AI_AGENTS_DIR) not in sys.path:
    sys.path.insert(0, str(_AI_AGENTS_DIR))

from environment import load_application_environment, validate_demo_environment  # noqa: E402
from migrations import _validate_demo_database_identity  # noqa: E402
from staff_provisioning import (  # noqa: E402
    provision_staff_account,
    validate_demo_target,
    verify_demo_database_identity,
)


def _write_judging_env(backend_dir: Path, **overrides: str) -> None:
    values = {
        "JANSETU_EXECUTION_MODE": "JUDGING_MODE",
        "JANSETU_DEMO_MODE": "true",
        "DB_USER": "jansetu_judging_user",
        "DB_PASSWORD": "dummy-judging-db-password",
        "DB_HOST": "127.0.0.1",
        "DB_PORT": "5432",
        "DB_NAME": "jansetu_judging",
        "AUTH_TOKEN_SECRET": "dummy-judging-auth-secret-with-32-plus-bytes",
        "CHROMA_PERSIST_DIR": "./chroma_data_judging",
        "CHROMA_COLLECTION_NAME": "historical_grievances_evaluation",
        "SLA_SCHEDULER_ENABLED": "false",
    }
    values.update(overrides)
    (backend_dir / ".env.judging").write_text(
        "".join(f"{key}={value}\n" for key, value in values.items()),
        encoding="utf-8",
    )


def test_judging_environment_loader_discards_regular_env_and_validates_target(tmp_path):
    _write_judging_env(tmp_path)
    (tmp_path / "chroma_data_judging").mkdir()
    environ = {
        "JANSETU_EXECUTION_MODE": "JUDGING_MODE",
        "DB_NAME": "dragon_breath",
        "DB_PASSWORD": "regular-db-password",
        "GEMINI_API_KEY": "regular-gemini-key",
        "CHROMA_PERSIST_DIR": "./chroma_data",
        "AUTH_TOKEN_SECRET": "regular-auth-secret",
    }

    assert load_application_environment(tmp_path, environ) is True
    assert environ["DB_NAME"] == "jansetu_judging"
    assert environ["DB_PASSWORD"] == "dummy-judging-db-password"
    assert "GEMINI_API_KEY" not in environ
    assert environ["CHROMA_PERSIST_DIR"] == "./chroma_data_judging"
    assert environ["CHROMA_COLLECTION_NAME"] == "historical_grievances_evaluation"
    assert validate_demo_environment(tmp_path, environ, engine_database="jansetu_judging") is True


def test_judging_case_memory_config_allows_judging_target_even_with_demo_flag(
    tmp_path, monkeypatch
):
    import case_memory_agent.config as cm_config

    saved_env = dict(os.environ)
    try:
        _write_judging_env(tmp_path)
        monkeypatch.setattr(cm_config, "JUDGING_ENV_PATH", tmp_path / ".env.judging")
        os.environ["JANSETU_EXECUTION_MODE"] = "JUDGING_MODE"
        os.environ["JANSETU_DEMO_MODE"] = "true"
        os.environ["DB_NAME"] = "jansetu_judging"
        os.environ["CHROMA_PERSIST_DIR"] = "./chroma_data_judging"
        os.environ["CHROMA_COLLECTION_NAME"] = "historical_grievances_evaluation"

        config = cm_config.get_case_memory_config()
        assert Path(config.chroma_persist_dir).resolve() == Path(cm_config.JUDGING_CHROMA_DIR).resolve()
        assert config.chroma_collection_name == "historical_grievances_evaluation"
    finally:
        os.environ.clear()
        os.environ.update(saved_env)


def test_judging_gemini_loader_reads_env_judging(tmp_path, monkeypatch):
    from intake_agent import gemini_client

    saved_env = dict(os.environ)
    try:
        fake_root = tmp_path / "repo"
        (fake_root / "backend").mkdir(parents=True)
        (fake_root / "ai-agents" / "intake_agent").mkdir(parents=True)
        _write_judging_env(
            fake_root / "backend",
            GEMINI_API_KEY="judging-only-dummy-key",
            GEMINI_MODEL="gemini-3.5-flash-lite",
        )
        monkeypatch.setattr(
            gemini_client,
            "__file__",
            str(fake_root / "ai-agents" / "intake_agent" / "gemini_client.py"),
        )
        os.environ["JANSETU_EXECUTION_MODE"] = "JUDGING_MODE"
        os.environ["JANSETU_DEMO_MODE"] = "true"
        os.environ.pop("GEMINI_API_KEY", None)

        api_key, model, _timeout = gemini_client.load_gemini_settings()
        assert api_key == "judging-only-dummy-key"
        assert model == "gemini-3.5-flash-lite"
    finally:
        os.environ.clear()
        os.environ.update(saved_env)


def test_judging_migration_identity_guard_requires_jansetu_judging(monkeypatch):
    from types import SimpleNamespace

    class FakeConn:
        def __init__(self, db_name):
            self.db_name = db_name

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, _stmt):
            return SimpleNamespace(scalar_one=lambda: self.db_name)

    class FakeEngine:
        def __init__(self, url_db="jansetu_judging", resolved_db="jansetu_judging"):
            self.url = SimpleNamespace(database=url_db)
            self.dialect = SimpleNamespace(name="postgresql")
            self._resolved = resolved_db

        def connect(self):
            return FakeConn(self._resolved)

    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    monkeypatch.setenv("DB_NAME", "jansetu_judging")

    # Returns False (demo-specific 011/012 migrations are skipped in JUDGING_MODE)
    assert _validate_demo_database_identity(FakeEngine()) is False

    monkeypatch.setenv("DB_NAME", "jansetu_demo")
    with pytest.raises(RuntimeError, match="jansetu_judging"):
        _validate_demo_database_identity(FakeEngine())

    monkeypatch.setenv("DB_NAME", "jansetu_judging")
    with pytest.raises(RuntimeError, match="jansetu_judging"):
        _validate_demo_database_identity(FakeEngine(resolved_db="dragon_breath"))


def test_judging_staff_provisioning_enforces_judging_db_and_district(monkeypatch):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    validate_demo_target(
        demo_mode=True,
        configured_database="jansetu_judging",
        engine_database="jansetu_judging",
        dialect="postgresql",
    )
    with pytest.raises(RuntimeError, match="jansetu_judging"):
        validate_demo_target(
            demo_mode=True,
            configured_database="jansetu_demo",
            engine_database="jansetu_demo",
            dialect="postgresql",
        )
    with pytest.raises(ValueError, match="JANSETU_JUDGING_DISTRICT_ID"):
        provision_staff_account(
            db=None,  # type: ignore[arg-type]
            username="collector.judging",
            password="collector-password-2026",
            role="COLLECTOR",
            actor_username="admin",
            actor_password="admin-password",
            deployment_district_id="",
            district_confirmation="",
        )

    class WrongDbSession:
        @staticmethod
        def execute(_stmt):
            from types import SimpleNamespace

            return SimpleNamespace(scalar_one=lambda: "jansetu_demo")

    with pytest.raises(RuntimeError, match="jansetu_judging"):
        verify_demo_database_identity(
            WrongDbSession(),  # type: ignore[arg-type]
            demo_mode=True,
            configured_database="jansetu_judging",
            engine_database="jansetu_judging",
            dialect="postgresql",
        )


def test_judging_setup_init_never_prints_secrets(tmp_path, monkeypatch, capsys):
    import judging_setup

    monkeypatch.setattr(judging_setup, "BACKEND_DIR", tmp_path)
    monkeypatch.setattr(judging_setup, "JUDGING_ENV_PATH", tmp_path / ".env.judging")
    monkeypatch.setattr(judging_setup, "JUDGING_CHROMA_DIR", tmp_path / "chroma_data_judging")
    monkeypatch.setattr(judging_setup, "JUDGING_EVIDENCE_DIR", tmp_path / "private_evidence_judging")

    result = judging_setup.init_judging_config()
    assert result["generated_auth_secret"] is True
    assert result["generated_db_password"] is True
    assert result["gemini_key_present"] is False

    env_text = (tmp_path / ".env.judging").read_text(encoding="utf-8")
    kv = dict(
        line.split("=", 1)
        for line in env_text.splitlines()
        if "=" in line
    )
    assert len(kv["AUTH_TOKEN_SECRET"].encode("utf-8")) >= 32
    assert len(kv["DB_PASSWORD"]) >= 32
    assert kv["DB_NAME"] == "jansetu_judging"

    stdout = capsys.readouterr().out
    assert kv["AUTH_TOKEN_SECRET"] not in stdout
    assert kv["DB_PASSWORD"] not in stdout


def test_judging_migrate_refuses_non_interactive_and_destructive_flags():
    res_arg = subprocess.run(
        [sys.executable, str(_BACKEND_DIR / "judging_migrate.py"), "--reset"],
        capture_output=True,
        text=True,
    )
    assert res_arg.returncode == 2
    assert "never resets or deletes data" in res_arg.stderr

    res_mode = subprocess.run(
        [sys.executable, str(_BACKEND_DIR / "judging_migrate.py")],
        capture_output=True,
        text=True,
        env={**os.environ, "JANSETU_EXECUTION_MODE": "LOCAL_TEST_MODE"},
    )
    assert res_mode.returncode == 2
    assert "JANSETU_EXECUTION_MODE=JUDGING_MODE" in res_mode.stderr
