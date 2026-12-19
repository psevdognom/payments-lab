from secrets import token_urlsafe

from django.contrib.auth import get_user_model
from django.db import transaction

from .errors import Errors
from .models import Profile


def set_generated_password(user):
    password = token_urlsafe(18)
    user.set_password(password)
    user.save(update_fields=["password"])
    return password


@transaction.atomic
def ensure_account(username, role, display_name):
    user, created = (
        get_user_model().objects.select_for_update().get_or_create(username=username)
    )
    if created:
        profile = Profile.objects.create(
            user=user, role=role, display_name=display_name
        )
        return profile, set_generated_password(user)
    profile = Profile.objects.filter(user=user, role=role).first()
    if profile is None:
        raise ValueError(Errors.USERNAME_TAKEN.format(username=username))
    return profile, None
