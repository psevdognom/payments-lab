import json
import logging
import os
import sys
from contextvars import ContextVar
from datetime import datetime, timezone
from logging.config import dictConfig
from pathlib import Path
from traceback import extract_tb

import sentry_sdk
from sentry_sdk.integrations.logging import LoggingIntegration

from infrastructure.messages import InfrastructureErrors, LogText

request_id = ContextVar("request_id", default=None)
LEVELS = {
    name: getattr(logging, name)
    for name in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
}
FIELDS = (
    "provider",
    "provider_reference",
    "provider_status",
    "request_id",
    "payment_id",
    "topup_id",
    "job_id",
    "event_id",
    "entry_id",
    "trace_id",
    "state",
    "from_state",
    "to_state",
    "outcome",
    "reason",
    "action",
    "generation",
    "job_kind",
    "queue",
    "attempt",
    "delay_seconds",
    "status_code",
    "duration_ms",
    "http_method",
    "route",
    "error_type",
)


def level_from_env(name):
    value = os.getenv(name, "INFO").strip().upper()
    if value not in LEVELS:
        raise ValueError(
            InfrastructureErrors.INVALID_LOG_LEVEL.format(
                name=name, levels=", ".join(LEVELS)
            )
        )
    return LEVELS[value]


def service_name(default="web"):
    return os.getenv("APP_SERVICE", default)


def log_event(logger, level, event, message, *, exc_info=False, **fields):
    if not logger.isEnabledFor(level):
        return
    span = sentry_sdk.get_current_scope().span
    context = {
        "request_id": request_id.get(),
        "trace_id": span.trace_id if span is not None else None,
    }
    if exc_info and (error := sys.exc_info()[0]) is not None:
        context["error_type"] = error.__name__
    extra = {
        key: value
        for key, value in (context | fields).items()
        if key in FIELDS and value is not None
    }
    logger.log(
        level, message, exc_info=exc_info, extra={"event": event, **extra}, stacklevel=2
    )


class JsonFormatter(logging.Formatter):
    def __init__(self, service):
        super().__init__()
        self.service = service

    def format(self, record):
        event = getattr(record, "event", None)
        fields = {
            name: getattr(record, name)
            for name in FIELDS
            if getattr(record, name, None) is not None
        }
        if record.exc_info and record.exc_info[0]:
            fields["error_type"] = record.exc_info[0].__name__
            fields["stack"] = [
                {
                    "file": Path(frame.filename).name,
                    "line": frame.lineno,
                    "function": frame.name,
                }
                for frame in extract_tb(record.exc_info[2])
            ]
        return json.dumps(
            {
                "@timestamp": datetime.fromtimestamp(
                    record.created, timezone.utc
                ).isoformat(timespec="milliseconds"),
                "service": {"name": self.service},
                "log": {"level": record.levelname.lower(), "logger": record.name},
                "event": {"action": event or "runtime_log"},
                "message": (
                    record.getMessage()
                    if event
                    else LogText.RUNTIME.format(
                        logger=record.name, level=record.levelname
                    )
                ),
                **fields,
            },
            ensure_ascii=False,
        )


def logging_config(service):
    console_level = level_from_env("LOG_LEVEL")
    app_level = (
        min(console_level, level_from_env("SENTRY_LOG_LEVEL"))
        if os.getenv("SENTRY_DSN")
        else console_level
    )
    app_logger = {"handlers": [], "level": app_level, "propagate": True}
    quiet_logger = {"handlers": ["discard"], "propagate": False}
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {"json": {"()": JsonFormatter, "service": service}},
        "handlers": {
            "stdout": {
                "class": "logging.StreamHandler",
                "level": console_level,
                "formatter": "json",
                "stream": "ext://sys.stdout",
            },
            "discard": {"class": "logging.NullHandler"},
        },
        "root": {"handlers": ["stdout"], "level": max(console_level, logging.WARNING)},
        "loggers": {
            name: app_logger
            for name in ("payments", "infrastructure", "mock_psp", "config")
        }
        | {
            "django": {"handlers": [], "level": logging.WARNING, "propagate": True},
            "django.server": quiet_logger,
            "django.request": quiet_logger,
            "django.db.backends": quiet_logger,
            "celery.app.trace": quiet_logger,
        },
    }


def configure_logging(service):
    dictConfig(logging_config(service))


def _scrub_event(event, _hint):
    for key in ("request", "user", "extra", "breadcrumbs", "server_name"):
        event.pop(key, None)
    for exception in event.get("exception", {}).get("values", []):
        exception["value"] = exception.get("type", "Exception")
        for frame in exception.get("stacktrace", {}).get("frames", []):
            for key in ("vars", "pre_context", "context_line", "post_context"):
                frame.pop(key, None)
    for span in event.get("spans", []):
        span.pop("description", None)
        span.pop("data", None)
    if event.get("transaction_info", {}).get("source") in ("url", "unknown"):
        event["transaction"] = LogText.HTTP_REQUEST
    return event


def init_sentry(service, *, django=False, **options):
    dsn = options.pop("dsn", None) or os.getenv("SENTRY_DSN")
    if not dsn:
        return

    def before_send_log(entry, _hint):
        attributes = entry["attributes"]
        logger = attributes.get("logger.name", "").split(".", 1)[0]
        if not attributes.get("event") or logger not in {
            "payments",
            "infrastructure",
            "config",
            "mock_psp",
        }:
            return None
        entry["attributes"] = {
            key: attributes[key]
            for key in (*FIELDS, "event", "logger.name")
            if key in attributes
        }
        entry["attributes"]["service.name"] = service
        return entry

    integrations = [
        LoggingIntegration(
            level=None,
            event_level=None,
            sentry_logs_level=level_from_env("SENTRY_LOG_LEVEL"),
        )
    ]
    if django:
        from sentry_sdk.integrations.celery import CeleryIntegration
        from sentry_sdk.integrations.django import DjangoIntegration

        integrations.extend((DjangoIntegration(), CeleryIntegration()))

    return sentry_sdk.init(
        dsn=dsn,
        environment="payments-lab",
        enable_logs=True,
        integrations=integrations,
        auto_enabling_integrations=False,
        before_send_log=before_send_log,
        before_send=_scrub_event,
        before_send_transaction=_scrub_event,
        traces_sample_rate=0.1,
        send_default_pii=False,
        include_local_variables=False,
        **options,
    )
