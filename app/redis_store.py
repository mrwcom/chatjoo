"""Redis helpers for disposable runtime coordination; SQLite remains authoritative."""

import json
import time
import uuid

from .config import settings

PREFIX = "chatjoo:"
SEARCH_TTL = 120
PRESENCE_TTL = 90
CHAT_TTL = 7200
BROADCAST_HINT_TTL = 604800
SEARCH_TYPES = ("random", "girl", "boy", "sameage", "nearby")

_ENQUEUE_SEARCH = """
if redis.call('EXISTS', KEYS[1]) == 1 then return 0 end
if redis.call('EXISTS', KEYS[2]) == 1 then return 0 end
redis.call('SET', KEYS[2], ARGV[1], 'EX', ARGV[2])
redis.call('ZADD', KEYS[3], ARGV[3], ARGV[4])
redis.call('ZADD', KEYS[4], ARGV[3], ARGV[4])
return 1
"""

_PAIR_USERS = """
if ARGV[5] == ARGV[6] then return 0 end
if redis.call('EXISTS', KEYS[1]) == 1 or redis.call('EXISTS', KEYS[2]) == 1 then return 0 end
if ARGV[3] == '1' and (redis.call('EXISTS', KEYS[3]) == 0 or redis.call('EXISTS', KEYS[4]) == 0) then return 0 end
redis.call('SET', KEYS[1], ARGV[1], 'EX', ARGV[4])
redis.call('SET', KEYS[2], ARGV[1], 'EX', ARGV[4])
redis.call('SET', KEYS[5], ARGV[2], 'EX', ARGV[4])
for i=3,4 do
  local raw = redis.call('GET', KEYS[i])
  if raw then
    local criteria = cjson.decode(raw)
    local uid = (i == 3) and ARGV[5] or ARGV[6]
    redis.call('DEL', KEYS[i])
    redis.call('ZREM', KEYS[6], uid)
    redis.call('ZREM', 'chatjoo:queue:' .. criteria['kind'], uid)
  end
end
return 1
"""

_END_CHAT = """
local removed = 0
for i=1,2 do
    if redis.call('GET', KEYS[i]) == ARGV[1] then
        removed = removed + redis.call('DEL', KEYS[i])
    end
end
removed = removed + redis.call('DEL', KEYS[3])
return removed
"""

_CANCEL_SEARCH = """
local removed = redis.call('DEL', KEYS[1])
for i=2,#KEYS do redis.call('ZREM', KEYS[i], ARGV[1]) end
return removed
"""

_REFRESH_SESSION = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] or redis.call('GET', KEYS[2]) ~= ARGV[1] then return 0 end
if redis.call('EXISTS', KEYS[3]) == 0 then return 0 end
redis.call('EXPIRE', KEYS[1], ARGV[2])
redis.call('EXPIRE', KEYS[2], ARGV[2])
redis.call('EXPIRE', KEYS[3], ARGV[2])
return 1
"""

_RELEASE_LOCK = """
if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) end
return 0
"""

_RATE_LIMIT = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end
return count
"""


class RuntimeStore:
    def __init__(self, client):
        self.client = client

    @classmethod
    def from_url(cls):
        from redis.asyncio import Redis

        return cls(Redis.from_url(settings.redis_url, decode_responses=True, socket_timeout=2, socket_connect_timeout=2))

    async def ping(self):
        return await self.client.ping()

    async def close(self):
        await self.client.aclose()

    async def clear_active_chats(self):
        """Clear abandoned volatile chats when the single polling bot restarts."""
        keys = []
        async for key in self.client.scan_iter(match=f"{PREFIX}pair:*"):
            session_id = await self.client.get(key)
            keys.append(key)
            if session_id:
                keys.append(f"{PREFIX}session:{session_id}")
        return await self.client.delete(*set(keys)) if keys else 0

    async def clear_searches(self):
        keys = []
        async for key in self.client.scan_iter(match=f"{PREFIX}search:*"):
            keys.append(key)
        keys.extend([f"{PREFIX}queue:all", *(f"{PREFIX}queue:{kind}" for kind in SEARCH_TYPES)])
        return await self.client.delete(*keys) if keys else 0

    async def remove_stale_searches(self, is_eligible, preserve_user_id: int | None = None):
        """Prune expired, malformed, inactive or no-longer-eligible queue entries."""
        now = time.time()
        removed = 0
        for queue in (f"{PREFIX}queue:all", *(f"{PREFIX}queue:{kind}" for kind in SEARCH_TYPES)):
            await self.client.zremrangebyscore(queue, "-inf", now - SEARCH_TTL)
        for candidate_id in await self.client.zrange(f"{PREFIX}queue:all", 0, -1):
            if preserve_user_id is not None and int(candidate_id) == preserve_user_id:
                continue
            raw = await self.client.get(f"{PREFIX}search:{candidate_id}")
            valid = False
            if raw:
                try:
                    criteria = json.loads(raw)
                    valid = criteria.get("kind") in SEARCH_TYPES and await is_eligible(int(candidate_id), criteria)
                except (ValueError, TypeError, json.JSONDecodeError):
                    valid = False
            if not valid:
                await self.cancel_search(int(candidate_id))
                removed += 1
        return removed

    async def touch_presence(self, user_id: int, ttl: int = PRESENCE_TTL):
        return await self.client.set(f"{PREFIX}presence:{user_id}", "1", ex=ttl)

    async def is_online(self, user_id: int) -> bool:
        return bool(await self.client.exists(f"{PREFIX}presence:{user_id}"))

    async def enqueue_search(self, user_id: int, criteria: dict, ttl: int = SEARCH_TTL) -> bool:
        kind = criteria.get("kind", "random")
        if kind not in SEARCH_TYPES:
            raise ValueError("Unsupported search type")
        now = time.time()
        result = await self.client.eval(
            _ENQUEUE_SEARCH, 4,
            f"{PREFIX}pair:{user_id}", f"{PREFIX}search:{user_id}",
            f"{PREFIX}queue:all", f"{PREFIX}queue:{kind}",
            json.dumps({**criteria, "kind": kind}, ensure_ascii=False), ttl, now, user_id,
        )
        await self.client.zremrangebyscore(f"{PREFIX}queue:all", "-inf", now - ttl)
        return bool(result)

    async def search_candidates(self, user_id: int, limit: int = 100) -> list[tuple[int, dict]]:
        queue = f"{PREFIX}queue:all"
        now = time.time()
        await self.client.zremrangebyscore(queue, "-inf", now - SEARCH_TTL)
        for kind in SEARCH_TYPES:
            await self.client.zremrangebyscore(f"{PREFIX}queue:{kind}", "-inf", now - SEARCH_TTL)
        entries = await self.client.zrange(queue, 0, max(0, limit - 1))
        candidates = []
        for entry in entries:
            candidate_id = int(entry)
            if candidate_id == user_id:
                continue
            raw = await self.client.get(f"{PREFIX}search:{candidate_id}")
            if raw:
                candidates.append((candidate_id, json.loads(raw)))
            else:
                await self.client.zrem(queue, entry)
        return candidates

    async def cancel_search(self, user_id: int) -> bool:
        keys = [f"{PREFIX}search:{user_id}", f"{PREFIX}queue:all"] + [f"{PREFIX}queue:{kind}" for kind in SEARCH_TYPES]
        return bool(await self.client.eval(_CANCEL_SEARCH, len(keys), *keys, user_id))

    async def pair_searches(self, user_id: int, partner_id: int, ttl: int = CHAT_TTL) -> str | None:
        if user_id == partner_id:
            return None
        session_id = str(uuid.uuid4())
        users = json.dumps(sorted((int(user_id), int(partner_id))))
        result = await self.client.eval(
            _PAIR_USERS, 6,
            f"{PREFIX}pair:{user_id}", f"{PREFIX}pair:{partner_id}",
            f"{PREFIX}search:{user_id}", f"{PREFIX}search:{partner_id}",
            f"{PREFIX}session:{session_id}", f"{PREFIX}queue:all",
            session_id, users, "1", ttl, user_id, partner_id,
        )
        return session_id if result else None

    async def set_active_chat(self, user_id: int, partner_id: int, ttl: int = CHAT_TTL) -> str | None:
        if user_id == partner_id:
            return None
        session_id = str(uuid.uuid4())
        users = json.dumps(sorted((int(user_id), int(partner_id))))
        result = await self.client.eval(
            _PAIR_USERS, 6,
            f"{PREFIX}pair:{user_id}", f"{PREFIX}pair:{partner_id}",
            f"{PREFIX}search:{user_id}", f"{PREFIX}search:{partner_id}",
            f"{PREFIX}session:{session_id}", f"{PREFIX}queue:all",
            session_id, users, "0", ttl, user_id, partner_id,
        )
        return session_id if result else None

    async def active_session(self, user_id: int, partner_id: int) -> str | None:
        session_id = await self.client.get(f"{PREFIX}pair:{user_id}")
        if not session_id or await self.client.get(f"{PREFIX}pair:{partner_id}") != session_id:
            return None
        refreshed = await self.client.eval(
            _REFRESH_SESSION, 3,
            f"{PREFIX}pair:{user_id}", f"{PREFIX}pair:{partner_id}",
            f"{PREFIX}session:{session_id}", session_id, CHAT_TTL,
        )
        if not refreshed:
            return None
        return session_id

    async def session_participants(self, user_id: int) -> tuple[str, list[int]] | None:
        session_id = await self.client.get(f"{PREFIX}pair:{user_id}")
        if not session_id:
            return None
        raw = await self.client.get(f"{PREFIX}session:{session_id}")
        if not raw:
            return session_id, [int(user_id)]
        try:
            participants = [int(value) for value in json.loads(raw)]
        except (ValueError, TypeError, json.JSONDecodeError):
            return session_id, [int(user_id)]
        return session_id, participants

    async def end_chat(self, user_id: int, partner_id: int, session_id: str | None = None) -> bool:
        session_id = session_id or await self.active_session(user_id, partner_id)
        if not session_id:
            return False
        result = await self.client.eval(
            _END_CHAT, 3,
            f"{PREFIX}pair:{user_id}", f"{PREFIX}pair:{partner_id}", f"{PREFIX}session:{session_id}", session_id,
        )
        return bool(result)

    async def acquire_lock(self, resource: str, ttl: int = 30) -> str | None:
        token = uuid.uuid4().hex
        acquired = await self.client.set(f"{PREFIX}lock:{resource}", token, nx=True, ex=ttl)
        return token if acquired else None

    async def release_lock(self, resource: str, token: str) -> bool:
        return bool(await self.client.eval(_RELEASE_LOCK, 1, f"{PREFIX}lock:{resource}", token))

    async def cache_get(self, key: str):
        return await self.client.get(f"{PREFIX}cache:{key}")

    async def cache_set(self, key: str, value: str, ttl: int = 60):
        if ttl <= 0:
            raise ValueError("Cache TTL must be positive")
        return await self.client.set(f"{PREFIX}cache:{key}", value, ex=ttl)

    async def cache_invalidate(self, key: str):
        return bool(await self.client.delete(f"{PREFIX}cache:{key}"))

    async def allow_rate(self, user_id: int | str, action: str, limit: int, window: int) -> bool:
        if limit < 1 or window < 1:
            raise ValueError("Rate limit and window must be positive")
        key = f"{PREFIX}ratelimit:{action}:{user_id}"
        return int(await self.client.eval(_RATE_LIMIT, 1, key, window)) <= limit

    async def enqueue_broadcast(self, job_id: int):
        # The job row in SQLite is authoritative; this list is only a wake-up hint.
        queue = f"{PREFIX}queue:broadcast:jobs"
        pipe = self.client.pipeline(transaction=True)
        pipe.lpush(queue, str(job_id))
        pipe.expire(queue, BROADCAST_HINT_TTL)
        return await pipe.execute()
