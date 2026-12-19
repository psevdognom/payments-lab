from dataclasses import dataclass
from random import randint

from infrastructure.messages import InfrastructureErrors
from infrastructure.redis import redis_client


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    limit: int
    remaining: int
    retry_after: int


class RateLimitService:

    SCRIPT = """
    local count = redis.call("INCR", KEYS[1])

    if count == 1 then
        redis.call("EXPIRE", KEYS[1], ARGV[1])
    end

    local ttl = redis.call("TTL", KEYS[1])

    return {count, ttl}
    """

    def __init__(self, client=redis_client):
        self.script = client.register_script(self.SCRIPT)

    def check(self, key, limit=100, window=60):
        if limit <= 0 or window <= 0:
            raise ValueError(InfrastructureErrors.INVALID_RATE_LIMIT)

        expiry = window + randint(0, window // 10)
        count, ttl = self.script(
            keys=[key],
            args=[expiry],
        )

        return RateLimitResult(
            allowed=count <= limit,
            limit=limit,
            remaining=max(0, limit - count),
            retry_after=max(1, ttl) if count > limit else 0,
        )
