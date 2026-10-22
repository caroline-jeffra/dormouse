"""ORM rows. Suffixed ``Row`` so they never clash with the contract's pydantic names.

``usages`` is a projection of the latest snapshot's JSON payload, rebuilt on every save. Its
``role`` and ``version`` columns are NOT NULL (empty string means "none") so the unique index
that mirrors ``Usage.key`` works: SQLite treats NULLs as distinct inside unique indexes.
"""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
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
