from http import HTTPStatus

from django.db import transaction

from . import flow
from .flow_codes import Action, FlowOutcome, Node
from .models import Job, WalletActivity
from .statuses import JobKind, TransferOutcome


def record_transfer(topup, actor_id, status, result):
    accepted = status in (HTTPStatus.CREATED, HTTPStatus.OK)
    outcome = {
        HTTPStatus.CREATED: TransferOutcome.ACCEPTED,
        HTTPStatus.OK: TransferOutcome.REPLAYED,
    }.get(status, result)
    record(
        topup,
        actor_id,
        WalletActivity.Kind.TRANSFER,
        http_status=status,
        outcome=outcome,
        transfer_id=result if accepted else "",
    )


@transaction.atomic
def record(
    topup,
    actor_id,
    kind,
    *,
    dialog_id=None,
    http_status=None,
    outcome="",
    transfer_id=""
):
    if dialog_id is None:
        activity = WalletActivity.objects.create(
            topup=topup,
            actor_id=actor_id,
            kind=kind,
            http_status=http_status,
            outcome=outcome,
            transfer_id=transfer_id,
        )
    else:
        activity, created = WalletActivity.objects.get_or_create(
            topup=topup,
            actor_id=actor_id,
            kind=kind,
            dialog_id=dialog_id,
        )
        if not created:
            return
    failed = http_status is not None and http_status >= HTTPStatus.BAD_REQUEST
    flow.record(
        topup,
        Node.WEB,
        Node.POSTGRES,
        Action.WALLET,
        FlowOutcome.ERROR if failed else FlowOutcome.OK,
        kind=kind,
        wallet_activity_id=activity.pk,
        status_code=http_status,
        result=outcome,
        transfer_id=transfer_id,
    )
    job = Job.objects.create(wallet_activity=activity, kind=JobKind.AUDIT)
    flow.record(
        topup,
        Node.WEB,
        Node.POSTGRES,
        Action.SCHEDULED,
        FlowOutcome.WAIT,
        job_id=job.pk,
        kind=job.kind,
        queue=job.queue,
        due=job.due.isoformat(),
        wallet_activity_id=activity.pk,
    )
