import re
from uuid import UUID

from .errors import Errors
from .provider_codes import ASSET_LABELS as ASSET_LABELS
from .provider_codes import NETWORK_LABELS as NETWORK_LABELS
from .provider_codes import InvoiceStatus

ASSET_DECIMALS = {"USDT": 6, "BTC": 8, "ETH": 18}
NETWORKS_BY_ASSET = {
    "USDT": ("ethereum", "tron"),
    "BTC": ("bitcoin",),
    "ETH": ("ethereum",),
}
REQUIRED_CONFIRMATIONS = {"bitcoin": 2, "ethereum": 3, "tron": 2}
INVOICE_SECONDS = 120
CONFIRMATION_SECONDS = 5

USD_PER_MINOR_UNIT = {
    "UAH": (1, 4000),
    "USD": (1, 100),
    "EUR": (11, 1000),
    "RUB": (1, 10000),
}
USD_PER_ASSET = {"USDT": 1, "BTC": 100_000, "ETH": 2_500}


def quote_units(amount, currency, asset):
    numerator, denominator = USD_PER_MINOR_UNIT[currency]
    numerator *= amount * 10 ** ASSET_DECIMALS[asset]
    denominator *= USD_PER_ASSET[asset]
    return (numerator + denominator - 1) // denominator


def format_amount(units, asset):
    decimals = ASSET_DECIMALS[asset]
    whole, fraction = divmod(int(units), 10**decimals)
    return f"{whole}.{fraction:0{decimals}d}".rstrip("0").rstrip(".")


def parse_amount(amount, asset):
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", amount):
        raise ValueError(Errors.DECIMAL_AMOUNT)
    whole, _, fraction = amount.partition(".")
    decimals = ASSET_DECIMALS[asset]
    if len(fraction) > decimals:
        raise ValueError(Errors.AMOUNT_PRECISION.format(decimals=decimals))
    units = int(whole) * 10**decimals + int(fraction.ljust(decimals, "0"))
    if units <= 0:
        raise ValueError(Errors.POSITIVE_AMOUNT)
    return units


def destination(topup_id, network):
    return f"lab-{network}-{UUID(str(topup_id)).hex}"


def invoice_status(expires_at, transfer_id, confirmations, network, *, expired=False):
    if expires_at is None:
        return InvoiceStatus.CREATING
    if transfer_id:
        return (
            InvoiceStatus.CONFIRMED
            if confirmations >= REQUIRED_CONFIRMATIONS[network]
            else InvoiceStatus.CONFIRMING
        )
    return InvoiceStatus.EXPIRED if expired else InvoiceStatus.AWAITING_TRANSFER
