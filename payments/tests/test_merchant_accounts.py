import uuid
from unittest.mock import patch

import requests
from django.conf import settings
from django.contrib.admin.models import ADDITION, CHANGE, LogEntry
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape
from rest_framework.test import APIClient

from mock_psp import server
from payments import faults, services
from payments.flow_codes import Action
from payments.merchant_auth import lab_token
from payments.models import Job, MerchantAccount, Payment, Role, State
from payments.provider_codes import PAYPAL_CAPTURES, PAYPAL_TOKEN, Provider
from payments.statuses import ReceiptMode

from .test_flow import PaymentFixtures, account, amounts, current
from .test_topups import LocalPSP

URL = "/api/merchant-accounts/"
MERCHANTS = URL + "merchants/"
ADMIN_PAGE = "/merchant-accounts/"
DETAILS = {
    "paypal": {
        "merchant_id": "YXZY75W2GKDQE",
        "email_address": "shop@example.test",
        "client_id": "lab-client",
    },
    "wise": {
        "profile_id": 123456,
        "balance_id": "654321",
        "account_details_id": "4321",
    },
    "skrill": {"merchant_id": "9999981", "email": "seller@example.test"},
    "mock": {"account_id": "shop-main"},
    "crypto": {"asset": "USDT", "network": "tron", "address": "lab-tron-shop"},
}


class AccountFixtures(PaymentFixtures):
    def setUp(self):
        self.owner = APIClient()
        self.owner.force_login(self.merchant.user)
        self.api = APIClient()
        self.api.force_login(self.buyer.user)

    def add(self, provider="paypal", **changes):
        payload = {
            "label": "Основной",
            "provider": provider,
            "currency": "USD",
            "details": DETAILS[provider],
        }
        result = self.owner.post(URL, payload | changes, format="json")
        self.assertEqual(result.status_code, 201, result.data)
        return result.data["id"]

    def update(self, identifier, **changes):
        result = self.owner.patch(f"{URL}{identifier}/", changes, format="json")
        self.assertEqual(result.status_code, 200, result.data)
        return result.data

    def pay(self, key, provider="paypal", **changes):
        payload = dict(
            amount=1299, currency="USD", provider=provider, merchant_id=self.merchant.pk
        )
        return self.api.post(
            "/api/payments/", payload | changes, format="json", HTTP_IDEMPOTENCY_KEY=key
        )


class MerchantAccountsAPI(AccountFixtures):
    def test_owner_only_and_public_options(self):
        first = self.add()
        second = self.add(
            label="Резерв", details=DETAILS["paypal"] | {"merchant_id": "123456789ABCD"}
        )
        self.assertEqual(
            [a["id"] for a in self.owner.get(URL).data["accounts"]], [first, second]
        )
        self.assertEqual(self.api.get(URL).status_code, 403)
        self.assertEqual(self.api.post(URL, {}, format="json").status_code, 403)
        panel = self.api.get("/api/panel/")
        options = panel.data["merchants"][0]["accounts"]["paypal"]
        self.assertEqual([a["id"] for a in options], [first, second])
        self.assertEqual(set(options[0]), {"id", "label", "currency"})
        self.assertNotContains(panel, "shop@example.test")
        other = account("other", Role.MERCHANT)
        self.owner.force_login(other.user)
        self.assertEqual(self.owner.get(URL).data["accounts"], [])
        self.assertEqual(
            self.owner.patch(
                f"{URL}{first}/", {"active": False}, format="json"
            ).status_code,
            404,
        )
        self.assertEqual(
            self.pay(
                "other", merchant_id=other.pk, merchant_account_id=first
            ).status_code,
            400,
        )
        self.assertFalse(Payment.objects.exists())

    def test_schema_and_recipient_immutability(self):
        identifier = self.add()
        data = dict(provider="paypal", label="Copy", details=DETAILS["paypal"])
        self.assertEqual(self.owner.post(URL, data, format="json").status_code, 409)
        for changes in (
            {"details": {"merchant_id": "bad"}},
            {"details": DETAILS["paypal"] | {"client_secret": "not-allowed"}},
            {"provider": "wise", "details": DETAILS["wise"]},
            {
                "provider": "crypto",
                "details": DETAILS["crypto"] | {"network": "bitcoin"},
            },
            {"provider": "unknown"},
            {"receipt_mode": "fake"},
            {"pending_checks": 7},
        ):
            self.assertEqual(
                self.owner.post(URL, data | changes, format="json").status_code, 400
            )
        self.assertEqual(
            self.owner.patch(
                f"{URL}{identifier}/", {"details": DETAILS["paypal"]}, format="json"
            ).status_code,
            400,
        )
        self.assertEqual(MerchantAccount.objects.count(), 1)

    def test_routing_and_replays_after_disabling(self):
        first = self.add("mock")
        second = self.add("mock", details={"account_id": "shop-two"})
        for data in (
            {"provider": "wise", "merchant_account_id": first},
            {"provider": "mock", "merchant_account_id": first, "currency": "RUB"},
            {"provider": "mock", "merchant_account_id": str(uuid.uuid4())},
            {"provider": "crypto"},
        ):
            self.assertEqual(self.pay("bad", **data).status_code, 400)
        self.assertEqual(amounts(self.buyer, "USD"), (25000, 0))
        self.assertFalse(Job.objects.exists())
        self.assertEqual(self.pay("one", "mock").data["merchant_account_id"], first)
        self.assertEqual(
            self.pay("two", "mock", merchant_account_id=second).data[
                "merchant_account_id"
            ],
            second,
        )
        self.update(first, active=False)
        self.assertEqual(self.pay("one", "mock").data["merchant_account_id"], first)
        self.assertEqual(self.pay("three", "mock").data["merchant_account_id"], second)
        self.assertEqual(
            self.pay("two", "mock", merchant_account_id=first).status_code, 409
        )
        self.assertEqual(
            self.pay("four", "mock", merchant_account_id=first).status_code, 400
        )
        self.update(second, active=False)
        self.assertEqual(
            self.pay("two", "mock", merchant_account_id=second).status_code, 200
        )
        self.assertEqual(self.pay("four", "mock").status_code, 400)
        self.assertEqual(amounts(self.buyer, "USD"), (21103, 3897))


class AdministratorMerchantAccounts(AccountFixtures):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.admin = get_user_model().objects.create_superuser(username="admin")
        cls.staff = get_user_model().objects.create_user(
            username="staff", is_staff=True
        )
        cls.other = account("another-shop", Role.MERCHANT)
        cls.archive = account("old", Role.ARCHIVE)
        cls.inactive = account("disabled", Role.MERCHANT)
        cls.inactive.user.is_active = False
        cls.inactive.user.save(update_fields=["is_active"])

    def setUp(self):
        super().setUp()
        self.manager = APIClient()
        self.manager.force_login(self.admin)
        self.payload = {
            "merchant_id": self.other.pk,
            "provider": "skrill",
            "label": "Skrill EUR",
            "currency": "EUR",
            "details": DETAILS["skrill"],
        }

    def test_administrator_selects_only_active_merchants(self):
        self.assertEqual(self.manager.get(ADMIN_PAGE).status_code, 200)
        options = self.manager.get(MERCHANTS)
        self.assertIn("no-store", options["Cache-Control"])
        self.assertEqual(
            {shop["id"] for shop in options.data}, {self.merchant.pk, self.other.pk}
        )
        self.assertEqual(self.manager.get(URL).status_code, 400)
        self.assertEqual(
            self.manager.get(URL + "?merchant_id=1&merchant_id=2").status_code, 400
        )
        self.assertEqual(
            self.manager.post(URL, {"provider": "mock"}, format="json").status_code, 400
        )
        for invalid in (
            self.buyer.pk,
            self.archive.pk,
            self.inactive.pk,
            10**30,
            0,
            self.other.pk + 0.1,
        ):
            data = {"merchant_id": invalid}
            self.assertEqual(self.manager.get(URL, data).status_code, 400)
            self.assertEqual(
                self.manager.post(URL, self.payload | data, format="json").status_code,
                400,
            )
        self.assertEqual(
            self.manager.post(
                f"{URL}?merchant_id={self.merchant.pk}", self.payload, format="json"
            ).status_code,
            400,
        )
        self.assertFalse(MerchantAccount.objects.exists())

    def test_non_admin_cannot_select_a_merchant(self):
        self.assertEqual(self.client.get(ADMIN_PAGE).status_code, 302)
        self.assertEqual(self.client.get(MERCHANTS).status_code, 403)
        identifier = self.add("crypto")
        for user in (
            self.buyer.user,
            self.merchant.user,
            self.staff,
            self.archive.user,
        ):
            self.api.force_login(user)
            self.assertEqual(self.api.get(ADMIN_PAGE).status_code, 403)
            self.assertEqual(self.api.get(MERCHANTS).status_code, 403)
            self.assertEqual(
                self.api.get(URL, {"merchant_id": self.other.pk}).status_code, 403
            )
            self.assertEqual(
                self.api.post(URL, self.payload, format="json").status_code, 403
            )
            self.assertEqual(
                self.api.patch(
                    f"{URL}{identifier}/",
                    {"merchant_id": self.other.pk, "active": False},
                    format="json",
                ).status_code,
                403,
            )
        self.assertTrue(MerchantAccount.objects.get().active)

    def test_create_and_change_account_only_inside_selected_shop(self):
        response = self.manager.post(URL, self.payload, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        identifier = response.data["id"]
        self.assertEqual(response.data["details"], DETAILS["skrill"])
        self.assertEqual(
            self.manager.post(URL, self.payload, format="json").status_code, 409
        )
        self.assertEqual(self.owner.get(URL).data["accounts"], [])
        self.owner.force_login(self.other.user)
        owned = self.owner.get(URL).data
        self.assertEqual(
            owned, self.manager.get(URL, {"merchant_id": self.other.pk}).data
        )
        self.assertEqual(owned["accounts"], [response.data])
        update_url = f"{URL}{identifier}/"
        changes = {
            "active": False,
            "label": "Запасной",
            "pending_checks": 3,
            "receipt_mode": "wrong_account",
        }
        self.assertEqual(
            self.manager.patch(update_url, changes, format="json").status_code, 400
        )
        self.assertEqual(
            self.manager.patch(
                update_url, changes | {"merchant_id": self.merchant.pk}, format="json"
            ).status_code,
            404,
        )
        self.assertTrue(MerchantAccount.objects.get().active)
        changed = self.manager.patch(
            update_url, changes | {"merchant_id": self.other.pk}, format="json"
        )
        self.assertEqual(changed.status_code, 200)
        self.assertEqual(changed.data, response.data | changes)
        self.assertEqual(self.owner.get(URL).data["accounts"], [changed.data])
        self.assertNotContains(self.api.get("/api/panel/"), identifier)
        history = LogEntry.objects.filter(
            user=self.admin, object_id=identifier
        ).order_by("pk")
        self.assertEqual(
            list(history.values_list("action_flag", flat=True)), [ADDITION, CHANGE]
        )
        self.assertIn("receipt_mode", history.last().change_message)
        for entry in history:
            self.assertNotIn(DETAILS["skrill"]["email"], str(entry))
        self.assertEqual(
            self.pay(
                "off",
                "skrill",
                merchant_id=self.other.pk,
                currency="EUR",
                merchant_account_id=identifier,
            ).status_code,
            400,
        )

    def test_admin_can_correct_an_unused_recipient_with_the_provider_schema(self):
        identifier = self.add("wise")
        url = f"{URL}{identifier}/"
        target = {"merchant_id": self.merchant.pk}
        for invalid in (
            {"provider": "skrill"},
            {"details": DETAILS["skrill"]},
            {"details": DETAILS["wise"] | {"token": "not-allowed"}},
            {"currency": ""},
            {"in_use": False},
        ):
            result = self.manager.patch(url, target | invalid, format="json")
            self.assertEqual(result.status_code, 400, result.data)
        details = DETAILS["wise"] | {"balance_id": "1654321"}
        self.add("wise", details=details)
        duplicate = self.manager.patch(
            url, target | {"details": details}, format="json"
        )
        self.assertEqual(duplicate.status_code, 409)
        details = details | {"profile_id": 5342}
        changed = self.manager.patch(
            url, target | {"details": details, "currency": "EUR"}, format="json"
        )
        self.assertEqual(changed.status_code, 200, changed.data)
        self.assertFalse(changed.data["in_use"])
        self.assertEqual(changed.data["details"], details)
        record = MerchantAccount.objects.get(pk=identifier)
        self.assertEqual(record.external_id, "5342/1654321")
        self.assertEqual(record.currency, "EUR")
        self.assertEqual(LogEntry.objects.filter(user=self.admin).count(), 1)

    def test_admin_cannot_redirect_a_payment_or_its_backup(self):
        primary = self.add("mock")
        backup = self.add("wise")
        unused = self.add("crypto")
        target = {"merchant_id": self.merchant.pk}
        result = self.pay("reserved", "mock", fallback_providers=["wise"])
        self.assertEqual(result.status_code, 201, result.data)
        accounts = self.manager.get(URL, target).data["accounts"]
        self.assertEqual(
            {item["id"]: item["in_use"] for item in accounts},
            {primary: True, backup: True, unused: False},
        )
        for identifier in (primary, backup):
            endpoint = f"{URL}{identifier}/"
            for changes in ({"currency": "EUR"}, {"details": {"account_id": "other"}}):
                result = self.manager.patch(endpoint, target | changes, format="json")
                self.assertEqual(result.status_code, 400, result.data)
            changed = self.manager.patch(
                endpoint, target | {"active": False}, format="json"
            )
            self.assertEqual(changed.status_code, 200)
            self.assertTrue(changed.data["in_use"])
        self.assertEqual(
            Payment.objects.get().account_route, {"mock": primary, "wise": backup}
        )
        self.assertEqual(
            MerchantAccount.objects.get(pk=backup).details, DETAILS["wise"]
        )

    def test_django_admin_shortcuts_use_the_same_protected_editor(self):
        identifier = self.add("wise")
        profiles = self.manager.get(reverse("admin:payments_profile_changelist"))
        link = f"{ADMIN_PAGE}?merchant_id={self.merchant.pk}"
        self.assertContains(profiles, link)
        self.assertNotContains(profiles, f"{ADMIN_PAGE}?merchant_id={self.inactive.pk}")
        self.assertNotContains(profiles, f"{ADMIN_PAGE}?merchant_id={self.buyer.pk}")
        detail = self.manager.get(
            reverse("admin:payments_profile_change", args=[self.merchant.pk])
        )
        self.assertContains(detail, link)
        account_link = escape(f"{link}&account_id={identifier}")
        self.assertContains(
            self.manager.get(reverse("admin:payments_merchantaccount_changelist")),
            account_link,
        )
        account_url = reverse(
            "admin:payments_merchantaccount_change", args=[identifier]
        )
        self.assertContains(self.manager.get(account_url), account_link)
        self.assertEqual(
            self.manager.post(account_url, {"active": False}).status_code, 403
        )
        add_url = reverse("admin:payments_merchantaccount_add")
        self.assertRedirects(self.manager.get(add_url), ADMIN_PAGE + "?new=1")
        self.assertEqual(self.manager.post(add_url, {}).status_code, 405)
        self.manager.force_login(self.staff)
        self.assertEqual(self.manager.get(add_url).status_code, 403)
        self.assertEqual(self.manager.get(account_url).status_code, 403)


class ReceiptContracts(LocalPSP, AccountFixtures):
    def setUp(self):
        LocalPSP.setUp(self)
        AccountFixtures.setUp(self)

    def run_job(self, payment, kind):
        job = current(payment, kind)
        Job.objects.filter(pk=job.pk).update(due=timezone.now())
        with self.captureOnCommitCallbacks(execute=True):
            services.execute(job.pk)
        payment.refresh_from_db()
        return job.pk

    def start(self, provider="paypal", key="order", **changes):
        result = self.pay(key, provider, **changes)
        self.assertEqual(result.status_code, 201, result.data)
        payment = Payment.objects.get(pk=result.data["id"])
        self.run_job(payment, "charge")
        return payment

    def test_admin_configured_destinations_credit_the_selected_merchant(self):
        self.owner.force_login(
            get_user_model().objects.create_superuser(username="admin")
        )
        shop = account("second-shop", Role.MERCHANT)
        self.add(
            "wise", merchant_id=shop.pk, details=DETAILS["wise"] | {"balance_id": "456"}
        )
        for index, provider in enumerate(("crypto", "wise", "skrill"), start=1):
            with self.subTest(provider=provider):
                identifier = self.add(provider, merchant_id=shop.pk, pending_checks=1)
                payment = self.start(
                    provider,
                    key=provider,
                    merchant_id=shop.pk,
                    merchant_account_id=identifier,
                )
                self.assertEqual(str(payment.merchant_account_id), identifier)
                self.assertEqual(payment.merchant_account.details, DETAILS[provider])
                self.run_job(payment, "check")
                self.assertEqual(payment.state, State.UNKNOWN)
                self.run_job(payment, "check")
                self.assertEqual(payment.state, State.SUCCEEDED)
                self.assertEqual(amounts(shop, "USD"), (index * 1299, 0))
        self.assertEqual(amounts(self.buyer, "USD"), (25000 - 3 * 1299, 0))
        self.assertFalse(Payment.objects.filter(merchant=self.merchant).exists())

    def test_native_receipts_pending_then_confirmed_once(self):
        statuses = {
            "paypal": "COMPLETED",
            "wise": "CREDITED",
            "skrill": "2",
            "mock": "succeeded",
            "crypto": "confirmed",
        }
        for provider in Provider:
            with self.subTest(provider=provider):
                identifier = self.add(provider, pending_checks=1)
                payment = self.start(provider, key=provider)
                self.assertEqual(str(payment.merchant_account_id), identifier)
                self.assertTrue(payment.provider_reference)
                self.assertEqual(payment.state, State.UNKNOWN)
                self.assertEqual(amounts(self.buyer, "USD")[1], 1299)
                self.run_job(payment, "check")
                self.assertEqual(payment.state, State.UNKNOWN)
                self.assertTrue(payment.provider_status)
                last = self.run_job(payment, "check")
                services.execute(last)
                self.assertEqual(payment.state, State.SUCCEEDED)
                self.assertEqual(payment.provider_status, statuses[provider])
                self.assertEqual(server.lookup(str(payment.pk))[1]["posts"], 1)
                self.assertEqual(
                    payment.entries.filter(state=State.SUCCEEDED).count(), 1
                )
                routes = list(
                    payment.flow_events.filter(action=Action.PSP_REQUEST).values_list(
                        "data__route", flat=True
                    )
                )
                self.assertEqual(
                    routes.count(PAYPAL_TOKEN), 2 if provider == Provider.PAYPAL else 0
                )
                self.assertEqual(
                    len([route for route in routes if route != PAYPAL_TOKEN]), 3
                )
                self.assertNotIn(
                    "@example.test", str(list(payment.flow_events.values_list("data")))
                )
        self.assertEqual(amounts(self.merchant, "USD"), (6495, 0))

    def test_error_modes_and_manual_reconciliation(self):
        identifier = self.add()
        payment = self.start()
        for mode in (
            "missing",
            "wrong_amount",
            "wrong_account",
            "wrong_payment",
            "wrong_currency",
            "unavailable",
        ):
            self.update(identifier, receipt_mode=mode)
            self.run_job(payment, "check")
            self.assertEqual(amounts(self.buyer, "USD"), (23701, 1299))
            self.assertFalse(
                Job.objects.filter(payment=payment, kind="charge", done=False).exists()
            )
        self.assertEqual(payment.state, State.REVIEW)
        self.update(identifier, receipt_mode="normal", active=False)
        result = self.owner.post(f"/api/payments/{payment.pk}/reconcile/")
        self.assertEqual(result.status_code, 202)
        self.run_job(payment, "inspect")
        self.assertEqual((payment.state, payment.charges), (State.SUCCEEDED, 1))
        self.assertEqual(amounts(self.merchant, "USD"), (1299, 0))

    def test_wrong_recipient_and_recovery_after_lost_post_for_all_services(self):
        for provider in Provider:
            with self.subTest(provider=provider):
                identifier = self.add(provider, receipt_mode=ReceiptMode.WRONG_ACCOUNT)
                payment = self.start(
                    provider, key=provider, fault_service="psp", fault_mode="after"
                )
                self.assertFalse(payment.provider_reference)
                self.run_job(payment, "check")
                self.assertTrue(payment.provider_reference)
                self.assertEqual(payment.state, State.UNKNOWN)
                self.update(identifier, receipt_mode=ReceiptMode.NORMAL)
                self.run_job(payment, "check")
                self.assertEqual(payment.state, State.SUCCEEDED)
                self.assertEqual(server.lookup(str(payment.pk))[1]["posts"], 1)

    def test_webhook_cannot_bypass_verification(self):
        self.add(receipt_mode="pending")
        payment = self.start(scenario="duplicate")
        with patch("mock_psp.server.requests.post") as callback:
            callback.return_value.status_code = 200
            server.send_next()
        payload = callback.call_args.kwargs
        for duplicate in (False, True):
            response = self.api.post(
                "/api/webhooks/psp/",
                payload["data"],
                content_type="application/json",
                HTTP_X_SIGNATURE=payload["headers"]["X-Signature"],
                HTTP_X_TIMESTAMP=payload["headers"]["X-Timestamp"],
            )
            self.assertEqual(response.data, {"duplicate": duplicate})
        self.run_job(payment, "check")
        self.assertEqual(payment.state, State.UNKNOWN)
        self.assertEqual(amounts(self.buyer, "USD"), (23701, 1299))
        url = self.psp_url + PAYPAL_CAPTURES.format(
            reference=payment.provider_reference
        )
        self.assertEqual(requests.get(url, timeout=2).status_code, 401)

    def test_oauth_tokens_are_scoped_to_the_recipient(self):
        first = self.add()
        second = self.add(details=DETAILS["paypal"] | {"merchant_id": "123456789ABCD"})
        one = self.start(key="first", merchant_account_id=first)
        two = self.start(key="second", merchant_account_id=second)
        token_url = self.psp_url + PAYPAL_TOKEN
        form = {"grant_type": "client_credentials"}
        client = DETAILS["paypal"]["client_id"]
        self.assertEqual(
            requests.post(
                token_url, data=form, auth=(client, "wrong"), timeout=2
            ).status_code,
            401,
        )
        secret = lab_token(settings.MERCHANT_API_SECRET, "paypal", first)
        token = requests.post(
            token_url, data=form, auth=(client, secret), timeout=2
        ).json()["access_token"]
        for payment, expected in ((one, 200), (two, 401)):
            url = self.psp_url + PAYPAL_CAPTURES.format(
                reference=payment.provider_reference
            )
            response = requests.get(
                url, headers={"Authorization": "Bearer " + token}, timeout=2
            )
            self.assertEqual(response.status_code, expected)
        self.run_job(one, "check")
        trace = str(list(one.flow_events.values_list("data")))
        for value in (client, secret, token, DETAILS["paypal"]["email_address"]):
            self.assertNotIn(value, trace)

    def test_limit_unauthorized_and_timeout_retry_only_the_lookup(self):
        identifier = self.add("wise")
        payment = self.start("wise")
        for mode in ("limited", "unauthorized", "timeout", "normal"):
            self.update(identifier, receipt_mode=mode)
            self.run_job(payment, "check")
            self.assertEqual(
                payment.state, State.SUCCEEDED if mode == "normal" else State.UNKNOWN
            )
            if mode == "limited":
                self.assertGreater(
                    (current(payment, "check").due - timezone.now()).total_seconds(), 3
                )
        self.assertEqual((payment.charges, payment.checks), (1, 4))
        self.assertEqual(amounts(self.merchant, "USD"), (1299, 0))

    def test_rejected_charge_releases_reservation_without_receipt(self):
        self.add("skrill")
        payment = self.start("skrill", scenario="decline")
        self.assertEqual((payment.state, payment.checks), (State.DECLINED, 0))
        self.assertEqual(amounts(self.buyer, "USD"), (25000, 0))

    def test_provider_switch_pins_backup_before_submission(self):
        primary = self.add("wise")
        backup = self.add("paypal", receipt_mode="pending")
        faults.configure(
            self.buyer.user_id,
            [dict(service="wise", duration_seconds=30, mode="before")],
            [],
        )
        order = dict(merchant_account_id=primary, fallback_providers=["paypal"])
        payment = self.start("wise", **order)
        self.assertEqual(
            (payment.provider, str(payment.merchant_account_id)), ("paypal", backup)
        )
        self.assertEqual(self.pay("order", "wise", **order).status_code, 200)
        self.run_job(payment, "check")
        self.assertEqual(payment.state, State.UNKNOWN)
        self.update(backup, receipt_mode="normal")
        self.run_job(payment, "check")
        self.assertEqual(payment.state, State.SUCCEEDED)
