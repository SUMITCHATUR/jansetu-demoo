from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
import os
import re
import unicodedata
from typing import Any
from uuid import uuid4

from sqlalchemy.exc import IntegrityError

from case_memory_agent.embeddings import EmbeddingProvider, get_embedding_provider
from case_memory_agent.config import get_case_memory_config


logger = logging.getLogger("dragon_breath.duplicate_detection")
POSSIBLE_DUPLICATE = "POSSIBLE_DUPLICATE"
NO_DUPLICATE_FOUND = "NO_DUPLICATE_FOUND"
DUPLICATE_CHECK_UNAVAILABLE = "DUPLICATE_CHECK_UNAVAILABLE"
CONFIRMED_RELATED_INCIDENT = "CONFIRMED_RELATED_INCIDENT"
DISMISSED_DUPLICATE_CANDIDATE = "DISMISSED_DUPLICATE_CANDIDATE"


@dataclass(frozen=True)
class DuplicateDetectionConfig:
    time_window_days: int
    candidate_threshold: float
    max_candidates: int
    semantic_weight: float
    location_weight: float
    time_weight: float
    category_weight: float


def _bounded_float(name: str, default: float) -> float:
    try:
        return max(0.0, min(1.0, float(os.getenv(name, str(default)))))
    except ValueError:
        return default


def get_duplicate_detection_config() -> DuplicateDetectionConfig:
    try:
        window = max(1, min(365, int(os.getenv("DUPLICATE_TIME_WINDOW_DAYS", "14"))))
    except ValueError:
        window = 14
    try:
        max_candidates = max(1, min(5000, int(os.getenv("DUPLICATE_MAX_CANDIDATES", "1000"))))
    except ValueError:
        max_candidates = 1000
    weights = (
        _bounded_float("DUPLICATE_SEMANTIC_WEIGHT", 0.55),
        _bounded_float("DUPLICATE_LOCATION_WEIGHT", 0.25),
        _bounded_float("DUPLICATE_TIME_WEIGHT", 0.15),
        _bounded_float("DUPLICATE_CATEGORY_WEIGHT", 0.05),
    )
    if not any(weights):
        weights = (0.55, 0.25, 0.15, 0.05)
    return DuplicateDetectionConfig(
        time_window_days=window,
        candidate_threshold=_bounded_float("DUPLICATE_CANDIDATE_THRESHOLD", 0.68),
        max_candidates=max_candidates,
        semantic_weight=weights[0],
        location_weight=weights[1],
        time_weight=weights[2],
        category_weight=weights[3],
    )


def normalize_location(value: str | None) -> str:
    """Conservative normalization: compare only equivalent structured location strings."""
    normalized = unicodedata.normalize("NFKC", value or "").casefold().strip()
    normalized = re.sub(r"\bward\s*(?:no\.?|number)\s*", "ward ", normalized)
    normalized = re.sub(r"[^\w\s]", " ", normalized, flags=re.UNICODE)
    return re.sub(r"\s+", " ", normalized).strip()


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _cosine(left: list[float], right: list[float]) -> float:
    if not left or len(left) != len(right):
        raise ValueError("Embedding provider returned vectors with incompatible dimensions.")
    dot = sum(a * b for a, b in zip(left, right))
    left_norm = sum(a * a for a in left) ** 0.5
    right_norm = sum(b * b for b in right) ** 0.5
    if left_norm == 0 or right_norm == 0:
        return 0.0
    return max(0.0, min(1.0, dot / (left_norm * right_norm)))


def _combined_score(
    *,
    semantic: float,
    location: float | None,
    time: float,
    category: float | None,
    config: DuplicateDetectionConfig,
) -> float:
    values = [
        (semantic, config.semantic_weight),
        (time, config.time_weight),
    ]
    if location is not None:
        values.append((location, config.location_weight))
    if category is not None:
        values.append((category, config.category_weight))
    total_weight = sum(weight for _, weight in values)
    if total_weight <= 0:
        raise ValueError("At least one duplicate scoring weight must be positive.")
    return sum(value * weight for value, weight in values) / total_weight


def _pair_key(first: str, second: str) -> str:
    return "|".join(sorted((first, second)))


def _record_audit(db: Any, models_module: Any, grievance_id: str, status: str, count: int) -> None:
    db.add(
        models_module.AuditLog(
            action="DUPLICATE_DETECTION_COMPLETED",
            entity_type="grievance",
            entity_id=grievance_id,
            performed_by="Duplicate Detection Agent",
            details=f"status={status}; pending_candidates={count}",
            status="SUCCESS" if status != DUPLICATE_CHECK_UNAVAILABLE else "FAILED",
        )
    )


def check_duplicate_candidates(
    db: Any,
    grievance: Any,
    models_module: Any,
    *,
    embedder: EmbeddingProvider | None = None,
    config: DuplicateDetectionConfig | None = None,
) -> dict[str, Any]:
    """Score only live grievances in the configured time window; never modifies their status."""
    resolved_config = config or get_duplicate_detection_config()
    embedding_config = get_case_memory_config()
    provider = embedder or get_embedding_provider(embedding_config.embedding_model_name)
    now = _as_utc(grievance.created_at or datetime.now(timezone.utc))
    cutoff = now - timedelta(days=resolved_config.time_window_days)

    candidates = (
        db.query(models_module.Grievance)
        .filter(
            models_module.Grievance.id != grievance.id,
            models_module.Grievance.created_at >= cutoff,
        )
        .order_by(models_module.Grievance.created_at.desc())
        .limit(resolved_config.max_candidates)
        .all()
    )
    if not candidates:
        grievance.duplicate_detection_status = NO_DUPLICATE_FOUND
        _record_audit(db, models_module, grievance.grievance_id, NO_DUPLICATE_FOUND, 0)
        return {"status": NO_DUPLICATE_FOUND, "candidates": [], "time_window_days": resolved_config.time_window_days}

    eligible = []
    for candidate in candidates:
        current_location = normalize_location(grievance.location)
        candidate_location = normalize_location(candidate.location)
        if current_location and candidate_location and current_location != candidate_location:
            continue
        eligible.append(candidate)

    if not eligible:
        grievance.duplicate_detection_status = NO_DUPLICATE_FOUND
        _record_audit(db, models_module, grievance.grievance_id, NO_DUPLICATE_FOUND, 0)
        return {"status": NO_DUPLICATE_FOUND, "candidates": [], "time_window_days": resolved_config.time_window_days}

    vectors = provider.encode(
        [grievance.complaint_text] + [candidate.complaint_text for candidate in eligible]
    )
    if len(vectors) != len(eligible) + 1:
        raise ValueError("Embedding provider returned an unexpected number of vectors.")
    current_vector = vectors[0]
    scored: list[tuple[float, Any, float, float | None, float, float | None]] = []
    for candidate, vector in zip(eligible, vectors[1:]):
        difference = abs((now - _as_utc(candidate.created_at)).total_seconds())
        window_seconds = resolved_config.time_window_days * 86400
        if difference > window_seconds:
            continue
        time_score = max(0.0, 1.0 - difference / window_seconds)
        semantic_score = _cosine(current_vector, vector)

        current_location = normalize_location(grievance.location)
        candidate_location = normalize_location(candidate.location)
        location_score = (
            1.0 if current_location and candidate_location else None
        )

        category_is_validated = (
            grievance.policy_status == "APPROVED"
            and candidate.policy_status == "APPROVED"
            and bool(grievance.category_id)
            and bool(candidate.category_id)
        )
        category_score = (
            1.0 if grievance.category_id == candidate.category_id else 0.0
        ) if category_is_validated else None

        combined = _combined_score(
            semantic=semantic_score,
            location=location_score,
            time=time_score,
            category=category_score,
            config=resolved_config,
        )
        if combined < resolved_config.candidate_threshold:
            continue

        pair_key = _pair_key(grievance.grievance_id, candidate.grievance_id)
        existing = (
            db.query(models_module.DuplicateCandidate)
            .filter(models_module.DuplicateCandidate.pair_key == pair_key)
            .first()
        )
        if existing and existing.review_status != POSSIBLE_DUPLICATE:
            continue
        if existing:
            existing.original_grievance_id = grievance.grievance_id
            existing.matched_grievance_id = candidate.grievance_id
            existing.semantic_similarity = semantic_score
            existing.location_match_score = location_score
            existing.time_proximity_score = time_score
            existing.category_match_score = category_score
            existing.combined_heuristic_score = combined
            scored.append((combined, existing, semantic_score, location_score, time_score, category_score))
            continue

        row = models_module.DuplicateCandidate(
            pair_key=pair_key,
            original_grievance_id=grievance.grievance_id,
            matched_grievance_id=candidate.grievance_id,
            semantic_similarity=semantic_score,
            location_match_score=location_score,
            time_proximity_score=time_score,
            category_match_score=category_score,
            combined_heuristic_score=combined,
            embedding_model=provider.model_name,
            review_status=POSSIBLE_DUPLICATE,
        )
        try:
            with db.begin_nested():
                db.add(row)
                db.flush()
        except IntegrityError:
            existing = (
                db.query(models_module.DuplicateCandidate)
                .filter(models_module.DuplicateCandidate.pair_key == pair_key)
                .first()
            )
            if existing is None:
                raise
            if existing.review_status == POSSIBLE_DUPLICATE:
                scored.append((combined, existing, semantic_score, location_score, time_score, category_score))
            continue
        scored.append((combined, row, semantic_score, location_score, time_score, category_score))

    scored.sort(key=lambda result: result[0], reverse=True)
    result_rows = [entry[1] for entry in scored]
    status = POSSIBLE_DUPLICATE if result_rows else NO_DUPLICATE_FOUND
    grievance.duplicate_detection_status = status
    _record_audit(db, models_module, grievance.grievance_id, status, len(result_rows))
    return {
        "status": status,
        "candidates": result_rows,
        "time_window_days": resolved_config.time_window_days,
        "candidate_threshold": resolved_config.candidate_threshold,
    }


def confirm_related_incident(
    db: Any,
    models_module: Any,
    candidate: Any,
    *,
    reviewer_id: str,
    reason: str,
) -> Any:
    if candidate.review_status == DISMISSED_DUPLICATE_CANDIDATE:
        raise ValueError("A dismissed candidate cannot be confirmed.")

    if candidate.review_status != CONFIRMED_RELATED_INCIDENT:
        group_models = models_module.IncidentGroup
        relation_model = models_module.ComplaintIncidentRelation
        member_ids = [candidate.original_grievance_id, candidate.matched_grievance_id]
        relations = (
            db.query(relation_model)
            .filter(relation_model.grievance_id.in_(member_ids))
            .all()
        )
        group_pks = list(dict.fromkeys(relation.incident_group_pk for relation in relations))
        if group_pks:
            group = (
                db.query(group_models)
                .filter(group_models.id == group_pks[0])
                .with_for_update()
                .one()
            )
            for other_group_pk in group_pks[1:]:
                db.query(relation_model).filter(
                    relation_model.incident_group_pk == other_group_pk
                ).update(
                    {"incident_group_pk": group.id},
                    synchronize_session=False,
                )
        else:
            group = group_models(group_id=f"INC-{uuid4().hex[:8].upper()}", created_by=reviewer_id)
            db.add(group)
            db.flush()

        for grievance_id in member_ids:
            relation = (
                db.query(relation_model)
                .filter(relation_model.grievance_id == grievance_id)
                .first()
            )
            if relation is None:
                db.add(
                    relation_model(
                        incident_group_pk=group.id,
                        grievance_id=grievance_id,
                    )
                )
            elif relation.incident_group_pk != group.id:
                relation.incident_group_pk = group.id

        candidate.review_status = CONFIRMED_RELATED_INCIDENT
        candidate.reviewer_id = reviewer_id
        candidate.decision_reason = reason
        candidate.decided_at = datetime.now(timezone.utc)

    db.add(
        models_module.AuditLog(
            action="DUPLICATE_RELATIONSHIP_CONFIRMED",
            entity_type="duplicate_candidate",
            entity_id=str(candidate.id),
            performed_by=reviewer_id,
            details=reason,
            status="SUCCESS",
        )
    )
    return candidate


def dismiss_candidate(candidate: Any, models_module: Any, *, reviewer_id: str, reason: str) -> Any:
    if candidate.review_status == CONFIRMED_RELATED_INCIDENT:
        raise ValueError("A confirmed relationship cannot be dismissed.")
    if candidate.review_status != DISMISSED_DUPLICATE_CANDIDATE:
        candidate.review_status = DISMISSED_DUPLICATE_CANDIDATE
        candidate.reviewer_id = reviewer_id
        candidate.decision_reason = reason
        candidate.decided_at = datetime.now(timezone.utc)
    return candidate
