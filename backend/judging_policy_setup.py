from __future__ import annotations

import argparse
import getpass
import json
import os
from pathlib import Path
import sys
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session


BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(PROJECT_ROOT / "ai-agents") not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT / "ai-agents"))

from execution_modes import JUDGING_DB_NAME, JUDGING_MODE  # noqa: E402


EVALUATION_POLICY_SOURCE = "JanSetu AI Application Evaluation Policy"
EVALUATION_ENVIRONMENT = "JUDGING_MODE"
EVALUATION_CLASSIFICATION = "APPLICATION_CONFIGURED_EVALUATION"
EVALUATION_NOTICE = (
    "Application-configured evaluation policy for JUDGING_MODE demonstration only; "
    "not an official government policy or department."
)
EVALUATION_CATEGORY_ID = "EVAL-CAT-WATER-001"
EVALUATION_CATEGORY_NAME = "Water Supply"
EVALUATION_DEPARTMENT_ID = "EVAL-DEPT-WATER"
EVALUATION_DEPARTMENT_NAME = "Water Supply Evaluation Desk"
EVALUATION_DESK_OFFICER_ID = "EVAL-DESK-WATER-001"
EVALUATION_DESK_OFFICER_NAME = "Water Supply Evaluation Desk (Simulated)"
EVALUATION_DESK_ROLE = "Simulated Evaluation Service Desk (Non-Government)"
EVALUATION_LOCATION = "Demo Village, Nanded district, Maharashtra"
EVALUATION_SLA_DAYS = 3
EVALUATION_POLICY_VERSION = "1.0.0"
EVALUATION_FILENAME = "application_evaluation_policy_v1.0.0.json"

WATER_SUPPLY_KEYWORDS = [
    "water supply interruption",
    "no water",
    "no drinking water",
    "drinking water not received",
    "not received drinking water",
    "drinking water shortage",
    "drinking water interruption",
    "water shortage",
    "water scarcity",
    "water outage",
    "water stopped",
    "water unavailable",
    "water cut off",
    "water disruption",
    "interruption",
    "outage",
    "disruption",
    "shortage",
    "scarcity",
    "pani nahi",
    "paani nahi",
]


def build_evaluation_policy_metadata() -> dict[str, str]:
    return {
        "source": EVALUATION_POLICY_SOURCE,
        "version": EVALUATION_POLICY_VERSION,
        "environment": EVALUATION_ENVIRONMENT,
        "classification": EVALUATION_CLASSIFICATION,
        "not_official_government_policy": "true",
        "evaluation_notice": EVALUATION_NOTICE,
    }


def build_evaluation_category_records() -> list[dict[str, Any]]:
    return [
        {
            "category_id": EVALUATION_CATEGORY_ID,
            "category": EVALUATION_CATEGORY_NAME,
            "subcategory": "Water Supply Interruption",
            "department_id": EVALUATION_DEPARTMENT_ID,
            "department": EVALUATION_DEPARTMENT_NAME,
            "jurisdiction": [EVALUATION_LOCATION],
            "sla_days": EVALUATION_SLA_DAYS,
            "sensitive": False,
            "identity_hiding_required": False,
            "default_officer": EVALUATION_DESK_OFFICER_NAME,
            "keywords": list(WATER_SUPPLY_KEYWORDS),
        },
        {
            "category_id": "EVAL-CAT-ROADS-001",
            "category": "Roads & Public Works",
            "subcategory": "Potholes and road damage",
            "department_id": "EVAL-DEPT-ROADS",
            "department": "Roads & Public Works Evaluation Desk",
            "jurisdiction": [EVALUATION_LOCATION],
            "sla_days": 5,
            "sensitive": False,
            "identity_hiding_required": False,
            "default_officer": "Roads & Public Works Evaluation Desk (Simulated)",
            "keywords": ["pothole", "road damage", "footpath", "pavement", "sadak", "rasta", "रोड", "रस्ता"],
        },
        {
            "category_id": "EVAL-CAT-SANITATION-001",
            "category": "Sanitation",
            "subcategory": "Waste collection and dumping",
            "department_id": "EVAL-DEPT-SANITATION",
            "department": "Sanitation Evaluation Desk",
            "jurisdiction": [EVALUATION_LOCATION],
            "sla_days": 3,
            "sensitive": False,
            "identity_hiding_required": False,
            "default_officer": "Sanitation Evaluation Desk (Simulated)",
            "keywords": ["garbage", "waste", "trash", "dumping", "litter", "kachra", "कचरा"],
        },
        {
            "category_id": "EVAL-CAT-ELECTRICITY-001",
            "category": "Electricity",
            "subcategory": "Power supply and electrical hazard",
            "department_id": "EVAL-DEPT-ELECTRICITY",
            "department": "Electricity Evaluation Desk",
            "jurisdiction": [EVALUATION_LOCATION],
            "sla_days": 2,
            "sensitive": False,
            "identity_hiding_required": False,
            "default_officer": "Electricity Evaluation Desk (Simulated)",
            "keywords": ["power cut", "electricity", "exposed wire", "power outage", "bijli", "विज"],
        },
        {
            "category_id": "EVAL-CAT-AGRICULTURE-001",
            "category": "Agriculture",
            "subcategory": "Agricultural extension and irrigation support",
            "department_id": "EVAL-DEPT-AGRICULTURE",
            "department": "Agriculture Evaluation Desk",
            "jurisdiction": [EVALUATION_LOCATION],
            "sla_days": 7,
            "sensitive": False,
            "identity_hiding_required": False,
            "default_officer": "Agriculture Evaluation Desk (Simulated)",
            "keywords": ["crop", "fertilizer", "irrigation", "canal", "kisan", "कृषि", "शेती"],
        },
        {
            "category_id": "EVAL-CAT-HEALTH-001",
            "category": "Health",
            "subcategory": "Public health facility access",
            "department_id": "EVAL-DEPT-HEALTH",
            "department": "Health Evaluation Desk",
            "jurisdiction": [EVALUATION_LOCATION],
            "sla_days": 5,
            "sensitive": False,
            "identity_hiding_required": False,
            "default_officer": "Health Evaluation Desk (Simulated)",
            "keywords": ["hospital", "clinic", "health centre", "medicine", "doctor", "आरोग्य", "अस्पताल"],
        },
        {
            "category_id": "EVAL-CAT-EDUCATION-001",
            "category": "Education",
            "subcategory": "School infrastructure and service",
            "department_id": "EVAL-DEPT-EDUCATION",
            "department": "Education Evaluation Desk",
            "jurisdiction": [EVALUATION_LOCATION],
            "sla_days": 7,
            "sensitive": False,
            "identity_hiding_required": False,
            "default_officer": "Education Evaluation Desk (Simulated)",
            "keywords": ["school", "classroom", "teacher", "education", "शिक्षण", "विद्यालय"],
        },
        {
            "category_id": "EVAL-CAT-DRAINAGE-001",
            "category": "Drainage",
            "subcategory": "Blocked drains and storm-water flooding",
            "department_id": "EVAL-DEPT-DRAINAGE",
            "department": "Drainage Evaluation Desk",
            "jurisdiction": [EVALUATION_LOCATION],
            "sla_days": 3,
            "sensitive": False,
            "identity_hiding_required": False,
            "default_officer": "Drainage Evaluation Desk (Simulated)",
            "keywords": ["blocked drain", "sewer", "gutter", "flooding", "नाला", "पाणी"],
        },
        {
            "category_id": "EVAL-CAT-STREETLIGHT-001",
            "category": "Street Lighting",
            "subcategory": "Defective streetlight",
            "department_id": "EVAL-DEPT-STREETLIGHT",
            "department": "Street Lighting Evaluation Desk",
            "jurisdiction": [EVALUATION_LOCATION],
            "sla_days": 4,
            "sensitive": False,
            "identity_hiding_required": False,
            "default_officer": "Street Lighting Evaluation Desk (Simulated)",
            "keywords": ["streetlight", "street light", "lamp", "dark street", "लाईट", "दिवा"],
        },
    ]


def build_evaluation_directory_records() -> list[dict[str, Any]]:
    common_source = {
        **build_evaluation_policy_metadata(),
        "simulated_evaluation_destination": True,
        "operational_contact": False,
        "synthetic_placeholder": False,
    }
    return [
        {
            "officer_id": EVALUATION_DESK_OFFICER_ID,
            "officer_name": EVALUATION_DESK_OFFICER_NAME,
            "department_id": EVALUATION_DEPARTMENT_ID,
            "department": EVALUATION_DEPARTMENT_NAME,
            "jurisdiction": [EVALUATION_LOCATION],
            "role": EVALUATION_DESK_ROLE,
            "contact_channel": "DEV_MOCK_ADAPTER",
            "source_metadata": dict(common_source),
        },
        {
            "officer_id": "EVAL-DESK-ROADS-001",
            "officer_name": "Roads & Public Works Evaluation Desk (Simulated)",
            "department_id": "EVAL-DEPT-ROADS",
            "department": "Roads & Public Works Evaluation Desk",
            "jurisdiction": [EVALUATION_LOCATION],
            "role": "Simulated Evaluation Roads Desk (Non-Government)",
            "contact_channel": "DEV_MOCK_ADAPTER",
            "source_metadata": dict(common_source),
        },
        {
            "officer_id": "EVAL-DESK-SANITATION-001",
            "officer_name": "Sanitation Evaluation Desk (Simulated)",
            "department_id": "EVAL-DEPT-SANITATION",
            "department": "Sanitation Evaluation Desk",
            "jurisdiction": [EVALUATION_LOCATION],
            "role": "Simulated Evaluation Sanitation Desk (Non-Government)",
            "contact_channel": "DEV_MOCK_ADAPTER",
            "source_metadata": dict(common_source),
        },
        {
            "officer_id": "EVAL-DESK-ELECTRICITY-001",
            "officer_name": "Electricity Evaluation Desk (Simulated)",
            "department_id": "EVAL-DEPT-ELECTRICITY",
            "department": "Electricity Evaluation Desk",
            "jurisdiction": [EVALUATION_LOCATION],
            "role": "Simulated Evaluation Electricity Desk (Non-Government)",
            "contact_channel": "DEV_MOCK_ADAPTER",
            "source_metadata": dict(common_source),
        },
        {
            "officer_id": "EVAL-DESK-AGRICULTURE-001",
            "officer_name": "Agriculture Evaluation Desk (Simulated)",
            "department_id": "EVAL-DEPT-AGRICULTURE",
            "department": "Agriculture Evaluation Desk",
            "jurisdiction": [EVALUATION_LOCATION],
            "role": "Simulated Evaluation Agriculture Desk (Non-Government)",
            "contact_channel": "DEV_MOCK_ADAPTER",
            "source_metadata": dict(common_source),
        },
        {
            "officer_id": "EVAL-DESK-HEALTH-001",
            "officer_name": "Health Evaluation Desk (Simulated)",
            "department_id": "EVAL-DEPT-HEALTH",
            "department": "Health Evaluation Desk",
            "jurisdiction": [EVALUATION_LOCATION],
            "role": "Simulated Evaluation Health Desk (Non-Government)",
            "contact_channel": "DEV_MOCK_ADAPTER",
            "source_metadata": dict(common_source),
        },
        {
            "officer_id": "EVAL-DESK-EDUCATION-001",
            "officer_name": "Education Evaluation Desk (Simulated)",
            "department_id": "EVAL-DEPT-EDUCATION",
            "department": "Education Evaluation Desk",
            "jurisdiction": [EVALUATION_LOCATION],
            "role": "Simulated Evaluation Education Desk (Non-Government)",
            "contact_channel": "DEV_MOCK_ADAPTER",
            "source_metadata": dict(common_source),
        },
        {
            "officer_id": "EVAL-DESK-DRAINAGE-001",
            "officer_name": "Drainage Evaluation Desk (Simulated)",
            "department_id": "EVAL-DEPT-DRAINAGE",
            "department": "Drainage Evaluation Desk",
            "jurisdiction": [EVALUATION_LOCATION],
            "role": "Simulated Evaluation Drainage Desk (Non-Government)",
            "contact_channel": "DEV_MOCK_ADAPTER",
            "source_metadata": dict(common_source),
        },
        {
            "officer_id": "EVAL-DESK-STREETLIGHT-001",
            "officer_name": "Street Lighting Evaluation Desk (Simulated)",
            "department_id": "EVAL-DEPT-STREETLIGHT",
            "department": "Street Lighting Evaluation Desk",
            "jurisdiction": [EVALUATION_LOCATION],
            "role": "Simulated Evaluation Street Lighting Desk (Non-Government)",
            "contact_channel": "DEV_MOCK_ADAPTER",
            "source_metadata": dict(common_source),
        },
    ]


def build_category_master_import_request(uploaded_by: str) -> Any:
    from policy_agent.schemas import CategoryMasterImportRequest

    return CategoryMasterImportRequest(
        source_format="json",
        raw_content=json.dumps(build_evaluation_category_records(), indent=2),
        filename=EVALUATION_FILENAME,
        field_mapping=build_evaluation_policy_metadata(),
        uploaded_by=uploaded_by,
        dataset_source=EVALUATION_POLICY_SOURCE,
        dataset_version=EVALUATION_POLICY_VERSION,
    )


def build_directory_import_request(uploaded_by: str) -> Any:
    from action_agent.schemas import DepartmentDirectoryImportRequest

    return DepartmentDirectoryImportRequest(
        source_format="json",
        raw_content=json.dumps(build_evaluation_directory_records(), indent=2),
        uploaded_by=uploaded_by,
        synthetic_demo=False,
        dataset_source=EVALUATION_POLICY_SOURCE,
        dataset_version=EVALUATION_POLICY_VERSION,
    )


def validate_evaluation_policy_definition() -> dict[str, Any]:
    from jurisdiction_validation import validate_jurisdiction_datasets
    from policy_agent.importer import parse_and_validate_dataset

    categories = build_evaluation_category_records()
    directory = build_evaluation_directory_records()

    if len(categories) != 9:
        raise RuntimeError("Judging evaluation policy must contain exactly nine categories.")
    if len(directory) != 9:
        raise RuntimeError("Judging evaluation directory must contain exactly nine desks.")

    category_ids = [str(record["category_id"]) for record in categories]
    department_ids = [str(record["department_id"]) for record in categories]
    if len(category_ids) != len(set(category_ids)):
        raise RuntimeError("Judging category IDs must be unique.")
    if len(department_ids) != len(set(department_ids)):
        raise RuntimeError("Judging department IDs must be unique.")
    if (
        EVALUATION_CATEGORY_ID not in category_ids
        or EVALUATION_DEPARTMENT_ID not in department_ids
    ):
        raise RuntimeError("Preserved Water Supply evaluation identifiers are missing.")

    water_record = next(
        record for record in categories
        if record["category_id"] == EVALUATION_CATEGORY_ID
    )
    if (
        water_record["department_id"] != EVALUATION_DEPARTMENT_ID
        or water_record["department"] != EVALUATION_DEPARTMENT_NAME
        or water_record["subcategory"] != "Water Supply Interruption"
        or water_record["sla_days"] != 3
    ):
        raise RuntimeError("Existing Water Supply evaluation configuration was changed.")

    directory_department_ids = [
        str(record["department_id"]) for record in directory
    ]
    officer_ids = [str(record["officer_id"]) for record in directory]
    if len(directory_department_ids) != len(set(directory_department_ids)):
        raise RuntimeError("Judging department directory department IDs must be unique.")
    if len(officer_ids) != len(set(officer_ids)):
        raise RuntimeError("Judging department directory officer IDs must be unique.")
    missing_departments = sorted(set(department_ids) - set(directory_department_ids))
    extra_departments = sorted(set(directory_department_ids) - set(department_ids))
    if missing_departments or extra_departments:
        raise RuntimeError(
            "Category and Department Directory mappings are inconsistent."
        )

    for record in categories:
        if record["jurisdiction"] != [EVALUATION_LOCATION]:
            raise RuntimeError("Every judging category must use the consistent evaluation jurisdiction.")
        if not isinstance(record["sla_days"], int) or not 1 <= record["sla_days"] <= 365:
            raise RuntimeError("Every judging category SLA must be between 1 and 365 days.")
    for record in directory:
        if record["jurisdiction"] != [EVALUATION_LOCATION]:
            raise RuntimeError("Every judging department must use the consistent evaluation jurisdiction.")
        if record["contact_channel"] != "DEV_MOCK_ADAPTER":
            raise RuntimeError("Judging department directory must use DEV_MOCK_ADAPTER.")
        if record["source_metadata"].get("synthetic_placeholder") is not False:
            raise RuntimeError("Judging departments must not be marked as synthetic placeholders.")

    parsed, validation_report = parse_and_validate_dataset(
        raw_content=json.dumps(categories),
        source_format="json",
    )
    if not validation_report.valid or len(parsed) != 9:
        raise RuntimeError("Nine-category evaluation policy failed schema validation.")

    jurisdiction_report = validate_jurisdiction_datasets(categories, directory)
    if (
        not jurisdiction_report["valid"]
        or jurisdiction_report["explicit_district_wide_category_records"] != 0
        or jurisdiction_report["explicit_district_wide_directory_records"] != 0
    ):
        raise RuntimeError("Evaluation jurisdiction validation failed closed.")

    return {
        "valid_categories": validation_report.valid_count,
        "valid_departments": len(directory),
        "category_ids": category_ids,
        "department_ids": department_ids,
        "water_supply_preserved": True,
        "replacement_warning": (
            "Applying this configuration replaces all active Category Master and "
            "Department Directory records; existing records are archived only where "
            "the active models retain them."
        ),
        "jurisdiction_report": jurisdiction_report,
    }


def _verify_judging_database_identity(db: Session, engine: Any) -> str:
    if os.getenv("JANSETU_EXECUTION_MODE", "").strip().upper() != JUDGING_MODE:
        raise RuntimeError("Evaluation policy setup requires JANSETU_EXECUTION_MODE=JUDGING_MODE.")
    if os.getenv("DB_NAME") != JUDGING_DB_NAME or engine.url.database != JUDGING_DB_NAME:
        raise RuntimeError("Evaluation policy setup is restricted to jansetu_judging.")
    if engine.dialect.name != "postgresql":
        raise RuntimeError("Evaluation policy setup requires PostgreSQL.")
    resolved = db.execute(text("SELECT current_database()")).scalar_one()
    if resolved != JUDGING_DB_NAME:
        raise RuntimeError("Resolved PostgreSQL database must be jansetu_judging.")
    return str(resolved)


def _authorize_active_admin(db: Session, username: str, password: str) -> str:
    import models
    from auth import AuthRole, normalize_username, verify_password

    normalized = normalize_username(username)
    admin = (
        db.query(models.AuthUser)
        .filter(
            models.AuthUser.username == normalized,
            models.AuthUser.role == AuthRole.ADMIN.value,
            models.AuthUser.is_active.is_(True),
        )
        .first()
    )
    if admin is None or not verify_password(password, admin.password_hash):
        raise PermissionError("Valid credentials for an active ADMIN account are required.")
    return admin.username


def run_dry_run(db: Session, engine: Any) -> dict[str, Any]:
    import models

    resolved_db = _verify_judging_database_identity(db, engine)
    validation = validate_evaluation_policy_definition()
    active_datasets = (
        db.query(models.CategoryMasterDataset)
        .filter(models.CategoryMasterDataset.is_active.is_(True))
        .count()
    )
    active_categories = (
        db.query(models.CategoryMasterEntry)
        .filter(models.CategoryMasterEntry.is_active.is_(True))
        .count()
    )
    active_directory = (
        db.query(models.DepartmentDirectoryEntry)
        .filter(models.DepartmentDirectoryEntry.is_active.is_(True))
        .count()
    )
    existing_grievances = db.query(models.Grievance).count()
    configured_sla = (os.getenv("JUDGING_SLA_DAYS") or "").strip()

    return {
        "mode": JUDGING_MODE,
        "database": resolved_db,
        "source": EVALUATION_POLICY_SOURCE,
        "version": EVALUATION_POLICY_VERSION,
        "classification": EVALUATION_CLASSIFICATION,
        "category_count": len(build_evaluation_category_records()),
        "department_count": len(build_evaluation_directory_records()),
        "categories": [
            {
                "category_id": row["category_id"],
                "category": row["category"],
                "subcategory": row["subcategory"],
                "department_id": row["department_id"],
                "sla_days": row["sla_days"],
            }
            for row in build_evaluation_category_records()
        ],
        "departments": [
            {
                "officer_id": row["officer_id"],
                "department_id": row["department_id"],
                "department": row["department"],
                "jurisdiction": row["jurisdiction"],
                "role": row["role"],
                "contact_channel": row["contact_channel"],
            }
            for row in build_evaluation_directory_records()
        ],
        "category": EVALUATION_CATEGORY_NAME,
        "service_desk": EVALUATION_DEPARTMENT_NAME,
        "jurisdiction": EVALUATION_LOCATION,
        "judging_sla_days_env": configured_sla or "UNSET (SLA_UNAVAILABLE)",
        "active_datasets": active_datasets,
        "active_categories": active_categories,
        "active_directory_entries": active_directory,
        "existing_grievances_preserved": existing_grievances,
        "validation": validation,
    }


def apply_evaluation_policy(
    db: Session,
    engine: Any,
    *,
    admin_username: str,
) -> dict[str, Any]:
    import models
    from action_agent.executor import import_department_directory
    from policy_agent.importer import import_category_master

    _verify_judging_database_identity(db, engine)
    validate_evaluation_policy_definition()

    category_resp = import_category_master(
        db,
        build_category_master_import_request(admin_username),
        models,
    )
    directory_resp = import_department_directory(
        db,
        build_directory_import_request(admin_username),
        models,
    )
    return {
        "category_message": category_resp.message,
        "category_dataset_id": category_resp.dataset_id,
        "category_count": category_resp.record_count,
        "directory_message": directory_resp.message,
        "directory_count": directory_resp.record_count,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Dry-run and idempotently import the Phase J nine-category "
            "application-configured evaluation policy into jansetu_judging."
        )
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate policy and inspect jansetu_judging read-only without writing (default).",
    )
    mode_group.add_argument(
        "--apply",
        action="store_true",
        help="Interactively confirm and idempotently import the evaluation policy into jansetu_judging.",
    )
    args = parser.parse_args()

    if os.getenv("JANSETU_EXECUTION_MODE", "").strip().upper() != JUDGING_MODE:
        print(
            "Refusing execution: set JANSETU_EXECUTION_MODE=JUDGING_MODE explicitly.",
            file=sys.stderr,
        )
        return 2

    try:
        from database import SessionLocal, engine
        from environment import validate_demo_environment

        validate_demo_environment(engine_database=engine.url.database)
        with SessionLocal() as db:
            summary = run_dry_run(db, engine)
            print("Phase J Evaluation Policy Dry-Run Summary")
            print(f"  Verified database           : {summary['database']}")
            print(f"  Policy source / version     : {summary['source']} v{summary['version']}")
            print(f"  Classification              : {summary['classification']}")
            print(f"  Configured categories       : {summary['category_count']}")
            print(f"  Configured departments      : {summary['department_count']}")
            print(f"  Evaluation jurisdiction     : {summary['jurisdiction']}")
            print(f"  JUDGING_SLA_DAYS            : {summary['judging_sla_days_env']}")
            print(f"  Existing active datasets    : {summary['active_datasets']}")
            print(f"  Existing active categories  : {summary['active_categories']}")
            print(f"  Existing active directory   : {summary['active_directory_entries']}")
            print(f"  Existing grievances         : {summary['existing_grievances_preserved']}")
            print("  Category configuration:")
            for category in summary["categories"]:
                print(
                    f"    - {category['category_id']} | {category['category']} | "
                    f"{category['subcategory']} | {category['department_id']} | "
                    f"{category['sla_days']} days (simulated)"
                )
            print("  Department configuration:")
            for department in summary["departments"]:
                print(
                    f"    - {department['officer_id']} | {department['department_id']} | "
                    f"{department['department']} | {department['contact_channel']}"
                )
            print(
                "  Replacement warning         : "
                "Applying a changed payload replaces all active category/directory records."
            )

            if not args.apply:
                print("Dry-run complete; no database changes were made.")
                return 0

            if not sys.stdin.isatty() or not sys.stdout.isatty():
                print(
                    "Interactive terminal required for --apply confirmation and ADMIN authorization.",
                    file=sys.stderr,
                )
                return 2

            if input(f"Type {JUDGING_DB_NAME!r} to confirm target database: ").strip() != JUDGING_DB_NAME:
                print("Database confirmation did not match; aborted without changes.")
                return 2
            if input("Type 'IMPORT JUDGING EVALUATION POLICY' to proceed: ").strip() != "IMPORT JUDGING EVALUATION POLICY":
                print("Import confirmation did not match; aborted without changes.")
                return 2

            actor_username = input("Authorizing active ADMIN username: ").strip()
            actor_password = getpass.getpass("Authorizing active ADMIN password: ")
            verified_admin = _authorize_active_admin(db, actor_username, actor_password)

            result = apply_evaluation_policy(db, engine, admin_username=verified_admin)
            print("Evaluation policy import completed.")
            print(f"  Category Master : {result['category_message']} (dataset_id={result['category_dataset_id']}, count={result['category_count']})")
            print(f"  Directory       : {result['directory_message']} (count={result['directory_count']})")
        return 0
    except (PermissionError, RuntimeError, ValueError, SQLAlchemyError) as exc:
        print(f"Phase J evaluation policy setup failed closed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
