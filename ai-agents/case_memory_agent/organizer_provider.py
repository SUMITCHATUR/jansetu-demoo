from __future__ import annotations

from datetime import datetime, timezone
import math
import os
from typing import Any, Sequence

from .embeddings import EmbeddingProvider
from .importer import mask_historical_pii
from .organizer_dataset import (
    OrganizerDatasetError,
    OrganizerDatasetOptInRequired,
    OrganizerHistoryRecord,
    OrganizerPack,
)
from .schemas import CaseMemoryMatch, CaseMemoryResult


DEFAULT_ORGANIZER_PROVIDER_ENABLED = False
DEFAULT_TOP_K = 5
DEFAULT_SIMILARITY_THRESHOLD = 0.25


class OrganizerProviderDisabled(OrganizerDatasetOptInRequired):
    """Raised when the opt-in in-memory organizer provider is disabled."""


class OrganizerPackRetrievalProvider:
    """Ephemeral advisory retriever over approved, non-protected organizer records."""

    def __init__(
        self,
        pack: OrganizerPack,
        *,
        enabled: bool = DEFAULT_ORGANIZER_PROVIDER_ENABLED,
        embedder: EmbeddingProvider | None = None,
        top_k: int = DEFAULT_TOP_K,
        similarity_threshold: float = DEFAULT_SIMILARITY_THRESHOLD,
    ) -> None:
        _reject_judging_mode()
        if enabled is not True:
            raise OrganizerProviderDisabled(
                "Organizer Case Memory provider is off by default; enable it explicitly."
            )
        if not pack.approval_verified:
            raise OrganizerDatasetError(
                "The organizer pack must be loaded from its approved manifest."
            )
        if embedder is None:
            raise OrganizerDatasetError(
                "An explicit in-memory-compatible embedding provider is required."
            )
        if type(top_k) is not int or not 1 <= top_k <= 20:
            raise ValueError("top_k must be an integer from 1 to 20.")
        if (
            isinstance(similarity_threshold, bool)
            or not isinstance(similarity_threshold, (int, float))
            or not 0.0 <= similarity_threshold <= 1.0
        ):
            raise ValueError("similarity_threshold must be between 0 and 1.")

        self._pack = pack
        self._embedder = embedder
        self._top_k = top_k
        self._similarity_threshold = float(similarity_threshold)
        self._excluded_count = pack.protected_history_count
        self._records = tuple(record for record in pack.history if not record.is_protected)
        self._documents = tuple(self._document(record) for record in self._records)
        vectors = embedder.encode(self._documents)
        self._vectors = _validate_vectors(vectors, expected_count=len(self._records))
        self._dimensions = len(self._vectors[0]) if self._vectors else 0

    def __call__(
        self,
        *,
        db: Any = None,
        grievance: Any = None,
        policy_input: Any = None,
    ) -> CaseMemoryResult:
        _reject_judging_mode()
        del db
        safe_query = _canonical_category_query(
            self._pack, getattr(policy_input, "suggested_category", None)
        )
        query_language = getattr(policy_input, "detected_language", None)
        grievance_id = getattr(grievance, "grievance_id", None)

        if not safe_query or not self._records:
            return self._result(
                query_text=safe_query,
                query_language=query_language,
                grievance_id=grievance_id,
                matches=[],
                history_status="NO_MATCHING_CASES",
            )

        query_vector = _validate_vectors(
            self._embedder.encode([safe_query]),
            expected_count=1,
        )[0]
        if len(query_vector) != self._dimensions:
            raise OrganizerDatasetError(
                "Query embedding dimensions do not match the approved pack index."
            )

        scored: list[tuple[float, OrganizerHistoryRecord]] = []
        for record, vector in zip(self._records, self._vectors, strict=True):
            score = max(0.0, min(1.0, _cosine_similarity(query_vector, vector)))
            if score >= self._similarity_threshold:
                scored.append((score, record))
        scored.sort(key=lambda item: (-item[0], item[1].grievance_id))
        matches = [
            _to_match(
                record,
                score,
                self._pack.departments_by_id[record.department_id].department_name,
            )
            for score, record in scored[: self._top_k]
        ]
        return self._result(
            query_text=safe_query,
            query_language=query_language,
            grievance_id=grievance_id,
            matches=matches,
            history_status="RETRIEVED" if matches else "NO_MATCHING_CASES",
        )

    @staticmethod
    def _document(record: OrganizerHistoryRecord) -> str:
        parts = [
            f"Category: {record.category}",
            f"Subcategory: {record.subcategory}",
            f"Status: {record.status}",
            f"Priority: {record.priority}",
        ]
        return "\n".join(parts)

    def _result(
        self,
        *,
        query_text: str,
        query_language: str | None,
        grievance_id: str | None,
        matches: list[CaseMemoryMatch],
        history_status: str,
    ) -> CaseMemoryResult:
        return CaseMemoryResult(
            history_status=history_status,
            grievance_id=grievance_id,
            query_text=query_text,
            query_language=query_language,
            embedding_model=self._embedder.model_name,
            similarity_threshold=self._similarity_threshold,
            top_k=self._top_k,
            matched_count=len(matches),
            sensitive_excluded_count=self._excluded_count,
            pii_masked=True,
            matches=matches,
            contextual_summary=None,
            summary_model=None,
            advisory_only=True,
            message="Approved synthetic organizer history is advisory context only.",
            retrieved_at=datetime.now(timezone.utc),
        )


def _canonical_category_query(pack: OrganizerPack, suggested_category: Any) -> str:
    if not isinstance(suggested_category, str):
        return ""
    requested = " ".join(suggested_category.split()).casefold()
    if not requested:
        return ""

    categories = {
        row.category
        for row in pack.categories_by_id.values()
        if " ".join(row.category.split()).casefold() == requested
    }
    if len(categories) == 1:
        return f"Category: {next(iter(categories))}"

    subcategories = {
        (row.category, row.subcategory)
        for row in pack.categories_by_id.values()
        if " ".join(row.subcategory.split()).casefold() == requested
    }
    if len(subcategories) == 1:
        category, subcategory = next(iter(subcategories))
        return f"Category: {category}\nSubcategory: {subcategory}"
    return ""


def _reject_judging_mode() -> None:
    if os.getenv("JANSETU_EXECUTION_MODE", "").strip().upper() == "JUDGING_MODE":
        raise OrganizerDatasetError(
            "Organizer Case Memory retrieval is prohibited in JUDGING_MODE."
        )


def _validate_vectors(
    vectors: Sequence[Sequence[float]], *, expected_count: int
) -> tuple[tuple[float, ...], ...]:
    if len(vectors) != expected_count:
        raise OrganizerDatasetError("Embedding provider returned an invalid vector count.")
    normalized: list[tuple[float, ...]] = []
    dimension: int | None = None
    for vector in vectors:
        values = tuple(float(value) for value in vector)
        if not values or any(not math.isfinite(value) for value in values):
            raise OrganizerDatasetError("Embedding provider returned an invalid vector.")
        if dimension is None:
            dimension = len(values)
        elif len(values) != dimension:
            raise OrganizerDatasetError("Embedding dimensions are inconsistent.")
        normalized.append(values)
    return tuple(normalized)


def _cosine_similarity(left: Sequence[float], right: Sequence[float]) -> float:
    if len(left) != len(right):
        raise OrganizerDatasetError("Embedding dimensions are inconsistent.")
    left_norm = math.sqrt(sum(value * value for value in left))
    right_norm = math.sqrt(sum(value * value for value in right))
    if left_norm == 0.0 or right_norm == 0.0:
        return 0.0
    dot = sum(a * b for a, b in zip(left, right, strict=True))
    return dot / (left_norm * right_norm)


def _to_match(
    record: OrganizerHistoryRecord, score: float, department_name: str
) -> CaseMemoryMatch:
    return CaseMemoryMatch(
        historical_grievance_id=record.grievance_id,
        dataset_reference="hackfusion4-organizer-pack-v1",
        similarity_score=round(score, 4),
        complaint_details=mask_historical_pii(record.complaint_text) or "",
        previous_resolution=mask_historical_pii(record.resolution_text),
        category=record.category,
        subcategory=record.subcategory,
        department=department_name,
        location=", ".join(
            part
            for part in (
                record.broad_location_taluka,
                record.broad_location_locality,
            )
            if part
        ),
        submission_date=record.submission_date,
        resolution_date=record.resolution_date,
        status=record.status,
        sensitive=False,
        identity_hiding=False,
    )
