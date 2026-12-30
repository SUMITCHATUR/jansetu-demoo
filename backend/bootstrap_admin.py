from __future__ import annotations

import getpass
import os
import sys

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

import models
from auth import create_auth_user
from database import SessionLocal, engine


def bootstrap_first_admin(db: Session, username: str, password: str) -> None:
    if engine.dialect.name != "postgresql":
        raise RuntimeError("Administrator bootstrap requires PostgreSQL.")
    configured_database = os.getenv("DB_NAME")
    if configured_database != engine.url.database:
        raise RuntimeError("Configured database identity does not match the engine.")
    resolved_database = db.execute(text("SELECT current_database()")).scalar_one()
    if resolved_database != configured_database:
        raise RuntimeError("Resolved database identity does not match configuration.")
    db.execute(text("LOCK TABLE auth_users IN EXCLUSIVE MODE"))

    existing_admin = (
        db.query(models.AuthUser.id)
        .filter(models.AuthUser.role == "ADMIN")
        .first()
    )
    if existing_admin is not None:
        raise RuntimeError("An administrator already exists; bootstrap is disabled.")

    user = create_auth_user(
        db,
        username=username,
        password=password,
        role="ADMIN",
    )
    db.add(user)
    db.commit()


def main() -> int:
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print("Administrator bootstrap requires an interactive terminal.")
        return 2

    database_name = engine.url.database or ""
    if not database_name or os.getenv("DB_NAME") != database_name:
        print("The configured database has no identifiable database name.")
        return 2

    print("First-administrator bootstrap for the configured database.")
    if input(f"Type {database_name!r} to confirm the target database: ").strip() != database_name:
        print("Database confirmation did not match; no account was created.")
        return 2

    username = input("Administrator username: ").strip()
    password = getpass.getpass("Administrator password (12+ characters): ")
    repeated_password = getpass.getpass("Repeat administrator password: ")
    if password != repeated_password:
        print("Passwords did not match; no account was created.")
        return 2

    db = SessionLocal()
    try:
        bootstrap_first_admin(db, username, password)
    except (RuntimeError, ValueError, SQLAlchemyError) as exc:
        db.rollback()
        print(f"Administrator bootstrap failed: {type(exc).__name__}.")
        return 1
    finally:
        db.close()

    print("First administrator created.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
