"""Read-only git access using plumbing commands only.

Never runs ``status``/``diff``/``fetch`` and neutralises repo-controlled hooks and fsmonitor,
because the scanned repos are untrusted input.
"""

import functools
import os
import re
import subprocess
import tempfile
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from io import BufferedReader
from pathlib import Path
from typing import IO

from dormouse.config import DEFAULT_MAX_BLOB_BYTES, DEFAULT_MAX_TREE_PATHS
from dormouse.contract.identity import redact_url
from dormouse.contract.snapshot import RefRung, SnapshotWarning
from dormouse.tree import FileTooLargeError, TreeTooLargeError

DEFAULT_BRANCHES = ("main", "master", "develop")
# ``ls-tree`` output is capped by bytes as well as by path count, so long paths cannot defeat
# the count; a commit header (everything before the message) is capped likewise.
MAX_TREE_BYTES = 64 * 1024 * 1024
MAX_TREE_ENTRY_BYTES = 8 * 1024
MAX_COMMIT_HEADER_BYTES = 64 * 1024
READ_CHUNK = 64 * 1024
TIMEOUT_SECONDS = 30
# GIT_NO_LAZY_FETCH, which keeps partial-clone repos from running repo-configured transports,
# is ignored by older git.
MIN_GIT_VERSION = (2, 44, 0)

_HARDENING = [
    "-c",
    "safe.directory=*",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "log.showSignature=false",
    "-c",
    "gpg.program=false",
    "-c",
    "gpg.ssh.program=false",
    "-c",
    "gpg.x509.program=false",
    "-c",
    "protocol.allow=never",
]


def _text(raw: bytes) -> str:
    """Decode git output tolerantly: repo-controlled bytes need not be UTF-8."""
    return raw.decode("utf-8", errors="replace")


class GitError(Exception):
    """A git command failed."""


class GitTooOldError(GitError):
    """The installed git is too old (or unrecognisable) to read untrusted repos safely."""


class EmptyRepoError(GitError):
    """The repo has no commits."""


class BlobTooLargeError(GitError, FileTooLargeError):
    """A file exceeds the read cap."""


def _read_version_output() -> str:
    try:
        result = subprocess.run(
            ["git", "--version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=TIMEOUT_SECONDS,
            check=False,
            start_new_session=True,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return _text(result.stdout).strip()


@functools.cache
def git_version() -> tuple[int, int, int]:
    """The installed git's version, read once. Raises ``GitTooOldError`` if unreadable."""
    output = _read_version_output()
    match = re.search(r"\bversion (\d+)\.(\d+)(?:\.(\d+))?", output)
    if not match:
        raise GitTooOldError(
            f"unparseable git version (got {output!r}); "
            f"dormouse requires git >= {_dotted(MIN_GIT_VERSION)}"
        )
    major, minor, patch = match.groups(default="0")
    return int(major), int(minor), int(patch)


def _dotted(version: tuple[int, int, int]) -> str:
    return ".".join(map(str, version))


def require_git_version() -> None:
    """Raise ``GitTooOldError`` unless git is at least ``MIN_GIT_VERSION``."""
    found = git_version()
    if found < MIN_GIT_VERSION:
        raise GitTooOldError(
            f"git {_dotted(found)} is too old: dormouse requires git >= {_dotted(MIN_GIT_VERSION)}"
        )


@dataclass(frozen=True)
class ResolvedRef:
    name: str
    rung: RefRung
    sha: str
    warnings: list[SnapshotWarning] = field(default_factory=list)


@dataclass
class _Running:
    """A streaming git process; ``check`` must be called once its output ran to the end."""

    proc: "subprocess.Popen[bytes]"
    stderr: IO[bytes]
    timed_out: threading.Event
    description: str

    def read(self) -> bytes:
        """The next chunk of output; empty at end of output."""
        stdout = self.proc.stdout
        if not isinstance(stdout, BufferedReader):
            raise GitError(f"{self.description}: no output pipe")
        return stdout.read1(READ_CHUNK)

    def check(self) -> None:
        returncode = self.proc.wait()
        if self.timed_out.is_set():
            raise GitError(f"{self.description} timed out")
        if returncode != 0:
            self.stderr.seek(0)
            message = _text(self.stderr.read(4096)).strip()
            raise GitError(f"{self.description} failed: {message}")


class GitRepo:
    def __init__(
        self,
        path: Path,
        *,
        max_blob_bytes: int = DEFAULT_MAX_BLOB_BYTES,
        max_tree_paths: int = DEFAULT_MAX_TREE_PATHS,
    ) -> None:
        require_git_version()
        self.path = path
        self.max_blob_bytes = max_blob_bytes
        self.max_tree_paths = max_tree_paths

    def _argv(self, args: tuple[str, ...]) -> list[str]:
        return ["git", *_HARDENING, "-C", str(self.path), *args]

    @staticmethod
    def _env() -> dict[str, str]:
        return {
            **os.environ,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_OPTIONAL_LOCKS": "0",
            "LC_ALL": "C",
            # A promisor (partial-clone) repo would otherwise fetch missing objects on demand,
            # running repo-configured transports (uploadpack, sshCommand) and writing objects.
            "GIT_NO_LAZY_FETCH": "1",
            # refs/replace/* is repo-controlled: it could swap any object, size check included.
            "GIT_NO_REPLACE_OBJECTS": "1",
        }

    @contextmanager
    def stream(self, *args: str) -> Iterator[_Running]:
        """Run git with its output readable incrementally; the process is killed on exit.

        Lets a reader stop early (or bail out on a limit) without buffering the whole output.
        """
        with tempfile.TemporaryFile() as stderr:
            proc = subprocess.Popen(
                self._argv(args),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=stderr,
                env=self._env(),
                start_new_session=True,
            )
            timed_out = threading.Event()

            def expire() -> None:
                timed_out.set()
                proc.kill()

            timer = threading.Timer(TIMEOUT_SECONDS, expire)
            timer.start()
            try:
                yield _Running(proc, stderr, timed_out, f"git {args[0]} in {self.path}")
            finally:
                timer.cancel()
                if proc.poll() is None:
                    proc.kill()
                proc.wait()
                if proc.stdout is not None:
                    proc.stdout.close()

    def run(self, *args: str, check: bool = True) -> bytes:
        """Run one git plumbing command; with ``check=False`` failure yields empty output."""
        try:
            result = subprocess.run(
                self._argv(args),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                env=self._env(),
                timeout=TIMEOUT_SECONDS,
                check=False,
                start_new_session=True,
            )
        except subprocess.TimeoutExpired as exc:
            raise GitError(f"git {args[0]} timed out in {self.path}") from exc
        if check and result.returncode != 0:
            raise GitError(f"git {args[0]} failed in {self.path}: {_text(result.stderr).strip()}")
        if not check and result.returncode != 0:
            return b""
        return result.stdout

    def _verify(self, full_ref: str) -> str | None:
        args = ["rev-parse", "--verify", "--quiet", "--end-of-options", f"{full_ref}^{{commit}}"]
        out = self.run(*args, check=False)
        sha = _text(out).strip()
        return sha or None

    def resolve_ref(self) -> ResolvedRef:
        """Walk the default-branch ladder; the winning commit sha is used from then on."""
        sha = self._verify("refs/remotes/origin/HEAD")
        if sha:
            target = self.run("symbolic-ref", "--short", "refs/remotes/origin/HEAD", check=False)
            return ResolvedRef(_text(target).strip() or "origin/HEAD", RefRung.ORIGIN_HEAD, sha)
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
        """The committer timestamp, parsed from the raw commit object.

        Uses ``cat-file`` rather than porcelain ``log``, which honours repo-local
        ``log.showSignature`` and would run a repo-configured ``gpg.program``.
        """
        header = self._commit_header(sha)
        for line in header.split(b"\n"):
            if line.startswith(b"committer "):
                tokens = line.split()
                try:
                    return datetime.fromtimestamp(int(tokens[-2]), UTC)
                except (IndexError, ValueError, OverflowError, OSError) as exc:
                    raise GitError(f"unparseable committer line in {sha}") from exc
        raise GitError(f"commit {sha} has no committer line")

    def _commit_header(self, sha: str) -> bytes:
        """Everything before the first blank line; the message (any size) is never read."""
        header = b""
        with self.stream("cat-file", "commit", sha) as running:
            while chunk := running.read():
                header += chunk
                end = header.find(b"\n\n")
                if end != -1 and end <= MAX_COMMIT_HEADER_BYTES:
                    return header[:end]
                if len(header) > MAX_COMMIT_HEADER_BYTES:
                    raise GitError(f"commit {sha} header exceeds {MAX_COMMIT_HEADER_BYTES} bytes")
            running.check()
        return header

    def last_fetch_time(self) -> datetime | None:
        out = _text(self.run("rev-parse", "--git-path", "FETCH_HEAD", check=False)).strip()
        if not out:
            return None
        fetch_head = self.path / out
        try:
            return datetime.fromtimestamp(fetch_head.stat().st_mtime, UTC)
        except OSError:
            return None

    def remote_url(self) -> str | None:
        """``origin``'s URL, else the only remote's, else None; credentials redacted."""
        origin = _text(self.run("config", "--get", "remote.origin.url", check=False)).strip()
        if origin:
            return redact_url(origin)
        listing = self.run("config", "--get-regexp", r"^remote\..*\.url$", check=False)
        urls = [line.split(" ", 1)[1] for line in _text(listing).splitlines() if " " in line]
        return redact_url(urls[0]) if len(urls) == 1 else None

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
            self._blobs = self._list_blobs()
        return self._blobs

    def _list_blobs(self) -> dict[str, str]:
        """Stream ``ls-tree -r``, aborting past the path-count or byte limit."""
        limit = self._repo.max_tree_paths
        blobs: dict[str, str] = {}
        seen = 0
        total = 0
        pending = b""
        with self._repo.stream("ls-tree", "-r", "-z", self._sha) as running:
            while chunk := running.read():
                total += len(chunk)
                if total > MAX_TREE_BYTES:
                    raise TreeTooLargeError(f"tree listing exceeds {MAX_TREE_BYTES} bytes")
                *entries, pending = (pending + chunk).split(b"\0")
                for entry in (*entries, pending):
                    if len(entry) > MAX_TREE_ENTRY_BYTES:
                        raise TreeTooLargeError(f"tree entry exceeds {MAX_TREE_ENTRY_BYTES} bytes")
                for entry in entries:
                    seen += 1
                    if seen > limit:
                        raise TreeTooLargeError(f"tree lists more than {limit} paths")
                    self._add(blobs, entry)
            running.check()
        if pending:
            self._add(blobs, pending)
        return blobs

    @staticmethod
    def _add(blobs: dict[str, str], entry: bytes) -> None:
        meta, _, path = entry.partition(b"\t")
        _mode, kind, blob = _text(meta).split(" ")
        if kind == "blob":
            blobs[path.decode("utf-8", "surrogateescape")] = blob

    def paths(self) -> list[str]:
        return list(self._entries())

    def read(self, path: str) -> bytes:
        """The blob at ``path``. The type and size are checked on the very id that is read."""
        blob = self._entries()[path]
        kind = _text(self._repo.run("cat-file", "-t", blob)).strip()
        if kind != "blob":
            # A crafted tree can name a tag here; reading it as a blob would peel to its target.
            raise GitError(f"{path} is a {kind} object, not a blob")
        size = int(_text(self._repo.run("cat-file", "-s", blob)).strip())
        if size > self._repo.max_blob_bytes:
            raise BlobTooLargeError(f"{path} is {size} bytes")
        return self._repo.run("cat-file", "blob", blob)
