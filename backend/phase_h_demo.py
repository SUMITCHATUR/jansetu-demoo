from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import Request
from starlette.requests import Request as StarletteRequest

BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BACKEND_DIR.parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(PROJECT_ROOT / "ai-agents"))

from demo_db_setup import _load_demo_environment  # noqa: E402
from phase_h_scenario_metadata import PHASE_H_SCENARIO_KEYS  # noqa: E402


EXPECTED_CHROMA_PATH = (BACKEND_DIR / "chroma_data_demo").resolve()
EXPECTED_COLLECTION = "historical_grievances_synthetic"
PHASE_G_GRIEVANCE_ID = "GRV-D9A0BBE2"


def _fail_closed_demo_preflight() -> dict[str, Any]:
    _load_demo_environment()

    from sqlalchemy import text
    from sqlalchemy.orm import Session

    from case_memory_agent.config import get_case_memory_config
    from database import engine
    import models
    from migrations import run_additive_migrations

    if os.getenv("JANSETU_DEMO_MODE", "").strip().lower() not in {"1", "true", "yes"}:
        raise RuntimeError("Scenario runner requires JANSETU_DEMO_MODE=true.")
    if os.getenv("DB_NAME") != "jansetu_demo" or engine.url.database != "jansetu_demo":
        raise RuntimeError("Scenario runner requires DB_NAME=jansetu_demo.")
    if os.getenv("SLA_SCHEDULER_ENABLED", "false").strip().lower() in {"1", "true", "yes"}:
        raise RuntimeError("Scenario runner requires the demo SLA scheduler to remain disabled.")

    config = get_case_memory_config()
    if (
        Path(config.chroma_persist_dir).resolve() != EXPECTED_CHROMA_PATH
        or config.chroma_collection_name != EXPECTED_COLLECTION
    ):
        raise RuntimeError("Scenario runner rejected a non-demo ChromaDB target.")

    with engine.connect() as conn:
        resolved_database = conn.execute(text("SELECT current_database()")).scalar_one()
    if resolved_database != "jansetu_demo":
        raise RuntimeError("Resolved PostgreSQL database is not jansetu_demo.")

    import chromadb

    chroma = chromadb.PersistentClient(path=str(EXPECTED_CHROMA_PATH))
    collections = {item.name for item in chroma.list_collections()}
    if collections != {EXPECTED_COLLECTION}:
        raise RuntimeError("Demo ChromaDB must contain only the synthetic historical collection.")
    collection = chroma.get_collection(name=EXPECTED_COLLECTION)
    if int(collection.count()) != 800:
        raise RuntimeError("Expected exactly 800 pre-existing demo historical vectors.")
    vector_data = collection.get(include=["metadatas"])
    vector_ids = vector_data.get("ids") or []
    vector_metadata = vector_data.get("metadatas") or []
    if len(vector_ids) != 800 or len(set(vector_ids)) != 800:
        raise RuntimeError("Demo historical vector IDs are not exactly 800 unique values.")
    if any((metadata or {}).get("data_origin") != "synthetic" for metadata in vector_metadata):
        raise RuntimeError("Demo collection contains a vector without synthetic origin metadata.")

    with Session(engine) as db:
        if db.query(models.CategoryMasterDataset).filter(
            models.CategoryMasterDataset.id == 1,
            models.CategoryMasterDataset.is_active.is_(True),
        ).one_or_none() is None:
            raise RuntimeError("Active Category Master dataset 1 is required.")
        categories = (
            db.query(models.CategoryMasterEntry)
            .filter(
                models.CategoryMasterEntry.dataset_id == 1,
                models.CategoryMasterEntry.is_active.is_(True),
            )
            .order_by(models.CategoryMasterEntry.category_id)
            .all()
        )
        departments = (
            db.query(models.DepartmentDirectoryEntry)
            .filter(models.DepartmentDirectoryEntry.is_active.is_(True))
            .all()
        )
        if len(categories) != 30 or len(departments) != 20:
            raise RuntimeError("Expected 30 active categories and 20 active demo departments.")
        active_department_ids = {row.department_id for row in departments}
        if any(not row.department_id or row.department_id not in active_department_ids for row in categories):
            raise RuntimeError("One or more Category Master department mappings are unresolved.")
        if any(
            sum(1 for department in departments if department.department_id == category.department_id)
            != 1
            for category in categories
        ):
            raise RuntimeError("Category Master department IDs must resolve uniquely.")
        if db.query(models.HistoricalGrievanceRecord).filter(
            models.HistoricalGrievanceRecord.dataset_id == 1
        ).count() != 800:
            raise RuntimeError("Expected exactly 800 historical PostgreSQL records.")
        if any(
            (row.source_metadata or {}).get("operational_contact") is not False
            for row in departments
        ):
            raise RuntimeError("Department Directory includes a non-mock operational contact.")
        if any(
            (row.contact_channel or "DEV_MOCK_ADAPTER") != "DEV_MOCK_ADAPTER"
            for row in departments
        ):
            raise RuntimeError("Department Directory is not configured for DEV_MOCK_ADAPTER.")
        phase_g = (
            db.query(
                models.Grievance.grievance_id,
                models.Grievance.status,
                models.Grievance.category_id,
                models.Grievance.department_id,
            )
            .filter(models.Grievance.grievance_id == PHASE_G_GRIEVANCE_ID)
            .one_or_none()
        )
        if phase_g is None:
            raise RuntimeError("The Phase G test grievance is missing; no scenarios were run.")

    # This migration is explicitly guarded by demo mode, DB_NAME and current_database().
    migration_changes = run_additive_migrations(engine)
    with engine.connect() as conn:
        phase_g_markers = conn.execute(
            text(
                "SELECT data_origin, demo_scenario_key FROM grievances "
                "WHERE grievance_id = :grievance_id"
            ),
            {"grievance_id": PHASE_G_GRIEVANCE_ID},
        ).one()
    if phase_g_markers.data_origin is not None or phase_g_markers.demo_scenario_key is not None:
        raise RuntimeError("Existing Phase G record was unexpectedly labeled; stopping.")

    return {
        "db": resolved_database,
        "chroma_path": str(EXPECTED_CHROMA_PATH),
        "collection": EXPECTED_COLLECTION,
        "vector_count": len(vector_ids),
        "category_count": len(categories),
        "department_count": len(departments),
        "historical_count": 800,
        "phase_g_preserved": True,
        "migration_changes": migration_changes,
        "model": config.gemini_model,
    }


def _build_scenarios(categories: list[Any]) -> dict[str, list[dict[str, Any]]]:
    by_id = {row.category_id: row for row in categories}
    routine = by_id.get("C001")
    if (
        routine is None
        or routine.sensitive
        or routine.identity_hiding_required
        or routine.auto_resolution_allowed is not True
    ):
        routine = None
    sensitive = next(
        (
            row for row in categories
            if row.category_id == "C010" and (row.sensitive or row.identity_hiding_required)
        ),
        None,
    ) or next(
        (row for row in categories if row.sensitive or row.identity_hiding_required),
        None,
    )
    duplicate = by_id.get("C006")
    if (
        duplicate is None
        or duplicate.sensitive
        or duplicate.identity_hiding_required
        or duplicate.department_id != "D003"
    ):
        duplicate = None
    if routine is None or sensitive is None or duplicate is None:
        raise RuntimeError("Category Master lacks a safe routine, sensitive or duplicate example.")

    return {
        "routine": [
            {
                "key": "phase-h-routine-potholes-v2",
                "entry": routine,
                "complaint_text": (
                    "Several potholes are damaging the road near Ward 4 Community Hall. "
                    "The surface has been deteriorating for two weeks and vehicles are "
                    "swerving around it."
                ),
                "problem": "Potholes are damaging the road and require repair.",
                "location": "Nanded, Ward 4, Community Hall",
            },
            {
                "key": "phase-h-routine-potholes-v3",
                "entry": routine,
                "complaint_text": (
                    "Large potholes on the road near Nanded Ward 6 Bus Stand have been "
                    "damaging vehicles for several days; the stretch needs resurfacing."
                ),
                "problem": "Potholes are damaging the road and require repair.",
                "location": "Nanded, Ward 6, Bus Stand",
            },
        ],
        "sensitive": [
            {
                "key": "phase-h-sensitive-hazard",
                "entry": sensitive,
                "complaint_text": (
                    f"I need to report a confidential concern about {sensitive.subcategory} "
                    "near Ward 7 Community Park. I request privacy and human review."
                ),
                "location": "Ward 7, Community Park",
            }
        ],
        "duplicate": [
            {
                "key": "phase-h-duplicate-waste-a-v2",
                "entry": duplicate,
                "complaint_text": (
                    "Waste collection has been missed in Ward 3 near the community hall "
                    "for three days. Uncollected household waste is accumulating at the roadside."
                ),
                "location": "Nanded, Ward 3, Community Hall",
            },
            {
                "key": "phase-h-duplicate-waste-b-v2",
                "entry": duplicate,
                "complaint_text": (
                    "The rubbish pickup has not happened in Ward 3 by the community hall "
                    "for three days, and household waste is piling up along the road."
                ),
                "location": "Nanded, Ward 3, Community Hall",
            },
        ],
    }


def _existing_record_matches_scenario(existing: Any, scenario: dict[str, Any]) -> bool:
    entry = scenario["entry"]
    return (
        existing.data_origin == "SYNTHETIC_DEMO"
        and existing.complaint_text == scenario["complaint_text"]
        and existing.location == scenario["location"]
        and existing.category_id == entry.category_id
        and existing.department_id == entry.department_id
    )


def _make_internal_registration_request(submission: dict[str, Any], token: str, scenario_key: str) -> Request:
    body = json.dumps(submission, ensure_ascii=True).encode("utf-8")

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/grievances",
        "raw_path": b"/grievances",
        "query_string": b"",
        "headers": [
            (b"content-type", b"application/json"),
            (b"x-intake-confirmation", token.encode("ascii")),
        ],
        "client": ("127.0.0.1", 0),
        "server": ("127.0.0.1", 8000),
        "state": {"_phase_h_demo_scenario_key": scenario_key},
    }
    return StarletteRequest(scope, receive)


def _confirm_and_register(db, scenario: dict[str, Any]) -> str:
    from schemas import GrievanceConfirmationRequest, GrievanceCreate
    from main import confirm_grievance_submission, create_grievance

    from sqlalchemy.orm import Session

    if not isinstance(db, Session):
        raise TypeError("Demo scenario registration requires a database session.")
    entry = scenario["entry"]
    submission = GrievanceCreate(
        complaint_text=scenario["complaint_text"],
        problem=scenario.get("problem"),
        location=scenario["location"],
        citizen_category=entry.subcategory,
        suggested_category=entry.subcategory,
        is_sensitive=bool(entry.sensitive or entry.identity_hiding_required),
        intake_session_id=f"PHASE-H-{uuid4().hex}",
    )
    confirmation = confirm_grievance_submission(
        GrievanceConfirmationRequest(submission=submission),
        db,
    )
    registration_request = _make_internal_registration_request(
        submission.model_dump(mode="json"),
        confirmation.confirmation_token,
        scenario["key"],
    )
    result = asyncio.run(create_grievance(registration_request, db))
    return result.grievance_id


def _run_selected_scenarios(selection: str) -> int:
    preflight = _fail_closed_demo_preflight()
    from sqlalchemy.orm import Session

    import models
    from database import engine

    print(json.dumps({"preflight": preflight}, ensure_ascii=True, default=str))
    with Session(engine) as db:
        categories = (
            db.query(models.CategoryMasterEntry)
            .filter(
                models.CategoryMasterEntry.dataset_id == 1,
                models.CategoryMasterEntry.is_active.is_(True),
            )
            .order_by(models.CategoryMasterEntry.category_id)
            .all()
        )
        scenarios = _build_scenarios(categories)
        if selection == "all":
            selected = ("routine", "sensitive", "duplicate")
        else:
            selected = (selection,)

        for scenario_name in selected:
            for scenario in scenarios[scenario_name]:
                if scenario["key"] not in PHASE_H_SCENARIO_KEYS:
                    raise RuntimeError("Scenario key is not in the trusted Phase H allow-list.")
                entry = scenario["entry"]
                existing = (
                    db.query(models.Grievance)
                    .filter(models.Grievance.demo_scenario_key == scenario["key"])
                    .one_or_none()
                )
                if existing is not None:
                    if not _existing_record_matches_scenario(existing, scenario):
                        raise RuntimeError(
                            f"Scenario key {scenario['key']} conflicts with an existing record; "
                            "no record was changed."
                        )
                    print(
                        json.dumps(
                            {
                                "scenario": scenario_name,
                                "scenario_key": scenario["key"],
                                "grievance_id": existing.grievance_id,
                                "result": "already prepared; no duplicate created",
                                "status": existing.status,
                            }
                        )
                    )
                    continue

                if scenario_name == "sensitive":
                    prompt = (
                        f"Confirm the sensitive synthetic scenario for {entry.subcategory} "
                        f"at {scenario['location']}? Type CONFIRM to register; content stays hidden: "
                    )
                else:
                    prompt = (
                        f"Confirm synthetic {scenario_name} scenario "
                        f"({entry.subcategory}, {scenario['location']})? "
                        "Type CONFIRM to register: "
                    )
                if input(prompt).strip() != "CONFIRM":
                    print(
                        json.dumps(
                            {
                                "scenario": scenario_name,
                                "scenario_key": scenario["key"],
                                "result": "not registered; explicit confirmation not given",
                            }
                        )
                    )
                    continue

                grievance_id = _confirm_and_register(db, scenario)
                db.expire_all()
                grievance = (
                    db.query(models.Grievance)
                    .filter(models.Grievance.grievance_id == grievance_id)
                    .one()
                )
                from main import _to_public_grievance_response

                public_response = _to_public_grievance_response(grievance)
                public_complaint_is_redacted = (
                    scenario_name != "sensitive"
                    or "withheld from public responses" in public_response.complaint_text
                )
                if scenario_name == "sensitive" and not public_complaint_is_redacted:
                    raise RuntimeError("Sensitive scenario public response was not redacted.")
                output = {
                    "scenario": scenario_name,
                    "scenario_key": scenario["key"],
                    "grievance_id": grievance_id,
                    "result": "registered after explicit server-side confirmation",
                    "data_origin": grievance.data_origin,
                    "category_id": grievance.category_id,
                    "department_id": grievance.department_id,
                    "department": grievance.department,
                    "status": grievance.status,
                    "requires_human_review": grievance.requires_human_review,
                    "sensitive": bool(grievance.sensitive),
                    "identity_hiding_required": bool(grievance.identity_hiding_required),
                    "officer_assignment_status": grievance.officer_assignment_status,
                    "sla_days": grievance.sla_days,
                    "case_memory_status": grievance.case_memory_status,
                    "duplicate_detection_status": grievance.duplicate_detection_status,
                    "public_text_redacted": public_complaint_is_redacted,
                    "audit_events": db.query(models.AuditLog)
                    .filter(models.AuditLog.entity_id == grievance_id)
                    .count(),
                }
                if scenario_name == "routine":
                    retrieval = (
                        db.query(models.CaseMemoryRetrieval)
                        .filter(models.CaseMemoryRetrieval.grievance_id == grievance_id)
                        .one_or_none()
                    )
                    output["advisory_historical_matches"] = [
                        {
                            "historical_grievance_id": match.get("historical_grievance_id"),
                            "similarity_score": match.get("similarity_score"),
                            "note": "Retrieval similarity is advisory evidence, not confidence.",
                        }
                        for match in (retrieval.matches_json if retrieval else [])
                    ]
                if scenario_name == "duplicate":
                    candidates = (
                        db.query(models.DuplicateCandidate)
                        .filter(models.DuplicateCandidate.original_grievance_id == grievance_id)
                        .all()
                    )
                    output["duplicate_candidates"] = [
                        {
                            "matched_grievance_id": row.matched_grievance_id,
                            "heuristic_score": row.combined_heuristic_score,
                            "review_status": row.review_status,
                            "score_note": "Similarity is a heuristic, not a probability.",
                        }
                        for row in candidates
                    ]
                print(json.dumps(output, ensure_ascii=True, default=str))

    return 0


def main() -> int:
    if os.getenv("JANSETU_EXECUTION_MODE", "").strip().upper() == "JUDGING_MODE":
        print("Phase H synthetic demo scenarios are prohibited in JUDGING_MODE.", file=sys.stderr)
        return 2
    parser = argparse.ArgumentParser(
        description="Prepare the repeatable Phase H synthetic judge scenarios."
    )
    parser.add_argument(
        "--scenario",
        choices=("all", "routine", "sensitive", "duplicate"),
        default="all",
    )
    args = parser.parse_args()
    try:
        return _run_selected_scenarios(args.scenario)
    except Exception as exc:
        print(f"Phase H demo stopped safely: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
