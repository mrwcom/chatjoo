"""Shared SQLite connection and migration entry points."""

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def database_path() -> Path:
    configured = os.environ.get("CHATJOO_DATABASE_PATH")
    if configured is not None and not configured.strip():
        raise ValueError("CHATJOO_DATABASE_PATH must not be empty")
    path = Path(configured) if configured else PROJECT_ROOT / "data" / "chatjoo.sqlite3"
    if str(path) == ":memory:":
        raise ValueError("A file-backed SQLite database is required")
    return path.expanduser().resolve()


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    """Open one short-lived connection configured for shared application use."""
    if path is not None and str(path) == ":memory:":
        raise ValueError("A file-backed SQLite database is required")
    db_path = Path(path).expanduser().resolve() if path is not None else database_path()
    if str(db_path) == ":memory:":
        raise ValueError("A file-backed SQLite database is required")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    timeout_ms = int(os.environ.get("SQLITE_BUSY_TIMEOUT_MS", "10000"))
    if timeout_ms < 0:
        raise ValueError("SQLITE_BUSY_TIMEOUT_MS must be non-negative")
    connection = sqlite3.connect(db_path, timeout=timeout_ms / 1000)
    os.chmod(db_path, 0o600)
    connection.row_factory = sqlite3.Row
    connection.execute(f"PRAGMA busy_timeout = {timeout_ms}")
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA synchronous = NORMAL")
    connection.execute("PRAGMA journal_mode = WAL")
    return connection


@contextmanager
def transaction(connection: sqlite3.Connection, *, immediate: bool = True) -> Iterator[sqlite3.Connection]:
    """Run a transaction and guarantee rollback on all exceptions."""
    connection.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
    try:
        yield connection
    except BaseException:
        connection.rollback()
        raise
    else:
        connection.commit()


def initialize_database(path: str | Path | None = None) -> int:
    from .migrations import prepare_database

    return prepare_database(path or database_path(), os.environ.get("CHATJOO_MIGRATION_BACKUP"))
