"""What the diff stage produces: candidate findings per stable subject, and what it could not tell.

A subject is a (type, key) pair whose key never contains volatile facts (versions, advisory
ids, target versions); those live in ``details``. Each run, every subject the diff looked
at is either produced, unknown (its inputs were missing or failed this run, so the stored
finding is left alone) or absent (resolved if it was open).
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from typing import Any, Protocol

from dormouse.check.coverage import PackageKey
from dormouse.check.models import (
    Advisory,
    EolRelease,
    ImageState,
    PackageState,
    Severity,
    VersionAdvisories,
)
from dormouse.contract.snapshot import Usage
from dormouse.policy import ActivityMode, Policy


class FindingType(StrEnum):
    VULN = "vuln"
    BUMP_CONSTRAINT = "bump-constraint"
    BUMP_LOCKFILE = "bump-lockfile"
    EOL = "eol"
    RUNTIME_DRIFT = "runtime-drift"
    UNPINNED = "unpinned"
    BUMP_IMAGE = "bump-image"


def subject_key(*parts: str) -> str:
    return "|".join(parts)


@dataclass(frozen=True)
class Candidate:
    type: FindingType
    key: str
    severity: Severity
    details: Mapping[str, Any]
    material: frozenset[str] = frozenset()
    """Facts whose arrival is news (an advisory id, a target version); compared run to run."""
    ecosystem: str | None = None
    name: str | None = None

    @property
    def subject(self) -> tuple[FindingType, str]:
        return self.type, self.key


@dataclass
class DiffResult:
    produced: list[Candidate] = field(default_factory=list)
    unknown: set[tuple[FindingType, str]] = field(default_factory=set)
    notes: list[str] = field(default_factory=list)

    def extend(self, other: "DiffResult") -> None:
        self.produced.extend(other.produced)
        self.unknown |= other.unknown
        self.notes.extend(other.notes)


class StateView(Protocol):
    """Read access to check state (``check.store.StateStore`` satisfies it)."""

    def package(self, ecosystem: str, name: str) -> PackageState | None: ...

    def version_advisories(
        self, ecosystem: str, name: str, version: str
    ) -> VersionAdvisories | None: ...

    def advisories(self, osv_ids: Iterable[str]) -> dict[str, Advisory]: ...

    def image(self, registry: str, repository: str) -> ImageState | None: ...

    def eol_releases(self, product: str) -> list[EolRelease]: ...

    def eol_identifiers(self) -> dict[str, str]: ...


@dataclass(frozen=True)
class RepoContext:
    """Everything a diff rule may read about one repo."""

    identity: str
    usages: Sequence[Usage]
    state: StateView
    policy: Policy
    mode: ActivityMode
    today: date
    public: frozenset[PackageKey]
    """Packages known to come from the public registry (see ``check.coverage``)."""
