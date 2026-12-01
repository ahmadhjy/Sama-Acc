from decimal import Decimal

from django import forms
from django.db import transaction

from accounts_core.models import CustomEmployeeRole, Employee


class EmployeeRoleForm(forms.ModelForm):
    role = forms.ChoiceField(required=False)
    new_role_name = forms.CharField(
        label="Add a new role",
        max_length=100,
        required=False,
        help_text="Enter a role name to create and assign it when you save.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        roles = dict(Employee.EmployeeRole.choices)
        roles.update((name, name) for name in CustomEmployeeRole.objects.values_list("name", flat=True))
        if self.instance.role:
            roles.setdefault(self.instance.role, self.instance.get_role_display())
        self.fields["role"].choices = list(roles.items())

    def clean(self):
        data = super().clean()
        new_role = data.get("new_role_name")
        if new_role:
            built_in_roles = {label.casefold(): value for value, label in Employee.EmployeeRole.choices}
            data["role"] = built_in_roles.get(new_role.casefold(), new_role)
        elif "role" in data and not data["role"] and "new_role_name" in data:
            self.add_error("role", "Choose a role or enter a new role name.")
        return data

    def assign_new_role(self):
        employee = self.instance
        if self.cleaned_data["new_role_name"] and employee.role not in Employee.EmployeeRole.values:
            role, _ = CustomEmployeeRole.objects.get_or_create(
                name__iexact=employee.role, defaults={"name": employee.role}
            )
            employee.role = role.name

    def save(self, commit=True):
        employee = super().save(commit=False)
        if not commit:
            return employee
        with transaction.atomic():
            self.assign_new_role()
            employee.save()
            self.save_m2m()
        return employee


class EmployeeAdminForm(EmployeeRoleForm):
    class Meta:
        model = Employee
        fields = "__all__"


class EmployeeForm(EmployeeRoleForm):
    class Meta:
        model = Employee
        fields = [
            "first_name",
            "father_name",
            "last_name",
            "address",
            "passport_file",
            "monthly_salary",
            "role",
            "new_role_name",
            "start_date",
            "is_active",
        ]
        widgets = {
            "address": forms.Textarea(attrs={"rows": 2}),
            "start_date": forms.DateInput(attrs={"type": "date"}),
            "monthly_salary": forms.NumberInput(attrs={"step": "0.001", "min": "0"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["first_name"].label = "Name"
        self.fields["father_name"].label = "Father name"
        self.fields["last_name"].label = "Last name"
        self.fields["monthly_salary"].label = "Monthly salary (USD, reference only)"
        self.fields["monthly_salary"].required = False

    def clean_monthly_salary(self):
        val = self.cleaned_data.get("monthly_salary")
        if val in (None, ""):
            return Decimal("0.00")
        return val

    def clean(self):
        data = super().clean()
        if not (data.get("first_name") or "").strip():
            self.add_error("first_name", "Name is required.")
        return data
