import time

import requests
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Prefetch

from payments import balances, services
from payments.lab_accounts import ensure_account, set_generated_password
from payments.models import ARCHIVE_USERNAME, CURRENCIES, Job, Payment, Profile, Role, Scenario, State


BATCH_PREFIX = "lab-demo-v1:"
SUCCESS_SCENARIOS = (Scenario.SUCCESS, Scenario.TIMEOUT, Scenario.ERROR, Scenario.LIMIT, Scenario.DUPLICATE)


def demo_orders(buyers, merchants):
    for pair in range(10):
        for slot in range(10):
            index = pair * 10 + slot
            scenario = Scenario.DECLINE if slot < 2 else SUCCESS_SCENARIOS[(pair * 8 + slot - 2) % 5]
            yield {
                "key": f"{BATCH_PREFIX}{index + 1:03}", "amount": 12500 + index * 173,
                "currency": CURRENCIES[index % len(CURRENCIES)], "scenario": scenario,
                "buyer": buyers[pair // 2], "merchant": merchants[pair % 2],
            }


class Command(BaseCommand):
    help = "Проводит 100 тестовых платежей через Mock PSP и проверяет результаты"

    def add_arguments(self, parser):
        parser.add_argument("--timeout", type=int, default=240, help="Время ожидания результатов в секундах")
        parser.add_argument("--accounts-only", action="store_true", help="Создаёт аккаунты без отправки платежей")

    def handle(self, *args, **options):
        if options["timeout"] < 1:
            raise CommandError("Время ожидания должно быть положительным")
        try:
            buyers = [self.account(f"demo-buyer-{i}", Role.BUYER, f"Демо-покупатель {i}") for i in range(1, 6)]
            merchants = [self.account(f"demo-merchant-{i}", Role.MERCHANT, f"Демо-магазин {i}") for i in range(1, 3)]
        except ValueError as error:
            raise CommandError(str(error)) from error
        self.activate_archive()
        if options["accounts_only"]:
            return

        pending = set()
        created_count = 0
        try:
            for order in demo_orders(buyers, merchants):
                payment, created = services.create_payment(**order)
                pending.add(payment.pk)
                created_count += created
        except services.Conflict as error:
            raise CommandError(f"Параметры тестового платежа {order['key']} изменились: {error}") from error
        except balances.InsufficientFunds as error:
            buyer = order["buyer"].user.username
            currency = order["currency"]
            raise CommandError(f"{order['key']}: пополните баланс через fund_lab_account {buyer} {currency} <сумма>") from error
        self.stdout.write(f"Новых платежей: {created_count}. Размер партии: {len(pending)}.")
        self.wait_for_payments(pending, options["timeout"])
        self.stdout.write(self.style.SUCCESS("Оплачено: 80. Отклонено: 20. Реестр PSP и аудит проверены."))

    def account(self, username, role, name):
        profile, password = ensure_account(username, role, name)
        if password is not None:
            self.stdout.write(f"{username} {password} {profile.pk}")
        return profile

    def activate_archive(self):
        with transaction.atomic():
            archive = Profile.objects.select_for_update().select_related("user").filter(role=Role.ARCHIVE).first()
            if archive is None or archive.user.has_usable_password():
                return
            password = set_generated_password(archive.user)
        self.stdout.write(f"{ARCHIVE_USERNAME} {password} {archive.pk}")

    def wait_for_payments(self, pending, timeout):
        deadline = time.monotonic() + timeout
        with requests.Session() as session:
            while pending and time.monotonic() < deadline:
                rows = Payment.objects.filter(pk__in=pending, state__in=services.FINAL).prefetch_related(
                    "receipt_set",
                    Prefetch("job_set", queryset=Job.objects.filter(kind="audit", done=False), to_attr="pending_audit"),
                )
                for payment in rows:
                    if time.monotonic() >= deadline:
                        break
                    if self.verify_completed(payment, session):
                        pending.remove(payment.pk)
                if pending:
                    time.sleep(min(0.6, max(0, deadline - time.monotonic())))
        if pending:
            raise CommandError(f"Истекло время ожидания ({len(pending)}): {', '.join(sorted(map(str, pending)))}")

    def verify_completed(self, payment, session):
        expected = State.DECLINED if payment.scenario == Scenario.DECLINE else State.SUCCEEDED
        if payment.state != expected:
            raise CommandError(f"{payment.pk}: ожидался {expected}, получен {payment.state}")
        if payment.pending_audit:
            return False
        if payment.scenario == Scenario.DUPLICATE:
            deliveries = [receipt.deliveries for receipt in payment.receipt_set.all()]
            if deliveries in ([], [1]):
                return False
            if deliveries != [2]:
                raise CommandError(f"{payment.pk}: неожиданные квитанции webhook {deliveries}")
        if payment.scenario in (Scenario.TIMEOUT, Scenario.ERROR) and not payment.checks:
            raise CommandError(f"{payment.pk}: отсутствует сверка")
        posts = 2 if payment.scenario in (Scenario.ERROR, Scenario.LIMIT) else 1
        try:
            response = session.get(f"{settings.PSP_URL}/charges/{payment.pk}", timeout=3)
            response.raise_for_status()
            ledger = response.json()
        except (requests.RequestException, ValueError) as error:
            raise CommandError(f"{payment.pk}: реестр PSP недоступен: {error}") from error
        if (ledger["posts"], ledger["debits"], payment.charges) != (posts, int(expected == State.SUCCEEDED), posts):
            raise CommandError(f"{payment.pk}: расходятся счётчики платежа и реестра PSP")
        return True
