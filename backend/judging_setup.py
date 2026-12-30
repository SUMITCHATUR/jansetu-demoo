from __future__ import annotations

import argparse
import getpass
import os
from pathlib import Path
import secrets
import sys

from dotenv import dotenv_values
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import SQLAlchemyError


BACKEND_DIR = Path(__file__).resolve().parent
JUDGING_ENV_PATH = BACKEND_DIR / ".env.judging"
JUDGING_DB_NAME = "jansetu_judging"
JUDGING_DB_ROLE = "jansetu_judging_user"
JUDGING_CHROMA_DIR = BACKEND_DIR / "chroma_data_judging"
JUDGING_EVIDENCE_DIR = BACKEND_DIR / "private_evidence_judging"
JUDGING_COLLECTION_NAME = "historical_grievances_evaluation"

_DEFAULT_NON_SECRET_SETTINGS: dict[str, str] = {
    "JANSETU_EXECUTION_MODE": "JUDGING_MODE",
    "JANSETU_DEMO_MODE": "true",
    "DB_USER": JUDGING_DB_ROLE,
    "DB_HOST": "127.0.0.1",
    "DB_PORT": "5432",
    "DB_NAME": JUDGING_DB_NAME,
    "CHROMA_PERSIST_DIR": "./chroma_data_judging",
    "CHROMA_COLLECTION_NAME": JUDGING_COLLECTION_NAME,
    "EVIDENCE_STORAGE_DIR": "./private_evidence_judging",
    "SLA_SCHEDULER_ENABLED": "false",
    "JUDGING_SLA_DAYS": "3",
    "SLA_DAY_CONVENTION": "calendar_days",
    "AT_RISK_WINDOW_HOURS": "24",
    "SLA_DISPLAY_TIMEZONE": "Asia/Kolkata",
    "GEMINI_MODEL": "gemini-3.5-flash-lite",
    "GEMINI_USE_STREAMING": "true",
    "GEMINI_USE_RESPONSE_SCHEMA": "false",
    "GEMINI_TIMEOUT_SECONDS": "60",
    "GEMINI_MAX_ATTEMPTS": "3",
    "RAG_USE_GEMINI_SUMMARY": "true",
}

_FORBIDDEN_DATABASES = {"dragon_breath", "jansetu_demo"}


def _read_judging_env() -> dict[str, str]:
    if not JUDGING_ENV_PATH.exists():
        return {}
    return {
        key: value
        for key, value in dotenv_values(JUDGING_ENV_PATH, interpolate=False).items()
        if value is not None
    }


def _write_judging_env(values: dict[str, str]) -> None:
    ordered_keys = [
        "JANSETU_EXECUTION_MODE",
        "JANSETU_DEMO_MODE",
        "DB_USER",
        "DB_PASSWORD",
        "DB_HOST",
        "DB_PORT",
        "DB_NAME",
        "AUTH_TOKEN_SECRET",
        "CHROMA_PERSIST_DIR",
        "CHROMA_COLLECTION_NAME",
        "EVIDENCE_STORAGE_DIR",
        "SLA_SCHEDULER_ENABLED",
        "JUDGING_SLA_DAYS",
        "SLA_DAY_CONVENTION",
        "AT_RISK_WINDOW_HOURS",
        "SLA_DISPLAY_TIMEZONE",
        "GEMINI_API_KEY",
        "GEMINI_MODEL",
        "GEMINI_USE_STREAMING",
        "GEMINI_USE_RESPONSE_SCHEMA",
        "GEMINI_TIMEOUT_SECONDS",
        "GEMINI_MAX_ATTEMPTS",
        "RAG_USE_GEMINI_SUMMARY",
    ]
    lines: list[str] = []
    written: set[str] = set()
    for key in ordered_keys:
        if key in values:
            lines.append(f"{key}={values[key]}")
            written.add(key)
    for key, value in values.items():
        if key not in written:
            lines.append(f"{key}={value}")
    JUDGING_ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")


def init_judging_config(*, rotate_auth_secret: bool = False) -> dict[str, bool]:
    """
    Create empty judging directories and initialize backend/.env.judging with
    isolated defaults and locally generated secrets without inheriting .env or
    printing any secret values.
    """
    if JUDGING_CHROMA_DIR.is_symlink() or JUDGING_EVIDENCE_DIR.is_symlink():
        raise RuntimeError("Judging storage paths must not be symlinks.")
    JUDGING_CHROMA_DIR.mkdir(parents=True, exist_ok=True)
    JUDGING_EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)

    current = _read_judging_env()
    if current.get("DB_NAME") in _FORBIDDEN_DATABASES:
        raise RuntimeError("Refusing to modify configuration pointing to a non-judging database.")

    updated = dict(current)
    for key, default_val in _DEFAULT_NON_SECRET_SETTINGS.items():
        if key in {"JANSETU_EXECUTION_MODE", "JANSETU_DEMO_MODE", "DB_NAME", "CHROMA_PERSIST_DIR", "CHROMA_COLLECTION_NAME", "SLA_SCHEDULER_ENABLED"}:
            updated[key] = default_val
        else:
            updated.setdefault(key, default_val)

    generated_auth = False
    if rotate_auth_secret or len(updated.get("AUTH_TOKEN_SECRET", "").strip().encode("utf-8")) < 32:
        updated["AUTH_TOKEN_SECRET"] = secrets.token_urlsafe(48)
        generated_auth = True

    generated_db_password = False
    if not updated.get("DB_PASSWORD", "").strip():
        updated["DB_PASSWORD"] = secrets.token_urlsafe(32)
        generated_db_password = True

    updated.setdefault("GEMINI_API_KEY", "")

    _write_judging_env(updated)
    return {
        "generated_auth_secret": generated_auth,
        "generated_db_password": generated_db_password,
        "gemini_key_present": bool(updated.get("GEMINI_API_KEY", "").strip()),
    }


def _provision_judging_postgres() -> tuple[str, str]:
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise RuntimeError("PostgreSQL judging database provisioning requires an interactive terminal.")

    values = _read_judging_env()
    if values.get("DB_NAME") != JUDGING_DB_NAME:
        raise RuntimeError("backend/.env.judging must target DB_NAME=jansetu_judging.")
    role_name = (values.get("DB_USER") or JUDGING_DB_ROLE).strip()
    role_password = (values.get("DB_PASSWORD") or "").strip()
    if not role_name or not role_password:
        raise RuntimeError("Run --init-config first to generate isolated judging DB credentials.")

    host = (values.get("DB_HOST") or "127.0.0.1").strip()
    port = int(values.get("DB_PORT") or "5432")

    admin_user = input("PostgreSQL admin username (for creating jansetu_judging): ").strip()
    admin_password = getpass.getpass("PostgreSQL admin password: ")
    if not admin_user or not admin_password:
        raise RuntimeError("PostgreSQL admin credentials are required.")

    admin_url = URL.create(
        drivername="postgresql+psycopg",
        username=admin_user,
        password=admin_password,
        host=host,
        port=port,
        database="postgres",
    )
    admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT", pool_pre_ping=True)
    try:
        with admin_engine.connect() as conn:
            role_exists = conn.execute(
                text("SELECT 1 FROM pg_roles WHERE rolname = :role_name"),
                {"role_name": role_name},
            ).first()
            quoted_role = '"' + role_name.replace('"', '""') + '"'
            escaped_pwd = role_password.replace("'", "''")
            if role_exists is None:
                conn.execute(text(f"CREATE ROLE {quoted_role} LOGIN PASSWORD '{escaped_pwd}'"))
                role_status = "created"
            else:
                conn.execute(text(f"ALTER ROLE {quoted_role} WITH LOGIN PASSWORD '{escaped_pwd}'"))
                role_status = "updated_password"

            db_exists = conn.execute(
                text("SELECT 1 FROM pg_database WHERE datname = :db_name"),
                {"db_name": JUDGING_DB_NAME},
            ).first()
            if db_exists is None:
                conn.execute(text(f'CREATE DATABASE "jansetu_judging" OWNER {quoted_role}'))
                db_status = "created"
            else:
                db_status = "already_exists"
    finally:
        admin_engine.dispose()

    # Verify the new isolated role can connect directly to jansetu_judging
    judging_url = URL.create(
        drivername="postgresql+psycopg",
        username=role_name,
        password=role_password,
        host=host,
        port=port,
        database=JUDGING_DB_NAME,
    )
    judging_engine = create_engine(judging_url, pool_pre_ping=True)
    try:
        with judging_engine.connect() as conn:
            resolved = conn.execute(text("SELECT current_database()")).scalar_one()
            if resolved != JUDGING_DB_NAME:
                raise RuntimeError("Resolved PostgreSQL database mismatch.")
    finally:
        judging_engine.dispose()

    return role_status, db_status


def _set_judging_gemini_key() -> None:
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise RuntimeError("Setting GEMINI_API_KEY requires an interactive terminal.")
    values = _read_judging_env()
    if values.get("DB_NAME") != JUDGING_DB_NAME:
        raise RuntimeError("Initialize backend/.env.judging first.")
    key = getpass.getpass("Separate judging GEMINI_API_KEY (input hidden): ").strip()
    if not key:
        raise RuntimeError("GEMINI_API_KEY cannot be empty.")
    values["GEMINI_API_KEY"] = key
    _write_judging_env(values)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Prepare isolated JUDGING_MODE configuration and local resources without inheriting .env."
    )
    parser.add_argument(
        "--init-config",
        action="store_true",
        help="Initialize backend/.env.judging with isolated defaults and locally generated secrets (never printed).",
    )
    parser.add_argument(
        "--rotate-auth-secret",
        action="store_true",
        help="Rotate AUTH_TOKEN_SECRET in backend/.env.judging without printing it.",
    )
    parser.add_argument(
        "--provision-db",
        action="store_true",
        help="Interactively create the isolated PostgreSQL role and jansetu_judging database (no migrations run).",
    )
    parser.add_argument(
        "--set-gemini-key",
        action="store_true",
        help="Interactively store a separate judging GEMINI_API_KEY in backend/.env.judging without printing it.",
    )
    args = parser.parse_args()

    if not (args.init_config or args.rotate_auth_secret or args.provision_db or args.set_gemini_key):
        parser.print_help()
        return 2

    try:
        if os.getenv("DB_NAME", "").strip() in _FORBIDDEN_DATABASES:
            raise RuntimeError("Process DB_NAME points to a non-judging database.")

        if args.init_config or args.rotate_auth_secret:
            status = init_judging_config(rotate_auth_secret=args.rotate_auth_secret)
            print(
                "Judging config initialized: "
                f"env_file={JUDGING_ENV_PATH.name}, "
                f"chroma_dir={JUDGING_CHROMA_DIR.name}, "
                f"generated_auth_secret={status['generated_auth_secret']}, "
                f"generated_db_password={status['generated_db_password']}, "
                f"gemini_key_present={status['gemini_key_present']}"
            )

        if args.provision_db:
            role_status, db_status = _provision_judging_postgres()
            print(
                "PostgreSQL judging target ready: "
                f"database={JUDGING_DB_NAME} ({db_status}), "
                f"role={JUDGING_DB_ROLE} ({role_status}). "
                "No migrations were executed."
            )

        if args.set_gemini_key:
            _set_judging_gemini_key()
            print("Judging GEMINI_API_KEY stored in backend/.env.judging (value hidden).")

        return 0
    except (RuntimeError, ValueError, SQLAlchemyError) as exc:
        print(f"Judging setup failed closed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
