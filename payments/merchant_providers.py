"""Merchant-side account schemas and incoming payment contracts for the lab."""

from abc import ABC, abstractmethod
from decimal import Decimal
from urllib.parse import parse_qsl

from rest_framework import serializers

from . import crypto
from .errors import Errors
from .provider_codes import (
    CRYPTO_DEPOSITS,
    MOCK_RECEIPTS,
    PAYPAL_CAPTURES,
    PAYPAL_TOKEN,
    SKRILL_QUERY,
    SKRILL_QUERY_ACTION,
    WISE_INCOMING,
    Outcome,
    PayPalStatus,
    Provider,
    SkrillStatus,
)


class AccountDetails(serializers.Serializer):
    identity_fields = ()

    def validate(self, attrs):
        if self.initial_data.keys() - self.fields.keys():
            raise serializers.ValidationError(Errors.UNKNOWN_ACCOUNT_FIELD)
        return attrs

    @property
    def external_id(self):
        return "/".join(str(self.validated_data[key]) for key in self.identity_fields)


class PayPalDetails(AccountDetails):
    identity_fields = ("merchant_id",)
    merchant_id = serializers.RegexField(r"\A[A-Z0-9]{13}\Z")
    email_address = serializers.EmailField(max_length=128)
    client_id = serializers.RegexField(r"\A[A-Za-z0-9_-]{4,128}\Z")


class WiseDetails(AccountDetails):
    identity_fields = ("profile_id", "balance_id")
    profile_id = serializers.IntegerField(min_value=1, max_value=2**63 - 1)
    balance_id = serializers.RegexField(r"\A[1-9][0-9]{0,18}\Z")
    account_details_id = serializers.RegexField(r"\A[1-9][0-9]{0,18}\Z")


class SkrillDetails(AccountDetails):
    identity_fields = ("merchant_id",)
    merchant_id = serializers.RegexField(r"\A[1-9][0-9]{0,18}\Z")
    email = serializers.EmailField(max_length=128)


class MockDetails(AccountDetails):
    identity_fields = ("account_id",)
    account_id = serializers.RegexField(r"\A[A-Za-z0-9_-]{1,64}\Z")


class CryptoDetails(AccountDetails):
    identity_fields = ("asset", "network", "address")
    asset = serializers.ChoiceField(choices=tuple(crypto.ASSET_DECIMALS))
    network = serializers.ChoiceField(choices=tuple(crypto.NETWORK_LABELS))
    address = serializers.RegexField(r"\Alab-[a-z]+-[A-Za-z0-9_-]{1,96}\Z")

    def validate(self, attrs):
        super().validate(attrs)
        network = attrs["network"]
        if network not in crypto.NETWORKS_BY_ASSET[attrs["asset"]] or not attrs[
            "address"
        ].startswith(f"lab-{network}-"):
            raise serializers.ValidationError(Errors.INVALID_CRYPTO_PAIR)
        return attrs


def require(condition):
    if not condition:
        raise ValueError(Errors.PROVIDER_MISMATCH)


class ReceiptVerifier(ABC):
    def __init__(self, payment):
        self.payment = payment
        self.details = payment.merchant_account.details
        self.reference = payment.provider_reference
        self.identifier = str(payment.pk)
        self.value = f"{payment.amount // 100}.{payment.amount % 100:02d}"

    def fetch(self, send, token):
        return send("GET", self.route, headers={"Authorization": f"Bearer {token}"})

    @abstractmethod
    def parse(self, response):
        """Return a normalized outcome and a trusted native status."""

    def result(self, status, success, pending):
        require(status in (success, pending))
        return (Outcome.SUCCEEDED if status == success else Outcome.WAITING), status


class PayPalVerifier(ReceiptVerifier):
    route = PAYPAL_CAPTURES
    reference_pattern = r"[A-Z0-9]{17}"

    def fetch(self, send, token):
        response = send(
            "POST",
            PAYPAL_TOKEN,
            auth=(self.details["client_id"], token),
            data={"grant_type": "client_credentials"},
        )
        payload = response.json()
        require(
            payload["token_type"] == "Bearer"
            and type(payload["expires_in"]) is int
            and payload["expires_in"] > 0
            and isinstance(payload["access_token"], str)
            and payload["access_token"]
        )
        return super().fetch(send, payload["access_token"])

    def parse(self, response):
        data = response.json()
        require(
            data["id"] == self.reference
            and data["invoice_id"] == self.identifier
            and data["payee"]["merchant_id"] == self.details["merchant_id"]
            and data["payee"]["email_address"] == self.details["email_address"]
            and data["final_capture"] is True
            and data["amount"]["currency_code"] == self.payment.currency
            and data["amount"]["value"] == self.value
        )
        return self.result(data["status"], PayPalStatus.COMPLETED, PayPalStatus.PENDING)


class WiseVerifier(ReceiptVerifier):
    route = WISE_INCOMING
    reference_pattern = r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"

    def parse(self, response):
        data = response.json(parse_float=Decimal)
        credited = data["amounts"]["credited"]
        require(
            data["id"] == self.reference
            and data["endToEndId"] == self.payment.pk.hex
            and type(data["profileId"]) is int
            and data["profileId"] == self.details["profile_id"]
            and data["balanceId"] == self.details["balance_id"]
            and data["accountDetailsId"] == self.details["account_details_id"]
            and credited["currency"] == self.payment.currency
            and type(credited["value"]) in (int, Decimal)
            and credited["value"] == Decimal(self.value)
        )
        return self.result(data["state"], "CREDITED", "PENDING")


class SkrillVerifier(ReceiptVerifier):
    route = SKRILL_QUERY
    reference_pattern = r"[0-9]{1,32}"

    def fetch(self, send, token):
        # MQI credentials belong in the form body, never in a logged URL.
        return send(
            "POST",
            self.route,
            data={
                "action": SKRILL_QUERY_ACTION,
                "email": self.details["email"],
                "password": token[:32],
                "mb_trn_id": self.reference,
            },
        )

    def parse(self, response):
        code, body = response.text.strip().split("\n", 1)
        require(code.rstrip() == "200\t\tOK")
        pairs = parse_qsl(
            body, strict_parsing=True, keep_blank_values=True, max_num_fields=32
        )
        data = dict(pairs)
        require(
            len(data) == len(pairs)
            and data["mb_transaction_id"] == self.reference
            and data["transaction_id"] == self.identifier
            and data["merchant_id"] == self.details["merchant_id"]
            and data["pay_to_email"] == self.details["email"]
            and data["mb_amount"] == self.value
            and data["mb_currency"] == self.payment.currency
        )
        return self.result(
            data["status"], str(SkrillStatus.PROCESSED), str(SkrillStatus.PENDING)
        )


class MockVerifier(ReceiptVerifier):
    route = MOCK_RECEIPTS
    reference_pattern = r"[0-9a-f]{32}"

    def parse(self, response):
        data = response.json()
        require(
            data["id"] == self.reference
            and data["payment_id"] == self.identifier
            and data["account_id"] == self.details["account_id"]
            and type(data["amount"]) is int
            and data["amount"] == self.payment.amount
            and data["currency"] == self.payment.currency
        )
        return self.result(data["state"], "succeeded", "pending")


class CryptoVerifier(ReceiptVerifier):
    route = CRYPTO_DEPOSITS
    reference_pattern = r"[0-9a-f]{64}"

    def parse(self, response):
        data = response.json()
        asset = self.details["asset"]
        network = self.details["network"]
        units = crypto.quote_units(self.payment.amount, self.payment.currency, asset)
        require(
            data["txid"] == self.reference
            and data["order_id"] == self.identifier
            and data["address"] == self.details["address"]
            and data["asset"] == asset
            and data["network"] == network
            and data["units"] == str(units)
            and data["fiat_currency"] == self.payment.currency
            and data["fiat_value"] == self.value
            and type(data["confirmations"]) is int
            and data["confirmations"] >= 0
        )
        confirmed = data["confirmations"] >= crypto.REQUIRED_CONFIRMATIONS[network]
        require(data["status"] == ("confirmed" if confirmed else "confirming"))
        return self.result(data["status"], "confirmed", "confirming")


class MerchantProviderFactory(ABC):
    @abstractmethod
    def account_details(self, *, data):
        """Build the validator for the provider's stored recipient fields."""

    @abstractmethod
    def verifier(self, payment):
        """Build the matching incoming payment client."""


class PayPalFactory(MerchantProviderFactory):
    def account_details(self, *, data):
        return PayPalDetails(data=data)

    def verifier(self, payment):
        return PayPalVerifier(payment)


class WiseFactory(MerchantProviderFactory):
    def account_details(self, *, data):
        return WiseDetails(data=data)

    def verifier(self, payment):
        return WiseVerifier(payment)


class SkrillFactory(MerchantProviderFactory):
    def account_details(self, *, data):
        return SkrillDetails(data=data)

    def verifier(self, payment):
        return SkrillVerifier(payment)


class MockFactory(MerchantProviderFactory):
    def account_details(self, *, data):
        return MockDetails(data=data)

    def verifier(self, payment):
        return MockVerifier(payment)


class CryptoFactory(MerchantProviderFactory):
    def account_details(self, *, data):
        return CryptoDetails(data=data)

    def verifier(self, payment):
        return CryptoVerifier(payment)


FACTORIES = {
    Provider.MOCK: MockFactory(),
    Provider.PAYPAL: PayPalFactory(),
    Provider.WISE: WiseFactory(),
    Provider.SKRILL: SkrillFactory(),
    Provider.CRYPTO: CryptoFactory(),
}
