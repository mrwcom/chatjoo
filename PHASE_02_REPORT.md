# Phase 02 Report

## Implemented

- Added a single configurable SQLite path and shared SQLite connection factory with WAL, foreign-key enforcement, busy timeout, synchronous mode, explicit rollback-safe transactions and short-lived connections.
- Added ordered, versioned SQLite migrations (schema versions 1–3), migration history, schema inspection, idempotent execution and safe handling of existing databases with pending migrations. Existing data requires a mode-0600 pristine backup and a successful trial migration on a separate copy before the original is migrated.
- Preserved the legacy bot user and relationship tables, added shared API/accounting/moderation/job tables, opening coin-balance ledger entries and foreign keys/indexes for legacy relationship tables. Orphaned legacy relationships block migration rather than being dropped.
- Added shared user/settings repositories; bot and Admin API now use the same configured SQLite file. Bot coin updates and pair-search charges write to SQLite ledger transactions.
- Disabled the pre-existing unverified account-deletion stub; it no longer partially deletes users or financial history.
- Converted Admin API persistence from SQLAlchemy/PostgreSQL to SQLite; user listing and settings now share bot records. Payment orders/events use provider-scoped idempotency and reject conflicting transaction attributes; the API still does not verify provider status or fulfill purchases.
- Expanded Redis foundations for TTL presence/search/chat sessions, atomic matchmaking and cleanup, ownership-token locks, cache, rate limiting and broadcast wake-up hints. Bot uses presence, search matching, chat-session validation and rate limits. SQLite remains authoritative.
- Updated Compose for bot, Admin API, Redis and a serialized migration service sharing `/data/chatjoo.sqlite3`. PostgreSQL remains available only under `legacy-preserve` and its existing volume name remains unchanged. Added `.dockerignore`, non-root image execution and local-only API port binding.
- Added SQLite architecture, migration/backup, Redis runtime, Phase 2 report, `.env.example`, and refreshed Persian README.

## Database and Existing Data

- No SQLite database file was present in the workspace or in the previously listed Docker volumes at reassessment. The local bot’s former default was `<repository>/bot.db`; it is replaced by `CHATJOO_DATABASE_PATH`.
- Read-only PostgreSQL inspection on 2026-12-18 found seven legacy tables (`users`, `bot_settings`, `photo_reviews`, `payments`, `broadcast_jobs`, `chat_audit`, `admin_audit`), all with zero rows. No PostgreSQL data was exported or modified. The existing `chatjoo_postgres_data` volume/container were not stopped or removed.
- Existing Redis container/volume were not changed or used by tests. Compose retains `chatjoo_redis_data`; Lua/runtime checks used a separate temporary Redis server with no mounted volume.
- New `chatjoo_data` volume does not yet exist in the live deployment because Compose was not started/upgraded in this phase.

## Verification

- `python -m unittest discover -s tests -v`: **16 tests passed** against temporary SQLite files and a fake Redis client. Covers legacy migration/data preservation, opening balances, atomic/idempotent coin charges, provider-scoped payment event idempotency/conflict rejection, migration failure/backup safety, orphan refusal, foreign keys, WAL, rollback, lock contention, concurrent writers, shared bot/API user/balance/settings, Redis restart cleanup/failure, pairing/locks/cache/rate limits.
- `docker compose config --quiet` and `docker compose --env-file .env.example config --quiet`: **passed**.
- `docker compose build bot admin_api migrate`: **passed** for all application images.
- Migration CLI in the built non-root image against its ephemeral `/data`: **passed**, schema version 3.
- Admin API in the final isolated image with an unreachable throwaway Redis URL returned `{"status":"ok"}` from `/health`.
- Built image runs as UID 999 and does not contain `/app/.env`.
- Redis 7 real Lua/runtime checks against a disposable no-volume server: **passed** for presence TTL, search queue/candidates, pairing/duplicate prevention, pair TTL/session refresh, teardown, lock ownership, cache invalidation, broadcast hint TTL and rate limiting.
- No full Compose stack startup, production SQLite migration, Telegram polling, or integration against the live Redis service was performed. Avoiding deployment mutation preserves the running legacy PostgreSQL/Redis services and volumes.

## Limitations and Manual Steps

- Existing database migration must be run with a protected `CHATJOO_MIGRATION_BACKUP` path whenever schema changes are pending. Orphaned legacy relations require explicit data repair before version 3 can apply.
- The old PostgreSQL volume remains for inspection/export and is not retired. Counts were zero at the inspection time; recheck before any future removal.
- Redis scripts passed a disposable Redis 7 integration check; repeat after Redis/server dependency upgrades and before production rollout.
- Redis outage at bot startup uses process-local matching fallback, which is single-process and non-durable. Mid-session Redis loss fails search/relay closed.
- Broadcast worker delivery, full payment provider verification/fulfillment, admin frontend, and complete feature integration remain later-phase work.
- Account deletion remains unavailable until a verified payment and privacy-preserving retention workflow is implemented.
- Compose build was run, but the stack was not started against the currently running legacy stack. Review `.env`, create the required protected migration backup if applicable, then perform a staged deployment; do not remove volumes.
