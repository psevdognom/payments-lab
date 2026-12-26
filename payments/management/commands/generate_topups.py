import random
import time
from decimal import Decimal
from http import HTTPStatus
from uuid import uuid4

from django.core.management.base import BaseCommand, CommandError
from django.db import close_old_connections, connection

from payments import crypto, crypto_gateway, topups, wallet_activity
from payments.lab_accounts import ensure_account
from payments.management.messages import CommandErrors, CommandText
from payments.models import CURRENCIES, Role, Scenario, TopUp
from payments.provider_codes import Provider


def random_order(buyers):
    provider = random.choice(tuple(Provider))
    order = {
        "key": f"lab-topup:{uuid4().hex}",
        "buyer": random.choice(buyers),
        "amount": random.randint(1000, 50000),
        "currency": random.choice(CURRENCIES),
        "provider": provider,
        "scenario": Scenario.SUCCESS,
    }
    if provider == Provider.CRYPTO:
        asset = random.choice(tuple(crypto.NETWORKS_BY_ASSET))
        order.update(
            crypto_asset=asset,
            crypto_network=random.choice(crypto.NETWORKS_BY_ASSET[asset]),
        )
    return order


class Command(BaseCommand):
    help = CommandText.GENERATE_TOPUPS

    def add_arguments(self, parser):
        parser.add_argument("--count", type=int, help=CommandText.TOPUP_COUNT)

    def handle(self, *args, **options):
        count = options["count"]
        if count is not None and count < 1:
            raise CommandError(CommandErrors.INVALID_COUNT)
        created = 0
        try:
            buyers = [self.buyer(number) for number in range(1, 6)]
            self.stdout.write(CommandText.TOPUP_RUNNING)
            while count is None or created < count:
                if not connection.in_atomic_block:
                    close_old_connections()
                started = time.monotonic()
                topup, _ = topups.create_topup(**random_order(buyers))
                created += 1
                provider = topup.provider_name
                if topup.provider == Provider.CRYPTO:
                    provider += (
                        " · " + crypto.NETWORK_LABELS[topup.crypto_invoice.network]
                    )
                self.stdout.write(
                    CommandText.TOPUP_CREATED.format(
                        username=topup.buyer.user.username,
                        amount=Decimal(topup.amount) / 100,
                        currency=topup.currency,
                        provider=provider,
                        id=topup.pk,
                    )
                )
                if topup.provider == Provider.CRYPTO:
                    self.simulate_transfer(topup.pk)
                if created != count:
                    # Include time spent waiting for an invoice in the interval.
                    delay = random.uniform(20, 30) - (time.monotonic() - started)
                    time.sleep(max(0, delay))
        except KeyboardInterrupt:
            pass
        self.stdout.write(CommandText.TOPUP_STOPPED.format(count=created))

    def buyer(self, number):
        username = f"demo-buyer-topup-{number}"
        try:
            profile, password = ensure_account(
                username, Role.BUYER, CommandText.TOPUP_BUYER.format(number=number)
            )
        except ValueError as error:
            raise CommandError(str(error)) from error
        if not profile.user.is_active or profile.user.is_staff:
            raise CommandError(
                CommandErrors.INVALID_TEST_BUYER.format(username=username)
            )
        if password:
            self.stdout.write(
                CommandText.NEW_BUYER.format(username=username, password=password)
            )
        return profile

    def simulate_transfer(self, topup_id):
        # Only the worker can publish a valid invoice and credit the balance.
        for _ in range(15):
            time.sleep(1)
            topup = TopUp.objects.select_related("crypto_invoice", "buyer").get(
                pk=topup_id
            )
            invoice = topup.crypto_invoice
            if invoice.expires_at is not None:
                break
        else:
            self.stderr.write(CommandErrors.INVOICE_TIMEOUT.format(id=topup_id))
            return
        transfer = {
            "asset": invoice.asset,
            "network": invoice.network,
            "destination": invoice.destination,
            "units": str(int(invoice.units)),
        }
        status, result = crypto_gateway.send_transfer(topup, transfer)
        wallet_activity.record_transfer(topup, topup.buyer.user_id, status, result)
        if status not in (HTTPStatus.OK, HTTPStatus.CREATED):
            self.stderr.write(
                CommandErrors.TRANSFER_FAILED.format(id=topup_id, result=result)
            )
