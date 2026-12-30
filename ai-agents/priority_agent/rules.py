from dataclasses import dataclass
from typing import Any


RUBRIC_NOTICE = (
    "Proposed demo rubric; advisory only. Factor values are citizen-reported and not "
    "independently verified. This is not official government policy; human review remains available."
)

_FACTOR_LEVELS: dict[str, dict[int, tuple[str, str]]] = {
    "severity": {
        1: (
            "Low",
            "Citizen-reported: inconvenience only, with no material harm reported.",
        ),
        2: (
            "Moderate",
            "Citizen-reported: material interruption to an essential service.",
        ),
        3: (
            "High",
            "Citizen-reported: serious health, safety, or essential-service impact.",
        ),
        4: (
            "Critical",
            "Citizen-reported: immediate serious safety risk or extensive service failure.",
        ),
    },
    "urgency": {
        1: ("Low", "Citizen-reported: no immediate time risk."),
        2: ("Moderate", "Citizen-reported: ongoing issue without imminent harm."),
        3: ("High", "Citizen-reported: time-sensitive risk."),
        4: ("Immediate", "Citizen-reported: immediate danger."),
    },
    "affected_population": {
        1: (
            "Individual or household",
            "Citizen explicitly reports one person or household affected.",
        ),
        2: (
            "Multiple households or shared facility",
            "Citizen explicitly reports multiple households or a shared facility affected.",
        ),
        3: (
            "Neighborhood or ward",
            "Citizen explicitly reports a neighborhood or ward affected.",
        ),
        4: (
            "Multiple wards or district",
            "Citizen explicitly reports multiple wards or the district affected.",
        ),
    },
}

@dataclass(frozen=True)
class PriorityRubricConfig:
    rubric_name: str
    version: str
    bands: tuple[tuple[int, str], ...]

    def __post_init__(self) -> None:
        thresholds = [threshold for threshold, _ in self.bands]
        if (
            not thresholds
            or thresholds != sorted(set(thresholds))
            or thresholds[0] < 3
            or thresholds[-1] != 12
            or any(band not in {"ROUTINE", "ELEVATED", "HIGH", "CRITICAL"} for _, band in self.bands)
        ):
            raise ValueError("Priority bands must ascend from score 3 and end at score 12.")


DEFAULT_PRIORITY_RUBRIC = PriorityRubricConfig(
    rubric_name="JanSetu Proposed Demo Rubric",
    version="PROPOSED_DEMO_V1",
    bands=(
        (5, "ROUTINE"),
        (8, "ELEVATED"),
        (10, "HIGH"),
        (12, "CRITICAL"),
    ),
)


def _validate_factor(name: str, value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value not in _FACTOR_LEVELS[name]:
        raise ValueError(f"{name} must be an integer from 1 to 4, or None.")
    return value


def _factor_assessment(name: str, value: int | None) -> dict[str, Any]:
    if value is None:
        return {
            "value": None,
            "label": "UNKNOWN",
            "reason": "No explicit citizen-reported input was supplied; this factor remains unknown.",
            "source": "NOT_PROVIDED",
        }

    label, reason = _FACTOR_LEVELS[name][value]
    return {
        "value": value,
        "label": label,
        "reason": f"{reason} This report is not independently verified.",
        "source": "CITIZEN_REPORTED",
    }


def assess_priority(
    *,
    reported_severity: int | None,
    reported_urgency: int | None,
    reported_affected_population: int | None,
    rubric: PriorityRubricConfig = DEFAULT_PRIORITY_RUBRIC,
) -> dict[str, Any]:
    """Assess priority only from explicit reported factors; never infer or use submission volume."""
    severity = _validate_factor("severity", reported_severity)
    urgency = _validate_factor("urgency", reported_urgency)
    affected_population = _validate_factor(
        "affected_population", reported_affected_population
    )
    factors = {
        "severity": _factor_assessment("severity", severity),
        "urgency": _factor_assessment("urgency", urgency),
        "affected_population": _factor_assessment(
            "affected_population", affected_population
        ),
    }

    values = (severity, urgency, affected_population)
    total_score = sum(values) if all(value is not None for value in values) else None
    priority_band = None
    if total_score is not None:
        priority_band = next(
            band for upper_bound, band in rubric.bands if total_score <= upper_bound
        )

    band_ranges = []
    lower_bound = 3
    for upper_bound, band in rubric.bands:
        band_ranges.append(f"{lower_bound}-{upper_bound} {band}")
        lower_bound = upper_bound + 1

    return {
        "rubric_name": rubric.rubric_name,
        "rubric_version": rubric.version,
        "assessment_status": "COMPLETE" if total_score is not None else "INCOMPLETE",
        "total_score": total_score,
        "priority_band": priority_band,
        "calculation_method": (
            "Equal-weight sum: severity + urgency + affected population (score 3-12). "
            f"Demo bands: {'; '.join(band_ranges)}."
        ),
        "advisory_only": True,
        "notice": RUBRIC_NOTICE,
        **factors,
    }
