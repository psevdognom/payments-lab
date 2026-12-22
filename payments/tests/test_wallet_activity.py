import uuid
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from pymongo.errors import ServerSelectionTimeoutError
from rest_framework.test import APIClient

from payments import topups
from payments.management.commands.relay import publish_one
from payments.models import CryptoInvoice, Job, Role, Scenario, WalletActivity
from payments.tasks import consume

from .test_flow import PaymentFixtures, account, amounts


class WalletActivityTests(PaymentFixtures):
    def setUp(self):
        self.topup, _ = topups.create_topup(
            "wallet-activity",
            100,
            "USD",
            Scenario.SUCCESS,
            buyer=self.buyer,
            provider="crypto",
            crypto_asset="USDT",
            crypto_network="ethereum",
        )
        self.invoice = self.topup.crypto_invoice
        CryptoInvoice.objects.filter(pk=self.invoice.pk).update(
            expires_at=1_800_000_000
        )
        self.api = APIClient()
        self.api.force_login(self.buyer.user)
        self.activity_url = f"/api/topups/{self.topup.pk}/wallet-activity/"
        self.transfer_url = f"/api/topups/{self.topup.pk}/simulate-transfer/"
        self.dialog_id = uuid.uuid4()

    def post_activity(self, kind="opened", query=""):
        return self.api.post(
            self.activity_url + query,
            {"kind": kind, "dialog_id": str(self.dialog_id)},
            format="json",
        )

    def test_wallet_trace_keeps_replayed_and_invalid_requests(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.post_activity()
            self.post_activity()
            self.post_activity("transfer")
        events = self.topup.flow_events.order_by("pk")
        self.assertEqual(
            list(events.values_list("action", flat=True)),
            [
                "request",
                "wallet",
                "scheduled",
                "response",
                "request",
                "response",
                "request",
                "response",
            ],
        )
        self.assertEqual(
            list(
                events.filter(action="response").values_list(
                    "data__status_code", flat=True
                )
            ),
            [202, 202, 400],
        )

    def test_open_and_close_are_idempotent_and_leave_processing_job_intact(self):
        for kind in ("opened", "closed", "opened", "closed"):
            self.assertEqual(self.post_activity(kind).status_code, 202)
        self.assertEqual(self.post_activity("transfer").status_code, 400)
        self.assertEqual(
            list(
                WalletActivity.objects.order_by("pk").values_list(
                    "kind", "dialog_id", "actor_id"
                )
            ),
            [
                ("opened", self.dialog_id, self.buyer.user_id),
                ("closed", self.dialog_id, self.buyer.user_id),
            ],
        )
        self.assertEqual(
            Job.objects.filter(wallet_activity__isnull=False, kind="audit").count(), 2
        )
        self.assertEqual(self.topup.job.kind, "submit")

    def test_wallet_activity_checks_access_and_uses_selected_buyer_for_admin(self):
        self.api.logout()
        self.assertEqual(self.post_activity().status_code, 403)
        self.api.force_login(self.merchant.user)
        self.assertEqual(self.post_activity().status_code, 403)
        csrf_client = APIClient(enforce_csrf_checks=True)
        csrf_client.force_login(self.buyer.user)
        self.assertEqual(
            csrf_client.post(self.activity_url, {}, format="json").status_code, 403
        )
        other_buyer = account("other-wallet-buyer", Role.BUYER)
        self.api.force_login(other_buyer.user)
        self.assertEqual(self.post_activity().status_code, 404)
        other, _ = topups.create_topup(
            "other", 100, "USD", Scenario.SUCCESS, buyer=self.buyer
        )
        self.api.force_login(self.buyer.user)
        self.assertEqual(
            self.api.post(f"/api/topups/{other.pk}/wallet-activity/").status_code, 409
        )
        self.assertFalse(WalletActivity.objects.exists())

        admin = get_user_model().objects.create_superuser(
            "wallet-admin", password="lab-test-password"
        )
        self.api.force_login(admin)
        self.assertEqual(self.post_activity().status_code, 400)
        self.assertEqual(
            self.post_activity(query=f"?buyer_id={self.buyer.pk}").status_code, 202
        )
        event = WalletActivity.objects.get()
        self.assertEqual(
            (event.actor_id, event.topup.buyer_id), (admin.pk, self.buyer.pk)
        )
        self.api.force_login(self.buyer.user)
        self.assertEqual(self.post_activity().status_code, 202)
        self.assertEqual(WalletActivity.objects.count(), 2)

    def test_transfer_amount_errors_keep_the_field_and_asset_precision(self):
        payload = {
            "asset": "USDT",
            "network": "ethereum",
            "destination": self.invoice.destination,
        }
        with patch("payments.views.crypto_gateway.send_transfer") as transfer:
            for amount, message in (
                (1, "Введите сумму десятичной строкой"),
                ("one", "Введите сумму десятичной строкой"),
                ("0.0000001", "Максимум 6 знаков после точки"),
                ("0", "Сумма должна быть больше нуля"),
            ):
                with self.subTest(amount=amount):
                    response = self.api.post(
                        self.transfer_url, {**payload, "amount": amount}, format="json"
                    )
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(response.json(), {"amount": [message]})
            transfer.assert_not_called()

    def test_transfer_failure_includes_provider_name_and_stable_code(self):
        payload = {
            "asset": "USDT",
            "network": "ethereum",
            "destination": self.invoice.destination,
            "amount": "1",
        }
        with patch(
            "payments.views.crypto_gateway.send_transfer",
            return_value=(409, "invoice_missing"),
        ):
            response = self.api.post(self.transfer_url, payload, format="json")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            response.json(),
            {"code": "invoice_missing", "detail": "USDT · счёт не найден"},
        )

    def test_transfer_results_are_recorded_without_changing_responses(self):
        balance = amounts(self.buyer, "USD")
        test_transfer_id = "lab-tx-" + uuid.uuid4().hex
        payload = {
            "asset": "USDT",
            "network": "ethereum",
            "destination": self.invoice.destination,
            "amount": "1",
        }
        with patch("payments.views.crypto_gateway.send_transfer") as transfer:
            self.assertEqual(
                self.api.post(self.transfer_url, {}, format="json").status_code, 400
            )
            transfer.assert_not_called()
            for status, result in (
                (409, "transfer_mismatch"),
                (503, "unavailable"),
                (201, test_transfer_id),
                (200, test_transfer_id),
            ):
                transfer.return_value = status, result
                response = self.api.post(self.transfer_url, payload, format="json")
                self.assertEqual(response.status_code, status)
                self.assertEqual(
                    response.data.get("transfer_id" if status < 300 else "code"), result
                )
        self.assertEqual(
            list(
                WalletActivity.objects.order_by("pk").values_list(
                    "kind", "http_status", "outcome", "transfer_id"
                )
            ),
            [
                ("transfer", 400, "invalid_request", ""),
                ("transfer", 409, "transfer_mismatch", ""),
                ("transfer", 503, "unavailable", ""),
                ("transfer", 201, "accepted", test_transfer_id),
                ("transfer", 200, "replayed", test_transfer_id),
            ],
        )
        self.assertEqual(amounts(self.buyer, "USD"), balance)

    def test_audit_relay_retries_mongo_export_with_the_same_document_id(self):
        self.assertEqual(self.post_activity().status_code, 202)
        event = WalletActivity.objects.get()
        job = Job.objects.get(wallet_activity=event)
        self.topup.job.delete()
        publish = Mock()
        self.assertTrue(publish_one(publish))
        publish.assert_called_once_with(
            job_id=job.pk,
            job_kind="audit",
            queue_name="audit",
            topup_id=str(self.topup.pk),
            wallet_activity_id=event.pk,
        )
        with patch("payments.tasks.audit_client") as client:
            sink = client.return_value.payments.wallet_activity.update_one
            sink.side_effect = ServerSelectionTimeoutError
            with self.assertRaises(ServerSelectionTimeoutError):
                consume.run(job.pk)
            job.refresh_from_db()
            self.assertFalse(job.done)
            sink.side_effect = None
            consume.run(job.pk)
            consume.run(job.pk)
            self.assertEqual(sink.call_count, 2)
            self.assertEqual(sink.call_args_list[0], sink.call_args_list[1])
            sink.assert_called_with(
                {"_id": event.pk},
                {
                    "$setOnInsert": {
                        "kind": "opened",
                        "dialog_id": str(self.dialog_id),
                        "topup_id": str(self.topup.pk),
                        "buyer_id": self.buyer.pk,
                        "actor_id": self.buyer.user_id,
                        "created": event.created,
                    }
                },
                upsert=True,
            )
        job.refresh_from_db()
        self.assertTrue(job.done)
