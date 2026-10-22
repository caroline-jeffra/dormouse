"""The RepoSource seam. M1 has one source (local mounts); gh/glab would be another."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from dormouse.contract.snapshot import Snapshot


@dataclass(frozen=True)
class DiscoveredRepo:
    identity: str
    name: str
    remote_url: str | None
    host_path: str
    last_fetch_at: datetime | None


@dataclass(frozen=True)
class DiscoveryFailure:
    """A repo that was found but could not be read; it is skipped, not fatal."""

    host_path: str
    error: str


@dataclass
class Discovery:
    repos: list[DiscoveredRepo] = field(default_factory=list)
    failed: list[DiscoveryFailure] = field(default_factory=list)


class RepoSource(Protocol):
    def discover(self, host_path: str) -> Discovery:
        """Find git repos under ``host_path``; one unreadable repo never aborts the rest."""
        ...

    def exists(self, host_path: str) -> bool:
        """Whether the checkout at ``host_path`` is still there."""
        ...

    def scan(self, host_path: str, *, identity: str, now: datetime) -> Snapshot:
        """Read the repo at ``host_path`` at its default-branch ref into a snapshot."""
        ...
