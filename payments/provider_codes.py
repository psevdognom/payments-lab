DEFAULT_TOPUP_PROVIDER = "mock"
TOPUP_PROVIDER_LABELS = {
    DEFAULT_TOPUP_PROVIDER: "Mock PSP",
    "skrill": "Skrill",
    "wise": "Wise",
    "paypal": "PayPal",
    "crypto": "Crypto",
}

# The local HTTP server multiplexes several provider APIs on one origin.
PAYPAL_ORDERS = "/paypal/v2/checkout/orders"
WISE_QUOTES = "/wise/v3/profiles/1/quotes"
WISE_TRANSFERS = "/wise/v1/transfers"
SKRILL_CHECKOUT = "/skrill/checkout"
SKRILL_QUERY = "/skrill/app/query.pl"
