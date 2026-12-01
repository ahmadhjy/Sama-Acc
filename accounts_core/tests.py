from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from accounts_core.export_names import export_filename, export_period_suffix, slugify_filename_part
from accounts_core.models import CustomEmployeeRole, Employee


class ExportFilenameTests(TestCase):
    def test_slugify_strips_unsafe_chars(self):
        self.assertEqual(slugify_filename_part("Acme Corp. (UK)"), "Acme_Corp_UK")

    def test_export_filename_joins_parts(self):
        name = export_filename("Statement", "Client A", "C0001", "2025")
        self.assertEqual(name, "Statement_Client_A_C0001_2025.pdf")

    def test_export_period_suffix_full_year(self):
        self.assertEqual(
            export_period_suffix(date(2025, 1, 1), date(2025, 12, 31)),
            "2025",
        )

    def test_export_period_suffix_range(self):
        self.assertEqual(
            export_period_suffix(date(2025, 3, 1), date(2025, 3, 31)),
            "2025-03-01_to_2025-03-31",
        )


class EmployeeRoleTests(TestCase):
    def test_new_roles_can_be_added_on_create_and_edit_and_reused(self):
        self.client.force_login(get_user_model().objects.create_user(username="employee-editor"))
        add_employee = reverse("accounts_core:employee_create")
        response = self.client.post(add_employee, {
            "first_name": "Maya",
            "role": Employee.EmployeeRole.SALES,
            "new_role_name": " Customer Service Manager ",
        })
        self.assertEqual(response.status_code, 302)
        employee = Employee.objects.get(first_name="Maya")
        self.assertEqual(employee.get_role_display(), "Customer Service Manager")

        edit_employee = reverse("accounts_core:employee_edit", args=[employee.pk])
        response = self.client.post(edit_employee, {
            "first_name": employee.first_name,
            "role": employee.role,
            "new_role_name": "Operations",
        })
        self.assertEqual(response.status_code, 302)
        employee.refresh_from_db()
        self.assertEqual(employee.role, "Operations")
        self.assertContains(self.client.get(add_employee), "Customer Service Manager")

        response = self.client.post(edit_employee, {
            "first_name": employee.first_name,
            "role": employee.role,
            "new_role_name": "customer service manager",
        })
        self.assertEqual(response.status_code, 302)
        employee.refresh_from_db()
        self.assertEqual(employee.role, "Customer Service Manager")
        self.assertEqual(CustomEmployeeRole.objects.count(), 2)

        response = self.client.post(edit_employee, {
            "first_name": employee.first_name,
            "role": Employee.EmployeeRole.ACCOUNTING,
        })
        self.assertEqual(response.status_code, 302)
        employee.refresh_from_db()
        self.assertEqual(employee.role, Employee.EmployeeRole.ACCOUNTING)
        self.assertEqual(employee.get_role_display(), "Accounting")

    def test_admin_can_add_a_role(self):
        self.client.force_login(get_user_model().objects.create_superuser(username="employee-admin"))
        response = self.client.post(reverse("admin:accounts_core_employee_add"), {
            "name": "Karim",
            "monthly_salary": "0",
            "role": Employee.EmployeeRole.SALES,
            "new_role_name": "Reservations",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Employee.objects.get(name="Karim").role, "Reservations")
        self.assertContains(self.client.get(reverse("accounts_core:employee_create")), "Reservations")
