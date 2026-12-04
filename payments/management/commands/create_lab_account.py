from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from payments.lab_accounts import ensure_account
from payments.models import ARCHIVE_USERNAME, Profile, Role


class Command(BaseCommand):
    help = "Создаёт аккаунт покупателя или мерчанта и выдаёт пароль для входа"

    def add_arguments(self, parser):
        parser.add_argument("username")
        parser.add_argument("role", choices=[Role.BUYER, Role.MERCHANT])
        parser.add_argument("display_name")

    def handle(self, *args, **options):
        username = options["username"]
        display_name = options["display_name"].strip()
        if username == ARCHIVE_USERNAME or username.startswith(("demo-buyer-", "demo-merchant-")):
            raise CommandError("Это имя для входа зарезервировано стендом")
        try:
            get_user_model()._meta.get_field("username").clean(username, None)
            Profile._meta.get_field("display_name").clean(display_name, None)
            profile, password = ensure_account(username, options["role"], display_name)
        except (ValidationError, ValueError) as error:
            raise CommandError(str(error)) from error
        if password is None:
            raise CommandError("Аккаунт уже существует. Для смены пароля используйте changepassword.")
        self.stdout.write(f"{username} {password} {profile.pk}")
