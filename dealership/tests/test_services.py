from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from dealership.models import Agent, Car, Customer, Manager, Sale
from dealership.services import create_sale
from dealership.tests.test_models import make_car


class CreateSaleServiceTests(TestCase):
    def setUp(self):
        manager = Manager.objects.create(name="Maria Santos")
        self.agent = Agent.objects.create(manager=manager, name="Juan Dela Cruz")
        self.customer = Customer.objects.create(name="Carlo Ramos", agent=self.agent)
        self.car = make_car()
        self.car.agents.add(self.agent)

    def test_create_sale_marks_car_sold(self):
        sold_at = timezone.now() - timedelta(days=7)
        sale = create_sale(
            car=self.car,
            customer=self.customer,
            agent=self.agent,
            sale_price=Decimal("1300000.00"),
            sold_at=sold_at,
        )
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.SOLD)
        self.assertEqual(sale.sale_price, Decimal("1300000.00"))
        self.assertEqual(sale.sold_at, sold_at)
        self.assertEqual(Sale.objects.count(), 1)

    def test_create_sale_assigns_selling_agent_to_customer(self):
        customer = Customer.objects.create(name="Liza Mercado")
        create_sale(
            car=self.car,
            customer=customer,
            agent=self.agent,
            sale_price=Decimal("1300000.00"),
        )
        customer.refresh_from_db()
        self.assertEqual(customer.agent, self.agent)

    def test_cannot_sell_sold_car(self):
        create_sale(
            car=self.car,
            customer=self.customer,
            agent=self.agent,
            sale_price=Decimal("1300000.00"),
        )
        with self.assertRaises(ValidationError):
            create_sale(
                car=self.car,
                customer=self.customer,
                agent=self.agent,
                sale_price=Decimal("1300000.00"),
            )
        self.assertEqual(Sale.objects.count(), 1)

    def test_invalid_price_leaves_car_available(self):
        with self.assertRaises(ValidationError):
            create_sale(
                car=self.car,
                customer=self.customer,
                agent=self.agent,
                sale_price=Decimal("-5.00"),
            )
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.AVAILABLE)
        self.assertEqual(Sale.objects.count(), 0)

    def sell(self, price="1300000.00"):
        return create_sale(
            car=self.car,
            customer=self.customer,
            agent=self.agent,
            sale_price=Decimal(price),
        )

    def test_unassigned_agent_cannot_sell(self):
        self.car.agents.remove(self.agent)
        with self.assertRaises(ValidationError) as error:
            self.sell()
        self.assertIn("agent", error.exception.message_dict)
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.AVAILABLE)
        self.assertEqual(Sale.objects.count(), 0)

    def test_can_sell_above_list_price(self):
        sale = self.sell(price=str(self.car.price + Decimal("1.00")))
        self.assertGreater(sale.sale_price, self.car.price)

    def test_future_sale_date_is_rejected_and_car_stays_available(self):
        with self.assertRaises(ValidationError) as error:
            create_sale(
                car=self.car,
                customer=self.customer,
                agent=self.agent,
                sale_price=Decimal("1300000.00"),
                sold_at=timezone.now() + timedelta(days=1),
            )
        self.assertIn("sold_at", error.exception.message_dict)
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.AVAILABLE)
        self.assertEqual(Sale.objects.count(), 0)

    def test_inactive_agent_is_rejected_even_when_assigned_to_car(self):
        self.agent.is_active = False
        self.agent.save(update_fields=["is_active"])
        self.assertIn(self.agent, self.car.agents.all())
        with self.assertRaises(ValidationError) as error:
            self.sell()
        self.assertIn("agent", error.exception.message_dict)
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.AVAILABLE)
        self.assertEqual(Sale.objects.count(), 0)

    def test_existing_sale_stays_valid_after_agent_is_unassigned(self):
        sale = self.sell()
        self.car.agents.remove(self.agent)
        sale.full_clean()
