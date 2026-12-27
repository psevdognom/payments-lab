import asyncio
import logging
import signal
import time
from datetime import timedelta
from functools import partial
from uuid import uuid4

import sentry_sdk
from aio_pika import DeliveryMode, Message
from aiormq import spec
from asgiref.sync import async_to_sync, sync_to_async
from django.core.management.base import BaseCommand
from django.db import close_old_connections, transaction
from django.utils import timezone
from kombu.serialization import dumps

from infrastructure.messages import Events
from infrastructure.observability import log_event
from infrastructure.rabbit import rabbit_client
from payments import faults, flow
from payments.errors import Errors
from payments.flow_codes import Action, FlowOutcome, Node
from payments.management.messages import CommandText
from payments.messages import TopUpText
from payments.models import Job, TopUpStep
from payments.statuses import FaultMode, JobKind
from payments.tasks import consume

BROKER_RETRY_SECONDS = 6
log = logging.getLogger("payments.relay")


class PublishFailed(Exception):
    def __init__(self, message_id=None):
        super().__init__()
        self.message_id = message_id


def _task_message(job_id):
    app = consume.app
    task = app.amqp.create_task_message(
        str(uuid4()), consume.name, args=[job_id], ignore_result=consume.ignore_result
    )
    content_type, encoding, body = dumps(task.body, serializer=app.conf.task_serializer)
    headers = task.headers
    if sentry_sdk.get_client().is_active():
        trace_headers = dict(
            sentry_sdk.get_isolation_scope().iter_trace_propagation_headers()
        )
        trace_headers["sentry-task-enqueued-time"] = time.time()
        headers = {**headers, **trace_headers, "headers": trace_headers}
    return Message(
        body.encode(encoding) if isinstance(body, str) else body,
        content_type=content_type,
        content_encoding=encoding,
        headers=headers,
        delivery_mode=DeliveryMode.PERSISTENT,
        **task.properties,
    )


async def _publish_job(*, job_id, job_kind, queue_name, **operation):
    attributes = {
        "job_id": job_id,
        "job_kind": job_kind,
        "queue": queue_name,
        **operation,
    }
    message = _task_message(job_id)
    queue = consume.app.amqp.queues[queue_name]
    try:
        connection = await rabbit_client.connect()
        async with asyncio.timeout(5):
            await connection.ready()
            async with connection.channel(
                publisher_confirms=True, on_return_raises=True
            ) as channel:
                await channel.declare_queue(
                    queue_name,
                    durable=queue.durable,
                    auto_delete=queue.auto_delete,
                    exclusive=queue.exclusive,
                    arguments=queue.queue_arguments,
                )
                confirmation = await channel.default_exchange.publish(
                    message, routing_key=queue_name, mandatory=True
                )
                if not isinstance(confirmation, spec.Basic.Ack):
                    raise RuntimeError(Errors.PUBLISH_UNCONFIRMED)
    except Exception as error:
        log_event(
            log,
            logging.WARNING,
            *Events.OUTBOX_PUBLISH_FAILED,
            error_type=type(error).__name__,
            **attributes,
        )
        raise PublishFailed(message.headers["id"]) from error
    log_event(log, logging.INFO, *Events.OUTBOX_PUBLISH_CONFIRMED, **attributes)
    return message.headers["id"]


def publish_one(publish):
    try:
        return _publish_one(publish)
    except PublishFailed as error:
        # A real publication failure rolls back the relay transaction.
        if hasattr(error, "trace_fields"):
            operation, fields, read_at, started_at = error.trace_fields
            flow.record(
                operation,
                Node.RELAY,
                Node.POSTGRES,
                Action.RELAY_READ,
                at=read_at,
                **fields,
            )
            flow.record(
                operation,
                Node.RELAY,
                Node.RABBIT,
                Action.PUBLISHING,
                FlowOutcome.ACTIVE,
                at=started_at,
                **fields,
            )
            flow.record(
                operation,
                Node.RELAY,
                Node.RABBIT,
                Action.PUBLISH_FAILED,
                FlowOutcome.ERROR,
                error_type=type(error.__cause__).__name__,
                duration_ms=round((timezone.now() - started_at).total_seconds() * 1000),
                **fields,
            )
        raise


@transaction.atomic
def _publish_one(publish):
    now = timezone.now()
    job = (
        Job.objects.select_for_update(skip_locked=True)
        .filter(done=False, due__lte=now, publish_after__lte=now)
        .order_by("publish_after", "pk")
        .first()
    )
    if job is None:
        return False
    topup = job.topup
    if job.wallet_activity_id is not None:
        operation = {
            "topup_id": str(job.wallet_activity.topup_id),
            "wallet_activity_id": job.wallet_activity_id,
        }
    elif topup is not None:
        operation = {"topup_id": str(job.topup_id)}
    else:
        operation = {"payment_id": str(job.payment_id)}
    queue = job.queue
    fields = dict(job_id=job.pk, kind=job.kind, generation=job.generation, queue=queue)
    if faults.interrupt(job, Node.RELAY, FaultMode.BEFORE, **fields):
        return True
    flow.record(
        operation, Node.RELAY, Node.POSTGRES, Action.RELAY_READ, at=now, **fields
    )
    if faults.interrupt(job, Node.RELAY, FaultMode.AFTER, **fields):
        return True
    if faults.interrupt(job, Node.RABBIT, FaultMode.BEFORE, **fields):
        return True
    fault_stage = topup is not None and topup.broker_fault == job.kind
    if fault_stage and not topup.steps.filter(kind=TopUpStep.Kind.BROKER_WAIT).exists():
        stage = (
            TopUpText.BROKER_SUBMIT
            if job.kind == JobKind.SUBMIT
            else TopUpText.BROKER_VERIFY
        )
        topup.steps.create(
            kind=TopUpStep.Kind.BROKER_WAIT,
            reason=TopUpText.BROKER_WAIT.format(
                stage=stage.format(provider=topup.provider_name),
                seconds=BROKER_RETRY_SECONDS,
            ),
        )
        job.publish_after = now + timedelta(seconds=BROKER_RETRY_SECONDS)
        job.save(update_fields=["publish_after"])
        flow.record(
            operation,
            Node.RELAY,
            Node.RABBIT,
            Action.BROKER_WAIT,
            FlowOutcome.WAIT,
            **fields,
            delay_seconds=BROKER_RETRY_SECONDS,
            publish_after=job.publish_after.isoformat(),
        )
        transaction.on_commit(
            partial(
                log_event,
                log,
                logging.WARNING,
                *Events.TOPUP_BROKER_RETRY_SCHEDULED,
                job_id=job.pk,
                job_kind=job.kind,
                delay_seconds=BROKER_RETRY_SECONDS,
                **operation,
            )
        )
        return True

    started_at = timezone.now()
    started = time.monotonic()
    try:
        message_id = publish(
            job_id=job.pk, job_kind=job.kind, **operation, queue_name=queue
        )
    except PublishFailed as error:
        fields["message_id"] = error.message_id
        error.trace_fields = operation, fields, now, started_at
        raise
    flow.record(
        operation,
        Node.RELAY,
        Node.RABBIT,
        Action.PUBLISHING,
        FlowOutcome.ACTIVE,
        at=started_at,
        message_id=message_id,
        **fields,
    )
    if faults.interrupt(
        job, Node.RABBIT, FaultMode.AFTER, message_id=message_id, **fields
    ):
        return True
    flow.record(
        operation,
        Node.RABBIT,
        Node.RELAY,
        Action.PUBLISHED,
        **fields,
        message_id=message_id,
        duration_ms=round((time.monotonic() - started) * 1000),
    )
    if (
        fault_stage
        and not topup.steps.filter(kind=TopUpStep.Kind.BROKER_RETRY).exists()
    ):
        topup.steps.create(
            kind=TopUpStep.Kind.BROKER_RETRY,
            reason=TopUpText.BROKER_RETRY,
        )
        transaction.on_commit(
            partial(
                log_event,
                log,
                logging.INFO,
                *Events.TOPUP_BROKER_RETRY_CONFIRMED,
                job_id=job.pk,
                job_kind=job.kind,
                **operation,
            )
        )
    job.publish_after = timezone.now() + timedelta(seconds=20)
    job.waiting_for = None
    job.save(update_fields=["publish_after", "waiting_for"])
    flow.record(
        operation,
        Node.RELAY,
        Node.POSTGRES,
        Action.JOB_UPDATED,
        publish_after=job.publish_after.isoformat(),
        message_id=message_id,
        **fields,
    )
    return True


class Command(BaseCommand):
    help = CommandText.RELAY

    def handle(self, *args, **options):
        try:
            asyncio.run(self._run())
        except (asyncio.CancelledError, KeyboardInterrupt):
            pass

    async def _run(self):
        log_event(log, logging.INFO, *Events.RELAY_STARTED)
        loop = asyncio.get_running_loop()
        loop.add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
        publish = async_to_sync(_publish_job)
        publish_next = sync_to_async(publish_one)
        close_connections = sync_to_async(close_old_connections)
        try:
            while True:
                try:
                    await close_connections()
                    if not await publish_next(publish):
                        await asyncio.sleep(0.4)
                except PublishFailed:
                    await asyncio.sleep(2)
                except Exception as error:
                    log_event(
                        log,
                        logging.ERROR,
                        *Events.RELAY_ITERATION_FAILED,
                        exc_info=True,
                    )
                    sentry_sdk.capture_exception(error)
                    await asyncio.sleep(2)
        finally:
            loop.remove_signal_handler(signal.SIGTERM)
            await rabbit_client.close()
            log_event(log, logging.INFO, *Events.RELAY_STOPPED)
