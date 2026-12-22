import logging
from datetime import timedelta
from functools import partial

from django.db import transaction
from django.utils import timezone

from infrastructure.messages import Events
from infrastructure.observability import log_event

from . import balances, crypto, flow
from .crypto_gateway import CryptoResult
from .errors import Errors
from .flow_codes import Action, FlowOutcome, Node
from .messages import TopUpText
from .models import (
    BrokerFault,
    CryptoInvoice,
    Job,
    Scenario,
    TopUp,
    TopUpReceipt,
    TopUpState,
    TopUpStep,
)
from .provider_codes import DEFAULT_TOPUP_PROVIDER, InvoiceStatus, Outcome, Provider
from .services import Conflict
from .statuses import JobKind
from .topup_providers import get_topup_provider

RETRY_SECONDS = 5
FINAL = (TopUpState.SUCCEEDED, TopUpState.DECLINED, TopUpState.EXPIRED)
log = logging.getLogger(__name__)


class InvalidCryptoTopUp(ValueError):
    pass


@transaction.atomic
def create_topup(
    key,
    amount,
    currency,
    scenario,
    *,
    buyer,
    broker_fault=BrokerFault.NONE,
    provider=DEFAULT_TOPUP_PROVIDER,
    crypto_asset=None,
    crypto_network=None,
    submitted_at=None
):
    get_topup_provider(provider)
    details = dict(
        amount=amount,
        currency=currency,
        scenario=scenario,
        broker_fault=broker_fault,
        provider=provider,
    )
    has_crypto_details = crypto_asset is not None or crypto_network is not None
    if has_crypto_details and (
        provider != Provider.CRYPTO
        or crypto_network not in crypto.NETWORKS_BY_ASSET.get(crypto_asset, ())
    ):
        raise InvalidCryptoTopUp(Errors.INVALID_CRYPTO_PAIR)
    if provider == Provider.CRYPTO and not has_crypto_details:
        topup = TopUp.objects.filter(buyer=buyer, key=key).first()
        if topup is None:
            raise InvalidCryptoTopUp(Errors.MISSING_CRYPTO_PAIR)
        created = False
    else:
        topup, created = TopUp.objects.get_or_create(
            buyer=buyer, key=key, defaults=details
        )
    if any(getattr(topup, field) != value for field, value in details.items()):
        raise Conflict(Errors.KEY_CONFLICT, topup)
    if not created:
        invoice = getattr(topup, "crypto_invoice", None)
        saved_pair = (invoice.asset, invoice.network) if invoice else (None, None)
        if saved_pair != (crypto_asset, crypto_network):
            raise Conflict(Errors.KEY_CONFLICT, topup)
    flow.accepted(
        topup,
        created,
        submitted_at=submitted_at,
        asset=crypto_asset,
        network=crypto_network,
        **details
    )
    if created:
        if has_crypto_details:
            if scenario != Scenario.SUCCESS:
                raise InvalidCryptoTopUp(Errors.CRYPTO_SCENARIO)
            invoice = CryptoInvoice.objects.create(
                topup=topup,
                asset=crypto_asset,
                network=crypto_network,
                units=crypto.quote_units(amount, currency, crypto_asset),
            )
            flow.record(
                topup,
                Node.WEB,
                Node.POSTGRES,
                Action.INVOICE_CREATED,
                asset=crypto_asset,
                network=crypto_network,
                units=str(invoice.units),
            )
        job = Job.objects.create(topup=topup, kind=JobKind.SUBMIT)
        flow.scheduled(job, Node.WEB)
        step = TopUpStep.objects.create(
            topup=topup, kind=TopUpStep.Kind.ACCEPTED, reason=TopUpText.QUEUED
        )
        flow.record(
            topup,
            Node.WEB,
            Node.POSTGRES,
            Action.STEP,
            step_id=step.pk,
            kind=step.kind,
            reason=step.reason,
        )
        transaction.on_commit(
            partial(
                log_event,
                log,
                logging.INFO,
                *Events.TOPUP_ACCEPTED,
                topup_id=str(topup.pk),
                job_id=job.pk,
                state=str(topup.state)
            )
        )
    return topup, created


@transaction.atomic
def accept_event(data):
    # Only verification can credit a top-up, even if the notification arrives first.
    topup = TopUp.objects.select_for_update().get(pk=data["topup_id"])
    if (
        topup.scenario != Scenario.DUPLICATE
        or topup.amount != data["amount"]
        or topup.currency != data["currency"]
        or data["state"] != TopUpState.SUCCEEDED
    ):
        raise Conflict(Errors.PSP_DETAILS_MISMATCH)
    receipt, fresh = TopUpReceipt.objects.get_or_create(
        event_id=data["event_id"], defaults={"topup": topup}
    )
    if receipt.topup_id != topup.pk:
        raise Conflict(Errors.EVENT_MISMATCH)
    if not fresh:
        receipt.deliveries += 1
        receipt.save(update_fields=["deliveries"])
    flow.record(
        topup,
        Node.WEB,
        Node.POSTGRES,
        Action.RECEIPT if fresh else Action.DUPLICATE,
        event_id=str(receipt.pk),
        deliveries=receipt.deliveries,
        state=data["state"],
    )
    return fresh


@transaction.atomic
def _broker_stage_ready(job, topup):
    # A previous delivery can refer to the same outbox row after its stage has changed.
    current = Job.objects.select_for_update().get(pk=job.pk)
    return (
        not current.done
        and current.generation == job.generation
        and topup.steps.filter(kind=TopUpStep.Kind.BROKER_RETRY).exists()
    )


def execute(job):
    if job.done or job.due > timezone.now():
        flow.record(
            job.topup,
            Node.WORKER,
            Node.POSTGRES,
            Action.SKIPPED,
            FlowOutcome.SKIP,
            job_id=job.pk,
        )
        log_event(
            log,
            logging.DEBUG,
            *Events.TOPUP_JOB_SKIPPED,
            topup_id=str(job.topup_id),
            job_id=job.pk,
            generation=job.generation
        )
        return
    topup = job.topup
    if topup.broker_fault == job.kind and not _broker_stage_ready(job, topup):
        flow.record(
            topup,
            Node.WORKER,
            Node.POSTGRES,
            Action.SKIPPED,
            FlowOutcome.SKIP,
            job_id=job.pk,
        )
        return
    provider = get_topup_provider(
        topup.provider,
        legacy_crypto=topup.provider == Provider.CRYPTO
        and not hasattr(topup, "crypto_invoice"),
    )
    result = (
        provider.submit(topup) if job.kind == JobKind.SUBMIT else provider.verify(topup)
    )
    finish(job.pk, job.generation, result)


def _record_crypto_progress(invoice, snapshot, *, expired):
    events = []
    asset = crypto.ASSET_LABELS[invoice.asset]
    if invoice.expires_at is None:
        events.append(
            (TopUpStep.Kind.INVOICE_READY, TopUpText.INVOICE_READY.format(asset=asset))
        )
    if snapshot.transfer_id and not invoice.transfer_id:
        events.append(
            (TopUpStep.Kind.TRANSFER_SEEN, TopUpText.TRANSFER_SEEN.format(asset=asset))
        )
    required = crypto.REQUIRED_CONFIRMATIONS[invoice.network]
    if invoice.confirmations < required == snapshot.confirmations:
        events.append(
            (
                TopUpStep.Kind.CRYPTO_CONFIRMED,
                TopUpText.CONFIRMED.format(required=required),
            )
        )
    if expired:
        events.append((TopUpStep.Kind.CRYPTO_EXPIRED, TopUpText.EXPIRED))

    invoice.expires_at = snapshot.expires_at
    invoice.transfer_id = snapshot.transfer_id
    invoice.confirmations = snapshot.confirmations
    invoice.save(update_fields=["expires_at", "transfer_id", "confirmations"])
    for kind, reason in events:
        step = TopUpStep.objects.create(
            topup_id=invoice.topup_id, kind=kind, reason=reason
        )
        flow.record(
            {"topup_id": invoice.topup_id},
            Node.WORKER,
            Node.POSTGRES,
            Action.STEP,
            kind=kind,
            step_id=step.pk,
            reason=reason,
            confirmations=invoice.confirmations,
            required=required,
        )


@transaction.atomic
def finish(job_id, generation, result):
    job = Job.objects.select_for_update().get(pk=job_id)
    if job.done or job.generation != generation:
        flow.record(
            {"topup_id": job.topup_id},
            Node.WORKER,
            Node.POSTGRES,
            Action.STALE,
            FlowOutcome.SKIP,
            generation=generation,
        )
        log_event(
            log,
            logging.DEBUG,
            *Events.TOPUP_RESULT_STALE,
            topup_id=str(job.topup_id),
            job_id=job.pk,
            generation=generation
        )
        return
    topup = TopUp.objects.select_for_update().get(pk=job.topup_id)
    previous_reason = topup.reason
    previous_state = topup.state
    invoice = (
        getattr(topup, "crypto_invoice", None)
        if topup.provider == Provider.CRYPTO
        else None
    )
    snapshot = result.snapshot if isinstance(result, CryptoResult) else None
    topup.state = TopUpState.CHECKING
    topup.reason = result.reason
    if result.provider_reference:
        topup.provider_reference = result.provider_reference
    if result.provider_status:
        topup.provider_status = result.provider_status
    verified = invoice is None or (
        snapshot and snapshot.status == InvoiceStatus.CONFIRMED
    )
    if job.kind == JobKind.VERIFY and result.outcome == Outcome.SUCCEEDED and verified:
        try:
            balances.fund(topup.buyer, topup.currency, topup.amount)
        except balances.BalanceLimitExceeded:
            topup.reason = TopUpText.BALANCE_LIMIT.format(provider=topup.provider_name)
            log_event(
                log,
                logging.WARNING,
                *Events.TOPUP_BALANCE_LIMIT,
                topup_id=str(topup.pk),
                job_id=job.pk,
                generation=generation
            )
        else:
            topup.state = TopUpState.SUCCEEDED
    elif job.kind == JobKind.VERIFY and result.outcome == Outcome.DECLINED:
        topup.state = TopUpState.DECLINED
    elif (
        job.kind == JobKind.VERIFY
        and invoice
        and snapshot
        and result.outcome == Outcome.EXPIRED
    ):
        topup.state = TopUpState.EXPIRED

    topup.save(
        update_fields=["state", "reason", "provider_reference", "provider_status"]
    )
    flow.record(
        topup,
        Node.WORKER,
        Node.POSTGRES,
        Action.TRANSITION,
        (
            FlowOutcome.ERROR
            if topup.state in (TopUpState.DECLINED, TopUpState.EXPIRED)
            else FlowOutcome.OK
        ),
        from_state=previous_state,
        state=topup.state,
        reason=topup.reason,
        result=result.outcome,
        provider_reference=topup.provider_reference or None,
        provider_status=topup.provider_status or None,
        confirmations=snapshot.confirmations if snapshot else None,
    )
    kind = (
        TopUpStep.Kind.SUBMIT if job.kind == JobKind.SUBMIT else TopUpStep.Kind.VERIFY
    )
    if (
        not invoice
        or job.kind == JobKind.SUBMIT
        or (not snapshot and previous_reason != topup.reason)
    ):
        step = TopUpStep.objects.create(topup=topup, kind=kind, reason=topup.reason)
        flow.record(
            topup,
            Node.WORKER,
            Node.POSTGRES,
            Action.STEP,
            step_id=step.pk,
            kind=kind,
            reason=step.reason,
        )
    if invoice and snapshot:
        _record_crypto_progress(
            invoice, snapshot, expired=topup.state == TopUpState.EXPIRED
        )
    if topup.state == TopUpState.SUCCEEDED:
        step = TopUpStep.objects.create(
            topup=topup, kind=TopUpStep.Kind.CREDIT, reason=TopUpText.CREDITED
        )
        flow.record(
            topup,
            Node.WORKER,
            Node.POSTGRES,
            Action.CREDITED,
            step_id=step.pk,
            available_delta=topup.amount,
            currency=topup.currency,
        )
    job.done = topup.state in FINAL
    if not job.done:
        delay = 0 if job.kind == JobKind.SUBMIT else RETRY_SECONDS
        job.kind = (
            JobKind.SUBMIT if result.outcome == Outcome.MISSING else JobKind.VERIFY
        )
        job.due = job.publish_after = timezone.now() + timedelta(seconds=delay)
        job.generation += 1
        flow.scheduled(job, Node.WORKER)
    job.save(update_fields=["done", "kind", "due", "publish_after", "generation"])
    if job.done:
        flow.record(
            topup,
            Node.WORKER,
            Node.POSTGRES,
            Action.JOB_UPDATED,
            job_id=job.pk,
            done=True,
        )
    transaction.on_commit(
        partial(
            log_event,
            log,
            logging.INFO,
            *Events.TOPUP_TRANSITION,
            topup_id=str(topup.pk),
            job_id=job.pk,
            generation=generation,
            action=str(kind),
            state=str(topup.state),
            outcome=result.outcome,
            reason=topup.reason,
            provider=topup.provider_name,
            provider_reference=topup.provider_reference or None,
            provider_status=topup.provider_status or None
        )
    )
