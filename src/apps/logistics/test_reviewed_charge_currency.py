import time
import uuid
from decimal import Decimal
from unittest import skipUnless
from unittest.mock import patch

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse

from apps.billings.cancellation_services import confirm_cancellation, review_cancellation
from apps.billings.models import Invoice, InvoiceLine
from apps.billings.payment_services import adjust_invoice_payment, record_invoice_payment
from apps.billings.services import change_invoice_status
from apps.businesses.currency_services import (
    set_currency_opt_in,
    set_supported_currencies,
    verify_service_currency,
)
from apps.businesses.utils import CURRENT_BUSINESS_SESSION_KEY
from apps.crm.models import BusinessService

from . import test_concurrency as concurrency
from . import test_currency_foundation as fixtures
from .billing_services import add_charge, correct_charge, invoice_charges, review_charge
from .charge_pricing import REVIEW_MAX_AGE, ChargeReviewRequired
from .financial_coverage import coverage_for_parcels
from .location_access_services import (
    review_location_access,
    select_work_location,
    set_location_assignment,
)
from .location_services import save_location
from .models import (
    ChargePricingEvidence,
    LogisticsCharge,
    LogisticsChargeParcel,
    LogisticsLocationAssignment,
)
from .parcel_services import change_parcel_status
from .shipment_services import assign_parcel, create_shipment

D = Decimal


class ReviewedPricingFixture(fixtures.CurrencyFixtures):
    def setup_currencies(self):
        self.configured_version = self.configure()
        self.enable()

    def site(self, code, currency=None, *, country="US", business=None, actor=None):
        return save_location(
            business=business or self.business,
            actor=actor or self.user,
            name=code,
            code=code,
            location_type="HUB",
            country_code=country,
            default_currency=currency,
        )

    def select(self, site, actor=None):
        return select_work_location(business=self.business, actor=actor or self.user, location=site)

    def change_site(self, site, currency):
        return save_location(
            business=self.business,
            actor=self.user,
            location=site,
            default_currency=currency,
        )

    def tariff(self, currency="USD", amount="60.00"):
        service = self.service_price(unit_price=D(amount))
        return verify_service_currency(
            business=self.business,
            actor=self.user,
            service_id=service.pk,
            currency=currency,
            expected_unit_price=amount,
            reason="Confirmed synthetic tariff denomination",
        )

    def inputs(self, **fields):
        if not any(kind in fields for kind in ("parcel", "shipment")):
            fields["parcel"] = self.parcel()
        return {
            "business": self.business,
            "actor": self.user,
            "idempotency_key": uuid.uuid4(),
            **fields,
        }

    def confirm(self, request, review=None):
        if review is None:
            review = review_charge(**request)
        return add_charge(**request, review_token=review.token)

    def bill(self, *charges, invoice=None):
        return invoice_charges(
            business=self.business,
            actor=self.user,
            charge_ids=[charge.pk for charge in charges],
            invoice=invoice,
        )

    def set_tax(self, rate):
        self.business.tax_rate = D(rate)
        self.business.save(update_fields=["tax_rate"])

    def manual(self, amount, **fields):
        return self.inputs(
            description="Agreed handling",
            unit_price=amount,
            manual_reason="Synthetic quote",
            **fields,
        )


class ReviewedPricingTests(ReviewedPricingFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.setup_currencies()

    def test_synthetic_tariffs_follow_the_site_currency_without_changing_service(self):
        usd, eur = self.tariff(), self.tariff("EUR", "20.00")
        matrix = (
            ("DOM", "DM", "XCD", "162.00", "58.43"),
            ("SXM", "SX", "USD", "60.00", "21.64"),
            ("GLP", "GP", "EUR", "55.45", "20.00"),
            ("SKB", "KN", "XCD", "162.00", "58.43"),
            ("AXA", "AI", "XCD", "162.00", "58.43"),
        )
        for label, country, currency, usd_result, eur_result in matrix:
            site = self.site(label, currency, country=country)
            self.select(site)
            for service, expected in ((usd, usd_result), (eur, eur_result)):
                with self.subTest(site=site.code, service=service.original_currency):
                    request = self.inputs(service=service)
                    review = review_charge(**request)
                    self.assertEqual(review.resolution.code, currency)
                    self.assertEqual(review.unit_price, D(expected))
                    charge = self.confirm(request, review)
                    evidence = charge.pricing_evidence
                    self.assertEqual(
                        (charge.service_id, charge.currency_snapshot), (service.pk, currency)
                    )
                    self.assertEqual(evidence.original_currency, service.original_currency)
                    self.assertEqual(evidence.original_unit_price, service.unit_price)
                    self.assertEqual(evidence.operating_location_id_snapshot, site.pk)
                    self.assertEqual(evidence.transaction_currency_source, "location")
        self.select(self.site("EU-HUB", "EUR"))
        three = self.confirm(self.inputs(service=usd, quantity=3))
        self.assertEqual(three.total, D("166.35"))
        self.assertEqual(three.pricing_evidence.rate_version_id, self.configured_version.pk)

    def test_role_and_site_requirements_and_explicit_override(self):
        site = self.site("HUBA", "XCD")
        second = self.site("HUBB", "EUR")
        admin = self.member("admin")
        staff = self.member("staff")
        accountant = self.member("accountant")
        tariff = self.tariff()
        self.select(site, admin.user)
        parcel = self.parcel(origin_location=site, destination_location=second)
        with self.assertRaises(PermissionDenied):
            review_charge(**self.inputs(parcel=parcel, service=tariff, actor=staff.user))
        for facility in (site, second):
            set_location_assignment(
                business=self.business,
                actor=self.user,
                membership=staff,
                location=facility,
                can_operate=True,
            )
        review_location_access(business=self.business, actor=self.user)
        self.select(second, staff.user)
        staff_request = self.inputs(parcel=parcel, service=tariff, actor=staff.user)
        self.assertEqual(review_charge(**staff_request).unit_price, D("55.45"))
        with self.assertRaises(PermissionDenied):
            review_charge(**{**staff_request, "transaction_currency": "USD"})
        self.assertEqual(
            review_charge(**self.inputs(service=tariff, actor=accountant.user)).resolution.source,
            "business",
        )
        with self.assertRaises(PermissionDenied):
            review_charge(
                **self.inputs(service=tariff, actor=accountant.user, transaction_currency="USD")
            )
        override = self.confirm(
            self.inputs(service=tariff, transaction_currency="USD", actor=admin.user)
        )
        self.assertEqual((override.currency_snapshot, override.unit_price), ("USD", D("60")))
        self.assertEqual(override.created_by_id, admin.user_id)
        self.assertEqual(override.pricing_evidence.transaction_currency_source, "explicit")
        self.assertEqual(override.pricing_evidence.operating_location_id_snapshot, site.pk)
        manual_staff = self.confirm(self.manual("45", parcel=parcel, actor=staff.user))
        self.assertEqual(
            (manual_staff.currency_snapshot, manual_staff.unit_price), ("EUR", D("45"))
        )
        self.assertIsNone(manual_staff.pricing_evidence.rate_version_id)

    def test_backend_location_management_and_active_currency_guards(self):
        admin = self.member("admin")
        staff = self.member("staff")
        site = self.site("HUBA")
        updated = save_location(
            business=self.business, actor=admin.user, location=site, default_currency=" eur "
        )
        self.assertEqual(updated.default_currency, "EUR")
        for actor in (staff.user, self.other_user):
            with self.assertRaises(PermissionDenied):
                save_location(
                    business=self.business, actor=actor, location=site, default_currency="USD"
                )
        foreign = self.site("FOREIGN", business=self.other, actor=self.other_user)
        with self.assertRaisesMessage(ValidationError, "unavailable"):
            self.change_site(foreign, "USD")
        with self.assertRaises(PermissionDenied):
            self.select(foreign)
        with self.assertRaises(ValidationError):
            self.change_site(site, "ANG")
        with self.assertRaisesMessage(ValidationError, "operating location"):
            set_supported_currencies(
                business=self.business, actor=self.user, currencies=["USD", "XCD"]
            )
        self.select(site)
        LogisticsLocationAssignment.objects.filter(membership=self.membership).update(
            location=foreign
        )
        with self.assertRaises(PermissionDenied):
            review_charge(**self.manual("45"))

    def test_inactive_site_and_inheritance_do_not_silently_override_context(self):
        site = self.site("HUBA")
        self.select(site)
        quote = review_charge(**self.manual("45"))
        self.assertEqual(quote.resolution.source, "business")
        self.assertEqual(quote.resolution.location_id, site.pk)
        self.assertEqual(quote.resolution.code, "USD")
        save_location(business=self.business, actor=self.user, location=site, is_active=False)
        with self.assertRaises(PermissionDenied):
            review_charge(**self.manual("45"))

    def test_disabled_workspace_and_unknown_original_retain_distinct_paths(self):
        site = self.site("HUBA", "EUR")
        self.select(site)
        service = self.service_price()
        fields = self.inputs(service=service)
        with self.assertRaisesMessage(ValidationError, "Verify the catalogue currency"):
            review_charge(**fields)
        with self.assertRaisesMessage(ValidationError, "inactive or unsupported"):
            review_charge(**self.manual("45", transaction_currency="ANG"))
        quoted = review_charge(**self.manual("45", service=service))
        self.assertIsNone(quoted.original_currency)
        set_currency_opt_in(business=self.business, actor=self.user, enabled=False)
        charge = add_charge(**fields)
        self.assertEqual((charge.unit_price, charge.currency_snapshot), (D("60"), "USD"))
        self.assertFalse(ChargePricingEvidence.objects.exists())

    def test_missing_rate_and_manual_amount_never_double_convert(self):
        site = self.site("HUBA", "EUR")
        self.select(site)
        service = self.tariff()
        self.publish(rates={"USD": "2.7000"})
        with self.assertRaisesMessage(ValidationError, "No EUR exchange rate"):
            review_charge(**self.inputs(service=service))
        manual = self.confirm(self.manual("45.00", service=service))
        evidence = manual.pricing_evidence
        self.assertEqual((manual.unit_price, manual.currency_snapshot), (D("45"), "EUR"))
        self.assertEqual(evidence.original_currency, "USD")
        self.assertIsNone(evidence.rate_version_id)
        self.assertEqual(evidence.manual_reason, "Synthetic quote")

    def test_stale_pricing_refresh_and_exact_retries_survive_later_changes(self):
        site = self.site("HUBA", "EUR")
        self.select(site)
        service = self.tariff()
        request = self.inputs(service=service)
        review = review_charge(**request)
        self.publish(rates={"USD": "2.8000", "EUR": "2.9214"})
        with self.assertRaises(ChargeReviewRequired) as stale_rate:
            self.confirm(request, review)
        service.unit_price = D("90")
        service.save(update_fields=["unit_price"])
        with self.assertRaises(ChargeReviewRequired) as stale_price:
            self.confirm(request, stale_rate.exception.review)
        self.set_tax("10")
        with self.assertRaises(ChargeReviewRequired) as stale_tax:
            self.confirm(request, stale_price.exception.review)
        self.change_site(site, "XCD")
        with self.assertRaises(ChargeReviewRequired) as stale:
            self.confirm(request, stale_tax.exception.review)
        revised = stale.exception.review
        self.assertEqual((revised.unit_price, revised.tax_amount), (D("252"), D("25.20")))
        self.assertFalse(LogisticsCharge.objects.exists())
        charge = self.confirm(request, revised)
        evidence = charge.pricing_evidence
        self.change_site(site, "EUR")
        self.publish(rates={"USD": "2.9000", "EUR": "3.0000"})
        self.set_tax("20")
        service.is_active = False
        service.save(update_fields=["is_active"])
        set_currency_opt_in(business=self.business, actor=self.user, enabled=False)
        self.assertEqual(self.confirm(request, revised).pk, charge.pk)
        with self.assertRaisesMessage(ValidationError, "retry token"):
            self.confirm({**request, "quantity": 2}, revised)
        self.assertEqual(
            (charge.currency_snapshot, charge.unit_price, evidence.tax_amount),
            ("XCD", D("252"), D("25.20")),
        )
        self.assertEqual(LogisticsCharge.objects.count(), 1)
        self.assertEqual(ChargePricingEvidence.objects.count(), 1)

    def test_changing_same_currency_work_context_and_tampered_tokens_require_review(self):
        first, second = self.site("HUBA", "EUR"), self.site("HUBB", "EUR")
        self.select(first)
        request = self.manual("45")
        review = review_charge(**request)
        self.select(second)
        with self.assertRaises(ChargeReviewRequired) as stale:
            self.confirm(request, review)
        self.assertEqual(stale.exception.review.resolution.location_id, second.pk)
        with self.assertRaises(ChargeReviewRequired):
            add_charge(**request, review_token=stale.exception.review.token + "tampered")
        self.assertFalse(LogisticsCharge.objects.exists())

    def test_expired_review_requires_fresh_confirmation(self):
        request = self.manual("45")
        review = review_charge(**request)
        with patch("django.core.signing.time.time", return_value=time.time() + REVIEW_MAX_AGE + 1):
            with self.assertRaises(ChargeReviewRequired) as expired:
                self.confirm(request, review)
        self.assertIsNotNone(expired.exception.review)
        self.assertFalse(LogisticsCharge.objects.exists())

    def test_atomic_rollback_and_retry_after_evidence_write_failure(self):
        request = self.manual("45")
        review = review_charge(**request)
        with patch.object(
            ChargePricingEvidence,
            "_domain_save",
            side_effect=ValidationError("Evidence unavailable"),
        ):
            with self.assertRaisesMessage(ValidationError, "Evidence unavailable"):
                self.confirm(request, review)
        self.assertFalse(LogisticsCharge.objects.exists())
        self.assertFalse(LogisticsChargeParcel.objects.exists())
        charge = self.confirm(request, review)
        self.assertEqual(charge.parcel_coverage.count(), 1)
        self.assertTrue(charge.pricing_evidence.review_fingerprint)

    def test_invoices_and_reporting_keep_native_currency_and_saved_tax(self):
        tariff = self.tariff()
        parcel = self.parcel()
        self.set_tax("10")
        self.select(self.site("HUBA", "EUR"))
        eur = self.confirm(self.inputs(parcel=parcel, service=tariff))
        usd = self.confirm(self.manual("45", parcel=parcel, transaction_currency="USD"))
        with self.assertRaisesMessage(ValidationError, "share one known saved currency"):
            self.bill(eur, usd)
        self.assertEqual(
            coverage_for_parcels(
                business=self.business, actor=self.user, parcel_ids=[parcel.pk]
            ).totals_by_currency,
            {"EUR": D("55.45"), "USD": D("45")},
        )
        self.set_tax("20")
        invoice = self.bill(eur)
        self.assertEqual(invoice.currency_code, "EUR")
        self.assertEqual(invoice.tax_rate_snapshot, D("10"))
        self.assertEqual(
            (invoice.subtotal, invoice.tax, invoice.total), (D("55.45"), D("5.55"), D("61"))
        )
        self.assertEqual(invoice.lines.get().unit_price, eur.unit_price)
        with self.assertRaisesMessage(ValidationError, "Draft currency/tax"):
            self.bill(usd, invoice=invoice)
        later = self.confirm(self.manual("8", transaction_currency="EUR"))
        with self.assertRaisesMessage(ValidationError, "Draft currency/tax"):
            self.bill(later, invoice=invoice)
        other = self.bill(usd)
        self.assertEqual((other.currency_code, other.tax), ("USD", D("4.50")))

    def test_invoice_batch_cannot_move_a_cent_of_confirmed_tax(self):
        self.set_tax("10")
        first = self.confirm(self.manual("0.05"))
        second = self.confirm(self.manual("0.05"))
        with self.assertRaisesMessage(ValidationError, "change a confirmed charge's rounded tax"):
            self.bill(first, second)
        self.assertFalse(Invoice.objects.exists())
        self.assertFalse(InvoiceLine.objects.exists())
        self.assertEqual(self.bill(first).tax, D("0.01"))
        self.assertEqual(self.bill(second).tax, D("0.01"))

    def test_shipment_review_binds_coverage_and_preserves_saved_currency(self):
        site = self.site("HUBA", "EUR")
        self.select(site)
        shipment = create_shipment(
            business=self.business, actor=self.user, origin="A", destination="B"
        )
        one, two = self.parcel(), self.parcel()
        for item in (one,):
            assign_parcel(business=self.business, actor=self.user, shipment=shipment, parcel=item)
        request = self.inputs(shipment=shipment, service=self.tariff())
        reviewed = review_charge(**request)
        assign_parcel(business=self.business, actor=self.user, shipment=shipment, parcel=two)
        with self.assertRaises(ChargeReviewRequired) as stale:
            self.confirm(request, reviewed)
        charge = self.confirm(request, stale.exception.review)
        self.assertEqual(charge.parcel_coverage.count(), 2)
        self.assertEqual(self.bill(charge).currency_code, "EUR")

    def test_correction_uses_saved_currency_and_tax_after_configuration_changes(self):
        site = self.site("HUBA", "EUR")
        self.select(site)
        self.set_tax("10")
        original = self.confirm(self.manual("45.00"))
        self.change_site(site, "USD")
        self.set_tax("20")
        replacement = correct_charge(
            business=self.business,
            actor=self.user,
            charge=original,
            reason_reference="CORRECT-1",
            idempotency_key=uuid.uuid4(),
            unit_price=D("50"),
        )
        self.assertEqual((replacement.currency_snapshot, replacement.unit_price), ("EUR", D("50")))
        self.assertEqual(replacement.pricing_evidence.transaction_currency_source, "confirmed")
        self.assertEqual(self.bill(replacement).tax, D("5"))

    def test_foreign_invoice_payments_refunds_and_cancellation_fee_keep_saved_currency(self):
        site = self.site("HUBA", "EUR")
        self.select(site)
        self.set_tax("10")
        charge = self.confirm(self.inputs(service=self.tariff()))
        invoice = self.bill(charge)
        invoice = change_invoice_status(
            business=self.business, actor=self.user, invoice=invoice, status="SENT"
        )
        common = dict(business=self.business, actor=self.user, invoice=invoice)
        with self.assertRaisesMessage(ValidationError, "Payment currency"):
            record_invoice_payment(
                **common, amount="61", currency="USD", method="CASH", idempotency_key=uuid.uuid4()
            )
        receipt = record_invoice_payment(
            **common,
            amount="61",
            currency="EUR",
            method="CASH",
            idempotency_key=uuid.uuid4(),
        )
        self.change_site(site, "XCD")
        self.publish(rates={"USD": "2.8", "EUR": "3.0"})
        cancellation = dict(business=self.business, actor=self.user, parcel=charge.parcel)
        change_parcel_status(**cancellation, status="CANCELLED")
        self.business.cancellation_service_charge = D("2")
        self.business.save(update_fields=["cancellation_service_charge"])
        with self.assertRaisesMessage(ValidationError, "Accounting reconciliation"):
            review_cancellation(**cancellation)
        self.business.cancellation_service_charge = D("0")
        self.business.save(update_fields=["cancellation_service_charge"])
        plan = review_cancellation(**cancellation)
        settlement = confirm_cancellation(
            **cancellation,
            choices={},
            fingerprint=plan["fingerprint"],
            idempotency_key=uuid.uuid4(),
            reason_reference="CANCEL-1",
        )
        refund = adjust_invoice_payment(
            **common,
            payment=receipt,
            kind="REFUND",
            amount="55.45",
            reference="REFUND-1",
            reason_reference="CANCEL-1",
            idempotency_key=uuid.uuid4(),
            cancellation_credit=settlement.credits.get(),
        )
        self.assertEqual(
            (receipt.currency, refund.currency, refund.amount), ("EUR", "EUR", D("55.45"))
        )
        invoice.refresh_from_db()
        self.assertEqual((invoice.currency_code, invoice.total), ("EUR", D("61")))

    def test_charge_route_reviews_and_returns_refresh_conflict(self):
        parcel = self.parcel()
        url = reverse("logistics_parcel_charge", args=[parcel.pk]) + "?registration=1"
        foreign = self.site("FOREIGN", business=self.other, actor=self.other_user)
        data = {
            "pricing_action": "review",
            "charge_type": "service",
            "service": self.tariff().pk,
            "quantity": 1,
            "idempotency_key": uuid.uuid4(),
        }
        self.assertEqual(
            self.client.post(url, {**data, "location_id": foreign.pk}).status_code, 400
        )
        review = self.client.post(url, data).json()["review"]
        self.assertFalse(LogisticsCharge.objects.exists())
        self.set_tax("10")
        confirm = {**data, "pricing_action": "confirm", "review_token": review["token"]}
        stale = self.client.post(url, confirm)
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json()["code"], "review_required")
        confirm["review_token"] = stale.json()["review"]["token"]
        result = self.client.post(url, confirm)
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["currency"], "USD")
        self.assertEqual(self.client.post(url, confirm).json(), result.json())

    def test_charge_review_http_keeps_csrf_and_tenant_scope(self):
        guarded = Client(enforce_csrf_checks=True)
        guarded.force_login(self.user)
        session = guarded.session
        session[CURRENT_BUSINESS_SESSION_KEY] = self.business.pk
        session.save()
        url = reverse("logistics_parcel_charge", args=[self.parcel().pk])
        payload = {
            "pricing_action": "review",
            "charge_type": "service",
            "service": self.tariff().pk,
            "quantity": 1,
            "idempotency_key": uuid.uuid4(),
        }
        self.assertEqual(guarded.post(url, payload).status_code, 403)
        guarded.get(url)
        csrf = guarded.cookies["csrftoken"].value
        self.assertEqual(guarded.post(url, payload, HTTP_X_CSRFTOKEN=csrf).status_code, 200)
        foreign_service = BusinessService.objects.create(business=self.other, name="Foreign tariff")
        self.assertEqual(
            guarded.post(
                url, {**payload, "service": foreign_service.pk}, HTTP_X_CSRFTOKEN=csrf
            ).status_code,
            400,
        )
        self.assertFalse(LogisticsCharge.objects.exists())

    def test_foreign_service_remains_blocked_in_standalone_invoice_and_legacy_price_edit(self):
        service = self.tariff("EUR", "20")
        with self.assertRaisesMessage(ValidationError, "different currency"):
            service.unit_price = D("30")
            service.save(update_fields=["unit_price"])
        service.refresh_from_db()
        self.assertEqual(service.unit_price, D("20"))
        response = self.client.post(
            reverse("invoice_create_from_client", args=[self.customer.pk]),
            {"service_id": [service.pk], "quantity": ["1"], "unit_price": ["20"]},
        )
        self.assertContains(response, "saved service currency differs")
        self.assertFalse(Invoice.objects.exists())
        set_currency_opt_in(business=self.business, actor=self.user, enabled=False)
        request = self.inputs(service=service, unit_price="20.00")
        with self.assertRaisesMessage(ValidationError, "uses another currency"):
            add_charge(**request)
        manual = add_charge(**{**request, "service": None, "description": "Agreed handling"})
        self.assertEqual((manual.unit_price, manual.currency_snapshot), (D("20"), "USD"))


@skipUnless(connection.vendor == "postgresql", "Reviewed charge serialization requires PostgreSQL")
class ReviewedPricingConcurrencyTests(ReviewedPricingFixture, TransactionTestCase):
    setUp = concurrency.LogisticsOperationConcurrencyTests.setUp
    parcel = concurrency.LogisticsOperationConcurrencyTests.parcel

    def test_concurrent_confirmation_retries_share_charge_and_evidence(self):
        self.setup_currencies()
        request = self.manual("45")
        review = review_charge(**request)
        results = concurrency.race([lambda: self.confirm(request, review).pk] * 2)
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0][0], "ok")
        self.assertEqual(LogisticsCharge.objects.count(), 1)
        self.assertEqual(ChargePricingEvidence.objects.count(), 1)

    def test_competing_manual_confirmations_cannot_replace_the_confirmed_request(self):
        self.setup_currencies()
        request = self.manual("45")
        changed = {**request, "unit_price": "46"}
        first, second = review_charge(**request), review_charge(**changed)
        results = concurrency.race(
            [
                lambda: self.confirm(request, first).pk,
                lambda: self.confirm(changed, second).pk,
            ]
        )
        self.assertCountEqual([outcome for outcome, _ in results], ["ok", "rejected"])
        self.assertEqual(ChargePricingEvidence.objects.count(), 1)
        stored = LogisticsCharge.objects.get()
        self.assertIn(stored.unit_price, (D("45"), D("46")))

    def test_confirmation_races_rate_catalogue_and_tax_writes_without_silent_repricing(self):
        self.setup_currencies()
        service = self.tariff()
        for label, mutate in (
            ("rate", lambda: self.publish(rates={"USD": "2.8", "EUR": "2.9214"})),
            (
                "catalogue",
                lambda: BusinessService.objects.filter(pk=service.pk).update(unit_price=D("90")),
            ),
            ("tax", lambda: self.set_tax("10")),
        ):
            with self.subTest(input=label):
                request = self.inputs(service=service, transaction_currency="EUR")
                reviewed = review_charge(**request)
                result, update = concurrency.race(
                    [
                        lambda request=request, reviewed=reviewed: (
                            self.confirm(request, reviewed).pk
                        ),
                        mutate,
                    ]
                )
                self.assertEqual(update[0], "ok")
                if result[0] == "ok":
                    charge = LogisticsCharge.objects.get(pk=result[1])
                    self.assertEqual(charge.unit_price, reviewed.unit_price)
                    evidence = charge.pricing_evidence
                    self.assertEqual(evidence.tax_amount, reviewed.tax_amount)
                    self.assertEqual(evidence.rate_version_id, reviewed.rate_version_id)
                else:
                    self.assertEqual(result[1], "ChargeReviewRequired")
                    self.assertFalse(
                        LogisticsCharge.objects.filter(
                            idempotency_key=request["idempotency_key"]
                        ).exists()
                    )
