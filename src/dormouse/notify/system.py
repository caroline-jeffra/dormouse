"""System news: conditions about Dormouse itself, published to the system feed on change.

Each run derives the current set of conditions (a new untracked repo, a failing source, a
package that cannot be checked...) and reconciles it with the stored notices: a condition
that appears is announced once; one that goes away is announced as recovered only for kinds
where recovery is news (a missing repo coming back, a source working again).
"""

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from dormouse.check.coverage import Bucket, bucket, package_key, public_packages
from dormouse.check.models import CheckRun, PackageState, SourceStatus, TargetStatus
from dormouse.contract.snapshot import Usage
from dormouse.db.catalog import RepoSummary
from dormouse.db.models import NoticeRow
from dormouse.db.slugs import SYSTEM
from dormouse.notify.build import short
from dormouse.notify.kinds import DigestKind
from dormouse.notify.model import Block, DigestDraft, Line, Section

FAILING_AFTER = 2
"""Consecutive failed runs before a source counts as failing (one failure is often a blip)."""


class NoticeKind(StrEnum):
    UNTRACKED_REPO = "untracked-repo"
    MISSING_REPO = "missing-repo"
    DUPLICATE_CHECKOUT = "duplicate-checkout"
    SOURCE_FAILING = "source-failing"
    INTERNAL_PACKAGE = "internal-package"
    UNRESOLVABLE_PACKAGE = "unresolvable-package"
    DOWNTIME = "downtime"


RECOVERABLE = frozenset({NoticeKind.MISSING_REPO, NoticeKind.SOURCE_FAILING})
"""Kinds whose clearing is news; the others clear quietly."""

_STARTED_TITLES = {
    NoticeKind.DOWNTIME: "Downtime",
    NoticeKind.SOURCE_FAILING: "Sources failing",
    NoticeKind.MISSING_REPO: "Missing repos",
    NoticeKind.UNTRACKED_REPO: "New untracked repos",
    NoticeKind.DUPLICATE_CHECKOUT: "Duplicate checkouts (the freshest is scanned)",
    NoticeKind.UNRESOLVABLE_PACKAGE: "Unresolvable packages (not checked)",
    NoticeKind.INTERNAL_PACKAGE: "Internal packages (not checked)",
}
_CLEARED_TITLES = {
    NoticeKind.SOURCE_FAILING: "Sources working again",
    NoticeKind.MISSING_REPO: "Repos back on disk",
}


@dataclass(frozen=True)
class Condition:
    kind: NoticeKind
    subject: str
    details: dict[str, Any] = field(default_factory=dict, compare=False, hash=False)


def completed(run: CheckRun) -> bool:
    """Whether the run finished, i.e. Dormouse was up and checking.

    Lookup or source failures do not count against it: they show Dormouse was running, and
    are reported separately (``SOURCE_FAILING``). Only completed runs feed the downtime
    notice and the digests' "Last checked" footer.
    """
    return run.finished_at is not None


def conditions(
    repos: Sequence[RepoSummary],
    usages: Sequence[Usage],
    packages: Sequence[PackageState],
    runs: Sequence[CheckRun],
    *,
    downtime: timedelta,
) -> set[Condition]:
    """The current conditions. ``runs`` is newest first; ``usages`` the tracked repos'."""
    found: set[Condition] = set()
    for repo in repos:
        if repo.missing:
            if repo.tracked:
                found.add(Condition(NoticeKind.MISSING_REPO, repo.identity))
            continue
        if not repo.tracked:
            found.add(Condition(NoticeKind.UNTRACKED_REPO, repo.identity))
        live = [loc for loc in repo.locations if not loc.missing]
        if repo.tracked and len(live) > 1:
            found.add(Condition(NoticeKind.DUPLICATE_CHECKOUT, repo.identity, {"count": len(live)}))
    found |= _package_conditions(usages, packages)
    found |= _source_conditions(runs)
    found |= _downtime(runs, downtime)
    return found


def _package_conditions(
    usages: Sequence[Usage], packages: Sequence[PackageState]
) -> set[Condition]:
    public = public_packages(usages) | {
        (p.ecosystem, p.name) for p in packages if p.status == TargetStatus.OK
    }
    unresolvable = {
        (p.ecosystem, p.name) for p in packages if p.status == TargetStatus.UNRESOLVABLE
    }
    found = set()
    for usage in usages:
        if usage.kind != "package":
            continue
        key = package_key(usage)
        where = bucket(usage, public)
        subject = f"{key[0]}:{key[1]}"
        if where == Bucket.INTERNAL:
            found.add(Condition(NoticeKind.INTERNAL_PACKAGE, subject))
        elif where == Bucket.UNRESOLVABLE or key in unresolvable:
            found.add(Condition(NoticeKind.UNRESOLVABLE_PACKAGE, subject))
    return found


def _source_conditions(runs: Sequence[CheckRun]) -> set[Condition]:
    finished = [r for r in runs if r.finished_at is not None]
    if len(finished) < FAILING_AFTER:
        return set()
    recent = finished[:FAILING_AFTER]
    sources = set.intersection(*(set(r.sources) for r in recent))
    return {
        Condition(NoticeKind.SOURCE_FAILING, source)
        for source in sources
        if all(r.sources[source] == SourceStatus.FAILED for r in recent)
    }


def _downtime(runs: Sequence[CheckRun], threshold: timedelta) -> set[Condition]:
    """The gap before the latest completed run, if the one before that was too long ago."""
    good = [(r.started_at, r.finished_at) for r in runs if completed(r) and r.finished_at]
    if len(good) < 2:
        return set()
    (started, finished), (_, previous) = good[0], good[1]
    if started - previous <= threshold:
        return set()
    subject = previous.isoformat()
    window = {"from": subject, "to": finished.isoformat()}
    return {Condition(NoticeKind.DOWNTIME, subject, window)}


@dataclass(frozen=True)
class Notice:
    id: int
    kind: NoticeKind
    subject: str
    details: dict[str, Any]


@dataclass(frozen=True)
class Pending:
    started: list[Notice]
    cleared: list[Notice]


class NoticeStore:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def reconcile(self, current: Iterable[Condition], *, now: datetime) -> Pending:
        """Record which conditions started or cleared; returns everything not yet announced."""
        wanted = {(str(c.kind), c.subject): c for c in current}
        with Session(self._engine) as session, session.begin():
            rows = {(r.kind, r.subject): r for r in session.scalars(select(NoticeRow))}
            for key, condition in wanted.items():
                row = rows.get(key)
                if row is None:
                    session.add(
                        NoticeRow(
                            kind=key[0],
                            subject=key[1],
                            details=condition.details,
                            first_seen_at=now,
                        )
                    )
                elif row.cleared_at is not None and row.cleared_published_at is None:
                    row.cleared_at = None  # back before its clearing was announced: no news
                elif row.cleared_at is not None:
                    row.cleared_at = row.published_at = row.cleared_published_at = None
                    row.first_seen_at, row.details = now, condition.details
            for key, row in rows.items():
                if key in wanted or row.cleared_at is not None:
                    continue
                row.cleared_at = now
                if NoticeKind(row.kind) not in RECOVERABLE or row.published_at is None:
                    row.cleared_published_at = now  # nothing to say about it going away
        return self.pending()

    def pending(self) -> Pending:
        with Session(self._engine) as session:
            rows = list(session.scalars(select(NoticeRow).order_by(NoticeRow.id)))
            started = [_notice(r) for r in rows if r.cleared_at is None and r.published_at is None]
            cleared = [
                _notice(r)
                for r in rows
                if r.cleared_at is not None and r.cleared_published_at is None
            ]
            return Pending(started, cleared)


def _notice(row: NoticeRow) -> Notice:
    return Notice(row.id, NoticeKind(row.kind), row.subject, dict(row.details))


def _line(notice: Notice) -> Line:
    if notice.kind == NoticeKind.DOWNTIME:
        return Line(f"Dormouse was down from {notice.details['from']} to {notice.details['to']}")
    if notice.kind == NoticeKind.DUPLICATE_CHECKOUT:
        return Line(f"{short(notice.subject)}: {notice.details.get('count', 2)} checkouts")
    if notice.kind in {NoticeKind.INTERNAL_PACKAGE, NoticeKind.UNRESOLVABLE_PACKAGE}:
        return Line(notice.subject)
    if notice.kind == NoticeKind.SOURCE_FAILING:
        return Line(f"{notice.subject} failed {FAILING_AFTER} checks in a row")
    return Line(short(notice.subject))


def build_system(pending: Pending) -> DigestDraft | None:
    if not pending.started and not pending.cleared:
        return None
    started: dict[NoticeKind, list[Notice]] = defaultdict(list)
    for notice in pending.started:
        started[notice.kind].append(notice)
    cleared: dict[NoticeKind, list[Notice]] = defaultdict(list)
    for notice in pending.cleared:
        cleared[notice.kind].append(notice)
    sections = [
        Section(title, tuple(_line(n) for n in started[kind]))
        for kind, title in _STARTED_TITLES.items()
    ] + [
        Section(title, tuple(Line(short(n.subject)) for n in cleared[kind]))
        for kind, title in _CLEARED_TITLES.items()
    ]
    parts = [
        f"{len(started[k])} {_STARTED_TITLES[k].split(' (')[0].lower()}"
        for k in _STARTED_TITLES
        if started[k]
    ] + [f"{len(cleared[k])} {_CLEARED_TITLES[k].lower()}" for k in _CLEARED_TITLES if cleared[k]]
    return DigestDraft(
        kind=DigestKind.SYSTEM,
        feed=SYSTEM,
        feed_name="system",
        category_id=None,
        title="system: " + ", ".join(parts),
        blocks=[Block(None, sections=tuple(s for s in sections if s.lines))],
        notices_started=[n.id for n in pending.started],
        notices_cleared=[n.id for n in pending.cleared],
    )
