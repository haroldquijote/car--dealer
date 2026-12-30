from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from dealership.models import Agent, Car, Customer, Manager, Sale
from dealership.services import create_sale

from .test_sale_cancel import make_user

SOLD_MESSAGE = "This car is already marked as sold."


class DoubleSaleFixtureMixin:
    def setUp(self):
        super().setUp()
        manager = Manager.objects.create(name="Maria Santos")
        self.agent = Agent.objects.create(manager=manager, name="Juan Dela Cruz")
        self.other_agent = Agent.objects.create(manager=manager, name="Liza Mercado")
        self.customer = Customer.objects.create(name="Carlo Ramos", agent=self.other_agent)
        self.buyer = Customer.objects.create(name="Paolo Reyes")
        self.car = Car.objects.create(
            vin="JTDB0000000000701",
            make="Toyota",
            model="Corolla",
            year=2024,
            price=Decimal("1350000.00"),
        )
        self.car.agents.add(self.agent, self.other_agent)
        self.owner = make_user("owner", superuser=True)
        self.client.force_login(self.owner)

    def sold_at_text(self):
        return (timezone.localtime() - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")

    def sale_form_data(self, **overrides):
        data = {
            "car": str(self.car.pk),
            "customer": str(self.customer.pk),
            "agent": str(self.agent.pk),
            "sale_price": "1250000.00",
            "sold_at": self.sold_at_text(),
        }
        data.update(overrides)
        return data

    def admin_add_data(self, **overrides):
        sold_at = timezone.localtime() - timedelta(hours=1)
        data = {
            "car": str(self.car.pk),
            "customer": str(self.customer.pk),
            "agent": str(self.agent.pk),
            "sale_price": "1250000.00",
            "sold_at_0": sold_at.strftime("%Y-%m-%d"),
            "sold_at_1": sold_at.strftime("%H:%M:%S"),
        }
        data.update(overrides)
        return data

    def sold_by_someone_else_first(self):
        """Simulate another person's sale committing between form validation and the save."""
        real = create_sale

        def racing(**kwargs):
            real(
                car=kwargs["car"],
                customer=self.buyer,
                agent=self.agent,
                sale_price=Decimal("1200000.00"),
            )
            return real(**kwargs)

        return mock.patch("dealership.views.create_sale", side_effect=racing)


class SaleFormDoubleSaleTests(DoubleSaleFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("dealership:sale_create")

    def test_second_sale_of_the_car_shows_a_form_error_and_keeps_the_typed_values(self):
        with self.sold_by_someone_else_first():
            response = self.client.post(self.url, self.sale_form_data())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["form"].errors["car"], [SOLD_MESSAGE])
        self.assertContains(response, SOLD_MESSAGE)
        # Typed values are kept on the redisplayed form.
        self.assertContains(response, 'value="1250000.00"')
        self.assertContains(response, f'value="{self.customer.pk}" selected')
        self.assertContains(response, f'value="{self.agent.pk}" selected')

    def test_second_sale_leaves_one_sale_and_the_customer_unchanged(self):
        with self.sold_by_someone_else_first():
            self.client.post(self.url, self.sale_form_data())
        self.assertEqual(Sale.objects.count(), 1)
        sale = Sale.objects.get()
        self.assertEqual(sale.customer, self.buyer)
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.agent, self.other_agent)

    def test_other_validation_error_from_the_service_shows_on_its_field(self):
        def deactivating(**kwargs):
            Agent.objects.filter(pk=self.agent.pk).update(is_active=False)
            return create_sale(**kwargs)

        with mock.patch("dealership.views.create_sale", side_effect=deactivating):
            response = self.client.post(self.url, self.sale_form_data())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context["form"].errors["agent"],
            ["This agent is inactive and cannot record sales."],
        )
        self.assertEqual(Sale.objects.count(), 0)

    def test_unrelated_errors_are_not_swallowed(self):
        with mock.patch("dealership.views.create_sale", side_effect=RuntimeError("boom")):
            with self.assertRaisesMessage(RuntimeError, "boom"):
                self.client.post(self.url, self.sale_form_data())
        self.assertEqual(Sale.objects.count(), 0)


class AdminAddDoubleSaleTests(DoubleSaleFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("admin:dealership_sale_add")

    def test_admin_add_of_a_sold_car_shows_a_form_error_not_a_server_error(self):
        create_sale(
            car=self.car, customer=self.buyer, agent=self.agent, sale_price=Decimal("1200000.00")
        )
        response = self.client.post(self.url, self.admin_add_data())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["adminform"].form.errors["car"], [SOLD_MESSAGE])
        self.assertContains(response, 'value="1250000.00"')
        self.assertEqual(Sale.objects.count(), 1)
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.agent, self.other_agent)

    def test_missing_malformed_or_unknown_car_id_is_a_normal_form_error(self):
        for car in ["", "abc", "1.5", "-3", "424242", "99999999999999999999999"]:
            with self.subTest(car=car):
                response = self.client.post(self.url, self.admin_add_data(car=car))
                self.assertEqual(response.status_code, 200)
                errors = response.context["adminform"].form.errors["car"]
                self.assertNotIn(SOLD_MESSAGE, errors)
                self.assertContains(response, 'value="1250000.00"')
        self.assertEqual(Sale.objects.count(), 0)

    def test_admin_add_records_the_previous_agent(self):
        response = self.client.post(self.url, self.admin_add_data())
        self.assertEqual(response.status_code, 302)
        sale = Sale.objects.get()
        self.assertEqual(sale.previous_agent, self.other_agent)
        self.assertTrue(sale.previous_agent_recorded)


class SoldCarChoiceTests(DoubleSaleFixtureMixin, TestCase):
    """The app form, when the car was sold before the post, or the id is unknown or malformed."""

    def setUp(self):
        super().setUp()
        self.url = reverse("dealership:sale_create")

    def test_car_sold_just_before_the_post_shows_the_sold_message_and_keeps_typed_values(self):
        create_sale(
            car=self.car, customer=self.buyer, agent=self.agent, sale_price=Decimal("1200000.00")
        )
        response = self.client.post(self.url, self.sale_form_data())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["form"].errors["car"], [SOLD_MESSAGE])
        self.assertContains(response, SOLD_MESSAGE)
        self.assertContains(response, 'value="1250000.00"')
        self.assertContains(response, f'value="{self.customer.pk}" selected')
        self.assertEqual(Sale.objects.count(), 1)
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.agent, self.other_agent)

    def test_unknown_or_malformed_car_id_keeps_the_normal_message(self):
        for car in ["", "abc", "1.5", "-3", "424242", "99999999999999999999999"]:
            with self.subTest(car=car):
                response = self.client.post(self.url, self.sale_form_data(car=car))
                self.assertEqual(response.status_code, 200)
                errors = response.context["form"].errors["car"]
                self.assertNotIn(SOLD_MESSAGE, errors)
                self.assertContains(response, 'value="1250000.00"')
        self.assertEqual(Sale.objects.count(), 0)

    def test_unknown_car_id_says_it_is_not_a_valid_choice(self):
        response = self.client.post(self.url, self.sale_form_data(car="424242"))
        self.assertIn("Select a valid choice", " ".join(response.context["form"].errors["car"]))
