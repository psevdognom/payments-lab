import os
import time
import uuid
from getpass import getpass

import requests
from django.conf import settings
from django.core.cache import cache
from django.core.management.base import BaseCommand, CommandError

from payments.models import Profile, Role, Scenario
from payments.tasks import audit_client


class Command(BaseCommand):
    help = "Создаёт шесть тестовых платежей и проверяет весь стек"

    def add_arguments(self, parser):
        parser.add_argument("--buyer", default="demo-buyer-1")
        parser.add_argument("--merchant", default="demo-merchant-1")

    def handle(self, *args, **options):
        root = "http://web:8000"
        session = requests.Session()
        try:
            buyer = Profile.objects.get(user__username=options["buyer"], role=Role.BUYER)
            merchant = Profile.objects.get(user__username=options["merchant"], role=Role.MERCHANT)
        except Profile.DoesNotExist as error:
            raise CommandError("Укажите существующего покупателя и мерчанта") from error
        password = os.getenv("LAB_SMOKE_PASSWORD") or getpass(f"Пароль {buyer.user.username}: ")
        login = root + "/login/"
        session.get(login, timeout=5).raise_for_status()
        signed_in = session.post(login, data={
            "username": buyer.user.username, "password": password, "csrfmiddlewaretoken": session.cookies["csrftoken"],
        }, timeout=5)
        signed_in.raise_for_status()
        identity = session.get(root + "/api/session/", timeout=5)
        identity.raise_for_status()
        panel = session.get(root + "/api/panel/", timeout=5)
        panel.raise_for_status()
        if (identity.json()["account"]["id"] != buyer.pk or not panel.json()["can_create"]
                or cache.get(f"lab:payments:total:{buyer.pk}") is None):
            raise CommandError("Вход покупателя, панель или кэш счётчика недоступны")
        session.headers["X-CSRFToken"] = session.cookies["csrftoken"]
        payments = {}
        for scenario in Scenario.values:
            data = dict(amount=12500, currency="RUB", scenario=scenario, merchant_id=merchant.pk)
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
