import random
import time
from decimal import Decimal
from uuid import uuid4

from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections, connection, transaction

from payments import services
from payments.lab_accounts import ensure_account
from payments.management.messages import CommandErrors, CommandText
from payments.models import AccountBalance, CURRENCIES, Profile, Role, Scenario


def merchants():
    return Profile.objects.select_related("user").filter(
        role=Role.MERCHANT, user__is_active=True
    )


@transaction.atomic
def random_payment():
    # Keep the available amount stable until create_payment reserves the funds.
    balance = (
        AccountBalance.objects.select_related("profile__user")
        .select_for_update(of=("self",))
        .filter(
            profile__role=Role.BUYER,
            profile__user__is_active=True,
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
    payment, _ = services.create_payment(
        key=f"lab-payment:{uuid4().hex}",
        buyer=balance.profile,
        merchant=merchant,
        amount=random.randint(1, min(balance.available, 10**12)),
        currency=balance.currency,
        scenario=Scenario.SUCCESS,
    )
    return payment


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
                if not connection.in_atomic_block:
                    close_old_connections()
                started = time.monotonic()
                payment = random_payment()
                if payment is None:
                    if not waiting:
                        self.stdout.write(CommandText.WAIT_FOR_FUNDS)
                    waiting = True
                    time.sleep(5)
                    continue
                waiting = False
                created += 1
                self.stdout.write(
                    CommandText.PAYMENT_CREATED.format(
                        buyer=payment.buyer.user.username,
                        merchant=payment.merchant.user.username,
                        amount=Decimal(payment.amount) / 100,
                        currency=payment.currency,
                        id=payment.pk,
                    )
                )
                if created != count:
                    delay = random.uniform(20, 30) - (time.monotonic() - started)
                    time.sleep(max(0, delay))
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
