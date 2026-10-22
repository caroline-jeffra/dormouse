"""Engine creation (pragmas) and migrate-on-open."""

import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, Engine, create_engine, event
from sqlalchemy.engine import URL
from sqlalchemy.pool import NullPool

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
BUSY_TIMEOUT_MS = 5000


def _pragmas(*, foreign_keys: bool) -> Callable[[Any, Any], None]:
    def set_pragmas(dbapi_connection: Any, _record: Any) -> None:
        _apply_pragmas(dbapi_connection, foreign_keys=foreign_keys)

    return set_pragmas


def _enable_wal(cursor: sqlite3.Cursor) -> None:
    """Switch to WAL, retrying while another opener holds the lock.

    SQLite's busy handler does not cover the journal-mode switch, so a second process opening
    a brand-new database at the same moment would otherwise fail with "database is locked".
    """
    deadline = time.monotonic() + BUSY_TIMEOUT_MS / 1000
    while True:
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
        except sqlite3.OperationalError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.01)
        else:
            return


def _apply_pragmas(dbapi_connection: Any, *, foreign_keys: bool) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute(f"PRAGMA foreign_keys={'ON' if foreign_keys else 'OFF'}")
    # busy_timeout first: switching to WAL itself needs a lock another opener may hold.
    cursor.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    _enable_wal(cursor)
    cursor.close()


def make_engine(db_path: Path) -> Engine:
    engine = create_engine(f"sqlite:///{db_path}")
    event.listen(engine, "connect", _pragmas(foreign_keys=True))
    return engine


def _migration_engine(url: URL) -> Engine:
    """A private engine whose connections run each migration as one real transaction.

    pysqlite does not open a transaction before DDL, so by default an interrupted migration
    leaves half its tables behind. Taking over transaction control (SQLAlchemy's documented
    recipe) makes DDL transactional. ``BEGIN IMMEDIATE`` takes the write lock up front, so
    two processes opening a new database serialise instead of racing. Foreign keys are off
    so a table rebuild (``batch_alter_table``) cannot cascade-delete child rows; the pragma
    is a no-op inside a transaction, hence set on connect.
    """
    engine = create_engine(url, poolclass=NullPool)

    @event.listens_for(engine, "connect")
    def _connect(dbapi_connection: Any, _record: Any) -> None:
        _apply_pragmas(dbapi_connection, foreign_keys=False)
        dbapi_connection.isolation_level = None  # stop pysqlite's own implicit transactions

    @event.listens_for(engine, "begin")
    def _begin(connection: Connection) -> None:
        connection.exec_driver_sql("BEGIN IMMEDIATE")

    return engine


def migrate(
    engine: Engine, script_location: Path = MIGRATIONS_DIR, *, revision: str = "head"
) -> None:
    """Upgrade the database to ``revision`` (the latest by default), atomically."""
    config = Config()
    config.set_main_option("script_location", str(script_location))
    migration_engine = _migration_engine(engine.url)
    try:
        with migration_engine.begin() as connection:
            config.attributes["connection"] = connection
            command.upgrade(config, revision)
    finally:
        migration_engine.dispose()


def open_engine(db_path: Path) -> Engine:
    """Create the data directory and database if needed, and migrate to head."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    engine = make_engine(db_path)
    migrate(engine)
    return engine


class NotMigratedError(RuntimeError):
    """The database is missing or behind the code; open it normally once to migrate."""


def open_readonly(db_path: Path) -> Engine:
    """Open an existing, fully migrated database without writing to it (dry runs)."""
    if not db_path.is_file():
        raise NotMigratedError(f"no database at {db_path}")
    engine = create_engine(f"sqlite:///file:{db_path}?mode=ro&uri=true", poolclass=NullPool)
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    head = ScriptDirectory.from_config(config).get_current_head()
    with engine.connect() as connection:
        current = MigrationContext.configure(connection).get_current_revision()
    if current != head:
        engine.dispose()
        raise NotMigratedError(f"database is at {current}, the code needs {head}")
    return engine
