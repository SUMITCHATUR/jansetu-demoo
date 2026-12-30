from __future__ import annotations

import os
from typing import MutableMapping


LOCAL_TEST_MODE = "LOCAL_TEST_MODE"
JUDGING_MODE = "JUDGING_MODE"

JUDGING_DB_NAME = "jansetu_judging"
JUDGING_CHROMA_DIR = "./chroma_data_judging"
JUDGING_CHROMA_COLLECTION = "historical_grievances_evaluation"
JUDGING_DISTRICT_ID = "EVAL-DISTRICT-NANDED"


def execution_mode(environ: MutableMapping[str, str] | None = None) -> str:
    source = os.environ if environ is None else environ
    mode = source.get("JANSETU_EXECUTION_MODE", "").strip().upper()
    if mode == JUDGING_MODE:
        return JUDGING_MODE
    if mode in {"", LOCAL_TEST_MODE}:
        return LOCAL_TEST_MODE
    raise RuntimeError("JANSETU_EXECUTION_MODE must be LOCAL_TEST_MODE or JUDGING_MODE.")


def is_judging_mode(environ: MutableMapping[str, str] | None = None) -> bool:
    return execution_mode(environ) == JUDGING_MODE


def validate_judging_target(
    *,
    configured_database: str | None,
    engine_database: str | None,
    chroma_persist_dir: str | None,
    chroma_collection_name: str | None,
) -> None:
    if configured_database != JUDGING_DB_NAME:
        raise RuntimeError("Judging mode requires DB_NAME=jansetu_judging.")
    if engine_database != JUDGING_DB_NAME:
        raise RuntimeError("Judging mode requires the SQLAlchemy engine to target jansetu_judging.")
    if (chroma_persist_dir or "").strip() != JUDGING_CHROMA_DIR:
        raise RuntimeError(
            "Judging mode requires CHROMA_PERSIST_DIR=./chroma_data_judging."
        )
    if chroma_collection_name != JUDGING_CHROMA_COLLECTION:
        raise RuntimeError(
            "Judging mode requires CHROMA_COLLECTION_NAME=historical_grievances_evaluation."
        )


def require_evaluation_policy_metadata(source: str | None, version: str | None) -> None:
    if is_judging_mode():
        if not (source or "").strip():
            raise RuntimeError(
                "Judging policy import requires an organizer-approved dataset source."
            )
        if not (version or "").strip():
            raise RuntimeError(
                "Judging policy import requires an approved dataset version."
            )
