from dataclasses import dataclass

import requests
from django.conf import settings


@dataclass(frozen=True)
class Result:
    outcome: str
    reason: str
    delay: int = 2


def contact(payment, action):
    endpoint = f"{settings.PSP_URL}/charges/{payment.pk}"
    try:
        if action == "charge":
            response = requests.post(endpoint, json={
                "amount": payment.amount, "currency": payment.currency, "scenario": payment.scenario,
            }, timeout=(1, 1.5))
        else:
            response = requests.get(endpoint, timeout=(1, 1.5))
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
        return Result("unknown", "Неожиданный ответ PSP")
    except requests.Timeout:
        return Result("unknown", "Таймаут PSP")
    except (requests.RequestException, ValueError, AttributeError):
        return Result("unknown", "Ошибка связи или формата PSP")
