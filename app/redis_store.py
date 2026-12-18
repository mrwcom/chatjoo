import json, time
from .config import settings

class RuntimeStore:
    """Redis contains ephemeral runtime data only; PostgreSQL remains authoritative."""
    def __init__(self, client): self.client = client
    @classmethod
    def from_url(cls):
        from redis.asyncio import Redis
        return cls(Redis.from_url(settings.redis_url, decode_responses=True))
    async def close(self): await self.client.aclose()
    async def enqueue_search(self, user_id: int, criteria: dict):
        await self.client.hset("search:waiting", str(user_id), json.dumps(criteria, ensure_ascii=False))
        await self.client.zadd("search:queue", {str(user_id): time.time()})
    async def dequeue_search(self, user_id: int):
        await self.client.zrem("search:queue", str(user_id)); await self.client.hdel("search:waiting", str(user_id))
    async def set_active_chat(self, user_id: int, partner_id: int):
        pipe = self.client.pipeline(transaction=True)
        pipe.set(f"chat:partner:{user_id}", partner_id); pipe.set(f"chat:partner:{partner_id}", user_id)
        await pipe.execute()
    async def acquire_lock(self, key: str, ttl: int = 60) -> bool:
        return bool(await self.client.set(f"lock:{key}", "1", nx=True, ex=ttl))
    async def release_lock(self, key: str): await self.client.delete(f"lock:{key}")
    async def enqueue_broadcast(self, job_id: int): await self.client.lpush("broadcast:jobs", str(job_id))
