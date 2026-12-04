from redis.exceptions import RedisError
from rest_framework.exceptions import APIException
from rest_framework.throttling import BaseThrottle

from infrastructure.rate_limit import RateLimitService

from .models import Role
from .permissions import is_lab_admin


class RateLimiterUnavailable(APIException):
    status_code = 503
    default_detail = "Rate limiter unavailable"


class MerchantThrottle(BaseThrottle):
    rate_limiter = RateLimitService()

    def allow_request(self, request, view):
        if request.method != "GET" or is_lab_admin(request.user):
            return True

        profile = getattr(request.user, "profile", None)
        if profile is None or profile.role != Role.MERCHANT:
            return True

        try:
            self.result = self.rate_limiter.check(
                key=f"rate:merchant:{profile.pk}:payments",
                limit=100,
                window=60,
            )
        except RedisError as exc:
            raise RateLimiterUnavailable() from exc

        return self.result.allowed

    def wait(self):
        return self.result.retry_after
