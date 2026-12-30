from __future__ import annotations

import os
import sys
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL


BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BACKEND_DIR.parent
LIVE_ENV = BACKEND_DIR / ".env"
DEMO_ENV = BACKEND_DIR / ".env.demo"
DEMO_DB_NAME = "jansetu_demo"
DEMO_CHROMA_DIR = "./chroma_data_demo"


def _load_demo_environment() -> dict[str, str]:
    if DEMO_ENV.exists():
        values = {
            key: str(value)
            for key, value in dotenv_values(DEMO_ENV).items()
            if value is not None
        }
    else:
        if not LIVE_ENV.exists():
            raise RuntimeError("backend/.env is missing; demo setup cannot reuse local PostgreSQL credentials.")

        live = {
            key: str(value)
            for key, value in dotenv_values(LIVE_ENV).items()
            if value is not None
        }
        required = ("DB_USER", "DB_PASSWORD", "DB_HOST", "DB_PORT")
        missing = [key for key in required if not live.get(key)]
        if missing:
            raise RuntimeError("backend/.env lacks required local PostgreSQL connection settings.")

        values = {
            "DB_USER": live["DB_USER"],
            "DB_PASSWORD": live["DB_PASSWORD"],
            "DB_HOST": live["DB_HOST"],
            "DB_PORT": live["DB_PORT"],
            "DB_NAME": DEMO_DB_NAME,
            "CHROMA_PERSIST_DIR": DEMO_CHROMA_DIR,
            "RAG_USE_GEMINI_SUMMARY": "false",
            "SLA_SCHEDULER_ENABLED": "false",
        }
        DEMO_ENV.write_text(
            "".join(f"{key}={value}\n" for key, value in values.items()),
            encoding="utf-8",
        )

    if values.get("DB_NAME") != DEMO_DB_NAME:
        raise RuntimeError(
            "Demo environment guard rejected a non-demo DB_NAME."
        )
    if not values.get("DB_USER") or not values.get("DB_PASSWORD"):
        raise RuntimeError("Demo environment lacks local PostgreSQL credentials.")

    for key, value in values.items():
        os.environ[key] = value
    os.environ["JANSETU_DEMO_MODE"] = "true"
    return values


def _server_url(values: dict[str, str]) -> str:
    url = URL.create(
        drivername="postgresql+psycopg",
        username=values["DB_USER"],
        password=values["DB_PASSWORD"],
        host=values["DB_HOST"],
        port=int(values["DB_PORT"]),
        database="postgres",
    )
    return url.render_as_string(hide_password=True)


def _create_admin_engine(values: dict[str, str]):
    url = URL.create(
        drivername="postgresql+psycopg",
        username=values["DB_USER"],
        password=values["DB_PASSWORD"],
        host=values["DB_HOST"],
        port=int(values["DB_PORT"]),
        database="postgres",
    )
    return create_engine(url, isolation_level="AUTOCOMMIT", pool_pre_ping=True)


def _create_demo_database(values: dict[str, str]) -> str:
    admin_engine = _create_admin_engine(values)
    with admin_engine.connect() as conn:
        exists = conn.execute(
            text("SELECT 1 FROM pg_database WHERE datname = :name"),
            {"name": DEMO_DB_NAME},
        ).first()
        if exists:
            admin_engine.dispose()
            return "already_exists"

        conn.execute(text('CREATE DATABASE "jansetu_demo"'))
        admin_engine.dispose()
        return "created"


def _demo_engine(values: dict[str, str]):
    url = URL.create(
        drivername="postgresql+psycopg",
        username=values["DB_USER"],
        password=values["DB_PASSWORD"],
        host=values["DB_HOST"],
        port=int(values["DB_PORT"]),
        database=DEMO_DB_NAME,
    )
    return create_engine(url, pool_pre_ping=True)


def main() -> int:
    try:
        if os.getenv("JANSETU_EXECUTION_MODE", "").strip().upper() == "JUDGING_MODE":
            raise RuntimeError(
                "Judging mode prohibits demo database setup and synthetic dataset preparation."
            )
        values = _load_demo_environment()

        chroma_dir = (BACKEND_DIR / "chroma_data_demo")
        chroma_dir.mkdir(parents=True, exist_ok=True)

        create_result = _create_demo_database(values)

        demo_engine = _demo_engine(values)
        with demo_engine.connect() as conn:
            resolved_database = conn.execute(text("SELECT current_database()")).scalar_one()
            if resolved_database != DEMO_DB_NAME:
                raise RuntimeError("Resolved demo database did not match jansetu_demo.")

        sys.path.insert(0, str(BACKEND_DIR))
        sys.path.insert(0, str(PROJECT_ROOT / "ai-agents"))
        import models
        from migrations import run_additive_migrations

        applied = run_additive_migrations(demo_engine)
        demo_engine.dispose()

        print(f"Database result: {create_result}")
        print("Migration target: jansetu_demo")
        print(f"Migration result: {'applied ' + str(len(applied)) + ' change(s)' if applied else 'already up to date'}")
        print("ChromaDB demo directory prepared; no collection was created or modified")
        return 0
    except Exception as exc:
        print(f"Demo database setup failed closed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
