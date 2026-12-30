from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import threading
from typing import Any

from .config import get_case_memory_config
from .embeddings import EmbeddingProvider, get_embedding_provider
from .importer import mask_historical_pii, normalize_historical_status
from .schemas import HistoricalGrievanceRecordInput


COLLECTION_NAME = "historical_grievances"
DEMO_COLLECTION_NAME = "historical_grievances_synthetic"


@dataclass
class VectorQueryCandidate:
    source_grievance_id: str
    similarity_score: float
    document: str
    metadata: dict[str, Any]


class VectorStoreUnavailableError(RuntimeError):
    """Raised when the historical vector index cannot be queried reliably."""


def build_index_document(record: HistoricalGrievanceRecordInput | dict[str, Any]) -> str:
    """
    Build clean, PII-masked document text for vector indexing so multilingual complaint text
    and verified domain context are searchable without storing raw personal identifiers.
    """
    if isinstance(record, HistoricalGrievanceRecordInput):
        raw = record.model_dump()
    else:
        raw = dict(record)

    masked_complaint = mask_historical_pii(str(raw.get("complaint_text") or "").strip()) or ""
    parts = [masked_complaint]
    if raw.get("category"):
        parts.append(f"Category: {raw['category']}")
    if raw.get("subcategory"):
        parts.append(f"Subcategory: {raw['subcategory']}")
    if raw.get("location"):
        parts.append(f"Location: {raw['location']}")
    return "\n".join(part for part in parts if part)


def deterministic_vector_id(dataset_id: int | None, source_grievance_id: str) -> str:
    source_id = source_grievance_id.strip()
    return f"historical-{dataset_id}-{source_id}" if dataset_id is not None else source_id


def build_chroma_metadata(
    record: HistoricalGrievanceRecordInput | dict[str, Any],
    dataset_id: int | None = None,
) -> dict[str, Any]:
    raw = record.model_dump() if isinstance(record, HistoricalGrievanceRecordInput) else dict(record)
    extra = raw.get("extra_metadata") or {}
    source_origin = str(extra.get("data_origin") or "")
    normalized_origin = (
        "synthetic"
        if source_origin.strip().lower().startswith("synthetic")
        else source_origin.strip().lower()
    )
    identity_hiding = extra.get(
        "identity_hiding",
        extra.get("identity_hiding_required", False),
    )

    metadata: dict[str, Any] = {
        "source_grievance_id": str(raw["source_grievance_id"]).strip(),
        "category_id": str(extra.get("category_id") or ""),
        "category": str(raw.get("category") or ""),
        "subcategory": str(raw.get("subcategory") or ""),
        "department_id": str(extra.get("department_id") or ""),
        "department": str(raw.get("department") or ""),
        "broad_location_taluka": str(extra.get("broad_location_taluka") or ""),
        "broad_location_locality": str(extra.get("broad_location_locality") or ""),
        "location": str(raw.get("location") or ""),
        "submission_date": str(raw.get("submission_date") or ""),
        "resolution_date": str(raw.get("resolution_date") or ""),
        "status": normalize_historical_status(raw.get("status")),
        "sensitive": bool(raw.get("sensitive", False)),
        "identity_hiding": _metadata_flag(identity_hiding),
        "data_origin": normalized_origin,
        "source_data_origin": source_origin,
        "dataset_reference": str(raw.get("dataset_reference") or ""),
        "language": str(raw.get("language") or ""),
    }
    if dataset_id is not None:
        metadata["historical_dataset_id"] = int(dataset_id)
    return metadata


def _metadata_flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"true", "1", "yes", "y"}


class ChromaCaseMemoryStore:
    """Persistent ChromaDB vector store wrapper for historical grievances."""

    def __init__(
        self,
        persist_dir: str | None = None,
        collection_name: str | None = None,
        client: Any = None,
    ) -> None:
        config = get_case_memory_config()
        self.persist_dir = persist_dir or config.chroma_persist_dir
        self.collection_name = collection_name or config.chroma_collection_name
        self._client = client

    def _get_client(self):
        if self._client is not None:
            return self._client
        import chromadb

        Path(self.persist_dir).mkdir(parents=True, exist_ok=True)
        self._client = chromadb.PersistentClient(path=self.persist_dir)
        return self._client

    def _get_collection(self):
        client = self._get_client()
        return client.get_or_create_collection(
            name=self.collection_name,
            metadata={"hnsw:space": "cosine"},
        )

    def count(self) -> int:
        try:
            return int(self._get_collection().count())
        except Exception as exc:
            raise VectorStoreUnavailableError(
                "The historical vector index count is unavailable."
            ) from exc

    def reset_collection(self) -> None:
        client = self._get_client()
        try:
            client.delete_collection(name=self.collection_name)
        except Exception:
            pass

    def upsert_records(
        self,
        records: list[HistoricalGrievanceRecordInput | dict[str, Any]],
        embedder: EmbeddingProvider | None = None,
        *,
        dataset_id: int | None = None,
    ) -> int:
        if not records:
            return 0

        ids: list[str] = []
        documents: list[str] = []
        metadatas: list[dict[str, Any]] = []

        for item in records:
            raw = item.model_dump() if isinstance(item, HistoricalGrievanceRecordInput) else dict(item)
            gid = str(raw["source_grievance_id"]).strip()
            ids.append(deterministic_vector_id(dataset_id, gid))
            documents.append(build_index_document(raw))
            metadatas.append(build_chroma_metadata(item, dataset_id=dataset_id))

        try:
            provider = embedder or get_embedding_provider()
            collection = self._get_collection()
            embeddings = provider.encode(documents)
            collection.upsert(
                ids=ids,
                documents=documents,
                embeddings=embeddings,
                metadatas=metadatas,
            )
        except Exception as exc:
            raise VectorStoreUnavailableError(
                "Historical vectors could not be indexed."
            ) from exc
        return len(ids)

    def query(
        self,
        query_text: str,
        top_k: int = 3,
        include_sensitive: bool = False,
        category_filter: str | None = None,
        embedder: EmbeddingProvider | None = None,
    ) -> list[VectorQueryCandidate]:
        try:
            collection = self._get_collection()
            total_count = int(collection.count())
        except Exception as exc:
            raise VectorStoreUnavailableError(
                "The historical vector index is unavailable."
            ) from exc
        if total_count == 0:
            return []

        try:
            provider = embedder or get_embedding_provider()
            query_vec = provider.encode([query_text])
        except Exception as exc:
            raise VectorStoreUnavailableError(
                "Historical query embedding could not be generated."
            ) from exc
        if not query_vec:
            raise VectorStoreUnavailableError(
                "Historical query embedding was empty."
            )

        where_clauses: list[dict[str, Any]] = []
        if not include_sensitive:
            where_clauses.append({"sensitive": False})
            if self.collection_name.endswith("_synthetic"):
                where_clauses.append({"identity_hiding": False})
        if category_filter:
            where_clauses.append({"category": category_filter})

        where: dict[str, Any] | None = None
        if len(where_clauses) == 1:
            where = where_clauses[0]
        elif len(where_clauses) > 1:
            where = {"$and": where_clauses}

        n_results = max(1, min(top_k, total_count))
        try:
            raw_res = collection.query(
                query_embeddings=query_vec,
                n_results=n_results,
                where=where,
                include=["documents", "metadatas", "distances"],
            )
        except Exception as exc:
            raise VectorStoreUnavailableError(
                "The historical vector search failed."
            ) from exc

        ids_list = (raw_res.get("ids") or [[]])[0]
        docs_list = (raw_res.get("documents") or [[]])[0]
        metas_list = (raw_res.get("metadatas") or [[]])[0]
        dists_list = (raw_res.get("distances") or [[]])[0]

        candidates: list[VectorQueryCandidate] = []
        for idx, gid in enumerate(ids_list):
            meta = metas_list[idx] if idx < len(metas_list) and metas_list[idx] else {}
            if not include_sensitive and bool(meta.get("sensitive", False)):
                continue
            if (
                not include_sensitive
                and self.collection_name.endswith("_synthetic")
                and _metadata_flag(meta.get("identity_hiding", True))
            ):
                continue
            distance = float(dists_list[idx]) if idx < len(dists_list) else 1.0
            similarity = max(0.0, min(1.0, 1.0 - distance))
            doc = docs_list[idx] if idx < len(docs_list) and docs_list[idx] else ""
            candidates.append(
                VectorQueryCandidate(
                    source_grievance_id=str(meta.get("source_grievance_id") or gid),
                    similarity_score=round(similarity, 4),
                    document=doc,
                    metadata=meta,
                )
            )
        return candidates


_STORE_OVERRIDE: ChromaCaseMemoryStore | None = None
_STORE_CACHE_LOCK = threading.Lock()
_STORE_CACHE: dict[tuple[str, str], ChromaCaseMemoryStore] = {}


def set_vector_store_override(store: ChromaCaseMemoryStore | None) -> None:
    """Used in tests to isolate ChromaDB storage to a temporary folder or fake store."""
    global _STORE_OVERRIDE
    _STORE_OVERRIDE = store


def clear_vector_store_cache() -> None:
    """Clear cached ChromaCaseMemoryStore instances (used in tests)."""
    with _STORE_CACHE_LOCK:
        _STORE_CACHE.clear()


def get_vector_store(persist_dir: str | None = None) -> ChromaCaseMemoryStore:
    if _STORE_OVERRIDE is not None:
        return _STORE_OVERRIDE
    config = get_case_memory_config()
    resolved_dir = str(Path(persist_dir or config.chroma_persist_dir).resolve())
    collection_name = config.chroma_collection_name
    cache_key = (resolved_dir, collection_name)
    with _STORE_CACHE_LOCK:
        cached = _STORE_CACHE.get(cache_key)
        if cached is None:
            cached = ChromaCaseMemoryStore(
                persist_dir=persist_dir or config.chroma_persist_dir,
                collection_name=collection_name,
            )
            _STORE_CACHE[cache_key] = cached
        return cached


def warmup_vector_store(persist_dir: str | None = None) -> int:
    """Warm the cached Chroma persistent client and return the current vector count."""
    store = get_vector_store(persist_dir=persist_dir)
    return store.count()
