"""Deterministic, transactional SQLite schema migrations."""

import sqlite3
import os
from pathlib import Path
import tempfile

from ..database import connect, transaction
from . import (
    v001_legacy_schema,
    v002_shared_application,
    v003_legacy_relationship_constraints,
    v004_chat_safety,
)


MIGRATIONS = (
    (1, "legacy_schema", v001_legacy_schema.up),
    (2, "shared_application", v002_shared_application.up),
    (3, "legacy_relationship_constraints", v003_legacy_relationship_constraints.up),
    (4, "chat_safety", v004_chat_safety.up),
)


def schema_version(path: str | Path) -> int:
    connection = connect(path)
    try:
        exists = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
        ).fetchone()
        if not exists:
            return 0
        row = connection.execute("SELECT COALESCE(MAX(version), 0) AS version FROM schema_migrations").fetchone()
        return int(row["version"])
    finally:
        connection.close()


def migrate(path: str | Path) -> int:
    connection = connect(path)
    try:
        with transaction(connection):
            connection.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at INTEGER NOT NULL)"
            )
            applied = {
                int(row["version"])
                for row in connection.execute("SELECT version FROM schema_migrations")
            }
            known = {version for version, _, _ in MIGRATIONS}
            unknown = applied - known
            if unknown:
                raise RuntimeError(f"Database has unknown migration versions: {sorted(unknown)}")
            for version, name, upgrade in MIGRATIONS:
                if version in applied:
                    continue
                upgrade(connection)
                connection.execute(
                    "INSERT INTO schema_migrations(version, name, applied_at) VALUES (?, ?, strftime('%s','now'))",
                    (version, name),
                )
        return MIGRATIONS[-1][0]
    except Exception as exc:
        raise RuntimeError(f"SQLite migration failed for {Path(path).resolve()}: {exc}") from exc
    finally:
        connection.close()


def prepare_database(path: str | Path, backup_path: str | Path | None = None) -> int:
    """Require a verified backup and trial migration for an unversioned populated DB."""
    database = Path(path).expanduser().resolve()
    if not database.exists():
        return migrate(database)

    current_version = schema_version(database)
    if current_version >= MIGRATIONS[-1][0]:
        return current_version

    source = connect(database)
    try:
        tables = [
            row["name"] for row in source.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        ]
        if not tables:
            return migrate(database)
        if not backup_path:
            raise RuntimeError(
                "An existing SQLite database with pending migrations requires CHATJOO_MIGRATION_BACKUP "
                "pointing to a protected backup path before migration"
            )
        backup = Path(backup_path).expanduser().resolve()
        if backup == database or backup.exists() or not backup.parent.is_dir():
            raise RuntimeError("Backup path must be new, distinct from the database, and have an existing parent")

        source_counts = {}
        for table in tables:
            quoted = '"' + table.replace('"', '""') + '"'
            source_counts[table] = source.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()[0]
        descriptor = os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(descriptor)
        os.chmod(backup, 0o600)
        target = sqlite3.connect(backup)
        try:
            source.backup(target)
            check = target.execute("PRAGMA integrity_check").fetchone()[0]
            if check != "ok":
                raise RuntimeError(f"SQLite backup integrity check failed: {check}")
        finally:
            target.close()
    finally:
        source.close()

    trial_descriptor, trial_name = tempfile.mkstemp(prefix="chatjoo-migration-trial-", suffix=".sqlite3")
    os.close(trial_descriptor)
    os.chmod(trial_name, 0o600)
    try:
        backup_connection = sqlite3.connect(backup)
        trial_copy = sqlite3.connect(trial_name)
        try:
            backup_connection.backup(trial_copy)
        finally:
            backup_connection.close()
            trial_copy.close()
        migrate(trial_name)
        trial = connect(trial_name)
        try:
            check = trial.execute("PRAGMA integrity_check").fetchone()[0]
            if check != "ok":
                raise RuntimeError(f"Trial migration integrity check failed: {check}")
            for table, expected_count in source_counts.items():
                quoted = table.replace('"', '""')
                actual = trial.execute(f'SELECT COUNT(*) FROM "{quoted}"').fetchone()[0]
                if actual != expected_count:
                    raise RuntimeError(f"Trial migration changed row count for {table}")
        finally:
            trial.close()
    finally:
        for suffix in ("", "-wal", "-shm"):
            Path(trial_name + suffix).unlink(missing_ok=True)

    # The protected backup remains the original, unmodified pre-migration file.
    backup_check = connect(backup)
    try:
        check = backup_check.execute("PRAGMA integrity_check").fetchone()[0]
        if check != "ok":
            raise RuntimeError(f"Backup integrity check failed: {check}")
        for table, expected_count in source_counts.items():
            quoted = table.replace('"', '""')
            actual = backup_check.execute(f'SELECT COUNT(*) FROM "{quoted}"').fetchone()[0]
            if actual != expected_count:
                raise RuntimeError(f"Backup changed row count for {table}")
    finally:
        backup_check.close()

    return migrate(database)
