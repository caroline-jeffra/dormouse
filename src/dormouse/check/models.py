"""Check-stage state: what Dormouse knows about each package, version, image and runtime.

These read-models are the data shape the diff stage consumes. Fetchers produce them, the
store persists them, and nothing here touches git, the network or the database.
"""

from datetime import date, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict


class Severity(StrEnum):
    CRITICAL = "critical"
    HIGH = "high"
    MODERATE = "moderate"
    LOW = "low"

    @property
    def rank(self) -> int:
        return _SEVERITY_RANK[self]


_SEVERITY_RANK = {Severity.LOW: 1, Severity.MODERATE: 2, Severity.HIGH: 3, Severity.CRITICAL: 4}


class TargetStatus(StrEnum):
    OK = "ok"
    UNRESOLVABLE = "unresolvable"
    """The source does not know it (404, private registry): never retried as a failure."""


class _State(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")


class VersionInfo(_State):
    version: str
    stable: bool
    yanked: bool = False
    deprecated: bool = False
    released_at: datetime | None = None


class PackageState(_State):
    """Registry knowledge of one package, keyed by normalised (ecosystem, name)."""

    ecosystem: str
    name: str
    status: TargetStatus
    latest_stable: str | None = None
    versions: tuple[VersionInfo, ...] = ()
    repository_url: str | None = None
    abandoned: bool = False
    checked_at: datetime | None = None
    """Last successful lookup; None if every attempt so far failed."""
    last_attempt_at: datetime | None = None
    error: str | None = None
    error_at: datetime | None = None


class Advisory(_State):
    osv_id: str
    modified: datetime
    withdrawn: datetime | None = None
    aliases: tuple[str, ...] = ()
    summary: str | None = None
    severity: Severity | None = None
    """None means unknown; the diff stage decides how to treat it."""
    affected: tuple[dict[str, Any], ...] = ()
    """OSV ``affected`` entries for this advisory, kept for computing the fixed-in version."""


class VersionAdvisories(_State):
    """The OSV answer for one concrete version: ``osv_ids`` empty means checked and clean."""

    ecosystem: str
    name: str
    version: str
    checked_at: datetime
    osv_ids: tuple[str, ...] = ()


class ImageState(_State):
    """Tag knowledge of one image repository, keyed by normalised (registry, repository)."""

    registry: str
    repository: str
    status: TargetStatus
    tags: tuple[str, ...] = ()
    checked_at: datetime | None = None
    last_attempt_at: datetime | None = None
    error: str | None = None
    error_at: datetime | None = None


class EolRelease(_State):
    product: str
    cycle: str
    eol_from: date | None = None
    is_eol: bool = False
    latest: str | None = None
    fetched_at: datetime


class SourceStatus(StrEnum):
    OK = "ok"
    PARTIAL = "partial"
    FAILED = "failed"
    SKIPPED = "skipped"


class CheckRun(_State):
    id: int | None = None
    started_at: datetime
    finished_at: datetime | None = None
    sources: dict[str, SourceStatus] = {}
    counts: dict[str, int] = {}
    error: str | None = None
