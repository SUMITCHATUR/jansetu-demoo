from __future__ import annotations

from datetime import datetime, timedelta, timezone
import importlib
from uuid import uuid4


_PASSWORD = "synthetic-api-test-password-2026"


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex[:12].upper()}"


def _seed_directory(session_factory, *, department_id: str, department: str):
    models = importlib.import_module("models")
    with session_factory() as db:
        row = models.DepartmentDirectoryEntry(
            officer_id=_new_id("OFF"),
            officer_name="Synthetic Department Officer",
            department_id=department_id,
            department=department,
            jurisdiction=["Ward 4"],
            role="Department Officer",
            contact_channel="DEV_MOCK_ADAPTER",
            is_active=True,
        )
        db.add(row)
        db.commit()
        return row.id


def _create_staff(
    session_factory,
    *,
    role: str,
    department_id: str | None = None,
    district_id: str | None = None,
):
    auth = importlib.import_module("auth")
    with session_factory() as db:
        user = auth.create_auth_user(
            db,
            username=_new_id("staff").lower(),
            password=_PASSWORD,
            role=role,
            department_id=department_id,
            district_id=district_id,
        )
        db.add(user)
        db.commit()
        return user.username


def _login(client, username: str, role: str) -> str:
    response = client.post(
        "/auth/login",
        json={"username": username, "password": _PASSWORD},
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["user"]["role"] == role
    assert "password_hash" not in payload["user"]
    return payload["access_token"]


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _seed_grievance(
    session_factory,
    *,
    district_id: str | None = None,
    department_id: str = "SYNTH-DEPT",
    department: str = "Synthetic Department",
    policy_status: str = "APPROVED",
    sensitive: bool = False,
    identity_hiding_required: bool = False,
    requires_human_review: bool = False,
    status: str = "Registered",
    due_at: datetime | None = None,
):
    models = importlib.import_module("models")
    with session_factory() as db:
        grievance = models.Grievance(
            grievance_id=_new_id("PG"),
            complaint_text="Synthetic road damage reported in Ward 4.",
            location="Ward 4",
            category="Road Damage",
            department=department,
            category_id="SYNTH-ROAD-CATEGORY",
            department_id=department_id,
            policy_status=policy_status,
            status=status,
            sensitive=sensitive,
            identity_hiding_required=identity_hiding_required,
            requires_human_review=requires_human_review,
            review_reason="Synthetic review fixture" if requires_human_review else None,
            district_id=district_id,
            sla_days=1 if due_at else None,
            due_at=due_at,
            created_at=datetime.now(timezone.utc) - timedelta(days=2),
        )
        db.add(grievance)
        db.commit()
        return grievance.grievance_id


def test_startup_applies_only_local_migrations(postgres_api_database):
    database = postgres_api_database["database"]
    migrations = postgres_api_database["migrations"]
    with database.engine.connect() as connection:
        applied = set(
            connection.execute(
                importlib.import_module("sqlalchemy").text(
                    "SELECT version FROM schema_migrations"
                )
            ).scalars()
        )
    expected = set(migrations.MIGRATION_VERSIONS) | {
        migrations.AUTHENTICATION_MIGRATION_VERSION,
        migrations.TRACKING_CREDENTIALS_MIGRATION_VERSION,
        migrations.DISTRICT_SCOPING_MIGRATION_VERSION,
        migrations.AUTO_RESOLUTION_MIGRATION_VERSION,
        migrations.AI_INTAKE_ASSESSMENT_MIGRATION_VERSION,
    }
    demo_only = {
        migrations.PHASE_H_DEMO_MIGRATION_VERSION,
        migrations.PHASE_I_B_DEMO_MIGRATION_VERSION,
    }
    assert expected <= applied
    assert not applied.intersection(demo_only)


def test_staff_authentication_returns_expected_roles(postgres_api):
    session_factory = postgres_api["session_factory"]
    client = postgres_api["client"]
    department_id = _new_id("DEPT")
    _seed_directory(
        session_factory,
        department_id=department_id,
        department="Synthetic Roads Department",
    )
    staff = (
        ("ADMIN", None, None),
        ("DEPARTMENT_OFFICER", department_id, None),
        ("COLLECTOR", None, _new_id("DISTRICT")),
    )

    for role, staff_department, staff_district in staff:
        username = _create_staff(
            session_factory,
            role=role,
            department_id=staff_department,
            district_id=staff_district,
        )
        token = _login(client, username, role)
        current = client.get("/auth/me", headers=_headers(token))
        assert current.status_code == 200
        assert current.json()["role"] == role


def test_admin_review_is_audited_and_does_not_resolve_grievance(postgres_api):
    models = importlib.import_module("models")
    session_factory = postgres_api["session_factory"]
    client = postgres_api["client"]
    department_id = _new_id("DEPT")
    _seed_directory(
        session_factory,
        department_id=department_id,
        department="Synthetic Review Department",
    )
    admin = _create_staff(session_factory, role="ADMIN")
    officer = _create_staff(
        session_factory,
        role="DEPARTMENT_OFFICER",
        department_id=department_id,
    )
    collector = _create_staff(
        session_factory,
        role="COLLECTOR",
        district_id=_new_id("DISTRICT"),
    )
    grievance_id = _seed_grievance(
        session_factory,
        department_id=department_id,
        department="Synthetic Review Department",
        policy_status="HUMAN_REVIEW_REQUIRED",
        sensitive=True,
        identity_hiding_required=True,
        requires_human_review=True,
    )
    admin_token = _login(client, admin, "ADMIN")
    officer_token = _login(client, officer, "DEPARTMENT_OFFICER")
    collector_token = _login(client, collector, "COLLECTOR")
    endpoint = f"/admin/grievances/{grievance_id}/complete-review"

    invalid_note = client.post(
        endpoint,
        json={"note": "   "},
        headers=_headers(admin_token),
    )
    assert invalid_note.status_code == 422
    for token in (officer_token, collector_token):
        denied = client.post(
            endpoint,
            json={"note": "Synthetic review completed."},
            headers=_headers(token),
        )
        assert denied.status_code == 403

    completed = client.post(
        endpoint,
        json={"note": "Synthetic review completed."},
        headers=_headers(admin_token),
    )
    assert completed.status_code == 200, completed.text
    assert completed.json()["review_state"] == "COMPLETED"
    assert completed.json()["status"] == "Registered"
    assert client.post(
        endpoint,
        json={"note": "Repeated completion attempt."},
        headers=_headers(admin_token),
    ).status_code == 409

    with session_factory() as db:
        grievance = (
            db.query(models.Grievance)
            .filter(models.Grievance.grievance_id == grievance_id)
            .one()
        )
        audit = (
            db.query(models.AuditLog)
            .filter(
                models.AuditLog.action == "HUMAN_REVIEW_COMPLETED",
                models.AuditLog.entity_id == grievance_id,
            )
            .one()
        )
        assert grievance.requires_human_review is False
        assert grievance.status == "Registered"
        assert audit.performed_by == admin
        assert "Synthetic review completed." in audit.details


def test_sensitive_grievance_remains_protected_after_review(postgres_api):
    session_factory = postgres_api["session_factory"]
    client = postgres_api["client"]
    department_id = _new_id("DEPT")
    _seed_directory(
        session_factory,
        department_id=department_id,
        department="Synthetic Sensitive Department",
    )
    admin = _create_staff(session_factory, role="ADMIN")
    officer = _create_staff(
        session_factory,
        role="DEPARTMENT_OFFICER",
        department_id=department_id,
    )
    grievance_id = _seed_grievance(
        session_factory,
        department_id=department_id,
        department="Synthetic Sensitive Department",
        policy_status="HUMAN_REVIEW_REQUIRED",
        sensitive=True,
        identity_hiding_required=True,
        requires_human_review=True,
    )
    admin_token = _login(client, admin, "ADMIN")
    officer_token = _login(client, officer, "DEPARTMENT_OFFICER")

    completed = client.post(
        f"/admin/grievances/{grievance_id}/complete-review",
        json={"note": "Synthetic review completed."},
        headers=_headers(admin_token),
    )
    assert completed.status_code == 200
    detail = client.get(
        f"/admin/grievances/{grievance_id}",
        headers=_headers(officer_token),
    )
    assert detail.status_code == 404
    assert "Synthetic road damage" not in detail.text

    resolved = client.patch(
        f"/officer/grievances/{grievance_id}/status",
        json={"new_status": "Resolved", "note": "Synthetic resolution attempt."},
        headers=_headers(admin_token),
    )
    assert resolved.status_code == 403


def test_collector_scope_and_historical_sla_unavailable(postgres_api):
    session_factory = postgres_api["session_factory"]
    client = postgres_api["client"]
    district_id = _new_id("DISTRICT")
    collector = _create_staff(
        session_factory,
        role="COLLECTOR",
        district_id=district_id,
    )
    in_district = _seed_grievance(
        session_factory,
        district_id=district_id,
        requires_human_review=True,
        sensitive=True,
        identity_hiding_required=True,
        policy_status="HUMAN_REVIEW_REQUIRED",
    )
    other_district = _seed_grievance(
        session_factory,
        district_id=_new_id("DISTRICT"),
        requires_human_review=True,
        sensitive=True,
        identity_hiding_required=True,
        policy_status="HUMAN_REVIEW_REQUIRED",
    )
    admin = _create_staff(session_factory, role="ADMIN")
    collector_token = _login(client, collector, "COLLECTOR")
    admin_token = _login(client, admin, "ADMIN")

    collector_rows = client.get(
        "/admin/grievances",
        headers=_headers(collector_token),
    )
    assert collector_rows.status_code == 200
    collector_ids = {row["grievance_id"] for row in collector_rows.json()}
    assert in_district in collector_ids
    assert other_district not in collector_ids
    assert all("complaint_text" not in row for row in collector_rows.json())

    overview = client.get(
        "/admin/sla/overview",
        headers=_headers(collector_token),
    )
    assert overview.status_code == 200
    summary = overview.json()
    assert summary["total_grievances_count"] == 1
    assert summary["historical_statistics"]["status"] == "HISTORICAL_DATA_UNAVAILABLE"
    assert "verified district association" in summary["historical_statistics"]["message"]

    admin_overview = client.get(
        "/admin/sla/overview",
        headers=_headers(admin_token),
    )
    assert admin_overview.status_code == 200
    admin_ids = {row["grievance_id"] for row in admin_overview.json()["grievances"]}
    assert {in_district, other_district} <= admin_ids


def test_citizen_intake_registration_and_verified_district_assignment(
    postgres_api,
    monkeypatch,
):
    models = importlib.import_module("models")
    session_factory = postgres_api["session_factory"]
    client = postgres_api["client"]
    department_id = _new_id("DEPT")
    department = "Synthetic Roads Department"
    district_id = _new_id("DISTRICT")
    complaint = f"Synthetic service request {_new_id('CASE')} in Ward 4"
    category = f"Synthetic {complaint[:80]}"
    category_id = _new_id("CATEGORY")
    with session_factory() as db:
        dataset = models.CategoryMasterDataset(
            source_format="json",
            raw_content="synthetic test category data",
            field_mapping={"_approved_evaluation_dataset": True},
            record_count=1,
            uploaded_by="isolated-api-test",
            is_active=True,
        )
        db.add(dataset)
        db.flush()
        db.add_all(
            [
                models.CategoryMasterEntry(
                    dataset_id=dataset.id,
                    category_id=category_id,
                    category=category,
                    subcategory="Synthetic service request",
                    department_id=department_id,
                    department=department,
                    jurisdiction=["Ward 4"],
                    sla_days=5,
                    sensitive=False,
                    identity_hiding_required=False,
                    auto_resolution_allowed=False,
                    default_officer="Synthetic Department Officer",
                    keywords=[complaint.split()[3].casefold()],
                    is_active=True,
                ),
                models.DepartmentDirectoryEntry(
                    officer_id=_new_id("OFF"),
                    officer_name="Synthetic Department Officer",
                    department_id=department_id,
                    department=department,
                    jurisdiction=["Ward 4"],
                    role="Department Officer",
                    contact_channel="DEV_MOCK_ADAPTER",
                    is_active=True,
                ),
            ]
        )
        db.commit()

    policy_workflow = importlib.import_module("policy_agent.workflow")
    monkeypatch.setenv("JANSETU_DEMO_DISTRICT_ID", district_id)

    def verified_test_district(decision):
        if not getattr(decision, "_jurisdiction_verified", False):
            return None
        return district_id

    monkeypatch.setattr(
        policy_workflow,
        "_verified_deployment_district_id",
        verified_test_district,
    )

    with session_factory() as db:
        prior_scenario_keys = {
            value
            for (value,) in db.query(models.Grievance.demo_scenario_key)
            .filter(models.Grievance.demo_scenario_key.like("API-SYNTHETIC%"))
            .all()
            if value
        }

    intake = client.post(
        "/ai/intake",
        json={"message": complaint, "preferred_language": "English"},
    )
    assert intake.status_code == 200, intake.text
    intake_payload = intake.json()
    assert intake_payload["model_used"] == "synthetic-intake-test-double"
    assert intake_payload["ready_for_confirmation"] is True
    assert intake_payload["draft_version"]

    submission = {
        "complaint_text": complaint,
        "location": "Ward 4",
        "suggested_category": category,
        "is_sensitive": False,
        "intake_session_id": intake_payload["session_id"],
    }
    confirmation = client.post(
        "/grievances/confirm",
        json={
            "submission": submission,
            "draft_version": intake_payload["draft_version"],
        },
    )
    assert confirmation.status_code == 200, confirmation.text
    registration = client.post(
        "/grievances",
        json=submission,
        headers={
            "X-Intake-Confirmation": confirmation.json()["confirmation_token"]
        },
    )
    assert registration.status_code == 201, registration.text
    registration_payload = registration.json()
    grievance_id = registration_payload["grievance_id"]
    assert registration_payload["status"] != "Resolved"

    with session_factory() as db:
        grievance = (
            db.query(models.Grievance)
            .filter(models.Grievance.grievance_id == grievance_id)
            .one()
        )
        assert grievance.district_id == district_id
        assert grievance.data_origin == "SYNTHETIC_DEMO"
        assert grievance.tracking_credential_hash
        assert grievance.demo_scenario_key.startswith("API-SYNTHETIC-")
        assert grievance.demo_scenario_key not in prior_scenario_keys
        current_scenario_keys = {
            value
            for (value,) in db.query(models.Grievance.demo_scenario_key)
            .filter(models.Grievance.demo_scenario_key.like("API-SYNTHETIC%"))
            .all()
            if value
        }
        assert prior_scenario_keys <= current_scenario_keys

    admin = _create_staff(session_factory, role="ADMIN")
    admin_token = _login(client, admin, "ADMIN")
    next_status = {
        "Registered": "Assigned",
        "Assigned": "In Progress",
        "In Progress": "Resolved",
        "Under Review": "Assigned",
        "Reopened": "Assigned",
    }.get(registration_payload["status"])
    assert next_status is not None
    transition = client.patch(
        f"/officer/grievances/{grievance_id}/status",
        json={"new_status": next_status, "note": "Synthetic status transition."},
        headers=_headers(admin_token),
    )
    assert transition.status_code == 200, transition.text
    with session_factory() as db:
        persisted = (
            db.query(models.Grievance)
            .filter(models.Grievance.grievance_id == grievance_id)
            .one()
        )
        assert persisted.status == next_status
        history = (
            db.query(models.StatusHistory)
            .filter(models.StatusHistory.grievance_pk == persisted.id)
            .order_by(models.StatusHistory.id.desc())
            .first()
        )
        assert history is not None
        assert history.new_status == next_status


def test_duplicate_detection_and_sla_escalation_are_persisted(postgres_api):
    models = importlib.import_module("models")
    session_factory = postgres_api["session_factory"]
    client = postgres_api["client"]
    admin = _create_staff(session_factory, role="ADMIN")
    token = _login(client, admin, "ADMIN")

    duplicate_grievance = _seed_grievance(session_factory)
    duplicate_check = client.post(
        f"/officer/grievances/{duplicate_grievance}/duplicates/check",
        headers=_headers(token),
    )
    assert duplicate_check.status_code == 200, duplicate_check.text
    assert duplicate_check.json()["status"] == "NO_DUPLICATE_FOUND"
    with session_factory() as db:
        row = (
            db.query(models.Grievance)
            .filter(models.Grievance.grievance_id == duplicate_grievance)
            .one()
        )
        assert row.duplicate_detection_status == "NO_DUPLICATE_FOUND"

    breached_grievance = _seed_grievance(
        session_factory,
        status="Assigned",
        due_at=datetime.now(timezone.utc) - timedelta(days=1),
    )
    evaluation = client.post("/admin/sla/evaluate", headers=_headers(token))
    assert evaluation.status_code == 200, evaluation.text
    with session_factory() as db:
        row = (
            db.query(models.Grievance)
            .filter(models.Grievance.grievance_id == breached_grievance)
            .one()
        )
        escalations = (
            db.query(models.SLAEscalation)
            .filter(models.SLAEscalation.grievance_id == breached_grievance)
            .all()
        )
        notification = (
            db.query(models.Notification)
            .filter(models.Notification.grievance_id == breached_grievance)
            .one()
        )
        assert row.sla_status == "BREACHED"
        assert len(escalations) == 1
        assert escalations[0].escalation_level == "ADMIN_QUEUE"
        assert escalations[0].idempotency_key.endswith(":DIRECTORY_UNAVAILABLE")
        assert notification.channel == "DEV_MOCK_ADAPTER"
