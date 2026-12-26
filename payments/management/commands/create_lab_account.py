from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from payments.lab_accounts import ensure_account
from payments.management.messages import CommandErrors, CommandText
from payments.models import ARCHIVE_USERNAME, Profile, Role


class Command(BaseCommand):
    help = CommandText.CREATE_ACCOUNT

    def add_arguments(self, parser):
        parser.add_argument("username")
        parser.add_argument("role", choices=[Role.BUYER, Role.MERCHANT])
        parser.add_argument("display_name")

    def handle(self, *args, **options):
        username = options["username"]
        display_name = options["display_name"].strip()
        if username == ARCHIVE_USERNAME or username.startswith(
            ("demo-buyer-", "demo-merchant-", "topup-buyer-")
        ):
            raise CommandError(CommandErrors.RESERVED_USERNAME)
        try:
            get_user_model()._meta.get_field("username").clean(username, None)
            Profile._meta.get_field("display_name").clean(display_name, None)
            profile, password = ensure_account(username, options["role"], display_name)
        except (ValidationError, ValueError) as error:
            raise CommandError(str(error)) from error
        if password is None:
            raise CommandError(CommandErrors.ACCOUNT_EXISTS)
        self.stdout.write(
            CommandText.CREDENTIALS.format(
                username=username, password=password, profile_id=profile.pk
            )
        )
