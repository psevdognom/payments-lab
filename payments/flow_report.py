"""Read-only projection of local observations and the independent Mock PSP ledger."""

import re
from datetime import UTC, datetime

import requests
from django.conf import settings
from django.db.models import Q
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from . import crypto, flow
from .errors import Errors
from .flow_codes import (
    CALLBACK_PREFIX,
    UNKNOWN_STAGE,
    Action,
    FlowOutcome,
    Node,
    Operation,
    PendingKind,
)
from .models import Job, Payment, Scenario, State, TopUpState
from .provider_codes import DEFAULT_TOPUP_PROVIDER
from .statuses import DOUBLE_DELIVERY

PAGE_SIZE = 250
TERMINAL = {State.SUCCEEDED, State.DECLINED, State.REVIEW, TopUpState.EXPIRED}


def psp_events(kind, identifier, cursor):
    try:
        response = requests.get(
            f"{settings.PSP_URL}/internal/flow/{kind}/{identifier}/{cursor}",
            timeout=(0.3, 0.5),
            allow_redirects=False,
        )
        response.raise_for_status()
        body = response.json()
        events = []
        for row in body["events"]:
            action = row["action"]
            source, target = Node.PSP, Node.SQLITE
            if action == Action.DELAYED:
                target = Node.PSP
            elif action == Action.CALLBACK_DONE:
                source, target = Node.WEB, Node.PSP
            elif action == Action.CALLBACK_RETRY:
                target = Node.PSP
            elif action.startswith(CALLBACK_PREFIX):
                target = Node.WEB
            created = datetime.fromisoformat(row["created"]).astimezone(UTC)
            events.append(
                dict(
                    id=f'psp-{row["id"]}',
                    created=created,
                    source=source,
                    target=target,
                    action=action,
                    outcome=row["outcome"],
                    data=flow.safe_data(row["data"]),
                )
            )
        pending = [
            dict(
                kind=PendingKind.WEBHOOK,
                source=Node.PSP,
                target=Node.WEB,
                event_id=item["event_id"],
                remaining=item["remaining"],
                due=datetime.fromtimestamp(item["due"], UTC),
            )
            for item in body["callbacks"]
        ]
        return events, pending, body["events"][-1]["id"] if events else cursor, True
    except (
        requests.RequestException,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        OverflowError,
        OSError,
    ):
        return [], [], cursor, False


def historical(operation):
    rows = operation.entries if isinstance(operation, Payment) else operation.steps
    for item in rows.order_by("pk"):
        yield dict(
            id=f"history-{item.pk}",
            source=Node.POSTGRES,
            target=Node.POSTGRES,
            action=Action.HISTORY,
            outcome=FlowOutcome.OK,
            created=item.created,
            data=dict(
                reason=item.reason,
                state=getattr(item, "state", None),
                kind=getattr(item, "kind", None),
            ),
        )
    if isinstance(operation, Payment):
        for receipt in operation.receipt_set.all():
            yield dict(
                id=f"receipt-{receipt.pk}",
                source=Node.WEB,
                target=Node.POSTGRES,
                action=Action.RECEIPT,
                outcome=FlowOutcome.OK,
                created=receipt.created,
                data=dict(
                    event_id=str(receipt.pk),
                    deliveries=receipt.deliveries,
                    state=receipt.state,
                ),
            )


def pending_jobs(operation, payment, now):
    scope = (
        Q(payment=operation)
        if payment
        else Q(topup=operation) | Q(wallet_activity__topup=operation)
    )
    jobs = list(Job.objects.filter(scope, done=False).order_by("due", "pk"))
    if not jobs:
        return []
    # One top-up job is reused for submit and verify. Match observations to its current generation.
    latest = {}
    observations = (
        operation.flow_events.filter(
            data__job_id__in=[job.pk for job in jobs],
            action__in=[
                Action.RECOVERY,
                Action.PUBLISHED,
                Action.RECEIVED,
                Action.PUBLISH_FAILED,
                Action.JOB_FAILED,
                Action.BROKER_WAIT,
                Action.EXPORTING,
            ],
        )
        .order_by("created", "pk")
        .values_list("action", "data")
    )
    for action, data in observations:
        latest[data["job_id"], data.get("generation", 0)] = action
    pending = []
    for job in jobs:
        stage = latest.get((job.pk, job.generation), Action.SCHEDULED)
        due = max(job.due, job.publish_after)
        if (
            stage in (Action.RECEIVED, Action.EXPORTING, Action.PUBLISHED)
            and due <= now
        ):
            stage = Action.SCHEDULED
        worker = flow.worker_for(job)
        source, target = {
            Action.PUBLISHED: (Node.RABBIT, worker),
            Action.RECEIVED: (worker, worker),
            Action.EXPORTING: (Node.AUDIT, Node.MONGO),
            Action.BROKER_WAIT: (Node.RELAY, Node.RABBIT),
            Action.PUBLISH_FAILED: (Node.RELAY, Node.RABBIT),
        }.get(stage, (Node.POSTGRES, Node.RELAY))
        pending.append(
            dict(
                job_id=job.pk,
                generation=job.generation,
                kind=job.kind,
                queue=job.queue,
                source=source,
                target=target,
                stage=stage,
                due=due,
                entry_id=job.entry_id,
            )
        )
    return pending


def report(operation, cursor):
    match = re.fullmatch(r"([0-9]{1,18})[.]([0-9]{1,18})", cursor or "0.0")
    if not match:
        raise ValidationError({"cursor": Errors.INVALID_CURSOR})
    local, remote = map(int, match.groups())
    payment = isinstance(operation, Payment)
    kind = Operation.PAYMENTS if payment else Operation.TOPUPS
    rows = list(operation.flow_events.filter(pk__gt=local).order_by("pk")[:PAGE_SIZE])
    events = [
        dict(
            id=f"db-{e.pk}",
            created=e.created,
            action=e.action,
            source=e.source,
            target=e.target,
            outcome=e.outcome,
            data=flow.safe_data(e.data),
        )
        for e in rows
    ]
    partial = not operation.flow_events.filter(
        action__in=[Action.PAYMENT_CREATED, Action.TOPUP_CREATED]
    ).exists()
    if partial and not local:
        events.extend(historical(operation))
    other, callbacks, remote, available = psp_events(kind, operation.pk, remote)
    events.extend(other)
    if not payment:
        for event in events:
            if "reason" in event["data"]:
                event["data"]["reason"] = operation.display_reason(
                    event["data"]["reason"]
                )
    events.sort(key=lambda item: item["created"])
    now = timezone.now()
    pending = pending_jobs(operation, payment, now)
    if operation.state not in TERMINAL or (
        payment and operation.scenario == Scenario.EARLY_WEBHOOK
    ):
        calls = operation.flow_events.filter(
            action__in=[Action.PSP_REQUEST, Action.PSP_RESULT]
        )
        last_call = calls.order_by("-created").first()
        if (
            last_call
            and last_call.action == Action.PSP_REQUEST
            and (now - last_call.created).total_seconds() < 3
        ):
            pending.insert(
                0,
                dict(
                    kind=PendingKind.PSP,
                    method=last_call.data["method"],
                    route=last_call.data["route"],
                    source=last_call.source,
                    target=Node.PSP,
                ),
            )
    pending.extend(callbacks)
    if not available and operation.scenario in DOUBLE_DELIVERY:
        receipts = operation.receipt_set if payment else operation.receipts
        if not receipts.filter(deliveries__gte=2).exists():
            pending.append(
                {
                    "kind": PendingKind.WEBHOOK,
                    "stage": UNKNOWN_STAGE,
                    "source": Node.PSP,
                    "target": Node.WEB,
                }
            )
    invoice = getattr(operation, "crypto_invoice", None)
    if invoice and invoice.expires_at and operation.state not in TERMINAL:
        pending.insert(
            0,
            dict(
                kind=(
                    PendingKind.CONFIRMATIONS
                    if invoice.transfer_id
                    else PendingKind.TRANSFER
                ),
                source=Node.PSP if invoice.transfer_id else Node.CLIENT,
                target=Node.PSP,
                confirmations=invoice.confirmations,
                required=crypto.REQUIRED_CONFIRMATIONS[invoice.network],
                due=(
                    None
                    if invoice.transfer_id
                    else datetime.fromtimestamp(invoice.expires_at, UTC)
                ),
            ),
        )
    if operation.state == State.REVIEW:
        pending.insert(
            0, {"kind": PendingKind.REVIEW, "source": Node.CLIENT, "target": Node.WEB}
        )
    more = len(rows) == PAGE_SIZE or len(other) == PAGE_SIZE
    return {
        "operation": {
            "id": str(operation.pk),
            "state": operation.state,
            "label": (
                operation.get_state_display() if payment else operation.state_label
            ),
            "amount": operation.amount,
            "currency": operation.currency,
            "scenario": operation.scenario,
            "provider": getattr(operation, "provider", DEFAULT_TOPUP_PROVIDER),
            **(
                {}
                if payment
                else {
                    "provider_name": operation.provider_name,
                    "provider_reference": operation.provider_reference,
                    "provider_status": operation.provider_status,
                }
            ),
            **(
                {"crypto_asset": invoice.asset, "crypto_network": invoice.network}
                if invoice
                else {}
            ),
        },
        "events": events,
        "pending": pending,
        "partial": partial,
        "server_time": now,
        "sources": {Node.POSTGRES: True, Node.PSP: available},
        "cursor": f"{rows[-1].pk if rows else local}.{remote}",
        "more": more,
        "live": more
        or operation.state not in TERMINAL
        or any(row["kind"] != PendingKind.REVIEW for row in pending),
    }
