"""Logistics workspace forms over the operational currency commands."""

from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator

from apps.accounts.models import TaskIOUser

from .currency import exchange_rate
from .currency_services import (
    active_currency_codes,
    latest_rate_version,
    publish_exchange_rates,
    set_currency_opt_in,
    set_supported_currencies,
)
from .models import Business, BusinessUser, CurrencyConfiguration


class SupportedCurrenciesForm(forms.Form):
    currencies = forms.MultipleChoiceField(
        choices=Business.Currency.choices,
        label="Active currencies",
        widget=forms.CheckboxSelectMultiple,
    )


class ExchangeRateForm(forms.Form):
    reference = forms.ChoiceField(label="Reference currency")
    reason = forms.CharField(max_length=160, label="Publication reason")
    publish = forms.BooleanField(label="Publish these rates for future price reviews")

    def __init__(self, *args, codes, version, business, **kwargs):
        super().__init__(*args, **kwargs)
        self.codes = sorted(codes)
        self.fields["reference"].choices = [(code, code) for code in self.codes]
        self.fields["reference"].initial = (
            version.reference_currency if version else business.currency
        )
        self.fields["reference"].widget.attrs["class"] = "form-select"
        self.fields["reason"].widget.attrs["class"] = "form-control"
        self.fields["publish"].widget.attrs["class"] = "form-check-input"
        for code in self.codes:
            self.fields[f"rate_{code}"] = forms.CharField(
                label=f"{code} 1 in reference currency",
                required=False,
                initial=version.rates.get(code, "") if version else "",
                widget=forms.TextInput(attrs={"class": "form-control", "inputmode": "decimal"}),
            )
        self.order_fields(
            ["reference", *(f"rate_{code}" for code in self.codes), "reason", "publish"]
        )

    def clean(self):
        data = super().clean()
        rates = {}
        for code in self.codes:
            name = f"rate_{code}"
            if value := data.get(name):
                try:
                    rates[code] = exchange_rate(value)
                except ValidationError as exc:
                    self.add_error(name, exc)
        data["rates"] = rates
        return data


class CurrencyActivationForm(forms.Form):
    activate = forms.BooleanField(
        label="Enable multi-currency for future Logistics charges",
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )


def pricing_settings(business, actor, membership, data=None, *, rate_page=None):
    config = CurrencyConfiguration.objects.filter(business=business).first()
    codes = active_currency_codes(config) if config else {business.currency}
    version = latest_rate_version(config) if config else None
    action = data.get("currency_action") if data is not None else None
    supported = SupportedCurrenciesForm(
        data if action == "supported" else None,
        initial={"currencies": sorted(codes)},
        prefix="supported",
    )
    rates = (
        ExchangeRateForm(
            data if action == "publish" else None,
            codes=codes,
            version=version,
            business=business,
            prefix="rates",
        )
        if config
        else None
    )
    activation = CurrencyActivationForm(data if action == "activate" else None, prefix="activation")
    owner = membership.role == BusinessUser.Role.OWNER
    commands = {
        "supported": (supported, set_supported_currencies),
        "publish": (rates, publish_exchange_rates),
        "activate": (
            activation if owner and not (config and config.is_enabled) else None,
            set_currency_opt_in,
        ),
    }
    if data is not None:
        active_form, command = commands.get(action, (None, None))
        if active_form is None:
            raise PermissionDenied("This currency setting is unavailable.")
        if active_form.is_valid():
            fields = active_form.cleaned_data
            outputs = {
                "supported": {"currencies": fields.get("currencies")},
                "publish": {
                    "reference_currency": fields.get("reference"),
                    "rates": fields.get("rates"),
                    "reason": fields.get("reason"),
                },
                "activate": {"enabled": True},
            }
            try:
                command(business=business, actor=actor, **outputs[action])
            except ValidationError as exc:
                active_form.add_error(None, exc)
            else:
                return None

    history = (
        Paginator(config.rate_versions.order_by("-number"), 25).get_page(rate_page)
        if config
        else []
    )
    publishers = TaskIOUser.objects.in_bulk(row.published_by_id_snapshot for row in history)
    for row in history:
        publisher = publishers.get(row.published_by_id_snapshot)
        row.publisher_label = (
            f"{publisher.first_name} {publisher.last_name}".strip() if publisher else ""
        ) or f"Account {row.published_by_id_snapshot}"
    return {
        "config": config,
        "codes": sorted(codes),
        "version": version,
        "supported": supported,
        "rates": rates,
        "history": history,
        "show_activation": bool(owner and version and not config.is_enabled),
        "activation": activation,
        "keep_open": bool(config or data is not None),
        "configuration_issue": bool(
            config
            and (
                business.currency not in codes
                or (version and version.reference_currency not in codes)
            )
        ),
    }
