import shutil
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine

from dormouse.config import Settings
from dormouse.db.catalog import Catalog
from dormouse.db.engine import open_engine
from dormouse.db.snapshots import SnapshotStore
from dormouse.gitio import GitError, GitRepo
from dormouse.services import discover, rediscover, scan_tracked
from dormouse.sources.local import LocalMountSource
from tests.conftest import commit_files, fake_origin, git

MakeRepo = Callable[..., Path]
T0 = datetime(2024, 5, 1, tzinfo=UTC)
COMPOSER = '{"require": {"acme/widgets": "^1.0"}}'


@pytest.fixture
def engine(tmp_path: Path) -> Engine:
    return open_engine(tmp_path / "data" / "dormouse.db")


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "data")


def _add_repo(root: Path, init_repo: MakeRepo, name: str, files: dict[str, str]) -> Path:
    repo = init_repo(name)
    commit_files(repo, files)
    fake_origin(repo, url=f"git@gitlab.example.com:example-org/{name}.git")
    root.mkdir(exist_ok=True)
    return repo.rename(root / name)


def test_discover_records_repos_in_the_catalog(
    tmp_path: Path, init_repo: MakeRepo, engine: Engine, settings: Settings
) -> None:
    root = tmp_path / "code"
    _add_repo(root, init_repo, "a", {"README.md": "x"})
    result = discover(str(root), settings=settings, engine=engine, now=T0)
    assert [r.identity for r in result.repos] == ["gitlab.example.com/example-org/a"]
    assert Catalog(engine).list_repos()[0].tracked is False


def test_discover_reports_duplicate_checkouts(
    tmp_path: Path, init_repo: MakeRepo, engine: Engine, settings: Settings
) -> None:
    root = tmp_path / "code"
    a = _add_repo(root, init_repo, "a", {"README.md": "x"})
    shutil.copytree(a, root / "a-copy")
    result = discover(str(root), settings=settings, engine=engine, now=T0)
    assert result.duplicate_identities == ["gitlab.example.com/example-org/a"]
    assert len(result.repos) == 1
    assert len(result.repos[0].locations) == 2


def test_scan_tracked_scans_only_tracked_repos_and_saves_snapshots(
    tmp_path: Path, init_repo: MakeRepo, engine: Engine, settings: Settings
) -> None:
    root = tmp_path / "code"
    _add_repo(root, init_repo, "a", {"composer.json": COMPOSER})
    _add_repo(root, init_repo, "b", {"composer.json": COMPOSER})
    discover(str(root), settings=settings, engine=engine, now=T0)
    Catalog(engine).track("gitlab.example.com/example-org/a", category="active", now=T0)
    report = scan_tracked(settings=settings, engine=engine, now=T0)
    assert (report.scanned, report.changed, report.failed, report.missing) == (1, 1, [], [])
    store = SnapshotStore(engine)
    snap = store.latest("gitlab.example.com/example-org/a")
    assert snap is not None
    assert [u.name for u in snap.usages] == ["acme/widgets"]
    assert snap.repo.ref_name == "origin/main"
    assert store.latest("gitlab.example.com/example-org/b") is None


def test_rescanning_unchanged_repo_adds_no_snapshot(
    tmp_path: Path, init_repo: MakeRepo, engine: Engine, settings: Settings
) -> None:
    root = tmp_path / "code"
    _add_repo(root, init_repo, "a", {"composer.json": COMPOSER})
    discover(str(root), settings=settings, engine=engine, now=T0)
    Catalog(engine).track("gitlab.example.com/example-org/a", category="c", now=T0)
    scan_tracked(settings=settings, engine=engine, now=T0)
    report = scan_tracked(settings=settings, engine=engine, now=T0 + timedelta(days=1))
    assert (report.scanned, report.changed) == (1, 0)
    assert len(SnapshotStore(engine).history("gitlab.example.com/example-org/a")) == 1


def test_vanished_repo_is_marked_missing_and_others_still_scan(
    tmp_path: Path, init_repo: MakeRepo, engine: Engine, settings: Settings
) -> None:
    root = tmp_path / "code"
    gone = _add_repo(root, init_repo, "gone", {"composer.json": COMPOSER})
    _add_repo(root, init_repo, "kept", {"composer.json": COMPOSER})
    discover(str(root), settings=settings, engine=engine, now=T0)
    catalog = Catalog(engine)
    for name in ("gone", "kept"):
        catalog.track(f"gitlab.example.com/example-org/{name}", category="c", now=T0)
    shutil.rmtree(gone)
    report = scan_tracked(settings=settings, engine=engine, now=T0)
    assert report.scanned == 1
    assert report.missing == ["gitlab.example.com/example-org/gone"]
    assert next(r for r in catalog.list_repos() if r.name == "gone").missing is True


def test_one_repos_failure_is_isolated(
    tmp_path: Path, init_repo: MakeRepo, engine: Engine, settings: Settings
) -> None:
    root = tmp_path / "code"
    root.mkdir()
    empty = init_repo("empty")  # no commits: cannot be scanned
    fake_origin_url = "git@gitlab.example.com:example-org/empty.git"
    git(empty, "remote", "add", "origin", fake_origin_url)
    empty.rename(root / "empty")
    _add_repo(root, init_repo, "ok", {"composer.json": COMPOSER})
    discover(str(root), settings=settings, engine=engine, now=T0)
    catalog = Catalog(engine)
    for name in ("empty", "ok"):
        catalog.track(f"gitlab.example.com/example-org/{name}", category="c", now=T0)
    report = scan_tracked(settings=settings, engine=engine, now=T0)
    assert report.scanned == 1
    assert [identity for identity, _ in report.failed] == ["gitlab.example.com/example-org/empty"]
    assert "EmptyRepoError" in report.failed[0][1]


def test_duplicate_checkout_warning_is_attached_to_the_snapshot(
    tmp_path: Path, init_repo: MakeRepo, engine: Engine, settings: Settings
) -> None:
    root = tmp_path / "code"
    a = _add_repo(root, init_repo, "a", {"composer.json": COMPOSER})
    shutil.copytree(a, root / "a-copy")
    discover(str(root), settings=settings, engine=engine, now=T0)
    identity = "gitlab.example.com/example-org/a"
    Catalog(engine).track(identity, category="c", now=T0)
    scan_tracked(settings=settings, engine=engine, now=T0)
    snap = SnapshotStore(engine).latest(identity)
    assert snap is not None
    assert [w.code for w in snap.warnings] == ["duplicate-checkout"]


def test_an_unreadable_repo_is_reported_and_its_known_location_not_marked_missing(
    tmp_path: Path,
    init_repo: MakeRepo,
    engine: Engine,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "code"
    flaky = _add_repo(root, init_repo, "flaky", {"README.md": "x"})
    _add_repo(root, init_repo, "ok", {"README.md": "x"})
    discover(str(root), settings=settings, engine=engine, now=T0)
    real = GitRepo.remote_url

    def failing(self: GitRepo) -> str | None:
        if self.path == flaky:
            raise GitError("git config timed out")
        return real(self)

    monkeypatch.setattr(GitRepo, "remote_url", failing)
    result = discover(str(root), settings=settings, engine=engine, now=T0 + timedelta(days=1))

    assert [r.identity for r in result.repos] == ["gitlab.example.com/example-org/ok"]
    assert result.failed == [(str(flaky), "GitError: git config timed out")]
    repos = {r.name: r for r in Catalog(engine).list_repos()}
    assert repos["flaky"].missing is False


@pytest.fixture
def tracked_repo(
    tmp_path: Path, init_repo: MakeRepo, engine: Engine, settings: Settings
) -> tuple[Path, str]:
    root = tmp_path / "code"
    repo = _add_repo(root, init_repo, "a", {"composer.json": COMPOSER})
    discover(str(root), settings=settings, engine=engine, now=T0)
    identity = "gitlab.example.com/example-org/a"
    Catalog(engine).track(identity, category="c", now=T0)
    assert scan_tracked(settings=settings, engine=engine, now=T0).failed == []
    return repo, identity


def test_a_missing_blob_fails_the_scan_and_keeps_the_previous_snapshot(
    tracked_repo: tuple[Path, str], engine: Engine, settings: Settings
) -> None:
    repo, identity = tracked_repo
    store = SnapshotStore(engine)
    before = store.latest(identity)
    assert before is not None
    commit_files(repo, {"composer.json": '{"require": {"acme/other": "^2.0"}}'})
    fake_origin_ref = git(repo, "rev-parse", "HEAD")
    git(repo, "update-ref", "refs/remotes/origin/main", fake_origin_ref)
    blob = git(repo, "rev-parse", "HEAD:composer.json")
    (repo / ".git" / "objects" / blob[:2] / blob[2:]).unlink()

    report = scan_tracked(settings=settings, engine=engine, now=T0 + timedelta(days=1))

    assert (report.scanned, report.changed) == (0, 0)
    assert [i for i, _ in report.failed] == [identity]
    assert "composer.json" in report.failed[0][1]
    assert store.latest(identity) == before
    assert len(store.history(identity)) == 1


@pytest.mark.parametrize(
    ("limits", "error"),
    [
        ({"max_tree_paths": 1}, "TreeTooLargeError"),
        ({"max_read_bytes": 5}, "ReadBudgetExceededError"),
    ],
)
def test_a_limit_error_fails_the_scan_and_keeps_the_previous_snapshot(
    tracked_repo: tuple[Path, str],
    engine: Engine,
    settings: Settings,
    limits: dict[str, int],
    error: str,
) -> None:
    repo, identity = tracked_repo
    store = SnapshotStore(engine)
    before = store.latest(identity)
    commit_files(repo, {"extra.txt": "x"})
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    tight = settings.model_copy(update=limits)

    report = scan_tracked(settings=tight, engine=engine, now=T0 + timedelta(days=1))

    assert [i for i, _ in report.failed] == [identity]
    assert error in report.failed[0][1]
    assert store.latest(identity) == before
    assert len(store.history(identity)) == 1


def test_oversize_single_file_stays_a_warning_and_the_snapshot_is_saved(
    tracked_repo: tuple[Path, str], engine: Engine, settings: Settings
) -> None:
    repo, identity = tracked_repo
    commit_files(repo, {"composer.json": COMPOSER + " " * 100})
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    small = settings.model_copy(update={"max_blob_bytes": 50})
    report = scan_tracked(settings=small, engine=engine, now=T0 + timedelta(days=1))
    assert (report.scanned, report.failed) == (1, [])
    snap = SnapshotStore(engine).latest(identity)
    assert snap is not None
    assert [w.code for w in snap.warnings] == ["unreadable-file"]


def _many_repos(tmp_path: Path, init_repo: MakeRepo) -> Path:
    root = tmp_path / "code"
    for i in range(6):
        _add_repo(
            root,
            init_repo,
            f"r{i}",
            {"composer.json": f'{{"require": {{"acme/p{i}": "^1.0"}}}}', "README.md": str(i)},
        )
    nested = root / "group"
    nested.mkdir()
    _add_repo(nested, init_repo, "deep", {"composer.json": COMPOSER})
    empty = init_repo("empty")  # no commits: discovery works, scanning fails
    git(empty, "remote", "add", "origin", "git@gitlab.example.com:example-org/empty.git")
    empty.rename(root / "empty")
    return root


def _run_everything(root: Path, data: Path, workers: int) -> tuple[object, ...]:
    engine = open_engine(data / "dormouse.db")
    settings = Settings(data_dir=data, scan_workers=workers)
    found = discover(str(root), settings=settings, engine=engine, now=T0)
    catalog = Catalog(engine)
    for repo in catalog.list_repos():
        catalog.track(repo.identity, category="c", now=T0)
    report = scan_tracked(settings=settings, engine=engine, now=T0)
    store = SnapshotStore(engine)
    snaps = {r.identity: store.latest(r.identity) for r in catalog.list_repos()}
    return (
        found,
        report,
        {i: s.model_dump() if s else None for i, s in snaps.items()},
        catalog.list_repos(),
    )


def test_results_are_identical_for_one_and_four_workers(
    tmp_path: Path, init_repo: MakeRepo
) -> None:
    root = _many_repos(tmp_path, init_repo)
    sequential = _run_everything(root, tmp_path / "seq", workers=1)
    parallel = _run_everything(root, tmp_path / "par", workers=4)
    assert sequential == parallel
    found, report = sequential[0], sequential[1]
    assert len(found.repos) == 8  # type: ignore[attr-defined]
    assert (report.scanned, [i for i, _ in report.failed]) == (  # type: ignore[attr-defined]
        7,
        ["gitlab.example.com/example-org/empty"],
    )


def test_a_failing_repo_does_not_affect_the_others_in_parallel(
    tmp_path: Path, init_repo: MakeRepo, engine: Engine
) -> None:
    root = _many_repos(tmp_path, init_repo)
    settings = Settings(data_dir=tmp_path / "data", scan_workers=4)
    discover(str(root), settings=settings, engine=engine, now=T0)
    for repo in Catalog(engine).list_repos():
        Catalog(engine).track(repo.identity, category="c", now=T0)
    report = scan_tracked(settings=settings, engine=engine, now=T0)
    assert report.scanned == 7
    assert "EmptyRepoError" in report.failed[0][1]


def test_the_database_is_only_touched_from_the_calling_thread(
    tmp_path: Path, init_repo: MakeRepo, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    main = threading.get_ident()
    db_threads: list[int] = []
    for cls, name in (
        (Catalog, "record_discovery"),
        (Catalog, "mark_missing"),
        (Catalog, "list_repos"),
        (SnapshotStore, "save"),
    ):
        original = getattr(cls, name)

        def spy(*args: object, _original: Callable[..., object] = original, **kw: object) -> object:
            db_threads.append(threading.get_ident())
            return _original(*args, **kw)

        monkeypatch.setattr(cls, name, spy)
    scan_threads: set[int] = set()
    real_scan = LocalMountSource.scan

    def tracking_scan(self: LocalMountSource, *args: object, **kw: object) -> object:
        scan_threads.add(threading.get_ident())
        time.sleep(0.05)  # keep workers overlapping so the pool really fans out
        return real_scan(self, *args, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(LocalMountSource, "scan", tracking_scan)

    root = _many_repos(tmp_path, init_repo)
    settings = Settings(data_dir=tmp_path / "data", scan_workers=4)
    discover(str(root), settings=settings, engine=engine, now=T0)
    for repo in Catalog(engine).list_repos():
        Catalog(engine).track(repo.identity, category="c", now=T0)
    scan_tracked(settings=settings, engine=engine, now=T0)

    assert db_threads
    assert set(db_threads) == {main}
    assert main not in scan_threads
    assert len(scan_threads) > 1


def test_a_renamed_remote_is_rekeyed_and_reported_by_discover(
    tmp_path: Path, init_repo: MakeRepo, engine: Engine, settings: Settings
) -> None:
    root = tmp_path / "code"
    repo = _add_repo(root, init_repo, "a", {"composer.json": COMPOSER})
    discover(str(root), settings=settings, engine=engine, now=T0)
    old = "gitlab.example.com/example-org/a"
    Catalog(engine).track(old, category="active", now=T0)
    git(repo, "remote", "set-url", "origin", "git@gitlab.example.com:example-org/renamed.git")

    result = discover(str(root), settings=settings, engine=engine, now=T0 + timedelta(days=1))

    new = "gitlab.example.com/example-org/renamed"
    assert [(r.identity, r.category, r.tracked) for r in result.repos] == [(new, "active", True)]
    assert [w.code for w in result.warnings] == ["identity-changed"]
    assert [r.identity for r in Catalog(engine).list_repos()] == [new]


def test_each_repo_is_saved_as_soon_as_it_finishes(
    tmp_path: Path, init_repo: MakeRepo, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "code"
    _add_repo(root, init_repo, "fast", {"composer.json": COMPOSER})
    _add_repo(root, init_repo, "slow", {"composer.json": COMPOSER})
    settings = Settings(data_dir=tmp_path / "data", scan_workers=2)
    discover(str(root), settings=settings, engine=engine, now=T0)
    for repo in Catalog(engine).list_repos():
        Catalog(engine).track(repo.identity, category="c", now=T0)

    release = threading.Event()
    real_scan = LocalMountSource.scan

    def gated_scan(self: LocalMountSource, path: str, **kw: object) -> object:
        if path.endswith("slow"):
            assert release.wait(timeout=10)
        return real_scan(self, path, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(LocalMountSource, "scan", gated_scan)
    runner = threading.Thread(
        target=scan_tracked, kwargs={"settings": settings, "engine": engine, "now": T0}
    )
    runner.start()
    store = SnapshotStore(engine)
    try:
        deadline = time.monotonic() + 10
        while store.latest("gitlab.example.com/example-org/fast") is None:
            assert time.monotonic() < deadline, "fast repo was not saved while slow one ran"
            time.sleep(0.02)
        assert store.latest("gitlab.example.com/example-org/slow") is None
    finally:
        release.set()
        runner.join(timeout=10)
    assert store.latest("gitlab.example.com/example-org/slow") is not None


def test_rediscovery_keeps_upstream_when_its_reclone_is_in_another_scan_dir(
    tmp_path: Path, init_repo: MakeRepo, engine: Engine, settings: Settings
) -> None:
    first, second = tmp_path / "a", tmp_path / "b"
    checkout = _add_repo(first, init_repo, "app", {"composer.json": COMPOSER})
    second.mkdir()
    discover(str(first), settings=settings, engine=engine, now=T0)
    discover(str(second), settings=settings, engine=engine, now=T0)
    upstream = "gitlab.example.com/example-org/app"
    Catalog(engine).track(upstream, category="c", now=T0)
    # Repoint the checkout to a fork, and re-clone upstream into the second scan dir.
    git(checkout, "remote", "set-url", "origin", "git@gitlab.example.com:me/app.git")
    _add_repo(second, init_repo, "app-upstream", {"composer.json": COMPOSER})
    reclone = second / "app-upstream"
    git(reclone, "remote", "set-url", "origin", "git@gitlab.example.com:example-org/app.git")

    rediscover(settings=settings, engine=engine, now=T0)

    repos = {r.identity: r for r in Catalog(engine).list_repos()}
    assert (repos[upstream].tracked, repos[upstream].path) == (True, str(reclone))
    assert repos["gitlab.example.com/me/app"].tracked is False
