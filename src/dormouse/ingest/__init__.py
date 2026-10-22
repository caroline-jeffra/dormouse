"""Ingest: turn the files of one repo at one commit into a ``Snapshot``."""

import codecs
import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from importlib.metadata import version

from dormouse.contract.snapshot import (
    Producer,
    RefRung,
    RepoInfo,
    Snapshot,
    SnapshotWarning,
    Usage,
)
from dormouse.ingest.parsers.base import Parser, ParseResult, matches_any
from dormouse.tree import Tree

PARSERS: list[Parser] = []
"""The registered parsers; each parser module appends itself in its own step."""


@dataclass
class IngestMeta:
    """Everything about the scan that is not file content."""

    identity: str
    remote_url: str | None
    ref_name: str
    ref_rung: RefRung
    sha: str
    last_commit_at: datetime
    last_fetch_at: datetime | None
    scanned_at: datetime
    exclude_dirs: Sequence[str] = ()
    warnings: list[SnapshotWarning] = field(default_factory=list)


def _blob_sha(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def _excluded(path: str, exclude_dirs: Sequence[str]) -> bool:
    return any(part in exclude_dirs for part in path.split("/")[:-1])


def ingest(tree: Tree, meta: IngestMeta, parsers: Sequence[Parser] | None = None) -> Snapshot:
    active = PARSERS if parsers is None else parsers
    warnings = list(meta.warnings)

    wanted = [
        path
        for path in tree.paths()
        if not _excluded(path, meta.exclude_dirs)
        and any(matches_any(path, p.filenames) for p in active)
    ]
    raw: dict[str, bytes] = {}
    for path in wanted:
        try:
            raw[path] = tree.read(path)
        except Exception as exc:
            warnings.append(
                SnapshotWarning(code="unreadable-file", path=path, message=type(exc).__name__)
            )
    files: Mapping[str, bytes] = {
        path: data.removeprefix(codecs.BOM_UTF8) for path, data in raw.items()
    }

    manifests = []
    usages: list[Usage] = []
    seen: set[tuple[str, str, str, str, str]] = set()
    for parser in active:
        result = _run_parser(parser, files)
        warnings.extend(result.warnings)
        for manifest in result.manifests:
            blob = _blob_sha(raw[manifest.path]) if manifest.path in raw else ""
            manifests.append(manifest.model_copy(update={"blob_sha": blob}))
        for usage in result.usages:
            if usage.key in seen:
                warnings.append(
                    SnapshotWarning(
                        code="duplicate-usage",
                        path=usage.manifest_path,
                        message=f"{usage.ecosystem}:{usage.name} reported twice",
                    )
                )
                continue
            seen.add(usage.key)
            usages.append(usage)

    return Snapshot(
        producer=Producer(name="dormouse", version=version("dormouse")),
        repo=RepoInfo(
            identity=meta.identity,
            remote_url=meta.remote_url,
            ref_name=meta.ref_name,
            ref_rung=meta.ref_rung,
        ),
        sha=meta.sha,
        last_commit_at=meta.last_commit_at,
        last_fetch_at=meta.last_fetch_at,
        scanned_at=meta.scanned_at,
        manifests=manifests,
        usages=usages,
        warnings=warnings,
    )


def _run_parser(parser: Parser, files: Mapping[str, bytes]) -> ParseResult:
    try:
        return parser.parse(files)
    except Exception as exc:
        return ParseResult(
            warnings=[
                SnapshotWarning(
                    code="parser-crashed",
                    message=f"{type(parser).__name__}: {type(exc).__name__}",
                )
            ]
        )
