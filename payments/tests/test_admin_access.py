import uuid
from unittest.mock import patch

import requests
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.urls import reverse
from pymongo.errors import ServerSelectionTimeoutError
from rest_framework.test import APIClient

from payments.models import Job, Payment, Receipt, Role, Scenario, State
from payments.tests.test_flow import PaymentFixtures, account, amounts


class AdministratorAccess(PaymentFixtures):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.admin = get_user_model().objects.create_superuser(
            username="admin", password="lab-test-password"
        )
        cls.staff = get_user_model().objects.create_user(
            username="staff", is_staff=True
        )
        cls.staff.user_permissions.add(
            Permission.objects.get(
                content_type__app_label="payments", codename="view_payment"
            )
        )
        cls.archive = account("archive", Role.ARCHIVE)
        cls.second_merchant = account("second-shop", Role.MERCHANT)
        cls.unfunded_buyer = account("unfunded-buyer", Role.BUYER)
        cls.inactive_buyer = account("inactive-buyer", Role.BUYER)
        cls.inactive_buyer.user.is_active = False
        cls.inactive_buyer.user.save(update_fields=["is_active"])
        cls.first = Payment.objects.create(
            buyer=cls.buyer,
            merchant=cls.merchant,
            key="first",
            amount=12500,
            currency="RUB",
            scenario=Scenario.DUPLICATE,
            state=State.SUCCEEDED,
        )
        cls.second = Payment.objects.create(
            buyer=cls.buyer,
            merchant=cls.second_merchant,
            key="second",
            amount=200,
            currency="USD",
            scenario=Scenario.DECLINE,
            state=State.DECLINED,
        )
        cls.legacy = Payment.objects.create(
            merchant=cls.archive,
            key="legacy",
            amount=500,
            currency="EUR",
            scenario=Scenario.SUCCESS,
            state=State.SUCCEEDED,
        )

    def setUp(self):
        self.api = APIClient()
        self.api.force_login(self.admin)
        self.payload = {
            "buyer_id": self.buyer.pk,
            "merchant_id": self.merchant.pk,
            "amount": 12500,
            "currency": "RUB",
            "scenario": "timeout",
        }

    def submit(self, payload):
        return self.api.post(
            "/api/payments/", payload, format="json", HTTP_IDEMPOTENCY_KEY="admin-order"
        )

    def test_admin_can_open_panel_before_first_payment(self):
        Payment.objects.all().delete()
        panel = self.api.get("/api/panel/").data
        self.assertEqual(panel["total"], 0)
        self.assertEqual(panel["page"], {"number": 1, "pages": 1})
        self.assertTrue(panel["can_create"])

    def test_admin_form_lists_active_buyers(self):
        panel = self.api.get("/api/panel/").data
        self.assertTrue(panel["can_create"])
        self.assertEqual(
            {item["id"] for item in panel["buyers"]},
            {self.buyer.pk, self.unfunded_buyer.pk},
        )
        self.api.force_login(self.buyer.user)
        self.assertEqual(self.api.get("/api/panel/").data["buyers"], [])

    def test_admin_creation_and_buyer_replay_share_payment_and_reservation(self):
        created = self.submit(self.payload)
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.data["buyer"]["id"], self.buyer.pk)
        payment = Payment.objects.get(pk=created.data["id"])
        self.assertTrue(payment.tracks_balance)
        self.api.force_login(self.buyer.user)
        replay = self.submit({**self.payload, "buyer_id": self.unfunded_buyer.pk})
        self.assertEqual(
            (replay.status_code, replay.data["id"]), (200, created.data["id"])
        )
        self.api.force_login(self.admin)
        conflict = self.submit({**self.payload, "scenario": "decline"})
        self.assertEqual(
            (conflict.status_code, conflict.data["code"]), (409, "idempotency_conflict")
        )
        self.assertEqual(amounts(self.buyer), (12500, 12500))
        self.assertEqual(Job.objects.filter(payment=payment, kind="charge").count(), 1)

    def test_admin_requires_active_buyer_and_sufficient_funds(self):
        missing = {
            field: value for field, value in self.payload.items() if field != "buyer_id"
        }
        response = self.submit(missing)
        self.assertEqual(response.status_code, 400)
        self.assertIn("buyer_id", response.data)
        for buyer_id in (
            self.inactive_buyer.pk,
            self.merchant.pk,
            self.archive.pk,
            "invalid",
        ):
            with self.subTest(buyer_id=buyer_id):
                response = self.submit({**self.payload, "buyer_id": buyer_id})
                self.assertEqual(response.status_code, 400)
                self.assertIn("buyer_id", response.data)

        insufficient = self.submit({**self.payload, "buyer_id": self.unfunded_buyer.pk})
        self.assertEqual(
            (insufficient.status_code, insufficient.data["code"]),
            (409, "insufficient_funds"),
        )
        self.assertFalse(Payment.objects.filter(key="admin-order").exists())
        self.assertFalse(Job.objects.exists())
        self.api.force_login(self.staff)
        self.assertEqual(self.submit(self.payload).status_code, 403)

    def test_only_admin_can_select_balance_owner(self):
        url = "/api/balances/"
        params = {"buyer_id": self.buyer.pk}
        rub = {"currency": "RUB", "available": "25000", "reserved": "0"}
        self.assertIn(rub, self.api.get(url, params).data)
        for params in (
            {},
            {"buyer_id": self.inactive_buyer.pk},
            {"buyer_id": self.merchant.pk},
        ):
            self.assertEqual(self.api.get(url, params).status_code, 400)
        for user in (self.unfunded_buyer.user, self.merchant.user):
            self.api.force_login(user)
            self.assertEqual(
                self.api.get(url, {"buyer_id": self.buyer.pk}).data,
                self.api.get(url).data,
            )
            self.assertNotIn(rub, self.api.get(url).data)
        self.api.force_login(self.staff)
        self.assertEqual(
            self.api.get(url, {"buyer_id": self.buyer.pk}).status_code, 403
        )

    def test_global_journal_reaches_older_payments(self):
        Payment.objects.bulk_create(
            [
                Payment(
                    merchant=self.archive,
                    key=f"extra-{index}",
                    amount=1,
                    currency="EUR",
                    scenario=Scenario.SUCCESS,
                )
                for index in range(100)
            ]
        )
        api = APIClient()
        api.force_login(self.admin)
        self.assertEqual(len(api.get("/api/payments/").data), 100)
        self.assertEqual(api.get("/", {"page": 2}).status_code, 200)
        panel = api.get("/api/panel/", {"page": 2}).data
        self.assertEqual(panel["page"], {"number": 2, "pages": 2})
        self.assertEqual(panel["total"], 103)
        self.assertEqual(api.get("/api/panel/", {"page": 3}).status_code, 404)
        page = api.get("/api/payments/", {"page": 2}).data
        self.assertEqual(
            [row["id"] for row in page],
            [str(payment.pk) for payment in (self.legacy, self.second, self.first)],
        )
        self.assertIsNone(page[0]["buyer"])
        self.assertEqual(api.get("/api/payments/", {"page": 3}).status_code, 404)

    def test_statistics_cover_all_profiles_and_filter_by_scope(self):
        self.client.force_login(self.admin)
        global_report = self.client.get("/api/statistics/").json()
        self.assertEqual(global_report["total"], 3)
        self.assertEqual(
            global_report["amounts"],
            {"UAH": "0.00", "USD": "0.00", "EUR": "5.00", "RUB": "125.00"},
        )
        for profile, total in [
            (self.buyer, 2),
            (self.merchant, 1),
            (self.second_merchant, 1),
            (self.archive, 1),
        ]:
            report = self.client.get("/api/statistics/", {"profile": profile.pk}).json()
            self.assertEqual(report["total"], total)
            self.assertEqual(report["selected_profile"]["id"], profile.pk)
        self.assertEqual(
            self.client.get("/api/statistics/", {"profile": "invalid"}).status_code, 400
        )
        self.client.force_login(self.buyer.user)
        self.assertEqual(
            self.client.get("/statistics/", {"profile": self.archive.pk}).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(
                "/api/statistics/", {"profile": self.archive.pk}
            ).status_code,
            403,
        )

    @patch("payments.diagnostics.audit_client")
    @patch("payments.diagnostics.requests.get")
    def test_direct_access_obeys_roles_and_admin_payments_are_read_only(
        self, psp_get, mongo_client
    ):
        url = reverse("payment_diagnostics", args=[self.legacy.pk])
        diagnostics_api = reverse("diagnostics_api", args=[self.legacy.pk])
        detail = f"/api/payments/{self.legacy.pk}/"
        admin_list = reverse("admin:payments_payment_changelist")
        api = APIClient()
        self.assertEqual(api.get(url).status_code, 302)
        self.assertEqual(api.get(diagnostics_api).status_code, 403)
        for user in (self.buyer.user, self.merchant.user, self.staff):
            api.force_login(user)
            self.assertEqual(api.get(url).status_code, 403)
            self.assertEqual(api.get(diagnostics_api).status_code, 403)
            self.assertEqual(
                api.get(detail).status_code, 403 if user == self.staff else 404
            )
            self.assertEqual(
                api.get(admin_list).status_code, 403 if user == self.staff else 302
            )
        psp_get.assert_not_called()
        mongo_client.assert_not_called()
        api.force_login(self.admin)
        self.assertEqual(api.get(url).status_code, 200)
        self.assertEqual(
            api.get(reverse("diagnostics_api", args=[uuid.uuid4()])).status_code, 404
        )
        self.assertEqual(api.get(detail).data["diagnostics_url"], url)
        self.assertEqual(api.post(detail + "reconcile/").status_code, 403)
        self.assertEqual(
            api.get(reverse("admin:payments_payment_add")).status_code, 403
        )
        listing = api.get(admin_list, {"q": str(self.legacy.pk)})
        self.assertContains(listing, str(self.legacy.pk))
        self.assertEqual(listing.context["cl"].result_count, 1)
        self.assertEqual(
            api.get(admin_list, {"q": "invalid uuid"}).context["cl"].result_count, 0
        )
        for model in ("profile", "entry", "receipt", "job"):
            self.assertEqual(
                api.get(reverse(f"admin:payments_{model}_changelist")).status_code, 200
            )
        change = reverse("admin:payments_payment_change", args=[self.legacy.pk])
        self.assertContains(api.get(change), url)
        self.assertEqual(api.post(change, {"amount": 1}).status_code, 403)
        self.legacy.refresh_from_db()
        self.assertEqual(self.legacy.amount, 500)

    @patch("payments.diagnostics.audit_client")
    @patch("payments.diagnostics.requests.get")
    def test_diagnostics_show_sql_and_external_records_for_the_selected_payment(
        self, psp_get, mongo_client
    ):
        entry = self.first.entries.create(
            state=State.SUCCEEDED, reason="Платёж подтверждён"
        )
        job = self.first.job_set.create(entry=entry, kind="audit", done=True)
        receipt = Receipt.objects.create(
            payment=self.first,
            event_id=uuid.uuid4(),
            state=State.SUCCEEDED,
            deliveries=2,
        )
        psp_get.return_value.status_code = 200
        psp_get.return_value.json.return_value = {
            "payment_id": str(self.first.pk),
            "amount": self.first.amount,
            "currency": self.first.currency,
            "scenario": self.first.scenario,
            "state": self.first.state,
            "posts": 1,
            "debits": 1,
        }
        find = mongo_client.return_value.payments.audit.find
        find.return_value.sort.return_value = [
            {
                "_id": entry.pk,
                "state": entry.state,
                "reason": entry.reason,
                "created": entry.created,
            }
        ]
        self.client.force_login(self.admin)
        report = self.client.get(
            reverse("diagnostics_api", args=[self.first.pk])
        ).json()
        self.assertEqual(report["entries"][0]["reason"], "Платёж подтверждён")
        self.assertEqual(report["audit"][0]["reason"], "Платёж подтверждён")
        self.assertEqual(report["receipts"][0]["event_id"], str(receipt.event_id))
        self.assertEqual(report["psp"]["debits"], 1)
        self.assertEqual(report["audit"][0]["entry_id"], entry.pk)
        self.assertEqual([row["id"] for row in report["jobs"]], [job.pk])
        self.assertTrue(psp_get.call_args.args[0].endswith(f"/charges/{self.first.pk}"))
        self.assertEqual(find.call_args.args[0], {"payment_id": str(self.first.pk)})

    @patch("payments.diagnostics.audit_client")
    @patch("payments.diagnostics.requests.get")
    def test_missing_and_unavailable_sources_preserve_local_history(
        self, psp_get, mongo_client
    ):
        self.legacy.entries.create(state=State.SUCCEEDED, reason="Архивная история")
        self.client.force_login(self.admin)
        url = reverse("diagnostics_api", args=[self.legacy.pk])
        psp_get.return_value.status_code = 404
        mongo_client.side_effect = ServerSelectionTimeoutError()
        report = self.client.get(url).json()
        self.assertEqual(report["entries"][0]["reason"], "Архивная история")
        self.assertEqual(
            (report["psp_status"], report["audit_status"]), ("missing", "unavailable")
        )
        psp_get.side_effect = requests.Timeout()
        mongo_client.side_effect = None
        mongo_client.return_value.payments.audit.find.return_value.sort.return_value = (
            []
        )
        report = self.client.get(url).json()
        self.assertEqual(report["entries"][0]["reason"], "Архивная история")
        self.assertEqual(
            (report["psp_status"], report["audit_status"]), ("unavailable", "missing")
        )
