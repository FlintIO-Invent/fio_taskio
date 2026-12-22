from django.urls import path

from .payment_views import invoice_payment_adjust, invoice_payment_record
from .views import (
    invoice_change_status,
    invoice_create,
    invoice_create_from_appointment,
    invoice_create_from_client,
    invoice_delete,
    invoice_detail,
    invoice_edit,
    invoice_email_send,
    invoice_list,
    invoice_pdf_download,
    invoice_preview,
    invoice_quick_create_client,
)

urlpatterns = [
    path(
        "<int:invoice_id>/payments/record/", invoice_payment_record, name="invoice_payment_record"
    ),
    path(
        "<int:invoice_id>/payments/<int:payment_id>/adjust/",
        invoice_payment_adjust,
        name="invoice_payment_adjust",
    ),
    path("", invoice_list, name="invoice_list"),
    path("create/", invoice_create, name="invoice_create"),
    path(
        "clients/quick-create/",
        invoice_quick_create_client,
        name="invoice_quick_create_client",
    ),
    path(
        "from-appointment/<int:appointment_id>/",
        invoice_create_from_appointment,
        name="invoice_create_from_appointment",
    ),
    path(
        "from-client/<int:client_id>/",
        invoice_create_from_client,
        name="invoice_create_from_client",
    ),
    path("<int:invoice_id>/", invoice_detail, name="invoice_detail"),
    path("<int:invoice_id>/pdf/", invoice_pdf_download, name="invoice_pdf_download"),
    path("<int:invoice_id>/preview/", invoice_preview, name="invoice_preview"),
    path("<int:invoice_id>/email/", invoice_email_send, name="invoice_email_send"),
    path("<int:invoice_id>/edit/", invoice_edit, name="invoice_edit"),
    path("<int:invoice_id>/delete/", invoice_delete, name="invoice_delete"),
    path("<int:invoice_id>/change-status/", invoice_change_status, name="invoice_change_status"),
]
