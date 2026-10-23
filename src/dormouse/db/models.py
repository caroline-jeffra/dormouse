"""ORM rows. Suffixed ``Row`` so they never clash with the contract's pydantic names.

``usages`` is a projection of the latest snapshot's JSON payload, rebuilt on every save. Its
``role`` and ``version`` columns are NOT NULL (empty string means "none") so the unique index
that mirrors ``Usage.key`` works: SQLite treats NULLs as distinct inside unique indexes.
"""

from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
)
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class UtcDateTime(TypeDecorator[datetime]):
    """Stores UTC, returns timezone-aware datetimes (SQLite drops tzinfo)."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetime")
        return value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: Any, dialect: Dialect) -> datetime | None:
        return None if value is None else value.replace(tzinfo=UTC)


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


class ScanDirRow(Base):
    __tablename__ = "scan_dirs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    host_path: Mapped[str] = mapped_column(String, unique=True)
    added_at: Mapped[datetime] = mapped_column(UtcDateTime)


class CategoryRow(Base):
    __tablename__ = "categories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String, unique=True)
    slug: Mapped[str] = mapped_column(String, unique=True)
    """Names its feed (``/feed/<slug>.xml``); kept if the category is renamed."""


class RepoRow(Base):
    __tablename__ = "repos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    identity: Mapped[str] = mapped_column(String, unique=True)
    name: Mapped[str] = mapped_column(String)
    remote_url: Mapped[str | None] = mapped_column(String)
    tracked: Mapped[bool] = mapped_column(Boolean, default=False)
    category_id: Mapped[int | None] = mapped_column(
        ForeignKey("categories.id", ondelete="SET NULL")
    )
    scan_dir_id: Mapped[int | None] = mapped_column(ForeignKey("scan_dirs.id", ondelete="SET NULL"))
    first_seen_at: Mapped[datetime] = mapped_column(UtcDateTime)
    last_scanned_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    findings_checked_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    """Last time findings were diffed for this repo; None until its first (baseline) check."""
    baseline_pending: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=dict, server_default="{}"
    )
    """Subjects the baseline check could not evaluate, by when: they open as baseline later."""
    introduced_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    """When the repo's baseline digest was published; None until then."""


class LocationRow(Base):
    """A checkout of a repo on disk. One repo may have several (duplicate checkouts)."""

    __tablename__ = "repo_locations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    repo_id: Mapped[int] = mapped_column(ForeignKey("repos.id", ondelete="CASCADE"), index=True)
    host_path: Mapped[str] = mapped_column(String, unique=True)
    last_seen_at: Mapped[datetime] = mapped_column(UtcDateTime)
    last_fetch_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    missing: Mapped[bool] = mapped_column(Boolean, default=False)


class SnapshotRow(Base):
    __tablename__ = "snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    repo_id: Mapped[int] = mapped_column(ForeignKey("repos.id", ondelete="CASCADE"))
    sha: Mapped[str] = mapped_column(String)
    content_hash: Mapped[str] = mapped_column(String)
    schema_version: Mapped[int] = mapped_column(Integer)
    scanned_at: Mapped[datetime] = mapped_column(UtcDateTime)
    ingested_at: Mapped[datetime] = mapped_column(UtcDateTime)
    payload: Mapped[str] = mapped_column(Text)

    __table_args__ = (Index("ix_snapshots_repo_id_id", "repo_id", "id"),)


class UsageRow(Base):
    __tablename__ = "usages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    repo_id: Mapped[int] = mapped_column(ForeignKey("repos.id", ondelete="CASCADE"), index=True)
    snapshot_id: Mapped[int] = mapped_column(ForeignKey("snapshots.id", ondelete="CASCADE"))
    ecosystem: Mapped[str] = mapped_column(String)
    name: Mapped[str] = mapped_column(String)
    alias: Mapped[str | None] = mapped_column(String)
    kind: Mapped[str] = mapped_column(String)
    role: Mapped[str] = mapped_column(String, default="")
    product: Mapped[str | None] = mapped_column(String)
    source_kind: Mapped[str] = mapped_column(String)
    version: Mapped[str] = mapped_column(String, default="")
    version_raw: Mapped[str | None] = mapped_column(String)
    constraint: Mapped[str | None] = mapped_column(String)
    locked: Mapped[bool] = mapped_column(Boolean)
    manifest_path: Mapped[str] = mapped_column(String)
    lockfile_path: Mapped[str | None] = mapped_column(String)
    direct: Mapped[bool] = mapped_column(Boolean)
    scope: Mapped[str] = mapped_column(String)
    depth: Mapped[int | None] = mapped_column(Integer)
    origin: Mapped[str | None] = mapped_column(String)
    origin_kind: Mapped[str | None] = mapped_column(String)
    pin: Mapped[str | None] = mapped_column(String)
    pin_ref: Mapped[str | None] = mapped_column(String)
    unresolved: Mapped[bool] = mapped_column(Boolean)
    raw: Mapped[str | None] = mapped_column(String)
    registry_host: Mapped[str | None] = mapped_column("registry", String)
    repository: Mapped[str | None] = mapped_column(String)
    tag: Mapped[str | None] = mapped_column(String)
    digest: Mapped[str | None] = mapped_column(String)

    __table_args__ = (
        UniqueConstraint(
            "snapshot_id",
            "ecosystem",
            "name",
            "manifest_path",
            "scope",
            "kind",
            "role",
            "version",
            name="uq_usages_key",
        ),
        Index("ix_usages_ecosystem_name", "ecosystem", "name"),
    )


class PackageRow(Base):
    """Registry state of one package (``check.models.PackageState``)."""

    __tablename__ = "packages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ecosystem: Mapped[str] = mapped_column(String)
    name: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String)
    latest_stable: Mapped[str | None] = mapped_column(String)
    versions: Mapped[list[Any]] = mapped_column(JSON, default=list)
    repository_url: Mapped[str | None] = mapped_column(String)
    abandoned: Mapped[bool] = mapped_column(Boolean, default=False)
    checked_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    last_attempt_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    error: Mapped[str | None] = mapped_column(Text)
    error_at: Mapped[datetime | None] = mapped_column(UtcDateTime)

    __table_args__ = (UniqueConstraint("ecosystem", "name", name="uq_packages_key"),)


class VersionCheckRow(Base):
    """When OSV was last asked about one concrete version, so "clean" differs from "unknown"."""

    __tablename__ = "version_checks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ecosystem: Mapped[str] = mapped_column(String)
    name: Mapped[str] = mapped_column(String)
    version: Mapped[str] = mapped_column(String)
    checked_at: Mapped[datetime] = mapped_column(UtcDateTime)

    __table_args__ = (
        UniqueConstraint("ecosystem", "name", "version", name="uq_version_checks_key"),
    )


class AdvisoryRow(Base):
    __tablename__ = "advisories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    osv_id: Mapped[str] = mapped_column(String, unique=True)
    modified: Mapped[datetime] = mapped_column(UtcDateTime)
    withdrawn: Mapped[datetime | None] = mapped_column(UtcDateTime)
    aliases: Mapped[list[Any]] = mapped_column(JSON, default=list)
    summary: Mapped[str | None] = mapped_column(Text)
    severity: Mapped[str | None] = mapped_column(String)
    affected: Mapped[list[Any]] = mapped_column(JSON, default=list)


class VersionAdvisoryRow(Base):
    """One advisory affecting one concrete version; replaced as a set per version."""

    __tablename__ = "version_advisories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ecosystem: Mapped[str] = mapped_column(String)
    name: Mapped[str] = mapped_column(String)
    version: Mapped[str] = mapped_column(String)
    osv_id: Mapped[str] = mapped_column(String)

    __table_args__ = (
        UniqueConstraint(
            "ecosystem", "name", "version", "osv_id", name="uq_version_advisories_key"
        ),
    )


class ImageRow(Base):
    __tablename__ = "images"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    registry_host: Mapped[str] = mapped_column("registry", String)
    repository: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String)
    tags: Mapped[list[Any]] = mapped_column(JSON, default=list)
    checked_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    last_attempt_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    error: Mapped[str | None] = mapped_column(Text)
    error_at: Mapped[datetime | None] = mapped_column(UtcDateTime)

    __table_args__ = (UniqueConstraint("registry", "repository", name="uq_images_key"),)


class EolReleaseRow(Base):
    __tablename__ = "eol_releases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product: Mapped[str] = mapped_column(String)
    cycle: Mapped[str] = mapped_column(String)
    eol_from: Mapped[date | None] = mapped_column(Date)
    is_eol: Mapped[bool] = mapped_column(Boolean, default=False)
    latest: Mapped[str | None] = mapped_column(String)
    fetched_at: Mapped[datetime] = mapped_column(UtcDateTime)

    __table_args__ = (UniqueConstraint("product", "cycle", name="uq_eol_releases_key"),)


class EolIdentifierRow(Base):
    """A purl that endoflife.date maps to one of its products."""

    __tablename__ = "eol_identifiers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    purl: Mapped[str] = mapped_column(String, unique=True)
    product: Mapped[str] = mapped_column(String)


class CheckRunRow(Base):
    __tablename__ = "check_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    started_at: Mapped[datetime] = mapped_column(UtcDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    sources: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    counts: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    error: Mapped[str | None] = mapped_column(Text)


class FindingRow(Base):
    """One finding per (repo, type, stable subject key); volatile facts live in ``details``.

    ``changed_at`` marks a material change (new advisory, higher severity, newer target) that
    a digest should surface again; ``published_at`` and ``resolution_published_at`` are set
    by the notify stage.
    """

    __tablename__ = "findings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    repo_id: Mapped[int] = mapped_column(ForeignKey("repos.id", ondelete="CASCADE"))
    type: Mapped[str] = mapped_column(String)
    key: Mapped[str] = mapped_column(String)
    ecosystem: Mapped[str | None] = mapped_column(String)
    name: Mapped[str | None] = mapped_column(String)
    severity: Mapped[str] = mapped_column(String)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    baseline: Mapped[bool] = mapped_column(Boolean, default=False)
    first_seen_at: Mapped[datetime] = mapped_column(UtcDateTime)
    last_seen_at: Mapped[datetime] = mapped_column(UtcDateTime)
    resolved_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    changed_at: Mapped[datetime] = mapped_column(UtcDateTime)
    change_summary: Mapped[str | None] = mapped_column(Text)
    severity_changed_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    published_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    resolution_published_at: Mapped[datetime | None] = mapped_column(UtcDateTime)

    __table_args__ = (
        UniqueConstraint("repo_id", "type", "key", name="uq_findings_subject"),
        Index("ix_findings_resolved_at", "resolved_at"),
    )


class SuppressionRow(Base):
    """A per-finding decision: snooze, ignore this version, or ignore the package in a repo."""

    __tablename__ = "suppressions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    repo_id: Mapped[int] = mapped_column(ForeignKey("repos.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String)
    finding_type: Mapped[str | None] = mapped_column(String)
    finding_key: Mapped[str | None] = mapped_column(String)
    ecosystem: Mapped[str | None] = mapped_column(String)
    name: Mapped[str | None] = mapped_column(String)
    until: Mapped[datetime | None] = mapped_column(UtcDateTime)
    version_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)

    __table_args__ = (Index("ix_suppressions_repo_id", "repo_id"),)


class DigestRow(Base):
    """A published digest. Rendered once and never rebuilt; channels deliver this content.

    ``feed`` is the category slug, ``system`` or ``uncategorized``: the feed it belongs to.
    """

    __tablename__ = "digests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String)
    feed: Mapped[str] = mapped_column(String)
    category_id: Mapped[int | None] = mapped_column(
        ForeignKey("categories.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    title: Mapped[str] = mapped_column(Text)
    rendered_html: Mapped[str] = mapped_column(Text)
    rendered_text: Mapped[str] = mapped_column(Text)
    finding_ids: Mapped[list[Any]] = mapped_column(JSON, default=list)
    counts: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    max_severity: Mapped[str | None] = mapped_column(String)
    """The worst finding severity it carries, for channel ``min_severity`` filters."""
    empty: Mapped[bool] = mapped_column(Boolean, default=False)

    __table_args__ = (Index("ix_digests_feed_id", "feed", "id"),)


class DeliveryRow(Base):
    """One channel's attempt at one digest; a retry updates the same row."""

    __tablename__ = "deliveries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    digest_id: Mapped[int] = mapped_column(ForeignKey("digests.id", ondelete="CASCADE"))
    channel: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String)
    attempted_at: Mapped[datetime] = mapped_column(UtcDateTime)
    error: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        UniqueConstraint("digest_id", "channel", name="uq_deliveries_digest_channel"),
    )


class NoticeRow(Base):
    """A system condition (a new repo, a failing source, ...): published when it starts and,
    for conditions that can recover, when it clears."""

    __tablename__ = "notices"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String)
    subject: Mapped[str] = mapped_column(String)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    first_seen_at: Mapped[datetime] = mapped_column(UtcDateTime)
    cleared_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    published_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    cleared_published_at: Mapped[datetime | None] = mapped_column(UtcDateTime)

    __table_args__ = (UniqueConstraint("kind", "subject", name="uq_notices_kind"),)


class ScheduleStateRow(Base):
    """When a scheduled job (``check``, ``digest:<slug>``) last ran, and any pending retry."""

    __tablename__ = "schedule_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job: Mapped[str] = mapped_column(String, unique=True)
    last_run_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    retry_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
