from __future__ import annotations

import csv
import io
from datetime import datetime, time, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Case, Count, IntegerField, Q, QuerySet, Value, When
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods
from loguru import logger

from apps.appointments.models import Appointment
from apps.appointments.operations import completed_operation, operation_fingerprint, operation_key
from apps.appointments.workspace import (
    PUBLIC_SOURCES,
    follow_up_requests,
)
from apps.billings.models import Invoice
from apps.billings.presentation import invoice_finance_totals, present_invoice
from apps.businesses.localization import (
    localized_price_input_example,
    uses_sint_maarten_districts,
)
from apps.businesses.models import (
    Business,
    BusinessBookingSettings,
    BusinessSubscription,
    BusinessUser,
    CurrencyConfiguration,
    SubscriptionAccessMode,
    WeeklyAvailability,
)
from apps.businesses.onboarding import (
    add_skipped_onboarding_step,
    get_onboarding_status,
    get_or_create_user_onboarding_state,
)
from apps.businesses.usage_limits import lock_capacity_scope
from apps.businesses.utils import (
    ALL_WORKSPACE_ROLES,
    APPOINTMENT_VIEW_ROLES,
    BILLING_MANAGE_ROLES,
    BILLING_VIEW_ROLES,
    CLIENT_MANAGE_ROLES,
    LEAD_MANAGE_ROLES,
    OWNER_ADMIN_ROLES,
    SERVICE_MANAGEMENT_ROLES,
    business_can_modify_workspace,
    business_has_restricted_subscription,
    business_limit_reached,
    business_module_required,
    business_required,
    business_role_required,
    can_use_module,
    can_view_module,
    get_business_limit_reached_message,
    get_business_module_unavailable_message,
    get_business_subscription,
    get_current_business,
    get_current_business_membership,
    get_public_booking_share_context,
    membership_has_any_role,
    redirect_for_unavailable_business_module,
)
from apps.logistics.dashboard import get_logistics_dashboard_context
from apps.logistics.financial_access import scope_invoices
from apps.logistics.models import LogisticsApplication
from apps.logistics.parcel_policy import PARCEL_MANAGE_ROLES
from apps.logistics.parcel_services import parcels_for_business
from apps.notifications.emails import (
    send_appointment_confirmation_email,
    send_internal_booking_notification_email,
    send_public_booking_request_received_email,
)
from helpers import build_public_url, upsert_client_from_lead

from .booking_protection import allow_booking_submission
from .client_capacity import lock_client_capacity_scope
from .forms import (
    BusinessServiceCSVImportForm,
    BusinessServiceForm,
    CurrencyBusinessServiceForm,
    LeadClientConversionForm,
    PrivateClientForm,
    PrivateLeadForm,
    PublicBookingForm,
    PublicLeadForm,
    QuickClientForm,
    ServiceCategoryForm,
)
from .importing.client_execution import execute_client_import, execution_result_from_job
from .importing.client_preview import persist_client_preview
from .importing.clients import (
    CLIENT_IMPORT_SCHEMA,
    CLIENT_SAMPLE_ROW,
    CLIENT_STANDARD_TEMPLATE_FIELDS,
    validate_client_import,
)
from .importing.constants import DEFAULT_CSV_LIMITS
from .importing.jobs import create_import_job, get_import_job_for_owner
from .importing.lead_execution import (
    execute_lead_import,
    lead_execution_result_from_job,
)
from .importing.lead_preview import persist_lead_preview
from .importing.leads import (
    LEAD_IMPORT_SCHEMA,
    LEAD_SAMPLE_ROW,
    LEAD_TEMPLATE_FIELDS,
    validate_lead_import,
)
from .importing.permissions import user_can_import, user_can_view_import_history
from .importing.preview import database_preview_store, preview_binding_for_job
from .importing.service_execution import (
    ServiceImportExecutionCode,
    execute_service_import,
    service_execution_result_from_job,
)
from .importing.service_preview import persist_service_preview
from .importing.services import (
    SERVICE_IMPORT_SCHEMA,
    SERVICE_IMPORT_VERSIONS,
    SERVICE_TEMPLATE_FIELDS,
    SERVICE_TEMPLATE_V2_FIELDS,
    service_import_currency_context,
    validate_service_import,
)
from .importing.types import ImportType
from .models import BusinessService, Client, ImportJob, Lead, ServiceCategory
from .services import (
    find_matching_client_for_lead,
    get_missing_client_required_field_labels_for_lead,
    sync_client_from_lead,
)

SERVICE_REQUEST_ACTIVE_STATUSES = (Lead.Status.NEW, Lead.Status.CONTACTED)
SERVICE_REQUEST_COMPLETED_STATUSES = (Lead.Status.INVOICED, Lead.Status.CLOSED)
PUBLIC_WORKFLOW_TEMPORARILY_UNAVAILABLE_MESSAGE = (
    "Online booking is temporarily unavailable. Please contact the business directly."
)


def _order_service_requests_for_followup(qs: QuerySet[Lead]) -> QuerySet[Lead]:
    return qs.annotate(
        _request_status_priority=Case(
            When(status=Lead.Status.NEW, then=Value(0)),
            When(status=Lead.Status.CONTACTED, then=Value(1)),
            When(status=Lead.Status.INVOICED, then=Value(2)),
            When(status=Lead.Status.CLOSED, then=Value(3)),
            default=Value(9),
            output_field=IntegerField(),
        ),
        _request_time_priority=Case(
            When(preferred_start_time__isnull=False, then=Value(0)),
            default=Value(1),
            output_field=IntegerField(),
        ),
    ).order_by(
        "_request_status_priority",
        "_request_time_priority",
        "preferred_start_time",
        "created_at",
        "pk",
    )


def _client_queryset_for_business(business: Business) -> QuerySet[Client]:
    return Client.objects.filter(business=business).select_related("assigned_to")


def _lead_queryset_for_business(business: Business) -> QuerySet[Lead]:
    return Lead.objects.filter(business=business).select_related("category", "requested_service")


def _query_string_with(request: HttpRequest, **updates: str | None) -> str:
    params = request.GET.copy()
    for key, value in updates.items():
        if value is None:
            params.pop(key, None)
        else:
            params[key] = value
    encoded = params.urlencode()
    return f"?{encoded}" if encoded else ""


def _service_category_queryset_for_business(business: Business) -> QuerySet[ServiceCategory]:
    return ServiceCategory.for_business(
        business,
        include_inactive=True,
    ).select_related("business")


def _business_service_queryset_for_business(business: Business) -> QuerySet[BusinessService]:
    return BusinessService.for_business(
        business,
        include_inactive=True,
    ).select_related("business", "category")


def _appointment_queryset_for_business(business: Business) -> QuerySet[Appointment]:
    return Appointment.objects.filter(business=business).select_related(
        "business",
        "client",
        "service",
        "source_lead",
        "staff_member",
    )


def _display_name_for_public_booking_client(lead: Lead, client: Client) -> str:
    if client.company_name:
        return client.company_name

    full_name = " ".join(part for part in [client.first_name, client.last_name] if part).strip()
    return full_name or lead.company_name or lead.email


def _display_name_for_public_staff(user) -> str:
    if user is None:
        return ""
    get_full_name = getattr(user, "get_full_name", None)
    full_name = (get_full_name() if callable(get_full_name) else "") or getattr(
        user,
        "full_name",
        "",
    )
    full_name = full_name.strip()
    return full_name or user.email


def _build_public_booking_location(lead: Lead, client: Client) -> str:
    if lead.formatted_address:
        return lead.formatted_address[:255]

    return client.formatted_address[:255]


def _build_public_booking_title(
    *,
    lead: Lead,
    client: Client,
    service: BusinessService,
) -> str:
    client_label = _display_name_for_public_booking_client(lead, client)
    return f"{service.name} - {client_label}"[:160]


def _build_public_booking_lead_notes(*, booking_intent: str, staff_member) -> str:
    notes = [
        (
            "Booking intent: book an appointment now."
            if booking_intent == PublicBookingForm.BOOK_NOW
            else "Booking intent: contact before booking."
        )
    ]
    staff_label = _display_name_for_public_staff(staff_member)
    if staff_label:
        notes.append(f"Preferred staff: {staff_label}.")
    return "\n".join(notes)


def _build_public_booking_appointment_notes(lead: Lead) -> str:
    notes = [f"Scheduled from public booking request #{lead.pk}."]
    if lead.message.strip():
        notes.append(f"Customer message: {lead.message.strip()}")
    if lead.notes.strip():
        notes.append(lead.notes.strip())
    return "\n\n".join(notes)


def _public_booking_unavailable_response(
    request: HttpRequest,
    *,
    business: Business,
    availability_message: str | None = None,
    status: int = 403,
) -> HttpResponse:
    return render(
        request,
        "crm/success_fail/public_booking_unavailable.html",
        {
            "public_business": business,
            "availability_message": availability_message
            or "Online Booking is not available for this business right now.",
        },
        status=status,
    )


def _public_booking_settings_for_business(
    business: Business,
) -> BusinessBookingSettings | None:
    try:
        return business.booking_settings
    except BusinessBookingSettings.DoesNotExist:
        return None


def _public_booking_is_available(
    business: Business,
    booking_settings: BusinessBookingSettings | None,
) -> bool:
    if not can_use_module(business, "public_booking"):
        return False
    if booking_settings is None or not booking_settings.booking_enabled:
        return False
    if not BusinessService.objects.filter(
        business=business,
        is_active=True,
        is_bookable_online=True,
    ).exists():
        return False
    return WeeklyAvailability.objects.filter(
        business=business,
        is_active=True,
    ).exists()


def _time_to_minutes(value: time) -> int:
    return (value.hour * 60) + value.minute


def _business_timezone(business: Business):
    try:
        return ZoneInfo(business.timezone)
    except ZoneInfoNotFoundError:
        return timezone.get_current_timezone()


def _public_booking_slot_picker_data(
    *,
    business: Business,
    booking_settings: BusinessBookingSettings | None,
    form: PublicBookingForm,
) -> dict[str, Any]:
    if booking_settings is None:
        return {}

    business_timezone = _business_timezone(business)
    local_now = timezone.now().astimezone(business_timezone)
    earliest_start = local_now + timedelta(hours=booking_settings.minimum_notice_hours)
    latest_date = local_now.date() + timedelta(days=booking_settings.maximum_days_ahead)
    range_start = datetime.combine(
        earliest_start.date(),
        time.min,
        tzinfo=business_timezone,
    )
    range_end = datetime.combine(
        latest_date + timedelta(days=1),
        time.min,
        tzinfo=business_timezone,
    )

    services = {
        str(service.pk): {
            "durationMinutes": service.default_duration_minutes
            or booking_settings.default_duration_minutes,
        }
        for service in form.fields["service"].queryset
    }

    staff_members = list(form.fields["staff_member"].queryset)
    staff_ids = [staff.pk for staff in staff_members]
    staff = {
        str(staff_member.pk): {
            "name": _display_name_for_public_staff(staff_member),
        }
        for staff_member in staff_members
    }

    availability: dict[str, Any] = {
        "business": [],
        "staff": {},
    }
    availability_blocks = WeeklyAvailability.objects.filter(
        business=business,
        is_active=True,
    ).select_related("staff_member")
    for block in availability_blocks:
        block_data = {
            "day": block.day_of_week,
            "startMinutes": _time_to_minutes(block.start_time),
            "endMinutes": _time_to_minutes(block.end_time),
        }
        if block.staff_member_id:
            availability["staff"].setdefault(str(block.staff_member_id), []).append(block_data)
        else:
            availability["business"].append(block_data)

    appointments: dict[str, list[dict[str, Any]]] = {}
    if staff_ids:
        scheduled_appointments = (
            Appointment.objects.filter(
                business=business,
                staff_member_id__in=staff_ids,
                status=Appointment.Status.SCHEDULED,
                start_time__lt=range_end,
                end_time__gt=range_start,
            )
            .exclude(staff_member__isnull=True)
            .select_related("staff_member")
        )
        for appointment in scheduled_appointments:
            local_start = appointment.start_time.astimezone(business_timezone)
            local_end = appointment.end_time.astimezone(business_timezone)
            current_date = local_start.date()
            while current_date <= local_end.date():
                start_minutes = (
                    _time_to_minutes(local_start.time())
                    if current_date == local_start.date()
                    else 0
                )
                end_minutes = (
                    _time_to_minutes(local_end.time())
                    if current_date == local_end.date()
                    else 24 * 60
                )
                if end_minutes > start_minutes:
                    appointments.setdefault(str(appointment.staff_member_id), []).append(
                        {
                            "date": current_date.isoformat(),
                            "startMinutes": start_minutes,
                            "endMinutes": end_minutes,
                        }
                    )
                current_date += timedelta(days=1)

    return {
        "dateRange": {
            "start": earliest_start.date().isoformat(),
            "end": latest_date.isoformat(),
        },
        "earliestStart": {
            "date": earliest_start.date().isoformat(),
            "minutes": _time_to_minutes(earliest_start.time()),
        },
        "slotStepMinutes": 15,
        "defaultDurationMinutes": booking_settings.default_duration_minutes,
        "services": services,
        "staff": staff,
        "availability": availability,
        "appointments": appointments,
    }


def _business_local_periods(
    business: Business,
    instant,
):
    try:
        local_timezone = ZoneInfo(business.timezone)
    except ZoneInfoNotFoundError:
        local_timezone = timezone.get_current_timezone()

    local_now = timezone.localtime(instant, local_timezone)
    start_of_today = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    start_of_tomorrow = start_of_today + timedelta(days=1)
    start_of_month = start_of_today.replace(day=1)
    return start_of_today, start_of_tomorrow, start_of_month


def _service_import_example_rows(
    business: Business, *, currency_context=None
) -> list[dict[str, str]]:
    rows = [
        {
            "name": "Emergency Callout",
            "unit_price": "125.00",
            "description": "After-hours emergency service call",
            "tax_rate": f"{business.tax_rate:.2f}",
            "category": "Urgent Response",
            "is_active": "true",
            "external_code": "EMERGENCY-001",
            "is_bookable_online": "true",
            "default_duration_minutes": "60",
            "booking_buffer_minutes": "15",
            "public_description": "Request an after-hours emergency service call.",
            "requires_manual_confirmation": "true",
        },
        {
            "name": "Standard Consultation",
            "unit_price": "75.00",
            "description": "Initial consultation visit",
            "tax_rate": "",
            "category": "",
            "is_active": "true",
            "external_code": "",
            "is_bookable_online": "false",
            "default_duration_minutes": "",
            "booking_buffer_minutes": "",
            "public_description": "",
            "requires_manual_confirmation": "true",
        },
    ]
    if currency_context is not None:
        active_codes = currency_context["active"]
        code = (
            business.currency if business.currency in active_codes else next(iter(active_codes), "")
        )
        names = ("Standard parcel handling", "Standard freight handling")
        for number, (row, name) in enumerate(zip(rows, names, strict=True), start=1):
            row.update(
                name=name,
                currency=code,
                description="Example fixed tariff",
                category="Example freight",
                external_code=f"EXAMPLE-{number:02}",
                is_bookable_online="false",
                default_duration_minutes="",
                booking_buffer_minutes="",
                public_description="",
            )
    return rows


def _service_import_columns(*, currency_context=None) -> list[dict[str, str]]:
    descriptions = {
        "name": "Service name. Missing names use Imported service (row N) on inactive new services.",
        "unit_price": "Decimal service price. Missing prices use 0 on inactive new services.",
        "description": "Internal service description.",
        "tax_rate": "Service tax percentage. Blank uses the workspace default.",
        "category": "Existing or new category name for this workspace.",
        "is_active": "true/false, yes/no, or 1/0. New services missing name or price stay inactive.",
        "external_code": "Stable code used to update matching services later.",
        "is_bookable_online": "true only when the service should appear on online booking.",
        "default_duration_minutes": "Whole-number booking duration in minutes.",
        "booking_buffer_minutes": "Whole-number buffer in minutes.",
        "public_description": "Online booking description.",
        "requires_manual_confirmation": (
            "true/false. Current MotionMate booking flow is manual confirmation."
        ),
    }
    if currency_context is not None:
        descriptions.update(
            name="Service name. Supply it for a new tariff.",
            unit_price="Original fixed amount, with up to two decimal places and no thousands separators.",
            currency="Original commercial currency. Use an active workspace code.",
            is_active="true/false, yes/no, or 1/0.",
        )
    return [
        {
            "name": field_name,
            "required": (
                "Required" if field_name in SERVICE_IMPORT_SCHEMA.required_columns else "Optional"
            ),
            "description": descriptions.get(field_name, "Supported service import field."),
        }
        for field_name in (
            SERVICE_TEMPLATE_V2_FIELDS if currency_context is not None else SERVICE_TEMPLATE_FIELDS
        )
    ]


def _service_import_example_csv_text(business: Business, *, currency_context=None) -> str:
    output = io.StringIO()
    writer = csv.DictWriter(
        output,
        fieldnames=[
            column["name"] for column in _service_import_columns(currency_context=currency_context)
        ],
    )
    writer.writeheader()
    writer.writerows(_service_import_example_rows(business, currency_context=currency_context))
    return output.getvalue().strip()


def _csv_import_ux_context() -> dict[str, int]:
    return {
        "maximum_upload_megabytes": DEFAULT_CSV_LIMITS.maximum_upload_bytes // (1024 * 1024),
        "maximum_data_rows": DEFAULT_CSV_LIMITS.maximum_data_rows,
    }


# Fucntions below relate to public-facing lead capture and agent dashboard
def _redirect_to_dashboard_setup_guide() -> HttpResponse:
    return redirect(f"{reverse('agent_dashboard')}?setup_guide=1")


def _selected_onboarding_task_keys(onboarding_status: dict[str, Any]) -> list[str]:
    selected_journey = onboarding_status.get("selected_journey")
    if not selected_journey:
        return []
    return [task["key"] for task in selected_journey["tasks"]]


def _selected_onboarding_task(
    onboarding_status: dict[str, Any],
    task_key: str,
) -> dict[str, Any] | None:
    selected_journey = onboarding_status.get("selected_journey")
    if not selected_journey:
        return None
    for task in selected_journey["tasks"]:
        if task["key"] == task_key:
            return task
    return None


def _save_onboarding_last_step(
    *,
    request: HttpRequest,
    business: Business,
    step_key: str,
) -> None:
    state, _created = get_or_create_user_onboarding_state(
        user=request.user,
        business=business,
    )
    state.last_step_key = step_key
    state.save(update_fields=["last_step_key", "updated_at"])


@business_required()
@require_http_methods(["GET", "POST"])
def agent_dashboard(request: HttpRequest) -> HttpResponse:
    """Render the agent dashboard."""
    current_business = request.current_business
    current_membership = get_current_business_membership(request)
    subscription = get_business_subscription(current_business)
    access_state = subscription.effective_access_state if subscription is not None else None
    if (
        current_business.vertical == Business.Vertical.LOGISTICS
        and access_state is not None
        and access_state.mode == SubscriptionAccessMode.RESTRICTED
    ):
        return render(
            request,
            "logistics/pending_checkout_dashboard.html",
            {
                "current_business": current_business,
                "logistics_dashboard": True,
                "restricted_subscription": True,
            },
        )
    if (
        subscription is not None
        and access_state is not None
        and access_state.billing_attention_required
        and not access_state.can_view_workspace
        and current_membership is not None
    ):
        if current_membership.role == BusinessUser.Role.OWNER:
            if (
                current_business.vertical == Business.Vertical.LOGISTICS
                and subscription.status == BusinessSubscription.Status.PENDING_CHECKOUT
                and access_state.code
                in {
                    BusinessSubscription.AccessCode.PENDING_CHECKOUT,
                    BusinessSubscription.AccessCode.PLAN_INACTIVE,
                }
            ):
                # Payment onboarding is presentation only. Do not change the
                # access state or query operational dashboard data before payment.
                return render(
                    request,
                    "logistics/pending_checkout_dashboard.html",
                    {
                        "current_business": current_business,
                        "logistics_dashboard": True,
                        "application": LogisticsApplication.objects.filter(
                            business=current_business,
                            enrolled_user=request.user,
                            converted_at__isnull=False,
                        ).first(),
                    },
                )
            if access_state.code == BusinessSubscription.AccessCode.PENDING_CHECKOUT:
                messages.info(
                    request,
                    "Finish secure payment setup before opening the workspace dashboard.",
                )
                return redirect("billing_checkout_cancelled")

            messages.info(
                request,
                "Review your Motionmate subscription before opening the workspace dashboard.",
            )
            return redirect("business_subscription")

        raise PermissionDenied(
            "This workspace is temporarily unavailable. Contact the account owner."
        )

    onboarding_status = get_onboarding_status(user=request.user, business=current_business)

    if request.method == "POST":
        if not business_can_modify_workspace(current_business):
            messages.warning(
                request,
                "This workspace is currently read-only. Update the subscription to make changes.",
            )
            return redirect("agent_dashboard")

        onboarding_action = request.POST.get("onboarding_action", "").strip()

        if onboarding_action == "select_journey" and onboarding_status["visible"]:
            selected_journey = request.POST.get("selected_journey", "").strip()
            available_journey_keys = {
                journey["key"] for journey in onboarding_status["available_journeys"]
            }
            if selected_journey in available_journey_keys:
                state, _created = get_or_create_user_onboarding_state(
                    user=request.user,
                    business=current_business,
                )
                state.selected_journey = selected_journey
                state.completed_welcome = True
                state.dismissed_at = None
                state.save(
                    update_fields=[
                        "selected_journey",
                        "completed_welcome",
                        "dismissed_at",
                        "updated_at",
                    ]
                )
                messages.success(request, "Setup journey saved.")
            else:
                messages.error(request, "Choose a valid setup journey.")
            if request.POST.get("open_guide_after_select") == "1":
                return _redirect_to_dashboard_setup_guide()
            return redirect("agent_dashboard")

        if onboarding_action == "dismiss_welcome" and onboarding_status["visible"]:
            state, _created = get_or_create_user_onboarding_state(
                user=request.user,
                business=current_business,
            )
            state.completed_welcome = True
            state.dismissed_at = timezone.now()
            state.save(update_fields=["completed_welcome", "dismissed_at", "updated_at"])
            messages.info(
                request,
                "Setup guide dismissed. You can reopen it from the dashboard.",
            )
            return redirect("agent_dashboard")

        if onboarding_action == "guide_step" and onboarding_status["visible"]:
            target_step_key = request.POST.get("target_step_key", "").strip()
            if target_step_key in _selected_onboarding_task_keys(onboarding_status):
                _save_onboarding_last_step(
                    request=request,
                    business=current_business,
                    step_key=target_step_key,
                )
            return _redirect_to_dashboard_setup_guide()

        if onboarding_action == "skip_step" and onboarding_status["visible"]:
            current_step_key = request.POST.get("current_step_key", "").strip()
            task_keys = _selected_onboarding_task_keys(onboarding_status)
            if current_step_key in task_keys:
                state, _created = get_or_create_user_onboarding_state(
                    user=request.user,
                    business=current_business,
                )
                add_skipped_onboarding_step(state=state, task_key=current_step_key)
                current_step_index = task_keys.index(current_step_key)
                next_step_key = (
                    task_keys[current_step_index + 1]
                    if current_step_index + 1 < len(task_keys)
                    else current_step_key
                )
                state.last_step_key = next_step_key
                state.save(update_fields=["skipped_steps", "last_step_key", "updated_at"])
            return _redirect_to_dashboard_setup_guide()

        if onboarding_action == "continue_later" and onboarding_status["visible"]:
            current_step_key = request.POST.get("current_step_key", "").strip()
            if current_step_key in _selected_onboarding_task_keys(onboarding_status):
                _save_onboarding_last_step(
                    request=request,
                    business=current_business,
                    step_key=current_step_key,
                )
            return redirect("agent_dashboard")

        if onboarding_action == "start_task" and onboarding_status["visible"]:
            current_step_key = request.POST.get("current_step_key", "").strip()
            current_task = _selected_onboarding_task(onboarding_status, current_step_key)
            if current_task is not None:
                _save_onboarding_last_step(
                    request=request,
                    business=current_business,
                    step_key=current_step_key,
                )
                cta_url = current_task.get("effective_cta_url")
                if cta_url and not current_task.get("locked"):
                    return redirect(cta_url)
            return _redirect_to_dashboard_setup_guide()

        return redirect("agent_dashboard")

    now = timezone.now()
    start_of_today, start_of_tomorrow, start_of_month = _business_local_periods(
        current_business,
        now,
    )

    if current_business.has_capability("parcels"):
        context = {
            "current_business": current_business,
            "onboarding_status": onboarding_status,
            "open_onboarding_guide": (
                onboarding_status["visible"]
                and bool(onboarding_status["selected_journey"])
                and request.GET.get("setup_guide") == "1"
            ),
            "dashboard_today": start_of_today.date(),
            **get_logistics_dashboard_context(
                business=current_business,
                actor=request.user,
                membership=current_membership,
                now=now,
            ),
        }
        return render(request, "crm/agent_dashboard/agent_dashboard.html", context)

    appointments_enabled = can_view_module(current_business, "appointments")
    invoices_enabled = can_view_module(current_business, "invoicing")
    public_booking_enabled = can_view_module(current_business, "public_booking")
    public_booking_settings = _public_booking_settings_for_business(current_business)
    can_view_appointment_activity = appointments_enabled and membership_has_any_role(
        current_membership,
        APPOINTMENT_VIEW_ROLES,
    )
    can_view_invoice_activity = invoices_enabled and membership_has_any_role(
        current_membership,
        BILLING_VIEW_ROLES,
    )

    clients = _client_queryset_for_business(current_business)
    service_requests = _lead_queryset_for_business(current_business).filter(
        lead_type=Lead.LeadType.REQUEST
    )
    open_service_requests = follow_up_requests(current_business)
    booking_requests_needing_review = open_service_requests.filter(
        request_source__in=PUBLIC_SOURCES,
        status=Lead.Status.NEW,
    )
    service_request_followups = _order_service_requests_for_followup(
        open_service_requests.select_related(
            "category",
            "requested_service",
        )
    )[:5]
    booking_request_followups = booking_requests_needing_review.select_related(
        "category",
        "requested_service",
    ).order_by("preferred_start_time", "created_at", "pk")[:5]

    upcoming_appointments = Appointment.objects.none()
    upcoming_appointment_count = 0
    today_appointment_count = 0

    if can_view_appointment_activity:
        upcoming_appointment_queryset = (
            _appointment_queryset_for_business(current_business)
            .filter(
                status=Appointment.Status.SCHEDULED,
                start_time__gte=now,
            )
            .order_by("start_time", "pk")
        )
        upcoming_appointments = upcoming_appointment_queryset[:5]
        upcoming_appointment_count = upcoming_appointment_queryset.count()
        today_appointment_count = (
            _appointment_queryset_for_business(current_business)
            .filter(
                status=Appointment.Status.SCHEDULED,
                start_time__gte=start_of_today,
                start_time__lt=start_of_tomorrow,
            )
            .count()
        )

    invoices = Invoice.objects.none()
    recent_invoices = []
    invoice_count = draft_invoice_count = open_invoice_count = sent_invoice_count = (
        paid_invoice_count
    ) = 0
    invoice_value_this_month = unpaid_invoice_total = paid_invoice_total = Decimal("0.00")
    finance_currency_totals = []
    if can_view_invoice_activity:
        invoices = (
            Invoice.objects.filter(business=current_business, client__business=current_business)
            .select_related("client", "business")
            .prefetch_related("payments")
            .order_by("-created_at", "-pk")
        )
        records = list(invoices)
        finance_currency_totals = invoice_finance_totals(
            records,
            business=current_business,
            month_start=start_of_month,
            month_end=(start_of_month + timedelta(days=32)).replace(day=1),
        )
        current_totals = next(
            (
                row
                for row in finance_currency_totals
                if row["currency"] == current_business.currency
            ),
            {},
        )
        invoice_count = len(records)
        draft_invoice_count = sum(invoice.status == Invoice.Status.DRAFT for invoice in records)
        sent_invoice_count = sum(
            invoice.status in (Invoice.Status.SENT, Invoice.Status.PAID) for invoice in records
        )
        open_invoice_count = sum(row["open_invoice_count"] for row in finance_currency_totals)
        paid_invoice_count = sum(row["paid_invoice_count"] for row in finance_currency_totals)
        paid_invoice_total = current_totals.get("paid_invoice_total", Decimal("0.00"))
        invoice_value_this_month = current_totals.get("invoiced_this_month_total", Decimal("0.00"))
        unpaid_invoice_total = current_totals.get("outstanding_invoice_total", Decimal("0.00"))
        recent_invoices = [invoice for invoice in records if present_invoice(invoice).collectible][
            :5
        ]

    context: dict[str, Any] = {
        "current_business": current_business,
        "onboarding_status": onboarding_status,
        "open_onboarding_guide": (
            onboarding_status["visible"]
            and bool(onboarding_status["selected_journey"])
            and request.GET.get("setup_guide") == "1"
        ),
        "dashboard_today": start_of_today.date(),
        "services_dashboard_ui": current_business.vertical == Business.Vertical.SERVICE,
        "dashboard_timezone": start_of_today.tzinfo,
        "dashboard_now": timezone.localtime(now, start_of_today.tzinfo),
        "dashboard_appointments_enabled": can_view_appointment_activity,
        "dashboard_invoices_enabled": can_view_invoice_activity,
        "appointments_module_enabled": appointments_enabled,
        "invoices_module_enabled": invoices_enabled,
        "public_booking_module_enabled": public_booking_enabled,
        "appointment_unavailable_message": (
            ""
            if appointments_enabled
            else get_business_module_unavailable_message(current_business, "appointments")
        ),
        "invoice_unavailable_message": (
            ""
            if invoices_enabled
            else get_business_module_unavailable_message(current_business, "invoicing")
        ),
        "public_booking_unavailable_message": (
            ""
            if public_booking_enabled
            else get_business_module_unavailable_message(current_business, "public_booking")
        ),
        "client_count": clients.count(),
        "new_client_count_this_month": clients.filter(created_at__gte=start_of_month).count(),
        "service_request_count": service_requests.count(),
        "open_service_request_count": open_service_requests.count(),
        "new_service_request_count": open_service_requests.filter(status=Lead.Status.NEW).count(),
        "service_request_count_this_month": service_requests.filter(
            created_at__gte=start_of_month,
        ).count(),
        "public_booking_pending_review_count": booking_requests_needing_review.count(),
        "service_request_followups": service_request_followups,
        "booking_request_followups": booking_request_followups,
        "recent_service_requests": service_request_followups,
        "invoice_count": invoice_count,
        "draft_invoice_count": draft_invoice_count,
        "open_invoice_count": open_invoice_count,
        "sent_invoice_count": sent_invoice_count,
        "unpaid_invoice_count": open_invoice_count,
        "paid_invoice_count": paid_invoice_count,
        "paid_invoice_total": paid_invoice_total,
        "finance_currency_totals": finance_currency_totals,
        "invoice_value_this_month": invoice_value_this_month,
        "unpaid_invoice_total": unpaid_invoice_total,
        "recent_invoices": recent_invoices,
        "upcoming_appointments": upcoming_appointments,
        "today_appointment_count": today_appointment_count,
        "today_upcoming_appointment_count": today_appointment_count,
        "upcoming_appointment_count": upcoming_appointment_count,
        **get_public_booking_share_context(
            request,
            current_business,
            booking_settings=public_booking_settings,
        ),
    }
    return render(request, "crm/agent_dashboard/agent_dashboard.html", context)


@require_http_methods(["GET"])
def public_request_entry(request: HttpRequest) -> HttpResponse:
    current_business = get_current_business(request)
    if current_business is None:
        raise Http404("A business-specific request link is required.")
    if not can_use_module(current_business, "public_booking"):
        return redirect_for_unavailable_business_module(request, "public_booking")
    return redirect("public_booking", business_slug=current_business.slug)


@require_http_methods(["GET", "POST"])
@transaction.atomic
def public_request(request: HttpRequest, business_slug: str) -> HttpResponse:
    """
    Compatibility endpoint for old public request links.

    Public visitors now use the single public booking form. Existing POST
    submissions are still accepted so old embedded forms do not drop requests.
    """
    if request.method == "GET":
        business = get_object_or_404(Business, slug=business_slug, is_active=True)
        return redirect("public_booking", business_slug=business.slug)

    business = get_object_or_404(Business, slug=business_slug, is_active=True)
    if not can_use_module(business, "public_booking"):
        availability_message = (
            PUBLIC_WORKFLOW_TEMPORARILY_UNAVAILABLE_MESSAGE
            if business_has_restricted_subscription(business)
            else get_business_module_unavailable_message(
                business,
                "public_booking",
            )
        )
        return render(
            request,
            "crm/success_fail/public_request_unavailable.html",
            {
                "public_business": business,
                "availability_message": availability_message,
            },
            status=403,
        )

    if not allow_booking_submission(request, business.pk):
        return HttpResponse("Too many submissions. Please try again shortly.", status=429)

    if request.method == "POST":
        form = PublicLeadForm(request.POST, business=business)
        if form.is_valid():
            lead = form.save(commit=False)
            lead.business = business
            lead.request_source = Lead.RequestSource.PUBLIC_REQUEST
            lead.save()

            if lead.lead_type == Lead.LeadType.REQUEST:
                logger.info("Lead is of type REQUEST; creating/updating client")
                upsert_client_from_lead(lead)
            elif lead.lead_type == Lead.LeadType.INTEREST:
                logger.debug("Lead is of type INTEREST; creating lead without client")
            return redirect("public_thank_you")
    else:
        form = PublicLeadForm(business=business)

    return render(
        request,
        "crm/forms/public_request.html",
        {"form": form, "public_business": business},
    )


@require_http_methods(["GET", "POST"])
@transaction.atomic
def public_booking(request: HttpRequest, business_slug: str) -> HttpResponse:
    business = get_object_or_404(Business, slug=business_slug, is_active=True)
    if request.method == "POST" and business.vertical == Business.Vertical.SERVICE:
        if not allow_booking_submission(request, business.pk):
            response = HttpResponse("Too many submissions. Please try again shortly.", status=429)
            response["Retry-After"] = "60"
            return response
        business, _ = lock_capacity_scope(business.pk)
        key = operation_key(request.POST)
        fingerprint = operation_fingerprint(request)
        if completed_operation(Lead, business, key, fingerprint):
            return redirect("public_booking_thank_you", business_slug=business.slug)
    booking_settings = _public_booking_settings_for_business(business)
    appointments_enabled = can_use_module(business, "appointments")

    if not _public_booking_is_available(business, booking_settings):
        availability_message = (
            PUBLIC_WORKFLOW_TEMPORARILY_UNAVAILABLE_MESSAGE
            if business_has_restricted_subscription(business)
            else None
        )
        return _public_booking_unavailable_response(
            request,
            business=business,
            availability_message=availability_message,
        )

    selected_service_id = request.GET.get("service")
    if request.method == "POST":
        form = PublicBookingForm(
            request.POST,
            business=business,
            booking_settings=booking_settings,
            appointments_enabled=appointments_enabled,
        )
        if form.is_valid():
            service = form.cleaned_data["service"]
            staff_member = form.cleaned_data.get("staff_member")
            booking_intent = form.cleaned_data["booking_intent"]
            wants_appointment = booking_intent == PublicBookingForm.BOOK_NOW
            appointment = None
            with transaction.atomic():
                lead = Lead.objects.create(
                    business=business,
                    lead_type=Lead.LeadType.REQUEST,
                    status=Lead.Status.NEW,
                    category=service.category,
                    requested_service=service,
                    preferred_start_time=form.cleaned_data["preferred_start_time"],
                    preferred_end_time=form.cleaned_data["preferred_end_time"],
                    request_source=Lead.RequestSource.PUBLIC_BOOKING,
                    submission_key=key,
                    submission_fingerprint=fingerprint if key else "",
                    first_name=form.cleaned_data["first_name"],
                    last_name=form.cleaned_data["last_name"],
                    company_name=form.cleaned_data["company_name"],
                    email=form.cleaned_data["email"],
                    phone=form.cleaned_data["phone"],
                    street_address=form.cleaned_data["street_address"],
                    district=form.cleaned_data.get("district") or "",
                    country=form.cleaned_data.get("country") or "Sint Maarten",
                    postal_code=form.cleaned_data.get("postal_code") or "N/A",
                    message=form.cleaned_data.get("message") or "",
                    notes=_build_public_booking_lead_notes(
                        booking_intent=booking_intent,
                        staff_member=staff_member,
                    ),
                    consent_to_contact=form.cleaned_data["consent_to_contact"],
                )
                client, _created = sync_client_from_lead(lead)
                if wants_appointment:
                    appointment = Appointment.objects.create(
                        business=business,
                        client=client,
                        service=service,
                        source_lead=lead,
                        staff_member=staff_member,
                        title=_build_public_booking_title(
                            lead=lead,
                            client=client,
                            service=service,
                        ),
                        start_time=lead.preferred_start_time,
                        end_time=lead.preferred_end_time,
                        location=_build_public_booking_location(lead, client),
                        notes=_build_public_booking_appointment_notes(lead),
                    )
            request_url = build_public_url(
                reverse("staff_lead_detail", args=[lead.id]),
                request=request,
            )
            if appointment is not None:
                transaction.on_commit(lambda: send_appointment_confirmation_email(appointment))
            else:
                transaction.on_commit(lambda: send_public_booking_request_received_email(lead))
            transaction.on_commit(
                lambda: send_internal_booking_notification_email(lead, request_url=request_url)
            )
            return redirect("public_booking_thank_you", business_slug=business.slug)
    else:
        form = PublicBookingForm(
            business=business,
            booking_settings=booking_settings,
            selected_service_id=selected_service_id,
            appointments_enabled=appointments_enabled,
        )

    return render(
        request,
        "crm/forms/public_booking.html",
        {
            "form": form,
            "public_business": business,
            "booking_settings": booking_settings,
            "appointments_enabled": appointments_enabled,
            "slot_picker_data": _public_booking_slot_picker_data(
                business=business,
                booking_settings=booking_settings,
                form=form,
            ),
        },
    )


@require_http_methods(["GET"])
def public_booking_thank_you(request: HttpRequest, business_slug: str) -> HttpResponse:
    business = get_object_or_404(Business, slug=business_slug, is_active=True)
    return render(
        request,
        "crm/success_fail/public_booking_thank_you.html",
        {"public_business": business},
    )


@require_http_methods(["GET"])
def public_thank_you(request: HttpRequest) -> HttpResponse:
    """Render the public request success page."""
    return render(request, "crm/success_fail/success.html")


# Functions below relate to client/leads management for staff users.
@business_role_required(
    *LEAD_MANAGE_ROLES,
    redirect_url_name="staff_lead_list",
    permission_message="You do not have permission to create or edit service requests.",
    raise_exception=False,
)
@business_module_required("service_requests")
@require_http_methods(["GET", "POST"])
def staff_lead_create(request: HttpRequest) -> HttpResponse:
    """
    Create a new service request for staff.
    """
    current_business = request.current_business

    if request.method == "POST":
        form = PrivateLeadForm(request.POST, business=current_business)
        if form.is_valid():
            lead = form.save(commit=False)
            lead.business = current_business
            lead.request_source = Lead.RequestSource.STAFF
            lead.save()
            messages.success(request, "Service request created successfully.")
            if lead.lead_type != Lead.LeadType.REQUEST:
                return redirect("staff_lead_detail", lead_id=lead.pk)
            return redirect("appointment_list")
    else:
        form = PrivateLeadForm(
            business=current_business, initial={"lead_type": Lead.LeadType.REQUEST}
        )

    context = {
        "form": form,
        "page_title": "Create a new service request",
        "submit_label": "Create service request",
        "new_client_form": QuickClientForm(
            prefix="new_client",
            minimal_details=current_business.vertical == Business.Vertical.SERVICE,
        ),
    }

    return render(request, "crm/forms/lead_create.html", context)


@business_role_required(
    *ALL_WORKSPACE_ROLES,
    redirect_url_name="agent_dashboard",
    permission_message="You do not have permission to view service requests.",
    raise_exception=False,
)
@business_module_required("service_requests", access="read")
@require_http_methods(["GET", "POST"])
def staff_lead_list(request: HttpRequest) -> HttpResponse:
    """
    List service requests for staff with optional filtering by status, type, and search query.
    """
    current_business = request.current_business
    qs: QuerySet[Lead] = _lead_queryset_for_business(current_business)

    status: str = (request.GET.get("status") or "").strip()
    status_group: str = (request.GET.get("status_group") or "active").strip()
    lead_type: str = (request.GET.get("lead_type") or "").strip()
    query: str = (request.GET.get("q") or "").strip()
    if status:
        qs = qs.filter(status=status)
        status_group = ""
    elif status_group == "all":
        pass
    elif status_group == "completed":
        qs = qs.filter(status__in=SERVICE_REQUEST_COMPLETED_STATUSES)
    else:
        status_group = "active"
        qs = qs.filter(status__in=SERVICE_REQUEST_ACTIVE_STATUSES)

    if lead_type:
        qs = qs.filter(lead_type=lead_type)
    if query:
        qs = qs.filter(
            Q(first_name__icontains=query)
            | Q(last_name__icontains=query)
            | Q(email__icontains=query)
            | Q(phone__icontains=query)
            | Q(requested_service__name__icontains=query)
        )

    context: dict[str, Any] = {
        "leads": _order_service_requests_for_followup(qs),
        "filters": {
            "status": status,
            "status_group": status_group or (request.GET.get("status_group") or "active"),
            "lead_type": lead_type,
            "q": query,
        },
        "status_group_links": {
            "active": _query_string_with(request, status_group="active", status=None),
            "completed": _query_string_with(request, status_group="completed", status=None),
            "all": _query_string_with(request, status_group="all", status=None),
        },
    }
    return render(request, "crm/main/lead_list.html", context)


@business_role_required(
    *CLIENT_MANAGE_ROLES,
    redirect_url_name="staff_client_list",
    permission_message="You do not have permission to create or edit clients.",
    raise_exception=False,
)
@business_module_required("crm")
@require_http_methods(["GET", "POST"])
def staff_client_create(request: HttpRequest) -> HttpResponse:
    """
    Create a new client for staff.
    """
    current_business = request.current_business
    parcel_flow = request.method == "POST" and request.POST.get("workflow") == "parcel"
    if parcel_flow:
        if not (
            current_business.vertical == Business.Vertical.LOGISTICS
            and membership_has_any_role(
                get_current_business_membership(request), PARCEL_MANAGE_ROLES
            )
            and can_use_module(current_business, "parcels")
            and can_use_module(current_business, "tracking")
        ):
            raise PermissionDenied("Parcel registration is unavailable in this workspace.")
        form = QuickClientForm(request.POST, prefix="new_client")
    else:
        form = PrivateClientForm(
            request.POST if request.method == "POST" else None,
            business=current_business,
            minimal_details=current_business.vertical == Business.Vertical.SERVICE,
        )
    if business_limit_reached(current_business, "clients"):
        if parcel_flow:
            form.add_error(None, get_business_limit_reached_message(current_business, "clients"))
            return render(
                request, "logistics/includes/client_fields.html", {"form": form}, status=400
            )
        messages.error(request, get_business_limit_reached_message(current_business, "clients"))
        return redirect("staff_client_list")

    if request.method == "POST":
        if form.is_valid():
            client = None
            with transaction.atomic():
                locked_business = lock_client_capacity_scope(current_business)
                if not business_limit_reached(locked_business, "clients"):
                    client = form.save(commit=False)
                    client.business = locked_business
                    client.save()
                    form.save_m2m()
            if client is None:
                if parcel_flow:
                    form.add_error(
                        None, get_business_limit_reached_message(current_business, "clients")
                    )
                    return render(
                        request, "logistics/includes/client_fields.html", {"form": form}, status=400
                    )
                messages.error(
                    request,
                    get_business_limit_reached_message(current_business, "clients"),
                )
                return redirect("staff_client_list")
            if parcel_flow:
                return render(
                    request,
                    "logistics/includes/client_created.html",
                    {"client": client},
                    status=201,
                )
            messages.success(request, "Client created successfully.")
            return redirect("staff_client_list")
    if parcel_flow:
        return render(request, "logistics/includes/client_fields.html", {"form": form}, status=400)

    context = {"form": form}
    return render(request, "crm/forms/client_create.html", context)


@business_role_required(
    *CLIENT_MANAGE_ROLES,
    permission_message="You do not have permission to create clients.",
)
@business_module_required("crm")
@require_http_methods(["POST"])
def staff_client_quick_create(request: HttpRequest) -> JsonResponse:
    """Add a client without leaving an appointment or service request draft."""
    form = QuickClientForm(
        request.POST,
        prefix="new_client",
        minimal_details=request.current_business.vertical == Business.Vertical.SERVICE,
    )
    if not form.is_valid():
        return JsonResponse({"errors": form.errors.get_json_data()}, status=400)

    with transaction.atomic():
        business = lock_client_capacity_scope(request.current_business)
        if business_limit_reached(business, "clients"):
            return JsonResponse(
                {
                    "errors": {
                        "__all__": [
                            {"message": get_business_limit_reached_message(business, "clients")}
                        ]
                    }
                },
                status=400,
            )
        client = form.save(commit=False)
        client.business = business
        client.save()

    return JsonResponse(
        {
            "client": {
                "id": client.pk,
                "label": form.client_label,
                **{name: getattr(client, name) for name in form.fields},
            }
        },
        status=201,
    )


@business_role_required(
    *ALL_WORKSPACE_ROLES,
    redirect_url_name="agent_dashboard",
    permission_message="You do not have permission to view clients.",
    raise_exception=False,
)
@business_module_required("crm", access="read")
@require_http_methods(["GET"])
def staff_client_list(request: HttpRequest) -> HttpResponse:
    """
    List clients for staff with optional filtering by:
      - is_active (true/false)
      - district
      - search query (first/last/email/phone/company)
    """
    current_business = request.current_business
    qs: QuerySet[Client] = _client_queryset_for_business(current_business)

    # filters
    is_active_param: str = (request.GET.get("is_active") or "").strip().lower()
    district: str = (request.GET.get("district") or "").strip()
    query: str = (request.GET.get("q") or "").strip()

    # is_active: accept "true/false/1/0"
    if is_active_param in {"true", "1"}:
        qs = qs.filter(is_active=True)
    elif is_active_param in {"false", "0"}:
        qs = qs.filter(is_active=False)

    if district:
        qs = qs.filter(district=district)

    if query:
        qs = qs.filter(
            Q(first_name__icontains=query)
            | Q(last_name__icontains=query)
            | Q(email__icontains=query)
            | Q(phone__icontains=query)
            | Q(company_name__icontains=query)
        )

    if uses_sint_maarten_districts(current_business):
        district_choices = Client.DistrictChoices.choices
        district_filter_label = "District"
        district_filter_empty_label = "All districts"
    else:
        district_choices = [
            (value, value)
            for value in qs.model.objects.filter(business=current_business)
            .exclude(district="")
            .order_by("district")
            .values_list("district", flat=True)
            .distinct()
        ]
        district_filter_label = "Locality"
        district_filter_empty_label = "All localities"

    context: dict[str, Any] = {
        "clients": qs,
        "filters": {
            "is_active": is_active_param,
            "district": district,
            "q": query,
        },
        "district_filter_choices": district_choices,
        "district_filter_label": district_filter_label,
        "district_filter_empty_label": district_filter_empty_label,
    }
    return render(request, "crm/main/client_list.html", context)


@business_role_required(
    *CLIENT_MANAGE_ROLES,
    redirect_url_name="staff_client_list",
    permission_message="You do not have permission to create or edit clients.",
    raise_exception=False,
)
@business_module_required("crm")
@require_http_methods(["GET", "POST"])
def staff_client_update(request: HttpRequest, client_id: int) -> HttpResponse:
    """Update a client record with tabbed form interface."""
    current_business = request.current_business
    client = get_object_or_404(_client_queryset_for_business(current_business), pk=client_id)

    form = PrivateClientForm(
        request.POST if request.method == "POST" else None,
        instance=client,
        business=current_business,
        minimal_details=current_business.vertical == Business.Vertical.SERVICE,
    )
    if request.method == "POST":
        if form.is_valid():
            client = form.save(commit=False)
            client.business = current_business
            client.save()
            form.save_m2m()
            messages.success(request, "Client updated successfully.")
            return redirect("staff_client_detail", client_id=client.id)
        else:
            messages.error(request, "Please correct the errors below.")
    context: dict[str, Any] = {
        "client": client,
        "form": form,
    }
    return render(request, "crm/forms/client_update.html", context)


@business_role_required(
    *OWNER_ADMIN_ROLES,
    redirect_url_name="staff_client_list",
    permission_message="You do not have permission to archive clients.",
    raise_exception=False,
)
@business_module_required("crm")
@require_http_methods(["POST"])
def staff_client_archive(request: HttpRequest, client_id: int) -> HttpResponse:
    current_business = request.current_business
    client = get_object_or_404(_client_queryset_for_business(current_business), pk=client_id)

    if not client.is_active:
        messages.info(request, f"{client} is already archived.")
        return redirect("staff_client_detail", client_id=client.id)

    client.is_active = False
    if client.client_status == Client.ClientStatus.ACTIVE:
        client.client_status = Client.ClientStatus.INACTIVE
    client.save(update_fields=["is_active", "client_status", "updated_at"])
    messages.success(
        request, f"{client} was archived. Existing invoices and appointments were kept."
    )
    return redirect("staff_client_list")


@business_role_required(
    *ALL_WORKSPACE_ROLES,
    redirect_url_name="staff_client_list",
    permission_message="You do not have permission to view clients.",
    raise_exception=False,
)
@business_module_required("crm", access="read")
@require_http_methods(["GET"])
def staff_client_detail(request: HttpRequest, client_id: int) -> HttpResponse:
    """Display staff-facing details for a single client."""
    current_business = request.current_business
    client = get_object_or_404(_client_queryset_for_business(current_business), pk=client_id)
    upcoming_appointments = Appointment.objects.none()
    recent_appointment_history = Appointment.objects.none()

    if can_view_module(current_business, "appointments"):
        client_appointments = _appointment_queryset_for_business(current_business).filter(
            client=client,
        )
        upcoming_appointments = client_appointments.filter(
            start_time__gte=timezone.now(),
        ).order_by("start_time", "pk")[:5]
        recent_appointment_history = client_appointments.filter(
            status__in=(
                Appointment.Status.COMPLETED,
                Appointment.Status.CANCELLED,
            ),
        ).order_by("-start_time", "-pk")[:5]

    context: dict[str, Any] = {
        "clients": [client],
        "total_clients": 1,
        "single_client": client,
        "client_upcoming_appointments": upcoming_appointments,
        "client_recent_appointment_history": recent_appointment_history,
    }
    if can_view_module(current_business, "invoicing") and membership_has_any_role(
        get_current_business_membership(request), BILLING_VIEW_ROLES
    ):
        client_invoices = scope_invoices(
            Invoice.objects.filter(business=current_business, client=client)
            .select_related("business")
            .prefetch_related("payments"),
            business=current_business,
            actor=request.user,
        ).order_by("-created_at", "-pk")
        is_services = current_business.vertical == Business.Vertical.SERVICE
        context.update(
            show_client_invoices=True,
            client_invoices=Paginator(client_invoices, 20 if is_services else 6).get_page(
                request.GET.get("invoice_page")
            ),
        )
        if is_services:
            page_parameters = request.GET.copy()
            page_parameters.pop("invoice_page", None)
            context["client_invoice_page_query"] = page_parameters.urlencode()
    if (
        current_business.vertical == Business.Vertical.LOGISTICS
        and can_view_module(current_business, "parcels")
        and can_view_module(current_business, "tracking")
    ):
        client_parcels = parcels_for_business(business=current_business, actor=request.user).filter(
            client=client
        )
        context.update(
            logistics_client_parcels=True,
            client_parcel_count=client_parcels.count(),
            client_open_parcels=client_parcels.exclude(
                current_status__in=("DELIVERED", "CANCELLED")
            ).order_by("-created_at", "-pk")[:5],
            client_recent_parcels=client_parcels.order_by("-created_at", "-pk")[:5],
        )
    return render(request, "crm/main/client_detail.html", context)


@business_role_required(
    *ALL_WORKSPACE_ROLES,
    redirect_url_name="staff_lead_list",
    permission_message="You do not have permission to view service requests.",
    raise_exception=False,
)
@business_module_required("service_requests", access="read")
@require_http_methods(["GET"])
def staff_lead_detail(request: HttpRequest, lead_id: int) -> HttpResponse:
    """Display staff-facing details for a single lead."""
    current_business = request.current_business
    lead = get_object_or_404(_lead_queryset_for_business(current_business), pk=lead_id)
    matched_client = None
    missing_client_fields: list[str] = []
    request_appointment = None
    request_ready_for_appointment = False
    if lead.lead_type == Lead.LeadType.REQUEST:
        matched_client = find_matching_client_for_lead(lead)
        if matched_client is None:
            missing_client_fields = get_missing_client_required_field_labels_for_lead(lead)
        request_ready_for_appointment = matched_client is not None or not missing_client_fields
        request_appointment = (
            Appointment.objects.filter(
                business=current_business,
                source_lead=lead,
            )
            .select_related("client", "service", "staff_member")
            .order_by("-start_time", "-pk")
            .first()
        )
    context: dict[str, Any] = {
        "lead": lead,
        "matched_client": matched_client,
        "missing_client_fields": missing_client_fields,
        "request_appointment": request_appointment,
        "request_ready_for_appointment": request_ready_for_appointment,
    }
    return render(request, "crm/main/lead_detail.html", context)


@business_role_required(
    *LEAD_MANAGE_ROLES,
    redirect_url_name="staff_lead_list",
    permission_message="You do not have permission to create or edit service requests.",
    raise_exception=False,
)
@business_module_required("service_requests")
@require_http_methods(["GET", "POST"])
def staff_lead_update(request: HttpRequest, lead_id: int) -> HttpResponse:
    current_business = request.current_business
    lead = get_object_or_404(_lead_queryset_for_business(current_business), pk=lead_id)

    if request.method == "POST":
        form = PrivateLeadForm(request.POST, instance=lead, business=current_business)
        if form.is_valid():
            lead = form.save(commit=False)
            lead.business = current_business
            lead.save()
            messages.success(request, "Service request updated successfully.")
            return redirect("staff_lead_detail", lead_id=lead.id)
        messages.error(request, "Please correct the errors below.")
    else:
        form = PrivateLeadForm(instance=lead, business=current_business)

    context: dict[str, Any] = {
        "form": form,
        "lead": lead,
        "page_title": f"Edit service request: {lead.first_name} {lead.last_name}",
        "submit_label": "Save changes",
    }
    return render(request, "crm/forms/lead_create.html", context)


@business_role_required(
    *CLIENT_MANAGE_ROLES,
    redirect_url_name="staff_lead_list",
    permission_message="You do not have permission to convert service requests into clients.",
    raise_exception=False,
)
@business_module_required("service_requests")
@require_http_methods(["GET", "POST"])
@transaction.atomic
def staff_lead_convert_to_client(request: HttpRequest, lead_id: int) -> HttpResponse:
    current_business = request.current_business
    lead = get_object_or_404(
        _lead_queryset_for_business(current_business).filter(lead_type=Lead.LeadType.REQUEST),
        pk=lead_id,
    )
    matched_client = find_matching_client_for_lead(lead)

    if matched_client is not None:
        messages.info(
            request,
            "This service request already matches a client in the current workspace.",
        )
        return redirect("staff_client_detail", client_id=matched_client.id)

    if request.method == "POST":
        form = LeadClientConversionForm(request.POST, instance=lead)
        if form.is_valid():
            lead = form.save(commit=False)
            lead.business = current_business
            lead.save()
            client, created = sync_client_from_lead(lead)
            if created:
                messages.success(request, "Client created from service request successfully.")
            else:
                messages.success(
                    request,
                    "Service request matched an existing client in this workspace.",
                )
            return redirect("staff_client_detail", client_id=client.id)
        messages.error(request, "Please complete the required client details below.")
    else:
        form = LeadClientConversionForm(instance=lead)

    context: dict[str, Any] = {
        "form": form,
        "lead": lead,
        "missing_client_fields": get_missing_client_required_field_labels_for_lead(lead),
    }
    return render(request, "crm/forms/request_convert_to_client.html", context)


@business_role_required(
    *BILLING_MANAGE_ROLES,
    redirect_url_name="staff_lead_list",
    permission_message="You do not have permission to manage invoices.",
    raise_exception=False,
)
@business_module_required("service_requests")
@business_module_required("invoicing")
@require_http_methods(["GET"])
def staff_lead_create_invoice(request: HttpRequest, lead_id: int) -> HttpResponse:
    current_business = request.current_business
    lead = get_object_or_404(
        _lead_queryset_for_business(current_business).filter(lead_type=Lead.LeadType.REQUEST),
        pk=lead_id,
    )
    matched_client = find_matching_client_for_lead(lead)

    if matched_client is None:
        messages.info(
            request,
            "Complete this service request as a client before starting an invoice.",
        )
        return redirect("staff_lead_convert_to_client", lead_id=lead.id)

    return redirect("invoice_create_from_client", client_id=matched_client.id)


@business_role_required(
    *ALL_WORKSPACE_ROLES,
    redirect_url_name="staff_client_list",
    permission_message="You do not have permission to view clients.",
    raise_exception=False,
)
@business_module_required("crm", access="read")
@require_http_methods(["GET"])
def client_detail_view(request: HttpRequest) -> HttpResponse:
    """
    Display a detailed view of active clients for the current business only.
    """
    current_business = request.current_business
    clients = (
        _client_queryset_for_business(current_business)
        .filter(is_active=True)
        .order_by("-created_at")
    )

    context: dict[str, Any] = {
        "clients": clients,
        "total_clients": clients.count(),
    }

    return render(request, "crm/main/client_detail.html", context)


@business_role_required(
    *SERVICE_MANAGEMENT_ROLES,
    redirect_url_name="agent_dashboard",
    permission_message="You do not have permission to manage services or categories.",
    raise_exception=False,
)
@business_module_required("services", access="read")
@require_http_methods(["GET"])
def business_service_category_list(request: HttpRequest) -> HttpResponse:
    return redirect("business_service_list")


@business_role_required(
    *SERVICE_MANAGEMENT_ROLES,
    redirect_url_name="agent_dashboard",
    permission_message="You do not have permission to manage services or categories.",
    raise_exception=False,
)
@business_module_required("services")
@require_http_methods(["GET", "POST"])
def business_service_category_create(request: HttpRequest) -> HttpResponse:
    current_business = request.current_business

    if request.method == "POST":
        form = ServiceCategoryForm(request.POST, business=current_business)
        if form.is_valid():
            form.save()
            messages.success(
                request,
                "Service category created.",
            )
            return redirect("business_service_list")
        messages.error(request, "Please correct the errors below.")
    else:
        form = ServiceCategoryForm(business=current_business)

    context: dict[str, Any] = {
        "form": form,
        "business": current_business,
        "page_title": "Create service category",
        "submit_label": "Create category",
    }
    return render(request, "crm/settings/service_category_form.html", context)


@business_role_required(
    *SERVICE_MANAGEMENT_ROLES,
    redirect_url_name="agent_dashboard",
    permission_message="You do not have permission to manage services or categories.",
    raise_exception=False,
)
@business_module_required("services")
@require_http_methods(["GET", "POST"])
def business_service_category_update(request: HttpRequest, category_id: int) -> HttpResponse:
    current_business = request.current_business
    category = get_object_or_404(
        _service_category_queryset_for_business(current_business),
        pk=category_id,
    )

    if request.method == "POST":
        form = ServiceCategoryForm(
            request.POST,
            instance=category,
            business=current_business,
        )
        if form.is_valid():
            form.save()
            messages.success(request, "Service category updated.")
            return redirect("business_service_list")
        messages.error(request, "Please correct the errors below.")
    else:
        form = ServiceCategoryForm(instance=category, business=current_business)

    context: dict[str, Any] = {
        "form": form,
        "business": current_business,
        "category": category,
        "page_title": f"Edit service category: {category.name}",
        "submit_label": "Save changes",
    }
    return render(request, "crm/settings/service_category_form.html", context)


@business_role_required(
    *SERVICE_MANAGEMENT_ROLES,
    redirect_url_name="agent_dashboard",
    permission_message="You do not have permission to manage services or categories.",
    raise_exception=False,
)
@business_module_required("services")
@require_http_methods(["POST"])
def business_service_category_archive(request: HttpRequest, category_id: int) -> HttpResponse:
    current_business = request.current_business
    category = get_object_or_404(
        _service_category_queryset_for_business(current_business),
        pk=category_id,
    )

    if category.is_active:
        category.is_active = False
        category.save(update_fields=["is_active", "updated_at", "code"])
        messages.success(request, f"{category.name} was archived.")
    else:
        messages.info(request, f"{category.name} is already archived.")

    return redirect("business_service_list")


@business_role_required(
    *SERVICE_MANAGEMENT_ROLES,
    redirect_url_name="agent_dashboard",
    permission_message="You do not have permission to manage services or categories.",
    raise_exception=False,
)
@business_module_required("services", access="read")
@require_http_methods(["GET"])
def business_service_list(request: HttpRequest) -> HttpResponse:
    current_business = request.current_business
    services = _business_service_queryset_for_business(current_business)
    categories = _service_category_queryset_for_business(current_business).annotate(
        service_count=Count(
            "services",
            filter=Q(services__business=current_business),
            distinct=True,
        )
    )
    public_booking_allowed = can_view_module(current_business, "public_booking")

    context: dict[str, Any] = {
        "business": current_business,
        "services": services,
        "categories": categories,
        "active_service_count": services.filter(is_active=True).count(),
        "archived_service_count": services.filter(is_active=False).count(),
        "bookable_service_count": services.filter(
            is_active=True,
            is_bookable_online=True,
        ).count(),
        "active_category_count": categories.filter(is_active=True).count(),
        "archived_category_count": categories.filter(is_active=False).count(),
        "public_booking_allowed": public_booking_allowed,
        "public_booking_unavailable_message": (
            ""
            if public_booking_allowed
            else get_business_module_unavailable_message(current_business, "public_booking")
        ),
    }
    if current_business.vertical == Business.Vertical.LOGISTICS:
        configuration = CurrencyConfiguration.objects.filter(
            business=current_business, is_enabled=True
        ).first()
        if configuration is not None:
            from apps.businesses.currency import convert_unit_price_at_version
            from apps.businesses.currency_services import active_currency_codes, latest_rate_version

            codes = active_currency_codes(configuration)
            selected = request.GET.get("estimate_currency", "")
            version = latest_rate_version(configuration)
            context.update(
                original_catalogue_prices=True,
                estimate_codes=sorted(codes),
                estimate_currency=selected if selected in codes else "",
                estimate_currency_invalid=bool(selected and selected not in codes),
                estimate_rate_version=version,
            )
            if selected in codes:
                for service in services:
                    service.estimate = None
                    if (
                        service.is_active
                        and service.original_currency in codes
                        and version
                        and version.reference_currency in codes
                    ):
                        try:
                            service.estimate = convert_unit_price_at_version(
                                service.unit_price,
                                service.original_currency,
                                selected,
                                version=version,
                            ).unit_price
                        except ValidationError:
                            pass
    return render(request, "crm/settings/business_service_list.html", context)


def _business_service_editor(request, *args, **kwargs):
    business = request.current_business
    if business.vertical == Business.Vertical.LOGISTICS:
        configuration = CurrencyConfiguration.objects.filter(
            business=business, is_enabled=True
        ).first()
        if configuration is not None:
            return CurrencyBusinessServiceForm(
                *args, business=business, configuration=configuration, actor=request.user, **kwargs
            )
        if request.method == "POST" and "original_currency" in request.POST:
            raise PermissionDenied("Multi-currency settings changed. Reload the catalogue editor.")
    return BusinessServiceForm(*args, business=business, **kwargs)


def _save_catalogue_service(form):
    if not form.is_valid():
        return False
    try:
        form.save()
    except ValidationError as exc:
        form.add_error(None, "; ".join(exc.messages))
        return False
    return True


@business_role_required(
    *SERVICE_MANAGEMENT_ROLES,
    redirect_url_name="agent_dashboard",
    permission_message="You do not have permission to manage services or categories.",
    raise_exception=False,
)
@business_module_required("services")
@require_http_methods(["GET", "POST"])
def business_service_create(request: HttpRequest) -> HttpResponse:
    current_business = request.current_business

    if request.method == "POST":
        form = _business_service_editor(request, request.POST)
        if _save_catalogue_service(form):
            messages.success(request, "Service created.")
            return redirect("business_service_list")
        messages.error(request, "Please correct the errors below.")
    else:
        initial = {}
        selected_category_id = request.GET.get("category")
        if selected_category_id:
            selected_category = (
                _service_category_queryset_for_business(current_business)
                .filter(pk=selected_category_id, is_active=True)
                .first()
            )
            if selected_category is not None:
                initial["category"] = selected_category.pk
        form = _business_service_editor(request, initial=initial)

    context: dict[str, Any] = {
        "form": form,
        "business": current_business,
        "page_title": "Create service",
        "submit_label": "Create service",
        "public_booking_allowed": can_use_module(current_business, "public_booking"),
    }
    if not context["public_booking_allowed"]:
        context["public_booking_unavailable_message"] = get_business_module_unavailable_message(
            current_business,
            "public_booking",
        )
    return render(request, "crm/settings/business_service_form.html", context)


@business_role_required(
    *SERVICE_MANAGEMENT_ROLES,
    redirect_url_name="agent_dashboard",
    permission_message="You do not have permission to manage services or categories.",
    raise_exception=False,
)
@business_module_required("services")
@require_http_methods(["GET", "POST"])
def business_service_update(request: HttpRequest, service_id: int) -> HttpResponse:
    current_business = request.current_business
    service = get_object_or_404(
        _business_service_queryset_for_business(current_business),
        pk=service_id,
    )

    if request.method == "POST":
        form = _business_service_editor(request, request.POST, instance=service)
        if _save_catalogue_service(form):
            messages.success(request, "Service updated.")
            return redirect("business_service_list")
        messages.error(request, "Please correct the errors below.")
    else:
        form = _business_service_editor(request, instance=service)

    context: dict[str, Any] = {
        "form": form,
        "business": current_business,
        "service": service,
        "page_title": f"Edit service: {service.name}",
        "submit_label": "Save changes",
        "public_booking_allowed": can_use_module(current_business, "public_booking"),
    }
    if not context["public_booking_allowed"]:
        context["public_booking_unavailable_message"] = get_business_module_unavailable_message(
            current_business,
            "public_booking",
        )
    return render(request, "crm/settings/business_service_form.html", context)


@business_role_required(
    *SERVICE_MANAGEMENT_ROLES,
    redirect_url_name="agent_dashboard",
    permission_message="You do not have permission to manage services or categories.",
    raise_exception=False,
)
@business_module_required("services")
@require_http_methods(["POST"])
def business_service_archive(request: HttpRequest, service_id: int) -> HttpResponse:
    current_business = request.current_business
    service = get_object_or_404(
        _business_service_queryset_for_business(current_business),
        pk=service_id,
    )

    if service.is_active:
        service.is_active = False
        service.save(update_fields=["is_active", "updated_at"])
        messages.success(request, f"{service.name} was archived.")
    else:
        messages.info(request, f"{service.name} is already archived.")

    return redirect("business_service_list")


@business_role_required(
    *SERVICE_MANAGEMENT_ROLES,
    redirect_url_name="agent_dashboard",
    permission_message="You do not have permission to manage services or categories.",
    raise_exception=False,
)
@business_module_required("services")
@require_http_methods(["GET", "POST"])
def business_service_import(request: HttpRequest) -> HttpResponse:
    current_business = request.current_business
    currency_context = service_import_currency_context(current_business)
    form = BusinessServiceCSVImportForm(
        request.POST or None,
        request.FILES or None,
        currency_context=currency_context,
    )

    if request.method == "POST" and form.is_valid():
        with transaction.atomic():
            current_business = Business.objects.select_for_update().get(pk=current_business.pk)
            validation = validate_service_import(
                form.cleaned_data["csv_file"],
                business=current_business,
                legacy_currency=form.cleaned_data.get("legacy_currency"),
            )
            job = create_import_job(
                business=current_business,
                actor=request.user,
                import_type=ImportType.SERVICES,
                schema_version=validation.schema_version,
                parsed_file=validation.parsed_file,
            )
            persist_service_preview(
                validation,
                job=job,
                business=current_business,
                actor=request.user,
            )
        return redirect("business_service_import_preview", job_id=job.pk)

    context: dict[str, Any] = {
        "business": current_business,
        "form": form,
        "import_limits": _csv_import_ux_context(),
        "import_columns": _service_import_columns(currency_context=currency_context),
        "sample_rows": _service_import_example_rows(
            current_business, currency_context=currency_context
        ),
        "sample_csv_text": _service_import_example_csv_text(
            current_business, currency_context=currency_context
        ),
        "currency_import": currency_context is not None,
        "price_input_example": localized_price_input_example(current_business),
    }
    status = 400 if request.method == "POST" else 200
    return render(request, "crm/settings/business_service_import.html", context, status=status)


@business_role_required(
    *SERVICE_MANAGEMENT_ROLES,
    redirect_url_name="agent_dashboard",
    permission_message="You do not have permission to import services.",
    raise_exception=False,
)
@business_module_required("services")
@require_http_methods(["GET"])
def business_service_import_preview(request: HttpRequest, job_id) -> HttpResponse:
    current_business = request.current_business
    try:
        job = get_import_job_for_owner(
            job_id=job_id,
            business=current_business,
            actor=request.user,
        )
    except ValidationError as exc:
        return render(
            request,
            "crm/importing/service_preview_unavailable.html",
            {"business": current_business, "message": exc.messages[0]},
            status=410,
        )
    if (
        job.import_type != ImportJob.ImportType.SERVICES
        or job.schema_version not in SERVICE_IMPORT_VERSIONS
    ):
        raise Http404("Service import preview not found.")
    payload = database_preview_store.load(preview_binding_for_job(job))
    if payload is None:
        raise Http404("Service import preview not found.")
    return render(
        request,
        "crm/importing/service_preview.html",
        {
            "business": current_business,
            "job": job,
            "preview_rows": payload.normalized_rows,
            "preview": payload.metadata,
            "summary": payload.metadata["summary"],
            "file_issues": payload.metadata["file_issues"],
        },
    )


@business_role_required(
    *SERVICE_MANAGEMENT_ROLES,
    redirect_url_name="agent_dashboard",
    permission_message="You do not have permission to import services.",
    raise_exception=False,
)
@business_module_required("services")
@require_http_methods(["POST"])
def business_service_import_execute(request: HttpRequest, job_id) -> HttpResponse:
    result = execute_service_import(
        job_id=job_id,
        business=request.current_business,
        actor=request.user,
        currency_confirmed=request.POST.get("confirm_currency_changes") == "on",
        currency_reason=request.POST.get("currency_reason", ""),
    )
    if result.code == ServiceImportExecutionCode.CURRENCY_CONFIRMATION_REQUIRED:
        messages.error(request, result.message)
        return redirect("business_service_import_preview", job_id=job_id)
    return redirect("business_service_import_result", job_id=job_id)


@business_role_required(
    *SERVICE_MANAGEMENT_ROLES,
    redirect_url_name="agent_dashboard",
    permission_message="You do not have permission to view this Service import.",
    raise_exception=False,
)
@business_module_required("services")
@require_http_methods(["GET"])
def business_service_import_result(request: HttpRequest, job_id) -> HttpResponse:
    job = get_import_job_for_owner(
        job_id=job_id,
        business=request.current_business,
        actor=request.user,
        require_usable=False,
    )
    if (
        job.import_type != ImportJob.ImportType.SERVICES
        or job.schema_version not in SERVICE_IMPORT_VERSIONS
    ):
        raise Http404("Service import result not found.")
    result = service_execution_result_from_job(job)
    return render(
        request,
        "crm/importing/service_result.html",
        {
            "business": request.current_business,
            "job": job,
            "result": result,
            "result_code": result.code.value,
            "can_view_import_history": user_can_view_import_history(
                request.current_business,
                request.user,
            ),
        },
    )


@business_role_required(
    *CLIENT_MANAGE_ROLES,
    redirect_url_name="agent_dashboard",
    permission_message="You do not have permission to import workspace data.",
    raise_exception=False,
)
@business_module_required("crm")
@require_http_methods(["GET"])
def data_import(request: HttpRequest) -> HttpResponse:
    current_business = request.current_business
    return render(
        request,
        "crm/importing/data_import.html",
        {
            "business": current_business,
            "can_import_clients": user_can_import(
                current_business, request.user, ImportType.CLIENTS
            ),
            "can_import_leads": user_can_import(current_business, request.user, ImportType.LEADS),
            "can_import_services": user_can_import(
                current_business, request.user, ImportType.SERVICES
            ),
            "can_view_import_history": user_can_view_import_history(
                current_business,
                request.user,
            ),
        },
    )


@business_role_required(
    *OWNER_ADMIN_ROLES,
    redirect_url_name="agent_dashboard",
    permission_message="You do not have permission to view import history.",
    raise_exception=False,
)
@business_module_required("crm", access="read")
@require_http_methods(["GET"])
def import_history(request: HttpRequest) -> HttpResponse:
    current_business = request.current_business
    jobs = (
        ImportJob.objects.filter(business=current_business)
        .select_related("created_by")
        .defer("preview_payload", "file_digest")
        .order_by("-created_at", "-pk")
    )
    page = Paginator(jobs, 50).get_page(request.GET.get("page"))
    return render(
        request,
        "crm/importing/history.html",
        {
            "business": current_business,
            "page": page,
        },
    )


@business_role_required(
    *OWNER_ADMIN_ROLES,
    redirect_url_name="agent_dashboard",
    permission_message="You do not have permission to view import history.",
    raise_exception=False,
)
@business_module_required("crm", access="read")
@require_http_methods(["GET"])
def import_history_detail(request: HttpRequest, job_id) -> HttpResponse:
    job = get_object_or_404(
        ImportJob.objects.select_related("created_by").defer(
            "preview_payload",
            "file_digest",
        ),
        pk=job_id,
        business=request.current_business,
        status__in=(
            ImportJob.Status.COMPLETED,
            ImportJob.Status.FAILED,
            ImportJob.Status.EXPIRED,
        ),
    )
    return render(
        request,
        "crm/importing/history_detail.html",
        {
            "business": request.current_business,
            "job": job,
        },
    )


@business_role_required(
    *CLIENT_MANAGE_ROLES,
    redirect_url_name="agent_dashboard",
    permission_message="You do not have permission to import clients.",
    raise_exception=False,
)
@business_module_required("crm")
@require_http_methods(["GET", "POST"])
def client_import_upload(request: HttpRequest) -> HttpResponse:
    current_business = request.current_business
    context = {
        "business": current_business,
        "import_limits": _csv_import_ux_context(),
        "standard_headers": CLIENT_STANDARD_TEMPLATE_FIELDS,
    }
    if request.method == "GET":
        return render(request, "crm/importing/client_upload.html", context)

    uploaded_file = request.FILES.get("csv_file")
    if uploaded_file is None:
        context["upload_error"] = "Choose a CSV file to preview."
        return render(request, "crm/importing/client_upload.html", context, status=400)

    validation = validate_client_import(uploaded_file, business=current_business)
    job = create_import_job(
        business=current_business,
        actor=request.user,
        import_type=ImportType.CLIENTS,
        schema_version=CLIENT_IMPORT_SCHEMA.version,
        parsed_file=validation.parsed_file,
    )
    persist_client_preview(
        validation,
        job=job,
        business=current_business,
        actor=request.user,
    )
    return redirect("client_import_preview", job_id=job.pk)


@business_role_required(
    *CLIENT_MANAGE_ROLES,
    redirect_url_name="agent_dashboard",
    permission_message="You do not have permission to import clients.",
    raise_exception=False,
)
@business_module_required("crm")
@require_http_methods(["GET"])
def client_import_preview(request: HttpRequest, job_id) -> HttpResponse:
    current_business = request.current_business
    try:
        job = get_import_job_for_owner(
            job_id=job_id,
            business=current_business,
            actor=request.user,
        )
    except ValidationError as exc:
        return render(
            request,
            "crm/importing/client_preview_unavailable.html",
            {"business": current_business, "message": exc.messages[0]},
            status=410,
        )

    if (
        job.import_type != ImportJob.ImportType.CLIENTS
        or job.schema_version != CLIENT_IMPORT_SCHEMA.version
    ):
        raise Http404("Client import preview not found.")
    payload = database_preview_store.load(preview_binding_for_job(job))
    if payload is None:
        raise Http404("Client import preview not found.")
    return render(
        request,
        "crm/importing/client_preview.html",
        {
            "business": current_business,
            "job": job,
            "preview_rows": payload.normalized_rows,
            "preview": payload.metadata,
            "summary": payload.metadata["summary"],
            "capacity": payload.metadata["capacity"],
            "file_issues": payload.metadata["file_issues"],
        },
    )


@business_role_required(
    *CLIENT_MANAGE_ROLES,
    redirect_url_name="agent_dashboard",
    permission_message="You do not have permission to import clients.",
    raise_exception=False,
)
@business_module_required("crm")
@require_http_methods(["POST"])
def client_import_execute(request: HttpRequest, job_id) -> HttpResponse:
    execute_client_import(
        job_id=job_id,
        business=request.current_business,
        actor=request.user,
    )
    return redirect("client_import_result", job_id=job_id)


@business_role_required(
    *CLIENT_MANAGE_ROLES,
    redirect_url_name="agent_dashboard",
    permission_message="You do not have permission to view this Client import.",
    raise_exception=False,
)
@business_module_required("crm")
@require_http_methods(["GET"])
def client_import_result(request: HttpRequest, job_id) -> HttpResponse:
    job = get_import_job_for_owner(
        job_id=job_id,
        business=request.current_business,
        actor=request.user,
        require_usable=False,
    )
    if (
        job.import_type != ImportJob.ImportType.CLIENTS
        or job.schema_version != CLIENT_IMPORT_SCHEMA.version
    ):
        raise Http404("Client import result not found.")
    result = execution_result_from_job(job)
    return render(
        request,
        "crm/importing/client_result.html",
        {
            "business": request.current_business,
            "job": job,
            "result": result,
            "result_code": result.code.value,
            "can_view_import_history": user_can_view_import_history(
                request.current_business,
                request.user,
            ),
        },
    )


@business_role_required(
    *CLIENT_MANAGE_ROLES,
    redirect_url_name="agent_dashboard",
    permission_message="You do not have permission to import clients.",
    raise_exception=False,
)
@business_module_required("crm")
@require_http_methods(["GET"])
def client_import_template(request: HttpRequest) -> HttpResponse:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(CLIENT_STANDARD_TEMPLATE_FIELDS)
    writer.writerow(
        [CLIENT_SAMPLE_ROW.get(field_name, "") for field_name in CLIENT_STANDARD_TEMPLATE_FIELDS]
    )
    response = HttpResponse(output.getvalue(), content_type="text/csv")
    response["Content-Disposition"] = 'attachment; filename="motionmate_clients_v1.csv"'
    return response


@business_role_required(
    *LEAD_MANAGE_ROLES,
    redirect_url_name="agent_dashboard",
    permission_message="You do not have permission to import leads.",
    raise_exception=False,
)
@business_module_required("service_requests")
@require_http_methods(["GET", "POST"])
def lead_import_upload(request: HttpRequest) -> HttpResponse:
    current_business = request.current_business
    context = {
        "business": current_business,
        "import_limits": _csv_import_ux_context(),
        "standard_headers": LEAD_TEMPLATE_FIELDS,
    }
    if request.method == "GET":
        return render(request, "crm/importing/lead_upload.html", context)

    uploaded_file = request.FILES.get("csv_file")
    if uploaded_file is None:
        context["upload_error"] = "Choose a CSV file to preview."
        return render(request, "crm/importing/lead_upload.html", context, status=400)

    validation = validate_lead_import(uploaded_file, business=current_business)
    job = create_import_job(
        business=current_business,
        actor=request.user,
        import_type=ImportType.LEADS,
        schema_version=LEAD_IMPORT_SCHEMA.version,
        parsed_file=validation.parsed_file,
    )
    persist_lead_preview(
        validation,
        job=job,
        business=current_business,
        actor=request.user,
    )
    return redirect("lead_import_preview", job_id=job.pk)


@business_role_required(
    *LEAD_MANAGE_ROLES,
    redirect_url_name="agent_dashboard",
    permission_message="You do not have permission to import leads.",
    raise_exception=False,
)
@business_module_required("service_requests")
@require_http_methods(["GET"])
def lead_import_preview(request: HttpRequest, job_id) -> HttpResponse:
    current_business = request.current_business
    try:
        job = get_import_job_for_owner(
            job_id=job_id,
            business=current_business,
            actor=request.user,
        )
    except ValidationError as exc:
        return render(
            request,
            "crm/importing/lead_preview_unavailable.html",
            {"business": current_business, "message": exc.messages[0]},
            status=410,
        )

    if (
        job.import_type != ImportJob.ImportType.LEADS
        or job.schema_version != LEAD_IMPORT_SCHEMA.version
    ):
        raise Http404("Lead import preview not found.")
    payload = database_preview_store.load(preview_binding_for_job(job))
    if payload is None:
        raise Http404("Lead import preview not found.")
    return render(
        request,
        "crm/importing/lead_preview.html",
        {
            "business": current_business,
            "job": job,
            "preview_rows": payload.normalized_rows,
            "preview": payload.metadata,
            "summary": payload.metadata["summary"],
            "file_issues": payload.metadata["file_issues"],
        },
    )


@business_role_required(
    *LEAD_MANAGE_ROLES,
    redirect_url_name="agent_dashboard",
    permission_message="You do not have permission to import leads.",
    raise_exception=False,
)
@business_module_required("service_requests")
@require_http_methods(["POST"])
def lead_import_execute(request: HttpRequest, job_id) -> HttpResponse:
    execute_lead_import(
        job_id=job_id,
        business=request.current_business,
        actor=request.user,
    )
    return redirect("lead_import_result", job_id=job_id)


@business_role_required(
    *LEAD_MANAGE_ROLES,
    redirect_url_name="agent_dashboard",
    permission_message="You do not have permission to view this Lead import.",
    raise_exception=False,
)
@business_module_required("service_requests")
@require_http_methods(["GET"])
def lead_import_result(request: HttpRequest, job_id) -> HttpResponse:
    job = get_import_job_for_owner(
        job_id=job_id,
        business=request.current_business,
        actor=request.user,
        require_usable=False,
    )
    if (
        job.import_type != ImportJob.ImportType.LEADS
        or job.schema_version != LEAD_IMPORT_SCHEMA.version
    ):
        raise Http404("Lead import result not found.")
    result = lead_execution_result_from_job(job)
    return render(
        request,
        "crm/importing/lead_result.html",
        {
            "business": request.current_business,
            "job": job,
            "result": result,
            "result_code": result.code.value,
            "can_view_import_history": user_can_view_import_history(
                request.current_business,
                request.user,
            ),
        },
    )


@business_role_required(
    *LEAD_MANAGE_ROLES,
    redirect_url_name="agent_dashboard",
    permission_message="You do not have permission to import leads.",
    raise_exception=False,
)
@business_module_required("service_requests")
@require_http_methods(["GET"])
def lead_import_template(request: HttpRequest) -> HttpResponse:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(LEAD_TEMPLATE_FIELDS)
    writer.writerow([LEAD_SAMPLE_ROW.get(field_name, "") for field_name in LEAD_TEMPLATE_FIELDS])
    response = HttpResponse(output.getvalue(), content_type="text/csv")
    response["Content-Disposition"] = 'attachment; filename="motionmate_leads_v1.csv"'
    return response


@business_role_required(
    *SERVICE_MANAGEMENT_ROLES,
    redirect_url_name="business_settings",
    permission_message="You do not have permission to manage services or categories.",
    raise_exception=False,
)
@business_module_required("services", access="read")
@require_http_methods(["GET"])
def business_service_sample_csv(request: HttpRequest) -> HttpResponse:
    current_business = request.current_business
    version = request.GET.get("version", "1")
    currency_context = service_import_currency_context(current_business) if version == "2" else None
    if version not in SERVICE_IMPORT_VERSIONS or (version == "2" and currency_context is None):
        raise Http404("Service template is unavailable.")
    response = HttpResponse(
        _service_import_example_csv_text(current_business, currency_context=currency_context),
        content_type="text/csv",
    )
    response["Content-Disposition"] = f'attachment; filename="motionmate_services_v{version}.csv"'
    return response
