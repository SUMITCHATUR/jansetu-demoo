from __future__ import annotations

import os
from pathlib import Path
import sys

from sqlalchemy import inspect, text
from sqlalchemy.exc import SQLAlchemyError


BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(PROJECT_ROOT / "ai-agents") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "ai-agents"))

from execution_modes import JUDGING_DB_NAME, JUDGING_MODE  # noqa: E402


def _inspect_migration_state(target_engine) -> dict[str, object]:
    inspector = inspect(target_engine)
    existing_tables = sorted(inspector.get_table_names())
    recorded_versions: list[str] = []
    if "schema_migrations" in existing_tables:
        with target_engine.connect() as conn:
            rows = conn.execute(
                text("SELECT version FROM schema_migrations ORDER BY version ASC")
            ).fetchall()
            recorded_versions = [str(row[0]) for row in rows]
    return {
        "existing_tables": existing_tables,
        "recorded_versions": recorded_versions,
    }


def main() -> int:
    # Refuse any destructive CLI flags or arguments.
    if len(sys.argv) > 1:
        print(
            "This controlled migration command accepts no arguments and never resets or deletes data.",
            file=sys.stderr,
        )
        return 2

    if os.getenv("JANSETU_EXECUTION_MODE", "").strip().upper() != JUDGING_MODE:
        print(
            "Refusing migration: set JANSETU_EXECUTION_MODE=JUDGING_MODE explicitly before running.",
            file=sys.stderr,
        )
        return 2

    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print(
            "Controlled judging migration requires an interactive terminal for typed confirmation.",
            file=sys.stderr,
        )
        return 2

    try:
        from database import engine
        from environment import validate_demo_environment
        from migrations import (
            AUTHENTICATION_MIGRATION_VERSION,
            DISTRICT_SCOPING_MIGRATION_VERSION,
            MIGRATION_VERSIONS,
            TRACKING_CREDENTIALS_MIGRATION_VERSION,
            run_additive_migrations,
        )

        validate_demo_environment(engine_database=engine.url.database)
        if os.getenv("DB_NAME") != JUDGING_DB_NAME or engine.url.database != JUDGING_DB_NAME:
            raise RuntimeError("Target database must be jansetu_judging.")
        if engine.dialect.name != "postgresql":
            raise RuntimeError("Judging migrations require PostgreSQL.")

        with engine.connect() as conn:
            resolved_database = conn.execute(text("SELECT current_database()")).scalar_one()
        if resolved_database != JUDGING_DB_NAME:
            raise RuntimeError(
                f"Resolved PostgreSQL database '{resolved_database}' is not jansetu_judging."
            )

        state = _inspect_migration_state(engine)
        expected_versions = [
            *MIGRATION_VERSIONS,
            AUTHENTICATION_MIGRATION_VERSION,
            TRACKING_CREDENTIALS_MIGRATION_VERSION,
            DISTRICT_SCOPING_MIGRATION_VERSION,
        ]
        pending_versions = [
            version
            for version in expected_versions
            if version not in state["recorded_versions"]
        ]

        print("Controlled Judging Database Migration Plan")
        print(f"  Verified PostgreSQL database : {resolved_database}")
        print(f"  Existing tables              : {len(state['existing_tables'])}")
        print(f"  Recorded migrations          : {len(state['recorded_versions'])}")
        print(f"  Pending judging migrations   : {', '.join(pending_versions) if pending_versions else 'none'}")
        print("  Policy                       : additive-only (no DROP, TRUNCATE, DELETE, or reset)")

        db_confirm = input(f"Type {JUDGING_DB_NAME!r} to confirm target database: ").strip()
        if db_confirm != JUDGING_DB_NAME:
            print("Database confirmation did not match; migration aborted without changes.")
            return 2

        approval_confirm = input(
            "Type 'APPLY JUDGING MIGRATIONS' to confirm additive migration execution: "
        ).strip()
        if approval_confirm != "APPLY JUDGING MIGRATIONS":
            print("Approval confirmation did not match; migration aborted without changes.")
            return 2

        applied = run_additive_migrations(engine)
        after = _inspect_migration_state(engine)
        print("Migration completed successfully.")
        print(f"  Applied changes    : {applied or 'already up to date'}")
        print(f"  Recorded versions  : {len(after['recorded_versions'])}")
        for version in after["recorded_versions"]:
            print(f"    - {version}")
        return 0
    except (RuntimeError, ValueError, SQLAlchemyError) as exc:
        print(f"Controlled judging migration failed closed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
