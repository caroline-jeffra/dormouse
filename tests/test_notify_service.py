from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import update
from sqlalchemy.orm import Session

from dormouse.db.catalog import Catalog, FoundRepo
from dormouse.db.engine import open_engine
from dormouse.db.models import RepoRow
from dormouse.notify.service import feeds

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
