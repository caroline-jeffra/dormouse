from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine, update
from sqlalchemy.orm import Session

from dormouse.check.models import Severity
from dormouse.db.catalog import Catalog, FoundRepo
from dormouse.db.engine import open_engine
from dormouse.db.findings import FindingStore, FindingView, SuppressionKind
from dormouse.db.models import FindingRow
from dormouse.diff.model import Candidate, DiffResult, FindingType
from dormouse.notify.select import due
from tests.fake_state import REPO, T0

DAY = timedelta(days=1)


@pytest.fixture
def engine(tmp_path: Path) -> Engine:
    engine = open_engine(tmp_path / "d.db")
    catalog = Catalog(engine)
    catalog.record_discovery("/code", [FoundRepo(REPO, "app", None, "/code/app", None)], now=T0)
    catalog.track(REPO, category="work", now=T0)
    return engine


def _vuln(name: str, *material: str, severity: Severity = Severity.HIGH) -> Candidate:
    return Candidate(
        type=FindingType.VULN,
        key=f"npm|{name}",
        severity=severity,
        details={},
        material=frozenset(material or {"GHSA-1"}),
        ecosystem="npm",
        name=name,
    )


def _publish(engine: Engine, at: datetime, *names: str) -> None:
    with Session(engine) as session, session.begin():
        session.execute(
            update(FindingRow).where(FindingRow.name.in_(names)).values(published_at=at)
        )


def _names(findings: list[FindingView]) -> set[str | None]:
    return {f.name for f in findings}


def test_new_changed_and_already_published(engine: Engine) -> None:
    store = FindingStore(engine)
    store.apply(REPO, DiffResult(produced=[_vuln("a"), _vuln("b"), _vuln("c")]), now=T0)
    _publish(engine, T0 + DAY, "a", "b")
    changed = [_vuln("a"), _vuln("b", "GHSA-1", "GHSA-2"), _vuln("c")]
    store.apply(REPO, DiffResult(produced=changed), now=T0 + 2 * DAY)
    result = due(store.findings(now=T0 + 2 * DAY))
    assert _names(result.new) == {"b", "c"}
    assert (result.resolved, result.quiet) == ([], [])


def test_suppressed_findings_are_never_due_and_return_when_lifted(engine: Engine) -> None:
    store = FindingStore(engine)
    store.apply(REPO, DiffResult(produced=[_vuln("a")]), now=T0)
    [finding] = store.findings(now=T0)
    store.suppress(finding.id, SuppressionKind.IGNORE_PACKAGE, now=T0)
    assert due(store.findings(now=T0)).new == []
    store.unsuppress(finding.id)
    assert _names(due(store.findings(now=T0)).new) == {"a"}


def test_a_snooze_that_runs_out_after_publishing_resurfaces_once(engine: Engine) -> None:
    store = FindingStore(engine)
    store.apply(REPO, DiffResult(produced=[_vuln("a")]), now=T0)
    _publish(engine, T0, "a")
    [finding] = store.findings(now=T0)
    store.suppress(finding.id, SuppressionKind.SNOOZE, now=T0 + DAY, days=30)
    assert due(store.findings(now=T0 + 10 * DAY)).new == []
    assert _names(due(store.findings(now=T0 + 31 * DAY)).new) == {"a"}
    _publish(engine, T0 + 32 * DAY, "a")
    assert due(store.findings(now=T0 + 33 * DAY)).new == []


def test_resolutions_are_reported_only_for_findings_a_reader_saw(engine: Engine) -> None:
    store = FindingStore(engine)
    store.apply(REPO, DiffResult(produced=[_vuln("seen"), _vuln("unseen")]), now=T0)
    _publish(engine, T0, "seen")
    store.apply(REPO, DiffResult(), now=T0 + DAY)
    result = due(store.findings(include_resolved=True, now=T0 + DAY))
    assert (_names(result.resolved), _names(result.quiet), result.new) == (
        {"seen"},
        {"unseen"},
        [],
    )


def test_untracked_repos_are_never_due(engine: Engine) -> None:
    store = FindingStore(engine)
    store.apply(REPO, DiffResult(produced=[_vuln("a")]), now=T0)
    Catalog(engine).untrack(REPO)
    assert due(store.findings(identity=REPO, now=T0)).new == []
