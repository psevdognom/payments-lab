from django.core.management.base import BaseCommand, CommandError

from payments import balances
from payments.management.messages import CommandErrors, CommandText
from payments.models import CURRENCIES, Profile, Role


class Command(BaseCommand):
    help = CommandText.FUND_ACCOUNT

    def add_arguments(self, parser):
        parser.add_argument("buyer_username")
        parser.add_argument("currency", choices=CURRENCIES)
        parser.add_argument("amount_minor", type=int)

    def handle(self, *args, **options):
        try:
            buyer = Profile.objects.get(
                role=Role.BUYER, user__username=options["buyer_username"]
            )
        except Profile.DoesNotExist as error:
            raise CommandError(CommandErrors.BUYER_NOT_FOUND) from error
        currency = options["currency"]
        try:
            available = balances.fund(buyer, currency, options["amount_minor"])
        except ValueError as error:
            raise CommandError(str(error)) from error
        self.stdout.write(
            CommandText.BALANCE.format(
                username=options["buyer_username"],
                currency=currency,
                available=available,
            )
        )
