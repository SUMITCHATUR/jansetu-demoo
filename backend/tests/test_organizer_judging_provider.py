from __future__ import annotations

import csv
from dataclasses import asdict
import hashlib
import io
import json

import pytest

import case_memory_agent.organizer_dataset as organizer_dataset
from case_memory_agent.organizer_dataset import (
    APPROVAL_STATUS,
    CATEGORY_HEADERS,
    DATASET_ID,
    DEPARTMENT_HEADERS,
    EXPECTED_ROW_COUNTS,
    HISTORY_HEADERS,
    OrganizerDatasetError,
    OrganizerDatasetOptInRequired,
)
from case_memory_agent.organizer_judging_provider import (
    OrganizerJudgingCaseMemoryProvider,
)
from case_memory_agent.organizer_provider import OrganizerPackRetrievalProvider


_PRIVATE_SENTINELS = (
    "Jane Doe",
    "987-654-3210",
    "14 Cedar Street",
    "Apartment 7B",
    "private ward location",
    "private complaint narrative",
    "private resolution narrative",
    "private citizen feedback",
)


class FakeEmbeddingProvider:
    model_name = "fake-categorical-embedder"

    def __init__(self):
        self.encoded_texts: list[str] = []

    def encode(self, texts):
        vectors = []
        for text in texts:
            self.encoded_texts.append(text)
            if "Category: Water Supply" in text:
                vectors.append(
                    [0.8, 0.6]
                    if "Status: In Progress" in text
                    else [1.0, 0.0]
                )
            elif "Category: Roads" in text:
                vectors.append([0.8, 0.6])
            else:
                vectors.append([0.0, 1.0])
        return vectors


class CrossCategoryHighSimilarityEmbedder(FakeEmbeddingProvider):
    def encode(self, texts):
        vectors = []
        for text in texts:
            self.encoded_texts.append(text)
            if text.startswith("Category: Roads"):
                vectors.append([1.0, 0.0])
            elif text.startswith(
                "Category: Water Supply\nSubcategory: Pipeline Leakage\nStatus:"
            ):
                vectors.append([0.0, 1.0])
            else:
                vectors.append([1.0, 0.0])
        return vectors


class _MemoryPackFile:
    def __init__(self, content: bytes | None):
        self.content = content

    def read_bytes(self) -> bytes:
        if self.content is None:
            raise FileNotFoundError("test pack file")
        return self.content


class _MemoryPackDirectory:
    def __init__(self, files: dict[str, bytes], manifest_bytes: bytes):
        self.files = dict(files)
        self.manifest_bytes = manifest_bytes

    def __truediv__(self, filename: str) -> _MemoryPackFile:
        if filename == organizer_dataset.MANIFEST_FILENAME:
            return _MemoryPackFile(self.manifest_bytes)
        return _MemoryPackFile(self.files.get(filename))


def _csv_bytes(headers: tuple[str, ...], rows: list[dict[str, str]]) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=headers, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue().encode("utf-8")


def _approved_memory_pack(monkeypatch, *, all_protected: bool = False):
    categories = []
    for index in range(EXPECTED_ROW_COUNTS["grievance_category_master.csv"]):
        if index == 0:
            name, subcategory = "Water Supply", "Pipeline Leakage"
        elif index == 1:
            name, subcategory = "Roads", "Road Damage"
        elif index == 2:
            name, subcategory = "Sensitive Category", "Protected Case"
        elif index == 3:
            name, subcategory = "Identity Hidden Category", "Hidden Case"
        else:
            name, subcategory = f"Category {index}", f"Subcategory {index}"
        sensitive = all_protected or index == 2
        identity_hidden = index == 3
        categories.append(
            {
                "category_id": f"C-{index:02d}",
                "category": name,
                "subcategory": subcategory,
                "responsible_department_id": f"D-{index % 20:02d}",
                "responsible_department": f"Department {index % 20:02d}",
                "default_assignee": "Synthetic desk",
                "sla_days": "3",
                "sensitive": str(sensitive),
                "identity_hiding": str(identity_hidden),
                "default_priority": "MEDIUM",
                "auto_resolution_allowed": str(not (sensitive or identity_hidden)),
                "policy_note": "Synthetic fixture policy.",
            }
        )

    departments = [
        {
            "department_id": f"D-{index:02d}",
            "department_name": f"Department {index:02d}",
            "service_scope": "Synthetic service",
            "jurisdiction_type": "DEMO",
            "jurisdiction_mapping": "Synthetic Ward",
            "contact_email_demo": "desk@example.invalid",
            "contact_channel": "MOCK",
            "mock_webhook_id": f"mock-{index:02d}",
            "is_real_contact": "False",
            "notes": "Synthetic fixture department.",
        }
        for index in range(EXPECTED_ROW_COUNTS["department_directory.csv"])
    ]

    history = []
    for index in range(EXPECTED_ROW_COUNTS["mock_grievance_history.csv"]):
        if index == 0:
            category_index = 2
        elif index == 1:
            category_index = 3
        elif index < 17:
            category_index = 0
        else:
            category_index = 1
        category = categories[category_index]
        sensitive = all_protected or category["sensitive"] == "True"
        identity_hidden = category["identity_hiding"] == "True"
        history.append(
            {
                "grievance_id": (
                    "H-SENSITIVE"
                    if index == 0
                    else "H-IDENTITY-HIDDEN"
                    if index == 1
                    else f"H-{index:04d}"
                ),
                "complaint_text": (
                    "private complaint narrative by Jane Doe, phone 987-654-3210, "
                    "address 14 Cedar Street, Apartment 7B"
                ),
                "category_id": category["category_id"],
                "category": category["category"],
                "subcategory": category["subcategory"],
                "department_id": category["responsible_department_id"],
                "broad_location_taluka": "private ward location",
                "broad_location_locality": "private ward location",
                "submission_date": "2026-01-01",
                "resolution_date": "2026-01-02",
                "status": ("Closed", "In Progress", "Resolved", "Submitted")[index % 4],
                "resolution_text": "private resolution narrative",
                "citizen_feedback": "private citizen feedback",
                "priority": ("CRITICAL", "HIGH", "LOW", "MEDIUM")[index % 4],
                "sla_days": "3",
                "sensitive": str(sensitive),
                "identity_hiding": str(identity_hidden),
                "resolution_actor": "SYNTHETIC",
                "ai_auto_closed": "False",
                "data_origin": "SYNTHETIC_DEMO",
            }
        )

    files = {
        "grievance_category_master.csv": _csv_bytes(CATEGORY_HEADERS, categories),
        "department_directory.csv": _csv_bytes(DEPARTMENT_HEADERS, departments),
        "mock_grievance_history.csv": _csv_bytes(HISTORY_HEADERS, history),
    }
    manifest = {
        "dataset_id": DATASET_ID,
        "version": "phase-3a-test",
        "approval_status": APPROVAL_STATUS,
        "classification": "SYNTHETIC_DEMO",
        "allow_judging_mode": False,
        "files": {
            filename: {
                "sha256": hashlib.sha256(payload).hexdigest(),
                "row_count": EXPECTED_ROW_COUNTS[filename],
            }
            for filename, payload in files.items()
        },
    }
    manifest_bytes = json.dumps(
        manifest, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    monkeypatch.setattr(
        organizer_dataset,
        "APPROVED_MANIFEST_SHA256",
        hashlib.sha256(manifest_bytes).hexdigest(),
    )
    monkeypatch.setattr(
        organizer_dataset,
        "_PACK_DIR",
        _MemoryPackDirectory(files, manifest_bytes),
    )
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    monkeypatch.setenv("JUDGING_ORGANIZER_PACK_ENABLED", "true")


def _provider(monkeypatch, *, all_protected: bool = False, embedder=None):
    _approved_memory_pack(monkeypatch, all_protected=all_protected)
    active_embedder = embedder or FakeEmbeddingProvider()
    provider = OrganizerJudgingCaseMemoryProvider(
        embedder=active_embedder,
        opt_in=True,
        similarity_threshold=0.1,
    )
    return provider, active_embedder


_WATER_SELECTION = {
    "category_id": "C-00",
    "category": "Water Supply",
    "subcategory": "Pipeline Leakage",
}
_ROADS_SELECTION = {
    "category_id": "C-01",
    "category": "Roads",
    "subcategory": "Road Damage",
}


@pytest.mark.parametrize(
    ("mode", "enabled", "opt_in", "error"),
    [
        ("JUDGING_MODE", "true", False, OrganizerDatasetOptInRequired),
        ("LOCAL_TEST_MODE", "true", True, OrganizerDatasetError),
        ("JUDGING_MODE", "false", True, OrganizerDatasetOptInRequired),
    ],
)
def test_provider_requires_all_judging_gates(
    monkeypatch, mode, enabled, opt_in, error
):
    _approved_memory_pack(monkeypatch)
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", mode)
    monkeypatch.setenv("JUDGING_ORGANIZER_PACK_ENABLED", enabled)

    with pytest.raises(error):
        OrganizerJudgingCaseMemoryProvider(
            embedder=FakeEmbeddingProvider(),
            opt_in=opt_in,
        )


def test_provider_rechecks_judging_gates_for_each_retrieval(monkeypatch):
    provider, embedder = _provider(monkeypatch)
    encoded_before_query = len(embedder.encoded_texts)
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")

    with pytest.raises(OrganizerDatasetError, match="JUDGING_MODE"):
        provider.retrieve(**_WATER_SELECTION)

    assert len(embedder.encoded_texts) == encoded_before_query


def test_protected_records_are_removed_before_embedding(monkeypatch):
    provider, embedder = _provider(monkeypatch)

    assert len(embedder.encoded_texts) == 798
    assert all("Sensitive Category" not in text for text in embedder.encoded_texts)
    assert all("Identity Hidden Category" not in text for text in embedder.encoded_texts)
    results = provider.retrieve(**_WATER_SELECTION, top_k=20)
    result_ids = {match.source_grievance_id for match in results.matches}
    assert "H-SENSITIVE" not in result_ids
    assert "H-IDENTITY-HIDDEN" not in result_ids


def test_sensitive_and_identity_hidden_records_are_excluded_independently(monkeypatch):
    provider, _embedder = _provider(monkeypatch)

    water_results = provider.retrieve(**_WATER_SELECTION, top_k=20)
    roads_results = provider.retrieve(**_ROADS_SELECTION, top_k=20)

    assert "H-SENSITIVE" not in {
        match.source_grievance_id for match in water_results.matches
    }
    assert "H-IDENTITY-HIDDEN" not in {
        match.source_grievance_id for match in roads_results.matches
    }


def test_no_raw_personal_or_free_form_fields_reach_embedder(monkeypatch):
    provider, embedder = _provider(monkeypatch)
    provider.retrieve(**_WATER_SELECTION)

    assert embedder.encoded_texts
    for text in embedder.encoded_texts:
        for sentinel in _PRIVATE_SENTINELS:
            assert sentinel not in text
    assert all(
        "Category:" in text
        and "Subcategory:" in text
        and "Status:" in text
        and "Priority:" in text
        for text in embedder.encoded_texts[:-1]
    )
    assert embedder.encoded_texts[-1] == (
        "Category: Water Supply\nSubcategory: Pipeline Leakage"
    )


def test_free_text_query_is_ignored_without_embedding(monkeypatch):
    provider, embedder = _provider(monkeypatch)
    before_query = len(embedder.encoded_texts)

    with pytest.raises(OrganizerDatasetError, match="does not match"):
        provider.retrieve(
            category_id="C-00",
            category="Jane Doe 987-654-3210 14 Cedar Street private ward location",
            subcategory="private complaint",
        )

    assert len(embedder.encoded_texts) == before_query


def test_source_ids_attribution_and_advisory_results_are_preserved(monkeypatch):
    provider, _embedder = _provider(monkeypatch)

    result = provider.retrieve(**_WATER_SELECTION, top_k=1)

    assert result.advisory_only is True
    assert result.category_id == "C-00"
    assert result.category == "Water Supply"
    assert result.subcategory == "Pipeline Leakage"
    assert result.matches[0].record_key == (
        "organizer:hackfusion4-organizer-pack:H-0002"
    )
    assert result.matches[0].category_id == "C-00"
    assert result.matches[0].source_grievance_id == "H-0002"
    assert result.matches[0].dataset_reference == (
        "hackfusion4-organizer-pack:phase-3a-test"
    )
    assert result.matches[0].advisory_only is True
    assert result.matches[0].similarity_score == 1.0


def test_results_are_sorted_by_descending_similarity(monkeypatch):
    provider, _embedder = _provider(monkeypatch)

    result = provider.retrieve(**_WATER_SELECTION, top_k=20)
    scores = [match.similarity_score for match in result.matches]

    assert scores == sorted(scores, reverse=True)
    assert result.matches[0].similarity_score == 1.0
    assert any(score == 0.8 for score in scores)


def test_empty_selection_returns_empty_advisory_result_without_query_embedding(
    monkeypatch,
):
    provider, embedder = _provider(monkeypatch)
    encoded_before_query = len(embedder.encoded_texts)

    result = provider.retrieve(
        category_id="C-04",
        category="Category 4",
        subcategory="Subcategory 4",
    )

    assert result.matches == ()
    assert result.advisory_only is True
    assert len(embedder.encoded_texts) == encoded_before_query


def test_results_do_not_expose_raw_history_fields(monkeypatch):
    provider, _embedder = _provider(monkeypatch)

    result = provider.retrieve(**_WATER_SELECTION, top_k=1)

    serialized = repr(asdict(result))
    for sentinel in _PRIVATE_SENTINELS:
        assert sentinel not in serialized
    assert not hasattr(result.matches[0], "complaint_text")
    assert not hasattr(result.matches[0], "resolution_text")
    assert not hasattr(result.matches[0], "location")
    assert not hasattr(result.matches[0], "citizen_feedback")


@pytest.mark.parametrize(
    "selection",
    [
        {"category_id": "UNKNOWN", "category": "Water Supply", "subcategory": "Pipeline Leakage"},
        {"category_id": "C-00", "category": "Roads", "subcategory": "Pipeline Leakage"},
        {"category_id": "C-00", "category": "Water Supply", "subcategory": "Road Damage"},
    ],
)
def test_provider_rejects_noncanonical_selection_before_query_embedding(
    monkeypatch, selection
):
    provider, embedder = _provider(monkeypatch)
    encoded_before_query = len(embedder.encoded_texts)

    with pytest.raises(OrganizerDatasetError, match="does not match"):
        provider.retrieve(**selection)

    assert len(embedder.encoded_texts) == encoded_before_query


def test_high_similarity_records_from_other_categories_are_excluded(monkeypatch):
    embedder = CrossCategoryHighSimilarityEmbedder()
    _approved_memory_pack(monkeypatch)
    provider = OrganizerJudgingCaseMemoryProvider(
        embedder=embedder,
        opt_in=True,
        similarity_threshold=0.0,
    )

    result = provider.retrieve(**_WATER_SELECTION, top_k=20)

    assert result.matches
    assert all(
        match.category_id == "C-00"
        and match.category == "Water Supply"
        and match.subcategory == "Pipeline Leakage"
        for match in result.matches
    )


def test_p1a_public_provider_still_rejects_judging_mode(monkeypatch):
    _approved_memory_pack(monkeypatch)
    embedder = FakeEmbeddingProvider()

    with pytest.raises(OrganizerDatasetError, match="JUDGING_MODE"):
        OrganizerPackRetrievalProvider(
            organizer_dataset.load_approved_organizer_pack_for_judging(opt_in=True),
            enabled=True,
            embedder=embedder,
        )
