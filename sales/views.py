import json
import uuid
from decimal import Decimal

from django.contrib import messages
from django.utils import timezone
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import ProtectedError
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods

from accounts_core.list_utils import invoice_search_filters
from accounts_core.models import get_default_employee_for_accounting
from accounts_core.export_names import export_filename
from accounts_core.pdf_utils import render_or_pdf
from auditlog.models import DocumentEventLog
from auditlog.utils import log_audit, log_document_event
from catalog.models import ServiceType
from sales.forms import (
    SalesInvoiceForm,
    SalesInvoiceLineFormSet,
    SalesInvoiceLineSalesFormSet,
    SalesInvoiceScheduledPaymentFormSetFactory,
)
from sales.models import SalesInvoice, SalesInvoiceAttachment, SalesInvoiceLine, SalesInvoiceScheduledPayment
from sales.scheduled_payments import build_scheduled_payment_row, filtered_scheduled_payments_qs


def _prepare_invoice_for_deletion(invoice: SalesInvoice) -> None:
    """Remove links that block invoice delete (allocations, credit notes, auto supplier bills)."""
    from purchases.models import SupplierBillLine
    from treasury.models import APAllocation, ARAllocation

    ARAllocation.objects.filter(sales_invoice=invoice).delete()
    invoice.credit_notes.all().delete()
    bill_ids = list(
        SupplierBillLine.objects.filter(sales_invoice_line__invoice=invoice)
        .values_list("bill_id", flat=True)
        .distinct()
    )
    if bill_ids:
        APAllocation.objects.filter(supplier_bill_id__in=bill_ids).delete()
        invoice._clear_auto_supplier_bills()


def _save_draft_invoice_with_recalc(form, formset, request=None, payment_formset=None):
    inv = form.save()
    formset.instance = inv
    formset.save()
    if payment_formset is not None:
        payment_formset.instance = inv
        payment_formset.save()
        # Assign sort_order stably after save.
        for i, row in enumerate(inv.scheduled_payments.order_by("due_date", "created_at")):
            if row.sort_order != i:
                row.sort_order = i
                row.save(update_fields=["sort_order"])
    if inv.sales_employee_id:
        inv.lines.filter(line_employee__isnull=True).update(line_employee_id=inv.sales_employee_id)
    inv.refresh_from_db()
    inv.recalc_usd_amounts()
    if request:
        _save_invoice_attachments(request, inv)
    user = request.user if request and request.user.is_authenticated else None
    try:
        inv.publish_changes(user)
        if request:
            log_document_event(DocumentEventLog.EventType.POSTED, inv, user)
    except ValueError as exc:
        if request:
            messages.warning(request, f"Invoice saved as draft: {exc}")
    return inv


def _redirect_after_invoice_save(request, invoice):
    dest = (request.POST.get("leave_after_save") or "").strip()
    if dest and url_has_allowed_host_and_scheme(
        dest,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return redirect(dest)
    # Incomplete invoices stay on the edit page so the draft warning is easy to fix.
    if invoice.invoice_no and str(invoice.invoice_no).startswith("TMP-"):
        return redirect("sales:invoice_edit", invoice_id=invoice.id)
    return redirect("sales:invoice_list")


def _save_invoice_attachments(request, invoice):
    files = request.FILES.getlist("attachments")
    for f in files:
        if f.size > 10 * 1024 * 1024:
            messages.warning(request, f"Skipped {f.name}: file exceeds 10 MB.")
            continue
        SalesInvoiceAttachment.objects.create(
            invoice=invoice,
            file=f,
            original_name=f.name,
            uploaded_by=request.user if request.user.is_authenticated else None,
        )


def _service_field_defs_json():
    types = ServiceType.objects.filter(is_active=True).prefetch_related("field_definitions").order_by("name")
    defs = {}
    for st in types:
        defs[str(st.pk)] = [
            {
                "key": fd.key,
                "label": fd.label,
                "type": fd.field_type,
                "required": fd.required,
                "choices": fd.choices or [],
            }
            for fd in st.field_definitions.all()
        ]
    return json.dumps(defs)


def _next_temp_invoice_no():
    """Display-friendly temporary invoice number before posting assigns final sequence."""
    while True:
        candidate = f"TMP-{uuid.uuid4().hex[:8].upper()}"
        if not SalesInvoice.objects.filter(invoice_no=candidate).exists():
            return candidate


def _invoice_is_persisted(invoice):
    """UUID pk is assigned before save; use _state.adding to detect unsaved invoices."""
    return invoice.pk is not None and not invoice._state.adding


def _invoice_page_context(form, formset, invoice, can_view_cost, payment_formset=None):
    emp = get_default_employee_for_accounting()
    default_emp = invoice.sales_employee if invoice.sales_employee_id else emp
    if _invoice_is_persisted(invoice):
        line_cost_total = invoice.total_line_cost()
        line_cost_total_usd = invoice.total_line_cost_usd()
        attachments = list(invoice.attachments.all())
    else:
        line_cost_total = Decimal("0.00")
        line_cost_total_usd = Decimal("0.00")
        attachments = []
    return {
        "form": form,
        "formset": formset,
        "payment_formset": payment_formset,
        "invoice": invoice,
        "can_view_cost": can_view_cost,
        "service_field_defs_json": _service_field_defs_json(),
        "default_line_employee_id": str(default_emp.pk) if default_emp else "",
        "initial_line_cost_total": line_cost_total,
        "initial_line_cost_total_usd": line_cost_total_usd,
        "attachments": attachments,
        "invoice_is_new": not _invoice_is_persisted(invoice),
    }


@login_required
def invoice_list(request):
    from django.db.models import Prefetch
    from treasury.models import ARAllocation

    qs = (
        SalesInvoice.objects.select_related("client", "sales_employee")
        .prefetch_related(
            "lines",
            Prefetch("allocations", queryset=ARAllocation.objects.only("id", "sales_invoice_id")),
            "credit_notes",
        )
        .order_by("-created_at")
    )
    invoices = list(invoice_search_filters(qs, request)[:500])
    # Totals match dashboard Revenue/COGS: draft+posted only (exclude voided).
    totals_invoices = [inv for inv in invoices if inv.status in SalesInvoice.reporting_statuses()]
    total_selling_usd = sum(
        (inv.grand_total_usd or Decimal("0.00") for inv in totals_invoices),
        Decimal("0.00"),
    )
    total_cost_usd = sum((inv.total_line_cost_usd() for inv in totals_invoices), Decimal("0.00"))
    total_profit_usd = (total_selling_usd - total_cost_usd).quantize(Decimal("0.001"))
    total_selling_usd = total_selling_usd.quantize(Decimal("0.001"))
    total_cost_usd = total_cost_usd.quantize(Decimal("0.001"))
    return render_or_pdf(
        request,
        "sales/invoice_list.html",
        {
            "invoices": invoices,
            "total_selling_usd": total_selling_usd,
            "total_cost_usd": total_cost_usd,
            "total_profit_usd": total_profit_usd,
        },
        export_filename("Invoices"),
    )


@login_required
def scheduled_payment_list(request):
    from datetime import date
    from decimal import Decimal

    from django.db.models import Sum

    today = date.today()
    qs, schedule_status = filtered_scheduled_payments_qs(request)
    rows = [build_scheduled_payment_row(pay, today=today) for pay in qs[:500]]

    base_qs = SalesInvoiceScheduledPayment.objects.filter(
        invoice__status__in=SalesInvoice.reporting_statuses(),
    )
    unpaid_qs = base_qs.filter(is_paid=False)
    overdue_count = unpaid_qs.filter(due_date__lt=today).count()
    unpaid_total = (unpaid_qs.aggregate(t=Sum("amount"))["t"] or Decimal("0.00")).quantize(Decimal("0.001"))

    return render(
        request,
        "sales/scheduled_payment_list.html",
        {
            "rows": rows,
            "schedule_status": schedule_status,
            "today": today,
            "schedule_unpaid_count": unpaid_qs.count(),
            "schedule_overdue_count": overdue_count,
            "schedule_unpaid_total": unpaid_total,
        },
    )


@login_required
def travellers_list(request):
    from sales.travellers import build_traveller_rows

    context = build_traveller_rows(request)
    return render(request, "sales/travellers_list.html", context)


@login_required
def invoice_create(request):
    invoice = SalesInvoice()
    can_view_cost = not request.user.groups.filter(name="Sales").exists()
    line_formset_cls = SalesInvoiceLineFormSet if can_view_cost else SalesInvoiceLineSalesFormSet
    if request.method == "POST":
        form = SalesInvoiceForm(request.POST, instance=invoice)
        formset = line_formset_cls(request.POST, instance=invoice)
        payment_formset = SalesInvoiceScheduledPaymentFormSetFactory(request.POST, instance=invoice)
        if form.is_valid() and formset.is_valid() and payment_formset.is_valid():
            saved_invoice = _save_draft_invoice_with_recalc(form, formset, request, payment_formset)
            log_document_event(DocumentEventLog.EventType.CREATED, saved_invoice, request.user)
            messages.success(request, f"Invoice {saved_invoice.invoice_no} created.")
            return _redirect_after_invoice_save(request, saved_invoice)
    else:
        initial = {"issue_date": timezone.localdate()}
        emp = get_default_employee_for_accounting()
        if emp:
            initial["sales_employee"] = emp
        invoice.invoice_no = _next_temp_invoice_no()
        form = SalesInvoiceForm(instance=invoice, initial=initial)
        formset = line_formset_cls(instance=invoice)
        payment_formset = SalesInvoiceScheduledPaymentFormSetFactory(instance=invoice)
    return render(
        request,
        "sales/invoice_form.html",
        _invoice_page_context(form, formset, invoice, can_view_cost, payment_formset),
    )


@login_required
def invoice_edit(request, invoice_id):
    invoice = get_object_or_404(SalesInvoice, pk=invoice_id)
    can_view_cost = not request.user.groups.filter(name="Sales").exists()
    line_formset_cls = SalesInvoiceLineFormSet if can_view_cost else SalesInvoiceLineSalesFormSet
    if not invoice.is_editable():
        messages.warning(request, "Voided invoices cannot be edited.")
        return redirect("sales:invoice_open", invoice_id=invoice.id)
    if request.method == "POST":
        form = SalesInvoiceForm(request.POST, instance=invoice)
        formset = line_formset_cls(request.POST, instance=invoice)
        payment_formset = SalesInvoiceScheduledPaymentFormSetFactory(request.POST, instance=invoice)
        if form.is_valid() and formset.is_valid() and payment_formset.is_valid():
            _save_draft_invoice_with_recalc(form, formset, request, payment_formset)
            log_document_event(DocumentEventLog.EventType.UPDATED_DRAFT, invoice, request.user)
            messages.success(request, f"Invoice {invoice.invoice_no} updated.")
            return _redirect_after_invoice_save(request, invoice)
    else:
        form = SalesInvoiceForm(instance=invoice)
        formset = line_formset_cls(instance=invoice)
        payment_formset = SalesInvoiceScheduledPaymentFormSetFactory(instance=invoice)
    return render(
        request,
        "sales/invoice_form.html",
        _invoice_page_context(form, formset, invoice, can_view_cost, payment_formset),
    )


@login_required
def invoice_open(request, invoice_id):
    """Read-only invoice view with void/delete actions."""
    invoice = get_object_or_404(SalesInvoice, pk=invoice_id)
    can_edit = invoice.is_editable()
    can_void = invoice.is_editable() and not invoice.allocations.exists()
    return render(
        request,
        "sales/invoice_detail.html",
        {
            "invoice": invoice,
            "lines": invoice.lines.select_related(
                "service_type", "supplier", "line_employee", "destination"
            ).all(),
            "scheduled_payments": invoice.scheduled_payments.all(),
            "attachments": invoice.attachments.all(),
            "can_edit": can_edit,
            "can_void": can_void,
        },
    )


@login_required
@require_http_methods(["POST"])
def scheduled_payment_toggle(request, payment_id):
    """Mark a management scheduled payment paid/unpaid. Does not post treasury cash."""
    payment = get_object_or_404(
        SalesInvoiceScheduledPayment.objects.select_related("invoice"),
        pk=payment_id,
    )
    if payment.invoice.status == SalesInvoice.Status.VOIDED:
        messages.error(request, "Cannot update payments on a voided invoice.")
    else:
        want_paid = (request.POST.get("is_paid") or "").strip().lower() in ("1", "true", "on", "yes")
        payment.mark_paid(want_paid)
        messages.success(
            request,
            f"Payment {payment.amount} marked {'paid' if payment.is_paid else 'unpaid'}.",
        )
    next_url = (request.POST.get("next") or "").strip()
    if next_url and url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return redirect(next_url)
    return redirect("sales:scheduled_payment_list")


@login_required
@require_http_methods(["POST"])
def scheduled_payment_update_note(request, payment_id):
    """Update the note on a scheduled client payment from the Client payments page."""
    payment = get_object_or_404(
        SalesInvoiceScheduledPayment.objects.select_related("invoice"),
        pk=payment_id,
    )
    if payment.invoice.status == SalesInvoice.Status.VOIDED:
        messages.error(request, "Cannot update payments on a voided invoice.")
    else:
        payment.note = (request.POST.get("note") or "").strip()
        payment.save(update_fields=["note", "updated_at"])
        messages.success(request, "Payment note saved.")
    next_url = (request.POST.get("next") or "").strip()
    if next_url and url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return redirect(next_url)
    return redirect("sales:scheduled_payment_list")


@login_required
def invoice_pdf(request, invoice_id):
    invoice = get_object_or_404(
        SalesInvoice.objects.select_related("client", "main_destination", "sales_employee"),
        pk=invoice_id,
    )
    version = (request.GET.get("version") or "client").lower()
    show_costs = version == "accountant" and not request.user.groups.filter(name="Sales").exists()
    lines = invoice.lines.select_related("service_type", "supplier", "destination").all()
    pdf_title = "INVOICE"
    if show_costs:
        pdf_title = "INVOICE — Accountant Copy"
    client_name = invoice.client.name_en if invoice.client_id else "Draft"
    subtitle_parts = [invoice.invoice_no, client_name]
    if invoice.main_destination_id:
        subtitle_parts.append(invoice.main_destination.name)
    return render_or_pdf(
        request,
        "sales/invoice_pdf.html",
        {
            "invoice": invoice,
            "lines": lines,
            "show_costs": show_costs,
            "pdf_report_title": pdf_title,
            "pdf_report_subtitle": " — ".join(subtitle_parts),
            "pdf_currency": invoice.currency,
            "pdf_account_range": f"Client: {client_name}",
        },
        export_filename(
            "Invoice",
            invoice.invoice_no,
            client_name,
            "accountant" if show_costs else "client",
        ),
    )


@login_required
@require_http_methods(["POST"])
def invoice_delete_attachment(request, invoice_id, attachment_id):
    invoice = get_object_or_404(SalesInvoice, pk=invoice_id)
    if not invoice.is_editable():
        messages.error(request, "Attachments cannot be removed from voided invoices.")
        return redirect("sales:invoice_open", invoice_id=invoice.id)
    att = get_object_or_404(SalesInvoiceAttachment, pk=attachment_id, invoice=invoice)
    att.file.delete(save=False)
    att.delete()
    messages.success(request, "Attachment removed.")
    return redirect("sales:invoice_edit", invoice_id=invoice.id)


@login_required
@require_http_methods(["POST"])
def invoice_delete(request, invoice_id):
    invoice = get_object_or_404(SalesInvoice, pk=invoice_id)
    invoice_no = invoice.invoice_no
    next_url = (request.POST.get("next") or "").strip()
    redirect_target = (
        next_url
        if next_url
        and url_has_allowed_host_and_scheme(
            next_url,
            allowed_hosts={request.get_host()},
            require_https=request.is_secure(),
        )
        else reverse("sales:invoice_list")
    )
    try:
        with transaction.atomic():
            _prepare_invoice_for_deletion(invoice)
            invoice.delete()
        log_audit("DELETE_INVOICE", invoice, actor=request.user, before={"invoice_no": invoice_no})
        messages.success(request, f"Invoice {invoice_no} deleted.")
    except (ProtectedError, ValueError) as exc:
        messages.error(
            request,
            str(exc)
            if isinstance(exc, ValueError)
            else "Cannot delete this invoice because it is linked to other records.",
        )
        return redirect("sales:invoice_open", invoice_id=invoice_id)
    return redirect(redirect_target)


@login_required
def post_invoice(request, invoice_id):
    """Posting is automatic on save; keep URL for old bookmarks."""
    messages.info(request, "Invoices are saved and updated automatically. Use Edit to change this invoice.")
    return redirect("sales:invoice_edit", invoice_id=invoice_id)


@login_required
@require_http_methods(["POST"])
def void_invoice(request, invoice_id):
    invoice = get_object_or_404(SalesInvoice, pk=invoice_id)
    reason = request.POST.get("reason") or "Manual void"
    try:
        invoice.void(request.user, reason)
        log_document_event(DocumentEventLog.EventType.VOIDED, invoice, request.user, {"reason": reason})
        log_audit("VOID_INVOICE", invoice, actor=request.user, reason=reason)
        messages.success(request, f"Invoice {invoice.invoice_no} voided.")
    except Exception as exc:
        messages.error(request, str(exc))
    return redirect("sales:invoice_list")


@login_required
def adjust_invoice(request, invoice_id):
    invoice = get_object_or_404(SalesInvoice, pk=invoice_id)
    if invoice.status != SalesInvoice.Status.POSTED:
        messages.error(request, "Only posted invoices can be adjusted.")
        return redirect("sales:invoice_list")
    if not (request.user.is_superuser or request.user.groups.filter(name__in=["Accounting", "Admin"]).exists()):
        messages.error(request, "Only Accounting/Admin can adjust posted invoices.")
        return redirect("sales:invoice_list")
    if invoice.allocations.exists():
        messages.error(request, "Cannot adjust invoice with existing allocations. De-allocate first.")
        return redirect("sales:invoice_list")

    if request.method == "POST":
        reason = request.POST.get("reason", "").strip()
        if not reason:
            messages.error(request, "Adjustment reason is required.")
            return render(request, "sales/invoice_adjust_form.html", {"invoice": invoice})
        with transaction.atomic():
            old_invoice_no = invoice.invoice_no
            old_invoice_id = invoice.id
            corrected = SalesInvoice.objects.create(
                invoice_no=_next_temp_invoice_no(),
                client=invoice.client,
                file=invoice.file,
                sales_employee=invoice.sales_employee,
                package_type=invoice.package_type,
                issue_date=invoice.issue_date,
                due_date=invoice.due_date,
                currency=invoice.currency,
                exchange_rate_to_usd=invoice.exchange_rate_to_usd,
                grand_total=invoice.grand_total,
                grand_total_usd=Decimal("0.00"),
                subtotal_usd=Decimal("0.00"),
                discount_total_usd=Decimal("0.00"),
                status=SalesInvoice.Status.DRAFT,
            )
            SalesInvoiceLine.objects.bulk_create(
                [
                    SalesInvoiceLine(
                        invoice=corrected,
                        service_type=line.service_type,
                        line_data=line.line_data or {},
                        line_employee=line.line_employee,
                        supplier=line.supplier,
                        service_instance=line.service_instance,
                        qty=line.qty,
                        sell_price=line.sell_price,
                        cost_price=line.cost_price,
                        line_discount=line.line_discount,
                        sell_price_usd=line.sell_price_usd,
                        cost_price_usd=line.cost_price_usd,
                        line_discount_usd=line.line_discount_usd,
                        service_date=line.service_date,
                        destination=line.destination,
                        notes=line.notes,
                        sort_order=line.sort_order,
                    )
                    for line in invoice.lines.all()
                ]
            )
            corrected.refresh_from_db()
            corrected.recalc_totals_from_lines()
            corrected.recalc_usd_amounts()
            invoice.void(request.user, f"Adjusted to {corrected.invoice_no}. Reason: {reason}")
            log_document_event(
                DocumentEventLog.EventType.VOIDED,
                invoice,
                request.user,
                {"reason": reason, "adjusted_to": corrected.invoice_no},
            )
            invoice.delete()
            log_document_event(
                DocumentEventLog.EventType.CREATED,
                corrected,
                request.user,
                {"adjusted_from": old_invoice_no, "reason": reason},
            )
            log_audit(
                "ADJUST_INVOICE",
                corrected,
                actor=request.user,
                reason=reason,
                before={"invoice_no": old_invoice_no, "invoice_id": str(old_invoice_id)},
                after={"invoice_no": corrected.invoice_no},
            )
        messages.success(
            request,
            f"Invoice {old_invoice_no} adjusted. Correction draft {corrected.invoice_no} created.",
        )
        return redirect("sales:invoice_edit", invoice_id=corrected.id)

    return render(request, "sales/invoice_adjust_form.html", {"invoice": invoice})
