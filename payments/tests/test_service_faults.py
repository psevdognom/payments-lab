from unittest.mock import Mock, patch

from django.utils import timezone
from rest_framework.test import APIClient

from mock_psp import server
from payments import services, topups
from payments.management.commands.relay import publish_one
from payments.models import Job, Payment, TopUp
from payments.provider_codes import PAYMENT_PROVIDER_LABELS
from payments.tasks import consume

from .test_flow import PaymentFixtures, amounts, current
from .test_topups import LocalPSP


class FaultAPI(PaymentFixtures):
    def setUp(self):
        self.client = APIClient()
        self.client.force_login(self.buyer.user)

    def post(self, kind, key, **fields):
        data = dict(amount=100, currency="RUB", provider="wise", **fields)
        if kind == "payments":
            data["merchant_id"] = self.merchant.pk
        return self.client.post(
            f"/api/{kind}/", data, format="json", HTTP_IDEMPOTENCY_KEY=key
        )

    def test_creation_boundary_and_replay(self):
        for kind, model in (("payments", Payment), ("topups", TopUp)):
            for service in ("web", "postgres"):
                with self.subTest(kind=kind, service=service):

                    def submit(mode):
                        return self.post(
                            kind, service, fault_service=service, fault_mode=mode
                        )

                    rejected = submit("before")
                    self.assertEqual(rejected.status_code, 503)
                    self.assertNotIn("operation_id", rejected.data)
                    self.assertFalse(model.objects.filter(key=service).exists())
                    accepted = submit("after")
                    self.assertEqual(accepted.status_code, 503)
                    replay = submit("after")
                    self.assertEqual(replay.status_code, 200)
                    self.assertEqual(replay.data["id"], accepted.data["operation_id"])
                    self.assertEqual(replay.data["provider_name"], "Wise")
                    self.assertEqual(self.post(kind, service).status_code, 409)
        self.assertEqual(amounts(self.buyer), (24800, 200))
        self.assertEqual(Job.objects.filter(kind="submit").count(), 2)

    def test_options_and_validation(self):
        panel = self.client.get("/api/panel/").data
        options = self.client.get("/api/topup-options/").data
        self.assertEqual(set(panel["providers"]), {"mock", "paypal", "skrill", "wise"})
        for data in (panel, options):
            self.assertEqual(set(data["fault_modes"]), {"before", "after"})
            self.assertIn("psp", data["fault_services"])
        for fields in (
            dict(fault_service="psp"),
            dict(fault_mode="after"),
            dict(fault_service="invalid", fault_mode="before"),
            dict(fault_service="mongo", fault_mode="after"),
            dict(fault_service="web", fault_mode="after", broker_fault="submit"),
            dict(fault_service="rabbit", fault_mode="before", scenario="decline"),
        ):
            self.assertEqual(self.post("topups", "invalid", **fields).status_code, 400)
        self.assertFalse(TopUp.objects.exists())

    @patch("payments.views.cache.delete")
    def test_redis_loss_never_blocks_payment(self, delete):
        for mode in ("before", "after"):
            response = self.post(
                "payments", mode, fault_service="redis", fault_mode=mode
            )
            self.assertEqual(response.status_code, 201)
            self.assertEqual(delete.call_count, int(mode == "after"))
        self.assertEqual(amounts(self.buyer), (24800, 200))


class FaultRecovery(LocalPSP, PaymentFixtures):
    def payment(self, provider, service, mode):
        return services.create_payment(
            f"{provider}-{service}-{mode}",
            100,
            "RUB",
            "success",
            buyer=self.buyer,
            merchant=self.merchant,
            provider=provider,
            fault_service=service,
            fault_mode=mode,
        )[0]

    def run_due(self, job):
        Job.objects.filter(pk=job.pk).update(due=timezone.now())
        consume.run(job.pk)

    def test_single_debit_with_or_without_an_accepted_post(self):
        for provider in PAYMENT_PROVIDER_LABELS:
            for mode in ("before", "after"):
                with self.subTest(provider=provider, mode=mode):
                    payment = self.payment(provider, "psp", mode)
                    consume.run(current(payment, "charge").pk)
                    status, _ = server.lookup(str(payment.pk))
                    self.assertEqual(status, 404 if mode == "before" else 200)
                    self.run_due(current(payment, "check"))
                    if mode == "before":
                        self.run_due(current(payment, "charge"))
                    payment.refresh_from_db()
                    self.assertEqual(payment.state, "succeeded")
                    ledger = server.lookup(str(payment.pk))[1]
                    self.assertEqual(
                        (ledger["provider"], ledger["debits"], ledger["posts"]),
                        (provider, 1, 1),
                    )
        self.assertEqual(amounts(self.merchant), (800, 0))
        self.assertEqual(amounts(self.buyer), (24200, 0))

    def test_single_credit_for_all_checkouts(self):
        for provider in PAYMENT_PROVIDER_LABELS:
            for mode in ("before", "after"):
                with self.subTest(provider=provider, mode=mode):
                    order, _ = topups.create_topup(
                        f"{provider}-{mode}",
                        100,
                        "RUB",
                        "success",
                        buyer=self.buyer,
                        provider=provider,
                        fault_service="psp",
                        fault_mode=mode,
                    )
                    job = order.job
                    consume.run(job.pk)
                    status, _ = server.lookup_topup(str(order.pk))
                    self.assertEqual(status, 404 if mode == "before" else 200)
                    consume.run(job.pk)
                    if mode == "before":
                        self.run_due(job)
                        consume.run(job.pk)
                    consume.run(job.pk)
                    self.assertEqual(order.steps.filter(kind="credit").count(), 1)
                    self.assertEqual(server.lookup_topup(str(order.pk))[1]["posts"], 1)
        self.assertEqual(amounts(self.buyer), (25800, 0))

    def test_invoice_recovery_does_not_credit_without_transfer(self):
        for mode in ("before", "after"):
            order, _ = topups.create_topup(
                mode,
                100,
                "RUB",
                "success",
                buyer=self.buyer,
                provider="crypto",
                crypto_asset="BTC",
                crypto_network="bitcoin",
                fault_service="psp",
                fault_mode=mode,
            )
            consume.run(order.job.pk)
            consume.run(order.job.pk)
            if mode == "before":
                self.run_due(order.job)
            order.refresh_from_db()
            self.assertTrue(order.crypto_invoice.expires_at)
            self.assertEqual(amounts(self.buyer), (25000, 0))

    def test_relay_and_broker_interrupt_only_first_publication(self):
        for service in ("relay", "rabbit"):
            for mode in ("before", "after"):
                order, _ = topups.create_topup(
                    service + mode,
                    100,
                    "RUB",
                    "success",
                    buyer=self.buyer,
                    fault_service=service,
                    fault_mode=mode,
                )
                publish = Mock(return_value="message")
                self.assertTrue(publish_one(publish))
                self.assertEqual(
                    publish.call_count, int(service == "rabbit" and mode == "after")
                )
                self.assertFalse(publish_one(publish))
                Job.objects.filter(topup=order).update(publish_after=timezone.now())
                self.assertTrue(publish_one(publish))
                self.assertTrue(publish.called)
                consume.run(order.job.pk)
                consume.run(order.job.pk)
                self.assertEqual(order.steps.filter(kind="credit").count(), 1)

    @patch("payments.tasks.audit_client")
    def test_worker_and_audit_recovery(self, client):
        write = client.return_value.payments.audit.update_one
        for service in ("worker", "audit", "mongo"):
            for mode in ("before", "after"):
                payment = self.payment("mock", service, mode)
                job = current(payment, "charge" if service == "worker" else "audit")
                write.reset_mock()
                with self.captureOnCommitCallbacks(execute=True):
                    consume.run(job.pk)
                job.refresh_from_db()
                self.assertFalse(job.done)
                self.assertTrue(job.fault_applied)
                self.assertEqual(
                    payment.flow_events.filter(
                        action="service_fault", target=service
                    ).count(),
                    1,
                )
                self.assertEqual(
                    write.call_count, int(service == "mongo" and mode == "after")
                )
                consume.run(job.pk)
                job.refresh_from_db()
                self.assertTrue(job.done)
                if write.call_count == 2:
                    self.assertEqual(*write.call_args_list)
