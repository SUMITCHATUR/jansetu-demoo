from __future__ import annotations

import csv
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
    parse_approved_organizer_pack,
)
from case_memory_agent.organizer_provider import (
    OrganizerPackRetrievalProvider,
    OrganizerProviderDisabled,
)


class MockEmbeddingProvider:
    model_name = "in-memory-test-embedder"

    def __init__(self):
        self.encoded_texts = []

    def encode(self, texts):
        vectors = []
        for text in texts:
            self.encoded_texts.append(text)
            normalized = str(text).casefold()
            vectors.append(
                [1.0, 0.0] if "water" in normalized else [0.0, 1.0]
            )
        return vectors


def _csv_bytes(headers, rows):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=headers, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue().encode("utf-8")


def _pack(monkeypatch):
    category_rows = [
        {
            "category_id": "C-WATER",
            "category": "Water Supply",
            "subcategory": "Supply interruption",
            "responsible_department_id": "D-WATER",
            "responsible_department": "Water Department",
            "default_assignee": "Synthetic desk",
            "sla_days": "3",
            "sensitive": "False",
            "identity_hiding": "False",
            "default_priority": "MEDIUM",
            "auto_resolution_allowed": "True",
            "policy_note": "Synthetic policy.",
        },
        {
            "category_id": "C-SENSITIVE",
            "category": "Sensitive",
            "subcategory": "Protected issue",
            "responsible_department_id": "D-SENSITIVE",
            "responsible_department": "Sensitive Department",
            "default_assignee": "Synthetic protected desk",
            "sla_days": "5",
            "sensitive": "True",
            "identity_hiding": "False",
            "default_priority": "HIGH",
            "auto_resolution_allowed": "False",
            "policy_note": "Synthetic protected policy.",
        },
        {
            "category_id": "C-HIDDEN",
            "category": "Identity Protected",
            "subcategory": "Hidden identity issue",
            "responsible_department_id": "D-HIDDEN",
            "responsible_department": "Hidden Department",
            "default_assignee": "Synthetic hidden desk",
            "sla_days": "7",
            "sensitive": "False",
            "identity_hiding": "True",
            "default_priority": "HIGH",
            "auto_resolution_allowed": "False",
            "policy_note": "Synthetic protected policy.",
        },
    ]
    department_rows = []
    for suffix, name in (
        ("WATER", "Water Department"),
        ("SENSITIVE", "Sensitive Department"),
        ("HIDDEN", "Hidden Department"),
    ):
        department_rows.append(
            {
                "department_id": f"D-{suffix}",
                "department_name": name,
                "service_scope": "Synthetic services",
                "jurisdiction_type": "DEMO",
                "jurisdiction_mapping": "Synthetic Ward",
                "contact_email_demo": "desk@example.invalid",
                "contact_channel": "MOCK",
                "mock_webhook_id": f"mock-{suffix.lower()}",
                "is_real_contact": "False",
                "notes": "Synthetic placeholder.",
            }
        )

    def history_row(
        gid,
        category_id,
        category,
        subcategory,
        dept_id,
        sla,
        sensitive,
        identity_hiding,
        complaint,
    ):
        return {
            "grievance_id": gid,
            "complaint_text": complaint,
            "category_id": category_id,
            "category": category,
            "subcategory": subcategory,
            "department_id": dept_id,
            "broad_location_taluka": "Synthetic Taluka",
            "broad_location_locality": "Synthetic locality",
            "submission_date": "2026-01-01",
            "resolution_date": "2026-01-02",
            "status": "Resolved",
            "resolution_text": "Synthetic resolution example.",
            "citizen_feedback": "Synthetic feedback.",
            "priority": "MEDIUM",
            "sla_days": str(sla),
            "sensitive": sensitive,
            "identity_hiding": identity_hiding,
            "resolution_actor": "HUMAN_OFFICER",
            "ai_auto_closed": "False",
            "data_origin": "SYNTHETIC_DEMO",
        }

    history_rows = [
        history_row(
            "H-WATER",
            "C-WATER",
            "Water Supply",
            "Supply interruption",
            "D-WATER",
            3,
            "False",
            "False",
            "Synthetic water supply issue.",
        ),
        history_row(
            "H-SENSITIVE",
            "C-SENSITIVE",
            "Sensitive",
            "Protected issue",
            "D-SENSITIVE",
            5,
            "True",
            "False",
            "DO_NOT_INDEX_sensitive synthetic narrative.",
        ),
        history_row(
            "H-HIDDEN",
            "C-HIDDEN",
            "Identity Protected",
            "Hidden identity issue",
            "D-HIDDEN",
            7,
            "False",
            "True",
            "DO_NOT_INDEX_identity-hidden synthetic narrative.",
        ),
    ]
    for index in range(3, EXPECTED_ROW_COUNTS["grievance_category_master.csv"]):
        category_rows.append(
            {
                "category_id": f"C-PADDING-{index}",
                "category": "Other",
                "subcategory": f"Example {index}",
                "responsible_department_id": "D-WATER",
                "responsible_department": "Water Department",
                "default_assignee": "Synthetic desk",
                "sla_days": "3",
                "sensitive": "False",
                "identity_hiding": "False",
                "default_priority": "LOW",
                "auto_resolution_allowed": "False",
                "policy_note": "Synthetic test padding.",
            }
        )
    for index in range(3, EXPECTED_ROW_COUNTS["department_directory.csv"]):
        department_rows.append(
            {
                "department_id": f"D-PADDING-{index}",
                "department_name": f"Padding Department {index}",
                "service_scope": "Synthetic test scope",
                "jurisdiction_type": "DEMO",
                "jurisdiction_mapping": "Synthetic Ward",
                "contact_email_demo": "padding@example.invalid",
                "contact_channel": "MOCK",
                "mock_webhook_id": f"mock-padding-{index}",
                "is_real_contact": "False",
                "notes": "Synthetic test padding.",
            }
        )
    while len(history_rows) < EXPECTED_ROW_COUNTS["mock_grievance_history.csv"]:
        index = len(history_rows)
        history_rows.append(
            history_row(
                f"H-PADDING-{index}",
                "C-PADDING-3",
                "Other",
                "Example 3",
                "D-WATER",
                3,
                "False",
                "False",
                "Synthetic routine example.",
            )
        )
    files = {
        "grievance_category_master.csv": _csv_bytes(CATEGORY_HEADERS, category_rows),
        "department_directory.csv": _csv_bytes(DEPARTMENT_HEADERS, department_rows),
        "mock_grievance_history.csv": _csv_bytes(HISTORY_HEADERS, history_rows),
    }
    manifest = {
        "dataset_id": DATASET_ID,
        "version": "provider-test",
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
    return parse_approved_organizer_pack(
        files,
        manifest_bytes,
        opt_in=True,
        execution_mode="LOCAL_TEST_MODE",
    )


def test_provider_is_off_by_default_and_requires_opt_in(monkeypatch):
    pack = _pack(monkeypatch)
    with pytest.raises(OrganizerProviderDisabled):
        OrganizerPackRetrievalProvider(
            pack,
            embedder=MockEmbeddingProvider(),
        )


def test_protected_records_are_excluded_before_embedding_and_retrieval(monkeypatch):
    pack = _pack(monkeypatch)
    embedder = MockEmbeddingProvider()
    provider = OrganizerPackRetrievalProvider(
        pack,
        enabled=True,
        embedder=embedder,
        top_k=1,
        similarity_threshold=0.1,
    )
    encoded_before_query = list(embedder.encoded_texts)
    assert len(encoded_before_query) == 798
    assert all("DO_NOT_INDEX" not in text for text in encoded_before_query)
    assert all(
        "Synthetic Taluka" not in text
        and "Synthetic locality" not in text
        and "Synthetic water supply issue" not in text
        for text in encoded_before_query
    )

    class PolicyInput:
        original_complaint = (
            "Jane Doe reported a leak at 14 Cedar Street; call 987-654-3210."
        )
        problem = "House 14, Cedar Street, near the old water tank."
        detected_language = "en"
        suggested_category = "Water Supply"
        location = "14 Cedar Street, Sample Ward, Demo Taluka"

    class ForbiddenDatabase:
        def __getattribute__(self, _name):
            raise AssertionError("Provider must not access the database.")

    result = provider(db=ForbiddenDatabase(), policy_input=PolicyInput())

    assert result.advisory_only is True
    assert result.history_status == "RETRIEVED"
    assert result.query_text == "Category: Water Supply"
    assert result.sensitive_excluded_count == 2
    assert [match.historical_grievance_id for match in result.matches] == ["H-WATER"]
    assert all(not match.sensitive and not match.identity_hiding for match in result.matches)
    assert len(embedder.encoded_texts) == 799
    assert "DO_NOT_INDEX" not in embedder.encoded_texts[-1]
    query_embedding_input = embedder.encoded_texts[-1]
    for private_value in (
        "Jane Doe",
        "987-654-3210",
        "14 Cedar Street",
        "Sample Ward",
        "Demo Taluka",
    ):
        assert private_value not in query_embedding_input


def test_provider_rejects_judging_mode(monkeypatch):
    pack = _pack(monkeypatch)
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    with pytest.raises(OrganizerDatasetError, match="JUDGING_MODE"):
        OrganizerPackRetrievalProvider(
            pack,
            enabled=True,
            embedder=MockEmbeddingProvider(),
        )
