"""Tenant-scoped Logistics currency setup and conversion for Phase 1B."""

from collections.abc import Iterable, Mapping
from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from apps.billings.models import Invoice
from apps.crm.models import ActivityLog, BusinessService
from apps.crm.services import log_activity
from apps.logistics.location_access import lock_actor_membership
from apps.logistics.models import LogisticsCharge, LogisticsLocation, Parcel

from .currency import (
    UnitPriceConversion,
    convert_unit_price_at_version,
    currency_code,
    exchange_rate,
    unit_amount,
)
from .models import (
    Business,
    BusinessUser,
    CurrencyConfiguration,
    CurrencyRateVersion,
    SupportedCurrency,
)
from .utils import OWNER_ADMIN_ROLES, business_can_modify_workspace, can_use_module


def _locked_workspace(business, actor, *, roles=OWNER_ADMIN_ROLES) -> Business:
    current = (
        Business.objects.select_for_update()
        .filter(pk=business.pk, is_active=True, vertical=Business.Vertical.LOGISTICS)
        .first()
    )
    if current is None or not getattr(actor, "is_authenticated", False):
        raise PermissionDenied("Currency configuration requires an active Logistics workspace.")
    member = lock_actor_membership(current, actor)
    if (
        member is None
        or not member.is_active
        or not member.user.is_active
        or member.role not in roles
        or not business_can_modify_workspace(current)
    ):
        raise PermissionDenied("You cannot manage currency configuration in this workspace.")
    return current


def _audit(business, actor, summary, **payload):
    log_activity(
        business=business,
        actor=actor,
        action_type=ActivityLog.ActionType.STATUS_CHANGED,
        summary=summary,
        payload=payload,
    )


def active_currency_codes(configuration) -> set[str]:
    return set(
        configuration.supported_currencies.filter(is_active=True).values_list("code", flat=True)
    )


def latest_rate_version(configuration):
    return configuration.rate_versions.order_by("-number").first()


def validate_business_currency_change(business, proposed):
    """Validate a configured workspace's default while its Business row is locked."""
    if proposed == business.currency:
        return
    configuration = CurrencyConfiguration.objects.filter(business=business).first()
    if configuration is None:
        return
    if proposed not in active_currency_codes(configuration):
        raise ValidationError(
            "Activate the proposed currency before changing the business default."
        )
    if (
        business.cancellation_service_charge
        or Parcel.objects.filter(business=business, declared_value__gt=0).exists()
        or BusinessService.objects.filter(
            business=business, original_currency__isnull=True
        ).exists()
    ):
        raise ValidationError(
            "Review saved cancellation fees, parcel declared values and unverified catalogue "
            "prices before changing the business default."
        )


@transaction.atomic
def set_supported_currencies(
    *, business, actor, currencies: Iterable[str]
) -> CurrencyConfiguration:
    """Replace the supported set. Historical currency codes and publications are retained."""
    current = _locked_workspace(business, actor)
    codes = {currency_code(code) for code in currencies}
    if current.currency not in codes:
        raise ValidationError("The business default must remain a supported currency.")
    configuration, _ = CurrencyConfiguration.objects.get_or_create(business=current)
    latest = latest_rate_version(configuration)
    if latest is not None and latest.reference_currency not in codes:
        raise ValidationError("The published reference currency must remain supported.")
    old_codes = active_currency_codes(configuration)
    if LogisticsLocation.objects.filter(
        business=current, is_active=True, default_currency__in=old_codes - codes
    ).exists():
        raise ValidationError("An active operating location still uses a currency being retired.")
    if BusinessService.objects.filter(
        business=current, is_active=True, original_currency__in=old_codes - codes
    ).exists():
        raise ValidationError("An active catalogue price still uses a currency being retired.")
    for code in sorted(codes | old_codes):
        SupportedCurrency.objects.update_or_create(
            configuration=configuration, code=code, defaults={"is_active": code in codes}
        )
    if old_codes != codes:
        _audit(
            current,
            actor,
            "Supported operational currencies changed",
            previous=sorted(old_codes),
            current=sorted(codes),
        )
    return configuration


@transaction.atomic
def publish_exchange_rates(
    *, business, actor, reference_currency: str, rates: Mapping, reason: str
) -> CurrencyRateVersion:
    current = _locked_workspace(business, actor)
    reference = currency_code(reference_currency)
    reason = reason.strip() if isinstance(reason, str) else ""
    if not reason:
        raise ValidationError("Enter a reason for the rate publication.")
    configuration = CurrencyConfiguration.objects.filter(business=current).first()
    if configuration is None:
        raise ValidationError("Configure supported currencies before publishing exchange rates.")
    supported = active_currency_codes(configuration)
    if reference not in supported or current.currency not in supported:
        raise ValidationError(
            "The reference and business default must be active supported currencies."
        )
    if not isinstance(rates, Mapping):
        raise ValidationError("Supply exchange rates by currency code.")
    normalized = {}
    for raw_code, value in rates.items():
        code = currency_code(raw_code)
        if code not in supported:
            raise ValidationError("Exchange rates can only use active supported currencies.")
        if code in normalized:
            raise ValidationError("Supply only one exchange rate per currency.")
        rate = exchange_rate(value)
        if code == reference and rate != 1:
            raise ValidationError("The reference currency is exactly one.")
        normalized[code] = format(rate, "f")
    normalized.pop(reference, None)
    previous = latest_rate_version(configuration)
    if (
        previous
        and previous.reference_currency != reference
        and (
            LogisticsCharge.objects.filter(business=current).exists()
            or Invoice.objects.filter(business=current).exists()
        )
    ):
        raise ValidationError(
            "Changing the reference after financial activity needs accounting review."
        )
    version = CurrencyRateVersion(
        configuration=configuration,
        number=previous.number + 1 if previous else 1,
        reference_currency=reference,
        rates=normalized,
        published_by_id_snapshot=actor.pk,
        reason=reason,
    )
    version._publish()
    _audit(
        current,
        actor,
        "Operational exchange rates published",
        rate_version=version.number,
        reference_currency=reference,
    )
    return version


@transaction.atomic
def set_currency_opt_in(*, business, actor, enabled: bool) -> CurrencyConfiguration:
    """Enable the foundation for this tenant. Live charge and invoice paths remain separate."""
    current = _locked_workspace(business, actor, roles=(BusinessUser.Role.OWNER,))
    if type(enabled) is not bool:
        raise ValidationError("Choose whether to enable the currency foundation.")
    configuration, _ = CurrencyConfiguration.objects.get_or_create(business=current)
    if enabled:
        latest = latest_rate_version(configuration)
        supported = active_currency_codes(configuration)
        if latest is None or not {current.currency, latest.reference_currency} <= supported:
            raise ValidationError(
                "Set active default and reference currencies and publish rates first."
            )
    if configuration.is_enabled != enabled:
        configuration.is_enabled = enabled
        configuration.save(update_fields=["is_enabled", "updated_at"])
        _audit(current, actor, "Currency foundation opt-in changed", enabled=enabled)
    return configuration


@transaction.atomic
def convert_unit_price(
    *, business, actor, amount, source_currency, target_currency, rate_version_id=None
) -> UnitPriceConversion:
    """Resolve tenant currencies for a backend quote. This does not write a charge."""
    current = _locked_workspace(business, actor)
    source, target = currency_code(source_currency), currency_code(target_currency)
    configuration = CurrencyConfiguration.objects.filter(business=current, is_enabled=True).first()
    if configuration is None:
        if rate_version_id is not None or {source, target} != {current.currency}:
            raise ValidationError(
                "Only the business default is available while multi-currency is disabled.",
                code="currency_disabled",
            )
        return convert_unit_price_at_version(amount, source, target)
    supported = active_currency_codes(configuration)
    if not {current.currency, source, target} <= supported:
        raise ValidationError(
            "Choose active currencies supported by this workspace.", code="unsupported_currency"
        )
    if rate_version_id is not None:
        if type(rate_version_id) is not int or rate_version_id <= 0:
            raise ValidationError("Choose a published exchange rate version.")
        version = configuration.rate_versions.filter(pk=rate_version_id).first()
        if version is None:
            raise ValidationError("This exchange rate version is unavailable in this workspace.")
    else:
        version = None if source == target else latest_rate_version(configuration)
    if version is not None and version.reference_currency not in supported:
        raise ValidationError("The selected version's reference currency is inactive.")
    return convert_unit_price_at_version(amount, source, target, version=version)


@transaction.atomic
def verify_service_currency(
    *,
    business,
    actor,
    service_id,
    currency: str,
    expected_unit_price: Decimal | str | int,
    reason: str,
) -> BusinessService:
    """Attest an existing commercial denomination without repricing the service."""
    current = _locked_workspace(business, actor)
    if not can_use_module(current, "services"):
        raise PermissionDenied("Your workspace subscription does not permit catalogue changes.")
    code = currency_code(currency)
    reason = reason.strip() if isinstance(reason, str) else ""
    if not reason or len(reason) > 160:
        raise ValidationError("Supply a denomination verification reason up to 160 characters.")
    if (
        code != current.currency
        and not SupportedCurrency.objects.filter(
            configuration__business=current,
            configuration__is_enabled=True,
            code=code,
            is_active=True,
        ).exists()
    ):
        raise ValidationError(
            "Foreign catalogue verification requires an enabled supported currency."
        )
    expected = unit_amount(expected_unit_price, code)
    service = (
        BusinessService.objects.select_for_update().filter(business=current, pk=service_id).first()
    )
    if service is None:
        raise ValidationError("This service is unavailable in this workspace.")
    if service.unit_price != expected or service.original_currency not in (None, code):
        raise ValidationError("The current price or previously verified currency needs review.")
    if service.original_currency is None:
        service.original_currency = code
        service.save(update_fields=["original_currency", "updated_at"])
        _audit(
            current,
            actor,
            "Catalogue price currency verified",
            service_id=service.pk,
            currency=code,
            unit_price=str(expected),
            reason=reason,
        )
    return service


@transaction.atomic
def save_service_currency_pair(*, business, actor, service, code, revision, confirmed, reason):
    """Save an authorized catalogue amount and its denomination together."""
    current = _locked_workspace(business, actor)
    if not can_use_module(current, "services") or service.business_id != current.pk:
        raise PermissionDenied("This catalogue service is unavailable in the workspace.")
    configuration = CurrencyConfiguration.objects.filter(business=current, is_enabled=True).first()
    code = currency_code(code)
    if configuration is None or code not in active_currency_codes(configuration):
        raise ValidationError("Choose an active supported original currency.")
    amount = unit_amount(service.unit_price, code)
    previous = None
    if service.pk:
        previous = (
            BusinessService.objects.select_for_update()
            .filter(business=current, pk=service.pk)
            .first()
        )
        if previous is None or previous.updated_at.isoformat() != revision:
            raise ValidationError(
                "The saved service changed. Reload the editor and review the price."
            )
        if previous.original_currency != code and (not confirmed or not reason.strip()):
            raise ValidationError("Confirm the original currency change and explain its source.")
    service.original_currency = code
    service.unit_price = amount
    service._validating_currency_pair = True
    try:
        service.save()
    finally:
        del service._validating_currency_pair
    if previous is None or (previous.original_currency, previous.unit_price) != (code, amount):
        _audit(
            current,
            actor,
            "Catalogue price pair saved",
            service_id=service.pk,
            previous_currency=previous.original_currency if previous else None,
            previous_amount=str(previous.unit_price) if previous else None,
            currency=code,
            unit_price=str(amount),
            reason=reason,
        )
