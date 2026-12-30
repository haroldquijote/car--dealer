from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.test import TestCase
from django.utils import timezone

from dealership.models import Agent, Car, CarPhoto, Customer, Manager, Sale


def make_car(**overrides):
    data = {
        "vin": "JTDB0000000000001",
        "make": "Toyota",
        "model": "Corolla Altis",
        "year": 2024,
        "price": Decimal("1350000.00"),
    }
    data.update(overrides)
    return Car.objects.create(**data)


class RelationshipTests(TestCase):
    def setUp(self):
        self.manager = Manager.objects.create(name="Maria Santos")
        self.agent = Agent.objects.create(manager=self.manager, name="Juan Dela Cruz")

    def test_manager_has_many_agents(self):
        other = Agent.objects.create(manager=self.manager, name="Ana Reyes")
        self.assertEqual(set(self.manager.agents.all()), {self.agent, other})
        self.assertEqual(self.agent.manager, self.manager)

    def test_manager_delete_is_protected_by_agents(self):
        with self.assertRaises(ProtectedError):
            self.manager.delete()

    def test_customer_agent_optional_and_set_null_on_delete(self):
        customer = Customer.objects.create(name="Carlo Ramos")
        self.assertIsNone(customer.agent)

        customer.agent = self.agent
        customer.save()
        self.assertEqual(list(self.agent.customers.all()), [customer])

        self.agent.delete()
        customer.refresh_from_db()
        self.assertIsNone(customer.agent)

    def test_car_agents_many_to_many(self):
        car = make_car()
        other_agent = Agent.objects.create(manager=self.manager, name="Ana Reyes")
        car.agents.add(self.agent, other_agent)
        self.assertEqual(set(car.agents.all()), {self.agent, other_agent})
        self.assertEqual(set(self.agent.cars.all()), {car})
        self.assertEqual(set(other_agent.cars.all()), {car})


class CarTests(TestCase):
    def test_defaults(self):
        car = make_car()
        self.assertEqual(car.status, Car.Status.AVAILABLE)
        self.assertEqual(car.mileage, 0)

    def test_vin_is_unique(self):
        make_car()
        with self.assertRaises(IntegrityError), transaction.atomic():
            make_car()

    def test_price_must_be_non_negative(self):
        car = Car(
            vin="JTDB0000000000002",
            make="Toyota",
            model="Corolla Altis",
            year=2024,
            price=Decimal("-1.00"),
        )
        with self.assertRaises(ValidationError):
            car.full_clean()
        with self.assertRaises(IntegrityError), transaction.atomic():
            car.save()


class CarPhotoTests(TestCase):
    def setUp(self):
        self.car = make_car()

    def test_only_one_primary_photo_per_car(self):
        CarPhoto.objects.create(car=self.car, image="cars/a.jpg", is_primary=True)
        with self.assertRaises(IntegrityError), transaction.atomic():
            CarPhoto.objects.create(car=self.car, image="cars/b.jpg", is_primary=True)

    def test_secondary_photos_allowed_and_ordering(self):
        secondary = CarPhoto.objects.create(
            car=self.car,
            image="cars/secondary.jpg",
            is_primary=False,
            position=1,
        )
        primary = CarPhoto.objects.create(
            car=self.car,
            image="cars/primary.jpg",
            is_primary=True,
            position=5,
        )
        self.assertEqual(list(self.car.photos.all()), [primary, secondary])

    def test_deleting_car_cascades_photos(self):
        CarPhoto.objects.create(car=self.car, image="cars/a.jpg")
        self.car.delete()
        self.assertEqual(CarPhoto.objects.count(), 0)


class SaleTests(TestCase):
    def setUp(self):
        manager = Manager.objects.create(name="Maria Santos")
        self.agent = Agent.objects.create(manager=manager, name="Juan Dela Cruz")
        self.customer = Customer.objects.create(name="Carlo Ramos", agent=self.agent)
        self.car = make_car()
        self.car.agents.add(self.agent)

    def make_sale(self, **overrides):
        data = {
            "car": self.car,
            "customer": self.customer,
            "agent": self.agent,
            "sale_price": Decimal("1300000.00"),
        }
        data.update(overrides)
        sale = Sale(**data)
        sale.full_clean()
        sale.save()
        return sale

    def test_creating_sale_marks_car_sold(self):
        sale = self.make_sale()
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.SOLD)
        self.assertEqual(sale.car, self.car)
        self.assertEqual(self.customer.sales.count(), 1)
        self.assertEqual(self.agent.sales.count(), 1)

    def test_creating_sale_assigns_selling_agent_to_customer(self):
        other_agent = Agent.objects.create(manager=self.agent.manager, name="Ana Reyes")
        self.customer.agent = other_agent
        self.customer.save()
        self.make_sale()
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.agent, self.agent)

    def test_creating_sale_assigns_agent_to_unassigned_customer(self):
        customer = Customer.objects.create(name="Liza Mercado")
        self.make_sale(customer=customer)
        customer.refresh_from_db()
        self.assertEqual(customer.agent, self.agent)

    def test_first_sale_on_reserved_car_marks_it_sold(self):
        self.car.status = Car.Status.RESERVED
        self.car.save(update_fields=["status"])
        self.make_sale()
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.SOLD)

    def test_cannot_sell_car_already_marked_sold(self):
        self.car.status = Car.Status.SOLD
        self.car.save(update_fields=["status"])
        sale = Sale(
            car=self.car,
            customer=self.customer,
            agent=self.agent,
            sale_price=Decimal("1.00"),
        )
        with self.assertRaises(ValidationError):
            sale.full_clean()
        with self.assertRaises(ValidationError):
            sale.save()
        self.assertEqual(Sale.objects.count(), 0)

    def test_only_one_sale_per_car(self):
        self.make_sale()
        other_customer = Customer.objects.create(name="Ana Reyes", agent=self.agent)
        second = Sale(
            car=self.car,
            customer=other_customer,
            agent=self.agent,
            sale_price=Decimal("1.00"),
        )
        with self.assertRaises(ValidationError):
            second.full_clean()
        with self.assertRaises((ValidationError, IntegrityError)), transaction.atomic():
            second.save()

    def test_sale_price_must_be_positive(self):
        sale = Sale(
            car=self.car,
            customer=self.customer,
            agent=self.agent,
            sale_price=Decimal("0.00"),
        )
        with self.assertRaises(ValidationError):
            sale.full_clean()

    def test_protect_related_records(self):
        self.make_sale()
        with self.assertRaises(ProtectedError):
            self.car.delete()
        with self.assertRaises(ProtectedError):
            self.customer.delete()
        with self.assertRaises(ProtectedError):
            self.agent.delete()

    def deactivate_agent(self):
        self.agent.is_active = False
        self.agent.save(update_fields=["is_active"])

    def test_sale_dated_in_the_future_is_rejected(self):
        sale = Sale(
            car=self.car,
            customer=self.customer,
            agent=self.agent,
            sale_price=Decimal("1300000.00"),
            sold_at=timezone.now() + timedelta(days=1),
        )
        with self.assertRaises(ValidationError) as error:
            sale.full_clean()
        self.assertIn("sold_at", error.exception.message_dict)
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.AVAILABLE)
        self.assertEqual(Sale.objects.count(), 0)

    def test_sale_at_current_time_is_accepted(self):
        sale = self.make_sale(sold_at=timezone.now())
        self.assertEqual(Sale.objects.get(), sale)

    def test_sale_in_the_past_is_accepted(self):
        sale = self.make_sale(sold_at=timezone.now() - timedelta(days=400))
        self.assertEqual(Sale.objects.get(), sale)

    def test_existing_sale_cannot_be_moved_into_the_future(self):
        sale = self.make_sale()
        sale.sold_at = timezone.now() + timedelta(days=1)
        with self.assertRaises(ValidationError) as error:
            sale.full_clean()
        self.assertIn("sold_at", error.exception.message_dict)

    def test_inactive_agent_cannot_record_a_new_sale(self):
        self.deactivate_agent()
        sale = Sale(
            car=self.car,
            customer=self.customer,
            agent=self.agent,
            sale_price=Decimal("1300000.00"),
        )
        with self.assertRaises(ValidationError) as error:
            sale.full_clean()
        self.assertIn("agent", error.exception.message_dict)
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.AVAILABLE)
        self.assertEqual(Sale.objects.count(), 0)

    def test_old_sale_by_now_inactive_agent_still_saves(self):
        sale = self.make_sale()
        self.deactivate_agent()
        sale.sale_price = Decimal("1250000.00")
        sale.full_clean()
        sale.save()
        sale.refresh_from_db()
        self.assertEqual(sale.sale_price, Decimal("1250000.00"))
