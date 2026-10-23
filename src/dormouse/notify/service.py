"""Read what the drafts need from the database, then publish: after a check, or on schedule.

After a check: baselines first (they mark everything they show), then alerts, then system
news. A scheduled digest covers one feed, or every feed. Callers hold the run lock.
"""

from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from dormouse.check.store import StateStore
from dormouse.config import Settings
from dormouse.db.catalog import Catalog, RepoSummary
from dormouse.db.findings import FindingStore, FindingView
from dormouse.db.models import CategoryRow, DigestRow
from dormouse.db.slugs import UNCATEGORIZED
from dormouse.db.snapshots import SnapshotStore
from dormouse.notify.build import (
    Feed,
    FeedState,
    build_alert,
    build_baseline,
    build_digest,
)
from dormouse.notify.channels import Channel, Publisher, channels_from
from dormouse.notify.kinds import DigestKind
from dormouse.notify.model import DigestDraft
from dormouse.notify.render import Rendered, render
from dormouse.notify.system import NoticeStore, build_system, completed, conditions
from dormouse.report import Reporter


@dataclass
class Published:
    counts: Counter[str] = field(default_factory=Counter)
    """Digests published, by kind."""
    previews: list[Rendered] = field(default_factory=list)
    """Dry runs only: what would have been published."""


def feeds(engine: Engine, repos: Sequence[RepoSummary]) -> list[Feed]:
    """The tracked repos grouped into feeds: one per category, plus ``uncategorized``."""
    with Session(engine) as session:
        categories = {c.slug: c for c in session.scalars(select(CategoryRow))}
        by_slug: dict[str, list[RepoSummary]] = defaultdict(list)
        for repo in repos:
            if repo.tracked:
                by_slug[repo.category_slug or UNCATEGORIZED].append(repo)
        result = []
        for slug, members in sorted(by_slug.items()):
            category = categories.get(slug)
            name = category.name if category else UNCATEGORIZED
            result.append(Feed(slug, name, category.id if category else None, members))
        return result


class Notifier:
    def __init__(
        self, engine: Engine, settings: Settings, channels: Sequence[Channel] | None = None
    ) -> None:
        self._engine = engine
        self._settings = settings
        self._publisher = Publisher(
            engine, channels if channels is not None else channels_from(settings)
        )

    def after_check(self, *, now: datetime) -> Published:
        published = Published()
        for state in self._states(now=now):
            reports = Reporter(self._engine, self._settings).repo_reports(
                [
                    r
                    for r in state.feed.repos
                    if r.introduced_at is None and r.findings_checked_at is not None
                ],
                now=now,
            )
            self._publish(build_baseline(state, reports), published, now=now)
        threshold = self._settings.schedule.immediate_min_severity
        for state in self._states(now=now):  # re-read: baselines marked what they showed
            self._publish(build_alert(state, threshold), published, now=now)
        self._publish(self._system(now=now), published, now=now)
        return published

    def digests(self, *, feed: str | None, now: datetime, dry_run: bool) -> Published:
        """The scheduled digest for one feed (by slug), or for every feed."""
        published = Published()
        for state in self._states(now=now):
            if feed is not None and state.feed.slug != feed:
                continue
            draft = build_digest(state, now=now)
            if dry_run:
                published.previews.append(render(draft))
            else:
                self._publish(draft, published, now=now)
        return published

    def _publish(self, draft: DigestDraft | None, published: Published, *, now: datetime) -> None:
        if draft is None:
            return
        publish_empty = self._settings.schedule.publish_empty
        if self._publisher.publish(draft, now=now, publish_empty=publish_empty) is not None:
            published.counts[str(draft.kind)] += 1

    def _system(self, *, now: datetime) -> DigestDraft | None:
        repos = Catalog(self._engine).list_repos()
        snapshots = SnapshotStore(self._engine)
        usages = [u for r in repos if r.tracked for u in snapshots.usages(r.identity)]
        state = StateStore(self._engine)
        current = conditions(
            repos,
            usages,
            state.packages(),
            state.runs(limit=50),
            downtime=timedelta(hours=self._settings.schedule.downtime_hours),
        )
        return build_system(NoticeStore(self._engine).reconcile(current, now=now))

    def _states(self, *, now: datetime) -> list[FeedState]:
        repos = Catalog(self._engine).list_repos(tracked=True)
        findings = FindingStore(self._engine).findings(include_resolved=True, now=now)
        snapshots = SnapshotStore(self._engine)
        runs = [r for r in StateStore(self._engine).runs(limit=50) if completed(r)]
        last_checked = runs[0].finished_at if runs else None
        by_id = {f.id: f for f in findings}
        states = []
        for feed in feeds(self._engine, repos):
            members = {r.identity for r in feed.repos}
            states.append(
                FeedState(
                    feed=feed,
                    findings=[f for f in findings if f.repo in members],
                    snapshots={r.identity: snapshots.latest(r.identity) for r in feed.repos},
                    alerted=self._alerted_since_digest(feed.slug, by_id),
                    last_checked=last_checked,
                    stale_ref_days=self._settings.policy.stale_ref_days,
                )
            )
        return states

    def _alerted_since_digest(self, slug: str, by_id: dict[int, FindingView]) -> list[FindingView]:
        with Session(self._engine) as session:
            last = session.scalar(
                select(DigestRow.id)
                .where(DigestRow.feed == slug, DigestRow.kind == str(DigestKind.DIGEST))
                .order_by(DigestRow.id.desc())
                .limit(1)
            )
            query = select(DigestRow.finding_ids).where(
                DigestRow.feed == slug, DigestRow.kind == str(DigestKind.ALERT)
            )
            if last is not None:
                query = query.where(DigestRow.id > last)
            ids = {i for row in session.scalars(query) for i in row}
        return [by_id[i] for i in sorted(ids) if i in by_id]
