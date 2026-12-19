import logging
from dataclasses import dataclass, field
from time import monotonic

import requests
from django.conf import settings

from infrastructure.observability import log_event

from . import flow
from .messages import ProviderText
from .provider_codes import DEFAULT_TOPUP_PROVIDER, Outcome, ProviderAction
from .statuses import JobKind

log = logging.getLogger(__name__)


def _start_request(fields, method, route, **payload):
    source = "web" if fields["action"] == ProviderAction.TRANSFER else "worker"
    flow.record(fields, source, "psp", "psp_request", "active", method=method, route=route,
                kind=fields["action"], **payload)
    return monotonic()


def _log_request(started, *, status_code=None, error=None, **fields):
    level = logging.WARNING if error or status_code == 429 or (status_code and status_code >= 500) else logging.INFO
    target = "web" if fields["action"] == ProviderAction.TRANSFER else "worker"
    flow.record(fields, "psp", target, "psp_result", "error" if error or status_code >= 400 else "ok",
                status_code=status_code, duration_ms=round((monotonic() - started) * 1000),
                provider=fields.get("provider"), provider_reference=fields.get("provider_reference"),
                kind=fields["action"], result=fields.get("outcome"), error_type=type(error).__name__ if error else None)
    log_event(log, level, "psp_request", "PSP request completed", status_code=status_code,
              error_type=type(error).__name__ if error else None,
              duration_ms=round((monotonic() - started) * 1000), **fields)


@dataclass(frozen=True)
class Result:
    outcome: Outcome
    reason: str
    delay: int = 2
    provider_reference: str = field(default="", kw_only=True)
    provider_status: str = field(default="", kw_only=True)


def contact(payment, action):
    endpoint = f"{settings.PSP_URL}/charges/{payment.pk}"
    fields = {"payment_id": str(payment.pk), "action": action, "generation": payment.generation}
    started = _start_request(fields, "POST" if action == JobKind.CHARGE else "GET", "/charges/{payment_id}",
                             amount=payment.amount, currency=payment.currency, scenario=payment.scenario)
    try:
        if action == JobKind.CHARGE:
            response = requests.post(endpoint, json={
                "amount": payment.amount, "currency": payment.currency, "scenario": payment.scenario,
            }, timeout=(1, 1.5))
        else:
            response = requests.get(endpoint, timeout=(1, 1.5))
        _log_request(started, status_code=response.status_code, **fields)
        if response.status_code == 404 and action != JobKind.CHARGE:
            return Result(Outcome.MISSING, ProviderText.CHARGE_MISSING)
        if response.status_code == 429:
            header = response.headers.get("Retry-After", "")
            delay = int(header) if header.isascii() and header.isdigit() and len(header) < 8 else 5
            return Result(Outcome.LIMITED, ProviderText.PSP_STATUS.format(code=response.status_code), max(1, delay))
        if response.status_code >= 500:
            return Result(Outcome.UNKNOWN, ProviderText.PSP_STATUS.format(code=response.status_code))
        if response.status_code in (200, 402):
            data = response.json()
            if (data.get("payment_id") == str(payment.pk) and data.get("amount") == payment.amount
                    and data.get("currency") == payment.currency
                    and data.get("state") in (Outcome.SUCCEEDED, Outcome.DECLINED)):
                return Result(Outcome(data["state"]), ProviderText.PSP_HTTP.format(code=response.status_code))
        log_event(log, logging.WARNING, "psp_unexpected_response", "Unexpected payment response from PSP",
                  status_code=response.status_code, **fields)
        return Result(Outcome.UNKNOWN, ProviderText.UNEXPECTED)
    except requests.Timeout as error:
        _log_request(started, error=error, outcome=Outcome.TIMEOUT, **fields)
        return Result(Outcome.UNKNOWN, ProviderText.PSP_TIMEOUT)
    except (requests.RequestException, ValueError, AttributeError) as error:
        _log_request(started, error=error, outcome=Outcome.UNKNOWN, **fields)
        return Result(Outcome.UNKNOWN, ProviderText.PSP_ERROR)


def submit_topup(topup, *, provider):
    endpoint = f"{settings.PSP_URL}/topups/{topup.pk}"
    fields = {"topup_id": str(topup.pk), "action": JobKind.SUBMIT, "provider": provider}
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
        return ProviderText.SUBMIT.format(code=response.status_code)
    except requests.Timeout as error:
        _log_request(started, error=error, outcome=Outcome.TIMEOUT, **fields)
        return ProviderText.SUBMIT_TIMEOUT
    except requests.RequestException as error:
        _log_request(started, error=error, outcome=Outcome.UNKNOWN, **fields)
        return ProviderText.SUBMIT_ERROR


def verify_topup(topup, *, provider):
    endpoint = f"{settings.PSP_URL}/topups/{topup.pk}"
    fields = {"topup_id": str(topup.pk), "action": JobKind.VERIFY, "provider": provider}
    started = _start_request(fields, "GET", "/topups/{topup_id}", provider=provider)
    try:
        response = requests.get(endpoint, timeout=(1, 1.5), allow_redirects=False)
        _log_request(started, status_code=response.status_code, **fields)
        if response.status_code == 404:
            return Result(Outcome.MISSING, ProviderText.TOPUP_MISSING)
        if response.status_code != 200:
            return Result(Outcome.UNKNOWN, ProviderText.VERIFY.format(code=response.status_code))
        data = response.json()
    except requests.Timeout as error:
        _log_request(started, error=error, outcome=Outcome.TIMEOUT, **fields)
        return Result(Outcome.UNKNOWN, ProviderText.VERIFY_TIMEOUT)
    except (requests.RequestException, ValueError) as error:
        _log_request(started, error=error, outcome=Outcome.UNKNOWN, **fields)
        return Result(Outcome.UNKNOWN, ProviderText.PSP_ERROR)

    if not isinstance(data, dict) or (
        data.get("topup_id") != str(topup.pk)
        or type(data.get("amount")) is not int
        or data["amount"] != topup.amount
        or data.get("currency") != topup.currency
        or data.get("provider", DEFAULT_TOPUP_PROVIDER) != provider
        or data.get("state") not in (Outcome.SUCCEEDED, Outcome.DECLINED)
    ):
        log_event(log, logging.WARNING, "psp_unexpected_response", "Unexpected top-up response from PSP", **fields)
        return Result(Outcome.UNKNOWN, ProviderText.PSP_MISMATCH)
    reason = ProviderText.CONFIRMED if data["state"] == Outcome.SUCCEEDED else ProviderText.DECLINED
    return Result(Outcome(data["state"]), reason)
