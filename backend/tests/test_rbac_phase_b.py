from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

from fastapi.testclient import TestClient
import jwt
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

import models  # noqa: E402
from auth import AuthRole, create_access_token  # noqa: E402
from database import Base, get_db  # noqa: E402
from fastapi.routing import APIRoute  # noqa: E402
from tracking_credentials import hash_tracking_credential  # noqa: E402


@pytest.fixture
def rbac_environment(tmp_path, monkeypatch):
    secret = "test-only-rbac-phase-b-signing-secret-with-enough-bytes"
    monkeypatch.setenv("AUTH_TOKEN_SECRET", secret)
    engine = create_engine(
        f"sqlite:///{tmp_path / 'rbac_phase_b.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(
        autocommit=False,
        autoflush=False,
        bind=engine,
    )

    from main import app

    previous_override = app.dependency_overrides.get(get_db)

    def override_get_db():
        with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = override_get_db
    try:
        with TestClient(app) as client:
            yield client, session_factory, secret
    finally:
        if previous_override is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous_override
        engine.dispose()


def _add_user(db, username, role, department_id=None):
    user = models.AuthUser(
        username=username,
        password_hash="test-only-unused-hash",
        role=role.value,
        department_id=department_id,
        district_id=(
            "EVAL-DISTRICT-NANDED"
            if role is AuthRole.COLLECTOR
            else None
        ),
        is_active=True,
    )
    db.add(user)
    db.flush()
    return user


def _authorization(user_id):
    return {"Authorization": f"Bearer {create_access_token(user_id)}"}


def _add_directory_and_master(db):
    dataset = models.CategoryMasterDataset(
        source_format="json",
        raw_content="[]",
        record_count=2,
        is_active=True,
        uploaded_by="test",
    )
    db.add(dataset)
    db.flush()
    for department_id in ("D1", "D2"):
        name = f"Department {department_id}"
        db.add(
            models.DepartmentDirectoryEntry(
                officer_id=f"OFF-{department_id}",
                officer_name=f"Officer {department_id}",
                department_id=department_id,
                department=name,
                jurisdiction=["Ward 4"],
                is_active=True,
            )
        )
        db.add(
            models.CategoryMasterEntry(
                dataset_id=dataset.id,
                category_id=f"CAT-{department_id}",
                category="Road Services",
                subcategory="Road repair",
                department_id=department_id,
                department=name,
                jurisdiction=["Ward 4"],
                sla_days=3,
                sensitive=False,
                identity_hiding_required=False,
                is_active=True,
            )
        )


def _add_grievance(db, grievance_id, department_id, *, requires_review=False):
    grievance = models.Grievance(
        grievance_id=grievance_id,
        complaint_text=f"Pothole reported in Ward 4 for {grievance_id}.",
        location="Ward 4",
        category="Road Services",
        department=f"Department {department_id}",
        category_id=f"CAT-{department_id}",
        department_id=department_id,
        district_id="EVAL-DISTRICT-NANDED",
        policy_status="HUMAN_REVIEW_REQUIRED" if requires_review else "APPROVED",
        status="Under Review" if requires_review else "Assigned",
        sensitive=False,
        identity_hiding_required=False,
        requires_human_review=requires_review,
        review_reason="Requires review" if requires_review else None,
        sla_days=3,
    )
    db.add(grievance)
    return grievance


def _role_names(dependant):
    roles = set()
    calls = set()

    def visit(node):
        for child in node.dependencies:
            calls.add(child.call)
            allowed = getattr(child.call, "__allowed_roles__", None)
            if allowed:
                roles.update(role.value for role in allowed)
            visit(child)

    visit(dependant)
    return roles, calls


def test_every_private_route_declares_a_role_or_self_authentication_policy():
    import action_router
    import ai_router
    import auth_router
    import case_memory_router
    import duplicate_router
    import main
    import observability_router
    import policy_router
    import sla_router
    from auth import get_current_principal, get_optional_principal

    public = {
        ("GET", "/"),
        ("GET", "/health"),
        ("POST", "/auth/login"),
        ("POST", "/ai/intake"),
        ("POST", "/grievances/confirm"),
        ("POST", "/grievances"),
        ("GET", "/track/{grievance_id}"),
        ("POST", "/grievances/{grievance_id}/reopen"),
    }
    routers = (
        action_router.router,
        ai_router.router,
        auth_router.router,
        case_memory_router.router,
        duplicate_router.router,
        observability_router.router,
        policy_router.router,
        sla_router.router,
    )
    routes = [
        route
        for router in routers
        for route in router.routes
        if isinstance(route, APIRoute)
    ]
    routes.extend(
        route
        for route in main.app.routes
        if isinstance(route, APIRoute)
    )
    unique = {}
    for route in routes:
        for method in route.methods or ():
            unique[(method, route.path)] = route

    assert len(unique) >= 50
    for (method, path), route in unique.items():
        if (method, path) in public:
            continue
        roles, calls = _role_names(route.dependant)
        if (method, path) == ("GET", "/auth/me"):
            assert get_current_principal in calls
        elif (method, path) == ("POST", "/grievances/{grievance_id}/reopen"):
            assert get_optional_principal in calls
        else:
            assert roles, f"{method} {path} has no explicit role policy"


def test_legacy_admin_key_cannot_authorize_private_route(rbac_environment):
    client, _, _ = rbac_environment
    response = client.get(
        "/admin/directory",
        headers={"X-Admin-Key": "legacy-shared-secret"},
    )
    assert response.status_code == 401


@pytest.mark.parametrize(
    "authorization",
    [
        None,
        "Bearer invalid-token",
    ],
)
def test_private_route_rejects_missing_or_invalid_bearer(
    rbac_environment, authorization
):
    client, _, _ = rbac_environment
    headers = {"Authorization": authorization} if authorization else {}
    response = client.get("/admin/directory", headers=headers)
    assert response.status_code == 401


def test_officer_access_and_status_mutation_are_department_scoped(rbac_environment):
    client, session_factory, _ = rbac_environment
    with session_factory() as db:
        _add_directory_and_master(db)
        officer = _add_user(db, "officer.one", AuthRole.DEPARTMENT_OFFICER, "D1")
        _add_user(db, "officer.two", AuthRole.DEPARTMENT_OFFICER, "D2")
        _add_user(db, "admin.one", AuthRole.ADMIN)
        first = _add_grievance(db, "GRV-RBAC-D1", "D1")
        second = _add_grievance(db, "GRV-RBAC-D2", "D2")
        sensitive = models.Grievance(
            grievance_id="GRV-RBAC-SENSITIVE",
            complaint_text="Sensitive complaint for officer-access denial.",
            location="Ward 4",
            category="Road Services",
            department="Department D1",
            category_id="CAT-D1",
            department_id="D1",
            policy_status="APPROVED",
            status="Under Review",
            sensitive=True,
            identity_hiding_required=True,
            requires_human_review=True,
            sla_days=3,
        )
        db.add(sensitive)
        first_id = first.grievance_id
        second_id = second.grievance_id
        sensitive_id = sensitive.grievance_id
        db.commit()
        officer_headers = _authorization(officer.id)
        admin_id = (
            db.query(models.AuthUser.id)
            .filter(models.AuthUser.username == "admin.one")
            .scalar()
        )

    same = client.get(
        f"/admin/grievances/{first_id}", headers=officer_headers
    )
    cross = client.get(
        f"/admin/grievances/{second_id}", headers=officer_headers
    )
    assert same.status_code == 200
    assert cross.status_code == 404
    assert client.get("/admin/directory", headers=officer_headers).status_code == 403
    assert client.get(
        f"/admin/grievances/{first_id}/evidence", headers=officer_headers
    ).status_code == 200
    assert client.get(
        f"/admin/grievances/{second_id}/evidence", headers=officer_headers
    ).status_code == 404
    assert client.get(
        f"/admin/audit-logs/{first_id}", headers=officer_headers
    ).status_code == 403
    assert client.get(
        f"/admin/grievances/{sensitive_id}", headers=officer_headers
    ).status_code == 404

    changed = client.patch(
        f"/officer/grievances/{first_id}/status",
        headers=officer_headers,
        json={
            "new_status": "In Progress",
            "changed_by": "spoofed-admin",
            "note": "Accepted for work",
        },
    )
    assert changed.status_code == 200
    denied = client.patch(
        f"/officer/grievances/{second_id}/status",
        headers=officer_headers,
        json={"new_status": "In Progress"},
    )
    assert denied.status_code == 404
    assert client.patch(
        f"/officer/grievances/{sensitive_id}/status",
        headers=officer_headers,
        json={"new_status": "In Progress"},
    ).status_code == 404

    with session_factory() as db:
        history = (
            db.query(models.StatusHistory)
            .join(models.Grievance)
            .filter(models.Grievance.grievance_id == first_id)
            .one()
        )
        assert history.changed_by == "officer.one"
    admin_headers = _authorization(admin_id)
    assert client.get(
        f"/admin/grievances/{second_id}", headers=admin_headers
    ).status_code == 200


def test_unassigned_grievance_is_not_visible_to_officer(rbac_environment):
    client, session_factory, _ = rbac_environment
    with session_factory() as db:
        _add_directory_and_master(db)
        officer = _add_user(db, "officer.one", AuthRole.DEPARTMENT_OFFICER, "D1")
        grievance = models.Grievance(
            grievance_id="GRV-RBAC-UNASSIGNED",
            complaint_text="Unassigned grievance awaiting review.",
            status="Under Review",
            department_id=None,
            requires_human_review=True,
        )
        grievance_id = grievance.grievance_id
        db.add(grievance)
        db.commit()
        headers = _authorization(officer.id)

    response = client.get(
        f"/admin/grievances/{grievance_id}", headers=headers
    )
    assert response.status_code == 404


def test_collector_gets_aggregates_but_no_evidence_or_status_mutation(rbac_environment):
    client, session_factory, _ = rbac_environment
    with session_factory() as db:
        _add_directory_and_master(db)
        collector = _add_user(db, "collector.one", AuthRole.COLLECTOR)
        grievance = _add_grievance(
            db, "GRV-RBAC-REVIEW", "D1", requires_review=True
        )
        grievance_id = grievance.grievance_id
        db.commit()
        headers = _authorization(collector.id)

    overview = client.get("/admin/sla/overview", headers=headers)
    assert overview.status_code == 200
    assert "grievances" not in overview.json()
    review = client.get("/admin/grievances", headers=headers)
    assert review.status_code == 200
    assert review.json()[0]["grievance_id"] == grievance_id
    assert "complaint_text" not in review.json()[0]
    assert client.get(
        f"/admin/grievances/{grievance_id}/evidence",
        headers=headers,
    ).status_code == 403
    assert client.patch(
        f"/officer/grievances/{grievance_id}/status",
        headers=headers,
        json={"new_status": "In Progress"},
    ).status_code == 403


def test_admin_and_officer_grievance_responses_recompute_stale_sla_without_writes(
    rbac_environment,
):
    client, session_factory, _ = rbac_environment
    expected_due_at = datetime.now(timezone.utc) - timedelta(days=1)
    with session_factory() as db:
        _add_directory_and_master(db)
        admin = _add_user(db, "admin.sla", AuthRole.ADMIN)
        officer = _add_user(
            db, "officer.sla", AuthRole.DEPARTMENT_OFFICER, "D1"
        )
        grievance = _add_grievance(db, "GRV-RBAC-STALE-SLA", "D1")
        grievance.due_at = expected_due_at
        grievance.sla_days = 5
        grievance.sla_status = "ON_TRACK"
        grievance_id = grievance.grievance_id
        db.commit()
        role_headers = (
            _authorization(admin.id),
            _authorization(officer.id),
        )

    list_paths = ("/admin/grievances", "/grievances")
    detail_paths = (
        f"/admin/grievances/{grievance_id}",
        f"/grievances/{grievance_id}",
    )
    for headers in role_headers:
        for path in list_paths:
            response = client.get(path, headers=headers)
            assert response.status_code == 200
            match = next(
                item
                for item in response.json()
                if item["grievance_id"] == grievance_id
            )
            assert match["sla_status"] == "BREACHED"
        for path in detail_paths:
            response = client.get(path, headers=headers)
            assert response.status_code == 200
            assert response.json()["sla_status"] == "BREACHED"

    overview = client.get("/admin/sla/overview", headers=role_headers[0])
    assert overview.status_code == 200
    assert overview.json()["counts"]["BREACHED"] == 1

    with session_factory() as db:
        persisted = (
            db.query(models.Grievance)
            .filter(models.Grievance.grievance_id == grievance_id)
            .one()
        )
        persisted_due_at = persisted.due_at
        if persisted_due_at.tzinfo is None:
            persisted_due_at = persisted_due_at.replace(tzinfo=timezone.utc)
        assert persisted.sla_status == "ON_TRACK"
        assert persisted_due_at == expected_due_at
        assert db.query(models.SLAEvent).count() == 0


def test_public_tracking_is_minimized_and_private_reads_require_auth(rbac_environment):
    client, session_factory, _ = rbac_environment
    with session_factory() as db:
        grievance = _add_grievance(db, "GRV-RBAC-PUBLIC", "D1")
        grievance.complaint_text = "Contact 9876543210 about pothole in Ward 4."
        dummy_tracking_credential = "dummy-rbac-tracking-credential-1234567890"
        grievance.tracking_credential_hash = hash_tracking_credential(
            dummy_tracking_credential
        )
        grievance_id = grievance.grievance_id
        db.commit()

    tracking = client.get(
        f"/track/{grievance_id}",
        headers={"X-Citizen-Tracking-Credential": dummy_tracking_credential},
    )
    assert tracking.status_code == 200
    assert "complaint_text" not in tracking.json()
    assert "department" not in tracking.json()
    assert "9876543210" not in tracking.text
    assert client.get(f"/grievances/{grievance_id}").status_code == 401


def test_expired_bearer_is_rejected(rbac_environment):
    client, session_factory, secret = rbac_environment
    with session_factory() as db:
        user = _add_user(db, "expired.admin", AuthRole.ADMIN)
        db.commit()
        token = jwt.encode(
            {
                "sub": str(user.id),
                "iat": int((datetime.now(timezone.utc) - timedelta(hours=1)).timestamp()),
                "exp": int((datetime.now(timezone.utc) - timedelta(minutes=1)).timestamp()),
                "iss": "jansetu-ai",
                "aud": "jansetu-api",
            },
            secret,
            algorithm="HS256",
        )
    response = client.get(
        "/admin/directory",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 401
