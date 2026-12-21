import uuid
from decimal import ROUND_DOWN, Decimal, localcontext
from unittest import skipUnless

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase
from django.urls import reverse

from apps.accounts.models import TaskIOUser
from apps.billings.models import Invoice, InvoicePayment
from apps.billings.payment_services import record_invoice_payment
from apps.billings.services import change_invoice_status
from apps.businesses.business_data_inventory import build_business_data_inventory
from apps.businesses.business_data_purge import purge_business
from apps.businesses.currency_services import (
    convert_unit_price,
    publish_exchange_rates,
    set_currency_opt_in,
    set_supported_currencies,
    verify_service_currency,
)
from apps.businesses.models import BusinessSubscription, BusinessUser, CurrencyConfiguration
from apps.crm.models import ActivityLog, BusinessService

from . import test_concurrency as concurrency_fixtures
from . import test_shipments as fixtures
from .billing_services import add_charge, invoice_charges
from .models import ChargePricingEvidence, LogisticsCharge
from .test_concurrency import race


class CurrencyFixtures:
    setUp = fixtures.ShipmentTests.setUp
    parcel = fixtures.ShipmentTests.parcel

    def publish(self, *, business=None, actor=None, **kwargs):
        return publish_exchange_rates(
            business=business or self.business,
            actor=actor or self.user,
            **{
                "reference_currency": "XCD",
                "rates": {"USD": "2.7000", "EUR": "2.9214"},
                "reason": "Synthetic rate approval",
                **kwargs,
            },
        )

    def configure(self):
        set_supported_currencies(
            business=self.business, actor=self.user, currencies=["USD", "EUR", "XCD"]
        )
        return self.publish()

    def enable(self):
        return set_currency_opt_in(business=self.business, actor=self.user, enabled=True)

    def convert(self, source, target, amount, **kwargs):
        return convert_unit_price(
            business=self.business,
            actor=kwargs.pop("actor", self.user),
            amount=amount,
            source_currency=source,
            target_currency=target,
            **kwargs,
        )

    def service_price(self, **kwargs):
        return BusinessService.objects.create(
            business=self.business,
            name="Synthetic freight",
            **{"unit_price": Decimal("60.00"), **kwargs},
        )

    def charge(self, **kwargs):
        return add_charge(
            business=self.business,
            actor=self.user,
            parcel=self.parcel(),
            idempotency_key=uuid.uuid4(),
            **kwargs,
        )

    def member(self, role):
        actor = TaskIOUser.objects.create_user(email=f"{role}@currency.example.test")
        return BusinessUser.objects.create(business=self.business, user=actor, role=role)


class CurrencyFoundationTests(CurrencyFixtures, TestCase):
    def test_default_path_without_configuration_and_disabled_after_publication(self):
        self.assertFalse(CurrencyConfiguration.objects.exists())
        no_rate = self.convert("USD", "USD", "60.00")
        self.assertEqual(no_rate.unit_price, Decimal("60.00"))
        self.assertIsNone(no_rate.rate_version_id)
        self.assertFalse(CurrencyConfiguration.objects.exists())
        self.configure()
        self.assertFalse(CurrencyConfiguration.objects.get(business=self.business).is_enabled)
        with self.assertRaisesMessage(ValidationError, "multi-currency is disabled"):
            self.convert("USD", "XCD", 60)

    def test_owner_opt_in_and_admin_management_use_existing_write_access(self):
        admin = self.member(BusinessUser.Role.ADMIN)
        set_supported_currencies(
            business=self.business, actor=admin.user, currencies=[" USD ", "eur", "XCD"]
        )
        version = self.publish(actor=admin.user)
        self.assertEqual(version.published_by_id_snapshot, admin.user_id)
        self.assertIsNotNone(version.published_at)
        with self.assertRaises(PermissionDenied):
            set_currency_opt_in(business=self.business, actor=admin.user, enabled=True)
        self.assertTrue(self.enable().is_enabled)
        self.assertEqual(
            self.convert("USD", "EUR", 60, actor=admin.user).unit_price, Decimal("55.45")
        )
        admin.is_active = False
        admin.save(update_fields=["is_active"])
        with self.assertRaises(PermissionDenied):
            self.publish(actor=admin.user)
        subscription = self.business.subscription
        subscription.status = BusinessSubscription.Status.EXPIRED
        subscription.save(update_fields=["status"])
        with self.assertRaises(PermissionDenied):
            self.publish()

    def test_role_tenant_and_vertical_denials(self):
        self.configure()
        self.enable()
        for role in ("staff", "accountant", "viewer"):
            with self.subTest(role=role):
                actor = self.member(role).user
                with self.assertRaises(PermissionDenied):
                    self.publish(actor=actor)
                with self.assertRaises(PermissionDenied):
                    self.convert("USD", "EUR", 60, actor=actor)
        for business, actor in (
            (self.other, self.user),
            (self.business, self.other_user),
            (self.service, self.user),
        ):
            with self.subTest(business=business, actor=actor), self.assertRaises(PermissionDenied):
                set_supported_currencies(business=business, actor=actor, currencies=["USD"])

    def test_reference_and_default_are_distinct_and_must_be_supported(self):
        with self.assertRaises(ValidationError):
            self.enable()
        with self.assertRaises(ValidationError):
            set_supported_currencies(business=self.business, actor=self.user, currencies=["EUR"])
        self.configure()
        with self.assertRaises(ValidationError):
            self.publish(reference_currency="ANG")
        with self.assertRaises(ValidationError):
            set_supported_currencies(
                business=self.business, actor=self.user, currencies=["USD", "AAA"]
            )
        with self.assertRaises(ValidationError):
            set_supported_currencies(business=self.business, actor=self.user, currencies=["USD"])
        self.enable()
        self.assertEqual(self.business.currency, "USD")
        self.assertEqual(self.convert("USD", "XCD", 60).reference_currency, "XCD")

    def test_invalid_publication_is_atomic_and_rate_versions_are_immutable(self):
        original = self.configure()
        for rates in (
            {"USD": 0},
            {"USD": -1},
            {"USD": 2.7},
            {"USD": True},
            {"USD": "NaN"},
            {"USD": "Infinity"},
            {"USD": "0.0000000000001"},
            {"USD": "1000000000000"},
            {"USD": 2, "usd": 3},
            {"XCD": 2},
            {"ANG": 1},
            {"AAA": 1},
        ):
            with self.subTest(rates=rates), self.assertRaises(ValidationError):
                self.publish(rates=rates)
        self.assertEqual(original.configuration.rate_versions.count(), 1)
        self.assertEqual(
            ActivityLog.objects.filter(summary="Operational exchange rates published").count(), 1
        )
        original.rates = {"USD": "99"}
        for change in (
            original.save,
            original.delete,
            original._publish,
            lambda: original.configuration.rate_versions.update(rates=original.rates),
            lambda: original.configuration.rate_versions.all().delete(),
            lambda: original.configuration.rate_versions.bulk_create([original]),
            lambda: original.configuration.rate_versions.bulk_update([original], ["rates"]),
        ):
            with self.assertRaises(ValidationError):
                change()
        original.refresh_from_db()
        self.assertEqual(original.rates, {"USD": "2.7000", "EUR": "2.9214"})

    def test_synthetic_conversion_matrix_and_quantity_extension(self):
        version = self.configure()
        self.enable()
        for source, target, amount, expected in (
            ("USD", "USD", "60.00", "60.00"),
            ("USD", "XCD", "60.00", "162.00"),
            ("USD", "EUR", "60.00", "55.45"),
            ("EUR", "EUR", "20.00", "20.00"),
            ("EUR", "XCD", "20.00", "58.43"),
            ("EUR", "USD", "20.00", "21.64"),
            ("XCD", "USD", "162.00", "60.00"),
        ):
            with self.subTest(source=source, target=target):
                result = self.convert(source, target, amount)
                self.assertEqual(result.unit_price, Decimal(expected))
                self.assertEqual(result.original_amount, Decimal(amount))
                if source != target:
                    self.assertEqual(result.rate_version_id, version.pk)
        result = self.convert("USD", "EUR", 60)
        self.assertEqual(
            (result.source_rate, result.target_rate), (Decimal("2.7"), Decimal("2.9214"))
        )
        self.assertEqual(
            LogisticsCharge(quantity=3, unit_price=result.unit_price).total, Decimal("166.35")
        )

    def test_exact_decimal_and_high_value_bounds(self):
        self.configure()
        self.enable()
        self.publish(rates={"USD": "1.234567891234", "EUR": "1.000000000001"})
        with localcontext() as context:
            context.prec = 6
            context.rounding = ROUND_DOWN
            result = self.convert("USD", "EUR", "1234567890.12")
        self.assertEqual(result.unit_price, Decimal("1524157876.69"))
        self.assertEqual(result.source_rate, Decimal("1.234567891234"))
        for amount in (0.1, True, "NaN", "-0.01", "1.001", "10000000000.00"):
            with self.subTest(amount=amount), self.assertRaises(ValidationError):
                self.convert("USD", "USD", amount)
        with self.assertRaises(ValidationError):
            self.convert("USD", "XCD", "9999999999.99")
        self.publish(rates={"USD": "1", "EUR": "1000"})
        with self.assertRaisesMessage(ValidationError, "rounds to zero"):
            self.convert("USD", "EUR", "0.01")
        self.publish(rates={"USD": "1.5"})
        self.assertEqual(self.convert("USD", "XCD", "0.01").unit_price, Decimal("0.02"))

    def test_missing_rate_and_retirement_fail_closed_with_explicit_history(self):
        original = self.configure()
        self.enable()
        latest = self.publish(rates={"USD": "2.8"})
        self.assertEqual(self.convert("EUR", "EUR", 20).unit_price, Decimal("20"))
        with self.assertRaisesMessage(ValidationError, "No EUR exchange rate"):
            self.convert("USD", "EUR", 0)
        self.assertEqual(
            self.convert("USD", "EUR", 60, rate_version_id=original.pk).unit_price, Decimal("55.45")
        )
        self.assertEqual(self.convert("USD", "XCD", 60).unit_price, Decimal("168"))
        self.assertEqual(self.convert("USD", "XCD", 60).rate_version_id, latest.pk)
        set_supported_currencies(business=self.business, actor=self.user, currencies=["USD", "XCD"])
        with self.assertRaisesMessage(ValidationError, "active currencies"):
            self.convert("EUR", "EUR", 20)
        original.refresh_from_db()
        self.assertEqual(original.rates["EUR"], "2.9214")

    def test_explicit_version_selection_cannot_read_another_tenant(self):
        self.configure()
        self.enable()
        set_supported_currencies(
            business=self.other, actor=self.other_user, currencies=["USD", "XCD"]
        )
        foreign = self.publish(business=self.other, actor=self.other_user, rates={"USD": "3"})
        for target in ("USD", "XCD"):
            with (
                self.subTest(target=target),
                self.assertRaisesMessage(ValidationError, "unavailable"),
            ):
                self.convert("USD", target, 60, rate_version_id=foreign.pk)

    def test_verified_catalogue_currency_does_not_reprice_or_reinterpret(self):
        service = self.service_price()
        self.assertIsNone(service.original_currency)
        fields = dict(
            business=self.business, actor=self.user, service_id=service.pk, reason="Tariff reviewed"
        )
        for code, expected in (("EUR", "60.00"), ("USD", "59.00")):
            with self.assertRaises(ValidationError):
                verify_service_currency(**fields, currency=code, expected_unit_price=expected)
        verify_service_currency(**fields, currency="USD", expected_unit_price="60.00")
        service.refresh_from_db()
        self.assertEqual((service.unit_price, service.original_currency), (Decimal("60"), "USD"))
        self.assertEqual(self.charge(service=service).unit_price, Decimal("60"))
        with self.assertRaisesMessage(ValidationError, "unavailable"):
            verify_service_currency(
                **{**fields, "business": self.other, "actor": self.other_user},
                currency="USD",
                expected_unit_price="60.00",
            )
        self.configure()
        self.enable()
        self.business.currency = "XCD"
        self.business.save(update_fields=["currency"])
        with self.assertRaisesMessage(ValidationError, "active catalogue price"):
            set_supported_currencies(
                business=self.business, actor=self.user, currencies=["XCD", "EUR"]
            )

    def test_foreign_catalogue_amount_is_blocked_and_manual_charge_is_unchanged(self):
        service = self.service_price(original_currency="EUR")
        with self.assertRaisesMessage(ValidationError, "uses another currency"):
            self.charge(service=service)
        self.assertFalse(LogisticsCharge.objects.exists())
        manual = self.charge(service=service, unit_price="54.00")
        self.assertEqual((manual.unit_price, manual.currency_snapshot), (Decimal("54"), "USD"))
        response = self.client.post(
            reverse("invoice_create_from_client", args=[self.customer.pk]),
            {"service_id": [service.pk], "quantity": ["1"], "unit_price": ["60.00"]},
        )
        self.assertContains(response, "saved service currency differs")
        self.assertFalse(Invoice.objects.exists())

    def test_standalone_draft_uses_saved_invoice_currency(self):
        created = self.client.post(
            reverse("invoice_create_from_client", args=[self.customer.pk]),
            {"description": ["Manual basis"], "quantity": ["1"], "unit_price": ["10.00"]},
        )
        self.assertEqual(created.status_code, 302)
        invoice = Invoice.objects.get()
        self.business.currency = "EUR"
        self.business.save(update_fields=["currency"])
        service = self.service_price(original_currency="EUR")
        response = self.client.post(
            reverse("invoice_edit", args=[invoice.pk]),
            {"new_service_id": [service.pk], "new_quantity": ["1"], "new_unit_price": ["60.00"]},
        )
        self.assertContains(response, "saved service currency differs")
        self.assertEqual(invoice.lines.get().unit_price, Decimal("10.00"))

    def test_existing_charge_retry_keeps_its_currency_after_default_change(self):
        service = self.service_price(original_currency="USD")
        request = dict(
            business=self.business,
            actor=self.user,
            parcel=self.parcel(),
            service=service,
            idempotency_key=uuid.uuid4(),
        )
        charge = add_charge(**request)
        self.business.currency = "EUR"
        self.business.save(update_fields=["currency"])
        self.assertEqual(add_charge(**request).pk, charge.pk)
        self.assertEqual(charge.currency_snapshot, "USD")
        with self.assertRaisesMessage(ValidationError, "uses another currency"):
            self.charge(service=service)

    def test_charge_evidence_and_payment_keep_original_basis_after_publication(self):
        original = self.configure()
        self.enable()
        service = self.service_price(unit_price=Decimal("20"))
        price = self.convert("EUR", "USD", 20)
        # Reconstruct a pre-integration charge to exercise the original evidence schema.
        set_currency_opt_in(business=self.business, actor=self.user, enabled=False)
        charge = self.charge(service=service, unit_price=price.unit_price)
        evidence = ChargePricingEvidence(
            charge=charge,
            pricing_source=ChargePricingEvidence.Source.CATALOGUE,
            original_unit_price=20,
            original_currency="EUR",
            catalogue_revision=service.updated_at,
            rate_version=original,
            tax_rate=Decimal("0.00"),
        )
        evidence._domain_save()
        invoice = invoice_charges(business=self.business, actor=self.user, charge_ids=[charge.pk])
        invoice = change_invoice_status(
            business=self.business,
            actor=self.user,
            invoice=invoice,
            status=Invoice.Status.SENT,
        )
        receipt = record_invoice_payment(
            business=self.business,
            actor=self.user,
            invoice=invoice,
            amount="21.64",
            currency="USD",
            method=InvoicePayment.Method.CASH,
            idempotency_key=uuid.uuid4(),
        )
        self.publish(rates={"USD": "2.7000", "EUR": "2.7000"})
        with self.assertRaisesMessage(ValidationError, "after financial activity"):
            self.publish(reference_currency="USD", rates={"XCD": "0.4"})
        self.business.tax_rate = Decimal("12")
        self.business.save(update_fields=["tax_rate"])
        service.unit_price = Decimal("35")
        service.save()
        for item in (evidence, charge, invoice, receipt):
            item.refresh_from_db()
        self.assertEqual(evidence.rate_version.rates, original.rates)
        self.assertEqual(evidence.confirmed_at, charge.created_at)
        self.assertEqual(evidence.original_unit_price, Decimal("20"))
        self.assertEqual(evidence.tax_rate, Decimal("0"))
        self.assertEqual(charge.unit_price, Decimal("21.64"))
        self.assertEqual(invoice.total, Decimal("21.64"))
        self.assertEqual((receipt.currency, receipt.amount), ("USD", Decimal("21.64")))
        self.assertEqual(invoice.tax_rate_snapshot, Decimal("0"))
        for update in (
            evidence._domain_save,
            evidence.delete,
            lambda: ChargePricingEvidence.objects.update(tax_rate=10),
        ):
            with self.assertRaises(ValidationError):
                update()

    def test_snapshot_rejects_foreign_versions_and_manual_conversion(self):
        self.configure()
        set_supported_currencies(
            business=self.other, actor=self.other_user, currencies=["USD", "XCD"]
        )
        foreign = self.publish(business=self.other, actor=self.other_user, rates={"USD": "3"})
        service = self.service_price()
        charge = self.charge(service=service, unit_price="20.00")
        snapshot = ChargePricingEvidence(
            charge=charge,
            pricing_source="catalogue",
            original_unit_price=60,
            original_currency="XCD",
            catalogue_revision=service.updated_at,
            rate_version=foreign,
            tax_rate=0,
        )
        with self.assertRaisesMessage(ValidationError, "charge workspace"):
            snapshot._domain_save()
        snapshot.pricing_source = "manual"
        snapshot.manual_reason = "Agreed handling price"
        with self.assertRaisesMessage(ValidationError, "bypass exchange rates"):
            snapshot._domain_save()
        snapshot.rate_version = None
        snapshot._domain_save()
        self.assertEqual(snapshot.charge.unit_price, Decimal("20"))
        inventory = build_business_data_inventory(self.business).to_dict()
        self.assertEqual(
            {row["key"]: row["total_count"] for row in inventory["records"]}[
                "charge_pricing_evidence"
            ],
            1,
        )

    def test_operational_currency_is_independent_of_subscription_currency(self):
        subscription = self.business.subscription
        subscription.billing_currency = "eur"
        subscription.save(update_fields=["billing_currency"])
        self.configure()
        self.enable()
        self.convert("USD", "XCD", 60)
        subscription.refresh_from_db()
        self.assertEqual(subscription.billing_currency, "eur")
        self.assertEqual(self.business.currency, "USD")

    def test_workspace_purge_removes_only_its_currency_setup(self):
        version = self.configure()
        other = set_supported_currencies(
            business=self.other, actor=self.other_user, currencies=["USD", "XCD"]
        )
        self.business.is_active = False
        self.business.save(update_fields=["is_active"])
        purge_business(business_id=self.business.pk, reason_reference="SYNTH-CURRENCY-SETUP")
        self.assertFalse(type(version).objects.filter(pk=version.pk).exists())
        self.assertTrue(CurrencyConfiguration.objects.filter(pk=other.pk).exists())


@skipUnless(connection.vendor == "postgresql", "Rate publication serialization requires PostgreSQL")
class CurrencyPublicationConcurrencyTests(CurrencyFixtures, TransactionTestCase):
    setUp = concurrency_fixtures.LogisticsOperationConcurrencyTests.setUp

    def test_competing_publications_get_complete_distinct_versions(self):
        initial = self.configure()
        results = race(
            [
                lambda rate=rate: self.publish(rates={"USD": rate, "EUR": "3.1111"}).number
                for rate in ("2.8000", "2.9000")
            ]
        )
        self.assertCountEqual(results, [("ok", 2), ("ok", 3)])
        versions = initial.configuration.rate_versions.order_by("number")
        self.assertEqual(list(versions.values_list("number", flat=True)), [1, 2, 3])
        self.assertCountEqual(
            [version.rates for version in versions[1:]],
            [{"USD": "2.8000", "EUR": "3.1111"}, {"USD": "2.9000", "EUR": "3.1111"}],
        )
        self.assertEqual(versions[0].rates, {"USD": "2.7000", "EUR": "2.9214"})


class CurrencyMigrationTests(TransactionTestCase):
    def test_additive_migrations_preserve_existing_catalogue_and_financial_history(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        previous = [
            ("businesses", "0038_business_invoice_logo"),
            ("crm", "0018_lead_submission_fingerprint_lead_submission_key_and_more"),
            ("logistics", "0025_application_tier_selection"),
            ("billings", "0015_invoiceobligationshare_invoicecancellationcredit_and_more"),
        ]
        try:
            executor.migrate(previous)
            old = executor.loader.project_state(previous).apps
            business = old.get_model("businesses", "Business").objects.create(
                name="Synthetic legacy pricing",
                slug="synthetic-legacy-pricing",
                vertical="LOGISTICS",
                currency="USD",
            )
            client = old.get_model("crm", "Client").objects.create(
                business=business, first_name="Sample"
            )
            service = old.get_model("crm", "BusinessService").objects.create(
                business=business,
                name="Legacy tariff",
                unit_price=Decimal("33.90"),
            )
            parcel = old.get_model("logistics", "Parcel").objects.create(
                business=business,
                client=client,
                tracking_code="LEGACY-PRICE",
                origin="A",
                destination="B",
                package_description="Box",
            )
            charge = old.get_model("logistics", "LogisticsCharge").objects.create(
                business=business,
                client=client,
                parcel=parcel,
                service=service,
                quantity=2,
                unit_price=Decimal("33.90"),
                currency_snapshot="EUR",
            )
            invoice = old.get_model("billings", "Invoice").objects.create(
                business=business,
                client=client,
                invoice_number="SYNTH-1",
                status="SENT",
                subtotal=Decimal("67.80"),
                tax=Decimal("6.78"),
                total=Decimal("74.58"),
                currency_snapshot="EUR",
                tax_rate_snapshot=10,
            )
            actor = old.get_model("accounts", "TaskIOUser").objects.create(
                email="legacy-migration@currency.example.test",
            )
            payment = old.get_model("billings", "InvoicePayment").objects.create(
                business=business,
                invoice=invoice,
                amount=Decimal("11.23"),
                currency="EUR",
                invoice_total_snapshot=Decimal("74.58"),
                method="CASH",
                reference="SYNTH-RECEIPT",
                recorded_by=actor,
                idempotency_key=uuid.uuid4(),
            )
            restored = MigrationExecutor(connection)
            restored.migrate(latest)
            self.assertFalse(CurrencyConfiguration.objects.exists())
            self.assertFalse(ChargePricingEvidence.objects.exists())
            migrated_service = BusinessService.objects.get(pk=service.pk)
            self.assertEqual(migrated_service.unit_price, Decimal("33.90"))
            self.assertIsNone(migrated_service.original_currency)
            migrated_charge = LogisticsCharge.objects.get(pk=charge.pk)
            self.assertEqual(
                (migrated_charge.total, migrated_charge.currency_snapshot),
                (Decimal("67.80"), "EUR"),
            )
            migrated_invoice = Invoice.objects.get(pk=invoice.pk)
            self.assertEqual(
                (migrated_invoice.total, migrated_invoice.currency_code), (Decimal("74.58"), "EUR")
            )
            migrated_payment = InvoicePayment.objects.get(pk=payment.pk)
            self.assertEqual(
                (migrated_payment.amount, migrated_payment.currency), (Decimal("11.23"), "EUR")
            )
        finally:
            MigrationExecutor(connection).migrate(latest)
