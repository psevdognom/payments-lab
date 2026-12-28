"""Incoming funds in the PSP's independent ledger. No Django database access."""

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
import uuid
from http import HTTPStatus
from urllib.parse import urlencode

from payments import crypto
from payments.merchant_auth import lab_token
from payments.provider_codes import (
    CRYPTO_DEPOSITS,
    MOCK_RECEIPTS,
    PAYPAL_CAPTURES,
    SKRILL_QUERY,
    SKRILL_QUERY_ACTION,
    WISE_INCOMING,
    LedgerState,
    PayPalStatus,
    Provider,
    SkrillStatus,
)
from payments.statuses import ReceiptMode

from .providers import reference

ROUTES = {
    Provider.MOCK: MOCK_RECEIPTS,
    Provider.WISE: WISE_INCOMING,
    Provider.PAYPAL: PAYPAL_CAPTURES,
    Provider.CRYPTO: CRYPTO_DEPOSITS,
}

ERRORS = {
    ReceiptMode.MISSING: HTTPStatus.NOT_FOUND,
    ReceiptMode.UNAUTHORIZED: HTTPStatus.UNAUTHORIZED,
    ReceiptMode.LIMITED: HTTPStatus.TOO_MANY_REQUESTS,
    ReceiptMode.UNAVAILABLE: HTTPStatus.SERVICE_UNAVAILABLE,
}


def initialize(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS incoming (
            payment_id TEXT PRIMARY KEY, account_id TEXT NOT NULL, recipient TEXT NOT NULL,
            reference TEXT NOT NULL UNIQUE, checks INTEGER NOT NULL DEFAULT 0
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS paypal_tokens (
            digest BLOB PRIMARY KEY, account_id TEXT NOT NULL, expires INTEGER NOT NULL
        )
    """)
    db.execute(
        "CREATE INDEX IF NOT EXISTS paypal_client ON incoming(json_extract(recipient, '$.client_id'))"
    )


def paypal_token(db, headers, form, secret):
    if form.get("grant_type") != "client_credentials":
        return HTTPStatus.BAD_REQUEST, {"error": "unsupported_grant_type"}
    scheme, _, raw = headers.get("Authorization", "").partition(" ")
    if scheme != "Basic":
        return HTTPStatus.UNAUTHORIZED, {"error": "invalid_client"}
    client, _, password = (
        base64.b64decode(raw, validate=True).decode("ascii").partition(":")
    )
    accounts = db.execute(
        """SELECT DISTINCT account_id FROM incoming JOIN charges USING(payment_id)
           WHERE provider=? AND json_extract(recipient, '$.client_id')=?""",
        (Provider.PAYPAL, client),
    ).fetchall()
    for row in accounts:
        expected = lab_token(secret, Provider.PAYPAL, row["account_id"])
        if hmac.compare_digest(expected, password):
            now, lifetime = int(time.time()), 3600
            token = secrets.token_urlsafe(40)
            db.execute("DELETE FROM paypal_tokens WHERE expires<=?", (now,))
            db.execute(
                "INSERT INTO paypal_tokens VALUES (?, ?, ?)",
                (
                    hashlib.sha256(token.encode()).digest(),
                    row["account_id"],
                    now + lifetime,
                ),
            )
            return HTTPStatus.OK, {
                "token_type": "Bearer",
                "access_token": token,
                "expires_in": lifetime,
            }
    return HTTPStatus.UNAUTHORIZED, {"error": "invalid_client"}


def authorized(data, headers, secret):
    if "merchant_account_id" not in data:
        return "recipient" not in data and data.get("provider") != Provider.CRYPTO
    identifier = str(uuid.UUID(data["merchant_account_id"]))
    if identifier != data["merchant_account_id"] or not isinstance(
        data["recipient"], dict
    ):
        raise ValueError
    token = lab_token(secret, data["provider"], identifier, purpose="charge")
    return hmac.compare_digest(headers.get("Authorization", ""), f"Bearer {token}")


def destination(db, charge, data):
    """Bind the recipient in the charge transaction, including for a retried POST."""
    identifier = charge["payment_id"]
    account = data.get("merchant_account_id")
    if charge["posts"]:
        row = db.execute(
            "SELECT * FROM incoming WHERE payment_id=?", (identifier,)
        ).fetchone()
        if not row and not account:
            return {}
        if (
            not row
            or row["account_id"] != account
            or json.loads(row["recipient"]) != data["recipient"]
        ):
            return None
        ref = row["reference"]
    elif account:
        provider = charge["provider"]
        if provider == Provider.WISE:
            ref = str(uuid.uuid4())
        elif provider == Provider.CRYPTO:
            ref = uuid.uuid4().hex + uuid.uuid4().hex
        else:
            ref = reference(provider) or uuid.uuid4().hex
        db.execute(
            "INSERT INTO incoming(payment_id, account_id, recipient, reference) VALUES (?,?,?,?)",
            (identifier, account, json.dumps(data["recipient"]), ref),
        )
    else:
        return {}
    return {"merchant_account_id": account, "provider_reference": ref}


def resolve(path):
    for provider, route in ROUTES.items():
        prefix = route.split("{")[0]
        if path.startswith(prefix):
            return provider, path[len(prefix) :]
    return None


def lookup(db, provider, ref, headers, form, secret):
    mode = ReceiptMode(headers.get("X-Lab-Receipt-Mode", ReceiptMode.NORMAL))
    pending_checks = int(headers.get("X-Lab-Pending-Checks", "0"))
    if not 0 <= pending_checks <= 6 or not re.fullmatch("[A-Za-z0-9-]{1,64}", ref):
        raise ValueError
    db.execute("BEGIN IMMEDIATE")
    row = db.execute(
        """SELECT incoming.*, charges.amount, charges.currency
           FROM incoming JOIN charges USING(payment_id)
           WHERE charges.provider=? AND reference=? AND charges.state=?""",
        (provider, ref, LedgerState.SUCCEEDED),
    ).fetchone()
    if not row:
        return HTTPStatus.NOT_FOUND, {"error": "not_found"}, None, False
    token = lab_token(secret, provider, row["account_id"])
    recipient = json.loads(row["recipient"])
    if provider == Provider.PAYPAL:
        scheme, _, access = headers.get("Authorization", "").partition(" ")
        authenticated = (
            scheme == "Bearer"
            and db.execute(
                "SELECT 1 FROM paypal_tokens WHERE digest=? AND account_id=? AND expires>?",
                (
                    hashlib.sha256(access.encode()).digest(),
                    row["account_id"],
                    time.time(),
                ),
            ).fetchone()
        )
    elif provider == Provider.SKRILL:
        authenticated = (
            form["action"] == SKRILL_QUERY_ACTION
            and form["email"] == recipient["email"]
            and hmac.compare_digest(form["password"], token[:32])
        )
    else:
        authenticated = hmac.compare_digest(
            headers.get("Authorization", ""), f"Bearer {token}"
        )
    if not authenticated:
        return HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"}, None, False
    db.execute("UPDATE incoming SET checks=checks+1 WHERE reference=?", (ref,))
    observation = {
        "payment_id": row["payment_id"],
        "provider": provider,
        "provider_reference": ref,
    }
    if mode in ERRORS:
        return ERRORS[mode], {"error": mode}, observation, False
    pending = mode == ReceiptMode.PENDING or row["checks"] < pending_checks
    status, body = receipt(provider, row, recipient, mode, pending)
    observation["provider_status"] = str(status)
    return HTTPStatus.OK, body, observation, mode == ReceiptMode.TIMEOUT


def receipt(provider, row, recipient, mode, pending):
    identifier, ref = row["payment_id"], row["reference"]
    amount, currency = row["amount"], row["currency"]
    if mode == ReceiptMode.WRONG_PAYMENT:
        identifier = str(uuid.uuid4())
    if mode == ReceiptMode.WRONG_AMOUNT:
        amount += 1
    if mode == ReceiptMode.WRONG_CURRENCY:
        currency = "EUR" if currency == "USD" else "USD"
    value = f"{amount // 100}.{amount % 100:02d}"
    wrong_account = mode == ReceiptMode.WRONG_ACCOUNT
    if provider == Provider.PAYPAL:
        status = PayPalStatus.PENDING if pending else PayPalStatus.COMPLETED
        return status, {
            "id": ref,
            "status": status,
            "invoice_id": identifier,
            "final_capture": True,
            "payee": {
                "merchant_id": "" if wrong_account else recipient["merchant_id"],
                "email_address": recipient["email_address"],
            },
            "amount": {"value": value, "currency_code": currency},
        }
    if provider == Provider.WISE:
        state = "PENDING" if pending else "CREDITED"
        return state, {
            "id": ref,
            "state": state,
            "endToEndId": uuid.UUID(identifier).hex,
            "profileId": recipient["profile_id"],
            "balanceId": "" if wrong_account else recipient["balance_id"],
            "accountDetailsId": recipient["account_details_id"],
            "amounts": {"credited": {"value": amount / 100, "currency": currency}},
        }
    if provider == Provider.SKRILL:
        status = SkrillStatus.PENDING if pending else SkrillStatus.PROCESSED
        return status, "200\t\tOK\n" + urlencode(
            {
                "mb_transaction_id": ref,
                "transaction_id": identifier,
                "status": int(status),
                "merchant_id": "" if wrong_account else recipient["merchant_id"],
                "pay_to_email": recipient["email"],
                "mb_amount": value,
                "mb_currency": currency,
            }
        )
    if provider == Provider.CRYPTO:
        asset, network = recipient["asset"], recipient["network"]
        status = "confirming" if pending else "confirmed"
        return status, {
            "txid": ref,
            "order_id": identifier,
            "status": status,
            "asset": asset,
            "network": network,
            "address": "" if wrong_account else recipient["address"],
            "units": str(crypto.quote_units(amount, currency, asset)),
            "fiat_currency": currency,
            "fiat_value": value,
            "confirmations": 0 if pending else crypto.REQUIRED_CONFIRMATIONS[network],
        }
    state = "pending" if pending else LedgerState.SUCCEEDED
    return state, {
        "id": ref,
        "payment_id": identifier,
        "state": state,
        "account_id": "" if wrong_account else recipient["account_id"],
        "amount": amount,
        "currency": currency,
    }
