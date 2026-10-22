"""Shared fixtures: a deterministic, isolated git environment for building temp repos."""

import os
import shutil
import subprocess
from collections.abc import Callable, Iterator, Mapping
from datetime import timedelta
from pathlib import Path

import pytest

from dormouse.http import HttpClient

COMMIT_DATE = "2024-01-02T03:04:05+00:00"


def git(repo: Path, *args: str) -> str:
    """Run git in ``repo`` with the deterministic test environment and return stdout."""
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=os.environ.copy(),
    )
    return result.stdout.strip()


@pytest.fixture(scope="session")
def _git_env(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    home = tmp_path_factory.mktemp("gitconfig")
    config = home / "gitconfig"
    config.write_text("[init]\n\tdefaultBranch = main\n[commit]\n\tgpgsign = false\n")
    return {
        "GIT_CONFIG_GLOBAL": str(config),
        "GIT_CONFIG_SYSTEM": os.devnull,
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
        "GIT_AUTHOR_DATE": COMMIT_DATE,
        "GIT_COMMITTER_DATE": COMMIT_DATE,
    }


@pytest.fixture(autouse=True)
def git_env(_git_env: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    for key, value in _git_env.items():
        monkeypatch.setenv(key, value)
    return _git_env


@pytest.fixture(scope="session")
def _template_repo(_git_env: dict[str, str], tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("template") / "repo"
    path.mkdir()
    subprocess.run(
        ["git", "init", "--quiet", str(path)],
        check=True,
        env={**os.environ, **_git_env},
    )
    return path


@pytest.fixture
def init_repo(_template_repo: Path, tmp_path: Path) -> Callable[..., Path]:
    """Return a factory that copies the template (an empty ``main`` repo) into tmp_path."""

    def _make(name: str = "repo") -> Path:
        dest = tmp_path / name
        shutil.copytree(_template_repo, dest)
        return dest

    return _make


def commit_files(repo: Path, files: Mapping[str, str | bytes], message: str = "commit") -> str:
    """Write files, commit them and return the new commit sha."""
    for rel, content in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content)
    git(repo, "add", "-A")
    git(repo, "commit", "--quiet", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def fake_origin(
    repo: Path,
    *,
    url: str = "https://gitlab.example.com/example-org/app.git",
    branch: str = "main",
    set_head: bool = True,
) -> None:
    """Pretend ``repo`` was cloned: add origin, remote-tracking ref and (optionally) origin/HEAD."""
    git(repo, "remote", "add", "origin", url)
    git(repo, "update-ref", f"refs/remotes/origin/{branch}", "HEAD")
    if set_head:
        git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", f"refs/remotes/origin/{branch}")


@pytest.fixture
def http_client(tmp_path: Path) -> Iterator[HttpClient]:
    """A client with no real waiting; pair it with ``respx.mock`` so nothing leaves the test."""
    with HttpClient(
        cache_dir=tmp_path / "http-cache",
        ttl=timedelta(hours=6),
        timeout=5,
        user_agent="dormouse-test/1",
        default_interval=0,
        sleep=lambda _: None,
    ) as client:
        yield client
