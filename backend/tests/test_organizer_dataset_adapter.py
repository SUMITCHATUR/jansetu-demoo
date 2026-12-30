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
    OrganizerDatasetOptInRequired,
    load_approved_organizer_pack,
    load_approved_organizer_pack_for_judging,
    parse_approved_organizer_pack,
)


def _csv_bytes(headers: tuple[str, ...], rows: list[dict[str, str]]) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=headers, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue().encode("utf-8")


def _manifest_bytes(manifest: dict) -> bytes:
    return json.dumps(manifest, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _parse(files, manifest, monkeypatch, **kwargs):
    manifest_bytes = _manifest_bytes(manifest)
    monkeypatch.setattr(
        organizer_dataset,
        "APPROVED_MANIFEST_SHA256",
        hashlib.sha256(manifest_bytes).hexdigest(),
    )
    return parse_approved_organizer_pack(files, manifest_bytes, **kwargs)


class _MemoryPackFile:
    def __init__(self, content: bytes | None, reads: list[str], name: str):
        self._content = content
        self._reads = reads
        self._name = name

    def read_bytes(self) -> bytes:
        self._reads.append(self._name)
        if self._content is None:
            raise FileNotFoundError(self._name)
        return self._content


class _MemoryPackDirectory:
    def __init__(self, files: dict[str, bytes], manifest_bytes: bytes):
        self._files = dict(files)
        self._manifest_bytes = manifest_bytes
        self.reads: list[str] = []

    def __truediv__(self, name: str) -> _MemoryPackFile:
        content = (
            self._manifest_bytes
            if name == organizer_dataset.MANIFEST_FILENAME
            else self._files.get(name)
        )
        return _MemoryPackFile(content, self.reads, name)


def _fixture_files():
    categories = [
        {
            "category_id": "C-ROUTINE",
            "category": "Water Supply",
            "subcategory": "Routine leak",
            "responsible_department_id": "D-WATER",
            "responsible_department": "Water Department",
            "default_assignee": "Synthetic Water Desk",
            "sla_days": "3",
            "sensitive": "False",
            "identity_hiding": "False",
            "default_priority": "MEDIUM",
            "auto_resolution_allowed": "True",
            "policy_note": "Synthetic routine category.",
        },
        {
            "category_id": "C-PROTECTED",
            "category": "Public Safety",
            "subcategory": "Protected case",
            "responsible_department_id": "D-SAFETY",
            "responsible_department": "Safety Department",
            "default_assignee": "Synthetic Safety Desk",
            "sla_days": "5",
            "sensitive": "True",
            "identity_hiding": "True",
            "default_priority": "HIGH",
            "auto_resolution_allowed": "False",
            "policy_note": "Synthetic protected category.",
        },
    ]
    departments = [
        {
            "department_id": "D-WATER",
            "department_name": "Water Department",
            "service_scope": "Water services",
            "jurisdiction_type": "DEMO",
            "jurisdiction_mapping": "Ward 1",
            "contact_email_demo": "water@example.invalid",
            "contact_channel": "MOCK",
            "mock_webhook_id": "mock-water",
            "is_real_contact": "False",
            "notes": "Synthetic placeholder.",
        },
        {
            "department_id": "D-SAFETY",
            "department_name": "Safety Department",
            "service_scope": "Safety services",
            "jurisdiction_type": "DEMO",
            "jurisdiction_mapping": "Ward 2",
            "contact_email_demo": "safety@example.invalid",
            "contact_channel": "MOCK",
            "mock_webhook_id": "mock-safety",
            "is_real_contact": "False",
            "notes": "Synthetic placeholder.",
        },
    ]
    history = [
        {
            "grievance_id": "H-ROUTINE",
            "complaint_text": "Synthetic water supply leak example.",
            "category_id": "C-ROUTINE",
            "category": "Water Supply",
            "subcategory": "Routine leak",
            "department_id": "D-WATER",
            "broad_location_taluka": "Demo Taluka",
            "broad_location_locality": "Demo locality",
            "submission_date": "2026-01-01",
            "resolution_date": "2026-01-02",
            "status": "Resolved",
            "resolution_text": "Synthetic repair was simulated.",
            "citizen_feedback": "Synthetic feedback.",
            "priority": "MEDIUM",
            "sla_days": "3",
            "sensitive": "False",
            "identity_hiding": "False",
            "resolution_actor": "HUMAN_OFFICER",
            "ai_auto_closed": "False",
            "data_origin": "SYNTHETIC_DEMO",
        },
        {
            "grievance_id": "H-PROTECTED",
            "complaint_text": "Synthetic protected safety example.",
            "category_id": "C-PROTECTED",
            "category": "Public Safety",
            "subcategory": "Protected case",
            "department_id": "D-SAFETY",
            "broad_location_taluka": "Demo Taluka",
            "broad_location_locality": "Demo locality",
            "submission_date": "2026-01-03",
            "resolution_date": "2026-01-04",
            "status": "Resolved",
            "resolution_text": "Synthetic officer review.",
            "citizen_feedback": "Synthetic feedback.",
            "priority": "HIGH",
            "sla_days": "5",
            "sensitive": "True",
            "identity_hiding": "True",
            "resolution_actor": "HUMAN_OFFICER",
            "ai_auto_closed": "False",
            "data_origin": "SYNTHETIC_DEMO",
        },
    ]
    for index in range(len(categories), EXPECTED_ROW_COUNTS["grievance_category_master.csv"]):
        categories.append(
            {
                "category_id": f"C-PADDING-{index}",
                "category": "Synthetic Other",
                "subcategory": f"Padding {index}",
                "responsible_department_id": "D-WATER",
                "responsible_department": "Water Department",
                "default_assignee": "Synthetic Water Desk",
                "sla_days": "3",
                "sensitive": "False",
                "identity_hiding": "False",
                "default_priority": "LOW",
                "auto_resolution_allowed": "False",
                "policy_note": "Synthetic test padding.",
            }
        )
    for index in range(len(departments), EXPECTED_ROW_COUNTS["department_directory.csv"]):
        departments.append(
            {
                "department_id": "D009" if index == 9 else f"D-PADDING-{index}",
                "department_name": f"Padding Department {index}",
                "service_scope": "Synthetic test scope",
                "jurisdiction_type": "DEMO",
                "jurisdiction_mapping": "Ward 3",
                "contact_email_demo": "padding@example.invalid",
                "contact_channel": "MOCK",
                "mock_webhook_id": f"mock-padding-{index}",
                "is_real_contact": "False",
                "notes": "Synthetic test padding.",
            }
        )
    while len(history) < EXPECTED_ROW_COUNTS["mock_grievance_history.csv"]:
        index = len(history)
        history.append(
            {
                "grievance_id": f"H-PADDING-{index}",
                "complaint_text": "Synthetic routine test record.",
                "category_id": "C-ROUTINE",
                "category": "Water Supply",
                "subcategory": "Routine leak",
                "department_id": "D-WATER",
                "broad_location_taluka": "Demo Taluka",
                "broad_location_locality": "Demo locality",
                "submission_date": "2026-01-05",
                "resolution_date": "",
                "status": "Submitted",
                "resolution_text": "",
                "citizen_feedback": "Synthetic feedback.",
                "priority": "MEDIUM",
                "sla_days": "3",
                "sensitive": "False",
                "identity_hiding": "False",
                "resolution_actor": "NOT_RESOLVED",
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
        "version": "test-version",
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
    return files, manifest, categories, history


def _install_memory_pack(
    monkeypatch,
    files: dict[str, bytes],
    manifest: dict,
    *,
    manifest_bytes: bytes | None = None,
    trusted_manifest_bytes: bytes | None = None,
) -> _MemoryPackDirectory:
    approved_bytes = manifest_bytes or _manifest_bytes(manifest)
    trusted_bytes = trusted_manifest_bytes or approved_bytes
    memory_dir = _MemoryPackDirectory(files, approved_bytes)
    monkeypatch.setattr(organizer_dataset, "_PACK_DIR", memory_dir)
    monkeypatch.setattr(
        organizer_dataset,
        "APPROVED_MANIFEST_SHA256",
        hashlib.sha256(trusted_bytes).hexdigest(),
    )
    return memory_dir


def _enable_judging_loader(
    monkeypatch, *, mode="JUDGING_MODE", enabled: str | None = "true"
):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", mode)
    if enabled is None:
        monkeypatch.delenv("JUDGING_ORGANIZER_PACK_ENABLED", raising=False)
    else:
        monkeypatch.setenv("JUDGING_ORGANIZER_PACK_ENABLED", enabled)


def test_approved_pack_preserves_policy_routing_and_history_flags(monkeypatch):
    files, manifest, _categories, _history = _fixture_files()
    pack = _parse(
        files,
        manifest,
        monkeypatch,
        opt_in=True,
        execution_mode="LOCAL_TEST_MODE",
    )

    routine = pack.categories_by_id["C-ROUTINE"]
    protected = pack.categories_by_id["C-PROTECTED"]
    assert (routine.sla_days, routine.auto_resolution_allowed) == (3, True)
    assert not routine.sensitive and not routine.identity_hiding
    assert (protected.sensitive, protected.identity_hiding) == (True, True)
    assert protected.auto_resolution_allowed is False
    assert pack.departments_by_id["D-SAFETY"].jurisdiction_mapping == "Ward 2"
    assert pack.history[1].is_protected
    assert pack.history[1].ai_auto_closed is False


def test_ordinary_parser_cannot_create_judging_provenance(monkeypatch):
    files, manifest, *_ = _fixture_files()
    pack = _parse(
        files,
        manifest,
        monkeypatch,
        opt_in=True,
        execution_mode="LOCAL_TEST_MODE",
    )

    assert pack.approval_verified
    assert not pack.judging_loader_verified
    with pytest.raises(TypeError, match="judging_loader"):
        parse_approved_organizer_pack(
            files,
            _manifest_bytes(manifest),
            opt_in=True,
            execution_mode="LOCAL_TEST_MODE",
            judging_loader=True,
        )


def test_unused_department_is_reported_without_removing_directory_entry(monkeypatch):
    files, manifest, *_ = _fixture_files()
    pack = _parse(
        files,
        manifest,
        monkeypatch,
        opt_in=True,
        execution_mode="LOCAL_TEST_MODE",
    )

    assert pack.departments_by_id["D009"].department_id == "D009"
    assert "D009" in pack.unused_department_ids


def test_opt_in_and_judging_mode_guards_fail_closed(monkeypatch):
    files, manifest, *_ = _fixture_files()
    with pytest.raises(OrganizerDatasetOptInRequired):
        parse_approved_organizer_pack(files, _manifest_bytes(manifest))

    with pytest.raises(OrganizerDatasetError, match="JUDGING_MODE"):
        _parse(
            files,
            manifest,
            monkeypatch,
            opt_in=True,
            execution_mode="JUDGING_MODE",
        )
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    with pytest.raises(OrganizerDatasetError, match="JUDGING_MODE"):
        _parse(
            files,
            manifest,
            monkeypatch,
            opt_in=True,
            execution_mode="LOCAL_TEST_MODE",
        )


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        ("hash", "SHA-256"),
        ("row_count", "row count"),
        ("unapproved", "not explicitly approved"),
    ],
)
def test_manifest_mismatch_or_unapproved_pack_is_rejected(mutation, message, monkeypatch):
    files, manifest, *_ = _fixture_files()
    if mutation == "hash":
        manifest["files"]["department_directory.csv"]["sha256"] = "0" * 64
    elif mutation == "row_count":
        manifest["files"]["mock_grievance_history.csv"]["row_count"] = 799
    else:
        manifest["approval_status"] = "NOT_APPROVED"

    with pytest.raises(OrganizerDatasetError, match=message):
        _parse(
            files,
            manifest,
            monkeypatch,
            opt_in=True,
            execution_mode="LOCAL_TEST_MODE",
        )


def test_coordinated_csv_and_manifest_tampering_is_rejected(monkeypatch):
    files, manifest, categories, _history = _fixture_files()
    trusted_manifest_bytes = _manifest_bytes(manifest)
    monkeypatch.setattr(
        organizer_dataset,
        "APPROVED_MANIFEST_SHA256",
        hashlib.sha256(trusted_manifest_bytes).hexdigest(),
    )

    categories[0]["policy_note"] = "Changed after approval."
    files["grievance_category_master.csv"] = _csv_bytes(CATEGORY_HEADERS, categories)
    manifest["files"]["grievance_category_master.csv"]["sha256"] = hashlib.sha256(
        files["grievance_category_master.csv"]
    ).hexdigest()
    manifest["version"] = "tampered-version"
    manifest["approval_status"] = APPROVAL_STATUS
    manifest["classification"] = "SYNTHETIC_DEMO"

    with pytest.raises(OrganizerDatasetError, match="code-pinned digest"):
        parse_approved_organizer_pack(
            files,
            _manifest_bytes(manifest),
            opt_in=True,
            execution_mode="LOCAL_TEST_MODE",
        )


def test_all_foreign_keys_and_duplicate_ids_are_validated(monkeypatch):
    files, manifest, categories, history = _fixture_files()
    categories[0]["responsible_department_id"] = "D-MISSING"
    files["grievance_category_master.csv"] = _csv_bytes(CATEGORY_HEADERS, categories)
    manifest["files"]["grievance_category_master.csv"]["sha256"] = hashlib.sha256(
        files["grievance_category_master.csv"]
    ).hexdigest()

    with pytest.raises(OrganizerDatasetError, match="unknown department"):
        _parse(
            files,
            manifest,
            monkeypatch,
            opt_in=True,
            execution_mode="LOCAL_TEST_MODE",
        )

    for field, value, message in (
        ("category_id", "C-MISSING", "unknown category"),
        ("department_id", "D-MISSING", "unknown department"),
    ):
        files, manifest, _categories, history = _fixture_files()
        history[0][field] = value
        files["mock_grievance_history.csv"] = _csv_bytes(HISTORY_HEADERS, history)
        manifest["files"]["mock_grievance_history.csv"]["sha256"] = hashlib.sha256(
            files["mock_grievance_history.csv"]
        ).hexdigest()
        with pytest.raises(OrganizerDatasetError, match=message):
            _parse(
                files,
                manifest,
                monkeypatch,
                opt_in=True,
                execution_mode="LOCAL_TEST_MODE",
            )

    files, manifest, _categories, history = _fixture_files()
    history[-1] = dict(history[0])
    files["mock_grievance_history.csv"] = _csv_bytes(HISTORY_HEADERS, history)
    manifest["files"]["mock_grievance_history.csv"]["sha256"] = hashlib.sha256(
        files["mock_grievance_history.csv"]
    ).hexdigest()
    with pytest.raises(OrganizerDatasetError, match="Duplicate grievance_id"):
        _parse(
            files,
            manifest,
            monkeypatch,
            opt_in=True,
            execution_mode="LOCAL_TEST_MODE",
        )


def test_judging_loader_accepts_valid_explicit_opt_in(monkeypatch):
    files, manifest, *_ = _fixture_files()
    memory_dir = _install_memory_pack(monkeypatch, files, manifest)
    _enable_judging_loader(monkeypatch)

    pack = load_approved_organizer_pack_for_judging(opt_in=True)

    assert pack.approval_verified
    assert pack.judging_loader_verified
    assert len(pack.categories) == EXPECTED_ROW_COUNTS["grievance_category_master.csv"]
    assert len(pack.departments) == EXPECTED_ROW_COUNTS["department_directory.csv"]
    assert len(pack.history) == EXPECTED_ROW_COUNTS["mock_grievance_history.csv"]
    assert "D009" in pack.unused_department_ids
    assert set(memory_dir.reads) == {
        organizer_dataset.MANIFEST_FILENAME,
        *EXPECTED_ROW_COUNTS.keys(),
    }


def test_only_dedicated_judging_loader_marks_judging_provenance(monkeypatch):
    files, manifest, *_ = _fixture_files()
    _install_memory_pack(monkeypatch, files, manifest)
    _enable_judging_loader(monkeypatch)

    judging_pack = load_approved_organizer_pack_for_judging(opt_in=True)
    assert judging_pack.judging_loader_verified

    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")
    monkeypatch.delenv("JUDGING_ORGANIZER_PACK_ENABLED", raising=False)
    public_pack = load_approved_organizer_pack(opt_in=True)

    assert public_pack.approval_verified
    assert not public_pack.judging_loader_verified


def test_judging_loader_requires_explicit_opt_in(monkeypatch):
    files, manifest, *_ = _fixture_files()
    memory_dir = _install_memory_pack(monkeypatch, files, manifest)
    _enable_judging_loader(monkeypatch)

    with pytest.raises(OrganizerDatasetOptInRequired, match="explicit opt-in"):
        load_approved_organizer_pack_for_judging()

    assert memory_dir.reads == []


@pytest.mark.parametrize("enabled", [None, "false"])
def test_judging_loader_is_disabled_without_feature_flag(monkeypatch, enabled):
    files, manifest, *_ = _fixture_files()
    memory_dir = _install_memory_pack(monkeypatch, files, manifest)
    _enable_judging_loader(monkeypatch, enabled=enabled)

    with pytest.raises(OrganizerDatasetOptInRequired, match="disabled"):
        load_approved_organizer_pack_for_judging(opt_in=True)

    assert memory_dir.reads == []


def test_judging_loader_requires_judging_mode(monkeypatch):
    files, manifest, *_ = _fixture_files()
    memory_dir = _install_memory_pack(monkeypatch, files, manifest)
    _enable_judging_loader(monkeypatch, mode="LOCAL_TEST_MODE")

    with pytest.raises(OrganizerDatasetError, match="JUDGING_MODE"):
        load_approved_organizer_pack_for_judging(opt_in=True)

    assert memory_dir.reads == []


def test_judging_loader_rejects_modified_manifest_before_reading_csv(monkeypatch):
    files, manifest, *_ = _fixture_files()
    trusted_manifest_bytes = _manifest_bytes(manifest)
    changed_manifest = dict(manifest)
    changed_manifest["version"] = "modified-version"
    memory_dir = _install_memory_pack(
        monkeypatch,
        files,
        manifest,
        manifest_bytes=_manifest_bytes(changed_manifest),
        trusted_manifest_bytes=trusted_manifest_bytes,
    )
    _enable_judging_loader(monkeypatch)

    with pytest.raises(OrganizerDatasetError, match="code-pinned digest"):
        load_approved_organizer_pack_for_judging(opt_in=True)

    assert memory_dir.reads == [organizer_dataset.MANIFEST_FILENAME]


def test_judging_loader_rejects_modified_csv(monkeypatch):
    files, manifest, *_ = _fixture_files()
    files["department_directory.csv"] += b"\n"
    memory_dir = _install_memory_pack(monkeypatch, files, manifest)
    _enable_judging_loader(monkeypatch)

    with pytest.raises(OrganizerDatasetError, match="SHA-256 verification failed"):
        load_approved_organizer_pack_for_judging(opt_in=True)

    assert organizer_dataset.MANIFEST_FILENAME in memory_dir.reads
    assert "department_directory.csv" in memory_dir.reads


def test_original_organizer_loader_still_rejects_judging_mode(monkeypatch):
    files, manifest, *_ = _fixture_files()
    memory_dir = _install_memory_pack(monkeypatch, files, manifest)
    _enable_judging_loader(monkeypatch)

    with pytest.raises(OrganizerDatasetError, match="prohibited in JUDGING_MODE"):
        load_approved_organizer_pack(opt_in=True)

    assert memory_dir.reads == []
