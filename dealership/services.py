from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from .models import Car, Customer, CustomerAgentOutcome, Sale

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
    # Lock order: the car row, then every sale of this customer in id order, then the customer
    # row. Cancels of one customer's sales lock in the same order, so they can't deadlock. The
    # car lock also keeps the sale's customer fixed: staff changes to a sale take the car lock.
    car = Car.objects.select_for_update().get(pk=sale.car_id)
    customer_id = Sale.objects.values_list("customer_id", flat=True).get(pk=sale.pk)
    rows = list(Sale.objects.select_for_update().filter(customer_id=customer_id).order_by("id"))
    locked = next(row for row in rows if row.pk == sale.pk)
    if locked.is_cancelled:
        # Checked on the locked row, so a second manager who waited for the first one sees it.
        raise ValidationError("This sale is already cancelled. Nothing was changed.")
    customer = Customer.objects.select_for_update().get(pk=customer_id)
    # Decided on the locked rows, before this sale stops counting.
    outcome = locked.customer_agent_outcome(customer)
    # Read after the customer lock: a sale for this customer that was being saved when the rows
    # above were read has committed by now, and must not be missed.
    successor = (
        Sale.objects.active()
        .filter(customer_id=customer_id, pk__gt=locked.pk)
        .order_by("pk")
        .first()
    )
    locked.cancelled_at = timezone.now()
    locked.cancelled_by = user
    locked.cancel_reason = reason
    locked.save(update_fields=["cancelled_at", "cancelled_by", "cancel_reason"])
    car.status = Car.Status.AVAILABLE
    car.save(update_fields=["status"])
    if outcome.kind != CustomerAgentOutcome.STAYS:
        target = outcome.agent
        if customer.agent_id != (target.pk if target else None):
            customer.agent = target
            customer.save(update_fields=["agent"])
    _pass_on_remembered_agent(cancelled=locked, successor=successor)
    return locked


def _pass_on_remembered_agent(*, cancelled, successor):
    """Once a run of sales is cancelled, the customer must end with the agent from before the
    first of them. The next counting sale remembers the agent the cancelled one gave, so it takes
    over the cancelled one's earlier agent. Then cancelling it later goes back to that agent.
    Nothing is passed on from a sale that was not recorded, or to a sale that wasn't built on it.
    """
    if successor is None or not cancelled.previous_agent_recorded:
        return
    if not successor.previous_agent_recorded:
        return
    if successor.previous_agent_id != cancelled.given_agent_id:
        return
    # A queryset update, not save(), so only this field changes on the successor.
    Sale.objects.filter(pk=successor.pk).update(previous_agent=cancelled.previous_agent)
