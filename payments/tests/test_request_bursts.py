from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.db import connections
from django.test import TransactionTestCase, override_settings
from rest_framework.test import APIClient

from infrastructure.redis import redis_client
from payments import balances
from payments.models import Job, Payment, Role, TopUp
from payments.throttles import MerchantThrottle

from .test_flow import account, amounts


class RequestBursts(TransactionTestCase):
    def burst(self, user, count, request):
        workers = min(count, 8)
        start = Barrier(workers)

        def run(index):
            client = APIClient()
            client.force_authenticate(user)
            try:
                if index < workers:
                    start.wait(timeout=10)
                return request(client)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=workers) as pool:
            return list(pool.map(run, range(count)))

    def test_duplicate_and_burst_create_one_topup_per_key(self):
        buyer = account("buyer", Role.BUYER)
        for count in (2, 32):
            with self.subTest(count=count):
                key = str(uuid4())
                responses = self.burst(
                    buyer.user,
                    count,
                    lambda client: client.post(
                        "/api/topups/",
                        {"amount": 100, "currency": "RUB"},
                        format="json",
                        HTTP_IDEMPOTENCY_KEY=key,
                    ),
                )
                self.assertCountEqual(
                    [r.status_code for r in responses], [201] + [200] * (count - 1)
                )
                order = TopUp.objects.get(buyer=buyer, key=key)
                self.assertEqual({r.data["id"] for r in responses}, {str(order.pk)})
                self.assertEqual(Job.objects.filter(topup=order).count(), 1)

    def test_double_payment_with_warm_redis_panel(self):
        buyer = account("buyer", Role.BUYER)
        merchant = account("merchant", Role.MERCHANT)
        balances.fund(buyer, "RUB", 200)
        client = APIClient()
        client.force_authenticate(buyer.user)
        cache = {**settings.CACHES["default"], "KEY_PREFIX": f"test:{uuid4()}"}
        with override_settings(CACHES={"default": cache}):
            first = client.get("/api/panel/")
            self.assertEqual(first.data["cache"]["result"], "miss")
            responses = self.burst(
                buyer.user,
                2,
                lambda api: api.post(
                    "/api/payments/",
                    {
                        "merchant_id": merchant.pk,
                        "amount": 100,
                        "currency": "RUB",
                        "scenario": "success",
                    },
                    format="json",
                    HTTP_IDEMPOTENCY_KEY="double",
                ),
            )
            self.assertEqual(client.get("/api/panel/").data["cache"]["result"], "hit")
        self.assertCountEqual([r.status_code for r in responses], [201, 200])
        self.assertEqual(
            {r.data["id"] for r in responses}, {str(Payment.objects.get().pk)}
        )
        self.assertEqual(amounts(buyer), (100, 100))

    def test_redis_limits_concurrent_merchant_reads(self):
        merchant = account("merchant", Role.MERCHANT)
        prefix = f"test:{uuid4()}:"
        counter = f"{prefix}rate:merchant:{merchant.pk}:payments"
        self.addCleanup(redis_client.delete, counter)
        limiter = MerchantThrottle.rate_limiter
        check = limiter.check

        # Keep the real Lua script and isolate the counter from live accounts.
        def isolated_check(key, **kwargs):
            return check(prefix + key, **kwargs)

        with patch.object(limiter, "check", isolated_check):
            responses = self.burst(
                merchant.user, 120, lambda client: client.get("/api/payments/")
            )
        self.assertCountEqual(
            [r.status_code for r in responses], [200] * 100 + [429] * 20
        )
        self.assertEqual(int(redis_client.get(counter)), 120)
        for response in responses:
            if response.status_code == 429:
                self.assertTrue(1 <= int(response["Retry-After"]) <= 66)
