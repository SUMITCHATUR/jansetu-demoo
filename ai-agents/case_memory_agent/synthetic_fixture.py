from __future__ import annotations

import threading
from typing import Any

from .embeddings import EmbeddingProvider, get_embedding_provider
from .rag import retrieve_historical_cases
from .schemas import CaseMemoryResult, HistoricalGrievanceRecordInput
from .vector_store import ChromaCaseMemoryStore


SYNTHETIC_FIXTURE_COLLECTION = "synthetic_demo_case_memory_fixture"
SYNTHETIC_FIXTURE_REFERENCE = "synthetic-observability-fixture-v1"

SYNTHETIC_HISTORICAL_FIXTURES: tuple[dict[str, Any], ...] = (
    {
        "source_grievance_id": "SYNTH-HIST-ROAD-001",
        "complaint_text": (
            "Synthetic precedent: severe potholes damaging road surface near Ward 4 market "
            "junction and slowing local traffic."
        ),
        "category": "Road Damage",
        "subcategory": "Potholes",
        "department": "Public Works Department",
        "location": "Ward 4",
        "submission_date": "2026-01-08",
        "resolution_date": "2026-01-10",
        "status": "Resolved",
        "resolution": (
            "Synthetic resolution: Cold-mix asphalt patching completed and safety cones "
            "cleared within 48 hours."
        ),
        "sensitive": False,
        "dataset_reference": SYNTHETIC_FIXTURE_REFERENCE,
        "language": "English",
        "extra_metadata": {
            "identity_hiding": False,
            "data_origin": "SYNTHETIC_DEMO",
        },
    },
    {
        "source_grievance_id": "SYNTH-HIST-ROAD-002",
        "complaint_text": (
            "Synthetic precedent: road surface craters and water-logged potholes along Ward 4 "
            "market approach road."
        ),
        "category": "Road Damage",
        "subcategory": "Potholes",
        "department": "Public Works Department",
        "location": "Ward 4",
        "submission_date": "2026-01-19",
        "resolution_date": "2026-01-22",
        "status": "Resolved",
        "resolution": (
            "Synthetic resolution: Damaged asphalt milled and resurfaced with compacted "
            "bitumen layer by municipal works crew."
        ),
        "sensitive": False,
        "dataset_reference": SYNTHETIC_FIXTURE_REFERENCE,
        "language": "English",
        "extra_metadata": {
            "identity_hiding": False,
            "data_origin": "SYNTHETIC_DEMO",
        },
    },
    {
        "source_grievance_id": "SYNTH-HIST-ROAD-003",
        "complaint_text": (
            "Synthetic precedent: recurring road damage and pothole erosion near municipal "
            "market road shoulder."
        ),
        "category": "Road Damage",
        "subcategory": "Potholes",
        "department": "Public Works Department",
        "location": "Ward 4",
        "submission_date": "2026-02-05",
        "resolution_date": "2026-02-08",
        "status": "Resolved",
        "resolution": (
            "Synthetic resolution: Aggregate sub-base stabilized, potholes filled, and "
            "roadside drainage grate cleared."
        ),
        "sensitive": False,
        "dataset_reference": SYNTHETIC_FIXTURE_REFERENCE,
        "language": "English",
        "extra_metadata": {
            "identity_hiding": False,
            "data_origin": "SYNTHETIC_DEMO",
        },
    },
    {
        "source_grievance_id": "SYNTH-HIST-001",
        "complaint_text": (
            "Synthetic precedent: streetlight outage and electrical maintenance needed along "
            "main feeder lane."
        ),
        "category": "Street Lighting and Electricity",
        "subcategory": "Streetlight Outage",
        "department": "Electricity Distribution Department",
        "location": "Ward 4",
        "submission_date": "2026-01-14",
        "resolution_date": "2026-01-15",
        "status": "Resolved",
        "resolution": (
            "Synthetic resolution: Replaced faulty LED driver unit and restored feeder "
            "timer relay."
        ),
        "sensitive": False,
        "dataset_reference": SYNTHETIC_FIXTURE_REFERENCE,
        "language": "English",
        "extra_metadata": {
            "identity_hiding": False,
            "data_origin": "SYNTHETIC_DEMO",
        },
    },
    {
        "source_grievance_id": "SYNTH-HIST-002",
        "complaint_text": (
            "Synthetic precedent: streetlight malfunction near a public facility entrance "
            "causing dark approach path."
        ),
        "category": "Street Lighting and Electricity",
        "subcategory": "Streetlight Malfunction",
        "department": "Electricity Distribution Department",
        "location": "Ward 4",
        "submission_date": "2026-01-27",
        "resolution_date": "2026-01-28",
        "status": "Resolved",
        "resolution": (
            "Synthetic resolution: Repaired pole junction wiring and verified dusk-to-dawn "
            "illumination."
        ),
        "sensitive": False,
        "dataset_reference": SYNTHETIC_FIXTURE_REFERENCE,
        "language": "English",
        "extra_metadata": {
            "identity_hiding": False,
            "data_origin": "SYNTHETIC_DEMO",
        },
    },
    {
        "source_grievance_id": "SYNTH-HIST-003",
        "complaint_text": (
            "Synthetic precedent: streetlight repair and pole inspection request at "
            "community crossing."
        ),
        "category": "Street Lighting and Electricity",
        "subcategory": "Streetlight Repair",
        "department": "Electricity Distribution Department",
        "location": "Ward 4",
        "submission_date": "2026-02-11",
        "resolution_date": "2026-02-12",
        "status": "Resolved",
        "resolution": (
            "Synthetic resolution: Completed electrical pole inspection, replaced luminaire "
            "fixture, and closed synthetic test ticket."
        ),
        "sensitive": False,
        "dataset_reference": SYNTHETIC_FIXTURE_REFERENCE,
        "language": "English",
        "extra_metadata": {
            "identity_hiding": False,
            "data_origin": "SYNTHETIC_DEMO",
        },
    },
)

_FIXTURE_LOCK = threading.Lock()
_EPHEMERAL_CLIENT: Any | None = None
_INDEXED_BY_MODEL: set[str] = set()


def _get_ephemeral_store(embedder: EmbeddingProvider) -> ChromaCaseMemoryStore:
    """Return an isolated in-memory Chroma store (never touches persistent Chroma)."""
    global _EPHEMERAL_CLIENT
    import chromadb

    with _FIXTURE_LOCK:
        if _EPHEMERAL_CLIENT is None:
            _EPHEMERAL_CLIENT = chromadb.EphemeralClient()
        store = ChromaCaseMemoryStore(
            persist_dir="./ephemeral_synthetic_fixture",
            collection_name=SYNTHETIC_FIXTURE_COLLECTION,
            client=_EPHEMERAL_CLIENT,
        )
        if embedder.model_name not in _INDEXED_BY_MODEL or store.count() != len(
            SYNTHETIC_HISTORICAL_FIXTURES
        ):
            store.reset_collection()
            records = [
                HistoricalGrievanceRecordInput.model_validate(item)
                for item in SYNTHETIC_HISTORICAL_FIXTURES
            ]
            store.upsert_records(records, embedder=embedder, dataset_id=9999)
            _INDEXED_BY_MODEL.add(embedder.model_name)
        return store


def seed_synthetic_case_memory_db(db: Any, models_module: Any) -> None:
    """Populate synthetic historical fixtures into a disposable in-memory SQLAlchemy DB."""
    if db is None or models_module is None:
        return
    DatasetModel = models_module.HistoricalGrievanceDataset
    RecordModel = models_module.HistoricalGrievanceRecord
    existing = (
        db.query(RecordModel)
        .filter(
            RecordModel.source_grievance_id.in_(
                [item["source_grievance_id"] for item in SYNTHETIC_HISTORICAL_FIXTURES]
            )
        )
        .count()
    )
    if existing == len(SYNTHETIC_HISTORICAL_FIXTURES):
        return

    dataset = DatasetModel(
        dataset_name="Synthetic Observability Fixture Case Memory (Not Official)",
        source_format="json",
        dataset_reference=SYNTHETIC_FIXTURE_REFERENCE,
        record_count=len(SYNTHETIC_HISTORICAL_FIXTURES),
        indexed_count=len(SYNTHETIC_HISTORICAL_FIXTURES),
        embedding_model=None,
        raw_payload=list(SYNTHETIC_HISTORICAL_FIXTURES),
        field_mapping=None,
        imported_by="Synthetic Demo",
        is_active=True,
    )
    db.add(dataset)
    db.flush()

    for item in SYNTHETIC_HISTORICAL_FIXTURES:
        db.add(
            RecordModel(
                dataset_id=dataset.id,
                source_grievance_id=item["source_grievance_id"],
                complaint_text=item["complaint_text"],
                masked_complaint_text=item["complaint_text"],
                category=item["category"],
                subcategory=item["subcategory"],
                department=item["department"],
                location=item["location"],
                submission_date=item["submission_date"],
                resolution_date=item["resolution_date"],
                status=item["status"],
                resolution=item["resolution"],
                masked_resolution=item["resolution"],
                sensitive=False,
                dataset_reference=item["dataset_reference"],
                language=item["language"],
                extra_metadata=item["extra_metadata"],
                indexed_in_chroma=True,
            )
        )
    db.flush()


def run_synthetic_case_memory_retrieval(
    *,
    db: Any,
    models_module: Any,
    query_text: str,
    grievance_id: str | None = None,
    query_language: str | None = "English",
    location: str | None = None,
    embedder: EmbeddingProvider | None = None,
    top_k: int = 3,
    similarity_threshold: float = 0.25,
) -> CaseMemoryResult:
    """Execute genuine embedding-based retrieval over the isolated synthetic fixture store."""
    seed_synthetic_case_memory_db(db, models_module)
    active_embedder = embedder or get_embedding_provider()
    ephemeral_store = _get_ephemeral_store(active_embedder)
    return retrieve_historical_cases(
        db=db,
        models_module=models_module,
        query_text=query_text,
        grievance_id=grievance_id,
        query_language=query_language,
        location=location,
        top_k=top_k,
        similarity_threshold=similarity_threshold,
        include_sensitive=False,
        generate_summary=False,
        store=ephemeral_store,
        embedder=active_embedder,
    )
