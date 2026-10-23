from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from dormouse.check.models import Severity
from dormouse.config import Settings
from dormouse.db.catalog import Catalog, FoundRepo
from dormouse.db.engine import open_engine
from dormouse.db.findings import FindingStore
from dormouse.db.models import DeliveryRow, DigestRow, FindingRow, NoticeRow, RepoRow
from dormouse.diff.model import Candidate, DiffResult, FindingType
from dormouse.notify.channels import (
    ChannelFilter,
    DeliveryResult,
    FeedChannel,
    Publisher,
    StoredDigest,
    channels_from,
    feed_digests,
)
from dormouse.notify.kinds import DigestKind
from dormouse.notify.model import DigestDraft
from dormouse.notify.system import Condition, NoticeKind, NoticeStore
from tests.fake_state import REPO

NOW = datetime(2026, 6, 1, tzinfo=UTC)


@pytest.fixture
def engine(tmp_path: Path) -> Engine:
    engine = open_engine(tmp_path / "d.db")
    catalog = Catalog(engine)
    catalog.record_discovery("/code", [FoundRepo(REPO, "app", None, "/code/app", None)], now=NOW)
    catalog.track(REPO, category="work", now=NOW)
    vuln = Candidate(
        type=FindingType.VULN,
        key="npm|axios",
        severity=Severity.HIGH,
        details={},
        ecosystem="npm",
        name="axios",
    )
    store = FindingStore(engine)
    store.apply(REPO, DiffResult(produced=[vuln]), now=NOW)
    return engine


def _draft(**changes: object) -> DigestDraft:
    draft = DigestDraft(
        kind=DigestKind.DIGEST,
        feed="work",
        feed_name="work",
        category_id=1,
        title="work: 1 high across 1 repo",
        max_severity=Severity.HIGH,
    )
    for key, value in changes.items():
        setattr(draft, key, value)
    return draft


class Flaky:
    name = "flaky"

    def __init__(self) -> None:
        self.calls: list[int] = []
        self.fail = True

    def accepts(self, digest: StoredDigest) -> bool:
        return True

    def deliver(self, digest: StoredDigest) -> DeliveryResult:
        self.calls.append(digest.id)
        if self.fail:
            raise ConnectionError("unreachable")
        return DeliveryResult(ok=True)


def test_publishing_stores_and_marks_in_one_go(engine: Engine) -> None:
    [finding] = FindingStore(engine).findings(now=NOW)
    NoticeStore(engine).reconcile({Condition(NoticeKind.UNTRACKED_REPO, "x/y/z")}, now=NOW)
    [notice] = NoticeStore(engine).pending().started
    draft = _draft(finding_ids=[finding.id], introduced=[REPO], notices_started=[notice.id])
    digest_id = Publisher(engine, [FeedChannel()]).publish(draft, now=NOW, publish_empty=False)
    assert digest_id is not None
    with Session(engine) as session:
        row = session.get_one(DigestRow, digest_id)
        assert (row.title, row.max_severity, row.feed) == (draft.title, "high", "work")
        assert "<h1" in row.rendered_html
        assert row.rendered_text.startswith(draft.title)
        assert session.get_one(FindingRow, finding.id).published_at == NOW
        repo = session.scalars(select(RepoRow)).one()
        assert repo.introduced_at == NOW
        assert session.get_one(NoticeRow, notice.id).published_at == NOW
    assert [d.id for d in feed_digests(engine, feed="work", limit=52)] == [digest_id]
    assert feed_digests(engine, feed="system", limit=52) == []


def test_an_empty_digest_is_skipped_unless_wanted(engine: Engine) -> None:
    publisher = Publisher(engine, [FeedChannel()])
    assert publisher.publish(_draft(empty=True), now=NOW, publish_empty=False) is None
    assert publisher.publish(_draft(empty=True), now=NOW, publish_empty=True) is not None


def test_a_failed_delivery_is_recorded_and_retried_without_rebuilding(engine: Engine) -> None:
    flaky = Flaky()
    publisher = Publisher(engine, [FeedChannel(), flaky])
    first = publisher.publish(_draft(), now=NOW, publish_empty=False)
    with Session(engine) as session:
        statuses = {r.channel: (r.status, r.error) for r in session.scalars(select(DeliveryRow))}
    assert statuses == {"feed": ("ok", None), "flaky": ("failed", "ConnectionError: unreachable")}
    flaky.fail = False
    later = NOW + timedelta(hours=6)
    second = publisher.publish(_draft(title="next"), now=later, publish_empty=False)
    assert flaky.calls == [first, second, first]
    with Session(engine) as session:
        rows = list(session.scalars(select(DeliveryRow).where(DeliveryRow.channel == "flaky")))
        assert {(r.digest_id, r.status) for r in rows} == {(first, "ok"), (second, "ok")}
        assert session.scalars(select(DigestRow.title).order_by(DigestRow.id)).all() == [
            "work: 1 high across 1 repo",
            "next",
        ]


def _stored(kind: DigestKind, feed: str, worst: Severity | None) -> StoredDigest:
    return StoredDigest(1, kind, feed, "t", "", "", worst, NOW)


def test_channel_filters() -> None:
    only_work = ChannelFilter(categories=frozenset({"work"}))
    assert only_work.accepts(_stored(DigestKind.DIGEST, "work", None))
    assert not only_work.accepts(_stored(DigestKind.SYSTEM, "system", None))
    alerts = ChannelFilter(kinds=frozenset({DigestKind.ALERT}))
    assert not alerts.accepts(_stored(DigestKind.DIGEST, "work", Severity.CRITICAL))
    high = ChannelFilter(min_severity=Severity.HIGH)
    assert high.accepts(_stored(DigestKind.DIGEST, "work", Severity.CRITICAL))
    assert not high.accepts(_stored(DigestKind.DIGEST, "work", Severity.MODERATE))
    assert not high.accepts(_stored(DigestKind.DIGEST, "work", None))
    assert high.accepts(_stored(DigestKind.SYSTEM, "system", None))


def test_filtered_feed_channels_from_settings(engine: Engine) -> None:
    settings = Settings.model_validate({"channels": [{"type": "feed", "kinds": ["alert"]}]})
    publisher = Publisher(engine, channels_from(settings))
    publisher.publish(_draft(), now=NOW, publish_empty=False)
    alert = publisher.publish(_draft(kind=DigestKind.ALERT), now=NOW, publish_empty=False)
    assert [d.id for d in feed_digests(engine, feed=None, limit=52)] == [alert]


class Crashing:
    """Simulates the process dying after the publish commit, before delivery finishes."""

    name = "feed"

    def accepts(self, digest: StoredDigest) -> bool:
        return True

    def deliver(self, digest: StoredDigest) -> DeliveryResult:
        raise KeyboardInterrupt


def test_a_digest_interrupted_before_delivery_is_delivered_by_the_next_publish(
    engine: Engine,
) -> None:
    with pytest.raises(KeyboardInterrupt):
        Publisher(engine, [Crashing()]).publish(_draft(), now=NOW, publish_empty=False)
    with Session(engine) as session:
        assert [r.status for r in session.scalars(select(DeliveryRow))] == ["pending"]
    assert feed_digests(engine, feed="work", limit=52) == []
    Publisher(engine, [FeedChannel()]).publish(_draft(title="next"), now=NOW, publish_empty=False)
    assert [d.title for d in feed_digests(engine, feed="work", limit=52)] == [
        "next",
        "work: 1 high across 1 repo",
    ]
