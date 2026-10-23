"""The sleep-safe scheduler: one check cron, and one digest cron per feed.

A tick compares now with each job's next slot after its last run (stored in SQLite, so a
restart keeps it). A laptop that slept through several slots runs each missed job once on
wake, never once per slot. When several jobs are due the check runs first, so digests carry
fresh state. A new feed's digest job starts at its next slot rather than on first sight.
"""

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from croniter import croniter
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from dormouse.check.store import StateStore
from dormouse.config import Settings
from dormouse.db.catalog import Catalog
from dormouse.db.models import ScheduleStateRow
from dormouse.lock import LockHeldError
from dormouse.notify.service import feeds
from dormouse.notify.system import completed

log = logging.getLogger(__name__)

CHECK = "check"
TICK_SECONDS = 60.0
CHECK_RETRY_DELAY = timedelta(minutes=15)
CHECK_RETRIES = 3
STOP_TIMEOUT_SECONDS = 10.0

CheckAction = Callable[[datetime], bool]
"""Runs a check; False when it finished with failures (worth retrying)."""
DigestAction = Callable[[str, datetime], None]
"""Publishes one feed's digest."""


@dataclass(frozen=True)
class _Job:
    name: str
    cron: str


class Scheduler:
    def __init__(
        self,
        engine: Engine,
        settings: Settings,
        *,
        run_check: CheckAction,
        run_digest: DigestAction,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._engine = engine
        self._settings = settings
        self._run_check = run_check
        self._run_digest = run_digest
        self._clock = clock
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # The loop

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="dormouse-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Ask the loop to stop; waits for a running job only up to ``STOP_TIMEOUT_SECONDS``."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(STOP_TIMEOUT_SECONDS)
            if self._thread.is_alive():
                log.warning("scheduler still busy with a job at shutdown; leaving it")

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick(self._clock())
            except Exception:
                log.exception("scheduler tick failed")
            self._stop.wait(TICK_SECONDS)

    # One tick

    def _jobs(self) -> list[_Job]:
        schedule = self._settings.schedule
        repos = Catalog(self._engine).list_repos(tracked=True)
        digests = [_Job(f"digest:{f.slug}", schedule.digest) for f in feeds(self._engine, repos)]
        return [_Job(CHECK, schedule.check), *digests]

    def tick(self, now: datetime) -> list[str]:
        """Run every due job, the check first; returns the names of the jobs that ran."""
        ran = []
        jobs = self._jobs()
        self._forget_except({j.name for j in jobs})
        for job in jobs:
            if self._stop.is_set():
                break
            if self._due(job, now) and self._run(job, now):
                ran.append(job.name)
        return ran

    def _due(self, job: _Job, now: datetime) -> bool:
        state = self._state(job.name)
        if state is None:
            if job.name == CHECK:
                return self._last_success() is None or self._after_slot(job, None, now)
            self._save(job.name, last_run_at=now, attempts=0, retry_at=None)  # seed
            return False
        if state.retry_at is not None:
            return now >= state.retry_at
        return self._after_slot(job, state.last_run_at, now)

    def _after_slot(self, job: _Job, last_run: datetime | None, now: datetime) -> bool:
        if job.name == CHECK:  # a check run from the CLI counts too
            success = self._last_success()
            if success is not None and (last_run is None or success > last_run):
                last_run = success
        if last_run is None:
            return True
        # Walk the cron on the local wall clock, then place the slot in the zone: an hour
        # repeated when clocks go back then runs once, and a skipped one runs at the jump.
        zone = self._settings.schedule.zone
        # A last run in the second pass of a repeated hour has the same wall time as the
        # first, so skip any slot that is not after it in real time.
        slots = croniter(job.cron, last_run.astimezone(zone).replace(tzinfo=None))
        slot = slots.get_next(datetime).replace(tzinfo=zone)
        while slot <= last_run:
            slot = slots.get_next(datetime).replace(tzinfo=zone)
        return now >= slot

    def _run(self, job: _Job, now: datetime) -> bool:
        """Run ``job`` and record the outcome; False when it did not run (lock held)."""
        try:
            if job.name == CHECK:
                ok = self._run_check(now)
            else:
                self._run_digest(job.name.removeprefix("digest:"), now)
                ok = True
        except LockHeldError:
            log.info("%s skipped: another run is in progress", job.name)
            return False
        except Exception:
            log.exception("%s failed", job.name)
            ok = False
        state = self._state(job.name)
        attempts = (state.attempts if state else 0) + 1
        if ok or job.name != CHECK or attempts > CHECK_RETRIES:
            self._save(job.name, last_run_at=now, attempts=0, retry_at=None)
        else:
            last = state.last_run_at if state else None
            self._save(
                job.name, last_run_at=last, attempts=attempts, retry_at=now + CHECK_RETRY_DELAY
            )
        return True

    # State

    def _last_success(self) -> datetime | None:
        runs = StateStore(self._engine).runs(limit=50)
        return next((r.finished_at for r in runs if completed(r)), None)

    def _state(self, job: str) -> ScheduleStateRow | None:
        with Session(self._engine, expire_on_commit=False) as session:
            return session.scalar(select(ScheduleStateRow).where(ScheduleStateRow.job == job))

    def _forget_except(self, jobs: set[str]) -> None:
        """Drop the state of feeds that are gone, so one that returns starts at its next slot."""
        with Session(self._engine) as session, session.begin():
            for row in session.scalars(select(ScheduleStateRow)):
                if row.job not in jobs:
                    session.delete(row)

    def _save(
        self, job: str, *, last_run_at: datetime | None, attempts: int, retry_at: datetime | None
    ) -> None:
        with Session(self._engine) as session, session.begin():
            row = session.scalar(select(ScheduleStateRow).where(ScheduleStateRow.job == job))
            if row is None:
                row = ScheduleStateRow(job=job)
                session.add(row)
            row.last_run_at, row.attempts, row.retry_at = last_run_at, attempts, retry_at
