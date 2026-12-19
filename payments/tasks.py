import logging
from functools import lru_cache
from time import monotonic

from celery import shared_task
from django.conf import settings
from pymongo import MongoClient

from infrastructure.observability import log_event

from . import flow, topups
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
        worker = "audit" if job.kind == "audit" else "worker"
        context = flow.worker_context.set(dict(job_id=job.pk, generation=job.generation, kind=job.kind,
                                               message_id=consume.request.id))
        try:
            flow.record(fields, "rabbit", worker, "received", queue="audit" if worker == "audit" else "payments")
            _consume(job, fields)
            flow.record(fields, worker, worker, "job_finished", duration_ms=round((monotonic() - started) * 1000))
        except Exception as error:
            flow.record(fields, worker, "mongo" if worker == "audit" else worker, "job_failed", "error",
                        error_type=type(error).__name__, duration_ms=round((monotonic() - started) * 1000))
            raise
        finally:
            flow.worker_context.reset(context)
    except Exception:
        log_event(log, logging.ERROR, "job_failed", "Outbox job failed", exc_info=True,
                  duration_ms=round((monotonic() - started) * 1000), **fields)
        raise


def _consume(job, fields):
    if job.done:
        flow.record(fields, "audit" if job.kind == "audit" else "worker", "postgres", "skipped", "skip")
        log_event(log, logging.DEBUG, "job_already_done", "Duplicate outbox delivery ignored", **fields)
        return
    if job.topup_id is not None:
        topups.execute(job)
        return
    if job.kind != "audit":
        execute(job.pk)
        return
    flow.record(fields, "audit", "mongo", "exporting", "active", entry_id=job.entry_id,
                wallet_activity_id=job.wallet_activity_id)
    if job.wallet_activity_id is not None:
        _export_wallet_activity(job, fields)
        return
    entry = job.entry
    audit_client().payments.audit.update_one({"_id": entry.pk}, {"$setOnInsert": {
        "payment_id": str(job.payment_id), "state": entry.state,
        "reason": entry.reason, "created": entry.created,
    }}, upsert=True)
    Job.objects.filter(pk=job.pk).update(done=True)
    flow.record(fields, "mongo", "audit", "exported", entry_id=entry.pk, state=entry.state, reason=entry.reason)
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
    flow.record(fields, "mongo", "audit", "exported", wallet_activity_id=activity.pk, kind=activity.kind)
    log_event(log, logging.INFO, "wallet_activity_exported", "Wallet activity exported to MongoDB", **fields)
