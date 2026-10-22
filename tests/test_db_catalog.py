from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from dormouse.db.catalog import Catalog, FoundRepo, NotFoundError
from dormouse.db.engine import open_engine

T0 = datetime(2024, 1, 1, tzinfo=UTC)
IDENTITY = "gitlab.example.com/example-org/app"


@pytest.fixture
def catalog(tmp_path: Path) -> Catalog:
    return Catalog(open_engine(tmp_path / "d.db"))


def _found(path: str, identity: str = IDENTITY, fetched: datetime | None = None) -> FoundRepo:
    return FoundRepo(
        identity=identity,
        name=identity.rsplit("/", 1)[-1],
        remote_url=None,
        host_path=path,
        last_fetch_at=fetched,
    )


def test_discovery_is_idempotent_by_identity(catalog: Catalog) -> None:
    for _ in range(2):
        catalog.record_discovery("/code", [_found("/code/app")], now=T0)
    [repo] = catalog.list_repos()
    assert (repo.identity, repo.path, repo.tracked, repo.category) == (
        IDENTITY,
        "/code/app",
        False,
        None,
    )
    assert repo.first_seen_at == T0
    assert [d.host_path for d in catalog.list_scan_dirs()] == ["/code"]


def test_moved_checkout_updates_location_and_keeps_identity_and_category(
    catalog: Catalog,
) -> None:
    catalog.record_discovery("/code", [_found("/code/old/app")], now=T0)
    catalog.track(IDENTITY, category="active", now=T0)
    catalog.record_discovery("/code", [_found("/code/new/app")], now=T0 + timedelta(days=1))
    [repo] = catalog.list_repos()
    assert (repo.path, repo.category, repo.tracked, repo.missing) == (
        "/code/new/app",
        "active",
        True,
        False,
    )
    assert repo.first_seen_at == T0
    old = next(loc for loc in repo.locations if loc.host_path == "/code/old/app")
    assert old.missing is True


def test_duplicate_checkouts_are_extra_locations_not_a_move(catalog: Catalog) -> None:
    fetched = T0 + timedelta(days=3)
    catalog.record_discovery(
        "/code",
        [_found("/code/a/app", fetched=T0), _found("/code/b/app", fetched=fetched)],
        now=T0 + timedelta(days=4),
    )
    [repo] = catalog.list_repos()
    assert len(repo.locations) == 2
    assert not any(loc.missing for loc in repo.locations)
    assert repo.path == "/code/b/app"  # most recently fetched wins


def test_locations_not_seen_under_the_scanned_dir_are_marked_missing(catalog: Catalog) -> None:
    catalog.record_discovery("/code", [_found("/code/app")], now=T0)
    catalog.record_discovery("/code", [], now=T0 + timedelta(days=1))
    [repo] = catalog.list_repos()
    assert repo.missing is True
    assert repo.path is None


def test_missing_marking_is_limited_to_the_scanned_directory(catalog: Catalog) -> None:
    catalog.record_discovery("/code", [_found("/code/app")], now=T0)
    catalog.record_discovery("/elsewhere", [], now=T0)
    assert catalog.list_repos()[0].missing is False


def test_mark_missing_by_path(catalog: Catalog) -> None:
    catalog.record_discovery("/code", [_found("/code/app")], now=T0)
    catalog.mark_missing("/code/app")
    assert catalog.list_repos()[0].missing is True


def test_track_creates_the_category_and_accepts_identity_or_path(catalog: Catalog) -> None:
    catalog.record_discovery("/code", [_found("/code/app")], now=T0)
    catalog.track("/code/app", category="active", now=T0)
    [repo] = catalog.list_repos(tracked=True)
    assert (repo.category, repo.tracked) == ("active", True)
    assert [(c.name, c.repo_count) for c in catalog.list_categories()] == [("active", 1)]
    catalog.track(IDENTITY, category="dormant", now=T0)
    assert catalog.list_repos()[0].category == "dormant"


def test_untrack_keeps_the_repo_and_category(catalog: Catalog) -> None:
    catalog.record_discovery("/code", [_found("/code/app")], now=T0)
    catalog.track(IDENTITY, category="active", now=T0)
    catalog.untrack(IDENTITY)
    assert catalog.list_repos(tracked=True) == []
    [repo] = catalog.list_repos(tracked=False)
    assert repo.category == "active"


def test_unknown_reference_is_a_typed_error(catalog: Catalog) -> None:
    with pytest.raises(NotFoundError):
        catalog.track("nope", category="x", now=T0)


def test_list_filters_and_ordering(catalog: Catalog) -> None:
    catalog.record_discovery(
        "/code",
        [_found("/code/b", identity="h/o/b"), _found("/code/a", identity="h/o/a")],
        now=T0,
    )
    catalog.track("h/o/b", category="c", now=T0)
    assert [r.identity for r in catalog.list_repos()] == ["h/o/a", "h/o/b"]
    assert [r.identity for r in catalog.list_repos(tracked=False)] == ["h/o/a"]
