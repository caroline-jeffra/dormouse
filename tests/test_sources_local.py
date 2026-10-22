from collections.abc import Callable
from pathlib import Path

import pytest

from dormouse.config import Mount
from dormouse.sources.local import LocalMountSource, PathOutsideMountsError
from tests.conftest import commit_files, fake_origin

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
    found = {r.host_path: r for r in source.discover(str(root))}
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
    assert LocalMountSource().discover(str(root)) == []


def test_the_scan_root_may_itself_be_a_repo(init_repo: MakeRepo) -> None:
    repo = init_repo()
    commit_files(repo, {"a": "1"})
    assert [r.host_path for r in LocalMountSource().discover(str(repo))] == [str(repo)]


def test_host_paths_are_translated_through_mounts(tmp_path: Path, init_repo: MakeRepo) -> None:
    root = _tree(tmp_path, init_repo)
    source = LocalMountSource(
        mounts=[Mount(host_path=Path("/Users/example/code"), container_path=root)],
        exclude_dirs=["node_modules"],
    )
    found = source.discover("/Users/example/code")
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
