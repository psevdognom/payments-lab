from functools import lru_cache

from celery import shared_task
from django.conf import settings
from pymongo import MongoClient

from . import topups
from .models import Job
from .services import execute


@lru_cache(maxsize=1)
def audit_client():
    return MongoClient(settings.MONGO_URL, serverSelectionTimeoutMS=1500,
                       connectTimeoutMS=1500, socketTimeoutMS=2000)


@shared_task
def consume(job_id):
    job = Job.objects.select_related("entry").get(pk=job_id)
    if job.done:
        return
    if job.topup_id is not None:
        topups.execute(job)
        return
    if job.kind != "audit":
        execute(job_id)
        return
    entry = job.entry
    audit_client().payments.audit.update_one({"_id": entry.pk}, {"$setOnInsert": {
        "payment_id": str(job.payment_id), "state": entry.state,
        "reason": entry.reason, "created": entry.created,
    }}, upsert=True)
    Job.objects.filter(pk=job_id).update(done=True)
