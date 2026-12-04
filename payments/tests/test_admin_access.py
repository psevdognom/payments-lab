import uuid
from unittest.mock import patch

import requests
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.urls import reverse
from pymongo.errors import ServerSelectionTimeoutError
from rest_framework.test import APIClient

from payments.models import Payment, Receipt, Role, Scenario, State
from payments.tests.test_flow import PaymentFixtures, account


class AdministratorAccess(PaymentFixtures):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.admin = get_user_model().objects.create_superuser(username="admin", password="lab-test-password")
        cls.staff = get_user_model().objects.create_user(username="staff", is_staff=True)
        cls.staff.user_permissions.add(Permission.objects.get(content_type__app_label="payments", codename="view_payment"))
        cls.archive = account("archive", Role.ARCHIVE)
        cls.second_merchant = account("second-shop", Role.MERCHANT)
        cls.first = Payment.objects.create(buyer=cls.buyer, merchant=cls.merchant, key="first", amount=12500,
                                           currency="RUB", scenario=Scenario.DUPLICATE, state=State.SUCCEEDED)
        cls.second = Payment.objects.create(buyer=cls.buyer, merchant=cls.second_merchant, key="second", amount=200,
                                            currency="USD", scenario=Scenario.DECLINE, state=State.DECLINED)
        cls.legacy = Payment.objects.create(merchant=cls.archive, key="legacy", amount=500, currency="EUR",
                                            scenario=Scenario.SUCCESS, state=State.SUCCEEDED)

    def test_global_journal_reaches_older_payments(self):
        Payment.objects.bulk_create([
            Payment(merchant=self.archive, key=f"extra-{index}", amount=1, currency="EUR", scenario=Scenario.SUCCESS)
            for index in range(100)
        ])
        api = APIClient()
        api.force_login(self.admin)
        self.assertEqual(len(api.get("/api/payments/").data), 100)
        html = api.get("/", {"page": 2})
        self.assertContains(html, "Общий журнал")
        self.assertContains(html, "Страница 2 из 2")
        self.assertContains(html, str(self.legacy.pk))
        self.assertEqual(html.context["total"], 103)
        page = api.get("/api/payments/", {"page": 2}).data
        self.assertEqual([row["id"] for row in page], [str(payment.pk) for payment in (self.legacy, self.second, self.first)])
        self.assertIsNone(page[0]["buyer"])
        self.assertEqual(api.get("/api/payments/", {"page": 3}).status_code, 404)

    def test_statistics_cover_all_profiles_and_filter_by_scope(self):
        self.client.force_login(self.admin)
        global_report = self.client.get("/statistics/")
        self.assertEqual(global_report.context["total"], 3)
        self.assertEqual(dict(global_report.context["amounts"]), {"RUB": 125, "USD": 0, "EUR": 5})
        for profile, total in [(self.buyer, 2), (self.merchant, 1), (self.second_merchant, 1), (self.archive, 1)]:
            report = self.client.get("/statistics/", {"profile": profile.pk})
            self.assertEqual(report.context["total"], total)
            self.assertEqual(report.context["selected_profile"], profile)
        self.assertEqual(self.client.get("/statistics/", {"profile": "invalid"}).status_code, 400)
        self.client.force_login(self.buyer.user)
        self.assertEqual(self.client.get("/statistics/", {"profile": self.archive.pk}).status_code, 403)

    @patch("payments.diagnostics.audit_client")
    @patch("payments.diagnostics.requests.get")
    def test_direct_access_obeys_roles_and_admin_payments_are_read_only(self, psp_get, mongo_client):
        url = reverse("payment_diagnostics", args=[self.legacy.pk])
        detail = f"/api/payments/{self.legacy.pk}/"
        admin_list = reverse("admin:payments_payment_changelist")
        api = APIClient()
        self.assertEqual(api.get(url).status_code, 302)
        for user in (self.buyer.user, self.merchant.user, self.staff):
            api.force_login(user)
            self.assertEqual(api.get(url).status_code, 403)
            self.assertEqual(api.get(detail).status_code, 403 if user == self.staff else 404)
            self.assertEqual(api.get(admin_list).status_code, 403 if user == self.staff else 302)
        psp_get.assert_not_called()
        mongo_client.assert_not_called()
        api.force_login(self.admin)
        self.assertEqual(api.get(detail).data["diagnostics_url"], url)
        self.assertEqual(api.post("/api/payments/").status_code, 403)
        self.assertEqual(api.post(detail + "reconcile/").status_code, 403)
        listing = api.get(admin_list, {"q": str(self.legacy.pk)})
        self.assertContains(listing, str(self.legacy.pk))
        self.assertEqual(listing.context["cl"].result_count, 1)
        self.assertEqual(api.get(admin_list, {"q": "invalid uuid"}).context["cl"].result_count, 0)
        for model in ("profile", "entry", "receipt", "job"):
            self.assertEqual(api.get(reverse(f"admin:payments_{model}_changelist")).status_code, 200)
        change = reverse("admin:payments_payment_change", args=[self.legacy.pk])
        self.assertContains(api.get(change), url)
        self.assertEqual(api.post(change, {"amount": 1}).status_code, 403)
        self.legacy.refresh_from_db()
        self.assertEqual(self.legacy.amount, 500)

    @patch("payments.diagnostics.audit_client")
    @patch("payments.diagnostics.requests.get")
    def test_diagnostics_show_sql_and_external_records_for_the_selected_payment(self, psp_get, mongo_client):
        entry = self.first.entries.create(state=State.SUCCEEDED, reason="Платёж подтверждён")
        job = self.first.job_set.create(entry=entry, kind="audit", done=True)
        receipt = Receipt.objects.create(payment=self.first, event_id=uuid.uuid4(), state=State.SUCCEEDED, deliveries=2)
        psp_get.return_value.status_code = 200
        psp_get.return_value.json.return_value = {
            "payment_id": str(self.first.pk), "amount": self.first.amount, "currency": self.first.currency,
            "scenario": self.first.scenario, "state": self.first.state, "posts": 1, "debits": 1,
        }
        find = mongo_client.return_value.payments.audit.find
        find.return_value.sort.return_value = [{"_id": entry.pk, "state": entry.state, "reason": entry.reason,
                                                "created": entry.created}]
        self.client.force_login(self.admin)
        response = self.client.get(reverse("payment_diagnostics", args=[self.first.pk]))
        self.assertContains(response, "Платёж подтверждён", count=2)
        self.assertContains(response, str(receipt.pk))
        self.assertEqual(response.context["psp"]["debits"], 1)
        self.assertEqual(response.context["audit"][0]["entry_id"], entry.pk)
        self.assertEqual(list(response.context["jobs"]), [job])
        self.assertTrue(psp_get.call_args.args[0].endswith(f"/charges/{self.first.pk}"))
        self.assertEqual(find.call_args.args[0], {"payment_id": str(self.first.pk)})

    @patch("payments.diagnostics.audit_client")
    @patch("payments.diagnostics.requests.get")
    def test_missing_and_unavailable_sources_preserve_local_history(self, psp_get, mongo_client):
        self.legacy.entries.create(state=State.SUCCEEDED, reason="Архивная история")
        self.client.force_login(self.admin)
        url = reverse("payment_diagnostics", args=[self.legacy.pk])
        psp_get.return_value.status_code = 404
        mongo_client.side_effect = ServerSelectionTimeoutError()
        response = self.client.get(url)
        self.assertContains(response, "Архивная история")
        self.assertContains(response, "Mock PSP не нашёл")
        self.assertContains(response, "Аудит MongoDB недоступен")
        psp_get.side_effect = requests.Timeout()
        mongo_client.side_effect = None
        mongo_client.return_value.payments.audit.find.return_value.sort.return_value = []
        response = self.client.get(url)
        self.assertContains(response, "Архивная история")
        self.assertContains(response, "Реестр Mock PSP недоступен")
        self.assertContains(response, "В MongoDB пока нет записей")
