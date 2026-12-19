import logging
from http import HTTPStatus
from time import monotonic
from uuid import uuid4

from django.core.signals import got_request_exception
from django.dispatch import receiver

from infrastructure.messages import Events
from infrastructure.observability import log_event, request_id

log = logging.getLogger(__name__)
HTTP_METHODS = {
    "GET",
    "POST",
    "PUT",
    "PATCH",
    "DELETE",
    "HEAD",
    "OPTIONS",
    "TRACE",
    "CONNECT",
}
WARNING_STATUSES = {
    HTTPStatus.UNAUTHORIZED,
    HTTPStatus.FORBIDDEN,
    HTTPStatus.CONFLICT,
    HTTPStatus.TOO_MANY_REQUESTS,
}


@receiver(got_request_exception)
def log_http_exception(sender, request, **kwargs):
    match = request.resolver_match
    log_event(
        log,
        logging.ERROR,
        *Events.HTTP_REQUEST_FAILED,
        exc_info=True,
        route=f"/{match.route}" if match else "unmatched",
    )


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
            if status >= HTTPStatus.INTERNAL_SERVER_ERROR:
                level = (
                    logging.WARNING
                    if status == HTTPStatus.SERVICE_UNAVAILABLE
                    else logging.ERROR
                )
            elif status in WARNING_STATUSES:
                level = logging.WARNING
            elif request.method == "GET" or route == "/health/":
                level = logging.DEBUG
            log_event(
                log,
                level,
                *Events.HTTP_REQUEST,
                route=route,
                status_code=status,
                http_method=(
                    request.method if request.method in HTTP_METHODS else "OTHER"
                ),
                duration_ms=round((monotonic() - started) * 1000),
                **{
                    name: str(match.kwargs[name])
                    for name in ("payment_id", "topup_id")
                    if match and name in match.kwargs
                },
            )
            return response
        finally:
            request_id.reset(token)

    return middleware
