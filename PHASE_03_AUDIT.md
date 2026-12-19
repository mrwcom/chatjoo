# Phase 03 Audit

**Audited revision:** `083aa7420495560942badb39ae58222770fb186e` (`main`)
**Audit date:** 2026-12-18
**Method:** Read-only source/document review. No bot polling, production database migration, deployment startup, or volume mutation was performed.

## Architecture and Entrypoints

- `bot.py:1991-2018` initializes the shared database, builds one Telegram polling application, and registers the existing command/callback/message handlers. `post_init()` opens Redis and clears active Redis pair keys; `post_shutdown()` closes the client.
- `app/database.py` supplies one configured file path, WAL connections, foreign-key enforcement, busy timeout, and transaction context manager.
- `app/migrations/v001_legacy_schema.py` models the original seven bot tables. `v002_shared_application.py` adds account, payment, moderation, audit and job tables. `v003_legacy_relationship_constraints.py` adds foreign keys to relationships. No migration edits are proposed for Phase 03 until schema need and data preservation are demonstrated.
- `app/repositories/users.py` supplies basic user CRUD/balance helpers. `app/repositories/settings.py` supplies settings access. There is no profile, relationship, chat-session, block, report or moderation repository/service yet.
- `app/redis_store.py` has presence/search/pair Lua scripts, lock/cache/rate-limit helpers. Phase 02’s real Redis checks are recorded in its report. Bot uses Redis queue/presence in `start_search()`, but retains `user_state`, `search_queue`, and `partners` module dictionaries.
- `app/api.py` authenticates `/admin/*` with the shared admin token and exposes users, settings, moderation/payment/job stubs and chat-audit claims. It has no routes for reports, blocks or durable chat sessions.

## Existing Bot Behavior

### Registration and profile

- `/start` (`cmd_start`, `bot.py:731`) creates users through `UserRepository` and handles referral coins. However, initial creation, inviter reward, invite count and new-user flags span several commits. Concurrent first interactions can generate a code conflict or partially apply rewards.
- `UserRepository.create()` uses `INSERT OR IGNORE`, but always generates a new public code before it knows whether the user already exists. Existing Telegram `first_name` and `username` are not refreshed centrally.
- `profile_is_complete()` only checks nonempty gender/age/province/city. Gender callback accepts the callback payload without validating it. Age handler enforces 9–99. Edit handlers update fields directly. There is no activated/deactivated profile policy or preference repository.
- New users interacting through callbacks and general messages are also implicitly inserted; bot helper SQL and registration policy are spread across handlers.

### Matching and sessions

- `criteria_match()` checks that users exist and that either-direction block does not exist, then applies gender/age/distance filters. It does not reject incomplete, deactivated, restricted or explicitly invisible users; `is_blocked` is not checked. Presence is not required.
- With Redis available, `start_search()` enqueues and scans candidates, checks criteria, atomically pairs in Redis, then charges coins and installs module-level partners. No durable `chat_sessions` row is created. A pairing can therefore exist in Redis without a SQLite record; a failure between pairing and charging/partner setup can strand runtime state. Charge handling does not currently deactivate users or validate durable session ownership.
- With Redis unavailable at startup, the bot falls back to process-local `search_queue` and `partners`, which violates the Phase 03 requirement not to use memory as critical matchmaking state. This fallback is single-process and restart-lossy.
- Search cancellation updates local queue and Redis separately. If Redis is down, cancellation is not durable or consistently reflected in an active queue.
- Redis `pair_searches()` prevents current duplicate pair keys, but does not consult SQLite for a durable active session. Redis search entries expire; sorted-set cleanup happens only during candidate scans.
- `connect_partners()` and `end_chat()` treat local `partners` as authority. `end_chat()` writes two `chats_done` rows but no `chat_sessions` status. Competing end callbacks can duplicate history and notifications.
- On bot restart all pair keys are cleared; there is no reconciliation with durable chat records because no durable chat sessions are created.

### Relay, blocks and reports

- `on_message()` uses `copy_message`, which avoids sender attribution but relies on Telegram’s copy support for the source message. It checks Redis session only when `partners` says the sender is paired. Since partners are process memory, Redis state cannot independently authorize inbound relay.
- Relay logging (`relay`) is not bound to a chat session. Telegram errors are logged and swallowed. Supported message behavior is untested; relay can attempt arbitrary non-command updates via `filters.ALL`.
- Blocking writes `blocks` with `INSERT OR IGNORE` and ends a local pair if it matches. Matching checks the persisted relation. It does not reliably end a Redis-only pair after local-state loss and no Admin API endpoint lists blocks.
- Reporting only sends an admin Telegram message. It is neither persisted nor linked to an active session; callback targets can be any profile code. No duplicate/rate protection or API visibility exists.
- User/profile action callbacks use public five-character codes, but report/block operations need stronger current-session/participant checks. Direct messaging, likes, contacts and watchers do not consistently apply block/privacy checks.

## Schema Fit and Gaps

Current schema version is 3. Existing tables include `users`, `contacts`, `likes`, `blocks`, `watches`, `relay`, `chats_done`, `user_preferences`, `coin_transactions`, `payment_orders`, `payment_events`, `payment_fulfillments`, `referrals`, `photo_reviews`, `reports`, `bot_settings`, `admin_users`, `admin_audit`, `broadcast_jobs`, `broadcast_recipients`, `chat_sessions`, and `background_jobs`.

- `chat_sessions` already provides text session ID, two user IDs, active/ended status and timestamps, but it has no unique active-participant constraint or repository methods.
- `reports` already has reporter, reported user, reason, status and timestamps, but no session reference or uniqueness/idempotency key. A nullable session reference and unique reporter/session key are needed to validate chat reports and prevent duplicate submissions.
- `blocks` already has a composite primary key and user FKs after migration v3. Use it rather than creating another block table.
- `users` has `is_blocked`, but not a clear deletion/deactivation/active lifecycle. Existing `is_blocked` appears administrative restriction and must not be overwritten during Telegram profile refresh.
- Durable `relay` rows contain Telegram message IDs but not a chat session ID. Avoid storing message content; add session linkage only if message deletion/history requires it.

## Current Phase 02 Test Baseline

`tests/test_database.py` contains 16 tests focused on migration/data safety, database settings/concurrency, repository balance changes, basic payment idempotency, bot/API shared user/settings, and fake Redis primitives. It does not test Telegram handlers, real search eligibility, durable sessions, bot restart recovery, block/report behavior, Telegram copy failures, callback authorization, or Admin API reports.

## Phase 03 Implementation Plan

1. Add this audit before changing implementation, then use it as the evidence baseline.
2. Add focused repository/service methods for safe Telegram registration/profile refresh, eligibility, relationships/blocks/reports, and durable chat session creation/end/read. Preserve existing schema and data; add only a versioned session-report link migration if required.
3. Make Redis atomic pair allocation the temporary coordination step, then create the durable SQLite session and transactional accounting before notifying either user. Roll back/clean Redis if SQLite persistence fails. Check eligibility and blocks from SQLite immediately before pairing and message relay.
4. Remove module dictionaries as matchmaking/session authorities. Keep only the existing conversational UI state in memory; Redis owns queue/pair runtime state, SQLite owns chat history/state. Redis-unavailable path should fail closed for matchmaking rather than create uncoordinated pairs.
5. Route chat end, block and report callbacks through durable session service, idempotent Redis cleanup and rate limiting. Enforce that callback actor and target are the session participants.
6. Continue using `copy_message` for safely copyable Telegram content; do not fall back to `forward_message`, which reveals source metadata. Handle `BadRequest`/`Forbidden` generically and keep internal exceptions out of user messages.
7. Add authenticated Admin API read routes for reports, blocks and chat session metadata only; do not expose message contents or internal Redis state.
8. Add temporary SQLite and fake/isolated Redis tests for service concurrency, failure rollback, eligibility, session lifecycle, block/report and API visibility. Do not start polling or deploy Compose.
9. Update Phase 03 docs and status only to the verified level, inspect staged data/secret paths, then commit/push as requested.

## Scope Exclusions and Safety

The existing signup/profile/menus and product UI should be reused. This phase does not redesign onboarding, build an admin frontend, implement provider payments, or persist chat message content. Existing PostgreSQL and Redis volumes and the running legacy containers are outside this implementation and must remain untouched. No Telegram credentials should be loaded for tests.
