from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase

from accounts_core.models import Client, Currency, Employee, Supplier
from catalog.models import Destination, ServiceFieldDefinition, ServiceInstance, ServiceType
from reporting.client_statement_rows import build_client_statement_rows
from sales.models import SalesInvoice, SalesInvoiceLine


class InvoiceLineTotalTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="lines", password="test12345")
        Currency.objects.get_or_create(code="USD", defaults={"name": "US Dollar", "is_active": True, "sort_order": 0})
        self.client_obj = Client.objects.create(client_code="C-LIN", name_en="Line Client")
        self.employee = Employee.objects.create(name="Emp", role=Employee.EmployeeRole.SALES)
        self.ticket = ServiceType.objects.create(name="Ticket", code="TKT2")
        ServiceFieldDefinition.objects.create(
            service_type=self.ticket,
            key="passenger",
            label="Passenger Name",
            field_type="text",
            order=1,
        )
        ServiceFieldDefinition.objects.create(
            service_type=self.ticket,
            key="dest",
            label="Destination",
            field_type="text",
            order=2,
        )
        self.hotel = ServiceType.objects.create(name="Hotel", code="HTL2")
        self.supplier = Supplier.objects.create(supplier_code="S-LIN", name="Supplier", managing_number="+1234567890")
        self.destination = Destination.objects.create(name="Rome")
        self.hotel_destination = Destination.objects.create(name="Paris")
        self.instance = ServiceInstance.objects.create(service_type=self.ticket, data={})

    def test_grand_total_from_line_sell_prices(self):
        invoice = SalesInvoice.objects.create(
            invoice_no="TMP-LIN",
            client=self.client_obj,
            sales_employee=self.employee,
            issue_date=date.today(),
            currency="USD",
        )
        SalesInvoiceLine.objects.create(
            invoice=invoice,
            service_type=self.ticket,
            supplier=self.supplier,
            service_instance=self.instance,
            destination=self.destination,
            line_employee=self.employee,
            qty=Decimal("1"),
            sell_price=Decimal("300"),
            line_data={"passenger": "John Doe", "dest": "Paris"},
        )
        SalesInvoiceLine.objects.create(
            invoice=invoice,
            service_type=self.hotel,
            supplier=self.supplier,
            destination=self.destination,
            line_employee=self.employee,
            qty=Decimal("1"),
            sell_price=Decimal("200"),
        )
        invoice.recalc_totals_from_lines()
        self.assertEqual(invoice.grand_total, Decimal("500.00"))

    def test_statement_one_row_per_service_line(self):
        invoice = SalesInvoice.objects.create(
            invoice_no="TMP-ST",
            client=self.client_obj,
            sales_employee=self.employee,
            issue_date=date.today(),
            currency="USD",
        )
        SalesInvoiceLine.objects.create(
            invoice=invoice,
            service_type=self.ticket,
            supplier=self.supplier,
            destination=self.destination,
            line_employee=self.employee,
            qty=Decimal("1"),
            sell_price=Decimal("300"),
            cost_price=Decimal("100"),
            line_data={"passenger": "Jane", "dest": "Rome"},
        )
        SalesInvoiceLine.objects.create(
            invoice=invoice,
            service_type=self.hotel,
            supplier=self.supplier,
            destination=self.hotel_destination,
            line_employee=self.employee,
            qty=Decimal("1"),
            sell_price=Decimal("200"),
            cost_price=Decimal("80"),
        )
        invoice.recalc_usd_amounts()
        invoice.post(self.user)
        rows = build_client_statement_rows(self.client_obj)
        invoice_rows = [r for r in rows if r["ref"] == invoice.invoice_no]
        self.assertEqual(len(invoice_rows), 2)
        descriptions = {r["description"] for r in invoice_rows}
        destinations = {r["destination"] for r in invoice_rows}
        self.assertTrue(any("Jane" in d and "Rome" in d for d in descriptions))
        self.assertIn("Paris", destinations)
        debits = sorted(r["debit"] for r in invoice_rows)
        self.assertEqual(debits, [Decimal("200.00"), Decimal("300.00")])

    def test_negative_sell_and_cost_are_accepted(self):
        invoice = SalesInvoice.objects.create(
            invoice_no="TMP-NEG",
            client=self.client_obj,
            sales_employee=self.employee,
            issue_date=date.today(),
            currency="USD",
        )
        SalesInvoiceLine.objects.create(
            invoice=invoice,
            service_type=self.hotel,
            supplier=self.supplier,
            destination=self.hotel_destination,
            line_employee=self.employee,
            qty=Decimal("1"),
            sell_price=Decimal("-150.00"),
            cost_price=Decimal("-80.00"),
        )
        invoice.recalc_usd_amounts()
        invoice.recalc_totals_from_lines()
        self.assertEqual(invoice.grand_total, Decimal("-150.00"))
        invoice.post(self.user)
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, SalesInvoice.Status.POSTED)
        self.assertEqual(invoice.grand_total, Decimal("-150.00"))
        line = invoice.lines.get()
        self.assertEqual(line.sell_price, Decimal("-150.00"))
        self.assertEqual(line.cost_price, Decimal("-80.00"))
        self.assertEqual(line.sell_price_usd, Decimal("-150.0000"))
        self.assertEqual(line.cost_price_usd, Decimal("-80.0000"))
        from purchases.models import SupplierBill

        bill = SupplierBill.objects.get(supplier=self.supplier)
        self.assertEqual(bill.grand_total, Decimal("-80.00"))

    def test_three_decimal_sell_and_cost_are_accepted(self):
        invoice = SalesInvoice.objects.create(
            invoice_no="TMP-3DP",
            client=self.client_obj,
            sales_employee=self.employee,
            issue_date=date.today(),
            currency="USD",
        )
        SalesInvoiceLine.objects.create(
            invoice=invoice,
            service_type=self.hotel,
            supplier=self.supplier,
            destination=self.hotel_destination,
            line_employee=self.employee,
            qty=Decimal("1"),
            sell_price=Decimal("245.015"),
            cost_price=Decimal("198.505"),
        )
        invoice.recalc_usd_amounts()
        invoice.recalc_totals_from_lines()
        self.assertEqual(invoice.grand_total, Decimal("245.015"))
        invoice.post(self.user)
        invoice.refresh_from_db()
        line = invoice.lines.get()
        self.assertEqual(line.sell_price, Decimal("245.015"))
        self.assertEqual(line.cost_price, Decimal("198.505"))
        self.assertEqual(invoice.grand_total_usd, Decimal("245.015"))
