# SQLite Architecture

## Authority and File Location

SQLite is the sole authoritative store for permanent application data. The bot and Admin API use the same `app.database.connect()` function and the same `CHATJOO_DATABASE_PATH`.

- Docker: `/data/chatjoo.sqlite3`, mounted from the same named `chatjoo_data` volume into both bot and API.
- Local default: absolute `<repository>/data/chatjoo.sqlite3`.
- `:memory:` is explicitly rejected. A configured path that cannot be opened raises an error; there is no fallback database.
- `DB_PATH` is no longer the configuration setting. Use `CHATJOO_DATABASE_PATH` for both processes.

Each connection enables WAL, `foreign_keys=ON`, `synchronous=NORMAL`, and configurable `SQLITE_BUSY_TIMEOUT_MS` (default 10,000 ms). Connections are short-lived and closed by bot helpers or the FastAPI dependency. `app.database.transaction()` uses `BEGIN IMMEDIATE` by default and rolls back on any exception. SQLite serializes writers; busy timeout lets concurrent readers/writers wait for a bounded period. Keep the shared volume on a local filesystem that supports SQLite WAL locking; do not mount the file on an unsupported network filesystem.

## Schema and Migration Model

`app/migrations/` contains ordered Python migration modules and `schema_migrations` records applied versions. Current schema version is 4:

- Version 1 establishes the legacy bot tables if absent.
- Version 2 adds shared API records and account/payment/moderation/job tables. Nonzero balances are copied to append-only `coin_transactions` as `opening_balance` entries with stable per-user keys; no purchase history is inferred.
- Version 3 rebuilds legacy relationship/history tables with user foreign keys and indexes. It refuses to migrate if legacy relations reference missing users. Data is retained for operator repair; no orphan is silently discarded.
- Version 4 adds account active state, session-bound reports, a relay session reference, and guards against duplicate active participant sessions.

`app.init_db` is the explicit migration entry point. Compose serializes migration in a one-shot `migrate` service before bot/API startup. Bot standalone startup also invokes the idempotent migration runner. Any existing database with pending migrations requires a protected `CHATJOO_MIGRATION_BACKUP` path; the runner creates a mode-0600 SQLite backup, tests migration on a separate temporary copy, checks integrity and pre-existing table row counts, preserves the pristine backup, then migrates the configured file. Failures stop startup with the original file intact.

Legacy tables retain identifiers, profile codes, balances, referral fields, relationship rows and timestamps. The new schema includes preferences, coin ledger, payment orders/events/fulfillment, referrals, photo reviews, reports, settings, admin identities/audit, broadcast jobs/recipients, chat sessions and background jobs. Version 4 leaves old relay rows unassociated rather than assigning fabricated sessions. Advertising tables are deferred until the advertising phase. Table existence does not mean every related product feature is implemented.

## Bot and Admin API Sharing

Bot `db()` delegates to the shared connection factory; user creation/read/update and balance changes use `UserRepository`. Settings use `SettingsRepository`. Admin API user listing reads the same `users` table and shares settings, photo/payment/audit/job tables. Both services therefore see the same Telegram user ID and balance. Coin changes from bot handlers update both `users.coins` and the ledger in one SQLite transaction; search pair charges use an idempotency key tied to the temporary session ID.

## Backup and Restore

Use SQLite’s online backup API against the configured database, store the result in an access-controlled location, and verify it with `PRAGMA integrity_check`. See [SQLITE_MIGRATION_GUIDE.md](SQLITE_MIGRATION_GUIDE.md) for commands and cutover procedure. A backup must not be placed in the Docker image or committed.

The existing PostgreSQL container volume `chatjoo_postgres_data` is retained under the opt-in Compose profile `legacy-preserve`; it is not an application dependency. The current PostgreSQL table counts were inspected read-only on 2026-12-18 and all seven tables contained zero rows. This is a point-in-time observation, not permission to delete that volume.
