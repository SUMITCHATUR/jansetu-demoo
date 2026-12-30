from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import models
from auth import AuthRole, AuthenticatedPrincipal
from authz import is_authorized_department_grievance
from database import Base


@pytest.fixture
def authorization_db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'officer-jurisdiction.db'}")
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(bind=engine, autocommit=False, autoflush=False)
    with session_factory() as db:
        db.add(
            models.CategoryMasterDataset(
                filename="demo-category-master.csv",
                source_format="csv",
                raw_content="C001",
                record_count=1,
                is_active=True,
            )
        )
        db.flush()
        dataset = db.query(models.CategoryMasterDataset).one()
        db.add(
            models.CategoryMasterEntry(
                dataset_id=dataset.id,
                category_id="C001",
                category="Roads and Infrastructure",
                subcategory="Potholes",
                department_id="D001",
                department="Public Works Department",
                jurisdiction=None,
                sla_days=5,
                sensitive=False,
                identity_hiding_required=False,
                is_active=True,
            )
        )
        db.add(
            models.DepartmentDirectoryEntry(
                officer_id="OFF-D001",
                officer_name="D001 Synthetic Officer",
                department_id="D001",
                department="Public Works Department",
                jurisdiction=["Nanded"],
                role="Department Officer",
                contact_channel="DEV_MOCK_ADAPTER",
                is_active=True,
            )
        )
        db.commit()
        yield db
    engine.dispose()


def _principal():
    return AuthenticatedPrincipal(
        user_id=1,
        username="officer_demo",
        role=AuthRole.DEPARTMENT_OFFICER,
        department_id="D001",
        district_id=None,
    )


def _grievance(**overrides):
    values = {
        "grievance_id": "GRV-D001-TEST",
        "complaint_text": "Synthetic public works complaint.",
        "location": "Nanded",
        "category": "Roads and Infrastructure",
        "department": "Public Works Department",
        "department_id": "D001",
        "category_id": "C001",
        "policy_status": "APPROVED",
        "status": "Assigned",
        "sensitive": False,
        "identity_hiding_required": False,
        "requires_human_review": False,
        "sla_days": 5,
        "created_at": datetime.now(timezone.utc),
    }
    values.update(overrides)
    return models.Grievance(**values)


def test_valid_d001_category_and_nanded_location_is_authorized(authorization_db):
    grievance = _grievance(location="Nanded, Ward 4")
    assert is_authorized_department_grievance(
        authorization_db,
        grievance,
        _principal(),
    ) is True


def test_wrong_department_is_not_authorized(authorization_db):
    grievance = _grievance(department_id="D002")
    assert is_authorized_department_grievance(
        authorization_db,
        grievance,
        _principal(),
    ) is False


def test_invalid_category_is_not_authorized(authorization_db):
    grievance = _grievance(category_id="C999")
    assert is_authorized_department_grievance(
        authorization_db,
        grievance,
        _principal(),
    ) is False


def test_location_outside_d001_jurisdiction_is_not_authorized(authorization_db):
    grievance = _grievance(location="Mumbai")
    assert is_authorized_department_grievance(
        authorization_db,
        grievance,
        _principal(),
    ) is False


def test_human_review_case_is_not_authorized(authorization_db):
    grievance = _grievance(
        requires_human_review=True,
        policy_status="HUMAN_REVIEW_REQUIRED",
        status="Under Review",
    )
    assert is_authorized_department_grievance(
        authorization_db,
        grievance,
        _principal(),
    ) is False


@pytest.mark.parametrize(
    ("sensitive", "identity_hiding_required"),
    [
        (True, False),
        (False, True),
        (True, True),
    ],
)
def test_sensitive_or_identity_hidden_case_is_not_authorized(
    authorization_db,
    sensitive,
    identity_hiding_required,
):
    grievance = _grievance(
        sensitive=sensitive,
        identity_hiding_required=identity_hiding_required,
        requires_human_review=True,
    )
    assert is_authorized_department_grievance(
        authorization_db,
        grievance,
        _principal(),
    ) is False
