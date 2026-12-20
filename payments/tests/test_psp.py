import tempfile
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest import TestCase
from unittest.mock import patch

from mock_psp import server
from payments.provider_codes import LedgerState


class ProviderLedger(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        ledger = patch.object(
            server, "LEDGER", str(Path(directory.name) / "ledger.sqlite3")
        )
        ledger.start()
        self.addCleanup(ledger.stop)
        server.initialize()
        self.payment_id = str(uuid.uuid4())
        self.details = {"amount": 12500, "currency": "RUB", "scenario": "timeout"}

    def test_lost_response_replay_and_conflict(self):
        code, first, slow = server.charge(self.payment_id, self.details)
        self.assertEqual((code, first["debits"], slow), (200, 1, True))
        server.initialize()
        code, second, slow = server.charge(self.payment_id, self.details)
        self.assertEqual(
            (code, second["posts"], second["debits"], slow), (200, 2, 1, False)
        )
        code, _, _ = server.charge(self.payment_id, {**self.details, "currency": "EUR"})
        self.assertEqual(code, 409)
        self.assertEqual(server.lookup(self.payment_id)[1]["currency"], "RUB")

    @patch("mock_psp.server.requests.post")
    def test_early_webhooks_share_event_and_charge(self, post):
        post.return_value.status_code = 200
        details = {**self.details, "scenario": "early_webhook"}
        _, first, slow = server.charge(self.payment_id, details)
        self.assertEqual((first["debits"], slow), (1, True))
        self.assertTrue(server.send_next())
        server.send_next()
        _, replay, slow = server.charge(self.payment_id, details)
        server.send_next()
        self.assertEqual((replay["debits"], slow), (1, False))
        self.assertEqual(post.call_count, 2)
        first, second = post.call_args_list
        self.assertEqual(first.kwargs["data"], second.kwargs["data"])

    def test_simultaneous_duplicate_charge(self):
        barrier = Barrier(2)

        def debit():
            barrier.wait(timeout=5)
            return server.charge(self.payment_id, self.details)[1]

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _: debit(), range(2)))
        self.assertTrue(all(row["state"] == LedgerState.SUCCEEDED for row in outcomes))
        record = server.lookup(self.payment_id)[1]
        self.assertEqual((record["posts"], record["debits"]), (2, 1))
