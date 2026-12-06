from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from . import balances, gateway
from .models import BrokerFault, Job, TopUp, TopUpState, TopUpStep
from .services import Conflict

SUBMIT = "submit"
VERIFY = "verify"
RETRY_SECONDS = 5


@transaction.atomic
def create_topup(key, amount, currency, scenario, *, buyer, broker_fault=BrokerFault.NONE):
    details = dict(amount=amount, currency=currency, scenario=scenario, broker_fault=broker_fault)
    topup, created = TopUp.objects.get_or_create(buyer=buyer, key=key, defaults=details)
    if any(getattr(topup, field) != value for field, value in details.items()):
        raise Conflict("Этот ключ уже использован с другими параметрами")
    if created:
        Job.objects.create(topup=topup, kind=SUBMIT)
        TopUpStep.objects.create(topup=topup, kind=TopUpStep.Kind.ACCEPTED, reason="Заявка поставлена в очередь")
    return topup, created


@transaction.atomic
def _broker_stage_ready(job, topup):
    # A previous delivery can refer to the same outbox row after its stage has changed.
    current = Job.objects.select_for_update().get(pk=job.pk)
    return (not current.done and current.generation == job.generation
            and topup.steps.filter(kind=TopUpStep.Kind.BROKER_RETRY).exists())


def execute(job):
    if job.done or job.due > timezone.now():
        return
    topup = job.topup
    if topup.broker_fault == job.kind and not _broker_stage_ready(job, topup):
        return
    if job.kind == SUBMIT:
        result = gateway.Result("submitted", gateway.submit_topup(topup))
    else:
        result = gateway.verify_topup(topup)
    finish(job.pk, job.generation, result)


@transaction.atomic
def finish(job_id, generation, result):
    job = Job.objects.select_for_update().get(pk=job_id)
    if job.done or job.generation != generation:
        return
    topup = TopUp.objects.select_for_update().get(pk=job.topup_id)
    topup.state = TopUpState.CHECKING
    topup.reason = result.reason
    if job.kind == VERIFY and result.outcome == TopUpState.SUCCEEDED:
        try:
            balances.fund(topup.buyer, topup.currency, topup.amount)
        except balances.BalanceLimitExceeded:
            topup.reason = "PSP подтвердил оплату. Достигнут предел баланса"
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
