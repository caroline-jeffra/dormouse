"""The RepoSource seam. M1 has one source (local mounts); gh/glab would be another."""

from dataclasses import dataclass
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


class RepoSource(Protocol):
    def discover(self, host_path: str) -> list[DiscoveredRepo]:
        """Find git repos under ``host_path``."""
        ...

    def exists(self, host_path: str) -> bool:
        """Whether the checkout at ``host_path`` is still there."""
        ...

    def scan(self, host_path: str, *, identity: str, now: datetime) -> Snapshot:
        """Read the repo at ``host_path`` at its default-branch ref into a snapshot."""
        ...
