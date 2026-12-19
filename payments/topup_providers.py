import re
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal

import requests
from django.conf import settings

from . import crypto_gateway, gateway
from .models import TopUp
from .provider_codes import DEFAULT_TOPUP_PROVIDER, PAYPAL_ORDERS, SKRILL_CHECKOUT, SKRILL_QUERY, WISE_QUOTES, WISE_TRANSFERS


class TopUpProvider(ABC):
    @abstractmethod
    def submit(self, topup: TopUp) -> gateway.Result:
        raise NotImplementedError

    @abstractmethod
    def verify(self, topup: TopUp) -> gateway.Result:
        raise NotImplementedError


@dataclass(frozen=True)
class MockTopUpProvider(TopUpProvider):
    code: str

    def submit(self, topup: TopUp) -> gateway.Result:
        return gateway.Result("submitted", gateway.submit_topup(topup, provider=self.code))

    def verify(self, topup: TopUp) -> gateway.Result:
        return gateway.verify_topup(topup, provider=self.code)


class CryptoTopUpProvider(TopUpProvider):
    def submit(self, topup: TopUp) -> gateway.Result:
        return crypto_gateway.reconcile(topup, submit=True)

    def verify(self, topup: TopUp) -> gateway.Result:
        return crypto_gateway.reconcile(topup, submit=False)


def money(topup):
    return f"{topup.amount // 100}.{topup.amount % 100:02d}"


def request(topup, action, route, *, headers=None, **kwargs):
    post = action != "verify"
    fields = {"topup_id": str(topup.pk), "action": action, "provider": topup.provider,
              "provider_reference": topup.provider_reference or None}
    started = gateway._start_request(
        fields, "POST" if post else "GET", route, provider=topup.provider,
        provider_reference=topup.provider_reference or None, amount=topup.amount, currency=topup.currency,
    )
    endpoint = settings.PSP_URL + route.format(id=topup.provider_reference)
    try:
        if post:
            headers = {"X-Lab-Scenario": topup.scenario, **(headers or {})}
        send = requests.post if post else requests.get
        response = send(endpoint, headers=headers, timeout=(1, 1.5), allow_redirects=False, **kwargs)
    except requests.RequestException as error:
        outcome = "timeout" if isinstance(error, requests.Timeout) else "unknown"
        gateway._log_request(started, error=error, outcome=outcome, **fields)
        raise
    gateway._log_request(started, status_code=response.status_code, **fields)
    if response.status_code not in ((200, 201) if post else (200,)):
        raise requests.HTTPError(response=response)
    return response


def require(condition):
    if not condition:
        raise ValueError("provider response mismatch")


def receipt(topup, route, *, params=None):
    data = request(topup, "verify", route, params=params).json(parse_float=Decimal)
    require(isinstance(data, dict) and data.get("provider", topup.provider) == topup.provider)
    return data


class CheckoutProvider(TopUpProvider):
    """A successful create never authorizes a credit. Only a matched GET can do that."""

    @abstractmethod
    def create(self, topup):
        """Return the provider reference and initial status."""

    @abstractmethod
    def lookup(self, topup):
        """Validate the receipt and return the reference, provider status and outcome."""

    def submit(self, topup):
        return self._contact(topup, submit=True)

    def verify(self, topup):
        return self._contact(topup, submit=False)

    def _contact(self, topup, *, submit):
        name = topup.provider_name
        try:
            if submit:
                reference, status = self.create(topup)
                outcome = "submitted"
            else:
                reference, status, outcome = self.lookup(topup)
            require(not topup.provider_reference or topup.provider_reference == reference)
        except requests.Timeout:
            return gateway.Result("unknown", f"Таймаут · {name}")
        except requests.HTTPError as error:
            code = error.response.status_code
            if not submit and code == 404 and not topup.provider_reference:
                return gateway.Result("missing", f"{name} · операция не найдена")
            return gateway.Result("unknown", f"{name} · HTTP {code}")
        except requests.RequestException:
            return gateway.Result("unknown", f"Ошибка связи с {name}")
        except (KeyError, TypeError, ValueError, AttributeError):
            return gateway.Result("unknown", f"{name} · расхождение реквизитов или статуса")
        description = {"submitted": "Заявка принята", "waiting": "Ожидаем подтверждение",
                       "succeeded": "Поступление подтверждено", "declined": "Отказ подтверждён"}[outcome]
        return gateway.Result(outcome, f"{name} · {description} · {status}",
                              provider_reference=reference, provider_status=status)


class PayPal(CheckoutProvider):
    def create(self, topup):
        identifier = str(topup.pk)
        unit = {"reference_id": identifier, "amount": {"value": money(topup), "currency_code": topup.currency}}
        data = request(topup, "submit", PAYPAL_ORDERS, headers={"PayPal-Request-Id": identifier},
                       json={"intent": "CAPTURE", "purchase_units": [unit]}).json()
        require(data["status"] == "CREATED" and data["purchase_units"] == [unit])
        require(re.fullmatch("[A-Z0-9]{17}", data["id"]))
        return data["id"], data["status"]

    def lookup(self, topup):
        route = PAYPAL_ORDERS + ("/{id}" if topup.provider_reference else "")
        params = None if topup.provider_reference else {"reference_id": str(topup.pk)}
        data = receipt(topup, route, params=params)
        unit, = data["purchase_units"]
        expected = {"value": money(topup), "currency_code": topup.currency}
        require(re.fullmatch("[A-Z0-9]{17}", data["id"]) and data["intent"] == "CAPTURE"
                and unit["reference_id"] == str(topup.pk) and unit["amount"] == expected)
        if data["status"] in ("CREATED", "APPROVED", "PAYER_ACTION_REQUIRED"):
            return data["id"], data["status"], "waiting"
        # A completed order can contain a declined capture.
        capture, = unit["payments"]["captures"]
        require(data["status"] == "COMPLETED" and capture["amount"] == expected and capture["final_capture"] is True
                and re.fullmatch("[A-Z0-9]{17}", capture["id"]))
        status = capture["status"]
        return data["id"], status, {"COMPLETED": "succeeded", "DECLINED": "declined", "PENDING": "waiting"}[status]


class Wise(CheckoutProvider):
    def create(self, topup):
        identifier = str(topup.pk)
        quote = request(topup, "quote", WISE_QUOTES, headers={"X-External-Correlation-Id": identifier}, json={
            "sourceCurrency": topup.currency, "targetCurrency": topup.currency, "targetAmount": topup.amount / 100,
        }).json(parse_float=Decimal)
        require(quote["sourceCurrency"] == quote["targetCurrency"] == topup.currency
                and type(quote["targetAmount"]) in (int, Decimal)
                and quote["targetAmount"] == Decimal(money(topup)))
        data = request(topup, "submit", WISE_TRANSFERS, json={
            "customerTransactionId": identifier, "targetAccount": 1, "quoteUuid": str(uuid.UUID(quote["id"])),
        }).json(parse_float=Decimal)
        return self._receipt(topup, data)

    def _receipt(self, topup, data):
        require(type(data["id"]) is int and 0 < data["id"] < 2**63
                and data["customerTransactionId"] == str(topup.pk)
                and type(data["targetAccount"]) is int and data["targetAccount"] == 1
                and data["targetCurrency"] == topup.currency and type(data["targetValue"]) in (Decimal, int)
                and data["targetValue"] == Decimal(money(topup)))
        require(data["status"] in ("incoming_payment_waiting", "processing", "funds_converted",
                                   "outgoing_payment_sent", "cancelled", "funds_refunded"))
        return str(data["id"]), data["status"]

    def lookup(self, topup):
        route = WISE_TRANSFERS + ("/{id}" if topup.provider_reference else "")
        params = None if topup.provider_reference else {"customerTransactionId": str(topup.pk)}
        data = receipt(topup, route, params=params)
        reference, status = self._receipt(topup, data)
        outcome = {"outgoing_payment_sent": "succeeded", "cancelled": "declined", "funds_refunded": "declined"}
        return reference, status, outcome.get(status, "waiting")


class Skrill(CheckoutProvider):
    def create(self, topup):
        response = request(topup, "submit", SKRILL_CHECKOUT, data={
            "pay_to_email": "merchant@example.invalid", "prepare_only": "1", "transaction_id": str(topup.pk),
            "amount": money(topup), "currency": topup.currency,
        })
        require(re.fullmatch("[0-9a-f]{32}", response.text))
        # Session IDs are private. Query by the original merchant transaction instead.
        return "", "0"

    def lookup(self, topup):
        data = receipt(topup, SKRILL_QUERY, params={"action": "status_trn", "trn_id": str(topup.pk)})
        require(data["transaction_id"] == str(topup.pk) and re.fullmatch("[0-9]{1,32}", data["mb_transaction_id"])
                and data["mb_amount"] == money(topup) and data["mb_currency"] == topup.currency
                and type(data["status"]) is int)
        outcome = {2: "succeeded", 0: "waiting", -1: "declined", -2: "declined"}[data["status"]]
        return data["mb_transaction_id"], str(data["status"]), outcome


_MOCK_CRYPTO = MockTopUpProvider("crypto")
_PROVIDERS: dict[str, TopUpProvider] = {
    DEFAULT_TOPUP_PROVIDER: MockTopUpProvider(DEFAULT_TOPUP_PROVIDER),
    "skrill": Skrill(), "wise": Wise(), "paypal": PayPal(), "crypto": CryptoTopUpProvider(),
}


def get_topup_provider(code: str, *, legacy_crypto=False) -> TopUpProvider:
    if code == "crypto" and legacy_crypto:
        return _MOCK_CRYPTO
    return _PROVIDERS[code]
