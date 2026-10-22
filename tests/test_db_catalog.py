from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from dormouse.db.catalog import Catalog, FoundRepo, NotFoundError
from dormouse.db.engine import open_engine
from dormouse.db.snapshots import SnapshotStore
from tests.test_db_snapshots import _snapshot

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


NEW = "gitlab.example.com/example-org/renamed"


def _rename_setup(catalog: Catalog) -> None:
    catalog.record_discovery("/code", [_found("/code/app")], now=T0)
    catalog.track(IDENTITY, category="active", now=T0)


def test_a_renamed_remote_rekeys_the_repo_keeping_everything(tmp_path: Path) -> None:
    engine = open_engine(tmp_path / "d.db")
    catalog = Catalog(engine)
    _rename_setup(catalog)
    store = SnapshotStore(engine)
    store.save(_snapshot("left-pad"), now=T0)

    warnings = catalog.record_discovery(
        "/code", [_found("/code/app", identity=NEW)], now=T0 + timedelta(days=1)
    )

    [repo] = catalog.list_repos()
    assert (repo.identity, repo.category, repo.tracked, repo.path) == (
        NEW,
        "active",
        True,
        "/code/app",
    )
    assert repo.first_seen_at == T0
    assert [loc.host_path for loc in repo.locations] == ["/code/app"]
    assert [m.sha for m in store.history(NEW)] == ["a" * 40]
    assert [u.name for u in store.usages(NEW)] == ["left-pad"]
    assert store.history(IDENTITY) == []
    assert [(w.code, w.path) for w in warnings] == [("identity-changed", "/code/app")]
    assert IDENTITY in warnings[0].message
    assert NEW in warnings[0].message
    assert "re-keyed" in warnings[0].message


def test_rekey_covers_every_live_checkout_that_changed_together(catalog: Catalog) -> None:
    catalog.record_discovery("/code", [_found("/code/a"), _found("/code/b")], now=T0)
    catalog.track(IDENTITY, category="active", now=T0)
    warnings = catalog.record_discovery(
        "/code",
        [_found("/code/a", identity=NEW), _found("/code/b", identity=NEW)],
        now=T0,
    )
    [repo] = catalog.list_repos()
    assert (repo.identity, repo.category, len(repo.locations)) == (NEW, "active", 2)
    assert [w.code for w in warnings] == ["identity-changed", "identity-changed"]


def test_a_missing_old_checkout_does_not_block_the_rekey(catalog: Catalog) -> None:
    catalog.record_discovery("/code", [_found("/code/a"), _found("/code/b")], now=T0)
    catalog.track(IDENTITY, category="active", now=T0)
    catalog.mark_missing("/code/b")
    catalog.record_discovery("/code", [_found("/code/a", identity=NEW)], now=T0)
    [repo] = catalog.list_repos()
    assert (repo.identity, repo.category) == (NEW, "active")


def test_an_identity_that_already_exists_is_kept_separate_with_a_warning(
    catalog: Catalog,
) -> None:
    catalog.record_discovery(
        "/code", [_found("/code/app"), _found("/code/other", identity=NEW)], now=T0
    )
    catalog.track(IDENTITY, category="active", now=T0)

    warnings = catalog.record_discovery(
        "/code",
        [_found("/code/app", identity=NEW), _found("/code/other", identity=NEW)],
        now=T0,
    )

    repos = {r.identity: r for r in catalog.list_repos()}
    assert set(repos) == {IDENTITY, NEW}
    assert (repos[IDENTITY].tracked, repos[IDENTITY].category) == (True, "active")
    assert repos[IDENTITY].path is None  # its only checkout now reports the other identity
    assert sorted(loc.host_path for loc in repos[NEW].locations) == ["/code/app", "/code/other"]
    assert [w.code for w in warnings] == ["identity-changed"]
    assert "already a separate repo" in warnings[0].message


def test_old_identity_with_other_live_checkouts_is_kept_separate(catalog: Catalog) -> None:
    catalog.record_discovery("/code", [_found("/code/a"), _found("/code/b")], now=T0)
    catalog.track(IDENTITY, category="active", now=T0)

    warnings = catalog.record_discovery(
        "/code", [_found("/code/a", identity=NEW), _found("/code/b")], now=T0
    )

    repos = {r.identity: r for r in catalog.list_repos()}
    assert set(repos) == {IDENTITY, NEW}
    assert [loc.host_path for loc in repos[IDENTITY].locations] == ["/code/b"]
    assert [loc.host_path for loc in repos[NEW].locations] == ["/code/a"]
    assert (repos[IDENTITY].tracked, repos[IDENTITY].category) == (True, "active")
    assert (repos[NEW].tracked, repos[NEW].category) == (False, None)
    assert [w.code for w in warnings] == ["identity-changed"]
    assert "other live checkouts" in warnings[0].message


def test_an_unchanged_identity_emits_no_warning(catalog: Catalog) -> None:
    _rename_setup(catalog)
    assert catalog.record_discovery("/code", [_found("/code/app")], now=T0) == []


def test_a_checkout_repointed_to_a_fork_keeps_upstream_when_upstream_is_cloned_again(
    tmp_path: Path,
) -> None:
    engine = open_engine(tmp_path / "d.db")
    catalog = Catalog(engine)
    catalog.record_discovery("/code", [_found("/code/a")], now=T0)
    catalog.track(IDENTITY, category="active", now=T0)
    store = SnapshotStore(engine)
    store.save(_snapshot("left-pad"), now=T0)

    warnings = catalog.record_discovery(
        "/code", [_found("/code/a", identity=NEW), _found("/code/b")], now=T0
    )

    repos = {r.identity: r for r in catalog.list_repos()}
    assert set(repos) == {IDENTITY, NEW}
    upstream, fork = repos[IDENTITY], repos[NEW]
    assert (upstream.tracked, upstream.category, upstream.path) == (True, "active", "/code/b")
    assert [m.sha for m in store.history(IDENTITY)] == ["a" * 40]
    assert (fork.tracked, fork.category, fork.path) == (False, None, "/code/a")
    assert store.history(NEW) == []
    assert [w.code for w in warnings] == ["identity-changed"]
    assert "kept separate" in warnings[0].message
