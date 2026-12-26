"""Operation-scoped lab failures. No global service state is changed."""

from datetime import timedelta

from django.utils import timezone

from . import flow
from .flow_codes import Action, FlowOutcome, Node
from .models import Job
from .statuses import FaultMode, JobKind

TOPUP_SERVICES = {
    Node.PSP: "Провайдер",
    Node.WEB: "Django API",
    Node.POSTGRES: "PostgreSQL",
    Node.RELAY: "Relay",
    Node.RABBIT: "RabbitMQ",
    Node.WORKER: "Payments worker",
}
PAYMENT_SERVICES = {
    **TOPUP_SERVICES,
    Node.REDIS: "Redis",
    Node.AUDIT: "Audit worker",
    Node.MONGO: "MongoDB",
}
ENTRY_SERVICES = (Node.WEB, Node.POSTGRES)
CALLER = {
    Node.PSP: Node.WORKER,
    Node.WEB: Node.CLIENT,
    Node.POSTGRES: Node.WEB,
    Node.REDIS: Node.WEB,
    Node.RELAY: Node.POSTGRES,
    Node.RABBIT: Node.RELAY,
    Node.WORKER: Node.RABBIT,
    Node.AUDIT: Node.RABBIT,
    Node.MONGO: Node.AUDIT,
}
RETRY_SECONDS = 6


def describe(service, mode, provider=None):
    name = provider if service == Node.PSP else PAYMENT_SERVICES[service]
    return f"{name} · {FaultMode(mode).label}"


def record(operation, **fields):
    service = operation.fault_service
    mode = operation.fault_mode
    reason = describe(service, mode, operation.provider_name)
    flow.record(
        operation,
        CALLER[service],
        service,
        Action.SERVICE_FAULT,
        FlowOutcome.ERROR,
        fault_service=service,
        fault_mode=mode,
        reason=reason,
        **fields,
    )
    return reason


def interrupt(job, service, mode, **fields):
    """Interrupt only the first delivery of the initial job, even across retries."""
    if job.wallet_activity_id or job.fault_applied:
        return False
    audit = service in (Node.MONGO, Node.AUDIT)
    if audit != (job.kind == JobKind.AUDIT):
        return False
    operation = job.topup or job.payment
    if (
        not operation
        or operation.fault_service != service
        or operation.fault_mode != mode
    ):
        return False
    if audit:
        if (
            job.entry_id
            != operation.entries.order_by("pk").values_list("pk", flat=True).first()
        ):
            return False
    elif job.kind not in (JobKind.CHARGE, JobKind.SUBMIT) or job.generation:
        return False
    retry = timezone.now() + timedelta(seconds=RETRY_SECONDS)
    if not Job.objects.filter(
        pk=job.pk, done=False, generation=job.generation, fault_applied=False
    ).update(fault_applied=True, publish_after=retry):
        return False
    record(
        operation,
        delay_seconds=RETRY_SECONDS,
        publish_after=retry.isoformat(),
        **fields,
    )
    return True
