from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import getpass
import json
import re
import sys
from uuid import uuid4
import warnings

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from . import conftest


_RUN_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
_PASSWORD_PREFIX = "BrowserTest-"


def _names(run_id: str) -> dict[str, str]:
    short_id = run_id[:20]
    return {
        "admin": f"brw_admin_{run_id}",
        "officer": f"brw_officer_{run_id}",
        "collector": f"brw_collector_{run_id}",
        "department": f"BRDEP-{short_id}",
        "category_id": f"BRCAT-{short_id}",
        "category": f"Browser Intake {run_id[:16]}",
        "subcategory": f"Synthetic Drainage {run_id[:16]}",
        "review_id": f"BRT-{short_id}-REV",
        "district_review_id": f"BRT-{short_id}-DST",
        "foreign_review_id": f"BRT-{short_id}-FAR",
        "officer_case_id": f"BRT-{short_id}-OFF",
        "sla_id": f"BRT-{short_id}-SLA",
    }


def _password(run_id: str) -> str:
    return f"{_PASSWORD_PREFIX}{run_id}-Only!"


def _validate_run_id(run_id) -> str:
    if not isinstance(run_id, str) or not _RUN_ID_PATTERN.fullmatch(run_id):
        raise RuntimeError("A fresh 32-character hexadecimal run_id is required.")
    return run_id


def _new_grievance(models, *, grievance_id, category_id, category, subcategory, department_id,
                   department, district_id, status, sensitive=False,
                   identity_hiding=False, requires_review=False, due_at=None):
    return models.Grievance(
        grievance_id=grievance_id,
        data_origin="SYNTHETIC_DEMO",
        demo_scenario_key=f"BROWSER-FIXTURE-{grievance_id}",
        complaint_text=f"Synthetic browser fixture {grievance_id}: {subcategory} at Ward 4.",
        location="Ward 4",
        category=category,
        department=department,
        status=status,
        sensitive=sensitive,
        policy_status=(
            "HUMAN_REVIEW_REQUIRED" if requires_review else "APPROVED"
        ),
        category_id=category_id,
        department_id=department_id,
        district_id=district_id,
        sla_days=1,
        sla_status="BREACHED" if due_at is not None else "ON_TRACK",
        due_at=due_at,
        identity_hiding_required=identity_hiding,
        requires_human_review=requires_review,
        review_reason="Synthetic test review required." if requires_review else None,
        policy_evidence=["Synthetic test-only fixture."],
        duplicate_detection_status="NO_DUPLICATE_FOUND",
    )


def _ensure_no_collisions(db, models, names):
    if db.scalar(
        select(models.AuthUser.id).where(
            models.AuthUser.username.in_(
                [names["admin"], names["officer"], names["collector"]]
            )
        ).limit(1)
    ):
        raise RuntimeError("Synthetic staff fixture collision; generate a new run_id.")
    if db.scalar(
        select(models.Grievance.grievance_id).where(
            models.Grievance.grievance_id.in_(
                [
                    names["review_id"],
                    names["district_review_id"],
                    names["foreign_review_id"],
                    names["officer_case_id"],
                    names["sla_id"],
                ]
            )
        ).limit(1)
    ):
        raise RuntimeError("Synthetic grievance fixture collision; generate a new run_id.")
    if db.scalar(
        select(models.CategoryMasterEntry.id).where(
            models.CategoryMasterEntry.category_id == names["category_id"]
        ).limit(1)
    ):
        raise RuntimeError("Synthetic category fixture collision; generate a new run_id.")


class AdminUsernameExistsError(RuntimeError):
    pass


def _seed(db, models, auth, run_id, admin_username=None, admin_password=None):
    names = _names(run_id)
    if admin_username is not None:
        normalized_admin_username = auth.normalize_username(admin_username)
        if db.scalar(
            select(models.AuthUser.id)
            .where(models.AuthUser.username == normalized_admin_username)
            .limit(1)
        ):
            raise AdminUsernameExistsError
        names["admin"] = normalized_admin_username
    _ensure_no_collisions(db, models, names)
    department_name = f"Synthetic Department {run_id[:12]}"
    district_id = conftest._TEST_DISTRICT_ID
    foreign_district_id = f"API-FOREIGN-{run_id[:16]}"
    dataset = models.CategoryMasterDataset(
        filename=f"browser-fixture-{run_id}.json",
        source_format="json",
        raw_content=f"Synthetic browser fixture {run_id}",
        field_mapping={"_approved_evaluation_dataset": True},
        record_count=1,
        is_active=True,
        uploaded_by="Synthetic Browser Test",
    )
    db.add(dataset)
    db.flush()
    db.add(
        models.CategoryMasterEntry(
            dataset_id=dataset.id,
            category_id=names["category_id"],
            category=names["category"],
            subcategory=names["subcategory"],
            department_id=names["department"],
            department=department_name,
            jurisdiction=["Ward 4"],
            sla_days=1,
            sensitive=False,
            identity_hiding_required=False,
            auto_resolution_allowed=False,
            default_officer=names["officer"],
            keywords=[names["subcategory"].casefold()],
            is_active=True,
        )
    )
    db.add(
        models.DepartmentDirectoryEntry(
            officer_id=f"BRO-{run_id[:20]}",
            officer_name=f"Synthetic Officer {run_id[:8]}",
            department_id=names["department"],
            department=department_name,
            jurisdiction=["Ward 4"],
            role="Department Officer",
            contact_channel="DEV_MOCK",
            source_metadata={"synthetic_browser_fixture": True},
            is_active=True,
        )
    )
    db.flush()

    password = _password(run_id)
    for role, username, department_id, assigned_district in (
        ("ADMIN", names["admin"], None, None),
        ("DEPARTMENT_OFFICER", names["officer"], names["department"], None),
        ("COLLECTOR", names["collector"], None, district_id),
    ):
        user_password = (
            admin_password
            if role == "ADMIN" and admin_password is not None
            else password
        )
        db.add(
            auth.create_auth_user(
                db,
                username=username,
                password=user_password,
                role=role,
                department_id=department_id,
                district_id=assigned_district,
            )
        )

    fixtures = [
        _new_grievance(
            models,
            grievance_id=names["review_id"],
            category_id=names["category_id"],
            category="Confidential case under human review",
            subcategory=names["subcategory"],
            department_id=names["department"],
            department=department_name,
            district_id=district_id,
            status="Registered",
            sensitive=True,
            identity_hiding=True,
            requires_review=True,
        ),
        _new_grievance(
            models,
            grievance_id=names["district_review_id"],
            category_id=names["category_id"],
            category=names["category"],
            subcategory=names["subcategory"],
            department_id=names["department"],
            department=department_name,
            district_id=district_id,
            status="Registered",
            requires_review=True,
        ),
        _new_grievance(
            models,
            grievance_id=names["foreign_review_id"],
            category_id=names["category_id"],
            category=names["category"],
            subcategory=names["subcategory"],
            department_id=names["department"],
            department=department_name,
            district_id=foreign_district_id,
            status="Registered",
            requires_review=True,
        ),
        _new_grievance(
            models,
            grievance_id=names["officer_case_id"],
            category_id=names["category_id"],
            category=names["category"],
            subcategory=names["subcategory"],
            department_id=names["department"],
            department=department_name,
            district_id=district_id,
            status="Assigned",
        ),
        _new_grievance(
            models,
            grievance_id=names["sla_id"],
            category_id=names["category_id"],
            category=names["category"],
            subcategory=names["subcategory"],
            department_id=names["department"],
            department=department_name,
            district_id=district_id,
            status="Assigned",
            due_at=datetime.now(timezone.utc) - timedelta(days=2),
        ),
    ]
    db.add_all(fixtures)
    sla_case_id = names["sla_id"]
    db.add_all(
        [
            models.SLAAlert(
                grievance_id=sla_case_id,
                alert_type="BREACHED",
                alert_status="OPEN",
                notification_status="DELIVERED_DEV_MOCK",
                idempotency_key=f"browser:{run_id}:sla-alert",
                message=f"[DEV MOCK] Synthetic SLA breach for {sla_case_id}.",
            ),
            models.SLAEscalation(
                grievance_id=sla_case_id,
                escalation_level="RESPONSIBLE_OFFICER",
                recipient_name=f"Synthetic Officer {run_id[:8]}",
                notification_status="DELIVERED_DEV_MOCK",
                idempotency_key=f"browser:{run_id}:sla-escalation",
                action_result="Synthetic escalation fixture; no message was sent.",
            ),
            models.Notification(
                idempotency_key=f"browser:{run_id}:sla-notification",
                grievance_id=sla_case_id,
                recipient_role="DepartmentOfficer",
                recipient_name=f"Synthetic Officer {run_id[:8]}",
                channel="DEV_MOCK_ADAPTER",
                delivery_status="DELIVERED_DEV_MOCK",
                message=f"[DEV MOCK] Synthetic SLA alert for {sla_case_id}.",
                payload={"synthetic_browser_fixture": True},
            ),
        ]
    )
    db.commit()
    return {
        "run_id": run_id,
        "users": {
            "admin": names["admin"],
            "officer": names["officer"],
            "collector": names["collector"],
        },
        "grievances": {
            "review": names["review_id"],
            "district_review": names["district_review_id"],
            "foreign_review": names["foreign_review_id"],
            "officer_case": names["officer_case_id"],
            "sla": names["sla_id"],
        },
        "district_id": district_id,
        "category": names["category"],
        "subcategory": names["subcategory"],
        "department_id": names["department"],
        "department": department_name,
    }


def _verify(db, models, run_id, payload):
    names = _names(run_id)
    district_id = conftest._TEST_DISTRICT_ID
    citizen_id = payload.get("citizen_grievance_id")
    if not isinstance(citizen_id, str):
        raise RuntimeError("Citizen grievance identifier is missing.")
    citizen = db.query(models.Grievance).filter_by(grievance_id=citizen_id).one_or_none()
    review = db.query(models.Grievance).filter_by(grievance_id=names["review_id"]).one()
    district_review = (
        db.query(models.Grievance)
        .filter_by(grievance_id=names["district_review_id"])
        .one()
    )
    foreign_review = (
        db.query(models.Grievance)
        .filter_by(grievance_id=names["foreign_review_id"])
        .one()
    )
    sla_case = db.query(models.Grievance).filter_by(grievance_id=names["sla_id"]).one()
    sla_alert = (
        db.query(models.SLAAlert)
        .filter_by(grievance_id=names["sla_id"])
        .first()
    )
    notification = (
        db.query(models.Notification)
        .filter_by(grievance_id=names["sla_id"], channel="DEV_MOCK_ADAPTER")
        .first()
    )
    reviewer = names["admin"]
    review_note = payload.get("review_note")
    if not isinstance(review_note, str) or not review_note:
        raise RuntimeError("Synthetic review note is missing.")

    review_audit = (
        db.query(models.AuditLog)
        .filter_by(
            action="HUMAN_REVIEW_COMPLETED",
            entity_type="grievance",
            entity_id=names["review_id"],
            performed_by=reviewer,
        )
        .filter(models.AuditLog.details.contains(review_note))
        .first()
    )
    district_escalation = (
        db.query(models.SLAEscalation)
        .filter_by(grievance_id=names["sla_id"])
        .first()
    )
    duplicate_audit = (
        db.query(models.AuditLog)
        .filter_by(
            action="DUPLICATE_DETECTION_COMPLETED",
            entity_type="grievance",
            entity_id=citizen_id,
        )
        .first()
    )
    results = {
        "citizen_registration_persisted": bool(
            citizen
            and citizen.district_id == district_id
            and citizen.tracking_credential_hash
            and citizen.demo_scenario_key
            and citizen.demo_scenario_key.startswith("API-SYNTHETIC-BROWSER-")
            and citizen.data_origin == "SYNTHETIC_DEMO"
            and citizen.duplicate_detection_status == "NO_DUPLICATE_FOUND"
            and citizen.status != "Resolved"
        ),
        "admin_review_and_audit_persisted": bool(
            review
            and review.status == "Registered"
            and review.requires_human_review is False
            and review.sensitive is True
            and review.identity_hiding_required is True
            and review_audit
        ),
        "officer_protected_access_remained_blocked": review.sensitive is True
        and review.identity_hiding_required is True
        and review.requires_human_review is False,
        "collector_district_scope_seeded": (
            district_review.district_id == district_id
            and foreign_review.district_id != district_id
        ),
        "duplicate_detection_audit_persisted": bool(duplicate_audit),
        "sla_escalation_persisted": bool(
            district_escalation
            and sla_case.sla_status == "BREACHED"
            and district_escalation.grievance_id == names["sla_id"]
            and sla_alert
            and sla_alert.alert_type == "BREACHED"
            and notification
            and notification.delivery_status == "DELIVERED_DEV_MOCK"
        ),
    }
    return results


def run(action: str, payload: dict):
    run_id = _validate_run_id(payload.get("run_id"))
    target_url = conftest._validated_url()
    with conftest._isolated_environment(target_url):
        with conftest._disable_all_dotenv_loaders():
            with conftest._deny_non_loopback_network():
                database = __import__("database")
                migrations = __import__("migrations")
                models = __import__("models")
                auth = __import__("auth")
                engine = create_engine(
                    target_url,
                    pool_pre_ping=True,
                    hide_parameters=True,
                )
                try:
                    if database.engine.url != target_url:
                        raise RuntimeError("Database module did not use the test URL.")
                    conftest._verify_migrated_test_database(engine, migrations)
                    factory = sessionmaker(
                        bind=engine,
                        autocommit=False,
                        autoflush=False,
                    )
                    with factory() as db:
                        if action == "seed":
                            return _seed(db, models, auth, run_id)
                        if action == "manual-admin":
                            return _seed(
                                db,
                                models,
                                auth,
                                run_id,
                                admin_username=payload.get("admin_username"),
                                admin_password=payload.get("admin_password"),
                            )
                        if action == "verify":
                            return _verify(db, models, run_id, payload)
                        raise RuntimeError("Unsupported fixture operation.")
                finally:
                    engine.dispose()


def _argument_parser():
    parser = argparse.ArgumentParser(
        description="Run isolated synthetic PostgreSQL browser fixtures."
    )
    parser.add_argument(
        "operation",
        choices=("seed", "verify", "manual-admin"),
    )
    parser.epilog = (
        "Generated synthetic Officer and Collector credentials are shared only "
        "within isolated test fixtures and must never be reused elsewhere. "
        "The custom Admin password is never displayed."
    )
    return parser


def _hidden_password_prompt(prompt):
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            return getpass.getpass(prompt)
        except getpass.GetPassWarning:
            raise RuntimeError(
                "The terminal cannot securely hide password input."
            ) from None


def main_cli():
    args = _argument_parser().parse_args()
    try:
        if args.operation == "manual-admin":
            if not sys.stdin.isatty() or not sys.stdout.isatty():
                raise RuntimeError(
                    "manual-admin must run directly in a local terminal."
                )
            admin_username = input("Preferred Admin username: ")
            admin_password = _hidden_password_prompt("Preferred Admin password: ")
            password_confirmation = _hidden_password_prompt("Confirm Admin password: ")
            if admin_password != password_confirmation:
                raise RuntimeError("Admin password confirmation does not match.")
            run_id = uuid4().hex
            fixtures = run(
                "manual-admin",
                {
                    "run_id": run_id,
                    "admin_username": admin_username,
                    "admin_password": admin_password,
                },
            )
            sys.stdout.write(
                f"Admin username: {fixtures['users']['admin']}\n"
                f"Human Review grievance ID: {fixtures['grievances']['review']}\n"
            )
            sys.stdout.flush()
            return 0

        payload = json.load(sys.stdin)
        result = run(args.operation, payload)
        print(json.dumps(result, separators=(",", ":")))
        return 0
    except AdminUsernameExistsError:
        print(
            "Admin username already exists; no account was changed.",
            file=sys.stderr,
        )
        return 1
    except Exception as exc:
        print(
            f"Synthetic fixture operation failed: {type(exc).__name__}",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main_cli())
