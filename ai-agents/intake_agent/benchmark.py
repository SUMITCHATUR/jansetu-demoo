"""Controlled benchmark for Dragon Breath Gemini Intake Agent.

Compares:
  1. gemini-3.8-flash with response_schema
  2. gemini-3.8-flash with JSON MIME mode (without response_schema) + Pydantic validation
  3. gemini-3.8-flash with generate_content_stream (response_schema & JSON MIME, measuring TTFT)
  4. Optional fallback candidates: gemini-3.5-flash-lite and gemini-4-hydrogen

Run from repo root:
  .venv\\Scripts\\python.exe ai-agents\\intake_agent\\benchmark.py
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time

_AI_AGENTS_DIR = Path(__file__).resolve().parents[1]
if str(_AI_AGENTS_DIR) not in sys.path:
    sys.path.insert(0, str(_AI_AGENTS_DIR))

from intake_agent.gemini_client import (  # noqa: E402
    GeminiIntakeClient,
    IntakeAgentError,
)


SYNTHETIC_CASES = [
    ("EN_missing_loc", "Latest Citizen Message: Water has not been supplied for 3 days."),
    ("HI_complete", "Latest Citizen Message: Mere area Ward 7 mein 4 din se paani nahi aa raha."),
    ("MR_complete", "Latest Citizen Message: प्रभाग ५ मध्ये गेल्या ३ दिवसांपासून पथदिवे बंद आहेत."),
]


def _run_one(model: str, streaming: bool, use_schema: bool, label: str, case_name: str, prompt: str) -> dict:
    client = GeminiIntakeClient(
        model=model,
        timeout_seconds=20,
        max_attempts=1,
        use_streaming=streaming,
        use_response_schema=use_schema,
    )
    t0 = time.perf_counter()
    utc_ts = datetime.now(timezone.utc).isoformat()
    try:
        extraction, metrics = client.extract_with_metrics(
            prompt,
            streaming=streaming,
            use_response_schema=use_schema,
        )
        return {
            "utc": utc_ts,
            "config": label,
            "model": model,
            "case": case_name,
            "ok": True,
            "ttft_ms": metrics.ttft_ms,
            "total_ms": metrics.total_ms,
            "response_id": metrics.response_id,
            "usage_metadata": metrics.usage_metadata,
            "server_timing": metrics.server_timing,
            "detected_language": extraction.detected_language,
            "location": extraction.location,
        }
    except IntakeAgentError as exc:
        return {
            "utc": utc_ts,
            "config": label,
            "model": model,
            "case": case_name,
            "ok": False,
            "ttft_ms": None,
            "total_ms": round((time.perf_counter() - t0) * 1000, 2),
            "error_type": type(exc).__name__,
            "error": str(exc),
        }


def run_benchmark() -> list[dict]:
    matrix = [
        ("gemini-3.8-flash", False, True, "3.8_response_schema"),
        ("gemini-3.8-flash", False, False, "3.8_json_mime_no_schema"),
        ("gemini-3.8-flash", True, True, "3.8_stream_response_schema"),
        ("gemini-3.8-flash", True, False, "3.8_stream_json_mime"),
        ("gemini-3.5-flash-lite", False, True, "3.5_lite_response_schema"),
        ("gemini-3.5-flash-lite", True, False, "3.5_lite_stream_json_mime"),
        ("gemini-4-hydrogen", False, True, "4_hydrogen_response_schema"),
        ("gemini-4-hydrogen", True, False, "4_hydrogen_stream_json_mime"),
    ]

    tasks = [
        (model, streaming, use_schema, label, case_name, prompt)
        for model, streaming, use_schema, label in matrix
        for case_name, prompt in SYNTHETIC_CASES
    ]

    results = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(_run_one, *t) for t in tasks]
        for fut in as_completed(futures):
            results.append(fut.result())

    results.sort(key=lambda r: (r["config"], r["case"]))
    print(json.dumps(results, indent=2, ensure_ascii=False))
    return results


if __name__ == "__main__":
    run_benchmark()
