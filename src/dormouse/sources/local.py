"""LocalMountSource: repos on the local filesystem, possibly seen through container mounts."""

import os
import socket
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path, PurePath

from dormouse.config import Limits, Mount
from dormouse.contract.identity import local_identity, normalise_remote
from dormouse.contract.snapshot import Snapshot
from dormouse.gitio import GitRepo, GitTooOldError
from dormouse.ingest import IngestMeta, ingest
from dormouse.parallel import Failed, map_isolated
from dormouse.sources.base import DiscoveredRepo, Discovery, DiscoveryFailure


class PathOutsideMountsError(Exception):
    """A host path is not under any configured mount."""


class LocalMountSource:
    def __init__(
        self,
        mounts: Sequence[Mount] = (),
        exclude_dirs: Sequence[str] = (),
        hostname: str | None = None,
        *,
        limits: Limits = Limits(),  # noqa: B008  (frozen)
        workers: int = 1,
    ) -> None:
        self._mounts = list(mounts)
        self._exclude = set(exclude_dirs)
        self._hostname = hostname or socket.gethostname()
        self._limits = limits
        self._workers = workers

    def to_container(self, host_path: str) -> Path:
        if not self._mounts:
            return Path(host_path)
        for mount in self._mounts:
            if PurePath(host_path).is_relative_to(mount.host_path):
                relative = PurePath(host_path).relative_to(mount.host_path)
                return mount.container_path / relative
        raise PathOutsideMountsError(host_path)

    def to_host(self, container_path: Path) -> str:
        if not self._mounts:
            return str(container_path)
        for mount in self._mounts:
            if container_path.is_relative_to(mount.container_path):
                return str(mount.host_path / container_path.relative_to(mount.container_path))
        raise PathOutsideMountsError(str(container_path))

    def _identity(self, repo: GitRepo, host_path: str) -> str:
        remote = repo.remote_url()
        if remote:
            try:
                return normalise_remote(remote)
            except ValueError:
                pass
        return local_identity(self._hostname, host_path)

    def _find_repos(self, root: Path) -> list[Path]:
        found: list[Path] = []
        stack = [root]
        while stack:
            directory = stack.pop()
            try:
                entries = sorted(os.scandir(directory), key=lambda e: e.name)
            except OSError:
                continue
            if any(e.name == ".git" for e in entries):
                found.append(directory)
                continue  # stop at a repo
            stack.extend(
                Path(e.path)
                for e in reversed(entries)
                if e.is_dir(follow_symlinks=False) and e.name not in self._exclude
            )
        return found

    def _describe(self, path: Path, shown: str) -> DiscoveredRepo:
        repo = GitRepo(path)
        identity = self._identity(repo, shown)
        return DiscoveredRepo(
            identity=identity,
            name=identity.rsplit("/", 1)[-1] if "/" in identity else path.name,
            remote_url=repo.remote_url(),
            host_path=shown,
            last_fetch_at=repo.last_fetch_time(),
        )

    def discover(self, host_path: str) -> Discovery:
        root = self.to_container(host_path)
        paths = [(path, self.to_host(path)) for path in self._find_repos(root)]
        outcomes = map_isolated(
            lambda item: self._describe(item[0], item[1]), paths, workers=self._workers
        )
        result = Discovery()
        for (_, shown), outcome in zip(paths, outcomes, strict=True):
            if isinstance(outcome, Failed):
                if isinstance(outcome.error, GitTooOldError):
                    raise outcome.error
                # scanned repos are untrusted; one must not stop the rest
                error = outcome.error
                result.failed.append(DiscoveryFailure(shown, f"{type(error).__name__}: {error}"))
            else:
                result.repos.append(outcome)
        result.repos.sort(key=lambda r: r.host_path)
        result.failed.sort(key=lambda f: f.host_path)
        return result

    def exists(self, host_path: str) -> bool:
        try:
            return (self.to_container(host_path) / ".git").exists()
        except PathOutsideMountsError:
            return False

    def scan(self, host_path: str, *, identity: str, now: datetime) -> Snapshot:
        repo = GitRepo(
            self.to_container(host_path),
            max_blob_bytes=self._limits.max_blob_bytes,
            max_tree_paths=self._limits.max_tree_paths,
        )
        ref = repo.resolve_ref()
        meta = IngestMeta(
            identity=identity,
            remote_url=repo.remote_url(),
            ref_name=ref.name,
            ref_rung=ref.rung,
            sha=ref.sha,
            last_commit_at=repo.commit_time(ref.sha),
            last_fetch_at=repo.last_fetch_time(),
            scanned_at=now,
            exclude_dirs=sorted(self._exclude),
            warnings=list(ref.warnings),
        )
        return ingest(repo.tree(ref.sha), meta, max_read_bytes=self._limits.max_read_bytes)
