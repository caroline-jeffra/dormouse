from datetime import date, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from dormouse.check.models import EolRelease, Severity
from dormouse.contract.snapshot import Usage
from dormouse.db.catalog import Catalog, FoundRepo
from dormouse.db.engine import open_engine
from dormouse.db.findings import (
    Changes,
    FindingStore,
    NotFoundError,
    SuppressionError,
    SuppressionKind,
)
from dormouse.db.models import SuppressionRow
from dormouse.diff import diff_repo
from dormouse.diff.model import Candidate, DiffResult, FindingType
from tests.fake_state import REPO, T0, FakeState, context, package, runtime

DAY = timedelta(days=1)


@pytest.fixture
def engine(tmp_path: Path) -> Engine:
    engine = open_engine(tmp_path / "d.db")
    catalog = Catalog(engine)
    catalog.record_discovery("/code", [FoundRepo(REPO, "app", None, "/code/app", None)], now=T0)
    catalog.track(REPO, category="work", now=T0)
    return engine


def _candidate(
    key: str = "npm|axios", severity: Severity = Severity.HIGH, *material: str
) -> Candidate:
    return Candidate(
        type=FindingType.VULN,
        key=key,
        severity=severity,
        details={"versions": ["1.0.0"]},
        material=frozenset(material or {"GHSA-1"}),
        ecosystem="npm",
        name=key.split("|")[1],
    )


def _result(
    *candidates: Candidate, unknown: set[tuple[FindingType, str]] | None = None
) -> DiffResult:
    return DiffResult(produced=list(candidates), unknown=unknown or set())


def test_open_refresh_and_resolve(engine: Engine) -> None:
    store = FindingStore(engine)
    assert store.apply(REPO, _result(_candidate()), now=T0) == Changes(opened=1)
    assert store.apply(REPO, _result(_candidate()), now=T0 + DAY) == Changes(unchanged=1)
    [finding] = store.findings(now=T0)
    assert (finding.baseline, finding.first_seen_at, finding.last_seen_at) == (True, T0, T0 + DAY)
    assert finding.changed_at == T0
    assert "_material" not in finding.details
    assert store.apply(REPO, _result(), now=T0 + 2 * DAY) == Changes(resolved=1)
    assert store.findings(now=T0) == []
    [resolved] = store.findings(now=T0, include_resolved=True)
    assert resolved.resolved_at == T0 + 2 * DAY


def test_findings_after_the_first_check_are_not_baseline(engine: Engine) -> None:
    store = FindingStore(engine)
    store.apply(REPO, _result(), now=T0)
    store.apply(REPO, _result(_candidate()), now=T0 + DAY)
    [finding] = store.findings(now=T0)
    assert finding.baseline is False


def test_unknown_subjects_are_left_alone(engine: Engine) -> None:
    store = FindingStore(engine)
    store.apply(REPO, _result(_candidate()), now=T0)
    changes = store.apply(REPO, _result(unknown={(FindingType.VULN, "npm|axios")}), now=T0 + DAY)
    assert changes == Changes()
    [finding] = store.findings(now=T0)
    assert finding.last_seen_at == T0


def test_material_changes_and_severity_rises_are_news_but_losses_are_not(engine: Engine) -> None:
    store = FindingStore(engine)
    store.apply(REPO, _result(_candidate()), now=T0)
    assert store.apply(
        REPO, _result(_candidate("npm|axios", Severity.HIGH, "GHSA-1", "GHSA-2")), now=T0 + DAY
    ) == Changes(changed=1)
    [finding] = store.findings(now=T0)
    assert (finding.changed_at, finding.change_summary) == (T0 + DAY, "new: GHSA-2")
    assert store.apply(
        REPO, _result(_candidate("npm|axios", Severity.HIGH, "GHSA-2")), now=T0 + 2 * DAY
    ) == Changes(unchanged=1)
    assert store.apply(
        REPO, _result(_candidate("npm|axios", Severity.CRITICAL, "GHSA-2")), now=T0 + 3 * DAY
    ) == Changes(changed=1)
    [finding] = store.findings(now=T0)
    assert finding.change_summary == "severity high -> critical"
    assert store.apply(
        REPO, _result(_candidate("npm|axios", Severity.LOW, "GHSA-2")), now=T0 + 4 * DAY
    ) == Changes(unchanged=1)
    [finding] = store.findings(now=T0)
    assert (finding.severity, finding.changed_at) == (Severity.LOW, T0 + 3 * DAY)


def test_a_resolved_finding_that_returns_is_reopened(engine: Engine) -> None:
    store = FindingStore(engine)
    store.apply(REPO, _result(_candidate()), now=T0)
    store.apply(REPO, _result(), now=T0 + DAY)
    assert store.apply(REPO, _result(_candidate()), now=T0 + 2 * DAY) == Changes(reopened=1)
    [finding] = store.findings(now=T0)
    assert (finding.first_seen_at, finding.change_summary) == (T0, "reopened")


def test_snooze_hides_until_it_expires(engine: Engine) -> None:
    store = FindingStore(engine)
    store.apply(REPO, _result(_candidate()), now=T0)
    [finding] = store.findings(now=T0)
    store.suppress(finding.id, SuppressionKind.SNOOZE, now=T0, days=30)
    [hidden] = store.findings(now=T0 + DAY)
    assert hidden.suppressed_by is not None
    assert hidden.suppressed_by.until == T0 + 30 * DAY
    [back] = store.findings(now=T0 + 31 * DAY)
    assert back.suppressed_by is None
    with pytest.raises(SuppressionError):
        store.suppress(finding.id, SuppressionKind.SNOOZE, now=T0)


def test_ignore_version_resurfaces_when_something_new_arrives(engine: Engine) -> None:
    store = FindingStore(engine)
    store.apply(REPO, _result(_candidate()), now=T0)
    [finding] = store.findings(now=T0)
    store.suppress(finding.id, SuppressionKind.IGNORE_VERSION, now=T0)
    store.apply(REPO, _result(_candidate()), now=T0 + DAY)
    assert store.findings(now=T0 + DAY)[0].suppressed_by is not None
    store.apply(
        REPO, _result(_candidate("npm|axios", Severity.HIGH, "GHSA-1", "GHSA-9")), now=T0 + 2 * DAY
    )
    assert store.findings(now=T0 + 2 * DAY)[0].suppressed_by is None


def test_ignore_version_resurfaces_on_a_severity_raise_but_not_a_drop(engine: Engine) -> None:
    store = FindingStore(engine)
    store.apply(REPO, _result(_candidate(severity=Severity.MODERATE)), now=T0)
    [finding] = store.findings(now=T0)
    store.suppress(finding.id, SuppressionKind.IGNORE_VERSION, now=T0)
    store.apply(REPO, _result(_candidate(severity=Severity.LOW)), now=T0 + DAY)
    assert store.findings(now=T0 + DAY)[0].suppressed_by is not None
    store.apply(REPO, _result(_candidate(severity=Severity.MODERATE)), now=T0 + 2 * DAY)
    assert store.findings(now=T0 + 2 * DAY)[0].suppressed_by is not None
    store.apply(REPO, _result(_candidate(severity=Severity.HIGH)), now=T0 + 3 * DAY)
    assert store.findings(now=T0 + 3 * DAY)[0].suppressed_by is None


def test_ignore_package_hides_every_finding_about_it_and_unsuppress_restores(
    engine: Engine,
) -> None:
    store = FindingStore(engine)
    bump = Candidate(
        type=FindingType.BUMP_CONSTRAINT,
        key="npm|axios|package.json",
        severity=Severity.LOW,
        details={},
        ecosystem="npm",
        name="axios",
    )
    lockfile = Candidate(
        type=FindingType.BUMP_LOCKFILE, key="package-lock.json", severity=Severity.LOW, details={}
    )
    store.apply(REPO, _result(_candidate(), bump, lockfile), now=T0)
    vuln = next(f for f in store.findings(now=T0) if f.type == "vuln")
    store.suppress(vuln.id, SuppressionKind.IGNORE_PACKAGE, now=T0)
    hidden = {f.type for f in store.findings(now=T0) if f.suppressed_by}
    assert hidden == {"vuln", "bump-constraint"}
    lock = next(f for f in store.findings(now=T0) if f.type == "bump-lockfile")
    with pytest.raises(SuppressionError):
        store.suppress(lock.id, SuppressionKind.IGNORE_PACKAGE, now=T0)
    assert store.unsuppress(vuln.id) == 1
    assert all(f.suppressed_by is None for f in store.findings(now=T0))
    with pytest.raises(NotFoundError):
        store.unsuppress(9999)


# Churn replay: realistic rounds through the real diff rules must never resolve and reopen.


def _world() -> tuple[FakeState, list[Usage]]:
    state = FakeState()
    state.add_package("npm", "axios", "1.0.0", "1.1.0", "1.2.0")
    state.add_package("npm", "vue", "2.7.0", "3.0.0")
    state.add_answer("npm", "axios", "1.0.0", "GHSA-1")
    state.add_advisory("GHSA-1", Severity.HIGH, fixed="1.2.0")
    state.releases["php"] = [
        EolRelease(
            product="php", cycle="7.4", eol_from=date(2022, 11, 28), is_eol=True, fetched_at=T0
        )
    ]
    state.identifiers = {"pkg:docker/library/php": "php"}
    usages = [
        package("axios", "1.0.0", constraint="^1.0.0"),
        package("vue", "2.7.0", constraint="^2.6.0"),
        runtime("php", version="7.4"),
    ]
    return state, usages


def test_churn_replay_has_no_spurious_resolve_reopen_pairs(engine: Engine) -> None:
    store = FindingStore(engine)
    state, usages = _world()

    def round_(n: int) -> Changes:
        return store.apply(REPO, diff_repo(context(usages, state)), now=T0 + n * DAY)

    # 1. baseline: vuln axios, constraint bump vue, lockfile refresh (axios), php EOL
    assert round_(1) == Changes(opened=4)
    # 2. a new vue release: the bump's target moves
    state.add_package("npm", "vue", "2.7.0", "3.0.0", "3.1.0")
    assert round_(2) == Changes(changed=1, unchanged=3)
    # 3. a new advisory for the version in use
    state.add_answer("npm", "axios", "1.0.0", "GHSA-1", "GHSA-2")
    state.add_advisory("GHSA-2", Severity.MODERATE, fixed="1.1.0")
    assert round_(3) == Changes(changed=1, unchanged=3)
    # 4. a partial upgrade to a version that is still affected
    usages[0] = package("axios", "1.1.0", constraint="^1.0.0")
    state.add_answer("npm", "axios", "1.1.0", "GHSA-1")
    assert round_(4) == Changes(unchanged=4)
    # 5. the advisory is re-scored upwards
    state.add_advisory("GHSA-1", Severity.CRITICAL, fixed="1.2.0")
    assert round_(5) == Changes(changed=1, unchanged=3)
    # 6. OSV outage: the version's answer is missing, so the vuln is unknown, not resolved
    del state.answers[("npm", "axios", "1.1.0")]
    assert round_(6) == Changes(unchanged=3)
    findings = store.findings(now=T0, include_resolved=True)
    assert len(findings) == 4
    assert all(f.resolved_at is None for f in findings)


def _vuln_world(severity: Severity) -> tuple[FakeState, list[Usage]]:
    state = FakeState()
    state.add_package("npm", "axios", "1.0.0", "1.2.0")
    state.add_answer("npm", "axios", "1.0.0", "GHSA-1")
    state.add_advisory("GHSA-1", severity, fixed="1.2.0")
    return state, [package("axios")]


def test_an_advisory_rescored_downwards_is_not_news_and_stays_ignored(engine: Engine) -> None:
    store = FindingStore(engine)
    state, usages = _vuln_world(Severity.HIGH)
    store.apply(REPO, diff_repo(context(usages, state)), now=T0)
    [finding] = store.findings(now=T0)
    store.suppress(finding.id, SuppressionKind.IGNORE_VERSION, now=T0)
    state.add_advisory("GHSA-1", Severity.MODERATE, fixed="1.2.0")
    changes = store.apply(REPO, diff_repo(context(usages, state)), now=T0 + DAY)
    assert changes == Changes(unchanged=1)
    [after] = store.findings(now=T0 + DAY)
    assert (after.severity, after.changed_at) == (Severity.MODERATE, T0)
    assert after.suppressed_by is not None


def test_an_advisory_rescored_upwards_is_still_news(engine: Engine) -> None:
    store = FindingStore(engine)
    state, usages = _vuln_world(Severity.MODERATE)
    store.apply(REPO, diff_repo(context(usages, state)), now=T0)
    state.add_advisory("GHSA-1", Severity.CRITICAL, fixed="1.2.0")
    changes = store.apply(REPO, diff_repo(context(usages, state)), now=T0 + DAY)
    assert changes == Changes(changed=1)
    [after] = store.findings(now=T0 + DAY)
    assert (after.changed_at, after.change_summary) == (T0 + DAY, "severity moderate -> critical")


def test_rows_stored_with_severity_in_their_material_stay_quiet_and_ignored(
    engine: Engine,
) -> None:
    store = FindingStore(engine)
    legacy = _candidate("npm|axios", Severity.HIGH, "GHSA-1", "severity:high")
    store.apply(REPO, _result(legacy), now=T0)
    [finding] = store.findings(now=T0)
    store.suppress(finding.id, SuppressionKind.IGNORE_VERSION, now=T0)
    state, usages = _vuln_world(Severity.MODERATE)
    changes = store.apply(REPO, diff_repo(context(usages, state)), now=T0 + DAY)
    assert changes == Changes(unchanged=1)
    [after] = store.findings(now=T0 + DAY)
    assert after.changed_at == T0
    assert after.suppressed_by is not None


def test_untracked_repos_findings_are_hidden_but_kept(engine: Engine) -> None:
    store = FindingStore(engine)
    store.apply(REPO, _result(_candidate()), now=T0)
    Catalog(engine).untrack(REPO)
    assert store.findings(now=T0) == []
    [kept] = store.findings(identity=REPO, now=T0)
    assert (kept.open, kept.tracked) == (True, False)
    Catalog(engine).track(REPO, category="work", now=T0 + DAY)
    changes = store.apply(REPO, _result(_candidate(), _candidate("npm|vue")), now=T0 + DAY)
    assert changes == Changes(opened=1, unchanged=1)
    by_key = {f.key: f for f in store.findings(now=T0 + DAY)}
    assert by_key["npm|axios"].tracked is True
    assert by_key["npm|vue"].baseline is False


def test_subjects_unknown_on_the_baseline_check_stay_baseline_when_they_arrive(
    engine: Engine,
) -> None:
    store = FindingStore(engine)
    unknown = {(FindingType.VULN, "npm|axios")}
    store.apply(REPO, _result(_candidate("npm|vue"), unknown=unknown), now=T0)
    store.apply(REPO, _result(_candidate("npm|vue"), unknown=unknown), now=T0 + DAY)
    changes = store.apply(
        REPO,
        _result(_candidate("npm|vue"), _candidate(), _candidate("npm|lodash")),
        now=T0 + 2 * DAY,
    )
    assert changes == Changes(opened=2, unchanged=1)
    baseline = {f.key: f.baseline for f in store.findings(now=T0)}
    assert baseline == {"npm|vue": True, "npm|axios": True, "npm|lodash": False}
    assert store.apply(
        REPO,
        _result(_candidate("npm|vue"), _candidate(), _candidate("npm|lodash")),
        now=T0 + 3 * DAY,
    ) == Changes(unchanged=3)


def test_a_pending_subject_that_resolves_absent_is_no_longer_pending(engine: Engine) -> None:
    store = FindingStore(engine)
    store.apply(REPO, _result(unknown={(FindingType.VULN, "npm|axios")}), now=T0)
    store.apply(REPO, _result(), now=T0 + DAY)  # evaluated: clean
    store.apply(REPO, _result(_candidate()), now=T0 + 2 * DAY)
    [finding] = store.findings(now=T0)
    assert finding.baseline is False


def test_pending_baseline_subjects_expire_after_thirty_days(engine: Engine) -> None:
    store = FindingStore(engine)
    unknown = {(FindingType.VULN, "npm|axios")}
    store.apply(REPO, _result(unknown=unknown), now=T0)
    store.apply(REPO, _result(unknown=unknown), now=T0 + 10 * DAY)
    store.apply(REPO, _result(_candidate()), now=T0 + 31 * DAY)
    [finding] = store.findings(now=T0)
    assert finding.baseline is False


def _vuln(*advisories: tuple[str, list[str]]) -> Candidate:
    """A vuln candidate whose kept ids are the first of each (id, aliases) pair."""
    return Candidate(
        type=FindingType.VULN,
        key="PyPI|jinja2",
        severity=Severity.HIGH,
        details={
            "versions": ["2.10"],
            "advisories": [{"id": i, "aliases": a, "severity": "high"} for i, a in advisories],
        },
        material=frozenset(i for i, _ in advisories),
        ecosystem="PyPI",
        name="jinja2",
    )


def test_a_kept_id_flipping_within_an_alias_group_is_not_news(engine: Engine) -> None:
    store = FindingStore(engine)
    store.apply(REPO, _result(_vuln(("PYSEC-1", ["CVE-1"]))), now=T0)
    [finding] = store.findings(now=T0)
    store.suppress(finding.id, SuppressionKind.IGNORE_VERSION, now=T0)
    flipped = _vuln(("GHSA-1", ["CVE-1", "PYSEC-1"]))
    assert store.apply(REPO, _result(flipped), now=T0 + DAY) == Changes(unchanged=1)
    more_aliases = _vuln(("GHSA-1", ["CVE-1", "PYSEC-1", "CVE-9"]))
    assert store.apply(REPO, _result(more_aliases), now=T0 + 2 * DAY) == Changes(unchanged=1)
    [finding] = store.findings(now=T0 + 2 * DAY)
    assert finding.suppressed_by is not None
    assert finding.changed_at == T0


def test_a_genuinely_new_advisory_is_news_and_lifts_ignore_version(engine: Engine) -> None:
    store = FindingStore(engine)
    store.apply(REPO, _result(_vuln(("GHSA-1", ["CVE-1"]))), now=T0)
    [finding] = store.findings(now=T0)
    store.suppress(finding.id, SuppressionKind.IGNORE_VERSION, now=T0)
    both = _vuln(("GHSA-1", ["CVE-1"]), ("GHSA-2", ["CVE-2"]))
    assert store.apply(REPO, _result(both), now=T0 + DAY) == Changes(changed=1)
    [finding] = store.findings(now=T0 + DAY)
    assert (finding.change_summary, finding.suppressed_by) == ("new: GHSA-2", None)


def test_rows_and_ignores_from_before_alias_tracking_stay_quiet(engine: Engine) -> None:
    store = FindingStore(engine)
    store.apply(REPO, _result(_vuln(("PYSEC-1", ["GHSA-1"]))), now=T0)
    [finding] = store.findings(now=T0)
    store.suppress(finding.id, SuppressionKind.IGNORE_VERSION, now=T0)
    with Session(engine) as session, session.begin():
        for row in session.scalars(select(SuppressionRow)):
            row.version_snapshot = {"material": ["PYSEC-1"], "severity": "high"}
    flipped = _vuln(("GHSA-1", ["PYSEC-1"]))
    assert store.apply(REPO, _result(flipped), now=T0 + DAY) == Changes(unchanged=1)
    assert store.findings(now=T0 + DAY)[0].suppressed_by is not None


def test_stored_aliases_alone_can_connect_an_old_and_a_new_kept_id(engine: Engine) -> None:
    store = FindingStore(engine)
    store.apply(REPO, _result(_vuln(("PYSEC-1", ["CVE-1"]))), now=T0)
    [finding] = store.findings(now=T0)
    store.suppress(finding.id, SuppressionKind.IGNORE_VERSION, now=T0)
    # The new id shares only CVE-1 with what was stored: no news, the ignore holds.
    renamed = _vuln(("GHSA-1", ["CVE-1"]))
    assert store.apply(REPO, _result(renamed), now=T0 + DAY) == Changes(unchanged=1)
    [finding] = store.findings(now=T0 + DAY)
    assert finding.suppressed_by is not None
