import shutil
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dormouse.db.catalog import Catalog, FoundRepo
from dormouse.db.engine import MIGRATIONS_DIR, make_engine, migrate, open_engine
from dormouse.db.models import Base, RepoRow, SnapshotRow, UsageRow

NOW = datetime(2024, 1, 1, tzinfo=UTC)


def _head() -> str:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    head = ScriptDirectory.from_config(config).get_current_head()
    assert head is not None
    return head


HEAD = _head()


def test_open_migrates_an_empty_database_to_head(tmp_path: Path) -> None:
    engine = open_engine(tmp_path / "data" / "dormouse.db")
    tables = set(inspect(engine).get_table_names())
    assert {"scan_dirs", "categories", "repos", "repo_locations", "snapshots", "usages"} <= tables
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD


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


def _scripts_with(tmp_path: Path, extra: dict[str, str]) -> Path:
    scripts = tmp_path / "scripts"
    shutil.copytree(MIGRATIONS_DIR, scripts, ignore=shutil.ignore_patterns("__pycache__"))
    for name, body in extra.items():
        (scripts / "versions" / name).write_text(body)
    return scripts


_FAILING = """
import sqlalchemy as sa
from alembic import op

revision = "9999"
down_revision = "{head}"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table("half_done", sa.Column("id", sa.Integer(), primary_key=True))
    op.add_column("repos", sa.Column("extra", sa.String()))
    raise RuntimeError("interrupted")
"""

_PROBE = """
import sqlalchemy as sa
from alembic import op

revision = "9999"
down_revision = "{head}"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table("fk_probe", sa.Column("v", sa.Integer()))
    op.execute("INSERT INTO fk_probe SELECT foreign_keys FROM pragma_foreign_keys")
"""


def _tables(engine: Engine) -> set[str]:
    return set(inspect(engine).get_table_names())


def test_a_failing_migration_leaves_the_database_at_the_prior_revision(tmp_path: Path) -> None:
    engine = open_engine(tmp_path / "d.db")
    tables_before = _tables(engine)
    scripts = _scripts_with(tmp_path, {"9999_boom.py": _FAILING.format(head=HEAD)})
    with pytest.raises(RuntimeError, match="interrupted"):
        migrate(engine, scripts)
    assert _tables(engine) == tables_before
    assert "extra" not in {c["name"] for c in inspect(engine).get_columns("repos")}
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD


def test_a_failing_first_migration_leaves_an_empty_database(tmp_path: Path) -> None:
    scripts = _scripts_with(tmp_path, {})
    first = next((scripts / "versions").glob("0001_*.py"))
    body = first.read_text()
    marker = "def upgrade() -> None:\n"
    assert marker in body
    last_table = body.index(
        "op.create_table(", body.index("op.create_table(", body.index(marker)) + 1
    )
    first.write_text(
        body[:last_table] + "raise RuntimeError('interrupted')\n    " + body[last_table:]
    )
    engine = make_engine(tmp_path / "d.db")
    with pytest.raises(RuntimeError, match="interrupted"):
        migrate(engine, scripts)
    assert _tables(engine) == set()


def test_foreign_keys_are_off_inside_a_migration_and_on_for_normal_sessions(
    tmp_path: Path,
) -> None:
    engine = open_engine(tmp_path / "d.db")
    migrate(engine, _scripts_with(tmp_path, {"9999_probe.py": _PROBE.format(head=HEAD)}))
    with engine.connect() as conn:
        assert conn.execute(text("SELECT v FROM fk_probe")).scalar() == 0
        assert conn.execute(text("PRAGMA foreign_keys")).scalar() == 1
    with Session(engine) as session:
        assert session.execute(text("PRAGMA foreign_keys")).scalar() == 1


def test_concurrent_first_opens_serialise_instead_of_racing(tmp_path: Path) -> None:
    path = tmp_path / "d.db"
    with ThreadPoolExecutor(max_workers=4) as pool:
        engines = list(pool.map(lambda _: open_engine(path), range(4)))
    with engines[0].connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD


def test_0006_backfills_unique_category_slugs_and_keeps_data(tmp_path: Path) -> None:
    db = tmp_path / "d.db"
    engine = make_engine(db)
    migrate(engine, revision="0005")
    with engine.begin() as conn:
        for name in ["Work", "work!", "System", "", "uncategorized"]:
            conn.execute(text("INSERT INTO categories (name) VALUES (:n)"), {"n": name})
        conn.execute(
            text(
                "INSERT INTO repos (identity, name, tracked, category_id, first_seen_at) "
                "VALUES ('h/o/r', 'r', 1, 1, '2024-01-01 00:00:00')"
            )
        )
    migrate(engine)
    with engine.connect() as conn:
        slugs = conn.execute(text("SELECT name, slug FROM categories ORDER BY id")).all()
        repo = conn.execute(text("SELECT category_id, introduced_at FROM repos")).one()
    assert [s for _, s in slugs] == ["work", "work-2", "system-2", "category", "uncategorized-2"]
    assert tuple(repo) == (1, None)


def test_new_categories_get_unique_slugs(tmp_path: Path) -> None:
    engine = open_engine(tmp_path / "d.db")
    catalog = Catalog(engine)
    found = [FoundRepo(f"h/o/{n}", n, None, f"/c/{n}", None) for n in ("a", "b")]
    catalog.record_discovery("/c", found, now=NOW)
    catalog.track("h/o/a", category="System", now=NOW)
    catalog.track("h/o/b", category="system!", now=NOW)
    assert {c.slug for c in catalog.list_categories()} == {"system-2", "system-3"}
    assert {r.category_slug for r in catalog.list_repos()} == {"system-2", "system-3"}
