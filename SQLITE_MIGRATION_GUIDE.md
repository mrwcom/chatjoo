# SQLite Migration, Backup and Restore

## Before Upgrading an Existing File

Do not start bot/API against an uninspected file. Identify its exact path and stop writers during the final backup/cutover. The migration command refuses any existing database with pending migrations unless `CHATJOO_MIGRATION_BACKUP` names a new, distinct backup path with an existing protected parent directory.

For a local database:

```sh
mkdir -m 700 -p backups
CHATJOO_DATABASE_PATH=/absolute/path/to/bot.db \
CHATJOO_MIGRATION_BACKUP=/absolute/protected/backups/chatjoo-before-phase3.sqlite3 \
python -m app.init_db
```

The runner uses SQLite’s backup API, creates the backup with mode `0600`, verifies its integrity, tests all migrations on a separate temporary copy, checks existing table row counts, leaves the backup unchanged, and only then migrates the original. Migration failure stops without replacing the original. Version 3 refuses orphaned legacy relationship rows; version 4 adds session/report constraints. Failed migrations preserve the untouched original/backup for manual repair.

For Compose, provide the same `CHATJOO_MIGRATION_BACKUP` in `.env` (under the mounted `/data` path, with a directory already created and protected), then run `docker compose up -d --build`. When no database exists, the migration service creates the new schema without a legacy backup. After a database has migration history, repeat startup is deterministic and does not create another backup.

Never point the backup at the source file or an existing backup. Retain the pristine pre-migration backup until the migrated application is accepted and a separate post-migration backup is verified. Backups contain personal information and balances: encrypt/manage access and retention according to operational policy.

## Backup

The following Python snippet creates a consistent SQLite backup while the application may be open. Run it in a trusted environment and choose a protected destination:

```python
import os
import sqlite3

source = sqlite3.connect("/data/chatjoo.sqlite3", timeout=10)
destination = sqlite3.connect("/protected/chatjoo-backup.sqlite3")
try:
    source.backup(destination)
    if destination.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise RuntimeError("backup integrity check failed")
finally:
    destination.close()
    source.close()
os.chmod("/protected/chatjoo-backup.sqlite3", 0o600)
```

## Restore

1. Stop bot and Admin API writers.
2. Copy the verified backup to a new file in the protected data directory; do not overwrite the only current database.
3. Run `PRAGMA integrity_check` on the restore candidate.
4. Point both services to the same candidate path and run `python -m app.init_db` if it needs a newer version.
5. Verify schema version, user count, public codes, total balances, relationship counts and API/bot shared-user behavior.
6. Only after acceptance, update the mounted file/path consistently for both services and retain the previous file and backup through the recovery window.

## PostgreSQL Preservation

PostgreSQL is removed from normal startup dependencies. The existing `chatjoo_postgres_data` volume and `postgres` service definition remain under `legacy-preserve`; do not run `docker compose down -v` or delete the volume. Read-only inspection on 2026-12-18 found `users`, `bot_settings`, `photo_reviews`, `payments`, `broadcast_jobs`, `chat_audit` and `admin_audit`, each with zero rows. No PostgreSQL records required conversion at that inspection time. If the legacy database receives data later, export and reconcile it before any retirement decision.
