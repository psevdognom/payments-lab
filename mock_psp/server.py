"""Локальный HTTP-провайдер с собственным реестром операций."""

import hashlib
import hmac
import json
import logging
import os
import re
import sqlite3
import threading
import time
import uuid
from contextlib import closing
from decimal import Decimal
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

import requests
import sentry_sdk

from infrastructure.messages import Events
from infrastructure.observability import (
    configure_logging,
    init_sentry,
    log_event,
    service_name,
)
from payments import crypto
from payments.errors import ErrorCode, MockErrors
from payments.flow_codes import Action, FlowOutcome, Operation
from payments.provider_codes import (
    DEFAULT_TOPUP_PROVIDER,
    MERCHANT_PROVIDER_LABELS,
    PAYPAL_TOKEN,
    SKRILL_QUERY,
    SKRILL_CHECKOUT,
    TOPUP_PROVIDER_LABELS,
    WISE_QUOTES,
    LedgerState,
    Provider,
    ProviderAction,
)
from payments.statuses import CURRENCIES, DOUBLE_DELIVERY, TOPUP_SCENARIOS, Scenario

from . import crypto_invoices, flow, incoming, providers

LEDGER = os.getenv("LEDGER_PATH", "ledger.sqlite3")
MERCHANT_API_SECRET = os.getenv(
    "MERCHANT_API_SECRET", "change-this-local-merchant-secret"
)
SECRET = os.getenv("WEBHOOK_SECRET", "change-this-local-lab-secret")
CALLBACK = os.getenv("CALLBACK_URL", "http://localhost:8000/api/webhooks/psp/")
log = logging.getLogger("mock_psp")


def connect():
    connection = sqlite3.connect(LEDGER, timeout=5)
    connection.row_factory = sqlite3.Row
    return connection


def initialize():
    with closing(connect()) as connection, connection:
        connection.executescript(f"""
            CREATE TABLE IF NOT EXISTS charges (
                payment_id TEXT PRIMARY KEY, amount INTEGER, currency TEXT, scenario TEXT,
                state TEXT DEFAULT '{LedgerState.ABSENT}', posts INTEGER DEFAULT 0, debits INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS callbacks (
                event_id TEXT PRIMARY KEY, payment_id TEXT, remaining INTEGER, due REAL, failures INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS topups (
                topup_id TEXT PRIMARY KEY, amount INTEGER NOT NULL, currency TEXT NOT NULL,
                scenario TEXT NOT NULL, state TEXT NOT NULL, posts INTEGER NOT NULL DEFAULT 1,
                provider TEXT NOT NULL DEFAULT '{DEFAULT_TOPUP_PROVIDER}'
            );
        """)
        connection.execute("BEGIN IMMEDIATE")
        if not any(
            col["name"] == "provider"
            for col in connection.execute("PRAGMA table_info(charges)")
        ):
            connection.execute(
                "ALTER TABLE charges ADD COLUMN provider TEXT NOT NULL DEFAULT 'mock'"
            )
        columns = connection.execute("PRAGMA table_info(topups)")
        if not any(column["name"] == "provider" for column in columns):
            connection.execute(
                f"ALTER TABLE topups ADD COLUMN provider TEXT NOT NULL DEFAULT '{DEFAULT_TOPUP_PROVIDER}'"
            )
        incoming.initialize(connection)
        providers.initialize(connection)
        crypto_invoices.initialize(connection)
        flow.initialize(connection)


def charge(payment_id, data):
    with closing(connect()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        provider = data.get("provider", Provider.MOCK)
        if provider not in MERCHANT_PROVIDER_LABELS:
            raise ValueError(MockErrors.UNKNOWN_PROVIDER)
        details = (data["amount"], data["currency"], data["scenario"], provider)
        connection.execute(
            "INSERT OR IGNORE INTO charges(payment_id,amount,currency,scenario,provider) VALUES (?,?,?,?,?)",
            (payment_id, *details),
        )
        row = connection.execute(
            "SELECT * FROM charges WHERE payment_id=?", (payment_id,)
        ).fetchone()
        if details != (
            row["amount"],
            row["currency"],
            row["scenario"],
            row["provider"],
        ):
            return HTTPStatus.CONFLICT, {"error": MockErrors.KEY_CONFLICT}, False
        destination = incoming.destination(connection, row, data)
        if destination is None:
            return HTTPStatus.CONFLICT, {"error": MockErrors.KEY_CONFLICT}, False
        connection.execute(
            "UPDATE charges SET posts=posts+1 WHERE payment_id=?", (payment_id,)
        )
        if row["state"] == LedgerState.ABSENT:
            if row["posts"] == 0 and row["scenario"] in (
                Scenario.LIMIT,
                Scenario.ERROR,
            ):
                code = (
                    HTTPStatus.TOO_MANY_REQUESTS
                    if row["scenario"] == Scenario.LIMIT
                    else HTTPStatus.SERVICE_UNAVAILABLE
                )
                return code, {"error": row["scenario"]}, False
            state = (
                LedgerState.DECLINED
                if row["scenario"] == Scenario.DECLINE
                else LedgerState.SUCCEEDED
            )
            connection.execute(
                "UPDATE charges SET state=?, debits=? WHERE payment_id=?",
                (state, int(state == LedgerState.SUCCEEDED), payment_id),
            )
            if row["scenario"] in DOUBLE_DELIVERY:
                connection.execute(
                    "INSERT INTO callbacks(event_id,payment_id,remaining,due) VALUES (?,?,2,?)",
                    (str(uuid.uuid4()), payment_id, time.time()),
                )
        result = dict(
            connection.execute(
                "SELECT * FROM charges WHERE payment_id=?", (payment_id,)
            ).fetchone()
        )
        result.update(destination)
        code = (
            HTTPStatus.PAYMENT_REQUIRED
            if result["state"] == LedgerState.DECLINED
            else HTTPStatus.OK
        )
        return (
            code,
            result,
            row["posts"] == 0
            and row["scenario"] in (Scenario.TIMEOUT, Scenario.EARLY_WEBHOOK),
        )


def lookup(payment_id):
    with closing(connect()) as connection:
        row = connection.execute(
            """SELECT charges.*, incoming.account_id AS merchant_account_id,
                      incoming.reference AS provider_reference
               FROM charges LEFT JOIN incoming USING(payment_id)
               WHERE payment_id=? AND state!=?""",
            (payment_id, LedgerState.ABSENT),
        ).fetchone()
        return (
            (HTTPStatus.OK, dict(row))
            if row
            else (HTTPStatus.NOT_FOUND, {"error": LedgerState.ABSENT})
        )


def submit_topup(topup_id, data):
    provider = data.get("provider", DEFAULT_TOPUP_PROVIDER)
    if not isinstance(provider, str) or provider not in TOPUP_PROVIDER_LABELS:
        raise ValueError(MockErrors.UNKNOWN_PROVIDER)
    details = (data["amount"], data["currency"], data["scenario"], provider)
    state = (
        LedgerState.DECLINED
        if data["scenario"] == Scenario.DECLINE
        else LedgerState.SUCCEEDED
    )
    with closing(connect()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM topups WHERE topup_id=?", (topup_id,)
        ).fetchone()
        if row is None:
            connection.execute(
                "INSERT INTO topups(topup_id,amount,currency,scenario,provider,state,provider_reference) "
                "VALUES (?,?,?,?,?,?,?)",
                (topup_id, *details, state, providers.reference(provider)),
            )
        else:
            if details != (
                row["amount"],
                row["currency"],
                row["scenario"],
                row["provider"],
            ):
                return HTTPStatus.CONFLICT, {"error": MockErrors.KEY_CONFLICT}, False
            connection.execute(
                "UPDATE topups SET posts=posts+1 WHERE topup_id=?", (topup_id,)
            )
        result = dict(
            connection.execute(
                "SELECT * FROM topups WHERE topup_id=?", (topup_id,)
            ).fetchone()
        )
        code = (
            HTTPStatus.PAYMENT_REQUIRED
            if state == LedgerState.DECLINED
            else HTTPStatus.OK
        )
        return code, result, row is None and data["scenario"] == Scenario.TIMEOUT


def lookup_topup(topup_id):
    with closing(connect()) as connection:
        row = connection.execute(
            "SELECT * FROM topups WHERE topup_id=?", (topup_id,)
        ).fetchone()
        return (
            (HTTPStatus.OK, dict(row))
            if row
            else (HTTPStatus.NOT_FOUND, {"error": LedgerState.ABSENT})
        )


def send_next():
    with closing(connect()) as connection, connection:
        event = connection.execute(
            "SELECT * FROM callbacks WHERE remaining>0 AND due<=? ORDER BY due LIMIT 1",
            (time.time(),),
        ).fetchone()
        if not event:
            return
        _, payment = lookup(event["payment_id"])
        payload = {
            field: payment[field]
            for field in ("payment_id", "amount", "currency", "state")
        }
        if payment["merchant_account_id"]:
            payload.update(
                merchant_account_id=payment["merchant_account_id"],
                provider=payment["provider"],
            )
        payload["event_id"] = event["event_id"]
        body = json.dumps(payload, separators=(",", ":")).encode()
        stamp = str(int(time.time()))
        signature = hmac.new(
            SECRET.encode(), stamp.encode() + b"." + body, hashlib.sha256
        ).hexdigest()
        flow.record(
            LEDGER,
            Operation.PAYMENTS,
            event["payment_id"],
            Action.CALLBACK_SEND,
            FlowOutcome.ACTIVE,
            method="POST",
            route="/api/webhooks/psp/",
            amount=payment["amount"],
            currency=payment["currency"],
            state=payment["state"],
            event_id=event["event_id"],
            remaining=event["remaining"],
            attempt=event["failures"] + 1,
        )
        try:
            response = requests.post(
                CALLBACK,
                data=body,
                timeout=2,
                headers={
                    "Content-Type": "application/json",
                    "X-Timestamp": stamp,
                    "X-Signature": signature,
                },
            )
            response.raise_for_status()
        except requests.RequestException as error:
            delay = min(60, 2 ** min(6, event["failures"]))
            flow.record(
                LEDGER,
                Operation.PAYMENTS,
                event["payment_id"],
                Action.CALLBACK_RETRY,
                FlowOutcome.ERROR,
                event_id=event["event_id"],
                delay_seconds=delay,
                error_type=type(error).__name__,
            )
            log_event(
                log,
                logging.WARNING,
                *Events.WEBHOOK_DELIVERY_FAILED,
                payment_id=event["payment_id"],
                event_id=event["event_id"],
                error_type=type(error).__name__,
                attempt=event["failures"] + 1,
                delay_seconds=delay,
            )
            connection.execute(
                "UPDATE callbacks SET due=?,failures=failures+1 WHERE event_id=?",
                (time.time() + delay, event["event_id"]),
            )
        else:
            flow.record(
                LEDGER,
                Operation.PAYMENTS,
                event["payment_id"],
                Action.CALLBACK_DONE,
                event_id=event["event_id"],
                remaining=event["remaining"] - 1,
                status_code=response.status_code,
            )
            immediate = payment["scenario"] == Scenario.EARLY_WEBHOOK
            connection.execute(
                "UPDATE callbacks SET remaining=remaining-1,due=? WHERE event_id=?",
                (time.time() + (0 if immediate else 1), event["event_id"]),
            )
            log_event(
                log,
                logging.INFO,
                *Events.WEBHOOK_DELIVERED,
                payment_id=event["payment_id"],
                event_id=event["event_id"],
                status_code=response.status_code,
            )
            return immediate and event["remaining"] > 1


def deliver():
    while True:
        try:
            if send_next():
                continue
        except sqlite3.Error as error:
            log_event(log, logging.ERROR, *Events.WEBHOOK_LEDGER_FAILED, exc_info=True)
            sentry_sdk.capture_exception(error)
        time.sleep(0.4)


class Handler(BaseHTTPRequestHandler):
    def identifier(self, prefix):
        if not self.path.startswith(prefix):
            raise ValueError
        return str(uuid.UUID(self.path[len(prefix) :]))

    def log_message(self, fmt, *args):
        # reply logs the validated route and identifiers instead of the raw request line.
        pass

    def log_error(self, fmt, *args):
        log_event(log, logging.WARNING, *Events.PSP_HTTP_REJECTED)

    def request_data(self, *, form=False):
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= 2048:
            raise ValueError
        raw = self.rfile.read(size)
        if form:
            if self.headers.get_content_type() != "application/x-www-form-urlencoded":
                raise ValueError
            return providers.parameters(raw.decode())
        data = json.loads(raw, parse_float=Decimal)
        if not isinstance(data, dict):
            raise ValueError
        return data

    def operation_data(self, scenarios):
        data = self.request_data()
        if (
            type(data["amount"]) is not int
            or not 1 <= data["amount"] <= 10**12
            or data["currency"] not in CURRENCIES
            or data["scenario"] not in scenarios
        ):
            raise ValueError
        return data

    def reply(self, code, payload, **operation):
        plain = isinstance(payload, str)
        body = (payload if plain else json.dumps(payload)).encode()
        warnings = (
            HTTPStatus.BAD_REQUEST,
            HTTPStatus.CONFLICT,
            HTTPStatus.TOO_MANY_REQUESTS,
        )
        level = (
            logging.WARNING
            if code >= HTTPStatus.INTERNAL_SERVER_ERROR or code in warnings
            else logging.INFO
        )
        log_event(
            log,
            level,
            *Events.PSP_HTTP_RESPONSE,
            status_code=code,
            http_method=self.command,
            state=None if plain else payload.get("state"),
            **operation,
        )
        try:
            self.send_response(code)
            self.send_header(
                "Content-Type", "text/plain" if plain else "application/json"
            )
            self.send_header("Content-Length", str(len(body)))
            if code == HTTPStatus.TOO_MANY_REQUESTS:
                self.send_header("Retry-After", "4")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            log_event(log, logging.DEBUG, *Events.PSP_CLIENT_DISCONNECTED, **operation)

    def do_GET(self):
        if self.path.startswith("/internal/flow/"):
            try:
                operation, identifier, cursor = self.path[
                    len("/internal/flow/") :
                ].split("/")
                if (
                    operation not in (Operation.PAYMENTS, Operation.TOPUPS)
                    or not cursor.isdigit()
                    or len(cursor) > 18
                ):
                    raise ValueError
                with closing(connect()) as db:
                    data = flow.read(
                        db, operation, str(uuid.UUID(identifier)), int(cursor)
                    )
            except ValueError:
                self.reply(HTTPStatus.NOT_FOUND, {"error": MockErrors.INVALID_FLOW})
                return
            except sqlite3.Error:
                self.reply(
                    HTTPStatus.SERVICE_UNAVAILABLE, {"error": ErrorCode.UNAVAILABLE}
                )
                return
            self.reply(HTTPStatus.OK, data)
            return
        if destination := incoming.resolve(self.path):
            self.incoming_request(*destination)
            return
        if self.path.startswith(("/paypal/", "/wise/", "/skrill/")):
            self.provider_request()
            return
        if self.path.startswith("/crypto/"):
            self.crypto_invoice()
            return
        try:
            if self.path.startswith("/topups/"):
                topup_id = self.identifier("/topups/")
                code, payload = lookup_topup(topup_id)
                self.ledger_event(Operation.TOPUPS, topup_id, code, payload)
                self.reply(code, payload, topup_id=topup_id, route="/topups/{topup_id}")
            else:
                payment_id = self.identifier("/charges/")
                code, payload = lookup(payment_id)
                self.ledger_event(Operation.PAYMENTS, payment_id, code, payload)
                self.reply(
                    code, payload, payment_id=payment_id, route="/charges/{payment_id}"
                )
        except ValueError:
            self.reply(HTTPStatus.NOT_FOUND, {"error": MockErrors.UNKNOWN_RESOURCE})

    def ledger_event(
        self, operation, identifier, code, payload, slow=False, *, read=False
    ):
        if self.headers.get("X-Lab-Diagnostics") == "1":
            return
        action = (
            Action.LEDGER_READ if read or self.command == "GET" else Action.LEDGER_WRITE
        )
        outcome = (
            FlowOutcome.ERROR if code >= HTTPStatus.BAD_REQUEST else FlowOutcome.OK
        )
        flow.record(
            LEDGER,
            operation,
            identifier,
            action,
            outcome,
            payload=payload,
            status_code=code,
            method=self.command,
        )
        if slow:
            flow.record(
                LEDGER,
                operation,
                identifier,
                Action.DELAYED,
                FlowOutcome.WAIT,
                delay_seconds=3,
            )

    def incoming_request(self, provider, ref=None):
        try:
            form = {}
            if provider == Provider.SKRILL:
                form = self.request_data(form=True)
                ref = form["mb_trn_id"]
            with closing(connect()) as db, db:
                code, body, observation, slow = incoming.lookup(
                    db, provider, ref, self.headers, form, MERCHANT_API_SECRET
                )
        except (ValueError, KeyError, TypeError):
            self.reply(HTTPStatus.BAD_REQUEST, {"error": ErrorCode.INVALID_REQUEST})
            return
        except sqlite3.Error:
            self.reply(HTTPStatus.SERVICE_UNAVAILABLE, {"error": ErrorCode.UNAVAILABLE})
            return
        if observation:
            self.ledger_event(
                Operation.PAYMENTS,
                observation["payment_id"],
                code,
                observation,
                slow,
                read=True,
            )
        if slow:
            time.sleep(3)
        self.reply(
            code,
            body,
            provider=provider,
            route=incoming.ROUTES.get(provider, SKRILL_QUERY),
        )

    def do_POST(self):
        if self.path == PAYPAL_TOKEN:
            try:
                form = self.request_data(form=True)
                with closing(connect()) as db, db:
                    code, body = incoming.paypal_token(
                        db, self.headers, form, MERCHANT_API_SECRET
                    )
            except (ValueError, TypeError):
                code, body = HTTPStatus.BAD_REQUEST, {
                    "error": ErrorCode.INVALID_REQUEST
                }
            except sqlite3.Error:
                code, body = HTTPStatus.SERVICE_UNAVAILABLE, {
                    "error": ErrorCode.UNAVAILABLE
                }
            self.reply(code, body, provider=Provider.PAYPAL, route=PAYPAL_TOKEN)
            return
        if self.path == SKRILL_QUERY:
            self.incoming_request(Provider.SKRILL)
            return
        if self.path.startswith(("/paypal/", "/wise/", "/skrill/")):
            self.provider_request()
            return
        if self.path.startswith("/crypto/"):
            self.crypto_invoice()
            return
        if self.path.startswith("/topups/"):
            self.post_topup()
            return
        try:
            payment_id = self.identifier("/charges/")
            data = self.operation_data(Scenario.values)
            if not incoming.authorized(data, self.headers, MERCHANT_API_SECRET):
                self.reply(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
                return
            code, payload, slow = charge(payment_id, data)
        except (KeyError, ValueError, TypeError, AttributeError):
            self.reply(HTTPStatus.BAD_REQUEST, {"error": MockErrors.INVALID_CHARGE})
            return
        self.ledger_event(Operation.PAYMENTS, payment_id, code, payload, slow)
        if slow:
            log_event(
                log, logging.WARNING, *Events.PSP_PAYMENT_TIMEOUT, payment_id=payment_id
            )
            time.sleep(3)
        self.reply(code, payload, payment_id=payment_id, route="/charges/{payment_id}")

    def post_topup(self):
        try:
            topup_id = self.identifier("/topups/")
            if self.headers.get("Idempotency-Key") != topup_id:
                raise ValueError
            data = self.operation_data(TOPUP_SCENARIOS)
            code, payload, slow = submit_topup(topup_id, data)
        except (KeyError, ValueError, TypeError):
            self.reply(HTTPStatus.BAD_REQUEST, {"error": MockErrors.INVALID_TOPUP})
            return
        self.ledger_event(Operation.TOPUPS, topup_id, code, payload, slow)
        if slow:
            log_event(
                log, logging.WARNING, *Events.PSP_TOPUP_TIMEOUT, topup_id=topup_id
            )
            time.sleep(3)
        self.reply(code, payload, topup_id=topup_id, route="/topups/{topup_id}")

    def provider_request(self):
        post = self.command == "POST"
        slow = False
        try:
            url = urlsplit(self.path)
            if post:
                data = self.request_data(form=url.path == SKRILL_CHECKOUT)
                if url.path == WISE_QUOTES:
                    topup_id = str(
                        uuid.UUID(self.headers.get("X-External-Correlation-Id", ""))
                    )
                    with closing(connect()) as db, db:
                        code, payload = providers.quote(db, topup_id, data)
                    status = (
                        ProviderAction.QUOTE
                        if code == HTTPStatus.OK
                        else payload["error"]
                    )
                    self.ledger_event(
                        Operation.TOPUPS,
                        topup_id,
                        code,
                        {"provider": Provider.WISE, "provider_status": status},
                    )
                    self.reply(
                        code,
                        payload,
                        topup_id=topup_id,
                        provider=Provider.WISE,
                        route=WISE_QUOTES,
                    )
                    return
                with closing(connect()) as db:
                    topup_id, details = providers.submission(
                        db, url.path, self.headers, data
                    )
                code, row, slow = submit_topup(topup_id, details)
                if code == HTTPStatus.CONFLICT:
                    self.ledger_event(Operation.TOPUPS, topup_id, code, row)
                    self.reply(code, row, topup_id=topup_id)
                    return
                code = (
                    HTTPStatus.CREATED
                    if row["provider"] == Provider.PAYPAL and row["posts"] == 1
                    else HTTPStatus.OK
                )
            else:
                with closing(connect()) as db:
                    row = providers.lookup(
                        db, url.path, providers.parameters(url.query)
                    )
                if row is None:
                    self.reply(HTTPStatus.NOT_FOUND, {"error": ErrorCode.NOT_FOUND})
                    return
                topup_id, code = row["topup_id"], HTTPStatus.OK
            status, payload = providers.receipt(row, created=post)
        except (KeyError, ValueError, TypeError):
            self.reply(HTTPStatus.BAD_REQUEST, {"error": ErrorCode.INVALID_REQUEST})
            return
        except sqlite3.Error:
            self.reply(HTTPStatus.SERVICE_UNAVAILABLE, {"error": ErrorCode.UNAVAILABLE})
            return
        observation = dict(row, provider_status=status)
        if post:
            observation.pop("state")
        self.ledger_event(Operation.TOPUPS, topup_id, code, observation, slow)
        if slow:
            time.sleep(3)
        self.reply(code, payload, topup_id=topup_id, provider=row["provider"])

    def crypto_invoice(self):
        route = "/crypto/invoices/{topup_id}"
        post = self.command == "POST"
        scope = None
        try:
            data = self.request_data() if post else {}
            scoped = re.fullmatch(
                r"/crypto/v1/([a-z]+)/([a-z]+)/invoices(?:/([0-9a-f-]+)(/transfers)?)?",
                self.path,
            )
            if scoped:
                asset, network, identifier, transfer = scoped.groups()
                asset = asset.upper()
                scope = (asset, network)
                if network not in crypto.NETWORKS_BY_ASSET.get(asset, ()):
                    raise ValueError
                if (post and identifier and not transfer) or (
                    not post and (not identifier or transfer)
                ):
                    raise ValueError
                route = f"/crypto/v1/{asset.lower()}/{network}/invoices"
                if identifier:
                    route += "/{topup_id}" + (transfer or "")
                topup_id = str(uuid.UUID(identifier or data["order_id"]))
                if post and self.headers.get("Idempotency-Key") != topup_id:
                    raise ValueError
                if not identifier and (data["asset"], data["network"]) != scope:
                    raise ValueError
            else:
                # Compatibility with workers using the original invoice URLs.
                legacy = re.fullmatch(
                    r"/crypto/invoices/([0-9a-f-]+)(/transfer)?", self.path
                )
                if not legacy or (legacy[2] and not post):
                    raise ValueError
                topup_id, transfer = str(uuid.UUID(legacy[1])), legacy[2]
                route += transfer or ""
            with closing(connect()) as ledger, ledger:
                if not post:
                    code, payload = crypto_invoices.lookup(
                        ledger, topup_id, scope=scope
                    )
                elif transfer:
                    code, payload = crypto_invoices.send_transfer(
                        ledger, topup_id, data, scope=scope
                    )
                else:
                    code, payload = crypto_invoices.create(ledger, topup_id, data)
        except (KeyError, ValueError, TypeError, AttributeError):
            self.reply(
                HTTPStatus.BAD_REQUEST,
                {"error": ErrorCode.INVALID_CRYPTO_REQUEST},
                route=route,
            )
            return
        except sqlite3.Error:
            self.reply(
                HTTPStatus.SERVICE_UNAVAILABLE,
                {"error": ErrorCode.UNAVAILABLE},
                route=route,
            )
            return
        self.ledger_event(
            Operation.TOPUPS,
            topup_id,
            code,
            dict(
                payload,
                provider_reference=payload.get("invoice_id"),
                provider_status=payload.get("status"),
            ),
        )
        self.reply(
            code, payload, topup_id=topup_id, route=route, provider=payload.get("asset")
        )


class PSPServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        log_event(log, logging.ERROR, *Events.PSP_HANDLER_FAILED, exc_info=True)
        sentry_sdk.capture_exception()


if __name__ == "__main__":
    configure_logging(service_name("psp"))
    init_sentry(service_name("psp"))
    try:
        initialize()
        with PSPServer(("0.0.0.0", 9000), Handler) as server:
            threading.Thread(target=deliver, daemon=True).start()
            log_event(log, logging.INFO, *Events.PSP_STARTED)
            server.serve_forever()
    except Exception:
        log_event(
            log, logging.CRITICAL, *Events.PSP_STOPPED_UNEXPECTEDLY, exc_info=True
        )
        raise
