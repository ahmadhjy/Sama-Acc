from functools import wraps
import mimetypes
from pathlib import Path

from django.contrib.auth.views import LoginView, LogoutView
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect

from portal.access import is_portal_user, portal_client_for
from portal.data import (
    build_portal_invoice_cards,
    build_portal_invoice_detail,
    build_portal_receipts,
    build_portal_schedule,
    build_portal_statement,
    portal_home_summary,
    portal_invoice_pdf_context,
    portal_payment_kind,
)
from portal.forms import PortalAuthenticationForm
from accounts_core.export_names import export_filename
from accounts_core.pdf_utils import render_or_pdf
from sales.models import SalesInvoice, SalesInvoiceAttachment
from treasury.models import Payment


def portal_login_required(view_func):
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect(f"{reverse('portal:login')}?next={request.path}")
        if not is_portal_user(request.user):
            return redirect("accounts_core:dashboard")
        client = portal_client_for(request.user)
        if client is None:
            return render(request, "portal/unavailable.html", status=403)
        request.portal_client = client
        return view_func(request, *args, **kwargs)

    return _wrapped


def _file_download(file_field, download_name):
    if not file_field:
        raise Http404()
    try:
        handle = file_field.open("rb")
    except (FileNotFoundError, OSError, ValueError):
        raise Http404()
    name = (download_name or Path(getattr(file_field, "name", "") or "download").name).strip() or "download"
    content_type, _ = mimetypes.guess_type(name)
    return FileResponse(
        handle,
        as_attachment=True,
        filename=name,
        content_type=content_type or "application/octet-stream",
    )


@method_decorator([csrf_protect, never_cache], name="dispatch")
class PortalLoginView(LoginView):
    template_name = "portal/login.html"
    authentication_form = PortalAuthenticationForm
    redirect_authenticated_user = False

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and is_portal_user(request.user):
            return redirect("portal:home")
        return super().dispatch(request, *args, **kwargs)

    def get_success_url(self):
        return reverse("portal:home")


class PortalLogoutView(LogoutView):
    next_page = "/portal/login/"
    http_method_names = ["post", "options"]


@portal_login_required
def home(request):
    client = request.portal_client
    first_name = (client.name_en or "there").split()[0]
    return render(
        request,
        "portal/home.html",
        {
            "client": client,
            "first_name": first_name,
            "summary": portal_home_summary(client),
        },
    )


@portal_login_required
def invoices(request):
    client = request.portal_client
    return render(
        request,
        "portal/invoices.html",
        {
            "client": client,
            "cards": build_portal_invoice_cards(client),
        },
    )


@portal_login_required
def invoice_detail(request, invoice_id):
    client = request.portal_client
    invoice = get_object_or_404(
        SalesInvoice.objects.prefetch_related("attachments"),
        pk=invoice_id,
        client=client,
        status__in=SalesInvoice.reporting_statuses(),
    )
    detail = build_portal_invoice_detail(invoice)
    return render_or_pdf(
        request,
        "portal/invoice_detail.html",
        {
            "client": client,
            "pdf_report_title": "INVOICE",
            "pdf_report_subtitle": invoice.invoice_no,
            "pdf_currency": invoice.currency,
            "pdf_hide_period": True,
            **detail,
            **portal_invoice_pdf_context(invoice, detail),
        },
        export_filename("Invoice", invoice.invoice_no, client.name_en),
    )


@portal_login_required
def statement(request):
    client = request.portal_client
    rows, tot_dr, tot_cr, closing = build_portal_statement(client)
    return render_or_pdf(
        request,
        "portal/statement.html",
        {
            "client": client,
            "rows": rows,
            "tot_dr": tot_dr,
            "tot_cr": tot_cr,
            "closing_balance": closing,
            "pdf_report_title": "Statement of Account",
            "pdf_report_subtitle": f"{client.name_en} ({client.client_code})",
            "pdf_account_name": client.name_en,
            "pdf_account_id": client.client_code,
            "pdf_hide_period": True,
            "pdf_currency": "USD",
        },
        export_filename("Statement", client.name_en, client.client_code),
    )


@portal_login_required
def payments(request):
    client = request.portal_client
    return render(
        request,
        "portal/payments.html",
        {
            "client": client,
            "receipts": build_portal_receipts(client),
            "rows": build_portal_schedule(client),
        },
    )


@portal_login_required
def receipt(request, payment_id):
    client = request.portal_client
    payment = get_object_or_404(
        Payment.objects.select_related("client", "attachment"),
        pk=payment_id,
        client=client,
        party_type=Payment.PartyType.CLIENT,
        status=Payment.Status.POSTED,
    )
    kind = portal_payment_kind(payment)
    return render_or_pdf(
        request,
        "portal/receipt.html",
        {
            "client": client,
            "payment": payment,
            "receipt_kind": kind,
            "pdf_client_facing": True,
            "pdf_hide_period": True,
            "pdf_report_title": "RECEIPT",
            "pdf_report_subtitle": payment.receipt_no,
            "pdf_currency": payment.currency,
        },
        export_filename("Receipt", payment.receipt_no, client.name_en),
    )


@portal_login_required
def invoice_attachment(request, invoice_id, attachment_id):
    client = request.portal_client
    invoice = get_object_or_404(
        SalesInvoice,
        pk=invoice_id,
        client=client,
        status__in=SalesInvoice.reporting_statuses(),
    )
    att = get_object_or_404(SalesInvoiceAttachment, pk=attachment_id, invoice=invoice)
    name = att.original_name or Path(att.file.name).name
    return _file_download(att.file, name)


@portal_login_required
def payment_attachment(request, payment_id):
    client = request.portal_client
    payment = get_object_or_404(
        Payment.objects.select_related("attachment"),
        pk=payment_id,
        client=client,
        party_type=Payment.PartyType.CLIENT,
        status=Payment.Status.POSTED,
    )
    att = payment.attachment
    if att is None or not att.file:
        raise Http404()
    name = Path(att.file.name).name
    return _file_download(att.file, name)
