from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from dormouse.check.models import Severity
from dormouse.contract.snapshot import (
    Producer,
    RefRung,
    RepoInfo,
    Snapshot,
    SnapshotWarning,
)
from dormouse.db.catalog import RepoSummary
from dormouse.db.findings import FindingView, Suppression, SuppressionKind
from dormouse.notify.build import (
    Feed,
    FeedState,
    build_alert,
    build_baseline,
    build_digest,
)
from dormouse.notify.kinds import DigestKind
from dormouse.notify.model import Block
from dormouse.report import RepoReport, text_block

NOW = datetime(2026, 6, 1, tzinfo=UTC)
EARLIER = NOW - timedelta(days=7)
APP = "gitlab.example.com/example-org/app"
API = "gitlab.example.com/example-org/api"
NEW = "gitlab.example.com/example-org/new"


def _repo(identity: str, *, introduced: bool = True, missing: bool = False) -> RepoSummary:
    return RepoSummary(
        identity=identity,
        name=identity.rsplit("/", 1)[1],
        remote_url=None,
        tracked=True,
        category="work",
        path=None if missing else f"/code/{identity}",
        missing=missing,
        locations=[],
        first_seen_at=EARLIER,
        last_scanned_at=NOW,
        category_slug="work",
        findings_checked_at=NOW,
        introduced_at=EARLIER if introduced else None,
    )


_IDS = iter(range(1, 1000))


def _finding(
    repo: str,
    type_: str,
    name: str | None,
    severity: Severity,
    details: dict[str, Any],
    **changes: Any,
) -> FindingView:
    view = FindingView(
        id=next(_IDS),
        repo=repo,
        type=type_,
        key=f"{name}|{type_}",
        ecosystem="npm" if name else None,
        name=name,
        severity=severity,
        details=details,
        baseline=False,
        first_seen_at=NOW,
        last_seen_at=NOW,
        resolved_at=None,
        changed_at=NOW,
        change_summary="new",
        suppressed_by=None,
    )
    return replace(view, **changes)


def _vuln(repo: str, name: str, severity: Severity, **changes: Any) -> FindingView:
    details = {
        "versions": ["1.0.0"],
        "advisories": [{"id": "GHSA-1", "severity": str(severity)}],
        "fix": {"1.0.0": "1.0.1"},
        "dev_only": False,
    }
    return _finding(repo, "vuln", name, severity, details, **changes)


def _bump(repo: str, name: str, **changes: Any) -> FindingView:
    details = {
        "current": "2.7.0",
        "latest": "3.5.0",
        "level": "major",
        "majors_behind": 1,
        "constraint": "^2.6.0",
        "manifest": "package.json",
        "link": "https://github.com/vuejs/core",
    }
    return _finding(repo, "bump-constraint", name, Severity.LOW, details, **changes)


def _lockfile(repo: str, count: int, command: str) -> FindingView:
    details = {"count": count, "command": command, "lockfile": "x.lock"}
    return _finding(repo, "bump-lockfile", None, Severity.LOW, details)


def _snapshot(identity: str, *, fetched: datetime | None, warnings: int = 0) -> Snapshot:
    return Snapshot(
        producer=Producer(name="dormouse", version="0.1.0"),
        repo=RepoInfo(
            identity=identity, remote_url=None, ref_name="origin/main", ref_rung=RefRung.ORIGIN_HEAD
        ),
        sha="0" * 40,
        last_commit_at=EARLIER,
        last_fetch_at=fetched,
        scanned_at=NOW,
        manifests=[],
        usages=[],
        warnings=[
            SnapshotWarning(code="invalid-json", path="p.json", message="bad")
            for _ in range(warnings)
        ],
    )


def _state(repos: list[RepoSummary], findings: list[FindingView], **kw: Any) -> FeedState:
    return FeedState(feed=Feed("work", "work", 1, repos), findings=findings, **kw)


def _text(blocks: list[Block]) -> str:
    return "\n".join(text_block(b) for b in blocks)


PUBLISHED = {"published_at": EARLIER, "changed_at": EARLIER - timedelta(days=1)}


def test_digest_groups_per_package_most_urgent_first_with_health() -> None:
    findings = [
        _vuln(APP, "axios", Severity.HIGH),
        _vuln(API, "axios", Severity.CRITICAL),
        _vuln(API, "lodash", Severity.MODERATE, baseline=True),
        _bump(APP, "vue"),
        _lockfile(APP, 14, "composer update"),
        _lockfile(APP, 9, "npm update"),
        _vuln(API, "old", Severity.HIGH, **PUBLISHED),
        _vuln(APP, "gone", Severity.LOW, resolved_at=NOW, published_at=EARLIER),
        _vuln(APP, "neverseen", Severity.LOW, resolved_at=NOW),
        _vuln(NEW, "notyet", Severity.CRITICAL),
    ]
    alerted = [_vuln(APP, "minimist", Severity.CRITICAL, published_at=NOW)]
    state = _state(
        [_repo(APP), _repo(API, missing=True), _repo(NEW, introduced=False)],
        findings,
        snapshots={
            APP: _snapshot(APP, fetched=NOW - timedelta(days=40), warnings=2),
            API: _snapshot(API, fetched=NOW),
        },
        alerted=alerted,
        last_checked=NOW,
    )
    draft = build_digest(state, now=NOW)
    assert draft.kind == DigestKind.DIGEST
    assert draft.title == (
        "work: 1 critical, 1 high, 1 moderate, 1 constraint bump, 1 resolved across 2 repos"
    )
    assert _text(draft.blocks) == (
        "  Security:\n"
        "    CRITICAL axios in 2 repos\n"
        "      example-org/api: axios 1.0.0 -> 1.0.1: 1 advisory (1 critical)\n"
        "      example-org/app: axios 1.0.0 -> 1.0.1: 1 advisory (1 high)\n"
        "    MODERATE example-org/api: lodash 1.0.0 -> 1.0.1: 1 advisory (1 moderate)"
        " (first evaluated)\n"
        "  Constraint bumps:\n"
        "    example-org/app: vue 2.7.0 -> 3.5.0 (major, 1 major behind); constraint ^2.6.0"
        " in package.json <https://github.com/vuejs/core>\n"
        "  Lockfile refresh:\n"
        "    example-org/app: 14 via `composer update`, 9 via `npm update`\n"
        "  Alerted since the last digest:\n"
        "    CRITICAL example-org/app: minimist 1.0.0 -> 1.0.1: 1 advisory (1 critical)\n"
        "  Resolved since the last digest:\n"
        "    example-org/app: gone 1.0.0 -> 1.0.1: 1 advisory (1 low)\n"
        "\n"
        "== Health\n"
        "  Stale refs:\n"
        "    example-org/app: as of last fetch: 2026-04-22 ⚠ stale\n"
        "  Parse warnings:\n"
        "    example-org/app: 2 parse warnings\n"
        "  Missing repos:\n"
        "    example-org/api\n"
        "  Still open:\n"
        "    example-org/api: 1 open from earlier digests\n"
        "  Last checked: 2026-06-01 00:00 UTC\n"
    )
    by_name = {f.name: f.id for f in findings}
    reported = {"axios", "lodash", "vue", None}  # None: the two lockfile summaries
    assert set(draft.finding_ids) == {f.id for f in findings if f.name in reported}
    assert set(draft.resolved_ids) == {by_name["gone"], by_name["neverseen"]}
    assert by_name["notyet"] not in draft.finding_ids  # its baseline has not gone out
    assert (draft.max_severity, draft.empty) == (Severity.CRITICAL, False)
    assert draft.counts["alerted"] == 1


def test_an_empty_digest_is_flagged_and_titled() -> None:
    state = _state([_repo(APP)], [_vuln(APP, "old", Severity.HIGH, **PUBLISHED)])
    draft = build_digest(state, now=NOW)
    assert (draft.empty, draft.title, draft.finding_ids) == (True, "work: nothing new", [])


def test_suppressed_findings_are_not_in_a_digest() -> None:
    hidden = Suppression(1, SuppressionKind.SNOOZE, NOW + timedelta(days=9), NOW)
    state = _state([_repo(APP)], [_vuln(APP, "axios", Severity.HIGH, suppressed_by=hidden)])
    assert build_digest(state, now=NOW).empty


def test_alert_takes_new_findings_at_the_threshold_but_never_baseline_ones() -> None:
    findings = [
        _vuln(APP, "axios", Severity.CRITICAL),
        _vuln(APP, "lodash", Severity.HIGH),
        _vuln(APP, "late", Severity.CRITICAL, baseline=True),
        _vuln(NEW, "notyet", Severity.CRITICAL),
        _vuln(APP, "told", Severity.CRITICAL, **PUBLISHED),
        _vuln(APP, "worse", Severity.CRITICAL, baseline=True, published_at=EARLIER),
    ]
    state = _state([_repo(APP), _repo(NEW, introduced=False)], findings)
    draft = build_alert(state, Severity.CRITICAL)
    assert draft is not None
    assert draft.title == "work alert: 2 critical across 1 repo"
    assert draft.finding_ids == [findings[0].id, findings[5].id]
    high = build_alert(state, Severity.HIGH)
    assert high is not None
    assert high.finding_ids == [findings[0].id, findings[1].id, findings[5].id]
    assert build_alert(state, "off") is None
    assert build_alert(_state([_repo(APP)], [findings[1]]), Severity.CRITICAL) is None


def test_baseline_covers_diffed_repos_not_yet_introduced_and_marks_all_shown() -> None:
    shown = [_vuln(NEW, "axios", Severity.HIGH, baseline=False), _bump(NEW, "vue")]
    resolved = _vuln(NEW, "gone", Severity.LOW, resolved_at=NOW)
    reports = [
        RepoReport(NEW, Block(f"{NEW} [work] dormant"), shown),
        RepoReport(APP, Block(f"{APP} [work] dormant"), []),
    ]
    undiffed = replace(_repo(API, introduced=False), findings_checked_at=None)
    state = _state([_repo(APP), _repo(NEW, introduced=False), undiffed], [*shown, resolved])
    draft = build_baseline(state, reports)
    assert draft is not None
    assert draft.kind == DigestKind.BASELINE
    assert draft.title == "work: baseline for example-org/new: 1 high, 1 constraint bump"
    assert draft.introduced == [NEW]
    assert draft.finding_ids == sorted(f.id for f in shown)
    assert draft.resolved_ids == [resolved.id]
    assert [b.heading for b in draft.blocks] == [f"{NEW} [work] dormant"]
    assert build_baseline(_state([_repo(APP)], []), reports) is None
