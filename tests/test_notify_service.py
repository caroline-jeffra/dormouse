from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import update
from sqlalchemy.orm import Session

from dormouse.check.models import SourceStatus
from dormouse.check.store import StateStore
from dormouse.config import Settings
from dormouse.db.catalog import Catalog, FoundRepo
from dormouse.db.engine import open_engine
from dormouse.db.models import RepoRow
from dormouse.notify.service import Notifier, feeds

NOW = datetime(2026, 6, 1, tzinfo=UTC)


def test_tracked_repos_without_a_category_get_the_uncategorized_feed(tmp_path: Path) -> None:
    engine = open_engine(tmp_path / "d.db")
    catalog = Catalog(engine)
    found = [FoundRepo(f"h/o/{n}", n, None, f"/c/{n}", None) for n in ("a", "b", "c")]
    catalog.record_discovery("/c", found, now=NOW)
    catalog.track("h/o/a", category="Client Work", now=NOW)
    catalog.track("h/o/b", category="Client Work", now=NOW)
    with Session(engine) as session, session.begin():  # a deleted category leaves NULL
        session.execute(update(RepoRow).where(RepoRow.identity == "h/o/b").values(category_id=None))
    result = feeds(engine, catalog.list_repos())
    assert [(f.slug, f.name, [r.identity for r in f.repos]) for f in result] == [
        ("client-work", "Client Work", ["h/o/a"]),
        ("uncategorized", "uncategorized", ["h/o/b"]),
    ]
    assert result[1].category_id is None


def test_last_checked_counts_runs_whose_lookups_partly_failed(tmp_path: Path) -> None:
    engine = open_engine(tmp_path / "d.db")
    catalog = Catalog(engine)
    catalog.record_discovery("/c", [FoundRepo("h/o/a", "a", None, "/c/a", None)], now=NOW)
    catalog.track("h/o/a", category="Client Work", now=NOW)
    state = StateStore(engine)
    run_id = state.start_run(NOW)
    finished = NOW + timedelta(minutes=5)
    state.finish_run(
        run_id,
        finished_at=finished,
        sources={"osv": SourceStatus.FAILED, "images": SourceStatus.PARTIAL},
        counts={"failed": 1},
        error="1 lookups failed",
    )
    state.start_run(NOW + timedelta(hours=1))  # still running: not a completed check
    notifier = Notifier(engine, Settings(data_dir=tmp_path / "data"), channels=[])
    [preview] = notifier.digests(feed=None, now=NOW + timedelta(hours=2), dry_run=True).previews
    assert f"{finished:%Y-%m-%d %H:%M} UTC" in preview.text
    assert "never" not in preview.text
