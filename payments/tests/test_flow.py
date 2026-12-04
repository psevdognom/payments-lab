import hashlib
import hmac
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from django.conf import settings
from django.db import connections
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from redis.exceptions import ConnectionError as RedisConnectionError
from rest_framework.test import APIClient

from payments import services
from payments.gateway import Result
from payments.management.commands.relay import publish_one
from payments.models import Entry, Job, Payment, Receipt, State
from payments.tasks import consume


def order(key="order-1"):
    return services.create_payment(key, 12500, "RUB", "success")[0]


def current(payment, kind):
    return Job.objects.get(payment=payment, done=False, kind=kind)


class APIContracts(TestCase):
    def setUp(self):
        self.api = APIClient()
        self.payload = {"amount": 12500, "currency": "RUB", "scenario": "timeout"}

    def post(self, key="order-1"):
        return self.api.post("/api/payments/", self.payload, format="json", HTTP_IDEMPOTENCY_KEY=key)

    def test_replay_and_conflict(self):
        first = self.post()
        self.assertEqual(first.status_code, 201)
        again = self.post()
        self.assertEqual((again.status_code, again.data["id"]), (200, first.data["id"]))
        self.payload["amount"] += 1
        self.assertEqual(self.post().status_code, 409)
        self.assertEqual(Job.objects.filter(kind="charge").count(), 1)

    def test_invalid_amount_currency_key(self):
        self.assertEqual(self.post("").status_code, 400)
        self.payload["amount"] = 0
        self.assertEqual(self.post().status_code, 400)
        self.payload.update(amount=100, currency="ZZZ")
        self.assertEqual(self.post().status_code, 400)
        self.assertFalse(Payment.objects.exists())

    @patch("payments.views.cache", side_effect=RedisConnectionError())
    def test_panel_without_redis(self, _cache):
        payment = order()
        response = self.api.get("/")
        self.assertContains(response, "Управление платежами")
        self.assertContains(response, str(payment.pk))

    def hook(self, payment, event_id, state="succeeded", valid=True, age=0, amount=12500):
        body = json.dumps({"payment_id": str(payment.pk), "event_id": str(event_id),
                           "amount": amount, "currency": "RUB", "state": state}).encode()
        stamp = str(int(time.time()) - age)
        signature = hmac.new(settings.WEBHOOK_SECRET.encode(), stamp.encode()+b"."+body, hashlib.sha256).hexdigest()
        return self.api.generic("POST", "/api/webhooks/psp/", body, content_type="application/json",
                                HTTP_X_TIMESTAMP=stamp, HTTP_X_SIGNATURE=signature if valid else "invalid")

    def test_webhook_authentication(self):
        payment, event = order(), uuid.uuid4()
        self.assertEqual(self.hook(payment, event, valid=False).status_code, 403)
        self.assertEqual(self.hook(payment, event, age=310).status_code, 403)
        self.assertEqual(self.hook(payment, event, amount=1).status_code, 409)
        self.assertFalse(Receipt.objects.exists())

    def test_duplicate_and_conflicting_final(self):
        payment, event = order(), uuid.uuid4()
        self.assertFalse(self.hook(payment, event).data["duplicate"])
        self.assertTrue(self.hook(payment, event).data["duplicate"])
        self.assertEqual(self.hook(payment, uuid.uuid4(), state="declined").status_code, 409)
        self.assertEqual(Receipt.objects.get().deliveries, 2)
        self.assertEqual(payment.entries.filter(state=State.SUCCEEDED).count(), 1)


class DurableFlow(TestCase):
    def test_atomic_creation_rolls_back(self):
        with patch("payments.services.schedule", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            order()
        self.assertFalse(Payment.objects.exists())
        self.assertFalse(Entry.objects.exists())
        self.assertFalse(Job.objects.exists())

    def test_lost_broker_publish(self):
        order()
        with patch("payments.tasks.consume.apply_async", side_effect=OSError), self.assertRaises(OSError):
            publish_one()
        self.assertEqual(Job.objects.filter(done=False, publish_after__lte=timezone.now()).count(), 2)

    def test_lost_consumer_after_publish(self):
        order()
        with patch("payments.tasks.consume.apply_async") as send:
            self.assertTrue(publish_one())
            job_id = send.call_args.kwargs["args"][0]
            Job.objects.filter(pk=job_id).update(publish_after=timezone.now())
            while publish_one():
                pass
            self.assertEqual(sum(call.kwargs["args"] == [job_id] for call in send.call_args_list), 2)

    def test_crashed_worker_and_late_response(self):
        payment = order()
        first, _ = services.claim(current(payment, "charge").pk)
        recovery = current(payment, "check")
        self.assertIsNone(services.claim(recovery.pk))
        Job.objects.filter(pk=recovery.pk).update(due=timezone.now())
        with patch("payments.gateway.contact", return_value=Result("succeeded", "Найдена операция")) as contact:
            consume.run(recovery.pk)
            consume.run(recovery.pk)
        self.assertEqual(contact.call_count, 1)
        services.finish(payment.pk, first.generation, "charge", Result("unknown", "Опоздавший ответ"))
        payment.refresh_from_db()
        self.assertEqual((payment.state, payment.charges, payment.checks), (State.SUCCEEDED, 1, 1))

    def test_rate_limit_respects_delay(self):
        payment = order()
        with patch("payments.gateway.contact", return_value=Result("limited", "429", 15)):
            consume.run(current(payment, "charge").pk)
        self.assertGreater((current(payment, "charge").due-timezone.now()).total_seconds(), 14)

    def test_retries_stop_and_manual_inspection_is_read_only(self):
        payment = order()
        for attempt in range(services.MAX_CHARGES):
            job = current(payment, "charge")
            Job.objects.filter(pk=job.pk).update(due=timezone.now())
            with patch("payments.gateway.contact", return_value=Result("limited", "429")):
                consume.run(job.pk)
        payment.refresh_from_db()
        self.assertEqual(payment.state, State.REVIEW)
        services.reconcile(payment.pk)
        with patch("payments.gateway.contact", return_value=Result("missing", "404")):
            consume.run(current(payment, "inspect").pk)
        payment.refresh_from_db()
        self.assertEqual((payment.state, payment.charges), (State.REVIEW, services.MAX_CHARGES))
        self.assertFalse(Job.objects.filter(payment=payment, done=False, kind="charge").exists())

    def test_audit_down_preserves_entry_for_redelivery(self):
        payment = order()
        job = current(payment, "audit")
        with patch("payments.tasks.audit_client", side_effect=OSError), self.assertRaises(OSError):
            consume.run(job.pk)
        job.refresh_from_db()
        self.assertFalse(job.done)
        with patch("payments.tasks.audit_client") as client:
            consume.run(job.pk)
            consume.run(job.pk)
        sink = client.return_value.payments.audit.update_one
        self.assertEqual(sink.call_count, 1)
        self.assertEqual(sink.call_args.args[0], {"_id": job.entry_id})


class ConcurrentCreation(TransactionTestCase):
    def test_two_clients_one_payment_one_command(self):
        barrier = Barrier(2)

        def submit():
            try:
                barrier.wait(timeout=5)
                return order().pk
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            ids = list(pool.map(lambda _: submit(), range(2)))
        self.assertEqual(ids[0], ids[1])
        self.assertEqual(Job.objects.filter(kind="charge").count(), 1)
