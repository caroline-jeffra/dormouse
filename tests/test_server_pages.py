from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from dormouse.check.models import Severity, SourceStatus
from dormouse.check.store import StateStore
from dormouse.config import Settings
from dormouse.db.engine import open_engine
from dormouse.notify.channels import FeedChannel, Publisher
from dormouse.notify.kinds import DigestKind
from dormouse.notify.model import Block, DigestDraft, Line, Section
from dormouse.server.app import create_app
from dormouse.server.security import CSP
from tests.server_helpers import client

NOW = datetime(2026, 6, 1, 8, tzinfo=UTC)


@pytest.fixture
def engine(tmp_path: Path) -> Engine:
    return open_engine(tmp_path / "data" / "dormouse.db")


@pytest.fixture
def web(tmp_path: Path, engine: Engine) -> TestClient:
    return client(create_app(Settings.model_validate({"data_dir": tmp_path / "data"}), engine))


def test_a_digest_page_shows_the_stored_html_under_the_csp(engine: Engine, web: TestClient) -> None:
    draft = DigestDraft(
        kind=DigestKind.DIGEST,
        feed="work",
        feed_name="work",
        category_id=None,
        title="work: <i>1 high</i>",
        blocks=[Block(None, sections=(Section("Security", (Line("<b>x</b>", Severity.HIGH),)),))],
    )
    digest_id = Publisher(engine, [FeedChannel()]).publish(draft, now=NOW, publish_empty=False)
    response = web.get(f"/digests/{digest_id}")
    assert response.status_code == 200
    assert response.headers["content-security-policy"] == CSP
    html = response.text
    assert "<title>work: &lt;i&gt;1 high&lt;/i&gt; · dormouse</title>" in html
    assert "&lt;b&gt;x&lt;/b&gt;" in html
    assert "<b>x</b>" not in html
    assert "<i>" not in html
    assert "digest · work · 2026-06-01 08:00 UTC" in html


@pytest.mark.parametrize("path", ["/digests/999", "/digests/abc"])
def test_unknown_digests(web: TestClient, path: str) -> None:
    assert web.get(path).status_code in {404, 422}


def _run(engine: Engine, at: datetime, error: str | None = None, **sources: SourceStatus) -> None:
    store = StateStore(engine)
    run_id = store.start_run(at)
    store.finish_run(
        run_id, finished_at=at + timedelta(minutes=5), sources=sources, counts={}, error=error
    )


def test_healthz_reflects_the_latest_finished_check(engine: Engine, web: TestClient) -> None:
    never = web.get("/healthz")
    assert never.status_code == 503
    assert never.json() == {
        "status": "never-checked",
        "last_check": None,
        "last_success": None,
        "failed": [],
    }
    assert never.headers["cache-control"] == "no-store"
    _run(engine, NOW, osv=SourceStatus.OK, eol=SourceStatus.PARTIAL)
    ok = web.get("/healthz")
    assert (ok.status_code, ok.json()["status"]) == (200, "ok")
    _run(engine, NOW + timedelta(hours=6), osv=SourceStatus.FAILED, eol=SourceStatus.OK)
    failing = web.get("/healthz")
    assert failing.status_code == 503
    body = failing.json()
    assert (body["status"], body["failed"]) == ("failing", ["osv"])
    assert body["last_success"] == (NOW + timedelta(minutes=5)).isoformat()
    _run(engine, NOW + timedelta(hours=12), error="3 lookups failed", osv=SourceStatus.OK)
    degraded = web.get("/healthz")
    assert degraded.status_code == 200
    assert (degraded.json()["status"], degraded.json()["failed"]) == ("degraded", [])
    assert "lookups" not in degraded.text
