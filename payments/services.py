import logging
from datetime import timedelta
from functools import partial

from django.db import transaction
from django.utils import timezone

from infrastructure.observability import log_event

from . import balances, flow, gateway
from .errors import Errors
from .messages import PaymentText
from .models import Entry, Job, Payment, Receipt, State
from .provider_codes import Outcome
from .statuses import JobKind

log = logging.getLogger("payments.flow")
FINAL = {State.SUCCEEDED, State.DECLINED}
ALLOWED_TRANSITIONS = {
    State.PENDING: FINAL | {State.PENDING, State.PROCESSING},
    State.PROCESSING: FINAL | {State.PENDING, State.UNKNOWN, State.REVIEW},
    State.UNKNOWN: FINAL | {State.PENDING, State.UNKNOWN, State.REVIEW},
    State.REVIEW: FINAL | {State.UNKNOWN},
}
MAX_CHARGES = 4
MAX_CHECKS = 6
RECOVERY_SECONDS = 12


class Conflict(Exception):
    def __init__(self, message, operation=None):
        super().__init__(message)
        self.operation = operation


def _validate_transition(payment, state):
    if state in ALLOWED_TRANSITIONS.get(payment.state, ()):
        return
    reason = (Errors.FINAL_STATE_CONFLICT if payment.state in FINAL
              else Errors.INVALID_TRANSITION.format(previous=payment.state, state=state))
    log_event(log, logging.ERROR, "invalid_payment_transition", "Invalid payment transition",
              payment_id=str(payment.pk), generation=payment.generation, from_state=str(payment.state),
              to_state=str(state), reason=reason)
    raise Conflict(reason)


def record(payment, state, reason, *, source="worker"):
    _validate_transition(payment, state)
    previous = payment.state
    if payment.tracks_balance and state in FINAL:
        balances.settle(payment, state)
        paid = state == State.SUCCEEDED
        flow.record(payment, source, "postgres", "settled" if paid else "released",
                    currency=payment.currency, reserved_delta=-payment.amount,
                    available_delta=0 if paid else payment.amount, merchant_delta=payment.amount if paid else 0)
    payment.state = state
    payment.save()
    entry = Entry.objects.create(payment=payment, state=state, reason=reason)
    flow.transition(payment, source, entry, previous)
    flow.scheduled(Job.objects.create(payment=payment, kind=JobKind.AUDIT, entry=entry), source)
    level = logging.WARNING if state == State.REVIEW else logging.INFO
    transaction.on_commit(partial(log_event, log, level, "payment_transition", "Payment state committed",
                                  payment_id=str(payment.pk), generation=payment.generation, state=str(state),
                                  reason=reason, entry_id=entry.pk))


def schedule(payment, kind, delay=0, *, source="worker", recovery=False):
    due = timezone.now() + timedelta(seconds=delay)
    job = Job.objects.create(payment=payment, kind=kind, generation=payment.generation, due=due, publish_after=due)
    flow.scheduled(job, source, recovery=recovery)


@transaction.atomic
def create_payment(key, amount, currency, scenario, *, buyer, merchant, submitted_at=None):
    values = dict(amount=amount, currency=currency, scenario=scenario)
    payment, created = Payment.objects.get_or_create(
        buyer=buyer, merchant=merchant, key=key, defaults={**values, "tracks_balance": True},
    )
    if any(getattr(payment, field) != value for field, value in values.items()):
        raise Conflict(Errors.KEY_CONFLICT, payment)
    flow.accepted(payment, created, submitted_at=submitted_at, merchant_id=merchant.pk, **values)
    if created:
        balances.reserve(payment)
        flow.record(payment, "web", "postgres", "reserved", currency=currency,
                    available_delta=-amount, reserved_delta=amount)
        record(payment, State.PENDING, PaymentText.ACCEPTED, source="web")
        schedule(payment, JobKind.CHARGE, source="web")
    return payment, created


def invalidate(payment):
    payment.generation += 1
    Job.objects.filter(
        payment=payment, done=False, kind__in=[JobKind.CHARGE, JobKind.CHECK, JobKind.INSPECT],
    ).update(done=True)


@transaction.atomic
def claim(job_id):
    pointer = Job.objects.only("payment_id").get(pk=job_id)
    payment = Payment.objects.select_for_update().get(pk=pointer.payment_id)
    job = Job.objects.get(pk=job_id)
    if job.done or job.due > timezone.now() or job.generation != payment.generation:
        flow.record(payment, "worker", "postgres", "skipped", "skip", job_id=job.pk, generation=job.generation)
        log_event(log, logging.DEBUG, "payment_job_skipped", "Payment job not eligible for execution",
                  job_id=job.pk, payment_id=str(payment.pk), generation=job.generation, job_kind=job.kind)
        return None
    invalidate(payment)
    if job.kind == JobKind.CHARGE:
        payment.charges += 1
        record(payment, State.PROCESSING, PaymentText.CHARGE_ATTEMPT.format(attempt=payment.charges))
    else:
        payment.checks += 1
        if payment.checks > MAX_CHECKS:
            record(payment, State.REVIEW, PaymentText.CHECK_LIMIT)
            return None
        record(payment, State.UNKNOWN, PaymentText.CHECK_ATTEMPT.format(attempt=payment.checks))
    schedule(payment, JobKind.INSPECT if job.kind == JobKind.INSPECT else JobKind.CHECK, RECOVERY_SECONDS, recovery=True)
    return payment, job.kind


@transaction.atomic
def finish(payment_id, generation, action, result):
    payment = Payment.objects.select_for_update().get(pk=payment_id)
    if payment.state in FINAL:
        if result.outcome in FINAL and result.outcome != payment.state:
            _validate_transition(payment, result.outcome)
        flow.record(payment, "worker", "postgres", "stale", "skip", state=payment.state, generation=generation)
        return
    if payment.generation != generation:
        flow.record(payment, "worker", "postgres", "stale", "skip", generation=generation)
        log_event(log, logging.DEBUG, "payment_result_stale", "Stale PSP result ignored",
                  payment_id=str(payment.pk), generation=generation, action=action)
        return
    invalidate(payment)
    if result.outcome in FINAL:
        record(payment, result.outcome, result.reason)
        return
    if action == JobKind.INSPECT or (action != JobKind.CHARGE and payment.checks >= MAX_CHECKS):
        record(payment, State.REVIEW, result.reason)
        return
    retry_charge = result.outcome == Outcome.MISSING or (action == JobKind.CHARGE and result.outcome == Outcome.LIMITED)
    if retry_charge and payment.charges >= MAX_CHARGES:
        record(payment, State.REVIEW, PaymentText.CHARGE_LIMIT)
        return
    attempt = payment.charges if retry_charge else payment.checks
    delay = max(result.delay, min(30, 2 ** min(attempt, 5)))
    record(payment, State.PENDING if retry_charge else State.UNKNOWN, result.reason)
    schedule(payment, JobKind.CHARGE if retry_charge else JobKind.CHECK, delay)


def execute(job_id):
    claimed = claim(job_id)
    if claimed:
        payment, action = claimed
        result = gateway.contact(payment, action)
        finish(payment.pk, payment.generation, action, result)


@transaction.atomic
def reconcile(payment_id):
    payment = Payment.objects.select_for_update().get(pk=payment_id)
    flow.record(payment, "client", "web", "reconcile", method="POST", state=payment.state)
    if payment.state == State.REVIEW:
        invalidate(payment)
        payment.checks = 0
        record(payment, State.UNKNOWN, PaymentText.RECONCILIATION_REQUESTED, source="web")
        schedule(payment, JobKind.INSPECT, source="web")
    elif payment.state == State.UNKNOWN:
        now = timezone.now()
        Job.objects.filter(payment=payment, generation=payment.generation, done=False,
                           kind__in=[JobKind.CHECK, JobKind.INSPECT]).update(due=now, publish_after=now)
    else:
        raise Conflict(Errors.RECONCILIATION_UNAVAILABLE)


@transaction.atomic
def accept_event(data):
    payment = Payment.objects.select_for_update().get(pk=data["payment_id"])
    if payment.amount != data["amount"] or payment.currency != data["currency"]:
        raise Conflict(Errors.PSP_DETAILS_MISMATCH)
    receipt, fresh = Receipt.objects.get_or_create(event_id=data["event_id"], defaults={
        "payment": payment, "state": data["state"],
    })
    if receipt.payment_id != payment.pk or receipt.state != data["state"]:
        raise Conflict(Errors.EVENT_MISMATCH)
    flow.record(payment, "web", "postgres", "receipt" if fresh else "duplicate",
                event_id=str(receipt.pk), deliveries=receipt.deliveries + int(not fresh), state=receipt.state)
    if not fresh:
        receipt.deliveries += 1
        receipt.save(update_fields=["deliveries"])
        transaction.on_commit(partial(log_event, log, logging.INFO, "webhook_duplicate", "Webhook delivery repeated",
                                      payment_id=str(payment.pk), event_id=str(receipt.event_id),
                                      attempt=receipt.deliveries))
        return False
    if payment.state in FINAL:
        if payment.state != data["state"]:
            _validate_transition(payment, data["state"])
    else:
        invalidate(payment)
        record(payment, data["state"], PaymentText.WEBHOOK_CONFIRMATION, source="web")
    transaction.on_commit(partial(log_event, log, logging.INFO, "webhook_accepted", "Webhook delivery committed",
                                  payment_id=str(payment.pk), event_id=str(receipt.event_id), state=str(data["state"])))
    return True
