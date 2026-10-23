from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine, update
from sqlalchemy.orm import Session

from dormouse.check.models import CheckRun, PackageState, SourceStatus, TargetStatus
from dormouse.contract.snapshot import OriginKind
from dormouse.db.catalog import Location, RepoSummary
from dormouse.db.engine import open_engine
from dormouse.db.models import NoticeRow
from dormouse.notify.kinds import DigestKind
from dormouse.notify.system import (
    Condition,
    NoticeKind,
    NoticeStore,
    build_system,
    conditions,
)
from dormouse.report import text_block
from tests.fake_state import package

NOW = datetime(2026, 6, 1, tzinfo=UTC)
HOUR = timedelta(hours=1)
DOWN = timedelta(hours=48)
A = "gitlab.example.com/example-org/a"
B = "gitlab.example.com/example-org/b"


def _repo(
    identity: str, *, tracked: bool = True, missing: bool = False, checkouts: int = 1
) -> RepoSummary:
    return RepoSummary(
        identity=identity,
        name=identity.rsplit("/", 1)[1],
        remote_url=None,
        tracked=tracked,
        category="work" if tracked else None,
        path=None if missing else f"/code/{identity}",
        missing=missing,
        locations=[Location(f"/code/{i}", None, missing) for i in range(checkouts)],
        first_seen_at=NOW,
        last_scanned_at=NOW,
    )


def _run(at: datetime, **sources: SourceStatus) -> CheckRun:
    return CheckRun(started_at=at, finished_at=at + HOUR, sources=sources)


OK, FAILED = SourceStatus.OK, SourceStatus.FAILED


def test_repo_and_package_conditions() -> None:
    usages = [
        package("left-pad", "1.0.0"),
        package("acme/sdk", "1.0.0", ecosystem="Packagist", origin=OriginKind.VCS),
        package("gone", "1.0.0"),
    ]
    packages = [
        PackageState(ecosystem="npm", name="left-pad", status=TargetStatus.OK),
        PackageState(ecosystem="npm", name="gone", status=TargetStatus.UNRESOLVABLE),
    ]
    repos = [
        _repo(A, checkouts=2),
        _repo(B, tracked=False),
        _repo("x/y/missing", missing=True),
        _repo("x/y/untracked-missing", tracked=False, missing=True),
    ]
    found = {(c.kind, c.subject) for c in conditions(repos, usages, packages, [], downtime=DOWN)}
    assert found == {
        (NoticeKind.DUPLICATE_CHECKOUT, A),
        (NoticeKind.UNTRACKED_REPO, B),
        (NoticeKind.MISSING_REPO, "x/y/missing"),
        (NoticeKind.INTERNAL_PACKAGE, "Packagist:acme/sdk"),
        (NoticeKind.UNRESOLVABLE_PACKAGE, "npm:gone"),
    }


def _sources(runs: list[CheckRun]) -> set[str]:
    return {
        c.subject
        for c in conditions([], [], [], runs, downtime=DOWN)
        if c.kind == NoticeKind.SOURCE_FAILING
    }


def test_a_source_fails_only_after_two_failed_runs_in_a_row() -> None:
    t = [NOW - i * HOUR * 6 for i in range(4)]  # newest first
    assert _sources([_run(t[0], osv=FAILED, eol=OK)]) == set()
    assert _sources([_run(t[0], osv=FAILED), _run(t[1], osv=FAILED)]) == {"osv"}
    alternating = [_run(t[0], osv=FAILED), _run(t[1], osv=OK), _run(t[2], osv=FAILED)]
    assert _sources(alternating) == set()
    assert _sources([_run(t[0], osv=OK), _run(t[1], osv=FAILED), _run(t[2], osv=FAILED)]) == set()


def test_downtime_is_the_gap_before_the_latest_success() -> None:
    recent = [_run(NOW, osv=OK), _run(NOW - 3 * 24 * HOUR, osv=OK)]
    [down] = conditions([], [], [], recent, downtime=DOWN)
    assert down.kind == NoticeKind.DOWNTIME
    assert down.details == {
        "from": (NOW - 3 * 24 * HOUR + HOUR).isoformat(),
        "to": (NOW + HOUR).isoformat(),
    }
    short_gap = [_run(NOW, osv=OK), _run(NOW - 12 * HOUR, osv=OK)]
    assert conditions([], [], [], short_gap, downtime=DOWN) == set()
    unfinished = CheckRun(started_at=NOW - 12 * HOUR, sources={"osv": FAILED})
    unfinished_between = [_run(NOW, osv=OK), unfinished, recent[1]]
    assert {c.kind for c in conditions([], [], [], unfinished_between, downtime=DOWN)} == {
        NoticeKind.DOWNTIME
    }


def test_runs_with_failed_lookups_still_count_as_dormouse_running() -> None:
    def failing(at: datetime) -> CheckRun:
        run = _run(at, osv=FAILED, images=SourceStatus.PARTIAL)
        return run.model_copy(update={"error": "1 lookups failed"})

    healthy = _run(NOW - 6 * 12 * HOUR, osv=OK, images=OK)  # newest first throughout
    failing_for_days = [*(failing(NOW - i * 12 * HOUR) for i in range(6)), healthy]
    found = conditions([], [], [], failing_for_days, downtime=DOWN)
    assert NoticeKind.DOWNTIME not in {c.kind for c in found}
    fixed = [_run(NOW + 12 * HOUR, osv=OK, images=OK), *failing_for_days]
    assert NoticeKind.DOWNTIME not in {c.kind for c in conditions([], [], [], fixed, downtime=DOWN)}


@pytest.fixture
def engine(tmp_path: Path) -> Engine:
    return open_engine(tmp_path / "d.db")


def _publish(engine: Engine) -> None:
    with Session(engine) as session, session.begin():
        session.execute(
            update(NoticeRow).where(NoticeRow.published_at.is_(None)).values(published_at=NOW)
        )
        session.execute(
            update(NoticeRow)
            .where(NoticeRow.cleared_at.is_not(None), NoticeRow.cleared_published_at.is_(None))
            .values(cleared_published_at=NOW)
        )


def test_notices_announce_start_once_and_recovery_only_for_recoverable_kinds(
    engine: Engine,
) -> None:
    store = NoticeStore(engine)
    failing = Condition(NoticeKind.SOURCE_FAILING, "osv")
    untracked = Condition(NoticeKind.UNTRACKED_REPO, B)
    pending = store.reconcile({failing, untracked}, now=NOW)
    assert {n.subject for n in pending.started} == {"osv", B}
    _publish(engine)
    assert store.reconcile({failing, untracked}, now=NOW) == store.pending()
    assert store.pending().started == store.pending().cleared == []
    pending = store.reconcile(set(), now=NOW)
    assert ([n.subject for n in pending.cleared], pending.started) == (["osv"], [])
    _publish(engine)
    pending = store.reconcile({failing}, now=NOW)
    assert [n.subject for n in pending.started] == ["osv"]


def test_a_condition_back_before_its_recovery_was_announced_is_quiet(engine: Engine) -> None:
    store = NoticeStore(engine)
    failing = Condition(NoticeKind.SOURCE_FAILING, "osv")
    store.reconcile({failing}, now=NOW)
    _publish(engine)
    store.reconcile(set(), now=NOW)
    pending = store.reconcile({failing}, now=NOW)
    assert (pending.started, pending.cleared) == ([], [])


def test_system_draft_sections_and_title(engine: Engine) -> None:
    store = NoticeStore(engine)
    store.reconcile(
        {
            Condition(NoticeKind.SOURCE_FAILING, "osv"),
            Condition(NoticeKind.UNTRACKED_REPO, A),
            Condition(NoticeKind.UNTRACKED_REPO, B),
            Condition(NoticeKind.MISSING_REPO, "x/y/m"),
            Condition(NoticeKind.DOWNTIME, "t", {"from": "2026-05-01", "to": "2026-05-04"}),
        },
        now=NOW,
    )
    _publish(engine)
    pending = store.reconcile(
        {
            Condition(NoticeKind.SOURCE_FAILING, "osv"),
            Condition(NoticeKind.UNTRACKED_REPO, A),
            Condition(NoticeKind.UNTRACKED_REPO, B),
            Condition(NoticeKind.DOWNTIME, "t"),
            Condition(NoticeKind.INTERNAL_PACKAGE, "Packagist:acme/sdk"),
        },
        now=NOW,
    )
    draft = build_system(pending)
    assert draft is not None
    assert (draft.kind, draft.feed) == (DigestKind.SYSTEM, "system")
    assert draft.title == "system: 1 internal packages, 1 repos back on disk"
    assert text_block(draft.blocks[0]) == (
        "  Internal packages (not checked):\n"
        "    Packagist:acme/sdk\n"
        "  Repos back on disk:\n"
        "    y/m\n"
    )
    assert build_system(replace(pending, started=[], cleared=[])) is None
