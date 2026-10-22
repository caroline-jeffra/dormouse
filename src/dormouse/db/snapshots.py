"""The snapshot store: persists snapshots, keeps history, projects usages."""

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session

from dormouse.contract.snapshot import Snapshot, Usage
from dormouse.db.models import RepoRow, SnapshotRow, UsageRow

_VOLATILE_FIELDS = {"scanned_at", "last_fetch_at"}


class UnknownRepoError(Exception):
    """A snapshot arrived for a repo the catalog does not know."""


@dataclass(frozen=True)
class SaveResult:
    changed: bool
    snapshot_id: int


@dataclass(frozen=True)
class SnapshotMeta:
    id: int
    sha: str
    content_hash: str
    scanned_at: datetime
    ingested_at: datetime


def content_hash(snapshot: Snapshot) -> str:
    """Hash of everything except volatile fields (scan time, last fetch time)."""
    payload = snapshot.model_dump(mode="json", exclude=_VOLATILE_FIELDS)
    for usage in payload["usages"]:
        # Added after the first snapshots were stored: leave it out while unset so that
        # existing snapshots keep their hash and are not all re-stored once on upgrade.
        if usage.get("alias") is None:
            usage.pop("alias", None)
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def _usage_row(usage: Usage, repo_id: int, snapshot_id: int) -> UsageRow:
    return UsageRow(
        repo_id=repo_id,
        snapshot_id=snapshot_id,
        ecosystem=usage.ecosystem,
        name=usage.name,
        alias=usage.alias,
        kind=str(usage.kind),
        role=str(usage.role or ""),
        product=usage.product,
        source_kind=usage.source_kind,
        version=usage.version or "",
        version_raw=usage.version_raw,
        constraint=usage.constraint,
        locked=usage.locked,
        manifest_path=usage.manifest_path,
        lockfile_path=usage.lockfile_path,
        direct=usage.direct,
        scope=str(usage.scope),
        depth=usage.depth,
        origin=usage.origin,
        origin_kind=str(usage.origin_kind) if usage.origin_kind else None,
        pin=str(usage.pin) if usage.pin else None,
        pin_ref=usage.pin_ref,
        unresolved=usage.unresolved,
        raw=usage.raw,
        registry_host=usage.registry,
        repository=usage.repository,
        tag=usage.tag,
        digest=usage.digest,
    )


def _usage_from_row(row: UsageRow) -> Usage:
    return Usage.model_validate(
        {
            "ecosystem": row.ecosystem,
            "name": row.name,
            "alias": row.alias,
            "kind": row.kind,
            "role": row.role or None,
            "product": row.product,
            "source_kind": row.source_kind,
            "version": row.version or None,
            "version_raw": row.version_raw,
            "constraint": row.constraint,
            "locked": row.locked,
            "manifest_path": row.manifest_path,
            "lockfile_path": row.lockfile_path,
            "direct": row.direct,
            "scope": row.scope,
            "depth": row.depth,
            "origin": row.origin,
            "origin_kind": row.origin_kind,
            "pin": row.pin,
            "pin_ref": row.pin_ref,
            "unresolved": row.unresolved,
            "raw": row.raw,
            "registry": row.registry_host,
            "repository": row.repository,
            "tag": row.tag,
            "digest": row.digest,
        }
    )


class SnapshotStore:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def _repo(self, session: Session, identity: str) -> RepoRow | None:
        return session.scalar(select(RepoRow).where(RepoRow.identity == identity))

    def _latest_row(self, session: Session, repo_id: int) -> SnapshotRow | None:
        return session.scalar(
            select(SnapshotRow)
            .where(SnapshotRow.repo_id == repo_id)
            .order_by(SnapshotRow.id.desc())
            .limit(1)
        )

    def save(self, snapshot: Snapshot, *, now: datetime | None = None) -> SaveResult:
        """Persist a snapshot. Unchanged content only refreshes the repo's last-scanned time."""
        now = now or datetime.now(UTC)
        digest = content_hash(snapshot)
        with Session(self._engine) as session, session.begin():
            repo = self._repo(session, snapshot.repo.identity)
            if repo is None:
                raise UnknownRepoError(snapshot.repo.identity)
            repo.last_scanned_at = snapshot.scanned_at
            latest = self._latest_row(session, repo.id)
            if latest is not None and latest.content_hash == digest:
                return SaveResult(changed=False, snapshot_id=latest.id)
            row = SnapshotRow(
                repo_id=repo.id,
                sha=snapshot.sha,
                content_hash=digest,
                schema_version=snapshot.schema_version,
                scanned_at=snapshot.scanned_at,
                ingested_at=now,
                payload=snapshot.model_dump_json(),
            )
            session.add(row)
            session.flush()
            session.execute(delete(UsageRow).where(UsageRow.repo_id == repo.id))
            session.add_all(_usage_row(u, repo.id, row.id) for u in snapshot.usages)
            return SaveResult(changed=True, snapshot_id=row.id)

    def latest(self, identity: str) -> Snapshot | None:
        with Session(self._engine) as session:
            repo = self._repo(session, identity)
            row = self._latest_row(session, repo.id) if repo else None
            return Snapshot.model_validate_json(row.payload) if row else None

    def history(self, identity: str) -> list[SnapshotMeta]:
        """Every stored snapshot of the repo, newest first."""
        with Session(self._engine) as session:
            repo = self._repo(session, identity)
            if repo is None:
                return []
            rows = session.scalars(
                select(SnapshotRow)
                .where(SnapshotRow.repo_id == repo.id)
                .order_by(SnapshotRow.id.desc())
            )
            return [
                SnapshotMeta(r.id, r.sha, r.content_hash, r.scanned_at, r.ingested_at) for r in rows
            ]

    def usages(self, identity: str) -> list[Usage]:
        """The projected usages of the repo's latest snapshot."""
        with Session(self._engine) as session:
            repo = self._repo(session, identity)
            if repo is None:
                return []
            rows = session.scalars(
                select(UsageRow).where(UsageRow.repo_id == repo.id).order_by(UsageRow.id)
            )
            return [_usage_from_row(r) for r in rows]

    def last_scanned_at(self, identity: str) -> datetime | None:
        with Session(self._engine) as session:
            repo = self._repo(session, identity)
            return repo.last_scanned_at if repo else None
