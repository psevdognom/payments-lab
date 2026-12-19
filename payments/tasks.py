import logging
from functools import lru_cache
from time import monotonic

from celery import shared_task
from django.conf import settings
from pymongo import MongoClient

from infrastructure.observability import log_event

from . import topups
from .models import Job
from .services import execute

log = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def audit_client():
    return MongoClient(settings.MONGO_URL, serverSelectionTimeoutMS=1500,
                       connectTimeoutMS=1500, socketTimeoutMS=2000)


@shared_task
def consume(job_id):
    started = monotonic()
    fields = {"job_id": job_id}
    try:
        job = Job.objects.select_related("entry", "wallet_activity").get(pk=job_id)
        fields.update(job_kind=job.kind, generation=job.generation)
        if job.topup_id is not None:
            fields["topup_id"] = str(job.topup_id)
        elif job.payment_id is not None:
            fields["payment_id"] = str(job.payment_id)
        elif job.wallet_activity_id is not None:
            fields.update(topup_id=str(job.wallet_activity.topup_id), wallet_activity_id=job.wallet_activity_id)
        _consume(job, fields)
    except Exception:
        log_event(log, logging.ERROR, "job_failed", "Outbox job failed", exc_info=True,
                  duration_ms=round((monotonic() - started) * 1000), **fields)
        raise


def _consume(job, fields):
    if job.done:
        log_event(log, logging.DEBUG, "job_already_done", "Duplicate outbox delivery ignored", **fields)
        return
    if job.topup_id is not None:
        topups.execute(job)
        return
    if job.kind != "audit":
        execute(job.pk)
        return
    if job.wallet_activity_id is not None:
        _export_wallet_activity(job, fields)
        return
    entry = job.entry
    audit_client().payments.audit.update_one({"_id": entry.pk}, {"$setOnInsert": {
        "payment_id": str(job.payment_id), "state": entry.state,
        "reason": entry.reason, "created": entry.created,
    }}, upsert=True)
    Job.objects.filter(pk=job.pk).update(done=True)
    log_event(log, logging.INFO, "audit_exported", "Payment history exported to MongoDB", entry_id=entry.pk, **fields)


def _export_wallet_activity(job, fields):
    activity = job.wallet_activity
    document = {
        "kind": activity.kind, "topup_id": str(activity.topup_id), "buyer_id": activity.topup.buyer_id,
        "actor_id": activity.actor_id, "created": activity.created,
    }
    if activity.dialog_id is not None:
        document["dialog_id"] = str(activity.dialog_id)
    if activity.http_status is not None:
        document.update(http_status=activity.http_status, outcome=activity.outcome)
    if activity.transfer_id:
        document["transfer_id"] = activity.transfer_id
    audit_client().payments.wallet_activity.update_one(
        {"_id": activity.pk}, {"$setOnInsert": document}, upsert=True,
    )
    Job.objects.filter(pk=job.pk).update(done=True)
    log_event(log, logging.INFO, "wallet_activity_exported", "Wallet activity exported to MongoDB", **fields)
