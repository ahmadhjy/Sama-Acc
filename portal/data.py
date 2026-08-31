from datetime import date
from decimal import Decimal

from reporting.client_statement_rows import _client_payments_qs
from reporting.payment_amounts import payment_usd_amount
from reporting.statement_running import annotate_client_statement_rows
from reporting.statement_sort import sort_statement_rows
from sales.models import SalesInvoice, SalesInvoiceScheduledPayment
from sales.scheduled_payments import scheduled_payment_row_status
from treasury.allocation import invoice_collectible_remaining
from treasury.models import Payment


def _service_label(line):
    st = line.service_type
    if not st and line.service_instance_id and line.service_instance:
        st = line.service_instance.service_type
    return st.name if st else "Service"


def portal_invoices_qs(client):
    return (
        SalesInvoice.objects.filter(client=client, status__in=SalesInvoice.reporting_statuses())
        .prefetch_related("lines__service_type", "lines__destination", "allocations", "scheduled_payments")
        .order_by("-issue_date", "-created_at")
    )


def invoice_paid_remaining(invoice, collectible_cache=None):
    total = invoice.grand_total_usd if invoice.grand_total_usd is not None else (invoice.grand_total or Decimal("0"))
    remaining = invoice_collectible_remaining(invoice, collectible_cache=collectible_cache)
    paid = max(Decimal("0.00"), total - remaining) if total > 0 else Decimal("0.00")
    return total, paid, remaining


def build_portal_invoice_cards(client):
    invoices = list(portal_invoices_qs(client))
    cards = []
    for inv in invoices:
        total, paid, remaining = invoice_paid_remaining(inv)
        cards.append(
            {
                "invoice": inv,
                "total": total,
                "paid": paid,
                "remaining": remaining,
                "status_label": "Paid" if remaining <= 0 and total > 0 else ("Due" if remaining > 0 else "Recorded"),
            }
        )
    return cards


def build_portal_invoice_detail(invoice):
    lines = []
    for line in invoice.lines.select_related("service_type", "service_instance__service_type", "destination").all():
        lines.append(
            {
                "date": line.effective_service_date(),
                "service": _service_label(line),
                "destination": line.destination.name if line.destination_id else "—",
                "qty": line.qty,
                "sell_price": line.sell_price,
                "amount": line.line_selling_amount(),
            }
        )
    total, paid, remaining = invoice_paid_remaining(invoice)
    today = date.today()
    schedule = []
    for pay in invoice.scheduled_payments.all():
        schedule.append(
            {
                "due_date": pay.due_date,
                "amount": pay.amount,
                "is_paid": pay.is_paid,
                "status": scheduled_payment_row_status(is_paid=pay.is_paid, due_date=pay.due_date, today=today),
            }
        )
    return {
        "invoice": invoice,
        "lines": lines,
        "total": total,
        "paid": paid,
        "remaining": remaining,
        "schedule": schedule,
        "currency": invoice.currency or "USD",
        "attachments": list(invoice.attachments.all()),
    }


def build_portal_statement(client):
    """Client-facing statement: selling amounts only, no suppliers/cost/custom fields."""
    invoices = (
        SalesInvoice.objects.filter(client=client, status__in=SalesInvoice.reporting_statuses())
        .prefetch_related("lines__service_type", "lines__service_instance__service_type", "lines__destination")
        .order_by("issue_date", "created_at")
    )
    rows = []
    for inv in invoices:
        for line in inv.lines.all():
            line_date = line.effective_service_date()
            amt = line.line_selling_amount_usd().quantize(Decimal("0.001"))
            rows.append(
                {
                    "date": line_date,
                    "type": _service_label(line),
                    "description": "—",
                    "destination": line.destination.name if line.destination_id else "—",
                    "ref": inv.invoice_no,
                    "invoice_id": inv.id,
                    "debit": amt,
                    "credit": Decimal("0.00"),
                    "sort_seq": inv.created_at,
                    "sort_id": str(line.id),
                }
            )

    for pay in _client_payments_qs(client, direction=Payment.Direction.IN).order_by("date", "created_at"):
        rows.append(
            {
                "date": pay.date,
                "type": "Payment",
                "description": "Payment received",
                "destination": "—",
                "ref": pay.receipt_no,
                "invoice_id": None,
                "payment_id": pay.id,
                "debit": Decimal("0.00"),
                "credit": payment_usd_amount(pay),
                "sort_seq": pay.created_at,
                "sort_id": str(pay.id),
            }
        )

    for pay in _client_payments_qs(client, direction=Payment.Direction.OUT).order_by("date", "created_at"):
        rows.append(
            {
                "date": pay.date,
                "type": "Refund" if pay.is_refund else "Payment",
                "description": "Refund issued" if pay.is_refund else "Adjustment",
                "destination": "—",
                "ref": pay.receipt_no,
                "invoice_id": None,
                "payment_id": pay.id,
                "debit": payment_usd_amount(pay),
                "credit": Decimal("0.00"),
                "sort_seq": pay.created_at,
                "sort_id": f"out-{pay.id}",
            }
        )

    rows = sort_statement_rows(rows)
    rows, tot_dr, tot_cr, closing = annotate_client_statement_rows(rows)
    return rows, tot_dr, tot_cr, closing


def build_portal_schedule(client):
    today = date.today()
    qs = (
        SalesInvoiceScheduledPayment.objects.filter(
            invoice__client=client,
            invoice__status__in=SalesInvoice.reporting_statuses(),
        )
        .select_related("invoice")
        .order_by("due_date", "sort_order")
    )
    rows = []
    for pay in qs:
        rows.append(
            {
                "invoice_id": pay.invoice_id,
                "invoice_no": pay.invoice.invoice_no,
                "due_date": pay.due_date,
                "amount": pay.amount,
                "currency": pay.invoice.currency,
                "is_paid": pay.is_paid,
                "status": scheduled_payment_row_status(is_paid=pay.is_paid, due_date=pay.due_date, today=today),
            }
        )
    return rows


def portal_payment_kind(payment):
    if payment.direction == Payment.Direction.OUT:
        return "Refund issued"
    return "Payment received"


def build_portal_receipts(client):
    qs = _client_payments_qs(client).order_by("-date", "-created_at")
    rows = []
    for pay in qs:
        rows.append(
            {
                "id": pay.id,
                "receipt_no": pay.receipt_no,
                "date": pay.date,
                "amount": pay.amount,
                "currency": pay.currency,
                "kind": portal_payment_kind(pay),
                "direction": pay.direction,
            }
        )
    return rows


def portal_home_summary(client):
    from reporting.balances import client_ar_balance

    today = date.today()
    balance = client_ar_balance(client, today)
    cards = build_portal_invoice_cards(client)
    schedule = build_portal_schedule(client)
    upcoming = [row for row in schedule if not row["is_paid"]]
    overdue = [row for row in upcoming if row["status"] == "overdue"]
    next_due = upcoming[0] if upcoming else None
    return {
        "balance": balance,
        "invoice_count": len(cards),
        "open_invoice_count": sum(1 for c in cards if c["remaining"] > 0),
        "upcoming_count": len(upcoming),
        "overdue_count": len(overdue),
        "next_due": next_due,
        "recent_invoices": cards[:5],
        "upcoming_payments": upcoming[:5],
    }


def portal_invoice_pdf_context(invoice, detail):
    """Branded table-report fields matching the client invoice page (no cost/supplier)."""
    from accounts_core.pdf_utils import _format_cell

    rows = []
    for line in detail["lines"]:
        rows.append(
            [
                _format_cell(line["date"]),
                line["service"],
                line["destination"],
                _format_cell(line["qty"]),
                _format_cell(line["sell_price"]),
                _format_cell(line["amount"]),
            ]
        )
    currency = detail["currency"]
    return {
        "pdf_table_headers": ["Date", "Service", "Destination", "Qty", "Price", "Amount"],
        "pdf_table_rows": rows,
        "pdf_numeric_column_indexes": [3, 4, 5],
        "pdf_account_name": invoice.client.name_en if invoice.client_id else "—",
        "pdf_account_id": invoice.invoice_no or "—",
        "pdf_stat_cards": [
            {"label": "Total", "value": f"{_format_cell(detail['total'])} {currency}", "kind": "balance"},
            {"label": "Paid", "value": f"{_format_cell(detail['paid'])} {currency}", "kind": "credit"},
            {"label": "Still due", "value": f"{_format_cell(detail['remaining'])} {currency}", "kind": "debit"},
        ],
        "pdf_section_title": "Services",
        "pdf_section_subtitle": "Amounts billed to you for this invoice.",
        "pdf_hide_period": True,
        "pdf_totals": [
            ("Total", f"{_format_cell(detail['total'])} {currency}"),
            ("Paid", f"{_format_cell(detail['paid'])} {currency}"),
            ("Still due", f"{_format_cell(detail['remaining'])} {currency}"),
        ],
        "pdf_totals_closing_last": True,
    }
