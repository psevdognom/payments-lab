import json
from unittest.mock import Mock, patch

import requests
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from rest_framework.test import APIClient

from payments import flow
from payments.management.commands.relay import PublishFailed, publish_one
from payments.models import AccountBalance, FlowEvent, Job, Payment, Role
from payments.tasks import consume
from payments.tests.test_flow import PaymentFixtures, account, current


class FlowReportTests(PaymentFixtures):
    def setUp(self):
        self.api = APIClient()
        self.api.force_login(self.buyer.user)
        self.payload = dict(
            merchant_id=self.merchant.pk, amount=100, currency="RUB", scenario="timeout"
        )
        psp = patch("payments.flow_report.requests.get")
        self.psp = psp.start()
        self.addCleanup(psp.stop)
        self.psp.return_value.json.return_value = {"events": [], "callbacks": []}

    def submit(self, **changes):
        with self.captureOnCommitCallbacks(execute=True):
            return self.api.post(
                "/api/payments/",
                self.payload | changes,
                format="json",
                HTTP_IDEMPOTENCY_KEY="sensitive-key",
            )

    def test_cursor_replay_conflict_redaction_and_permissions(self):
        first = self.submit()
        url = "/api/payments/" + first.data["id"] + "/flow/"
        response = self.api.get(url)
        self.assertContains(response, "reserved")
        self.assertNotContains(response, "sensitive-key")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertTrue(response.data["live"])
        self.assertFalse(response.data["partial"])
        self.assertEqual(
            {row["kind"] for row in response.data["pending"]}, {"charge", "audit"}
        )
        self.assertEqual(self.submit().status_code, 200)
        conflict = self.submit(amount=101)
        self.assertEqual(conflict.data["operation_id"], first.data["id"])
        next_page = self.api.get(url, {"cursor": response.data["cursor"]}).data
        self.assertEqual(
            [event["action"] for event in next_page["events"]],
            ["request", "replayed", "response", "request", "conflict", "response"],
        )
        self.assertEqual(
            AccountBalance.objects.get(profile=self.buyer, currency="RUB").reserved, 100
        )
        self.assertEqual(self.api.get(url, {"cursor": "bad"}).status_code, 400)
        self.api.force_login(self.merchant.user)
        self.assertEqual(self.api.get(url).status_code, 200)
        self.api.force_login(account("unrelated", Role.BUYER).user)
        self.psp.reset_mock()
        self.assertEqual(self.api.get(url).status_code, 404)
        self.api.logout()
        self.assertEqual(self.api.get(url).status_code, 403)
        self.psp.assert_not_called()

    def test_timeout_audit_and_remote_cursor(self):
        first = self.submit()
        payment = Payment.objects.get(pk=first.data["id"])
        url = f"/api/payments/{payment.pk}/flow/"
        with self.captureOnCommitCallbacks(execute=True), patch(
            "payments.gateway.requests.post", side_effect=requests.Timeout()
        ):
            consume.run(current(payment, "charge").pk)
        self.psp.return_value.json.return_value = {
            "events": [
                dict(
                    id=9,
                    created=timezone.now().isoformat(),
                    action="ledger_write",
                    outcome="ok",
                    data=dict(debits=1, state="succeeded", token="private"),
                )
            ],
            "callbacks": [],
        }
        data = self.api.get(url).data
        self.assertEqual(data["operation"]["state"], "unknown")
        self.assertIn("check", [row["kind"] for row in data["pending"]])
        self.assertIn("timeout", [row["data"].get("result") for row in data["events"]])
        self.assertNotIn("private", json.dumps(data["events"], default=str))
        self.assertEqual(data["events"][-1]["data"]["debits"], 1)
        with self.captureOnCommitCallbacks(execute=True), patch(
            "payments.tasks.audit_client"
        ):
            consume.run(payment.job_set.filter(kind="audit").first().pk)
        self.psp.side_effect = requests.Timeout()
        page = self.api.get(url, {"cursor": data["cursor"]}).data
        self.assertFalse(page["sources"]["psp"])
        self.assertIn("exported", [row["action"] for row in page["events"]])
        self.assertTrue(page["cursor"].endswith(".9"))

    def test_publication_confirmation_and_delivery_are_separate(self):
        payment = self.order()
        publish = Mock(side_effect=["msg-1", "msg-2"])
        with self.captureOnCommitCallbacks(execute=True):
            publish_one(publish)
            publish_one(publish)
        for call, message_id in zip(publish.call_args_list, ["msg-1", "msg-2"]):
            queue = call.kwargs["queue_name"]
            job_id = call.kwargs["job_id"]
            Job.objects.filter(pk=job_id).update(done=True)
            with self.captureOnCommitCallbacks(execute=True):
                consume.apply(args=[job_id], task_id=message_id, throw=True)
            events = payment.flow_events.filter(data__message_id=message_id).order_by(
                "created"
            )
            worker = "audit" if queue == "audit" else "worker"
            self.assertEqual(
                list(events.values_list("action", "source", "target"))[:5],
                [
                    ("publishing", "relay", "rabbit"),
                    ("published", "rabbit", "relay"),
                    ("job_updated", "relay", "postgres"),
                    ("received", "rabbit", worker),
                    ("job_read", worker, "postgres"),
                ],
            )
            self.assertTrue(all(e.data["queue"] == queue for e in events))

    def test_repeated_callbacks_keep_each_request_and_response(self):
        payment = self.order()
        self.psp.return_value.json.return_value = {
            "events": [
                dict(
                    id=i,
                    created=timezone.now().isoformat(),
                    action=action,
                    outcome="ok",
                    data={"event_id": "same"},
                )
                for i, action in enumerate(["callback_send", "callback_done"] * 2, 1)
            ],
            "callbacks": [],
        }
        data = self.api.get(f"/api/payments/{payment.pk}/flow/").data
        self.assertEqual(
            [
                (e["source"], e["target"])
                for e in data["events"]
                if e["id"].startswith("psp-")
            ],
            [("psp", "web"), ("web", "psp")] * 2,
        )

    def test_rollback_and_broker_failure(self):
        with self.captureOnCommitCallbacks(execute=True):
            payment = self.order()
            with transaction.atomic():
                flow.record(payment, "web", "postgres", "rolled_back")
                transaction.set_rollback(True)
            with self.assertRaises(PublishFailed):
                publish_one(Mock(side_effect=PublishFailed()))
        self.assertFalse(payment.flow_events.filter(action="rolled_back").exists())
        self.assertTrue(payment.flow_events.filter(action="publish_failed").exists())
        self.assertTrue(payment.flow_events.filter(action="publishing").exists())
        self.assertFalse(payment.flow_events.filter(action="published").exists())

    def test_trace_failure_does_not_rollback_reservation(self):
        with patch.object(
            FlowEvent.objects, "create", side_effect=RuntimeError("trace unavailable")
        ) as write:
            self.assertEqual(self.submit().status_code, 201)
        write.assert_called()
        self.assertEqual(Job.objects.filter(kind="charge").count(), 1)
        self.assertEqual(
            AccountBalance.objects.get(profile=self.buyer, currency="RUB").reserved, 100
        )

    def test_topup_scoping_and_broker_wait(self):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.api.post(
                "/api/topups/",
                dict(amount=500, currency="USD", broker_fault="submit"),
                format="json",
                HTTP_IDEMPOTENCY_KEY="sensitive-key",
            )
            publish_one(lambda **kwargs: self.fail("unexpected publish"))
        url = "/api/topups/" + response.data["id"] + "/flow/"
        result = self.api.get(url)
        self.assertEqual(result.data["pending"][0]["stage"], "broker_wait")
        self.assertNotContains(result, "sensitive-key")
        other = account("other", Role.BUYER)
        self.api.force_login(other.user)
        self.assertEqual(self.api.get(url).status_code, 404)
        self.api.force_login(self.merchant.user)
        self.assertEqual(self.api.get(url).status_code, 403)
        self.api.force_login(
            get_user_model().objects.create_superuser("root", password="lab-test")
        )
        self.assertEqual(self.api.get(url).status_code, 400)
        self.assertEqual(self.api.get(url, {"buyer_id": other.pk}).status_code, 404)
        self.assertEqual(
            self.api.get(url, {"buyer_id": self.buyer.pk}).status_code, 200
        )

    def test_old_history_is_labeled(self):
        payment = Payment.objects.create(
            buyer=self.buyer,
            merchant=self.merchant,
            key="before-tracing",
            amount=500,
            currency="RUB",
            scenario="success",
            state="succeeded",
        )
        payment.entries.create(state=payment.state, reason="PSP HTTP 200")
        result = self.api.get(f"/api/payments/{payment.pk}/flow/").data
        self.assertTrue(result["partial"])
        self.assertEqual(result["events"][0]["action"], "history")
