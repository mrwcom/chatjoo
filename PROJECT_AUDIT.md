# Chatjoo Project Audit

> This is the evidence-based Phase 01 snapshot of the repository before Phase 02 changes. Its PostgreSQL target and source line references describe that earlier revision. The approved SQLite architecture and current status are in [ARCHITECTURE_PLAN.md](ARCHITECTURE_PLAN.md), [SQLITE_ARCHITECTURE.md](SQLITE_ARCHITECTURE.md), and [PHASE_02_REPORT.md](PHASE_02_REPORT.md).

**Audit date:** 2026-12-18

**Audited revision:** `d72aadb` (`Initial project upload`)
**Scope:** Static source inspection, safe local test execution, Compose validation and read-only inspection of the running container/volume configuration. No application data was changed. Secret values were not included in this report.

## Executive Summary

This repository is a legacy Python Telegram bot plus a newer, separate FastAPI/PostgreSQL/Redis administration scaffold. These are not integrated applications. The bot uses SQLite and process-local dictionaries; Docker starts only the API, PostgreSQL and Redis. The deployed API and data services were running during this audit, but this is not evidence that the bot works or that the API integrations are complete.

There is real code for user onboarding, profiles, likes, contacts, some matching and chat relay. Important advertised features are incomplete or unsafe: bot searches and active chats disappear on restart; blocking is inconsistently enforced; reports are not persisted; Stars credit is not idempotent or validated; the account-deletion confirmation is not payment-gated; and membership checks fail open on errors. The API persists administrative records, but does not provide broadcast delivery, payment verification/fulfillment, bot synchronization, or actual chat content access.

## Repository and Entry Points

| Path | Purpose and actual entry point |
|---|---|
| `bot.py` | Standalone Telegram long-polling bot. `main()` at lines 1904–1934 initializes SQLite, registers handlers and runs polling. It is not imported by `app` or started by Compose. |
| `app/api.py` | FastAPI application object `app`; Docker runs it with Uvicorn on port 8088. Routes are under `/health`, `/admin/*` and `/internal/payments/event`. |
| `app/init_db.py` | `python -m app.init_db` calls `init_schema()`, which uses SQLAlchemy `create_all`; this bootstraps missing tables but does not migrate existing ones. Docker executes it before Uvicorn. |
| `app/{config,db,models,redis_store,security}.py` | API configuration, SQLAlchemy, ORM models, Redis helpers and shared-secret dependencies. |
| `tests/test_models.py` | Two small tests: basic SQLAlchemy persistence against in-memory SQLite and health/unauthenticated-admin behavior. |
| `docker-compose.yml`, `Dockerfile` | API/PostgreSQL/Redis deployment. No bot or frontend service is defined. |
| `README_FA.md` | Persian infrastructure notes. It calls the package MeloGap and accurately notes the bot migration and workers are incomplete; `.env.example` referenced there does not exist in the repository. |
| `requirements.txt` | Runtime dependencies. It does not declare pytest or httpx used by the existing tests. |

Tracked source inventory: `bot.py`, seven application modules plus package initializer, one test module, Docker/Compose, requirements, README and `.gitignore`. No frontend assets, migrations, worker, `.dockerignore`, CI configuration or separate deployment documentation were found. The ignored local `.env` exists; its values are deliberately not reproduced here.

## Technology and Current Deployment

- Python 3.12 slim image; installed workspace interpreter at audit time was Python 3.14.2.
- `python-telegram-bot` v21–22 is declared for the bot; FastAPI/Uvicorn, SQLAlchemy 2, psycopg 3 and Redis Python client are declared for the API.
- Bot persistence: SQLite `DB_PATH` (defaults to `bot.db` beside `bot.py`).
- API persistence: PostgreSQL from `DATABASE_URL` via SQLAlchemy synchronous engine and psycopg.
- Redis is an async client used only by the API broadcast enqueue path. Other methods exist but no bot or API caller integrates search/chat state.
- Compose defines services `postgres`, `redis`, `admin_api`; it maps API port 8088 publicly, with healthy Postgres and Redis dependencies and named volumes `chatjoo_postgres_data` and `chatjoo_redis_data`. Those existing volumes must be preserved.
- Compose validation passed. At audit time, all three services were running and both data services were healthy. There is no `bot` service, no API HTTPS termination shown here, and no frontend service.

## Feature Audit

Statuses describe source implementation, not successful production behavior. “Fully implemented” is limited to the stated code path; end-to-end/runtime behavior was not claimed without verification.

### Telegram Bot (`bot.py`)

| Feature | Status | Evidence and limits |
|---|---|---|
| User registration: gender, age, province, city and completion | FULLY IMPLEMENTED | `cmd_start()` (767), callbacks and registration state handlers (1163–1180, 1708–1760), `finish_profile_if_ready()` (812). Age is 9–99; completion awards coins once. Province/city catalogue is limited. |
| Profile editing | PARTIALLY IMPLEMENTED | Edit controls/callbacks (744, 1394, 1708). “Change city” first selects province; name updates first name; no comprehensive profile/privacy controls. |
| Random, gender, same-age and nearby matching | PARTIALLY IMPLEMENTED / BROKEN | `criteria_match()` (945), `try_match()` (966), `start_search()` (1022). Process-local queue; asymmetric filters and inconsistent paid-search charging (see bugs). Same-age is ±2 years; nearby is within 50 km. |
| Search filters, cancellation, online discovery | PARTIALLY IMPLEMENTED | `query_users()` (1067), cancel callback (1425). Advanced search is province-only; “no chat” means not currently paired; listing is not presence-aware. Pending queue entries survive many interrupted flows. |
| Start chat, text/media relay, end chat | PARTIALLY IMPLEMENTED | `connect_partners()` (986), `end_chat()` (995), message router (1645). `copy_message` relays content; state is RAM-only; send failures are logged/swallowed. No `/next` handler. |
| Delete recent relayed messages | PARTIALLY IMPLEMENTED | `deletall` in message router (1681). Bounded attempt; failures swallowed; relay records have no chat-session ID. |
| Block/unblock | PARTIALLY IMPLEMENTED | Block callback (1535) and matching check (`criteria_match`, 949). No unblock; blocks do not consistently gate discovery, requests or direct messages. |
| Reports | PLACEHOLDER / NOT FUNCTIONAL | Report callback (1543) only notifies admins; no durable report, review resolution or reward despite help text. |
| Contacts | PARTIALLY IMPLEMENTED | `cmd_contacts()` (890), add callback (1530). No remove action. |
| Profile, photos, likes/dislikes | PARTIALLY IMPLEMENTED | `profile_text()` (707), `show_other_profile()` (1094), likes callbacks (1512). Uploaded `photo_file_id` is used immediately; no moderation integration. No explicit dislike model/flow. |
| Recent chat history | PLACEHOLDER / NOT FUNCTIONAL | `relay` and `chats_done` are written (`init_db()` 506, `end_chat()` 999); no history retrieval feature. |
| Privacy and notification settings | PARTIALLY IMPLEMENTED | GPS/profile and silent/watch flows (`is_silent()` 624, watcher handlers 833 and 1551). No coordinate deletion or profile visibility policy. `chat_filter` is stored but unused. Watches are not consumed and can notify repeatedly. |
| Coins and referrals | PARTIALLY IMPLEMENTED | `add_coins()` 602, registration/referral `cmd_start()` 767, `cmd_link()` 858. Multiple balance-check/debit operations are non-atomic. |
| Telegram Stars | BROKEN | `on_precheckout()` accepts every query; `on_successful_payment()` (1629) credits an integer from payload without validating package, amount, currency or charge ID and without deduplication. |
| Bank/exemption payments | PLACEHOLDER / NOT FUNCTIONAL | `cmd_exempt()` (907) links to configured gateway placeholder; no verified callback grants exemption. |
| Paid account deletion | BROKEN | `deleted_account` callback (1189) deletes without payment evidence; removes only user and contacts and leaves other rows/runtime state. |
| Admin commands, user/coin management and broadcast | PARTIALLY IMPLEMENTED | `cmd_admin()` (1121), admin callbacks (1600), broadcast router (1803). Telegram-ID admin gate; broadcast is synchronous text send; coin “add” accepts negative values; no audit trail. |
| Required channel membership | BROKEN | `is_member()` (665) treats Telegram errors as membership; `GATE_BYPASS_COMMANDS` is unused; only selected paths are gated. |
| Admin settings and photo review in bot | NOT IMPLEMENTED | Separate API endpoints are not wired to the bot. |
| `/user_<code>` links | BROKEN | Parsing is in `on_message()` (1837), but that handler excludes commands and no generic command handler is registered in `main()` (1926–1929). |

Other concrete bot defects: request acceptance (callback around 1583) does not validate intended recipient, current pairing, blocks or current request state before charging and overwriting pair mappings. `update_user()` (594) builds SQL column names dynamically; current callers appear internal, but the helper has no field allowlist. Location values lack explicit coordinate bounds.

### Admin API (`app/`)

The API has no frontend; FastAPI Swagger/ReDoc is API documentation, not an admin dashboard. Route authentication uses one shared admin token or a separate shared payment secret (`app/security.py`).

| Route / operation | Status | Actual behavior |
|---|---|---|
| `GET /health` (`health`, `api.py:40`) | FULLY IMPLEMENTED as liveness | Constant response; no dependency readiness check. |
| `GET /admin/overview` (`overview`, 43) | FULLY IMPLEMENTED for five counts | Real queries for users, blocked users, pending photos, confirmed payments, queued broadcasts. |
| `GET /admin/users` (`users`, 51) | PARTIALLY IMPLEMENTED | Bounded listing; only numeric exact-ID query; no text search, pagination or admin mutations. |
| `GET/PUT /admin/settings` (`get_settings`, `set_setting`, 59) | PARTIALLY IMPLEMENTED | String persistence works; no allowlisted typed validation, consumer integration or setting audit. |
| `GET /admin/photos/pending`, `POST .../decision` (71, 75) | PARTIALLY IMPLEMENTED / BROKEN concurrency | Lists and records decisions. No submission integration with bot; concurrent/stale decisions can conflict or an old submission can change current user state. |
| `POST /internal/payments/event` (`payment_event`, 90) | BROKEN as payment processing | Stores caller-asserted events. Identity is transaction ID alone; conflicting payloads can mutate an existing nonconfirmed record. No provider verification, expected order, user FK or purchase fulfillment. |
| `GET /admin/payments` (`payments`, 103) | FULLY IMPLEMENTED as bounded list | Reads persisted records; no financial reports or reconciliation. |
| `POST /admin/broadcasts` (`create_broadcast`, 108) | PARTIALLY IMPLEMENTED / delivery NOT FUNCTIONAL | Commits a job and optionally LPUSHes its ID to Redis. No consumer, delivery, progress, retry or reconciliation found. Separate commits can leave inconsistent states. |
| `POST/GET /admin/chats/access` (117, 125) | PARTIALLY IMPLEMENTED | Inserts/lists audit claims. Does not validate chat/report/participants or prove two-sided consent. No transcript retrieval route exists. |
| Admin identities/roles, moderation queue, financial reports, ads, report review, audit-log UI | NOT IMPLEMENTED | No role model, frontend, ads/reports workflow or operational audit-log endpoints. |

There are 12 declared routes including the public health route; FastAPI also supplies public docs/schema routes by default. SQLAlchemy expressions are parameterized. Sessions are closed in a `finally` block, and some related writes share transactions, but synchronous database operations are used within the async broadcast handler.

## Database Findings

The bot and API have independent databases and schemas. No dual-write, migration or synchronization layer exists.

**Bot SQLite schema (`bot.py:init_db`, 506):** `users`, `contacts`, `likes`, `blocks`, `watches`, `relay`, `chats_done`. No declared foreign keys/indexes. `CREATE TABLE IF NOT EXISTS` is not a schema migration. Persistent user balances, profiles and relationships survive a restart if the same local file is retained; process dictionaries do not.

**PostgreSQL API schema (`app/models.py`):** `users`, `bot_settings`, `photo_reviews`, `payments`, `broadcast_jobs`, `chat_audit`, `admin_audit`. Only photo review has an FK (to API `users`, cascade delete). API `users` is not populated by the bot. Payment user IDs and audit actor/participant IDs have no FKs. `Payment.provider_txn_id` is globally unique but provider is not part of the key. No versioned migrations exist. `app/db.py:init_schema()` uses `Base.metadata.create_all`.

SQLite tests do not model production PostgreSQL concurrency or SQL dialect behavior. Existing SQLite data can be preserved in principle, but schema/data mapping needs an explicit export, transformation, reconciliation and tested rollback plan. Never run `docker compose down -v`; the named PostgreSQL/Redis volumes are existing data stores.

### Redis Findings

`RuntimeStore` (`app/redis_store.py`) defines search hash/sorted-set, active pair keys, expiring locks, and a broadcast list. There are no key TTLs for search, chats or broadcast; only lock acquisition defaults to 60 seconds. Search hash and sorted set update separately. Chat pair writes are atomic but do not resolve old links. Locks use a constant token and unconditional delete, so an expired lock owner can delete a newer owner’s lock. Only API broadcast enqueue calls Redis; no worker consumes it. Bot does not import Redis. On bot restart, search, pairing and interaction state in RAM disappear. On API restart, Redis keys persist according to Redis AOF/volume settings, but no recovery/reconciliation code is present.

## Security Findings

Severity reflects code evidence and exposure; compensating infrastructure not shown in the repo is unknown.

| Severity | Finding | Evidence |
|---|---|---|
| HIGH | Local `.env` is copied into the API image | No `.dockerignore`; `.gitignore` excludes `.env` from Git but Dockerfile `COPY . .` does not exclude it. Verified `/app/.env` exists in the running container without reading it. Treat image-build access as secret access. |
| HIGH | Admin API is published on all host interfaces without TLS shown | Compose `ports: 8088:8088`; no reverse proxy/TLS configuration in repo. Risk depends on host firewall/network. |
| HIGH | Stars payment credit trusts unvalidated and repeatable payload | `bot.py:on_precheckout()` and `on_successful_payment()` (1629–1638). No package/amount/currency/charge ID validation or idempotency. |
| HIGH | Account deletion flow is callable without payment verification | `bot.py` deletion callback around 1189–1209; partial row cleanup. |
| HIGH | Membership gate fails open on Telegram API errors | `bot.py:is_member()` (665–683). |
| HIGH | Shared payment secret accepts asserted status/amount without provider verification or fulfillment boundary | `app/security.py:12`, `app/api.py:90–101`. Token protects endpoint access, not event truth. |
| HIGH | Payment ID collision/replay mutates another provider’s payment | `Payment` and `payment_event()` (`models.py:42`, `api.py:91–100`); in-memory reproduction confirmed provider/user/amount mismatch updates the existing row. |
| HIGH | Chat-access consent/report claims are not verified | `grant_chat_access()` (`api.py:117–123`); isolated reproduction accepted nonexistent chat and negative `granted_by`. No transcript read path found, so unauthorized transcript disclosure is not established. |
| HIGH | Existing build runs as root | Docker image configuration has no `USER`; inspected running image has empty configured user. |
| MEDIUM | Admin actions lack real per-admin identity/roles; configured actor attribution can default to zero | `security.py:5–10`, `config.py:15`, `api.py` action handlers. Shared token grants uniform access. |
| MEDIUM | Bot matching/request/block/privacy controls are inconsistent | `criteria_match()`, `try_match()`, request callback around 1583; discovery queries ignore blocks and requests do not consistently enforce them. |
| MEDIUM | Redis lock release lacks ownership token | `redis_store.py:21–23`. |
| MEDIUM | Bot coin checks/debits are separate, allowing concurrent overspend; admin add path can accept negative amounts | `bot.py:add_coins()` 602 and relevant handlers. |
| MEDIUM | No API rate limits, typed settings allowlist, readiness checks or broad audit coverage | `security.py`, `api.py`, `health()`; compensating gateway controls unknown. |
| MEDIUM | Data minimization/retention policy absent for profile/GPS/photo/payment/audit records | Bot/API schemas; no retention job or user deletion propagation. |
| LOW | Public docs expose endpoint schema | FastAPI defaults. Documentation does not expose credentials themselves; deployment policy may choose to restrict it. |

No hardcoded live token was found in tracked source. Configuration contains a development database URL with `CHANGE_ME`, not a live credential. Secret values were withheld. The actual API token/payment secret meet the README’s stated length threshold; database and Redis password values are shorter than 32 characters, although the code does not require them to be 32. Length alone does not establish entropy.

## Critical Bugs and Architecture Risks

1. Two independent user stores mean API moderation/settings/payments do not drive the bot; bot registrations do not appear in API user lists.
2. Bot search/pairing uses Python dictionaries/lists and has no multi-process coordination or restart recovery.
3. The API’s broadcast queue has no consumer; job creation can succeed without enqueue or delivery.
4. Payment state is not bound to validated provider orders or idempotent fulfillment. Conflicting replay was reproduced against isolated memory only.
5. Old photo-review decisions can affect the current user photo status. An isolated in-memory call sequence reproduced this stale-review behavior.
6. No migrations exist; production startup’s `create_all` only creates missing tables and cannot evolve schemas.
7. No frontend, background worker, bot container, automated CI or reproducible test dependency set exists.

## Verification and Limits

- `docker compose config --quiet`: passed; no deployment mutation.
- `docker compose ps -a`: API/Postgres/Redis running; Postgres and Redis healthy at inspection time.
- Existing named volumes confirmed: `chatjoo_postgres_data`, `chatjoo_redis_data`.
- Python AST parsing passed for all 10 Python files.
- Both existing test functions passed when invoked directly with `DATABASE_URL` overridden to in-memory SQLite and API database/Redis access patched to raise. pytest itself is not installed in the workspace, and no dependencies were installed. This is not a full `pytest` run.
- Isolated in-memory probes reproduced payment identity collision, fabricated consent record acceptance and stale photo decision. No configured database, Redis service, Telegram API, or production data was used in these probes.
- No bot start, service endpoint test, payment provider test, migration, volume mutation, or frontend/runtime test was performed.
