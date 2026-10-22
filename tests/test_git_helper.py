from collections.abc import Callable
from pathlib import Path

from tests.conftest import commit_files, fake_origin, git


def test_commits_are_deterministic_and_isolated(init_repo: Callable[..., Path]) -> None:
    repo = init_repo("a")
    sha_a = commit_files(repo, {"x.txt": "hi"})
    other = init_repo("b")
    sha_b = commit_files(other, {"x.txt": "hi"})
    assert sha_a == sha_b
    assert git(repo, "branch", "--show-current") == "main"


def test_fake_origin_sets_remote_head(init_repo: Callable[..., Path]) -> None:
    repo = init_repo()
    sha = commit_files(repo, {"x.txt": "hi"})
    fake_origin(repo)
    assert git(repo, "rev-parse", "origin/HEAD") == sha
    assert git(repo, "config", "--get", "remote.origin.url").endswith("app.git")
