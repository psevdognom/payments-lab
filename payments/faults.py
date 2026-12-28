"""Lab outages. PostgreSQL shares each account's timers across web, relay and workers."""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from . import flow
from .flow_codes import Action, FlowOutcome, Node
from .models import Job, Payment, ServiceOutage
from .provider_codes import TOPUP_PROVIDER_LABELS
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
SERVICES = {
    **TOPUP_PROVIDER_LABELS,
    **{code: name for code, name in PAYMENT_SERVICES.items() if code != Node.PSP},
}
MAX_SECONDS = 86400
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


def current(actor_id, services=None):
    if not actor_id:
        return {}
    rows = ServiceOutage.objects.filter(actor_id=actor_id).filter(
        Q(available_at__isnull=True) | Q(available_at__gt=timezone.now())
    )
    if services is not None:
        rows = rows.filter(service__in=services)
    return {row.service: row for row in rows}


def configure(actor_id, faults, restore):
    # A batch is atomic. Repeating a request must not extend a running timer.
    with transaction.atomic():
        get_user_model().objects.select_for_update().only("pk").get(pk=actor_id)
        now = timezone.now()
        if restore:
            ServiceOutage.objects.filter(actor_id=actor_id, service__in=restore).update(
                available_at=now
            )
        existing = current(actor_id)
        for rule in faults:
            service = rule["service"]
            if service in existing:
                continue
            deadline = (
                now + timedelta(seconds=rule["duration_seconds"])
                if rule["mode"] == FaultMode.BEFORE
                else None
            )
            ServiceOutage.objects.update_or_create(
                actor_id=actor_id,
                service=service,
                defaults={**rule, "configured_at": now, "available_at": deadline},
            )
    if restore:
        # Wake the account's deferred jobs. A route may now have an available
        # alternative even if the provider with the earliest deadline is still down.
        Job.objects.filter(waiting_for__actor_id=actor_id, done=False).update(
            publish_after=timezone.now(), waiting_for=None
        )


def accepted(rule):
    """Start an armed timer once. Never consume a replacement rule after an I/O race."""
    if rule is None or rule.available_at is not None:
        return False
    deadline = timezone.now() + timedelta(seconds=rule.duration_seconds)
    changed = ServiceOutage.objects.filter(
        pk=rule.pk, configured_at=rule.configured_at, available_at__isnull=True
    ).update(available_at=deadline)
    if changed:
        rule.available_at = deadline
    return bool(changed)


def describe(service, mode, provider=None):
    name = provider if service == Node.PSP else SERVICES[service]
    return f"{name} · {FaultMode(mode).label}"


def record(operation, rule=None, *, after=False, **fields):
    if rule is None:  # Original per-order, one-shot simulation.
        service, mode = operation.fault_service, operation.fault_mode
    else:
        service = rule.service
        mode = FaultMode.AFTER if after else FaultMode.BEFORE
        fields.update(
            available_at=rule.available_at.isoformat(),
            duration_seconds=rule.duration_seconds,
        )
    target = Node.PSP if service in TOPUP_PROVIDER_LABELS else service
    reason = describe(service, mode, operation.provider_name)
    flow.record(
        operation,
        CALLER[target],
        target,
        Action.SERVICE_FAULT,
        FlowOutcome.ERROR,
        fault_service=service,
        fault_mode=mode,
        reason=reason,
        **fields,
    )
    return reason


def defer(job, operation, rule, *, after=False, **fields):
    """Keep the same outbox row, without consuming charge/check attempts."""
    if Job.objects.filter(pk=job.pk, done=False, generation=job.generation).update(
        waiting_for=rule, publish_after=rule.available_at
    ):
        if job.waiting_for_id != rule.pk or job.publish_after != rule.available_at:
            record(
                operation,
                rule,
                after=after,
                publish_after=rule.available_at.isoformat(),
                **fields,
            )
        # Restore may have raced the update while the job lock was being acquired.
        if not ServiceOutage.objects.filter(
            pk=rule.pk, available_at=rule.available_at
        ).exists():
            Job.objects.filter(
                pk=job.pk, waiting_for=rule, generation=job.generation
            ).update(waiting_for=None, publish_after=timezone.now())
    return True


def prepare_provider(job, operation):
    """Called under the operation lock, strictly before sending any provider request."""
    if not operation.initiated_by_id:
        return True
    can_switch = (
        not operation.provider_locked
        and job.kind in (JobKind.CHARGE, JobKind.SUBMIT)
        and job.generation == 0
        and bool(operation.provider_route)
    )
    route = operation.provider_route if can_switch else [operation.provider]
    rules = current(operation.initiated_by_id, route)
    blocked = []
    for code in route:
        rule = rules.get(code)
        if not rule or rule.available_at is None:
            break
        blocked.append(rule)
    else:
        earliest = min(blocked, key=lambda rule: rule.available_at)
        for rule in blocked:
            if rule != earliest and job.waiting_for_id != earliest.pk:
                record(operation, rule)
        defer(job, operation, earliest)
        return False

    if can_switch:
        previous = operation.provider
        # Pin before I/O. A timeout, racing delivery, unconfirmed POST or later GET
        # can never make a second provider eligible for this operation.
        operation.provider = code
        operation.provider_locked = True
        fields = ["provider", "provider_locked"]
        if isinstance(operation, Payment) and previous != code:
            operation.merchant_account_id = operation.account_route.get(code)
            fields.append("merchant_account")
        operation.save(update_fields=fields)
        if previous != code:
            for rule in blocked:
                record(operation, rule)
            flow.record(
                operation,
                Node.WORKER,
                Node.PSP,
                Action.PROVIDER_SWITCH,
                previous_provider=previous,
                provider=code,
                reason=f"{SERVICES[previous]} → {SERVICES[code]} · запрос ещё не отправлен",
            )
    return True


def interrupt(job, service, mode, **fields):
    if job.done or job.wallet_activity_id:
        return False
    operation = job.topup or job.payment
    if not operation:
        return False
    # The same job instance is used only for this publication or delivery.
    if not hasattr(job, "_outages"):
        job._outages = current(operation.initiated_by_id)
    rule = job._outages.get(service)
    if rule:
        if mode == FaultMode.BEFORE and rule.available_at:
            return defer(job, operation, rule, **fields)
        if mode == FaultMode.AFTER and accepted(rule):
            return defer(job, operation, rule, after=True, **fields)

    # Backwards compatibility for orders submitted with fault_service/fault_mode.
    if (
        job.fault_applied
        or operation.fault_service != service
        or operation.fault_mode != mode
    ):
        return False
    audit = service in (Node.MONGO, Node.AUDIT)
    if audit != (job.kind == JobKind.AUDIT):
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
