import uuid
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from apps.billings.models import Invoice, InvoicePayment
from apps.billings.services import change_invoice_status
from apps.businesses.models import CurrencyConfiguration
from apps.businesses.utils import CURRENT_BUSINESS_SESSION_KEY
from apps.crm.models import BusinessService

from .models import LogisticsCharge
from .test_reviewed_charge_currency import ReviewedPricingFixture


class PricingCurrencyIntegrationTests(ReviewedPricingFixture, TestCase):
    def login_as(self, user, business):
        self.client.force_login(user)
        session = self.client.session
        session[CURRENT_BUSINESS_SESSION_KEY] = business.pk
        session.save()

    def settings_action(self, action, **fields):
        return self.client.post(
            reverse("business_settings"),
            {"section": "logistics_currency", "currency_action": action, **fields},
        )

    def test_owner_activates_after_admin_publication_and_staff_cannot_read_or_write(self):
        owner = self.user
        admin = self.member("admin").user
        staff = self.member("staff").user
        self.assertContains(
            self.client.get(reverse("business_settings")), "Single-currency charge entry"
        )
        self.login_as(admin, self.business)
        self.assertEqual(
            self.settings_action(
                "supported", **{"supported-currencies": ["USD", "XCD", "EUR"]}
            ).status_code,
            302,
        )
        publication = {
            "rates-reference": "XCD",
            "rates-rate_EUR": "0",
            "rates-rate_USD": "2.7000",
            "rates-reason": "Synthetic publication",
            "rates-publish": "on",
        }
        self.assertContains(
            self.settings_action("publish", **publication), "Exchange rates must be positive"
        )
        publication["rates-rate_EUR"] = "2.9214"
        self.assertEqual(self.settings_action("publish", **publication).status_code, 302)
        self.assertEqual(
            self.settings_action("activate", **{"activation-activate": "on"}).status_code, 403
        )
        self.login_as(staff, self.business)
        self.assertNotContains(
            self.client.get(reverse("business_settings")), "Published rate history"
        )
        self.assertEqual(self.settings_action("publish", **publication).status_code, 403)
        self.login_as(owner, self.business)
        self.assertEqual(
            self.settings_action("activate", **{"activation-activate": "on"}).status_code, 302
        )
        self.assertContains(self.client.get(reverse("business_settings")), "Multi-currency enabled")
        self.assertEqual(self.settings_action("deactivate").status_code, 403)
        self.assertTrue(CurrencyConfiguration.objects.get(business=self.business).is_enabled)

    def test_services_settings_and_catalogue_do_not_enter_pricing_mode(self):
        self.login_as(self.user, self.service)
        self.assertNotContains(
            self.client.get(reverse("business_settings")), "Pricing &amp; Currencies"
        )
        self.assertEqual(self.settings_action("activate").status_code, 403)
        self.assertNotContains(
            self.client.get(reverse("business_service_create")), "Original currency"
        )
        self.assertFalse(CurrencyConfiguration.objects.filter(business=self.service).exists())

    def test_location_picker_active_codes_inheritance_and_cross_tenant_scope(self):
        self.setup_currencies()
        location = self.site("EUR-HUB", "EUR")
        foreign = self.site("OUTSIDE", business=self.other, actor=self.other_user)
        url = reverse("logistics_location_edit", args=[location.pk])
        self.assertContains(self.client.get(url), "Inherit " + self.business.currency)
        data = {
            "name": location.name,
            "location_type": "HUB",
            "is_active": "on",
            "default_currency": "ANG",
        }
        self.assertContains(self.client.post(url, data), "Select a valid choice")
        location.refresh_from_db()
        self.assertEqual(location.default_currency, "EUR")
        data["default_currency"] = ""
        self.assertEqual(self.client.post(url, data).status_code, 302)
        location.refresh_from_db()
        self.assertIsNone(location.default_currency)
        self.assertEqual(
            self.client.get(reverse("logistics_location_edit", args=[foreign.pk])).status_code, 404
        )

    def test_catalogue_pair_requires_confirmation_and_stale_edit_cannot_overwrite(self):
        self.setup_currencies()
        service = self.tariff()
        url = reverse("business_service_update", args=[service.pk])
        original_revision = service.updated_at.isoformat()
        data = {
            "name": service.name,
            "unit_price": "72.00",
            "tax_rate": "10.00",
            "is_active": "on",
            "original_currency": "EUR",
            "price_revision": original_revision,
        }
        first = self.client.post(url, data)
        self.assertContains(first, "Confirm the original denomination")
        service.refresh_from_db()
        self.assertEqual((service.unit_price, service.original_currency), (Decimal("60.00"), "USD"))
        data.update(confirm_currency_change="on", currency_reason="Verified tariff source")
        self.assertEqual(self.client.post(url, data).status_code, 302)
        service.refresh_from_db()
        self.assertEqual((service.unit_price, service.original_currency), (Decimal("72.00"), "EUR"))
        data["unit_price"] = "73.00"
        self.assertContains(self.client.post(url, data), "The saved service changed")
        service.refresh_from_db()
        self.assertEqual(service.unit_price, Decimal("72.00"))
        self.login_as(self.other_user, self.other)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_catalogue_new_pair_and_published_estimate(self):
        self.setup_currencies()
        response = self.client.post(
            reverse("business_service_create"),
            {
                "name": "Synthetic new tariff",
                "unit_price": "60.00",
                "tax_rate": "0",
                "is_active": "on",
                "original_currency": "USD",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            BusinessService.objects.get(name="Synthetic new tariff").original_currency, "USD"
        )
        url = reverse("business_service_list")
        self.assertNotContains(self.client.get(url), "Estimate EUR 55.45")
        self.assertContains(
            self.client.get(url, {"estimate_currency": "EUR"}), "Estimate EUR 55.45"
        )
        self.publish(rates={"USD": "2.7"})
        self.assertContains(
            self.client.get(url, {"estimate_currency": "EUR"}), "Estimate unavailable"
        )

    def test_html_review_refresh_explicit_confirmation_and_exact_retry(self):
        self.setup_currencies()
        self.set_tax("10")
        self.select(self.site("GLP", "EUR"))
        tariff = self.tariff()
        url = reverse("logistics_parcel_charge", args=[self.parcel().pk]) + "?registration=1"
        data = {
            "review_ui": "1",
            "pricing_action": "review",
            "charge_type": "service",
            "service": tariff.pk,
            "quantity": 3,
            "idempotency_key": str(uuid.uuid4()),
        }
        response = self.client.post(url, data)
        self.assertContains(response, "EUR 182.99")
        quote = response.context["review"]
        self.assertFalse(LogisticsCharge.objects.exists())
        self.publish(rates={"USD": "2.8", "EUR": "2.9214"})
        data.update(pricing_action="confirm", review_token=quote.token)
        refreshed = self.client.post(url, data)
        self.assertContains(refreshed, "Confirm refreshed charge", status_code=409)
        self.assertContains(refreshed, "EUR 182.99", status_code=409)
        self.assertContains(refreshed, "EUR 189.78", status_code=409)
        self.assertFalse(LogisticsCharge.objects.exists())
        data["review_token"] = refreshed.context["review"].token
        for _ in range(2):
            self.assertEqual(self.client.post(url, data).status_code, 302)
        charge = LogisticsCharge.objects.get()
        self.assertEqual(
            (charge.currency_snapshot, charge.total, charge.pricing_evidence.tax_amount),
            ("EUR", Decimal("172.53"), Decimal("17.25")),
        )

    def test_shipment_html_manual_amount_is_entered_in_transaction_currency(self):
        from .shipment_services import assign_parcel, create_shipment

        self.setup_currencies()
        self.select(self.site("GLP", "EUR"))
        shipment = create_shipment(
            business=self.business, actor=self.user, origin="Miami", destination="Curacao"
        )
        assign_parcel(
            business=self.business, actor=self.user, shipment=shipment, parcel=self.parcel()
        )
        url = reverse("logistics_shipment_charge", args=[shipment.pk])
        data = {
            "review_ui": "1",
            "pricing_action": "review",
            "charge_type": "custom",
            "quantity": 1,
            "description": "Agreed handling",
            "unit_price": "45.00",
            "manual_reason": "Agreed transaction amount",
            "idempotency_key": uuid.uuid4(),
        }
        quote = self.client.post(url, data)
        self.assertContains(quote, "EUR 45.00")
        data.update(pricing_action="confirm", review_token=quote.context["review"].token)
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.assertEqual(shipment.charges.get().unit_price, Decimal("45.00"))

    def test_invoice_selection_preserves_confirmed_tax_and_never_silently_splits(self):
        self.setup_currencies()
        self.select(self.site("GLP", "EUR"))
        self.set_tax("10")
        parcel = self.parcel()
        first = self.confirm(self.manual("0.05", parcel=parcel))
        second = self.confirm(self.manual("0.05", parcel=parcel, occurrence_reference="second"))
        foreign = self.confirm(
            self.manual(
                "1.00", parcel=parcel, transaction_currency="USD", occurrence_reference="foreign"
            )
        )
        url = reverse("logistics_parcel_invoice", args=[parcel.pk])
        self.assertContains(self.client.get(url), "Confirmed tax EUR 0.01")
        self.assertContains(
            self.client.post(url, {"charges": [first.pk, second.pk]}), "Use a separate Invoice"
        )
        self.assertContains(self.client.post(url, {"charges": [first.pk, foreign.pk]}), "currency")
        self.assertFalse(Invoice.objects.filter(business=self.business).exists())
        self.assertEqual(self.client.post(url, {"charges": [first.pk]}).status_code, 302)
        invoice = Invoice.objects.get(business=self.business)
        self.assertEqual((invoice.currency_code, invoice.tax), ("EUR", Decimal("0.01")))
        self.assertContains(self.client.get(url), "Subtotal USD 1.00")

    def test_receipt_invoice_dashboard_and_download_render_saved_currency(self):
        self.setup_currencies()
        self.select(self.site("GLP", "EUR"))
        self.set_tax("10")
        invoice = self.bill(self.confirm(self.inputs(service=self.tariff())))
        invoice = change_invoice_status(
            business=self.business, actor=self.user, invoice=invoice, status="SENT"
        )
        url = reverse("invoice_payment_record", args=[invoice.pk])
        self.assertContains(self.client.get(url), "Invoice currency <strong>EUR</strong>")
        self.assertEqual(
            self.client.post(
                url,
                {
                    "amount": "20.00",
                    "currency": "EUR",
                    "method": "CASH",
                    "reference": "SYNTHETIC-REC-20",
                    "idempotency_key": uuid.uuid4(),
                },
            ).status_code,
            302,
        )
        self.assertEqual(InvoicePayment.objects.get(invoice=invoice).currency, "EUR")
        details = self.client.get(reverse("invoice_detail", args=[invoice.pk]))
        self.assertContains(details, "Saved invoice currency <strong>EUR</strong>")
        self.assertContains(details, "SYNTHETIC-REC-20")
        pdf = self.client.get(reverse("invoice_pdf_download", args=[invoice.pk]))
        self.assertEqual(pdf["Content-Type"], "application/pdf")
        self.assertTrue(pdf.content.startswith(b"%PDF"))
        usd = self.confirm(self.manual("35.00", transaction_currency="USD"))
        self.bill(usd)
        dash = reverse("agent_dashboard")
        summary = self.client.get(dash)
        self.assertContains(summary, "Grouped by saved invoice currency")
        self.assertContains(summary, "EUR 20.00")
        self.assertContains(summary, "USD 38.50")
        self.login_as(self.member("staff").user, self.business)
        self.assertNotContains(self.client.get(dash), "Grouped by saved invoice currency")

    def test_cancellation_and_completed_refund_route_use_original_receipt_currency(self):
        from apps.billings.payment_services import record_invoice_payment

        from .parcel_services import change_parcel_status

        self.setup_currencies()
        self.select(self.site("GLP", "EUR"))
        self.set_tax("10")
        charge = self.confirm(self.inputs(service=self.tariff()))
        invoice = change_invoice_status(
            business=self.business, actor=self.user, invoice=self.bill(charge), status="SENT"
        )
        receipt = record_invoice_payment(
            business=self.business,
            actor=self.user,
            invoice=invoice,
            amount="61.00",
            currency="EUR",
            method="CASH",
            idempotency_key=uuid.uuid4(),
            reference="RECEIPT-EUR",
        )
        change_parcel_status(
            business=self.business, actor=self.user, parcel=charge.parcel, status="CANCELLED"
        )
        url = reverse("logistics_parcel_cancellation_settlement", args=[charge.parcel_id])
        self.business.cancellation_service_charge = Decimal("2.00")
        self.business.save(update_fields=["cancellation_service_charge"])
        self.assertContains(self.client.get(url), "Accounting reconciliation")
        self.business.cancellation_service_charge = Decimal("0.00")
        self.business.save(update_fields=["cancellation_service_charge"])
        response = self.client.post(
            url,
            {
                "reason_reference": "Synthetic cancellation",
                "idempotency_key": uuid.uuid4(),
            },
        )
        self.assertTrue(response.context["confirmation"])
        self.assertEqual(
            self.client.post(url, {"confirmation": response.context["confirmation"]}).status_code,
            302,
        )
        settlement = self.client.get(url)
        self.assertContains(settlement, "Saved settlement currency <strong>EUR</strong>")
        refund_url = settlement.context["refunds"][0]["url"]
        self.assertContains(
            self.client.get(refund_url), "Original receipt currency <strong>EUR</strong>"
        )
        credit = settlement.context["credits"][0]["credit"]
        refund = self.client.post(
            refund_url,
            {
                "action": "REFUND",
                "amount": "55.45",
                "currency": "EUR",
                "reference": "REFUND-EUR",
                "reason_reference": "Synthetic cancellation",
                "cancellation_credit": credit.pk,
                "idempotency_key": uuid.uuid4(),
            },
        )
        self.assertEqual(refund.status_code, 302)
        saved = InvoicePayment.objects.get(original=receipt, kind="REFUND")
        self.assertEqual((saved.currency, saved.amount), ("EUR", Decimal("55.45")))

    def test_legacy_charge_form_remains_on_single_currency_path(self):
        parcel = self.parcel()
        url = reverse("logistics_parcel_charge", args=[parcel.pk])
        self.assertNotContains(self.client.get(url), 'name="review_ui"')
        response = self.client.post(
            url,
            {
                "charge_type": "custom",
                "description": "Legacy agreed charge",
                "unit_price": "45.00",
                "quantity": 1,
                "idempotency_key": uuid.uuid4(),
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(parcel.charges.get().currency_snapshot, self.business.currency)
