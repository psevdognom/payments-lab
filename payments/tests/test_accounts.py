from decimal import Decimal
from unittest.mock import call, patch

from redis.exceptions import ConnectionError as RedisConnectionError
from rest_framework.test import APIClient

from infrastructure.rate_limit import RateLimitResult
from payments import balances, services
from payments.management.commands.seed_demo_payments import demo_orders
from payments.models import Payment, Role, Scenario, State
from payments.tests.test_flow import PaymentFixtures, account
from payments.throttles import MerchantThrottle


class AccountAccess(PaymentFixtures):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.other_buyer = account("other-buyer", Role.BUYER)
        balances.fund(cls.other_buyer, "USD", 25000)
        balances.fund(cls.other_buyer, "EUR", 25000)
        cls.other_merchant = account("other-merchant", Role.MERCHANT)
        cls.archive = account("lab-archive", Role.ARCHIVE)

    def test_monitor_filters_and_isolates_payments(self):
        with self.captureOnCommitCallbacks(execute=True):
            payment = self.order()
        api = APIClient()
        self.assertEqual(api.get("/api/monitor/").status_code, 403)
        api.force_login(self.other_buyer.user)
        self.assertEqual(api.get("/api/monitor/").json()["total"], 0)
        for user in (self.buyer.user, self.merchant.user):
            api.force_login(user)
            for query in (str(payment.pk), self.buyer.display_name):
                response = api.get("/api/monitor/", {"q": query})
                self.assertIn("no-store", response["Cache-Control"])
                (row,) = response.json()["payments"]
                self.assertEqual(row["id"], str(payment.pk))
                self.assertTrue(row["tracks_balance"])
                self.assertEqual(row["state"], State.PENDING)
                self.assertTrue(row["last_event"]["action"])
            self.assertEqual(
                api.get("/api/monitor/", {"state": State.DECLINED}).json()["total"], 0
            )

    def test_login_profile_and_logout_with_csrf(self):
        api = APIClient(enforce_csrf_checks=True)
        self.assertRedirects(api.get("/profile/"), "/login/?next=/profile/")
        self.assertEqual(api.get("/api/payments/").status_code, 403)
        api.get("/login/")
        result = api.post(
            "/login/",
            {
                "username": self.buyer.user.username,
                "password": "lab-test-password",
                "csrfmiddlewaretoken": api.cookies["csrftoken"].value,
            },
        )
        self.assertRedirects(result, "/")
        data = {"display_name": "Новое имя"}
        self.assertEqual(api.post("/profile/", data).status_code, 403)
        headers = {"HTTP_X_CSRFTOKEN": api.cookies["csrftoken"].value}
        self.assertRedirects(api.post("/profile/", data, **headers), "/profile/")
        self.buyer.refresh_from_db()
        self.assertEqual(self.buyer.display_name, "Новое имя")
        payload = {"amount": 200, "currency": "RUB", "merchant_id": self.merchant.pk}
        self.assertEqual(
            api.post(
                "/api/payments/", payload, format="json", HTTP_IDEMPOTENCY_KEY="csrf"
            ).status_code,
            403,
        )
        self.assertEqual(
            api.post(
                "/api/payments/",
                payload,
                format="json",
                HTTP_IDEMPOTENCY_KEY="csrf",
                **headers,
            ).status_code,
            201,
        )
        self.assertEqual(api.get("/logout/").status_code, 405)
        self.assertRedirects(api.post("/logout/", **headers), "/login/")
        self.assertEqual(api.get("/api/payments/").status_code, 403)

    def test_spa_session_reuses_django_login_and_csrf(self):
        api = APIClient(enforce_csrf_checks=True)
        status = api.get("/api/session/")
        self.assertFalse(status.json()["authenticated"])
        self.assertIn("no-store", status["Cache-Control"])
        login = {"username": self.buyer.user.username, "password": "lab-test-password"}
        target = "/login/?next=/profile/"
        self.assertEqual(api.post(target, login, format="json").status_code, 403)
        first_token = api.cookies["csrftoken"].value
        headers = {"HTTP_X_CSRFTOKEN": first_token}
        invalid = api.post(
            target, {**login, "password": "incorrect"}, format="json", **headers
        )
        self.assertEqual(invalid.status_code, 400)
        self.assertIn("__all__", invalid.json()["errors"])
        result = api.post(target, login, format="json", **headers)
        self.assertEqual(result.json()["redirect"], "/profile/")
        headers = {"HTTP_X_CSRFTOKEN": api.cookies["csrftoken"].value}
        self.assertNotEqual(first_token, headers["HTTP_X_CSRFTOKEN"])
        self.assertEqual(
            api.get("/api/session/").json()["account"]["id"], self.buyer.pk
        )
        profile = {"display_name": "Новое имя Vue"}
        self.assertEqual(
            api.post("/api/profile/", profile, format="json").status_code, 403
        )
        self.assertEqual(
            api.post("/api/profile/", profile, format="json", **headers).json()[
                "display_name"
            ],
            profile["display_name"],
        )
        self.assertEqual(
            api.get("/api/profile/").json()["display_name"], profile["display_name"]
        )
        self.assertEqual(
            api.post("/logout/", {}, format="json", **headers).json()["redirect"],
            "/login/",
        )
        self.assertFalse(api.get("/api/session/").json()["authenticated"])
        headers = {"HTTP_X_CSRFTOKEN": api.cookies["csrftoken"].value}
        result = api.post(
            "/login/?next=//example.invalid/", login, format="json", **headers
        )
        self.assertEqual(result.json()["redirect"], "/")

    @patch.object(
        MerchantThrottle.rate_limiter,
        "check",
        return_value=RateLimitResult(True, 100, 99, 0),
    )
    def test_journals_detail_and_reconciliation_are_scoped(self, _check):
        own = self.order()
        Payment.objects.filter(pk=own.pk).update(state=State.REVIEW)
        foreign, _ = services.create_payment(
            "order-1",
            12500,
            "EUR",
            Scenario.SUCCESS,
            buyer=self.other_buyer,
            merchant=self.other_merchant,
        )
        legacy = Payment.objects.create(
            merchant=self.archive,
            key="legacy",
            amount=100,
            currency="RUB",
            scenario=Scenario.SUCCESS,
        )
        detail = f"/api/payments/{own.pk}/"
        reconcile = detail + "reconcile/"
        api = APIClient()
        for viewer, payment in [
            (self.buyer, own),
            (self.merchant, own),
            (self.other_buyer, foreign),
            (self.other_merchant, foreign),
            (self.archive, legacy),
        ]:
            api.force_login(viewer.user)
            self.assertEqual(
                [row["id"] for row in api.get("/api/payments/").data], [str(payment.pk)]
            )
            self.assertEqual(
                api.get(detail).status_code, 200 if payment == own else 404
            )
            if viewer != self.merchant:
                self.assertEqual(
                    api.post(reconcile).status_code,
                    403 if viewer == self.buyer else 404,
                )
        api.force_login(self.merchant.user)
        self.assertEqual(api.post(reconcile).status_code, 202)

    @patch.object(MerchantThrottle.rate_limiter, "check")
    def test_merchant_list_reports_rate_limit_and_redis_failure(self, check):
        check.side_effect = [
            RateLimitResult(True, 100, 0, 0),
            RateLimitResult(False, 100, 0, 42),
            RedisConnectionError(),
        ]
        self.client.force_login(self.merchant.user)
        url = "/api/payments/"

        self.assertEqual(self.client.get(url).status_code, 200)
        limited = self.client.get(url)
        self.assertEqual(limited.status_code, 429)
        self.assertEqual(limited["Retry-After"], "42")
        self.assertEqual(self.client.get(url).status_code, 503)
        merchant_check = call(
            key=f"rate:merchant:{self.merchant.pk}:payments", limit=100, window=60
        )
        self.assertEqual(check.call_args_list, [merchant_check] * 3)

    @patch.object(MerchantThrottle.rate_limiter, "check")
    def test_merchant_list_throttle_scope(self, check):
        url = "/api/payments/"
        self.assertEqual(self.client.get(url).status_code, 403)
        for profile in (self.buyer, self.archive):
            self.client.force_login(profile.user)
            self.assertEqual(self.client.get(url).status_code, 200)

        self.client.force_login(self.merchant.user)
        self.assertEqual(self.client.options(url).status_code, 200)
        self.assertEqual(self.client.head(url).status_code, 405)
        self.assertEqual(self.client.post(url).status_code, 403)

        admin = self.merchant.user
        admin.is_staff = True
        admin.is_superuser = True
        admin.save(update_fields=["is_staff", "is_superuser"])
        self.client.force_login(admin)
        self.assertEqual(self.client.get(url).status_code, 200)
        check.assert_not_called()

    def test_creation_uses_buyer_session_and_rejects_archive_merchant(self):
        api = APIClient()
        url = "/api/payments/"
        payload = {
            "amount": 500,
            "currency": "USD",
            "merchant_id": self.merchant.pk,
            "buyer_id": self.other_buyer.pk,
        }
        headers = {"format": "json", "HTTP_IDEMPOTENCY_KEY": "one"}
        api.force_login(self.merchant.user)
        self.assertEqual(api.post(url, payload, **headers).status_code, 403)
        api.force_login(self.buyer.user)
        self.assertEqual(
            api.post(
                url, {**payload, "merchant_id": self.archive.pk}, **headers
            ).status_code,
            400,
        )
        first = api.post(url, payload, **headers)
        self.assertEqual(
            (first.status_code, first.data["buyer"]["id"]), (201, self.buyer.pk)
        )
        self.assertEqual(
            api.post(
                url, {**payload, "merchant_id": self.other_merchant.pk}, **headers
            ).status_code,
            201,
        )
        api.force_login(self.other_buyer.user)
        self.assertEqual(api.post(url, payload, **headers).status_code, 201)
        self.assertEqual(Payment.objects.count(), 3)

    def test_statistics_use_only_visible_payments_and_sum_by_currency(self):
        def row(key, currency, amount, state, buyer=self.buyer):
            Payment.objects.create(
                key=key,
                merchant=self.merchant,
                buyer=buyer,
                currency=currency,
                amount=amount,
                state=state,
                scenario=Scenario.SUCCESS,
            )

        row("rub", "RUB", 503, State.SUCCEEDED)
        row("usd", "USD", 700, State.SUCCEEDED)
        row("decline", "USD", 200, State.DECLINED)
        row("pending", "RUB", 900, State.PENDING)
        row("foreign", "RUB", 900, State.SUCCEEDED, buyer=self.other_buyer)
        self.client.force_login(self.buyer.user)
        report = self.client.get("/api/statistics/").json()
        self.assertEqual(report["total"], 4)
        self.assertEqual(
            Decimal(report["success_rate"]).quantize(Decimal("0.1")), Decimal("66.7")
        )
        self.assertEqual(
            {code: Decimal(amount) for code, amount in report["amounts"].items()},
            {"UAH": 0, "USD": Decimal("7"), "EUR": 0, "RUB": Decimal("5.03")},
        )
        self.client.force_login(self.merchant.user)
        self.assertEqual(self.client.get("/api/statistics/").json()["total"], 5)
        self.client.force_login(self.other_merchant.user)
        empty = self.client.get("/api/statistics/").json()
        self.assertIsNone(empty["success_rate"])
        self.assertEqual(empty["total"], 0)

    def test_demo_orders_preserve_v1_scenarios_and_pairs(self):
        from collections import Counter

        buyers = list(range(5))
        merchants = list(range(5, 7))
        rows = list(demo_orders(buyers, merchants))
        self.assertEqual(len({row["key"] for row in rows}), 100)
        self.assertEqual(
            Counter(row["scenario"] for row in rows),
            {
                Scenario.DECLINE: 20,
                Scenario.SUCCESS: 16,
                Scenario.TIMEOUT: 16,
                Scenario.ERROR: 16,
                Scenario.LIMIT: 16,
                Scenario.DUPLICATE: 16,
            },
        )
        self.assertEqual(
            set(Counter((row["buyer"], row["merchant"]) for row in rows).values()), {10}
        )
