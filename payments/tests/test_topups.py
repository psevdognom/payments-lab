import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from decimal import Decimal
from http.server import ThreadingHTTPServer
from io import StringIO
from pathlib import Path
from threading import Barrier, Thread
from unittest.mock import Mock, patch

import requests
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection, connections
from django.db.migrations.executor import MigrationExecutor
from django.test import LiveServerTestCase, SimpleTestCase, TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient

from mock_psp import crypto_invoices, server
from payments import balances, crypto, crypto_gateway, gateway, topups
from payments.flow_codes import Action
from payments.management import generator
from payments.management.commands import generate_topups
from payments.management.commands.relay import publish_one
from payments.models import (
    AccountBalance,
    CryptoInvoice,
    FlowEvent,
    Job,
    Role,
    TopUp,
    TopUpState,
    TopUpStep,
)
from payments.provider_codes import InvoiceStatus, Outcome, Provider
from payments.statuses import BrokerFault, Scenario
from payments.tasks import consume
from payments.topup_providers import get_topup_provider

from .test_flow import PaymentFixtures, account, amounts

URL = "/api/topups/"


class TopUpAPI(PaymentFixtures):
    def setUp(self):
        self.api = APIClient()
        self.api.force_login(self.buyer.user)
        self.details = {"amount": 100, "currency": "RUB"}

    def post(self, key="deposit-1"):
        return self.api.post(URL, self.details, format="json", HTTP_IDEMPOTENCY_KEY=key)

    def test_monitor_permissions_filters_and_flow(self):
        monitor = "/api/monitor/topups/"
        self.details["provider"] = "wise"
        with self.captureOnCommitCallbacks(execute=True):
            topup_id = self.post().data["id"]
        other = account("other-user", Role.BUYER)
        other.display_name = "Другой"
        other.save()
        topups.create_topup("other", 200, "EUR", "success", buyer=other)
        response = self.api.get(monitor, {"buyer_id": other.pk})
        self.assertIn("no-store", response["Cache-Control"])
        (row,) = response.json()["topups"]
        self.assertEqual(row["id"], topup_id)
        self.assertEqual(row["buyer"]["id"], self.buyer.pk)
        self.assertEqual(row["current_step"], "submit")
        self.assertEqual(row["provider_name"], "Wise")
        self.assertNotIn("key", row)
        self.assertEqual(self.api.get(monitor, {"q": "other-user"}).data["total"], 0)

        self.api.force_login(get_user_model().objects.create_superuser("admin"))
        self.assertEqual(self.api.get("/monitor/topups/").status_code, 200)
        self.assertEqual(self.api.get(monitor).data["total"], 2)
        for query in ({"q": topup_id}, {"q": "other-user"}, {"provider": "wise"}):
            self.assertEqual(self.api.get(monitor, query).data["total"], 1)
        self.assertEqual(self.api.get(monitor, {"state": "succeeded"}).data["total"], 0)
        with patch("payments.flow_report.requests.get") as psp:
            psp.return_value.json.return_value = {"events": [], "callbacks": []}
            flow = self.api.get(
                f"{URL}{topup_id}/flow/", {"buyer_id": row["buyer"]["id"]}
            )
        self.assertEqual(flow.data["operation"]["id"], topup_id)
        self.assertTrue(flow.data["events"])

        self.api.force_login(self.merchant.user)
        self.assertEqual(self.api.get(monitor).status_code, 403)
        self.assertEqual(self.api.get("/monitor/topups/").status_code, 403)
        self.api.logout()
        self.assertEqual(self.api.get(monitor).status_code, 403)

    def test_replay_conflict_and_buyer_scope(self):
        created = self.post()
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.data["state"], TopUpState.PENDING)
        self.assertEqual(created.data["provider"], "mock")
        again = self.post()
        self.assertEqual(
            (again.status_code, again.data["id"]), (200, created.data["id"])
        )
        self.assertEqual(self.api.get(URL).data, [created.data])
        detail_url = f"{URL}{created.data['id']}/"
        detail = self.api.get(detail_url)
        self.assertEqual(detail.data["key"], "deposit-1")
        self.assertEqual(
            [step["kind"] for step in detail.data["history"]], ["accepted"]
        )
        for field, value in (
            ("amount", 500),
            ("currency", "EUR"),
            ("scenario", "decline"),
        ):
            original = self.details
            self.details = {**original, field: value}
            conflict = self.post()
            self.assertEqual(
                (conflict.status_code, conflict.data["code"]),
                (409, "idempotency_conflict"),
            )
            self.details = original
        self.details["broker_fault"] = "verify"
        self.assertEqual(self.post().status_code, 409)
        del self.details["broker_fault"]

        other = account("other", Role.BUYER)
        self.api.force_login(other.user)
        self.assertEqual(self.api.get(URL).data, [])
        self.assertEqual(self.api.get(detail_url).status_code, 404)
        other_topup = self.post()
        self.assertEqual(other_topup.status_code, 201)
        self.assertNotEqual(other_topup.data["id"], created.data["id"])
        self.assertEqual(Job.objects.filter(topup__isnull=False).count(), 2)
        self.assertEqual(amounts(self.buyer), (25000, 0))

    def test_provider_is_stored_listed_and_part_of_idempotency(self):
        self.details["provider"] = "wise"
        created = self.post()
        self.assertEqual((created.status_code, created.data["provider"]), (201, "wise"))
        topup_id = created.data["id"]
        self.assertEqual(self.api.get(URL).data, [created.data])
        self.assertEqual(self.api.get(f"{URL}{topup_id}/").data["provider"], "wise")
        again = self.post()
        self.assertEqual((again.status_code, again.data["id"]), (200, topup_id))

        self.details["provider"] = "paypal"
        conflict = self.post()
        self.assertEqual(
            (conflict.status_code, conflict.data["code"]), (409, "idempotency_conflict")
        )
        self.assertEqual(TopUp.objects.get(pk=topup_id).provider, "wise")
        self.assertEqual(Job.objects.filter(topup_id=topup_id).count(), 1)

    def test_crypto_pair_is_required_and_part_of_idempotency(self):
        self.details["provider"] = "crypto"
        for fields in (
            {},
            {"crypto_asset": "USDT"},
            {"crypto_asset": "BTC", "crypto_network": "ethereum"},
            {"crypto_asset": "SOL", "crypto_network": "tron"},
        ):
            self.details = {
                "amount": 100,
                "currency": "RUB",
                "provider": "crypto",
                **fields,
            }
            self.assertEqual(self.post().status_code, 400)
        self.assertFalse(TopUp.objects.exists())
        self.assertFalse(Job.objects.exists())

        self.details.update(crypto_asset="USDT", crypto_network="ethereum")
        created = self.post()
        self.assertEqual(created.status_code, 201)
        self.assertEqual(self.post().data, created.data)
        self.assertEqual(self.api.get(URL).data, [created.data])
        detail = self.api.get(f"{URL}{created.data['id']}/").data
        self.assertEqual(detail["crypto_invoice"]["status"], "creating")
        self.assertEqual(detail["crypto_invoice"]["amount"], "0.01")
        self.details["crypto_network"] = "tron"
        self.assertEqual(self.post().status_code, 409)
        self.assertEqual(CryptoInvoice.objects.count(), 1)

    def test_fiat_provider_rejects_crypto_fields(self):
        self.details.update(provider="wise", crypto_asset="USDT", crypto_network="tron")
        self.assertEqual(self.post().status_code, 400)
        self.assertFalse(TopUp.objects.exists())

    def test_requires_buyer_session_and_csrf(self):
        csrf_client = APIClient(enforce_csrf_checks=True)
        csrf_client.force_login(self.buyer.user)
        self.assertEqual(
            csrf_client.post(
                URL, self.details, format="json", HTTP_IDEMPOTENCY_KEY="one"
            ).status_code,
            403,
        )

        archive = account("archive", Role.ARCHIVE)
        staff = get_user_model().objects.create_user(username="staff", is_staff=True)
        detail_url = f"{URL}{self.post().data['id']}/"
        for user in (self.merchant.user, archive.user, staff):
            self.api.force_login(user)
            self.assertEqual(self.post().status_code, 403)
            self.assertEqual(self.api.get(URL).status_code, 403)
            self.assertEqual(self.api.get(detail_url).status_code, 403)
            self.assertEqual(self.api.get("/topups/").status_code, 403)
            self.assertEqual(self.api.get("/topups/lab/").status_code, 403)
        self.api.logout()
        self.assertEqual(self.post().status_code, 403)
        self.assertEqual(self.api.get(URL).status_code, 403)
        self.assertRedirects(self.api.get("/topups/"), "/login/?next=/topups/")

    def test_admin_trainer_lists_only_active_buyers(self):
        admin = get_user_model().objects.create_superuser(
            username="operator", password="test"
        )
        inactive = account("inactive", Role.BUYER)
        inactive.user.is_active = False
        inactive.user.save(update_fields=["is_active"])
        self.api.force_login(admin)

        self.assertEqual(self.api.get("/topups/").status_code, 403)
        self.assertEqual(self.api.get("/topups/lab/").status_code, 200)
        self.assertEqual(self.api.get("/api/topup-options/").status_code, 403)
        lab = self.api.get("/api/topup-options/", {"lab": "1"})
        self.assertEqual([item["id"] for item in lab.data["buyers"]], [self.buyer.pk])

    def test_admin_topups_require_and_use_selected_buyer(self):
        admin = get_user_model().objects.create_superuser(
            username="operator", password="test"
        )
        other = account("other", Role.BUYER)
        inactive = account("inactive", Role.BUYER)
        inactive.user.is_active = False
        inactive.user.save(update_fields=["is_active"])
        initial = self.post(key="buyer-topup")
        initial_id = initial.data["id"]
        initial_detail = f"{URL}{initial_id}/"
        self.api.force_login(admin)

        for buyer_id in (None, "invalid", inactive.pk, self.merchant.pk):
            with self.subTest(buyer_id=buyer_id):
                selection = {} if buyer_id is None else {"buyer_id": buyer_id}
                self.details = {"amount": 100, "currency": "RUB", **selection}
                self.assertEqual(self.post().status_code, 400)
                self.assertEqual(self.api.get(URL, selection).status_code, 400)
                self.assertEqual(
                    self.api.get(initial_detail, selection).status_code, 400
                )

        self.details = {
            "amount": 100,
            "currency": "RUB",
            "buyer_id": other.pk,
            "broker_fault": "verify",
            "provider": "skrill",
        }
        created = self.post(key="admin-topup")
        self.assertEqual(created.status_code, 201)
        topup_id = created.data["id"]
        self.assertEqual(TopUp.objects.get(pk=topup_id).buyer, other)
        self.assertEqual(self.api.get(URL, {"buyer_id": other.pk}).data, [created.data])
        self.assertEqual(
            self.api.get(initial_detail, {"buyer_id": other.pk}).status_code, 404
        )
        selected_detail = self.api.get(f"{URL}{topup_id}/", {"buyer_id": other.pk})
        self.assertEqual(selected_detail.data["key"], "admin-topup")
        self.assertEqual(selected_detail.data["provider"], "skrill")
        self.assertEqual(self.post(key="admin-topup").status_code, 200)
        self.details["amount"] += 1
        self.assertEqual(self.post(key="admin-topup").status_code, 409)

        self.api.force_login(other.user)
        self.details.update(amount=100, buyer_id=self.buyer.pk)
        replayed = self.post(key="admin-topup")
        self.assertEqual((replayed.status_code, replayed.data["id"]), (200, topup_id))
        self.assertEqual(
            self.api.get(initial_detail, {"buyer_id": self.buyer.pk}).status_code, 404
        )
        self.assertEqual(TopUp.objects.count(), 2)

    def test_invalid_input_creates_no_operation(self):
        self.assertEqual(self.post("").status_code, 400)
        self.assertEqual(self.post("key with spaces").status_code, 400)
        for field, value in (
            ("amount", 0),
            ("amount", 10**12 + 1),
            ("currency", "ZZZ"),
            ("scenario", "duplicate"),
            ("provider", "unsupported"),
        ):
            original = self.details
            self.details = {**original, field: value}
            self.assertEqual(self.post().status_code, 400)
            self.details = original
        self.assertFalse(TopUp.objects.exists())
        self.assertFalse(Job.objects.exists())

    def test_buyer_topup_options_include_lab_faults_only_on_lab_route(self):
        self.assertEqual(self.api.get("/topups/").status_code, 200)
        self.assertEqual(self.api.get("/topups/lab/").status_code, 200)
        page = self.api.get("/api/topup-options/").data
        self.assertEqual(list(page["currencies"]), ["UAH", "USD", "EUR", "RUB"])
        lab = self.api.get("/api/topup-options/", {"lab": "1"}).data
        self.assertEqual({item["fault"] for item in page["cases"]}, {"none"})
        self.assertEqual(
            {item["fault"] for item in lab["cases"]}, {"none", "submit", "verify"}
        )
        for data in (page, lab):
            self.assertEqual(
                set(data["providers"]), {"mock", "skrill", "wise", "paypal", "crypto"}
            )
        self.api.force_login(self.merchant.user)
        self.assertEqual(self.api.get("/api/topup-options/").status_code, 403)

    def test_detail_of_legacy_topup_includes_current_status(self):
        old = TopUp.objects.create(
            buyer=self.buyer,
            key="old",
            amount=100,
            currency="RUB",
            scenario="success",
            state=TopUpState.SUCCEEDED,
            reason="Подтверждено",
        )
        detail = self.api.get(f"{URL}{old.pk}/")
        self.assertEqual(
            (detail.data["state"], detail.data["reason"]),
            (TopUpState.SUCCEEDED, "Подтверждено"),
        )
        self.assertEqual(detail.data["history"], [])
        self.assertEqual(detail.data["broker_fault"], "none")

    def test_existing_history_uses_the_operation_provider_without_rewriting_the_log(
        self,
    ):
        old = TopUp.objects.create(
            buyer=self.buyer,
            key="old",
            amount=100,
            currency="RUB",
            scenario="success",
            provider="paypal",
            state=TopUpState.CHECKING,
            reason="Таймаут отправки в PSP",
        )
        step = old.steps.create(kind="submit", reason="Запрос к Mock PSP")
        url = f"{URL}{old.pk}/"
        detail = self.api.get(url)
        self.assertEqual(detail.data["provider_name"], "PayPal")
        self.assertEqual(detail.data["state_label"], "Сверка с PayPal")
        self.assertEqual(detail.data["history"][0]["label"], "Запрос к PayPal")
        self.assertNotContains(detail, "PSP")
        with patch("payments.flow_report.requests.get", side_effect=requests.Timeout):
            report = self.api.get(url + "flow/")
        self.assertEqual(report.data["events"][0]["data"]["reason"], "Запрос к PayPal")
        self.assertNotContains(report, "Mock PSP")
        step.refresh_from_db()
        self.assertEqual(step.reason, "Запрос к Mock PSP")

    def test_broker_case_can_be_replayed_with_original_parameters(self):
        self.details["broker_fault"] = "submit"
        created = self.post()
        self.assertEqual(created.status_code, 201)
        detail = self.api.get(f"{URL}{created.data['id']}/")
        self.assertEqual(detail.data["broker_fault"], "submit")
        self.assertEqual(self.post().status_code, 200)
        self.details["broker_fault"] = "invalid"
        self.assertEqual(self.post().status_code, 400)


class LocalPSP:
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        directory = cls.enterClassContext(tempfile.TemporaryDirectory())
        cls.enterClassContext(
            patch.object(server, "LEDGER", str(Path(directory) / "ledger.sqlite3"))
        )
        server.initialize()
        httpd = cls.enterClassContext(
            ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        )
        thread = Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join, 5)
        cls.addClassCleanup(httpd.shutdown)
        cls.psp_url = f"http://127.0.0.1:{httpd.server_port}"

    def setUp(self):
        self.enterContext(self.settings(PSP_URL=self.psp_url))


class TopUpGeneratorTests(LocalPSP, LiveServerTestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(self.settings(LAB_SERVER_URL=self.live_server_url))

    def test_generator_pacing_accounts_and_credit(self):
        with self.assertRaises(CommandError):
            call_command("generate_topups", count=0)
        output = StringIO()
        with patch.object(generate_topups, "time") as timer, patch.object(
            generate_topups, "random"
        ) as rng:
            rng.choice.side_effect = lambda items: items[0]
            rng.randint.return_value = 12345
            self.enterContext(patch.object(generator, "time", timer))
            self.enterContext(patch.object(generator, "random", rng))
            rng.uniform.return_value = 2.5
            timer.monotonic.return_value = 100
            call_command("generate_topups", count=3, stdout=output)
            self.assertEqual(timer.sleep.call_count, 2)
            timer.sleep.assert_called_with(2.5)
            rng.uniform.assert_called_with(2, 3)
            buyers = get_user_model().objects.filter(
                username__startswith="demo-buyer-topup-"
            )
            self.assertEqual(buyers.count(), 5)
            buyer = buyers.get(username="demo-buyer-topup-1")
            password = buyer.password
            call_command("generate_topups", count=1, stdout=output)
            self.assertEqual(buyers.count(), 5)
            buyer.refresh_from_db()
            self.assertEqual(buyer.password, password)
        self.assertEqual(TopUp.objects.values("key").distinct().count(), 4)
        self.assertEqual(
            FlowEvent.objects.filter(action=Action.REQUEST, data__route=URL).count(), 4
        )
        self.assertFalse(AccountBalance.objects.filter(profile=buyer.profile).exists())
        for topup in TopUp.objects.all():
            consume.run(topup.job.pk)
            consume.run(topup.job.pk)
            consume.run(topup.job.pk)
        self.assertEqual(
            amounts(buyer.profile, generate_topups.CURRENCIES[0]), (4 * 12345, 0)
        )
        api = APIClient()
        api.force_login(buyer)
        rows = api.get("/api/monitor/topups/", {"state": "succeeded"}).data["topups"]
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(row["current_step"] == "credit" for row in rows))

    def test_generator_sends_the_exact_crypto_invoice_to_the_local_wallet(self):
        def publish_invoice(started):
            consume.run(TopUp.objects.get().job.pk)

        with patch.object(
            crypto_invoices, "now", return_value=1_800_000_000
        ) as clock, patch.object(
            generate_topups, "wait_for_next", publish_invoice
        ), patch.object(
            generate_topups, "random"
        ) as rng:
            providers = iter((Provider.CRYPTO, Provider.MOCK))
            rng.choice.side_effect = lambda items: (
                next(providers) if items == tuple(Provider) else items[0]
            )
            rng.randint.return_value = 9876
            call_command("generate_topups", count=2, stdout=StringIO())
            topup = TopUp.objects.get(provider=Provider.CRYPTO)
            self.assertTrue(
                FlowEvent.objects.filter(
                    topup=topup,
                    action=Action.REQUEST,
                    data__route=f"/api/topups/{topup.pk}/simulate-transfer/",
                ).exists()
            )
            self.assertEqual(topup.provider, Provider.CRYPTO)
            self.assertIn(
                topup.crypto_invoice.network,
                crypto.NETWORKS_BY_ASSET[topup.crypto_invoice.asset],
            )
            self.assertEqual(topup.walletactivity_set.get().http_status, 201)
            clock.return_value += 30
            consume.run(topup.job.pk)
            self.assertEqual(amounts(topup.buyer, topup.currency), (9876, 0))


class TopUpWorker(LocalPSP, PaymentFixtures):
    def create(self, scenario="success", key="topup", currency="RUB", provider="mock"):
        return topups.create_topup(
            key, 100, currency, scenario, buyer=self.buyer, provider=provider
        )[0]

    def test_success_decline_and_lost_response_through_http(self):
        self.check_scenarios("mock")

    def test_named_providers_run_all_scenarios_through_http(self):
        for provider in ("skrill", "wise", "paypal"):
            with self.subTest(provider=provider):
                self.check_scenarios(provider)

    def test_provider_routes_references_and_statuses_reach_the_flow_and_detail(self):
        api = APIClient()
        api.force_login(self.buyer.user)
        for provider, name, initial, final, routes in (
            (
                "paypal",
                "PayPal",
                "CREATED",
                "COMPLETED",
                ["/paypal/v2/checkout/orders", "/paypal/v2/checkout/orders/{id}"],
            ),
            (
                "wise",
                "Wise",
                "incoming_payment_waiting",
                "outgoing_payment_sent",
                [
                    "/wise/v3/profiles/1/quotes",
                    "/wise/v1/transfers",
                    "/wise/v1/transfers/{id}",
                ],
            ),
            (
                "skrill",
                "Skrill",
                "0",
                "2",
                ["/skrill/checkout", "/skrill/app/query.pl"],
            ),
        ):
            with self.subTest(provider=provider):
                with self.captureOnCommitCallbacks(execute=True):
                    topup, _ = topups.create_topup(
                        provider,
                        12501,
                        "USD",
                        "success",
                        buyer=self.buyer,
                        provider=provider,
                    )
                    consume.run(topup.job.pk)
                topup.refresh_from_db()
                self.assertEqual(topup.provider_status, initial)
                reference = topup.provider_reference
                self.assertEqual(bool(reference), provider != Provider.SKRILL)
                with self.captureOnCommitCallbacks(execute=True):
                    consume.run(topup.job.pk)
                url = f"{URL}{topup.pk}/"
                detail, report = api.get(url), api.get(url + "flow/")
                for data in (detail.data, report.data["operation"]):
                    self.assertEqual(
                        (data["provider_name"], data["provider_status"]), (name, final)
                    )
                    self.assertTrue(data["provider_reference"])
                    if reference:
                        self.assertEqual(data["provider_reference"], reference)
                self.assertNotContains(detail, "Mock PSP")
                self.assertNotContains(report, "Mock PSP")
                self.assertNotContains(report, "merchant@example.invalid")
                events = report.data["events"]
                self.assertEqual(
                    [
                        e["data"]["route"]
                        for e in events
                        if e["action"] == Action.PSP_REQUEST
                    ],
                    routes,
                )
                self.assertIn(
                    final,
                    [
                        e["data"].get("provider_status")
                        for e in events
                        if e["action"] == Action.LEDGER_READ
                    ],
                )

    def test_unsettled_or_inconsistent_provider_receipts_never_credit(self):
        for provider in ("paypal", "wise", "skrill"):
            with self.subTest(provider=provider):
                topup = self.create(key=provider, provider=provider)
                consume.run(topup.job.pk)
                topup.refresh_from_db()
                before = amounts(self.buyer)
                if provider == Provider.PAYPAL:
                    url = f"/paypal/v2/checkout/orders/{topup.provider_reference}"
                    receipt = requests.get(self.psp_url + url, timeout=2).json()
                    capture = receipt["purchase_units"][0]["payments"]["captures"][0]
                    changes = [
                        (capture, "status", "PENDING"),
                        (capture, "final_capture", False),
                        (capture["amount"], "value", "1.01"),
                        (receipt, "id", "X" * 17),
                    ]
                elif provider == Provider.WISE:
                    url = f"/wise/v1/transfers/{topup.provider_reference}"
                    receipt = requests.get(self.psp_url + url, timeout=2).json(
                        parse_float=Decimal
                    )
                    changes = [
                        (receipt, "status", "processing"),
                        (receipt, "targetValue", True),
                        (receipt, "targetCurrency", "EUR"),
                        (receipt, "customerTransactionId", str(uuid.uuid4())),
                    ]
                else:
                    url = f"/skrill/app/query.pl?action=status_trn&trn_id={topup.pk}"
                    receipt = requests.get(self.psp_url + url, timeout=2).json()
                    changes = [
                        (receipt, "status", 0),
                        (receipt, "status", 99),
                        (receipt, "mb_amount", "2.00"),
                        (receipt, "transaction_id", str(uuid.uuid4())),
                    ]
                for section, key, value in changes:
                    response = Mock(status_code=200)
                    response.json.return_value = receipt
                    Job.objects.filter(topup=topup).update(due=timezone.now())
                    with patch.dict(section, {key: value}), patch(
                        "payments.topup_providers.requests.get", return_value=response
                    ):
                        consume.run(topup.job.pk)
                    topup.refresh_from_db()
                    self.assertEqual(topup.state, TopUpState.CHECKING)
                    self.assertEqual(amounts(self.buyer), before)
                Job.objects.filter(topup=topup).update(due=timezone.now())
                consume.run(topup.job.pk)
                self.assertEqual(amounts(self.buyer), (before[0] + 100, 0))

    def test_named_checkout_replay_preserves_the_provider_reference_and_conflicts_on_amount(
        self,
    ):
        for provider in ("wise", "paypal", "skrill"):
            with self.subTest(provider=provider):
                topup = self.create(key=provider, provider=provider)
                adapter = get_topup_provider(provider)
                first = adapter.submit(topup)
                self.assertEqual(first.outcome, "submitted")
                self.assertEqual(adapter.submit(topup), first)
                receipt = adapter.verify(topup)
                self.assertEqual(receipt.outcome, "succeeded")
                topup.amount += 1
                self.assertIn("409", adapter.submit(topup).reason)
                self.assertEqual(adapter.verify(topup).outcome, "unknown")
                topup.amount -= 1
                self.assertEqual(adapter.verify(topup), receipt)
                self.assertEqual(server.lookup_topup(str(topup.pk))[1]["posts"], 2)

    def test_pending_legacy_crypto_topup_uses_original_provider(self):
        topup = TopUp.objects.create(
            buyer=self.buyer,
            key="old-crypto",
            amount=100,
            currency="RUB",
            scenario="success",
            provider="crypto",
        )
        job = Job.objects.create(kind="submit", topup=topup)
        result, created = topups.create_topup(
            "old-crypto", 100, "RUB", "success", buyer=self.buyer, provider="crypto"
        )
        self.assertEqual(result.pk, topup.pk)
        self.assertFalse(created)
        consume.run(job.pk)
        consume.run(job.pk)
        topup.refresh_from_db()
        self.assertEqual(topup.state, TopUpState.SUCCEEDED)
        self.assertEqual(amounts(self.buyer), (25100, 0))

    def check_scenarios(self, provider):
        for scenario, currency, expected in (
            ("success", "USD", TopUpState.SUCCEEDED),
            ("decline", "RUB", TopUpState.DECLINED),
            ("timeout", "RUB", TopUpState.SUCCEEDED),
        ):
            with self.subTest(scenario=scenario):
                topup = self.create(
                    scenario, f"{provider}-{scenario}", currency, provider
                )
                before = amounts(self.buyer, currency)
                consume.run(topup.job.pk)
                topup.refresh_from_db()
                self.assertEqual(topup.state, TopUpState.CHECKING)
                self.assertEqual(amounts(self.buyer, currency), before)
                if scenario == Scenario.TIMEOUT:
                    self.assertIn("Таймаут", topup.reason)
                psp_record = requests.get(
                    f"{self.psp_url}/topups/{topup.pk}", timeout=2
                ).json()
                self.assertEqual(
                    (psp_record["state"], psp_record["posts"]), (expected, 1)
                )
                self.assertEqual(psp_record["provider"], provider)

                consume.run(topup.job.pk)
                consume.run(topup.job.pk)
                topup.refresh_from_db()
                self.assertEqual(topup.state, expected)
                self.assertTrue(Job.objects.get(topup=topup).done)
                expected_available = before[0] + (
                    100 if expected == TopUpState.SUCCEEDED else 0
                )
                self.assertEqual(
                    amounts(self.buyer, currency), (expected_available, before[1])
                )
                history = list(topup.steps.order_by("pk").values_list("kind", "reason"))
                kinds = ["accepted", "submit", "verify"]
                if expected == TopUpState.SUCCEEDED:
                    kinds.append("credit")
                self.assertEqual([kind for kind, _ in history], kinds)
                if scenario == Scenario.TIMEOUT:
                    self.assertIn("Таймаут", history[1][1])

    def test_credit_rolls_back_when_timeline_cannot_be_saved(self):
        topup = self.create()
        job_id = topup.job.pk
        consume.run(job_id)
        with patch(
            "payments.topups.TopUpStep.objects.create", side_effect=RuntimeError
        ), self.assertRaises(RuntimeError):
            consume.run(job_id)
        topup.refresh_from_db()
        self.assertEqual(topup.state, TopUpState.CHECKING)
        self.assertEqual(amounts(self.buyer), (25000, 0))
        self.assertFalse(Job.objects.get(pk=job_id).done)

        consume.run(job_id)
        self.assertEqual(amounts(self.buyer), (25100, 0))
        self.assertEqual(topup.steps.filter(kind=TopUpStep.Kind.CREDIT).count(), 1)

    def test_simulated_broker_failure_only_delays_target_stage(self):
        for stage in (BrokerFault.SUBMIT, BrokerFault.VERIFY):
            with self.subTest(stage=stage):
                topup, _ = topups.create_topup(
                    stage, 100, "RUB", "success", buyer=self.buyer, broker_fault=stage
                )
                job = topup.job
                balance = amounts(self.buyer)
                publish = Mock()
                if stage == BrokerFault.VERIFY:
                    self.assertTrue(publish_one(publish))
                    consume.run(job.pk)
                publish.reset_mock()

                # A duplicate from the preceding stage cannot skip the publication delay.
                consume.run(job.pk)
                self.assertTrue(publish_one(publish))
                publish.assert_not_called()
                self.assertFalse(publish_one(publish))
                consume.run(job.pk)
                self.assertEqual(
                    server.lookup_topup(str(topup.pk))[0],
                    200 if stage == BrokerFault.VERIFY else 404,
                )
                self.assertEqual(amounts(self.buyer), balance)
                self.assertEqual(
                    topup.steps.filter(kind=TopUpStep.Kind.BROKER_WAIT).count(), 1
                )

                other = self.create(key=f"other-{stage}", currency="USD")
                for _ in range(2):
                    self.assertTrue(publish_one(publish))
                    self.assertEqual(publish.call_args.kwargs["job_id"], other.job.pk)
                    consume.run(other.job.pk)
                other.refresh_from_db()
                self.assertEqual(other.state, TopUpState.SUCCEEDED)

                Job.objects.filter(pk=job.pk).update(publish_after=timezone.now())
                with self.assertRaises(OSError):
                    publish_one(Mock(side_effect=OSError))
                self.assertFalse(
                    topup.steps.filter(kind=TopUpStep.Kind.BROKER_RETRY).exists()
                )
                self.assertTrue(publish_one(Mock()))
                consume.run(job.pk)
                if stage == BrokerFault.SUBMIT:
                    self.assertTrue(publish_one(Mock()))
                    consume.run(job.pk)
                consume.run(job.pk)
                self.assertEqual(amounts(self.buyer), (balance[0] + 100, balance[1]))
                self.assertEqual(
                    topup.steps.filter(kind=TopUpStep.Kind.BROKER_RETRY).count(), 1
                )
                self.assertEqual(
                    topup.steps.filter(kind=TopUpStep.Kind.CREDIT).count(), 1
                )

    def test_outbox_recovers_after_provider_accepts_and_worker_stops(self):
        topup = self.create()
        publish = Mock()
        self.assertTrue(publish_one(publish))
        self.assertEqual(
            publish.call_args.kwargs,
            {
                "job_id": topup.job.pk,
                "topup_id": str(topup.pk),
                "job_kind": "submit",
                "queue_name": "payments",
            },
        )
        with patch(
            "payments.topups.finish", side_effect=RuntimeError
        ), self.assertRaises(RuntimeError):
            consume.run(topup.job.pk)
        self.assertEqual(server.lookup_topup(str(topup.pk))[1]["posts"], 1)
        self.assertEqual(amounts(self.buyer), (25000, 0))
        self.assertFalse(publish_one(publish))

        Job.objects.filter(topup=topup).update(publish_after=timezone.now())
        self.assertTrue(publish_one(publish))
        consume.run(topup.job.pk)
        self.assertEqual(server.lookup_topup(str(topup.pk))[1]["posts"], 2)
        self.assertEqual(amounts(self.buyer), (25000, 0))
        self.assertTrue(publish_one(publish))
        consume.run(topup.job.pk)
        self.assertEqual(amounts(self.buyer), (25100, 0))
        self.assertFalse(publish_one(publish))

    def test_mock_rejects_missing_key_and_conflicting_details(self):
        topup_id = str(uuid.uuid4())
        url = f"{self.psp_url}/topups/{topup_id}"
        details = {"amount": 100, "currency": "RUB", "scenario": "success"}
        self.assertEqual(requests.post(url, json=details, timeout=2).status_code, 400)
        self.assertEqual(requests.get(url, timeout=2).status_code, 404)

        headers = {"Idempotency-Key": topup_id}
        self.assertEqual(
            requests.post(url, json=details, headers=headers, timeout=2).status_code,
            200,
        )
        changed = requests.post(
            url, json={**details, "amount": 200}, headers=headers, timeout=2
        )
        self.assertEqual(changed.status_code, 409)
        for provider, expected in (("wise", 409), ("unsupported", 400)):
            response = requests.post(
                url, json={**details, "provider": provider}, headers=headers, timeout=2
            )
            self.assertEqual(response.status_code, expected)
        record = requests.get(url, timeout=2).json()
        self.assertEqual(
            (record["amount"], record["posts"], record["provider"]), (100, 1, "mock")
        )

    def test_named_provider_requires_matching_confirmation(self):
        topup = self.create(provider="wise")
        job_id = topup.job.pk
        consume.run(job_id)
        confirmation = {
            "topup_id": str(topup.pk),
            "amount": 100,
            "currency": "RUB",
            "state": "succeeded",
        }
        for provider_fields in ({}, {"provider": "paypal"}):
            response = Mock(status_code=200)
            response.json.return_value = {**confirmation, **provider_fields}
            Job.objects.filter(pk=job_id).update(due=timezone.now())
            with patch("payments.gateway.requests.get", return_value=response):
                consume.run(job_id)
            topup.refresh_from_db()
            self.assertEqual(topup.state, TopUpState.CHECKING)
            self.assertEqual(amounts(self.buyer), (25000, 0))

        Job.objects.filter(pk=job_id).update(due=timezone.now())
        consume.run(job_id)
        topup.refresh_from_db()
        self.assertEqual(topup.state, TopUpState.SUCCEEDED)
        self.assertEqual(amounts(self.buyer), (25100, 0))

    def test_generic_provider_accepts_legacy_confirmation(self):
        topup = self.create()
        job_id = topup.job.pk
        consume.run(job_id)
        response = Mock(status_code=200)
        response.json.return_value = {
            "topup_id": str(topup.pk),
            "amount": 100,
            "currency": "RUB",
            "state": "succeeded",
        }
        with patch("payments.gateway.requests.get", return_value=response):
            consume.run(job_id)
        topup.refresh_from_db()
        self.assertEqual(topup.state, TopUpState.SUCCEEDED)
        self.assertEqual(amounts(self.buyer), (25100, 0))

    def test_missing_retry_then_unavailable_and_mismatched_confirmation(self):
        topup = self.create()
        job_id = topup.job.pk
        with patch(
            "payments.gateway.requests.post", side_effect=requests.ConnectionError
        ):
            consume.run(job_id)
        consume.run(job_id)
        self.assertEqual(Job.objects.get(pk=job_id).kind, "submit")

        Job.objects.filter(pk=job_id).update(due=timezone.now())
        consume.run(job_id)
        with patch(
            "payments.gateway.requests.get", side_effect=requests.ConnectionError
        ):
            consume.run(job_id)
        invalid_confirmations = (
            {"topup_id": str(uuid.uuid4())},
            {"amount": 1},
            {"currency": "USD"},
            {"state": "pending"},
        )
        for invalid in invalid_confirmations:
            data = {
                "topup_id": str(topup.pk),
                "amount": 100,
                "currency": "RUB",
                "state": "succeeded",
            }
            response = Mock(status_code=200)
            response.json.return_value = {**data, **invalid}
            Job.objects.filter(pk=job_id).update(due=timezone.now())
            with patch("payments.gateway.requests.get", return_value=response):
                consume.run(job_id)
            topup.refresh_from_db()
            self.assertEqual(topup.state, TopUpState.CHECKING)
            self.assertEqual(amounts(self.buyer), (25000, 0))

        Job.objects.filter(pk=job_id).update(due=timezone.now())
        consume.run(job_id)
        self.assertEqual(amounts(self.buyer), (25100, 0))

    def test_balance_limit_leaves_a_confirmed_topup_retryable(self):
        balances.fund(self.buyer, "RUB", balances.MAX_BALANCE - 25000)
        topup = self.create()
        consume.run(topup.job.pk)
        consume.run(topup.job.pk)
        topup.refresh_from_db()
        self.assertEqual(topup.state, TopUpState.CHECKING)
        self.assertEqual(amounts(self.buyer), (balances.MAX_BALANCE, 0))
        AccountBalance.objects.filter(profile=self.buyer, currency="RUB").update(
            available=1000
        )
        Job.objects.filter(topup=topup).update(due=timezone.now())
        consume.run(topup.job.pk)
        self.assertEqual(amounts(self.buyer), (1100, 0))

    def start_crypto(
        self, asset="USDT", network="ethereum", *, currency="USD", amount=12500
    ):
        api = APIClient()
        api.force_login(self.buyer.user)
        payload = {
            "amount": amount,
            "currency": currency,
            "provider": "crypto",
            "crypto_asset": asset,
            "crypto_network": network,
        }
        created = api.post(
            URL, payload, format="json", HTTP_IDEMPOTENCY_KEY=f"{asset}-{network}"
        )
        self.assertEqual(created.status_code, 201)
        topup = TopUp.objects.get(pk=created.data["id"])
        return api, topup, f"{URL}{topup.pk}/"

    def test_crypto_wallet_and_confirmations_for_all_pairs(self):
        for asset, network, quote in (
            ("USDT", "ethereum", "125"),
            ("USDT", "tron", "125"),
            ("BTC", "bitcoin", "0.00125"),
            ("ETH", "ethereum", "0.05"),
        ):
            with self.subTest(asset=asset, network=network), patch.object(
                crypto_invoices, "now"
            ) as clock:
                clock.return_value = 1_800_000_000
                api, topup, detail_url = self.start_crypto(asset, network)
                balance = amounts(self.buyer, "USD")
                job_id = topup.job.pk
                send_url = detail_url + "simulate-transfer/"
                self.assertEqual(api.post(send_url, {}, format="json").status_code, 409)
                consume.run(job_id)
                consume.run(job_id)
                invoice = api.get(detail_url).data["crypto_invoice"]
                self.assertEqual(
                    (invoice["status"], invoice["amount"]), ("awaiting_transfer", quote)
                )
                self.assertEqual(amounts(self.buyer, "USD"), balance)

                payload = {
                    field: invoice[field]
                    for field in ("asset", "network", "amount", "destination")
                }
                sent = api.post(send_url, payload, format="json")
                self.assertEqual(sent.status_code, 201)
                duplicate = api.post(send_url, payload, format="json")
                self.assertEqual(
                    (duplicate.status_code, duplicate.data), (200, sent.data)
                )
                Job.objects.filter(pk=job_id).update(due=timezone.now())
                consume.run(job_id)
                invoice = api.get(detail_url).data["crypto_invoice"]
                self.assertEqual(
                    (
                        invoice["status"],
                        invoice["confirmations"],
                        invoice["transfer_id"],
                    ),
                    ("confirming", 0, sent.data["transfer_id"]),
                )
                self.assertEqual(amounts(self.buyer, "USD"), balance)

                clock.return_value += (
                    crypto.CONFIRMATION_SECONDS * invoice["required_confirmations"]
                )
                Job.objects.filter(pk=job_id).update(due=timezone.now())
                consume.run(job_id)
                consume.run(job_id)
                detail = api.get(detail_url).data
                self.assertEqual(
                    (detail["state"], detail["crypto_invoice"]["status"]),
                    ("succeeded", "confirmed"),
                )
                self.assertEqual(detail["provider_name"], crypto.ASSET_LABELS[asset])
                self.assertEqual(detail["provider_status"], "confirmed")
                self.assertRegex(detail["provider_reference"], "^[0-9a-f]{32}$")
                self.assertNotIn("Mock PSP", str(detail))
                report = api.get(detail_url + "flow/").data
                self.assertEqual(
                    report["operation"]["provider_name"], crypto.ASSET_LABELS[asset]
                )
                self.assertEqual(report["operation"]["crypto_network"], network)
                self.assertNotIn("Mock PSP", str(report))
                self.assertEqual(
                    amounts(self.buyer, "USD"), (balance[0] + 12500, balance[1])
                )
                self.assertEqual(
                    [step["kind"] for step in detail["history"]],
                    [
                        "accepted",
                        "submit",
                        "invoice_ready",
                        "transfer_seen",
                        "crypto_confirmed",
                        "credit",
                    ],
                )

    def test_crypto_routes_enforce_asset_network_and_idempotency_key(self):
        api, topup, detail_url = self.start_crypto("USDT", "tron")
        with self.captureOnCommitCallbacks(execute=True):
            consume.run(topup.job.pk)
        report = api.get(detail_url + "flow/").data
        route = next(
            e["data"]["route"]
            for e in report["events"]
            if e["action"] == Action.PSP_REQUEST
        )
        self.assertEqual(route, "/crypto/v1/usdt/tron/invoices")
        url = f"{self.psp_url}{route}/{topup.pk}"
        invoice = requests.get(url, timeout=2).json()
        transfer = {
            field: invoice[field]
            for field in ("asset", "network", "destination", "units")
        }
        self.assertEqual(
            requests.post(url + "/transfers", json=transfer, timeout=2).status_code, 400
        )
        other = url.replace("usdt/tron", "usdt/ethereum")
        self.assertEqual(requests.get(other, timeout=2).status_code, 404)
        self.assertEqual(
            requests.post(
                other + "/transfers",
                json=transfer,
                timeout=2,
                headers={"Idempotency-Key": str(topup.pk)},
            ).status_code,
            404,
        )
        self.assertEqual(
            requests.get(url, timeout=2).json()["status"], "awaiting_transfer"
        )

    def test_mismatched_and_expired_transfers_leave_the_balance_intact(self):
        with patch.object(crypto_invoices, "now") as clock:
            clock.return_value = 1_800_000_000
            api, topup, detail_url = self.start_crypto()
            consume.run(topup.job.pk)
            invoice = api.get(detail_url).data["crypto_invoice"]
            payload = {
                field: invoice[field]
                for field in ("asset", "network", "amount", "destination")
            }
            send_url = detail_url + "simulate-transfer/"

            csrf_client = APIClient(enforce_csrf_checks=True)
            csrf_client.force_login(self.buyer.user)
            self.assertEqual(
                csrf_client.post(send_url, payload, format="json").status_code, 403
            )
            other_api = APIClient()
            other_api.force_login(account("crypto-other", Role.BUYER).user)
            self.assertEqual(
                other_api.post(send_url, payload, format="json").status_code, 404
            )
            for fields in (
                {"network": "tron"},
                {"amount": "124.99"},
                {"amount": "125.01"},
                {"asset": "ETH"},
                {"destination": "lab-wrong-destination"},
            ):
                response = api.post(send_url, {**payload, **fields}, format="json")
                self.assertEqual(
                    (response.status_code, response.data["code"]),
                    (409, "transfer_mismatch"),
                )
            self.assertEqual(
                api.post(
                    send_url, {**payload, "amount": "125.0000001"}, format="json"
                ).status_code,
                400,
            )

            clock.return_value += crypto.INVOICE_SECONDS
            response = api.post(send_url, payload, format="json")
            self.assertEqual(
                (response.status_code, response.data["code"]), (409, "invoice_expired")
            )
            consume.run(topup.job.pk)
            detail = api.get(detail_url).data
            self.assertEqual(
                (detail["state"], detail["crypto_invoice"]["status"]),
                ("expired", "expired"),
            )
            self.assertTrue(Job.objects.get(topup=topup).done)
            self.assertEqual(detail["history"][-1]["kind"], "crypto_expired")
            self.assertEqual(amounts(self.buyer, "USD"), (25000, 0))

    def test_lost_invoice_response_and_transfer_confirmation_after_expiry(self):
        with patch.object(crypto_invoices, "now") as clock:
            clock.return_value = 1_800_000_000
            api, topup, detail_url = self.start_crypto(
                "BTC", "bitcoin", currency="RUB", amount=1
            )
            job_id = topup.job.pk
            http_request = requests.request

            def lose_response(*args, **kwargs):
                self.assertEqual(http_request(*args, **kwargs).status_code, 201)
                raise requests.Timeout

            with patch(
                "payments.crypto_gateway.requests.request", side_effect=lose_response
            ):
                consume.run(job_id)
            self.assertEqual(
                api.get(detail_url).data["crypto_invoice"]["status"], "creating"
            )
            consume.run(job_id)
            invoice = api.get(detail_url).data["crypto_invoice"]
            self.assertEqual(
                (invoice["status"], invoice["amount"]),
                ("awaiting_transfer", "0.00000001"),
            )

            clock.return_value += crypto.INVOICE_SECONDS - 1
            payload = {
                field: invoice[field]
                for field in ("asset", "network", "amount", "destination")
            }
            with patch(
                "payments.crypto_gateway.requests.request", side_effect=lose_response
            ):
                self.assertEqual(
                    api.post(
                        detail_url + "simulate-transfer/", payload, format="json"
                    ).status_code,
                    503,
                )
            clock.return_value += (
                crypto.CONFIRMATION_SECONDS * invoice["required_confirmations"]
            )
            self.assertEqual(
                api.post(
                    detail_url + "simulate-transfer/", payload, format="json"
                ).status_code,
                200,
            )
            Job.objects.filter(pk=job_id).update(due=timezone.now())
            consume.run(job_id)
            self.assertEqual(api.get(detail_url).data["state"], "succeeded")
            self.assertEqual(amounts(self.buyer), (25001, 0))


class ProviderMigrationTests(TransactionTestCase):
    def test_existing_topup_defaults_to_mock_and_keeps_its_job(self):
        previous = [("payments", "0006_topup_broker_fault")]
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        executor.migrate(previous)
        old_apps = executor.loader.project_state(previous).apps
        buyer = account("legacy-topup-buyer", Role.BUYER)
        old_topup = old_apps.get_model("payments", "TopUp").objects.create(
            buyer_id=buyer.pk,
            key="legacy",
            amount=100,
            currency="RUB",
            scenario="success",
            state="checking",
        )
        old_job = old_apps.get_model("payments", "Job").objects.create(
            topup_id=old_topup.pk, kind="verify"
        )

        MigrationExecutor(connection).migrate(latest)

        topup, created = topups.create_topup(
            "legacy", 100, "RUB", "success", buyer=buyer
        )
        self.assertFalse(created)
        self.assertEqual(
            (topup.pk, topup.provider, topup.state), (old_topup.pk, "mock", "checking")
        )
        self.assertEqual(topup.job.pk, old_job.pk)


class ProviderLedgerTests(SimpleTestCase):
    def test_legacy_ledger_keeps_existing_topups_and_replays(self):
        topup_id = str(uuid.uuid4())
        with tempfile.TemporaryDirectory() as directory, patch.object(
            server, "LEDGER", str(Path(directory) / "ledger")
        ):
            with closing(server.connect()) as ledger, ledger:
                ledger.execute("""
                    CREATE TABLE topups (
                        topup_id TEXT PRIMARY KEY, amount INTEGER NOT NULL, currency TEXT NOT NULL,
                        scenario TEXT NOT NULL, state TEXT NOT NULL, posts INTEGER NOT NULL DEFAULT 1
                    )
                """)
                ledger.execute(
                    "INSERT INTO topups VALUES (?, 100, 'RUB', 'success', 'succeeded', 2)",
                    (topup_id,),
                )

            server.initialize()
            server.initialize()
            status, record = server.lookup_topup(topup_id)
            self.assertEqual(
                (status, record["state"], record["posts"], record["provider"]),
                (200, "succeeded", 2, "mock"),
            )
            status, record, _ = server.submit_topup(
                topup_id, {"amount": 100, "currency": "RUB", "scenario": "success"}
            )
            self.assertEqual(
                (status, record["posts"], record["provider"]), (200, 3, "mock")
            )


class ConcurrentTopUp(TransactionTestCase):
    def concurrently(self, action):
        barrier = Barrier(2)

        def run():
            try:
                barrier.wait(timeout=5)
                return action()
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(run)
            second = pool.submit(run)
            return first.result(timeout=10), second.result(timeout=10)

    def test_concurrent_create_and_confirmation_are_applied_once(self):
        buyer = account("concurrent", Role.BUYER)
        results = self.concurrently(
            lambda: topups.create_topup("same", 100, "RUB", "success", buyer=buyer)
        )
        self.assertEqual({created for _, created in results}, {False, True})
        self.assertEqual(len({topup.pk for topup, _ in results}), 1)
        job = Job.objects.get()
        topups.finish(
            job.pk, job.generation, gateway.Result(Outcome.SUBMITTED, "Отправлено")
        )
        job.refresh_from_db()
        self.concurrently(
            lambda: topups.finish(
                job.pk, job.generation, gateway.Result(Outcome.SUCCEEDED, "Получено")
            )
        )
        self.assertEqual(amounts(buyer), (100, 0))
        self.assertEqual(TopUp.objects.get().state, TopUpState.SUCCEEDED)

    def test_concurrent_crypto_confirmation_credits_once(self):
        buyer = account("crypto-concurrent", Role.BUYER)
        topup, _ = topups.create_topup(
            "crypto",
            100,
            "RUB",
            "success",
            buyer=buyer,
            provider="crypto",
            crypto_asset="BTC",
            crypto_network="bitcoin",
        )
        job = topup.job
        expiry = 1_800_000_000 + crypto.INVOICE_SECONDS
        awaiting = crypto_gateway.InvoiceSnapshot(
            expiry, "", 0, InvoiceStatus.AWAITING_TRANSFER
        )
        topups.finish(
            job.pk,
            job.generation,
            crypto_gateway.CryptoResult(Outcome.SUBMITTED, "Счёт", snapshot=awaiting),
        )
        job.refresh_from_db()
        confirmed = crypto_gateway.InvoiceSnapshot(
            expiry, "lab-tx-" + "1" * 32, 2, InvoiceStatus.CONFIRMED
        )
        result = crypto_gateway.CryptoResult(
            Outcome.SUCCEEDED, "Получено", snapshot=confirmed
        )
        self.concurrently(lambda: topups.finish(job.pk, job.generation, result))
        self.assertEqual(amounts(buyer), (100, 0))
        self.assertEqual(topup.steps.filter(kind=TopUpStep.Kind.CREDIT).count(), 1)
        self.assertEqual(
            topup.steps.filter(kind=TopUpStep.Kind.CRYPTO_CONFIRMED).count(), 1
        )
