"""Local checkout and transfer contracts backed by the independent top-up ledger."""
import re
import uuid
from decimal import Decimal
from urllib.parse import parse_qs

from payments.provider_codes import PAYPAL_ORDERS, SKRILL_CHECKOUT, SKRILL_QUERY, WISE_TRANSFERS


def initialize(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS wise_quotes (
            id TEXT PRIMARY KEY, topup_id TEXT UNIQUE NOT NULL, amount INTEGER NOT NULL, currency TEXT NOT NULL
        )
    """)
    if "provider_reference" not in {row["name"] for row in db.execute("PRAGMA table_info(topups)")}:
        db.execute("ALTER TABLE topups ADD COLUMN provider_reference TEXT")
        # Keep old, already submitted operations queryable after an upgrade.
        db.execute("""UPDATE topups SET provider_reference =
                      CASE WHEN provider='paypal' THEN upper(substr(replace(topup_id, '-', ''), 1, 17))
                           ELSE CAST(100000000 + rowid AS TEXT) END
                      WHERE provider IN ('paypal', 'wise', 'skrill')""")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS provider_reference ON topups(provider, provider_reference)")


def reference(provider):
    if provider == "paypal":
        return uuid.uuid4().hex[:17].upper()
    if provider in ("skrill", "wise"):
        return str(uuid.uuid4().int % 10**14 + 10**14)
    return None


def parameters(raw):
    fields = parse_qs(raw, strict_parsing=True, keep_blank_values=True, max_num_fields=12)
    if any(len(values) != 1 for values in fields.values()):
        raise ValueError
    return {key: values[0] for key, values in fields.items()}


def minor_units(value):
    if not re.fullmatch(r"[0-9]{1,11}(?:\.[0-9]{1,2})?", str(value)):
        raise ValueError
    amount = int(Decimal(str(value)) * 100)
    if not 1 <= amount <= 10**12:
        raise ValueError
    return amount


def quote(db, topup_id, data):
    currency = data["targetCurrency"]
    amount = minor_units(data["targetAmount"])
    if (data["sourceCurrency"] != currency or currency not in ("RUB", "EUR", "USD")
            or type(data["targetAmount"]) not in (int, Decimal)):
        raise ValueError
    db.execute("BEGIN IMMEDIATE")
    db.execute("INSERT OR IGNORE INTO wise_quotes VALUES (?,?,?,?)", (str(uuid.uuid4()), topup_id, amount, currency))
    row = db.execute("SELECT * FROM wise_quotes WHERE topup_id=?", (topup_id,)).fetchone()
    if (amount, currency) != (row["amount"], row["currency"]):
        return 409, {"error": "quote_conflict"}
    return 200, {"id": row["id"], "sourceCurrency": currency, "targetCurrency": currency,
                 "targetAmount": amount / 100, "rate": 1}


def submission(db, path, headers, data):
    scenario = headers.get("X-Lab-Scenario", "success")
    if path == PAYPAL_ORDERS:
        provider = "paypal"
        unit, = data["purchase_units"]
        identifier = unit["reference_id"]
        if (data["intent"] != "CAPTURE" or headers.get("PayPal-Request-Id") != identifier
                or not isinstance(unit["amount"]["value"], str)):
            raise ValueError
        amount = minor_units(unit["amount"]["value"])
        currency = unit["amount"]["currency_code"]
    elif path == WISE_TRANSFERS:
        provider = "wise"
        identifier = data["customerTransactionId"]
        if type(data["targetAccount"]) is not int or data["targetAccount"] != 1 or not isinstance(data["quoteUuid"], str):
            raise ValueError
        row = db.execute("SELECT * FROM wise_quotes WHERE id=?", (data["quoteUuid"],)).fetchone()
        if not row or row["topup_id"] != identifier:
            raise ValueError
        amount, currency = row["amount"], row["currency"]
    elif path == SKRILL_CHECKOUT:
        provider = "skrill"
        identifier = data["transaction_id"]
        if data["prepare_only"] != "1" or data["pay_to_email"] != "merchant@example.invalid":
            raise ValueError
        amount, currency = minor_units(data["amount"]), data["currency"]
    else:
        raise ValueError
    if (currency not in ("RUB", "EUR", "USD") or scenario not in ("success", "decline", "timeout")
            or not isinstance(identifier, str) or str(uuid.UUID(identifier)) != identifier):
        raise ValueError
    return identifier, dict(provider=provider, amount=amount, currency=currency, scenario=scenario)


def lookup(db, path, query):
    # After a lost POST response the caller only has its own merchant reference.
    if path == SKRILL_QUERY:
        if query["action"] != "status_trn":
            raise ValueError
        provider, key = "skrill", "trn_id"
    elif path == PAYPAL_ORDERS or re.fullmatch(PAYPAL_ORDERS + "/[A-Z0-9]{17}", path):
        provider, key = "paypal", "reference_id"
    elif path == WISE_TRANSFERS or re.fullmatch(WISE_TRANSFERS + "/[0-9]{1,19}", path):
        provider, key = "wise", "customerTransactionId"
    else:
        raise ValueError
    if path in (SKRILL_QUERY, PAYPAL_ORDERS, WISE_TRANSFERS):
        return db.execute("SELECT * FROM topups WHERE provider=? AND topup_id=?",
                          (provider, str(uuid.UUID(query[key])))).fetchone()
    return db.execute("SELECT * FROM topups WHERE provider=? AND provider_reference=?",
                      (provider, path.rsplit("/", 1)[1])).fetchone()


def receipt(row, *, created):
    """Simulate checkout approval and funding between creation and polling."""
    reference, identifier = row["provider_reference"], row["topup_id"]
    amount, currency = row["amount"], row["currency"]
    value = f"{amount // 100}.{amount % 100:02d}"
    success = row["state"] == "succeeded"
    if row["provider"] == "paypal":
        money = {"currency_code": currency, "value": value}
        unit = {"reference_id": identifier, "amount": money}
        status = "CREATED" if created else "COMPLETED" if success else "DECLINED"
        if not created:
            unit["payments"] = {"captures": [{"id": "C" + reference[1:], "amount": money,
                                              "status": status, "final_capture": True}]}
        return status, {"id": reference, "intent": "CAPTURE", "status": "CREATED" if created else "COMPLETED",
                        "purchase_units": [unit]}
    if row["provider"] == "wise":
        status = "incoming_payment_waiting" if created else "outgoing_payment_sent" if success else "cancelled"
        return status, {"id": int(reference), "customerTransactionId": identifier, "status": status,
                        "targetAccount": 1, "targetCurrency": currency, "targetValue": amount / 100}
    if created:
        # Quick Checkout returns a session ID as plain text. Never put it in the flow log.
        return "0", uuid.uuid5(uuid.NAMESPACE_URL, "lab-skrill/" + reference).hex
    status = "2" if success else "-2"
    return status, {"transaction_id": identifier, "mb_transaction_id": reference, "mb_amount": value,
                    "mb_currency": currency, "status": int(status)}
