"""Real Services forms retain routes, posted names, tenant context and action guards."""

from datetime import UTC, datetime
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from django.template.loader import render_to_string
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from apps.businesses.models import Business
from apps.crm.models import Client

from . import tests as fixtures
from .forms import InvoiceDateFilterForm
from .models import Invoice


class ServicesInvoiceUITests(TestCase):
    def setUp(self):
        fixtures.BillingBusinessScopingTests.setUp(self)
        fixtures.BillingBusinessScopingTests._add_invoice_line(self)
        self.client.force_login(self.user)

    def test_services_editor_posts_original_names_and_retains_inline_client(self):
        response = self.client.get(reverse("invoice_create"))
        self.assertContains(response, 'data-invoice-workspace="editor"')
        for name in ("client_id", "description", "quantity", "unit_price", "notes"):
            self.assertContains(response, f'name="{name}"')
        self.assertContains(response, 'id="quick-client-form"')
        self.assertContains(response, reverse("invoice_quick_create_client"))
        self.assertContains(response, "csrfmiddlewaretoken")
        self.assertNotContains(response, self.other_business.name)

    def test_payment_action_precedes_download_and_viewer_is_read_only(self):
        self.invoice.status = Invoice.Status.SENT
        self.invoice.save(update_fields=["status"])
        response = self.client.get(reverse("invoice_detail", args=[self.invoice.pk]))
        html = response.content.decode()
        self.assertLess(html.index("Record customer payment"), html.index("Download PDF"))
        self.assertContains(response, 'onclick="window.print()">Print</button>')
        self.client.force_login(self.viewer_user)
        response = self.client.get(reverse("invoice_detail", args=[self.invoice.pk]))
        self.assertNotContains(response, "Record customer payment")
        self.assertNotContains(response, "Issue invoice")

    def test_edit_existing_and_new_line_prefixes_remain_distinct(self):
        response = self.client.get(reverse("invoice_edit", args=[self.invoice.pk]))
        for name in ("line_id", "quantity", "new_quantity", "new_unit_price"):
            self.assertContains(response, f'name="{name}"')
        self.assertContains(response, 'id="line-item-template" hidden')

    def test_client_profile_link_uses_current_workspace_and_shows_existing_details(self):
        client_url = reverse("staff_client_detail", args=[self.client_record.pk])
        list_response = self.client.get(reverse("invoice_list"))
        detail = self.client.get(reverse("invoice_detail", args=[self.invoice.pk]))
        for response in (list_response, detail):
            self.assertContains(response, f'href="{client_url}">Alicia Client</a>')
            self.assertContains(response, self.client_record.company_name)
        self.assertContains(detail, self.client_record.street_address)
        self.assertContains(detail, '<span class="d-none d-print-inline">Alicia Client</span>')
        self.assertEqual(self.client.get(client_url).status_code, 200)
        foreign_url = reverse("staff_client_detail", args=[self.other_client_record.pk])
        self.assertEqual(self.client.get(foreign_url).status_code, 404)

    def test_invoice_pages_apply_filters_before_pagination_and_keep_query_values(self):
        drafts = Invoice.objects.bulk_create(
            [
                Invoice(business=self.business, client=self.client_record, invoice_number=f"PAGE-{i}")
                for i in range(21)
            ]
        )
        self.invoice.status = Invoice.Status.SENT
        self.invoice.save(update_fields=["status"])
        url = reverse("invoice_list")
        params = {"lifecycle": "DRAFT", "scope": ["a&b", "c"]}
        first = self.client.get(url, params)
        self.assertEqual(first.context["invoice_page"].paginator.count, 21)
        self.assertEqual(list(first.context["invoices"]), list(reversed(drafts[1:])))
        self.assertContains(first, "Showing 1–20 of 21 invoices")
        next_link = f'?{first.context["invoice_page_query"]}&page=2'
        self.assertContains(first, next_link.replace("&", "&amp;"))
        second = self.client.get(url, parse_qs(urlsplit(next_link).query))
        self.assertEqual(list(second.context["invoices"]), drafts[:1])
        self.assertContains(second, "Showing 21–21 of 21 invoices")
        self.assertContains(second, 'rel="prev"')

    def test_invoice_inline_creation_accepts_only_a_name_and_keeps_client_scope(self):
        response = self.client.post(
            reverse("invoice_quick_create_client"), {"first_name": "Inline"}
        )
        self.assertEqual(response.status_code, 201)
        client = Client.objects.get(pk=response.json()["client"]["id"])
        self.assertEqual(client.business, self.business)
        self.assertEqual(
            (client.email, client.phone, client.company_name, client.street_address),
            ("", "", "", ""),
        )

    def test_business_local_date_filter_applies_before_paging_and_preserves_filters(self):
        self.business.timezone = "America/Lower_Princes"
        self.business.save(update_fields=["timezone"])
        invoices = Invoice.objects.bulk_create(
            [
                Invoice(business=self.business, client=self.client_record, invoice_number=f"DATE-{i}")
                for i in range(21)
            ]
        )
        inside = datetime(2026, 12, 22, 3, 59, tzinfo=UTC)
        Invoice.objects.filter(pk__in=[invoice.pk for invoice in invoices]).update(created_at=inside)
        Invoice.objects.filter(pk=self.invoice.pk).update(
            created_at=datetime(2026, 12, 22, 4, tzinfo=UTC)
        )
        response = self.client.get(
            reverse("invoice_list"),
            {"from_date": "2026-12-21", "lifecycle": "DRAFT", "page": 2},
        )
        self.assertEqual(response.context["invoice_page"].paginator.count, 21)
        self.assertEqual(list(response.context["invoices"]), invoices[:1])
        self.assertContains(response, 'from_date=2026-12-21&amp;lifecycle=DRAFT&amp;page=1')
        self.assertEqual(response.context["invoice_date_reset_query"], "lifecycle=DRAFT")

    def test_invoice_preview_uses_read_access_and_preserves_draft(self):
        self.invoice.notes = "Notes included in the customer document"
        self.invoice.save(update_fields=["notes"])
        before = Invoice.objects.filter(pk=self.invoice.pk).values().get()
        url = reverse("invoice_preview", args=[self.invoice.pk])
        self.client.force_login(self.viewer_user)
        response = self.client.get(url)
        self.assertContains(response, self.invoice.notes)
        self.assertContains(response, "Total Amount")
        self.assertNotContains(response, ">Draft<")
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertNotIn("Content-Disposition", response.headers)
        self.assertEqual(self.client.post(url).status_code, 405)
        foreign_url = reverse("invoice_preview", args=[self.other_invoice.pk])
        self.assertEqual(self.client.get(foreign_url).status_code, 404)
        self.assertEqual(Invoice.objects.filter(pk=self.invoice.pk).values().get(), before)
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 302)

    def test_issuance_freezes_footer_across_preview_and_print(self):
        self.business.invoice_footer = "Original company details"
        self.business.save(update_fields=["invoice_footer"])
        self.invoice.notes = "Retained invoice notes"
        self.invoice.save(update_fields=["notes"])
        stale_invoice = Invoice.objects.get(pk=self.invoice.pk)
        issue_url = reverse("invoice_change_status", args=[self.invoice.pk])
        self.assertEqual(self.client.post(issue_url, {"status": "SENT"}).status_code, 302)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, Invoice.Status.SENT)
        self.assertEqual(self.invoice.invoice_footer_snapshot, "Original company details")
        stale_invoice.save(update_fields=["invoice_footer_snapshot"])
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.invoice_footer_snapshot, "Original company details")

        self.business.invoice_footer = "Updated company details"
        self.business.save(update_fields=["invoice_footer"])
        preview = self.client.get(reverse("invoice_preview", args=[self.invoice.pk]))
        self.assertContains(preview, "Original company details")
        self.assertNotContains(preview, "Updated company details")
        self.assertNotContains(preview, "Retained invoice notes")
        detail = self.client.get(reverse("invoice_detail", args=[self.invoice.pk]))
        self.assertContains(detail, 'class="internal-notes d-print-none"')
        self.assertContains(detail, 'class="internal-notes d-none d-print-block"')
        self.assertContains(detail, "Original company details")
        self.assertContains(detail, "Retained invoice notes")

    @patch("apps.billings.views.send_invoice_email")
    def test_first_successful_email_freezes_footer_without_issuing_the_draft(self, deliver):
        url = reverse("invoice_email_send", args=[self.invoice.pk])
        self.business.invoice_footer = "Footer on failed attempt"
        self.business.save(update_fields=["invoice_footer"])
        deliver.return_value = False
        self.assertEqual(self.client.post(url).status_code, 302)
        self.invoice.refresh_from_db()
        self.assertIsNone(self.invoice.invoice_footer_snapshot)
        self.assertEqual(self.invoice.email_send_count, 0)

        self.business.invoice_footer = "Footer on sent draft"
        self.business.save(update_fields=["invoice_footer"])
        deliver.return_value = True
        self.assertEqual(self.client.post(url).status_code, 302)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.invoice_footer_snapshot, "Footer on sent draft")
        self.assertEqual(self.invoice.status, Invoice.Status.DRAFT)
        self.assertEqual(self.invoice.email_send_count, 1)

        self.business.invoice_footer = "New default"
        self.business.save(update_fields=["invoice_footer"])
        self.assertEqual(self.client.post(url).status_code, 302)
        issue = self.client.post(
            reverse("invoice_change_status", args=[self.invoice.pk]), {"status": "SENT"}
        )
        self.assertEqual(issue.status_code, 302)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, Invoice.Status.SENT)
        self.assertEqual(self.invoice.invoice_footer_snapshot, "Footer on sent draft")
        self.assertEqual(self.invoice.email_send_count, 2)

    def test_logistics_does_not_load_services_assets(self):
        # Access the shared templates with an existing request/context; rendering proves
        # vertical dispatch without manufacturing Logistics subscription/access grants.
        from django.template.loader import render_to_string

        response = self.client.get(reverse("invoice_list"))
        context = (
            response.context.flatten()
            if hasattr(response.context, "flatten")
            else response.context[-1].flatten()
        )
        self.business.vertical = "LOGISTICS"
        context["current_business"] = self.business
        html = render_to_string(
            "billings/invoice_list.html", context, request=response.wsgi_request
        )
        self.assertNotIn("assets/css/services-invoices.css", html)
        self.assertNotIn("mm-services-invoices", html)


class InvoiceClientLinkTemplateTests(SimpleTestCase):
    def test_foreign_missing_and_crm_restricted_clients_have_no_link(self):
        business = Business(pk=15)
        client = Client(pk=27, business_id=15, first_name="Casey")
        cases = ((None, True), (Client(pk=28, business_id=91), True), (client, False))
        for record, can_view in cases:
            with self.subTest(record=record, can_view=can_view):
                html = render_to_string(
                    "billings/services/invoices/client_name.html",
                    {
                        "client": record,
                        "current_business": business,
                        "can_view_invoice_client": can_view,
                    },
                )
                self.assertNotIn("href=", html)


class InvoiceDateFilterTests(SimpleTestCase):
    def test_single_day_uses_local_boundaries_across_daylight_saving(self):
        business = Business(timezone="Europe/Amsterdam")
        for field in ("from_date", "to_date"):
            with self.subTest(field=field):
                invoices = Mock()
                form = InvoiceDateFilterForm({field: "2026-03-29"}, business=business)
                form.filter_invoices(invoices)
                invoices.filter.assert_called_once_with(
                    created_at__gte=datetime(2026, 3, 28, 23, tzinfo=UTC)
                )
                invoices.filter.return_value.filter.assert_called_once_with(
                    created_at__lt=datetime(2026, 3, 29, 22, tzinfo=UTC)
                )

    def test_invalid_dates_and_reversed_ranges_do_not_return_unfiltered_invoices(self):
        business = Business(timezone="UTC")
        for data in (
            {"from_date": "2026-02-30"},
            {"from_date": "2026-03-29", "to_date": "2026-03-28"},
        ):
            with self.subTest(data=data):
                invoices = Mock()
                form = InvoiceDateFilterForm(data, business=business)
                self.assertIs(form.filter_invoices(invoices), invoices.none.return_value)
                self.assertFalse(form.is_valid())
                invoices.filter.assert_not_called()
