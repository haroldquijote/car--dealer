from datetime import UTC, datetime, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from dealership.formatting import when as format_when
from dealership.models import Agent, Car, Customer, Manager, Sale
from dealership.services import create_sale

from .helpers import formset_management


class SaleChecksViewTests(TestCase):
    def setUp(self):
        manager = Manager.objects.create(name="Maria Santos")
        self.agent = Agent.objects.create(manager=manager, name="Juan Dela Cruz")
        self.other_agent = Agent.objects.create(manager=manager, name="Ana Reyes")
        self.customer = Customer.objects.create(name="Carlo Ramos", agent=self.agent)
        self.car = Car.objects.create(
            vin="JTDB0000000000401",
            make="Toyota",
            model="Corolla Altis",
            year=2024,
            price=Decimal("1350000.00"),
        )
        self.car.agents.add(self.agent)
        self.user = get_user_model().objects.create_user("staff", password="pass12345")
        self.client.force_login(self.user)

    def sale_data(self, **overrides):
        data = {
            "car": str(self.car.pk),
            "customer": str(self.customer.pk),
            "agent": str(self.agent.pk),
            "sale_price": "1300000.00",
            "sold_at": "2026-01-15T14:00",
        }
        data.update(overrides)
        return data

    def deactivate(self, agent):
        agent.is_active = False
        agent.save(update_fields=["is_active"])

    def test_sale_at_current_local_time_is_accepted_and_shown_unchanged(self):
        local_now = timezone.localtime(timezone.now())
        response = self.client.post(
            reverse("dealership:sale_create"),
            self.sale_data(sold_at=local_now.strftime("%Y-%m-%dT%H:%M")),
        )
        sale = Sale.objects.get()
        self.assertRedirects(response, reverse("dealership:sale_detail", args=[sale.pk]))
        detail = self.client.get(reverse("dealership:sale_detail", args=[sale.pk]))
        self.assertContains(detail, format_when(local_now))

    def test_typed_afternoon_time_is_stored_and_shown_as_manila_time(self):
        response = self.client.post(reverse("dealership:sale_create"), self.sale_data())
        sale = Sale.objects.get()
        self.assertRedirects(response, reverse("dealership:sale_detail", args=[sale.pk]))
        self.assertEqual(sale.sold_at, datetime(2026, 1, 15, 6, 0, tzinfo=UTC))
        detail = self.client.get(reverse("dealership:sale_detail", args=[sale.pk]))
        self.assertContains(detail, "Jan 15, 2026, 2:00 PM")

    def test_sale_dated_tomorrow_is_rejected_and_car_stays_available(self):
        tomorrow = timezone.localtime(timezone.now() + timedelta(days=1))
        response = self.client.post(
            reverse("dealership:sale_create"),
            self.sale_data(sold_at=tomorrow.strftime("%Y-%m-%dT%H:%M")),
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("sold_at", response.context["form"].errors)
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.AVAILABLE)
        self.assertEqual(Sale.objects.count(), 0)

    def test_inactive_agent_is_not_offered_and_post_is_rejected(self):
        self.deactivate(self.agent)
        response = self.client.get(reverse("dealership:sale_create"))
        self.assertNotIn(self.agent, response.context["form"].fields["agent"].queryset)

        response = self.client.post(reverse("dealership:sale_create"), self.sale_data())
        self.assertEqual(response.status_code, 200)
        self.assertIn("agent", response.context["form"].errors)
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.AVAILABLE)
        self.assertEqual(Sale.objects.count(), 0)

    def test_car_edit_keeps_inactive_agent_and_saves(self):
        self.deactivate(self.other_agent)
        self.car.agents.add(self.other_agent)
        data = {
            "vin": self.car.vin,
            "make": "Toyota",
            "model": "Corolla Altis",
            "year": "2025",
            "price": "1350000.00",
            "color": "",
            "mileage": "0",
            "status": Car.Status.AVAILABLE,
            "description": "",
            "agents": [str(self.agent.pk), str(self.other_agent.pk)],
        }
        data.update(formset_management("photos", total=0))
        response = self.client.post(reverse("dealership:car_edit", args=[self.car.pk]), data)
        self.assertRedirects(response, reverse("dealership:car_detail", args=[self.car.pk]))
        self.car.refresh_from_db()
        self.assertEqual(self.car.year, 2025)
        self.assertEqual(set(self.car.agents.all()), {self.agent, self.other_agent})

    def test_customer_edit_keeps_inactive_agent_and_saves(self):
        self.deactivate(self.agent)
        response = self.client.post(
            reverse("dealership:customer_edit", args=[self.customer.pk]),
            {"name": "Carlo Ramos Jr", "agent": str(self.agent.pk)},
        )
        self.assertRedirects(
            response, reverse("dealership:customer_detail", args=[self.customer.pk])
        )
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.name, "Carlo Ramos Jr")
        self.assertEqual(self.customer.agent, self.agent)


class SaleAdminTests(TestCase):
    def setUp(self):
        manager = Manager.objects.create(name="Maria Santos")
        self.agent = Agent.objects.create(manager=manager, name="Juan Dela Cruz")
        self.customer = Customer.objects.create(name="Carlo Ramos", agent=self.agent)
        self.car = Car.objects.create(
            vin="JTDB0000000000402",
            make="Toyota",
            model="Corolla Altis",
            year=2024,
            price=Decimal("1350000.00"),
        )
        self.car.agents.add(self.agent)
        self.sale = create_sale(
            car=self.car,
            customer=self.customer,
            agent=self.agent,
            sale_price=Decimal("1300000.00"),
            sold_at=timezone.now() - timedelta(days=30),
        )

    def test_old_sale_by_inactive_agent_opens_and_saves_in_admin(self):
        self.agent.is_active = False
        self.agent.save(update_fields=["is_active"])
        admin_user = get_user_model().objects.create_superuser(
            "admin", "admin@example.com", "pass12345"
        )
        self.client.force_login(admin_user)
        url = reverse("admin:dealership_sale_change", args=[self.sale.pk])

        self.assertEqual(self.client.get(url).status_code, 200)

        sold_at = timezone.localtime(self.sale.sold_at)
        response = self.client.post(
            url,
            {
                "car": str(self.car.pk),
                "customer": str(self.customer.pk),
                "agent": str(self.agent.pk),
                "sale_price": "1250000.00",
                "sold_at_0": sold_at.strftime("%Y-%m-%d"),
                "sold_at_1": sold_at.strftime("%H:%M:%S"),
            },
        )
        self.assertEqual(response.status_code, 302)
        self.sale.refresh_from_db()
        self.assertEqual(self.sale.sale_price, Decimal("1250000.00"))
        self.assertEqual(self.sale.agent, self.agent)
