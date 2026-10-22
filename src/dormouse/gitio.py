"""Read-only git access using plumbing commands only.

Never runs ``status``/``diff``/``fetch`` and neutralises repo-controlled hooks and fsmonitor,
because the scanned repos are untrusted input.
"""

import os
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from dormouse.contract.snapshot import RefRung, SnapshotWarning

DEFAULT_BRANCHES = ("main", "master", "develop")
MAX_BLOB_BYTES = 5 * 1024 * 1024
TIMEOUT_SECONDS = 30

_HARDENING = [
    "-c",
    "safe.directory=*",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.hooksPath=/dev/null",
]


class GitError(Exception):
    """A git command failed."""


class EmptyRepoError(GitError):
    """The repo has no commits."""


class BlobTooLargeError(GitError):
    """A file exceeds the read cap."""


@dataclass(frozen=True)
class ResolvedRef:
    name: str
    rung: RefRung
    sha: str
    warnings: list[SnapshotWarning] = field(default_factory=list)


class GitRepo:
    def __init__(self, path: Path, *, max_blob_bytes: int = MAX_BLOB_BYTES) -> None:
        self.path = path
        self.max_blob_bytes = max_blob_bytes

    def run(self, *args: str, check: bool = True) -> bytes:
        """Run one git plumbing command; with ``check=False`` failure yields empty output."""
        env = {
            **os.environ,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_OPTIONAL_LOCKS": "0",
            "LC_ALL": "C",
        }
        try:
            result = subprocess.run(
                ["git", *_HARDENING, "-C", str(self.path), *args],
                capture_output=True,
                env=env,
                timeout=TIMEOUT_SECONDS,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise GitError(f"git {args[0]} timed out in {self.path}") from exc
        if check and result.returncode != 0:
            raise GitError(f"git {args[0]} failed in {self.path}: {result.stderr.decode().strip()}")
        if not check and result.returncode != 0:
            return b""
        return result.stdout

    def _verify(self, full_ref: str) -> str | None:
        args = ["rev-parse", "--verify", "--quiet", "--end-of-options", f"{full_ref}^{{commit}}"]
        out = self.run(*args, check=False)
        sha = out.decode().strip()
        return sha or None

    def resolve_ref(self) -> ResolvedRef:
        """Walk the default-branch ladder; the winning commit sha is used from then on."""
        sha = self._verify("refs/remotes/origin/HEAD")
        if sha:
            target = self.run("symbolic-ref", "--short", "refs/remotes/origin/HEAD", check=False)
            return ResolvedRef(target.decode().strip() or "origin/HEAD", RefRung.ORIGIN_HEAD, sha)
        for rung, prefix, shown in (
            (RefRung.ORIGIN_BRANCH, "refs/remotes/origin/", "origin/"),
            (RefRung.LOCAL_BRANCH, "refs/heads/", ""),
        ):
            found = [
                (f"{shown}{branch}", s)
                for branch in DEFAULT_BRANCHES
                if (s := self._verify(f"{prefix}{branch}"))
            ]
            if found:
                name, sha = found[0]
                warnings = []
                if len(found) > 1:
                    others = ", ".join(n for n, _ in found[1:])
                    warnings.append(
                        SnapshotWarning(
                            code="ambiguous-default-branch",
                            message=f"chose {name}; also present: {others}",
                        )
                    )
                return ResolvedRef(name, rung, sha, warnings)
        sha = self._verify("HEAD")
        if sha:
            return ResolvedRef("HEAD", RefRung.HEAD, sha)
        raise EmptyRepoError(f"no commits in {self.path}")

    def commit_time(self, sha: str) -> datetime:
        out = self.run("log", "-1", "--format=%ct", sha, "--").decode().strip()
        return datetime.fromtimestamp(int(out), UTC)

    def last_fetch_time(self) -> datetime | None:
        out = self.run("rev-parse", "--git-path", "FETCH_HEAD", check=False).decode().strip()
        if not out:
            return None
        fetch_head = self.path / out
        try:
            return datetime.fromtimestamp(fetch_head.stat().st_mtime, UTC)
        except OSError:
            return None

    def remote_url(self) -> str | None:
        """``origin``'s URL, else the only remote's, else None."""
        origin = self.run("config", "--get", "remote.origin.url", check=False).decode().strip()
        if origin:
            return origin
        listing = self.run("config", "--get-regexp", r"^remote\..*\.url$", check=False)
        urls = [line.split(" ", 1)[1] for line in listing.decode().splitlines() if " " in line]
        return urls[0] if len(urls) == 1 else None

    def tree(self, sha: str) -> "GitTree":
        return GitTree(self, sha)


class GitTree:
    """A ``Tree`` over one commit. Reads blobs from the object database, never the worktree."""

    def __init__(self, repo: GitRepo, sha: str) -> None:
        self._repo = repo
        self._blobs: dict[str, str] | None = None
        self._sha = sha

    def _entries(self) -> dict[str, str]:
        if self._blobs is None:
            raw = self._repo.run("ls-tree", "-r", "-z", self._sha)
            blobs: dict[str, str] = {}
            for entry in raw.split(b"\0"):
                if not entry:
                    continue
                meta, _, path = entry.partition(b"\t")
                _mode, kind, blob = meta.decode().split(" ")
                if kind == "blob":
                    blobs[path.decode("utf-8", "surrogateescape")] = blob
            self._blobs = blobs
        return self._blobs

    def paths(self) -> list[str]:
        return list(self._entries())

    def read(self, path: str) -> bytes:
        blob = self._entries()[path]
        size = int(self._repo.run("cat-file", "-s", blob).decode().strip())
        if size > self._repo.max_blob_bytes:
            raise BlobTooLargeError(f"{path} is {size} bytes")
        return self._repo.run("cat-file", "blob", blob)
