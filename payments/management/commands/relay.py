import logging
import time
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import close_old_connections, transaction
from django.utils import timezone

from payments.models import Job
from payments.tasks import consume

log = logging.getLogger("payments.relay")


@transaction.atomic
def publish_one():
    now = timezone.now()
    job = (Job.objects.select_for_update(skip_locked=True)
           .filter(done=False, due__lte=now, publish_after__lte=now)
           .order_by("publish_after", "pk").first())
    if job is None:
        return False
    consume.apply_async(args=[job.pk], queue="audit" if job.kind == "audit" else "payments", retry=False)
    job.publish_after = timezone.now() + timedelta(seconds=20)
    job.save(update_fields=["publish_after"])
    return True


class Command(BaseCommand):
    help = "Доставляет готовые команды outbox в RabbitMQ"

    def handle(self, *args, **options):
        while True:
            try:
                close_old_connections()
                if not publish_one():
                    time.sleep(0.4)
            except Exception:
                log.exception("Ошибка публикации outbox")
                time.sleep(2)
