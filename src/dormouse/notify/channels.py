"""Channels and publishing: persist a digest once, then hand it to every channel that wants it.

Publishing is one transaction: the digest row, and the findings, resolutions, repos and
notices it reports marked as published. Delivery happens after that commit, so a channel
failing never loses or rebuilds a digest; a failed delivery is retried on the next publish.
Adding a channel means implementing ``Channel`` and listing it in the settings: no pipeline
code changes.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from dormouse.check.models import Severity
from dormouse.config import FeedChannel as FeedChannelSettings
from dormouse.config import Settings
from dormouse.db.models import DeliveryRow, DigestRow, FindingRow, NoticeRow, RepoRow
from dormouse.notify.kinds import DigestKind
from dormouse.notify.model import DigestDraft
from dormouse.notify.render import render


@dataclass(frozen=True)
class StoredDigest:
    id: int
    kind: DigestKind
    feed: str
    title: str
    html: str
    text: str
    max_severity: Severity | None
    created_at: datetime


@dataclass(frozen=True)
class DeliveryResult:
    ok: bool
    error: str | None = None


class DeliveryStatus(StrEnum):
    PENDING = "pending"
    """Recorded with the digest, before delivery: survives a crash between the two."""
    OK = "ok"
    FAILED = "failed"


class Channel(Protocol):
    name: str

    def accepts(self, digest: StoredDigest) -> bool: ...

    def deliver(self, digest: StoredDigest) -> DeliveryResult: ...


@dataclass(frozen=True)
class ChannelFilter:
    categories: frozenset[str] | None = None
    """Feed slugs (``system`` and ``uncategorized`` included); None means every feed."""
    kinds: frozenset[DigestKind] | None = None
    min_severity: Severity | None = None
    """Digests whose worst finding is below this are skipped; system digests always pass."""

    def accepts(self, digest: StoredDigest) -> bool:
        if self.categories is not None and digest.feed not in self.categories:
            return False
        if self.kinds is not None and digest.kind not in self.kinds:
            return False
        if self.min_severity is None or digest.kind == DigestKind.SYSTEM:
            return True
        worst = digest.max_severity
        return worst is not None and worst.rank >= self.min_severity.rank


class FeedChannel:
    """The Atom feed: a pull channel. Delivering only records that the feed carries it."""

    name = "feed"

    def __init__(self, selection: ChannelFilter | None = None) -> None:
        self._filter = selection or ChannelFilter()

    def accepts(self, digest: StoredDigest) -> bool:
        return self._filter.accepts(digest)

    def deliver(self, digest: StoredDigest) -> DeliveryResult:
        del digest
        return DeliveryResult(ok=True)


def channels_from(settings: Settings) -> list[Channel]:
    return [_feed(c) for c in settings.channels]


def _feed(config: FeedChannelSettings) -> Channel:
    return FeedChannel(
        ChannelFilter(
            categories=frozenset(config.categories) if config.categories is not None else None,
            kinds=frozenset(config.kinds) if config.kinds is not None else None,
            min_severity=config.min_severity,
        )
    )


def _stored(row: DigestRow) -> StoredDigest:
    return StoredDigest(
        id=row.id,
        kind=DigestKind(row.kind),
        feed=row.feed,
        title=row.title,
        html=row.rendered_html,
        text=row.rendered_text,
        max_severity=Severity(row.max_severity) if row.max_severity else None,
        created_at=row.created_at,
    )


class Publisher:
    """Publishes drafts. Callers hold the run lock, so two publishers never interleave."""

    def __init__(self, engine: Engine, channels: Sequence[Channel]) -> None:
        self._engine = engine
        self._channels = list(channels)

    def publish(self, draft: DigestDraft, *, now: datetime, publish_empty: bool) -> int | None:
        """Store ``draft`` and mark what it reports; None when it is empty and not wanted."""
        if draft.empty and not publish_empty:
            return None
        rendered = render(draft)
        with Session(self._engine) as session, session.begin():
            row = DigestRow(
                kind=str(draft.kind),
                feed=draft.feed,
                category_id=draft.category_id,
                created_at=now,
                title=draft.title,
                rendered_html=rendered.html,
                rendered_text=rendered.text,
                finding_ids=list(draft.finding_ids),
                counts=dict(draft.counts),
                max_severity=str(draft.max_severity) if draft.max_severity else None,
                empty=draft.empty,
            )
            session.add(row)
            self._mark(session, draft, now)
            session.flush()
            stored = _stored(row)
            wanted = [c for c in self._channels if c.accepts(stored)]
            for channel in wanted:
                session.add(
                    DeliveryRow(
                        digest_id=row.id,
                        channel=channel.name,
                        status=str(DeliveryStatus.PENDING),
                        attempted_at=now,
                    )
                )
        for channel in wanted:
            self._attempt(channel, stored, now=now)
        self.retry_failed(now=now, skip=stored.id)
        return stored.id

    @staticmethod
    def _mark(session: Session, draft: DigestDraft, now: datetime) -> None:
        if draft.finding_ids:
            session.execute(
                update(FindingRow)
                .where(FindingRow.id.in_(draft.finding_ids))
                .values(published_at=now)
            )
        if draft.resolved_ids:
            session.execute(
                update(FindingRow)
                .where(FindingRow.id.in_(draft.resolved_ids))
                .values(resolution_published_at=now)
            )
        if draft.introduced:
            session.execute(
                update(RepoRow)
                .where(RepoRow.identity.in_(draft.introduced))
                .values(introduced_at=now)
            )
        if draft.notices_started:
            session.execute(
                update(NoticeRow)
                .where(NoticeRow.id.in_(draft.notices_started))
                .values(published_at=now)
            )
        if draft.notices_cleared:
            session.execute(
                update(NoticeRow)
                .where(NoticeRow.id.in_(draft.notices_cleared))
                .values(cleared_published_at=now)
            )

    def _attempt(self, channel: Channel, digest: StoredDigest, *, now: datetime) -> None:
        try:
            result = channel.deliver(digest)
        except Exception as exc:
            result = DeliveryResult(ok=False, error=f"{type(exc).__name__}: {exc}")
        with Session(self._engine) as session, session.begin():
            row = session.scalar(
                select(DeliveryRow).where(
                    DeliveryRow.digest_id == digest.id, DeliveryRow.channel == channel.name
                )
            )
            if row is None:
                row = DeliveryRow(digest_id=digest.id, channel=channel.name)
                session.add(row)
            row.status = str(DeliveryStatus.OK if result.ok else DeliveryStatus.FAILED)
            row.attempted_at = now
            row.error = result.error

    def retry_failed(self, *, now: datetime, skip: int | None = None) -> None:
        """Deliver again every stored digest a channel has not taken (it failed, or the
        process stopped before delivering); the digest is never rebuilt."""
        by_name = {c.name: c for c in self._channels}
        with Session(self._engine) as session:
            failed = session.execute(
                select(DeliveryRow.channel, DigestRow)
                .join(DigestRow, DigestRow.id == DeliveryRow.digest_id)
                .where(DeliveryRow.status != str(DeliveryStatus.OK))
                .order_by(DigestRow.id)
            ).all()
            retries = [(name, _stored(d)) for name, d in failed if d.id != skip]
        for name, digest in retries:
            channel = by_name.get(name)
            if channel is not None:
                self._attempt(channel, digest, now=now)


def feed_digests(engine: Engine, *, feed: str | None, limit: int) -> list[StoredDigest]:
    """The newest digests the feed channel carries: one feed, or every feed when None."""
    with Session(engine) as session:
        query = (
            select(DigestRow)
            .join(DeliveryRow, DeliveryRow.digest_id == DigestRow.id)
            .where(
                DeliveryRow.channel == FeedChannel.name,
                DeliveryRow.status == str(DeliveryStatus.OK),
            )
        )
        if feed is not None:
            query = query.where(DigestRow.feed == feed)
        rows = session.scalars(query.order_by(DigestRow.id.desc()).limit(limit))
        return [_stored(r) for r in rows]


def stored_digest(engine: Engine, digest_id: int) -> StoredDigest | None:
    with Session(engine) as session:
        row = session.get(DigestRow, digest_id)
        return _stored(row) if row is not None else None
