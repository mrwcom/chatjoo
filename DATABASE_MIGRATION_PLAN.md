# Database Migration Plan

> Phase 01 documented a PostgreSQL target. The approved Phase 02 decision supersedes that target: SQLite is authoritative, and PostgreSQL is retained as a legacy data source/volume only. Implementation details are in [SQLITE_MIGRATION_GUIDE.md](SQLITE_MIGRATION_GUIDE.md).

## Current Source Inventory

- Legacy bot schema in `bot.py:init_db()` consists of users, contacts, likes, blocks, watches, relay and chats_done. The former default path was `bot.db` beside `bot.py`.
- Admin API previously used seven PostgreSQL tables: users, bot_settings, photo_reviews, payments, broadcast_jobs, chat_audit and admin_audit. Those models and SQLAlchemy startup code have been removed from application code.
- On 2026-12-18, PostgreSQL was inspected read-only. All seven tables existed and each contained zero rows. No data was copied or changed. The `chatjoo_postgres_data` volume remains available in the opt-in `legacy-preserve` Compose profile. Reinspect before any future retirement.
- At reassessment, no SQLite database file was present in the repository, and the live Docker volume list contained only the existing PostgreSQL and Redis volumes. Production-mounted SQLite data was not inspected because the new `chatjoo_data` volume does not yet exist.

## Target SQLite Schema and Upgrade

One file, `CHATJOO_DATABASE_PATH`, is opened by both bot and Admin API through `app.database.connect()`. Docker uses `/data/chatjoo.sqlite3` from shared volume `chatjoo_data`; local default is absolute `<repository>/data/chatjoo.sqlite3`.

`app/migrations/` provides versioned transactional migrations and `schema_migrations` history. Current version 4 establishes legacy bot tables, adds shared API/accounting/moderation/job tables and opening-balance ledger rows, rebuilds legacy relation/history tables with foreign keys/indexes, and adds account activity, session/report integrity and relay-session linkage. If orphan relations exist, migration fails without dropping them. Any existing database with pending migrations requires a protected pristine backup, successful trial migration on a temporary copy, integrity validation and unchanged source table row counts before the configured file is changed.

Migration preserves Telegram user IDs, public codes, balances, referral fields, relationship rows and timestamp values. Existing nonzero balances are represented as `opening_balance`; no historical purchases are fabricated. New payment records are not copied from PostgreSQL because the inspected tables had zero rows; retain the original volume regardless.

## Safe Procedure

1. Confirm exact source SQLite path and stop writers for final cutover.
2. Back up with SQLite’s online backup API to an access-controlled path and verify `PRAGMA integrity_check`.
3. Set a new, distinct `CHATJOO_MIGRATION_BACKUP` path whenever an existing database has pending migrations. The runner preserves this pristine backup and trial-migrates another copy.
4. Resolve any reported orphan relationships explicitly; never delete or invent linked users automatically.
5. Run migrations and verify schema version, table counts, IDs, codes, balances, referral values, relationship counts and `PRAGMA foreign_key_check`.
6. Verify the bot/API shared-user scenario against an isolated or staged database before deploying.
7. Retain the original backup and PostgreSQL volume through the agreed recovery period.

## Rollback and Volume Safety

Before application writes to the upgraded database, stop services and restore/copy the pre-migration backup to a new candidate path; do not overwrite the only copy. After new writes begin, prefer forward repair unless all post-cutover changes can be reconciled. Validate a restore in isolation before changing service paths.

Never use `docker compose down -v`. Do not delete `chatjoo_postgres_data`, `chatjoo_redis_data`, or the new SQLite volume. PostgreSQL is not a normal app dependency but remains preserved and may contain new data in a later inspection.
