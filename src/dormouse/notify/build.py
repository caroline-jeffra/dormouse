"""Digest drafts for one feed: baseline, alert and digest. Pure: inputs in, a draft out.

Every finding a draft shows is listed in ``finding_ids`` and marked published with it, so a
reader is told about each finding once (again only after it changes). A repo appears in
alerts and digests only after its baseline went out; until then the baseline covers it.
"""

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime

from dormouse.check.models import Severity
from dormouse.contract.snapshot import Snapshot
from dormouse.db.catalog import RepoSummary
from dormouse.db.findings import FindingView
from dormouse.notify.kinds import DigestKind
from dormouse.notify.model import Block, DigestDraft, Line, Section
from dormouse.notify.select import Due, due
from dormouse.render import describe
from dormouse.report import RepoReport, bump_line, eol_rollup, staleness

_ORDER = (Severity.CRITICAL, Severity.HIGH, Severity.MODERATE, Severity.LOW)
_BUMPS = {"bump-constraint", "bump-lockfile", "bump-image"}
FIRST_EVALUATED = "first evaluated"
"""Label for a baseline finding that could only be evaluated after the repo's baseline."""


@dataclass(frozen=True)
class Feed:
    slug: str
    name: str
    category_id: int | None
    repos: list[RepoSummary]


@dataclass(frozen=True)
class FeedState:
    """Everything one feed's drafts are built from, read from the database by the caller."""

    feed: Feed
    findings: list[FindingView]
    """Every finding of the feed's tracked repos, resolved ones included."""
    snapshots: dict[str, Snapshot | None] = field(default_factory=dict)
    alerted: list[FindingView] = field(default_factory=list)
    """Findings that alerts in this feed published since its last digest."""
    last_checked: datetime | None = None
    stale_ref_days: int = 30


def short(identity: str) -> str:
    """``host/group/repo`` without the host, which every repo in a feed tends to share."""
    return identity.split("/", 1)[1] if identity.count("/") >= 2 else identity


def _rank(severity: Severity) -> int:
    return _ORDER.index(severity)


def _worst(findings: Iterable[FindingView]) -> Severity | None:
    return min((f.severity for f in findings), key=_rank, default=None)


def _introduced(state: FeedState) -> set[str]:
    return {r.identity for r in state.feed.repos if r.introduced_at is not None}


def _due_in(state: FeedState, repos: set[str]) -> Due:
    return due([f for f in state.findings if f.repo in repos])


def _summary(findings: list[FindingView], extra: Iterable[str] = ()) -> str:
    severities = Counter(f.severity for f in findings if f.type not in _BUMPS)
    parts = [f"{severities[s]} {s}" for s in _ORDER if severities[s]]
    bumps = sum(1 for f in findings if f.type == "bump-constraint")
    if bumps:
        parts.append(f"{bumps} constraint bump{'' if bumps == 1 else 's'}")
    return ", ".join([*parts, *extra])


def _repo_count(findings: Iterable[FindingView]) -> str:
    repos = {f.repo for f in findings}
    return f"across {len(repos)} repo{'' if len(repos) == 1 else 's'}"


# Baseline


def build_baseline(state: FeedState, reports: list[RepoReport]) -> DigestDraft | None:
    """The state report for repos diffed at least once whose baseline has not gone out."""
    pending = {
        r.identity
        for r in state.feed.repos
        if r.introduced_at is None and r.findings_checked_at is not None
    }
    chosen = [r for r in reports if r.identity in pending]
    if not chosen:
        return None
    shown = [f for r in chosen for f in r.shown]
    resolved = [
        f
        for f in state.findings
        if f.repo in pending and not f.open and f.resolution_published_at is None
    ]
    names = ", ".join(short(r.identity) for r in chosen)
    summary = _summary(shown) or "nothing to report"
    return DigestDraft(
        kind=DigestKind.BASELINE,
        feed=state.feed.slug,
        feed_name=state.feed.name,
        category_id=state.feed.category_id,
        title=f"{state.feed.name}: baseline for {names}: {summary}",
        blocks=[r.block for r in chosen],
        finding_ids=sorted(f.id for f in shown),
        resolved_ids=sorted(f.id for f in resolved),
        introduced=sorted(pending & {r.identity for r in chosen}),
        max_severity=_worst(shown),
        counts=_counts(shown, resolved=0, alerted=0),
    )


def _counts(shown: list[FindingView], *, resolved: int, alerted: int) -> dict[str, int]:
    by_severity = Counter(str(f.severity) for f in shown)
    return {"new": len(shown), "resolved": resolved, "alerted": alerted, **by_severity}


# Alert


def build_alert(state: FeedState, threshold: Severity | str) -> DigestDraft | None:
    """New findings at or above ``threshold``, right after a check; None when there are none.

    Baseline findings first evaluated after the baseline went out are never alerts: they
    existed before the repo was tracked. Once published, a baseline finding that changes is
    news like any other.
    """
    if threshold == "off":
        return None
    floor = _rank(Severity(threshold))
    new = [
        f
        for f in _due_in(state, _introduced(state)).new
        if _rank(f.severity) <= floor and not _late_baseline(f)
    ]
    if not new:
        return None
    lines = tuple(_finding_line(f) for f in _by_urgency(new))
    return DigestDraft(
        kind=DigestKind.ALERT,
        feed=state.feed.slug,
        feed_name=state.feed.name,
        category_id=state.feed.category_id,
        title=f"{state.feed.name} alert: {_summary(new)} {_repo_count(new)}",
        blocks=[Block(None, sections=(Section("Needs attention now", lines),))],
        finding_ids=sorted(f.id for f in new),
        max_severity=_worst(new),
        counts=_counts(new, resolved=0, alerted=0),
    )


def _by_urgency(findings: Iterable[FindingView]) -> list[FindingView]:
    return sorted(findings, key=lambda f: (_rank(f.severity), f.name or "", f.repo, f.key))


def _late_baseline(finding: FindingView) -> bool:
    """Existed before the repo's baseline but was first evaluated after it went out."""
    return finding.baseline and finding.published_at is None


def _label(finding: FindingView) -> str:
    return f" ({FIRST_EVALUATED})" if _late_baseline(finding) else ""


def _finding_line(finding: FindingView) -> Line:
    return Line(f"{short(finding.repo)}: {describe(finding)}{_label(finding)}", finding.severity)


# Digest


def build_digest(state: FeedState, *, now: datetime) -> DigestDraft:
    """What changed in the feed since its last digest; ``empty`` when nothing did."""
    introduced = _introduced(state)
    result = _due_in(state, introduced)
    new = result.new
    by_type: dict[str, list[FindingView]] = defaultdict(list)
    for finding in _by_urgency(new):
        by_type[finding.type].append(finding)
    sections = [
        Section("Security", tuple(_security(by_type["vuln"]))),
        Section("End of life and drift", tuple(_eol_and_drift(by_type))),
        Section(
            "Constraint bumps",
            tuple(
                Line(f"{short(f.repo)}: {describe(f)}", link=bump_line(f).link)
                for f in sorted(by_type["bump-constraint"], key=lambda f: (f.repo, f.key))
            ),
        ),
        Section("Lockfile refresh", tuple(_lockfiles(by_type["bump-lockfile"]))),
        Section(
            "Images",
            tuple(_finding_line(f) for f in by_type["unpinned"] + by_type["bump-image"]),
        ),
        Section(
            "Alerted since the last digest",
            tuple(_finding_line(f) for f in _by_urgency(state.alerted)),
        ),
        Section(
            "Resolved since the last digest",
            tuple(Line(f"{short(f.repo)}: {describe(f)}") for f in _by_urgency(result.resolved)),
        ),
    ]
    body = Block(None, sections=tuple(s for s in sections if s.lines))
    health = _health(state, introduced, now=now)
    empty = not (new or result.resolved or state.alerted)
    extra = [f"{len(result.resolved)} resolved"] if result.resolved else []
    summary = _summary(new, extra)
    title = f"{state.feed.name}: " + (
        f"{summary} {_repo_count([*new, *result.resolved])}" if summary else "nothing new"
    )
    return DigestDraft(
        kind=DigestKind.DIGEST,
        feed=state.feed.slug,
        feed_name=state.feed.name,
        category_id=state.feed.category_id,
        title=title,
        blocks=[body, health],
        finding_ids=sorted(f.id for f in new),
        resolved_ids=sorted(f.id for f in [*result.resolved, *result.quiet]),
        max_severity=_worst(new),
        counts=_counts(new, resolved=len(result.resolved), alerted=len(state.alerted)),
        empty=empty,
    )


def _security(vulns: list[FindingView]) -> Iterable[Line]:
    """One entry per package, listing every repo it affects, most severe first."""
    by_package: dict[tuple[str | None, str | None], list[FindingView]] = defaultdict(list)
    for finding in vulns:
        by_package[(finding.ecosystem, finding.name)].append(finding)
    groups = sorted(
        by_package.values(), key=lambda g: (_rank(_worst(g) or Severity.LOW), g[0].name or "")
    )
    for group in groups:
        if len(group) == 1:
            yield _finding_line(group[0])
            continue
        worst = _worst(group)
        children = tuple(Line(f"{short(f.repo)}: {describe(f)}{_label(f)}") for f in group)
        yield Line(f"{group[0].name} in {len(group)} repos", worst, children=children)


def _eol_and_drift(by_type: dict[str, list[FindingView]]) -> Iterable[Line]:
    per_repo: dict[str, list[FindingView]] = defaultdict(list)
    for finding in by_type["eol"]:
        per_repo[finding.repo].append(finding)
    for repo, group in sorted(per_repo.items()):
        for line in eol_rollup(group):
            yield Line(f"{short(repo)}: {line.text}", line.severity)
    yield from (_finding_line(f) for f in by_type["runtime-drift"])


def _lockfiles(findings: list[FindingView]) -> Iterable[Line]:
    per_repo: dict[str, list[FindingView]] = defaultdict(list)
    for finding in findings:
        per_repo[finding.repo].append(finding)
    for repo, group in sorted(per_repo.items()):
        parts = ", ".join(f"{f.details['count']} via `{f.details['command']}`" for f in group)
        yield Line(f"{short(repo)}: {parts}")


def _health(state: FeedState, introduced: set[str], *, now: datetime) -> Block:
    """This feed's repos only: stale refs, parse warnings, missing repos, older open findings."""
    stale, warnings, missing, older = [], [], [], []
    for repo in sorted(state.feed.repos, key=lambda r: r.identity):
        name = short(repo.identity)
        if repo.missing:
            missing.append(Line(name))
        snapshot = state.snapshots.get(repo.identity)
        if snapshot is not None:
            label, is_stale = staleness(snapshot, state.stale_ref_days, now)
            if is_stale:
                stale.append(Line(f"{name}: {label}"))
            if snapshot.warnings:
                count = len(snapshot.warnings)
                warnings.append(Line(f"{name}: {count} parse warning{'' if count == 1 else 's'}"))
        if repo.identity in introduced:
            open_before = [
                f
                for f in state.findings
                if f.repo == repo.identity
                and f.open
                and f.suppressed_by is None
                and f.published_at is not None
                and not _is_due(f)
            ]
            if open_before:
                older.append(Line(f"{name}: {len(open_before)} open from earlier digests"))
    checked = f"{state.last_checked:%Y-%m-%d %H:%M} UTC" if state.last_checked else "never"
    sections = (
        Section("Stale refs", tuple(stale)),
        Section("Parse warnings", tuple(warnings)),
        Section("Missing repos", tuple(missing)),
        Section("Still open", tuple(older)),
        Section("Last checked", (Line(checked),), inline=True),
    )
    return Block("Health", sections=tuple(s for s in sections if s.lines))


def _is_due(finding: FindingView) -> bool:
    return bool(due([finding]).new)
