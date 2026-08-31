from datetime import date
from decimal import Decimal

from django.core.files.base import ContentFile
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from accounts_core.models import Attachment, Client, Currency, Employee, Supplier, UserProfile
from catalog.models import Destination, ServiceType
from portal.accounts import sync_portal_account
from sales.models import SalesInvoice, SalesInvoiceAttachment, SalesInvoiceLine, SalesInvoiceScheduledPayment
from treasury.models import MoneyAccount, Payment

User = get_user_model()


class ClientPortalTests(TestCase):
    def setUp(self):
        Currency.objects.get_or_create(code="USD", defaults={"name": "US Dollar", "is_active": True, "sort_order": 0})
        self.staff = User.objects.create_user(username="staff", password="StaffPass123")
        self.client_obj = Client.objects.create(
            client_code="C-PORT1",
            name_en="Layla Haddad",
            phone="+96170000000",
        )
        self.other = Client.objects.create(
            client_code="C-PORT2",
            name_en="Other Client",
            phone="+96171111111",
        )
        errors = sync_portal_account(self.client_obj, enabled=True, password="PortalPass123")
        self.assertEqual(errors, [])
        self.portal_user = User.objects.get(username="C-PORT1")

        self.employee = Employee.objects.create(name="Emp A", role=Employee.EmployeeRole.SALES)
        self.service_type = ServiceType.objects.create(name="Ticket", code="TKT")
        self.destination = Destination.objects.create(name="Dubai")
        self.supplier = Supplier.objects.create(
            supplier_code="S-HIDE",
            name="HiddenSupplierXYZ",
            managing_number="+971500000000",
        )
        self.invoice = SalesInvoice.objects.create(
            invoice_no="INV-PORT-1",
            client=self.client_obj,
            sales_employee=self.employee,
            issue_date=date.today(),
            currency="USD",
            status=SalesInvoice.Status.POSTED,
            grand_total=Decimal("250.000"),
            grand_total_usd=Decimal("250.000"),
        )
        SalesInvoiceLine.objects.create(
            invoice=self.invoice,
            supplier=self.supplier,
            service_type=self.service_type,
            destination=self.destination,
            line_employee=self.employee,
            qty=Decimal("1"),
            sell_price=Decimal("250"),
            cost_price=Decimal("777.123"),
            line_data={"pnr": "ABCSECRET99"},
        )
        SalesInvoiceScheduledPayment.objects.create(
            invoice=self.invoice,
            due_date=date.today(),
            amount=Decimal("250"),
        )
        self.other_invoice = SalesInvoice.objects.create(
            invoice_no="INV-OTHER-9",
            client=self.other,
            sales_employee=self.employee,
            issue_date=date.today(),
            currency="USD",
            status=SalesInvoice.Status.POSTED,
            grand_total=Decimal("99.000"),
            grand_total_usd=Decimal("99.000"),
        )
        self.account = MoneyAccount.objects.create(
            name="InternalCashXYZ",
            type=MoneyAccount.AccountType.CASH,
            currency="USD",
        )
        self.payment = Payment.objects.create(
            receipt_no="PAY-PORT-1",
            direction=Payment.Direction.IN,
            party_type=Payment.PartyType.CLIENT,
            client=self.client_obj,
            money_account=self.account,
            date=date.today(),
            currency="USD",
            amount=Decimal("100"),
            note="INTERNAL NOTE SECRET",
            status=Payment.Status.POSTED,
        )
        self.other_payment = Payment.objects.create(
            receipt_no="PAY-OTHER-1",
            direction=Payment.Direction.IN,
            party_type=Payment.PartyType.CLIENT,
            client=self.other,
            money_account=self.account,
            date=date.today(),
            currency="USD",
            amount=Decimal("40"),
            note="OTHER CLIENT NOTE",
            status=Payment.Status.POSTED,
        )
        self.invoice_attachment = SalesInvoiceAttachment(invoice=self.invoice, original_name="boarding-pass.pdf")
        self.invoice_attachment.file.save("boarding-pass.pdf", ContentFile(b"%PDF-1.4 portal-ticket"), save=True)
        self.other_attachment = SalesInvoiceAttachment(invoice=self.other_invoice, original_name="secret-other.pdf")
        self.other_attachment.file.save("secret-other.pdf", ContentFile(b"%PDF-1.4 other-file"), save=True)
        pay_file = Attachment.objects.create(category=Attachment.Category.PAYMENT_SLIP)
        pay_file.file.save("slip.pdf", ContentFile(b"%PDF-1.4 payment-slip"), save=True)
        self.payment.attachment = pay_file
        self.payment.save(update_fields=["attachment"])

    def test_portal_login_uses_client_code(self):
        response = self.client.post(
            reverse("portal:login"),
            {"username": "c-port1", "password": "PortalPass123"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("portal:home"))

    def test_staff_cannot_use_portal_login(self):
        response = self.client.post(
            reverse("portal:login"),
            {"username": "staff", "password": "StaffPass123"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "not a client portal login")

    def test_portal_user_is_blocked_from_erp(self):
        self.client.force_login(self.portal_user)
        for url in (
            reverse("accounts_core:dashboard"),
            reverse("sales:invoice_list"),
            reverse("accounts_core:suppliers_list"),
            reverse("accounts_core:clients_list"),
            "/api/clients/",
            "/admin/",
        ):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 302, url)
            self.assertEqual(response.url, reverse("portal:home"), url)

    def test_home_and_invoice_hide_sensitive_fields(self):
        self.client.force_login(self.portal_user)
        home = self.client.get(reverse("portal:home"))
        self.assertEqual(home.status_code, 200)
        self.assertContains(home, "Layla")
        self.assertContains(home, "INV-PORT-1")
        self.assertNotContains(home, "HiddenSupplierXYZ")

        detail = self.client.get(reverse("portal:invoice_detail", args=[self.invoice.id]))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "Ticket")
        self.assertContains(detail, "Dubai")
        self.assertContains(detail, "250")
        self.assertNotContains(detail, "HiddenSupplierXYZ")
        self.assertNotContains(detail, "777.123")
        self.assertNotContains(detail, "ABCSECRET99")

        statement = self.client.get(reverse("portal:statement"))
        self.assertEqual(statement.status_code, 200)
        self.assertContains(statement, "Ticket")
        self.assertNotContains(statement, "HiddenSupplierXYZ")
        self.assertNotContains(statement, "ABCSECRET99")

    def test_cannot_open_another_clients_invoice(self):
        self.client.force_login(self.portal_user)
        response = self.client.get(reverse("portal:invoice_detail", args=[self.other_invoice.id]))
        self.assertEqual(response.status_code, 404)

    def test_staff_can_enable_portal_from_client_form(self):
        self.client.force_login(self.staff)
        fresh = Client.objects.create(client_code="C-NEW8", name_en="Nour", phone="+96170000001")
        response = self.client.post(
            reverse("accounts_core:client_edit", args=[fresh.id]),
            {
                "client_code": "C-NEW8",
                "type": Client.ClientType.INDIVIDUAL,
                "name_en": "Nour",
                "phone": "+96170000001",
                "portal_enabled": "on",
                "portal_password": "PortalPass123",
                "portal_password_confirm": "PortalPass123",
            },
        )
        self.assertEqual(response.status_code, 302)
        profile = UserProfile.objects.get(client=fresh)
        self.assertTrue(profile.is_client_portal)
        self.assertTrue(profile.user.check_password("PortalPass123"))
        self.assertEqual(profile.user.username, "C-NEW8")

    def test_client_receipt_hides_internal_details(self):
        self.client.force_login(self.portal_user)
        payments = self.client.get(reverse("portal:payments"))
        self.assertEqual(payments.status_code, 200)
        self.assertContains(payments, "PAY-PORT-1")
        self.assertNotContains(payments, "InternalCashXYZ")
        self.assertNotContains(payments, "INTERNAL NOTE SECRET")

        receipt = self.client.get(reverse("portal:receipt", args=[self.payment.id]))
        self.assertEqual(receipt.status_code, 200)
        self.assertContains(receipt, "PAY-PORT-1")
        self.assertContains(receipt, "Payment received")
        self.assertContains(receipt, "Download PDF")
        self.assertNotContains(receipt, "POSTED")
        self.assertNotContains(receipt, "InternalCashXYZ")
        self.assertNotContains(receipt, "INTERNAL NOTE SECRET")

        pdf = self.client.get(reverse("portal:receipt", args=[self.payment.id]), {"format": "pdf"})
        self.assertEqual(pdf.status_code, 200)
        self.assertEqual(pdf["Content-Type"], "application/pdf")
        from accounts_core.pdf_utils import _prepare_payment_document_pdf

        ctx = {"payment": self.payment, "pdf_client_facing": True}
        _prepare_payment_document_pdf(ctx)
        blob = " ".join(str(cell) for row in ctx["pdf_table_rows"] for cell in row)
        self.assertIn("PAY-PORT-1", blob)
        self.assertIn("Payment received", blob)
        self.assertNotIn("INTERNAL NOTE SECRET", blob)
        self.assertNotIn("InternalCashXYZ", blob)
        self.assertNotIn("POSTED", blob)

    def test_cannot_open_another_clients_receipt(self):
        self.client.force_login(self.portal_user)
        response = self.client.get(reverse("portal:receipt", args=[self.other_payment.id]))
        self.assertEqual(response.status_code, 404)

    def test_statement_and_invoice_pdf_downloads(self):
        self.client.force_login(self.portal_user)
        statement = self.client.get(reverse("portal:statement"))
        self.assertContains(statement, "Download PDF")
        statement_pdf = self.client.get(reverse("portal:statement"), {"format": "pdf"})
        self.assertEqual(statement_pdf.status_code, 200)
        self.assertEqual(statement_pdf["Content-Type"], "application/pdf")

        invoice_page = self.client.get(reverse("portal:invoice_detail", args=[self.invoice.id]))
        self.assertContains(invoice_page, "Download PDF")
        self.assertContains(invoice_page, "boarding-pass.pdf")
        invoice_pdf = self.client.get(reverse("portal:invoice_detail", args=[self.invoice.id]), {"format": "pdf"})
        self.assertEqual(invoice_pdf.status_code, 200)
        self.assertEqual(invoice_pdf["Content-Type"], "application/pdf")
        from portal.data import build_portal_invoice_detail, portal_invoice_pdf_context

        ctx = portal_invoice_pdf_context(self.invoice, build_portal_invoice_detail(self.invoice))
        blob = " ".join(str(cell) for row in ctx["pdf_table_rows"] for cell in row)
        self.assertIn("Ticket", blob)
        self.assertIn("Dubai", blob)
        self.assertNotIn("ABCSECRET99", blob)
        self.assertNotIn("HiddenSupplierXYZ", blob)
        self.assertNotIn("777.123", blob)

    def test_client_can_download_own_attachments_only(self):
        self.client.force_login(self.portal_user)
        own_inv = self.client.get(
            reverse("portal:invoice_attachment", args=[self.invoice.id, self.invoice_attachment.id])
        )
        self.assertEqual(own_inv.status_code, 200)
        self.assertIn("attachment", own_inv["Content-Disposition"].lower())

        other_inv = self.client.get(
            reverse("portal:invoice_attachment", args=[self.other_invoice.id, self.other_attachment.id])
        )
        self.assertEqual(other_inv.status_code, 404)

        own_pay = self.client.get(reverse("portal:payment_attachment", args=[self.payment.id]))
        self.assertEqual(own_pay.status_code, 200)
        other_pay = self.client.get(reverse("portal:payment_attachment", args=[self.other_payment.id]))
        self.assertEqual(other_pay.status_code, 404)
