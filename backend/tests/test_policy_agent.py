from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_AI_AGENTS_DIR = _BACKEND_DIR.parent / "ai-agents"
for _p in (str(_BACKEND_DIR), str(_AI_AGENTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from database import Base, get_db  # noqa: E402
from conftest import (  # noqa: E402
    authorize_test_admin,
    get_admin_grievance,
    post_confirmed_grievance,
)
from main import app  # noqa: E402
from policy_agent.engine import evaluate_policy, match_category_entries  # noqa: E402
from policy_agent.importer import parse_and_validate_dataset  # noqa: E402
from policy_agent.schemas import (  # noqa: E402
    CategoryMasterRecordInput,
    DepartmentDirectoryPolicyEntry,
    PolicyEvaluationInput,
)
from policy_agent.workflow import ConfirmedGrievanceWorkflow  # noqa: E402


def _synthetic_master() -> list[CategoryMasterRecordInput]:
    return [
        CategoryMasterRecordInput(
            category_id="CAT001",
            category="Water Supply",
            subcategory="Pipeline & Supply",
            department_id="DEP001",
            department="Water Department",
            jurisdiction=["Ward 1", "Ward 4", "Ward 7"],
            sla_days=3,
            sensitive=False,
            identity_hiding_required=False,
            default_officer="Water Executive Engineer",
            keywords=["water", "paani", "pipeline"],
        ),
        CategoryMasterRecordInput(
            category_id="CAT002",
            category="Road Damage",
            subcategory="Potholes & Resurfacing",
            department_id="DEP002",
            department="Public Works Department",
            jurisdiction=["All"],
            sla_days=5,
            sensitive=False,
            identity_hiding_required=False,
            default_officer="PWD District Engineer",
            keywords=["pothole", "road", "roads"],
        ),
        CategoryMasterRecordInput(
            category_id="CAT003",
            category="Vigilance & Corruption",
            subcategory="Bribery Allegation",
            department_id="DEP003",
            department="District Vigilance Cell",
            jurisdiction=["All"],
            sla_days=2,
            sensitive=True,
            identity_hiding_required=True,
            default_officer="District Vigilance Officer",
            keywords=["bribe", "corruption"],
        ),
        CategoryMasterRecordInput(
            category_id="CAT004",
            category="Public Safety Harassment",
            subcategory="Whistleblower Protection",
            department_id="DEP004",
            department="District Magistrate Office",
            jurisdiction=["All"],
            sla_days=2,
            sensitive=False,
            identity_hiding_required=True,
            keywords=["harassment", "whistleblower"],
        ),
    ]


def _synthetic_directory() -> list[DepartmentDirectoryPolicyEntry]:
    return [
        DepartmentDirectoryPolicyEntry(
            department_id="DEP001",
            department="Water Department",
            jurisdiction=["All"],
        ),
        DepartmentDirectoryPolicyEntry(
            department_id="DEP002",
            department="Public Works Department",
            jurisdiction=["All"],
        ),
        DepartmentDirectoryPolicyEntry(
            department_id="DEP003",
            department="District Vigilance Cell",
            jurisdiction=["All"],
        ),
        DepartmentDirectoryPolicyEntry(
            department_id="DEP004",
            department="District Magistrate Office",
            jurisdiction=["All"],
        ),
    ]


def _electrical_master(*, jurisdiction=None):
    return CategoryMasterRecordInput(
        category_id="C010",
        category="Street Lighting and Electricity",
        subcategory="Exposed wire / electrical hazard",
        department_id="D005",
        department="Electricity Distribution Department",
        jurisdiction=jurisdiction,
        sla_days=1,
        sensitive=True,
        identity_hiding_required=True,
        auto_resolution_allowed=False,
    )


def _electrical_directory(*, jurisdiction=None, is_active=True):
    return [
        DepartmentDirectoryPolicyEntry(
            department_id="D005",
            department="Electricity Distribution Department",
            jurisdiction=jurisdiction if jurisdiction is not None else ["Nanded"],
            is_active=is_active,
        )
    ]


@pytest.fixture()
def isolated_api_client(tmp_path, monkeypatch):
    db_file = tmp_path / "test_policy_agent.db"
    test_engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)
    Base.metadata.create_all(bind=test_engine)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    monkeypatch.setenv("ADMIN_API_KEY", "test-secret-admin-key")
    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            authorize_test_admin(client, TestingSessionLocal)
            yield client
    finally:
        app.dependency_overrides.clear()
        test_engine.dispose()


def _official_water_master() -> list[CategoryMasterRecordInput]:
    shared = {
        "category": "Water Supply",
        "department_id": "D002",
        "department": "Water Department",
        "jurisdiction": ["Ward 1"],
        "sensitive": False,
        "identity_hiding_required": False,
    }
    return [
        CategoryMasterRecordInput(
            category_id="C003",
            subcategory="Pipeline leakage",
            sla_days=3,
            **shared,
        ),
        CategoryMasterRecordInput(
            category_id="C004",
            subcategory="Irregular water supply",
            sla_days=5,
            **shared,
        ),
        CategoryMasterRecordInput(
            category_id="C005",
            subcategory="Water quality concern",
            sla_days=2,
            **shared,
        ),
    ]


def _official_water_directory(
    jurisdictions: list[str] | None = None,
) -> list[DepartmentDirectoryPolicyEntry]:
    return [
        DepartmentDirectoryPolicyEntry(
            department_id="D002",
            department="Water Department",
            jurisdiction=jurisdictions if jurisdictions is not None else ["Ward 1"],
        )
    ]


def test_pipeline_leakage_selects_c003():
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="A pipeline is leaking water in Ward 1.",
            suggested_category="Water Supply",
            location="Ward 1",
            citizen_confirmed=True,
        ),
        _official_water_master(),
        _official_water_directory(),
    )
    assert decision.policy_status == "APPROVED"
    assert decision.category_id == "C003"
    assert "leak or rupture" in " ".join(decision.policy_evidence)


def test_irregular_water_supply_selects_c004():
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="No water supply has arrived for five days in Ward 1.",
            suggested_category="Water Supply",
            location="Ward 1",
            citizen_confirmed=True,
        ),
        _official_water_master(),
        _official_water_directory(),
    )
    assert decision.policy_status == "APPROVED"
    assert decision.category_id == "C004"
    assert "availability or interruption" in " ".join(decision.policy_evidence)


def test_not_received_drinking_water_selects_c004():
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint=(
                "Our village has not received drinking water for the last five days."
            ),
            suggested_category="Water Supply",
            location="Ward 1",
            citizen_confirmed=True,
        ),
        _official_water_master(),
        _official_water_directory(),
    )
    assert decision.policy_status == "APPROVED"
    assert decision.category_id == "C004"


def test_low_water_pressure_selects_c004():
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="Residents report low water pressure in taps in Ward 1.",
            suggested_category="Water Supply",
            location="Ward 1",
            citizen_confirmed=True,
        ),
        _official_water_master(),
        _official_water_directory(),
    )
    assert decision.policy_status == "APPROVED"
    assert decision.category_id == "C004"


def test_water_quality_concern_selects_c005():
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="The supplied water is contaminated in Ward 1.",
            suggested_category="Water Supply",
            location="Ward 1",
            citizen_confirmed=True,
        ),
        _official_water_master(),
        _official_water_directory(),
    )
    assert decision.policy_status == "APPROVED"
    assert decision.category_id == "C005"
    assert "quality or contamination" in " ".join(decision.policy_evidence)


def test_generic_water_supply_parent_is_not_a_final_category_selection():
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="Water supply issue in Ward 1.",
            suggested_category="Water Supply",
            location="Ward 1",
            citizen_confirmed=True,
        ),
        _official_water_master(),
        _official_water_directory(),
    )
    assert decision.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert decision.category_id is None
    assert decision.department_assigned is None
    assert all(category_id in (decision.review_reason or "") for category_id in (
        "C003",
        "C004",
        "C005",
    ))


def test_ambiguous_water_complaint_requires_human_review():
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint=(
                "A water pipe leaks and the supplied water tastes dirty in Ward 1."
            ),
            suggested_category="Water Supply",
            location="Ward 1",
            citizen_confirmed=True,
        ),
        _official_water_master(),
        _official_water_directory(),
    )
    assert decision.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert decision.requires_human_review is True
    assert decision.category_id is None
    assert decision.department_assigned is None
    assert "C003" in (decision.review_reason or "")
    assert "C005" in (decision.review_reason or "")


@pytest.mark.parametrize(
    "complaint",
    [
        "There is no pipeline leakage in Ward 1.",
        "The water is not contaminated in Ward 1.",
    ],
)
def test_negated_subcategory_evidence_does_not_select_a_category(complaint):
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint=complaint,
            suggested_category="Water Supply",
            location="Ward 1",
            citizen_confirmed=True,
        ),
        _official_water_master(),
        _official_water_directory(),
    )
    assert decision.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert decision.category_id is None
    assert decision.department_assigned is None


def test_specific_category_does_not_assign_outside_verified_jurisdiction():
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="No water supply for five days.",
            suggested_category="Water Supply",
            location="Chhatrapati Sambhajinagar",
            citizen_confirmed=True,
        ),
        _official_water_master(),
        _official_water_directory(),
    )
    assert decision.policy_status == "JURISDICTION_UNVERIFIED"
    assert decision.category_id == "C004"
    assert decision.department_assigned is None
    assert decision.requires_human_review is True


def test_missing_category_jurisdiction_uses_verified_department_directory():
    entries = [
        entry.model_copy(update={"jurisdiction": None})
        for entry in _official_water_master()
    ]
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="A pipeline is leaking water in Ward 1.",
            suggested_category="Water Supply",
            location="Ward 1",
            citizen_confirmed=True,
        ),
        entries,
        _official_water_directory(),
    )

    assert decision.policy_status == "APPROVED"
    assert decision.department_assigned == "Water Department"
    assert decision.requires_human_review is False
    assert decision._jurisdiction_verified is True


def test_electrical_hazard_matches_c010_and_nanded_directory_without_category_jurisdiction(
    monkeypatch,
):
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    monkeypatch.setenv("JANSETU_DEMO_DISTRICT_ID", "DEMO-DISTRICT-NANDED")
    from policy_agent.workflow import _verified_deployment_district_id

    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="An exposed electrical wire is hanging near a public path.",
            problem="An exposed electrical wire",
            suggested_category="Electricity & Streetlights",
            location="Nanded",
            citizen_confirmed=True,
        ),
        [_electrical_master()],
        _electrical_directory(),
    )

    assert decision.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert decision.category_id == "C010"
    assert decision.department_id == "D005"
    assert decision.department_assigned == "Electricity Distribution Department"
    assert decision.is_sensitive is True
    assert decision.identity_hiding_required is True
    assert decision.requires_human_review is True
    assert decision.auto_resolution_allowed is False
    assert decision._jurisdiction_verified is True
    assert _verified_deployment_district_id(decision) == "DEMO-DISTRICT-NANDED"


def test_explicit_category_jurisdiction_remains_an_additional_restriction():
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="An exposed electrical wire is hanging near a public path.",
            suggested_category="Exposed wire / electrical hazard",
            location="Nanded",
            citizen_confirmed=True,
        ),
        [_electrical_master(jurisdiction=["Ardhapur"])],
        _electrical_directory(),
    )

    assert decision.policy_status == "JURISDICTION_UNVERIFIED"
    assert decision.category_id == "C010"
    assert decision.department_assigned is None
    assert decision._jurisdiction_verified is False


def test_outside_department_directory_jurisdiction_fails_closed():
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="An exposed electrical wire is hanging near a public path.",
            suggested_category="Exposed wire / electrical hazard",
            location="Pune",
            citizen_confirmed=True,
        ),
        [_electrical_master()],
        _electrical_directory(),
    )

    assert decision.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert decision.category_id == "C010"
    assert decision.department_assigned is None
    assert decision.requires_human_review is True
    assert decision._jurisdiction_verified is False


def test_inactive_department_directory_entry_fails_closed():
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="An exposed electrical wire is hanging near a public path.",
            suggested_category="Exposed wire / electrical hazard",
            location="Nanded",
            citizen_confirmed=True,
        ),
        [_electrical_master()],
        _electrical_directory(is_active=False),
    )

    assert decision.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert decision.department_assigned is None
    assert decision.requires_human_review is True
    assert decision._jurisdiction_verified is False


def test_department_directory_without_jurisdiction_fails_closed():
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="An exposed electrical wire is hanging near a public path.",
            suggested_category="Exposed wire / electrical hazard",
            location="Nanded",
            citizen_confirmed=True,
        ),
        [_electrical_master()],
        [
            DepartmentDirectoryPolicyEntry(
                department_id="D005",
                department="Electricity Distribution Department",
                jurisdiction=None,
            )
        ],
    )

    assert decision.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert decision.department_assigned is None
    assert decision.requires_human_review is True
    assert decision._jurisdiction_verified is False


def test_invalid_department_directory_mapping_fails_closed():
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="An exposed electrical wire is hanging near a public path.",
            suggested_category="Exposed wire / electrical hazard",
            location="Nanded",
            citizen_confirmed=True,
        ),
        [
            _electrical_master().model_copy(
                update={"department_id": "UNKNOWN", "department": "Unknown"}
            )
        ],
        _electrical_directory(),
    )

    assert decision.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert decision.department_assigned is None
    assert decision.requires_human_review is True
    assert decision._jurisdiction_verified is False


def test_invalid_category_remains_under_human_review():
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="A civic issue has been reported in Nanded.",
            suggested_category="Not an active Category Master entry",
            location="Nanded",
            citizen_confirmed=True,
        ),
        [_electrical_master()],
        _electrical_directory(),
    )

    assert decision.policy_status == "CATEGORY_NOT_FOUND"
    assert decision.category_id is None
    assert decision.department_assigned is None
    assert decision.requires_human_review is True
    assert decision._jurisdiction_verified is False


def test_unlisted_broad_category_label_does_not_resolve_from_single_generic_term():
    entries = [
        _electrical_master(),
        CategoryMasterRecordInput(
            category_id="C009",
            category="Street Lighting and Electricity",
            subcategory="Streetlight not working",
            department_id="D005",
            department="Electricity Distribution Department",
            jurisdiction=None,
            sla_days=5,
            sensitive=False,
            identity_hiding_required=False,
            auto_resolution_allowed=True,
        ),
    ]
    policy_input = PolicyEvaluationInput(
        original_complaint="There is an electricity and streetlights issue in Nanded.",
        suggested_category="Electricity & Streetlights",
        location="Nanded",
        citizen_confirmed=True,
    )

    matches, strategy = match_category_entries(
        suggested_category=policy_input.suggested_category,
        complaint_text=policy_input.original_complaint,
        problem=policy_input.problem,
        entries=entries,
    )
    decision = evaluate_policy(policy_input, entries, _electrical_directory())

    assert matches == []
    assert strategy == "no_match"
    assert decision.policy_status == "CATEGORY_NOT_FOUND"
    assert decision.requires_human_review is True
    assert decision.department_assigned is None


def test_missing_department_directory_jurisdiction_blocks_automatic_assignment():
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="A pipeline is leaking water in Ward 1.",
            suggested_category="Water Supply",
            location="Ward 1",
            citizen_confirmed=True,
        ),
        _official_water_master(),
        [
            DepartmentDirectoryPolicyEntry(
                department_id="D002",
                department="Water Department",
                jurisdiction=None,
            )
        ],
    )

    assert decision.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert decision.department_assigned is None
    assert decision.requires_human_review is True


def test_empty_category_and_directory_jurisdictions_block_automatic_assignment():
    entries = [
        entry.model_copy(update={"jurisdiction": []})
        for entry in _official_water_master()
    ]
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="A pipeline is leaking water in Ward 1.",
            suggested_category="Water Supply",
            location="Ward 1",
            citizen_confirmed=True,
        ),
        entries,
        _official_water_directory(jurisdictions=[]),
    )

    assert decision.policy_status == "JURISDICTION_UNVERIFIED"
    assert decision.department_assigned is None
    assert decision.requires_human_review is True


def test_explicit_category_and_directory_jurisdictions_allow_supported_ward():
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="A pipeline is leaking water in Ward 1.",
            suggested_category="Water Supply",
            location="Ward 1, near the market",
            citizen_confirmed=True,
        ),
        _official_water_master(),
        _official_water_directory(),
    )

    assert decision.policy_status == "APPROVED"
    assert decision.department_assigned == "Water Department"


def test_blank_jurisdiction_configuration_fails_closed():
    entries = [
        entry.model_copy(update={"jurisdiction": [" "]})
        for entry in _official_water_master()
    ]
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="A pipeline is leaking water in Ward 1.",
            suggested_category="Water Supply",
            location="Ward 1",
            citizen_confirmed=True,
        ),
        entries,
        _official_water_directory(),
    )

    assert decision.policy_status == "JURISDICTION_UNVERIFIED"
    assert decision.department_assigned is None
    assert decision.requires_human_review is True


def test_ambiguous_jurisdiction_matches_fail_closed():
    entries = [
        entry.model_copy(update={"jurisdiction": ["Ward 1", "Ward 1 East"]})
        for entry in _official_water_master()
    ]
    directory = [
        DepartmentDirectoryPolicyEntry(
            department_id="D002",
            department="Water Department",
            jurisdiction=["Ward 1", "Ward 1 East"],
        )
    ]
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="A pipeline is leaking water in Ward 1 East.",
            suggested_category="Water Supply",
            location="Ward 1 East",
            citizen_confirmed=True,
        ),
        entries,
        directory,
    )

    assert decision.policy_status == "JURISDICTION_UNVERIFIED"
    assert decision.department_assigned is None
    assert decision.requires_human_review is True


# 1. Valid specific water-supply category
def test_specific_water_supply_category():
    reg_ts = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc)
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="A pipeline is leaking in Ward 4.",
            suggested_category="Water Supply",
            location="Ward 4, Near Bus Stand",
            citizen_confirmed=True,
            registration_timestamp=reg_ts,
        ),
        _synthetic_master(),
        _synthetic_directory(),
    )
    assert decision.policy_status == "APPROVED"
    assert decision.category_id == "CAT001"
    assert decision.validated_category == "Water Supply"
    assert decision.department_id == "DEP001"
    assert decision.department_assigned == "Water Department"
    assert decision.sla_days == 3
    assert decision.due_at == reg_ts + timedelta(days=3)
    assert decision.requires_human_review is False


# 2. Valid Road Damage category
def test_valid_road_damage_category():
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="Large pothole on Station Road causing accidents.",
            suggested_category="Road Damage",
            location="Station Road",
            citizen_confirmed=True,
        ),
        _synthetic_master(),
        _synthetic_directory(),
    )
    assert decision.policy_status == "APPROVED"
    assert decision.category_id == "CAT002"
    assert decision.department_assigned == "Public Works Department"
    assert decision.sla_days == 5
    assert decision.requires_human_review is False


# 3. Unknown category
def test_unknown_category_returns_category_not_found_and_human_review():
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="Stray space debris near Ward 4 park.",
            suggested_category="Space Debris Management",
            location="Ward 4",
            citizen_confirmed=True,
        ),
        _synthetic_master(),
        _synthetic_directory(),
    )
    assert decision.policy_status == "CATEGORY_NOT_FOUND"
    assert decision.department_assigned is None
    assert decision.requires_human_review is True
    assert decision.review_reason is not None


# 4. Sensitive complaint
def test_sensitive_complaint_routed_to_human_review_not_rejected():
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="Official demanded bribe for water pipe repair in Ward 4.",
            suggested_category="Water Supply",
            location="Ward 4",
            is_sensitive=True,
            citizen_confirmed=True,
        ),
        _synthetic_master(),
        _synthetic_directory(),
    )
    assert decision.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert decision.is_sensitive is True
    assert decision.requires_human_review is True
    assert "sensitive" in (decision.review_reason or "").lower()


def test_category_sensitivity_and_identity_hiding_still_require_review():
    sensitive_entry = CategoryMasterRecordInput(
        category_id="SENSITIVE-01",
        category="Public Safety",
        subcategory="Harassment",
        department_id="DEP-SAFE",
        department="Authorized Review Office",
        jurisdiction=["Ward 2"],
        sla_days=2,
        sensitive=True,
        identity_hiding_required=True,
    )
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="Harassment by a contractor in Ward 2.",
            suggested_category="Harassment",
            location="Ward 2",
            citizen_confirmed=True,
        ),
        [sensitive_entry],
        [
            DepartmentDirectoryPolicyEntry(
                department_id="DEP-SAFE",
                department="Authorized Review Office",
                jurisdiction=["Ward 2"],
            )
        ],
    )

    assert decision.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert decision.is_sensitive is True
    assert decision.identity_hiding_required is True
    assert decision.requires_human_review is True


# 5. Identity-hiding requirement + PII protection on public citizen endpoint
def test_identity_hiding_requirement_and_public_pii_masking(isolated_api_client):
    master_json = json.dumps([item.model_dump() for item in _synthetic_master()])
    imp = isolated_api_client.post(
        "/admin/policy/master/import",
        headers={"X-Admin-Key": "test-secret-admin-key"},
        json={
            "source_format": "json",
            "filename": "synthetic_master.json",
            "raw_content": master_json,
            "uploaded_by": "TestAdmin",
        },
    )
    assert imp.status_code == 201

    reg = post_confirmed_grievance(
        isolated_api_client,
        {
            "complaint_text": "Harassment by contractor; call me at 9876543210 or citizen@example.com.",
            "location": "Ward 4",
            "suggested_category": "Public Safety Harassment",
            "is_sensitive": False,
        },
    )
    assert reg.status_code == 201
    registration = reg.json()
    gid = registration["grievance_id"]
    assert registration["category"] == "Confidential case under human review"
    assert registration["department"] is None
    assert "9876543210" not in json.dumps(registration)
    assert "citizen@example.com" not in json.dumps(registration)

    public_get = isolated_api_client.get(
        f"/track/{gid}",
        headers={
            "Authorization": "",
            "X-Citizen-Tracking-Credential": registration["tracking_credential"],
        },
    )
    assert public_get.status_code == 200
    assert "9876543210" not in public_get.text
    assert "citizen@example.com" not in public_get.text
    assert "complaint_text" not in public_get.json()
    assert isolated_api_client.get(
        f"/grievances/{gid}", headers={"Authorization": ""}
    ).status_code == 401

    # Admin GET preserves full unmasked complaint & review reason for authorized review
    admin_get = get_admin_grievance(isolated_api_client, gid)
    assert "9876543210" in admin_get["complaint_text"]
    assert admin_get["review_reason"] is not None


def test_public_responses_mask_common_identifiers_without_sensitive_category(
    isolated_api_client,
):
    complaint = (
        "Water outage in Ward 4. Contact 9876543210, "
        "citizen@example.com, PAN ABCDE1234F, Aadhaar 1234 5678 9012."
    )
    response = post_confirmed_grievance(
        isolated_api_client,
        {
            "complaint_text": complaint,
            "location": "Ward 4",
            "suggested_category": "Water Supply",
            "is_sensitive": False,
        },
    )
    assert response.status_code == 201
    grievance_id = response.json()["grievance_id"]

    public_responses = [
        response.json(),
        isolated_api_client.get(
            f"/track/{grievance_id}",
            headers={
                "Authorization": "",
                "X-Citizen-Tracking-Credential": response.json()[
                    "tracking_credential"
                ],
            },
        ).json(),
    ]
    for public_response in public_responses:
        serialized = json.dumps(public_response)
        for private_value in (
            "9876543210",
            "citizen@example.com",
            "ABCDE1234F",
            "1234 5678 9012",
        ):
            assert private_value not in serialized
        assert "complaint_text" not in public_response


# 6. Missing location
def test_missing_location_returns_jurisdiction_unverified():
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="Water has not been supplied for 3 days.",
            suggested_category="Water Supply",
            location=None,
            citizen_confirmed=True,
        ),
        _synthetic_master(),
        _synthetic_directory(),
    )
    assert decision.policy_status == "JURISDICTION_UNVERIFIED"
    assert decision.department_assigned is None
    assert decision.requires_human_review is True


# 7. Invalid department mapping
def test_invalid_department_mapping_flags_human_review():
    # Construct entry bypassing validator with blank/placeholder department
    bad_entry = CategoryMasterRecordInput.model_construct(
        category_id="CAT999",
        category="Drainage",
        subcategory=None,
        department_id=None,
        department="Pending",
        jurisdiction=["All"],
        sla_days=4,
        sensitive=False,
        identity_hiding_required=False,
        default_officer=None,
        keywords=None,
    )
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="Drainage overflow in Ward 4.",
            suggested_category="Drainage",
            location="Ward 4",
            citizen_confirmed=True,
        ),
        [bad_entry],
    )
    assert decision.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert decision.department_assigned is None
    assert decision.requires_human_review is True


def test_department_directory_mismatch_blocks_automatic_routing():
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="A pipeline is leaking in Ward 4.",
            suggested_category="Water Supply",
            location="Ward 4",
            citizen_confirmed=True,
        ),
        _synthetic_master(),
        [
            DepartmentDirectoryPolicyEntry(
                department_id="DEP001",
                department="Unrelated Department",
                jurisdiction=["All"],
            )
        ],
    )

    assert decision.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert decision.department_assigned is None
    assert decision.sla_days == 3
    assert decision.due_at is not None
    assert decision.requires_human_review is True
    assert "Department Directory" in (decision.review_reason or "")


def test_department_directory_jurisdiction_blocks_unsupported_ward():
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="A pipeline is leaking in Ward 4.",
            suggested_category="Water Supply",
            location="Ward 4",
            citizen_confirmed=True,
        ),
        _synthetic_master(),
        [
            DepartmentDirectoryPolicyEntry(
                department_id="DEP001",
                department="Water Department",
                jurisdiction=["Ward 1"],
            )
        ],
    )

    assert decision.policy_status == "HUMAN_REVIEW_REQUIRED"
    assert decision.department_assigned is None
    assert "does not verify" in (decision.review_reason or "")


# 8. Unverified jurisdiction
def test_unverified_jurisdiction_blocks_auto_routing():
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="A pipeline is leaking in Ward 99.",
            suggested_category="Water Supply",
            location="Ward 99",
            citizen_confirmed=True,
        ),
        _synthetic_master(),
        _synthetic_directory(),
    )
    assert decision.policy_status == "JURISDICTION_UNVERIFIED"
    assert decision.department_assigned is None
    assert decision.requires_human_review is True


# 9. Missing Category Master -> MASTER_DATA_UNAVAILABLE & safe DB registration
def test_missing_category_master_returns_master_data_unavailable(isolated_api_client):
    status_res = isolated_api_client.get("/policy/master/status")
    assert status_res.status_code == 200
    assert status_res.json()["available"] is False

    eval_res = isolated_api_client.post(
        "/policy/evaluate",
        json={
            "original_complaint": "No water in Ward 4 for 4 days.",
            "suggested_category": "Water Supply",
            "location": "Ward 4",
            "citizen_confirmed": True,
        },
    )
    assert eval_res.status_code == 200
    assert eval_res.json()["policy_status"] == "MASTER_DATA_UNAVAILABLE"
    assert eval_res.json()["department_assigned"] is None
    assert eval_res.json()["requires_human_review"] is True

    # Confirmed complaint still registers, stays unassigned, and routes to manual review
    reg = post_confirmed_grievance(
        isolated_api_client,
        {
            "complaint_text": "No water in Ward 4 for 4 days.",
            "location": "Ward 4",
            "suggested_category": "Water Supply",
        },
    )
    assert reg.status_code == 201
    created = get_admin_grievance(
        isolated_api_client, reg.json()["grievance_id"]
    )
    assert created["policy_status"] == "MASTER_DATA_UNAVAILABLE"
    assert created["department"] == "Pending Policy Check"
    assert created["status"] == "Under Review"
    assert created["requires_human_review"] is True


# 10. SLA due-date calculation
def test_sla_due_date_calculation_exact():
    reg_ts = datetime(2026, 12, 5, 14, 30, 0, tzinfo=timezone.utc)
    decision = evaluate_policy(
        PolicyEvaluationInput(
            original_complaint="Severe potholes on Main Road.",
            suggested_category="Road Damage",
            location="Main Road",
            citizen_confirmed=True,
            registration_timestamp=reg_ts,
        ),
        _synthetic_master(),
        _synthetic_directory(),
    )
    assert decision.sla_days == 5
    assert decision.due_at == datetime(2026, 12, 10, 14, 30, 0, tzinfo=timezone.utc)


# 11. Human-review routing & policy decision retrieval API
def test_human_review_routing_and_decision_retrieval(isolated_api_client):
    csv_data = (
        "cat_code,cat_name,subcat,dept_code,dept_name,areas,days,is_sens,hide_id\n"
        "CAT001,Water Supply,Pipeline leakage,DEP001,Water Department,\"Ward 1,Ward 4\",3,false,false\n"
        "CAT003,Vigilance,,DEP003,Vigilance Cell,All,2,true,true\n"
    )
    mapping = {
        "category_id": "cat_code",
        "category": "cat_name",
        "subcategory": "subcat",
        "department_id": "dept_code",
        "department": "dept_name",
        "jurisdiction": "areas",
        "sla_days": "days",
        "sensitive": "is_sens",
        "identity_hiding_required": "hide_id",
    }

    # Unauthenticated import rejected
    unauth = isolated_api_client.post(
        "/admin/policy/master/import",
        headers={"Authorization": ""},
        json={"source_format": "csv", "raw_content": csv_data, "field_mapping": mapping},
    )
    assert unauth.status_code == 401

    # Authorized CSV import with custom field mapping succeeds
    master_payload = {
        "source_format": "csv",
        "filename": "district_master.csv",
        "raw_content": csv_data,
        "field_mapping": mapping,
        "uploaded_by": "DistrictAdmin",
    }
    admin_headers = {"X-Admin-Key": "test-secret-admin-key"}
    imp = isolated_api_client.post(
        "/admin/policy/master/import",
        headers=admin_headers,
        json=master_payload,
    )
    assert imp.status_code == 201
    assert imp.json()["record_count"] == 2

    repeated_imp = isolated_api_client.post(
        "/admin/policy/master/import",
        headers=admin_headers,
        json=master_payload,
    )
    assert repeated_imp.status_code == 201
    assert repeated_imp.json()["dataset_id"] == imp.json()["dataset_id"]
    assert "no duplicate was created" in repeated_imp.json()["message"]

    directory_import = isolated_api_client.post(
        "/admin/directory/import",
        headers=admin_headers,
        json={
            "source_format": "json",
            "raw_content": json.dumps(
                [
                    {
                        "officer_id": "OFF-WATER-TEST",
                        "officer_name": "Test Water Officer",
                        "department_id": "DEP001",
                        "department": "Water Department",
                        "jurisdiction": ["All"],
                    },
                    {
                        "officer_id": "OFF-VIGILANCE-TEST",
                        "officer_name": "Test Vigilance Officer",
                        "department_id": "DEP003",
                        "department": "Vigilance Cell",
                        "jurisdiction": ["All"],
                    },
                ]
            ),
        },
    )
    assert directory_import.status_code == 201

    # Approved case routes to Assigned + Water Department
    approved_res = post_confirmed_grievance(
        isolated_api_client,
        {
            "complaint_text": "Pipeline burst near Ward 4 school.",
            "location": "Ward 4",
            "suggested_category": "Water Supply",
            "reported_severity": 2,
            "reported_urgency": 2,
            "reported_affected_population": 2,
        },
    )
    assert approved_res.status_code == 201
    approved = get_admin_grievance(
        isolated_api_client, approved_res.json()["grievance_id"]
    )
    assert approved["policy_status"] == "APPROVED"
    assert approved["status"] == "Assigned"
    assert approved["department"] == "Water Department"
    assert approved["sla_days"] == 3
    assert approved["priority_assessment"]["total_score"] == 6
    assert approved["priority_assessment"]["priority_band"] == "ELEVATED"
    assert approved["due_at"] is not None

    # Unknown category routes to Under Review
    review_res = post_confirmed_grievance(
        isolated_api_client,
        {
            "complaint_text": "Unlisted civic grievance in Ward 4.",
            "location": "Ward 4",
            "suggested_category": "Unknown Category",
        },
    )
    assert review_res.status_code == 201
    review = get_admin_grievance(
        isolated_api_client, review_res.json()["grievance_id"]
    )
    assert review["policy_status"] == "CATEGORY_NOT_FOUND"
    assert review["status"] == "Under Review"
    assert review["department"] == "Pending Policy Check"
    assert review["requires_human_review"] is True

    # Retrieve persisted decision via GET /policy/decisions/{grievance_id}
    dec = isolated_api_client.get(f"/policy/decisions/{approved['grievance_id']}")
    assert dec.status_code == 200
    assert dec.json()["policy_status"] == "APPROVED"
    assert dec.json()["department_assigned"] == "Water Department"
    assert dec.json()["due_at"] == approved["due_at"]


# 12. Citizen confirmation safety & malformed dataset rejection
def test_citizen_confirmation_safety_and_dataset_validation():
    workflow = ConfirmedGrievanceWorkflow()
    unconfirmed_state = workflow.run(
        PolicyEvaluationInput(
            original_complaint="No water in Ward 4.",
            suggested_category="Water Supply",
            location="Ward 4",
            citizen_confirmed=False,
        ),
        _synthetic_master(),
    )
    assert unconfirmed_state["next_stage"] == "clarification_required"
    assert unconfirmed_state["assigned_status"] == "Clarification Required"
    assert unconfirmed_state["action_agent_ready"] is False

    # Malformed CSV rows must be rejected with clear validation report
    bad_csv = "category_id,category,department,sla_days\nCAT001,Water Supply,,0\n"
    records, report = parse_and_validate_dataset(bad_csv, "csv")
    assert report.valid is False
    assert report.error_count == 1
    assert len(records) == 0
