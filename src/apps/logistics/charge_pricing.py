"""Authoritative reviewed pricing for Logistics charges."""

import hashlib
import json
from dataclasses import asdict, dataclass, replace
from decimal import Decimal, InvalidOperation

from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.core.validators import DecimalValidator

from apps.billings.services import calculate_tax_amount
from apps.businesses.currency import (
    UNIT_ROUNDING_POLICY,
    convert_unit_price_at_version,
    currency_code,
    unit_amount,
)
from apps.businesses.currency_services import active_currency_codes, latest_rate_version
from apps.businesses.models import BusinessUser

from .location_access import WIDE_ROLES, membership_for
from .location_operations import operation_location
from .models import ChargePricingEvidence, LogisticsCharge, LogisticsLocationAssignment

REVIEW_SALT = "logistics.charge-pricing.v1"
REVIEW_MAX_AGE = 15 * 60
CurrencySource = ChargePricingEvidence.CurrencySource


def _digest(value):
    canonical = json.dumps(value, cls=DjangoJSONEncoder, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass(frozen=True)
class CurrencyResolution:
    code: str
    source: str
    location_id: int | None = None
    location_currency: str | None = None


def resolve_transaction_currency(*, business, actor, configuration, explicit=None, confirmed=None):
    """Resolve currency inside an already authorized, locked charge operation."""
    if confirmed is not None:
        if confirmed.business_id != business.pk:
            raise ValidationError("Charge is unavailable in this workspace.")
        if explicit is not None and currency_code(explicit) != confirmed.currency_snapshot:
            raise ValidationError("A confirmed charge retains its saved currency.")
        return CurrencyResolution(
            currency_code(confirmed.currency_snapshot), CurrencySource.CONFIRMED
        )

    member = membership_for(business, actor)
    if member is None or (explicit is not None and member.role not in WIDE_ROLES):
        raise PermissionDenied(
            "Only owners and administrators can override the transaction currency."
        )
    if configuration.business_id != business.pk or not configuration.is_enabled:
        raise ValidationError("Multi-currency charge pricing is unavailable.")

    location = None
    if member.role in WIDE_ROLES or member.role == BusinessUser.Role.STAFF:
        if (
            LogisticsLocationAssignment.objects.filter(membership=member, is_current=True)
            .exclude(business=business, location__business=business, location__is_active=True)
            .exists()
        ):
            raise PermissionDenied("Select an active authorized work location.")
        location = operation_location(business, actor, required_for_wide_role=False)
    location_currency = location.default_currency if location else None
    if explicit is not None:
        code, source = currency_code(explicit), CurrencySource.EXPLICIT
    elif location_currency is not None:
        code, source = currency_code(location_currency), CurrencySource.LOCATION
    else:
        code, source = currency_code(business.currency), CurrencySource.BUSINESS
    if not {code, business.currency} <= active_currency_codes(configuration):
        raise ValidationError(
            "The resolved currency or business default is inactive or unsupported."
        )
    return CurrencyResolution(code, source, location.pk if location else None, location_currency)


@dataclass(frozen=True)
class ChargeReview:
    resolution: CurrencyResolution
    pricing_source: str
    original_unit_price: Decimal | None
    original_currency: str | None
    unit_price: Decimal
    quantity: Decimal
    subtotal: Decimal
    tax_rate: Decimal
    tax_amount: Decimal
    discount_amount: Decimal | None
    total: Decimal
    rate_version_id: int | None
    source_rate: Decimal | None
    target_rate: Decimal | None
    reference_currency: str | None
    rounding_policy: str = UNIT_ROUNDING_POLICY
    token: str = ""

    def evidence(self, charge, *, catalogue_revision, manual_reason, review_fingerprint):
        return ChargePricingEvidence(
            charge=charge,
            pricing_source=self.pricing_source,
            original_unit_price=self.original_unit_price,
            original_currency=self.original_currency,
            catalogue_revision=catalogue_revision,
            rate_version_id=self.rate_version_id,
            rounding_policy=self.rounding_policy,
            manual_reason=manual_reason,
            tax_rate=self.tax_rate,
            tax_amount=self.tax_amount,
            discount_amount=self.discount_amount,
            transaction_currency_source=self.resolution.source,
            operating_location_id_snapshot=self.resolution.location_id,
            review_fingerprint=review_fingerprint,
        )


class ChargeReviewRequired(ValidationError):
    def __init__(
        self,
        review=None,
        *,
        message="Review the current calculation before confirming this charge.",
    ):
        super().__init__(message, code="review_required")
        self.review = review


def reviewed_request(
    *,
    business,
    actor,
    target,
    client,
    key,
    service_id,
    description,
    quantity,
    unit_price,
    occurrence_reference,
    explicit,
    manual_reason,
):
    """Normalize caller intent before consulting the current catalogue or rates."""
    if isinstance(quantity, (float, bool)):
        raise ValidationError("Use an exact decimal quantity.")
    try:
        quantity = Decimal(quantity)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValidationError("Enter a valid quantity.") from exc
    DecimalValidator(10, 2)(quantity)
    if quantity <= 0:
        raise ValidationError("Charge quantity must be positive.")
    # Enabled operational currencies share the existing two-place money precision.
    explicit = currency_code(explicit) if explicit is not None else None
    if unit_price is not None:
        unit_price = unit_amount(unit_price, explicit or currency_code(business.currency))
    manual_reason = manual_reason.strip()
    if len(manual_reason) > 160 or (unit_price is None and manual_reason):
        raise ValidationError(
            "A manual reason of up to 160 characters applies only to a manual price."
        )
    request = _digest(
        [
            business.pk,
            actor.pk,
            target._meta.label_lower,
            target.pk,
            client.pk,
            str(key),
            str(service_id) if service_id is not None else None,
            description.strip(),
            f"{quantity:.2f}",
            f"{unit_price:.2f}" if unit_price is not None else None,
            occurrence_reference.strip(),
            explicit,
            manual_reason,
        ]
    )
    return request, quantity, unit_price, explicit, manual_reason


def review_fingerprint(request, token):
    return _digest([request, token])


def calculate_charge_review(
    *,
    business,
    actor,
    configuration,
    service,
    quantity,
    unit_price,
    explicit,
    manual_reason,
    request,
    coverage,
    description,
):
    resolution = resolve_transaction_currency(
        business=business, actor=actor, configuration=configuration, explicit=explicit
    )
    if not description or len(description) > 160:
        raise ValidationError("Enter a charge description up to 160 characters.")
    original_currency = service.original_currency if service else None
    original = service.unit_price if original_currency else None
    conversion = None
    source = ChargePricingEvidence.Source.MANUAL
    if unit_price is None:
        source = ChargePricingEvidence.Source.CATALOGUE
        if original_currency is None:
            raise ValidationError(
                "Verify the catalogue currency or enter a manual price in the transaction currency."
            )
        active = active_currency_codes(configuration)
        if original_currency not in active:
            raise ValidationError("The catalogue currency is inactive or unsupported.")
        version = (
            latest_rate_version(configuration) if original_currency != resolution.code else None
        )
        if version is not None and version.reference_currency not in active:
            raise ValidationError("The published reference currency is inactive.")
        conversion = convert_unit_price_at_version(
            original, original_currency, resolution.code, version=version
        )
        unit_price = conversion.unit_price
    elif not manual_reason:
        raise ValidationError("Enter a reason for the agreed manual price.")

    subtotal = LogisticsCharge(quantity=quantity, unit_price=unit_price).total
    tax = calculate_tax_amount(subtotal=subtotal, tax_rate=business.tax_rate)
    total = subtotal + tax
    for amount in (subtotal, tax, total):
        unit_amount(amount, resolution.code)
    review = ChargeReview(
        resolution,
        source,
        original,
        original_currency,
        unit_price,
        quantity,
        subtotal,
        business.tax_rate,
        tax,
        None,
        total,
        conversion.rate_version_id if conversion else None,
        conversion.source_rate if conversion else None,
        conversion.target_rate if conversion else None,
        conversion.reference_currency if conversion else None,
    )
    facts = _digest(
        [
            asdict(review),
            business.currency,
            business.tax_label,
            service.updated_at.isoformat() if service else None,
            description,
            [(item.pk, item.current_status) for item in coverage],
        ]
    )
    token = signing.dumps([request, facts], salt=REVIEW_SALT)
    return replace(review, token=token), facts


def check_charge_review(token, *, request, facts, review):
    if token:
        try:
            checked = signing.loads(token, salt=REVIEW_SALT, max_age=REVIEW_MAX_AGE)
        except signing.BadSignature:
            checked = None
        if checked == [request, facts]:
            return
    raise ChargeReviewRequired(review)
