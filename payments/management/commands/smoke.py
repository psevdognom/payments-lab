import time
import uuid

import requests
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from payments.models import Scenario
from payments.tasks import audit_client
from payments.views import cache


class Command(BaseCommand):
    help = "Создаёт шесть тестовых платежей и проверяет весь стек"

    def handle(self, *args, **options):
        root = "http://web:8000"
        session = requests.Session()
        panel = session.get(root, timeout=5)
        panel.raise_for_status()
        if "Управление платежами" not in panel.text or cache().get("lab:payments:total") is None:
            raise CommandError("Панель или кэш счётчика недоступны")
        payments = {}
        for scenario in Scenario.values:
            data = dict(amount=12500, currency="RUB", scenario=scenario)
            headers = {"Idempotency-Key": str(uuid.uuid4())}
            url = root + "/api/payments/"
            first = session.post(url, json=data, headers=headers, timeout=5)
            first.raise_for_status()
            replay = session.post(url, json=data, headers=headers, timeout=5)
            conflict = session.post(url, json={**data, "amount": 100}, headers=headers, timeout=5)
            payment_id = first.json()["id"]
            if (first.status_code, replay.status_code, replay.json()["id"], conflict.status_code) != (201, 200, payment_id, 409):
                raise CommandError("Нарушен контракт идемпотентности")
            payments[scenario] = payment_id
        end = time.monotonic() + 90
        while payments and time.monotonic() < end:
            for scenario, payment_id in list(payments.items()):
                view = session.get(f"{root}/api/payments/{payment_id}/", timeout=5).json()
                expected = "declined" if scenario == "decline" else "succeeded"
                if view["state"] != expected:
                    continue
                if scenario == "duplicate" and sum(hook["deliveries"] for hook in view["webhooks"]) < 2:
                    continue
                response = session.get(f"{settings.PSP_URL}/charges/{payment_id}", timeout=3)
                response.raise_for_status()
                ledger = response.json()
                posts = 2 if scenario in ("5xx", "rate_limit") else 1
                if ledger["debits"] != int(expected == "succeeded") or ledger["posts"] != posts:
                    raise CommandError(f"{scenario}: расходятся счётчики PSP {ledger}")
                if scenario in ("timeout", "5xx") and view["checks"] < 1:
                    raise CommandError(f"{scenario}: отсутствует сверка")
                if scenario == "duplicate" and len(view["webhooks"]) != 1:
                    raise CommandError("Повторный webhook не распознан")
                collection = audit_client().payments.audit
                if collection.count_documents({"payment_id": payment_id}) != len(view["history"]):
                    continue
                self.stdout.write(f"{scenario:12} {expected:10} POST={posts} debits={ledger['debits']} checks={view['checks']} id={payment_id}")
                del payments[scenario]
            if payments:
                time.sleep(0.6)
        if payments:
            raise CommandError(f"Истекло время ожидания: {payments}")
