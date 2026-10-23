"""The catalog: scan directories, repos and their locations, categories, tracking."""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import PurePath

from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from dormouse.contract.snapshot import SnapshotWarning
from dormouse.db.models import CategoryRow, LocationRow, RepoRow, ScanDirRow
from dormouse.db.slugs import unique_slug


class NotFoundError(Exception):
    """No repo matches the given identity or path."""


@dataclass(frozen=True)
class FoundRepo:
    """One checkout seen while discovering."""

    identity: str
    name: str
    remote_url: str | None
    host_path: str
    last_fetch_at: datetime | None


@dataclass(frozen=True)
class Location:
    host_path: str
    last_fetch_at: datetime | None
    missing: bool


@dataclass(frozen=True)
class RepoSummary:
    identity: str
    name: str
    remote_url: str | None
    tracked: bool
    category: str | None
    path: str | None
    """The checkout to scan: the most recently fetched one that is not missing."""
    missing: bool
    locations: list[Location]
    first_seen_at: datetime
    last_scanned_at: datetime | None
    category_slug: str | None = None
    findings_checked_at: datetime | None = None
    """When findings were last diffed; None before the repo's first (baseline) check."""
    introduced_at: datetime | None = None
    """When its baseline digest was published; None until then."""


@dataclass(frozen=True)
class ScanDirSummary:
    host_path: str
    added_at: datetime


@dataclass(frozen=True)
class CategorySummary:
    name: str
    repo_count: int
    slug: str = ""


def _within(path: str, directory: str) -> bool:
    return PurePath(path).is_relative_to(directory)


def _primary(locations: list[LocationRow]) -> LocationRow | None:
    live = [loc for loc in locations if not loc.missing]
    epoch = datetime.min.replace(tzinfo=UTC)
    return max(
        live,
        key=lambda loc: (loc.last_fetch_at or epoch, loc.last_seen_at, loc.host_path),
        default=None,
    )


class Catalog:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def record_discovery(
        self,
        scan_dir: str,
        found: list[FoundRepo],
        *,
        now: datetime,
        unreadable: Collection[str] = (),
        also_present: Collection[str] = (),
    ) -> list[SnapshotWarning]:
        """Upsert repos and locations seen under ``scan_dir`` and mark vanished ones missing.

        ``unreadable`` paths were found but could not be read; they are still there, so their
        known locations are left untouched rather than marked missing.

        When a known checkout now reports a different identity (its remote was renamed or
        moved), the repo is re-keyed in place if that checkout was its only live one and the
        new identity is not already a repo; otherwise the two stay separate. Either way an
        ``identity-changed`` warning is returned. ``also_present`` names identities seen in
        other scan directories during the same pass, so a fork repointed here never takes
        over an upstream re-cloned elsewhere.
        """
        warnings: list[SnapshotWarning] = []
        with Session(self._engine) as session, session.begin():
            directory = session.scalar(select(ScanDirRow).where(ScanDirRow.host_path == scan_dir))
            if directory is None:
                directory = ScanDirRow(host_path=scan_dir, added_at=now)
                session.add(directory)
                session.flush()
            seen_paths = set(unreadable)
            self._handle_identity_changes(session, found, warnings, also_present)
            for item in found:
                seen_paths.add(item.host_path)
                repo = session.scalar(select(RepoRow).where(RepoRow.identity == item.identity))
                if repo is None:
                    repo = RepoRow(
                        identity=item.identity,
                        name=item.name,
                        remote_url=item.remote_url,
                        tracked=False,
                        first_seen_at=now,
                        scan_dir_id=directory.id,
                    )
                    session.add(repo)
                    session.flush()
                else:
                    repo.name = item.name
                    repo.remote_url = item.remote_url
                location = session.scalar(
                    select(LocationRow).where(LocationRow.host_path == item.host_path)
                )
                if location is None:
                    location = LocationRow(repo_id=repo.id, host_path=item.host_path)
                    session.add(location)
                location.repo_id = repo.id
                location.last_seen_at = now
                location.last_fetch_at = item.last_fetch_at
                location.missing = False
            for location in session.scalars(select(LocationRow)):
                if _within(location.host_path, scan_dir) and location.host_path not in seen_paths:
                    location.missing = True
        return warnings

    @staticmethod
    def _handle_identity_changes(
        session: Session,
        found: list[FoundRepo],
        warnings: list[SnapshotWarning],
        also_present: Collection[str] = (),
    ) -> None:
        """Re-key repos whose only live checkouts all report one new, unclaimed identity.

        A repo whose old identity is still reported by another checkout in this discovery is
        never re-keyed: that is a fork workflow (one checkout repointed, upstream cloned
        again), and upstream keeps its tracking and history.
        """
        reported = {item.identity for item in found} | set(also_present)
        changed: dict[int, list[FoundRepo]] = {}
        repos: dict[int, RepoRow] = {}
        for item in found:
            location = session.scalar(
                select(LocationRow).where(LocationRow.host_path == item.host_path)
            )
            repo = session.get(RepoRow, location.repo_id) if location else None
            if repo is not None and repo.identity != item.identity:
                changed.setdefault(repo.id, []).append(item)
                repos[repo.id] = repo
        for repo_id, items in changed.items():
            repo = repos[repo_id]
            old = repo.identity
            new_identities = {i.identity for i in items}
            moving = {i.host_path for i in items}
            live = {
                loc.host_path
                for loc in session.scalars(
                    select(LocationRow).where(LocationRow.repo_id == repo_id)
                )
                if not loc.missing
            }
            new = next(iter(new_identities)) if len(new_identities) == 1 else None
            taken = (
                new is not None
                and session.scalar(select(RepoRow.id).where(RepoRow.identity == new)) is not None
            )
            still_present = old in reported
            rekey = new is not None and not taken and not still_present and live <= moving
            if rekey:
                repo.identity = str(new)
                session.flush()
            for item in items:
                if rekey:
                    outcome = "re-keyed in place, category, tracking and history kept"
                elif session.scalar(select(RepoRow.id).where(RepoRow.identity == item.identity)):
                    outcome = f"{item.identity} is already a separate repo, kept separate"
                elif still_present and live <= moving:
                    outcome = f"{old} is still present at another checkout, kept separate"
                else:
                    outcome = f"{old} has other live checkouts, kept separate"
                warnings.append(
                    SnapshotWarning(
                        code="identity-changed",
                        path=item.host_path,
                        message=f"identity changed from {old} to {item.identity}: {outcome}",
                    )
                )

    def mark_missing(self, host_path: str) -> None:
        with Session(self._engine) as session, session.begin():
            for location in session.scalars(
                select(LocationRow).where(LocationRow.host_path == host_path)
            ):
                location.missing = True

    def _resolve(self, session: Session, ref: str) -> RepoRow:
        repo = session.scalar(select(RepoRow).where(RepoRow.identity == ref))
        if repo is None:
            repo = session.scalar(
                select(RepoRow)
                .join(LocationRow, LocationRow.repo_id == RepoRow.id)
                .where(LocationRow.host_path == ref)
            )
        if repo is None:
            raise NotFoundError(ref)
        return repo

    def resolve_identity(self, ref: str) -> str:
        with Session(self._engine) as session:
            return self._resolve(session, ref).identity

    def track(self, ref: str, *, category: str, now: datetime) -> None:
        del now
        with Session(self._engine) as session, session.begin():
            repo = self._resolve(session, ref)
            row = session.scalar(select(CategoryRow).where(CategoryRow.name == category))
            if row is None:
                slug = unique_slug(category, set(session.scalars(select(CategoryRow.slug))))
                row = CategoryRow(name=category, slug=slug)
                session.add(row)
                session.flush()
            repo.category_id = row.id
            repo.tracked = True

    def untrack(self, ref: str) -> None:
        with Session(self._engine) as session, session.begin():
            self._resolve(session, ref).tracked = False

    def list_repos(self, *, tracked: bool | None = None) -> list[RepoSummary]:
        with Session(self._engine) as session:
            query = select(RepoRow).order_by(RepoRow.identity)
            if tracked is not None:
                query = query.where(RepoRow.tracked == tracked)
            summaries = []
            for repo in session.scalars(query):
                rows = list(
                    session.scalars(
                        select(LocationRow)
                        .where(LocationRow.repo_id == repo.id)
                        .order_by(LocationRow.host_path)
                    )
                )
                category = session.get(CategoryRow, repo.category_id) if repo.category_id else None
                primary = _primary(rows)
                summaries.append(
                    RepoSummary(
                        identity=repo.identity,
                        name=repo.name,
                        remote_url=repo.remote_url,
                        tracked=repo.tracked,
                        category=category.name if category else None,
                        path=primary.host_path if primary else None,
                        missing=primary is None,
                        locations=[
                            Location(loc.host_path, loc.last_fetch_at, loc.missing) for loc in rows
                        ],
                        first_seen_at=repo.first_seen_at,
                        last_scanned_at=repo.last_scanned_at,
                        category_slug=category.slug if category else None,
                        findings_checked_at=repo.findings_checked_at,
                        introduced_at=repo.introduced_at,
                    )
                )
            return summaries

    def list_scan_dirs(self) -> list[ScanDirSummary]:
        with Session(self._engine) as session:
            rows = session.scalars(select(ScanDirRow).order_by(ScanDirRow.host_path))
            return [ScanDirSummary(r.host_path, r.added_at) for r in rows]

    def list_categories(self) -> list[CategorySummary]:
        with Session(self._engine) as session:
            rows = session.execute(
                select(CategoryRow.name, func.count(RepoRow.id), CategoryRow.slug)
                .outerjoin(RepoRow, RepoRow.category_id == CategoryRow.id)
                .group_by(CategoryRow.id)
                .order_by(CategoryRow.name)
            )
            return [CategorySummary(name, count, slug) for name, count, slug in rows]
