from __future__ import annotations

import os
import sys

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

import models
from auth import (
    AuthRole,
    create_auth_user,
    hash_password,
    normalize_username,
)
from database import DEMO_MODE, SessionLocal, engine


DEMO_DATABASE_NAME = "jansetu_demo"
DEMO_OFFICER_PASSWORD_ENV = "DEMO_OFFICER_PASSWORD"


def verify_department_officer_demo_target(db: Session) -> None:
    if os.getenv("JANSETU_DEMO_MODE", "").strip().lower() not in {"1", "true", "yes"}:
        raise RuntimeError("Demo mode must be explicitly enabled.")
    if os.getenv("JANSETU_EXECUTION_MODE", "").strip().upper() != "LOCAL_TEST_MODE":
        raise RuntimeError("Department officer provisioning requires LOCAL_TEST_MODE.")
    if os.getenv("DB_NAME") != DEMO_DATABASE_NAME:
        raise RuntimeError("Provisioning requires DB_NAME=jansetu_demo.")
    if engine.dialect.name != "postgresql":
        raise RuntimeError("Department officer provisioning requires PostgreSQL.")
    if engine.url.database != DEMO_DATABASE_NAME:
        raise RuntimeError("The SQLAlchemy engine must target jansetu_demo.")

    resolved_database = db.execute(text("SELECT current_database()")).scalar_one()
    if resolved_database != DEMO_DATABASE_NAME:
        raise RuntimeError("Resolved database must be jansetu_demo.")


def active_department_entries(db: Session) -> list[tuple[str, str]]:
    rows = (
        db.query(
            models.DepartmentDirectoryEntry.department_id,
            models.DepartmentDirectoryEntry.department,
        )
        .filter(
            models.DepartmentDirectoryEntry.is_active.is_(True),
            models.DepartmentDirectoryEntry.department_id.is_not(None),
        )
        .distinct()
        .order_by(models.DepartmentDirectoryEntry.department_id.asc())
        .all()
    )
    return [
        (str(department_id).strip(), str(department).strip())
        for department_id, department in rows
        if str(department_id).strip() and str(department).strip()
    ]


def provision_department_officers(db: Session, shared_password: str) -> dict[str, str]:
    if len(shared_password) < 12 or len(shared_password) > 1024:
        raise ValueError(
            f"{DEMO_OFFICER_PASSWORD_ENV} must contain 12 to 1024 characters."
        )

    verify_department_officer_demo_target(db)
    db.execute(text("LOCK TABLE auth_users IN SHARE ROW EXCLUSIVE MODE"))

    departments = active_department_entries(db)
    created: list[str] = []
    existing: list[str] = []
    updated: list[str] = []

    for department_id, _department_name in departments:
        if department_id == "D001":
            continue

        username = normalize_username(f"officer_{department_id}")
        account = (
            db.query(models.AuthUser)
            .filter(models.AuthUser.username == username)
            .one_or_none()
        )
        if account is not None:
            if (
                account.role != AuthRole.DEPARTMENT_OFFICER.value
                or account.department_id != department_id
            ):
                raise RuntimeError(
                    f"Existing account {username} has conflicting authentication scope."
                )
            account.password_hash = hash_password(shared_password)
            account.is_active = True
            db.add(account)
            updated.append(username)
            existing.append(username)
            continue

        account = create_auth_user(
            db,
            username=username,
            password=shared_password,
            role=AuthRole.DEPARTMENT_OFFICER,
            department_id=department_id,
        )
        db.add(account)
        created.append(username)

    db.commit()
    return {"created": created, "existing": existing, "updated": updated}


def main() -> int:
    if not DEMO_MODE:
        print("Department officer provisioning requires demo mode.", file=sys.stderr)
        return 2

    shared_password = os.getenv(DEMO_OFFICER_PASSWORD_ENV)
    if not shared_password:
        print(
            f"{DEMO_OFFICER_PASSWORD_ENV} is required; no password was stored.",
            file=sys.stderr,
        )
        return 2

    db = SessionLocal()
    try:
        result = provision_department_officers(db, shared_password)
    except (RuntimeError, ValueError, SQLAlchemyError) as exc:
        db.rollback()
        print(
            f"Department officer provisioning stopped: {type(exc).__name__}.",
            file=sys.stderr,
        )
        return 1
    finally:
        db.close()

    print(
        "Department officer provisioning completed "
        f"(created={len(result['created'])}, existing={len(result['existing'])}, "
        f"updated={len(result['updated'])})."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
