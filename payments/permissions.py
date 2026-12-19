from .models import Role


def is_lab_admin(user):
    return bool(
        user
        and user.is_authenticated
        and user.is_active
        and user.is_staff
        and user.is_superuser
    )


def is_buyer(user):
    profile = getattr(user, "profile", None)
    return bool(profile and profile.role == Role.BUYER and not is_lab_admin(user))


def is_merchant(user):
    profile = getattr(user, "profile", None)
    return bool(profile and profile.role == Role.MERCHANT and not is_lab_admin(user))
