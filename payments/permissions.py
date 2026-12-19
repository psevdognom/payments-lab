
def is_merchant(user):
    profile = getattr(user, "profile", None)
    return bool(profile and profile.role == Role.MERCHANT and not is_lab_admin(user))
