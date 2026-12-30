from __future__ import annotations

import asyncio
import logging
import os

from sqlalchemy import text

import models
from database import SessionLocal, engine
from environment import is_backend_loopback, is_demo_mode, is_loopback_host
from execution_modes import LOCAL_TEST_MODE
from observability import observation, persist_and_flush_trace_run, workflow_trace
from sla_monitoring import get_sla_monitoring_config, run_sla_evaluations


logger = logging.getLogger("uvicorn.error")
DEMO_DATABASE_NAME = "jansetu_demo"
_TRUE_VALUES = {"1", "true", "yes"}
_active_scheduler: "SLAMonitorScheduler | None" = None


def _scheduler_opted_in() -> bool:
    return (os.getenv("SLA_SCHEDULER_ENABLED") or "false").strip().lower() in _TRUE_VALUES


def is_demo_scheduler_eligible() -> tuple[bool, str]:
    """Allow background SLA evaluation only for explicitly opted-in local loopback jansetu_demo."""
    if not _scheduler_opted_in():
        return False, "SLA_SCHEDULER_ENABLED is not explicitly enabled."
    if not is_demo_mode():
        return False, "JANSETU_DEMO_MODE=true is required."
    if os.getenv("JANSETU_EXECUTION_MODE", "").strip().upper() != LOCAL_TEST_MODE:
        return False, "JANSETU_EXECUTION_MODE=LOCAL_TEST_MODE is required."
    if os.getenv("DB_NAME") != DEMO_DATABASE_NAME:
        return False, "DB_NAME=jansetu_demo is required."
    if getattr(getattr(engine, "dialect", None), "name", None) != "postgresql":
        return False, "PostgreSQL engine is required."
    if getattr(getattr(engine, "url", None), "database", None) != DEMO_DATABASE_NAME:
        return False, "SQLAlchemy engine must target jansetu_demo."
    if not is_loopback_host(os.getenv("DB_HOST")) or not is_backend_loopback():
        return False, "Backend and DB hosts must be bound to loopback."
    try:
        with engine.connect() as conn:
            current_db = conn.execute(text("SELECT current_database()")).scalar_one()
    except Exception as exc:
        return False, f"Database identity check failed ({type(exc).__name__})."
    if current_db != DEMO_DATABASE_NAME:
        return False, "SELECT current_database() must return jansetu_demo."
    return True, "Eligible for local loopback demo SLA evaluation."


def _scheduler_enabled() -> bool:
    eligible, _reason = is_demo_scheduler_eligible()
    return eligible


class SLAMonitorScheduler:
    """Single-process demo scheduler with explicit startup, duplicate guard, and shutdown."""

    def __init__(self) -> None:
        self._task: asyncio.Task | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> bool:
        global _active_scheduler
        eligible, reason = is_demo_scheduler_eligible()
        if not eligible:
            logger.info("SLA scheduler disabled: %s", reason)
            return False
        if self.running:
            return False
        if _active_scheduler is not None and _active_scheduler is not self and _active_scheduler.running:
            logger.warning("Duplicate SLA scheduler instance prevented.")
            return False
        self._task = asyncio.create_task(self._run(), name="sla-monitor-scheduler")
        _active_scheduler = self
        logger.info(
            "SLA scheduler started; interval=%s minute(s).",
            get_sla_monitoring_config().check_interval_minutes,
        )
        return True

    async def _run_check(self) -> None:
        def evaluate():
            eligible, reason = is_demo_scheduler_eligible()
            if not eligible:
                raise RuntimeError(f"SLA scheduler eligibility check failed: {reason}")
            with SessionLocal() as db:
                current_db = db.execute(text("SELECT current_database()")).scalar_one()
                if current_db != DEMO_DATABASE_NAME:
                    raise RuntimeError("Scheduled SLA check rejected non-demo database.")
                trace_run = None
                try:
                    with workflow_trace(
                        workflow_type="sla_scheduler",
                        trace_name="JanSetu AI SLA Scheduler",
                    ) as trace_run:
                        with observation("SLA Evaluation") as sla_observation:
                            result = run_sla_evaluations(db)
                            sla_observation.update(
                                metadata={
                                    "record_count": result["evaluated_count"],
                                    "sla_state": list(result["counts"].keys()),
                                    "status": "COMPLETED",
                                }
                            )
                    if trace_run.trace_id:
                        persist_and_flush_trace_run(db, models, trace_run)
                    return result
                except Exception:
                    db.rollback()
                    if trace_run is not None and trace_run.trace_id:
                        try:
                            persist_and_flush_trace_run(db, models, trace_run)
                        except Exception:
                            db.rollback()
                    raise

        result = await asyncio.to_thread(evaluate)
        logger.info(
            "Scheduled SLA evaluation complete: evaluated=%s counts=%s",
            result["evaluated_count"],
            result["counts"],
        )

    async def _run(self) -> None:
        interval = get_sla_monitoring_config().check_interval_minutes * 60
        try:
            while True:
                await asyncio.sleep(interval)
                try:
                    await self._run_check()
                except Exception:
                    logger.exception("Scheduled SLA evaluation failed; it will retry next interval.")
        except asyncio.CancelledError:
            raise

    async def shutdown(self) -> None:
        global _active_scheduler
        task = self._task
        if task is None:
            if _active_scheduler is self:
                _active_scheduler = None
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        finally:
            self._task = None
            if _active_scheduler is self:
                _active_scheduler = None
        logger.info("SLA scheduler stopped.")


sla_scheduler = SLAMonitorScheduler()
