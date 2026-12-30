"""Per-process in-memory rate limiting for public endpoints (Extension 02).

Design notes
------------
* Limits are keyed by ``(bucket, client_ip)`` and enforced with a sliding
  window. State lives in process memory only.
* IMPORTANT: this is a per-process, per-worker limiter. It is appropriate for
  the local demo deployment and as a first-line abuse guard, but it is NOT a
  production distributed rate limiter — multiple workers/replicas would each
  enforce their own counters, and counters reset on restart.
* All limits are configurable via environment variables and can be disabled
  entirely with ``JANSETU_RATE_LIMIT_ENABLED=false``.
* Exceeding a limit returns HTTP 429 with a ``Retry-After`` header and a safe,
  generic detail message (no internal state is disclosed).
"""

from __future__ import annotations

import math
import os
import threading
import time
from collections import defaultdict, deque
from typing import Callable

from fastapi import Depends, HTTPException, Request


# bucket -> default max requests per window
_BUCKET_DEFAULTS: dict[str, int] = {
    "ai_intake": 30,          # POST /ai/intake (paid LLM calls)
    "grievance_confirm": 20,  # POST /grievances/confirm
    "grievance_create": 20,   # POST /grievances
    "tracking": 60,           # GET /track/{grievance_id}
    "grievance_reopen": 20,   # POST /grievances/{id}/reopen
}

_DEFAULT_WINDOW_SECONDS = 60.0


def _env_flag(name: str, default: bool = True) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name, "") or default))
    except (TypeError, ValueError):
        return default


def rate_limit_enabled() -> bool:
    return _env_flag("JANSETU_RATE_LIMIT_ENABLED", default=True)


def _window_seconds() -> float:
    return float(_env_int("JANSETU_RATE_LIMIT_WINDOW_SECONDS", int(_DEFAULT_WINDOW_SECONDS)))


def _bucket_max(bucket: str) -> int:
    env_name = f"JANSETU_RL_{bucket.upper()}_PER_MINUTE"
    return _env_int(env_name, _BUCKET_DEFAULTS.get(bucket, 30))


class RateLimiter:
    """Sliding-window per-key rate limiter (in-memory, per-process)."""

    def __init__(self, max_requests: int, window_seconds: float) -> None:
        self.max_requests = max(1, int(max_requests))
        self.window_seconds = max(1.0, float(window_seconds))
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str, *, now: float | None = None) -> tuple[bool, float]:
        """Return (allowed, retry_after_seconds)."""
        current = time.monotonic() if now is None else now
        cutoff = current - self.window_seconds
        with self._lock:
            hits = self._hits[key]
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) >= self.max_requests:
                retry_after = max(1.0, self.window_seconds - (current - hits[0]))
                return False, retry_after
            hits.append(current)
            return True, 0.0


_limiters: dict[str, RateLimiter] = {}
_limiters_lock = threading.Lock()


def get_rate_limiter(bucket: str) -> RateLimiter:
    """Return (creating if needed) the shared limiter for a bucket."""
    with _limiters_lock:
        limiter = _limiters.get(bucket)
        if limiter is None:
            limiter = RateLimiter(_bucket_max(bucket), _window_seconds())
            _limiters[bucket] = limiter
        return limiter


def reset_rate_limiters() -> None:
    """Clear all limiter state. Intended for tests only."""
    with _limiters_lock:
        _limiters.clear()


def _client_key(request: Request, bucket: str) -> str:
    host = request.client.host if request.client else "unknown"
    return f"{bucket}:{host}"


def rate_limit_dependency(bucket: str) -> Callable[..., None]:
    """FastAPI dependency enforcing the configured limit for ``bucket``.

    Raises HTTP 429 with a safe message and Retry-After when exceeded.
    """

    def _dependency(request: Request) -> None:
        if not rate_limit_enabled():
            return
        limiter = get_rate_limiter(bucket)
        allowed, retry_after = limiter.allow(_client_key(request, bucket))
        if not allowed:
            raise HTTPException(
                status_code=429,
                detail="Too many requests. Please wait and try again.",
                headers={"Retry-After": str(max(1, math.ceil(retry_after)))},
            )

    return _dependency
