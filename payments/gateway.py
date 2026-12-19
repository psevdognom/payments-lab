import logging
from dataclasses import dataclass, field
from time import monotonic

import requests
from django.conf import settings

from infrastructure.observability import log_event

from . import flow
from .provider_codes import DEFAULT_TOPUP_PROVIDER

log = logging.getLogger(__name__)


def _start_request(fields, method, route, **payload):
    source = "web" if fields["action"] == "transfer" else "worker"
    flow.record(fields, source, "psp", "psp_request", "active", method=method, route=route,
                kind=fields["action"], **payload)
    return monotonic()


def _log_request(started, *, status_code=None, error=None, **fields):
    level = logging.WARNING if error or status_code == 429 or (status_code and status_code >= 500) else logging.INFO
    target = "web" if fields["action"] == "transfer" else "worker"
    flow.record(fields, "psp", target, "psp_result", "error" if error or status_code >= 400 else "ok",
                status_code=status_code, duration_ms=round((monotonic() - started) * 1000),
                provider=fields.get("provider"), provider_reference=fields.get("provider_reference"),
                provider_status=fields.get("provider_status"),
                kind=fields["action"], result=fields.get("outcome"), error_type=type(error).__name__ if error else None)
    log_event(log, level, "psp_request", "PSP request completed", status_code=status_code,
              error_type=type(error).__name__ if error else None,
              duration_ms=round((monotonic() - started) * 1000), **fields)


@dataclass(frozen=True)
class Result:
    outcome: str
    reason: str
    delay: int = 2
    provider_reference: str = field(default="", kw_only=True)
    provider_status: str = field(default="", kw_only=True)


def contact(payment, action):
    endpoint = f"{settings.PSP_URL}/charges/{payment.pk}"
    fields = {"payment_id": str(payment.pk), "action": action, "generation": payment.generation}
    started = _start_request(fields, "POST" if action == "charge" else "GET", "/charges/{payment_id}",
                             amount=payment.amount, currency=payment.currency, scenario=payment.scenario)
    try:
        if action == "charge":
            response = requests.post(endpoint, json={
                "amount": payment.amount, "currency": payment.currency, "scenario": payment.scenario,
            }, timeout=(1, 1.5))
        else:
            response = requests.get(endpoint, timeout=(1, 1.5))
        _log_request(started, status_code=response.status_code, **fields)
        if response.status_code == 404 and action != "charge":
            return Result("missing", "PSP не нашёл списание")
        if response.status_code == 429:
            header = response.headers.get("Retry-After", "")
            delay = int(header) if header.isascii() and header.isdigit() and len(header) < 8 else 5
            return Result("limited", "PSP 429", max(1, delay))
        if response.status_code >= 500:
            return Result("unknown", f"PSP {response.status_code}")
        if response.status_code in (200, 402):
            data = response.json()
            if (data.get("payment_id") == str(payment.pk) and data.get("amount") == payment.amount
                    and data.get("currency") == payment.currency and data.get("state") in ("succeeded", "declined")):
                return Result(data["state"], f"PSP HTTP {response.status_code}")
        log_event(log, logging.WARNING, "psp_unexpected_response", "Unexpected payment response from PSP",
                  status_code=response.status_code, **fields)
        return Result("unknown", "Неожиданный ответ PSP")
    except requests.Timeout as error:
        _log_request(started, error=error, outcome="timeout", **fields)
        return Result("unknown", "Таймаут PSP")
    except (requests.RequestException, ValueError, AttributeError) as error:
        _log_request(started, error=error, outcome="unknown", **fields)
        return Result("unknown", "Ошибка связи или формата PSP")


def submit_topup(topup, *, provider):
    endpoint = f"{settings.PSP_URL}/topups/{topup.pk}"
    fields = {"topup_id": str(topup.pk), "action": "submit", "provider": provider}
    started = _start_request(fields, "POST", "/topups/{topup_id}", provider=provider,
                             amount=topup.amount, currency=topup.currency, scenario=topup.scenario,
                             idempotency="topup_id")
    try:
        response = requests.post(
            endpoint,
            json={
                "amount": topup.amount, "currency": topup.currency, "scenario": topup.scenario, "provider": provider,
            },
            headers={"Idempotency-Key": str(topup.pk)}, timeout=(1, 1.5), allow_redirects=False,
        )
        _log_request(started, status_code=response.status_code, **fields)
        return f"Отправка в PSP · HTTP {response.status_code}"
    except requests.Timeout as error:
        _log_request(started, error=error, outcome="timeout", **fields)
        return "Таймаут отправки в PSP"
    except requests.RequestException as error:
        _log_request(started, error=error, outcome="unknown", **fields)
        return "Ошибка отправки в PSP"


def verify_topup(topup, *, provider):
    endpoint = f"{settings.PSP_URL}/topups/{topup.pk}"
    fields = {"topup_id": str(topup.pk), "action": "verify", "provider": provider}
    started = _start_request(fields, "GET", "/topups/{topup_id}", provider=provider)
    try:
        response = requests.get(endpoint, timeout=(1, 1.5), allow_redirects=False)
        _log_request(started, status_code=response.status_code, **fields)
        if response.status_code == 404:
            return Result("missing", "PSP ещё не нашёл пополнение")
        if response.status_code != 200:
            return Result("unknown", f"Сверка PSP · HTTP {response.status_code}")
        data = response.json()
    except requests.Timeout as error:
        _log_request(started, error=error, outcome="timeout", **fields)
        return Result("unknown", "Таймаут сверки PSP")
    except (requests.RequestException, ValueError) as error:
        _log_request(started, error=error, outcome="unknown", **fields)
        return Result("unknown", "Ошибка связи или формата PSP")

    if not isinstance(data, dict) or (
        data.get("topup_id") != str(topup.pk)
        or type(data.get("amount")) is not int
        or data["amount"] != topup.amount
        or data.get("currency") != topup.currency
        or data.get("provider", DEFAULT_TOPUP_PROVIDER) != provider
        or data.get("state") not in ("succeeded", "declined")
    ):
        log_event(log, logging.WARNING, "psp_unexpected_response", "Unexpected top-up response from PSP", **fields)
        return Result("unknown", "Расхождение реквизитов или статуса PSP")
    reason = "PSP подтвердил поступление" if data["state"] == "succeeded" else "PSP подтвердил отказ"
    return Result(data["state"], reason)
