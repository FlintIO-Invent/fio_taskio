"""Real Services forms retain routes, posted names, tenant context and action guards."""

from urllib.parse import parse_qs, urlsplit

from django.template.loader import render_to_string
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from apps.businesses.models import Business
from apps.crm.models import Client

from . import tests as fixtures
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
