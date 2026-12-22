from __future__ import annotations

import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone

from .billing_policy import (
    billing_offering,
    is_stripe_billable_plan,
    logistics_local_billing_bypass_enabled,
    offering_allows_interval,
    plan_matches_business,
)
from .capabilities import business_has_capability, plan_module_name, vertical_has_capability
from .localization import format_business_address_lines, uses_europe_pricing_region
from .plan_catalog import (
    LOGISTICS_TIER_CAPACITY_FIELDS,
    LOGISTICS_TIER_SLUGS,
    PUBLIC_PAID_PLAN_ORDERING,
    PUBLIC_PAID_PLAN_SLUGS,
    PUBLIC_PRICING_CURRENCIES,
)
from .service_limits import ServiceCapacityQuerySet
from .usage_limits import capacity_guard

INVOICE_FOOTER_MAX_LENGTH = 2000


def default_business_invitation_expiry():
    return timezone.now() + timedelta(days=7)


class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class SubscriptionAccessMode(models.TextChoices):
    FULL = "full", "Full"
    RESTRICTED = "restricted", "Restricted"
    NONE = "none", "None"


@dataclass(frozen=True)
class SubscriptionAccessState:
    code: str
    mode: SubscriptionAccessMode
    has_access: bool
    billing_attention_required: bool
    access_ends_at: datetime | None = None
    reason: str = ""
    can_resume_checkout: bool = False
    should_contact_support: bool = False
    payment_recovery_available: bool = False

    @property
    def local_billing_bypass_active(self) -> bool:
        return self.code == BusinessSubscription.AccessCode.LOCAL_LOGISTICS_BILLING_BYPASS

    @property
    def can_view_workspace(self) -> bool:
        return self.mode in {
            SubscriptionAccessMode.FULL,
            SubscriptionAccessMode.RESTRICTED,
        }

    @property
    def can_modify_workspace(self) -> bool:
        return self.mode == SubscriptionAccessMode.FULL


class Business(TimeStampedModel):
    class Vertical(models.TextChoices):
        SERVICE = "SERVICE", "Service"
        LOGISTICS = "LOGISTICS", "Logistics"

    class Currency(models.TextChoices):
        USD = "USD", "US Dollar (USD)"
        XCD = "XCD", "East Caribbean Dollar (XCD)"
        EUR = "EUR", "Euro (EUR)"
        ANG = "ANG", "Netherlands Antillean Guilder (ANG)"

    name = models.CharField(max_length=120)
    slug = models.SlugField(max_length=150, unique=True)
    business_type = models.CharField(max_length=120, blank=True, default="")
    vertical = models.CharField(
        max_length=20,
        choices=Vertical.choices,
        default=Vertical.SERVICE,
    )
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=30, blank=True)
    address_line_1 = models.CharField(max_length=255, blank=True, default="")
    address_line_2 = models.CharField(max_length=255, blank=True, default="")
    city = models.CharField(max_length=120, blank=True, default="")
    region = models.CharField(max_length=120, blank=True, default="")
    postal_code = models.CharField(max_length=40, blank=True, default="")
    address = models.TextField(blank=True)
    country = models.CharField(max_length=100, blank=True)
    currency = models.CharField(
        max_length=3,
        choices=Currency.choices,
        default=Currency.USD,
    )
    timezone = models.CharField(max_length=100, default="UTC")
    default_locale = models.CharField(max_length=35, blank=True, default="")
    tax_label = models.CharField(max_length=40, blank=True, default="Tax")
    tax_rate = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[
            MinValueValidator(Decimal("0.00")),
            MaxValueValidator(Decimal("100.00")),
        ],
    )
    cancellation_service_charge = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
        help_text="Fixed amount per cancelled Parcel, in the business currency. Zero means no charge.",
    )
    invoice_prefix = models.CharField(max_length=12, default="INV")
    logistics_vessel_names = models.TextField(blank=True, default="")
    logistics_carrier_names = models.TextField(blank=True, default="")
    logistics_default_vessel = models.CharField(max_length=160, blank=True, default="")
    logistics_default_carrier = models.CharField(max_length=160, blank=True, default="")
    invoice_start_number = models.PositiveIntegerField(default=1)
    invoice_footer = models.CharField(max_length=INVOICE_FOOTER_MAX_LENGTH, blank=True, default="")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(cancellation_service_charge__gte=0),
                name="business_cancellation_service_charge_nonnegative",
            ),
        ]

    def __str__(self) -> str:
        return self.name

    @property
    def formatted_address_lines(self) -> list[str]:
        return format_business_address_lines(
            address_line_1=self.address_line_1,
            address_line_2=self.address_line_2,
            city=self.city,
            region=self.region,
            postal_code=self.postal_code,
            country=self.country,
            legacy_address=self.address,
        )

    @property
    def has_active_subscription(self) -> bool:
        try:
            subscription = self.subscription
        except BusinessSubscription.DoesNotExist:
            return False
        return subscription.has_access

    @property
    def is_trialing(self) -> bool:
        try:
            subscription = self.subscription
        except BusinessSubscription.DoesNotExist:
            return False
        return subscription.is_trialing

    def has_capability(self, module_name: str) -> bool:
        return business_has_capability(self, module_name)

    def can_use_module(self, module_name: str) -> bool:
        try:
            subscription = self.subscription
        except BusinessSubscription.DoesNotExist:
            return False
        return subscription.can_use_module(module_name)

    def can_view_module(self, module_name: str) -> bool:
        try:
            subscription = self.subscription
        except BusinessSubscription.DoesNotExist:
            return False
        return subscription.can_view_module(module_name)


class BusinessInvoiceLogo(TimeStampedModel):
    business = models.OneToOneField(
        Business, on_delete=models.CASCADE, related_name="invoice_logo"
    )
    png_data = models.BinaryField(max_length=512 * 1024)


class CurrencyConfigurationQuerySet(models.QuerySet):
    def delete(self):
        raise ValidationError("Currency configuration is retained until workspace purge.")


class CurrencyConfiguration(TimeStampedModel):
    """Opt-in for the Logistics currency foundation. The Business owns the operating default."""

    objects = CurrencyConfigurationQuerySet.as_manager()
    business = models.OneToOneField(
        Business, on_delete=models.CASCADE, related_name="currency_configuration"
    )
    is_enabled = models.BooleanField(default=False)

    def delete(self, *args, **kwargs):
        raise ValidationError("Currency configuration is retained until workspace purge.")


class SupportedCurrency(models.Model):
    configuration = models.ForeignKey(
        CurrencyConfiguration, on_delete=models.CASCADE, related_name="supported_currencies"
    )
    code = models.CharField(max_length=3, choices=Business.Currency.choices)
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("configuration", "code"), name="businesses_supported_currency_unique"
            ),
            models.CheckConstraint(
                condition=models.Q(code__in=Business.Currency.values),
                name="businesses_supported_currency_known",
            ),
        ]


class CurrencyRateVersionQuerySet(CurrencyConfigurationQuerySet):
    def update(self, **kwargs):
        raise ValidationError("Published exchange rates are immutable.")

    def bulk_update(self, objs, fields, **kwargs):
        raise ValidationError("Published exchange rates are immutable.")

    def bulk_create(self, objs, **kwargs):
        raise ValidationError("Publish exchange rates through the currency service.")


class CurrencyRateVersion(models.Model):
    """A complete publication of supplied rates, stored as exact decimal strings."""

    objects = CurrencyRateVersionQuerySet.as_manager()
    configuration = models.ForeignKey(
        CurrencyConfiguration, on_delete=models.CASCADE, related_name="rate_versions"
    )
    number = models.PositiveIntegerField()
    reference_currency = models.CharField(max_length=3, choices=Business.Currency.choices)
    rates = models.JSONField(default=dict, blank=True)
    published_by_id_snapshot = models.PositiveBigIntegerField()
    published_at = models.DateTimeField(auto_now_add=True)
    reason = models.CharField(max_length=160)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("configuration", "number"), name="businesses_currency_rate_version_unique"
            ),
            models.CheckConstraint(
                condition=models.Q(number__gt=0, reference_currency__in=Business.Currency.values),
                name="businesses_currency_rate_version_valid",
            ),
        ]

    def save(self, *args, **kwargs):
        raise ValidationError("Publish exchange rates through the currency service.")

    def delete(self, *args, **kwargs):
        raise ValidationError("Published exchange rates are retained until workspace purge.")

    def _publish(self):
        if not self._state.adding or self.pk is not None:
            raise ValidationError("Published exchange rates are immutable.")
        self.full_clean()
        super().save(force_insert=True)


class BusinessDataOperation(models.Model):
    class Mode(models.TextChoices):
        DEACTIVATE = "deactivate", "Deactivate"
        ANONYMIZE = "anonymize", "Anonymize"
        PURGE = "purge", "Purge"

    class Status(models.TextChoices):
        STARTED = "started", "Started"
        COMPLETED = "completed", "Completed"
        FAILED = "failed", "Failed"

    operation_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    business_id_snapshot = models.PositiveBigIntegerField()
    mode = models.CharField(max_length=20, choices=Mode.choices)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.STARTED,
    )
    operator_id_snapshot = models.PositiveBigIntegerField(null=True, blank=True)
    reason_reference = models.CharField(max_length=120, blank=True, default="")
    record_counts = models.JSONField(default=dict, blank=True)
    started_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    error_code = models.CharField(max_length=80, blank=True, default="")

    class Meta:
        ordering = ["-started_at", "-pk"]
        indexes = [
            models.Index(fields=["business_id_snapshot", "started_at"]),
        ]

    def __str__(self) -> str:
        return (
            f"{self.operation_id} - business #{self.business_id_snapshot} "
            f"({self.get_status_display()})"
        )


class DemoSeedRun(TimeStampedModel):
    run_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    business = models.OneToOneField(
        Business,
        on_delete=models.CASCADE,
        related_name="demo_seed_run",
    )
    planned_counts = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["business_id"]

    def __str__(self) -> str:
        return f"Demo seed {self.run_id} for business #{self.business_id}"


class DemoSeedRecord(models.Model):
    seed_run = models.ForeignKey(
        DemoSeedRun,
        on_delete=models.CASCADE,
        related_name="owned_records",
    )
    model_label = models.CharField(max_length=100)
    object_pk = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["model_label", "object_pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["seed_run", "model_label", "object_pk"],
                name="businesses_demo_seed_record_unique_target",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.model_label}#{self.object_pk} owned by {self.seed_run_id}"


class BusinessBookingSettings(TimeStampedModel):
    class ConfirmationMode(models.TextChoices):
        REQUEST_ONLY = "request_only", "Request first / manual confirmation"
        AUTO_CONFIRM_LATER = "auto_confirm_later", "Auto-confirm later"

    business = models.OneToOneField(
        Business,
        on_delete=models.CASCADE,
        related_name="booking_settings",
    )
    booking_enabled = models.BooleanField(default=False)
    default_duration_minutes = models.PositiveIntegerField(
        default=60,
        validators=[MinValueValidator(1)],
    )
    minimum_notice_hours = models.PositiveIntegerField(
        default=24,
        validators=[MinValueValidator(0)],
    )
    maximum_days_ahead = models.PositiveIntegerField(
        default=30,
        validators=[MinValueValidator(1)],
    )
    buffer_minutes = models.PositiveIntegerField(
        default=0,
        validators=[MinValueValidator(0)],
    )
    confirmation_mode = models.CharField(
        max_length=30,
        choices=ConfirmationMode.choices,
        default=ConfirmationMode.REQUEST_ONLY,
    )
    public_booking_instructions = models.TextField(blank=True)
    cancellation_policy_text = models.TextField(blank=True)
    reschedule_policy_text = models.TextField(blank=True)

    class Meta:
        ordering = ["business__name"]
        verbose_name = "business booking settings"
        verbose_name_plural = "business booking settings"

    def __str__(self) -> str:
        return f"Booking settings for {self.business}"

    def clean(self):
        super().clean()

        errors: dict[str, str] = {}

        if self.business_id is None:
            errors["business"] = "Booking settings must belong to a workspace."

        if self.default_duration_minutes is not None and self.default_duration_minutes <= 0:
            errors["default_duration_minutes"] = "Default duration must be greater than zero."

        if self.minimum_notice_hours is not None and self.minimum_notice_hours < 0:
            errors["minimum_notice_hours"] = "Minimum notice cannot be negative."

        if self.maximum_days_ahead is not None and self.maximum_days_ahead <= 0:
            errors["maximum_days_ahead"] = "Maximum days ahead must be greater than zero."

        if self.buffer_minutes is not None and self.buffer_minutes < 0:
            errors["buffer_minutes"] = "Buffer time cannot be negative."

        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)


class WeeklyAvailability(TimeStampedModel):
    class DayOfWeek(models.IntegerChoices):
        MONDAY = 0, "Monday"
        TUESDAY = 1, "Tuesday"
        WEDNESDAY = 2, "Wednesday"
        THURSDAY = 3, "Thursday"
        FRIDAY = 4, "Friday"
        SATURDAY = 5, "Saturday"
        SUNDAY = 6, "Sunday"

    business = models.ForeignKey(
        Business,
        on_delete=models.CASCADE,
        related_name="weekly_availability",
    )
    staff_member = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="availability_blocks",
    )
    day_of_week = models.PositiveSmallIntegerField(choices=DayOfWeek.choices)
    start_time = models.TimeField()
    end_time = models.TimeField()
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["day_of_week", "start_time", "pk"]
        indexes = [
            models.Index(fields=["business", "day_of_week", "is_active"]),
            models.Index(fields=["business", "staff_member", "day_of_week", "is_active"]),
        ]
        verbose_name = "weekly availability"
        verbose_name_plural = "weekly availability"

    def __str__(self) -> str:
        staff_label = "Business-wide"
        if self.staff_member_id:
            get_full_name = getattr(self.staff_member, "get_full_name", None)
            full_name = (get_full_name() if callable(get_full_name) else "") or getattr(
                self.staff_member, "full_name", ""
            )
            staff_label = full_name.strip() or self.staff_member.email
        return (
            f"{self.business} - {staff_label} - {self.get_day_of_week_display()} "
            f"{self.start_time:%H:%M}-{self.end_time:%H:%M}"
        )

    def clean(self):
        super().clean()

        errors: dict[str, str] = {}

        if self.business_id is None:
            errors["business"] = "Availability must belong to a workspace."

        valid_days = {choice.value for choice in self.DayOfWeek}
        if self.day_of_week is not None and self.day_of_week not in valid_days:
            errors["day_of_week"] = "Select a valid day of the week."

        if self.start_time and self.end_time and self.end_time <= self.start_time:
            errors["end_time"] = "End time must be after the start time."

        if self.business_id is not None and self.staff_member_id is not None:
            has_membership = BusinessUser.objects.filter(
                user=self.staff_member,
                business_id=self.business_id,
                is_active=True,
                business__is_active=True,
                role__in=(
                    BusinessUser.Role.OWNER,
                    BusinessUser.Role.ADMIN,
                    BusinessUser.Role.STAFF,
                ),
            ).exists()
            if not has_membership:
                errors["staff_member"] = (
                    "Selected staff member must have an active bookable membership "
                    "in this workspace."
                )

        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)


class ClarivoPlan(TimeStampedModel):
    class Family(models.TextChoices):
        SERVICE = "SERVICE", "Service"
        LOGISTICS = "LOGISTICS", "Logistics"

    MOTIONMATE_PLAN_SLUGS = PUBLIC_PAID_PLAN_SLUGS
    USD_PRICING_REGION = "usd"
    EUR_PRICING_REGION = "eur"
    DEFAULT_PRICING_REGION = USD_PRICING_REGION
    CARIBBEAN_INTERNATIONAL_PRICING_REGION = "caribbean_international"
    NETHERLANDS_PRICING_REGION = "netherlands"
    PRICING_REGION_LABELS = {
        USD_PRICING_REGION: "USD",
        EUR_PRICING_REGION: "EUR",
        CARIBBEAN_INTERNATIONAL_PRICING_REGION: "Caribbean / International",
        NETHERLANDS_PRICING_REGION: "Europe",
    }
    MODULE_FLAG_MAP = {
        "invoicing": "allow_invoicing",
        "appointments": "allow_appointments",
        "public_booking": "allow_public_booking",
        "public_booking_requests": "allow_public_booking",
        "public_request_form": "allow_public_booking",
        "public_request": "allow_public_booking",
    }
    CORE_MODULES = {
        "workspace",
        "crm",
        "clients",
        "client_management",
        "service_requests",
    }

    name = models.CharField(max_length=120)
    family = models.CharField(max_length=20, choices=Family.choices, default=Family.SERVICE)
    slug = models.SlugField(max_length=150, unique=True)
    description = models.TextField(blank=True)
    price_monthly = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    price_yearly = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("0.00"),
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    regional_prices = models.JSONField(default=dict, blank=True)
    is_recommended = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    logistics_free_test_enabled = models.BooleanField(
        default=False,
        verbose_name="Logistics free-test access",
        help_text=(
            "Allow complete Core/Growth/Scale tiers for FREE_TEST / LOCAL access without Stripe. "
            "Leave Is active unchecked to keep paid activation disabled. "
            "Registration still requires the private token and registration setting."
        ),
    )
    max_users = models.PositiveIntegerField(null=True, blank=True)
    max_clients = models.PositiveIntegerField(null=True, blank=True)
    max_invoices_per_month = models.PositiveIntegerField(null=True, blank=True)
    max_appointments_per_month = models.PositiveIntegerField(null=True, blank=True)
    max_public_bookings_per_month = models.PositiveIntegerField(null=True, blank=True)
    max_locations = models.PositiveIntegerField(null=True, blank=True)
    max_services = models.PositiveIntegerField(null=True, blank=True)
    max_parcels_per_month = models.PositiveIntegerField(null=True, blank=True)
    max_shipments_per_month = models.PositiveIntegerField(null=True, blank=True)
    parcel_events_per_month_budget = models.PositiveIntegerField(null=True, blank=True)
    transactional_emails_per_month_budget = models.PositiveIntegerField(null=True, blank=True)
    storage_planning_gb = models.PositiveIntegerField(null=True, blank=True)
    allow_invoicing = models.BooleanField(default=False)
    allow_appointments = models.BooleanField(default=False)
    allow_memberships = models.BooleanField(default=False)
    allow_public_booking = models.BooleanField(default=False)
    allow_public_request_form = models.BooleanField(default=False)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name

    @classmethod
    def motionmate_plan_ordering(cls):
        return models.Case(
            *[
                models.When(slug=slug, then=models.Value(position))
                for position, slug in enumerate(PUBLIC_PAID_PLAN_ORDERING)
            ],
            default=models.Value(len(PUBLIC_PAID_PLAN_ORDERING)),
            output_field=models.IntegerField(),
        )

    @classmethod
    def motionmate_plans(cls):
        return cls.objects.filter(
            is_active=True,
            slug__in=PUBLIC_PAID_PLAN_SLUGS,
            family=cls.Family.SERVICE,
        ).order_by(cls.motionmate_plan_ordering(), "pk")

    @classmethod
    def attach_display_pricing(
        cls,
        plans,
        *,
        business: Business | None = None,
        region: str | None = None,
    ):
        for plan in plans:
            plan.display_pricing = plan.get_display_pricing(business=business, region=region)
            plan.usd_display_pricing = plan.get_display_pricing(region=cls.USD_PRICING_REGION)
            plan.eur_display_pricing = plan.get_display_pricing(region=cls.EUR_PRICING_REGION)
        return plans

    @classmethod
    def pricing_region_for_business(cls, business: Business | None = None) -> str:
        if business is not None and uses_europe_pricing_region(business.country):
            return cls.EUR_PRICING_REGION
        return cls.DEFAULT_PRICING_REGION

    @staticmethod
    def _decimal_from_price(value, fallback: Decimal) -> Decimal:
        if value in (None, ""):
            return fallback
        return Decimal(str(value))

    @staticmethod
    def _format_plan_price(value: Decimal, currency: str = "EUR") -> str:
        amount = Decimal(value or "0.00")
        decimal_places = 0 if amount == amount.to_integral_value() else 2
        formatted_amount = f"{amount:,.{decimal_places}f}"
        currency_symbol = {
            "EUR": "€",
            "USD": "$",
            "XCD": "$",
            "ANG": "ƒ",
        }.get(currency.upper(), f"{currency.upper()} ")
        return f"{currency_symbol}{formatted_amount}"

    def get_pricing_data(
        self,
        *,
        business: Business | None = None,
        region: str | None = None,
    ) -> dict:
        pricing_region = region or self.pricing_region_for_business(business)
        regional_prices = self.regional_prices or {}
        if self.is_logistics_capacity_tier:
            # Staged tiers have explicit regional prices only. Never label an EUR
            # fallback as a USD offer or display the monthly placeholder as free.
            region_data = regional_prices.get(pricing_region) or {}
            currency = pricing_region.upper()
            yearly = region_data.get("yearly")
            configured = region_data.get("currency") == currency and yearly not in (None, "")
            return {
                "region": pricing_region,
                "region_label": self.PRICING_REGION_LABELS.get(pricing_region, "Default"),
                "currency": currency,
                "monthly": None,
                "yearly": Decimal(str(yearly)) if configured else None,
                "tax_note": region_data.get("tax_note", ""),
            }
        fallback_regions = [pricing_region]
        if pricing_region == self.USD_PRICING_REGION:
            fallback_regions.append(self.CARIBBEAN_INTERNATIONAL_PRICING_REGION)
        if pricing_region == self.EUR_PRICING_REGION:
            fallback_regions.append(self.NETHERLANDS_PRICING_REGION)
        fallback_regions.extend(
            [
                self.DEFAULT_PRICING_REGION,
                self.CARIBBEAN_INTERNATIONAL_PRICING_REGION,
            ]
        )
        region_data = {}
        for fallback_region in fallback_regions:
            region_data = regional_prices.get(fallback_region) or {}
            if region_data:
                break

        return {
            "region": pricing_region,
            "region_label": self.PRICING_REGION_LABELS.get(pricing_region, "Default"),
            "currency": region_data.get("currency", "EUR"),
            "monthly": self._decimal_from_price(
                region_data.get("monthly"),
                self.price_monthly,
            ),
            "yearly": self._decimal_from_price(
                region_data.get("yearly"),
                self.price_yearly,
            ),
            "tax_note": region_data.get("tax_note", ""),
        }

    def get_display_pricing(
        self,
        *,
        business: Business | None = None,
        region: str | None = None,
    ) -> dict:
        pricing_data = self.get_pricing_data(business=business, region=region)
        monthly = pricing_data["monthly"]
        yearly = pricing_data["yearly"]
        currency = pricing_data["currency"]

        if self.is_logistics_capacity_tier:
            return {
                **pricing_data,
                "monthly_display": "Annual billing only",
                "yearly_display": (
                    self._format_plan_price(yearly, currency)
                    if yearly is not None
                    else "Not configured"
                ),
            }

        return {
            **pricing_data,
            "monthly_display": self._format_plan_price(monthly, currency),
            "yearly_display": self._format_plan_price(yearly, currency),
        }

    @property
    def staff_account_limit(self) -> int | None:
        if self.max_users is None:
            return None
        return max(self.max_users - 1, 0)

    @property
    def user_limit_summary(self) -> str:
        if self.max_users is None:
            return "Unlimited total users"

        staff_limit = self.staff_account_limit or 0
        staff_label = "staff account" if staff_limit == 1 else "staff accounts"
        return f"{self.max_users} total users: owner + {staff_limit} {staff_label}"

    @property
    def staff_capacity_summary(self) -> str:
        if self.staff_account_limit is None:
            return "Unlimited staff accounts"

        staff_label = "staff account" if self.staff_account_limit == 1 else "staff accounts"
        return f"{self.staff_account_limit} {staff_label}"

    def allows_module(self, module_name: str) -> bool:
        normalized_name = module_name.strip().lower().replace("-", "_")
        if self.family == self.Family.LOGISTICS:
            if not vertical_has_capability(self.family, normalized_name):
                return False
            normalized_name = plan_module_name(normalized_name)
            return self.allow_invoicing if normalized_name == "invoicing" else True
        if normalized_name in self.CORE_MODULES:
            return True

        flag_name = self.MODULE_FLAG_MAP.get(normalized_name)
        if flag_name is None:
            return False

        return bool(getattr(self, flag_name))

    @property
    def is_logistics_capacity_tier(self) -> bool:
        return self.family == self.Family.LOGISTICS and self.slug in LOGISTICS_TIER_SLUGS

    @property
    def has_complete_logistics_capacity(self) -> bool:
        # Null is an established unlimited legacy allowance. New capacity tiers
        # must carry explicit values before they can grant effective access.
        return not self.is_logistics_capacity_tier or all(
            getattr(self, field) is not None for field in LOGISTICS_TIER_CAPACITY_FIELDS
        )

    @property
    def allows_logistics_free_test(self) -> bool:
        return (
            self.logistics_free_test_enabled
            and self.is_logistics_capacity_tier
            and self.has_complete_logistics_capacity
        )

    def clean(self):
        super().clean()
        if self.logistics_free_test_enabled and not self.allows_logistics_free_test:
            raise ValidationError(
                {
                    "logistics_free_test_enabled": (
                        "Free-test access requires a Logistics Core/Growth/Scale tier "
                        "with every capacity configured."
                    )
                }
            )


class BusinessSubscription(TimeStampedModel):
    class Status(models.TextChoices):
        PENDING_CHECKOUT = "pending_checkout", "Pending Checkout"
        TRIALING = "trialing", "Trialing"
        ACTIVE = "active", "Active"
        PAST_DUE = "past_due", "Past Due"
        CANCELLED = "cancelled", "Cancelled"
        EXPIRED = "expired", "Expired"
        SUSPENDED = "suspended", "Suspended"

    class PaymentProvider(models.TextChoices):
        LOCAL = "local", "Local"
        STRIPE = "stripe", "Stripe"

    class ProvisioningSource(models.TextChoices):
        STANDARD = "standard", "Standard"
        BETA = "beta", "Beta"
        FREE_TEST = "free_test", "Free Test"

    class BillingInterval(models.TextChoices):
        MONTHLY = "monthly", "Monthly"
        YEARLY = "yearly", "Yearly"

    class BillingCurrency(models.TextChoices):
        USD = "usd", "USD"
        EUR = "eur", "EUR"

    ACCESS_STATUSES = {
        Status.TRIALING,
        Status.ACTIVE,
    }

    class AccessCode:
        INCOMPATIBLE_OFFERING = "incompatible_offering"
        BUSINESS_INACTIVE = "business_inactive"
        PLAN_INACTIVE = "plan_inactive"
        PENDING_CHECKOUT = "pending_checkout"
        LOCAL_LOGISTICS_BILLING_BYPASS = "local_logistics_billing_bypass"
        LOGISTICS_APPROVAL_REVIEW_REQUIRED = "logistics_approval_review_required"
        TRIAL_ACTIVE = "trial_active"
        TRIAL_EXPIRED = "trial_expired"
        TRIAL_MISSING_END = "trial_missing_end"
        SUBSCRIPTION_ACTIVE = "subscription_active"
        CANCELS_AT_PERIOD_END = "cancels_at_period_end"
        BILLING_PAST_DUE = "billing_past_due"
        PAST_DUE_GRACE = "past_due_grace"
        PAST_DUE_GRACE_EXPIRED = "past_due_grace_expired"
        PAST_DUE_MISSING_GRACE_STATE = "past_due_missing_grace_state"
        PAST_DUE_PROVIDER_IDENTITY_INVALID = "past_due_provider_identity_invalid"
        SUBSCRIPTION_CANCELLED = "subscription_cancelled"
        SUBSCRIPTION_EXPIRED = "subscription_expired"
        PROVIDER_STATE_STALE = "provider_state_stale"
        PROVIDER_PERIOD_MISSING = "provider_period_missing"
        UNSUPPORTED_STATUS = "unsupported_status"

    business = models.OneToOneField(
        Business,
        on_delete=models.CASCADE,
        related_name="subscription",
    )
    logistics_monthly_usage = models.JSONField(null=True, blank=True, editable=False)
    plan = models.ForeignKey(
        ClarivoPlan,
        on_delete=models.PROTECT,
        related_name="subscriptions",
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.TRIALING,
    )
    provisioning_source = models.CharField(
        max_length=20,
        choices=ProvisioningSource.choices,
        default=ProvisioningSource.STANDARD,
        db_index=True,
    )
    trial_start = models.DateTimeField(null=True, blank=True)
    trial_end = models.DateTimeField(null=True, blank=True)
    current_period_start = models.DateTimeField(null=True, blank=True)
    current_period_end = models.DateTimeField(null=True, blank=True)
    cancel_at_period_end = models.BooleanField(default=False)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    payment_provider = models.CharField(
        max_length=30,
        choices=PaymentProvider.choices,
        blank=True,
        default="",
    )
    billing_interval = models.CharField(
        max_length=20,
        choices=BillingInterval.choices,
        blank=True,
        default="",
    )
    billing_currency = models.CharField(
        max_length=3,
        choices=BillingCurrency.choices,
        blank=True,
        default="",
    )
    provider_price_id = models.CharField(max_length=255, blank=True, default="")
    provider_checkout_session_id = models.CharField(max_length=255, blank=True, default="")
    provider_customer_id = models.CharField(max_length=255, blank=True, default="")
    provider_subscription_id = models.CharField(max_length=255, blank=True, default="")
    provider_updated_at = models.DateTimeField(null=True, blank=True)
    past_due_since = models.DateTimeField(null=True, blank=True)
    grace_period_ends_at = models.DateTimeField(null=True, blank=True)
    last_payment_failure_at = models.DateTimeField(null=True, blank=True)
    last_payment_failure_reason = models.CharField(max_length=255, blank=True, default="")
    checkout_session_expires_at = models.DateTimeField(null=True, blank=True)
    logistics_approval_review_required = models.BooleanField(
        default=False,
        help_text="Logistics access is blocked until approval/payment reconciliation is reviewed. "
        "After reviewing the application and Stripe payment, an admin must clear this hold.",
    )

    class Meta:
        ordering = ["business__name"]
        constraints = [
            models.UniqueConstraint(
                fields=["payment_provider", "provider_subscription_id"],
                condition=~models.Q(provider_subscription_id=""),
                name="businesses_unique_provider_subscription",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.business} - {self.plan} ({self.get_status_display()})"

    @property
    def has_access(self) -> bool:
        return self.has_access_at(timezone.now())

    def has_access_at(self, at_time) -> bool:
        return self.has_full_access_at(at_time)

    @property
    def access_mode(self) -> SubscriptionAccessMode:
        return self.access_mode_at(timezone.now())

    def access_mode_at(self, at_time) -> SubscriptionAccessMode:
        return self.effective_access_state_at(at_time).mode

    @property
    def has_restricted_access(self) -> bool:
        return self.has_restricted_access_at(timezone.now())

    def has_full_access_at(self, at_time) -> bool:
        return self.effective_access_state_at(at_time).mode == SubscriptionAccessMode.FULL

    def has_restricted_access_at(self, at_time) -> bool:
        return self.effective_access_state_at(at_time).mode == SubscriptionAccessMode.RESTRICTED

    @property
    def can_view_workspace(self) -> bool:
        return self.can_view_workspace_at(timezone.now())

    def can_view_workspace_at(self, at_time) -> bool:
        return self.effective_access_state_at(at_time).can_view_workspace

    @property
    def can_modify_workspace(self) -> bool:
        return self.can_modify_workspace_at(timezone.now())

    def can_modify_workspace_at(self, at_time) -> bool:
        return self.effective_access_state_at(at_time).can_modify_workspace

    @property
    def effective_access_status(self) -> str:
        return self.effective_access_status_at(timezone.now())

    def effective_access_status_at(self, at_time) -> str:
        return self.effective_access_state_at(at_time).code

    @property
    def access_ends_at(self):
        return self.effective_access_state.access_ends_at

    @property
    def requires_billing_attention(self) -> bool:
        return self.effective_access_state.billing_attention_required

    @property
    def billing_attention_reason(self) -> str:
        return self.effective_access_state.reason

    @property
    def effective_access_state(self) -> SubscriptionAccessState:
        return self.effective_access_state_at(timezone.now())

    def effective_access_state_at(self, at_time) -> SubscriptionAccessState:
        at_time = self._normalize_evaluation_time(at_time)
        offering = billing_offering(self.plan.slug)
        historical_only = bool(offering and offering.historical_only)

        if (
            self.business.vertical == Business.Vertical.LOGISTICS
            and self.logistics_approval_review_required
        ):
            return self._access_state(
                self.AccessCode.LOGISTICS_APPROVAL_REVIEW_REQUIRED,
                has_access=False,
                billing_attention_required=True,
                should_contact_support=True,
            )

        if not self._offering_is_compatible():
            return self._access_state(
                self.AccessCode.INCOMPATIBLE_OFFERING,
                has_access=False,
                billing_attention_required=True,
                should_contact_support=True,
            )

        if not self.business.is_active:
            return self._access_state(
                self.AccessCode.BUSINESS_INACTIVE,
                has_access=False,
                billing_attention_required=True,
                should_contact_support=True,
            )

        # This changes effective access only. A compatible staged Logistics
        # offering can be tested locally without activating it or inventing payment.
        if (
            logistics_local_billing_bypass_enabled()
            and self.business.vertical == Business.Vertical.LOGISTICS
            and self.status == self.Status.PENDING_CHECKOUT
            and self.payment_provider == self.PaymentProvider.STRIPE
            and self.billing_currency in PUBLIC_PRICING_CURRENCIES
        ):
            return self._access_state(
                self.AccessCode.LOCAL_LOGISTICS_BILLING_BYPASS,
                has_access=True,
                billing_attention_required=False,
                can_resume_checkout=not historical_only,
            )

        free_test_access = (
            self.plan.allows_logistics_free_test
            and self.provisioning_source == self.ProvisioningSource.FREE_TEST
            and self.payment_provider == self.PaymentProvider.LOCAL
        )
        if not self.plan.is_active and not free_test_access:
            return self._access_state(
                self.AccessCode.PLAN_INACTIVE,
                has_access=False,
                billing_attention_required=True,
                should_contact_support=True,
            )

        if self.status == self.Status.PENDING_CHECKOUT:
            return self._access_state(
                self.AccessCode.PENDING_CHECKOUT,
                has_access=False,
                billing_attention_required=True,
                can_resume_checkout=not historical_only,
            )

        if self.status == self.Status.TRIALING:
            return self._trial_access_state(at_time)

        if self.status == self.Status.ACTIVE:
            return self._active_access_state(at_time)

        if self.status == self.Status.PAST_DUE:
            return self._past_due_access_state(at_time)

        if self.status == self.Status.CANCELLED:
            return self._access_state(
                self.AccessCode.SUBSCRIPTION_CANCELLED,
                has_access=False,
                billing_attention_required=True,
            )

        if self.status == self.Status.EXPIRED:
            return self._access_state(
                self.AccessCode.SUBSCRIPTION_EXPIRED,
                has_access=False,
                billing_attention_required=True,
            )

        return self._access_state(
            self.AccessCode.UNSUPPORTED_STATUS,
            has_access=False,
            billing_attention_required=True,
            should_contact_support=True,
        )

    @property
    def is_trialing(self) -> bool:
        return self.is_trialing_at(timezone.now())

    def is_trialing_at(self, at_time) -> bool:
        return self.status == self.Status.TRIALING and self.has_access_at(at_time)

    @property
    def is_pending_checkout(self) -> bool:
        return self.status == self.Status.PENDING_CHECKOUT

    def can_use_module(self, module_name: str) -> bool:
        return self.can_modify_module(module_name)

    def can_use_module_at(self, module_name: str, at_time) -> bool:
        return self.can_modify_module_at(module_name, at_time)

    def can_view_module(self, module_name: str) -> bool:
        return self._allows_module(module_name) and self.can_view_workspace

    def can_view_module_at(self, module_name: str, at_time) -> bool:
        return self._allows_module(module_name) and self.can_view_workspace_at(at_time)

    def can_modify_module(self, module_name: str) -> bool:
        return self._allows_module(module_name) and self.can_modify_workspace

    def can_modify_module_at(self, module_name: str, at_time) -> bool:
        return self._allows_module(module_name) and self.can_modify_workspace_at(at_time)

    def _allows_module(self, module_name: str) -> bool:
        return self.business.has_capability(module_name) and self.plan.allows_module(
            plan_module_name(module_name)
        )

    @property
    def is_provider_backed(self) -> bool:
        return self.payment_provider == self.PaymentProvider.STRIPE

    @property
    def is_beta_plan(self) -> bool:
        return self.plan.slug == "beta"

    @property
    def is_public_paid_plan(self) -> bool:
        return (
            self.plan.family == ClarivoPlan.Family.SERVICE
            and self.plan.slug in PUBLIC_PAID_PLAN_SLUGS
        )

    @property
    def is_stripe_billable(self) -> bool:
        return is_stripe_billable_plan(self.plan) and self._offering_is_compatible()

    def _offering_is_compatible(self) -> bool:
        if not plan_matches_business(self.business, self.plan):
            return False
        if self.plan.family == ClarivoPlan.Family.LOGISTICS:
            offering = billing_offering(self.plan.slug)
            return (
                offering is not None
                and offering.family == self.plan.family
                and self.plan.has_complete_logistics_capacity
                and offering_allows_interval(self.plan.slug, self.billing_interval)
                and self.status != self.Status.TRIALING
                and self.trial_start is None
                and self.trial_end is None
            )
        return True

    def clean(self):
        super().clean()
        if self.business_id and self.plan_id and not self._offering_is_compatible():
            raise ValidationError(
                "Subscription offering is incompatible with this workspace or billing interval."
            )

    def save(self, *args, **kwargs):
        # Validate only the new offering boundary; do not change SERVICE field validation.
        self.clean()
        if not self._state.adding and not kwargs.get("force_insert"):
            # Billing/admin saves must never overwrite metering with a stale
            # subscription instance. The locked quota boundary writes this field.
            fields = kwargs.get("update_fields")
            if fields is None:
                kwargs["update_fields"] = {
                    field.name
                    for field in self._meta.concrete_fields
                    if not field.primary_key and field.name != "logistics_monthly_usage"
                }
            elif "logistics_monthly_usage" in fields:
                raise ValidationError("Monthly usage is maintained by the quota service.")
        return super().save(*args, **kwargs)

    def _has_recoverable_stripe_identity(self) -> bool:
        return (
            self.is_provider_backed
            and self.is_stripe_billable
            and not self.is_beta_plan
            and offering_allows_interval(self.plan.slug, self.billing_interval)
            and self.billing_currency in PUBLIC_PRICING_CURRENCIES
            and self.provider_customer_id.startswith("cus_")
            and self.provider_subscription_id.startswith("sub_")
            and self.provider_price_id.startswith("price_")
        )

    def _trial_access_state(self, at_time) -> SubscriptionAccessState:
        end_at = self._scheduled_access_end_at() if self.cancel_at_period_end else self.trial_end
        if end_at is None:
            return self._access_state(
                self.AccessCode.TRIAL_MISSING_END,
                has_access=False,
                billing_attention_required=True,
                should_contact_support=True,
            )

        if at_time < end_at:
            code = (
                self.AccessCode.CANCELS_AT_PERIOD_END
                if self.cancel_at_period_end
                else self.AccessCode.TRIAL_ACTIVE
            )
            return self._access_state(
                code,
                has_access=True,
                billing_attention_required=False,
                access_ends_at=end_at,
            )

        return self._access_state(
            self.AccessCode.TRIAL_EXPIRED,
            has_access=False,
            billing_attention_required=True,
            access_ends_at=end_at,
        )

    def _active_access_state(self, at_time) -> SubscriptionAccessState:
        if self.cancel_at_period_end:
            end_at = self._scheduled_access_end_at()
            if end_at is None:
                return self._access_state(
                    self.AccessCode.PROVIDER_PERIOD_MISSING,
                    has_access=False,
                    billing_attention_required=True,
                    should_contact_support=True,
                )
            if at_time < end_at:
                return self._access_state(
                    self.AccessCode.CANCELS_AT_PERIOD_END,
                    has_access=True,
                    billing_attention_required=False,
                    access_ends_at=end_at,
                )
            return self._access_state(
                self.AccessCode.SUBSCRIPTION_CANCELLED,
                has_access=False,
                billing_attention_required=True,
                access_ends_at=end_at,
            )

        if self.is_provider_backed:
            if self.current_period_end is None:
                return self._access_state(
                    self.AccessCode.PROVIDER_PERIOD_MISSING,
                    has_access=False,
                    billing_attention_required=True,
                    should_contact_support=True,
                )
            if at_time < self.current_period_end:
                return self._access_state(
                    self.AccessCode.SUBSCRIPTION_ACTIVE,
                    has_access=True,
                    billing_attention_required=False,
                    access_ends_at=self.current_period_end,
                )
            return self._access_state(
                self.AccessCode.PROVIDER_STATE_STALE,
                has_access=False,
                billing_attention_required=True,
                access_ends_at=self.current_period_end,
                should_contact_support=True,
            )

        return self._access_state(
            self.AccessCode.SUBSCRIPTION_ACTIVE,
            has_access=True,
            billing_attention_required=False,
            access_ends_at=self.current_period_end,
        )

    def _past_due_access_state(self, at_time) -> SubscriptionAccessState:
        if not self.is_provider_backed:
            return self._access_state(
                self.AccessCode.BILLING_PAST_DUE,
                has_access=False,
                billing_attention_required=True,
            )

        if not self._has_recoverable_stripe_identity():
            return self._access_state(
                self.AccessCode.PAST_DUE_PROVIDER_IDENTITY_INVALID,
                has_access=False,
                billing_attention_required=True,
                should_contact_support=True,
            )

        if (
            self.past_due_since is None
            or self.grace_period_ends_at is None
            or self.grace_period_ends_at < self.past_due_since
        ):
            return self._access_state(
                self.AccessCode.PAST_DUE_MISSING_GRACE_STATE,
                has_access=False,
                billing_attention_required=True,
                should_contact_support=True,
                payment_recovery_available=self.is_public_paid_plan,
            )

        if at_time < self.grace_period_ends_at:
            return self._access_state(
                self.AccessCode.PAST_DUE_GRACE,
                has_access=True,
                billing_attention_required=True,
                access_ends_at=self.grace_period_ends_at,
                payment_recovery_available=self.is_public_paid_plan,
            )

        return self._access_state(
            self.AccessCode.PAST_DUE_GRACE_EXPIRED,
            has_access=False,
            access_mode=SubscriptionAccessMode.RESTRICTED,
            billing_attention_required=True,
            access_ends_at=self.grace_period_ends_at,
            payment_recovery_available=self.is_public_paid_plan,
        )

    def _scheduled_access_end_at(self):
        if self.status == self.Status.TRIALING:
            if self.trial_end and (
                self.current_period_end is None or self.trial_end <= self.current_period_end
            ):
                return self.trial_end
            return self.current_period_end or self.trial_end
        return self.current_period_end

    @staticmethod
    def _normalize_evaluation_time(at_time):
        if at_time is None:
            at_time = timezone.now()
        if timezone.is_naive(at_time):
            return timezone.make_aware(at_time, timezone.get_current_timezone())
        return at_time

    def _access_state(
        self,
        code: str,
        *,
        has_access: bool,
        billing_attention_required: bool,
        access_ends_at=None,
        should_contact_support: bool = False,
        can_resume_checkout: bool = False,
        payment_recovery_available: bool = False,
        access_mode: SubscriptionAccessMode | None = None,
    ) -> SubscriptionAccessState:
        mode = access_mode or (
            SubscriptionAccessMode.FULL if has_access else SubscriptionAccessMode.NONE
        )
        return SubscriptionAccessState(
            code=code,
            mode=mode,
            has_access=mode == SubscriptionAccessMode.FULL,
            billing_attention_required=billing_attention_required,
            access_ends_at=access_ends_at,
            reason=code,
            can_resume_checkout=can_resume_checkout,
            should_contact_support=should_contact_support,
            payment_recovery_available=payment_recovery_available,
        )


class BillingProviderWebhookEvent(TimeStampedModel):
    class Provider(models.TextChoices):
        STRIPE = "stripe", "Stripe"

    class Status(models.TextChoices):
        RECEIVED = "received", "Received"
        PROCESSING = "processing", "Processing"
        PROCESSED = "processed", "Processed"
        FAILED = "failed", "Failed"
        IGNORED = "ignored", "Ignored"

    provider = models.CharField(
        max_length=30,
        choices=Provider.choices,
        default=Provider.STRIPE,
    )
    event_id = models.CharField(max_length=255, unique=True)
    event_type = models.CharField(max_length=120)
    object_id = models.CharField(max_length=255, blank=True, default="")
    api_version = models.CharField(max_length=64, blank=True, default="")
    livemode = models.BooleanField(default=False)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.RECEIVED,
    )
    attempt_count = models.PositiveIntegerField(default=0)
    received_at = models.DateTimeField(default=timezone.now)
    processed_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True, default="")
    payload_summary = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-received_at", "-pk"]

    def __str__(self) -> str:
        return f"{self.provider}:{self.event_id} ({self.status})"


class SubscriptionNotification(TimeStampedModel):
    class NotificationType(models.TextChoices):
        LOGISTICS_CAPACITY_WARNING = "logistics_capacity_warning", "Logistics Capacity Warning"
        TRIAL_STARTED = "trial_started", "Trial Started"
        SUBSCRIPTION_ACTIVATED = "subscription_activated", "Subscription Activated"
        PAYMENT_GRACE_STARTED = "payment_grace_started", "Payment Grace Started"
        PAYMENT_RECOVERED = "payment_recovered", "Payment Recovered"
        CANCELLATION_SCHEDULED = "cancellation_scheduled", "Cancellation Scheduled"
        SUBSCRIPTION_CANCELLED = "subscription_cancelled", "Subscription Cancelled"
        TRIAL_ENDING_3_DAYS = "trial_ending_3_days", "Trial Ending in 3 Days"
        TRIAL_ENDING_1_DAY = "trial_ending_1_day", "Trial Ending in 1 Day"
        PAYMENT_GRACE_ENDING_1_DAY = (
            "payment_grace_ending_1_day",
            "Payment Grace Ending in 1 Day",
        )
        RESTRICTED_MODE_STARTED = "restricted_mode_started", "Restricted Mode Started"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        PROCESSING = "processing", "Processing"
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"
        CANCELLED = "cancelled", "Cancelled"

    business = models.ForeignKey(
        Business,
        on_delete=models.CASCADE,
        related_name="subscription_notifications",
    )
    subscription = models.ForeignKey(
        BusinessSubscription,
        on_delete=models.CASCADE,
        related_name="notifications",
    )
    recipient_email = models.EmailField(blank=True)
    recipient_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="subscription_notifications",
    )
    notification_type = models.CharField(
        max_length=40,
        choices=NotificationType.choices,
    )
    deduplication_key = models.CharField(max_length=255, unique=True)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
    )
    available_at = models.DateTimeField(default=timezone.now, db_index=True)
    attempt_count = models.PositiveIntegerField(default=0)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True, default="")
    source_provider_event_id = models.CharField(max_length=255, blank=True, default="")
    context_summary = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["available_at", "pk"]
        indexes = [
            models.Index(fields=["status", "available_at"]),
            models.Index(fields=["business", "notification_type", "status"]),
            models.Index(fields=["subscription", "notification_type"]),
            models.Index(fields=["business", "status", "sent_at"], name="business_email_usage_idx"),
        ]

    def __str__(self) -> str:
        recipient = self.recipient_email or "missing recipient"
        return f"{self.get_notification_type_display()} to {recipient} ({self.status})"


class BusinessUser(TimeStampedModel):
    objects = ServiceCapacityQuerySet.as_manager()

    @capacity_guard
    def save(self, *args, **kwargs):
        return super().save(*args, **kwargs)

    class Role(models.TextChoices):
        OWNER = "owner", "Owner"
        ADMIN = "admin", "Admin"
        STAFF = "staff", "Staff"
        ACCOUNTANT = "accountant", "Accountant"
        VIEWER = "viewer", "Viewer"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="business_memberships",
    )
    business = models.ForeignKey(
        Business,
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    # Motionmate MVP keeps exactly one role per user inside a workspace.
    # Use Admin when someone needs both operational and billing permissions.
    role = models.CharField(
        max_length=20,
        choices=Role.choices,
        default=Role.STAFF,
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["business__name", "user__email"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "business"],
                name="businesses_membership_unique_user_business",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user} @ {self.business} ({self.get_role_display()})"


class UserOnboardingState(TimeStampedModel):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="onboarding_states",
    )
    business = models.ForeignKey(
        Business,
        on_delete=models.CASCADE,
        related_name="onboarding_states",
    )
    selected_journey = models.CharField(max_length=80, null=True, blank=True)
    completed_welcome = models.BooleanField(default=False)
    dismissed_at = models.DateTimeField(null=True, blank=True)
    skipped_steps = models.JSONField(default=list, blank=True)
    last_step_key = models.CharField(max_length=100, null=True, blank=True)

    class Meta:
        ordering = ["business__name", "user__email"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "business"],
                name="businesses_onboarding_unique_user_business",
            ),
        ]
        indexes = [
            models.Index(fields=["business", "user"]),
            models.Index(fields=["business", "selected_journey"]),
        ]

    def __str__(self) -> str:
        return f"{self.user} onboarding @ {self.business}"


class BusinessInvitation(TimeStampedModel):
    objects = ServiceCapacityQuerySet.as_manager()

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        ACCEPTED = "accepted", "Accepted"
        EXPIRED = "expired", "Expired"
        CANCELLED = "cancelled", "Cancelled"

    business = models.ForeignKey(
        Business,
        on_delete=models.CASCADE,
        related_name="invitations",
    )
    email = models.EmailField()
    location = models.ForeignKey(
        "logistics.LogisticsLocation",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="team_invitations",
    )
    role = models.CharField(
        max_length=20,
        choices=BusinessUser.Role.choices,
        default=BusinessUser.Role.STAFF,
    )
    token = models.CharField(max_length=64, unique=True, db_index=True)
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="sent_business_invitations",
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
    )
    expires_at = models.DateTimeField(default=default_business_invitation_expiry)
    accepted_at = models.DateTimeField(null=True, blank=True)
    accepted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="accepted_business_invitations",
    )

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.email} -> {self.business} ({self.get_status_display()})"

    def clean(self):
        super().clean()
        if self.location_id:
            from apps.logistics.models import LogisticsLocation

            if not LogisticsLocation.objects.filter(
                pk=self.location_id,
                business_id=self.business_id,
                business__vertical=Business.Vertical.LOGISTICS,
            ).exists():
                raise ValidationError(
                    {"location": "Select a Logistics location in this workspace."}
                )

    @capacity_guard
    def save(self, *args, **kwargs):
        self.email = (self.email or "").strip().lower()
        if not self.token:
            self.token = secrets.token_urlsafe(32)
        super().save(*args, **kwargs)

    @property
    def is_expired(self) -> bool:
        return self.status == self.Status.PENDING and self.expires_at <= timezone.now()
