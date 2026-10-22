import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import Engine

from dormouse.check.models import SourceStatus
from dormouse.check.store import StateStore
from dormouse.config import Settings
from dormouse.db.catalog import Catalog, FoundRepo
from dormouse.db.engine import open_engine
from dormouse.lock import LockHeldError
from dormouse.scheduler import CHECK_RETRY_DELAY, Scheduler

# A Monday, 07:00 UTC; the default digest cron is "0 8 * * 1", the check "0 */6 * * *".
MONDAY = datetime(2026, 6, 1, 7, tzinfo=UTC)
HOUR = timedelta(hours=1)


class Calls:
    def __init__(self) -> None:
        self.log: list[tuple[str, datetime]] = []
        self.check_ok = True
        self.check_error: Exception | None = None

    def check(self, now: datetime) -> bool:
        self.log.append(("check", now))
        if self.check_error is not None:
            raise self.check_error
        return self.check_ok

    def digest(self, feed: str, now: datetime) -> None:
        self.log.append((f"digest:{feed}", now))

    def names(self) -> list[str]:
        return [name for name, _ in self.log]


@pytest.fixture
def engine(tmp_path: Path) -> Engine:
    engine = open_engine(tmp_path / "d.db")
    catalog = Catalog(engine)
    catalog.record_discovery("/c", [FoundRepo("h/o/a", "a", None, "/c/a", None)], now=MONDAY)
    catalog.track("h/o/a", category="work", now=MONDAY)
    return engine


def _scheduler(engine: Engine, calls: Calls, **schedule: object) -> Scheduler:
    settings = Settings.model_validate({"schedule": schedule})
    return Scheduler(engine, settings, run_check=calls.check, run_digest=calls.digest)


def test_first_tick_checks_and_seeds_digests_at_their_next_slot(engine: Engine) -> None:
    calls = Calls()
    scheduler = _scheduler(engine, calls)
    assert scheduler.tick(MONDAY) == ["check"]
    assert scheduler.tick(MONDAY + 30 * 60 * timedelta(seconds=1)) == []
    assert scheduler.tick(MONDAY + HOUR) == ["digest:work"]  # 08:00 Monday
    assert scheduler.tick(MONDAY + 2 * HOUR) == []


def test_a_long_sleep_runs_each_missed_job_once_check_first(engine: Engine) -> None:
    calls = Calls()
    scheduler = _scheduler(engine, calls)
    scheduler.tick(MONDAY)
    scheduler.tick(MONDAY + HOUR)
    calls.log.clear()
    wake = MONDAY + timedelta(days=10)
    assert scheduler.tick(wake) == ["check", "digest:work"]
    assert scheduler.tick(wake + timedelta(minutes=1)) == []


def test_a_new_feed_first_runs_at_its_next_slot(engine: Engine) -> None:
    calls = Calls()
    scheduler = _scheduler(engine, calls)
    scheduler.tick(MONDAY)
    catalog = Catalog(engine)
    catalog.record_discovery("/c", [FoundRepo("h/o/b", "b", None, "/c/b", None)], now=MONDAY)
    catalog.track("h/o/b", category="home", now=MONDAY)
    tuesday = MONDAY + timedelta(days=1)
    assert "digest:home" not in scheduler.tick(tuesday)
    assert "digest:home" in scheduler.tick(MONDAY + timedelta(days=7, hours=1))


def test_a_failing_check_retries_three_times_then_waits_for_its_slot(engine: Engine) -> None:
    calls = Calls()
    calls.check_ok = False
    scheduler = _scheduler(engine, calls, digest="0 8 1 1 *")
    now = MONDAY
    assert scheduler.tick(now) == ["check"]
    for _ in range(3):
        assert scheduler.tick(now + CHECK_RETRY_DELAY - timedelta(minutes=1)) == []
        now += CHECK_RETRY_DELAY
        assert scheduler.tick(now) == ["check"]
    assert scheduler.tick(now + CHECK_RETRY_DELAY) == []  # advanced to the next slot
    assert scheduler.tick(MONDAY + 6 * HOUR) == ["check"]  # 12:00 (and 06:00 has passed)
    calls.check_error = RuntimeError("boom")  # exceptions count as failures too
    assert scheduler.tick(MONDAY + 12 * HOUR) == ["check"]
    assert scheduler.tick(MONDAY + 12 * HOUR + CHECK_RETRY_DELAY) == ["check"]


def test_a_cli_check_satisfies_the_slot(engine: Engine) -> None:
    calls = Calls()
    scheduler = _scheduler(engine, calls)
    scheduler.tick(MONDAY)
    store = StateStore(engine)
    run_id = store.start_run(MONDAY + 6 * HOUR)
    store.finish_run(
        run_id, finished_at=MONDAY + 6 * HOUR, sources={"osv": SourceStatus.OK}, counts={}
    )
    assert "check" not in scheduler.tick(MONDAY + 6 * HOUR + timedelta(minutes=5))
    assert "check" in scheduler.tick(MONDAY + 12 * HOUR)


def test_a_held_lock_skips_and_retries_next_tick(engine: Engine) -> None:
    calls = Calls()
    calls.check_error = LockHeldError("busy")
    scheduler = _scheduler(engine, calls)
    assert scheduler.tick(MONDAY) == []
    calls.check_error = None
    assert scheduler.tick(MONDAY + timedelta(minutes=1)) == ["check"]


@pytest.mark.parametrize(
    ("cron", "start", "expect_runs"),
    [
        # Spring forward in New York: 2026-03-08 02:30 local does not exist.
        ("30 2 * * *", datetime(2026, 3, 7, 12, tzinfo=UTC), 1),
        # Fall back: 2026-11-01 01:30 local happens twice.
        ("30 1 * * *", datetime(2026, 10, 31, 12, tzinfo=UTC), 1),
    ],
)
def test_dst_changes_run_a_daily_job_once(
    engine: Engine, cron: str, start: datetime, expect_runs: int
) -> None:
    calls = Calls()
    scheduler = _scheduler(engine, calls, timezone="America/New_York", check=cron)
    scheduler.tick(start)
    calls.log.clear()
    minute = start
    while minute < start + timedelta(hours=24):
        minute += timedelta(minutes=10)
        scheduler.tick(minute)
    assert calls.names().count("check") == expect_runs
    local = [t.astimezone(ZoneInfo("America/New_York")) for n, t in calls.log if n == "check"]
    assert all(t.date() > start.date() for t in local)


def test_start_and_stop_run_the_loop_on_a_thread(engine: Engine) -> None:
    calls = Calls()
    checked = threading.Event()

    def check(now: datetime) -> bool:
        calls.check(now)
        checked.set()
        return True

    settings = Settings()
    scheduler = Scheduler(
        engine, settings, run_check=check, run_digest=calls.digest, clock=lambda: MONDAY
    )
    scheduler.start()
    assert checked.wait(5)
    states = [scheduler.running]
    scheduler.stop()
    states.append(scheduler.running)
    assert states == [True, False]
    assert calls.names() == ["check"]


def test_a_run_in_the_second_pass_of_a_repeated_hour_does_not_loop(engine: Engine) -> None:
    calls = Calls()
    scheduler = _scheduler(engine, calls, timezone="America/New_York", check="*/15 * * * *")
    # 01:40 EST on 2026-11-01 is the second 01:40 that night (06:40 UTC).
    second_pass = datetime(2026, 11, 1, 6, 40, tzinfo=UTC)
    scheduler.tick(second_pass)
    calls.log.clear()
    for minute in range(1, 31):
        scheduler.tick(second_pass + timedelta(minutes=minute))
    # No run per tick: the rest of the repeated hour maps to its first pass, already past,
    # so the next run is 02:00 EST.
    assert [t for _, t in calls.log] == [datetime(2026, 11, 1, 7, 0, tzinfo=UTC)]


def test_a_feed_that_returns_waits_for_its_next_slot(engine: Engine) -> None:
    calls = Calls()
    scheduler = _scheduler(engine, calls)
    scheduler.tick(MONDAY)
    scheduler.tick(MONDAY + HOUR)  # the 08:00 digest
    Catalog(engine).untrack("h/o/a")
    scheduler.tick(MONDAY + timedelta(days=3))
    Catalog(engine).track("h/o/a", category="work", now=MONDAY)
    assert "digest:work" not in scheduler.tick(MONDAY + timedelta(days=10))
