import os
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from dormouse.contract.snapshot import RefRung
from dormouse.gitio import (
    MAX_COMMIT_HEADER_BYTES,
    BlobTooLargeError,
    EmptyRepoError,
    GitError,
    GitRepo,
)
from dormouse.tree import TreeTooLargeError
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


class _SpyPopen(subprocess.Popen):  # type: ignore[type-arg]
    instances: list["_SpyPopen"] = []  # noqa: RUF012

    def __init__(self, *args: object, **kwargs: object) -> None:
        self.kwargs = kwargs
        super().__init__(*args, **kwargs)  # type: ignore[call-overload]
        if "core.hooksPath=/dev/null" in str(args):  # only dormouse's hardened git calls
            self.instances.append(self)


@pytest.fixture
def spawned(monkeypatch: pytest.MonkeyPatch) -> list[_SpyPopen]:
    _SpyPopen.instances = []
    monkeypatch.setattr(subprocess, "Popen", _SpyPopen)
    return _SpyPopen.instances


def _write_object(repo: Path, kind: str, body: bytes) -> str:
    return (
        subprocess.run(
            ["git", "-C", str(repo), "hash-object", "-t", kind, "-w", "--literally", "--stdin"],
            input=body,
            check=True,
            capture_output=True,
        )
        .stdout.decode()
        .strip()
    )


def test_tree_listing_aborts_past_the_path_limit(init_repo: MakeRepo) -> None:
    repo = init_repo()
    sha = commit_files(repo, {f"d/f{i}.txt": "x" for i in range(10)})
    assert len(GitRepo(repo, max_tree_paths=10).tree(sha).paths()) == 10
    with pytest.raises(TreeTooLargeError, match="more than 9 paths"):
        GitRepo(repo, max_tree_paths=9).tree(sha).paths()


def test_tree_listing_is_streamed_and_the_process_killed_on_abort(
    init_repo: MakeRepo, spawned: list[_SpyPopen]
) -> None:
    repo = init_repo()
    sha = commit_files(repo, {f"f{i}.txt": "x" for i in range(300)})
    with pytest.raises(TreeTooLargeError):
        GitRepo(repo, max_tree_paths=5).tree(sha).paths()
    assert len(spawned) == 1
    assert spawned[0].returncode is not None


def test_tree_entry_with_an_absurd_path_length_is_a_limit_error(init_repo: MakeRepo) -> None:
    repo = init_repo()
    blob = _write_object(repo, "blob", b"x")
    name = b"a" * 20_000
    tree = _write_object(repo, "tree", b"100644 " + name + b"\0" + bytes.fromhex(blob))
    commit = _write_object(
        repo,
        "commit",
        f"tree {tree}\nauthor T <t@example.com> 1 +0000\n"
        f"committer T <t@example.com> 1 +0000\n\nm\n".encode(),
    )
    with pytest.raises(TreeTooLargeError):
        GitRepo(repo).tree(commit).paths()


def test_a_tree_entry_naming_a_tag_is_not_read_as_a_blob(init_repo: MakeRepo) -> None:
    repo = init_repo()
    commit_files(repo, {"seed.txt": "s"})
    big = _write_object(repo, "blob", b"x" * 5000)
    git(repo, "tag", "-a", "-m", "t", "bigtag", big)
    tag = git(repo, "rev-parse", "bigtag")
    assert git(repo, "cat-file", "-t", tag) == "tag"
    tree = _write_object(repo, "tree", b"100644 big.txt\0" + bytes.fromhex(tag))
    commit = _write_object(
        repo,
        "commit",
        f"tree {tree}\nauthor T <t@example.com> 1 +0000\n"
        f"committer T <t@example.com> 1 +0000\n\nm\n".encode(),
    )
    reader = GitRepo(repo, max_blob_bytes=1000).tree(commit)
    assert reader.paths() == ["big.txt"]
    with pytest.raises(GitError, match="not a blob"):
        reader.read("big.txt")


def test_replace_refs_cannot_swap_an_object_past_the_size_check(init_repo: MakeRepo) -> None:
    repo = init_repo()
    sha = commit_files(repo, {"a.txt": "tiny"})
    small = git(repo, "rev-parse", "HEAD:a.txt")
    big = _write_object(repo, "blob", b"x" * 5000)
    git(repo, "replace", small, big)
    assert GitRepo(repo, max_blob_bytes=1000).tree(sha).read("a.txt") == b"tiny"


def test_commit_time_does_not_read_a_huge_message(
    init_repo: MakeRepo, spawned: list[_SpyPopen], tmp_path: Path
) -> None:
    repo = init_repo()
    commit_files(repo, {"a.txt": "1"})
    message = tmp_path / "msg"
    message.write_bytes(b"subject\n\n" + b"m" * 20_000_000)
    git(repo, "commit", "--quiet", "--allow-empty", "-F", str(message))
    sha = git(repo, "rev-parse", "HEAD")
    assert GitRepo(repo).commit_time(sha) == datetime(2024, 1, 2, 3, 4, 5, tzinfo=UTC)
    assert len(spawned) == 1
    assert spawned[0].returncode is not None  # killed or finished; never left running


def test_commit_header_larger_than_the_cap_is_an_error(init_repo: MakeRepo) -> None:
    repo = init_repo()
    commit_files(repo, {"a.txt": "1"})
    tree = git(repo, "rev-parse", "HEAD^{tree}")
    padding = "x" * (MAX_COMMIT_HEADER_BYTES + 10)
    body = (
        f"tree {tree}\nauthor T <t@example.com> 1 +0000\n"
        f"committer T <t@example.com> 1 +0000\nfoo {padding}\n\nm\n"
    )
    commit = _write_object(repo, "commit", body.encode())
    with pytest.raises(GitError, match="header"):
        GitRepo(repo).commit_time(commit)


def test_commit_without_a_message_still_has_its_time(init_repo: MakeRepo) -> None:
    repo = init_repo()
    commit_files(repo, {"a.txt": "1"})
    tree = git(repo, "rev-parse", "HEAD^{tree}")
    body = (
        f"tree {tree}\nauthor T <t@example.com> 1 +0000\n"
        "committer T <t@example.com> 1700000000 +0000\n"
    )
    commit = _write_object(repo, "commit", body.encode())
    assert GitRepo(repo).commit_time(commit) == datetime.fromtimestamp(1_700_000_000, UTC)


def test_streaming_a_failing_command_raises(init_repo: MakeRepo) -> None:
    repo = init_repo()
    commit_files(repo, {"a.txt": "1"})
    with pytest.raises(GitError):
        GitRepo(repo).tree("0" * 40).paths()


def test_every_git_process_gets_its_own_session(
    init_repo: MakeRepo, spawned: list[_SpyPopen], monkeypatch: pytest.MonkeyPatch
) -> None:
    runs: list[dict[str, object]] = []
    real_run = subprocess.run

    def spy_run(*args: object, **kwargs: object) -> object:
        if "core.hooksPath=/dev/null" in str(args):
            runs.append(kwargs)
        return real_run(*args, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr(subprocess, "run", spy_run)
    repo = init_repo()
    sha = commit_files(repo, {"a.txt": "1"})
    gitrepo = GitRepo(repo)
    gitrepo.resolve_ref()
    gitrepo.commit_time(sha)
    gitrepo.tree(sha).read("a.txt")
    assert runs
    assert all(kw.get("start_new_session") is True for kw in runs)
    assert spawned
    assert all(p.kwargs.get("start_new_session") is True for p in spawned)
