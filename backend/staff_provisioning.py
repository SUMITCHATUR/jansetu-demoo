from __future__ import annotations

import getpass
import os
import sys
import argparse

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

import models
from auth import AuthRole, create_auth_user, normalize_username, verify_password


DEMO_DATABASE_NAME = "jansetu_demo"
JUDGING_DATABASE_NAME = "jansetu_judging"
DEMO_DISTRICT_ENV = "JANSETU_DEMO_DISTRICT_ID"
JUDGING_DISTRICT_ENV = "JANSETU_JUDGING_DISTRICT_ID"


def _expected_target_config() -> tuple[str, str]:
    if os.getenv("JANSETU_EXECUTION_MODE", "").strip().upper() == "JUDGING_MODE":
        return JUDGING_DATABASE_NAME, JUDGING_DISTRICT_ENV
    return DEMO_DATABASE_NAME, DEMO_DISTRICT_ENV


def validate_demo_target(
    *,
    demo_mode: bool,
    configured_database: str | None,
    engine_database: str | None,
    dialect: str,
) -> None:
    expected_db, _ = _expected_target_config()
    if not demo_mode:
        raise RuntimeError("Staff provisioning requires explicitly selected isolated mode.")
    if configured_database != expected_db:
        raise RuntimeError(f"Staff provisioning is restricted to {expected_db}.")
    if engine_database != expected_db:
        raise RuntimeError(
            f"The configured SQLAlchemy engine must target {expected_db}."
        )
    if dialect != "postgresql":
        raise RuntimeError("Staff provisioning requires PostgreSQL.")


def verify_demo_database_identity(
    db: Session,
    *,
    demo_mode: bool,
    configured_database: str | None,
    engine_database: str | None,
    dialect: str,
) -> None:
    expected_db, _ = _expected_target_config()
    validate_demo_target(
        demo_mode=demo_mode,
        configured_database=configured_database,
        engine_database=engine_database,
        dialect=dialect,
    )
    resolved_database = db.execute(text("SELECT current_database()")).scalar_one()
    if resolved_database != expected_db:
        raise RuntimeError(f"Resolved PostgreSQL database must be {expected_db}.")


def _authorized_active_admin(
    db: Session,
    username: str | None,
    password: str | None,
) -> bool:
    if not username or not password:
        return False
    try:
        normalized_username = normalize_username(username)
    except ValueError:
        return False

    administrator = (
        db.query(models.AuthUser)
        .filter(
            models.AuthUser.username == normalized_username,
            models.AuthUser.role == AuthRole.ADMIN.value,
            models.AuthUser.is_active.is_(True),
        )
        .first()
    )
    return bool(
        administrator
        and verify_password(password, administrator.password_hash)
    )


def _validate_collector_scope(
    role: AuthRole,
    deployment_district_id: str | None,
    district_confirmation: str | None,
) -> None:
    if role is not AuthRole.COLLECTOR:
        if district_confirmation is not None:
            raise ValueError("A district confirmation is only valid for a collector.")
        return

    district_id = (deployment_district_id or "").strip()
    _, district_env_name = _expected_target_config()
    if not district_id or district_id.casefold() in {
        "all",
        "*",
        "unknown",
        "tbd",
        "pending",
    }:
        raise ValueError(
            f"Set {district_env_name} to an approved deployment district identifier."
        )
    if district_confirmation != district_id:
        raise ValueError("Collector district confirmation did not match.")


def provision_staff_account(
    db: Session,
    *,
    username: str,
    password: str,
    role: AuthRole | str,
    actor_username: str | None,
    actor_password: str | None,
    department_id: str | None = None,
    deployment_district_id: str | None = None,
    district_confirmation: str | None = None,
) -> models.AuthUser:
    try:
        resolved_role = AuthRole(role)
    except ValueError as exc:
        raise ValueError("Unsupported authentication role.") from exc

    _validate_collector_scope(
        resolved_role,
        deployment_district_id,
        district_confirmation,
    )
    if not _authorized_active_admin(db, actor_username, actor_password):
        raise PermissionError(
            "Provisioning requires valid credentials for an active administrator."
        )

    user = create_auth_user(
        db,
        username=username,
        password=password,
        role=resolved_role,
        department_id=department_id,
        district_id=(
            deployment_district_id.strip()
            if resolved_role is AuthRole.COLLECTOR
            else None
        ),
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def update_existing_collector_district(
    db: Session,
    *,
    username: str,
    district_id: str,
    actor_username: str,
    actor_password: str,
) -> models.AuthUser:
    """Update only an existing active Collector's district association."""
    try:
        if db.new or db.dirty or db.deleted:
            raise RuntimeError(
                "District update requires a session with no pending changes."
            )

        bind = db.get_bind()
        dialect = bind.dialect.name
        if dialect == "postgresql":
            bind_engine = getattr(bind, "engine", bind)
            bind_url = getattr(bind_engine, "url", None)
            engine_database = getattr(bind_url, "database", None)
            demo_mode = os.getenv("JANSETU_DEMO_MODE", "").strip().lower() in {
                "1",
                "true",
                "yes",
            }
            verify_demo_database_identity(
                db,
                demo_mode=demo_mode,
                configured_database=os.getenv("DB_NAME"),
                engine_database=engine_database,
                dialect=dialect,
            )
        elif dialect != "sqlite":
            raise RuntimeError(
                "Collector district updates require PostgreSQL or isolated SQLite."
            )

        if not db.in_transaction():
            db.begin()

        if not _authorized_active_admin(db, actor_username, actor_password):
            raise PermissionError(
                "District updates require valid credentials for an active administrator."
            )

        normalized_district_id = (district_id or "").strip()
        if not normalized_district_id or normalized_district_id.casefold() in {
            "all",
            "*",
            "unknown",
            "tbd",
            "pending",
        }:
            raise ValueError("A valid explicit district ID is required.")

        try:
            normalized_username = normalize_username(username)
        except ValueError as exc:
            raise ValueError("A valid Collector username is required.") from exc

        if dialect == "postgresql":
            db.execute(
                text("LOCK TABLE auth_users IN SHARE ROW EXCLUSIVE MODE")
            )

        query = db.query(models.AuthUser).filter(
            models.AuthUser.username == normalized_username
        )
        if dialect == "postgresql":
            query = query.with_for_update()
        matching_accounts = query.all()
        if not matching_accounts:
            raise LookupError("No account matches the requested username.")
        if len(matching_accounts) != 1:
            raise RuntimeError(
                "Collector district update requires exactly one matching account."
            )

        collector = matching_accounts[0]
        if (
            collector.role != AuthRole.COLLECTOR.value
            or not collector.is_active
        ):
            raise LookupError(
                "Target account must be an existing active Collector."
            )

        if collector.district_id == normalized_district_id:
            db.commit()
            return collector
        if collector.district_id is not None:
            raise ValueError(
                "Collector already has a different district association."
            )

        if dialect == "postgresql":
            trigger_names = db.execute(
                text(
                    """
                    SELECT trigger_row.tgname
                    FROM pg_catalog.pg_trigger AS trigger_row
                    WHERE trigger_row.tgrelid = to_regclass('auth_users')
                      AND NOT trigger_row.tgisinternal
                    """
                )
            ).scalars().all()
        else:
            trigger_names = db.execute(
                text(
                    "SELECT name FROM sqlite_master "
                    "WHERE type = 'trigger' AND tbl_name = 'auth_users'"
                )
            ).scalars().all()
        if trigger_names:
            raise RuntimeError(
                "Cannot guarantee a district-only update while auth_users triggers exist."
            )

        protected_fields = (
            "id",
            "username",
            "password_hash",
            "role",
            "is_active",
            "department_id",
            "created_at",
            "updated_at",
        )
        before = {field: getattr(collector, field) for field in protected_fields}

        result = db.execute(
            text(
                "UPDATE auth_users SET district_id = :district_id "
                "WHERE id = :user_id AND district_id IS NULL "
                "AND role = :role AND is_active IS TRUE"
            ),
            {
                "district_id": normalized_district_id,
                "user_id": collector.id,
                "role": AuthRole.COLLECTOR.value,
            },
        )
        if result.rowcount != 1:
            raise RuntimeError(
                "Collector district update did not affect exactly one account."
            )

        db.refresh(collector)
        after = {field: getattr(collector, field) for field in protected_fields}
        if before != after or collector.district_id != normalized_district_id:
            raise RuntimeError(
                "District update changed an unexpected account field."
            )

        db.commit()
        return collector
    except Exception:
        db.rollback()
        raise


def _prompt_role() -> AuthRole:
    print("Available roles: ADMIN, DEPARTMENT_OFFICER, COLLECTOR")
    try:
        return AuthRole(input("New account role: ").strip().upper())
    except ValueError as exc:
        raise ValueError("Unsupported authentication role.") from exc


def main() -> int:
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print("Staff provisioning requires an interactive terminal.")
        return 2

    parser = argparse.ArgumentParser(
        description="Secure staff provisioning for the isolated demo or judging database."
    )
    parser.add_argument(
        "--update-collector-district",
        action="store_true",
        help="Update only an existing active Collector district_id.",
    )
    parser.add_argument("--collector-username")
    args = parser.parse_args()

    from database import DEMO_MODE, SessionLocal, engine

    try:
        validate_demo_target(
            demo_mode=DEMO_MODE,
            configured_database=os.getenv("DB_NAME"),
            engine_database=engine.url.database,
            dialect=engine.dialect.name,
        )
    except RuntimeError:
        print("Provisioning is restricted to the explicitly configured demo PostgreSQL database.")
        return 2

    database_name = engine.url.database or ""
    print("Interactive staff provisioning for the isolated demo database.")
    if input(f"Type {database_name!r} to confirm the target database: ").strip() != database_name:
        print("Database confirmation did not match; no connection was opened.")
        return 2

    if args.update_collector_district:
        if not args.collector_username:
            print("A Collector username is required.")
            return 2
        district_id = os.getenv(
            "JANSETU_JUDGING_DISTRICT_ID"
            if os.getenv("JANSETU_EXECUTION_MODE", "").strip().upper() == "JUDGING_MODE"
            else "JANSETU_DEMO_DISTRICT_ID",
            "",
        ).strip()
        if not district_id:
            print("An explicit approved district ID is required.")
            return 2
        if input(
            f"Type 'UPDATE {args.collector_username}' to confirm the district update: "
        ).strip() != f"UPDATE {args.collector_username}":
            print("Update confirmation did not match; no account was changed.")
            return 2
        actor_username = input("Authorizing administrator username: ").strip()
        actor_password = getpass.getpass("Authorizing administrator password: ")
        db = SessionLocal()
        try:
            verify_demo_database_identity(
                db,
                demo_mode=DEMO_MODE,
                configured_database=os.getenv("DB_NAME"),
                engine_database=engine.url.database,
                dialect=engine.dialect.name,
            )
            updated = update_existing_collector_district(
                db,
                username=args.collector_username,
                district_id=district_id,
                actor_username=actor_username,
                actor_password=actor_password,
            )
            updated_username = updated.username
            updated_district_id = updated.district_id
        except (PermissionError, LookupError, RuntimeError, ValueError, SQLAlchemyError) as exc:
            db.rollback()
            print(f"Collector district update failed ({type(exc).__name__}); no account fields changed.")
            return 1
        finally:
            db.close()
        print(
            "Collector district update completed "
            f"(username={updated_username}; district_id={updated_district_id})."
        )
        return 0

    try:
        role = _prompt_role()
    except ValueError as exc:
        print(str(exc))
        return 2

    department_id = None
    if role is AuthRole.DEPARTMENT_OFFICER:
        department_id = input("Active department ID: ").strip()

    deployment_district_id = None
    district_confirmation = None
    if role is AuthRole.COLLECTOR:
        _, district_env_name = _expected_target_config()
        deployment_district_id = os.getenv(district_env_name, "").strip()
        if not deployment_district_id:
            print(f"{district_env_name} must be configured from an approved district source.")
            return 2
        district_confirmation = input(
            f"Type the configured deployment district ID {deployment_district_id!r}: "
        ).strip()

    if role is AuthRole.ADMIN:
        if input("Type CREATE ADMIN to confirm the privilege grant: ").strip() != "CREATE ADMIN":
            print("Administrator confirmation did not match; no connection was opened.")
            return 2

    actor_username = input("Authorizing administrator username: ").strip()
    actor_password = getpass.getpass("Authorizing administrator password: ")
    username = input("New account username: ").strip()
    password = getpass.getpass("New account password (12+ characters): ")
    repeated_password = getpass.getpass("Repeat new account password: ")
    if password != repeated_password:
        print("Passwords did not match; no connection was opened.")
        return 2

    db = SessionLocal()
    try:
        verify_demo_database_identity(
            db,
            demo_mode=DEMO_MODE,
            configured_database=os.getenv("DB_NAME"),
            engine_database=engine.url.database,
            dialect=engine.dialect.name,
        )
        db.execute(text("LOCK TABLE auth_users IN EXCLUSIVE MODE"))
        provision_staff_account(
            db,
            username=username,
            password=password,
            role=role,
            actor_username=actor_username,
            actor_password=actor_password,
            department_id=department_id,
            deployment_district_id=deployment_district_id,
            district_confirmation=district_confirmation,
        )
    except (PermissionError, RuntimeError, ValueError, SQLAlchemyError) as exc:
        db.rollback()
        print(f"Provisioning failed ({type(exc).__name__}); credentials were not displayed.")
        return 1
    finally:
        db.close()

    print("Staff account provisioned.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
