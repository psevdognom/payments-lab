import random
import time
from decimal import Decimal
from http import HTTPStatus
from uuid import uuid4

from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections

from payments.errors import ErrorCode
from payments.lab_accounts import ensure_account
from payments.management.generator import APIError, buyer_api, wait_for_next
from payments.management.messages import CommandErrors, CommandText
from payments.models import AccountBalance, CURRENCIES, Profile, Role, Scenario


def merchants():
    return Profile.objects.select_related("user").filter(
        role=Role.MERCHANT, user__is_active=True
    )


def random_payment():
    # Only the HTTP server may lock and reserve funds.
    balance = (
        AccountBalance.objects.select_related("profile__user")
        .filter(
            profile__role=Role.BUYER,
            profile__user__is_active=True,
            profile__user__is_staff=False,
            profile__user__is_superuser=False,
            currency__in=CURRENCIES,
            available__gt=0,
        )
        .order_by("?")
        .first()
    )
    if balance is None:
        return None
    merchant = merchants().order_by("?").first()
    if merchant is None:
        raise CommandError(CommandErrors.NO_ACTIVE_MERCHANT)
    order = {
        "merchant_id": merchant.pk,
        "amount": random.randint(1, min(balance.available, 10**12)),
        "currency": balance.currency,
        "scenario": Scenario.SUCCESS,
    }
    with buyer_api(balance.profile) as api:
        payment = api(
            "POST", "/api/payments/", json=order, key=f"lab-payment:{uuid4().hex}"
        ).json()
    return CommandText.PAYMENT_CREATED.format(
        buyer=balance.profile.user.username,
        merchant=merchant.user.username,
        amount=Decimal(payment["amount"]) / 100,
        currency=payment["currency"],
        id=payment["id"],
    )


class Command(BaseCommand):
    help = CommandText.GENERATE_PAYMENTS

    def add_arguments(self, parser):
        parser.add_argument("--count", type=int, help=CommandText.PAYMENT_COUNT)

    def handle(self, *args, **options):
        count = options["count"]
        if count is not None and count < 1:
            raise CommandError(CommandErrors.INVALID_PAYMENT_COUNT)
        created = 0
        waiting = False
        try:
            if not merchants().exists():
                self.create_demo_merchants()
            self.stdout.write(CommandText.PAYMENT_RUNNING)
            while count is None or created < count:
                close_old_connections()
                started = time.monotonic()
                try:
                    message = random_payment()
                except APIError as error:
                    # Another request may have spent the selected balance.
                    if (
                        error.status != HTTPStatus.CONFLICT
                        or error.code != ErrorCode.INSUFFICIENT_FUNDS
                    ):
                        raise
                    message = None
                if message is None:
                    if not waiting:
                        self.stdout.write(CommandText.WAIT_FOR_FUNDS)
                    waiting = True
                else:
                    waiting = False
                    created += 1
                    self.stdout.write(message)
                if created != count:
                    wait_for_next(started)
        except KeyboardInterrupt:
            pass
        self.stdout.write(CommandText.PAYMENT_STOPPED.format(count=created))

    def create_demo_merchants(self):
        for number in (1, 2):
            username = f"demo-merchant-{number}"
            try:
                profile, password = ensure_account(
                    username,
                    Role.MERCHANT,
                    CommandText.DEMO_MERCHANT.format(number=number),
                )
            except ValueError as error:
                raise CommandError(str(error)) from error
            if password:
                self.stdout.write(
                    CommandText.CREDENTIALS.format(
                        username=username, password=password, profile_id=profile.pk
                    )
                )
        if not merchants().exists():
            raise CommandError(CommandErrors.NO_ACTIVE_MERCHANT)
