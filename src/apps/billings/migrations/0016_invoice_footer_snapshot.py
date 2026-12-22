from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("billings", "0015_invoiceobligationshare_invoicecancellationcredit_and_more"),
        ("businesses", "0040_business_invoice_footer"),
    ]

    operations = [
        migrations.AddField(
            model_name="invoice",
            name="invoice_footer_snapshot",
            field=models.CharField(blank=True, editable=False, max_length=2000, null=True),
        ),
    ]
