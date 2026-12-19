# Chatjoo Architecture Plan

> **Decision update (Phase 02):** This document supersedes the PostgreSQL target described in the Phase 01 snapshot. SQLite is now the only authoritative application database. See [SQLITE_ARCHITECTURE.md](SQLITE_ARCHITECTURE.md) for the implemented connection/schema design and its verified limits.

## Components

| Component | Responsibility | State |
|---|---|---|
| Telegram bot | Telegram updates, registration/profile, matching, chat relay, user actions | Shared SQLite for durable records; Redis for temporary coordination. Run one polling instance per bot token. |
| Admin API | Authenticated admin and internal payment-event endpoints | Same SQLite file and repositories as bot; Redis rate-limit helper when available. |
| SQLite | Permanent users, profile, coins/ledger, relations, settings, payments, moderation, audit and jobs | `/data/chatjoo.sqlite3` on shared named volume in Docker. WAL enabled. |
| Redis | Presence, matchmaking queue/pairs, locks, rate limits, cache and ephemeral job notification | Separate persistent Redis volume; contents are disposable and never sole copy of financial/user records. |
| Migration service | Serialize schema upgrade before bot/API startup | One-shot Compose service applying versioned migrations. Existing databases with pending versions require backup and trial migration. |
| Admin frontend | Persian RTL management application | Not present in this phase; should call Admin API and hold no authoritative data. |
| Worker | Reliable delivery/reconciliation for durable jobs | Not implemented; later phase may add a separate process backed by SQLite jobs/outbox and Redis notifications. |

## Database and Service Sharing

Both `bot.py` and `app.api` call `app.database.connect()`, resolve `CHATJOO_DATABASE_PATH`, and use shared repositories for user and settings operations. The Compose bot/API mount the same `chatjoo_data` volume at `/data` and receive `CHATJOO_DATABASE_PATH=/data/chatjoo.sqlite3`. There is no SQLite fallback to PostgreSQL or memory storage.

Database schema changes use ordered Python migration functions recorded in `schema_migrations`. Migration uses SQLite write locking and one transaction, and the Compose one-shot migration dependency starts application services only after success. Bot standalone startup calls the same idempotent migration path. New migrations must preserve source rows, verify constraints and include temporary-file tests.

Phase 03 integration lives in `app/services/users.py`, `app/services/chat.py`, `app/repositories/{users,relationships,chat_sessions}.py`, migration v4 and the existing bot handlers. Durable sessions/reports are stored in SQLite; relay validates both SQLite participant ownership and the Redis session. The updated polling process has not been started.

## Redis Runtime Behavior

Redis keys use the `chatjoo:` namespace. Presence, searches and active chat pairs expire. Lua scripts atomically enqueue/pair/end sessions; locks use random ownership tokens. Rate limits use fixed-window counters and cache entries have explicit TTLs. Bot verifies the Redis active session before relay. If Redis is unavailable at bot startup, matchmaking and relay fail closed; the in-memory user interaction state is limited to onboarding/report prompts, not matching authority. API SQLite actions continue if Redis is down, and admin rate limiting fails open with an error log.

SQLite remains the source for broadcasts and other permanent jobs. Redis broadcast entries are only wake-up hints. A worker and recovery/retry process remain required before broadcasts can be considered delivered.

## Payments, Moderation and Privacy

Coin changes belong in SQLite transactions with append-only ledger entries. Migrations create opening-balance entries from observed current balances without inferring historical causes. Payment order/event/fulfillment tables provide a durable model, but provider verification, Stars validation and purchase fulfillment are not completed by the Phase 02 foundation.

Reports and moderation records are durable SQLite rows. Any future chat-content access requires a separate approved privacy policy, verifiable evidence and authorization at the content-read boundary. Existing audit-row insertion alone does not grant access.

## Deployment

Normal Compose services are `bot`, `admin_api`, `redis`, and a one-shot `migrate` service. Redis is not published on the host. API binds to localhost for a TLS reverse proxy. The PostgreSQL service and original `postgres_data` volume remain under an opt-in `legacy-preserve` profile for inspection/export; normal application services do not depend on them. Do not delete either existing PostgreSQL or Redis volume.

The Docker image excludes `.env`, local database/backups and Git metadata; it runs as a non-root user. Compose holds one bot polling service to avoid duplicate polling. The API health check currently covers HTTP liveness; dependency readiness and worker health remain future work.
