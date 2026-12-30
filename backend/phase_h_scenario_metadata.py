from __future__ import annotations

import os
from typing import Any

from fastapi import HTTPException, Request


PHASE_H_SCENARIO_KEYS = frozenset(
    {
        "phase-h-routine-potholes",
        "phase-h-routine-potholes-v2",
        "phase-h-routine-potholes-v3",
        "phase-h-sensitive-hazard",
        "phase-h-duplicate-waste-a",
        "phase-h-duplicate-waste-b",
        "phase-h-duplicate-waste-a-v2",
        "phase-h-duplicate-waste-b-v2",
        "phase-h-duplicate-water-ward4-a-v1",
        "phase-h-duplicate-water-ward4-b-v1",
        "phase-h-duplicate-water-ward9-control-v1",
    }
)


def trusted_demo_scenario_key(request: Request) -> str | None:
    """Read scenario metadata set by trusted in-process demo code, never request data."""
    state: Any = request.scope.get("state")
    key = state.get("_phase_h_demo_scenario_key") if isinstance(state, dict) else None
    if key is None:
        return None

    demo_mode = os.getenv("JANSETU_DEMO_MODE", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }
    if not demo_mode or os.getenv("DB_NAME") != "jansetu_demo":
        raise HTTPException(
            status_code=403,
            detail="Synthetic scenario registration is available only in the isolated demo database.",
        )
    if not isinstance(key, str) or key not in PHASE_H_SCENARIO_KEYS:
        raise HTTPException(status_code=400, detail="Unknown synthetic demo scenario.")
    return key
