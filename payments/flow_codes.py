"""Names stored in flow events and returned by the flow API."""

from enum import StrEnum


class Operation(StrEnum):
    PAYMENTS = "payments"
    TOPUPS = "topups"


class Node(StrEnum):
    CLIENT = "client"
    WEB = "web"
    POSTGRES = "postgres"
    WORKER = "worker"
    PSP = "psp"
    RELAY = "relay"
    RABBIT = "rabbit"
    REDIS = "redis"
    AUDIT = "audit"
    MONGO = "mongo"
    SQLITE = "sqlite"


class FlowOutcome(StrEnum):
    OK = "ok"
    ACTIVE = "active"
    ERROR = "error"
    WAIT = "wait"
    SKIP = "skip"


class Action(StrEnum):
    SERVICE_FAULT = "service_fault"
    PROVIDER_SWITCH = "provider_switch"
    REQUEST = "request"
    RESPONSE = "response"
    UNIQUE = "unique"
    REPLAYED = "replayed"
    CONFLICT = "conflict"
    PAYMENT_CREATED = "payment_created"
    TOPUP_CREATED = "topup_created"
    INVOICE_CREATED = "invoice_created"
    RESERVED = "reserved"
    RELEASED = "released"
    SETTLED = "settled"
    CREDITED = "credited"
    TRANSITION = "transition"
    STEP = "step"
    SCHEDULED = "scheduled"
    RECOVERY = "recovery"
    RELAY_READ = "relay_read"
    PUBLISHING = "publishing"
    JOB_READ = "job_read"
    JOB_UPDATED = "job_updated"
    PUBLISHED = "published"
    PUBLISH_FAILED = "publish_failed"
    BROKER_WAIT = "broker_wait"
    RECEIVED = "received"
    SKIPPED = "skipped"
    STALE = "stale"
    JOB_FINISHED = "job_finished"
    JOB_FAILED = "job_failed"
    EXPORTING = "exporting"
    EXPORTED = "exported"
    PSP_REQUEST = "psp_request"
    PSP_RESULT = "psp_result"
    LEDGER_READ = "ledger_read"
    LEDGER_WRITE = "ledger_write"
    DELAYED = "delayed"
    CALLBACK_SEND = "callback_send"
    CALLBACK_RETRY = "callback_retry"
    CALLBACK_DONE = "callback_done"
    WEBHOOK = "webhook"
    WEBHOOK_CONFLICT = "webhook_conflict"
    RECEIPT = "receipt"
    DUPLICATE = "duplicate"
    RECONCILE = "reconcile"
    WALLET = "wallet"
    HISTORY = "history"


class PendingKind(StrEnum):
    WEBHOOK = "webhook"
    PSP = "psp"
    CONFIRMATIONS = "confirmations"
    TRANSFER = "transfer"
    REVIEW = "review"


class Idempotency(StrEnum):
    NEW = "new"
    EXISTING = "existing"
    CONFLICT = "conflict"


CALLBACK_PREFIX = "callback_"
UNKNOWN_STAGE = "unknown"
