from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from apps.businesses.currency import currency_code
from apps.businesses.models import Business, BusinessUser
from apps.crm.models import ActivityLog
from apps.crm.services import log_activity

from .location_access import lock_actor_membership
from .location_forms import LogisticsLocationForm
from .models import LogisticsLocation
from .parcel_services import require_parcel_access


@transaction.atomic
def save_location(*, business, actor, location=None, **fields):
    current = Business.objects.select_for_update().filter(pk=getattr(business, "pk", None)).first()
    if current is not None:
        lock_actor_membership(current, actor)
    current = require_parcel_access(business=current, actor=actor, write=True)
    if not BusinessUser.objects.filter(
        business=current,
        user=actor,
        is_active=True,
        role__in=(BusinessUser.Role.OWNER, BusinessUser.Role.ADMIN),
    ).exists():
        raise PermissionDenied("Only workspace owners and administrators can manage locations.")
    if set(fields) - {*LogisticsLocationForm.Meta.fields, "default_currency"}:
        raise ValidationError("Unsupported location fields.")
    if location is None:
        item = LogisticsLocation(business=current)
    else:
        item = (
            LogisticsLocation.objects.select_for_update()
            .filter(business=current, pk=getattr(location, "pk", location))
            .first()
        )
        if item is None:
            raise ValidationError("Location is unavailable in this workspace.")
    old_currency = item.default_currency
    if "default_currency" in fields and fields["default_currency"] is not None:
        fields["default_currency"] = currency_code(fields["default_currency"])
    for name, value in fields.items():
        setattr(item, name, value)
    item.save()
    if item.default_currency != old_currency:
        log_activity(
            business=current,
            actor=actor,
            action_type=ActivityLog.ActionType.STATUS_CHANGED,
            summary="Operating location currency changed",
            payload={
                "location_id": item.pk,
                "previous": old_currency,
                "current": item.default_currency,
            },
        )
    return item
