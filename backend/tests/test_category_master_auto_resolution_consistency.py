"""Regression: canonical Category Master auto_resolution_allowed consistency.

The approved organizer CSV is the canonical seed source. Both ingestion paths
(policy importer and organizer pack parser) must agree on which categories may
auto-resolve, and protected (sensitive / identity-hiding) categories must never
allow auto-resolution.
"""
import sys
from pathlib import Path

import pytest

_BACKEND_DIR = Path(__file__).resolve().parents[1]
_AI_AGENTS_DIR = _BACKEND_DIR.parent / "ai-agents"
_REPO_ROOT = _BACKEND_DIR.parent
for _path in (str(_BACKEND_DIR), str(_AI_AGENTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from case_memory_agent.organizer_dataset import (  # noqa: E402
    load_approved_organizer_pack,
)
from policy_agent.importer import parse_and_validate_dataset  # noqa: E402

CATEGORY_CSV = (
    _REPO_ROOT / "datasets" / "organizer_pack" / "grievance_category_master.csv"
)

# Same field mapping stored on the active CategoryMasterDataset (id=1).
FIELD_MAPPING = {
    "category": "category",
    "sla_days": "sla_days",
    "sensitive": "sensitive",
    "department": "responsible_department",
    "category_id": "category_id",
    "subcategory": "subcategory",
    "department_id": "responsible_department_id",
    "default_officer": "default_assignee",
    "auto_resolution_allowed": "auto_resolution_allowed",
    "identity_hiding_required": "identity_hiding",
}

PROTECTED_CATEGORY_IDS = {"C010", "C017", "C018", "C026", "C030"}
EXPECTED_CATEGORY_COUNT = 30
EXPECTED_ALLOWED_COUNT = 25


def _importer_records():
    raw = CATEGORY_CSV.read_text(encoding="utf-8-sig")
    records, report = parse_and_validate_dataset(raw, "csv", FIELD_MAPPING)
    assert report.valid and report.error_count == 0
    return records


def _organizer_categories():
    return load_approved_organizer_pack(opt_in=True).categories


def test_importer_parses_canonical_auto_resolution_flags():
    records = _importer_records()
    assert len(records) == EXPECTED_CATEGORY_COUNT
    allowed = {r.category_id for r in records if r.auto_resolution_allowed}
    assert len(allowed) == EXPECTED_ALLOWED_COUNT
    for record in records:
        if record.category_id in PROTECTED_CATEGORY_IDS:
            assert record.auto_resolution_allowed is False
        else:
            assert record.auto_resolution_allowed is True


def test_organizer_pack_auto_resolution_flags_match_importer():
    importer_flags = {
        r.category_id: r.auto_resolution_allowed for r in _importer_records()
    }
    pack_flags = {
        c.category_id: c.auto_resolution_allowed for c in _organizer_categories()
    }
    assert pack_flags == importer_flags
    assert sum(pack_flags.values()) == EXPECTED_ALLOWED_COUNT


def test_no_protected_category_allows_auto_resolution_anywhere():
    for record in _importer_records():
        if record.sensitive or record.identity_hiding_required:
            assert record.auto_resolution_allowed is False, record.category_id
    for category in _organizer_categories():
        if category.sensitive or category.identity_hiding:
            assert category.auto_resolution_allowed is False, category.category_id
            assert category.category_id in PROTECTED_CATEGORY_IDS
