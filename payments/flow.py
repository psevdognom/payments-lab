"""Safe, operation-scoped observations. Never use the trace to drive a payment."""

from contextvars import ContextVar

from django.db import transaction
from django.utils import timezone

from infrastructure.observability import request_id

from .flow_codes import Action, FlowOutcome, Idempotency, Node
from .messages import Labels
from .models import FlowEvent, Payment
from .statuses import JobKind, State, TopUpState

worker_context = ContextVar("flow_worker", default={})
FIELDS = frozenset("""
    affected done request_id job_id kind generation queue message_id entry_id step_id wallet_activity_id
    method route status_code duration_ms error_type delay_seconds due publish_after
    available_at duration_seconds requested_provider previous_provider
    amount currency scenario provider provider_reference provider_status asset network units merchant_account_id fault_service fault_mode broker_fault buyer_id merchant_id
    state from_state reason outcome event_id deliveries signature_valid attempt posts debits
    available_delta reserved_delta merchant_delta expires_at transfer_id confirmations required
    changed_fields scope idempotency action result remaining retry_after status error
""".split())


def worker_for(job):
    return Node.AUDIT if job.kind == JobKind.AUDIT else Node.WORKER


def safe_data(fields):
    return {
        k: v
        for k, v in fields.items()
        if k in FIELDS and v is not None and isinstance(v, (int, str, bool, float))
    }


def record(
    operation, source, target, action, outcome=FlowOutcome.OK, *, at=None, **fields
):
    """Snapshot mutable values now. A rollback drops the callback and a failed insert is isolated."""
    if isinstance(operation, dict):
        ref = {k: operation[k] for k in ("payment_id", "topup_id") if operation.get(k)}
    elif isinstance(operation, Payment):
        ref = {"payment_id": operation.pk}
    else:
        ref = {"topup_id": operation.pk}
    data = safe_data({"request_id": request_id.get(), **worker_context.get(), **fields})
    created = at or timezone.now()

    def persist():
        FlowEvent.objects.create(
            **ref,
            source=source,
            target=target,
            action=action,
            outcome=outcome,
            data=data,
            created=created,
        )

    transaction.on_commit(persist, robust=True)


def accepted(operation, created, *, submitted_at=None, **details):
    payment = isinstance(operation, Payment)
    if submitted_at:
        record(
            operation,
            Node.CLIENT,
            Node.WEB,
            Action.REQUEST,
            at=submitted_at,
            method="POST",
            route="/api/payments/" if payment else "/api/topups/",
            **details,
        )
    record(
        operation,
        Node.WEB,
        Node.POSTGRES,
        Action.UNIQUE if created else Action.REPLAYED,
        scope=Labels.PAYMENT_KEY_SCOPE if payment else Labels.TOPUP_KEY_SCOPE,
        idempotency=Idempotency.NEW if created else Idempotency.EXISTING,
    )
    if created:
        record(
            operation,
            Node.WEB,
            Node.POSTGRES,
            Action.PAYMENT_CREATED if payment else Action.TOPUP_CREATED,
            state=operation.state,
            buyer_id=operation.buyer_id,
            **details,
        )


def scheduled(job, source, *, recovery=False):
    ref = {"payment_id": job.payment_id, "topup_id": job.topup_id}
    record(
        ref,
        source,
        Node.POSTGRES,
        Action.RECOVERY if recovery else Action.SCHEDULED,
        FlowOutcome.WAIT,
        job_id=job.pk,
        entry_id=job.entry_id,
        kind=job.kind,
        generation=job.generation,
        due=job.due.isoformat(),
        publish_after=job.publish_after.isoformat(),
        queue=job.queue,
    )


def transition(operation, source, entry, previous):
    record(
        operation,
        source,
        Node.POSTGRES,
        Action.TRANSITION,
        (
            FlowOutcome.ERROR
            if entry.state in (State.DECLINED, TopUpState.EXPIRED, State.REVIEW)
            else FlowOutcome.OK
        ),
        entry_id=entry.pk,
        from_state=previous,
        state=entry.state,
        reason=entry.reason,
        generation=operation.generation,
    )
