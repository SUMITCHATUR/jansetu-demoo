from __future__ import annotations

import copy
from dataclasses import dataclass
import math
import os
from typing import Literal, Sequence
import weakref

from .embeddings import EmbeddingProvider
from .organizer_dataset import (
    OrganizerDatasetError,
    OrganizerDatasetOptInRequired,
    OrganizerPack,
    load_approved_organizer_pack_for_judging,
)


DEFAULT_TOP_K = 5
DEFAULT_SIMILARITY_THRESHOLD = 0.25
_APPROVED_STATUSES = {
    "closed": "Closed",
    "in progress": "In Progress",
    "resolved": "Resolved",
    "submitted": "Submitted",
}
_APPROVED_PRIORITIES = {
    "critical": "CRITICAL",
    "high": "HIGH",
    "low": "LOW",
    "medium": "MEDIUM",
}


@dataclass(frozen=True)
class OrganizerMemoryMatch:
    record_key: str
    source_grievance_id: str
    dataset_reference: str
    category_id: str
    category: str
    subcategory: str
    status: str
    priority: str
    similarity_score: float
    advisory_only: Literal[True] = True


@dataclass(frozen=True)
class OrganizerMemoryResult:
    matches: tuple[OrganizerMemoryMatch, ...]
    top_k: int
    similarity_threshold: float
    embedding_model: str
    category_id: str
    category: str
    subcategory: str
    advisory_only: Literal[True] = True


_PROVIDER_RESULTS: dict[
    int,
    tuple[
        weakref.ReferenceType[OrganizerMemoryResult],
        OrganizerMemoryResult,
    ],
] = {}


def _register_provider_result(
    result: OrganizerMemoryResult,
) -> OrganizerMemoryResult:
    identity = id(result)
    snapshot = copy.deepcopy(result)

    def discard(reference: weakref.ReferenceType[OrganizerMemoryResult]) -> None:
        entry = _PROVIDER_RESULTS.get(identity)
        if entry is not None and entry[0] is reference:
            _PROVIDER_RESULTS.pop(identity, None)

    _PROVIDER_RESULTS[identity] = (weakref.ref(result, discard), snapshot)
    return result


def _is_provider_result(result: object) -> bool:
    """Check provider origin and snapshot integrity; not a same-process security boundary."""
    entry = _PROVIDER_RESULTS.get(id(result))
    return (
        isinstance(result, OrganizerMemoryResult)
        and entry is not None
        and entry[0]() is result
        and result == entry[1]
    )


@dataclass(frozen=True)
class _IndexedOrganizerRecord:
    record_key: str
    source_grievance_id: str
    dataset_reference: str
    category_id: str
    category: str
    subcategory: str
    status: str
    priority: str
    vector: tuple[float, ...]


class OrganizerJudgingCaseMemoryProvider:
    """Judging-only advisory retrieval over approved organizer records in memory."""

    def __init__(
        self,
        *,
        embedder: EmbeddingProvider,
        opt_in: bool = False,
        top_k: int = DEFAULT_TOP_K,
        similarity_threshold: float = DEFAULT_SIMILARITY_THRESHOLD,
    ) -> None:
        _require_judging_opt_in(opt_in)
        if embedder is None or not callable(getattr(embedder, "encode", None)):
            raise OrganizerDatasetError(
                "An injected embedding provider with encode() is required."
            )
        model_name = getattr(embedder, "model_name", None)
        if not isinstance(model_name, str) or not model_name.strip():
            raise OrganizerDatasetError(
                "The injected embedding provider must identify its model."
            )
        if type(top_k) is not int or not 1 <= top_k <= 20:
            raise ValueError("top_k must be an integer from 1 to 20.")
        if (
            isinstance(similarity_threshold, bool)
            or not isinstance(similarity_threshold, (int, float))
            or not 0.0 <= similarity_threshold <= 1.0
        ):
            raise ValueError("similarity_threshold must be between 0 and 1.")

        pack = load_approved_organizer_pack_for_judging(opt_in=True)
        if (
            not isinstance(pack, OrganizerPack)
            or not pack.approval_verified
            or not pack.judging_loader_verified
        ):
            raise OrganizerDatasetError(
                "The judging-only loader returned a pack without valid provenance."
            )

        self._pack = pack
        self._embedder = embedder
        self._top_k = top_k
        self._similarity_threshold = float(similarity_threshold)
        self._embedding_model = model_name
        self._records = self._index_eligible_records(pack, embedder)

    @staticmethod
    def _index_eligible_records(
        pack: OrganizerPack,
        embedder: EmbeddingProvider,
    ) -> tuple[_IndexedOrganizerRecord, ...]:
        eligible: list[tuple[str, str, str, str, str, str, str, str]] = []
        for record in pack.history:
            category = pack.categories_by_id.get(record.category_id)
            if category is None:
                raise OrganizerDatasetError(
                    "Organizer history references a category missing from the approved pack."
                )
            if (
                record.is_protected
                or category.sensitive
                or category.identity_hiding
            ):
                continue
            if (
                record.category != category.category
                or record.subcategory != category.subcategory
            ):
                raise OrganizerDatasetError(
                    "Organizer history categorical metadata does not match its approved category."
                )
            status = _APPROVED_STATUSES.get(record.status.casefold())
            priority = _APPROVED_PRIORITIES.get(record.priority.casefold())
            if status is None or priority is None:
                raise OrganizerDatasetError(
                    "Organizer history contains unsupported status or priority metadata."
                )
            eligible.append(
                (
                    f"Category: {category.category}",
                    f"Subcategory: {category.subcategory}",
                    f"Status: {status}",
                    f"Priority: {priority}",
                    record.grievance_id,
                    category.category_id,
                    category.category,
                    category.subcategory,
                )
            )

        documents = [
            "\n".join((category_line, subcategory_line, status_line, priority_line))
            for (
                category_line,
                subcategory_line,
                status_line,
                priority_line,
                _source_grievance_id,
                _category_id,
                _category,
                _subcategory,
            ) in eligible
        ]
        if not documents:
            return ()

        vectors = _validate_vectors(
            # Only approved categorical metadata is passed to the embedder.
            # Complaint, resolution, feedback and location fields are never read here.
            embedder.encode(documents),
            expected_count=len(documents),
        )
        dataset_reference = f"{pack.dataset_id}:{pack.version}"
        return tuple(
            _IndexedOrganizerRecord(
                record_key=f"organizer:{pack.dataset_id}:{source_grievance_id}",
                source_grievance_id=source_grievance_id,
                dataset_reference=dataset_reference,
                category_id=category_id,
                category=category,
                subcategory=subcategory,
                status=status_line[len("Status: ") :],
                priority=priority_line[len("Priority: ") :],
                vector=vector,
            )
            for (
                (
                    _category_line,
                    _subcategory_line,
                    status_line,
                    priority_line,
                    source_grievance_id,
                    category_id,
                    category,
                    subcategory,
                ),
                vector,
            ) in zip(eligible, vectors, strict=True)
        )

    def retrieve(
        self,
        *,
        category_id: str,
        category: str,
        subcategory: str,
        status: str | None = None,
        priority: str | None = None,
        top_k: int | None = None,
    ) -> OrganizerMemoryResult:
        _require_judging_opt_in(opt_in=True)
        result_limit = self._top_k if top_k is None else top_k
        if type(result_limit) is not int or not 1 <= result_limit <= 20:
            raise ValueError("top_k must be an integer from 1 to 20.")

        if (
            not isinstance(category_id, str)
            or not isinstance(category, str)
            or not isinstance(subcategory, str)
        ):
            raise OrganizerDatasetError(
                "The organizer retrieval selection does not match the approved pack."
            )
        selected_category = self._pack.categories_by_id.get(category_id)
        if (
            selected_category is None
            or category != selected_category.category
            or subcategory != selected_category.subcategory
        ):
            raise OrganizerDatasetError(
                "The organizer retrieval selection does not match the approved pack."
            )
        if selected_category.sensitive or selected_category.identity_hiding:
            raise OrganizerDatasetError(
                "Protected organizer categories cannot be retrieved."
            )

        selected_records = tuple(
            record
            for record in self._records
            if record.category_id == category_id
            and record.category == category
            and record.subcategory == subcategory
        )
        query = self._canonical_query(
            category=selected_category.category,
            subcategory=selected_category.subcategory,
            status=status,
            priority=priority,
        )
        if query is None or not selected_records:
            return self._result(
                (),
                result_limit,
                category_id=category_id,
                category=category,
                subcategory=subcategory,
            )

        query_vector = _validate_vectors(
            self._embedder.encode([query]),
            expected_count=1,
        )[0]
        if len(query_vector) != len(selected_records[0].vector):
            raise OrganizerDatasetError(
                "Query embedding dimensions do not match the in-memory organizer index."
            )

        scored = [
            (max(0.0, min(1.0, _cosine_similarity(query_vector, item.vector))), item)
            for item in selected_records
        ]
        scored = [
            (score, item)
            for score, item in scored
            if score >= self._similarity_threshold
        ]
        scored.sort(key=lambda pair: (-pair[0], pair[1].record_key))
        matches = tuple(
            OrganizerMemoryMatch(
                record_key=item.record_key,
                source_grievance_id=item.source_grievance_id,
                dataset_reference=item.dataset_reference,
                category_id=item.category_id,
                category=item.category,
                subcategory=item.subcategory,
                status=item.status,
                priority=item.priority,
                similarity_score=round(score, 4),
            )
            for score, item in scored[:result_limit]
        )
        return self._result(
            matches,
            result_limit,
            category_id=category_id,
            category=category,
            subcategory=subcategory,
        )

    def _canonical_query(
        self,
        *,
        category: str,
        subcategory: str | None,
        status: str | None,
        priority: str | None,
    ) -> str | None:
        if not isinstance(category, str):
            return None
        requested_category = _normalized(category)
        categories = {
            record.category
            for record in self._records
            if _normalized(record.category) == requested_category
        }
        if len(categories) != 1:
            return None
        canonical_category = next(iter(categories))
        parts = [f"Category: {canonical_category}"]

        if subcategory is not None:
            if not isinstance(subcategory, str):
                return None
            subcategories = {
                record.subcategory
                for record in self._records
                if record.category == canonical_category
                and _normalized(record.subcategory) == _normalized(subcategory)
            }
            if len(subcategories) != 1:
                return None
            parts.append(f"Subcategory: {next(iter(subcategories))}")

        if status is not None:
            canonical_status = _APPROVED_STATUSES.get(
                _normalized(status)
            )
            if canonical_status is None:
                return None
            parts.append(f"Status: {canonical_status}")

        if priority is not None:
            canonical_priority = _APPROVED_PRIORITIES.get(
                _normalized(priority)
            )
            if canonical_priority is None:
                return None
            parts.append(f"Priority: {canonical_priority}")
        return "\n".join(parts)

    def _result(
        self,
        matches: tuple[OrganizerMemoryMatch, ...],
        top_k: int,
        *,
        category_id: str,
        category: str,
        subcategory: str,
    ) -> OrganizerMemoryResult:
        return _register_provider_result(
            OrganizerMemoryResult(
                matches=matches,
                top_k=top_k,
                similarity_threshold=self._similarity_threshold,
                embedding_model=self._embedding_model,
                category_id=category_id,
                category=category,
                subcategory=subcategory,
            )
        )


def _require_judging_opt_in(opt_in: bool) -> None:
    if os.getenv("JANSETU_EXECUTION_MODE", "").strip().upper() != "JUDGING_MODE":
        raise OrganizerDatasetError(
            "Organizer judging memory requires JANSETU_EXECUTION_MODE=JUDGING_MODE."
        )
    if os.getenv("JUDGING_ORGANIZER_PACK_ENABLED", "").strip().lower() != "true":
        raise OrganizerDatasetOptInRequired(
            "Judging organizer pack integration is disabled."
        )
    if opt_in is not True:
        raise OrganizerDatasetOptInRequired(
            "Organizer judging memory requires explicit opt-in."
        )


def _normalized(value: str) -> str:
    return " ".join(value.split()).casefold()


def _validate_vectors(
    vectors: Sequence[Sequence[float]],
    *,
    expected_count: int,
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
