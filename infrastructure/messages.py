"""Shared infrastructure errors and structured log messages."""

from typing import NamedTuple


class InfrastructureErrors:
    INVALID_LOG_LEVEL = "{name} must be one of {levels}"
    INVALID_RATE_LIMIT = "Invalid rate limit settings"


class LogText:
    RUNTIME = "{logger} reported {level}"
    HTTP_REQUEST = "HTTP request"
    PSP_FLOW_UNAVAILABLE = "PSP flow observation unavailable"
    RABBIT_CONNECTING = "Connecting to RabbitMQ..."
    RABBIT_CONNECTED = "Connected to RabbitMQ:"


class LogEvent(NamedTuple):
    action: str
    message: str


class Events:
    AUDIT_EXPORTED = LogEvent("audit_exported", "Payment history exported to MongoDB")
    HTTP_REQUEST = LogEvent("http_request", "HTTP request completed")
    HTTP_REQUEST_FAILED = LogEvent(
        "http_request_failed", "HTTP request raised an exception"
    )
    INVALID_PAYMENT_TRANSITION = LogEvent(
        "invalid_payment_transition", "Invalid payment transition"
    )
    JOB_ALREADY_DONE = LogEvent("job_already_done", "Duplicate outbox delivery ignored")
    JOB_FAILED = LogEvent("job_failed", "Outbox job failed")
    OUTBOX_PUBLISH_CONFIRMED = LogEvent(
        "outbox_publish_confirmed", "RabbitMQ confirmed outbox publication"
    )
    OUTBOX_PUBLISH_FAILED = LogEvent(
        "outbox_publish_failed", "Outbox publication will be retried"
    )
    PAYMENT_IDEMPOTENCY_CONFLICT = LogEvent(
        "payment_idempotency_conflict", "Payment idempotency conflict"
    )
    PAYMENT_INSUFFICIENT_FUNDS = LogEvent(
        "payment_insufficient_funds", "Payment rejected for insufficient funds"
    )
    PAYMENT_JOB_SKIPPED = LogEvent(
        "payment_job_skipped", "Payment job not eligible for execution"
    )
    PAYMENT_RECONCILE_REQUESTED = LogEvent(
        "payment_reconcile_requested", "Payment reconciliation requested"
    )
    PAYMENT_REPLAYED = LogEvent("payment_replayed", "Payment request replayed")
    PAYMENT_RESPONSE_UNEXPECTED = LogEvent(
        "psp_unexpected_response", "Unexpected payment response from PSP"
    )
    PAYMENT_RESULT_STALE = LogEvent("payment_result_stale", "Stale PSP result ignored")
    PAYMENT_TRANSITION = LogEvent("payment_transition", "Payment state committed")
    PSP_CLIENT_DISCONNECTED = LogEvent(
        "psp_client_disconnected", "Mock PSP client disconnected"
    )
    PSP_HANDLER_FAILED = LogEvent("psp_handler_failed", "Mock PSP HTTP handler failed")
    PSP_HTTP_REJECTED = LogEvent(
        "psp_http_rejected", "Mock PSP rejected malformed HTTP"
    )
    PSP_HTTP_RESPONSE = LogEvent("psp_http_response", "Provider response")
    PSP_PAYMENT_TIMEOUT = LogEvent(
        "psp_response_delayed", "Mock PSP simulates a payment timeout"
    )
    PSP_REQUEST = LogEvent("psp_request", "PSP request completed")
    PSP_STARTED = LogEvent("psp_started", "Mock PSP listening")
    PSP_STOPPED_UNEXPECTEDLY = LogEvent(
        "psp_stopped_unexpectedly", "Mock PSP stopped unexpectedly"
    )
    PSP_TOPUP_TIMEOUT = LogEvent(
        "psp_response_delayed", "Mock PSP simulates a top-up timeout"
    )
    RABBITMQ_CLOSED = LogEvent("rabbitmq_closed", "RabbitMQ connection closed")
    RABBITMQ_CONNECTED = LogEvent("rabbitmq_connected", "RabbitMQ connected")
    RABBITMQ_CONNECTION_FAILED = LogEvent(
        "rabbitmq_connection_failed", "RabbitMQ connection failed"
    )
    RABBITMQ_RECONNECTED = LogEvent("rabbitmq_reconnected", "RabbitMQ reconnected")
    RATE_LIMITER_UNAVAILABLE = LogEvent(
        "rate_limiter_unavailable", "Redis rate limiter failed"
    )
    RATE_LIMIT_EXCEEDED = LogEvent(
        "rate_limit_exceeded", "Merchant payment list rate limit exceeded"
    )
    REDIS_READ_FAILED = LogEvent("redis_unavailable", "Redis panel cache read failed")
    REDIS_WRITE_FAILED = LogEvent("redis_unavailable", "Redis panel cache write failed")
    RELAY_ITERATION_FAILED = LogEvent(
        "relay_iteration_failed", "Outbox relay iteration failed"
    )
    RELAY_STARTED = LogEvent("relay_started", "Outbox relay started")
    RELAY_STOPPED = LogEvent("relay_stopped", "Outbox relay stopped")
    TOPUP_ACCEPTED = LogEvent("topup_accepted", "Top-up queued")
    TOPUP_BALANCE_LIMIT = LogEvent(
        "topup_balance_limit", "Top-up reached the balance limit"
    )
    TOPUP_BROKER_RETRY_CONFIRMED = LogEvent(
        "topup_broker_retry_confirmed", "Top-up publication resumed"
    )
    TOPUP_BROKER_RETRY_SCHEDULED = LogEvent(
        "topup_broker_retry_scheduled", "Simulated RabbitMQ failure delayed top-up"
    )
    TOPUP_IDEMPOTENCY_CONFLICT = LogEvent(
        "topup_idempotency_conflict", "Top-up idempotency conflict"
    )
    TOPUP_JOB_SKIPPED = LogEvent(
        "topup_job_skipped", "Top-up job not eligible for execution"
    )
    TOPUP_REPLAYED = LogEvent("topup_replayed", "Top-up request replayed")
    TOPUP_RESPONSE_UNEXPECTED = LogEvent(
        "psp_unexpected_response", "Unexpected top-up response from PSP"
    )
    TOPUP_RESULT_STALE = LogEvent("topup_result_stale", "Stale top-up result ignored")
    TOPUP_TRANSITION = LogEvent("topup_transition", "Top-up step committed")
    WALLET_ACTIVITY_EXPORTED = LogEvent(
        "wallet_activity_exported", "Wallet activity exported to MongoDB"
    )
    WEBHOOK_ACCEPTED = LogEvent("webhook_accepted", "Webhook delivery committed")
    WEBHOOK_CONFLICT = LogEvent(
        "webhook_conflict", "Webhook delivery conflicted with payment state"
    )
    WEBHOOK_DELIVERED = LogEvent("webhook_delivered", "Mock PSP delivered webhook")
    WEBHOOK_DELIVERY_FAILED = LogEvent(
        "webhook_delivery_failed", "Mock PSP webhook delivery will be retried"
    )
    WEBHOOK_DUPLICATE = LogEvent("webhook_duplicate", "Webhook delivery repeated")
    WEBHOOK_LEDGER_FAILED = LogEvent(
        "webhook_ledger_failed", "Mock PSP webhook ledger failed"
    )
    WEBHOOK_SIGNATURE_REJECTED = LogEvent(
        "webhook_rejected", "Webhook signature rejected"
    )
    WEBHOOK_TIMESTAMP_REJECTED = LogEvent(
        "webhook_rejected", "Webhook timestamp rejected"
    )
    WORKER_READY = LogEvent("worker_ready", "Celery worker ready")
    WORKER_STOPPING = LogEvent("worker_stopping", "Celery worker stopping")
