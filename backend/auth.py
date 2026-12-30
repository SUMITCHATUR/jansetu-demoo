from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
import os
import re
import secrets
import unicodedata

import jwt
from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

import models
from database import get_db


class AuthRole(str, Enum):
    ADMIN = "ADMIN"
    DEPARTMENT_OFFICER = "DEPARTMENT_OFFICER"
    COLLECTOR = "COLLECTOR"


ACCESS_TOKEN_TTL_SECONDS = 900
_TOKEN_ISSUER = "jansetu-ai"
_TOKEN_AUDIENCE = "jansetu-api"
_TOKEN_ALGORITHM = "HS256"
_PASSWORD_HASHER = PasswordHasher(type=Type.ID)
_DUMMY_PASSWORD_HASH = _PASSWORD_HASHER.hash(secrets.token_urlsafe(32))
_BEARER = HTTPBearer(auto_error=False)
_USERNAME_PATTERN = re.compile(r"^[\w.@+-]{3,100}$", re.UNICODE)
_PUBLIC_ROUTES = {
    ("GET", "/"),
    ("GET", "/health"),
    ("POST", "/auth/login"),
    ("POST", "/ai/intake"),
    ("POST", "/grievances/confirm"),
    ("POST", "/grievances"),
}
_PUBLIC_REOPEN_PATH = re.compile(r"^/grievances/[^/]+/reopen$")
_PUBLIC_INTAKE_FIELDS_PATH = re.compile(r"^/intake/grievances/[^/]+/fields$")
_PUBLIC_INTAKE_ANSWERS_PATH = re.compile(r"^/intake/grievances/[^/]+/answers$")


@dataclass(frozen=True)
class AuthenticatedPrincipal:
    user_id: int
    username: str
    role: AuthRole
    department_id: str | None
    district_id: str | None = None
    universal_department_access: bool = False


class AuthConfigurationError(RuntimeError):
    pass


def normalize_username(username: str) -> str:
    normalized = unicodedata.normalize("NFKC", username).strip().casefold()
    if not _USERNAME_PATTERN.fullmatch(normalized):
        raise ValueError("Username must contain 3 to 100 valid characters.")
    return normalized


def hash_password(password: str) -> str:
    if len(password) < 12 or len(password) > 1024:
        raise ValueError("Password must contain between 12 and 1024 characters.")
    return _PASSWORD_HASHER.hash(password)


def verify_password(password: str, encoded_hash: str) -> bool:
    try:
        return _PASSWORD_HASHER.verify(encoded_hash, password)
    except (VerificationError, InvalidHashError, TypeError):
        return False


def create_auth_user(
    db: Session,
    *,
    username: str,
    password: str,
    role: AuthRole | str,
    department_id: str | None = None,
    district_id: str | None = None,
) -> models.AuthUser:
    normalized_username = normalize_username(username)
    try:
        resolved_role = AuthRole(role)
    except ValueError as exc:
        raise ValueError("Unsupported authentication role.") from exc

    normalized_department_id = department_id.strip() if department_id else None
    if resolved_role is AuthRole.DEPARTMENT_OFFICER:
        if not normalized_department_id:
            raise ValueError("Department officers require a department association.")
        active_department = (
            db.query(models.DepartmentDirectoryEntry.id)
            .filter(
                models.DepartmentDirectoryEntry.department_id
                == normalized_department_id,
                models.DepartmentDirectoryEntry.is_active.is_(True),
            )
            .first()
        )
        if active_department is None:
            raise ValueError("Department officers must reference an active department.")
    elif normalized_department_id is not None:
        raise ValueError("ADMIN and COLLECTOR accounts cannot have a department association.")

    normalized_district_id = district_id.strip() if district_id else None
    if resolved_role is AuthRole.COLLECTOR:
        if not normalized_district_id:
            raise ValueError("Collector accounts require a district association.")
    elif normalized_district_id is not None:
        raise ValueError("ADMIN and DEPARTMENT_OFFICER accounts cannot have a district association.")

    return models.AuthUser(
        username=normalized_username,
        password_hash=hash_password(password),
        role=resolved_role.value,
        department_id=normalized_department_id,
        district_id=normalized_district_id,
        is_active=True,
    )


def _token_secret() -> str:
    secret = (os.getenv("AUTH_TOKEN_SECRET") or "").strip()
    if len(secret.encode("utf-8")) < 32:
        raise AuthConfigurationError(
            "Authentication signing key is not configured."
        )
    return secret


def create_access_token(user_id: int) -> str:
    now = datetime.now(timezone.utc)
    claims = {
        "sub": str(user_id),
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ACCESS_TOKEN_TTL_SECONDS)).timestamp()),
        "iss": _TOKEN_ISSUER,
        "aud": _TOKEN_AUDIENCE,
        "jti": secrets.token_urlsafe(16),
    }
    return jwt.encode(claims, _token_secret(), algorithm=_TOKEN_ALGORITHM)


def _authentication_required() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _resolve_principal(
    credentials: HTTPAuthorizationCredentials | None,
    db: Session,
) -> AuthenticatedPrincipal:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise _authentication_required()

    try:
        claims = jwt.decode(
            credentials.credentials,
            _token_secret(),
            algorithms=[_TOKEN_ALGORITHM],
            audience=_TOKEN_AUDIENCE,
            issuer=_TOKEN_ISSUER,
            options={"require": ["sub", "iat", "exp", "iss", "aud"]},
        )
        user_id = int(claims["sub"])
    except AuthConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is not configured.",
        ) from exc
    except (jwt.InvalidTokenError, KeyError, TypeError, ValueError):
        raise _authentication_required() from None

    user = db.get(models.AuthUser, user_id)
    if user is None or not user.is_active:
        raise _authentication_required()

    try:
        role = AuthRole(user.role)
    except ValueError:
        raise _authentication_required() from None

    if role is AuthRole.DEPARTMENT_OFFICER:
        department_id = (user.department_id or "").strip()
        active_department = (
            db.query(models.DepartmentDirectoryEntry.id)
            .filter(
                models.DepartmentDirectoryEntry.department_id == department_id,
                models.DepartmentDirectoryEntry.is_active.is_(True),
            )
            .first()
        )
        if not department_id or active_department is None:
            raise _authentication_required()
    else:
        department_id = None

    district_id = (
        (user.district_id or "").strip()
        if role is AuthRole.COLLECTOR
        else None
    )
    if role is AuthRole.COLLECTOR and not district_id:
        raise _authentication_required()

    return AuthenticatedPrincipal(
        user_id=user.id,
        username=user.username,
        role=role,
        department_id=department_id,
        district_id=district_id,
    )


def _is_public_request(request: Request) -> bool:
    method = request.method.upper()
    path = request.url.path
    if (method, path) in _PUBLIC_ROUTES:
        return True
    if method == "POST" and _PUBLIC_REOPEN_PATH.fullmatch(path):
        return True
    if (method, path) == ("GET", "/intake/policy-fields"):
        return True
    if method == "GET" and _PUBLIC_INTAKE_FIELDS_PATH.fullmatch(path):
        return True
    if method == "POST" and _PUBLIC_INTAKE_ANSWERS_PATH.fullmatch(path):
        return True
    return (
        method == "GET"
        and path.startswith("/track/")
        and len(path.split("/")) == 3
        and bool(path.rsplit("/", 1)[-1])
    )


def require_authenticated_by_default(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_BEARER),
    db: Session = Depends(get_db),
) -> AuthenticatedPrincipal | None:
    if _is_public_request(request):
        return None
    principal = _resolve_principal(credentials, db)
    request.state.authenticated_principal = principal
    return principal


def get_current_principal(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_BEARER),
    db: Session = Depends(get_db),
) -> AuthenticatedPrincipal:
    existing = getattr(request.state, "authenticated_principal", None)
    if existing is not None:
        return existing
    return _resolve_principal(credentials, db)


def get_optional_principal(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(_BEARER),
    db: Session = Depends(get_db),
) -> AuthenticatedPrincipal | None:
    existing = getattr(request.state, "authenticated_principal", None)
    if existing is not None:
        return existing
    if credentials is None:
        return None
    return _resolve_principal(credentials, db)


def require_roles(*allowed_roles: AuthRole | str):
    normalized_roles = frozenset(AuthRole(role) for role in allowed_roles)

    def role_dependency(
        principal: AuthenticatedPrincipal = Depends(get_current_principal),
    ) -> AuthenticatedPrincipal:
        if principal.role not in normalized_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions.",
            )
        return principal

    role_dependency.__allowed_roles__ = normalized_roles
    return role_dependency


def require_admin(
    principal: AuthenticatedPrincipal = Depends(get_current_principal),
) -> AuthenticatedPrincipal:
    if principal.role is not AuthRole.ADMIN:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient permissions.",
        )
    return principal


def require_department_officer(
    principal: AuthenticatedPrincipal = Depends(get_current_principal),
) -> AuthenticatedPrincipal:
    if principal.role is not AuthRole.DEPARTMENT_OFFICER:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient permissions.",
        )
    return principal


def require_collector(
    principal: AuthenticatedPrincipal = Depends(get_current_principal),
) -> AuthenticatedPrincipal:
    if principal.role is not AuthRole.COLLECTOR:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient permissions.",
        )
    return principal


require_admin.__allowed_roles__ = frozenset({AuthRole.ADMIN})
require_department_officer.__allowed_roles__ = frozenset(
    {AuthRole.DEPARTMENT_OFFICER}
)
require_collector.__allowed_roles__ = frozenset({AuthRole.COLLECTOR})
