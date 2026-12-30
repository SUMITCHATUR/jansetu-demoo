from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

import models
from auth import (
    ACCESS_TOKEN_TTL_SECONDS,
    AuthenticatedPrincipal,
    AuthRole,
    AuthConfigurationError,
    _DUMMY_PASSWORD_HASH,
    _PASSWORD_HASHER,
    _authentication_required,
    _token_secret,
    create_access_token,
    get_current_principal,
    normalize_username,
    verify_password,
)
from database import get_db


router = APIRouter(prefix="/auth", tags=["Authentication"])


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=3, max_length=100)
    password: str = Field(min_length=1, max_length=1024)

    @field_validator("username")
    @classmethod
    def normalized_username(cls, value: str) -> str:
        return normalize_username(value)


class AuthenticatedUserResponse(BaseModel):
    user_id: int
    username: str
    role: AuthRole
    department_id: str | None
    district_id: str | None
    universal_department_access: bool = False


class LoginResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int
    user: AuthenticatedUserResponse


def _public_principal(
    principal: AuthenticatedPrincipal,
    db: Session | None = None,
) -> AuthenticatedUserResponse:
    return AuthenticatedUserResponse(
        user_id=principal.user_id,
        username=principal.username,
        role=principal.role,
        department_id=principal.department_id,
        district_id=principal.district_id,
        universal_department_access=principal.universal_department_access,
    )


@router.post("/login", response_model=LoginResponse)
def login(
    request: LoginRequest,
    db: Session = Depends(get_db),
) -> LoginResponse:
    user = (
        db.query(models.AuthUser)
        .filter(models.AuthUser.username == request.username)
        .one_or_none()
    )
    stored_hash = user.password_hash if user is not None else _DUMMY_PASSWORD_HASH
    password_valid = verify_password(request.password, stored_hash)

    if user is None or not password_valid or not user.is_active:
        raise _authentication_required()

    try:
        role = AuthRole(user.role)
    except ValueError:
        raise _authentication_required() from None

    try:
        _token_secret()
    except AuthConfigurationError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is not configured.",
        ) from exc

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

    if _PASSWORD_HASHER.check_needs_rehash(user.password_hash):
        user.password_hash = _PASSWORD_HASHER.hash(request.password)
        db.commit()

    district_id = (
        (user.district_id or "").strip()
        if role is AuthRole.COLLECTOR
        else None
    )
    if role is AuthRole.COLLECTOR and not district_id:
        raise _authentication_required()
    principal = AuthenticatedPrincipal(
        user_id=user.id,
        username=user.username,
        role=role,
        department_id=department_id,
        district_id=district_id,
    )
    return LoginResponse(
        access_token=create_access_token(user.id),
        expires_in=ACCESS_TOKEN_TTL_SECONDS,
        user=_public_principal(principal, db=db),
    )


@router.get("/me", response_model=AuthenticatedUserResponse)
def current_user(
    principal: AuthenticatedPrincipal = Depends(get_current_principal),
    db: Session = Depends(get_db),
) -> AuthenticatedUserResponse:
    return _public_principal(principal, db=db)
