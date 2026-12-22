from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import PermissionDenied
from django.test import TestCase
from django.urls import reverse

from apps.businesses.currency_services import (
    set_currency_opt_in,
    set_supported_currencies,
)
from apps.businesses.models import BusinessUser, ClarivoPlan, SupportedCurrency
from apps.businesses.test_logistics_usage_limits import SEED
from apps.logistics.test_reviewed_charge_currency import ReviewedPricingFixture

from .importing.jobs import create_import_job
from .importing.service_execution import ServiceImportExecutionCode, execute_service_import
from .importing.service_preview import persist_service_preview
from .importing.services import (
    SERVICE_TEMPLATE_FIELDS,
    SERVICE_TEMPLATE_V2_FIELDS,
    validate_service_import,
)
from .importing.types import ImportType
from .models import ActivityLog, BusinessService, ImportJob, ServiceCategory
from .test_service_execution import ServiceExecutionTestMixin


class CurrencyServiceImportTests(ReviewedPricingFixture, TestCase):
    upload = ServiceExecutionTestMixin.upload
    login = ServiceExecutionTestMixin.login

    def setUp(self):
        super().setUp()
        self.setup_currencies()
        self.login()
        self.row = {
            "name": "Fixed parcel tariff",
            "unit_price": "60.00",
            "currency": "USD",
            "external_code": "TARIFF-1",
            "category": "Freight",
        }

    def preview_job(self, rows, *, headers=SERVICE_TEMPLATE_V2_FIELDS, legacy_currency=None):
        validation = validate_service_import(
            self.upload(rows, headers=headers),
            business=self.business,
            legacy_currency=legacy_currency,
        )
        job = create_import_job(
            business=self.business,
            actor=self.user,
            import_type=ImportType.SERVICES,
            schema_version=validation.schema_version,
            parsed_file=validation.parsed_file,
        )
        preview = persist_service_preview(
            validation, job=job, business=self.business, actor=self.user
        )
        return job, preview

    def execute(self, job, **kwargs):
        return execute_service_import(
            job_id=job.pk, business=self.business, actor=self.user, **kwargs
        )

    def test_v1_and_v2_download_and_v2_template_reimport(self):
        url = reverse("business_service_sample_csv")
        self.assertEqual(
            self.client.get(url).content.decode().splitlines()[0], ",".join(SERVICE_TEMPLATE_FIELDS)
        )
        template = self.client.get(url, {"version": "2"})
        self.assertEqual(
            template.content.decode().splitlines()[0], ",".join(SERVICE_TEMPLATE_V2_FIELDS)
        )
        from django.core.files.uploadedfile import SimpleUploadedFile

        upload = self.client.post(
            reverse("business_service_import"),
            {
                "csv_file": SimpleUploadedFile(
                    "template.csv", template.content, content_type="text/csv"
                ),
            },
        )
        self.assertEqual(upload.status_code, 302)
        self.assertContains(self.client.get(upload.url), "Ready to confirm")
        self.assertEqual(
            self.client.post(
                reverse("business_service_import_execute", args=[ImportJob.objects.get().pk])
            ).status_code,
            302,
        )
        self.assertEqual(BusinessService.objects.filter(business=self.business).count(), 2)
        self.login(user=self.user, business=self.service)
        self.assertEqual(self.client.get(url, {"version": "2"}).status_code, 404)

    def test_v1_opted_in_requires_deliberate_currency_selection_for_new_rows(self):
        row = {**self.row, "currency": ""}
        _, missing = self.preview_job([row], headers=SERVICE_TEMPLATE_FIELDS)
        self.assertFalse(missing.ready)
        job, valid = self.preview_job([row], headers=SERVICE_TEMPLATE_FIELDS, legacy_currency="EUR")
        self.assertIn("selected", valid.rows[0].display["currency_status"])
        self.assertEqual(self.execute(job).code, ServiceImportExecutionCode.COMPLETED)
        self.assertEqual(BusinessService.objects.get().original_currency, "EUR")

    def test_v2_rejects_unknown_unsupported_inactive_and_ambiguous_amounts(self):
        cases = [
            ("ZZZ", "60.00"),
            ("ANG", "60.00"),
            ("USD", "NaN"),
            ("USD", "1,234"),
            ("USD", "1.001"),
            ("USD", "-1.00"),
            ("USD", ""),
        ]
        for code, amount in cases:
            with self.subTest(code=code, amount=amount):
                _, preview = self.preview_job(
                    [{**self.row, "currency": code, "unit_price": amount}]
                )
                self.assertFalse(preview.ready)
        SupportedCurrency.objects.create(
            configuration=self.business.currency_configuration, code="ANG", is_active=False
        )
        _, preview = self.preview_job([{**self.row, "currency": "ANG"}])
        self.assertFalse(preview.ready)
        self.assertFalse(BusinessService.objects.exists())

    def test_feature_off_keeps_single_currency_v1_and_rejects_v2_currency(self):
        set_currency_opt_in(business=self.business, actor=self.user, enabled=False)
        _, rejected = self.preview_job([self.row])
        self.assertFalse(rejected.ready)
        job, legacy = self.preview_job([self.row], headers=SERVICE_TEMPLATE_FIELDS)
        self.assertTrue(legacy.ready)
        self.assertEqual(self.execute(job).code, ServiceImportExecutionCode.COMPLETED)
        self.assertIsNone(BusinessService.objects.get().original_currency)

    def test_opt_in_invalidates_an_uncommitted_single_currency_preview(self):
        set_currency_opt_in(business=self.business, actor=self.user, enabled=False)
        job, preview = self.preview_job([self.row], headers=SERVICE_TEMPLATE_FIELDS)
        self.assertTrue(preview.ready)
        self.enable()
        self.assertEqual(self.execute(job).code, ServiceImportExecutionCode.STATE_CHANGED)
        self.assertFalse(BusinessService.objects.exists())

    def test_existing_pair_change_requires_amount_confirmation_and_reason(self):
        initial, _ = self.preview_job([self.row])
        self.execute(initial)
        _, missing = self.preview_job([{**self.row, "currency": "EUR", "unit_price": ""}])
        self.assertFalse(missing.ready)
        job, preview = self.preview_job([{**self.row, "currency": "EUR", "unit_price": "72.00"}])
        self.assertTrue(preview.rows[0].currency_change)
        self.assertIn("60.00 USD", str(preview.rows[0].changes))
        self.assertIn("72.00 EUR", str(preview.rows[0].changes))
        path = reverse("business_service_import_execute", args=[job.pk])
        response = self.client.post(path, {})
        self.assertRedirects(response, reverse("business_service_import_preview", args=[job.pk]))
        self.assertEqual(BusinessService.objects.get().original_currency, "USD")
        data = {"confirm_currency_changes": "on", "currency_reason": "Verified tariff reference"}
        self.assertEqual(self.client.post(path, data).status_code, 302)
        tariff = BusinessService.objects.get()
        self.assertEqual((tariff.unit_price, tariff.original_currency), (Decimal("72.00"), "EUR"))
        self.assertTrue(
            ActivityLog.objects.filter(
                business=self.business, payload__reason=data["currency_reason"]
            ).exists()
        )
        self.assertEqual(self.execute(job).code, ServiceImportExecutionCode.ALREADY_COMPLETED)

    def test_blank_matched_currency_preserves_saved_currency_and_uses_shared_pair_writer(self):
        self.execute(self.preview_job([self.row])[0])
        job, preview = self.preview_job(
            [{**self.row, "currency": "", "unit_price": "64.25"}], legacy_currency="EUR"
        )
        self.assertEqual(preview.rows[0].display["currency"], "USD")
        self.assertEqual(self.execute(job).code, ServiceImportExecutionCode.COMPLETED)
        self.assertEqual(BusinessService.objects.get().unit_price, Decimal("64.25"))

    def test_existing_unverified_amount_requires_explicit_pair(self):
        service = self.service_price(external_code="TARIFF-1")
        _, missing = self.preview_job([{**self.row, "currency": ""}], legacy_currency="USD")
        self.assertFalse(missing.ready)
        job, _ = self.preview_job([self.row])
        self.assertEqual(
            self.execute(
                job, currency_confirmed=True, currency_reason="Matched original tariff"
            ).code,
            ServiceImportExecutionCode.COMPLETED,
        )
        service.refresh_from_db()
        self.assertEqual(service.original_currency, "USD")

    def test_updates_are_bound_to_current_revision_and_active_currencies(self):
        self.execute(self.preview_job([self.row])[0])
        job, _ = self.preview_job([{**self.row, "unit_price": "64.00"}])
        tariff = BusinessService.objects.get()
        tariff.description = "Concurrent edit"
        tariff.save(update_fields=["description"])
        self.assertEqual(self.execute(job).code, ServiceImportExecutionCode.STATE_CHANGED)
        job, _ = self.preview_job([{**self.row, "external_code": "EU", "currency": "EUR"}])
        set_supported_currencies(business=self.business, actor=self.user, currencies=["USD", "XCD"])
        self.assertEqual(self.execute(job).code, ServiceImportExecutionCode.STATE_CHANGED)
        self.assertFalse(BusinessService.objects.filter(external_code="EU").exists())

    def test_allowance_is_rechecked_at_confirmation_without_partial_writes(self):
        job, preview = self.preview_job([self.row, {**self.row, "external_code": "SECOND"}])
        self.assertTrue(preview.ready)
        plan, _ = ClarivoPlan.objects.update_or_create(
            slug="logistics-core",
            defaults={
                **SEED.tier_defaults(*SEED.TIERS[0][1:]),
                "is_active": True,
                "max_services": 1,
            },
        )
        subscription = self.business.subscription
        subscription.plan = plan
        subscription.save(update_fields=["plan"])
        self.assertEqual(self.execute(job).code, ServiceImportExecutionCode.CAPACITY_CHANGED)
        self.assertFalse(BusinessService.objects.exists())
        self.assertFalse(ServiceCategory.objects.exists())

    def test_duplicate_codes_and_late_pair_failure_do_not_commit_partial_import(self):
        _, duplicate = self.preview_job([self.row, {**self.row, "external_code": "tariff-1"}])
        self.assertFalse(duplicate.ready)
        job, _ = self.preview_job([self.row, {**self.row, "external_code": "SECOND"}])
        from .importing.service_execution import save_service_currency_pair

        def fail_second(**kwargs):
            if kwargs["service"].external_code == "SECOND":
                raise RuntimeError("Synthetic later row failure")
            return save_service_currency_pair(**kwargs)

        with patch(
            "apps.crm.importing.service_execution.save_service_currency_pair",
            side_effect=fail_second,
        ):
            self.assertEqual(self.execute(job).code, ServiceImportExecutionCode.FAILED)
        self.assertFalse(BusinessService.objects.exists())
        self.assertFalse(ServiceCategory.objects.exists())
        self.assertFalse(ActivityLog.objects.filter(payload__currency="USD").exists())

    def test_actor_and_tenant_scope_on_confirmation_and_upload(self):
        job, _ = self.preview_job([self.row])
        admin = self.member(BusinessUser.Role.ADMIN).user
        with self.assertRaises(PermissionDenied):
            execute_service_import(job_id=job.pk, business=self.business, actor=admin)
        with self.assertRaises(PermissionDenied):
            execute_service_import(job_id=job.pk, business=self.other, actor=self.other_user)
        self.login(user=self.member(BusinessUser.Role.STAFF).user)
        self.assertEqual(self.client.get(reverse("business_service_import")).status_code, 302)
        self.assertFalse(BusinessService.objects.exists())
