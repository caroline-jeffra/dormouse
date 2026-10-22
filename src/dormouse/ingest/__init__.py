"""Ingest: turn the files of one repo at one commit into a ``Snapshot``."""

import codecs
import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from importlib.metadata import version

from dormouse.config import DEFAULT_MAX_READ_BYTES
from dormouse.contract.snapshot import (
    Producer,
    RefRung,
    RepoInfo,
    Snapshot,
    SnapshotWarning,
    Usage,
)
from dormouse.ingest.parsers import PARSERS
from dormouse.ingest.parsers.base import Parser, ParseResult, matches_any
from dormouse.tree import FileTooLargeError, IncompleteScanError, ReadBudgetExceededError, Tree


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


def ingest(
    tree: Tree,
    meta: IngestMeta,
    parsers: Sequence[Parser] | None = None,
    *,
    max_read_bytes: int = DEFAULT_MAX_READ_BYTES,
) -> Snapshot:
    """Parse ``tree`` into a snapshot.

    Raises ``ReadBudgetExceededError`` past the byte budget and ``IncompleteScanError`` when a
    listed file cannot be read; only a too-large file or a parser problem is a warning.
    """
    active = PARSERS if parsers is None else parsers
    warnings = list(meta.warnings)

    wanted = [
        path
        for path in tree.paths()
        if not _excluded(path, meta.exclude_dirs)
        and any(matches_any(path, p.filenames) for p in active)
    ]
    raw: dict[str, bytes] = {}
    total = 0
    for path in wanted:
        try:
            data = tree.read(path)
        except FileTooLargeError as exc:
            warnings.append(
                SnapshotWarning(code="unreadable-file", path=path, message=type(exc).__name__)
            )
            continue
        except Exception as exc:
            # A listed file that cannot be read (missing object, partial clone) would make the
            # snapshot silently incomplete and replace a good one; fail the repo's scan instead.
            raise IncompleteScanError(f"cannot read {path}: {type(exc).__name__}: {exc}") from exc
        total += len(data)
        if total > max_read_bytes:
            raise ReadBudgetExceededError(
                f"read more than {max_read_bytes} bytes of manifests (at {path})"
            )
        raw[path] = data
    files: Mapping[str, bytes] = {
        path: data.removeprefix(codecs.BOM_UTF8) for path, data in raw.items()
    }

    manifests = []
    usages: list[Usage] = []
    seen: set[tuple[str, str, str, str, str, str, str]] = set()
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
