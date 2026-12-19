import time
import uuid
from http import HTTPStatus

from payments import crypto
from payments.errors import ErrorCode, MockErrors


def now():
    return int(time.time())


def initialize(ledger):
    ledger.execute("""
        CREATE TABLE IF NOT EXISTS crypto_invoices (
            topup_id TEXT PRIMARY KEY, amount INTEGER NOT NULL, currency TEXT NOT NULL,
            asset TEXT NOT NULL, network TEXT NOT NULL, units TEXT NOT NULL, expires_at INTEGER NOT NULL,
            transfer_id TEXT, transfer_at INTEGER
        )
    """)


def _invoice(ledger, topup_id, scope=None):
    row = ledger.execute(
        "SELECT * FROM crypto_invoices WHERE topup_id = ?", (topup_id,)
    ).fetchone()
    if row and scope and (row["asset"], row["network"]) != scope:
        return None
    return row


def _snapshot(row, timestamp):
    data = dict(row)
    network = row["network"]
    required = crypto.REQUIRED_CONFIRMATIONS[network]
    transfer_at = row["transfer_at"]
    confirmations = (
        min(required, max(0, (timestamp - transfer_at) // crypto.CONFIRMATION_SECONDS))
        if transfer_at
        else 0
    )
    data.update(
        invoice_id=uuid.uuid5(uuid.NAMESPACE_URL, "lab-invoice/" + row["topup_id"]).hex,
        required_confirmations=required,
        destination=crypto.destination(row["topup_id"], network),
        confirmations=confirmations,
        status=crypto.invoice_status(
            row["expires_at"],
            row["transfer_id"],
            confirmations,
            network,
            expired=timestamp >= row["expires_at"],
        ),
    )
    return data


def create(ledger, topup_id, data):
    amount, currency, asset, network, units = (
        data[key] for key in ("amount", "currency", "asset", "network", "units")
    )
    if (
        type(amount) is not int
        or not 1 <= amount <= 10**12
        or currency not in crypto.USD_PER_MINOR_UNIT
        or network not in crypto.NETWORKS_BY_ASSET.get(asset, ())
        or units != str(crypto.quote_units(amount, currency, asset))
    ):
        raise ValueError(MockErrors.INVALID_INVOICE)
    ledger.execute("BEGIN IMMEDIATE")
    timestamp = now()
    row = _invoice(ledger, topup_id)
    if row is None:
        ledger.execute(
            "INSERT INTO crypto_invoices(topup_id, amount, currency, asset, network, units, expires_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                topup_id,
                amount,
                currency,
                asset,
                network,
                units,
                timestamp + crypto.INVOICE_SECONDS,
            ),
        )
        return HTTPStatus.CREATED, _snapshot(_invoice(ledger, topup_id), timestamp)
    if (amount, currency, asset, network, units) != tuple(
        row[key] for key in ("amount", "currency", "asset", "network", "units")
    ):
        return HTTPStatus.CONFLICT, {"error": ErrorCode.INVOICE_CONFLICT}
    return HTTPStatus.OK, _snapshot(row, timestamp)


def lookup(ledger, topup_id, *, scope=None):
    row = _invoice(ledger, topup_id, scope)
    return (
        (HTTPStatus.OK, _snapshot(row, now()))
        if row
        else (HTTPStatus.NOT_FOUND, {"error": ErrorCode.INVOICE_MISSING})
    )


def send_transfer(ledger, topup_id, data, *, scope=None):
    ledger.execute("BEGIN IMMEDIATE")
    row = _invoice(ledger, topup_id, scope)
    if row is None:
        return HTTPStatus.NOT_FOUND, {"error": ErrorCode.INVOICE_MISSING}
    timestamp = now()
    if not row["transfer_id"] and timestamp >= row["expires_at"]:
        return HTTPStatus.CONFLICT, {"error": ErrorCode.INVOICE_EXPIRED}
    expected = {key: row[key] for key in ("asset", "network", "units")}
    expected["destination"] = crypto.destination(topup_id, row["network"])
    if any(data.get(field) != value for field, value in expected.items()):
        return HTTPStatus.CONFLICT, {"error": ErrorCode.TRANSFER_MISMATCH}
    if row["transfer_id"]:
        return HTTPStatus.OK, _snapshot(row, timestamp)
    ledger.execute(
        "UPDATE crypto_invoices SET transfer_id = ?, transfer_at = ? WHERE topup_id = ?",
        (f"lab-tx-{uuid.uuid4().hex}", timestamp, topup_id),
    )
    return HTTPStatus.CREATED, _snapshot(_invoice(ledger, topup_id), timestamp)
