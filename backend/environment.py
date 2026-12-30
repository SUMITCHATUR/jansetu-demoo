from __future__ import annotations

import ipaddress
import os
from pathlib import Path
import sys
from typing import MutableMapping, Sequence

from dotenv import dotenv_values, load_dotenv
from execution_modes import JUDGING_MODE, LOCAL_TEST_MODE, execution_mode


_TRUE_VALUES = {"1", "true", "yes"}
_FALSE_VALUES = {"0", "false", "no"}
_DEMO_ENV_PREFIXES = (
    "ACTION_",
    "AT_RISK_",
    "AUTH_",
    "CHROMA_",
    "DB_",
    "DUPLICATE_",
    "EMBEDDING_",
    "EVIDENCE_",
    "GEMINI_",
    "GOOGLE_",
    "JANSETU_",
    "JUDGING_",
    "LANGFUSE_",
    "RAG_",
    "SLA_",
)
_DEMO_ENV_KEYS = {"DATABASE_URL", "OPENAI_API_KEY"}


def is_demo_mode(environ: MutableMapping[str, str] | None = None) -> bool:
    source = os.environ if environ is None else environ
    return source.get("JANSETU_DEMO_MODE", "").strip().lower() in _TRUE_VALUES


def is_loopback_host(host: str | None) -> bool:
    cleaned = (host or "").strip().strip("[]")
    if not cleaned:
        return False
    if cleaned.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(cleaned.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def _extract_cli_host(argv: Sequence[str] | None = None) -> str | None:
    args = list(sys.argv[1:] if argv is None else argv)
    for idx, token in enumerate(args):
        if token == "--host" and idx + 1 < len(args):
            return args[idx + 1]
        if token.startswith("--host="):
            return token.split("=", 1)[1]
    return None


def is_backend_loopback(
    environ: MutableMapping[str, str] | None = None,
    argv: Sequence[str] | None = None,
) -> bool:
    source = os.environ if environ is None else environ
    cli_host = _extract_cli_host(argv)
    if cli_host is not None and not is_loopback_host(cli_host):
        return False
    for key in ("JANSETU_BACKEND_HOST", "BACKEND_HOST", "UVICORN_HOST", "HOST"):
        value = (source.get(key) or "").strip()
        if value and not is_loopback_host(value):
            return False
    return True


def _is_application_setting(name: str) -> bool:
    return name in _DEMO_ENV_KEYS or name.startswith(_DEMO_ENV_PREFIXES)


def load_application_environment(
    backend_dir: Path | None = None,
    environ: MutableMapping[str, str] | None = None,
) -> bool:
    """Load only the selected app environment; return whether demo mode is active."""
    target = os.environ if environ is None else environ
    backend_path = (
        Path(__file__).resolve().parent if backend_dir is None else Path(backend_dir)
    )

    if execution_mode(target) == JUDGING_MODE:
        demo_env_path = backend_path / ".env.judging"
        if not demo_env_path.is_file():
            raise RuntimeError("Judging mode requires backend/.env.judging.")
        demo_values = {
            key: value
            for key, value in dotenv_values(demo_env_path, interpolate=False).items()
            if value is not None
        }
        for key in list(target):
            if _is_application_setting(key):
                target.pop(key, None)
        target.update(demo_values)
        target["JANSETU_DEMO_MODE"] = "true"
        target["JANSETU_EXECUTION_MODE"] = "JUDGING_MODE"
        validate_demo_environment(backend_path, target)
        return True

    if not is_demo_mode(target):
        if environ is None:
            load_dotenv(backend_path / ".env", override=False)
            if is_demo_mode(target):
                raise RuntimeError(
                    "Select demo mode explicitly in the process before loading backend/.env."
                )
        return False

    mode = execution_mode(target)
    if mode == JUDGING_MODE:
        demo_env_path = backend_path / ".env.judging"
    else:
        demo_env_path = backend_path / ".env.demo"
    supplied_execution_mode = target.get("JANSETU_EXECUTION_MODE")
    preserve_local_test_mode = (
        supplied_execution_mode is not None
        and supplied_execution_mode.strip().upper() == LOCAL_TEST_MODE
    )
    if not demo_env_path.is_file():
        required_name = ".env.judging" if mode == JUDGING_MODE else ".env.demo"
        raise RuntimeError(f"Demo mode requires backend/{required_name}.")

    demo_values = {
        key: value
        for key, value in dotenv_values(demo_env_path, interpolate=False).items()
        if value is not None and key != "JANSETU_EXECUTION_MODE"
    }

    for key in list(target):
        if _is_application_setting(key):
            target.pop(key, None)
    target.update(demo_values)
    if preserve_local_test_mode:
        target["JANSETU_EXECUTION_MODE"] = LOCAL_TEST_MODE
    target["JANSETU_DEMO_MODE"] = "true"

    validate_demo_environment(backend_path, target)
    return True


def validate_demo_environment(
    backend_dir: Path | None = None,
    environ: MutableMapping[str, str] | None = None,
    engine_database: str | None = None,
) -> bool:
    """Fail closed unless demo settings target the isolated demo resources."""
    source = os.environ if environ is None else environ
    backend_path = (
        Path(__file__).resolve().parent if backend_dir is None else Path(backend_dir)
    ).resolve()
    mode = execution_mode(source)
    if mode == JUDGING_MODE:
        required = (
            "DB_USER",
            "DB_PASSWORD",
            "DB_HOST",
            "DB_PORT",
            "DB_NAME",
            "AUTH_TOKEN_SECRET",
            "CHROMA_PERSIST_DIR",
            "CHROMA_COLLECTION_NAME",
            "SLA_SCHEDULER_ENABLED",
        )
        missing = [key for key in required if not source.get(key, "").strip()]
        if missing:
            raise RuntimeError(
                "Judging configuration is missing required settings: " + ", ".join(missing)
            )
        if source.get("DB_NAME") != "jansetu_judging":
            raise RuntimeError("Judging configuration requires DB_NAME=jansetu_judging.")
        if engine_database is not None and engine_database != "jansetu_judging":
            raise RuntimeError("Judging engine must target jansetu_judging.")
        try:
            int(source["DB_PORT"])
        except ValueError as exc:
            raise RuntimeError("Judging DB_PORT must be numeric.") from exc
        if len(source["AUTH_TOKEN_SECRET"].strip().encode("utf-8")) < 32:
            raise RuntimeError("Judging AUTH_TOKEN_SECRET must contain at least 32 UTF-8 bytes.")
        chroma_dir = Path(source["CHROMA_PERSIST_DIR"])
        if not chroma_dir.is_absolute():
            chroma_dir = backend_path / chroma_dir
        expected_chroma = backend_path / "chroma_data_judging"
        if (
            chroma_dir.resolve() != expected_chroma.resolve()
            or expected_chroma.is_symlink()
        ):
            raise RuntimeError(
                "Judging mode requires backend/chroma_data_judging."
            )
        if source["CHROMA_COLLECTION_NAME"] != "historical_grievances_evaluation":
            raise RuntimeError(
                "Judging mode requires historical_grievances_evaluation collection."
            )
        if source["SLA_SCHEDULER_ENABLED"].strip().lower() not in _FALSE_VALUES:
            raise RuntimeError("Judging SLA_SCHEDULER_ENABLED must be explicitly false.")
        return True

    if not is_demo_mode(source):
        return False
    required = (
        "DB_USER",
        "DB_PASSWORD",
        "DB_HOST",
        "DB_PORT",
        "DB_NAME",
        "AUTH_TOKEN_SECRET",
        "CHROMA_PERSIST_DIR",
        "CHROMA_COLLECTION_NAME",
        "SLA_SCHEDULER_ENABLED",
    )
    missing = [key for key in required if not source.get(key, "").strip()]
    if missing:
        raise RuntimeError(
            "Demo configuration is missing required settings: " + ", ".join(missing)
        )

    if source.get("DB_NAME") != "jansetu_demo":
        raise RuntimeError("Demo configuration requires DB_NAME=jansetu_demo.")
    if engine_database is not None and engine_database != "jansetu_demo":
        raise RuntimeError("Demo engine must target jansetu_demo.")

    try:
        int(source["DB_PORT"])
    except ValueError as exc:
        raise RuntimeError("Demo DB_PORT must be numeric.") from exc

    if len(source["AUTH_TOKEN_SECRET"].strip().encode("utf-8")) < 32:
        raise RuntimeError("Demo AUTH_TOKEN_SECRET must contain at least 32 UTF-8 bytes.")

    chroma_dir = Path(source["CHROMA_PERSIST_DIR"])
    if not chroma_dir.is_absolute():
        chroma_dir = backend_path / chroma_dir
    expected_chroma_dir = backend_path / "chroma_data_demo"
    if (
        chroma_dir.resolve() != expected_chroma_dir.resolve()
        or expected_chroma_dir.is_symlink()
    ):
        raise RuntimeError(
            "Demo Chroma storage must be backend/chroma_data_demo."
        )
    if not expected_chroma_dir.is_dir() or not (
        expected_chroma_dir / "chroma.sqlite3"
    ).is_file():
        raise RuntimeError(
            "The pre-existing demo Chroma store is required; it will not be created automatically."
        )
    if source["CHROMA_COLLECTION_NAME"] != "historical_grievances_synthetic":
        raise RuntimeError(
            "Demo Chroma collection must be historical_grievances_synthetic."
        )

    sla_enabled_raw = source["SLA_SCHEDULER_ENABLED"].strip().lower()
    if sla_enabled_raw in _FALSE_VALUES:
        return True
    if sla_enabled_raw not in _TRUE_VALUES:
        raise RuntimeError("SLA_SCHEDULER_ENABLED must be a boolean value in demo mode.")
    if not is_loopback_host(source.get("DB_HOST")) or not is_backend_loopback(source):
        raise RuntimeError(
            "SLA_SCHEDULER_ENABLED=true in demo mode requires loopback DB and backend hosts."
        )

    return True
