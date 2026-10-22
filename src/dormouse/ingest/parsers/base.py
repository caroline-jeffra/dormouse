"""Parser protocol and result type.

Parsers are pure: bytes in, ``ParseResult`` out. They never raise on bad input (a bad file is a
warning), never see git, and leave ``Manifest.blob_sha`` empty for ``ingest`` to fill in.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from typing import Protocol

from dormouse.contract.snapshot import Manifest, SnapshotWarning, Usage


@dataclass
class ParseResult:
    manifests: list[Manifest] = field(default_factory=list)
    usages: list[Usage] = field(default_factory=list)
    warnings: list[SnapshotWarning] = field(default_factory=list)


class Parser(Protocol):
    @property
    def filenames(self) -> Collection[str]:
        """fnmatch patterns matched against a file's basename (e.g. ``composer.json``)."""
        ...

    def parse(self, files: Mapping[str, bytes]) -> ParseResult:
        """Parse the repo's whole filtered file map (path -> bytes); pick out own files."""
        ...


def basename(path: str) -> str:
    return path.rsplit("/", 1)[-1]


def matches_any(path: str, patterns: Collection[str]) -> bool:
    name = basename(path)
    return any(fnmatchcase(name, pattern) for pattern in patterns)
