import io
import json
import logging
import os
from unittest.mock import patch

import sentry_sdk
from django.test import SimpleTestCase
from sentry_sdk.transport import Transport

from infrastructure.observability import (
    JsonFormatter,
    init_sentry,
    log_event,
    logging_config,
)

SENSITIVE_VALUE = "fake-secret"


class MemoryTransport(Transport):
    def __init__(self):
        super().__init__()
        self.envelopes = []

    def capture_envelope(self, envelope):
        self.envelopes.append(envelope)


class ObservabilityTests(SimpleTestCase):
    def test_sentry_and_stdout_thresholds_and_sensitive_fields(self):
        dsn = "https://public@example.invalid/1"
        transport = MemoryTransport()
        stream = io.StringIO()
        logger = logging.getLogger("payments.observability_test")
        handler = logging.StreamHandler(stream)
        handler.setFormatter(JsonFormatter("audit"))
        with patch.dict(
            os.environ, SENTRY_DSN=dsn, SENTRY_LOG_LEVEL="DEBUG", LOG_LEVEL="WARNING"
        ):
            settings = logging_config("audit")
            handler.setLevel(settings["handlers"]["stdout"]["level"])
            previous_client = sentry_sdk.get_client()
            previous_level, previous_propagate = logger.level, logger.propagate
            logger.setLevel(settings["loggers"]["payments"]["level"])
            logger.propagate = False
            logger.addHandler(handler)
            init_sentry("audit", transport=transport)
            try:
                log_event(
                    logger,
                    logging.DEBUG,
                    "job_skipped",
                    "Duplicate job",
                    job_id=2,
                    token=SENSITIVE_VALUE,
                )
                try:
                    raise RuntimeError(SENSITIVE_VALUE)
                except RuntimeError as error:
                    log_event(
                        logger,
                        logging.ERROR,
                        "job_failed",
                        "Job failed",
                        exc_info=True,
                        job_id=2,
                    )
                    sentry_sdk.capture_exception(error)
                logger.warning(SENSITIVE_VALUE)
                sentry_sdk.flush(timeout=5)
            finally:
                sentry_sdk.get_client().close()
                sentry_sdk.get_global_scope().set_client(previous_client)
                logger.removeHandler(handler)
                logger.setLevel(previous_level)
                logger.propagate = previous_propagate

        console = [json.loads(line) for line in stream.getvalue().splitlines()]
        self.assertEqual(
            [entry["event"]["action"] for entry in console],
            ["job_failed", "runtime_log"],
        )
        self.assertEqual(console[0]["log"]["level"], "error")
        self.assertEqual(console[0]["service"]["name"], "audit")
        self.assertEqual(console[0]["error_type"], "RuntimeError")
        self.assertNotIn(SENSITIVE_VALUE, stream.getvalue())

        items = [item for envelope in transport.envelopes for item in envelope.items]
        sent_logs = [
            row
            for item in items
            if item.type == "log"
            for row in json.loads(item.get_bytes())["items"]
        ]
        self.assertCountEqual(
            [entry["level"] for entry in sent_logs], ["debug", "error"]
        )
        self.assertTrue(
            all(
                entry["attributes"]["service.name"]["value"] == "audit"
                for entry in sent_logs
            )
        )
        self.assertEqual(sum(item.type == "event" for item in items), 1)
        self.assertNotIn(
            SENSITIVE_VALUE.encode(), b"".join(item.get_bytes() for item in items)
        )

    def test_http_request_log_uses_route_and_ignores_query_and_headers(self):
        with self.assertLogs("config.middleware", level="DEBUG") as logs:
            response = self.client.get(
                f"/health/?token={SENSITIVE_VALUE}", HTTP_AUTHORIZATION=SENSITIVE_VALUE
            )
        self.assertEqual(response.status_code, 200)
        record = logs.records[0]
        self.assertEqual(record.route, "/health/")
        self.assertEqual(record.request_id, response["X-Request-ID"])
        self.assertNotIn(SENSITIVE_VALUE, JsonFormatter("web").format(record))
