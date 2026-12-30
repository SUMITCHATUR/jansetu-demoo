from dataclasses import replace
from typing import Any

import pytest
from pydantic import ConfigDict, create_model

from case_memory_agent.organizer_dataset import (
    OrganizerCategory,
    OrganizerDepartment,
    OrganizerHistoryRecord,
    load_approved_organizer_pack_for_judging,
)
from policy_agent.organizer_mapping import (
    _APPROVED_JURISDICTIONS,
    OrganizerPolicyMappingError,
    build_organizer_policy_mapping,
)


@pytest.fixture(autouse=True)
def _judging_mapping_enabled(monkeypatch):
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "JUDGING_MODE")
    monkeypatch.setenv("JUDGING_ORGANIZER_PACK_ENABLED", "true")


def _department(
    department_id="D001",
    *,
    jurisdiction_type="District-wide",
    jurisdiction_mapping=None,
    contact_channel="DEV_MOCK_ADAPTER",
    is_real_contact=False,
):
    if jurisdiction_mapping is None:
        jurisdiction_mapping = (
            f"All 16 sample talukas: {'; '.join(_APPROVED_JURISDICTIONS)}"
        )
    return OrganizerDepartment(
        department_id=department_id,
        department_name=f"Department {department_id}",
        service_scope="Sample services",
        jurisdiction_type=jurisdiction_type,
        jurisdiction_mapping=jurisdiction_mapping,
        contact_email_demo="not-used@example.invalid",
        contact_channel=contact_channel,
        mock_webhook_id=f"MOCK-WEBHOOK-{department_id}",
        is_real_contact=is_real_contact,
        notes="Synthetic fixture",
    )


def _category(
    *,
    department_id="D001",
    department_name=None,
    category_id="C001",
    category="Sample category",
    sensitive=False,
    identity_hiding=False,
    auto_resolution_allowed=False,
):
    return OrganizerCategory(
        category_id=category_id,
        category=category,
        subcategory="Sample subcategory",
        responsible_department_id=department_id,
        responsible_department=department_name or f"Department {department_id}",
        default_assignee="Sample role",
        sla_days=7,
        sensitive=sensitive,
        identity_hiding=identity_hiding,
        default_priority="Medium",
        auto_resolution_allowed=auto_resolution_allowed,
        policy_note="Synthetic fixture",
    )


def _history(department_id="D001", category_id="C001", category="Sample category"):
    return OrganizerHistoryRecord(
        grievance_id="H001",
        complaint_text="Synthetic history",
        category_id=category_id,
        category=category,
        subcategory="Sample subcategory",
        department_id=department_id,
        broad_location_taluka="Taluka 1",
        broad_location_locality="Locality 1",
        submission_date="2025-01-01",
        resolution_date=None,
        status="Resolved",
        resolution_text=None,
        citizen_feedback=None,
        priority="Medium",
        sla_days=7,
        sensitive=False,
        identity_hiding=False,
        resolution_actor="Simulated",
        ai_auto_closed=False,
        data_origin="synthetic",
    )


def _pack(categories=None, departments=None, history=None, unused=None):
    approved_pack = load_approved_organizer_pack_for_judging(opt_in=True)
    categories = tuple(categories or (_category(),))
    departments = tuple(departments or (_department(),))
    if history is None:
        category = categories[0]
        history = (
            _history(
                department_id=category.responsible_department_id,
                category_id=category.category_id,
                category=category.category,
            ),
        )
    else:
        history = tuple(history)
    department_ids = {row.department_id for row in departments}
    used = {
        row.responsible_department_id for row in categories
    } | {row.department_id for row in history}
    unused_department_ids = tuple(sorted(department_ids - used))
    if unused is not None:
        unused_department_ids = tuple(unused)
    return replace(
        approved_pack,
        categories=categories,
        departments=departments,
        history=history,
        categories_by_id={row.category_id: row for row in categories},
        departments_by_id={row.department_id: row for row in departments},
        unused_department_ids=unused_department_ids,
    )


def _baseline():
    from judging_policy_setup import (
        build_evaluation_category_records,
        build_evaluation_directory_records,
    )

    return (
        build_evaluation_category_records(),
        build_evaluation_directory_records(),
    )


def _approved_organizer_department(department_id=None, *, is_real_contact=False):
    _categories, baseline_departments = _baseline()
    baseline_department = next(
        row
        for row in baseline_departments
        if department_id is None or row["department_id"] == department_id
    )
    return OrganizerDepartment(
        department_id=baseline_department["department_id"],
        department_name=baseline_department["department"],
        service_scope="Synthetic fixture",
        jurisdiction_type="District-wide",
        jurisdiction_mapping=(
            f"All 16 sample talukas: {'; '.join(_APPROVED_JURISDICTIONS)}"
        ),
        contact_email_demo="not-used@example.invalid",
        contact_channel=baseline_department["contact_channel"],
        mock_webhook_id="",
        is_real_contact=is_real_contact,
        notes="Synthetic fixture",
    )


def _map(pack, *, existing_categories=None, existing_departments=None):
    baseline_categories, baseline_departments = _baseline()
    return build_organizer_policy_mapping(
        pack,
        existing_categories=(
            baseline_categories
            if existing_categories is None
            else existing_categories
        ),
        existing_departments=(
            baseline_departments
            if existing_departments is None
            else existing_departments
        ),
        opt_in=True,
    )


def test_unknown_department_reference_fails_closed():
    pack = _pack(
        categories=(_category(department_id="D999"),),
        departments=(_department("D001"),),
    )

    with pytest.raises(OrganizerPolicyMappingError, match="unknown department"):
        _map(pack)


def test_d009_is_retained_and_reported_as_unused():
    pack = _pack(
        departments=(_department("D001"), _department("D009")),
        unused=("D009",),
    )

    mapping = _map(pack)

    assert {row.policy_record.department_id for row in mapping.departments} == {
        "D001",
        "D009",
    }
    assert mapping.report.unused_department_ids == ("D009",)


@pytest.mark.parametrize(
    ("department", "expected_status"),
    [
        (
            _department(jurisdiction_mapping=""),
            "MISSING",
        ),
        (
            _department(
                jurisdiction_mapping=(
                    "All 16 sample talukas: Nanded; nanded; "
                    + "; ".join(_APPROVED_JURISDICTIONS[2:])
                )
            ),
            "AMBIGUOUS",
        ),
        (
            _department(
                jurisdiction_type="Unknown",
                jurisdiction_mapping=(
                    f"All 16 sample talukas: {'; '.join(_APPROVED_JURISDICTIONS)}"
                ),
            ),
            "UNSUPPORTED",
        ),
        (
            _department(
                jurisdiction_mapping=(
                    "All 15 sample talukas: "
                    + "; ".join(_APPROVED_JURISDICTIONS[:-1])
                )
            ),
            "UNSUPPORTED",
        ),
        (
            _department(
                jurisdiction_mapping=(
                    "All 16 sample talukas: *; "
                    + "; ".join(_APPROVED_JURISDICTIONS[1:])
                )
            ),
            "UNSUPPORTED",
        ),
        (
            _department(
                jurisdiction_mapping=(
                    "All 16 sample talukas: na; "
                    + "; ".join(_APPROVED_JURISDICTIONS[1:])
                )
            ),
            "UNSUPPORTED",
        ),
        (
            _department(
                jurisdiction_mapping=(
                    "All 16 sample talukas: ?; "
                    + "; ".join(_APPROVED_JURISDICTIONS[1:])
                )
            ),
            "UNSUPPORTED",
        ),
        (
            _department(
                jurisdiction_mapping=(
                    "All 16 sample talukas: Unknown Taluka; "
                    + "; ".join(_APPROVED_JURISDICTIONS[1:])
                )
            ),
            "UNSUPPORTED",
        ),
    ],
)
def test_invalid_jurisdiction_requires_human_review(department, expected_status):
    mapping = _map(_pack(departments=(department,)))

    category = mapping.categories[0]
    assert category.jurisdiction_status == expected_status
    assert category.routing_status == "HUMAN_REVIEW_REQUIRED"
    assert category.policy_record.jurisdiction is None
    assert any(reason.startswith("JURISDICTION_") for reason in category.review_reasons)


@pytest.mark.parametrize(
    ("sensitive", "identity_hiding"),
    [
        (True, False),
        (False, True),
    ],
)
def test_sensitive_and_identity_hidden_flags_are_preserved(
    sensitive, identity_hiding
):
    department = _approved_organizer_department()
    mapping = _map(
        _pack(
            categories=(
                _category(
                    department_id=department.department_id,
                    department_name=department.department_name,
                    category_id="ORG-CATEGORY-PROTECTED",
                    sensitive=sensitive,
                    identity_hiding=identity_hiding,
                ),
            ),
            departments=(department,),
        )
    )

    record = mapping.categories[0].policy_record
    assert record.sensitive is sensitive
    assert record.identity_hiding_required is identity_hiding
    assert record.auto_resolution_allowed is False
    assert mapping.categories[0].routing_status == "HUMAN_REVIEW_REQUIRED"
    expected_reason = (
        "SENSITIVE_CATEGORY_REQUIRES_HUMAN_REVIEW"
        if sensitive
        else "IDENTITY_HIDDEN_CATEGORY_REQUIRES_HUMAN_REVIEW"
    )
    assert expected_reason in mapping.categories[0].review_reasons


def test_auto_resolution_permission_is_preserved_without_triggering_resolution():
    department = _approved_organizer_department()
    mapping = _map(
        _pack(
            categories=(
                _category(
                    category_id="ORG-AUTO-RESOLUTION-PERMISSION",
                    department_id=department.department_id,
                    department_name=department.department_name,
                    auto_resolution_allowed=True,
                ),
            ),
            departments=(department,),
        )
    )

    assert mapping.categories[0].policy_record.auto_resolution_allowed is True
    assert mapping.categories[0].routing_status == "HUMAN_REVIEW_REQUIRED"
    assert mapping.categories[0].policy_record.default_officer is None
    assert mapping.categories[0].source_default_assignee == "Sample role"
    assert mapping.categories[0].source_default_priority == "Medium"
    assert mapping.categories[0].source_policy_note == "Synthetic fixture"


def test_approved_baseline_destination_is_matched_exactly():
    department = _approved_organizer_department()
    mapping = _map(
        _pack(
            categories=(
                _category(
                    category_id="ORG-APPROVED-DESTINATION",
                    department_id=department.department_id,
                    department_name=department.department_name,
                ),
            ),
            departments=(department,),
        )
    )

    category = mapping.categories[0]
    assert category.destination_status == "SUPPORTED_SIMULATED_DESTINATION"
    assert category.jurisdiction_status == "ORGANIZER_DATASET_MATCHED"
    assert category.category_counterpart_status == "NO_BASELINE_COUNTERPART"
    assert category.category_compatibility_status == "NOT_EVALUATED"
    assert category.department_counterpart_status == "EXACT_ID_COUNTERPART"
    assert category.department_compatibility_status == "CONFLICT"
    assert category.routing_status == "HUMAN_REVIEW_REQUIRED"
    assert "BASELINE_DEPARTMENT_CONFLICT" in category.review_reasons
    assert category.policy_record.default_officer is None
    assert mapping.report.jurisdiction_source == (
        "manifest-authenticated datasets/organizer_pack/department_directory.csv"
    )
    assert len(mapping.report.baseline_fingerprint_sha256) == 64


def test_baseline_fingerprint_is_independent_of_input_order():
    baseline_categories, baseline_departments = _baseline()
    original = _map(_pack())
    reordered = _map(
        _pack(),
        existing_categories=tuple(reversed(baseline_categories)),
        existing_departments=tuple(reversed(baseline_departments)),
    )

    assert (
        original.report.baseline_fingerprint_sha256
        == reordered.report.baseline_fingerprint_sha256
    )


def test_baseline_fingerprint_changes_when_validated_source_changes():
    baseline_categories, baseline_departments = _baseline()
    original = _map(_pack())
    changed_categories = list(baseline_categories)
    changed_categories[0] = {
        **changed_categories[0],
        "keywords": ["fingerprint change"],
    }
    changed = _map(
        _pack(),
        existing_categories=changed_categories,
        existing_departments=baseline_departments,
    )

    assert (
        original.report.baseline_fingerprint_sha256
        != changed.report.baseline_fingerprint_sha256
    )


@pytest.mark.parametrize("record_type", ["category", "department"])
def test_unexpected_baseline_fields_are_rejected(record_type):
    baseline_categories, baseline_departments = _baseline()
    if record_type == "category":
        baseline_categories[0] = {
            **baseline_categories[0],
            "unfingerprinted_extension": "must not be ignored",
        }
    else:
        baseline_departments[0] = {
            **baseline_departments[0],
            "unfingerprinted_extension": "must not be ignored",
        }

    with pytest.raises(OrganizerPolicyMappingError, match="unexpected fields"):
        _map(
            _pack(),
            existing_categories=baseline_categories,
            existing_departments=baseline_departments,
        )


@pytest.mark.parametrize("record_type", ["category", "department"])
def test_pydantic_baseline_model_extra_is_rejected(record_type):
    baseline_categories, baseline_departments = _baseline()
    if record_type == "category":
        rows = baseline_categories
    else:
        rows = baseline_departments

    record_schema = create_model(
        f"AllowExtra{record_type.title()}Baseline",
        __config__=ConfigDict(extra="allow"),
        **{field: (Any, ...) for field in rows[0]},
    )
    rows[0] = record_schema(
        **{
            **rows[0],
            "unfingerprinted_extension": "must be rejected",
        }
    )

    with pytest.raises(OrganizerPolicyMappingError, match="extra fields"):
        _map(
            _pack(),
            existing_categories=baseline_categories,
            existing_departments=baseline_departments,
        )


def test_unsupported_destination_requires_human_review_without_exposing_contacts():
    department = _department(
        department_id="D001",
        contact_channel="Mock email + mock webhook",
    )
    mapping = _map(_pack(departments=(department,)))

    category = mapping.categories[0]
    assert category.destination_status == "UNSUPPORTED_DESTINATION"
    assert category.routing_status == "HUMAN_REVIEW_REQUIRED"
    assert "UNSUPPORTED_DESTINATION" in category.review_reasons
    assert not hasattr(category.policy_record, "contact_email_demo")
    assert not hasattr(category.policy_record, "mock_webhook_id")


def test_real_contact_is_never_an_approved_simulated_destination():
    department = _approved_organizer_department(is_real_contact=True)
    category = _category(
        category_id="ORG-REAL-CONTACT",
        department_id=department.department_id,
        department_name=department.department_name,
    )
    mapping = _map(
        _pack(
            categories=(category,),
            departments=(department,),
        )
    )

    assert mapping.categories[0].destination_status == "UNSUPPORTED_DESTINATION"
    assert mapping.categories[0].routing_status == "HUMAN_REVIEW_REQUIRED"


def test_mapping_conflict_blocks_affected_category_without_mutating_baseline():
    baseline_categories, baseline_departments = _baseline()
    existing = baseline_categories[0]
    before = dict(existing)
    department = _approved_organizer_department(existing["department_id"])
    conflicting_category = _category(
        category_id=existing["category_id"],
        category="Conflicting category label",
        department_id=department.department_id,
        department_name=department.department_name,
    )
    mapping = _map(
        _pack(
            categories=(conflicting_category,),
            departments=(department,),
        ),
        existing_categories=baseline_categories,
        existing_departments=baseline_departments,
    )

    assert mapping.report.compatible is False
    assert any(conflict.entity == "category" for conflict in mapping.report.conflicts)
    assert mapping.categories[0].routing_status == "HUMAN_REVIEW_REQUIRED"
    assert "BASELINE_CATEGORY_CONFLICT" in mapping.categories[0].review_reasons
    assert existing == before


@pytest.mark.parametrize(
    ("category_count", "department_count"),
    [(0, 0), (8, 9), (9, 8)],
)
def test_empty_or_incomplete_baseline_is_rejected(category_count, department_count):
    baseline_categories, baseline_departments = _baseline()
    with pytest.raises(OrganizerPolicyMappingError, match="complete nine-category"):
        _map(
            _pack(),
            existing_categories=baseline_categories[:category_count],
            existing_departments=baseline_departments[:department_count],
        )


def test_nine_arbitrary_records_do_not_count_as_the_judging_baseline():
    baseline_categories, baseline_departments = _baseline()
    baseline_categories[0] = {
        **baseline_categories[0],
        "department_id": "D001",
    }
    baseline_departments[0] = {
        **baseline_departments[0],
        "department_id": "D001",
    }

    with pytest.raises(OrganizerPolicyMappingError, match="not the approved"):
        _map(
            _pack(),
            existing_categories=baseline_categories,
            existing_departments=baseline_departments,
        )


def test_arbitrary_adapter_id_is_not_an_approved_destination():
    department = _department(department_id="D001")
    mapping = _map(_pack(departments=(department,)))

    assert mapping.categories[0].destination_status == "UNSUPPORTED_DESTINATION"
    assert mapping.categories[0].routing_status == "HUMAN_REVIEW_REQUIRED"


def test_pack_without_judging_loader_provenance_is_rejected():
    pack = _pack()
    public_loader_pack = replace(pack, _judging_loader_proof=None)

    with pytest.raises(OrganizerPolicyMappingError, match="judging-only loader"):
        _map(public_loader_pack)


def test_mapping_requires_explicit_opt_in():
    baseline_categories, baseline_departments = _baseline()
    with pytest.raises(OrganizerPolicyMappingError, match="explicit opt-in"):
        build_organizer_policy_mapping(
            _pack(),
            existing_categories=baseline_categories,
            existing_departments=baseline_departments,
        )


def test_mapping_rejects_nonjudging_execution_mode(monkeypatch):
    pack = _pack()
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")

    with pytest.raises(OrganizerPolicyMappingError, match="JUDGING_MODE"):
        _map(pack)


def test_mapping_rejects_disabled_feature_flag(monkeypatch):
    pack = _pack()
    monkeypatch.setenv("JUDGING_ORGANIZER_PACK_ENABLED", "false")

    with pytest.raises(OrganizerPolicyMappingError, match="disabled"):
        _map(pack)


def test_unapproved_pack_is_rejected():
    pack = _pack()
    unapproved = replace(
        pack,
        _approval_proof=object(),
        _judging_loader_proof=object(),
    )

    with pytest.raises(OrganizerPolicyMappingError, match="judging-only loader"):
        _map(unapproved)
