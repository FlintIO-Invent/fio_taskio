import uuid
from dataclasses import asdict

from django.core.exceptions import PermissionDenied, ValidationError
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from apps.businesses.localization import format_decimal_for_business
from apps.businesses.models import BusinessUser, CurrencyConfiguration
from apps.businesses.utils import (
    BILLING_MANAGE_ROLES,
    business_module_required,
    business_role_required,
)
from apps.crm.models import BusinessService

from .billing_forms import ChargeInvoiceForm, LogisticsChargeForm
from .billing_services import (
    add_charge,
    invoice_charges,
    require_billing_access,
    review_charge,
    shipment_billing_client,
)
from .charge_pricing import ChargeReviewRequired, resolve_transaction_currency
from .financial_access import require_financial_target, scope_financial_targets, scope_invoices
from .models import LogisticsCharge, LogisticsLocation, Parcel, Shipment


def _enabled_configuration(business):
    return CurrencyConfiguration.objects.filter(business=business, is_enabled=True).first()


def _remember_price_review(request, key, review=None, *, previous_token=None):
    """Keep a limited display history for this signed review and operation."""
    cache = request.session.get("logistics_charge_reviews", {})
    previous = cache.pop(key, None)
    if review is not None:
        cache[key] = {
            "token": review.token,
            "currency": review.resolution.code,
            "total": str(review.total),
        }
    request.session["logistics_charge_reviews"] = dict(list(cache.items())[-8:])
    if previous and previous["token"] == previous_token:
        return previous
    return None


def billing_context(request, target):
    kind = "parcel" if isinstance(target, Parcel) else "shipment"
    try:
        require_billing_access(
            business=request.current_business, actor=request.user, target_kind=kind
        )
        require_financial_target(
            business=request.current_business, actor=request.user, target=target
        )
    except PermissionDenied:
        return {}
    from .financial_coverage import coverage_for_parcel, coverage_for_shipment

    try:
        coverage = (coverage_for_parcel if kind == "parcel" else coverage_for_shipment)(
            business=request.current_business, actor=request.user, **{kind: target}
        )
    except ValidationError as exc:
        return {"billing": {"error": "; ".join(exc.messages), "kind": kind, "can_manage": False}}
    charges = list(
        LogisticsCharge.objects.filter(
            business=request.current_business, pk__in=[row.charge_id for row in coverage.charges]
        ).select_related("service", "client", "business")
    )
    from apps.billings.models import Invoice

    readable = scope_invoices(
        Invoice.objects.filter(business=request.current_business),
        business=request.current_business,
        actor=request.user,
    )
    for charge in charges:
        charge.display_invoice_line = (
            charge.invoice_lines.exclude(invoice__status="CANCELLED")
            .select_related("invoice")
            .first()
            or charge.invoice_lines.select_related("invoice").order_by("-pk").first()
        )
        charge.invoice_accessible = bool(
            charge.display_invoice_line
            and readable.filter(pk=charge.display_invoice_line.invoice_id).exists()
        )
    try:
        client = target.client if kind == "parcel" else shipment_billing_client(target)
        error = ""
    except ValidationError as exc:
        client, error = None, "; ".join(exc.messages)
    try:
        require_billing_access(
            business=request.current_business, actor=request.user, target_kind=kind, write=True
        )
        require_financial_target(
            business=request.current_business, actor=request.user, target=target, write=True
        )
        writable = client is not None
    except PermissionDenied:
        writable = False
    return {
        "billing": {
            "charges": charges,
            "totals_by_currency": coverage.totals_by_currency,
            "coverage_issues": coverage.issues,
            "restricted_invoices": any("Restricted" in issue for issue in coverage.issues),
            "client": client,
            "error": error,
            "can_manage": writable,
            "reviewed_pricing": writable and _enabled_configuration(request.current_business) is not None,
            "kind": kind,
            "add_url": reverse(f"logistics_{kind}_charge", args=[target.pk]),
            "invoice_url": reverse(f"logistics_{kind}_invoice", args=[target.pk]),
            "pending": any(
                row.state == "UNINVOICED" for row in coverage.charges if row.target_kind == kind
            ),
        }
    }


@never_cache
@business_module_required("invoicing")
@business_role_required(*BILLING_MANAGE_ROLES)
@require_http_methods(["GET", "POST"])
def charge_create(request, parcel_id=None, shipment_id=None):
    kind, model, pk = (
        ("parcel", Parcel, parcel_id)
        if parcel_id is not None
        else ("shipment", Shipment, shipment_id)
    )
    require_billing_access(
        business=request.current_business, actor=request.user, write=True, target_kind=kind
    )
    target = get_object_or_404(
        scope_financial_targets(
            model.objects.filter(business=request.current_business),
            business=request.current_business,
            actor=request.user,
        ),
        pk=pk,
    )
    require_financial_target(
        business=request.current_business, actor=request.user, target=target, write=True
    )
    guided = kind == "parcel" and request.GET.get("registration") == "1"
    business = request.current_business
    pricing_action = request.POST.get("pricing_action")
    html_review = request.POST.get("review_ui") == "1"
    if pricing_action is not None and (
        pricing_action not in ("review", "confirm")
        or any(field in request.POST for field in ("location", "location_id", "operating_location"))
    ):
        return JsonResponse(
            {"errors": ["Use the authorized work location and a valid pricing action."]}, status=400
        )
    configuration = _enabled_configuration(business)
    enhanced = configuration is not None and (html_review or pricing_action is None)
    override_codes = None
    if enhanced and request.current_business_membership.role in (
        BusinessUser.Role.OWNER,
        BusinessUser.Role.ADMIN,
    ):
        from apps.businesses.currency_services import active_currency_codes

        override_codes = active_currency_codes(configuration)
    fallback_url = reverse(
        "logistics_parcel_registration" if guided else f"logistics_{kind}_detail", args=[pk]
    )
    form = LogisticsChargeForm(
        request.POST if request.method == "POST" else None,
        business=business,
        allow_archived_service=pricing_action == "confirm",
        reviewed_pricing=enhanced,
        override_codes=override_codes,
        initial={"idempotency_key": uuid.uuid4(), "charge_type": "service"},
    )
    review = previous_review = None
    stale = False
    if request.method == "POST" and form.is_valid():
        fields = dict(form.cleaned_data)
        fields.pop("charge_type")
        fields.pop("transaction_currency", None)
        fields.pop("manual_reason", None)
        key = f"{business.pk}:{kind}:{pk}:{fields['idempotency_key']}"
        if pricing_action:
            fields["transaction_currency"] = request.POST.get("transaction_currency") or None
            fields["manual_reason"] = request.POST.get("manual_reason", "")
            if pricing_action == "confirm":
                fields["review_token"] = request.POST.get("review_token", "")
        try:
            operation = review_charge if pricing_action == "review" else add_charge
            result = operation(
                business=request.current_business, actor=request.user, **{kind: target}, **fields
            )
        except ChargeReviewRequired as exc:
            if pricing_action and not html_review:
                return JsonResponse(
                    {
                        "code": exc.code,
                        "errors": exc.messages,
                        "review": asdict(exc.review) if exc.review else None,
                    },
                    status=409,
                )
            if html_review:
                stale, review = True, exc.review
                previous_review = _remember_price_review(
                    request, key, review, previous_token=request.POST.get("review_token")
                )
            form.add_error(None, exc)
        except ValidationError as exc:
            if pricing_action and not html_review:
                return JsonResponse({"errors": exc.messages}, status=400)
            form.add_error(None, "; ".join(exc.messages))
        else:
            if pricing_action == "review":
                if not html_review:
                    return JsonResponse({"review": asdict(result)})
                review = result
                _remember_price_review(request, key, review)
            elif pricing_action == "confirm" and not html_review:
                return JsonResponse(
                    {
                        "charge_id": result.pk,
                        "currency": result.currency_snapshot,
                        "unit_price": result.unit_price,
                    }
                )
            else:
                if html_review:
                    _remember_price_review(request, key)
                return redirect(fallback_url)
    if pricing_action and not html_review:
        return JsonResponse({"errors": form.errors.get_json_data()}, status=400)
    prices = {}
    resolution = None
    work_location = None
    configuration_error = ""
    version_number = None
    if enhanced:
        if review:
            resolution = review.resolution
            if review.rate_version_id:
                version_number = (
                    configuration.rate_versions.filter(pk=review.rate_version_id)
                    .values_list("number", flat=True)
                    .first()
                )
        else:
            try:
                resolution = resolve_transaction_currency(
                    business=business, actor=request.user, configuration=configuration
                )
            except ValidationError as exc:
                configuration_error = "; ".join(exc.messages)
        if resolution and resolution.location_id:
            work_location = LogisticsLocation.objects.filter(
                business=business, pk=resolution.location_id
            ).first()
    else:
        prices = {
            str(service.pk): format_decimal_for_business(service.unit_price, business)
            for service in BusinessService.for_business(business)
            if service.original_currency in (None, business.currency)
        }
    return render(
        request,
        "logistics/billing_form.html",
        {
            "form": form,
            "target": target,
            "kind": kind,
            "title": f"Review {kind} charge" if enhanced else "Add charge",
            "prices": prices,
            "charge_currency": business.currency,
            "back_url": fallback_url,
            "registration": guided,
            "enhanced_charge": enhanced,
            "review": review,
            "previous_review": previous_review,
            "stale_review": stale,
            "currency_resolution": resolution,
            "configuration_error": configuration_error,
            "work_location": work_location,
            "review_version": version_number,
        },
        status=409 if stale else 200,
    )


@never_cache
@business_module_required("invoicing")
@business_role_required(*BILLING_MANAGE_ROLES)
@require_http_methods(["GET", "POST"])
def charge_invoice(request, parcel_id=None, shipment_id=None):
    kind, model, pk = (
        ("parcel", Parcel, parcel_id)
        if parcel_id is not None
        else ("shipment", Shipment, shipment_id)
    )
    require_billing_access(
        business=request.current_business, actor=request.user, write=True, target_kind=kind
    )
    target = get_object_or_404(
        scope_financial_targets(
            model.objects.filter(business=request.current_business),
            business=request.current_business,
            actor=request.user,
        ),
        pk=pk,
    )
    require_financial_target(
        business=request.current_business, actor=request.user, target=target, write=True
    )
    guided = kind == "parcel" and request.GET.get("registration") == "1"
    enhanced = _enabled_configuration(request.current_business) is not None
    try:
        client = target.client if kind == "parcel" else shipment_billing_client(target)
    except ValidationError:
        return redirect(f"logistics_{kind}_detail", **{f"{kind}_id": pk})
    form = ChargeInvoiceForm(
        request.POST if request.method == "POST" else None,
        business=request.current_business,
        target=target,
        client=client,
        actor=request.user,
        registration=guided,
        reviewed_pricing=enhanced,
        initial={
            "charges": list(
                target.charges.filter(voided_at__isnull=True)
                .exclude(invoice_lines__invoice__status__in=["DRAFT", "SENT", "PAID"])
                .values_list("pk", flat=True)
            )
        },
    )
    if request.method == "POST" and form.is_valid():
        try:
            invoice = invoice_charges(
                business=request.current_business,
                actor=request.user,
                charge_ids=list(form.cleaned_data["charges"].values_list("pk", flat=True)),
                invoice=form.cleaned_data["invoice"],
            )
        except ValidationError as exc:
            form.add_error(None, "; ".join(exc.messages))
        else:
            if guided:
                return redirect("logistics_parcel_registration", parcel_id=pk)
            return redirect("invoice_detail", invoice_id=invoice.pk)
    return render(
        request,
        "logistics/billing_form.html",
        {
            "form": form,
            "target": target,
            "kind": kind,
            "title": "Choose charges for one invoice" if enhanced else "Create invoice / Add to existing invoice",
            "back_url": reverse(
                "logistics_parcel_registration" if guided else f"logistics_{kind}_detail", args=[pk]
            ),
            "registration": guided,
            "enhanced_invoice": enhanced,
        },
    )
