import pytest

from policy_agent.engine import verify_department_directory_mapping
from policy_agent.schemas import DepartmentDirectoryPolicyEntry


@pytest.fixture
def verified_d003_entry():
    return DepartmentDirectoryPolicyEntry(
        department_id="D003",
        department="Sanitation Department",
        jurisdiction=[
            "Nanded", "Ardhapur", "Mudkhed", "Bhokar", "Biloli",
            "Degloor", "Kandhar", "Loha", "Naigaon", "Hadgaon",
            "Kinwat", "Mahur", "Dharmabad", "Umri",
            "Himayatnagar", "Mukhed",
        ],
        is_active=True,
        source_metadata={
            "is_synthetic": True,
            "synthetic_placeholder": True,
            "operational_contact": False,
            "organizer_pack_verified": True,
            "organizer_pack_dataset_id": "hackfusion4-organizer-pack",
            "organizer_pack_manifest_sha256":
                "fc35c5271fcb33e9d44909e4f986e6eb5bbf90f14afc1a3f9a60822d85be8d73",
            "department_directory_sha256":
                "B4D2BE047F36AD622DB6FDEDD98284B4C3B20996321DF671A4A9E21B162938B1",
            "source_fields": {
                "department_id": "D003",
                "department_name": "Sanitation Department",
                "jurisdiction_type": "District-wide",
            },
        },
    )


@pytest.fixture(autouse=True)
def nanded_demo_environment(monkeypatch):
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")
    monkeypatch.setenv("JANSETU_DEMO_DISTRICT_ID", "DEMO-DISTRICT-NANDED")


@pytest.mark.parametrize(
    "location",
    [
        "Ward 5, Shivaji Nagar Bus Stand",
        # Real complaint GRV-2560EB03 location (Marathi/Hindi Devanagari).
        "वार्ड 5, शिवाजी नगर बस स्टैंड के पास",
    ],
)
def test_verified_nanded_demo_locality_allows_d003(
    verified_d003_entry, location
):
    ok, reason = verify_department_directory_mapping(
        "D003",
        "Sanitation Department",
        location,
        [verified_d003_entry],
    )
    assert ok is True, reason
    assert "Nanded demo" in reason


@pytest.mark.parametrize(
    "location",
    [
        "Pune",
        "Pune, Ward 5, Shivaji Nagar Bus Stand",
        "Unknown locality",
        "Ward 6, Shivaji Nagar Bus Stand",
    ],
)
def test_unverified_locality_does_not_use_d003_exception(
    verified_d003_entry, location
):
    ok, reason = verify_department_directory_mapping(
        "D003",
        "Sanitation Department",
        location,
        [verified_d003_entry],
    )
    assert ok is False
    assert "does not verify" in reason


def test_unverified_organizer_metadata_does_not_use_exception(
    verified_d003_entry,
):
    verified_d003_entry.source_metadata["organizer_pack_verified"] = False

    ok, _ = verify_department_directory_mapping(
        "D003",
        "Sanitation Department",
        "Ward 5, Shivaji Nagar Bus Stand",
        [verified_d003_entry],
    )
    assert ok is False


@pytest.fixture
def legacy_organizer_d003_entry():
    """Mirrors the pre-provenance-hash D003 row already in jansetu_demo."""
    return DepartmentDirectoryPolicyEntry(
        department_id="D003",
        department="Sanitation Department",
        jurisdiction=[
            "Nanded", "Ardhapur", "Mudkhed", "Bhokar", "Biloli",
            "Degloor", "Kandhar", "Loha", "Naigaon", "Hadgaon",
            "Kinwat", "Mahur", "Dharmabad", "Umri",
            "Himayatnagar", "Mukhed",
        ],
        is_active=True,
        source_metadata={
            "source_file": "datasets/organizer_pack/department_directory.csv",
            "is_synthetic": True,
            "synthetic_placeholder": True,
            "operational_contact": False,
            "source_fields": {
                "department_id": "D003",
                "department_name": "Sanitation Department",
                "jurisdiction_type": "District-wide",
            },
        },
    )


def test_legacy_organizer_provenance_allows_verified_locality(
    legacy_organizer_d003_entry,
):
    ok, reason = verify_department_directory_mapping(
        "D003",
        "Sanitation Department",
        "वार्ड 5, शिवाजी नगर बस स्टैंड के पास",
        [legacy_organizer_d003_entry],
    )
    assert ok is True, reason
    assert "Nanded demo" in reason


def test_legacy_entry_without_organizer_source_file_rejected(
    legacy_organizer_d003_entry,
):
    legacy_organizer_d003_entry.source_metadata["source_file"] = (
        "manual demo seed (jansetu_demo only)"
    )

    ok, _ = verify_department_directory_mapping(
        "D003",
        "Sanitation Department",
        "वार्ड 5, शिवाजी नगर बस स्टैंड के पास",
        [legacy_organizer_d003_entry],
    )
    assert ok is False
