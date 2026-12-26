from io import StringIO
from unittest.mock import call, patch

from django.contrib.sessions.models import Session
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import LiveServerTestCase

from payments import balances, services
from payments.flow_codes import Action
from payments.gateway import Result
from payments.management import generator
from payments.management.commands import generate_payments
from payments.models import AccountBalance, FlowEvent, Payment, Profile, Role, State
from payments.provider_codes import Outcome
from payments.statuses import JobKind
from payments.tests.test_flow import account, amounts, current


class PaymentGeneratorTests(LiveServerTestCase):
    def setUp(self):
        self.enterContext(self.settings(LAB_SERVER_URL=self.live_server_url))
        self.buyer = account("buyer", Role.BUYER)
        self.merchant = account("merchant", Role.MERCHANT)
        balances.fund(self.buyer, "RUB", 25000)
        balances.fund(self.buyer, "USD", 25000)
        self.output = StringIO()
        self.timer = self.enterContext(patch.object(generate_payments, "time"))
        self.enterContext(patch.object(generator, "time", self.timer))
        self.timer.monotonic.return_value = 100
        self.timer.sleep.side_effect = [None, None]
        self.rng = self.enterContext(patch.object(generate_payments, "random"))
        self.interval = self.enterContext(patch.object(generator, "random"))
        self.interval.uniform.return_value = 2.5
        self.rng.randint.side_effect = lambda low, high: high

    def generate(self, count):
        call_command("generate_payments", count=count, stdout=self.output)

    def test_uses_only_available_funds_and_settles_once(self):
        services.create_payment(
            "order-1", 12500, "RUB", "success", buyer=self.buyer, merchant=self.merchant
        )
        AccountBalance.objects.filter(currency="USD").update(available=0)
        self.generate(1)
        self.rng.randint.assert_called_once_with(1, 12500)
        payment = Payment.objects.get(key__startswith="lab-payment:")
        self.assertFalse(Session.objects.exists())
        event = FlowEvent.objects.get(payment=payment, action=Action.REQUEST)
        self.assertEqual(event.data["route"], "/api/payments/")
        self.assertTrue(event.data["request_id"])
        self.assertEqual(payment.amount, 12500)
        self.assertEqual(payment.currency, "RUB")
        self.assertEqual(payment.merchant, self.merchant)
        self.assertEqual(amounts(self.buyer), (0, 25000))
        self.assertIn(str(payment.pk), self.output.getvalue())
        self.timer.sleep.assert_not_called()
        charge = current(payment, JobKind.CHARGE)
        with patch(
            "payments.gateway.contact", return_value=Result(Outcome.SUCCEEDED, "OK")
        ):
            services.execute(charge.pk)
            services.execute(charge.pk)
        payment.refresh_from_db()
        self.assertEqual(payment.state, State.SUCCEEDED)
        self.assertEqual(amounts(self.merchant), (12500, 0))
        self.assertEqual(amounts(self.buyer), (0, 12500))

    def test_interval_unique_keys_and_disabled_accounts(self):
        for profile in (self.buyer, self.merchant):
            profile.user.is_active = False
            profile.user.save(update_fields=["is_active"])
        buyer = account("another-buyer", Role.BUYER)
        merchant = account("another-merchant", Role.MERCHANT)
        balances.fund(merchant, "USD", 1000)
        balances.fund(buyer, "EUR", 3)
        self.rng.randint.side_effect = lambda low, high: low
        self.timer.monotonic.side_effect = [100, 100.25, 102.5, 103, 105]
        self.generate(3)
        self.assertEqual(self.timer.sleep.call_args_list, [call(2.25), call(2)])
        self.interval.uniform.assert_called_with(2, 3)
        rows = Payment.objects.filter(buyer=buyer, merchant=merchant, currency="EUR")
        self.assertEqual(rows.values("key").distinct().count(), 3)
        self.assertEqual(amounts(buyer, "EUR"), (0, 3))

    def test_waits_for_funding_and_bootstraps_missing_merchants(self):
        self.merchant.user.is_active = False
        self.merchant.user.save(update_fields=["is_active"])
        AccountBalance.objects.all().delete()

        def fund_after_wait(delay):
            self.assertEqual(delay, 2.5)
            self.assertFalse(Payment.objects.exists())
            balances.fund(self.buyer, "UAH", 1)

        self.timer.sleep.side_effect = fund_after_wait
        self.generate(1)
        self.timer.sleep.assert_called_once_with(2.5)
        self.assertEqual(generate_payments.merchants().count(), 2)
        self.assertEqual(Payment.objects.get().amount, 1)
        self.assertEqual(amounts(self.buyer, "UAH"), (0, 1))

    def test_reselects_after_insufficient_funds_without_counting_the_conflict(self):
        AccountBalance.objects.filter(currency="USD").update(available=0)

        def spend_before_post(low, high):
            AccountBalance.objects.filter(currency="RUB").update(available=1)
            return high

        self.rng.randint.side_effect = spend_before_post
        self.generate(1)
        self.timer.sleep.assert_called_once_with(2.5)
        self.assertEqual(Payment.objects.get().amount, 1)

    def test_nonpositive_count_rejected_before_creating_accounts(self):
        with self.assertRaises(CommandError):
            self.generate(0)
        self.assertFalse(Payment.objects.exists())
        self.assertFalse(
            Profile.objects.filter(user__username__startswith="demo-merchant-").exists()
        )
