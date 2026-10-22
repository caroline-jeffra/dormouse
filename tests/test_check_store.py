import shutil
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import text

from dormouse.check.models import (
    Advisory,
    EolRelease,
    ImageState,
    PackageState,
    Severity,
    SourceStatus,
    TargetStatus,
    VersionAdvisories,
    VersionInfo,
)
from dormouse.check.store import StateStore
from dormouse.db.engine import MIGRATIONS_DIR, make_engine, migrate, open_engine

T0 = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.fixture
def store(tmp_path: Path) -> StateStore:
    return StateStore(open_engine(tmp_path / "d.db"))


def test_package_state_round_trips_and_upserts(store: StateStore) -> None:
    state = PackageState(
        ecosystem="npm",
        name="left-pad",
        status=TargetStatus.OK,
        latest_stable="1.3.0",
        versions=(
            VersionInfo(version="1.3.0", stable=True, released_at=T0),
            VersionInfo(version="2.0.0-rc.1", stable=False, deprecated=True),
        ),
        repository_url="https://github.com/example/left-pad",
        checked_at=T0,
        last_attempt_at=T0,
    )
    store.save_package(state)
    assert store.package("npm", "left-pad") == state
    failed = state.model_copy(
        update={"error": "HttpError: 503", "error_at": T0, "last_attempt_at": T0}
    )
    store.save_package(failed)
    assert store.package("npm", "left-pad") == failed
    assert [p.name for p in store.packages()] == ["left-pad"]
    assert store.package("npm", "nope") is None


def test_version_advisories_distinguish_clean_from_never_checked(store: StateStore) -> None:
    assert store.version_advisories("npm", "axios", "0.21.1") is None
    store.save_version_advisories(
        VersionAdvisories(ecosystem="npm", name="axios", version="0.21.4", checked_at=T0)
    )
    clean = store.version_advisories("npm", "axios", "0.21.4")
    assert clean is not None
    assert clean.osv_ids == ()


def test_version_advisory_sets_are_replaced_and_advisories_upserted(store: StateStore) -> None:
    first = Advisory(
        osv_id="GHSA-aaaa",
        modified=T0,
        aliases=("CVE-2020-1",),
        severity=Severity.HIGH,
        affected=({"package": {"name": "axios"}, "ranges": []},),
    )
    second = Advisory(osv_id="GHSA-bbbb", modified=T0, severity=None)
    answer = VersionAdvisories(
        ecosystem="npm", name="axios", version="0.21.1", checked_at=T0, osv_ids=("GHSA-aaaa",)
    )
    store.save_version_advisories(answer, [first])
    later = answer.model_copy(
        update={"osv_ids": ("GHSA-bbbb",), "checked_at": T0 + timedelta(days=1)}
    )
    store.save_version_advisories(later, [second, first.model_copy(update={"summary": "s"})])
    assert store.version_advisories("npm", "axios", "0.21.1") == later
    stored = store.advisories(["GHSA-aaaa", "GHSA-bbbb", "GHSA-none"])
    assert set(stored) == {"GHSA-aaaa", "GHSA-bbbb"}
    assert stored["GHSA-aaaa"].summary == "s"
    assert stored["GHSA-aaaa"].affected == first.affected
    assert stored["GHSA-bbbb"].severity is None


def test_image_state_round_trips(store: StateStore) -> None:
    state = ImageState(
        registry="docker.io",
        repository="library/php",
        status=TargetStatus.OK,
        tags=("8.2-fpm", "8.3-fpm"),
        checked_at=T0,
    )
    store.save_image(state)
    assert store.image("docker.io", "library/php") == state
    gone = ImageState(
        registry="docker.io", repository="library/php", status=TargetStatus.UNRESOLVABLE
    )
    store.save_image(gone)
    assert store.image("docker.io", "library/php") == gone


def test_eol_knowledge_is_replaced_wholesale(store: StateStore) -> None:
    old = EolRelease(
        product="php", cycle="7.4", eol_from=date(2022, 11, 28), is_eol=True, fetched_at=T0
    )
    store.replace_eol([old], {"pkg:composer/laravel/framework": "laravel"})
    new = EolRelease(product="php", cycle="8.3", latest="8.3.9", fetched_at=T0)
    store.replace_eol([new], {"pkg:npm/vue": "vue"})
    assert store.eol_releases("php") == [new]
    assert store.eol_identifiers() == {"pkg:npm/vue": "vue"}


def test_check_runs_record_sources_and_counts(store: StateStore) -> None:
    run_id = store.start_run(T0)
    store.finish_run(
        run_id,
        finished_at=T0 + timedelta(minutes=1),
        sources={"osv": SourceStatus.PARTIAL, "eol": SourceStatus.OK},
        counts={"packages": 3},
    )
    [run] = store.runs()
    assert (run.id, run.sources, run.counts) == (
        run_id,
        {"osv": SourceStatus.PARTIAL, "eol": SourceStatus.OK},
        {"packages": 3},
    )


def test_a_database_with_data_at_0002_migrates_to_head(tmp_path: Path) -> None:
    scripts = tmp_path / "scripts"
    shutil.copytree(MIGRATIONS_DIR, scripts, ignore=shutil.ignore_patterns("__pycache__"))
    for later in (scripts / "versions").glob("*.py"):
        if later.name[:4].isdigit() and later.name[:4] > "0002":
            later.unlink()
    path = tmp_path / "d.db"
    old = make_engine(path)
    migrate(old, scripts)
    with old.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO repos (identity, name, tracked, first_seen_at)"
                " VALUES ('h/o/r', 'r', 1, '2024-01-01 00:00:00')"
            )
        )
    old.dispose()
    engine = open_engine(path)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT identity FROM repos")).scalar() == "h/o/r"
    StateStore(engine).save_package(
        PackageState(ecosystem="PyPI", name="requests", status=TargetStatus.OK)
    )
