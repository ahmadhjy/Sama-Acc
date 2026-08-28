from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import transaction

from accounts_core.models import UserProfile
from portal.access import client_portal_group

User = get_user_model()


def portal_username_for(client):
    return (client.client_code or "").strip()


def portal_account_status(client):
    profile = getattr(client, "portal_profile", None)
    user = profile.user if profile else None
    return {
        "enabled": bool(profile and profile.is_client_portal and user and user.is_active),
        "username": portal_username_for(client),
        "user": user,
    }


def sync_portal_account(client, *, enabled, password=""):
    """
    Create, update, or disable the portal login for a client.

    Username is always the client code (account number).
    Returns a list of error strings (empty on success).
    """
    username = portal_username_for(client)
    if enabled and not username:
        return ["Set a client code before enabling portal access."]
    password = (password or "").strip()
    if password:
        try:
            validate_password(password)
        except ValidationError as exc:
            return list(exc.messages)

    profile = getattr(client, "portal_profile", None)
    user = profile.user if profile else None

    if enabled and user is None and not password:
        return ["Set a password to enable portal access."]

    with transaction.atomic():
        if not enabled:
            if user:
                user.is_active = False
                user.save(update_fields=["is_active"])
            if profile:
                profile.is_client_portal = True
                profile.save(update_fields=["is_client_portal", "client"])
            return []

        taken = User.objects.filter(username__iexact=username)
        if user:
            taken = taken.exclude(pk=user.pk)
        if taken.exists():
            return [f'Username "{username}" is already used by another login. Change the client code.']

        if user is None:
            user = User.objects.create_user(username=username, password=password, is_staff=False)
            user.is_superuser = False
            user.is_staff = False
            user.save(update_fields=["is_staff", "is_superuser"])
            profile, _ = UserProfile.objects.get_or_create(user=user)
        else:
            user.username = username
            user.is_active = True
            user.is_staff = False
            user.is_superuser = False
            if password:
                user.set_password(password)
            user.save()
            profile, _ = UserProfile.objects.get_or_create(user=user)

        profile.is_client_portal = True
        profile.is_main_accountant = False
        profile.client = client
        profile.save(update_fields=["is_client_portal", "is_main_accountant", "client"])
        user.groups.add(client_portal_group())
    return []
