from django.db import transaction

from . import flow
from .models import Job, WalletActivity


@transaction.atomic
def record(topup, actor_id, kind, *, dialog_id=None, http_status=None, outcome="", transfer_id=""):
    if dialog_id is None:
        activity = WalletActivity.objects.create(
            topup=topup, actor_id=actor_id, kind=kind, http_status=http_status,
            outcome=outcome, transfer_id=transfer_id,
        )
    else:
        activity, created = WalletActivity.objects.get_or_create(
            topup=topup, actor_id=actor_id, kind=kind, dialog_id=dialog_id,
        )
        if not created:
            return
    flow.record(topup, "client", "web", "wallet", "error" if http_status and http_status >= 400 else "ok",
                kind=kind, wallet_activity_id=activity.pk, status_code=http_status, result=outcome,
                transfer_id=transfer_id)
    job = Job.objects.create(wallet_activity=activity, kind="audit")
    flow.record(topup, "web", "postgres", "scheduled", "wait", job_id=job.pk, kind=job.kind,
                queue="audit", due=job.due.isoformat(), wallet_activity_id=activity.pk)
