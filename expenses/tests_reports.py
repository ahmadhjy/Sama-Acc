from datetime import date
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import parse_qs

from django.contrib.auth import get_user_model
from django.http import HttpResponse
from django.test import TestCase
from django.urls import reverse

from expenses.models import OperatingExpense
from purchases.models import ExpenseCategory


class OperatingExpenseReportTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="expense-reporter")
        self.client.force_login(self.user)
        self.rent = ExpenseCategory.objects.create(code="RENT", name="Office rent", is_active=False)
        self.utilities = ExpenseCategory.objects.create(code="UTIL", name="Utilities")
        self.report_date = date(2026, 7, 1)
        self.filters = {
            "date_from": "2026-07-01",
            "date_to": "2026-07-01",
            "category": str(self.rent.pk),
        }

    def expense(self, number, **kwargs):
        return OperatingExpense(
            expense_no=f"REPORT-{number}",
            **{
                "category": self.rent,
                "expense_date": self.report_date,
                "currency": "EUR",
                "amount": Decimal("3.000"),
                "amount_usd": Decimal("2.015"),
                "status": OperatingExpense.Status.POSTED,
                "description": "Office rental",
                **kwargs,
            },
        )

    def test_list_and_pdf_total_all_matching_posted_expenses(self):
        OperatingExpense.objects.bulk_create([
            *(self.expense(n) for n in range(501)),
            self.expense("previous", expense_date=date(2026, 6, 30)),
            self.expense("other-category", category=self.utilities),
            self.expense("other-description", description="Deposit"),
            self.expense("void", status=OperatingExpense.Status.VOIDED),
            self.expense("draft", status=OperatingExpense.Status.DRAFT),
        ])
        filters = {**self.filters, "q": "rental"}
        url = reverse("expenses:expense_list")
        response = self.client.get(url, filters)
        self.assertContains(response, "1,009.515 USD")
        self.assertEqual(len(response.context["expenses"]), 500)
        self.assertEqual(parse_qs(response.context["clear_category_query"]), {
            "date_from": ["2026-07-01"],
            "date_to": ["2026-07-01"],
            "q": ["rental"],
        })

        with patch.dict("sys.modules", {"weasyprint": None}), patch(
            "accounts_core.pdf_utils._reportlab_branded_pdf", return_value=HttpResponse()
        ) as render_pdf:
            self.client.get(url, {**filters, "format": "pdf"})
        pdf_context = render_pdf.call_args.args[1]
        self.assertEqual(pdf_context["pdf_stat_cards"][0]["value"], "1,009.515 USD")
        self.assertIn("Showing the 500 most recent matches", pdf_context["pdf_note"])

    def test_category_report_filters_posted_expenses(self):
        OperatingExpense.objects.bulk_create([
            self.expense("rent"),
            self.expense("utility", category=self.utilities),
            self.expense("void", status=OperatingExpense.Status.VOIDED),
        ])
        url = reverse("reporting:opex_by_category")
        response = self.client.get(url, self.filters)
        self.assertContains(response, f'value="{self.rent.pk}" selected')
        self.assertContains(response, "Clear category")
        self.assertEqual(response.context["rows"], [{
            "expense_category__code": self.rent.code,
            "expense_category__name": self.rent.name,
            "total": Decimal("2.015"),
        }])
