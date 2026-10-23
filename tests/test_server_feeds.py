import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from dormouse.check.models import Severity
from dormouse.config import Settings
from dormouse.db.catalog import Catalog, FoundRepo
from dormouse.db.engine import open_engine
from dormouse.notify.channels import ChannelFilter, FeedChannel, Publisher
from dormouse.notify.kinds import DigestKind
from dormouse.notify.model import Block, DigestDraft, Line, Section
from dormouse.server.app import create_app
from dormouse.server.atom import MAX_ENTRIES
from tests.server_helpers import client

NS = {"a": "http://www.w3.org/2005/Atom"}
NOW = datetime(2026, 6, 1, 8, tzinfo=UTC)


def _draft(feed: str, title: str, kind: DigestKind = DigestKind.DIGEST) -> DigestDraft:
    return DigestDraft(
        kind=kind,
        feed=feed,
        feed_name=feed,
        category_id=None,
        title=title,
        blocks=[Block(None, sections=(Section("Security", (Line("axios", Severity.HIGH),)),))],
        max_severity=Severity.HIGH,
    )


@pytest.fixture
def engine(tmp_path: Path) -> Engine:
    engine = open_engine(tmp_path / "data" / "dormouse.db")
    catalog = Catalog(engine)
    catalog.record_discovery("/c", [FoundRepo("h/o/a", "a", None, "/c/a", None)], now=NOW)
    catalog.track("h/o/a", category="Client Work", now=NOW)
    publisher = Publisher(engine, [FeedChannel()])
    publisher.publish(_draft("client-work", "first"), now=NOW, publish_empty=False)
    publisher.publish(
        _draft("system", "system: 1 new untracked repos", DigestKind.SYSTEM),
        now=NOW + timedelta(hours=1),
        publish_empty=False,
    )
    publisher.publish(
        _draft("client-work", 'second <script>"\x07'),
        now=NOW + timedelta(hours=2),
        publish_empty=False,
    )
    return engine


@pytest.fixture
def web(tmp_path: Path, engine: Engine) -> TestClient:
    settings = Settings.model_validate({"data_dir": tmp_path / "data"})
    return client(create_app(settings, engine))


def _parse(body: bytes) -> ET.Element:
    return ET.fromstring(body)  # noqa: S314 - our own output, parsed to check it is well formed


def test_category_feed(web: TestClient) -> None:
    response = web.get("/feed/client-work.xml")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/atom+xml; charset=utf-8"
    root = _parse(response.content)
    assert root.tag == "{http://www.w3.org/2005/Atom}feed"
    assert root.findtext("a:id", namespaces=NS) == "tag:dormouse,2026:feed/client-work"
    assert root.findtext("a:title", namespaces=NS) == "dormouse: Client Work"
    assert root.findtext("a:updated", namespaces=NS) == "2026-06-01T10:00:00Z"
    self_link = root.find("a:link[@rel='self']", NS)
    assert self_link is not None
    assert self_link.get("href") == "http://localhost:8573/feed/client-work.xml"
    entries = root.findall("a:entry", NS)
    assert [e.findtext("a:title", namespaces=NS) for e in entries] == [
        'second <script>"',
        "first",
    ]
    newest = entries[0]
    assert newest.findtext("a:id", namespaces=NS) == "tag:dormouse,2026:digest/3"
    link = newest.find("a:link[@rel='alternate']", NS)
    assert link is not None
    assert link.get("href") == "http://localhost:8573/digests/3"
    content = newest.find("a:content", NS)
    assert content is not None
    assert content.get("type") == "html"
    assert "<h1" in (content.text or "")
    assert b"<script>" not in response.content
    assert b"ns0:" not in response.content


def test_all_and_system_feeds(web: TestClient) -> None:
    every = _parse(web.get("/feed.xml").content)
    assert len(every.findall("a:entry", NS)) == 3
    system = _parse(web.get("/feed/system.xml").content)
    [entry] = system.findall("a:entry", NS)
    assert entry.find("a:category", NS) is not None
    empty = _parse(web.get("/feed/uncategorized.xml").content)
    assert empty.findall("a:entry", NS) == []
    assert empty.findtext("a:updated", namespaces=NS) == "2026-01-01T00:00:00Z"


def test_unknown_feed_is_404(web: TestClient) -> None:
    assert web.get("/feed/nope.xml").status_code == 404


def test_etag_gives_304(web: TestClient) -> None:
    first = web.get("/feed.xml")
    again = web.get("/feed.xml", headers={"if-none-match": first.headers["etag"]})
    assert (again.status_code, again.content) == (304, b"")


def test_head_on_a_feed(web: TestClient) -> None:
    response = web.head("/feed.xml")
    assert (response.status_code, response.content) == (200, b"")


def test_the_feed_keeps_the_newest_52(tmp_path: Path, engine: Engine, web: TestClient) -> None:
    publisher = Publisher(engine, [FeedChannel()])
    for n in range(MAX_ENTRIES + 3):
        publisher.publish(_draft("client-work", f"n{n}"), now=NOW, publish_empty=False)
    entries = _parse(web.get("/feed/client-work.xml").content).findall("a:entry", NS)
    assert len(entries) == MAX_ENTRIES
    assert entries[0].findtext("a:title", namespaces=NS) == f"n{MAX_ENTRIES + 2}"


def test_a_filtered_feed_channel_only_carries_what_it_accepts(
    tmp_path: Path, engine: Engine, web: TestClient
) -> None:
    alerts_only = FeedChannel(ChannelFilter(kinds=frozenset({DigestKind.ALERT})))
    Publisher(engine, [alerts_only]).publish(
        _draft("client-work", "a digest"), now=NOW, publish_empty=False
    )
    titles = [
        e.findtext("a:title", namespaces=NS)
        for e in _parse(web.get("/feed.xml").content).findall("a:entry", NS)
    ]
    assert "a digest" not in titles
