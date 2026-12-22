from decimal import Decimal

from django import forms
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction

from .localization import (
    normalize_postal_code_for_country,
    uses_caribbean_address_format,
    uses_netherlands_address_format,
)
from .models import (
    Business,
    BusinessBookingSettings,
    BusinessSubscription,
    BusinessUser,
    ClarivoPlan,
    WeeklyAvailability,
)
from .utils import can_assign_business_role, get_assignable_business_roles

BOOKABLE_AVAILABILITY_ROLES = (
    BusinessUser.Role.OWNER,
    BusinessUser.Role.ADMIN,
    BusinessUser.Role.STAFF,
)
PLAN_ALLOWED_INVITATION_ROLES = {
    "starter": (
        BusinessUser.Role.OWNER,
        BusinessUser.Role.ADMIN,
        BusinessUser.Role.STAFF,
    ),
    "pro": (
        BusinessUser.Role.OWNER,
        BusinessUser.Role.ADMIN,
        BusinessUser.Role.STAFF,
        BusinessUser.Role.ACCOUNTANT,
    ),
    "beta": (
        BusinessUser.Role.OWNER,
        BusinessUser.Role.ADMIN,
        BusinessUser.Role.STAFF,
        BusinessUser.Role.ACCOUNTANT,
    ),
    "business": (
        BusinessUser.Role.OWNER,
        BusinessUser.Role.ADMIN,
        BusinessUser.Role.STAFF,
        BusinessUser.Role.ACCOUNTANT,
        BusinessUser.Role.VIEWER,
    ),
}


def _is_staff_availability_member(membership: BusinessUser | None) -> bool:
    return membership is not None and membership.role == BusinessUser.Role.STAFF


def _bookable_staff_queryset(
    business: Business | None,
    *,
    user=None,
    membership: BusinessUser | None = None,
):
    if business is None:
        return get_user_model().objects.none()

    queryset = (
        get_user_model()
        .objects.filter(
            business_memberships__business=business,
            business_memberships__is_active=True,
            business_memberships__business__is_active=True,
            business_memberships__role__in=BOOKABLE_AVAILABILITY_ROLES,
            is_active=True,
        )
        .distinct()
        .order_by("first_name", "last_name", "email")
    )
    if _is_staff_availability_member(membership) and user is not None:
        return queryset.filter(pk=user.pk)
    return queryset


def _staff_label(user) -> str:
    get_full_name = getattr(user, "get_full_name", None)
    full_name = (get_full_name() if callable(get_full_name) else "") or getattr(
        user,
        "full_name",
        "",
    )
    return full_name.strip() or user.email


def _plan_allowed_invitation_roles(business: Business | None) -> set[str]:
    if business is None:
        return set(role for role, _label in BusinessUser.Role.choices)

    try:
        plan = business.subscription.plan
    except BusinessSubscription.DoesNotExist:
        return set(role for role, _label in BusinessUser.Role.choices)

    return set(
        PLAN_ALLOWED_INVITATION_ROLES.get(
            plan.slug,
            tuple(role for role, _label in BusinessUser.Role.choices),
        )
    )


class LogisticsTransportNameForm(forms.Form):
    carrier_name = forms.CharField(
        required=False,
        max_length=160,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g. Caribbean Cargo"}),
    )
    vessel_name = forms.CharField(
        required=False,
        max_length=160,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "e.g. MV Island Express"}),
    )

    def __init__(self, *args, business, **kwargs):
        super().__init__(*args, **kwargs)
        self.business = business

    def clean(self):
        cleaned = super().clean()
        if not self.errors and not any(cleaned.values()):
            raise ValidationError("Enter a carrier name, a vessel name, or both.")
        for kind in ("carrier", "vessel"):
            name = cleaned.get(f"{kind}_name", "")
            if not name:
                continue
            if len(name.splitlines()) != 1:
                self.add_error(f"{kind}_name", "Enter one name at a time.")
                continue
            names = getattr(self.business, f"logistics_{kind}_names").splitlines()
            if name.casefold() in {saved.casefold() for saved in names}:
                self.add_error(f"{kind}_name", "This name is already saved for this business.")
            elif len(names) >= 100:
                self.add_error(f"{kind}_name", f"You can save up to 100 {kind} names.")
        return cleaned

    def save(self):
        # The caller locks the Business while validating and saving so simultaneous
        # additions cannot replace each other's names.
        changed = []
        for kind in ("carrier", "vessel"):
            name = self.cleaned_data.get(f"{kind}_name")
            if name:
                key = f"logistics_{kind}_names"
                names = getattr(self.business, key).splitlines()
                setattr(self.business, key, "\n".join([*names, name]))
                changed.append(key)
        self.business.save(update_fields=[*changed, "updated_at"])


class LogisticsTransportNameActionForm(forms.Form):
    action = forms.ChoiceField(choices=[(value, value) for value in ("remove", "default", "clear_default")])
    kind = forms.ChoiceField(choices=[("carrier", "Carrier"), ("vessel", "Vessel")])
    name = forms.CharField(max_length=160)

    def __init__(self, *args, business, **kwargs):
        super().__init__(*args, **kwargs)
        self.business = business

    def clean(self):
        cleaned = super().clean()
        kind, name = cleaned.get("kind"), cleaned.get("name")
        if kind and name and name not in getattr(self.business, f"logistics_{kind}_names").splitlines():
            raise ValidationError("This name is no longer saved for this business. Refresh and try again.")
        if (
            cleaned.get("action") == "clear_default"
            and kind and name
            and name != getattr(self.business, f"logistics_default_{kind}")
        ):
            raise ValidationError("The default has changed. Refresh and try again.")
        return cleaned

    def save(self):
        kind, name, action = (self.cleaned_data[key] for key in ("kind", "name", "action"))
        names_key, default_key = f"logistics_{kind}_names", f"logistics_default_{kind}"
        changed = []
        if action == "remove":
            names = getattr(self.business, names_key).splitlines()
            setattr(self.business, names_key, "\n".join(saved for saved in names if saved != name))
            changed.append(names_key)
        if action == "default":
            setattr(self.business, default_key, name)
            changed.append(default_key)
        elif action == "clear_default" or getattr(self.business, default_key) == name:
            setattr(self.business, default_key, "")
            changed.append(default_key)
        self.business.save(update_fields=[*changed, "updated_at"])


class BusinessSettingsForm(forms.ModelForm):
    invoice_logo = forms.FileField(
        required=False,
        label="Company logo",
        help_text="PNG or JPG, up to 2 MB. Used on newly generated invoice PDFs, including older invoices.",
        widget=forms.FileInput(attrs={"class": "form-control", "accept": "image/png,image/jpeg"}),
    )
    remove_invoice_logo = forms.BooleanField(
        required=False,
        label="Remove saved logo",
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )

    def clean_invoice_logo(self):
        from .invoice_logos import normalize_invoice_logo

        upload = self.cleaned_data.get("invoice_logo")
        return normalize_invoice_logo(upload) if upload is not None else None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.vertical != Business.Vertical.SERVICE:
            self.fields.pop("invoice_footer")
        if self.instance.vertical == Business.Vertical.LOGISTICS:
            from apps.logistics.location_forms import geographic_country_field

            self.fields["country"] = geographic_country_field(value=self.instance.country)
            self.fields["country"].widget.attrs["class"] = "form-select"
            self.fields["cancellation_service_charge"].required = False
        else:
            self.fields.pop("cancellation_service_charge")
        for kind in ("vessel", "carrier"):
            names = f"logistics_{kind}_names"
            default = f"logistics_default_{kind}"
            if self.instance.vertical != Business.Vertical.LOGISTICS:
                self.fields.pop(names)
                self.fields.pop(default)
                continue
            self.fields[names].widget = forms.Textarea(attrs={"rows": 4, "class": "form-control"})
            self.fields[names].help_text = "Optional. One name per line, up to 160 characters each."
            self.fields[default].widget.attrs["class"] = "form-control"
            self.fields[default].help_text = (
                "Optional. Must match a configured name. Used only for new records."
            )
        self._apply_address_style()

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("invoice_logo") and cleaned.get("remove_invoice_logo"):
            self.add_error("invoice_logo", "Choose either a replacement logo or removal, not both.")
        if self.instance.vertical != Business.Vertical.LOGISTICS:
            return cleaned
        for kind in ("vessel", "carrier"):
            names_key = f"logistics_{kind}_names"
            default_key = f"logistics_default_{kind}"
            # Older/partial settings forms must not erase saved options.
            for key in (names_key, default_key):
                if self.add_prefix(key) not in self.data:
                    cleaned[key] = getattr(self.instance, key)
            names = list(
                dict.fromkeys(
                    line.strip() for line in cleaned.get(names_key, "").splitlines() if line.strip()
                )
            )
            if len(names) > 100 or any(len(name) > 160 for name in names):
                self.add_error(names_key, "Use up to 100 names, each at most 160 characters.")
            cleaned[names_key] = "\n".join(names)
            if cleaned.get(default_key) and cleaned[default_key] not in names:
                self.add_error(default_key, "Choose a name from the configured list.")
        return cleaned

    def _address_country(self) -> str:
        if self.is_bound:
            return (self.data.get(self.add_prefix("country")) or "").strip()
        return (getattr(self.instance, "country", "") or "").strip()

    def _apply_address_style(self) -> None:
        country = self._address_country()

        if uses_netherlands_address_format(country):
            self.fields["address_line_1"].label = "Street and house number"
            self.fields["address_line_1"].widget.attrs.update(
                {"placeholder": "Herengracht 101"}
            )
            self.fields["address_line_2"].label = "Apartment, suite, or unit"
            self.fields["city"].label = "City"
            self.fields["city"].widget.attrs.update({"placeholder": "Amsterdam"})
            self.fields["region"].label = "Province (optional)"
            self.fields["region"].widget.attrs.update({"placeholder": "North Holland"})
            self.fields["region"].help_text = (
                "Dutch postal addresses usually use postcode and city; province is optional."
            )
            self.fields["postal_code"].label = "Postcode"
            self.fields["postal_code"].widget.attrs.update({"placeholder": "1015 BJ"})
            self.fields["postal_code"].help_text = "Dutch format: 1234 AB."
        elif uses_caribbean_address_format(country):
            self.fields["address_line_1"].label = "Street address"
            self.fields["address_line_1"].widget.attrs.update(
                {"placeholder": "Front Street 12"}
            )
            self.fields["address_line_2"].label = "Apartment, suite, or landmark"
            self.fields["address_line_2"].widget.attrs.update(
                {"placeholder": "Suite, floor, or landmark"}
            )
            self.fields["city"].label = "Town / locality"
            self.fields["city"].widget.attrs.update({"placeholder": "Philipsburg"})
            self.fields["region"].label = "District / parish / island"
            self.fields["region"].widget.attrs.update({"placeholder": "District or island"})
            self.fields["postal_code"].label = "Postal code (optional)"
            self.fields["postal_code"].widget.attrs.update(
                {"placeholder": "Leave blank if unused"}
            )
            self.fields["postal_code"].help_text = (
                "Many Caribbean territories do not use postal codes; leave blank if not applicable."
            )

    def clean_postal_code(self):
        return normalize_postal_code_for_country(
            self.cleaned_data.get("postal_code"),
            self.cleaned_data.get("country") or self._address_country(),
        )

    def clean_cancellation_service_charge(self):
        if self.add_prefix("cancellation_service_charge") not in self.data:
            return self.instance.cancellation_service_charge
        return self.cleaned_data.get("cancellation_service_charge") or Decimal("0.00")

    class Meta:
        model = Business
        fields = [
            "name",
            "business_type",
            "email",
            "phone",
            "country",
            "currency",
            "timezone",
            "default_locale",
            "tax_label",
            "tax_rate",
            "cancellation_service_charge",
            "logistics_vessel_names",
            "logistics_carrier_names",
            "logistics_default_vessel",
            "logistics_default_carrier",
            "invoice_prefix",
            "invoice_start_number",
            "invoice_footer",
            "address_line_1",
            "address_line_2",
            "city",
            "region",
            "postal_code",
            "address",
        ]
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control", "placeholder": "Acme Freight"}),
            "business_type": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "Electrician, Cleaning Service, Consultant...",
                }
            ),
            "email": forms.EmailInput(
                attrs={"class": "form-control", "placeholder": "hello@example.com"}
            ),
            "phone": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "+1 721 555 0100"}
            ),
            "country": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "Sint Maarten"}
            ),
            "currency": forms.Select(attrs={"class": "form-select"}),
            "timezone": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "Europe/Amsterdam"}
            ),
            "default_locale": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "nl-NL or en-SX"}
            ),
            "tax_label": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "VAT, BTW, GST, Tax"}
            ),
            "tax_rate": forms.NumberInput(
                attrs={"class": "form-control", "min": 0, "max": 100, "step": "1.00"}
            ),
            "cancellation_service_charge": forms.NumberInput(
                attrs={"class": "form-control", "min": 0, "step": "0.01"}
            ),
            "invoice_prefix": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "INV"}
            ),
            "invoice_start_number": forms.NumberInput(attrs={"class": "form-control", "min": 1}),
            "invoice_footer": forms.Textarea(attrs={"class": "form-control", "rows": 4}),
            "address_line_1": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "Street and building number"}
            ),
            "address_line_2": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "Suite, floor, or additional details",
                }
            ),
            "city": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "Amsterdam or Philipsburg"}
            ),
            "region": forms.TextInput(
                attrs={
                    "class": "form-control",
                    "placeholder": "North Holland, district, province, or state",
                }
            ),
            "postal_code": forms.TextInput(
                attrs={"class": "form-control", "placeholder": "Optional postal or ZIP code"}
            ),
            "address": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 3,
                    "placeholder": "Optional address notes, landmarks, or mailing details",
                }
            ),
        }
        labels = {
            "business_type": "Business type / industry",
            "default_locale": "Default locale",
            "tax_label": "Tax label",
            "cancellation_service_charge": "Cancellation service charge per parcel",
            "address_line_1": "Address line 1",
            "address_line_2": "Address line 2",
            "city": "City / locality",
            "region": "Region / district / province / state",
            "postal_code": "Postal code",
            "address": "Address notes",
        }
        help_texts = {
            "country": "Country or territory where this business primarily operates.",
            "invoice_footer": (
                "Company information for customer invoices, up to 2,000 characters. "
                "Applies to drafts before they are issued or emailed."
            ),
            "timezone": "Use an IANA timezone like Europe/Amsterdam or America/Lower_Princes.",
            "default_locale": "Optional locale for future formatting, such as nl-NL, en-SX, or en-US.",
            "tax_label": "Examples: VAT, BTW, GST, Sales tax, or Tax.",
            "postal_code": "Optional. Useful in countries like the Netherlands. Businesses in Sint Maarten can leave this blank.",
            "address": "Optional extra directions, mailing notes, or legacy freeform address details.",
        }


class BusinessSubscriptionPlanForm(forms.Form):
    plan = forms.ModelChoiceField(
        queryset=ClarivoPlan.objects.none(),
        empty_label=None,
        widget=forms.HiddenInput(),
    )

    def __init__(self, *args, plans=None, **kwargs):
        super().__init__(*args, **kwargs)
        queryset = plans if plans is not None else ClarivoPlan.motionmate_plans()
        self.fields["plan"].queryset = queryset


class BusinessBookingSettingsForm(forms.ModelForm):
    class Meta:
        model = BusinessBookingSettings
        fields = [
            "booking_enabled",
            "default_duration_minutes",
            "minimum_notice_hours",
            "maximum_days_ahead",
            "buffer_minutes",
            "confirmation_mode",
            "public_booking_instructions",
            "cancellation_policy_text",
            "reschedule_policy_text",
        ]
        widgets = {
            "booking_enabled": forms.CheckboxInput(attrs={"class": "form-check-input"}),
            "default_duration_minutes": forms.NumberInput(
                attrs={"class": "form-control", "min": 1, "step": 1}
            ),
            "minimum_notice_hours": forms.NumberInput(
                attrs={"class": "form-control", "min": 0, "step": 1}
            ),
            "maximum_days_ahead": forms.NumberInput(
                attrs={"class": "form-control", "min": 1, "step": 1}
            ),
            "buffer_minutes": forms.NumberInput(
                attrs={"class": "form-control", "min": 0, "step": 1}
            ),
            "confirmation_mode": forms.Select(attrs={"class": "form-select"}),
            "public_booking_instructions": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 4,
                    "placeholder": "Optional instructions shown before customers submit an online booking.",
                }
            ),
            "cancellation_policy_text": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 3,
                    "placeholder": "Optional cancellation policy text for online bookings.",
                }
            ),
            "reschedule_policy_text": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 3,
                    "placeholder": "Optional reschedule policy text for online bookings.",
                }
            ),
        }
        labels = {
            "booking_enabled": "Enable online booking",
            "default_duration_minutes": "Default duration",
            "minimum_notice_hours": "Minimum notice",
            "maximum_days_ahead": "Maximum days ahead",
            "buffer_minutes": "Buffer time",
            "confirmation_mode": "Confirmation mode",
        }
        help_texts = {
            "booking_enabled": "Controls whether public visitors can submit online bookings for this workspace.",
            "default_duration_minutes": "Used as the default appointment request length.",
            "minimum_notice_hours": "How much advance notice public visitors must give before requesting a time.",
            "maximum_days_ahead": "How far into the future public visitors may request a time.",
            "buffer_minutes": "Optional spacing to reserve around requested appointment times.",
            "confirmation_mode": "Request-first/manual confirmation is the only supported behavior right now.",
        }

    def __init__(self, *args, business: Business | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        self.business = business
        if business is not None:
            self.instance.business = business

    def clean(self):
        cleaned_data = super().clean()

        if self.business is None:
            raise ValidationError("A current business is required to manage booking settings.")

        return cleaned_data

    def save(self, commit=True):
        instance = super().save(commit=False)
        instance.business = self.business
        if commit:
            instance.save()
            self.save_m2m()
        return instance


class WeeklyAvailabilityForm(forms.ModelForm):
    class Meta:
        model = WeeklyAvailability
        fields = [
            "staff_member",
            "day_of_week",
            "start_time",
            "end_time",
            "is_active",
        ]
        widgets = {
            "staff_member": forms.Select(attrs={"class": "form-select"}),
            "day_of_week": forms.Select(attrs={"class": "form-select"}),
            "start_time": forms.TimeInput(
                attrs={"class": "form-control", "type": "time"},
                format="%H:%M",
            ),
            "end_time": forms.TimeInput(
                attrs={"class": "form-control", "type": "time"},
                format="%H:%M",
            ),
            "is_active": forms.CheckboxInput(attrs={"class": "form-check-input"}),
        }
        labels = {
            "staff_member": "Staff member",
            "day_of_week": "Day",
            "start_time": "Start time",
            "end_time": "End time",
            "is_active": "Active",
        }
        help_texts = {
            "staff_member": "Leave blank to create a business-wide booking window.",
            "is_active": "Inactive blocks are ignored by online booking availability.",
        }

    def __init__(
        self,
        *args,
        business: Business | None = None,
        user=None,
        membership: BusinessUser | None = None,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.business = business
        self.user = user
        self.membership = membership
        if business is not None:
            self.instance.business = business
        self.fields["staff_member"].required = False
        self.fields["staff_member"].queryset = self._staff_member_queryset()
        self.fields["staff_member"].label_from_instance = self._staff_label
        self.fields["start_time"].input_formats = ["%H:%M"]
        self.fields["end_time"].input_formats = ["%H:%M"]

        if self._is_staff_member():
            self.fields["staff_member"].initial = user.pk if user is not None else None
            self.fields["staff_member"].disabled = True
            self.fields["staff_member"].help_text = (
                "Staff availability is added to your own schedule."
            )

    def _is_staff_member(self) -> bool:
        return _is_staff_availability_member(self.membership)

    def _staff_member_queryset(self):
        return _bookable_staff_queryset(
            self.business,
            user=self.user,
            membership=self.membership,
        )

    @staticmethod
    def _staff_label(user) -> str:
        return _staff_label(user)

    def clean(self):
        cleaned_data = super().clean()

        if self.business is None:
            raise ValidationError("A current business is required to manage availability.")

        start_time = cleaned_data.get("start_time")
        end_time = cleaned_data.get("end_time")
        if start_time and end_time and end_time <= start_time:
            self.add_error("end_time", "End time must be after the start time.")

        if self._is_staff_member():
            cleaned_data["staff_member"] = self.user

        return cleaned_data

    def save(self, commit=True):
        instance = super().save(commit=False)
        instance.business = self.business
        instance.staff_member = self.cleaned_data.get("staff_member")
        if commit:
            instance.save()
            self.save_m2m()
        return instance


class WeeklyAvailabilityBulkForm(forms.Form):
    staff_member = forms.ModelChoiceField(
        queryset=get_user_model().objects.none(),
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
        label="Staff member",
        help_text="Leave blank to create business-wide booking windows.",
    )
    days = forms.TypedMultipleChoiceField(
        choices=WeeklyAvailability.DayOfWeek.choices,
        coerce=int,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "form-check-input"}),
        label="Days",
    )
    start_time = forms.TimeField(
        input_formats=["%H:%M"],
        widget=forms.TimeInput(attrs={"class": "form-control", "type": "time"}, format="%H:%M"),
        label="Start time",
    )
    end_time = forms.TimeField(
        input_formats=["%H:%M"],
        widget=forms.TimeInput(attrs={"class": "form-control", "type": "time"}, format="%H:%M"),
        label="End time",
    )
    is_active = forms.BooleanField(
        required=False,
        initial=True,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
        label="Active",
        help_text="Inactive blocks are ignored by online booking availability.",
    )

    def __init__(
        self,
        *args,
        business: Business | None = None,
        user=None,
        membership: BusinessUser | None = None,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.business = business
        self.user = user
        self.membership = membership
        self.fields["staff_member"].queryset = _bookable_staff_queryset(
            business,
            user=user,
            membership=membership,
        )
        self.fields["staff_member"].label_from_instance = _staff_label

        if self._is_staff_member():
            self.fields["staff_member"].initial = user.pk if user is not None else None
            self.fields["staff_member"].disabled = True
            self.fields["staff_member"].help_text = (
                "Staff availability is added to your own schedule."
            )

    def _is_staff_member(self) -> bool:
        return _is_staff_availability_member(self.membership)

    def clean(self):
        cleaned_data = super().clean()

        if self.business is None:
            raise ValidationError("A current business is required to manage availability.")

        start_time = cleaned_data.get("start_time")
        end_time = cleaned_data.get("end_time")
        if start_time and end_time and end_time <= start_time:
            self.add_error("end_time", "End time must be after the start time.")

        if self._is_staff_member():
            cleaned_data["staff_member"] = self.user

        return cleaned_data

    def save(self) -> list[WeeklyAvailability]:
        availability_blocks = []
        with transaction.atomic():
            for day_of_week in self.cleaned_data["days"]:
                availability = WeeklyAvailability(
                    business=self.business,
                    staff_member=self.cleaned_data.get("staff_member"),
                    day_of_week=day_of_week,
                    start_time=self.cleaned_data["start_time"],
                    end_time=self.cleaned_data["end_time"],
                    is_active=self.cleaned_data.get("is_active", False),
                )
                availability.save()
                availability_blocks.append(availability)
        return availability_blocks


class BusinessInvitationForm(forms.Form):
    email = forms.EmailField(
        widget=forms.EmailInput(
            attrs={"class": "form-control", "placeholder": "employee@example.com"}
        ),
    )
    role = forms.ChoiceField(
        widget=forms.Select(attrs={"class": "form-select"}),
    )

    def __init__(self, *args, business: Business, membership: BusinessUser, **kwargs):
        super().__init__(*args, **kwargs)
        self.business = business
        self.membership = membership
        if business.vertical == Business.Vertical.LOGISTICS:
            from apps.logistics.models import LogisticsLocation

            self.fields["location"] = forms.ModelChoiceField(
                queryset=LogisticsLocation.objects.filter(business=business, is_active=True),
                required=False,
                widget=forms.Select(attrs={"class": "form-select"}),
                help_text=(
                    "Optional location access. Operational writes require separate approval "
                    "in Logistics location access. For admins this sets work context only."
                ),
            )
        self.assignable_roles = set(get_assignable_business_roles(membership)) & (
            _plan_allowed_invitation_roles(business)
        )
        self.fields["role"].choices = [
            (role_value, role_label)
            for role_value, role_label in BusinessUser.Role.choices
            if role_value in self.assignable_roles
        ]
        self.fields["email"].help_text = (
            "Use the employee's company-specific email address. Motionmate MVP keeps "
            "one active workspace per login and does not include a workspace switcher."
        )
        self.fields["role"].help_text = (
            "Each teammate has one role in this workspace. Use Admin if someone "
            "needs both staff and accountant access."
        )

    def clean_email(self) -> str:
        return (self.cleaned_data.get("email") or "").strip().lower()

    def clean_role(self) -> str:
        role = (self.cleaned_data.get("role") or "").strip()
        if not can_assign_business_role(self.membership, role) or role not in self.assignable_roles:
            raise ValidationError("You do not have permission to invite that workspace role.")
        return role

    def clean(self):
        return super().clean()
