import logging
from time import monotonic
from uuid import uuid4

from django.core.signals import got_request_exception
from django.dispatch import receiver

from infrastructure.observability import log_event, request_id

log = logging.getLogger(__name__)
HTTP_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "TRACE", "CONNECT"}


@receiver(got_request_exception)
def log_http_exception(sender, request, **kwargs):
    match = request.resolver_match
    log_event(log, logging.ERROR, "http_request_failed", "HTTP request raised an exception", exc_info=True,
              route=f"/{match.route}" if match else "unmatched")


def log_requests(get_response):
    def middleware(request):
        identifier = uuid4().hex
        token = request_id.set(identifier)
        started = monotonic()
        try:
            response = get_response(request)
            response["X-Request-ID"] = identifier
            match = request.resolver_match
            route = f"/{match.route}" if match else "unmatched"
            status = response.status_code
            level = logging.INFO
            if status >= 500:
                level = logging.WARNING if status == 503 else logging.ERROR
            elif status in (401, 403, 409, 429):
                level = logging.WARNING
            elif request.method == "GET" or route == "/health/":
                level = logging.DEBUG
            log_event(log, level, "http_request", "HTTP request completed", route=route, status_code=status,
                      http_method=request.method if request.method in HTTP_METHODS else "OTHER",
                      duration_ms=round((monotonic() - started) * 1000),
                      **{name: str(match.kwargs[name]) for name in ("payment_id", "topup_id")
                         if match and name in match.kwargs})
            return response
        finally:
            request_id.reset(token)

    return middleware
