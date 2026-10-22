"""Persistence for check-stage state. Every write is one transaction on the calling thread."""

from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session

from dormouse.check.models import (
    Advisory,
    CheckRun,
    EolRelease,
    ImageState,
    PackageState,
    SourceStatus,
    VersionAdvisories,
)
from dormouse.db.models import (
    AdvisoryRow,
    CheckRunRow,
    EolIdentifierRow,
    EolReleaseRow,
    ImageRow,
    PackageRow,
    VersionAdvisoryRow,
    VersionCheckRow,
)

_PACKAGE_FIELDS = (
    "status",
    "latest_stable",
    "repository_url",
    "abandoned",
    "checked_at",
    "last_attempt_at",
    "error",
    "error_at",
)
_IMAGE_FIELDS = ("status", "checked_at", "last_attempt_at", "error", "error_at")


def _package(row: PackageRow) -> PackageState:
    return PackageState.model_validate(
        {
            "ecosystem": row.ecosystem,
            "name": row.name,
            "versions": row.versions,
            **{f: getattr(row, f) for f in _PACKAGE_FIELDS},
        }
    )


def _advisory(row: AdvisoryRow) -> Advisory:
    return Advisory.model_validate(
        {
            "osv_id": row.osv_id,
            "modified": row.modified,
            "withdrawn": row.withdrawn,
            "aliases": row.aliases,
            "summary": row.summary,
            "severity": row.severity,
            "affected": row.affected,
        }
    )


def _image(row: ImageRow) -> ImageState:
    return ImageState.model_validate(
        {
            "registry": row.registry_host,
            "repository": row.repository,
            "tags": row.tags,
            **{f: getattr(row, f) for f in _IMAGE_FIELDS},
        }
    )


def _json(model: Any) -> Any:
    return [v.model_dump(mode="json") for v in model]


class StateStore:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    # Packages

    def save_package(self, state: PackageState) -> None:
        with Session(self._engine) as session, session.begin():
            row = session.scalar(
                select(PackageRow).where(
                    PackageRow.ecosystem == state.ecosystem, PackageRow.name == state.name
                )
            )
            if row is None:
                row = PackageRow(ecosystem=state.ecosystem, name=state.name)
                session.add(row)
            row.versions = _json(state.versions)
            for field in _PACKAGE_FIELDS:
                setattr(row, field, getattr(state, field))

    def package(self, ecosystem: str, name: str) -> PackageState | None:
        with Session(self._engine) as session:
            row = session.scalar(
                select(PackageRow).where(PackageRow.ecosystem == ecosystem, PackageRow.name == name)
            )
            return _package(row) if row else None

    def packages(self) -> list[PackageState]:
        with Session(self._engine) as session:
            rows = session.scalars(
                select(PackageRow).order_by(PackageRow.ecosystem, PackageRow.name)
            )
            return [_package(r) for r in rows]

    # Advisories

    def save_version_advisories(
        self, answer: VersionAdvisories, advisories: Iterable[Advisory] = ()
    ) -> None:
        """Store OSV's answer for one version, replacing its previous advisory set atomically."""
        with Session(self._engine) as session, session.begin():
            for advisory in advisories:
                self._upsert_advisory(session, advisory)
            key = (answer.ecosystem, answer.name, answer.version)
            session.execute(
                delete(VersionAdvisoryRow).where(
                    VersionAdvisoryRow.ecosystem == key[0],
                    VersionAdvisoryRow.name == key[1],
                    VersionAdvisoryRow.version == key[2],
                )
            )
            session.add_all(
                VersionAdvisoryRow(ecosystem=key[0], name=key[1], version=key[2], osv_id=osv_id)
                for osv_id in sorted(set(answer.osv_ids))
            )
            check = session.scalar(
                select(VersionCheckRow).where(
                    VersionCheckRow.ecosystem == key[0],
                    VersionCheckRow.name == key[1],
                    VersionCheckRow.version == key[2],
                )
            )
            if check is None:
                check = VersionCheckRow(ecosystem=key[0], name=key[1], version=key[2])
                session.add(check)
            check.checked_at = answer.checked_at

    @staticmethod
    def _upsert_advisory(session: Session, advisory: Advisory) -> None:
        row = session.scalar(select(AdvisoryRow).where(AdvisoryRow.osv_id == advisory.osv_id))
        if row is None:
            row = AdvisoryRow(osv_id=advisory.osv_id)
            session.add(row)
        row.modified = advisory.modified
        row.withdrawn = advisory.withdrawn
        row.aliases = list(advisory.aliases)
        row.summary = advisory.summary
        row.severity = str(advisory.severity) if advisory.severity else None
        row.affected = list(advisory.affected)

    def version_advisories(
        self, ecosystem: str, name: str, version: str
    ) -> VersionAdvisories | None:
        """OSV's stored answer for a version, or None if it was never asked."""
        with Session(self._engine) as session:
            check = session.scalar(
                select(VersionCheckRow).where(
                    VersionCheckRow.ecosystem == ecosystem,
                    VersionCheckRow.name == name,
                    VersionCheckRow.version == version,
                )
            )
            if check is None:
                return None
            ids = session.scalars(
                select(VersionAdvisoryRow.osv_id)
                .where(
                    VersionAdvisoryRow.ecosystem == ecosystem,
                    VersionAdvisoryRow.name == name,
                    VersionAdvisoryRow.version == version,
                )
                .order_by(VersionAdvisoryRow.osv_id)
            )
            return VersionAdvisories(
                ecosystem=ecosystem,
                name=name,
                version=version,
                checked_at=check.checked_at,
                osv_ids=tuple(ids),
            )

    def advisories(self, osv_ids: Iterable[str]) -> dict[str, Advisory]:
        wanted = sorted(set(osv_ids))
        with Session(self._engine) as session:
            rows = session.scalars(select(AdvisoryRow).where(AdvisoryRow.osv_id.in_(wanted)))
            return {r.osv_id: _advisory(r) for r in rows}

    # Images

    def save_image(self, state: ImageState) -> None:
        with Session(self._engine) as session, session.begin():
            row = session.scalar(
                select(ImageRow).where(
                    ImageRow.registry_host == state.registry,
                    ImageRow.repository == state.repository,
                )
            )
            if row is None:
                row = ImageRow(registry_host=state.registry, repository=state.repository)
                session.add(row)
            row.tags = list(state.tags)
            for field in _IMAGE_FIELDS:
                setattr(row, field, getattr(state, field))

    def image(self, registry: str, repository: str) -> ImageState | None:
        with Session(self._engine) as session:
            row = session.scalar(
                select(ImageRow).where(
                    ImageRow.registry_host == registry, ImageRow.repository == repository
                )
            )
            return _image(row) if row else None

    # End of life

    def replace_eol(self, releases: Iterable[EolRelease], identifiers: Mapping[str, str]) -> None:
        """Replace all endoflife.date knowledge with a fresh, complete download."""
        with Session(self._engine) as session, session.begin():
            session.execute(delete(EolReleaseRow))
            session.execute(delete(EolIdentifierRow))
            session.add_all(
                EolReleaseRow(
                    product=r.product,
                    cycle=r.cycle,
                    eol_from=r.eol_from,
                    is_eol=r.is_eol,
                    latest=r.latest,
                    fetched_at=r.fetched_at,
                )
                for r in releases
            )
            session.add_all(
                EolIdentifierRow(purl=purl, product=product)
                for purl, product in sorted(identifiers.items())
            )

    def eol_releases(self, product: str) -> list[EolRelease]:
        with Session(self._engine) as session:
            rows = session.scalars(
                select(EolReleaseRow)
                .where(EolReleaseRow.product == product)
                .order_by(EolReleaseRow.cycle)
            )
            return [
                EolRelease(
                    product=r.product,
                    cycle=r.cycle,
                    eol_from=r.eol_from,
                    is_eol=r.is_eol,
                    latest=r.latest,
                    fetched_at=r.fetched_at,
                )
                for r in rows
            ]

    def eol_identifiers(self) -> dict[str, str]:
        with Session(self._engine) as session:
            rows = session.execute(select(EolIdentifierRow.purl, EolIdentifierRow.product))
            return dict(rows.all())

    # Check runs

    def start_run(self, started_at: datetime) -> int:
        with Session(self._engine) as session, session.begin():
            row = CheckRunRow(started_at=started_at, sources={}, counts={})
            session.add(row)
            session.flush()
            return row.id

    def finish_run(
        self,
        run_id: int,
        *,
        finished_at: datetime,
        sources: Mapping[str, SourceStatus],
        counts: Mapping[str, int],
        error: str | None = None,
    ) -> None:
        with Session(self._engine) as session, session.begin():
            row = session.get_one(CheckRunRow, run_id)
            row.finished_at = finished_at
            row.sources = {k: str(v) for k, v in sources.items()}
            row.counts = dict(counts)
            row.error = error

    def runs(self, limit: int = 10) -> list[CheckRun]:
        """The most recent check runs, newest first."""
        with Session(self._engine) as session:
            rows = session.scalars(select(CheckRunRow).order_by(CheckRunRow.id.desc()).limit(limit))
            return [
                CheckRun.model_validate(
                    {
                        "id": r.id,
                        "started_at": r.started_at,
                        "finished_at": r.finished_at,
                        "sources": r.sources,
                        "counts": r.counts,
                        "error": r.error,
                    }
                )
                for r in rows
            ]
