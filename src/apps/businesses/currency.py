"""Operational currency arithmetic shared with customer billing."""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Context, Decimal, InvalidOperation, localcontext

from django.core.exceptions import ValidationError
from django.core.validators import DecimalValidator

CURRENCY_QUANTA = dict.fromkeys(("USD", "XCD", "EUR", "ANG"), Decimal("0.01"))
RATE_MAX_DIGITS = 24
RATE_DECIMAL_PLACES = 12
UNIT_ROUNDING_POLICY = "unit-half-up-v1"


def currency_code(value: str) -> str:
    code = value.strip().upper() if isinstance(value, str) else ""
    if code not in CURRENCY_QUANTA:
        raise ValidationError(
            "Choose a supported operational currency.", code="unsupported_currency"
        )
    return code


def _exact_decimal(value: Decimal | str | int) -> Decimal:
    if not isinstance(value, (Decimal, str, int)) or isinstance(value, bool):
        raise ValidationError("Use a Decimal, integer, or exact decimal string.")
    try:
        result = Decimal(value)
    except InvalidOperation as exc:
        raise ValidationError("Enter a valid decimal value.") from exc
    if not result.is_finite():
        raise ValidationError("Enter a finite decimal value.")
    return result


def exchange_rate(value: Decimal | str | int) -> Decimal:
    rate = _exact_decimal(value)
    DecimalValidator(RATE_MAX_DIGITS, RATE_DECIMAL_PLACES)(rate)
    if rate <= 0:
        raise ValidationError("Exchange rates must be positive.", code="invalid_rate")
    return rate


def unit_amount(value: Decimal | str | int, currency: str) -> Decimal:
    amount = _exact_decimal(value)
    DecimalValidator(12, -CURRENCY_QUANTA[currency].as_tuple().exponent)(amount)
    if amount < 0:
        raise ValidationError("Unit prices cannot be negative.")
    return amount


@dataclass(frozen=True, slots=True)
class UnitPriceConversion:
    original_amount: Decimal
    original_currency: str
    unit_price: Decimal
    transaction_currency: str
    rate_version_id: int | None = None
    reference_currency: str | None = None
    source_rate: Decimal | None = None
    target_rate: Decimal | None = None
    rounding_policy: str = UNIT_ROUNDING_POLICY


def convert_unit_price_at_version(amount, source, target, *, version=None) -> UnitPriceConversion:
    """Convert already authorized currencies using one immutable rate set."""
    source, target = currency_code(source), currency_code(target)
    amount = unit_amount(amount, source)
    if source == target:
        return UnitPriceConversion(amount, source, amount, target)
    if version is None:
        raise ValidationError("A published exchange rate version is required.", code="missing_rate")

    reference = version.reference_currency
    rates = {**version.rates, reference: "1"}
    for code in (source, target):
        if code not in rates:
            raise ValidationError(
                "No %(code)s exchange rate exists in the selected version.",
                code="missing_rate",
                params={"code": code},
            )
    source_rate, target_rate = exchange_rate(rates[source]), exchange_rate(rates[target])
    with localcontext(Context(prec=50, rounding=ROUND_HALF_UP)):
        converted = (amount * source_rate / target_rate).quantize(CURRENCY_QUANTA[target])
    unit_amount(converted, target)
    if amount > 0 and converted == 0:
        raise ValidationError(
            "The converted unit price rounds to zero. Review the price manually.",
            code="rounds_to_zero",
        )
    return UnitPriceConversion(
        amount, source, converted, target, version.pk, reference, source_rate, target_rate
    )
