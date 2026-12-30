from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from .models import Car, Sale

MANAGERS_GROUP = "Managers"


def is_manager(user):
    """True for active superusers and active users in the Managers group."""
    if user is None or not user.is_authenticated or not user.is_active:
        return False
    return user.is_superuser or user.groups.filter(name=MANAGERS_GROUP).exists()


@transaction.atomic
def create_sale(*, car, customer, agent, sale_price, sold_at=None):
    # Lock the car row first, so a car edit running at the same time can't overwrite this sale.
    car = Car.objects.select_for_update().get(pk=car.pk)
    sale = Sale(car=car, customer=customer, agent=agent, sale_price=sale_price)
    if sold_at is not None:
        sale.sold_at = sold_at
    sale.full_clean()
    sale.save()
    return sale


@transaction.atomic
def cancel_sale(*, sale, user, reason):
    if not is_manager(user):
        raise PermissionDenied("Only managers can cancel a sale.")
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError({"reason": "Enter a reason for cancelling the sale."})
    # Same lock order as create_sale and the car edit: the car row first, then the sale row.
    car = Car.objects.select_for_update().get(pk=sale.car_id)
    locked = Sale.objects.select_for_update().get(pk=sale.pk)
    if locked.is_cancelled:
        # Checked on the locked row, so a second manager who waited for the first one sees it.
        raise ValidationError("This sale is already cancelled. Nothing was changed.")
    locked.cancelled_at = timezone.now()
    locked.cancelled_by = user
    locked.cancel_reason = reason
    locked.save(update_fields=["cancelled_at", "cancelled_by", "cancel_reason"])
    car.status = Car.Status.AVAILABLE
    car.save(update_fields=["status"])
    return locked
