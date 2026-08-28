from django.contrib.auth.models import Group

CLIENT_PORTAL_GROUP = "Client"


def get_profile(user):
    if not user or not getattr(user, "is_authenticated", False):
        return None
    profile = getattr(user, "profile", None)
    if profile is not None:
        return profile
    from accounts_core.models import UserProfile

    profile, _ = UserProfile.objects.get_or_create(user=user)
    return profile


def is_staff_user(user):
    return bool(user and (user.is_staff or user.is_superuser))


def is_portal_user(user):
    """True when this login must stay inside /portal/ and never see ERP screens."""
    if not user or not getattr(user, "is_authenticated", False):
        return False
    profile = get_profile(user)
    return bool(profile and profile.is_client_portal)


def portal_client_for(user):
    if not is_portal_user(user):
        return None
    profile = get_profile(user)
    return profile.client if profile else None


def client_portal_group():
    group, _ = Group.objects.get_or_create(name=CLIENT_PORTAL_GROUP)
    return group
