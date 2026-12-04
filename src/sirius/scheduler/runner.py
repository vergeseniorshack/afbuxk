# 📡 Trading signals: https://194-242-56-10.sslip.io/m/gh
"""Generic interval scheduler (one lock per job, no overlap, staggered start)."""

from __future__ import annotations

import asyncio
import datetime
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

JobFunc = Callable[[], Awaitable[None]]


def delay_to_minute_grid(
    offset_minutes: int,
    period_minutes: int = 10,
    now: datetime.datetime | None = None,
) -> float:
    """Seconds from ``now`` to the next ``offset + k * period`` minute mark.

    Lets interval jobs land on wall-clock grids (e.g. scan at :05/:15/...)
    without cron triggers: register with ``interval_s=period * 60`` and
    this as ``initial_delay_s``.
    """
    if not 0 <= offset_minutes < 60:
        raise ValueError("offset_minutes must be within the hour")
    if period_minutes <= 0 or 60 % period_minutes != 0:
        raise ValueError("period_minutes must divide 60")
    current = now if now is not None else datetime.datetime.now()
    minute = current.minute
    elapsed = (minute - offset_minutes) % period_minutes
    if elapsed == 0 and current.second == 0 and current.microsecond == 0:
        return 0.0
    wait_minutes = (period_minutes - elapsed) % period_minutes
    if wait_minutes == 0:
        wait_minutes = period_minutes
    return wait_minutes * 60.0 - current.second - current.microsecond / 1_000_000.0


@dataclass(slots=True)
class _Job:
    name: str
    interval_s: float
    func: JobFunc
    initial_delay_s: float = 0.0
    timeout_s: float = 0.0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    failures: int = 0


class Scheduler:
    """Register interval jobs; same-job ticks never overlap."""

    def __init__(self, *, failure_threshold: int = 3) -> None:
        if failure_threshold <= 0:
            raise ValueError("failure_threshold must be greater than zero")
        self._jobs: dict[str, _Job] = {}
        self._failure_threshold = failure_threshold
        self._scheduler: Any = None
        self._started = False

    @property
    def job_names(self) -> tuple[str, ...]:
        return tuple(self._jobs)

    def register(
        self,
        name: str,
        interval_s: float,
        func: JobFunc,
        *,
        initial_delay_s: float = 0.0,
        timeout_s: float | None = None,
    ) -> None:
        """Register a job (names unique, intervals positive).

        ``timeout_s`` bounds one tick (watchdog): a tick that overruns is
        cancelled and counted as a failure, so a hung LLM/DB/socket can
        never wedge the job forever. It must fit inside the period;
        defaults to ``interval_s``.
        """
        if not name.strip():
            raise ValueError("job name is required")
        if name in self._jobs:
            raise ValueError(f"duplicate job name: {name}")
        if interval_s <= 0:
            raise ValueError("interval_s must be greater than zero")
        if initial_delay_s < 0:
            raise ValueError("initial_delay_s cannot be negative")
        effective_timeout = interval_s if timeout_s is None else timeout_s
        if effective_timeout <= 0:
            raise ValueError("timeout_s must be greater than zero")
        if effective_timeout > interval_s:
            raise ValueError("timeout_s must fit inside interval_s")
        self._jobs[name] = _Job(
            name, interval_s, func, initial_delay_s, effective_timeout
        )

    async def tick(self, job_name: str) -> bool:
        """Run one tick; return False when skipped (previous tick running)."""
        job = self._jobs.get(job_name)
        if job is None:
            raise KeyError(f"unknown job: {job_name}")
        if job.lock.locked():
            logger.info("scheduler %s skipped (overlap)", job_name)
            return False
        async with job.lock:
            try:
                await asyncio.wait_for(job.func(), timeout=job.timeout_s)
            except TimeoutError:
                job.failures += 1
                logger.error(
                    "scheduler %s timed out after %.0fs (watchdog)",
                    job_name,
                    job.timeout_s,
                )
                if job.failures >= self._failure_threshold:
                    logger.error(
                        "scheduler %s failed %d times in a row",
                        job_name,
                        job.failures,
                    )
                raise
            except Exception:
                job.failures += 1
                logger.exception("scheduler %s failed", job_name)
                if job.failures >= self._failure_threshold:
                    logger.error(
                        "scheduler %s failed %d times in a row",
                        job_name,
                        job.failures,
                    )
                raise
            job.failures = 0
            return True

    def start(self) -> None:
        """Start APScheduler delivery (call once)."""
        if self._started:
            raise RuntimeError("scheduler already started")
        if not self._jobs:
            raise ValueError("no jobs registered")
        import datetime

        from apscheduler.schedulers.asyncio import AsyncIOScheduler

        sched = AsyncIOScheduler()
        base = datetime.datetime.now()
        for job in self._jobs.values():
            sched.add_job(
                self.tick,
                "interval",
                args=[job.name],
                seconds=job.interval_s,
                id=job.name,
                # Name the APScheduler job after the business job: its
                # skip/misfire warnings otherwise all read "Scheduler.tick"
                # and cannot be told apart.
                name=job.name,
                next_run_time=(base + datetime.timedelta(seconds=job.initial_delay_s)),
                max_instances=1,
                coalesce=True,
                misfire_grace_time=max(1, int(job.interval_s)),
            )
        sched.start()
        self._scheduler = sched
        self._started = True

    async def shutdown(self) -> None:
        sched, self._scheduler = self._scheduler, None
        self._started = False
        if sched is not None:
            sched.shutdown(wait=True)
