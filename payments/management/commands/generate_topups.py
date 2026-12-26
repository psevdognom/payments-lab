import random
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from decimal import Decimal
from threading import Event
from uuid import uuid4

from django.core.management.base import BaseCommand, CommandError

from payments import crypto
from payments.lab_accounts import ensure_account
from payments.management.generator import buyer_api, wait_for_next
from payments.management.messages import CommandErrors, CommandText
from payments.models import CURRENCIES, Role, Scenario
from payments.provider_codes import Provider


def random_order():
    provider = random.choice(tuple(Provider))
    order = {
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
        stop = Event()
        with ExitStack() as stack:
            try:
                buyers = [self.buyer(number) for number in range(1, 6)]
                clients = {
                    buyer: stack.enter_context(buyer_api(buyer)) for buyer in buyers
                }
                # A slow invoice must not delay the next order. Drain pending
                # transfers before closing the buyer sessions on --count.
                pool = stack.enter_context(ThreadPoolExecutor(max_workers=8))
                self.stdout.write(CommandText.TOPUP_RUNNING)
                while count is None or created < count:
                    started = time.monotonic()
                    buyer = random.choice(buyers)
                    api = clients[buyer]
                    topup = api(
                        "POST",
                        "/api/topups/",
                        json=random_order(),
                        key=f"lab-topup:{uuid4().hex}",
                    ).json()
                    created += 1
                    provider = topup["provider_name"]
                    if topup["provider"] == Provider.CRYPTO:
                        provider += (
                            " · " + crypto.NETWORK_LABELS[topup["crypto_network"]]
                        )
                        pool.submit(self.simulate_transfer, api, topup["id"], stop)
                    self.stdout.write(
                        CommandText.TOPUP_CREATED.format(
                            username=buyer.user.username,
                            amount=Decimal(topup["amount"]) / 100,
                            currency=topup["currency"],
                            provider=provider,
                            id=topup["id"],
                        )
                    )
                    if created != count:
                        wait_for_next(started)
            except KeyboardInterrupt:
                stop.set()
        self.stdout.write(CommandText.TOPUP_STOPPED.format(count=created))

    def buyer(self, number):
        username = f"demo-buyer-topup-{number}"
        try:
            profile, password = ensure_account(
                username, Role.BUYER, CommandText.TOPUP_BUYER.format(number=number)
            )
        except ValueError as error:
            raise CommandError(str(error)) from error
        if password:
            self.stdout.write(
                CommandText.NEW_BUYER.format(username=username, password=password)
            )
        return profile

    def simulate_transfer(self, api, topup_id, stop):
        path = f"/api/topups/{topup_id}/"
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                if stop.wait(1):
                    return
                invoice = api("GET", path).json()["crypto_invoice"]
                if invoice["expires_at"]:
                    transfer = {
                        field: invoice[field]
                        for field in ("asset", "network", "destination", "amount")
                    }
                    api("POST", path + "simulate-transfer/", json=transfer)
                    return
            self.stderr.write(CommandErrors.INVOICE_TIMEOUT.format(id=topup_id))
        except (CommandError, KeyError, ValueError, TypeError) as error:
            self.stderr.write(
                CommandErrors.TRANSFER_FAILED.format(id=topup_id, result=error)
            )
