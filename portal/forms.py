from django import forms
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth import authenticate, get_user_model

from portal.access import is_portal_user

User = get_user_model()


class PortalAuthenticationForm(AuthenticationForm):
    error_messages = {
        **AuthenticationForm.error_messages,
        "invalid_login": "Please enter a valid account number and password.",
        "inactive": "This portal login is disabled. Please contact Sama Tours.",
        "not_portal": "This account is not a client portal login.",
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["username"].label = "Account number"
        self.fields["username"].widget.attrs.update(
            {
                "autocomplete": "username",
                "placeholder": "e.g. C-0001",
                "autofocus": True,
            }
        )
        self.fields["password"].widget.attrs.update(
            {
                "autocomplete": "current-password",
                "placeholder": "Password",
            }
        )

    def clean_username(self):
        return (self.cleaned_data.get("username") or "").strip()

    def clean(self):
        username = self.cleaned_data.get("username")
        password = self.cleaned_data.get("password")
        if username and password:
            match = User.objects.filter(username__iexact=username).first()
            lookup = match.username if match else username
            self.user_cache = authenticate(self.request, username=lookup, password=password)
            if self.user_cache is None:
                raise self.get_invalid_login_error()
            self.confirm_login_allowed(self.user_cache)
            if not is_portal_user(self.user_cache):
                raise forms.ValidationError(
                    self.error_messages["not_portal"],
                    code="not_portal",
                )
        return self.cleaned_data
