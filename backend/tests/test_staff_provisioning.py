import io
import sys
from datetime import datetime

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from auth import AuthRole, create_auth_user, hash_password, verify_password
import database
from database import Base
from models import AuthUser, DepartmentDirectoryEntry
import staff_provisioning as provisioning_module
from staff_provisioning import (
    provision_staff_account,
    update_existing_collector_district,
    validate_demo_target,
    verify_demo_database_identity,
)


@pytest.fixture
def staff_db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'staff_provisioning.db'}")
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    with session_factory() as session:
        yield session
    engine.dispose()


def _seed_admin(db):
    admin = create_auth_user(
        db,
        username="system.admin",
        password="test-admin-password-2026",
        role=AuthRole.ADMIN,
    )
    db.add(admin)
    db.commit()
    return admin


def _seed_department(db, *, department_id="dept-1", is_active=True):
    db.add(
        DepartmentDirectoryEntry(
            officer_id=f"officer-{department_id}",
            officer_name="Temporary Test Officer",
            department_id=department_id,
            department="Temporary Test Department",
            is_active=is_active,
        )
    )
    db.commit()


def _admin_authorization():
    return {
        "actor_username": "SYSTEM.ADMIN",
        "actor_password": "test-admin-password-2026",
    }


def test_provisioned_admin_uses_argon2id_and_requires_admin_authorization(staff_db):
    _seed_admin(staff_db)

    created = provision_staff_account(
        staff_db,
        username="regional.admin",
        password="new-admin-password-2026",
        role="ADMIN",
        **_admin_authorization(),
    )

    assert created.role == AuthRole.ADMIN.value
    assert created.department_id is None
    assert created.password_hash.startswith("$argon2id$")
    assert verify_password("new-admin-password-2026", created.password_hash)
    assert not verify_password("test-admin-password-2026", created.password_hash)

    with pytest.raises(PermissionError, match="active administrator"):
        provision_staff_account(
            staff_db,
            username="unauthorized.admin",
            password="another-admin-password-2026",
            role=AuthRole.ADMIN,
            actor_username="system.admin",
            actor_password="wrong-admin-password",
        )


def test_officer_must_have_active_department_association(staff_db):
    _seed_admin(staff_db)
    _seed_department(staff_db)

    with pytest.raises(ValueError, match="require a department"):
        provision_staff_account(
            staff_db,
            username="officer.none",
            password="officer-password-2026",
            role=AuthRole.DEPARTMENT_OFFICER,
            department_id=None,
            **_admin_authorization(),
        )
    with pytest.raises(ValueError, match="active department"):
        provision_staff_account(
            staff_db,
            username="officer.missing",
            password="officer-password-2026",
            role=AuthRole.DEPARTMENT_OFFICER,
            department_id="unknown-dept",
            **_admin_authorization(),
        )

    officer = provision_staff_account(
        staff_db,
        username="officer.valid",
        password="officer-password-2026",
        role=AuthRole.DEPARTMENT_OFFICER,
        department_id="dept-1",
        **_admin_authorization(),
    )
    assert officer.department_id == "dept-1"


def test_collector_requires_explicit_single_deployment_district_confirmation(staff_db):
    _seed_admin(staff_db)

    with pytest.raises(ValueError, match="approved deployment district"):
        provision_staff_account(
            staff_db,
            username="collector.no-scope",
            password="collector-password-2026",
            role=AuthRole.COLLECTOR,
            deployment_district_id=None,
            district_confirmation=None,
            **_admin_authorization(),
        )
    with pytest.raises(ValueError, match="confirmation did not match"):
        provision_staff_account(
            staff_db,
            username="collector.wrong-scope",
            password="collector-password-2026",
            role=AuthRole.COLLECTOR,
            deployment_district_id="district-approved-1",
            district_confirmation="different-district",
            **_admin_authorization(),
        )
    with pytest.raises(ValueError, match="cannot have a department"):
        provision_staff_account(
            staff_db,
            username="collector.department",
            password="collector-password-2026",
            role=AuthRole.COLLECTOR,
            department_id="dept-1",
            deployment_district_id="district-approved-1",
            district_confirmation="district-approved-1",
            **_admin_authorization(),
        )

    collector = provision_staff_account(
        staff_db,
        username="collector.valid",
        password="collector-password-2026",
        role=AuthRole.COLLECTOR,
        deployment_district_id="district-approved-1",
        district_confirmation="district-approved-1",
        **_admin_authorization(),
    )
    assert collector.role == AuthRole.COLLECTOR.value
    assert collector.department_id is None


def test_staff_provisioning_requires_an_existing_active_admin(staff_db):
    with pytest.raises(PermissionError, match="active administrator"):
        provision_staff_account(
            staff_db,
            username="officer.first",
            password="officer-password-2026",
            role=AuthRole.DEPARTMENT_OFFICER,
            department_id="dept-1",
            **_admin_authorization(),
        )
    assert staff_db.query(AuthUser).count() == 0


@pytest.mark.parametrize(
    ("role", "department_id"),
    [
        ("UNSUPPORTED_ROLE", None),
        (AuthRole.DEPARTMENT_OFFICER.value, None),
        (AuthRole.COLLECTOR.value, "dept-1"),
    ],
)
def test_auth_user_database_constraints_reject_invalid_role_scope(
    staff_db, role, department_id
):
    staff_db.add(
        AuthUser(
            username="invalid.account",
            password_hash="test-only-not-a-real-password",
            role=role,
            department_id=department_id,
            district_id=(
                "EVAL-DISTRICT-NANDED"
                if role == AuthRole.COLLECTOR.value
                else None
            ),
            is_active=True,
        )
    )
    with pytest.raises(IntegrityError):
        staff_db.commit()
    staff_db.rollback()


@pytest.mark.parametrize(
    ("demo_mode", "configured", "engine_database", "dialect"),
    [
        (False, "jansetu_demo", "jansetu_demo", "postgresql"),
        (True, "dragon_breath", "dragon_breath", "postgresql"),
        (True, "jansetu_demo", "dragon_breath", "postgresql"),
        (True, "jansetu_demo", "jansetu_demo", "sqlite"),
    ],
)
def test_demo_target_guards_reject_non_demo_targets(
    demo_mode, configured, engine_database, dialect
):
    with pytest.raises(RuntimeError):
        validate_demo_target(
            demo_mode=demo_mode,
            configured_database=configured,
            engine_database=engine_database,
            dialect=dialect,
        )


def test_current_database_mismatch_is_rejected_before_provisioning(staff_db):
    class WrongDatabaseResult:
        @staticmethod
        def scalar_one():
            return "dragon_breath"

    class ReadOnlyIdentitySession:
        @staticmethod
        def execute(_statement):
            return WrongDatabaseResult()

    with pytest.raises(RuntimeError, match="Resolved PostgreSQL database"):
        verify_demo_database_identity(
            ReadOnlyIdentitySession(),
            demo_mode=True,
            configured_database="jansetu_demo",
            engine_database="jansetu_demo",
            dialect="postgresql",
        )
    assert staff_db.query(AuthUser).count() == 0


@pytest.fixture
def district_update_db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'district_update.db'}")
    with engine.begin() as connection:
        connection.execute(
            text(
                """
                CREATE TABLE auth_users (
                    id INTEGER PRIMARY KEY,
                    username VARCHAR(100) NOT NULL,
                    password_hash VARCHAR(255) NOT NULL,
                    role VARCHAR(32) NOT NULL,
                    department_id VARCHAR(50),
                    district_id VARCHAR(50),
                    is_active BOOLEAN NOT NULL,
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
        )
    session_factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    with session_factory() as session:
        _seed_admin(session)
        timestamp = datetime(2026, 1, 1, 12, 0, 0)
        session.add(
            AuthUser(
                username="district_collector",
                password_hash=hash_password("test-collector-password-2026"),
                role=AuthRole.COLLECTOR.value,
                department_id=None,
                district_id=None,
                is_active=True,
                created_at=timestamp,
                updated_at=timestamp,
            )
        )
        session.commit()
        yield session
    engine.dispose()


def _add_district_test_account(
        db,
        *,
        username,
        role,
        is_active=True,
        district_id=None,
        department_id=None,
):
    account = AuthUser(
        username=username,
        password_hash=hash_password("test-account-password-2026"),
        role=role,
        department_id=department_id,
        district_id=district_id,
        is_active=is_active,
        created_at=datetime(2026, 1, 1, 12, 0, 0),
        updated_at=datetime(2026, 1, 1, 12, 0, 0),
    )
    db.add(account)
    db.commit()
    return account


def _district_update_authorization():
    return {
        "actor_username": "SYSTEM.ADMIN",
        "actor_password": "test-admin-password-2026",
    }


def test_existing_collector_update_changes_only_district_id(district_update_db):
    collector = (
        district_update_db.query(AuthUser)
        .filter(AuthUser.username == "district_collector")
        .one()
    )
    before = {
        field: getattr(collector, field)
        for field in (
            "username",
            "password_hash",
            "role",
            "is_active",
            "department_id",
            "created_at",
            "updated_at",
        )
    }

    updated = update_existing_collector_district(
        district_update_db,
        username="DISTRICT_COLLECTOR",
        district_id="EVAL-DISTRICT-NANDED",
        **_district_update_authorization(),
    )

    district_update_db.refresh(updated)
    assert updated.district_id == "EVAL-DISTRICT-NANDED"
    assert {field: getattr(updated, field) for field in before} == before


def test_existing_collector_district_update_is_idempotent(district_update_db):
    update_existing_collector_district(
        district_update_db,
        username="district_collector",
        district_id="EVAL-DISTRICT-NANDED",
        **_district_update_authorization(),
    )
    collector = (
        district_update_db.query(AuthUser)
        .filter(AuthUser.username == "district_collector")
        .one()
    )
    timestamp = collector.updated_at

    repeated = update_existing_collector_district(
        district_update_db,
        username="district_collector",
        district_id="EVAL-DISTRICT-NANDED",
        **_district_update_authorization(),
    )

    district_update_db.refresh(repeated)
    assert repeated.district_id == "EVAL-DISTRICT-NANDED"
    assert repeated.updated_at == timestamp


@pytest.mark.parametrize(
    ("username", "role", "is_active"),
    [
        ("not-a-collector", AuthRole.ADMIN.value, True),
        ("inactive.collector", AuthRole.COLLECTOR.value, False),
    ],
)
def test_district_update_rejects_wrong_role_or_inactive_account(
    district_update_db, username, role, is_active
):
    _add_district_test_account(
        district_update_db,
        username=username,
        role=role,
        is_active=is_active,
    )

    with pytest.raises(LookupError, match="active Collector"):
        update_existing_collector_district(
            district_update_db,
            username=username,
            district_id="EVAL-DISTRICT-NANDED",
            **_district_update_authorization(),
        )


def test_district_update_rejects_missing_account(district_update_db):
    with pytest.raises(LookupError, match="No account"):
        update_existing_collector_district(
            district_update_db,
            username="missing.collector",
            district_id="EVAL-DISTRICT-NANDED",
            **_district_update_authorization(),
        )


def test_district_update_requires_active_admin_authorization(district_update_db):
    with pytest.raises(PermissionError, match="active administrator"):
        update_existing_collector_district(
            district_update_db,
            username="district_collector",
            district_id="EVAL-DISTRICT-NANDED",
            actor_username="system.admin",
            actor_password="incorrect-test-password",
        )

    collector = (
        district_update_db.query(AuthUser)
        .filter(AuthUser.username == "district_collector")
        .one()
    )
    assert collector.district_id is None


def test_district_update_rejects_multiple_matching_accounts(district_update_db):
    _add_district_test_account(
        district_update_db,
        username="district_collector",
        role=AuthRole.COLLECTOR.value,
    )

    with pytest.raises(RuntimeError, match="exactly one"):
        update_existing_collector_district(
            district_update_db,
            username="district_collector",
            district_id="EVAL-DISTRICT-NANDED",
            **_district_update_authorization(),
        )


def test_district_update_rejects_reassignment_from_another_district(
    district_update_db,
):
    collector = (
        district_update_db.query(AuthUser)
        .filter(AuthUser.username == "district_collector")
        .one()
    )
    collector.district_id = "EVAL-DISTRICT-OTHER"
    district_update_db.commit()

    with pytest.raises(ValueError, match="different district"):
        update_existing_collector_district(
            district_update_db,
            username="district_collector",
            district_id="EVAL-DISTRICT-NANDED",
            **_district_update_authorization(),
        )

    district_update_db.refresh(collector)
    assert collector.district_id == "EVAL-DISTRICT-OTHER"


def test_district_update_rolls_back_when_update_fails(district_update_db):
    collector = (
        district_update_db.query(AuthUser)
        .filter(AuthUser.username == "district_collector")
        .one()
    )
    before_updated_at = collector.updated_at

    def fail_district_update(
        _connection, _cursor, statement, _parameters, _context, _executemany
    ):
        if statement.lstrip().upper().startswith("UPDATE AUTH_USERS SET DISTRICT_ID"):
            raise RuntimeError("Simulated district update failure")

    event.listen(
        district_update_db.get_bind(),
        "before_cursor_execute",
        fail_district_update,
    )
    try:
        with pytest.raises(RuntimeError, match="Simulated district update failure"):
            update_existing_collector_district(
                district_update_db,
                username="district_collector",
                district_id="EVAL-DISTRICT-NANDED",
                **_district_update_authorization(),
            )
    finally:
        event.remove(
            district_update_db.get_bind(),
            "before_cursor_execute",
            fail_district_update,
        )

    district_update_db.refresh(collector)
    assert collector.district_id is None
    assert collector.updated_at == before_updated_at


def test_district_update_fails_closed_when_auth_users_has_trigger(
    district_update_db,
):
    district_update_db.execute(
        text(
            """
            CREATE TRIGGER change_updated_at_after_district_update
            AFTER UPDATE OF district_id ON auth_users
            BEGIN
                UPDATE auth_users
                SET updated_at = 'changed'
                WHERE id = NEW.id;
            END
            """
        )
    )
    district_update_db.commit()

    with pytest.raises(RuntimeError, match="auth_users triggers exist"):
        update_existing_collector_district(
            district_update_db,
            username="district_collector",
            district_id="EVAL-DISTRICT-NANDED",
            **_district_update_authorization(),
        )

    collector = (
        district_update_db.query(AuthUser)
        .filter(AuthUser.username == "district_collector")
        .one()
    )
    assert collector.district_id is None
    assert collector.updated_at == datetime(2026, 1, 1, 12, 0, 0)


def test_judging_provisioning_guard_rejects_nonjudging_database(monkeypatch):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")

    with pytest.raises(RuntimeError, match="jansetu_judging"):
        validate_demo_target(
            demo_mode=True,
            configured_database="jansetu_demo",
            engine_database="jansetu_demo",
            dialect="postgresql",
        )


def test_update_cli_prints_captured_fields_after_session_close(
    district_update_db, monkeypatch
):
    class InteractiveStringIO(io.StringIO):
        def isatty(self):
            return True

    engine = district_update_db.get_bind()
    session_factory = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
    )
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "SessionLocal", session_factory)
    monkeypatch.setattr(database, "DEMO_MODE", True)
    monkeypatch.setattr(
        provisioning_module,
        "validate_demo_target",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        provisioning_module,
        "verify_demo_database_identity",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")
    monkeypatch.setenv("JANSETU_DEMO_DISTRICT_ID", "EVAL-DISTRICT-NANDED")

    target_database = engine.url.database
    inputs = iter(
        (
            target_database,
            "UPDATE district_collector",
            "SYSTEM.ADMIN",
        )
    )
    monkeypatch.setattr("builtins.input", lambda _prompt: next(inputs))
    monkeypatch.setattr(
        provisioning_module.getpass,
        "getpass",
        lambda _prompt: "test-admin-password-2026",
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "staff_provisioning.py",
            "--update-collector-district",
            "--collector-username",
            "district_collector",
        ],
    )
    output = InteractiveStringIO()
    monkeypatch.setattr(sys, "stdin", InteractiveStringIO())
    monkeypatch.setattr(sys, "stdout", output)

    result = provisioning_module.main()

    assert result == 0
    assert (
        "Collector district update completed "
        "(username=district_collector; district_id=EVAL-DISTRICT-NANDED)."
        in output.getvalue()
    )
    assert "test-admin-password-2026" not in output.getvalue()
    district_update_db.expire_all()
    collector = (
        district_update_db.query(AuthUser)
        .filter(AuthUser.username == "district_collector")
        .one()
    )
    assert collector.district_id == "EVAL-DISTRICT-NANDED"
