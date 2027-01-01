from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import dateformat, timezone

# is_manager is defined once, in access.py. It is imported here so existing callers still work.
from .access import MANAGERS_GROUP, can_extend, can_release, can_reserve, is_manager  # noqa: F401
from .models import (
    RESERVED_FOR_OTHER_MESSAGE,
    Agent,
    Car,
    Customer,
    CustomerAgentOutcome,
    Reservation,
    Sale,
    close_lapsed_reservations,
    new_reservation_end_date,
)

RESERVE_REFUSED = "You cannot reserve this car for this customer."
SOLD_CAR_MESSAGE = "This car is already marked as sold."
SAME_CUSTOMER_MESSAGE = "This car is already reserved for this customer."
REBOOK_MESSAGE = (
    "This car was reserved for this customer before. Ask a manager to reserve it again."
)
EXTEND_ENDED_MESSAGE = "This reservation has ended, so it cannot be extended."
RELEASE_ENDED_MESSAGE = "This reservation has already ended. Nothing was changed."


@transaction.atomic
def create_sale(*, car, customer, agent, sale_price, sold_at=None, user=None):
    # Lock the car row first, so a car edit running at the same time can't overwrite this sale.
    car = Car.objects.select_for_update().get(pk=car.pk)
    sale = Sale(car=car, customer=customer, agent=agent, sale_price=sale_price)
    # The login recording the sale; it is recorded on a hold this sale ends. None for no login.
    sale.recorded_by = user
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


@transaction.atomic
def reserve_car(*, car, customer, agent, user):
    """Hold `car` for `customer` for RESERVATION_DAYS days, under `agent`.

    Lock order: the car row, then the customer row, then the car's holds. The checks run on the
    locked rows, so two people reserving at once, or a reservation and a sale, give one result.
    """
    car = Car.objects.select_for_update().get(pk=car.pk)
    customer = Customer.objects.select_for_update().get(pk=customer.pk)
    agent = Agent.objects.get(pk=agent.pk)
    if not can_reserve(user, car, customer, agent):
        raise PermissionDenied(RESERVE_REFUSED)
    if car.status == Car.Status.SOLD or Sale.objects.active().filter(car_id=car.pk).exists():
        raise ValidationError(SOLD_CAR_MESSAGE)
    # A hold that has lapsed is closed first, so it is not taken for an open one.
    close_lapsed_reservations(car)
    held = (
        Reservation.objects.select_for_update().filter(car_id=car.pk, ended_at__isnull=True).first()
    )
    if held is not None:
        if held.customer_id == customer.pk:
            raise ValidationError(SAME_CUSTOMER_MESSAGE)
        raise ValidationError(RESERVED_FOR_OTHER_MESSAGE)
    # After a release or an end date, only a manager holds this car for this customer again.
    ended_before = Reservation.objects.filter(
        car_id=car.pk,
        customer_id=customer.pk,
        ended_how__in=[Reservation.EndedHow.RELEASED, Reservation.EndedHow.EXPIRED],
    )
    if not is_manager(user) and ended_before.exists():
        raise ValidationError(REBOOK_MESSAGE)
    return Reservation.objects.create(
        car=car,
        customer=customer,
        agent=agent,
        made_by=user,
        end_date=new_reservation_end_date(),
    )


@transaction.atomic
def extend_reservation(*, reservation, end_date, user):
    """Move the last day of a current reservation to a later date. Managers only."""
    if not can_extend(user):
        raise PermissionDenied("Only managers can extend a reservation.")
    car_id, customer_id = Reservation.objects.values_list("car_id", "customer_id").get(
        pk=reservation.pk
    )
    Car.objects.select_for_update().get(pk=car_id)
    Customer.objects.select_for_update().get(pk=customer_id)
    locked = Reservation.objects.select_for_update().get(pk=reservation.pk)
    if not locked.is_current:
        raise ValidationError(EXTEND_ENDED_MESSAGE)
    if end_date is None or end_date <= locked.end_date:
        raise ValidationError(
            {
                "end_date": "The new end date must be after "
                f"{dateformat.format(locked.end_date, 'M j, Y')}."
            }
        )
    locked.end_date = end_date
    locked.save(update_fields=["end_date"])
    return locked


@transaction.atomic
def release_reservation(*, reservation, user):
    """End a current reservation early, by a manager, or by the agent it is under."""
    car_id, customer_id = Reservation.objects.values_list("car_id", "customer_id").get(
        pk=reservation.pk
    )
    Car.objects.select_for_update().get(pk=car_id)
    Customer.objects.select_for_update().get(pk=customer_id)
    locked = Reservation.objects.select_for_update().get(pk=reservation.pk)
    if not can_release(user, locked):
        raise PermissionDenied("You cannot release this reservation.")
    if not locked.is_current:
        raise ValidationError(RELEASE_ENDED_MESSAGE)
    locked.ended_at = timezone.now()
    locked.ended_how = Reservation.EndedHow.RELEASED
    locked.ended_by = user
    locked.save(update_fields=["ended_at", "ended_how", "ended_by"])
    return locked
