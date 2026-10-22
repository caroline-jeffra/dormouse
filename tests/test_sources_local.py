import os
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from dormouse import gitio
from dormouse.config import Mount
from dormouse.gitio import GitError, GitRepo
from dormouse.sources.base import DiscoveryFailure
from dormouse.sources.local import LocalMountSource, PathOutsideMountsError
from tests.conftest import commit_files, fake_origin, git

MakeRepo = Callable[..., Path]


def _tree(tmp_path: Path, init_repo: MakeRepo) -> Path:
    root = tmp_path / "code"
    root.mkdir()
    a = init_repo("a")
    commit_files(a, {"README.md": "x"})
    fake_origin(a, url="git@gitlab.example.com:example-org/a.git")
    (root / "group").mkdir()
    (a).rename(root / "a")
    b = init_repo("b")
    commit_files(b, {"README.md": "x"})
    b.rename(root / "group" / "b")
    hidden = init_repo("c")
    commit_files(hidden, {"README.md": "x"})
    (root / "node_modules").mkdir()
    hidden.rename(root / "node_modules" / "c")
    nested = root / "a" / "vendor" / "inner"
    nested.mkdir(parents=True)
    (nested / ".git").mkdir()
    (root / "plain").mkdir()
    (root / "plain" / "file.txt").write_text("x")
    return root


def test_discover_finds_repos_stops_at_repos_and_skips_excluded_dirs(
    tmp_path: Path, init_repo: MakeRepo
) -> None:
    root = _tree(tmp_path, init_repo)
    source = LocalMountSource(exclude_dirs=["node_modules"], hostname="laptop")
    found = {r.host_path: r for r in source.discover(str(root)).repos}
    assert set(found) == {str(root / "a"), str(root / "group" / "b")}
    assert found[str(root / "a")].identity == "gitlab.example.com/example-org/a"
    assert found[str(root / "a")].remote_url == "git@gitlab.example.com:example-org/a.git"
    assert found[str(root / "group" / "b")].identity == f"local:laptop:{root / 'group' / 'b'}"


def test_symlinks_are_not_followed(tmp_path: Path, init_repo: MakeRepo) -> None:
    root = tmp_path / "code"
    root.mkdir()
    elsewhere = init_repo("elsewhere")
    commit_files(elsewhere, {"a": "1"})
    (root / "link").symlink_to(elsewhere, target_is_directory=True)
    assert LocalMountSource().discover(str(root)).repos == []


def test_the_scan_root_may_itself_be_a_repo(init_repo: MakeRepo) -> None:
    repo = init_repo()
    commit_files(repo, {"a": "1"})
    assert [r.host_path for r in LocalMountSource().discover(str(repo)).repos] == [str(repo)]


def test_host_paths_are_translated_through_mounts(tmp_path: Path, init_repo: MakeRepo) -> None:
    root = _tree(tmp_path, init_repo)
    source = LocalMountSource(
        mounts=[Mount(host_path=Path("/Users/example/code"), container_path=root)],
        exclude_dirs=["node_modules"],
    )
    found = source.discover("/Users/example/code").repos
    assert sorted(r.host_path for r in found) == [
        "/Users/example/code/a",
        "/Users/example/code/group/b",
    ]
    assert source.to_container("/Users/example/code/a") == root / "a"
    assert source.to_host(root / "a") == "/Users/example/code/a"


def test_path_outside_mounts_is_a_typed_error(tmp_path: Path) -> None:
    source = LocalMountSource(mounts=[Mount(host_path=Path("/h"), container_path=tmp_path)])
    with pytest.raises(PathOutsideMountsError):
        source.discover("/somewhere/else")


def test_no_mounts_means_identity_mapping(tmp_path: Path) -> None:
    assert LocalMountSource().to_container(str(tmp_path)) == tmp_path


def test_exists_checks_the_checkout(init_repo: MakeRepo) -> None:
    repo = init_repo()
    source = LocalMountSource()
    assert source.exists(str(repo)) is True
    assert source.exists(str(repo / "nope")) is False


def _plain_repo(init_repo: MakeRepo, root: Path, name: str) -> Path:
    repo = init_repo(name)
    commit_files(repo, {"README.md": "x"})
    fake_origin(repo, url=f"git@gitlab.example.com:example-org/{name}.git")
    return repo.rename(root / name)


def test_non_utf8_remote_url_does_not_abort_discovery(tmp_path: Path, init_repo: MakeRepo) -> None:
    root = tmp_path / "code"
    root.mkdir()
    _plain_repo(init_repo, root, "good")
    odd = init_repo("odd")
    commit_files(odd, {"README.md": "x"})
    with (odd / ".git" / "config").open("ab") as config:
        config.write(b'[remote "origin"]\n\turl = https://gitlab.example.com/org/\xff\xfe.git\n')
    odd.rename(root / "odd")

    discovery = LocalMountSource(hostname="laptop").discover(str(root))

    assert discovery.failed == []
    found = {r.host_path: r for r in discovery.repos}
    assert found[str(root / "good")].identity == "gitlab.example.com/example-org/good"
    assert found[str(root / "odd")].remote_url == "https://gitlab.example.com/org/��.git"


def test_one_unreadable_repo_is_reported_and_the_rest_still_discovered(
    tmp_path: Path, init_repo: MakeRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "code"
    root.mkdir()
    _plain_repo(init_repo, root, "good")
    bad = _plain_repo(init_repo, root, "bad")
    real = GitRepo.remote_url

    def flaky(self: GitRepo) -> str | None:
        if self.path == bad:
            raise GitError("git config timed out")
        return real(self)

    monkeypatch.setattr(GitRepo, "remote_url", flaky)

    discovery = LocalMountSource().discover(str(root))

    assert [r.host_path for r in discovery.repos] == [str(root / "good")]
    assert discovery.failed == [DiscoveryFailure(str(bad), "GitError: git config timed out")]


def test_a_config_include_of_stdin_never_reads_the_callers_stdin(
    init_repo: MakeRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = init_repo()
    commit_files(repo, {"README.md": "x"})
    fake_origin(repo, url="https://gitlab.example.com/example-org/app.git")
    git(repo, "config", "include.path", "/dev/stdin")
    monkeypatch.setattr(gitio, "TIMEOUT_SECONDS", 5)
    read_end, write_end = os.pipe()  # a stdin that never delivers EOF
    saved = os.dup(0)
    os.dup2(read_end, 0)
    try:
        started = time.monotonic()
        url = GitRepo(repo).remote_url()
        elapsed = time.monotonic() - started
    finally:
        os.dup2(saved, 0)
        for fd in (saved, read_end, write_end):
            os.close(fd)
    assert url == "https://gitlab.example.com/example-org/app.git"
    assert elapsed < 4


def test_discovered_remote_url_carries_no_credentials(tmp_path: Path, init_repo: MakeRepo) -> None:
    root = tmp_path / "code"
    root.mkdir()
    repo = init_repo("app")
    commit_files(repo, {"README.md": "x"})
    fake_origin(repo, url="https://oauth2:glpat-FAKE0000@gitlab.example.com/example-org/app.git")
    repo.rename(root / "app")
    source = LocalMountSource()

    [found] = source.discover(str(root)).repos
    snapshot = source.scan(str(root / "app"), identity=found.identity, now=datetime.now(UTC))

    assert found.remote_url == "https://gitlab.example.com/example-org/app.git"
    assert found.identity == "gitlab.example.com/example-org/app"
    assert snapshot.repo.remote_url == "https://gitlab.example.com/example-org/app.git"
    assert "FAKE0000" not in snapshot.model_dump_json()
