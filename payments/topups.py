import logging
from datetime import timedelta
from functools import partial

from django.db import transaction
from django.utils import timezone

from infrastructure.observability import log_event

from . import balances
from .models import BrokerFault, Job, TopUp, TopUpState, TopUpStep
from .provider_codes import DEFAULT_TOPUP_PROVIDER
from .services import Conflict
from .topup_providers import get_topup_provider

SUBMIT = "submit"
VERIFY = "verify"
RETRY_SECONDS = 5
log = logging.getLogger(__name__)


@transaction.atomic
def create_topup(key, amount, currency, scenario, *, buyer, broker_fault=BrokerFault.NONE,
                 provider=DEFAULT_TOPUP_PROVIDER):
    get_topup_provider(provider)
    details = dict(amount=amount, currency=currency, scenario=scenario, broker_fault=broker_fault, provider=provider)
    topup, created = TopUp.objects.get_or_create(buyer=buyer, key=key, defaults=details)
    if any(getattr(topup, field) != value for field, value in details.items()):
        raise Conflict("Этот ключ уже использован с другими параметрами")
    if created:
        job = Job.objects.create(topup=topup, kind=SUBMIT)
        TopUpStep.objects.create(topup=topup, kind=TopUpStep.Kind.ACCEPTED, reason="Заявка поставлена в очередь")
        transaction.on_commit(partial(log_event, log, logging.INFO, "topup_accepted", "Top-up queued",
                                      topup_id=str(topup.pk), job_id=job.pk, state=str(topup.state)))
    return topup, created


@transaction.atomic
def _broker_stage_ready(job, topup):
    # A previous delivery can refer to the same outbox row after its stage has changed.
    current = Job.objects.select_for_update().get(pk=job.pk)
    return (not current.done and current.generation == job.generation
            and topup.steps.filter(kind=TopUpStep.Kind.BROKER_RETRY).exists())


def execute(job):
    if job.done or job.due > timezone.now():
        log_event(log, logging.DEBUG, "topup_job_skipped", "Top-up job not eligible for execution",
                  topup_id=str(job.topup_id), job_id=job.pk, generation=job.generation)
        return
    topup = job.topup
    if topup.broker_fault == job.kind and not _broker_stage_ready(job, topup):
        return
    provider = get_topup_provider(topup.provider)
    result = provider.submit(topup) if job.kind == SUBMIT else provider.verify(topup)
    finish(job.pk, job.generation, result)


@transaction.atomic
def finish(job_id, generation, result):
    job = Job.objects.select_for_update().get(pk=job_id)
    if job.done or job.generation != generation:
        log_event(log, logging.DEBUG, "topup_result_stale", "Stale top-up result ignored",
                  topup_id=str(job.topup_id), job_id=job.pk, generation=generation)
        return
    topup = TopUp.objects.select_for_update().get(pk=job.topup_id)
    topup.state = TopUpState.CHECKING
    topup.reason = result.reason
    if job.kind == VERIFY and result.outcome == TopUpState.SUCCEEDED:
        try:
            balances.fund(topup.buyer, topup.currency, topup.amount)
        except balances.BalanceLimitExceeded:
            topup.reason = "PSP подтвердил оплату. Достигнут предел баланса"
            log_event(log, logging.WARNING, "topup_balance_limit", "Top-up reached the balance limit",
                      topup_id=str(topup.pk), job_id=job.pk, generation=generation)
        else:
            topup.state = TopUpState.SUCCEEDED
    elif job.kind == VERIFY and result.outcome == TopUpState.DECLINED:
        topup.state = TopUpState.DECLINED

    topup.save(update_fields=["state", "reason"])
    kind = TopUpStep.Kind.SUBMIT if job.kind == SUBMIT else TopUpStep.Kind.VERIFY
    TopUpStep.objects.create(topup=topup, kind=kind, reason=topup.reason)
    if topup.state == TopUpState.SUCCEEDED:
        TopUpStep.objects.create(topup=topup, kind=TopUpStep.Kind.CREDIT, reason="Сумма зачислена на доступный баланс")
    job.done = topup.state in (TopUpState.SUCCEEDED, TopUpState.DECLINED)
    if not job.done:
        delay = 0 if job.kind == SUBMIT else RETRY_SECONDS
        job.kind = SUBMIT if result.outcome == "missing" else VERIFY
        job.due = job.publish_after = timezone.now() + timedelta(seconds=delay)
        job.generation += 1
    job.save(update_fields=["done", "kind", "due", "publish_after", "generation"])
    transaction.on_commit(partial(log_event, log, logging.INFO, "topup_transition", "Top-up step committed",
                                  topup_id=str(topup.pk), job_id=job.pk, generation=generation, action=str(kind),
                                  state=str(topup.state), outcome=result.outcome, reason=topup.reason))
