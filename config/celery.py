import logging
import os

from celery import Celery
from celery.signals import setup_logging, worker_ready, worker_shutdown

from infrastructure.messages import Events
from infrastructure.observability import configure_logging, log_event, service_name

log = logging.getLogger(__name__)

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
app = Celery("payments_lab")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()


@setup_logging.connect
def configure_worker_logging(**kwargs):
    configure_logging(service_name("worker"))


@worker_ready.connect
def worker_started(**kwargs):
    log_event(log, logging.INFO, *Events.WORKER_READY)


@worker_shutdown.connect
def worker_stopping(**kwargs):
    log_event(log, logging.INFO, *Events.WORKER_STOPPING)
