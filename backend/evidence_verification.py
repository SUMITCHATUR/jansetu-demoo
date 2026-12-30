"""Extension 04: field verification and anti-spoofing decision logic.

This module is intentionally free of database, auth, and network imports so it
can be unit-tested in isolation. It compares a "before" and an "after" evidence
item using only:

- exact content hashes and perceptual hashes (reuse/crop/modification signals),
- captured-at timestamps extracted from untrusted upload metadata,
- capture GPS coordinates extracted from untrusted upload metadata, and
- basic image clarity checks (resolution and near-uniform pixels).

Safety contract
---------------
- Outcomes are limited to ``PLAUSIBLE``, ``SUSPICIOUS``, ``UNCERTAIN`` and
  ``NEEDS_MORE_EVIDENCE``.
- Missing timestamps, missing location metadata, and unclear images produce
  ``NEEDS_MORE_EVIDENCE``. Missing metadata is never treated as proof of fraud.
- The engine never returns "genuine" or "fraudulent" and never changes
  grievance status. It only recommends whether human review is required.
- ``SUSPICIOUS`` and ``UNCERTAIN`` require human review. ``PLAUSIBLE`` is an
  advisory plausibility signal only; a human remains the final authority.
"""
from __future__ import annotations

import io
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from PIL import Image, UnidentifiedImageError

OUTCOME_PLAUSIBLE = "PLAUSIBLE"
OUTCOME_SUSPICIOUS = "SUSPICIOUS"
OUTCOME_UNCERTAIN = "UNCERTAIN"
OUTCOME_NEEDS_MORE_EVIDENCE = "NEEDS_MORE_EVIDENCE"
VALID_OUTCOMES = frozenset(
    {
        OUTCOME_PLAUSIBLE,
        OUTCOME_SUSPICIOUS,
        OUTCOME_UNCERTAIN,
        OUTCOME_NEEDS_MORE_EVIDENCE,
    }
)
HUMAN_REVIEW_OUTCOMES = frozenset({OUTCOME_SUSPICIOUS, OUTCOME_UNCERTAIN})

MIN_IMAGE_DIMENSION = 64
MIN_IMAGE_PIXELS = 64 * 64
MIN_LUMA_STDDEV = 4.0
REUSE_HAMMING_DISTANCE_MAX = 4
MODIFIED_HAMMING_DISTANCE_MAX = 14
LOCATION_MISMATCH_METERS = 300.0
EARTH_RADIUS_METERS = 6_371_000.0
MAX_PERCEPTUAL_HASH_BITS = 64
_RESAMPLING = getattr(Image, "Resampling", Image)


@dataclass(frozen=True)
class ImageAssessment:
    """Result of inspecting one evidence image file."""

    width: int | None
    height: int | None
    is_clear: bool
    perceptual_hash: int | None
    issue_codes: tuple[str, ...] = ()


@dataclass(frozen=True)
class EvidenceSignal:
    """Minimized evidence signals used by the verification decision."""

    evidence_id: str | None = None
    role: str = "general"
    sha256: str | None = None
    capture_metadata: Mapping[str, Any] | None = None
    image_available: bool = True
    width: int | None = None
    height: int | None = None
    is_clear: bool = False
    perceptual_hash: int | None = None
    analysis_issue_codes: Sequence[str] = ()


@dataclass(frozen=True)
class VerificationDecision:
    """Advisory verification result. Never a fraud/genuine determination."""

    outcome: str
    reasons: tuple[str, ...]
    human_review_required: bool
    signals: dict[str, Any]
    message: str


def compute_dhash(image: Image.Image) -> int:
    """Compute a 64-bit difference hash for an image.

    The image is normalized to grayscale, resized to 9x8, and each pixel is
    compared with its right-hand neighbor. This survives re-encoding and mild
    edits while remaining sensitive enough to spot copied or cropped evidence.
    """
    grayscale = image.convert("L").resize((9, 8), _RESAMPLING.LANCZOS)
    pixels = list(grayscale.getdata())
    value = 0
    for row in range(8):
        offset = row * 9
        for column in range(8):
            value = (value << 1) | (
                1 if pixels[offset + column] > pixels[offset + column + 1] else 0
            )
    return value


def hamming_distance(left: int, right: int) -> int:
    """Return the number of differing bits between two perceptual hashes."""
    return bin((left ^ right) & ((1 << MAX_PERCEPTUAL_HASH_BITS) - 1)).count("1")


def analyze_image_bytes(content: bytes | None) -> ImageAssessment:
    """Inspect image clarity and compute a perceptual hash.

    Unavailable, unreadable, tiny, or near-uniform images are reported as not
    clear so the decision layer can request more evidence instead of accusing
    the uploader of fraud.
    """
    if not content:
        return ImageAssessment(
            width=None,
            height=None,
            is_clear=False,
            perceptual_hash=None,
            issue_codes=("IMAGE_UNAVAILABLE",),
        )

    try:
        with Image.open(io.BytesIO(content)) as image:
            image.load()
            width, height = image.size
            issues: list[str] = []
            if (
                width < MIN_IMAGE_DIMENSION
                or height < MIN_IMAGE_DIMENSION
                or width * height < MIN_IMAGE_PIXELS
            ):
                issues.append("IMAGE_LOW_RESOLUTION")

            grayscale = image.convert("L")
            sample = grayscale.resize((64, 64), _RESAMPLING.BILINEAR)
            pixel_values = list(sample.getdata())
            mean = sum(pixel_values) / len(pixel_values)
            variance = sum((value - mean) ** 2 for value in pixel_values) / len(
                pixel_values
            )
            if math.sqrt(variance) < MIN_LUMA_STDDEV:
                issues.append("IMAGE_TOO_UNIFORM")

            perceptual_hash = compute_dhash(image)
            return ImageAssessment(
                width=width,
                height=height,
                is_clear=not issues,
                perceptual_hash=perceptual_hash,
                issue_codes=tuple(issues),
            )
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        return ImageAssessment(
            width=None,
            height=None,
            is_clear=False,
            perceptual_hash=None,
            issue_codes=("IMAGE_UNREADABLE",),
        )


def build_evidence_signal(
    *,
    evidence_id: str | None,
    role: str,
    sha256: str | None,
    capture_metadata: Mapping[str, Any] | None,
    image_bytes: bytes | None,
) -> EvidenceSignal:
    """Combine stored database fields with fresh image inspection."""
    assessment = analyze_image_bytes(image_bytes)
    return EvidenceSignal(
        evidence_id=evidence_id,
        role=role,
        sha256=sha256,
        capture_metadata=dict(capture_metadata or {}),
        image_available=image_bytes is not None,
        width=assessment.width,
        height=assessment.height,
        is_clear=assessment.is_clear,
        perceptual_hash=assessment.perceptual_hash,
        analysis_issue_codes=assessment.issue_codes,
    )


def _safe_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def parse_captured_at(metadata: Mapping[str, Any] | None) -> datetime | None:
    """Parse the validated captured_at metadata value as timezone-aware UTC."""
    if not isinstance(metadata, Mapping):
        return None
    raw = metadata.get("captured_at")
    if isinstance(raw, datetime):
        parsed = raw
    elif isinstance(raw, str):
        text = raw.strip()
        if not text or len(text) > 64:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def parse_capture_location(
    metadata: Mapping[str, Any] | None,
) -> tuple[float, float] | None:
    """Parse validated latitude/longitude metadata. Coordinates stay private."""
    if not isinstance(metadata, Mapping):
        return None
    latitude = _safe_float(metadata.get("latitude"))
    longitude = _safe_float(metadata.get("longitude"))
    if latitude is None or longitude is None:
        return None
    if not (-90.0 <= latitude <= 90.0 and -180.0 <= longitude <= 180.0):
        return None
    return latitude, longitude


def haversine_distance_meters(
    origin: tuple[float, float], destination: tuple[float, float]
) -> float:
    """Great-circle distance between two latitude/longitude pairs in meters."""
    lat1, lon1 = map(math.radians, origin)
    lat2, lon2 = map(math.radians, destination)
    delta_lat = lat2 - lat1
    delta_lon = lon2 - lon1
    value = (
        math.sin(delta_lat / 2.0) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(delta_lon / 2.0) ** 2
    )
    return 2.0 * EARTH_RADIUS_METERS * math.asin(min(1.0, math.sqrt(value)))


def _dedupe(codes: Sequence[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(code for code in codes if code))


def verification_message(outcome: str) -> str:
    """Return a non-accusatory advisory message for a verification outcome."""
    if outcome == OUTCOME_PLAUSIBLE:
        return (
            "Before/after evidence is consistent with a repair and metadata checks "
            "passed. This is an advisory plausibility signal only, not a finding "
            "that the repair is genuine. Human review remains final."
        )
    if outcome == OUTCOME_SUSPICIOUS:
        return (
            "Evidence requires human review because reuse, timestamp ordering, or "
            "location checks raised concerns. No fraud determination has been made; "
            "an authorized human must review before any resolution."
        )
    if outcome == OUTCOME_UNCERTAIN:
        return (
            "Evidence similarity or metadata requires human judgment. No genuine or "
            "fraudulent determination has been made; human review remains final."
        )
    return (
        "Required photos, timestamps, location metadata, or image clarity are "
        "missing. This is not an accusation of fraud; upload clearer photos with "
        "metadata and run field verification again."
    )


def evaluate_field_verification(
    before: EvidenceSignal | None,
    after: EvidenceSignal | None,
    *,
    reused_from_other_record: bool = False,
) -> VerificationDecision:
    """Evaluate before/after evidence and return one of the four E04 outcomes.

    ``reused_from_other_record`` is supplied by the persistence layer when an
    exact content hash matches a different stored evidence row. It never
    exposes the other complaint's identity.
    """
    suspicious: list[str] = []
    uncertain: list[str] = []
    needs_more: list[str] = []

    if before is None:
        needs_more.append("BEFORE_EVIDENCE_MISSING")
    if after is None:
        needs_more.append("AFTER_EVIDENCE_MISSING")

    before_timestamp = parse_captured_at(before.capture_metadata) if before else None
    after_timestamp = parse_captured_at(after.capture_metadata) if after else None
    before_location = parse_capture_location(before.capture_metadata) if before else None
    after_location = parse_capture_location(after.capture_metadata) if after else None

    if before is not None:
        if not before.is_clear:
            needs_more.append("BEFORE_IMAGE_UNCLEAR")
        if before_timestamp is None:
            needs_more.append("BEFORE_TIMESTAMP_MISSING")
        if before_location is None:
            needs_more.append("BEFORE_LOCATION_MISSING")
    if after is not None:
        if not after.is_clear:
            needs_more.append("AFTER_IMAGE_UNCLEAR")
        if after_timestamp is None:
            needs_more.append("AFTER_TIMESTAMP_MISSING")
        if after_location is None:
            needs_more.append("AFTER_LOCATION_MISSING")

    image_similarity = "UNAVAILABLE"
    timestamp_order = "NOT_COMPARABLE"
    location_match = "NOT_COMPARABLE"

    if before is not None and after is not None:
        same_hash = bool(
            before.sha256 and after.sha256 and before.sha256 == after.sha256
        )
        distance: int | None = None
        if before.perceptual_hash is not None and after.perceptual_hash is not None:
            distance = hamming_distance(before.perceptual_hash, after.perceptual_hash)

        if reused_from_other_record:
            suspicious.append("REUSED_EVIDENCE_FROM_OTHER_RECORD")

        if same_hash or (
            distance is not None and distance <= REUSE_HAMMING_DISTANCE_MAX
        ):
            suspicious.append("REUSED_OR_COPIED_IMAGE")
            image_similarity = "REUSED_OR_COPIED"
        elif distance is not None and distance <= MODIFIED_HAMMING_DISTANCE_MAX:
            uncertain.append("CROPPED_OR_MODIFIED_IMAGE_SUSPECTED")
            image_similarity = "CROPPED_OR_MODIFIED_SUSPECTED"
        elif distance is not None:
            image_similarity = "DISTINCT"

        if before_timestamp is not None and after_timestamp is not None:
            if after_timestamp < before_timestamp:
                suspicious.append("TIMESTAMP_ORDER_INVALID")
                timestamp_order = "INVALID"
            else:
                timestamp_order = "VALID"

        if before_location is not None and after_location is not None:
            distance_meters = haversine_distance_meters(
                before_location, after_location
            )
            if distance_meters > LOCATION_MISMATCH_METERS:
                suspicious.append("LOCATION_MISMATCH")
                location_match = "MISMATCH"
            else:
                location_match = "MATCH"

    reasons = _dedupe(suspicious + uncertain + needs_more)
    if suspicious:
        outcome = OUTCOME_SUSPICIOUS
    elif uncertain:
        outcome = OUTCOME_UNCERTAIN
    elif needs_more:
        outcome = OUTCOME_NEEDS_MORE_EVIDENCE
    else:
        outcome = OUTCOME_PLAUSIBLE

    signals = {
        "before_present": before is not None,
        "after_present": after is not None,
        "before_image_clear": before.is_clear if before is not None else None,
        "after_image_clear": after.is_clear if after is not None else None,
        "before_timestamp_present": before_timestamp is not None if before else None,
        "after_timestamp_present": after_timestamp is not None if after else None,
        "before_location_present": before_location is not None if before else None,
        "after_location_present": after_location is not None if after else None,
        "image_similarity": image_similarity,
        "timestamp_order": timestamp_order,
        "location_match": location_match,
        "reused_from_other_record": bool(reused_from_other_record),
    }
    return VerificationDecision(
        outcome=outcome,
        reasons=reasons,
        human_review_required=outcome in HUMAN_REVIEW_OUTCOMES,
        signals=signals,
        message=verification_message(outcome),
    )


def resolution_blockers_for_outcome(
    outcome: str | None, requires_human_review: bool
) -> list[str]:
    """Return E04 resolution blockers for the latest verification outcome.

    - SUSPICIOUS / UNCERTAIN remain blocked while the grievance's human-review
      flag is pending. The existing admin-only complete-review workflow clears
      that flag, after which a human may decide resolution.
    - NEEDS_MORE_EVIDENCE blocks resolution until a new verification is run
      after collecting clearer/complete evidence.
    - PLAUSIBLE and absence of assessments do not block resolution.
    """
    if outcome == OUTCOME_NEEDS_MORE_EVIDENCE:
        return ["EVIDENCE_VERIFICATION_NEEDS_MORE_EVIDENCE"]
    if outcome in HUMAN_REVIEW_OUTCOMES and requires_human_review:
        return ["EVIDENCE_VERIFICATION_HUMAN_REVIEW_PENDING"]
    return []


def build_human_review_reason(decision: VerificationDecision) -> str:
    """Build an auditable, non-accusatory review reason for the grievance."""
    reason_codes = ", ".join(decision.reasons) or "NONE"
    return (
        f"E04 evidence verification outcome {decision.outcome}: human review is "
        "required before resolution. "
        f"Reason codes: {reason_codes}. No fraud determination has been made."
    )


def apply_human_review_requirement(grievance: Any, decision: VerificationDecision) -> bool:
    """Raise a grievance-like object's human-review flag when E04 requires it.

    Only sets ``requires_human_review`` and appends a review reason. Never
    clears an existing flag, never removes an existing reason, and never changes
    grievance status. Returns True when the flag transitioned to pending.
    """
    if not decision.human_review_required:
        return False

    was_flagged = bool(getattr(grievance, "requires_human_review", False))
    grievance.requires_human_review = True
    reason = build_human_review_reason(decision)
    existing = (getattr(grievance, "review_reason", None) or "").strip()
    if existing:
        if "E04 evidence verification outcome" not in existing:
            grievance.review_reason = f"{existing} | {reason}"
    else:
        grievance.review_reason = reason
    return not was_flagged
