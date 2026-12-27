from datetime import timedelta
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.test import APIClient

from mock_psp import server
from payments import services
from payments.flow_codes import Action
from payments.management.commands.relay import publish_one
from payments.models import Job, Payment, ServiceOutage, TopUp
from payments.tasks import consume

from .test_flow import PaymentFixtures, amounts, current
from .test_topups import LocalPSP

URL = "/api/service-faults/"


def rule(service, mode="before", duration=30):
    return dict(service=service, mode=mode, duration_seconds=duration)


class OutageFixtures(PaymentFixtures):
    def setUp(self):
        super().setUp()
        self.api = APIClient()
        self.api.force_login(self.buyer.user)
        self.now = timezone.now() + timedelta(minutes=1)
        self.enterContext(
            patch("django.utils.timezone.now", side_effect=lambda: self.now)
        )

    def advance(self, seconds):
        self.now += timedelta(seconds=seconds)

    def change(self, *rules, restore=()):
        response = self.api.post(
            URL, {"faults": rules, "restore": restore}, format="json"
        )
        self.assertEqual(response.status_code, 200, response.data)
        return {r["service"]: r for r in response.data["faults"]}

    def order(self, kind, key, provider="wise", reserve=("skrill", "paypal"), **extra):
        data = dict(
            amount=100,
            currency="RUB",
            provider=provider,
            fallback_providers=reserve,
            **extra,
        )
        if kind == "payments":
            data["merchant_id"] = self.merchant.pk
        return self.api.post(
            f"/api/{kind}/", data, format="json", HTTP_IDEMPOTENCY_KEY=key
        )


class OutageAPI(OutageFixtures):
    def test_ownership_and_batch_validation(self):
        client = APIClient()
        self.assertEqual(client.get(URL).status_code, 403)
        client.force_login(self.merchant.user)
        self.assertEqual(
            client.post(URL, {"faults": [rule("web")]}, format="json").status_code, 403
        )
        for invalid in (
            rule("web", duration=0),
            rule("worker", duration=86401),
            rule("mock", duration=1.5),
            rule("wise", "oops"),
            rule("wrong"),
            rule("redis"),
        ):
            response = self.api.post(
                URL, {"faults": [rule("redis"), invalid]}, format="json"
            )
            self.assertEqual(response.status_code, 400, response.data)
            self.assertFalse(ServiceOutage.objects.exists())
        self.assertEqual(
            self.api.post(
                URL, {"faults": [rule("redis")], "restore": ["redis"]}, format="json"
            ).status_code,
            400,
        )
        for reserve in (("wise",), ("mock", "mock"), ("crypto",), ("fake",)):
            self.assertEqual(
                self.order("payments", "test", reserve=reserve).status_code, 400
            )
        self.assertEqual(
            self.order(
                "topups",
                "x",
                provider="crypto",
                crypto_asset="BTC",
                crypto_network="bitcoin",
            ).status_code,
            400,
        )

    def test_timers_are_shared_with_own_sessions_and_isolated_from_admin(self):
        state = self.change(rule("web", duration=10), rule("postgres", duration=3))
        self.advance(2)
        self.assertEqual(state, self.change(rule("web", duration=10)))
        second = APIClient()
        second.force_login(self.buyer.user)
        self.assertEqual(len(second.get(URL).data["faults"]), 2)
        for kind in ("topups", "payments"):
            blocked = self.order(kind, "test")
            self.assertEqual(blocked.status_code, 503)
            self.assertEqual(blocked["Retry-After"], "8")
        self.assertFalse(Job.objects.exists())
        admin = get_user_model().objects.create_superuser("operator")
        self.api.force_login(admin)
        self.assertFalse(self.api.get(URL).data["faults"])
        self.assertEqual(
            self.order("topups", "admin", buyer_id=self.buyer.pk).status_code, 201
        )
        self.assertEqual(TopUp.objects.get().initiated_by_id, admin.pk)
        self.api = second
        self.advance(1)
        self.assertEqual(
            [r["service"] for r in second.get(URL).data["faults"]], ["web"]
        )
        self.advance(7)
        self.assertEqual(self.order("payments", "test").status_code, 201)
        self.assertEqual(self.order("topups", "test").status_code, 201)
        self.assertFalse(second.get(URL).data["faults"])

    def test_after_starts_only_on_acceptance_and_never_double_reserves(self):
        self.change(rule("web", "after", 10), rule("postgres", "after", 4))
        self.advance(20)
        self.assertEqual(
            self.order("payments", "bad", scenario="wrong").status_code, 400
        )
        self.assertTrue(
            all(r["available_at"] is None for r in self.api.get(URL).data["faults"])
        )
        first = self.order("payments", "pay")
        self.assertEqual(first.status_code, 503)
        self.assertEqual(first["Retry-After"], "10")
        self.assertEqual(amounts(self.buyer), (24900, 100))
        self.advance(6)
        self.assertEqual(self.order("topups", "another").status_code, 503)
        self.assertEqual(self.order("payments", "pay").status_code, 503)
        self.advance(4)
        replay = self.order("payments", "pay")
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(first.data["operation_id"], replay.data["id"])
        self.assertEqual(Payment.objects.count(), 1)
        self.assertEqual(amounts(self.buyer), (24900, 100))

    def test_admin_failures_follow_initiator_not_the_selected_buyer(self):
        self.api.force_login(get_user_model().objects.create_superuser("operator"))
        self.change(rule("worker", duration=15))
        admin = self.order("topups", "admin", buyer_id=self.buyer.pk)
        self.api.force_login(self.buyer.user)
        own = self.order("topups", "own")
        job = TopUp.objects.get(pk=admin.data["id"]).job
        consume.run(job.pk)
        job.refresh_from_db()
        self.assertEqual(job.publish_after, self.now + timedelta(seconds=15))
        with patch("payments.tasks.topups.execute") as execute:
            consume.run(TopUp.objects.get(pk=own.data["id"]).job.pk)
        execute.assert_called_once()


class Routing(LocalPSP, OutageFixtures):
    def setUp(self):
        LocalPSP.setUp(self)
        OutageFixtures.setUp(self)

    def test_known_non_delivery_routes_both_operations_and_preserves_key(self):
        self.change(rule("wise", duration=30), rule("skrill", duration=10))
        for kind, model in (("payments", Payment), ("topups", TopUp)):
            first = self.order(kind, "same")
            self.assertEqual(first.status_code, 201, first.data)
            op = model.objects.get(pk=first.data["id"])
            job = current(op, "charge") if kind == "payments" else op.job
            with self.captureOnCommitCallbacks(execute=True):
                consume.run(job.pk)
            op.refresh_from_db()
            self.assertEqual(op.provider, "paypal")
            self.assertEqual(op.requested_provider, "wise")
            self.assertEqual(
                op.flow_events.filter(action=Action.PROVIDER_SWITCH).count(), 1
            )
            self.assertEqual(
                set(
                    op.flow_events.filter(action=Action.SERVICE_FAULT).values_list(
                        "data__fault_service", flat=True
                    )
                ),
                {"wise", "skrill"},
            )
            replay = self.order(kind, "same")
            self.assertEqual(
                (replay.status_code, replay.data["provider"]), (200, "paypal")
            )
            self.assertEqual(
                self.order(kind, "same", reserve=("paypal", "skrill")).status_code, 409
            )
            if kind == "topups":
                consume.run(job.pk)
                ledger = server.lookup_topup(str(op.pk))[1]
            else:
                ledger = server.lookup(str(op.pk))[1]
                self.assertEqual(ledger["debits"], 1)
            self.assertEqual((ledger["provider"], ledger["posts"]), ("paypal", 1))
        self.assertEqual(amounts(self.buyer), (25000, 0))
        self.advance(10)
        second = self.order("topups", "second")
        order = TopUp.objects.get(pk=second.data["id"])
        consume.run(order.job.pk)
        order.refresh_from_db()
        self.assertEqual(order.provider, "skrill")
        self.advance(20)
        third = self.order("payments", "third")
        payment = Payment.objects.get(pk=third.data["id"])
        consume.run(current(payment, "charge").pk)
        payment.refresh_from_db()
        self.assertEqual(payment.provider, "wise")

    def test_lost_reply_pins_first_provider_while_next_order_uses_backup(self):
        self.change(rule("wise", "after", 40))
        first = TopUp.objects.get(pk=self.order("topups", "first").data["id"])
        self.advance(60)
        consume.run(first.job.pk)
        self.assertEqual(server.lookup_topup(str(first.pk))[1]["provider"], "wise")
        self.assertEqual(amounts(self.buyer), (25000, 0))
        self.assertEqual(
            ServiceOutage.objects.get().available_at, self.now + timedelta(seconds=40)
        )
        consume.run(first.job.pk)
        first.refresh_from_db()
        self.assertEqual((first.job.kind, first.provider), ("verify", "wise"))
        self.assertEqual(first.job.publish_after, self.now + timedelta(seconds=40))
        second = Payment.objects.get(pk=self.order("payments", "second").data["id"])
        consume.run(current(second, "charge").pk)
        second.refresh_from_db()
        self.assertEqual((second.provider, second.state), ("skrill", "succeeded"))
        self.advance(39)
        consume.run(first.job.pk)
        self.assertEqual(amounts(self.buyer), (24900, 0))
        self.advance(1)
        consume.run(first.job.pk)
        consume.run(first.job.pk)
        first.refresh_from_db()
        self.assertEqual((first.state, first.provider), ("succeeded", "wise"))
        self.assertEqual(server.lookup_topup(str(first.pk))[1]["posts"], 1)
        self.assertEqual(amounts(self.buyer), (25000, 0))

    def test_lost_payment_confirmation_does_not_exhaust_reconciliation_limit(self):
        self.change(rule("wise", "after", 120))
        payment = Payment.objects.get(pk=self.order("payments", "pay").data["id"])
        consume.run(current(payment, "charge").pk)
        check = current(payment, "check")
        for _ in range(9):
            self.advance(10)
            services.reconcile(payment.pk)
            consume.run(check.pk)
        payment.refresh_from_db()
        self.assertEqual(
            (payment.state, payment.provider, payment.checks), ("unknown", "wise", 0)
        )
        self.advance(30)
        consume.run(check.pk)
        payment.refresh_from_db()
        self.assertEqual(
            (payment.state, payment.provider, payment.charges), ("succeeded", "wise", 1)
        )
        self.assertEqual(server.lookup(str(payment.pk))[1]["debits"], 1)
        self.assertEqual(amounts(self.merchant), (100, 0))

    def test_all_down_waits_for_first_recovery_or_manual_restore(self):
        self.change(
            rule("wise", duration=90),
            rule("skrill", duration=40),
            rule("paypal", duration=60),
        )
        for key in ("a", "b"):
            order = TopUp.objects.get(pk=self.order("topups", key).data["id"])
            consume.run(order.job.pk)
            order.refresh_from_db()
            self.assertEqual(order.job.publish_after, self.now + timedelta(seconds=40))
            self.assertFalse(order.provider_locked)
            self.assertEqual(server.lookup_topup(str(order.pk))[0], 404)
        self.change(restore=["paypal"])
        order.refresh_from_db()
        self.assertLessEqual(order.job.publish_after, self.now)
        consume.run(order.job.pk)
        order.refresh_from_db()
        self.assertEqual(order.provider, "paypal")
        self.advance(40)
        other = TopUp.objects.get(key="a")
        consume.run(other.job.pk)
        other.refresh_from_db()
        self.assertEqual(other.provider, "skrill")

    def test_outbox_steps_do_not_mask_each_other_or_restart_deadlines(self):
        self.change(
            rule("relay", duration=3),
            rule("rabbit", "after", 20),
            rule("worker", "after", 6),
            rule("wise", duration=35),
        )
        order = TopUp.objects.get(pk=self.order("topups", "combo").data["id"])
        publish = Mock(return_value="msg")
        self.assertTrue(publish_one(publish))
        self.assertFalse(publish.called)
        self.advance(3)
        self.assertTrue(publish_one(publish))
        self.assertEqual(publish.call_count, 1)
        consume.run(order.job.pk)
        self.advance(6)
        self.assertTrue(publish_one(publish))
        self.assertEqual(publish.call_count, 1)
        order.refresh_from_db()
        self.assertEqual(order.job.publish_after, self.now + timedelta(seconds=14))
        self.advance(14)
        self.assertTrue(publish_one(publish))
        self.assertEqual(publish.call_count, 2)
        consume.run(order.job.pk)
        consume.run(order.job.pk)
        order.refresh_from_db()
        self.assertEqual((order.state, order.provider), ("succeeded", "skrill"))
        self.assertEqual(amounts(self.buyer), (25100, 0))
