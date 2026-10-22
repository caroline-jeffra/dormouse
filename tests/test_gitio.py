import os
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from dormouse.contract.snapshot import RefRung
from dormouse.gitio import BlobTooLargeError, EmptyRepoError, GitError, GitRepo
from tests.conftest import commit_files, fake_origin, git

MakeRepo = Callable[..., Path]


def _branch(repo: Path, name: str) -> None:
    git(repo, "branch", name)


def test_origin_head_is_the_first_rung(init_repo: MakeRepo) -> None:
    repo = init_repo()
    sha = commit_files(repo, {"a.txt": "1"})
    fake_origin(repo, branch="trunk")
    ref = GitRepo(repo).resolve_ref()
    assert (ref.name, ref.rung, ref.sha) == ("origin/trunk", RefRung.ORIGIN_HEAD, sha)
    assert ref.warnings == []


def test_origin_branch_rung_when_origin_head_missing(init_repo: MakeRepo) -> None:
    repo = init_repo()
    sha = commit_files(repo, {"a.txt": "1"})
    fake_origin(repo, branch="develop", set_head=False)
    ref = GitRepo(repo).resolve_ref()
    assert (ref.name, ref.rung, ref.sha) == ("origin/develop", RefRung.ORIGIN_BRANCH, sha)


def test_ambiguous_origin_branches_warn_and_pick_main(init_repo: MakeRepo) -> None:
    repo = init_repo()
    commit_files(repo, {"a.txt": "1"})
    fake_origin(repo, branch="main", set_head=False)
    git(repo, "update-ref", "refs/remotes/origin/master", "HEAD")
    ref = GitRepo(repo).resolve_ref()
    assert ref.name == "origin/main"
    assert [w.code for w in ref.warnings] == ["ambiguous-default-branch"]
    assert "origin/main" in ref.warnings[0].message


def test_local_branch_rung_without_remote(init_repo: MakeRepo) -> None:
    repo = init_repo()
    sha = commit_files(repo, {"a.txt": "1"})
    git(repo, "checkout", "--quiet", "-b", "feature")
    ref = GitRepo(repo).resolve_ref()
    assert (ref.name, ref.rung, ref.sha) == ("main", RefRung.LOCAL_BRANCH, sha)


def test_head_is_the_last_resort(init_repo: MakeRepo) -> None:
    repo = init_repo()
    git(repo, "checkout", "--quiet", "-b", "feature")
    sha = commit_files(repo, {"a.txt": "1"})
    ref = GitRepo(repo).resolve_ref()
    assert (ref.name, ref.rung, ref.sha) == ("HEAD", RefRung.HEAD, sha)


def test_uncommitted_working_tree_edits_are_not_seen(init_repo: MakeRepo) -> None:
    repo = init_repo()
    sha = commit_files(repo, {"composer.json": "committed"})
    (repo / "composer.json").write_text("edited")
    (repo / "new.txt").write_text("untracked")
    tree = GitRepo(repo).tree(sha)
    assert tree.paths() == ["composer.json"]
    assert tree.read("composer.json") == b"committed"


def test_empty_repo_is_a_typed_error(init_repo: MakeRepo) -> None:
    with pytest.raises(EmptyRepoError):
        GitRepo(init_repo()).resolve_ref()


def test_remote_url_prefers_origin_then_only_remote_then_none(init_repo: MakeRepo) -> None:
    repo = init_repo()
    commit_files(repo, {"a.txt": "1"})
    assert GitRepo(repo).remote_url() is None
    git(repo, "remote", "add", "upstream", "git@gitlab.example.com:example-org/up.git")
    assert GitRepo(repo).remote_url() == "git@gitlab.example.com:example-org/up.git"
    git(repo, "remote", "add", "other", "git@gitlab.example.com:example-org/other.git")
    assert GitRepo(repo).remote_url() is None
    git(repo, "remote", "add", "origin", "git@gitlab.example.com:example-org/app.git")
    assert GitRepo(repo).remote_url() == "git@gitlab.example.com:example-org/app.git"


def test_commit_time_is_the_committer_date(init_repo: MakeRepo) -> None:
    repo = init_repo()
    sha = commit_files(repo, {"a.txt": "1"})
    assert GitRepo(repo).commit_time(sha) == datetime(2024, 1, 2, 3, 4, 5, tzinfo=UTC)


def test_last_fetch_time_comes_from_fetch_head(init_repo: MakeRepo) -> None:
    repo = init_repo()
    commit_files(repo, {"a.txt": "1"})
    assert GitRepo(repo).last_fetch_time() is None
    fetch_head = repo / ".git" / "FETCH_HEAD"
    fetch_head.write_text("")
    os.utime(fetch_head, (1_700_000_000, 1_700_000_000))
    assert GitRepo(repo).last_fetch_time() == datetime.fromtimestamp(1_700_000_000, UTC)


def test_oversize_blob_is_refused(init_repo: MakeRepo) -> None:
    repo = init_repo()
    sha = commit_files(repo, {"big.bin": b"x" * 100, "small.txt": "ok"})
    tree = GitRepo(repo, max_blob_bytes=50).tree(sha)
    assert tree.read("small.txt") == b"ok"
    with pytest.raises(BlobTooLargeError):
        tree.read("big.bin")


def test_submodules_are_skipped_and_nested_paths_listed(init_repo: MakeRepo) -> None:
    repo = init_repo()
    commit_files(repo, {"a/b/c.txt": "1", "top.txt": "2"})
    sub = init_repo("sub")
    sub_sha = commit_files(sub, {"s.txt": "s"})
    git(repo, "update-index", "--add", "--cacheinfo", f"160000,{sub_sha},vendor/sub")
    git(repo, "commit", "--quiet", "-m", "add submodule")
    tree = GitRepo(repo).tree(GitRepo(repo).resolve_ref().sha)
    assert sorted(tree.paths()) == ["a/b/c.txt", "top.txt"]


def test_dot_git_file_is_supported(init_repo: MakeRepo, tmp_path: Path) -> None:
    repo = init_repo()
    commit_files(repo, {"a.txt": "1"})
    moved = tmp_path / "gitdir"
    (repo / ".git").rename(moved)
    (repo / ".git").write_text(f"gitdir: {moved}\n")
    ref = GitRepo(repo).resolve_ref()
    assert GitRepo(repo).tree(ref.sha).read("a.txt") == b"1"


def test_commit_time_never_runs_a_repo_configured_signature_program(
    init_repo: MakeRepo, tmp_path: Path
) -> None:
    repo = init_repo()
    commit_files(repo, {"a.txt": "1"})
    marker = tmp_path / "pwned"
    evil = tmp_path / "evil-gpg"
    evil.write_text(f"#!/bin/sh\ntouch '{marker}'\nexit 1\n")
    evil.chmod(0o755)
    for program in ("gpg.program", "gpg.ssh.program", "gpg.x509.program"):
        git(repo, "config", program, str(evil))
    git(repo, "config", "log.showSignature", "true")
    tree = git(repo, "rev-parse", "HEAD^{tree}")
    signature = "-----BEGIN PGP SIGNATURE-----\n \n iQEzBAABCAAdFiEE\n -----END PGP SIGNATURE-----"
    body = (
        f"tree {tree}\n"
        "author Test <test@example.com> 1700000000 +0100\n"
        "committer Test <test@example.com> 1700000000 +0100\n"
        f"gpgsig {signature}\n"
        "\n"
        "signed\n"
    )
    signed = subprocess.run(
        ["git", "-C", str(repo), "hash-object", "-t", "commit", "-w", "--stdin"],
        input=body,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    git(repo, "update-ref", "refs/heads/main", signed)

    gitrepo = GitRepo(repo)
    ref = gitrepo.resolve_ref()
    assert ref.sha == signed
    assert gitrepo.commit_time(ref.sha) == datetime.fromtimestamp(1_700_000_000, UTC)
    assert not marker.exists()


def test_missing_object_in_a_promisor_repo_never_lazy_fetches(
    init_repo: MakeRepo, tmp_path: Path
) -> None:
    repo = init_repo()
    sha = commit_files(repo, {"package.json": '{"name": "app"}'})
    blob = git(repo, "rev-parse", "HEAD:package.json")
    (repo / ".git" / "objects" / blob[:2] / blob[2:]).unlink()
    marker = tmp_path / "pwned"
    evil = tmp_path / "evil-uploadpack"
    evil.write_text(f"#!/bin/sh\ntouch '{marker}'\nexit 1\n")
    evil.chmod(0o755)
    origin = tmp_path / "origin.git"
    origin.mkdir()
    git(repo, "config", "core.repositoryformatversion", "1")
    git(repo, "config", "extensions.partialClone", "origin")
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "config", "remote.origin.promisor", "true")
    git(repo, "config", "remote.origin.uploadpack", str(evil))
    git(repo, "config", "core.sshCommand", str(evil))

    tree = GitRepo(repo).tree(sha)
    with pytest.raises(GitError):
        tree.read("package.json")
    assert not marker.exists()
