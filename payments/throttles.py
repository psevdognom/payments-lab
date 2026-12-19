import logging
from http import HTTPStatus

from redis.exceptions import RedisError
from rest_framework.exceptions import APIException
from rest_framework.throttling import BaseThrottle

from infrastructure.messages import Events
from infrastructure.observability import log_event
from infrastructure.rate_limit import RateLimitService

from .errors import Errors
from .models import Role
from .permissions import is_lab_admin
from .statuses import LimitResult

log = logging.getLogger(__name__)


class RateLimiterUnavailable(APIException):
    status_code = HTTPStatus.SERVICE_UNAVAILABLE
    default_detail = Errors.RATE_LIMITER_UNAVAILABLE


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
            request.limit_trace = {"result": LimitResult.UNAVAILABLE}
            log_event(
                log,
                logging.WARNING,
                *Events.RATE_LIMITER_UNAVAILABLE,
                error_type=type(exc).__name__,
            )
            raise RateLimiterUnavailable() from exc

        request.limit_trace = {
            "result": (
                LimitResult.ALLOWED if self.result.allowed else LimitResult.LIMITED
            ),
            "remaining": self.result.remaining,
            "limit": self.result.limit,
            "retry_after": self.result.retry_after,
        }
        if not self.result.allowed:
            log_event(
                log,
                logging.WARNING,
                *Events.RATE_LIMIT_EXCEEDED,
                delay_seconds=self.result.retry_after,
            )
        return self.result.allowed

    def wait(self):
        return self.result.retry_after
