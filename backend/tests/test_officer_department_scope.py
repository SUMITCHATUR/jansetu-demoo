from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import models
from auth import AuthRole, create_access_token, create_auth_user
from database import Base, get_db


@pytest.fixture
def officer_scope_app(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "AUTH_TOKEN_SECRET",
        "test-only-officer-department-scope-secret-with-enough-bytes",
    )
    monkeypatch.setenv("JANSETU_DEMO_MODE", "true")
    monkeypatch.setenv("JANSETU_EXECUTION_MODE", "LOCAL_TEST_MODE")
    monkeypatch.setenv("JANSETU_DEMO_DISTRICT_ID", "DEMO-DISTRICT-NANDED")
    engine = create_engine(
        f"sqlite:///{tmp_path / 'officer_scope.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)

    with factory() as db:
        dataset = models.CategoryMasterDataset(
            source_format="csv",
            raw_content="demo",
            record_count=5,
            is_active=True,
            uploaded_by="test",
        )
        db.add(dataset)
        db.flush()

        departments = [
            ("D001", "Public Works Department", "C001", "Roads and Infrastructure", "Potholes"),
            ("D002", "Water Supply Department", "C003", "Water Supply", "Pipeline leakage"),
            ("D003", "Sanitation Department", "C006", "Sanitation and Waste", "Garbage collection"),
            ("D004", "Public Health Department", "C011", "Public Health", "Vector control"),
            ("D005", "Electricity Distribution Department", "C009", "Street Lighting and Electricity", "Streetlight outage"),
            ("D021", "Road Inspection Cell", "C021", "Road Inspection", "Pothole inspection"),
        ]
        for dept_id, dept_name, cat_id, cat_name, subcat in departments:
            db.add(
                models.DepartmentDirectoryEntry(
                    officer_id=f"DEMO-OFFICER-{dept_id}",
                    officer_name=f"Demo {dept_name} Officer",
                    department_id=dept_id,
                    department=dept_name,
                    jurisdiction=["Nanded"],
                    role="Department Officer",
                    contact_channel="DEV_MOCK_ADAPTER",
                    is_active=True,
                )
            )
            db.add(
                models.CategoryMasterEntry(
                    dataset_id=dataset.id,
                    category_id=cat_id,
                    category=cat_name,
                    subcategory=subcat,
                    department_id=dept_id,
                    department=dept_name,
                    jurisdiction=["Nanded"],
                    sla_days=3,
                    sensitive=False,
                    identity_hiding_required=False,
                    is_active=True,
                )
            )
        db.flush()

        admin = create_auth_user(
            db,
            username="admin_demo",
            password=("pytest" + "-only-" + "credential"),
            role=AuthRole.ADMIN,
        )
        officer = create_auth_user(
            db,
            username="officer_demo",
            password=("pytest" + "-only-" + "credential"),
            role=AuthRole.DEPARTMENT_OFFICER,
            department_id="D001",
        )
        regular_officer = create_auth_user(
            db,
            username="officer_d003",
            password=("pytest" + "-only-" + "credential"),
            role=AuthRole.DEPARTMENT_OFFICER,
            department_id="D003",
        )
        d021_officer = create_auth_user(
            db,
            username="officer_d021",
            password=("pytest" + "-only-" + "credential"),
            role=AuthRole.DEPARTMENT_OFFICER,
            department_id="D021",
        )
        collector = create_auth_user(
            db,
            username="collector_demo",
            password=("pytest" + "-only-" + "credential"),
            role=AuthRole.COLLECTOR,
            district_id="DEMO-DISTRICT-NANDED",
        )
        db.add_all([admin, officer, regular_officer, d021_officer, collector])
        db.flush()

        now = datetime.now(timezone.utc)
        for idx, (dept_id, dept_name, cat_id, cat_name, _subcat) in enumerate(departments, start=1):
            grv = models.Grievance(
                grievance_id=f"GRV-MULTI-{dept_id}",
                complaint_text=f"Issue in {dept_name} at Nanded Ward {idx}.",
                location=f"Nanded Ward {idx}",
                category=cat_name,
                department=dept_name,
                category_id=cat_id,
                department_id=dept_id,
                district_id="DEMO-DISTRICT-NANDED",
                policy_status="APPROVED",
                status="Assigned",
                sensitive=False,
                identity_hiding_required=False,
                requires_human_review=False,
                assigned_officer=f"Demo {dept_name} Officer",
                officer_assignment_status="ASSIGNED",
                policy_evidence=[f"Department mapping verified: {dept_name}."],
                sla_days=3,
                due_at=now + timedelta(days=3),
                sla_status="ON_TRACK",
            )
            db.add(grv)
            db.flush()
            db.add(
                models.StatusHistory(
                    grievance_pk=grv.id,
                    old_status=None,
                    new_status="Assigned",
                    changed_by="AI_SYSTEM",
                    note=f"Routed to {dept_name}.",
                )
            )

        db.add(
            models.Grievance(
                grievance_id="GRV-MULTI-D002-B",
                complaint_text="Second water pipeline leak at Nanded Ward 2.",
                location="Nanded Ward 2",
                category="Water Supply",
                department="Water Supply Department",
                category_id="C003",
                department_id="D002",
                district_id="DEMO-DISTRICT-NANDED",
                policy_status="APPROVED",
                status="Assigned",
                sensitive=False,
                identity_hiding_required=False,
                requires_human_review=False,
                duplicate_detection_status="CANDIDATES_FOUND",
                sla_days=3,
                due_at=now + timedelta(days=3),
                sla_status="ON_TRACK",
            )
        )

        # A valid-looking pending duplicate from another district must be withheld.
        db.add(
            models.Grievance(
                grievance_id="GRV-OUTSIDE-DISTRICT",
                complaint_text="Water complaint in another district.",
                location="Nanded Ward 2",
                category="Water Supply",
                department="Water Supply Department",
                category_id="C003",
                department_id="D002",
                district_id="OTHER-DISTRICT",
                policy_status="APPROVED",
                status="Under Review",
                sensitive=False,
                identity_hiding_required=False,
                requires_human_review=True,
                duplicate_detection_status="POSSIBLE_DUPLICATE",
            )
        )

        # Sensitive human-review case must remain withheld from officer_demo
        db.add(
            models.Grievance(
                grievance_id="GRV-MULTI-SENSITIVE",
                complaint_text="Sensitive water complaint withheld from officer.",
                location="Nanded Ward 2",
                category="Water Supply",
                department="Water Supply Department",
                category_id="C003",
                department_id="D002",
                district_id="DEMO-DISTRICT-NANDED",
                policy_status="APPROVED",
                status="Under Review",
                sensitive=True,
                identity_hiding_required=True,
                requires_human_review=True,
            )
        )
        db.commit()
        ids = {"admin": admin.id, "officer": officer.id, "regular_officer": regular_officer.id, "d021_officer": d021_officer.id, "collector": collector.id}

    from main import app
    from conftest import _isolated_test_lifespan

    previous_lifespan = app.router.lifespan_context
    previous_overrides = app.dependency_overrides.copy()
    app.router.lifespan_context = _isolated_test_lifespan

    def override_get_db():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            yield client, factory, ids
    finally:
        app.router.lifespan_context = previous_lifespan
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)
        engine.dispose()


def test_department_officers_are_strictly_department_scoped(officer_scope_app):
    client, factory, ids = officer_scope_app

    officer_headers = {"Authorization": f"Bearer {create_access_token(ids['officer'])}"}
    me = client.get("/auth/me", headers=officer_headers)
    assert me.status_code == 200
    assert me.json()["username"] == "officer_demo"
    assert me.json()["department_id"] == "D001"
    assert me.json()["district_id"] is None
    assert me.json()["universal_department_access"] is False

    listed = client.get("/grievances", headers=officer_headers)
    assert listed.status_code == 200
    assert {row["grievance_id"] for row in listed.json()} == {"GRV-MULTI-D001"}

    # Own-department reads stay available across officer endpoints.
    assert client.get("/admin/grievances/GRV-MULTI-D001", headers=officer_headers).status_code == 200
    assert client.get("/policy/decisions/GRV-MULTI-D001", headers=officer_headers).status_code == 200
    assert client.get("/admin/sla/grievances/GRV-MULTI-D001", headers=officer_headers).status_code == 200
    assert client.get("/admin/duplicate-relationships/GRV-MULTI-D001", headers=officer_headers).status_code == 200

    # Direct API requests cannot bypass department scoping.
    for gid in (
        "GRV-MULTI-D002",
        "GRV-MULTI-D002-B",
        "GRV-MULTI-D003",
        "GRV-MULTI-D004",
        "GRV-MULTI-D005",
        "GRV-MULTI-D021",
    ):
        assert client.get(f"/grievances/{gid}", headers=officer_headers).status_code == 404
        assert client.get(f"/admin/grievances/{gid}", headers=officer_headers).status_code == 404
        assert client.get(f"/policy/decisions/{gid}", headers=officer_headers).status_code == 404
        assert client.get(f"/admin/sla/grievances/{gid}", headers=officer_headers).status_code == 404
        assert client.get(f"/admin/duplicate-relationships/{gid}", headers=officer_headers).status_code == 404
        assert client.patch(
            f"/officer/grievances/{gid}/status",
            headers=officer_headers,
            json={"new_status": "In Progress", "note": "Cross-department attempt."},
        ).status_code == 404

    assert client.get(
        "/admin/grievances/GRV-MULTI-SENSITIVE",
        headers=officer_headers,
    ).status_code == 404
    assert client.get(
        "/admin/duplicate-relationships/GRV-OUTSIDE-DISTRICT",
        headers=officer_headers,
    ).status_code == 404

    # D021 officer sees only D021 and cannot open D001 grievances.
    d021_headers = {
        "Authorization": f"Bearer {create_access_token(ids['d021_officer'])}"
    }
    d021_me = client.get("/auth/me", headers=d021_headers)
    assert d021_me.status_code == 200
    assert d021_me.json()["department_id"] == "D021"
    assert d021_me.json()["universal_department_access"] is False

    d021_list = client.get("/grievances", headers=d021_headers)
    assert d021_list.status_code == 200
    assert {row["grievance_id"] for row in d021_list.json()} == {"GRV-MULTI-D021"}

    assert client.get("/admin/grievances/GRV-MULTI-D001", headers=d021_headers).status_code == 404
    assert client.get("/grievances/GRV-MULTI-D001", headers=d021_headers).status_code == 404
    assert client.patch(
        "/officer/grievances/GRV-MULTI-D001/status",
        headers=d021_headers,
        json={"new_status": "In Progress", "note": "Cross-department attempt."},
    ).status_code == 404

    # Regular department officer remains strictly scoped.
    regular_headers = {
        "Authorization": f"Bearer {create_access_token(ids['regular_officer'])}"
    }
    regular_me = client.get("/auth/me", headers=regular_headers)
    assert regular_me.status_code == 200
    assert regular_me.json()["universal_department_access"] is False
    assert regular_me.json()["department_id"] == "D003"

    regular_list = client.get("/grievances", headers=regular_headers)
    assert regular_list.status_code == 200
    assert {row["grievance_id"] for row in regular_list.json()} == {"GRV-MULTI-D003"}

    assert client.get(
        "/admin/grievances/GRV-MULTI-D001",
        headers=regular_headers,
    ).status_code == 404

    # Admin retains global access across every department and district.
    admin_headers = {"Authorization": f"Bearer {create_access_token(ids['admin'])}"}
    admin_listed = client.get("/admin/grievances", headers=admin_headers)
    assert admin_listed.status_code == 200
    admin_ids = {row["grievance_id"] for row in admin_listed.json()}
    assert {
        "GRV-MULTI-D001",
        "GRV-MULTI-D002",
        "GRV-MULTI-D002-B",
        "GRV-MULTI-D003",
        "GRV-MULTI-D004",
        "GRV-MULTI-D005",
        "GRV-MULTI-D021",
        "GRV-OUTSIDE-DISTRICT",
        "GRV-MULTI-SENSITIVE",
    } <= admin_ids

    # Collector retains district-wide review-queue access (human-review cases only).
    collector_headers = {
        "Authorization": f"Bearer {create_access_token(ids['collector'])}"
    }
    collector_listed = client.get("/admin/grievances", headers=collector_headers)
    assert collector_listed.status_code == 200
    collector_ids = {row["grievance_id"] for row in collector_listed.json()}
    assert collector_ids == {"GRV-MULTI-SENSITIVE"}
    assert client.patch(
        "/officer/grievances/GRV-MULTI-D003/status",
        headers=collector_headers,
        json={"new_status": "In Progress"},
    ).status_code == 403


def test_department_officer_sees_only_own_department_in_incident_group(
    officer_scope_app,
):
    client, factory, ids = officer_scope_app

    with factory() as db:
        group = models.IncidentGroup(
            group_id="INC-DISTRICT-WIDE-TEST",
            created_by="test.admin",
        )
        db.add(group)
        db.flush()

        db.add_all(
            [
                models.ComplaintIncidentRelation(
                    incident_group_pk=group.id,
                    grievance_id="GRV-MULTI-D001",
                ),
                models.ComplaintIncidentRelation(
                    incident_group_pk=group.id,
                    grievance_id="GRV-MULTI-D002",
                ),
            ]
        )
        db.commit()

    officer_headers = {
        "Authorization": f"Bearer {create_access_token(ids['officer'])}"
    }

    response = client.get(
        "/admin/duplicate-relationships/GRV-MULTI-D001",
        headers=officer_headers,
    )

    assert response.status_code == 200, response.text
    assert response.json()["incident_group"]["grievance_ids"] == [
        "GRV-MULTI-D001"
    ]

    admin_headers = {
        "Authorization": f"Bearer {create_access_token(ids['admin'])}"
    }
    admin_response = client.get(
        "/admin/duplicate-relationships/GRV-MULTI-D001",
        headers=admin_headers,
    )

    assert admin_response.status_code == 200, admin_response.text
    assert set(admin_response.json()["incident_group"]["grievance_ids"]) == {
        "GRV-MULTI-D001",
        "GRV-MULTI-D002",
    }

