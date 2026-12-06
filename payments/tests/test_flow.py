import hashlib
import hmac
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import Mock, patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connections
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from redis.exceptions import ConnectionError as RedisConnectionError
from rest_framework.test import APIClient

from payments import services
from payments.gateway import Result
from payments.management.commands.relay import publish_one
from payments.models import Entry, Job, Payment, Profile, Receipt, Role, State
from payments.tasks import consume


def account(username, role):
    user = get_user_model().objects.create_user(username=username, password="lab-test-password")
    return Profile.objects.create(user=user, display_name=username, role=role)


def current(payment, kind):
    return Job.objects.get(payment=payment, done=False, kind=kind)


class PaymentFixtures(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.buyer = account("buyer", Role.BUYER)
        cls.merchant = account("merchant", Role.MERCHANT)

    def order(self):
        return services.create_payment("order-1", 12500, "RUB", "success", buyer=self.buyer, merchant=self.merchant)[0]


class APIContracts(PaymentFixtures):
    def setUp(self):
        self.api = APIClient()
        self.api.force_login(self.buyer.user)
        self.payload = {"amount": 12500, "currency": "RUB", "scenario": "timeout", "merchant_id": self.merchant.pk}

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

    @patch("payments.views.cache.get", side_effect=RedisConnectionError())
    def test_panel_without_redis(self, _cache_get):
        payment = self.order()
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
        self.api.logout()
        payment, event = self.order(), uuid.uuid4()
        self.assertEqual(self.hook(payment, event, valid=False).status_code, 403)
        self.assertEqual(self.hook(payment, event, age=310).status_code, 403)
        self.assertEqual(self.hook(payment, event, amount=1).status_code, 409)
        self.assertFalse(Receipt.objects.exists())

    def test_duplicate_and_conflicting_final(self):
        payment, event = self.order(), uuid.uuid4()
        self.assertFalse(self.hook(payment, event).data["duplicate"])
        self.assertTrue(self.hook(payment, event).data["duplicate"])
        with self.assertLogs("payments.flow", level="ERROR"):
            self.assertEqual(self.hook(payment, uuid.uuid4(), state="declined").status_code, 409)
        self.assertFalse(self.hook(payment, uuid.uuid4()).data["duplicate"])
        self.assertEqual(Receipt.objects.get(pk=event).deliveries, 2)
        self.assertEqual(Receipt.objects.count(), 2)
        self.assertEqual(payment.entries.filter(state=State.SUCCEEDED).count(), 1)

    def test_webhook_cannot_change_declined_payment_to_succeeded(self):
        payment = self.order()
        self.assertEqual(self.hook(payment, uuid.uuid4(), state=State.DECLINED).status_code, 200)
        payment.refresh_from_db()
        generation = payment.generation
        jobs = Job.objects.filter(payment=payment).order_by("pk").values_list("pk", "done")
        original_jobs = list(jobs)
        event = uuid.uuid4()

        with self.assertLogs("payments.flow", level="ERROR") as logs:
            response = self.hook(payment, event, state=State.SUCCEEDED)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["detail"], "Противоречащий финальный статус")
        self.assertEqual(len(logs.records), 1)
        self.assertIn(f"payment={payment.pk} generation={generation} from_state=declined to_state=succeeded",
                      logs.output[0])
        self.assertEqual(logs.records[0].event, "invalid_payment_transition")
        self.assertEqual(logs.records[0].payment_id, str(payment.pk))
        self.assertEqual(logs.records[0].generation, generation)
        self.assertFalse(Receipt.objects.filter(pk=event).exists())
        payment.refresh_from_db()
        self.assertEqual((payment.state, payment.generation), (State.DECLINED, generation))
        self.assertEqual(list(payment.entries.order_by("pk").values_list("state", flat=True)),
                         [State.PENDING, State.DECLINED])
        self.assertEqual(list(jobs.all()), original_jobs)


class DurableFlow(PaymentFixtures):
    def test_atomic_creation_rolls_back(self):
        with patch("payments.services.schedule", side_effect=RuntimeError), self.assertRaises(RuntimeError):
            self.order()
        self.assertFalse(Payment.objects.exists())
        self.assertFalse(Entry.objects.exists())
        self.assertFalse(Job.objects.exists())

    def test_lost_broker_publish(self):
        self.order()
        with self.assertRaises(OSError):
            publish_one(Mock(side_effect=OSError))
        self.assertEqual(Job.objects.filter(done=False, publish_after__lte=timezone.now()).count(), 2)

    def test_lost_consumer_after_publish(self):
        self.order()
        publish = Mock()
        before = timezone.now()
        self.assertTrue(publish_one(publish))
        job_id = publish.call_args.kwargs["job_id"]
        job = Job.objects.get(pk=job_id)
        self.assertGreaterEqual(job.publish_after, before + timedelta(seconds=20))
        self.assertLessEqual(job.publish_after, timezone.now() + timedelta(seconds=20))
        self.assertFalse(job.done)

        Job.objects.filter(pk=job_id).update(publish_after=timezone.now())
        while publish_one(publish):
            pass
        self.assertEqual(sum(call.kwargs["job_id"] == job_id for call in publish.call_args_list), 2)
        self.assertEqual({call.kwargs["queue_name"] for call in publish.call_args_list}, {"payments", "audit"})

    def test_crashed_worker_and_late_response(self):
        payment = self.order()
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

    def test_worker_cannot_change_declined_payment_to_succeeded(self):
        payment = self.order()
        claimed, action = services.claim(current(payment, "charge").pk)
        services.finish(payment.pk, claimed.generation, action, Result(State.DECLINED, "Отказ PSP"))
        payment.refresh_from_db()
        generation = payment.generation
        self.assertLess(claimed.generation, generation)
        jobs = Job.objects.filter(payment=payment).order_by("pk").values_list("pk", "done")
        original_jobs = list(jobs)

        for response_generation in (claimed.generation, generation):
            with self.subTest(generation=response_generation):
                with self.assertLogs("payments.flow", level="ERROR") as logs, self.assertRaises(services.Conflict):
                    services.finish(payment.pk, response_generation, action, Result(State.SUCCEEDED, "Успех PSP"))
                self.assertIn(f"payment={payment.pk} generation={generation} from_state=declined to_state=succeeded",
                              logs.output[0])

        with self.assertNoLogs("payments.flow", level="ERROR"):
            services.finish(payment.pk, claimed.generation, action, Result(State.DECLINED, "Повтор отказа PSP"))
        payment.refresh_from_db()
        self.assertEqual((payment.state, payment.generation), (State.DECLINED, generation))
        self.assertEqual(list(payment.entries.order_by("pk").values_list("state", flat=True)),
                         [State.PENDING, State.PROCESSING, State.DECLINED])
        self.assertEqual(list(jobs.all()), original_jobs)

    def test_record_rejects_invalid_nonfinal_transition(self):
        payment = self.order()
        with self.assertLogs("payments.flow", level="ERROR"), self.assertRaises(services.Conflict):
            services.record(payment, State.REVIEW, "Недопустимый переход")
        self.assertEqual(payment.state, State.PENDING)
        payment.refresh_from_db()
        self.assertEqual(payment.state, State.PENDING)
        self.assertEqual(list(payment.entries.values_list("state", flat=True)), [State.PENDING])
        self.assertEqual(Job.objects.filter(payment=payment, kind="audit").count(), 1)

    def test_rate_limit_respects_delay(self):
        payment = self.order()
        with patch("payments.gateway.contact", return_value=Result("limited", "429", 15)):
            consume.run(current(payment, "charge").pk)
        self.assertGreater((current(payment, "charge").due-timezone.now()).total_seconds(), 14)

    def test_retries_stop_and_manual_inspection_is_read_only(self):
        payment = self.order()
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
        payment = self.order()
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
        buyer, merchant = account("buyer", Role.BUYER), account("merchant", Role.MERCHANT)

        def submit():
            try:
                barrier.wait(timeout=5)
                payment, _ = services.create_payment("order-1", 12500, "RUB", "success", buyer=buyer, merchant=merchant)
                return payment.pk
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            ids = list(pool.map(lambda _: submit(), range(2)))
        self.assertEqual(ids[0], ids[1])
        self.assertEqual(Job.objects.filter(kind="charge").count(), 1)
