import json
import math
import os
from pathlib import Path
import sys

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_AI_AGENTS_DIR = _BACKEND_DIR.parent / "ai-agents"
for _p in (str(_BACKEND_DIR), str(_AI_AGENTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import models  # noqa: E402
import case_memory_agent.config as case_memory_config  # noqa: E402
import case_memory_agent.rag as case_memory_rag  # noqa: E402
from case_memory_agent.embeddings import set_embedding_provider_override  # noqa: E402
from case_memory_agent.vector_store import (  # noqa: E402
    ChromaCaseMemoryStore,
    DEMO_COLLECTION_NAME,
    VectorStoreUnavailableError,
    set_vector_store_override,
)
from case_memory_agent.config import get_case_memory_config  # noqa: E402
from case_memory_agent.schemas import HistoricalGrievanceRecordInput  # noqa: E402
from case_memory_agent.importer import HistoricalDatasetImportError  # noqa: E402
from database import Base, get_db  # noqa: E402
from conftest import (  # noqa: E402
    authorize_test_admin,
    get_admin_grievance,
    post_confirmed_grievance,
)
from main import app  # noqa: E402

TEST_ADMIN_API_KEY = "test-admin-secret"


@pytest.fixture(autouse=True)
def isolate_case_memory_config_env(tmp_path, monkeypatch):
    backend_env = tmp_path / ".env.test"
    backend_env.write_text(
        "DB_NAME=jansetu_test\n"
        "CHROMA_PERSIST_DIR=./chroma_data\n"
        "CHROMA_COLLECTION_NAME=historical_grievances\n",
        encoding="utf-8",
    )
    demo_env = tmp_path / ".env.demo.test"
    demo_env.write_text(
        "DB_NAME=jansetu_demo\n"
        "CHROMA_PERSIST_DIR=./chroma_data_demo\n"
        "CHROMA_COLLECTION_NAME=historical_grievances_synthetic\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(case_memory_config, "BACKEND_ENV_PATH", backend_env)
    monkeypatch.setattr(case_memory_config, "DEMO_ENV_PATH", demo_env)


class DeterministicMultilingualTestEmbedder:
    """
    Deterministic unit-normalized semantic cluster embedder for fast offline unit tests
    against real ChromaDB PersistentClient. Concept dimensions cover English, Hindi, Marathi,
    and Romanized equivalents while keeping unrelated topics orthogonal.
    """

    model_name = "test-multilingual-cluster-embedder"

    CONCEPT_GROUPS = [
        ("water", "paani", "pani", "pipeline", "leakage", "पाणी", "पाण्या", "पानी", "पाणीपुरवठा", "पाइपलाइन", "जल", "गळती", "नळ", "नल"),
        ("road", "pothole", "potholes", "sadak", "गड्ढे", "खड्डे", "रस्ता", "सड़क"),
        ("electricity", "streetlight", "light", "bijli", "वीज", "बिजली", "दिवा", "बत्ती"),
        ("vigilance", "bribe", "corruption", "extortion", "रिश्वत", "लाच", "भ्रष्टाचार"),
        ("garbage", "sanitation", "drain", "कचरा", "गटार", "सफाई"),
    ]

    def encode(self, texts):
        vectors = []
        for text in texts:
            lowered = str(text or "").lower()
            vec = [0.0] * 16
            matched_concept = False
            for idx, terms in enumerate(self.CONCEPT_GROUPS):
                hits = sum(1 for term in terms if term in lowered)
                if hits > 0:
                    vec[idx] += 2.0 + 0.3 * hits
                    matched_concept = True
            # Location overlap boost dimensions
            for loc_idx, loc in enumerate(("ward 4", "ward 7", "shastri nagar", "mg road", "ward 12"), start=8):
                if loc in lowered:
                    vec[loc_idx] += 0.35
            if not matched_concept:
                # Deterministic hash bucket outside concept range (dims 13..15) so unrelated queries are orthogonal
                bucket = 13 + (sum(ord(ch) for ch in lowered) % 3)
                vec[bucket] = 1.0
            norm = math.sqrt(sum(x * x for x in vec)) or 1.0
            vectors.append([x / norm for x in vec])
        return vectors


def _synthetic_master_json() -> str:
    return json.dumps(
        [
            {
                "category_id": "CAT001",
                "category": "Water Supply",
                "subcategory": "Pipeline & Supply",
                "department_id": "DEP001",
                "department": "Water Department",
                "jurisdiction": ["Ward 4", "Ward 7", "Shastri Nagar"],
                "sla_days": 3,
                "sensitive": False,
                "identity_hiding_required": False,
                "keywords": ["water", "pipeline", "paani", "पाणी"],
            },
            {
                "category_id": "CAT003",
                "category": "Vigilance & Corruption",
                "department_id": "DEP003",
                "department": "District Vigilance Cell",
                "jurisdiction": ["All"],
                "sla_days": 2,
                "sensitive": True,
                "identity_hiding_required": True,
                "keywords": ["bribe", "corruption"],
            },
        ]
    )


def _synthetic_historical_records() -> list[dict]:
    return [
        {
            "source_grievance_id": "HIST-EN-001",
            "complaint_text": "Severe drinking water pipeline leakage and no water supply in Ward 4 near Shastri Nagar. Citizen: Ramesh Patil, +91 9876543210, ramesh@example.com, Aadhaar 1234 5678 9012.",
            "category": "Water Supply",
            "subcategory": "Pipeline & Supply",
            "department": "Water Department",
            "location": "Ward 4",
            "submission_date": "2026-01-10",
            "resolution_date": "2026-01-12",
            "status": "Resolved",
            "resolution": "Replaced burst 150mm main valve in Ward 4 and restored morning pressure. Contacted via 9876543210.",
            "sensitive": False,
            "dataset_reference": "synthetic_history_2026.json",
            "language": "English",
        },
        {
            "source_grievance_id": "HIST-HI-002",
            "complaint_text": "वार्ड 7 में चार दिनों से पीने का पानी नहीं आ रहा है और नल की पाइप लाइन फूट गई है।",
            "category": "Water Supply",
            "subcategory": "No Water Supply",
            "department": "Water Department",
            "location": "Ward 7",
            "submission_date": "2026-02-04",
            "resolution_date": "2026-02-06",
            "status": "Resolved",
            "resolution": "मुख्य वितरण लाइन की मरम्मत कर शाम को जल आपूर्ति बहाल की गई।",
            "sensitive": False,
            "dataset_reference": "synthetic_history_2026.json",
            "language": "Hindi",
        },
        {
            "source_grievance_id": "HIST-MR-003",
            "complaint_text": "माझ्या भागात पाणीपुरवठा बंद आहे आणि मुख्य नळाला गळती लागली आहे.",
            "category": "Water Supply",
            "subcategory": "Pipeline Leakage",
            "department": "Water Department",
            "location": "Ward 4",
            "submission_date": "2026-02-14",
            "resolution_date": "2026-02-15",
            "status": "Resolved",
            "resolution": "वॉर्ड ४ मधील मुख्य पाइपलाइन दुरुस्त करून पाणीपुरवठा सुरू करण्यात आला.",
            "sensitive": False,
            "dataset_reference": "synthetic_history_2026.json",
            "language": "Marathi",
        },
        {
            "source_grievance_id": "HIST-RD-004",
            "complaint_text": "Deep potholes on MG Road causing traffic hazard near bus stop.",
            "category": "Roads & Potholes",
            "department": "Public Works Department",
            "location": "MG Road",
            "submission_date": "2026-01-20",
            "resolution_date": "2026-01-25",
            "status": "Resolved",
            "resolution": "Cold-mix asphalt patching completed overnight.",
            "sensitive": False,
            "dataset_reference": "synthetic_history_2026.json",
            "language": "English",
        },
        {
            "source_grievance_id": "HIST-SENS-005",
            "complaint_text": "Ward contractor demanded bribe to clear water connection file. Confidential informant Suresh PAN ABCDE1234F.",
            "category": "Vigilance & Corruption",
            "department": "District Vigilance Cell",
            "location": "Ward 4",
            "submission_date": "2026-03-01",
            "resolution_date": "2026-03-03",
            "status": "Resolved",
            "resolution": "Trap laid by Vigilance unit and contractor suspended.",
            "sensitive": True,
            "dataset_reference": "synthetic_history_2026.json",
            "language": "English",
        },
    ]


def test_case_memory_demo_config_isolation(monkeypatch):
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    try:
        config = get_case_memory_config()
        assert config.chroma_persist_dir.endswith("backend\\chroma_data_demo") or config.chroma_persist_dir.endswith("backend/chroma_data_demo")
        assert config.chroma_collection_name == "historical_grievances_synthetic"
    finally:
        for key in ("DB_NAME", "CHROMA_PERSIST_DIR", "CHROMA_COLLECTION_NAME"):
            os.environ.pop(key, None)


def test_case_memory_production_config_remains_separate(monkeypatch):
    monkeypatch.delenv("JANSETU_DEMO_MODE", raising=False)
    monkeypatch.setenv("CHROMA_PERSIST_DIR", "./chroma_data")
    monkeypatch.setenv("CHROMA_COLLECTION_NAME", "historical_grievances")
    try:
        config = get_case_memory_config()
        assert config.chroma_persist_dir.endswith("backend\\chroma_data") or config.chroma_persist_dir.endswith("backend/chroma_data")
        assert config.chroma_collection_name == "historical_grievances"
    finally:
        for key in ("CHROMA_PERSIST_DIR", "CHROMA_COLLECTION_NAME"):
            os.environ.pop(key, None)


def test_case_memory_demo_rejects_production_path(monkeypatch, tmp_path):
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    invalid_env = tmp_path / ".env.demo"
    invalid_env.write_text(
        "DB_NAME=jansetu_demo\n"
        "CHROMA_PERSIST_DIR=./chroma_data\n"
        "CHROMA_COLLECTION_NAME=historical_grievances_synthetic\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(case_memory_config, "DEMO_ENV_PATH", invalid_env)
    try:
        with pytest.raises(RuntimeError, match="outside backend/chroma_data_demo"):
            get_case_memory_config()
    finally:
        for key in ("DB_NAME", "CHROMA_PERSIST_DIR", "CHROMA_COLLECTION_NAME"):
            os.environ.pop(key, None)


@pytest.fixture()
def rag_env(tmp_path, monkeypatch):
    db_file = tmp_path / "test_case_memory.db"
    test_engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )

    # Test-only SQLite compatibility for the production PostgreSQL safety check.
    @event.listens_for(test_engine, "connect")
    def _register_test_database_name(dbapi_connection, _connection_record):
        dbapi_connection.create_function(
            "current_database", 0, lambda: "jansetu_demo"
        )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)
    Base.metadata.create_all(bind=test_engine)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    monkeypatch.setenv("ADMIN_API_KEY", TEST_ADMIN_API_KEY)
    monkeypatch.setenv("RAG_SIMILARITY_THRESHOLD", "0.45")
    monkeypatch.setenv("RAG_TOP_K", "3")
    monkeypatch.setenv("RAG_USE_GEMINI_SUMMARY", "false")

    chroma_dir = tmp_path / "chroma_store"
    store = ChromaCaseMemoryStore(persist_dir=str(chroma_dir))
    embedder = DeterministicMultilingualTestEmbedder()
    set_embedding_provider_override(embedder)
    set_vector_store_override(store)

    with TestClient(app) as client:
        auth_headers = authorize_test_admin(client, TestingSessionLocal)
        yield {
            "client": client,
            "headers": auth_headers,
            "SessionLocal": TestingSessionLocal,
            "store": store,
            "embedder": embedder,
        }

    set_embedding_provider_override(None)
    set_vector_store_override(None)
    app.dependency_overrides.clear()


def _import_default_history(env):
    res = env["client"].post(
        "/admin/case-memory/import",
        headers=env["headers"],
        json={
            "dataset_name": "District Historical Archive 2026",
            "source_format": "json",
            "dataset_reference": "synthetic_history_2026.json",
            "imported_by": "District Admin",
            "replace_existing": True,
            "records": _synthetic_historical_records(),
        },
    )
    assert res.status_code == 201, res.text
    return res.json()


# 1. Missing historical dataset returns HISTORY_DATA_UNAVAILABLE
def test_missing_historical_dataset_returns_unavailable(rag_env):
    status_res = rag_env["client"].get("/case-memory/status")
    assert status_res.status_code == 200
    status_body = status_res.json()
    assert status_body["history_available"] is False
    assert status_body["history_status"] == "HISTORY_DATA_UNAVAILABLE"

    search_res = rag_env["client"].post(
        "/case-memory/search",
        json={"query_text": "No water supply in Ward 4"},
    )
    assert search_res.status_code == 200
    body = search_res.json()
    assert body["history_status"] == "HISTORY_DATA_UNAVAILABLE"
    assert body["matched_count"] == 0
    assert body["matches"] == []


# 2. CSV historical import & validation
def test_csv_historical_import_and_validation(rag_env):
    csv_text = (
        "ticket_id,description,category,location,resolution,is_sensitive,status\n"
        "CSV-101,Broken water pipeline near Ward 4 market,Water Supply,Ward 4,Main valve replaced,false,Resolved\n"
        "CSV-102,No streetlight working on Station Road,Electricity,Station Road,Replaced LED lamp fixture,false,Resolved\n"
    )
    import_res = rag_env["client"].post(
        "/admin/case-memory/import",
        headers=rag_env["headers"],
        json={
            "dataset_name": "CSV Archive Import",
            "source_format": "csv",
            "dataset_reference": "archive_q1.csv",
            "raw_text": csv_text,
        },
    )
    assert import_res.status_code == 201
    data = import_res.json()
    assert data["imported_count"] == 2
    assert data["indexed_count"] == 2

    status_body = rag_env["client"].get("/admin/case-memory/status").json()
    assert status_body["history_available"] is True
    assert status_body["total_historical_records"] == 2
    assert status_body["indexed_vector_count"] == 2


def test_database_only_import_preserves_source_metadata_and_is_idempotent(rag_env, monkeypatch):
    def unexpected_chroma_access(*args, **kwargs):
        pytest.fail("Database-only historical imports must not initialize ChromaDB or embeddings.")

    monkeypatch.setattr(case_memory_rag, "get_case_memory_config", unexpected_chroma_access)
    monkeypatch.setattr(case_memory_rag, "get_embedding_provider", unexpected_chroma_access)
    monkeypatch.setattr(case_memory_rag, "get_vector_store", unexpected_chroma_access)

    source_records = [
        {
            "grievance_id": "SYNTH-DB-ONLY-001",
            "complaint_text": "Water line repair requested; citizen phone 9876543210.",
            "broad_location_taluka": "Bhokar",
            "broad_location_locality": "Bhokar Town",
            "status": "",
            "identity_hiding": "True",
            "sensitive": "False",
            "priority": "HIGH",
            "sla_days": "4",
            "citizen_feedback": "Synthetic feedback sample.",
            "ai_auto_closed": "False",
        }
    ]
    payload = {
        "dataset_name": "Synthetic Database-Only Archive",
        "source_format": "json",
        "dataset_reference": "datasets\\organizer_pack\\synthetic_database_only.json",
        "field_mapping": {
            "source_grievance_id": "grievance_id",
            "complaint_text": "complaint_text",
            "status": "status",
        },
        "index_in_chroma": False,
        "reject_existing_id_conflicts": True,
        "require_iso_dates": True,
        "records": source_records,
    }

    first = rag_env["client"].post(
        "/admin/case-memory/import",
        headers=rag_env["headers"],
        json=payload,
    )
    assert first.status_code == 201, first.text
    assert first.json()["imported_count"] == 1
    assert first.json()["indexed_count"] == 0
    assert first.json()["embedding_model"] is None

    with rag_env["SessionLocal"]() as db:
        dataset = db.query(models.HistoricalGrievanceDataset).one()
        record = db.query(models.HistoricalGrievanceRecord).one()
        assert dataset.raw_payload == source_records
        assert dataset.record_count == 1
        assert dataset.indexed_count == 0
        assert dataset.embedding_model is None
        assert record.indexed_in_chroma is False
        assert record.status == "UNKNOWN"
        assert record.location == "Bhokar, Bhokar Town"
        assert record.masked_complaint_text.endswith("[PHONE_REDACTED].")
        assert record.extra_metadata["identity_hiding"] is True
        assert record.extra_metadata["source_identity_hiding"] == "True"
        assert record.extra_metadata["source_status"] == ""
        assert record.extra_metadata["priority"] == "HIGH"
        assert record.extra_metadata["sla_days"] == "4"
        assert record.extra_metadata["citizen_feedback"] == "Synthetic feedback sample."
        assert record.extra_metadata["broad_location_taluka"] == "Bhokar"
        assert record.extra_metadata["broad_location_locality"] == "Bhokar Town"

    repeated_payload = {
        **payload,
        "dataset_reference": payload["dataset_reference"].replace("\\", "/"),
    }
    repeated = rag_env["client"].post(
        "/admin/case-memory/import",
        headers=rag_env["headers"],
        json=repeated_payload,
    )
    assert repeated.status_code == 201, repeated.text
    assert repeated.json()["imported_count"] == 0
    assert repeated.json()["skipped_duplicates"] == 1
    assert repeated.json()["indexed_count"] == 0

    conflict_payload = {
        **payload,
        "dataset_name": "Different Synthetic Archive",
        "records": [
            {
                **source_records[0],
                "complaint_text": "Conflicting content for an existing source ID.",
            }
        ],
    }
    conflict = rag_env["client"].post(
        "/admin/case-memory/import",
        headers=rag_env["headers"],
        json=conflict_payload,
    )
    assert conflict.status_code == 400
    with rag_env["SessionLocal"]() as db:
        assert db.query(models.HistoricalGrievanceDataset).count() == 1
        assert db.query(models.HistoricalGrievanceRecord).count() == 1


def test_synthetic_chroma_upsert_has_dataset_ids_and_privacy_filters(tmp_path):
    store = ChromaCaseMemoryStore(
        persist_dir=str(tmp_path / "synthetic_vectors"),
        collection_name=DEMO_COLLECTION_NAME,
    )
    embedder = DeterministicMultilingualTestEmbedder()
    common_metadata = {
        "category_id": "C021",
        "department_id": "D012",
        "broad_location_taluka": "Bhokar",
        "broad_location_locality": "Bhokar Town",
        "data_origin": "SYNTHETIC_DEMO",
    }
    records = [
        HistoricalGrievanceRecordInput(
            source_grievance_id="SYNTH-VECTOR-PUBLIC",
            complaint_text="Water pipeline repair in Bhokar; phone 9876543210.",
            category="Transport",
            subcategory="Public transport",
            department="Transport Department",
            location="Bhokar, Bhokar Town",
            status="Resolved",
            extra_metadata={**common_metadata, "identity_hiding": False},
        ),
        HistoricalGrievanceRecordInput(
            source_grievance_id="SYNTH-VECTOR-HIDDEN",
            complaint_text="Water pipeline repair in Bhokar with identity protection.",
            category="Transport",
            subcategory="Public transport",
            department="Transport Department",
            location="Bhokar, Bhokar Town",
            status="Resolved",
            extra_metadata={**common_metadata, "identity_hiding": True},
        ),
        HistoricalGrievanceRecordInput(
            source_grievance_id="SYNTH-VECTOR-SENSITIVE",
            complaint_text="Water pipeline repair in Bhokar with confidential handling.",
            category="Transport",
            subcategory="Public transport",
            department="Transport Department",
            location="Bhokar, Bhokar Town",
            status="Resolved",
            sensitive=True,
            extra_metadata={**common_metadata, "identity_hiding": False},
        ),
    ]

    assert store.upsert_records(records, embedder=embedder, dataset_id=42) == 3
    collection = store._get_collection()
    stored = collection.get(include=["documents", "metadatas"])
    assert collection.count() == 3
    stored_by_id = dict(zip(stored["ids"], zip(stored["documents"], stored["metadatas"])))
    public_vector_id = "historical-42-SYNTH-VECTOR-PUBLIC"
    public_document, public_metadata = stored_by_id[public_vector_id]
    assert "9876543210" not in public_document
    assert "[PHONE_REDACTED]" in public_document
    assert public_metadata["historical_dataset_id"] == 42
    assert public_metadata["category_id"] == "C021"
    assert public_metadata["department_id"] == "D012"
    assert public_metadata["broad_location_taluka"] == "Bhokar"
    assert public_metadata["broad_location_locality"] == "Bhokar Town"
    assert public_metadata["data_origin"] == "synthetic"
    assert public_metadata["source_data_origin"] == "SYNTHETIC_DEMO"

    public_results = store.query(
        "Water pipeline repair in Bhokar",
        top_k=3,
        include_sensitive=False,
        embedder=embedder,
    )
    assert [match.source_grievance_id for match in public_results] == ["SYNTH-VECTOR-PUBLIC"]
    admin_results = store.query(
        "Water pipeline repair in Bhokar",
        top_k=3,
        include_sensitive=True,
        embedder=embedder,
    )
    assert {match.source_grievance_id for match in admin_results} == {
        "SYNTH-VECTOR-PUBLIC",
        "SYNTH-VECTOR-HIDDEN",
        "SYNTH-VECTOR-SENSITIVE",
    }

    assert store.upsert_records(records, embedder=embedder, dataset_id=42) == 3
    assert collection.count() == 3


def test_synthetic_indexer_fails_closed_outside_demo_mode(monkeypatch):
    monkeypatch.setattr(case_memory_rag, "is_demo_mode", lambda: False)
    with pytest.raises(HistoricalDatasetImportError, match="JANSETU_DEMO_MODE=true"):
        case_memory_rag.index_historical_dataset(object(), object())


def test_demo_reindex_uses_safe_dataset_upsert(monkeypatch):
    call = {}

    def safe_index(db, models_module, **kwargs):
        call.update(kwargs)
        return {
            "indexed_count": 800,
            "embedding_model": "synthetic-test-model",
        }

    monkeypatch.setattr(case_memory_rag, "is_demo_mode", lambda: True)
    monkeypatch.setattr(case_memory_rag, "index_historical_dataset", safe_index)
    result = case_memory_rag.reindex_historical_records(
        object(),
        object(),
        performed_by="test",
        store="demo-store",
        embedder="test-embedder",
    )

    assert call == {
        "dataset_id": 1,
        "expected_record_count": 800,
        "store": "demo-store",
        "embedder": "test-embedder",
    }
    assert result["reindexed_count"] == 800
    assert "without resetting" in result["message"]


def test_historical_iso_date_validation_is_opt_in(rag_env):
    response = rag_env["client"].post(
        "/admin/case-memory/validate",
        headers=rag_env["headers"],
        json={
            "dataset_name": "Invalid Date Archive",
            "require_iso_dates": True,
            "records": [
                {
                    "source_grievance_id": "SYNTH-INVALID-DATE-001",
                    "complaint_text": "Synthetic historical complaint with an invalid date.",
                    "submission_date": "2025-02-31",
                }
            ],
        },
    )
    assert response.status_code == 200
    report = response.json()
    assert report["valid"] is False
    assert report["errors"][0]["field"] == "submission_date"


# 3. JSON historical import with custom field_mapping
def test_json_historical_import_with_custom_field_mapping(rag_env):
    records = [
        {
            "legacy_code": "LEG-500",
            "citizen_narrative": "Water supply contamination reported in Sector 9.",
            "action_taken": "Flushed overhead tank and chlorinated main line.",
            "dept_title": "Water Department",
            "area_name": "Sector 9",
        }
    ]
    res = rag_env["client"].post(
        "/admin/case-memory/import",
        headers=rag_env["headers"],
        json={
            "dataset_name": "Legacy Portal Export",
            "source_format": "json",
            "dataset_reference": "legacy_export.json",
            "field_mapping": {
                "source_grievance_id": "legacy_code",
                "complaint_text": "citizen_narrative",
                "resolution": "action_taken",
                "department": "dept_title",
                "location": "area_name",
            },
            "records": records,
        },
    )
    assert res.status_code == 201
    assert res.json()["imported_count"] == 1

    search_res = rag_env["client"].post(
        "/case-memory/search",
        json={"query_text": "Contaminated water supply in Sector 9"},
    ).json()
    assert search_res["history_status"] == "RETRIEVED"
    assert search_res["matches"][0]["historical_grievance_id"] == "LEG-500"
    assert search_res["matches"][0]["previous_resolution"] == "Flushed overhead tank and chlorinated main line."


def test_historical_import_keeps_missing_and_unknown_statuses_reviewable(rag_env):
    with rag_env["SessionLocal"]() as db:
        dataset = models.HistoricalGrievanceDataset(
            dataset_name="Pre-existing Archive",
            source_format="json",
            record_count=1,
        )
        db.add(dataset)
        db.flush()
        db.add(
            models.HistoricalGrievanceRecord(
                dataset_id=dataset.id,
                source_grievance_id="HIST-EXISTING-001",
                complaint_text="Existing historical complaint text.",
                masked_complaint_text="Existing historical complaint text.",
                status="Legacy source status",
            )
        )
        db.add(
            models.HistoricalGrievanceRecord(
                dataset_id=dataset.id,
                source_grievance_id="HIST-MODEL-DEFAULT",
                complaint_text="Model default historical complaint.",
                masked_complaint_text="Model default historical complaint.",
            )
        )
        db.commit()
        existing_dataset_id = dataset.id

    records = [
        {
            "source_grievance_id": "HIST-MISSING-STATUS",
            "complaint_text": "Missing historical status should remain unknown.",
        },
        {
            "source_grievance_id": "HIST-NULL-STATUS",
            "complaint_text": "Null historical status should remain unknown.",
            "status": None,
        },
        {
            "source_grievance_id": "HIST-BLANK-STATUS",
            "complaint_text": "Blank historical status should remain unknown.",
            "status": "   ",
        },
        {
            "source_grievance_id": "HIST-VALID-STATUS",
            "complaint_text": "Valid resolved historical status stays unchanged.",
            "status": "Resolved",
        },
        {
            "source_grievance_id": "HIST-UNKNOWN-STATUS",
            "complaint_text": "Unrecognized historical status stays identifiable.",
            "status": "Closed by legacy portal",
        },
        {
            "source_grievance_id": "HIST-EXISTING-001",
            "complaint_text": "Duplicate must not overwrite an existing record.",
        },
    ]
    response = rag_env["client"].post(
        "/admin/case-memory/import",
        headers=rag_env["headers"],
        json={
            "dataset_name": "Status Integrity Archive",
            "source_format": "json",
            "records": records,
        },
    )

    assert response.status_code == 201, response.text
    assert response.json()["imported_count"] == 5
    assert response.json()["skipped_duplicates"] == 1

    with rag_env["SessionLocal"]() as db:
        stored = {
            record.source_grievance_id: record.status
            for record in db.query(models.HistoricalGrievanceRecord).all()
        }
        assert stored["HIST-MISSING-STATUS"] == "UNKNOWN"
        assert stored["HIST-NULL-STATUS"] == "UNKNOWN"
        assert stored["HIST-BLANK-STATUS"] == "UNKNOWN"
        assert stored["HIST-VALID-STATUS"] == "Resolved"
        assert stored["HIST-UNKNOWN-STATUS"] == "Closed by legacy portal"
        assert stored["HIST-EXISTING-001"] == "Legacy source status"
        assert stored["HIST-MODEL-DEFAULT"] == "UNKNOWN"

        imported_dataset = (
            db.query(models.HistoricalGrievanceDataset)
            .filter_by(dataset_name="Status Integrity Archive")
            .one()
        )
        assert imported_dataset.raw_payload == records
        assert db.query(models.HistoricalGrievanceDataset).filter_by(
            id=existing_dataset_id
        ).one().record_count == 1

    indexed = rag_env["store"]._get_collection().get(
        ids=[
            "HIST-MISSING-STATUS",
            "HIST-NULL-STATUS",
            "HIST-BLANK-STATUS",
            "HIST-VALID-STATUS",
            "HIST-UNKNOWN-STATUS",
        ],
        include=["metadatas"],
    )
    indexed_statuses = {
        metadata["source_grievance_id"]: metadata["status"]
        for metadata in indexed["metadatas"]
    }
    assert indexed_statuses["HIST-MISSING-STATUS"] == "UNKNOWN"
    assert indexed_statuses["HIST-NULL-STATUS"] == "UNKNOWN"
    assert indexed_statuses["HIST-BLANK-STATUS"] == "UNKNOWN"
    assert indexed_statuses["HIST-VALID-STATUS"] == "Resolved"
    assert indexed_statuses["HIST-UNKNOWN-STATUS"] == "Closed by legacy portal"


# 4. Invalid historical data validation rejection
def test_invalid_historical_dataset_rejection(rag_env):
    bad_records = [
        {"source_grievance_id": "", "complaint_text": "hi"},
    ]
    val_res = rag_env["client"].post(
        "/admin/case-memory/validate",
        headers=rag_env["headers"],
        json={
            "dataset_name": "Broken Dataset",
            "source_format": "json",
            "records": bad_records,
        },
    )
    assert val_res.status_code == 200
    report = val_res.json()
    assert report["valid"] is False
    assert len(report["errors"]) >= 1

    imp_res = rag_env["client"].post(
        "/admin/case-memory/import",
        headers=rag_env["headers"],
        json={
            "dataset_name": "Broken Dataset",
            "source_format": "json",
            "records": bad_records,
        },
    )
    assert imp_res.status_code == 400


# 5. Duplicate prevention on import
def test_duplicate_prevention_on_historical_import(rag_env):
    _import_default_history(rag_env)

    # Re-import without replace_existing containing existing ID HIST-EN-001 and one new ID HIST-NEW-099
    dup_res = rag_env["client"].post(
        "/admin/case-memory/import",
        headers=rag_env["headers"],
        json={
            "dataset_name": "Incremental Import",
            "source_format": "json",
            "replace_existing": False,
            "records": [
                {
                    "source_grievance_id": "HIST-EN-001",
                    "complaint_text": "Duplicate water pipeline complaint",
                    "sensitive": False,
                },
                {
                    "source_grievance_id": "HIST-NEW-099",
                    "complaint_text": "Potholes on Ward 12 bridge approach road.",
                    "resolution": "Scheduled PWD asphalt patch.",
                    "sensitive": False,
                },
            ],
        },
    )
    assert dup_res.status_code == 201
    body = dup_res.json()
    assert body["imported_count"] == 1
    assert body["skipped_duplicates"] >= 1
    assert rag_env["store"].count() == 6


# 6. English semantic retrieval
def test_english_semantic_retrieval(rag_env):
    _import_default_history(rag_env)
    res = rag_env["client"].post(
        "/case-memory/search",
        json={"query_text": "Severe pipeline leakage and no drinking water in Ward 4"},
    ).json()
    assert res["history_status"] == "RETRIEVED"
    assert res["matched_count"] >= 1
    ids = [m["historical_grievance_id"] for m in res["matches"]]
    assert "HIST-EN-001" in ids


# 7. Hindi semantic retrieval
def test_hindi_semantic_retrieval(rag_env):
    _import_default_history(rag_env)
    res = rag_env["client"].post(
        "/case-memory/search",
        json={"query_text": "मेरे वार्ड 7 में 4 दिन से पानी नहीं आ रहा है।", "query_language": "Hindi"},
    ).json()
    assert res["history_status"] == "RETRIEVED"
    ids = [m["historical_grievance_id"] for m in res["matches"]]
    assert "HIST-HI-002" in ids


# 8. Marathi semantic retrieval
def test_marathi_semantic_retrieval(rag_env):
    _import_default_history(rag_env)
    res = rag_env["client"].post(
        "/case-memory/search",
        json={"query_text": "आमच्या वॉर्ड ४ मध्ये पाण्याची पाइपलाइन फुटली आहे.", "query_language": "Marathi"},
    ).json()
    assert res["history_status"] == "RETRIEVED"
    ids = [m["historical_grievance_id"] for m in res["matches"]]
    assert "HIST-MR-003" in ids


# 9. Cross-language semantic retrieval (Romanized Hindi query retrieving Marathi record)
def test_cross_language_semantic_retrieval(rag_env):
    _import_default_history(rag_env)
    res = rag_env["client"].post(
        "/case-memory/search",
        json={"query_text": "Mere area mein 4 din se paani nahi aa raha hai", "top_k": 3},
    ).json()
    assert res["history_status"] == "RETRIEVED"
    ids = [m["historical_grievance_id"] for m in res["matches"]]
    assert "HIST-MR-003" in ids
    assert "HIST-HI-002" in ids


# 10. Similarity threshold filtering
def test_similarity_threshold_filtering(rag_env):
    _import_default_history(rag_env)
    # Require near-exact 0.999 similarity -> only exact-ish or 0 matches survive
    res = rag_env["client"].post(
        "/case-memory/search",
        json={
            "query_text": "Road potholes on MG Road",
            "similarity_threshold": 0.9999,
        },
    ).json()
    for m in res["matches"]:
        assert m["similarity_score"] >= 0.9999


# 11. No matching cases above threshold
def test_no_matching_cases_status(rag_env):
    _import_default_history(rag_env)
    res = rag_env["client"].post(
        "/case-memory/search",
        json={
            "query_text": "Municipal tax assessment portal certificate download issue",
            "similarity_threshold": 0.65,
        },
    ).json()
    assert res["history_status"] == "NO_MATCHING_CASES"
    assert res["matched_count"] == 0
    assert res["matches"] == []


def test_vector_index_count_failure_is_unavailable_and_does_not_trigger_reindex(
    rag_env,
    monkeypatch,
):
    _import_default_history(rag_env)

    def fail_count():
        raise VectorStoreUnavailableError("test-only vector index failure")

    def fail_reindex(*_args, **_kwargs):
        pytest.fail("A failed vector index count must not trigger automatic reindexing.")

    monkeypatch.setattr(rag_env["store"], "count", fail_count)
    monkeypatch.setattr(case_memory_rag, "reindex_historical_records", fail_reindex)

    response = rag_env["client"].post(
        "/case-memory/search",
        json={"query_text": "Water pipeline leakage in Ward 4"},
    )

    assert response.status_code == 200
    result = response.json()
    assert result["history_status"] == "HISTORY_DATA_UNAVAILABLE"
    assert result["matched_count"] == 0
    assert result["matches"] == []
    assert "no historical cases were used" in result["message"].lower()


def test_vector_query_failure_is_unavailable_not_no_matches(rag_env, monkeypatch):
    _import_default_history(rag_env)

    def fail_query(**_kwargs):
        raise VectorStoreUnavailableError("test-only vector query failure")

    monkeypatch.setattr(rag_env["store"], "query", fail_query)

    response = rag_env["client"].post(
        "/case-memory/search",
        json={"query_text": "Water pipeline leakage in Ward 4"},
    )

    assert response.status_code == 200
    result = response.json()
    assert result["history_status"] == "HISTORY_DATA_UNAVAILABLE"
    assert result["matched_count"] == 0
    assert result["matches"] == []
    assert result["history_status"] != "NO_MATCHING_CASES"
    assert "no historical cases were used" in result["message"].lower()


def test_case_memory_index_status_reports_vector_store_failure(rag_env, monkeypatch):
    _import_default_history(rag_env)

    def fail_count():
        raise VectorStoreUnavailableError("test-only vector index failure")

    monkeypatch.setattr(rag_env["store"], "count", fail_count)

    response = rag_env["client"].get(
        "/case-memory/status",
        headers=rag_env["headers"],
    )

    assert response.status_code == 200
    status = response.json()
    assert status["history_available"] is False
    assert status["history_status"] == "HISTORY_DATA_UNAVAILABLE"
    assert "retrieval health could not be verified" in status["message"].lower()


# 12. Sensitive historical records excluded unless an authenticated admin opts in
def test_sensitive_historical_records_excluded_from_public_retrieval(rag_env):
    _import_default_history(rag_env)

    unauthenticated = rag_env["client"].post(
        "/case-memory/search",
        headers={"Authorization": ""},
        json={"query_text": "Contractor demanded bribe to clear water connection file"},
    )
    assert unauthenticated.status_code == 401

    safe_res = rag_env["client"].post(
        "/case-memory/search",
        headers=rag_env["headers"],
        json={"query_text": "Contractor demanded bribe to clear water connection file"},
    )
    assert safe_res.status_code == 200
    safe_body = safe_res.json()
    returned_ids = [m["historical_grievance_id"] for m in safe_body["matches"]]
    assert "HIST-SENS-005" not in returned_ids
    assert safe_body["sensitive_excluded_count"] >= 1

    # X-Admin-Key alone is not an authentication mechanism.
    unauth_admin = rag_env["client"].post(
        "/admin/case-memory/search",
        headers={"Authorization": "", "X-Admin-Key": TEST_ADMIN_API_KEY},
        json={
            "query_text": "Contractor demanded bribe",
            "include_sensitive": True,
        },
    )
    assert unauth_admin.status_code == 401

    # Only an authenticated administrator can explicitly inspect sensitive history.
    auth_admin = rag_env["client"].post(
        "/admin/case-memory/search",
        headers=rag_env["headers"],
        json={
            "query_text": "Contractor demanded bribe",
            "include_sensitive": True,
        },
    )
    assert auth_admin.status_code == 200
    auth_ids = [m["historical_grievance_id"] for m in auth_admin.json()["matches"]]
    assert "HIST-SENS-005" in auth_ids


def test_identity_hiding_historical_records_are_excluded_from_public_retrieval(rag_env):
    response = rag_env["client"].post(
        "/admin/case-memory/import",
        headers=rag_env["headers"],
        json={
            "dataset_name": "Synthetic Identity-Hiding Archive",
            "source_format": "json",
            "records": [
                {
                    "source_grievance_id": "HIST-IDENTITY-ONLY-001",
                    "complaint_text": "Identity-hidden report of a damaged water pipeline.",
                    "category": "Water Supply",
                    "status": "Resolved",
                    "sensitive": False,
                    "identity_hiding": "true",
                }
            ],
        },
    )
    assert response.status_code == 201, response.text

    public = rag_env["client"].post(
        "/case-memory/search",
        json={"query_text": "damaged water pipeline"},
    )
    assert public.status_code == 200
    public_body = public.json()
    assert "HIST-IDENTITY-ONLY-001" not in [
        match["historical_grievance_id"] for match in public_body["matches"]
    ]
    assert public_body["sensitive_excluded_count"] >= 1

    admin = rag_env["client"].post(
        "/admin/case-memory/search",
        headers=rag_env["headers"],
        json={
            "query_text": "damaged water pipeline",
            "include_sensitive": True,
        },
    )
    assert admin.status_code == 200
    identity_match = next(
        match
        for match in admin.json()["matches"]
        if match["historical_grievance_id"] == "HIST-IDENTITY-ONLY-001"
    )
    assert identity_match["sensitive"] is False
    assert identity_match["identity_hiding"] is True


# 13. PII masking on stored and retrieved historical records
def test_pii_masking_on_stored_and_retrieved_records(rag_env):
    _import_default_history(rag_env)
    res = rag_env["client"].post(
        "/case-memory/search",
        json={"query_text": "Water pipeline leakage Ward 4 Shastri Nagar"},
    ).json()
    target = next(m for m in res["matches"] if m["historical_grievance_id"] == "HIST-EN-001")
    assert "9876543210" not in target["complaint_details"]
    assert "ramesh@example.com" not in target["complaint_details"]
    assert "1234 5678 9012" not in target["complaint_details"]
    assert "Ramesh Patil" not in target["complaint_details"]
    assert "[PHONE_REDACTED]" in target["complaint_details"]
    assert "[EMAIL_REDACTED]" in target["complaint_details"]
    assert "[ID_REDACTED]" in target["complaint_details"]
    assert "9876543210" not in (target["previous_resolution"] or "")


# 14. Strict source reference preservation
def test_source_reference_preservation(rag_env):
    _import_default_history(rag_env)
    res = rag_env["client"].post(
        "/case-memory/search",
        json={"query_text": "Water pipeline issue in Ward 4"},
    ).json()
    assert res["matched_count"] >= 1
    first = res["matches"][0]
    assert first["historical_grievance_id"] in {"HIST-EN-001", "HIST-HI-002", "HIST-MR-003"}
    assert first["dataset_reference"] == "synthetic_history_2026.json"
    assert isinstance(first["similarity_score"], float)
    assert bool(first["complaint_details"])
    assert bool(first["previous_resolution"])


# 15. LangGraph workflow integration + RAG separated from Policy Agent decisions
def test_rag_workflow_integration_advisory_separation(rag_env):
    # Import historical dataset that has a record pointing to "Legacy Public Works"
    rag_env["client"].post(
        "/admin/case-memory/import",
        headers=rag_env["headers"],
        json={
            "dataset_name": "Workflow Separation Archive",
            "source_format": "json",
            "dataset_reference": "sep_test.json",
            "replace_existing": True,
            "records": [
                {
                    "source_grievance_id": "HIST-SEP-01",
                    "complaint_text": "Water supply pipeline broken in Ward 4 Shastri Nagar",
                    "category": "Legacy Mislabelled Water",
                    "department": "Wrong Historical Dept Name",
                    "location": "Ward 4",
                    "resolution": "Closed main sluice valve and welded pipe joint.",
                    "sensitive": False,
                }
            ],
        },
    )

    # Import official Category Master (CAT001 -> Water Supply -> Water Department, SLA 3 days)
    master_res = rag_env["client"].post(
        "/admin/policy/master/import",
        headers=rag_env["headers"],
        json={
            "source_format": "json",
            "raw_content": _synthetic_master_json(),
            "filename": "master.json",
            "uploaded_by": "Admin",
        },
    )
    assert master_res.status_code == 201

    directory_res = rag_env["client"].post(
        "/admin/directory/import",
        headers=rag_env["headers"],
        json={
            "source_format": "json",
            "raw_content": json.dumps(
                [
                    {
                        "officer_id": "OFF-WATER-TEST",
                        "officer_name": "Test Water Officer",
                        "department_id": "DEP001",
                        "department": "Water Department",
                        "jurisdiction": ["Ward 4", "Ward 7", "Shastri Nagar"],
                    }
                ]
            ),
            "uploaded_by": "Admin",
        },
    )
    assert directory_res.status_code == 201

    # Submit confirmed citizen complaint -> triggers Confirmation -> Case Memory -> Policy -> Action Agent
    submit_res = post_confirmed_grievance(
        rag_env["client"],
        {
            "complaint_text": "Drinking water pipeline leakage in Ward 4 Shastri Nagar for 3 days.",
            "location": "Ward 4",
            "suggested_category": "Water Supply",
            "is_sensitive": False,
        },
    )
    assert submit_res.status_code == 201, submit_res.text
    grievance = get_admin_grievance(
        rag_env["client"], submit_res.json()["grievance_id"]
    )
    gid = grievance["grievance_id"]

    # Policy Agent decision MUST follow official Category Master, NOT historical dataset department
    assert grievance["policy_status"] == "APPROVED"
    assert grievance["department"] == "Water Department"
    assert grievance["category"] == "Water Supply"
    assert grievance["sla_days"] == 3
    assert grievance["case_memory_status"] == "RETRIEVED"

    # Verify Case Memory snapshot endpoint returns preserved reference & previous resolution
    mem_res = rag_env["client"].get(f"/admin/case-memory/{gid}")
    assert mem_res.status_code == 200
    mem_body = mem_res.json()
    assert mem_body["history_status"] == "RETRIEVED"
    assert mem_body["advisory_only"] is True
    assert mem_body["matches"][0]["historical_grievance_id"] == "HIST-SEP-01"
    assert mem_body["matches"][0]["dataset_reference"] == "sep_test.json"

    # Verify overview endpoint populates recent_retrievals
    overview = rag_env["client"].get("/admin/case-memory/overview").json()
    assert overview["index_status"]["history_available"] is True
    assert any(item["grievance_id"] == gid for item in overview["recent_retrievals"])


# 16. Admin write endpoints require bearer authentication
def test_admin_import_and_reindex_require_authentication(rag_env, monkeypatch):
    unauth_imp = rag_env["client"].post(
        "/admin/case-memory/import",
        headers={"Authorization": ""},
        json={
            "dataset_name": "Unauthorized",
            "source_format": "json",
            "records": _synthetic_historical_records(),
        },
    )
    assert unauth_imp.status_code == 401

    incorrect_key_imp = rag_env["client"].post(
        "/admin/case-memory/import",
        headers={
            "Authorization": "",
            "X-Admin-Key": "incorrect-test-admin-key",
        },
        json={
            "dataset_name": "Unauthorized",
            "source_format": "json",
            "records": _synthetic_historical_records(),
        },
    )
    assert incorrect_key_imp.status_code == 401

    unauth_reindex = rag_env["client"].post(
        "/admin/case-memory/reindex",
        headers={"Authorization": ""},
    )
    assert unauth_reindex.status_code == 401

    # This test verifies the authentication boundary only.
    # The real 800-record reindex safety contract is tested separately.
    reindex_calls = []

    def fake_reindex(db, models_module, performed_by="District Admin"):
        reindex_calls.append(performed_by)
        return {"reindexed_count": 5}

    monkeypatch.setattr(
        "case_memory_router.reindex_historical_records",
        fake_reindex,
    )

    auth_reindex = rag_env["client"].post(
        "/admin/case-memory/reindex",
        headers=rag_env["headers"],
    )
    assert auth_reindex.status_code == 200
    assert auth_reindex.json()["reindexed_count"] == 5
    assert len(reindex_calls) == 1


def test_cached_public_case_memory_redacts_legacy_pii(rag_env):
    grievance_id = "GRV-CACHED-PII"
    private_text = (
        "Call 9876543210 or citizen@example.com; PAN ABCDE1234F."
    )
    with rag_env["SessionLocal"]() as db:
        db.add(
            models.Grievance(
                grievance_id=grievance_id,
                complaint_text=private_text,
                location="Ward 4",
            )
        )
        db.add(
            models.CaseMemoryRetrieval(
                grievance_id=grievance_id,
                history_status="RETRIEVED",
                query_text=private_text,
                query_language="English",
                embedding_model="synthetic-test-model",
                similarity_threshold=0.45,
                top_k=1,
                matched_count=1,
                sensitive_excluded_count=0,
                pii_masked=False,
                matches_json=[
                    {
                        "historical_grievance_id": "SYNTH-HIST-001",
                        "dataset_reference": "synthetic-fixture-only",
                        "similarity_score": 0.9,
                        "complaint_details": private_text,
                        "previous_resolution": private_text,
                        "category": "Water Supply",
                        "subcategory": None,
                        "department": "Water Department",
                        "location": "Ward 4",
                        "submission_date": None,
                        "resolution_date": None,
                        "status": "Resolved",
                        "language": "English",
                        "sensitive": False,
                    }
                ],
                contextual_summary=private_text,
                summary_model="synthetic-test-model",
            )
        )
        db.commit()

    response = rag_env["client"].get(f"/case-memory/{grievance_id}")
    assert response.status_code == 200
    serialized = response.text
    assert "9876543210" not in serialized
    assert "citizen@example.com" not in serialized
    assert "ABCDE1234F" not in serialized
    assert "[REDACTED-PHONE]" in serialized
    assert "[REDACTED-EMAIL]" in serialized
    assert "[REDACTED-PAN]" in serialized



def test_embedding_provider_prefers_local_cache_and_vector_store_is_cached(
    tmp_path, monkeypatch
):
    import sys
    from types import ModuleType
    import case_memory_agent.embeddings as embeddings_mod
    import case_memory_agent.vector_store as vs_mod

    load_calls = []

    class FakeSentenceTransformer:
        def __init__(self, model_name, device="cpu", local_files_only=False):
            load_calls.append((model_name, device, local_files_only))
            if local_files_only and model_name == "needs-download-model":
                raise OSError("not in local cache")

        def encode(self, texts, **_kwargs):
            import numpy as np

            return np.array([[1.0, 0.0, 0.0] for _ in texts])

    fake_st_module = ModuleType("sentence_transformers")
    fake_st_module.SentenceTransformer = FakeSentenceTransformer
    monkeypatch.setitem(sys.modules, "sentence_transformers", fake_st_module)
    monkeypatch.setattr(embeddings_mod, "_DEFAULT_PROVIDER", None)
    monkeypatch.setattr(embeddings_mod, "_CUSTOM_PROVIDER_OVERRIDE", None)

    provider = embeddings_mod.get_embedding_provider("cached-multilingual-model")
    assert provider.encode(["hello"]) == [[1.0, 0.0, 0.0]]
    assert provider.encode(["world"]) == [[1.0, 0.0, 0.0]]
    assert load_calls == [("cached-multilingual-model", "cpu", True)]

    fallback_provider = embeddings_mod.SentenceTransformerEmbeddingProvider(
        model_name="needs-download-model"
    )
    assert fallback_provider.encode(["fallback"]) == [[1.0, 0.0, 0.0]]
    assert load_calls[1:] == [
        ("needs-download-model", "cpu", True),
        ("needs-download-model", "cpu", False),
    ]

    set_vector_store_override(None)
    vs_mod.clear_vector_store_cache()
    chroma_dir = tmp_path / "cached_chroma"
    chroma_dir.mkdir()
    store1 = vs_mod.get_vector_store(str(chroma_dir))
    store2 = vs_mod.get_vector_store(str(chroma_dir))
    assert store1 is store2
    vs_mod.clear_vector_store_cache()



def test_isolated_synthetic_fixture_retrieval_returns_top_three_without_persistent_chroma(
    tmp_path, monkeypatch
):
    import chromadb
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from case_memory_agent.synthetic_fixture import run_synthetic_case_memory_retrieval

    def reject_persistent_client(*_args, **_kwargs):
        raise AssertionError("Synthetic fixture retrieval must not open persistent Chroma.")

    monkeypatch.setattr(chromadb, "PersistentClient", reject_persistent_client)
    set_embedding_provider_override(DeterministicMultilingualTestEmbedder())
    set_vector_store_override(None)

    eng = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=eng)
    LocalSession = sessionmaker(bind=eng)
    try:
        with LocalSession() as db:
            res = run_synthetic_case_memory_retrieval(
                db=db,
                models_module=models,
                query_text="Streetlight outage and electrical maintenance in Ward 4",
                grievance_id="DEMO-LIGHT-001",
                query_language="English",
                location="Ward 4",
            )
            assert res.history_status == "RETRIEVED"
            assert res.matched_count == 3
            assert [m.historical_grievance_id for m in res.matches] == [
                "SYNTH-HIST-001",
                "SYNTH-HIST-002",
                "SYNTH-HIST-003",
            ]
            assert all(0.0 <= m.similarity_score <= 1.0 for m in res.matches)
            assert all(m.previous_resolution for m in res.matches)
    finally:
        set_embedding_provider_override(None)
        eng.dispose()
