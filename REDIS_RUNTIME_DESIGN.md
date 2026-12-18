# Redis Runtime Design

SQLite is authoritative. Redis loss or eviction can end searches/chats, clear presence/cache/rate-limit windows or delay broadcast wake-ups; it cannot erase users, payments, coins, reports, settings or audit records. The broadcast job itself is committed to SQLite before Redis is notified. A delivery worker/reconciler is not included in this phase.

## Namespaces and Expiration

| Key pattern | Purpose | TTL / cleanup |
|---|---|---|
| `chatjoo:presence:{user_id}` | Online activity indicator | 90 seconds, refreshed on bot messages and callbacks. |
| `chatjoo:search:{user_id}` | Serialized temporary search criteria | 120 seconds. |
| `chatjoo:queue:all` | Ordered search candidates | Expired scores pruned during candidate scans. |
| `chatjoo:queue:{search_type}` | Type-specific queue index | Expired scores pruned during candidate scans/cancel. |
| `chatjoo:pair:{user_id}` | Active session ID for a participant | 2 hours, refreshed on valid relayed activity; both sides use the same UUID. |
| `chatjoo:session:{session_id}` | Temporary pair participants | 2 hours, refreshed with both pair keys. |
| `chatjoo:lock:{resource}` | Distributed lock ownership token | Caller-selected lease; default acquisition is 30 seconds. |
| `chatjoo:cache:{key}` | Non-sensitive cache entry | Caller-selected positive TTL; invalidate after durable updates. |
| `chatjoo:ratelimit:{action}:{user_id}` | Fixed-window request counter | Window duration supplied by caller. |
| `chatjoo:queue:broadcast:jobs` | Ephemeral worker wake-up hints | 7 days; no correctness guarantee; job rows stay in SQLite. |

Search enqueue and pairing use Redis Lua scripts. Pairing verifies both users have no active pair and, for search pairing, still have search state; it assigns one shared session ID and removes both queue entries atomically. Chat teardown verifies matching ownership and clears both pair keys/session atomically; repeating end is harmless. Relay checks that both participants still point to the same active session before forwarding.

Locks return random tokens and release via atomic compare-and-delete. Rate limiting uses an atomic counter with expiration. Cache helper values are disposable and not authoritative.

## Failure Behavior

- If Redis is unavailable when the bot starts, presence and cross-process matchmaking are unavailable and the bot falls back to the pre-existing process-local matching path. That fallback is single-process only and is lost on restart.
- If Redis becomes unavailable during Redis-backed matchmaking or relay, new search attempts fail with a temporary-unavailable response and relays fail closed. SQLite user/account/payment state remains usable.
- The API remains available for SQLite operations if Redis cannot be initialized. Authenticated API rate limiting logs the Redis failure and fails open; deploy behind network controls and monitor this condition.
- Broadcast SQLite insertion succeeds even if the Redis wake-up hint fails; no worker/reconciliation implementation is included yet.
- On the single polling bot’s startup, existing temporary chat keys are cleared so users are not told that an abandoned pre-restart chat remains active. No automatic pairing restore occurs.
- Redis is private to the Compose network and has no published host port. Existing `chatjoo_redis_data` remains mounted with AOF enabled.

## Operational Limits

The bot must run as exactly one polling instance for a given Telegram token. Redis matching primitives support concurrent callers, but this phase does not implement a durable multiprocess Telegram update strategy or a dedicated worker. Unit tests use a fake client; a disposable Redis 7 check also validated the Lua scripts. Repeat that check after Redis/server dependency upgrades and before production rollout. Do not use the live Redis service for ad hoc destructive tests.
