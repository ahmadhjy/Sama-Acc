from datetime import date
from decimal import Decimal

from purchases.models import SupplierLedgerLine
from reporting.statement_refs import invoice_ref_url, payment_ref_url
from reporting.statement_sort import sort_statement_rows
from sales.models import SalesInvoice, SalesInvoiceLine
from treasury.models import Payment

# Migrated receipts stay on the ledger; live PAY- treasury docs are appended separately.
LEGACY_DOC_PREFIX = "SATO26-"


def _supplier_payments_qs(supplier, date_from=None, date_to=None, direction=None):
    qs = Payment.objects.filter(
        supplier=supplier,
        party_type=Payment.PartyType.SUPPLIER,
        status=Payment.Status.POSTED,
    ).select_related("money_account")
    if direction:
        qs = qs.filter(direction=direction)
    if date_from:
        qs = qs.filter(date__gte=date_from)
    if date_to:
        qs = qs.filter(date__lte=date_to)
    return qs


def _live_supplier_payments_qs(supplier, date_from=None, date_to=None, direction=None, on_or_before=None):
    """Posted supplier payments created in the live ERP (not migrated SATO26 receipts)."""
    qs = _supplier_payments_qs(supplier, date_from, date_to, direction).exclude(
        receipt_no__startswith=LEGACY_DOC_PREFIX
    )
    if on_or_before is not None:
        qs = qs.filter(date__lte=on_or_before)
    return qs


def _payment_supplier_description(payment: Payment) -> str:
    account = payment.money_account.name if payment.money_account_id else "—"
    note = (payment.note or "").strip()
    if note:
        return f"{account} / {note}"
    return account


def _line_visible_by_report_dates(line, date_from=None, date_to=None):
    line_date = line.effective_service_date()
    if date_from and line_date and line_date < date_from:
        return False
    if date_to and line_date and line_date > date_to:
        return False
    return True


def _supplier_ledger_qs(supplier, date_from=None, date_to=None, on_or_before=None):
    qs = SupplierLedgerLine.objects.filter(supplier=supplier)
    if on_or_before is not None:
        qs = qs.filter(line_date__lte=on_or_before)
    if date_from:
        qs = qs.filter(line_date__gte=date_from)
    if date_to:
        qs = qs.filter(line_date__lte=date_to)
    return qs.order_by("line_date", "journal_type", "legacy_jvno", "line_seq")


def _invoice_id_for_no(invoice_no: str):
    if not invoice_no:
        return None
    inv = SalesInvoice.objects.filter(invoice_no=invoice_no).only("id").first()
    return inv.id if inv else None


def _ledger_row_type(line: SupplierLedgerLine) -> str:
    if line.journal_type == "SI" and line.dc == SupplierLedgerLine.DC.CREDIT:
        return "Purchase"
    if line.journal_type in ("PV", "RV") and line.dc == SupplierLedgerLine.DC.DEBIT:
        return "Payment"
    if line.journal_type in ("PV", "RV") and line.dc == SupplierLedgerLine.DC.CREDIT:
        return "Receipt"
    return f"{line.journal_type} {'Credit' if line.dc == SupplierLedgerLine.DC.CREDIT else 'Debit'}"


def supplier_has_ledger(supplier) -> bool:
    return SupplierLedgerLine.objects.filter(supplier=supplier).exists()


def _invoice_nos_with_editable_costs(supplier=None) -> set[str]:
    """
    Invoice numbers whose purchase cost should come from SalesInvoiceLine.

    When an imported SATO26 invoice exists in the ERP, its costs are read live from
    the invoice lines (whichever supplier they point to now), so ledger SI rows for
    that invoice are skipped for every supplier. This keeps a supplier's statement
    clean after a line is reassigned to a different supplier.
    """
    return set(
        SalesInvoice.objects.filter(status__in=SalesInvoice.reporting_statuses())
        .exclude(invoice_no="")
        .values_list("invoice_no", flat=True)
    )


def _legacy_payment_lookup(supplier) -> dict:
    """
    Map (journal_type, jvno without leading zeros) -> [Payment, ...] for imported
    SATO26 PV/RV payments of this supplier, so ledger rows can link to the payment.
    """
    from treasury.legacy_payment_sync import parse_legacy_receipt

    lookup: dict = {}
    payments = Payment.objects.filter(
        supplier=supplier,
        party_type=Payment.PartyType.SUPPLIER,
        receipt_no__startswith=LEGACY_DOC_PREFIX,
    ).only("id", "receipt_no", "amount")
    for pay in payments:
        parsed = parse_legacy_receipt(pay.receipt_no or "")
        if not parsed:
            continue
        jtype, jvno = parsed
        lookup.setdefault((jtype, jvno.lstrip("0") or "0"), []).append(pay)
    return lookup


def _ledger_payment_ref_url(line: SupplierLedgerLine, legacy_payments: dict):
    """Payment receipt URL for a ledger PV/RV row when the imported payment exists."""
    if line.journal_type not in ("PV", "RV"):
        return None
    key = (line.journal_type, (line.legacy_jvno or "").lstrip("0") or "0")
    candidates = legacy_payments.get(key)
    if not candidates:
        return None
    pay = min(candidates, key=lambda p: abs(p.amount - line.amount))
    return payment_ref_url(pay.id)


def _ledger_si_superseded_by_invoice(line: SupplierLedgerLine, editable_invoice_nos: set[str]) -> bool:
    return (
        line.journal_type == "SI"
        and bool(line.invoice_no)
        and line.invoice_no in editable_invoice_nos
    )


def _supplier_invoice_lines_qs(supplier, date_from=None, date_to=None, on_or_before=None):
    """All reporting invoice lines for this supplier (including imported SATO26 invoices)."""
    lines = SalesInvoiceLine.objects.filter(
        supplier=supplier,
        invoice__status__in=SalesInvoice.reporting_statuses(),
    )
    if on_or_before is not None:
        lines = lines.filter(invoice__issue_date__lte=on_or_before)
    if date_from:
        lines = lines.filter(service_date__gte=date_from)
    if date_to:
        lines = lines.filter(service_date__lte=date_to)
    return lines


def _append_invoice_line_cost_rows(rows, supplier, date_from=None, date_to=None, today=None):
    today = today or date.today()
    lines = (
        _supplier_invoice_lines_qs(supplier)
        .select_related(
            "invoice",
            "service_type",
            "destination",
            "service_instance__service_type",
        )
        .prefetch_related("service_type__field_definitions")
        .order_by("service_date", "invoice__issue_date", "invoice__created_at", "id")
    )
    for line in lines:
        if not _line_visible_by_report_dates(line, date_from, date_to):
            continue
        inv = line.invoice
        svc_date = line.effective_service_date()
        amt = line.line_cost_amount_usd().quantize(Decimal("0.001"))
        st = line.service_type
        if not st and line.service_instance_id and line.service_instance:
            st = line.service_instance.service_type
        rows.append(
            {
                "date": svc_date,
                "type": st.name if st else "Service",
                "description": line.supplier_statement_description(),
                "destination": line.destination.name if line.destination_id else "—",
                "ref": inv.invoice_no,
                "ref_url": invoice_ref_url(inv.id),
                "debit": Decimal("0.00"),
                "credit": amt,
                "sort_seq": inv.created_at,
                "sort_id": f"inv-line-{line.id}",
                "is_pending": bool(svc_date and svc_date > today),
            }
        )


def _append_live_payment_rows(rows, supplier, date_from=None, date_to=None):
    # Money out to supplier → debit (reduces what we owe).
    for pay in _live_supplier_payments_qs(
        supplier, date_from, date_to, Payment.Direction.OUT
    ).order_by("date", "created_at"):
        rows.append(
            {
                "date": pay.date,
                "type": "Payment",
                "description": _payment_supplier_description(pay),
                "destination": "—",
                "ref": pay.receipt_no,
                "ref_url": payment_ref_url(pay.id),
                "debit": pay.amount,
                "credit": Decimal("0.00"),
                "sort_seq": pay.created_at,
                "sort_id": f"live-pay-{pay.id}",
                "is_pending": False,
            }
        )

    # Money in from supplier → credit (increases what we owe / reverse of a payment).
    for pay in _live_supplier_payments_qs(
        supplier, date_from, date_to, Payment.Direction.IN
    ).order_by("date", "created_at"):
        rows.append(
            {
                "date": pay.date,
                "type": "Receipt",
                "description": _payment_supplier_description(pay),
                "destination": "—",
                "ref": pay.receipt_no,
                "ref_url": payment_ref_url(pay.id),
                "debit": Decimal("0.00"),
                "credit": pay.amount,
                "sort_seq": pay.created_at,
                "sort_id": f"live-pay-in-{pay.id}",
                "is_pending": False,
            }
        )


def supplier_ledger_balance(
    supplier,
    *,
    date_from=None,
    date_to=None,
    on_or_before=None,
) -> Decimal:
    """Net AP from legacy journal lines, excluding SI rows replaced by editable invoice costs."""
    editable_nos = _invoice_nos_with_editable_costs(supplier)
    credits = Decimal("0.00")
    debits = Decimal("0.00")
    for line in _supplier_ledger_qs(supplier, date_from, date_to, on_or_before):
        if _ledger_si_superseded_by_invoice(line, editable_nos):
            continue
        if line.dc == SupplierLedgerLine.DC.CREDIT:
            credits += line.amount
        else:
            debits += line.amount
    return credits - debits


def live_supplier_purchase_credits(
    supplier,
    *,
    date_from=None,
    date_to=None,
    on_or_before=None,
) -> Decimal:
    """Purchase costs from SalesInvoiceLine (including imported invoices that can be edited)."""
    lines = _supplier_invoice_lines_qs(
        supplier, date_from=date_from, date_to=date_to, on_or_before=on_or_before
    )
    return sum((line.line_cost_amount_usd() for line in lines), Decimal("0.00"))


def live_supplier_payment_out_total(
    supplier,
    *,
    date_from=None,
    date_to=None,
    on_or_before=None,
) -> Decimal:
    return sum(
        (
            p.amount
            for p in _live_supplier_payments_qs(
                supplier, date_from, date_to, Payment.Direction.OUT, on_or_before=on_or_before
            )
        ),
        Decimal("0.00"),
    )


def live_supplier_payment_in_total(
    supplier,
    *,
    date_from=None,
    date_to=None,
    on_or_before=None,
) -> Decimal:
    return sum(
        (
            p.amount
            for p in _live_supplier_payments_qs(
                supplier, date_from, date_to, Payment.Direction.IN, on_or_before=on_or_before
            )
        ),
        Decimal("0.00"),
    )


def live_supplier_payment_net(
    supplier,
    *,
    date_from=None,
    date_to=None,
    on_or_before=None,
) -> Decimal:
    """
    Net live payment effect on AP: OUT reduces what we owe, IN increases it.
    Returns out - in so callers can subtract this from AP.
    """
    return live_supplier_payment_out_total(
        supplier, date_from=date_from, date_to=date_to, on_or_before=on_or_before
    ) - live_supplier_payment_in_total(
        supplier, date_from=date_from, date_to=date_to, on_or_before=on_or_before
    )


def supplier_purchase_credits(
    supplier,
    *,
    date_from=None,
    date_to=None,
    on_or_before=None,
) -> Decimal:
    """Total supplier credits: ledger (minus superseded SI) + editable invoice line costs."""
    credits = Decimal("0.00")
    editable_nos = _invoice_nos_with_editable_costs(supplier)
    if supplier_has_ledger(supplier):
        for line in _supplier_ledger_qs(supplier, date_from, date_to, on_or_before):
            if line.dc != SupplierLedgerLine.DC.CREDIT:
                continue
            if _ledger_si_superseded_by_invoice(line, editable_nos):
                continue
            credits += line.amount

    credits += live_supplier_purchase_credits(
        supplier, date_from=date_from, date_to=date_to, on_or_before=on_or_before
    )
    return credits


def build_supplier_statement_rows(supplier, date_from=None, date_to=None):
    """
    Supplier SOA rows.

    Ledger payments/receipts stay as imported. Ledger SI purchase credits are replaced by
    SalesInvoiceLine costs whenever that invoice exists in the ERP, so cost edits show up.
    """
    today = date.today()
    rows = []
    editable_nos = _invoice_nos_with_editable_costs(supplier)

    if supplier_has_ledger(supplier):
        legacy_payments = _legacy_payment_lookup(supplier)
        for line in _supplier_ledger_qs(supplier, date_from, date_to):
            if _ledger_si_superseded_by_invoice(line, editable_nos):
                continue
            inv_id = _invoice_id_for_no(line.invoice_no)
            ref_url = invoice_ref_url(inv_id) if inv_id else None
            if ref_url is None:
                ref_url = _ledger_payment_ref_url(line, legacy_payments)
            debit = line.amount.quantize(Decimal("0.001")) if line.dc == SupplierLedgerLine.DC.DEBIT else Decimal("0.00")
            credit = line.amount.quantize(Decimal("0.001")) if line.dc == SupplierLedgerLine.DC.CREDIT else Decimal("0.00")
            rows.append(
                {
                    "date": line.line_date,
                    "type": _ledger_row_type(line),
                    "description": line.description or line.invoice_no or f"JV {line.legacy_jvno}",
                    "destination": "—",
                    "ref": line.invoice_no or f"{line.journal_type}-{line.legacy_jvno}",
                    "ref_url": ref_url,
                    "debit": debit,
                    "credit": credit,
                    "sort_seq": line.line_date,
                    "sort_id": str(line.id),
                    "is_pending": bool(line.line_date and line.line_date > today),
                }
            )

    _append_invoice_line_cost_rows(rows, supplier, date_from, date_to, today)
    _append_live_payment_rows(rows, supplier, date_from, date_to)

    return sort_statement_rows(rows)
