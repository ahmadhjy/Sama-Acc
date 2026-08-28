from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase

from accounts_core.models import Client, Employee, Supplier
from catalog.models import Destination, ServiceInstance, ServiceType
from sales.models import SalesInvoice, SalesInvoiceLine
from treasury.models import ARAllocation, MoneyAccount, Payment
from treasury.payment_flow import post_payment_and_allocate


class TreasuryAllocationTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="acc", password="test12345")
        self.client_obj = Client.objects.create(client_code="C0002", name_en="Client B")
        self.employee = Employee.objects.create(name="Emp B", role=Employee.EmployeeRole.ACCOUNTING)
        self.service_type = ServiceType.objects.create(name="Hotel", code="HTL")
        self.destination = Destination.objects.create(name="Cairo", country="Egypt")
        self.supplier = Supplier.objects.create(supplier_code="S-HTL", name="Hotel Supplier")
        self.service_instance = ServiceInstance.objects.create(service_type=self.service_type, data={"voucher": "V-1"})
        self.account = MoneyAccount.objects.create(name="Cashbox USD", type=MoneyAccount.AccountType.CASH, currency="USD")

        self.invoice = SalesInvoice.objects.create(
            invoice_no="TMP-3",
            client=self.client_obj,
            sales_employee=self.employee,
            issue_date=date.today(),
            currency="USD",
        )
        SalesInvoiceLine.objects.create(
            invoice=self.invoice,
            supplier=self.supplier,
            service_instance=self.service_instance,
            line_employee=self.employee,
            destination=self.destination,
            qty=Decimal("1"),
            sell_price=Decimal("200"),
            line_discount=Decimal("0"),
        )
        self.invoice.refresh_from_db()
        self.invoice.recalc_usd_amounts()
        self.invoice.post(self.user)

    def test_ar_allocation_respects_invoice_due(self):
        payment = Payment.objects.create(
            receipt_no="TMP-P1",
            direction=Payment.Direction.IN,
            party_type=Payment.PartyType.CLIENT,
            client=self.client_obj,
            money_account=self.account,
            date=date.today(),
            currency="USD",
            amount=Decimal("500"),
            status=Payment.Status.DRAFT,
        )
        payment.post(self.user)
        ARAllocation.objects.create(payment=payment, sales_invoice=self.invoice, allocated_amount=Decimal("150"))
        with self.assertRaises(ValueError):
            ARAllocation.objects.create(payment=payment, sales_invoice=self.invoice, allocated_amount=Decimal("100"))

    def test_save_posts_and_auto_allocates(self):
        payment = Payment.objects.create(
            receipt_no="TMP-P3",
            direction=Payment.Direction.IN,
            party_type=Payment.PartyType.CLIENT,
            client=self.client_obj,
            money_account=self.account,
            date=date.today(),
            currency="USD",
            amount=Decimal("500"),
            status=Payment.Status.DRAFT,
        )
        post_payment_and_allocate(payment, self.user)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.POSTED)
        self.assertEqual(payment.allocated_amount, Decimal("200"))
        self.assertEqual(payment.remaining_amount, Decimal("300"))

    def test_edit_posted_payment_increase_reallocates(self):
        from treasury.payment_flow import sync_posted_payment_after_edit

        payment = Payment.objects.create(
            receipt_no="TMP-P-UP",
            direction=Payment.Direction.IN,
            party_type=Payment.PartyType.CLIENT,
            client=self.client_obj,
            money_account=self.account,
            date=date.today(),
            currency="USD",
            amount=Decimal("200"),
            status=Payment.Status.DRAFT,
        )
        post_payment_and_allocate(payment, self.user)
        payment.refresh_from_db()
        self.assertEqual(payment.allocated_amount, Decimal("200"))

        payment.amount = Decimal("500")
        payment.save()
        sync_posted_payment_after_edit(payment, self.user, party_changed=False)
        payment.refresh_from_db()
        self.assertEqual(payment.allocated_amount, Decimal("200"))
        self.assertEqual(payment.remaining_amount, Decimal("300"))

    def test_edit_posted_payment_decrease_trims_allocations(self):
        from treasury.payment_flow import sync_posted_payment_after_edit

        payment = Payment.objects.create(
            receipt_no="TMP-P-DOWN",
            direction=Payment.Direction.IN,
            party_type=Payment.PartyType.CLIENT,
            client=self.client_obj,
            money_account=self.account,
            date=date.today(),
            currency="USD",
            amount=Decimal("500"),
            status=Payment.Status.DRAFT,
        )
        post_payment_and_allocate(payment, self.user)
        payment.refresh_from_db()
        self.assertEqual(payment.allocated_amount, Decimal("200"))

        payment.amount = Decimal("100")
        payment.save()
        sync_posted_payment_after_edit(payment, self.user, party_changed=False)
        payment.refresh_from_db()
        self.assertEqual(payment.allocated_amount, Decimal("100"))
        self.assertEqual(payment.remaining_amount, Decimal("0"))

    def test_edit_posted_payment_party_change_clears_and_reallocates(self):
        from accounts_core.models import Client as ClientModel
        from treasury.payment_flow import sync_posted_payment_after_edit

        other_client = ClientModel.objects.create(client_code="C0003", name_en="Client C")
        other_invoice = SalesInvoice.objects.create(
            invoice_no="TMP-4",
            client=other_client,
            sales_employee=self.employee,
            issue_date=date.today(),
            currency="USD",
        )
        SalesInvoiceLine.objects.create(
            invoice=other_invoice,
            supplier=self.supplier,
            service_instance=self.service_instance,
            line_employee=self.employee,
            destination=self.destination,
            qty=Decimal("1"),
            sell_price=Decimal("80"),
            line_discount=Decimal("0"),
        )
        other_invoice.refresh_from_db()
        other_invoice.recalc_usd_amounts()
        other_invoice.post(self.user)

        payment = Payment.objects.create(
            receipt_no="TMP-P-PARTY",
            direction=Payment.Direction.IN,
            party_type=Payment.PartyType.CLIENT,
            client=self.client_obj,
            money_account=self.account,
            date=date.today(),
            currency="USD",
            amount=Decimal("500"),
            status=Payment.Status.DRAFT,
        )
        post_payment_and_allocate(payment, self.user)
        payment.refresh_from_db()
        self.assertEqual(payment.allocated_amount, Decimal("200"))

        payment.client = other_client
        payment.save()
        sync_posted_payment_after_edit(payment, self.user, party_changed=True)
        payment.refresh_from_db()
        self.assertEqual(payment.allocated_amount, Decimal("80"))
        self.assertFalse(payment.ar_allocations.filter(sales_invoice=self.invoice).exists())
        self.assertTrue(payment.ar_allocations.filter(sales_invoice=other_invoice).exists())

    def test_post_assigns_receipt_when_date_was_string(self):
        """Regression: form POST used to leave date as str and break post()."""
        payment = Payment.objects.create(
            receipt_no="TMP-PSTR",
            direction=Payment.Direction.IN,
            party_type=Payment.PartyType.CLIENT,
            client=self.client_obj,
            money_account=self.account,
            date="2026-06-01",
            currency="USD",
            amount=Decimal("50"),
            status=Payment.Status.DRAFT,
        )
        payment.post(self.user)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.POSTED)
        self.assertTrue(payment.receipt_no.startswith("PAY-2026-"))

    def test_payment_currency_mismatch_requires_rate(self):
        payment = Payment.objects.create(
            receipt_no="TMP-P2",
            direction=Payment.Direction.IN,
            party_type=Payment.PartyType.CLIENT,
            client=self.client_obj,
            money_account=self.account,
            date=date.today(),
            currency="LBP",
            amount=Decimal("10000000"),
            status=Payment.Status.DRAFT,
        )
        with self.assertRaises(ValueError):
            payment.post(self.user)


class ClientFifoAllocationTests(TestCase):
    """Payments apply to oldest due invoice first (overdue FIFO)."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(username="fifo", password="test12345")
        self.client_obj = Client.objects.create(client_code="C-FIFO", name_en="Sammy")
        self.employee = Employee.objects.create(name="Emp FIFO", role=Employee.EmployeeRole.ACCOUNTING)
        self.service_type = ServiceType.objects.create(name="Tour", code="TRF")
        self.destination = Destination.objects.create(name="Beirut")
        self.supplier = Supplier.objects.create(supplier_code="S-FIFO", name="Supplier FIFO")
        self.service_instance = ServiceInstance.objects.create(service_type=self.service_type, data={})
        self.account = MoneyAccount.objects.create(name="Cash FIFO", type=MoneyAccount.AccountType.CASH, currency="USD")

    def _post_invoice(self, invoice_no, due_date, sell_price):
        inv = SalesInvoice.objects.create(
            invoice_no=invoice_no,
            client=self.client_obj,
            sales_employee=self.employee,
            issue_date=due_date,
            due_date=due_date,
            currency="USD",
        )
        SalesInvoiceLine.objects.create(
            invoice=inv,
            supplier=self.supplier,
            service_instance=self.service_instance,
            line_employee=self.employee,
            destination=self.destination,
            qty=Decimal("1"),
            sell_price=sell_price,
            line_discount=Decimal("0"),
        )
        inv.recalc_usd_amounts()
        inv.post(self.user)
        return inv

    def _post_payment(self, receipt_no, amount):
        payment = Payment.objects.create(
            receipt_no=receipt_no,
            direction=Payment.Direction.IN,
            party_type=Payment.PartyType.CLIENT,
            client=self.client_obj,
            money_account=self.account,
            date=date.today(),
            currency="USD",
            amount=amount,
            status=Payment.Status.DRAFT,
        )
        post_payment_and_allocate(payment, self.user)
        return payment

    def test_payments_apply_to_oldest_due_invoice_first(self):
        older = self._post_invoice("TMP-FIFO-1", date(2026, 1, 1), Decimal("500"))
        newer = self._post_invoice("TMP-FIFO-2", date(2026, 2, 1), Decimal("1000"))

        self._post_payment("TMP-FIFO-P1", Decimal("400"))
        older.refresh_from_db()
        newer.refresh_from_db()
        older_alloc = sum(a.allocated_amount for a in older.allocations.all())
        newer_alloc = sum(a.allocated_amount for a in newer.allocations.all())
        self.assertEqual(older_alloc, Decimal("400"))
        self.assertEqual(newer_alloc, Decimal("0"))
        self.assertEqual(older.grand_total - older_alloc, Decimal("100"))
        self.assertEqual(newer.grand_total - newer_alloc, Decimal("1000"))

        self._post_payment("TMP-FIFO-P2", Decimal("200"))
        older_alloc = sum(a.allocated_amount for a in older.allocations.all())
        newer_alloc = sum(a.allocated_amount for a in newer.allocations.all())
        self.assertEqual(older_alloc, Decimal("500"))
        self.assertEqual(newer_alloc, Decimal("100"))
        self.assertEqual(newer.grand_total - newer_alloc, Decimal("900"))

    def test_credit_note_offsets_positive_invoice_before_payment_fifo(self):
        """Credit notes reduce collectible open before payments allocate (statement parity)."""
        credit = SalesInvoice.objects.create(
            invoice_no="TMP-CN",
            client=self.client_obj,
            sales_employee=self.employee,
            issue_date=date(2026, 1, 1),
            due_date=date(2026, 1, 1),
            currency="USD",
            status=SalesInvoice.Status.POSTED,
            grand_total=Decimal("-598.00"),
            grand_total_usd=Decimal("-598.00"),
        )
        charge = self._post_invoice("TMP-CHG", date(2026, 1, 16), Decimal("150"))

        from treasury.allocation import invoice_collectible_remaining, rebuild_client_ar_allocations

        collectible_before = invoice_collectible_remaining(charge)
        self.assertEqual(collectible_before, Decimal("0.00"))

        payment = self._post_payment("TMP-CN-P1", Decimal("100"))
        rebuild_client_ar_allocations(self.client_obj)

        charge.refresh_from_db()
        charge_alloc = sum(a.allocated_amount for a in charge.allocations.all())
        self.assertEqual(charge_alloc, Decimal("0.00"))
        self.assertEqual(invoice_collectible_remaining(charge), Decimal("0.00"))
        self.assertEqual(payment.remaining_amount, Decimal("100.00"))
        self.assertEqual(credit.grand_total, Decimal("-598.00"))


class MoneyAccountPaymentFilterTests(TestCase):
    def setUp(self):
        from django.test import Client as HttpClient

        self.user = get_user_model().objects.create_user(username="cash-filter", password="test12345")
        self.http = HttpClient()
        self.http.force_login(self.user)
        self.cash = MoneyAccount.objects.create(name="Cash Filter", type=MoneyAccount.AccountType.CASH, currency="USD")
        self.bank = MoneyAccount.objects.create(name="Bank Filter", type=MoneyAccount.AccountType.BANK, currency="USD")
        self.client_obj = Client.objects.create(client_code="C-FILTER", name_en="Filter Client")
        for account, receipt in ((self.cash, "PAY-CASH-1"), (self.bank, "PAY-BANK-1")):
            Payment.objects.create(
                receipt_no=receipt,
                direction=Payment.Direction.IN,
                party_type=Payment.PartyType.CLIENT,
                client=self.client_obj,
                money_account=account,
                date=date.today(),
                currency="USD",
                amount=Decimal("10.00"),
                status=Payment.Status.POSTED,
            )

    def test_payment_list_filters_by_money_account(self):
        from django.urls import reverse

        resp = self.http.get(reverse("treasury:payment_list"), {"money_account": str(self.cash.id)})
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        self.assertIn("PAY-CASH-1", content)
        self.assertNotIn("PAY-BANK-1", content)
        self.assertIn("selected", content)

    def test_money_accounts_list_links_to_filtered_payments(self):
        from django.urls import reverse

        resp = self.http.get(reverse("treasury:money_accounts_list"))
        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode()
        self.assertIn(f"money_account={self.cash.id}", content)
        self.assertIn("Double-click", content)


class PaymentReceiptPdfTests(TestCase):
    def setUp(self):
        from django.test import Client as HttpClient

        self.user = get_user_model().objects.create_user(username="receipt-pdf", password="test12345")
        self.http = HttpClient()
        self.http.force_login(self.user)
        self.account = MoneyAccount.objects.create(name="InternalCashXYZ", type=MoneyAccount.AccountType.CASH, currency="USD")
        self.client_obj = Client.objects.create(client_code="C-RCP", name_en="Receipt Client")
        self.payment = Payment.objects.create(
            receipt_no="PAY-RCP-1",
            direction=Payment.Direction.IN,
            party_type=Payment.PartyType.CLIENT,
            client=self.client_obj,
            money_account=self.account,
            date=date.today(),
            currency="USD",
            amount=Decimal("690.000"),
            note="INTERNAL NOTE SECRET",
            status=Payment.Status.POSTED,
        )

    def test_receipt_page_has_client_pdf_button(self):
        from django.urls import reverse

        resp = self.http.get(reverse("treasury:payment_receipt", args=[self.payment.id]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Download client PDF")
        self.assertContains(resp, "format=pdf&amp;client=1")

    def test_client_pdf_omits_internal_fields(self):
        from django.urls import reverse

        from accounts_core.pdf_utils import _prepare_payment_document_pdf

        resp = self.http.get(
            reverse("treasury:payment_receipt", args=[self.payment.id]),
            {"format": "pdf", "client": "1"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Content-Type"], "application/pdf")
        ctx = {"payment": self.payment, "pdf_client_facing": True}
        _prepare_payment_document_pdf(ctx)
        blob = " ".join(str(cell) for row in ctx["pdf_table_rows"] for cell in row)
        self.assertIn("PAY-RCP-1", blob)
        self.assertIn("Payment received", blob)
        self.assertNotIn("INTERNAL NOTE SECRET", blob)
        self.assertNotIn("InternalCashXYZ", blob)
        self.assertNotIn("POSTED", blob)
