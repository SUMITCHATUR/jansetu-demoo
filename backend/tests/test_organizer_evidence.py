from __future__ import annotations

import csv
from dataclasses import fields, replace
from datetime import datetime, timezone
import hashlib
import io
import json

import pytest

import case_memory_agent.organizer_dataset as organizer_dataset
import case_memory_agent.organizer_evidence as organizer_evidence
from case_memory_agent.organizer_dataset import (
    APPROVAL_STATUS,
    CATEGORY_HEADERS,
    DATASET_ID,
    DEPARTMENT_HEADERS,
    EXPECTED_ROW_COUNTS,
    HISTORY_HEADERS,
    OrganizerDatasetError,
    load_approved_organizer_pack_for_judging,
)
from case_memory_agent.organizer_evidence import build_organizer_evidence_bundle
from case_memory_agent.organizer_evidence import (
    OrganizerEvidenceError,
    _build_organizer_evidence_bundle_from_provider_result,
)
from case_memory_agent.organizer_judging_provider import (
    OrganizerJudgingCaseMemoryProvider,
    OrganizerMemoryMatch,
    OrganizerMemoryResult,
)
from case_memory_agent.organizer_workflow_adapter import (
    OrganizerWorkflowStatus,
    retrieve_organizer_workflow_evidence,
)
from policy_agent.organizer_mapping import (
    _parse_jurisdiction,
    build_organizer_policy_mapping,
)
from policy_agent.engine import (
    evaluate_policy,
    is_trusted_policy_decision_output,
)
from policy_agent.schemas import (
    CategoryMasterRecordInput,
    DepartmentDirectoryPolicyEntry,
    PolicyDecisionOutput,
    PolicyEvaluationInput,
)


_PRIVATE_SENTINELS = (
    "Jane Doe",
    "987-654-3210",
    "14 Cedar Street",
    "private complaint narrative",
    "private resolution narrative",
    "private citizen feedback",
    "private ward location",
)


class FakeEmbeddingProvider:
    model_name = "fake-organizer-evidence-embedder"

    def __init__(self):
        self.encoded_texts: list[str] = []

    def encode(self, texts):
        self.encoded_texts.extend(texts)
        return [
            [0.0, 1.0] if "Category: Roads" in text else [1.0, 0.0]
            for text in texts
        ]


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


def _approved_memory_pack(monkeypatch) -> tuple[dict[str, bytes], bytes]:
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
        categories.append(
            {
                "category_id": f"C-{index:02d}",
                "category": name,
                "subcategory": subcategory,
                "responsible_department_id": f"D-{index % 20:02d}",
                "responsible_department": f"Department {index % 20:02d}",
                "default_assignee": "Synthetic desk",
                "sla_days": "3",
                "sensitive": str(index == 2),
                "identity_hiding": str(index == 3),
                "default_priority": "MEDIUM",
                "auto_resolution_allowed": str(index not in (2, 3)),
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
        category_index = 2 if index == 0 else 3 if index == 1 else index % 2
        category = categories[category_index]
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
                    "private complaint narrative by Jane Doe, "
                    "phone 987-654-3210, address 14 Cedar Street"
                ),
                "category_id": category["category_id"],
                "category": category["category"],
                "subcategory": category["subcategory"],
                "department_id": category["responsible_department_id"],
                "broad_location_taluka": "private ward location",
                "broad_location_locality": "private ward location",
                "submission_date": "2026-01-01",
                "resolution_date": "2026-01-02",
                "status": ("Closed", "In Progress", "Resolved", "Submitted")[
                    index % 4
                ],
                "resolution_text": "private resolution narrative",
                "citizen_feedback": "private citizen feedback",
                "priority": ("CRITICAL", "HIGH", "LOW", "MEDIUM")[index % 4],
                "sla_days": "3",
                "sensitive": category["sensitive"],
                "identity_hiding": category["identity_hiding"],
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
        "version": "phase-3b-test",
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
    manifest_digest = hashlib.sha256(manifest_bytes).hexdigest()
    monkeypatch.setattr(organizer_dataset, "APPROVED_MANIFEST_SHA256", manifest_digest)
    monkeypatch.setattr(organizer_evidence, "APPROVED_MANIFEST_SHA256", manifest_digest)
    monkeypatch.setattr(
        organizer_dataset,
        "_PACK_DIR",
        _MemoryPackDirectory(files, manifest_bytes),
    )
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    monkeypatch.setenv("JUDGING_ORGANIZER_PACK_ENABLED", "true")
    return files, manifest_bytes


def _loaded_fixture(monkeypatch):
    files, manifest_bytes = _approved_memory_pack(monkeypatch)
    pack = load_approved_organizer_pack_for_judging(opt_in=True)
    embedder = FakeEmbeddingProvider()
    provider = OrganizerJudgingCaseMemoryProvider(
        embedder=embedder,
        opt_in=True,
        similarity_threshold=0.0,
    )
    result = provider.retrieve(
        category_id="C-00",
        category="Water Supply",
        subcategory="Pipeline Leakage",
        top_k=5,
    )
    return pack, result, embedder, files, manifest_bytes


def _build_bundle(
    embedder,
    *,
    mapping=None,
    decision=None,
    category="Water Supply",
    category_id="C-00",
    subcategory="Pipeline Leakage",
    top_k=5,
    similarity_threshold=0.0,
    opt_in=True,
):
    if decision is None:
        decision = _policy_decision(
            category_id=category_id,
            category=category,
            subcategory=subcategory,
        )
    return build_organizer_evidence_bundle(
        embedder=embedder,
        decision=decision,
        opt_in=opt_in,
        top_k=top_k,
        similarity_threshold=similarity_threshold,
        mapping=mapping,
    )


def _policy_decision(
    *,
    category_id="C-00",
    category="Water Supply",
    subcategory="Pipeline Leakage",
    **overrides,
):
    if not overrides:
        master_entry = CategoryMasterRecordInput(
            category_id=category_id,
            category=category,
            subcategory=subcategory,
            department_id="D-00",
            department="Department 00",
            jurisdiction=["Ward 1"],
            sla_days=3,
            sensitive=False,
            identity_hiding_required=False,
            auto_resolution_allowed=False,
        )
        return evaluate_policy(
            PolicyEvaluationInput(
                original_complaint=f"{subcategory or category} in Ward 1.",
                suggested_category=category,
                location="Ward 1",
                citizen_confirmed=True,
            ),
            [master_entry],
            [
                DepartmentDirectoryPolicyEntry(
                    department_id="D-00",
                    department="Department 00",
                    jurisdiction=["Ward 1"],
                )
            ],
        )
    fields = {
        "policy_status": "APPROVED",
        "category_id": category_id,
        "validated_category": category,
        "subcategory": subcategory,
        "decided_at": datetime.now(timezone.utc),
    }
    fields.update(overrides)
    return PolicyDecisionOutput(**fields)


def _baseline():
    from judging_policy_setup import (
        build_evaluation_category_records,
        build_evaluation_directory_records,
    )

    return (
        build_evaluation_category_records(),
        build_evaluation_directory_records(),
    )


def _source_match(pack, grievance_id: str) -> OrganizerMemoryMatch:
    source = next(row for row in pack.history if row.grievance_id == grievance_id)
    status = {
        "closed": "Closed",
        "in progress": "In Progress",
        "resolved": "Resolved",
        "submitted": "Submitted",
    }[source.status.casefold()]
    priority = source.priority.upper()
    return OrganizerMemoryMatch(
        record_key=f"organizer:{pack.dataset_id}:{source.grievance_id}",
        source_grievance_id=source.grievance_id,
        dataset_reference=f"{pack.dataset_id}:{pack.version}",
        category_id=source.category_id,
        category=source.category,
        subcategory=source.subcategory,
        status=status,
        priority=priority,
        similarity_score=0.5,
    )


def _result(
    *matches,
    category_id="C-00",
    category="Water Supply",
    subcategory="Pipeline Leakage",
) -> OrganizerMemoryResult:
    return OrganizerMemoryResult(
        matches=tuple(matches),
        top_k=5,
        similarity_threshold=0.0,
        embedding_model="fake-organizer-evidence-embedder",
        category_id=category_id,
        category=category,
        subcategory=subcategory,
    )


def test_authenticated_manifest_and_file_hashes_are_preserved(monkeypatch):
    pack, _result_value, _embedder, files, manifest_bytes = _loaded_fixture(monkeypatch)
    manifest = json.loads(manifest_bytes.decode("utf-8"))

    assert pack.manifest_sha256 == hashlib.sha256(manifest_bytes).hexdigest()
    assert pack.file_sha256 == {
        filename: manifest["files"][filename]["sha256"]
        for filename in files
    }


def test_csv_hash_validation_rejects_modified_source_bytes(monkeypatch):
    files, manifest_bytes = _approved_memory_pack(monkeypatch)
    altered_files = dict(files)
    filename = "grievance_category_master.csv"
    altered_files[filename] = altered_files[filename] + b"\n"
    monkeypatch.setattr(
        organizer_dataset,
        "_PACK_DIR",
        _MemoryPackDirectory(altered_files, manifest_bytes),
    )

    with pytest.raises(OrganizerDatasetError, match="SHA-256 verification failed"):
        load_approved_organizer_pack_for_judging(opt_in=True)


def test_exact_source_id_join_and_dataset_attribution(monkeypatch):
    pack, _retrieval, embedder, _files, _manifest = _loaded_fixture(monkeypatch)
    bundle = _build_bundle(embedder)

    assert bundle.dataset_id == pack.dataset_id
    assert bundle.manifest_version == pack.version
    assert bundle.manifest_sha256 == pack.manifest_sha256
    assert bundle.source_file_sha256 == pack.file_sha256
    assert bundle.records
    assert all(
        record.record_key
        == f"organizer:{pack.dataset_id}:{record.source_grievance_id}"
        for record in bundle.records
    )
    assert all(
        record.dataset_reference == f"{pack.dataset_id}:{pack.version}"
        for record in bundle.records
    )
    assert all(
        record.source_grievance_id in {row.grievance_id for row in pack.history}
        for record in bundle.records
    )


@pytest.mark.parametrize(
    "decision",
    [
        _policy_decision(category_id="UNKNOWN"),
        _policy_decision(category_id="C-01"),
        _policy_decision(category="Roads"),
        _policy_decision(subcategory="Road Damage"),
        _policy_decision(subcategory=None),
    ],
)
def test_policy_selection_must_match_authenticated_pack_before_query_embedding(
    monkeypatch, decision
):
    _pack, _retrieval, embedder, _files, _manifest = _loaded_fixture(monkeypatch)
    encoded_before = len(embedder.encoded_texts)

    with pytest.raises(organizer_evidence.OrganizerCanonicalSelectionError):
        _build_bundle(embedder, decision=decision)

    assert len(embedder.encoded_texts) == encoded_before


def test_policy_decision_must_be_evaluator_originated_and_unmodified(monkeypatch):
    _approved_memory_pack(monkeypatch)
    genuine = _policy_decision()
    assert is_trusted_policy_decision_output(genuine)
    fabricated = genuine.model_copy()
    assert not is_trusted_policy_decision_output(fabricated)

    object.__setattr__(genuine, "validated_category", "Roads")
    assert not is_trusted_policy_decision_output(genuine)

    with pytest.raises(organizer_evidence.OrganizerCanonicalSelectionError):
        _build_bundle(FakeEmbeddingProvider(), decision=fabricated)
    with pytest.raises(organizer_evidence.OrganizerCanonicalSelectionError):
        _build_bundle(FakeEmbeddingProvider(), decision=genuine)


def test_fabricated_policy_decision_is_rejected_before_pack_loading(monkeypatch):
    _approved_memory_pack(monkeypatch)
    fabricated = PolicyDecisionOutput(
        policy_status="APPROVED",
        category_id="C-00",
        validated_category="Water Supply",
        subcategory="Pipeline Leakage",
        decided_at=datetime.now(timezone.utc),
    )
    monkeypatch.setattr(
        organizer_evidence,
        "load_approved_organizer_pack_for_judging",
        lambda **_kwargs: pytest.fail("Untrusted decision must be rejected first."),
    )

    with pytest.raises(organizer_evidence.OrganizerCanonicalSelectionError):
        _build_bundle(FakeEmbeddingProvider(), decision=fabricated)


def test_adapter_runs_real_provider_and_trusted_builder_path(monkeypatch):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    monkeypatch.setenv("JUDGING_ORGANIZER_PACK_ENABLED", "true")
    pack = load_approved_organizer_pack_for_judging(opt_in=True)
    assert pack.approval_verified
    assert pack.judging_loader_verified
    assert pack.manifest_sha256 == organizer_dataset.APPROVED_MANIFEST_SHA256

    selected_category = next(
        category
        for category in pack.categories
        if category.category == "Water Supply"
        and category.subcategory == "Pipeline leakage"
        and not category.sensitive
        and not category.identity_hiding
    )
    department = pack.departments_by_id[
        selected_category.responsible_department_id
    ]
    jurisdiction_status, jurisdiction_values = _parse_jurisdiction(department)
    assert jurisdiction_status == "ORGANIZER_DATASET_MATCHED"
    master_entry = CategoryMasterRecordInput(
        category_id=selected_category.category_id,
        category=selected_category.category,
        subcategory=selected_category.subcategory,
        department_id=department.department_id,
        department=department.department_name,
        jurisdiction=list(jurisdiction_values),
        sla_days=selected_category.sla_days,
        sensitive=selected_category.sensitive,
        identity_hiding_required=selected_category.identity_hiding,
        auto_resolution_allowed=selected_category.auto_resolution_allowed,
    )
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="A pipeline is leaking in Nanded.",
            suggested_category=selected_category.category,
            citizen_category=selected_category.category,
            location="Nanded",
            citizen_confirmed=True,
        ),
        [master_entry],
        [
            DepartmentDirectoryPolicyEntry(
                department_id=department.department_id,
                department=department.department_name,
                jurisdiction=list(jurisdiction_values),
            )
        ],
    )
    assert decision.policy_status == "APPROVED"
    assert is_trusted_policy_decision_output(decision)

    embedder = FakeEmbeddingProvider()

    result = retrieve_organizer_workflow_evidence(
        decision=decision,
        embedder=embedder,
        enabled=True,
        opt_in=True,
    )

    assert result.status is OrganizerWorkflowStatus.MATCHES_AVAILABLE
    assert result.evidence_bundle is not None
    assert organizer_evidence.is_trusted_organizer_evidence_bundle(
        result.evidence_bundle
    )
    assert result.records
    assert all(
        record.category_id == selected_category.category_id
        and record.category == selected_category.category
        and record.subcategory == selected_category.subcategory
        for record in result.records
    )


@pytest.mark.parametrize(
    "decision",
    [
        _policy_decision(category_id="C-01"),
        _policy_decision(category="Roads"),
        _policy_decision(subcategory="Road Damage"),
        _policy_decision(subcategory=None),
        _policy_decision(
            policy_status="HUMAN_REVIEW_REQUIRED",
            requires_human_review=True,
        ),
        _policy_decision(is_sensitive=True),
        _policy_decision(identity_hiding_required=True),
    ],
)
def test_adapter_rejects_noncanonical_or_review_required_decisions(
    monkeypatch, decision
):
    _approved_memory_pack(monkeypatch)
    embedder = FakeEmbeddingProvider()

    result = retrieve_organizer_workflow_evidence(
        decision=decision,
        embedder=embedder,
        enabled=True,
        opt_in=True,
    )

    assert result.status is OrganizerWorkflowStatus.RETRIEVAL_UNAVAILABLE
    assert result.issues[0].code.value == "INVALID_CANONICAL_SELECTION"
    assert result.evidence_bundle is None
    assert embedder.encoded_texts == []


def test_adapter_preserves_successful_empty_retrieval_as_no_matches(monkeypatch):
    _approved_memory_pack(monkeypatch)
    result = retrieve_organizer_workflow_evidence(
        decision=_policy_decision(
            category_id="C-04",
            category="Category 4",
            subcategory="Subcategory 4",
        ),
        embedder=FakeEmbeddingProvider(),
        enabled=True,
        opt_in=True,
    )

    assert result.status is OrganizerWorkflowStatus.NO_MATCHES
    assert result.evidence_bundle is not None
    assert result.records == ()
    assert organizer_evidence.is_trusted_organizer_evidence_bundle(
        result.evidence_bundle
    )


def test_provider_result_from_another_category_is_rejected(monkeypatch):
    pack, _retrieval, embedder, _files, _manifest = _loaded_fixture(monkeypatch)
    provider = OrganizerJudgingCaseMemoryProvider(
        embedder=embedder,
        opt_in=True,
        similarity_threshold=0.0,
    )
    roads_result = provider.retrieve(
        category_id="C-01",
        category="Roads",
        subcategory="Road Damage",
        top_k=5,
    )

    with pytest.raises(OrganizerEvidenceError, match="canonical policy selection"):
        _build_organizer_evidence_bundle_from_provider_result(
            pack,
            roads_result,
            selection=organizer_evidence._canonical_selection_from_decision(
                _policy_decision(), pack
            ),
        )


def test_public_builder_rejects_manual_and_altered_provider_results(monkeypatch):
    pack, provider_result, embedder, _files, _manifest = _loaded_fixture(monkeypatch)
    manual = _result(_source_match(pack, "H-0002"))
    altered = replace(
        provider_result,
        matches=(
            replace(provider_result.matches[0], similarity_score=0.99),
            *provider_result.matches[1:],
        ),
    )

    for candidate in (manual, altered):
        with pytest.raises(TypeError):
            build_organizer_evidence_bundle(
                embedder=embedder,
                decision=_policy_decision(),
                retrieval=candidate,
                opt_in=True,
            )
        with pytest.raises(OrganizerEvidenceError, match="unaltered result"):
            _build_organizer_evidence_bundle_from_provider_result(
                pack,
                candidate,
                selection=organizer_evidence._canonical_selection_from_decision(
                    _policy_decision(), pack
                ),
            )

    assert _build_bundle(embedder).records


def test_in_place_provider_result_mutations_are_rejected(monkeypatch):
    pack, result, _embedder, _files, _manifest = _loaded_fixture(monkeypatch)
    match = result.matches[0]
    object.__setattr__(match, "similarity_score", 0.99)

    with pytest.raises(OrganizerEvidenceError, match="unaltered result"):
        _build_organizer_evidence_bundle_from_provider_result(
            pack,
            result,
            selection=organizer_evidence._canonical_selection_from_decision(
                _policy_decision(), pack
            ),
        )


def test_only_builder_origin_produces_trusted_evidence_objects(monkeypatch):
    _pack, _retrieval, embedder, _files, _manifest = _loaded_fixture(monkeypatch)
    bundle = _build_bundle(embedder)
    record = bundle.records[0]
    record_values = {
        field.name: getattr(record, field.name)
        for field in fields(record)
    }

    assert organizer_evidence.is_trusted_organizer_evidence_bundle(bundle)
    for field_name, forged_value in (
        ("category", "Jane Doe, 14 Cedar Street"),
        ("department", "Call 987-654-3210"),
        ("source_grievance_id", "FABRICATED-ID"),
    ):
        forged_values = {**record_values, field_name: forged_value}
        if field_name == "source_grievance_id":
            forged_values["record_key"] = (
                f"organizer:{bundle.dataset_id}:{forged_value}"
            )
        with pytest.raises(OrganizerEvidenceError, match="authenticated evidence builder"):
            organizer_evidence.OrganizerEvidenceRecord(**forged_values)

    bundle_values = {
        field.name: getattr(bundle, field.name)
        for field in fields(bundle)
    }
    bundle_values["manifest_sha256"] = "0" * 64
    bundle_values["source_file_sha256"] = {
        filename: "0" * 64 for filename in EXPECTED_ROW_COUNTS
    }
    with pytest.raises(OrganizerEvidenceError, match="authenticated evidence builder"):
        organizer_evidence.OrganizerEvidenceBundle(**bundle_values)


def test_trusted_evidence_check_detects_record_mutation(monkeypatch):
    _pack, _retrieval, embedder, _files, _manifest = _loaded_fixture(monkeypatch)
    bundle = _build_bundle(embedder)
    assert organizer_evidence.is_trusted_organizer_evidence_bundle(bundle)

    object.__setattr__(bundle.records[0], "department", "Forged Department")

    assert not organizer_evidence.is_trusted_organizer_evidence_bundle(bundle)


def test_trusted_evidence_check_detects_bundle_mutation(monkeypatch):
    _pack, _retrieval, embedder, _files, _manifest = _loaded_fixture(monkeypatch)
    bundle = _build_bundle(embedder)
    assert organizer_evidence.is_trusted_organizer_evidence_bundle(bundle)

    object.__setattr__(bundle, "manifest_sha256", "0" * 64)

    assert not organizer_evidence.is_trusted_organizer_evidence_bundle(bundle)


def test_similarity_is_bounded_advisory_and_privacy_safe(monkeypatch):
    _pack, _retrieval, embedder, _files, _manifest = _loaded_fixture(monkeypatch)
    bundle = _build_bundle(embedder)

    assert all(0.0 <= record.semantic_similarity_score <= 1.0 for record in bundle.records)
    assert all(record.score_is_policy_confidence is False for record in bundle.records)
    assert all(record.advisory_only is True for record in bundle.records)
    assert bundle.score_semantics == "clamped_cosine_similarity_ranking_only"
    assert bundle.government_verification_status == "NOT_PERFORMED"
    rendered = repr(bundle) + repr(embedder.encoded_texts)
    assert not any(sentinel in rendered for sentinel in _PRIVATE_SENTINELS)
    exposed_fields = {field.name for field in fields(bundle.records[0])}
    assert not exposed_fields.intersection(
        {
            "complaint_text",
            "resolution_text",
            "citizen_feedback",
            "location",
            "address",
            "phone",
            "name",
        }
    )


def test_evidence_records_are_sorted_by_ranking_score(monkeypatch):
    _pack, _retrieval, embedder, _files, _manifest = _loaded_fixture(monkeypatch)
    bundle = _build_bundle(embedder, top_k=20)

    scores = [record.semantic_similarity_score for record in bundle.records]
    assert scores == sorted(scores, reverse=True)


def test_protected_records_are_excluded_by_provider_before_evidence(monkeypatch):
    _pack, _retrieval, embedder, _files, _manifest = _loaded_fixture(monkeypatch)
    bundle = _build_bundle(embedder, top_k=20)

    source_ids = {record.source_grievance_id for record in bundle.records}
    assert "H-SENSITIVE" not in source_ids
    assert "H-IDENTITY-HIDDEN" not in source_ids


def test_mapping_statuses_are_separate_and_provenance_is_attached(monkeypatch):
    pack, _retrieval, embedder, _files, _manifest = _loaded_fixture(monkeypatch)
    categories, departments = _baseline()
    mapping = build_organizer_policy_mapping(
        pack,
        existing_categories=categories,
        existing_departments=departments,
        opt_in=True,
    )

    bundle = _build_bundle(embedder, mapping=mapping)

    assert len(bundle.mapping_provenance.baseline_fingerprint_sha256) == 64
    assert bundle.mapping_provenance.baseline_conflict_status in {
        "NO_CONFLICTS",
        "CONFLICTS_PRESENT",
    }
    assert bundle.records
    assert all(
        record.category_counterpart_status != "NOT_EVALUATED"
        for record in bundle.records
    )
    assert all(
        record.category_compatibility_status in {
            "NOT_EVALUATED",
            "NO_CONFLICT",
            "CONFLICT",
        }
        for record in bundle.records
    )
    assert all(
        record.simulated_destination_support_status
        in {"SUPPORTED_SIMULATED_DESTINATION", "UNSUPPORTED_DESTINATION"}
        for record in bundle.records
    )
    assert bundle.government_verification_status == "NOT_PERFORMED"


def test_missing_mapping_is_not_evaluated_and_empty_results_are_safe(monkeypatch):
    _pack, _retrieval, embedder, _files, _manifest = _loaded_fixture(monkeypatch)
    empty = _build_bundle(
        embedder,
        category_id="C-04",
        category="Category 4",
        subcategory="Subcategory 4",
    )
    record = _build_bundle(embedder)

    assert empty.records == ()
    assert empty.issues == ()
    assert organizer_evidence.is_trusted_organizer_evidence_bundle(empty)
    assert empty.mapping_provenance.baseline_conflict_status == "NOT_EVALUATED"
    assert record.records[0].category_counterpart_status == "NOT_EVALUATED"
    assert record.records[0].department_counterpart_status == "NOT_EVALUATED"
    assert (
        record.records[0].simulated_destination_support_status
        == "NOT_EVALUATED"
    )


def test_mapping_from_a_different_dataset_is_not_joined(monkeypatch):
    pack, _retrieval, embedder, _files, _manifest = _loaded_fixture(monkeypatch)
    categories, departments = _baseline()
    mapping = build_organizer_policy_mapping(
        pack,
        existing_categories=categories,
        existing_departments=departments,
        opt_in=True,
    )
    mismatched = replace(
        mapping,
        report=replace(mapping.report, baseline_fingerprint_sha256="0" * 64),
    )
    caller_constructed = type(mapping)(
        categories=mapping.categories,
        departments=mapping.departments,
        report=mapping.report,
        dataset_id=mapping.dataset_id,
        manifest_sha256=mapping.manifest_sha256,
    )

    for untrusted_mapping in (mismatched, caller_constructed):
        bundle = _build_bundle(embedder, mapping=untrusted_mapping)

        assert bundle.records
        assert bundle.issues[0].code == "MAPPING_PROVENANCE_MISMATCH"
        assert bundle.mapping_provenance.baseline_conflict_status == "NOT_EVALUATED"
        assert all(
            record.category_counterpart_status == "NOT_EVALUATED"
            for record in bundle.records
        )


def test_mutated_mapper_output_is_not_trusted(monkeypatch):
    pack, _retrieval, embedder, _files, _manifest = _loaded_fixture(monkeypatch)
    categories, departments = _baseline()
    mapping = build_organizer_policy_mapping(
        pack,
        existing_categories=categories,
        existing_departments=departments,
        opt_in=True,
    )
    mapping.categories[0].policy_record.category = "Caller-altered category"

    bundle = _build_bundle(embedder, mapping=mapping)

    assert bundle.records
    assert bundle.issues[0].code == "MAPPING_PROVENANCE_MISMATCH"
    assert bundle.mapping_provenance.baseline_conflict_status == "NOT_EVALUATED"


def test_evidence_values_are_runtime_validated_and_deeply_immutable(monkeypatch):
    _pack, _retrieval, embedder, _files, _manifest = _loaded_fixture(monkeypatch)
    bundle = _build_bundle(embedder)
    original_hashes = dict(bundle.source_file_sha256)
    mutable_hashes = dict(original_hashes)
    copied_bundle = organizer_evidence.OrganizerEvidenceBundle(
        schema_version=bundle.schema_version,
        source_kind=bundle.source_kind,
        dataset_id=bundle.dataset_id,
        manifest_version=bundle.manifest_version,
        manifest_sha256=bundle.manifest_sha256,
        source_file_sha256=mutable_hashes,
        mapping_provenance=bundle.mapping_provenance,
        records=bundle.records,
        issues=bundle.issues,
        score_semantics=bundle.score_semantics,
        government_verification_status=bundle.government_verification_status,
        advisory_only=bundle.advisory_only,
        _builder_token=organizer_evidence._EVIDENCE_BUILD_TOKEN,
    )
    mutable_hashes.clear()

    assert dict(copied_bundle.source_file_sha256) == original_hashes
    assert not organizer_evidence.is_trusted_organizer_evidence_bundle(copied_bundle)
    with pytest.raises(TypeError):
        copied_bundle.source_file_sha256["new-file.csv"] = "0" * 64
    with pytest.raises((TypeError, ValueError)):
        replace(copied_bundle.records[0], review_reasons=["UNSUPPORTED_DESTINATION"])
    with pytest.raises((TypeError, ValueError)):
        replace(copied_bundle.records[0], semantic_similarity_score=1.1)

    with pytest.raises((TypeError, ValueError)):
        organizer_evidence.OrganizerEvidenceIssue(code=[], result_index=[])
    with pytest.raises(TypeError):
        organizer_evidence.OrganizerMappingProvenance(
            mapping_component="policy_agent.organizer_mapping",
            baseline_fingerprint_sha256=None,
            baseline_conflict_status="NOT_EVALUATED",
            conflicts=[],
        )
    mutable_conflict = organizer_evidence.CompatibilityConflict(
        entity="category",
        organizer_id="organizer-category",
        existing_id="baseline-category",
        fields=["category"],
    )
    with pytest.raises(ValueError):
        organizer_evidence.OrganizerMappingProvenance(
            mapping_component="policy_agent.organizer_mapping",
            baseline_fingerprint_sha256="a" * 64,
            baseline_conflict_status="CONFLICTS_PRESENT",
            conflicts=(mutable_conflict,),
        )
