import logging
from functools import lru_cache
from time import monotonic

from celery import shared_task
from django.conf import settings
from django.utils import timezone
from pymongo import MongoClient

from infrastructure.messages import Events
from infrastructure.observability import log_event

from . import faults, flow, topups
from .flow_codes import Action, FlowOutcome, Node
from .models import Job
from .services import execute
from .statuses import FaultMode, JobKind

log = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def audit_client():
    return MongoClient(
        settings.MONGO_URL,
        serverSelectionTimeoutMS=1500,
        connectTimeoutMS=1500,
        socketTimeoutMS=2000,
    )


@shared_task
def consume(job_id):
    received_at = timezone.now()
    started = monotonic()
    fields = {"job_id": job_id}
    try:
        read_at = timezone.now()
        job = Job.objects.select_related("entry", "wallet_activity").get(pk=job_id)
        fields.update(job_kind=job.kind, generation=job.generation)
        if job.topup_id is not None:
            fields["topup_id"] = str(job.topup_id)
        elif job.payment_id is not None:
            fields["payment_id"] = str(job.payment_id)
        elif job.wallet_activity_id is not None:
            fields.update(
                topup_id=str(job.wallet_activity.topup_id),
                wallet_activity_id=job.wallet_activity_id,
            )
        worker = flow.worker_for(job)
        context = flow.worker_context.set(
            dict(
                job_id=job.pk,
                generation=job.generation,
                kind=job.kind,
                message_id=consume.request.id,
                queue=job.queue,
            )
        )
        try:
            if faults.interrupt(job, worker, FaultMode.BEFORE):
                return
            flow.record(fields, Node.RABBIT, worker, Action.RECEIVED, at=received_at)
            if faults.interrupt(job, worker, FaultMode.AFTER):
                return
            flow.record(
                fields,
                worker,
                Node.POSTGRES,
                Action.JOB_READ,
                at=read_at,
                done=job.done,
            )
            _consume(job, fields)
            flow.record(
                fields,
                worker,
                worker,
                Action.JOB_FINISHED,
                duration_ms=round((monotonic() - started) * 1000),
            )
        except Exception as error:
            flow.record(
                fields,
                worker,
                Node.MONGO if worker == Node.AUDIT else worker,
                Action.JOB_FAILED,
                FlowOutcome.ERROR,
                error_type=type(error).__name__,
                duration_ms=round((monotonic() - started) * 1000),
            )
            raise
        finally:
            flow.worker_context.reset(context)
    except Exception:
        log_event(
            log,
            logging.ERROR,
            *Events.JOB_FAILED,
            exc_info=True,
            duration_ms=round((monotonic() - started) * 1000),
            **fields
        )
        raise


def _consume(job, fields):
    if job.done:
        flow.record(
            fields,
            flow.worker_for(job),
            Node.POSTGRES,
            Action.SKIPPED,
            FlowOutcome.SKIP,
        )
        log_event(log, logging.DEBUG, *Events.JOB_ALREADY_DONE, **fields)
        return
    if job.topup_id is not None:
        topups.execute(job)
        return
    if job.kind != JobKind.AUDIT:
        execute(job.pk)
        return
    flow.record(
        fields,
        Node.AUDIT,
        Node.MONGO,
        Action.EXPORTING,
        FlowOutcome.ACTIVE,
        entry_id=job.entry_id,
        wallet_activity_id=job.wallet_activity_id,
    )
    if job.wallet_activity_id is not None:
        _export_wallet_activity(job, fields)
        return
    if faults.interrupt(job, Node.MONGO, FaultMode.BEFORE):
        return
    entry = job.entry
    audit_client().payments.audit.update_one(
        {"_id": entry.pk},
        {
            "$setOnInsert": {
                "payment_id": str(job.payment_id),
                "state": entry.state,
                "reason": entry.reason,
                "created": entry.created,
            }
        },
        upsert=True,
    )
    if faults.interrupt(job, Node.MONGO, FaultMode.AFTER):
        return
    flow.record(
        fields,
        Node.MONGO,
        Node.AUDIT,
        Action.EXPORTED,
        entry_id=entry.pk,
        state=entry.state,
        reason=entry.reason,
    )
    _finish_audit(job, fields)
    log_event(log, logging.INFO, *Events.AUDIT_EXPORTED, entry_id=entry.pk, **fields)


def _export_wallet_activity(job, fields):
    activity = job.wallet_activity
    document = {
        "kind": activity.kind,
        "topup_id": str(activity.topup_id),
        "buyer_id": activity.topup.buyer_id,
        "actor_id": activity.actor_id,
        "created": activity.created,
    }
    if activity.dialog_id is not None:
        document["dialog_id"] = str(activity.dialog_id)
    if activity.http_status is not None:
        document.update(http_status=activity.http_status, outcome=activity.outcome)
    if activity.transfer_id:
        document["transfer_id"] = activity.transfer_id
    audit_client().payments.wallet_activity.update_one(
        {"_id": activity.pk},
        {"$setOnInsert": document},
        upsert=True,
    )
    flow.record(
        fields,
        Node.MONGO,
        Node.AUDIT,
        Action.EXPORTED,
        wallet_activity_id=activity.pk,
        kind=activity.kind,
    )
    _finish_audit(job, fields)
    log_event(log, logging.INFO, *Events.WALLET_ACTIVITY_EXPORTED, **fields)


def _finish_audit(job, fields):
    Job.objects.filter(pk=job.pk).update(done=True)
    flow.record(fields, Node.AUDIT, Node.POSTGRES, Action.JOB_UPDATED, done=True)
