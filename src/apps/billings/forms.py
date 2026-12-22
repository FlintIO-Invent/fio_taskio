from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django import forms
from django.utils import timezone


class InvoiceDateFilterForm(forms.Form):
    from_date = forms.DateField(
        label="From date",
        required=False,
        input_formats=["%Y-%m-%d"],
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date", "class": "form-control"}),
    )
    to_date = forms.DateField(
        label="To date",
        required=False,
        input_formats=["%Y-%m-%d"],
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date", "class": "form-control"}),
    )

    def __init__(self, *args, business, **kwargs):
        super().__init__(*args, **kwargs)
        try:
            self.business_timezone = ZoneInfo(business.timezone)
        except (TypeError, ValueError, ZoneInfoNotFoundError):
            self.business_timezone = timezone.get_default_timezone()

    def clean(self):
        cleaned = super().clean()
        start, end = cleaned.get("from_date"), cleaned.get("to_date")
        if start and end and start > end:
            self.add_error("to_date", "To date must be on or after From date.")
        return cleaned

    def filter_invoices(self, invoices):
        if not self.is_valid():
            return invoices.none()
        start, end = self.cleaned_data["from_date"], self.cleaned_data["to_date"]
        if not (start or end):
            return invoices

        # A single field selects one business-local calendar day. Use timestamp
        # bounds so the existing (business, created_at) index can be used.
        first_day, last_day = start or end, end or start
        invoices = invoices.filter(
            created_at__gte=datetime.combine(first_day, time.min, self.business_timezone)
        )
        if last_day < date.max:
            invoices = invoices.filter(
                created_at__lt=datetime.combine(
                    last_day + timedelta(days=1), time.min, self.business_timezone
                )
            )
        return invoices
