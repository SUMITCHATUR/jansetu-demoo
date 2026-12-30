"""Extension 04: isolated field verification and anti-spoofing unit tests.

No database, network, FastAPI app, or filesystem writes are used here. These
tests exercise the pure decision logic so they cannot touch PostgreSQL or any
live service. Run them only when test execution is explicitly permitted.
"""
from dataclasses import replace
from io import BytesIO
from pathlib import Path
import sys
from types import SimpleNamespace

from PIL import Image

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

import evidence_verification as ev  # noqa: E402


SAME_LOCATION = {"latitude": 28.6139, "longitude": 77.2090}
DIFFERENT_LOCATION = {"latitude": 28.7041, "longitude": 77.1025}


def _meta(captured_at: str | None, location: dict | None = None) -> dict:
    metadata = dict(location or SAME_LOCATION)
    if captured_at is not None:
        metadata["captured_at"] = captured_at
    return metadata


def _signal(
    *,
    evidence_id: str,
    role: str,
    sha256: str,
    metadata: dict,
    perceptual_hash: int,
    is_clear: bool = True,
):
    return ev.EvidenceSignal(
        evidence_id=evidence_id,
        role=role,
        sha256=sha256,
        capture_metadata=metadata,
        image_available=True,
        width=128,
        height=128,
        is_clear=is_clear,
        perceptual_hash=perceptual_hash,
    )


def _pair(*, before_hash=0, after_hash=(1 << 64) - 1, before_meta=None, after_meta=None):
    return (
        _signal(
            evidence_id="before-1",
            role="before",
            sha256="a" * 64,
            metadata=before_meta
            if before_meta is not None
            else _meta("2026-01-10T09:00:00+00:00"),
            perceptual_hash=before_hash,
        ),
        _signal(
            evidence_id="after-1",
            role="after",
            sha256="b" * 64,
            metadata=after_meta
            if after_meta is not None
            else _meta("2026-01-10T10:30:00+00:00"),
            perceptual_hash=after_hash,
        ),
    )


def test_valid_before_and_after_evidence_is_plausible_advisory_only():
    before, after = _pair()
    decision = ev.evaluate_field_verification(before, after)

    assert decision.outcome == "PLAUSIBLE"
    assert decision.reasons == ()
    assert decision.human_review_required is False
    assert decision.signals["image_similarity"] == "DISTINCT"
    assert decision.signals["timestamp_order"] == "VALID"
    assert decision.signals["location_match"] == "MATCH"
    assert "not a finding that the repair is genuine" in decision.message


def test_reused_or_copied_image_triggers_suspicious_and_human_review():
    before, after = _pair(before_hash=12345, after_hash=12345)
    # Identical perceptual hash is enough even if the stored byte hashes differ.
    decision = ev.evaluate_field_verification(before, after)

    assert decision.outcome == "SUSPICIOUS"
    assert "REUSED_OR_COPIED_IMAGE" in decision.reasons
    assert decision.human_review_required is True
    assert "No fraud determination" in decision.message


def test_reused_image_from_another_evidence_record_is_suspicious():
    before, after = _pair()
    decision = ev.evaluate_field_verification(
        before,
        after,
        reused_from_other_record=True,
    )

    assert decision.outcome == "SUSPICIOUS"
    assert "REUSED_EVIDENCE_FROM_OTHER_RECORD" in decision.reasons
    assert decision.human_review_required is True


def test_cropped_or_modified_image_is_uncertain_not_fraud():
    before, after = _pair(before_hash=0, after_hash=(1 << 6) - 1)
    decision = ev.evaluate_field_verification(before, after)

    assert decision.outcome == "UNCERTAIN"
    assert "CROPPED_OR_MODIFIED_IMAGE_SUSPECTED" in decision.reasons
    assert decision.human_review_required is True
    assert "No genuine or fraudulent determination" in decision.message


def test_location_mismatch_is_suspicious_and_requires_human_review():
    before, after = _pair(
        before_meta=_meta("2026-01-10T09:00:00+00:00", SAME_LOCATION),
        after_meta=_meta("2026-01-10T10:30:00+00:00", DIFFERENT_LOCATION),
    )
    decision = ev.evaluate_field_verification(before, after)

    assert decision.outcome == "SUSPICIOUS"
    assert "LOCATION_MISMATCH" in decision.reasons
    assert decision.signals["location_match"] == "MISMATCH"
    assert decision.human_review_required is True


def test_missing_timestamp_requests_more_evidence_not_fraud():
    before, after = _pair(
        before_meta=_meta("2026-01-10T09:00:00+00:00"),
        after_meta=_meta(None),
    )
    decision = ev.evaluate_field_verification(before, after)

    assert decision.outcome == "NEEDS_MORE_EVIDENCE"
    assert "AFTER_TIMESTAMP_MISSING" in decision.reasons
    assert "REUSED_OR_COPIED_IMAGE" not in decision.reasons
    assert decision.human_review_required is False
    assert "not an accusation of fraud" in decision.message


def test_unclear_image_requests_more_evidence():
    before, after = _pair()
    before = replace(
        before,
        is_clear=False,
        analysis_issue_codes=("IMAGE_TOO_UNIFORM",),
    )
    decision = ev.evaluate_field_verification(before, after)

    assert decision.outcome == "NEEDS_MORE_EVIDENCE"
    assert "BEFORE_IMAGE_UNCLEAR" in decision.reasons
    assert decision.human_review_required is False


def test_missing_before_and_after_evidence_requests_more_evidence():
    decision = ev.evaluate_field_verification(None, None)

    assert decision.outcome == "NEEDS_MORE_EVIDENCE"
    assert "BEFORE_EVIDENCE_MISSING" in decision.reasons
    assert "AFTER_EVIDENCE_MISSING" in decision.reasons
    assert decision.human_review_required is False


def test_suspicious_decision_raises_human_review_without_changing_status():
    before, after = _pair(before_hash=999, after_hash=999)
    decision = ev.evaluate_field_verification(before, after)
    grievance = SimpleNamespace(
        requires_human_review=False,
        review_reason=None,
        status="In Progress",
    )

    flag_raised = ev.apply_human_review_requirement(grievance, decision)

    assert flag_raised is True
    assert grievance.requires_human_review is True
    assert grievance.status == "In Progress"
    assert "E04 evidence verification outcome SUSPICIOUS" in grievance.review_reason
    assert "No fraud determination" in grievance.review_reason


def test_human_review_requirement_preserves_existing_reason_and_never_clears():
    existing = SimpleNamespace(
        requires_human_review=True,
        review_reason="Citizen-reported sensitive case",
        status="Under Review",
    )
    decision = ev.evaluate_field_verification(*_pair())
    assert decision.outcome == "PLAUSIBLE"

    raised = ev.apply_human_review_requirement(existing, decision)
    assert raised is False
    assert existing.requires_human_review is True
    assert existing.review_reason == "Citizen-reported sensitive case"
    assert existing.status == "Under Review"

    suspicious = ev.VerificationDecision(
        outcome="SUSPICIOUS",
        reasons=("REUSED_OR_COPIED_IMAGE",),
        human_review_required=True,
        signals={},
        message="requires review",
    )
    ev.apply_human_review_requirement(existing, suspicious)
    assert existing.review_reason.startswith("Citizen-reported sensitive case | ")
    assert "E04 evidence verification outcome SUSPICIOUS" in existing.review_reason


def test_resolution_safeguard_blocks_pending_review_and_missing_evidence():
    assert ev.resolution_blockers_for_outcome("SUSPICIOUS", True) == [
        "EVIDENCE_VERIFICATION_HUMAN_REVIEW_PENDING"
    ]
    assert ev.resolution_blockers_for_outcome("UNCERTAIN", True) == [
        "EVIDENCE_VERIFICATION_HUMAN_REVIEW_PENDING"
    ]
    # After an authorized human completes review, the flag is cleared and a
    # human may decide resolution (the determination remains human-owned).
    assert ev.resolution_blockers_for_outcome("SUSPICIOUS", False) == []
    assert ev.resolution_blockers_for_outcome("UNCERTAIN", False) == []
    assert ev.resolution_blockers_for_outcome("NEEDS_MORE_EVIDENCE", False) == [
        "EVIDENCE_VERIFICATION_NEEDS_MORE_EVIDENCE"
    ]
    assert ev.resolution_blockers_for_outcome("PLAUSIBLE", False) == []
    assert ev.resolution_blockers_for_outcome(None, False) == []


def test_image_analysis_flags_solid_or_tiny_images_and_accepts_clear_pattern():
    solid = BytesIO()
    Image.new("RGB", (8, 8), color=(120, 120, 120)).save(solid, format="PNG")
    solid_assessment = ev.analyze_image_bytes(solid.getvalue())
    assert solid_assessment.is_clear is False
    assert solid_assessment.perceptual_hash is not None
    assert "IMAGE_LOW_RESOLUTION" in solid_assessment.issue_codes
    assert "IMAGE_TOO_UNIFORM" in solid_assessment.issue_codes

    clear = Image.new("RGB", (160, 120))
    pixels = clear.load()
    for x in range(clear.width):
        for y in range(clear.height):
            pixels[x, y] = ((x * 7) % 256, (y * 11) % 256, ((x + y) * 5) % 256)
    clear_buffer = BytesIO()
    clear.save(clear_buffer, format="PNG")
    clear_assessment = ev.analyze_image_bytes(clear_buffer.getvalue())
    assert clear_assessment.is_clear is True
    assert clear_assessment.issue_codes == ()

    unavailable = ev.analyze_image_bytes(None)
    assert unavailable.is_clear is False
    assert "IMAGE_UNAVAILABLE" in unavailable.issue_codes
