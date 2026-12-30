"""Versioned Policy Registry foundation (Extension 01, Phase 1).

Stores immutable, versioned snapshots of the four official policy
definition files plus a single active-policy pointer and an append-only
activation history. ``policy_cases.csv`` is evaluation data, never policy
configuration, and is rejected by :func:`register_snapshot`.

These tables live on a dedicated declarative base so the shared
``Base.metadata.create_all`` path (which also runs for JUDGING_MODE)
never creates them. The only schema path is the demo-only additive
migration in ``migrations.py``.
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column


class PolicyRegistryBase(DeclarativeBase):
    """Dedicated metadata for the demo-only policy registry tables."""


# The complete set of files that constitute a policy snapshot.
# policy_cases.csv is deliberately absent: it is evaluation data.
POLICY_SNAPSHOT_FILES: tuple[str, ...] = (
    "grievance_category_master.csv",
    "department_directory.csv",
    "local_rules.csv",
    "fields.csv",
)

POLICY_VERSION_PATTERN = re.compile(r"^V[1-9][0-9]{0,3}$")
_ACTIVE_POINTER_KEY = "ACTIVE"


class PolicySnapshot(PolicyRegistryBase):
    """Immutable, versioned copy of the complete policy definition."""

    __tablename__ = "policy_snapshots"
    __table_args__ = (
        UniqueConstraint("version", name="uq_policy_snapshots_version"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    version: Mapped[str] = mapped_column(String(20), nullable=False)
    grievance_category_master_text: Mapped[str] = mapped_column(Text, nullable=False)
    department_directory_text: Mapped[str] = mapped_column(Text, nullable=False)
    local_rules_text: Mapped[str] = mapped_column(Text, nullable=False)
    fields_text: Mapped[str] = mapped_column(Text, nullable=False)
    manifest_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by: Mapped[str] = mapped_column(String(120), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class PolicyActivePointer(PolicyRegistryBase):
    """Singleton pointer to the currently active policy snapshot version."""

    __tablename__ = "policy_active_pointer"
    __table_args__ = (
        UniqueConstraint("pointer_key", name="uq_policy_active_pointer_key"),
        UniqueConstraint("active_version", name="uq_policy_active_pointer_version"),
        UniqueConstraint("snapshot_id", name="uq_policy_active_pointer_snapshot"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    pointer_key: Mapped[str] = mapped_column(String(20), nullable=False)
    active_version: Mapped[str] = mapped_column(
        String(20),
        ForeignKey("policy_snapshots.version"),
        nullable=False,
    )
    snapshot_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("policy_snapshots.id"),
        nullable=False,
    )
    activated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    activated_by: Mapped[str] = mapped_column(String(120), nullable=False)


class PolicyActivationHistory(PolicyRegistryBase):
    """Append-only record of every policy activation."""

    __tablename__ = "policy_activation_history"
    __table_args__ = (
        UniqueConstraint(
            "idempotency_key", name="uq_policy_activation_idempotency_key"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    version: Mapped[str] = mapped_column(
        String(20),
        ForeignKey("policy_snapshots.version"),
        nullable=False,
    )
    snapshot_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("policy_snapshots.id"),
        nullable=False,
    )
    previous_version: Mapped[str | None] = mapped_column(String(20), nullable=True)
    activated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    activated_by: Mapped[str] = mapped_column(String(120), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(180), nullable=False)


@event.listens_for(PolicySnapshot, "before_update")
def _reject_snapshot_update(mapper, connection, target) -> None:  # noqa: ANN001
    raise RuntimeError("Policy snapshots are immutable; register a new version instead.")


@event.listens_for(PolicySnapshot, "before_delete")
def _reject_snapshot_delete(mapper, connection, target) -> None:  # noqa: ANN001
    raise RuntimeError("Policy snapshots cannot be deleted.")


@event.listens_for(PolicyActivationHistory, "before_update")
def _reject_history_update(mapper, connection, target) -> None:  # noqa: ANN001
    raise RuntimeError("Policy activation history is append-only.")


class PolicyApplication(PolicyRegistryBase):
    """Record of one policy version applied to one existing grievance.

    Append-only: a (grievance_id, policy_version) pair can be applied at most
    once, which makes repeated application idempotent. Grievance identity,
    created_at, tracking credentials and status history are never touched here.
    """

    __tablename__ = "policy_applications"
    __table_args__ = (
        UniqueConstraint(
            "grievance_id",
            "policy_version",
            name="uq_policy_applications_grievance_version",
        ),
        UniqueConstraint(
            "idempotency_key", name="uq_policy_applications_idempotency_key"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # String reference to grievances.grievance_id (no FK: the grievances table
    # lives on the shared Base metadata, which this demo-only registry must
    # not depend on).
    grievance_id: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        index=True,
    )
    policy_version: Mapped[str] = mapped_column(
        String(20),
        ForeignKey("policy_snapshots.version"),
        nullable=False,
    )
    snapshot_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("policy_snapshots.id"),
        nullable=False,
    )
    outcome: Mapped[str] = mapped_column(String(30), nullable=False)
    previous_department_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    effective_department_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    previous_sla_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    effective_sla_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    previous_due_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    new_due_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    requires_human_review: Mapped[bool] = mapped_column(nullable=False, default=False)
    review_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    effective_policy: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    applied_by: Mapped[str] = mapped_column(String(120), nullable=False)
    applied_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(180), nullable=True)


@event.listens_for(PolicyActivationHistory, "before_delete")
def _reject_history_delete(mapper, connection, target) -> None:  # noqa: ANN001
    raise RuntimeError("Policy activation history cannot be deleted.")


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def compute_manifest_sha256(files: dict[str, str]) -> str:
    """Deterministic digest over the four canonical policy files."""
    digest = hashlib.sha256()
    for name in POLICY_SNAPSHOT_FILES:
        digest.update(name.encode("utf-8"))
        digest.update(b"\x00")
        digest.update(_sha256_text(files[name]).encode("ascii"))
        digest.update(b"\x00")
    return digest.hexdigest()


class PolicyRegistryError(ValueError):
    """Raised when a registry operation violates registry rules."""


class PolicyVersionConflictError(PolicyRegistryError):
    """Raised when a policy version or idempotency key is reused."""


def _validate_version(version: str) -> str:
    normalized = (version or "").strip().upper()
    if not POLICY_VERSION_PATTERN.fullmatch(normalized):
        raise PolicyRegistryError(
            f"Invalid policy version '{version}'; expected e.g. V1, V2, V3, V4."
        )
    return normalized


def _validate_snapshot_files(files: dict[str, Any]) -> dict[str, str]:
    if not isinstance(files, dict):
        raise PolicyRegistryError("Snapshot files must be a mapping of file name to content.")
    unexpected = sorted(set(files) - set(POLICY_SNAPSHOT_FILES))
    if unexpected:
        raise PolicyRegistryError(
            "Unsupported policy snapshot file(s): "
            + ", ".join(unexpected)
            + ". policy_cases.csv is evaluation data, not policy configuration."
        )
    missing = [name for name in POLICY_SNAPSHOT_FILES if name not in files]
    if missing:
        raise PolicyRegistryError(
            "Snapshot is missing required policy file(s): " + ", ".join(missing)
        )
    validated: dict[str, str] = {}
    for name in POLICY_SNAPSHOT_FILES:
        content = files[name]
        if not isinstance(content, str) or not content.strip():
            raise PolicyRegistryError(f"Policy file '{name}' must be non-empty text.")
        validated[name] = content
    return validated


def register_snapshot(
    db: Session,
    *,
    version: str,
    files: dict[str, Any],
    created_by: str,
) -> PolicySnapshot:
    """Register a new immutable policy snapshot. Never updates an existing one."""
    normalized_version = _validate_version(version)
    validated_files = _validate_snapshot_files(files)
    creator = (created_by or "").strip()
    if not creator:
        raise PolicyRegistryError("created_by is required.")

    existing = (
        db.query(PolicySnapshot)
        .filter(PolicySnapshot.version == normalized_version)
        .one_or_none()
    )
    if existing is not None:
        raise PolicyVersionConflictError(
            f"Policy version '{normalized_version}' is already registered."
        )

    snapshot = PolicySnapshot(
        version=normalized_version,
        grievance_category_master_text=validated_files[
            "grievance_category_master.csv"
        ],
        department_directory_text=validated_files["department_directory.csv"],
        local_rules_text=validated_files["local_rules.csv"],
        fields_text=validated_files["fields.csv"],
        manifest_sha256=compute_manifest_sha256(validated_files),
        created_by=creator,
        created_at=datetime.now(timezone.utc),
    )
    db.add(snapshot)
    db.flush()
    return snapshot


def _get_pointer(db: Session) -> PolicyActivePointer | None:
    return (
        db.query(PolicyActivePointer)
        .filter(PolicyActivePointer.pointer_key == _ACTIVE_POINTER_KEY)
        .one_or_none()
    )


def get_active_policy(db: Session) -> tuple[PolicyActivePointer, PolicySnapshot] | None:
    """Return the active pointer and its snapshot, or None if nothing is active."""
    pointer = _get_pointer(db)
    if pointer is None:
        return None
    snapshot = (
        db.query(PolicySnapshot)
        .filter(PolicySnapshot.id == pointer.snapshot_id)
        .one()
    )
    return pointer, snapshot


def activate_policy_version(
    db: Session,
    *,
    version: str,
    activated_by: str,
    idempotency_key: str,
) -> PolicyActivationHistory:
    """Activate a registered snapshot version, exactly once per idempotency key."""
    normalized_version = _validate_version(version)
    actor = (activated_by or "").strip()
    if not actor:
        raise PolicyRegistryError("activated_by is required.")
    key = (idempotency_key or "").strip()
    if not key:
        raise PolicyRegistryError("idempotency_key is required.")

    existing_by_key = (
        db.query(PolicyActivationHistory)
        .filter(PolicyActivationHistory.idempotency_key == key)
        .one_or_none()
    )
    if existing_by_key is not None:
        if existing_by_key.version != normalized_version:
            raise PolicyVersionConflictError(
                "Idempotency key was already used for a different policy version."
            )
        return existing_by_key

    snapshot = (
        db.query(PolicySnapshot)
        .filter(PolicySnapshot.version == normalized_version)
        .one_or_none()
    )
    if snapshot is None:
        raise PolicyRegistryError(
            f"Cannot activate unregistered policy version '{normalized_version}'."
        )

    pointer = _get_pointer(db)
    if pointer is not None and pointer.active_version == normalized_version:
        raise PolicyVersionConflictError(
            f"Policy version '{normalized_version}' is already active."
        )
    previous_version = pointer.active_version if pointer is not None else None
    now = datetime.now(timezone.utc)

    history = PolicyActivationHistory(
        version=normalized_version,
        snapshot_id=snapshot.id,
        previous_version=previous_version,
        activated_at=now,
        activated_by=actor,
        idempotency_key=key,
    )
    db.add(history)
    db.flush()

    if pointer is None:
        pointer = PolicyActivePointer(pointer_key=_ACTIVE_POINTER_KEY)
        db.add(pointer)
    pointer.active_version = normalized_version
    pointer.snapshot_id = snapshot.id
    pointer.activated_at = now
    pointer.activated_by = actor
    db.flush()
    return history


def list_snapshots(db: Session) -> list[PolicySnapshot]:
    return (
        db.query(PolicySnapshot)
        .order_by(PolicySnapshot.version.asc())
        .all()
    )


def list_activation_history(db: Session) -> list[PolicyActivationHistory]:
    return (
        db.query(PolicyActivationHistory)
        .order_by(PolicyActivationHistory.activated_at.asc())
        .all()
    )
