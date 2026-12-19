import re
from dataclasses import dataclass

import requests
from django.conf import settings

from . import crypto, gateway


@dataclass(frozen=True)
class InvoiceSnapshot:
    expires_at: int
    transfer_id: str
    confirmations: int
    status: str


@dataclass(frozen=True)
class CryptoResult(gateway.Result):
    snapshot: InvoiceSnapshot | None = None


def _request(topup, action, *, body=None):
    invoice = topup.crypto_invoice
    route = f"/crypto/v1/{invoice.asset.lower()}/{invoice.network}/invoices"
    if action != "submit_invoice":
        route += "/{topup_id}"
    if action == "transfer":
        route += "/transfers"
    fields = {"topup_id": str(topup.pk), "action": action, "provider": invoice.asset}
    method = "POST" if body is not None else "GET"
    headers = {"Idempotency-Key": str(topup.pk)} if body is not None else None
    details = {"asset": invoice.asset, "network": invoice.network, **(body or {})}
    started = gateway._start_request(fields, method, route, provider=invoice.asset, **details)
    try:
        response = requests.request(
            method, settings.PSP_URL + route.format(topup_id=topup.pk), json=body, headers=headers,
            timeout=(1, 1.5), allow_redirects=False,
        )
        data = response.json()
        gateway._log_request(started, status_code=response.status_code, **fields)
        return response.status_code, data if isinstance(data, dict) else {}
    except (requests.RequestException, ValueError) as error:
        gateway._log_request(started, error=error, **fields)
        return 503, {}


def _snapshot(topup, data):
    invoice = topup.crypto_invoice
    expected = {
        "topup_id": str(topup.pk), "amount": topup.amount, "currency": topup.currency, "asset": invoice.asset,
        "network": invoice.network, "units": str(int(invoice.units)), "destination": invoice.destination,
        "required_confirmations": crypto.REQUIRED_CONFIRMATIONS[invoice.network],
    }
    reference = data.get("invoice_id")
    if (type(data.get("amount")) is not int or any(data.get(field) != value for field, value in expected.items())
            or not isinstance(reference, str) or not re.fullmatch("[0-9a-f]{32}", reference)
            or (topup.provider_reference and reference != topup.provider_reference)):
        return None
    expires_at = data.get("expires_at")
    confirmations = data.get("confirmations")
    transfer_id = data.get("transfer_id")
    transfer_at = data.get("transfer_at")
    status = data.get("status")
    if (type(expires_at) is not int or not crypto.INVOICE_SECONDS < expires_at < 2**32
            or (invoice.expires_at is not None and expires_at != invoice.expires_at)
            or type(confirmations) is not int
            or not invoice.confirmations <= confirmations <= crypto.REQUIRED_CONFIRMATIONS[invoice.network]
            or (invoice.transfer_id and transfer_id != invoice.transfer_id)):
        return None
    if transfer_id is None:
        if transfer_at is not None or confirmations != 0 or status not in ("awaiting_transfer", "expired"):
            return None
    elif (not isinstance(transfer_id, str) or not re.fullmatch(r"lab-tx-[0-9a-f]{32}", transfer_id)
          or type(transfer_at) is not int or not expires_at - crypto.INVOICE_SECONDS <= transfer_at < expires_at
          or status != crypto.invoice_status(expires_at, transfer_id, confirmations, invoice.network)):
        return None
    return InvoiceSnapshot(expires_at, transfer_id or "", confirmations, status)


def reconcile(topup, *, submit):
    invoice = topup.crypto_invoice
    body = None
    if submit:
        body = {
            "amount": topup.amount, "currency": topup.currency, "asset": invoice.asset, "network": invoice.network,
            "units": str(int(invoice.units)), "order_id": str(topup.pk),
        }
    code, data = _request(topup, "submit_invoice" if submit else "verify_invoice", body=body)
    if code == 404 and not submit and invoice.expires_at is None:
        return CryptoResult("missing", f"{topup.provider_name} · счёт ещё не создан")
    if code not in (200, 201):
        return CryptoResult("unknown", f"{topup.provider_name} · HTTP {code}")
    snapshot = _snapshot(topup, data)
    if snapshot is None:
        return CryptoResult("unknown", f"{topup.provider_name} · расхождение реквизитов счёта")
    outcome, reason = {
        "awaiting_transfer": ("waiting", "Ожидаем перевод из тестового кошелька"),
        "confirming": ("waiting", f"Подтверждения · {snapshot.confirmations}/{crypto.REQUIRED_CONFIRMATIONS[invoice.network]}"),
        "confirmed": ("succeeded", "Перевод подтверждён"),
        "expired": ("expired", "Срок криптосчёта истёк"),
    }[snapshot.status]
    return CryptoResult("submitted" if submit else outcome, f"{topup.provider_name} · {reason}", snapshot=snapshot,
                        provider_reference=data["invoice_id"], provider_status=snapshot.status)


def send_transfer(topup, transfer):
    code, data = _request(topup, "transfer", body=transfer)
    if code == 409 and data.get("error") in ("invoice_expired", "transfer_mismatch"):
        return 409, data["error"]
    if code == 404:
        return 409, "invoice_missing"
    if code in (200, 201):
        snapshot = _snapshot(topup, data)
        if snapshot and snapshot.transfer_id:
            return code, snapshot.transfer_id
    return 503, "unavailable"
