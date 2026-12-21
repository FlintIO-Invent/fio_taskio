import uuid
from decimal import Decimal
from unittest import skipUnless

from django.db import connection
from django.test import TestCase, TransactionTestCase
from django.urls import reverse

from apps.billings.models import Invoice, InvoicePayment
from apps.billings.services import change_invoice_status
from apps.crm.importing.service_execution import ServiceImportExecutionCode
from apps.crm.models import BusinessService, ImportJob
from apps.crm.test_service_currency_import import CurrencyServiceImportTests

from .billing_services import review_charge
from .models import LogisticsCharge
from .parcel_services import change_parcel_status
from .test_concurrency import race
from .test_reviewed_charge_currency import ReviewedPricingFixture

SYNTHETIC_TARIFFS = (
    ("BOX-SXM", "Small Box – SXM", "60.00", "USD"),
    ("BOX-GLP", "Small Box – Guadeloupe", "20.00", "EUR"),
    ("BOX-SKB", "Small Box – St. Kitts", "60.00", "XCD"),
    ("PALLET-SXM", "Full Pallet – SXM", "350.00", "USD"),
    ("PALLET-GLP", "Full Pallet – Guadeloupe", "150.00", "EUR"),
)


def tariff_rows():
    return [
        dict(
            external_code=code,
            name=name,
            unit_price=amount,
            currency=currency,
            category="Synthetic fixed freight",
        )
        for code, name, amount, currency in SYNTHETIC_TARIFFS
    ]


class ImportedTariffFinanceTests(ReviewedPricingFixture, TestCase):
    upload = CurrencyServiceImportTests.upload

    def test_five_imported_pairs_drive_existing_financial_documents(self):
        from apps.crm.importing.services import SERVICE_TEMPLATE_V2_FIELDS

        self.setup_currencies()
        import_url = reverse("business_service_import")
        upload = self.client.post(
            import_url, {"csv_file": self.upload(tariff_rows(), headers=SERVICE_TEMPLATE_V2_FIELDS)}
        )
        self.assertEqual(upload.status_code, 302)
        job = ImportJob.objects.get(business=self.business)
        preview = self.client.get(upload.url)
        self.assertContains(preview, "60.00 USD")
        self.assertContains(preview, "150.00 EUR")
        self.assertEqual(preview.context["summary"]["create_count"], 5)
        self.assertFalse(BusinessService.objects.exists())
        result = self.client.post(
            reverse("business_service_import_execute", args=[job.pk]), follow=True
        )
        self.assertContains(result, "Service import complete.")
        job.refresh_from_db()
        self.assertEqual((job.rows_created, job.rows_error), (5, 0))
        tariffs = {
            row.external_code: row for row in BusinessService.objects.filter(business=self.business)
        }
        self.assertEqual(
            [
                (tariffs[code].name, tariffs[code].unit_price, tariffs[code].original_currency)
                for code, _, _, _ in SYNTHETIC_TARIFFS
            ],
            [(name, Decimal(amount), currency) for _, name, amount, currency in SYNTHETIC_TARIFFS],
        )

        catalogue = reverse("business_service_list")
        self.assertContains(
            self.client.get(catalogue, {"estimate_currency": "EUR"}), "Estimate EUR 55.45"
        )
        self.assertContains(self.client.get(catalogue), "USD 350.00")
        rates = [("USD", "60.00", "21.64"), ("XCD", "162.00", "58.43"), ("EUR", "55.45", "20.00")]
        sites = {}
        for code, usd_amount, eur_amount in rates:
            sites[code] = self.site("SITE-" + code, code)
            self.select(sites[code])
            for tariff, expected in [("BOX-SXM", usd_amount), ("BOX-GLP", eur_amount)]:
                quote = review_charge(**self.inputs(service=tariffs[tariff]))
                self.assertEqual(
                    (quote.resolution.code, quote.unit_price), (code, Decimal(expected))
                )
        self.select(sites["XCD"])
        override = review_charge(
            **self.inputs(service=tariffs["BOX-SXM"], transaction_currency="EUR")
        )
        self.assertEqual((override.resolution.code, override.unit_price), ("EUR", Decimal("55.45")))
        self.select(sites["EUR"])
        manual = self.confirm(self.manual("45.00"))
        self.assertEqual((manual.currency_snapshot, manual.unit_price), ("EUR", Decimal("45.00")))

        quantity_charge = self.confirm(self.inputs(service=tariffs["BOX-SXM"], quantity=3))
        self.assertEqual(quantity_charge.total, Decimal("166.35"))
        self.assertEqual(quantity_charge.pricing_evidence.original_unit_price, Decimal("60.00"))
        self.assertEqual(quantity_charge.pricing_evidence.original_currency, "USD")
        self.set_tax("10")
        parcel = self.parcel()
        url = reverse("logistics_parcel_charge", args=[parcel.pk])
        data = {
            "pricing_action": "review",
            "charge_type": "service",
            "service": tariffs["BOX-SXM"].pk,
            "quantity": "1",
            "idempotency_key": str(uuid.uuid4()),
        }
        quote = self.client.post(url, data).json()["review"]
        self.assertEqual((quote["resolution"]["code"], quote["unit_price"]), ("EUR", "55.45"))
        data.update(pricing_action="confirm", review_token=quote["token"])
        confirmed = self.client.post(url, data).json()
        charge = LogisticsCharge.objects.get(pk=confirmed["charge_id"])
        self.assertEqual(self.client.post(url, data).json(), confirmed)

        grouping = reverse("logistics_parcel_invoice", args=[parcel.pk])
        self.assertEqual(self.client.post(grouping, {"charges": [charge.pk]}).status_code, 302)
        invoice = Invoice.objects.get(business=self.business)
        invoice = change_invoice_status(
            business=self.business, actor=self.user, invoice=invoice, status="SENT"
        )
        self.assertEqual(
            (invoice.currency_code, invoice.tax, invoice.total),
            ("EUR", Decimal("5.55"), Decimal("61.00")),
        )
        pdf = self.client.get(reverse("invoice_pdf_download", args=[invoice.pk]))
        self.assertTrue(pdf.content.startswith(b"%PDF"))
        receipt_url = reverse("invoice_payment_record", args=[invoice.pk])
        self.assertEqual(
            self.client.post(
                receipt_url,
                {
                    "amount": "61.00",
                    "currency": "EUR",
                    "method": "CASH",
                    "reference": "SYNTHETIC-RECEIPT",
                    "idempotency_key": str(uuid.uuid4()),
                },
            ).status_code,
            302,
        )
        receipt = InvoicePayment.objects.get(invoice=invoice)
        self.assertEqual(receipt.currency, "EUR")
        change_parcel_status(
            business=self.business, actor=self.user, parcel=parcel, status="CANCELLED"
        )
        cancellation = reverse("logistics_parcel_cancellation_settlement", args=[parcel.pk])
        cancellation_data = {
            "reason_reference": "Synthetic evaluation",
            "idempotency_key": str(uuid.uuid4()),
        }
        settlement = self.client.post(cancellation, cancellation_data)
        self.assertEqual(
            self.client.post(
                cancellation,
                {
                    "confirmation": settlement.context["confirmation"],
                },
            ).status_code,
            302,
        )
        settlement = self.client.get(cancellation)
        refund = settlement.context["refunds"][0]
        self.assertEqual((refund["due"], refund["currency"]), (Decimal("55.45"), "EUR"))
        self.assertEqual(
            self.client.post(
                refund["url"],
                {
                    "action": "REFUND",
                    "amount": "55.45",
                    "currency": "EUR",
                    "reference": "SYNTHETIC-REFUND",
                    "reason_reference": "Synthetic evaluation",
                    "cancellation_credit": settlement.context["credits"][0]["credit"].pk,
                    "idempotency_key": str(uuid.uuid4()),
                },
            ).status_code,
            302,
        )
        self.assertEqual(InvoicePayment.objects.get(original=receipt).currency, "EUR")
        usd_invoice = self.bill(
            self.confirm(self.inputs(service=tariffs["BOX-SXM"], transaction_currency="USD"))
        )
        self.assertEqual(usd_invoice.currency_code, "USD")
        dashboard = self.client.get(reverse("agent_dashboard"))
        self.assertContains(dashboard, "Grouped by saved invoice currency")
        self.assertContains(dashboard, "USD 66.00")
        self.assertContains(dashboard, "55.45")
        self.publish(rates={"USD": "2.8000", "EUR": "2.9214"})
        self.assertEqual(
            review_charge(**self.inputs(service=tariffs["BOX-SXM"])).unit_price, Decimal("57.51")
        )
        charge.refresh_from_db()
        invoice.refresh_from_db()
        self.assertEqual((charge.unit_price, invoice.total), (Decimal("55.45"), Decimal("61.00")))
        self.assertEqual(InvoicePayment.objects.get(original=receipt).amount, Decimal("55.45"))


@skipUnless(connection.vendor == "postgresql", "Requires PostgreSQL row locks")
class CurrencyImportConcurrencyTests(ReviewedPricingFixture, TransactionTestCase):
    upload = CurrencyServiceImportTests.upload
    preview_job = CurrencyServiceImportTests.preview_job
    execute = CurrencyServiceImportTests.execute

    def test_two_confirmations_write_each_currency_pair_once(self):
        self.setup_currencies()
        job, preview = self.preview_job(tariff_rows())
        self.assertTrue(preview.ready)
        outcomes = race([lambda: self.execute(job)] * 2)
        self.assertTrue(all(status == "ok" for status, _ in outcomes))
        self.assertCountEqual(
            [result.code for _, result in outcomes],
            [ServiceImportExecutionCode.COMPLETED, ServiceImportExecutionCode.ALREADY_COMPLETED],
        )
        self.assertEqual(BusinessService.objects.filter(business=self.business).count(), 5)
