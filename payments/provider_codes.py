"""Provider API values shared by the gateways and the standalone mock server."""

from enum import IntEnum, StrEnum


class Provider(StrEnum):
    MOCK = "mock"
    SKRILL = "skrill"
    WISE = "wise"
    PAYPAL = "paypal"
    CRYPTO = "crypto"


DEFAULT_TOPUP_PROVIDER = Provider.MOCK.value
MERCHANT_PROVIDER_LABELS = {
    Provider.MOCK: "Mock PSP",
    Provider.SKRILL: "Skrill",
    Provider.WISE: "Wise",
    Provider.PAYPAL: "PayPal",
    Provider.CRYPTO: "Crypto",
}
TOPUP_PROVIDER_LABELS = MERCHANT_PROVIDER_LABELS
# Providers supported without a configured merchant account and as backups.
PAYMENT_PROVIDER_LABELS = {
    k: v for k, v in TOPUP_PROVIDER_LABELS.items() if k != Provider.CRYPTO
}
ASSET_LABELS = {"USDT": "USDT", "BTC": "Bitcoin (BTC)", "ETH": "Ethereum (ETH)"}
NETWORK_LABELS = {"bitcoin": "Bitcoin", "ethereum": "Ethereum", "tron": "Tron"}


class ProviderAction(StrEnum):
    QUOTE = "quote"
    SUBMIT_INVOICE = "submit_invoice"
    VERIFY_INVOICE = "verify_invoice"
    TRANSFER = "transfer"


class Outcome(StrEnum):
    """Normalized gateway results, independent of each provider's native status."""

    SUBMITTED = "submitted"
    WAITING = "waiting"
    SUCCEEDED = "succeeded"
    DECLINED = "declined"
    EXPIRED = "expired"
    UNKNOWN = "unknown"
    MISSING = "missing"
    LIMITED = "limited"
    TIMEOUT = "timeout"


class LedgerState(StrEnum):
    ABSENT = "absent"
    SUCCEEDED = Outcome.SUCCEEDED
    DECLINED = Outcome.DECLINED


class InvoiceStatus(StrEnum):
    CREATING = "creating"
    AWAITING_TRANSFER = "awaiting_transfer"
    CONFIRMING = "confirming"
    CONFIRMED = "confirmed"
    EXPIRED = "expired"


class PayPalStatus(StrEnum):
    CREATED = "CREATED"
    APPROVED = "APPROVED"
    PAYER_ACTION_REQUIRED = "PAYER_ACTION_REQUIRED"
    COMPLETED = "COMPLETED"
    DECLINED = "DECLINED"
    PENDING = "PENDING"


class WiseStatus(StrEnum):
    INCOMING_PAYMENT_WAITING = "incoming_payment_waiting"
    PROCESSING = "processing"
    FUNDS_CONVERTED = "funds_converted"
    OUTGOING_PAYMENT_SENT = "outgoing_payment_sent"
    CANCELLED = "cancelled"
    FUNDS_REFUNDED = "funds_refunded"


class SkrillStatus(IntEnum):
    PROCESSED = 2
    PENDING = 0
    CANCELLED = -1
    FAILED = -2


# The local HTTP server multiplexes several provider APIs on one origin.
PAYPAL_ORDERS = "/paypal/v2/checkout/orders"
PAYPAL_INTENT = "CAPTURE"
WISE_QUOTES = "/wise/v3/profiles/1/quotes"
WISE_TRANSFERS = "/wise/v1/transfers"
SKRILL_CHECKOUT = "/skrill/checkout"
SKRILL_QUERY = "/skrill/app/query.pl"
SKRILL_QUERY_ACTION = "status_trn"
SKRILL_PAYEE = "merchant@example.invalid"

PAYPAL_TOKEN = "/paypal/v1/oauth2/token"
PAYPAL_CAPTURES = "/paypal/v2/payments/captures/{reference}"
WISE_INCOMING = "/wise/2026Q4/incoming-transfers/{reference}"
MOCK_RECEIPTS = "/mock/v1/receipts/{reference}"
CRYPTO_DEPOSITS = "/crypto/v1/deposits/{reference}"
