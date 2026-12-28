import hashlib
import hmac
import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from io import StringIO
from threading import Barrier
from unittest.mock import Mock, patch

import requests
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connections
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from redis.exceptions import ConnectionError as RedisConnectionError
from rest_framework.test import APIClient

from payments import balances, services
from payments.gateway import Result
from payments.management.commands.relay import publish_one
from payments.management.commands.smoke import early_webhook_complete
from payments.models import (
    AccountBalance,
    Entry,
    Job,
    Payment,
    Profile,
    Receipt,
    Role,
    State,
)
from payments.provider_codes import Outcome
from payments.statuses import JobKind
from payments.tasks import consume


def account(username, role):
    user = get_user_model().objects.create_user(
        username=username, password="lab-test-password"
    )
    return Profile.objects.create(user=user, display_name=username, role=role)


def current(payment, kind):
    return Job.objects.get(payment=payment, done=False, kind=kind)


def amounts(profile, currency="RUB"):
    return AccountBalance.objects.values_list("available", "reserved").get(
        profile=profile, currency=currency
    )


class PaymentFixtures(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.buyer = account("buyer", Role.BUYER)
        cls.merchant = account("merchant", Role.MERCHANT)
        balances.fund(cls.buyer, "RUB", 25000)
        balances.fund(cls.buyer, "USD", 25000)

    def order(self):
        return services.create_payment(
            "order-1", 12500, "RUB", "success", buyer=self.buyer, merchant=self.merchant
        )[0]


class APIContracts(PaymentFixtures):
    def setUp(self):
        self.api = APIClient()
        self.api.force_login(self.buyer.user)
        self.payload = {
            "amount": 12500,
            "currency": "RUB",
            "scenario": "timeout",
            "merchant_id": self.merchant.pk,
        }

    def post(self, key="order-1"):
        return self.api.post(
            "/api/payments/", self.payload, format="json", HTTP_IDEMPOTENCY_KEY=key
        )

    def test_two_webhooks_before_timeout(self):
        self.payload["scenario"] = "early_webhook"
        payment_id = self.post().data["id"]
        payment = Payment.objects.get(pk=payment_id)
        event = dict(
            event_id=uuid.uuid4(),
            payment_id=payment.pk,
            amount=payment.amount,
            currency=payment.currency,
            state=State.SUCCEEDED,
        )

        def delayed_charge(*args, **kwargs):
            self.assertTrue(services.accept_event(event))
            self.assertFalse(services.accept_event(event))
            raise requests.ReadTimeout()

        with self.captureOnCommitCallbacks(execute=True), patch(
            "payments.gateway.requests.post", side_effect=delayed_charge
        ):
            services.execute(current(payment, JobKind.CHARGE).pk)
        self.assertEqual(amounts(self.buyer), (12500, 0))
        self.assertEqual(amounts(self.merchant), (12500, 0))
        balances.fund(self.buyer, "RUB", 500)
        url = f"/api/payments/{payment.pk}/"
        detail = self.api.get(url).data
        self.assertTrue(early_webhook_complete(payment.pk, detail))
        self.assertEqual(
            (detail["state"], detail["charges"], detail["checks"]),
            (State.SUCCEEDED, 1, 0),
        )
        self.assertEqual([hook["deliveries"] for hook in detail["webhooks"]], [2])
        paid = [row for row in detail["history"] if row["state"] == State.SUCCEEDED]
        self.assertEqual([row["buyer_balance_after"] for row in paid], ["12500"])
        self.api.force_login(self.merchant.user)
        history = self.api.get(url).data["history"]
        self.assertFalse(any("buyer_balance_after" in row for row in history))

    def test_replay_and_conflict(self):
        first = self.post()
        self.assertEqual(first.status_code, 201)
        again = self.post()
        self.assertEqual((again.status_code, again.data["id"]), (200, first.data["id"]))
        self.payload["amount"] += 1
        self.assertEqual(self.post().status_code, 409)
        self.assertEqual(Job.objects.filter(kind=JobKind.CHARGE).count(), 1)
        self.assertEqual(amounts(self.buyer), (12500, 12500))

    def test_insufficient_funds_retry_and_replay_after_exhausting_balance(self):
        self.payload["amount"] = 25001
        response = self.post()
        self.assertEqual(
            (response.status_code, response.data["code"]), (409, "insufficient_funds")
        )
        self.assertFalse(Payment.objects.exists())
        self.assertFalse(Entry.objects.exists())
        self.assertFalse(Job.objects.exists())
        self.assertEqual(amounts(self.buyer), (25000, 0))

        balances.fund(self.buyer, "RUB", 1)
        first = self.post()
        self.assertEqual(first.status_code, 201)
        again = self.post()
        self.assertEqual((again.status_code, again.data["id"]), (200, first.data["id"]))
        self.assertEqual(amounts(self.buyer), (0, 25001))
        self.assertEqual(amounts(self.buyer, "USD"), (25000, 0))
        self.payload["scenario"] = "decline"
        conflict = self.post()
        self.assertEqual(
            (conflict.status_code, conflict.data["code"]), (409, "idempotency_conflict")
        )

    def test_balances_are_scoped_to_the_session(self):
        self.order()
        response = self.api.get("/api/balances/")
        self.assertEqual(response.status_code, 200)
        rub = {"currency": "RUB", "available": "12500", "reserved": "12500"}
        self.assertIn(rub, response.data)
        self.assertIn(
            {"currency": "EUR", "available": "0", "reserved": "0"}, response.data
        )
        self.api.force_login(self.merchant.user)
        self.assertNotIn(
            rub, self.api.get("/api/balances/?profile=" + str(self.buyer.pk)).data
        )
        self.api.logout()
        self.assertEqual(self.api.get("/api/balances/").status_code, 403)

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
        response = self.api.get("/api/panel/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["total"], 1)
        self.assertTrue(response.data["can_create"])
        self.assertEqual(self.api.get("/api/payments/").data[0]["id"], str(payment.pk))

    def hook(
        self, payment, event_id, state=State.SUCCEEDED, valid=True, age=0, amount=12500
    ):
        body = json.dumps(
            {
                "payment_id": str(payment.pk),
                "event_id": str(event_id),
                "amount": amount,
                "currency": "RUB",
                "state": state,
            }
        ).encode()
        stamp = str(int(time.time()) - age)
        signature = hmac.new(
            settings.WEBHOOK_SECRET.encode(),
            stamp.encode() + b"." + body,
            hashlib.sha256,
        ).hexdigest()
        return self.api.generic(
            "POST",
            "/api/webhooks/psp/",
            body,
            content_type="application/json",
            HTTP_X_TIMESTAMP=stamp,
            HTTP_X_SIGNATURE=signature if valid else "invalid",
        )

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
            self.assertEqual(
                self.hook(payment, uuid.uuid4(), state=State.DECLINED).status_code, 409
            )
        self.assertFalse(self.hook(payment, uuid.uuid4()).data["duplicate"])
        self.assertEqual(Receipt.objects.get(pk=event).deliveries, 2)
        self.assertEqual(Receipt.objects.count(), 2)
        self.assertEqual(payment.entries.filter(state=State.SUCCEEDED).count(), 1)
        self.assertEqual(amounts(self.buyer), (12500, 0))
        self.assertEqual(amounts(self.merchant), (12500, 0))

    def test_webhook_cannot_change_declined_payment_to_succeeded(self):
        payment = self.order()
        self.assertEqual(
            self.hook(payment, uuid.uuid4(), state=State.DECLINED).status_code, 200
        )
        payment.refresh_from_db()
        generation = payment.generation
        jobs = (
            Job.objects.filter(payment=payment).order_by("pk").values_list("pk", "done")
        )
        original_jobs = list(jobs)
        event = uuid.uuid4()

        with self.assertLogs("payments.flow", level="ERROR") as logs:
            response = self.hook(payment, event, state=State.SUCCEEDED)

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["detail"], "Противоречащий финальный статус")
        self.assertEqual(len(logs.records), 1)
        self.assertEqual(logs.records[0].event, "invalid_payment_transition")
        self.assertEqual(logs.records[0].payment_id, str(payment.pk))
        self.assertEqual(logs.records[0].generation, generation)
        self.assertEqual(
            (logs.records[0].from_state, logs.records[0].to_state),
            ("declined", "succeeded"),
        )
        self.assertFalse(Receipt.objects.filter(pk=event).exists())
        payment.refresh_from_db()
        self.assertEqual(
            (payment.state, payment.generation), (State.DECLINED, generation)
        )
        self.assertEqual(
            list(payment.entries.order_by("pk").values_list("state", flat=True)),
            [State.PENDING, State.DECLINED],
        )
        self.assertEqual(list(jobs.all()), original_jobs)


class DurableFlow(PaymentFixtures):
    def test_atomic_creation_rolls_back(self):
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            with patch(
                "payments.services.schedule", side_effect=RuntimeError
            ), self.assertRaises(RuntimeError):
                self.order()
        self.assertEqual(callbacks, [])
        self.assertFalse(Payment.objects.exists())
        self.assertFalse(Entry.objects.exists())
        self.assertFalse(Job.objects.exists())
        self.assertEqual(amounts(self.buyer), (25000, 0))

    def test_committed_creation_has_structured_transition(self):
        with self.assertLogs(
            "payments.flow", level="INFO"
        ) as logs, self.captureOnCommitCallbacks(execute=True):
            payment = self.order()
        (record,) = logs.records
        self.assertEqual(
            (record.event, record.payment_id, record.state),
            ("payment_transition", str(payment.pk), State.PENDING),
        )

    def test_funding_command_credits_a_buyer(self):
        stdout = StringIO()
        call_command("fund_lab_account", "buyer", "EUR", "15000", stdout=stdout)
        self.assertIn("15000", stdout.getvalue())
        self.assertEqual(amounts(self.buyer, "EUR"), (15000, 0))
        with self.assertRaises(CommandError):
            call_command("fund_lab_account", "buyer", "EUR", "-1")
        with self.assertRaises(CommandError):
            call_command("fund_lab_account", "merchant", "EUR", "15000")
        self.assertEqual(amounts(self.buyer, "EUR"), (15000, 0))

    def test_lost_broker_publish(self):
        self.order()
        with self.assertRaises(OSError):
            publish_one(Mock(side_effect=OSError))
        self.assertEqual(
            Job.objects.filter(done=False, publish_after__lte=timezone.now()).count(), 2
        )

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
        self.assertEqual(
            sum(call.kwargs["job_id"] == job_id for call in publish.call_args_list), 2
        )
        self.assertEqual(
            {call.kwargs["queue_name"] for call in publish.call_args_list},
            {"payments", "audit"},
        )

    def test_crashed_worker_and_late_response(self):
        payment = self.order()
        first, _ = services.claim(current(payment, JobKind.CHARGE).pk)
        recovery = current(payment, JobKind.CHECK)
        self.assertIsNone(services.claim(recovery.pk))
        Job.objects.filter(pk=recovery.pk).update(due=timezone.now())
        with patch(
            "payments.gateway.contact",
            return_value=Result(Outcome.SUCCEEDED, "Найдена операция"),
        ) as contact:
            consume.run(recovery.pk)
            consume.run(recovery.pk)
        self.assertEqual(contact.call_count, 1)
        services.finish(
            payment.pk,
            first.generation,
            JobKind.CHARGE,
            Result(Outcome.UNKNOWN, "Опоздавший ответ"),
        )
        payment.refresh_from_db()
        self.assertEqual(
            (payment.state, payment.charges, payment.checks), (State.SUCCEEDED, 1, 1)
        )
        self.assertEqual(amounts(self.buyer), (12500, 0))
        self.assertEqual(amounts(self.merchant), (12500, 0))

    def test_worker_cannot_change_declined_payment_to_succeeded(self):
        payment = self.order()
        claimed, action = services.claim(current(payment, JobKind.CHARGE).pk)
        services.finish(
            payment.pk,
            claimed.generation,
            action,
            Result(Outcome.DECLINED, "Отказ PSP"),
        )
        payment.refresh_from_db()
        generation = payment.generation
        self.assertLess(claimed.generation, generation)
        jobs = (
            Job.objects.filter(payment=payment).order_by("pk").values_list("pk", "done")
        )
        original_jobs = list(jobs)

        for response_generation in (claimed.generation, generation):
            with self.subTest(generation=response_generation):
                with self.assertLogs(
                    "payments.flow", level="ERROR"
                ) as logs, self.assertRaises(services.Conflict):
                    services.finish(
                        payment.pk,
                        response_generation,
                        action,
                        Result(Outcome.SUCCEEDED, "Успех PSP"),
                    )
                record = logs.records[0]
                self.assertEqual(
                    (record.payment_id, record.generation),
                    (str(payment.pk), generation),
                )
                self.assertEqual(
                    (record.from_state, record.to_state), ("declined", "succeeded")
                )

        with self.assertNoLogs("payments.flow", level="ERROR"):
            services.finish(
                payment.pk,
                claimed.generation,
                action,
                Result(Outcome.DECLINED, "Повтор отказа PSP"),
            )
        payment.refresh_from_db()
        self.assertEqual(
            (payment.state, payment.generation), (State.DECLINED, generation)
        )
        self.assertEqual(
            list(payment.entries.order_by("pk").values_list("state", flat=True)),
            [State.PENDING, State.PROCESSING, State.DECLINED],
        )
        self.assertEqual(list(jobs.all()), original_jobs)
        self.assertEqual(amounts(self.buyer), (25000, 0))
        self.assertFalse(AccountBalance.objects.filter(profile=self.merchant).exists())

    def test_historical_payment_finalizes_without_changing_balances(self):
        payment = Payment.objects.create(
            buyer=self.buyer,
            merchant=self.merchant,
            key="historical",
            amount=12500,
            currency="RUB",
            scenario="timeout",
        )
        replay, created = services.create_payment(
            "historical",
            12500,
            "RUB",
            "timeout",
            buyer=self.buyer,
            merchant=self.merchant,
        )
        self.assertEqual((replay.pk, created), (payment.pk, False))
        services.accept_event(
            {
                "event_id": uuid.uuid4(),
                "payment_id": payment.pk,
                "amount": 12500,
                "currency": "RUB",
                "state": State.SUCCEEDED,
            }
        )
        payment.refresh_from_db()
        self.assertEqual(payment.state, State.SUCCEEDED)
        self.assertEqual(amounts(self.buyer), (25000, 0))
        self.assertFalse(AccountBalance.objects.filter(profile=self.merchant).exists())

    def test_record_rejects_invalid_nonfinal_transition(self):
        payment = self.order()
        with self.assertLogs("payments.flow", level="ERROR"), self.assertRaises(
            services.Conflict
        ):
            services.record(payment, State.REVIEW, "Недопустимый переход")
        self.assertEqual(payment.state, State.PENDING)
        payment.refresh_from_db()
        self.assertEqual(payment.state, State.PENDING)
        self.assertEqual(
            list(payment.entries.values_list("state", flat=True)), [State.PENDING]
        )
        self.assertEqual(
            Job.objects.filter(payment=payment, kind=JobKind.AUDIT).count(), 1
        )

    def test_rate_limit_respects_delay(self):
        payment = self.order()
        with patch(
            "payments.gateway.contact", return_value=Result(Outcome.LIMITED, "429", 15)
        ):
            consume.run(current(payment, JobKind.CHARGE).pk)
        self.assertGreater(
            (current(payment, JobKind.CHARGE).due - timezone.now()).total_seconds(), 14
        )

    def test_retries_stop_and_manual_inspection_is_read_only(self):
        payment = self.order()
        for attempt in range(services.MAX_CHARGES):
            job = current(payment, JobKind.CHARGE)
            Job.objects.filter(pk=job.pk).update(due=timezone.now())
            with patch(
                "payments.gateway.contact", return_value=Result(Outcome.LIMITED, "429")
            ):
                consume.run(job.pk)
        payment.refresh_from_db()
        self.assertEqual(payment.state, State.REVIEW)
        services.reconcile(payment.pk)
        with patch(
            "payments.gateway.contact", return_value=Result(Outcome.MISSING, "404")
        ):
            consume.run(current(payment, JobKind.INSPECT).pk)
        payment.refresh_from_db()
        self.assertEqual(
            (payment.state, payment.charges), (State.REVIEW, services.MAX_CHARGES)
        )
        self.assertFalse(
            Job.objects.filter(
                payment=payment, done=False, kind=JobKind.CHARGE
            ).exists()
        )
        self.assertEqual(amounts(self.buyer), (12500, 12500))

    def test_audit_down_preserves_entry_for_redelivery(self):
        payment = self.order()
        job = current(payment, JobKind.AUDIT)
        with patch(
            "payments.tasks.audit_client", side_effect=OSError
        ), self.assertRaises(OSError):
            consume.run(job.pk)
        job.refresh_from_db()
        self.assertFalse(job.done)
        with patch("payments.tasks.audit_client") as client:
            consume.run(job.pk)
            consume.run(job.pk)
        sink = client.return_value.payments.audit.update_one
        self.assertEqual(sink.call_count, 1)
        self.assertEqual(sink.call_args.args[0], {"_id": job.entry_id})


class ConcurrentPayments(TransactionTestCase):
    def setUp(self):
        self.buyer = account("buyer", Role.BUYER)
        self.merchant = account("merchant", Role.MERCHANT)
        balances.fund(self.buyer, "RUB", 12500)

    def race(self, first, second):
        barrier = Barrier(2)

        def run(action):
            try:
                barrier.wait(timeout=5)
                return action()
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            return list(pool.map(run, (first, second)))

    def submit(self, key, merchant):
        return services.create_payment(
            key, 12500, "RUB", "success", buyer=self.buyer, merchant=merchant
        )

    def test_two_clients_one_payment_one_command(self):
        def submit():
            return self.submit("order-1", self.merchant)

        first, second = self.race(submit, submit)
        self.assertEqual(first[0].pk, second[0].pk)
        self.assertEqual(sorted([first[1], second[1]]), [False, True])
        self.assertEqual(amounts(self.buyer), (0, 12500))
        self.assertEqual(Payment.objects.count(), 1)
        self.assertEqual(Job.objects.filter(kind=JobKind.CHARGE).count(), 1)

    def test_first_payment_and_recipient_correction_cannot_both_win(self):
        destination = self.merchant.provider_accounts.create(
            provider="mock",
            label="Shop",
            currency="RUB",
            external_id="original",
            details={"account_id": "original"},
        )
        admin = APIClient()
        admin.force_login(get_user_model().objects.create_superuser(username="admin"))
        buyer = APIClient()
        buyer.force_login(self.buyer.user)
        target = {"merchant_id": self.merchant.pk}

        def correct():
            return admin.patch(
                f"/api/merchant-accounts/{destination.pk}/",
                target | {"currency": "EUR", "details": {"account_id": "corrected"}},
                format="json",
            )

        def pay():
            return buyer.post(
                "/api/payments/",
                target
                | {
                    "amount": 12500,
                    "currency": "RUB",
                    "merchant_account_id": str(destination.pk),
                },
                format="json",
                HTTP_IDEMPOTENCY_KEY="first-use",
            )

        payment, change = self.race(pay, correct)
        destination.refresh_from_db()
        if payment.status_code == 201:
            self.assertEqual(change.status_code, 400)
            self.assertEqual(destination.details["account_id"], "original")
            self.assertEqual(amounts(self.buyer), (0, 12500))
        else:
            self.assertEqual((payment.status_code, change.status_code), (400, 200))
            self.assertFalse(Payment.objects.exists())
            self.assertEqual(destination.details["account_id"], "corrected")
            self.assertEqual(amounts(self.buyer), (12500, 0))

    def test_two_payments_cannot_reserve_the_same_funds(self):
        other_merchant = account("other-merchant", Role.MERCHANT)

        def submit(key, merchant):
            try:
                self.submit(key, merchant)
            except balances.InsufficientFunds:
                return False
            return True

        results = self.race(
            lambda: submit("order-1", self.merchant),
            lambda: submit("order-2", other_merchant),
        )
        self.assertEqual(sorted(results), [False, True])
        self.assertEqual(amounts(self.buyer), (0, 12500))
        self.assertEqual(Payment.objects.count(), 1)
        self.assertEqual(Entry.objects.count(), 1)
        self.assertCountEqual(
            Job.objects.values_list("kind", flat=True), ["charge", "audit"]
        )

    def test_worker_and_webhook_settle_once(self):
        payment, _ = self.submit("order-1", self.merchant)
        claimed, action = services.claim(current(payment, JobKind.CHARGE).pk)
        event = {
            "event_id": uuid.uuid4(),
            "payment_id": payment.pk,
            "amount": payment.amount,
            "currency": payment.currency,
            "state": State.SUCCEEDED,
        }

        self.race(
            lambda: services.finish(
                payment.pk, claimed.generation, action, Result(Outcome.SUCCEEDED, "PSP")
            ),
            lambda: services.accept_event(event),
        )
        self.assertFalse(services.accept_event(event))
        self.assertEqual(amounts(self.buyer), (0, 0))
        self.assertEqual(amounts(self.merchant), (12500, 0))
        self.assertEqual(payment.entries.filter(state=State.SUCCEEDED).count(), 1)
        self.assertEqual(Receipt.objects.get(pk=event["event_id"]).deliveries, 2)
