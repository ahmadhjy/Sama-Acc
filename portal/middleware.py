from django.shortcuts import redirect
from django.urls import reverse

from portal.access import is_portal_user, is_staff_user

_PORTAL_PREFIX = "/portal/"
_SAFE_PREFIXES = (
    "/static/",
    "/favicon.ico",
)


def _is_portal_path(path):
    return path == "/portal" or path.startswith(_PORTAL_PREFIX)


def _is_portal_login(path):
    return path.rstrip("/") == "/portal/login"


class ClientPortalIsolationMiddleware:
    """Keep client-portal users inside /portal/ and staff users out of it."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path
        user = getattr(request, "user", None)

        if any(path.startswith(prefix) for prefix in _SAFE_PREFIXES):
            return self.get_response(request)

        if user and is_portal_user(user):
            if _is_portal_path(path):
                return self.get_response(request)
            return redirect("portal:home")

        if _is_portal_path(path):
            if _is_portal_login(path):
                if user and user.is_authenticated and is_staff_user(user):
                    return redirect("accounts_core:dashboard")
                if user and user.is_authenticated and not is_portal_user(user):
                    return redirect("accounts_core:dashboard")
                return self.get_response(request)
            if not user or not user.is_authenticated:
                login_url = reverse("portal:login")
                return redirect(f"{login_url}?next={path}")
            if not is_portal_user(user):
                return redirect("accounts_core:dashboard")

        return self.get_response(request)
