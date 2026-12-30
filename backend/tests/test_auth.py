from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, inspect
from sqlalchemy.orm import sessionmaker

from auth import (
    ACCESS_TOKEN_TTL_SECONDS,
    AuthRole,
    create_auth_user,
    hash_password,
    verify_password,
)
from database import Base, get_db
from migrations import _apply_authentication_migration
from models import AuthUser, DepartmentDirectoryEntry, Grievance


@pytest.fixture
def auth_test_environment(tmp_path, monkeypatch):
    secret = "test-only-auth-signing-secret-with-enough-bytes"
    monkeypatch.setenv("AUTH_TOKEN_SECRET", secret)
    test_engine = create_engine(f"sqlite:///{tmp_path / 'auth_test.db'}")
    Base.metadata.create_all(bind=test_engine)
    test_session_factory = sessionmaker(
        autocommit=False,
        autoflush=False,
        bind=test_engine,
    )

    from main import app

    previous_override = app.dependency_overrides.get(get_db)

    def override_get_db():
        with test_session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            yield client, test_session_factory, secret, test_engine
    finally:
        if previous_override is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous_override
        test_engine.dispose()


def _create_user(db, username="test.admin", password="secure-test-password-2026", role="ADMIN", department_id=None, district_id=None):
    user = create_auth_user(
        db,
        username=username,
        password=password,
        role=role,
        department_id=department_id,
        district_id=district_id,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _add_department(db, department_id="dept-1"):
    department = DepartmentDirectoryEntry(
        officer_id="officer-1",
        officer_name="Test Officer",
        department_id=department_id,
        department="Test Department",
        is_active=True,
    )
    db.add(department)
    db.commit()
    return department


def test_login_returns_short_lived_bearer_and_authenticated_principal(auth_test_environment):
    client, session_factory, _, _ = auth_test_environment
    with session_factory() as db:
        user = _create_user(db)

    response = client.post(
        "/auth/login",
        json={"username": " TEST.ADMIN ", "password": "secure-test-password-2026"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["token_type"] == "bearer"
    assert payload["expires_in"] == ACCESS_TOKEN_TTL_SECONDS
    assert payload["user"]["user_id"] == user.id
    assert payload["user"]["role"] == "ADMIN"
    assert "password_hash" not in response.text
    current = client.get(
        "/auth/me",
        headers={"Authorization": f"Bearer {payload['access_token']}"},
    )
    assert current.status_code == 200
    assert current.json()["username"] == "test.admin"


@pytest.mark.parametrize(
    "username,password",
    [
        ("test.admin", "incorrect-password"),
        ("unknown.user", "incorrect-password"),
    ],
)
def test_login_uses_generic_failure_for_unknown_user_and_wrong_password(
    auth_test_environment,
    username,
    password,
):
    client, session_factory, _, _ = auth_test_environment
    with session_factory() as db:
        _create_user(db)

    response = client.post(
        "/auth/login",
        json={"username": username, "password": password},
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "Authentication required."}


def test_inactive_account_cannot_login(auth_test_environment):
    client, session_factory, _, _ = auth_test_environment
    with session_factory() as db:
        user = _create_user(db)
        user.is_active = False
        db.commit()

    response = client.post(
        "/auth/login",
        json={"username": "test.admin", "password": "secure-test-password-2026"},
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "Authentication required."}


def test_login_does_not_accept_client_supplied_role(auth_test_environment):
    client, session_factory, _, _ = auth_test_environment
    with session_factory() as db:
        _create_user(db, role=AuthRole.COLLECTOR, district_id="EVAL-DISTRICT-NANDED")

    response = client.post(
        "/auth/login",
        json={
            "username": "test.admin",
            "password": "secure-test-password-2026",
            "role": "ADMIN",
        },
    )

    assert response.status_code == 422


def test_principal_role_is_loaded_from_database_not_token_claims(auth_test_environment):
    client, session_factory, secret, _ = auth_test_environment
    with session_factory() as db:
        user = _create_user(db, role=AuthRole.COLLECTOR, district_id="EVAL-DISTRICT-NANDED")

    login_response = client.post(
        "/auth/login",
        json={"username": "test.admin", "password": "secure-test-password-2026"},
    )
    assert login_response.status_code == 200
    token = login_response.json()["access_token"]
    claims = jwt.decode(
        token,
        secret,
        algorithms=["HS256"],
        audience="jansetu-api",
        issuer="jansetu-ai",
    )
    assert "role" not in claims
    assert "department_id" not in claims

    with session_factory() as db:
        changed_user = db.get(AuthUser, user.id)
        changed_user.role = AuthRole.ADMIN.value
        changed_user.district_id = None
        db.commit()

    response = client.get(
        "/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200
    assert response.json()["role"] == "ADMIN"


def test_expired_and_invalid_signature_tokens_are_rejected(auth_test_environment):
    client, _, secret, _ = auth_test_environment
    now = datetime.now(timezone.utc)
    expired = jwt.encode(
        {
            "sub": "1",
            "iat": int((now - timedelta(hours=1)).timestamp()),
            "exp": int((now - timedelta(minutes=1)).timestamp()),
            "iss": "jansetu-ai",
            "aud": "jansetu-api",
        },
        secret,
        algorithm="HS256",
    )
    invalid_signature = jwt.encode(
        {
            "sub": "1",
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=5)).timestamp()),
            "iss": "jansetu-ai",
            "aud": "jansetu-api",
        },
        "different-secret-with-at-least-thirty-two-bytes",
        algorithm="HS256",
    )

    for token in (expired, invalid_signature):
        response = client.get(
            "/auth/me",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status_code == 401


def test_missing_bearer_token_is_rejected(auth_test_environment):
    client, _, _, _ = auth_test_environment

    response = client.get("/auth/me")

    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_disabled_user_is_rejected_after_token_issuance(auth_test_environment):
    client, session_factory, _, _ = auth_test_environment
    with session_factory() as db:
        user = _create_user(db)
        user_id = user.id

    login_response = client.post(
        "/auth/login",
        json={"username": "test.admin", "password": "secure-test-password-2026"},
    )
    assert login_response.status_code == 200

    with session_factory() as db:
        db.get(AuthUser, user_id).is_active = False
        db.commit()

    response = client.get(
        "/auth/me",
        headers={
            "Authorization": f"Bearer {login_response.json()['access_token']}"
        },
    )
    assert response.status_code == 401


def test_department_officer_requires_valid_active_department(auth_test_environment):
    _, session_factory, _, _ = auth_test_environment
    with session_factory() as db:
        with pytest.raises(ValueError, match="require a department"):
            create_auth_user(
                db,
                username="officer.none",
                password="secure-test-password-2026",
                role=AuthRole.DEPARTMENT_OFFICER,
            )
        with pytest.raises(ValueError, match="active department"):
            create_auth_user(
                db,
                username="officer.missing",
                password="secure-test-password-2026",
                role=AuthRole.DEPARTMENT_OFFICER,
                department_id="unknown-dept",
            )

        _add_department(db)
        officer = create_auth_user(
            db,
            username="officer.valid",
            password="secure-test-password-2026",
            role=AuthRole.DEPARTMENT_OFFICER,
            department_id="dept-1",
        )
        db.add(officer)
        db.commit()

        with pytest.raises(ValueError, match="cannot have a department"):
            create_auth_user(
                db,
                username="collector.invalid",
                password="secure-test-password-2026",
                role=AuthRole.COLLECTOR,
                department_id="dept-1",
                district_id="EVAL-DISTRICT-NANDED",
            )


def test_passwords_are_argon2id_hashes_and_verify():
    password = "secure-test-password-2026"

    encoded = hash_password(password)

    assert encoded.startswith("$argon2id$")
    assert encoded != password
    assert verify_password(password, encoded)
    assert not verify_password("not-the-password", encoded)


def test_auth_migration_is_additive_and_idempotent(tmp_path):
    test_engine = create_engine(f"sqlite:///{tmp_path / 'legacy_schema.db'}")
    try:
        Grievance.__table__.create(bind=test_engine)
        with test_engine.begin() as conn:
            conn.execute(
                Grievance.__table__.insert().values(
                    grievance_id="GRV-AUTH-MIGRATION",
                    complaint_text="Existing grievance retained",
                )
            )

        applied = []
        with test_engine.begin() as conn:
            _apply_authentication_migration(conn, applied)
        with test_engine.begin() as conn:
            _apply_authentication_migration(conn, applied)

        with test_engine.connect() as conn:
            grievance_count = conn.execute(
                Grievance.__table__.select().with_only_columns(func.count())
            ).scalar_one()
            grievance = conn.execute(
                Grievance.__table__.select().where(
                    Grievance.grievance_id == "GRV-AUTH-MIGRATION"
                )
            ).first()
            auth_table_exists = inspect(conn).has_table("auth_users")
    finally:
        test_engine.dispose()

    assert grievance_count == 1
    assert grievance is not None
    assert grievance.complaint_text == "Existing grievance retained"
    assert applied == ["created:auth_users"]
    assert auth_table_exists
