from django.db import transaction

from .models import Car, Sale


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
