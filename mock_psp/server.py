"""Локальный HTTP-провайдер с собственным реестром операций."""
import hashlib
import hmac
import json
import logging
import os
import sqlite3
import threading
import time
import uuid
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests

LEDGER = os.getenv("LEDGER_PATH", "ledger.sqlite3")
SECRET = os.getenv("WEBHOOK_SECRET", "change-this-local-lab-secret")
CALLBACK = os.getenv("CALLBACK_URL", "http://localhost:8000/api/webhooks/psp/")
log = logging.getLogger("mock_psp")


def connect():
    connection = sqlite3.connect(LEDGER, timeout=5)
    connection.row_factory = sqlite3.Row
    return connection


def initialize():
    with closing(connect()) as connection:
        connection.executescript("""
            CREATE TABLE IF NOT EXISTS charges (
                payment_id TEXT PRIMARY KEY, amount INTEGER, currency TEXT, scenario TEXT,
                state TEXT DEFAULT 'absent', posts INTEGER DEFAULT 0, debits INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS callbacks (
                event_id TEXT PRIMARY KEY, payment_id TEXT, remaining INTEGER, due REAL, failures INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS topups (
                topup_id TEXT PRIMARY KEY, amount INTEGER NOT NULL, currency TEXT NOT NULL,
                scenario TEXT NOT NULL, state TEXT NOT NULL, posts INTEGER NOT NULL DEFAULT 1
            );
        """)


def charge(payment_id, data):
    with closing(connect()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        details = (data["amount"], data["currency"], data["scenario"])
        connection.execute("INSERT OR IGNORE INTO charges(payment_id,amount,currency,scenario) VALUES (?,?,?,?)",
                           (payment_id, *details))
        row = connection.execute("SELECT * FROM charges WHERE payment_id=?", (payment_id,)).fetchone()
        if details != (row["amount"], row["currency"], row["scenario"]):
            return 409, {"error": "idempotency conflict"}, False
        connection.execute("UPDATE charges SET posts=posts+1 WHERE payment_id=?", (payment_id,))
        if row["state"] == "absent":
            if row["posts"] == 0 and row["scenario"] in ("rate_limit", "5xx"):
                code = 429 if row["scenario"] == "rate_limit" else 503
                return code, {"error": row["scenario"]}, False
            state = "declined" if row["scenario"] == "decline" else "succeeded"
            connection.execute("UPDATE charges SET state=?, debits=? WHERE payment_id=?",
                               (state, int(state == "succeeded"), payment_id))
            if row["scenario"] == "duplicate":
                connection.execute("INSERT INTO callbacks(event_id,payment_id,remaining,due) VALUES (?,?,2,?)",
                                   (str(uuid.uuid4()), payment_id, time.time()))
        result = dict(connection.execute("SELECT * FROM charges WHERE payment_id=?", (payment_id,)).fetchone())
        return 402 if result["state"] == "declined" else 200, result, row["posts"] == 0 and row["scenario"] == "timeout"


def lookup(payment_id):
    with closing(connect()) as connection:
        row = connection.execute("SELECT * FROM charges WHERE payment_id=? AND state!='absent'", (payment_id,)).fetchone()
        return (200, dict(row)) if row else (404, {"error": "absent"})


def submit_topup(topup_id, data):
    details = (data["amount"], data["currency"], data["scenario"])
    state = "declined" if data["scenario"] == "decline" else "succeeded"
    with closing(connect()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute("SELECT * FROM topups WHERE topup_id=?", (topup_id,)).fetchone()
        if row is None:
            connection.execute("INSERT INTO topups(topup_id,amount,currency,scenario,state) VALUES (?,?,?,?,?)",
                               (topup_id, *details, state))
        else:
            if details != (row["amount"], row["currency"], row["scenario"]):
                return 409, {"error": "idempotency conflict"}, False
            connection.execute("UPDATE topups SET posts=posts+1 WHERE topup_id=?", (topup_id,))
        result = dict(connection.execute("SELECT * FROM topups WHERE topup_id=?", (topup_id,)).fetchone())
        return 402 if state == "declined" else 200, result, row is None and data["scenario"] == "timeout"


def lookup_topup(topup_id):
    with closing(connect()) as connection:
        row = connection.execute("SELECT * FROM topups WHERE topup_id=?", (topup_id,)).fetchone()
        return (200, dict(row)) if row else (404, {"error": "absent"})


def send_next():
    with closing(connect()) as connection, connection:
        event = connection.execute("SELECT * FROM callbacks WHERE remaining>0 AND due<=? ORDER BY due LIMIT 1",
                                   (time.time(),)).fetchone()
        if not event:
            return
        _, payment = lookup(event["payment_id"])
        payload = {field: payment[field] for field in ("payment_id", "amount", "currency", "state")}
        payload["event_id"] = event["event_id"]
        body = json.dumps(payload, separators=(",", ":")).encode()
        stamp = str(int(time.time()))
        signature = hmac.new(SECRET.encode(), stamp.encode() + b"." + body, hashlib.sha256).hexdigest()
        try:
            response = requests.post(CALLBACK, data=body, timeout=2, headers={
                "Content-Type": "application/json", "X-Timestamp": stamp, "X-Signature": signature,
            })
            response.raise_for_status()
        except requests.RequestException as error:
            log.warning("webhook=%s delivery=%s", event["event_id"], type(error).__name__)
            delay = min(60, 2 ** min(6, event["failures"]))
            connection.execute("UPDATE callbacks SET due=?,failures=failures+1 WHERE event_id=?",
                               (time.time() + delay, event["event_id"]))
        else:
            connection.execute("UPDATE callbacks SET remaining=remaining-1,due=? WHERE event_id=?",
                               (time.time() + 1, event["event_id"]))


def deliver():
    while True:
        try:
            send_next()
        except sqlite3.Error:
            log.exception("Ошибка реестра webhook")
        time.sleep(0.4)


class Handler(BaseHTTPRequestHandler):
    def identifier(self, prefix):
        if not self.path.startswith(prefix):
            raise ValueError
        return str(uuid.UUID(self.path[len(prefix):]))

    def operation_data(self, scenarios):
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= 2048:
            raise ValueError
        data = json.loads(self.rfile.read(size))
        if (type(data["amount"]) is not int or not 1 <= data["amount"] <= 10**12
                or data["currency"] not in ("RUB", "USD", "EUR") or data["scenario"] not in scenarios):
            raise ValueError
        return data

    def reply(self, code, payload):
        body = json.dumps(payload).encode()
        try:
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            if code == 429:
                self.send_header("Retry-After", "4")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        try:
            if self.path.startswith("/topups/"):
                self.reply(*lookup_topup(self.identifier("/topups/")))
            else:
                self.reply(*lookup(self.identifier("/charges/")))
        except ValueError:
            self.reply(404, {"error": "unknown resource"})

    def do_POST(self):
        if self.path.startswith("/topups/"):
            self.post_topup()
            return
        try:
            payment_id = self.identifier("/charges/")
            data = self.operation_data(("success", "decline", "5xx", "timeout", "rate_limit", "duplicate"))
            code, payload, slow = charge(payment_id, data)
        except (KeyError, ValueError, TypeError):
            self.reply(400, {"error": "invalid charge"})
            return
        if slow:
            time.sleep(3)
        self.reply(code, payload)

    def post_topup(self):
        try:
            topup_id = self.identifier("/topups/")
            if self.headers.get("Idempotency-Key") != topup_id:
                raise ValueError
            data = self.operation_data(("success", "decline", "timeout"))
            code, payload, slow = submit_topup(topup_id, data)
        except (KeyError, ValueError, TypeError):
            self.reply(400, {"error": "invalid topup"})
            return
        if slow:
            time.sleep(3)
        self.reply(code, payload)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    initialize()
    threading.Thread(target=deliver, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", 9000), Handler).serve_forever()
