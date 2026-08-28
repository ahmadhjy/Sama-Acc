from django.urls import path

from . import views

app_name = "portal"

urlpatterns = [
    path("login/", views.PortalLoginView.as_view(), name="login"),
    path("logout/", views.PortalLogoutView.as_view(), name="logout"),
    path("", views.home, name="home"),
    path("invoices/", views.invoices, name="invoices"),
    path("invoices/<uuid:invoice_id>/", views.invoice_detail, name="invoice_detail"),
    path("statement/", views.statement, name="statement"),
    path("payments/", views.payments, name="payments"),
    path("payments/<uuid:payment_id>/receipt/", views.receipt, name="receipt"),
]
