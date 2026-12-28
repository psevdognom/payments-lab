import logging
from datetime import timedelta
from functools import partial

from django.db import transaction
from django.utils import timezone

from infrastructure.messages import Events
from infrastructure.observability import log_event

from . import balances, faults, flow, gateway, merchant_accounts
from .errors import Errors
from .flow_codes import Action, FlowOutcome, Node
from .messages import PaymentText
from .models import Entry, Job, Payment, Receipt, State
from .provider_codes import Outcome, Provider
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
    reason = (
        Errors.FINAL_STATE_CONFLICT
        if payment.state in FINAL
        else Errors.INVALID_TRANSITION.format(previous=payment.state, state=state)
    )
    log_event(
        log,
        logging.ERROR,
        *Events.INVALID_PAYMENT_TRANSITION,
        payment_id=str(payment.pk),
        generation=payment.generation,
        from_state=str(payment.state),
        to_state=str(state),
        reason=reason,
    )
    raise Conflict(reason)


def record(payment, state, reason, *, source=Node.WORKER):
    _validate_transition(payment, state)
    previous = payment.state
    balance_after = None
    if payment.tracks_balance and state in FINAL:
        balance_after = balances.settle(payment, state)
        paid = state == State.SUCCEEDED
        flow.record(
            payment,
            source,
            Node.POSTGRES,
            Action.SETTLED if paid else Action.RELEASED,
            currency=payment.currency,
            reserved_delta=-payment.amount,
            available_delta=0 if paid else payment.amount,
            merchant_delta=payment.amount if paid else 0,
        )
    payment.state = state
    payment.save()
    entry = Entry.objects.create(
        payment=payment, state=state, reason=reason, buyer_balance_after=balance_after
    )
    flow.transition(payment, source, entry, previous)
    flow.scheduled(
        Job.objects.create(payment=payment, kind=JobKind.AUDIT, entry=entry), source
    )
    level = logging.WARNING if state == State.REVIEW else logging.INFO
    transaction.on_commit(
        partial(
            log_event,
            log,
            level,
            *Events.PAYMENT_TRANSITION,
            payment_id=str(payment.pk),
            generation=payment.generation,
            state=str(state),
            reason=reason,
            entry_id=entry.pk,
        )
    )


def schedule(payment, kind, delay=0, *, source=Node.WORKER, recovery=False):
    due = timezone.now() + timedelta(seconds=delay)
    job = Job.objects.create(
        payment=payment,
        kind=kind,
        generation=payment.generation,
        due=due,
        publish_after=due,
    )
    flow.scheduled(job, source, recovery=recovery)


@transaction.atomic
def create_payment(
    key,
    amount,
    currency,
    scenario,
    *,
    buyer,
    merchant,
    provider=Provider.MOCK,
    merchant_account_id=None,
    fallback_providers=(),
    initiated_by_id=None,
    fault_service="",
    fault_mode="",
    submitted_at=None,
):
    values = dict(
        requested_account_id=merchant_account_id,
        amount=amount,
        currency=currency,
        scenario=scenario,
        provider_route=[provider, *fallback_providers] if fallback_providers else [],
        fault_service=fault_service,
        fault_mode=fault_mode,
    )
    payment, created = Payment.objects.get_or_create(
        buyer=buyer,
        merchant=merchant,
        key=key,
        defaults={
            **values,
            "tracks_balance": True,
            "provider": provider,
            "initiated_by_id": initiated_by_id,
        },
    )
    if payment.requested_provider != provider or any(
        getattr(payment, field) != value for field, value in values.items()
    ):
        raise Conflict(Errors.KEY_CONFLICT, payment)
    if created:
        merchant_accounts.bind_accounts(payment)
    flow.accepted(
        payment,
        created,
        submitted_at=submitted_at,
        merchant_id=merchant.pk,
        merchant_account_id=(
            str(payment.merchant_account_id) if payment.merchant_account_id else None
        ),
        provider=provider,
        **values,
    )
    if created:
        balances.reserve(payment)
        flow.record(
            payment,
            Node.WEB,
            Node.POSTGRES,
            Action.RESERVED,
            currency=currency,
            available_delta=-amount,
            reserved_delta=amount,
        )
        record(payment, State.PENDING, PaymentText.ACCEPTED, source=Node.WEB)
        schedule(payment, JobKind.CHARGE, source=Node.WEB)
    return payment, created


def invalidate(payment, source=Node.WORKER):
    payment.generation += 1
    updated = Job.objects.filter(
        payment=payment,
        done=False,
        kind__in=[JobKind.CHARGE, JobKind.CHECK, JobKind.INSPECT],
    ).update(done=True)
    flow.record(
        payment, source, Node.POSTGRES, Action.JOB_UPDATED, done=True, affected=updated
    )


@transaction.atomic
def claim(job_id):
    pointer = Job.objects.only("payment_id").get(pk=job_id)
    payment = Payment.objects.select_for_update().get(pk=pointer.payment_id)
    job = Job.objects.get(pk=job_id)
    if job.done or job.due > timezone.now() or job.generation != payment.generation:
        flow.record(
            payment,
            Node.WORKER,
            Node.POSTGRES,
            Action.SKIPPED,
            FlowOutcome.SKIP,
            job_id=job.pk,
            generation=job.generation,
        )
        log_event(
            log,
            logging.DEBUG,
            *Events.PAYMENT_JOB_SKIPPED,
            job_id=job.pk,
            payment_id=str(payment.pk),
            generation=job.generation,
            job_kind=job.kind,
        )
        return None
    if not faults.prepare_provider(job, payment):
        return None
    invalidate(payment)
    if job.kind == JobKind.CHARGE:
        payment.charges += 1
        record(
            payment,
            State.PROCESSING,
            PaymentText.CHARGE_ATTEMPT.format(attempt=payment.charges),
        )
    else:
        payment.checks += 1
        if payment.checks > MAX_CHECKS:
            record(payment, State.REVIEW, PaymentText.CHECK_LIMIT)
            return None
        record(
            payment,
            State.UNKNOWN,
            PaymentText.CHECK_ATTEMPT.format(attempt=payment.checks),
        )
    schedule(
        payment,
        JobKind.INSPECT if job.kind == JobKind.INSPECT else JobKind.CHECK,
        RECOVERY_SECONDS,
        recovery=True,
    )
    return payment, job.kind


@transaction.atomic
def finish(payment_id, generation, action, result):
    payment = Payment.objects.select_for_update().get(pk=payment_id)
    if payment.state in FINAL:
        if result.outcome in FINAL and result.outcome != payment.state:
            _validate_transition(payment, result.outcome)
        flow.record(
            payment,
            Node.WORKER,
            Node.POSTGRES,
            Action.STALE,
            FlowOutcome.SKIP,
            state=payment.state,
            generation=generation,
        )
        return
    if payment.generation != generation:
        flow.record(
            payment,
            Node.WORKER,
            Node.POSTGRES,
            Action.STALE,
            FlowOutcome.SKIP,
            generation=generation,
        )
        log_event(
            log,
            logging.DEBUG,
            *Events.PAYMENT_RESULT_STALE,
            payment_id=str(payment.pk),
            generation=generation,
            action=action,
        )
        return
    invalidate(payment)
    if result.provider_reference:
        payment.provider_reference = result.provider_reference
    if result.provider_status:
        payment.provider_status = result.provider_status
    if result.outcome in FINAL:
        record(payment, result.outcome, result.reason)
        return
    if action == JobKind.INSPECT or (
        action != JobKind.CHARGE and payment.checks >= MAX_CHECKS
    ):
        record(payment, State.REVIEW, result.reason)
        return
    retry_charge = result.outcome == Outcome.MISSING or (
        action == JobKind.CHARGE and result.outcome == Outcome.LIMITED
    )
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
    if payment.state == State.REVIEW:
        invalidate(payment, Node.WEB)
        payment.checks = 0
        record(
            payment,
            State.UNKNOWN,
            PaymentText.RECONCILIATION_REQUESTED,
            source=Node.WEB,
        )
        schedule(payment, JobKind.INSPECT, source=Node.WEB)
    elif payment.state == State.UNKNOWN:
        now = timezone.now()
        Job.objects.filter(
            payment=payment,
            generation=payment.generation,
            done=False,
            kind__in=[JobKind.CHECK, JobKind.INSPECT],
        ).update(due=now, publish_after=now)
    else:
        raise Conflict(Errors.RECONCILIATION_UNAVAILABLE)


@transaction.atomic
def accept_event(data):
    payment = Payment.objects.select_for_update().get(pk=data["payment_id"])
    if payment.amount != data["amount"] or payment.currency != data["currency"]:
        raise Conflict(Errors.PSP_DETAILS_MISMATCH)
    if payment.merchant_account_id != data.get("merchant_account_id") or (
        payment.merchant_account_id and data.get("provider") != payment.provider
    ):
        raise Conflict(Errors.PSP_DETAILS_MISMATCH)
    receipt, fresh = Receipt.objects.get_or_create(
        event_id=data["event_id"],
        defaults={
            "payment": payment,
            "state": data["state"],
        },
    )
    if receipt.payment_id != payment.pk or receipt.state != data["state"]:
        raise Conflict(Errors.EVENT_MISMATCH)
    flow.record(
        payment,
        Node.WEB,
        Node.POSTGRES,
        Action.RECEIPT if fresh else Action.DUPLICATE,
        event_id=str(receipt.pk),
        deliveries=receipt.deliveries + int(not fresh),
        state=receipt.state,
    )
    if not fresh:
        receipt.deliveries += 1
        receipt.save(update_fields=["deliveries"])
        transaction.on_commit(
            partial(
                log_event,
                log,
                logging.INFO,
                *Events.WEBHOOK_DUPLICATE,
                payment_id=str(payment.pk),
                event_id=str(receipt.event_id),
                attempt=receipt.deliveries,
            )
        )
        return False
    if payment.state in FINAL:
        if payment.state != data["state"]:
            _validate_transition(payment, data["state"])
    elif payment.merchant_account_id:
        # Even a signed, early webhook is only a hint. Keep the recovery job
        # and the reservation until a separate receipt lookup confirms credit.
        if payment.state == State.UNKNOWN:
            reconcile(payment.pk)
    else:
        invalidate(payment, Node.WEB)
        record(
            payment, data["state"], PaymentText.WEBHOOK_CONFIRMATION, source=Node.WEB
        )
    transaction.on_commit(
        partial(
            log_event,
            log,
            logging.INFO,
            *Events.WEBHOOK_ACCEPTED,
            payment_id=str(payment.pk),
            event_id=str(receipt.event_id),
            state=str(data["state"]),
        )
    )
    return True
