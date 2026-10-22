from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dormouse.db.engine import open_engine
from dormouse.db.models import Base, RepoRow, SnapshotRow, UsageRow

NOW = datetime(2024, 1, 1, tzinfo=UTC)


def test_open_migrates_an_empty_database_to_head(tmp_path: Path) -> None:
    engine = open_engine(tmp_path / "data" / "dormouse.db")
    tables = set(inspect(engine).get_table_names())
    assert {"scan_dirs", "categories", "repos", "repo_locations", "snapshots", "usages"} <= tables
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0001"


def test_reopening_is_idempotent(tmp_path: Path) -> None:
    open_engine(tmp_path / "d.db")
    open_engine(tmp_path / "d.db")


def test_pragmas_are_applied_to_every_connection(tmp_path: Path) -> None:
    engine = open_engine(tmp_path / "d.db")
    with engine.connect() as conn:
        assert conn.execute(text("PRAGMA foreign_keys")).scalar() == 1
        assert conn.execute(text("PRAGMA journal_mode")).scalar() == "wal"
        assert conn.execute(text("PRAGMA busy_timeout")).scalar() == 5000


def test_models_and_migrations_do_not_drift(tmp_path: Path) -> None:
    engine = open_engine(tmp_path / "d.db")
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == []


def _repo() -> RepoRow:
    return RepoRow(identity="h/o/r", name="r", tracked=False, first_seen_at=NOW)


def test_foreign_keys_are_enforced(tmp_path: Path) -> None:
    engine = open_engine(tmp_path / "d.db")
    with Session(engine) as session:
        session.add(
            SnapshotRow(
                repo_id=999,
                sha="a",
                content_hash="h",
                schema_version=1,
                scanned_at=NOW,
                ingested_at=NOW,
                payload="{}",
            )
        )
        with pytest.raises(IntegrityError):
            session.commit()


def _usage(repo_id: int, snapshot_id: int, **kw: object) -> UsageRow:
    fields: dict[str, object] = {
        "repo_id": repo_id,
        "snapshot_id": snapshot_id,
        "ecosystem": "npm",
        "name": "a",
        "kind": "package",
        "role": "",
        "source_kind": "package.json",
        "version": "1.0.0",
        "locked": True,
        "manifest_path": "package.json",
        "direct": True,
        "scope": "runtime",
        "unresolved": False,
    }
    return UsageRow(**{**fields, **kw})


def test_usage_key_is_unique_per_snapshot(tmp_path: Path) -> None:
    engine = open_engine(tmp_path / "d.db")
    with Session(engine) as session:
        repo = _repo()
        session.add(repo)
        session.flush()
        snap = SnapshotRow(
            repo_id=repo.id,
            sha="a",
            content_hash="h",
            schema_version=1,
            scanned_at=NOW,
            ingested_at=NOW,
            payload="{}",
        )
        session.add(snap)
        session.flush()
        session.add(_usage(repo.id, snap.id))
        session.add(_usage(repo.id, snap.id, version="2.0.0"))  # another version is fine
        session.flush()
        session.add(_usage(repo.id, snap.id))
        with pytest.raises(IntegrityError):
            session.flush()


def test_datetimes_round_trip_as_utc_aware(tmp_path: Path) -> None:
    engine = open_engine(tmp_path / "d.db")
    with Session(engine) as session:
        session.add(_repo())
        session.commit()
    with Session(engine) as session:
        repo = session.query(RepoRow).one()
        assert repo.first_seen_at == NOW
        assert repo.first_seen_at.tzinfo is not None
