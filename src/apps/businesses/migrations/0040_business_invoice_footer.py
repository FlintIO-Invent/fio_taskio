from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("businesses", "0039_pricing_currency_foundation")]

    operations = [
        migrations.AddField(
            model_name="business",
            name="invoice_footer",
            field=models.CharField(blank=True, default="", max_length=2000),
        ),
    ]
