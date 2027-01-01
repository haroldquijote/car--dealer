from datetime import UTC, datetime, timedelta
from decimal import Decimal

from django.conf import settings
from django.test import TestCase
from django.utils import timezone

from dealership.forms import CarForm, CarPhotoFormSet, CustomerForm, SaleForm
from dealership.models import Agent, Car, CarPhoto, Customer, Manager

from .helpers import TempMediaMixin, formset_management, make_image, make_login


class SaleFormTests(TestCase):
    def setUp(self):
        self.login_manager = make_login("maria-login", manager=True)
        self.manager = Manager.objects.create(name="Maria Santos")
        self.agent = Agent.objects.create(manager=self.manager, name="Juan Dela Cruz")
        self.other_agent = Agent.objects.create(manager=self.manager, name="Ana Reyes")
        self.customer = Customer.objects.create(name="Carlo Ramos", agent=self.agent)
        self.car = Car.objects.create(
            vin="JTDB0000000000201",
            make="Toyota",
            model="Corolla Altis",
            year=2024,
            price=Decimal("1350000.00"),
        )
        self.car.agents.add(self.agent)

    def data(self, **overrides):
        data = {
            "car": str(self.car.pk),
            "customer": str(self.customer.pk),
            "agent": str(self.agent.pk),
            "sale_price": "1300000.00",
            "sold_at": "2026-01-15T10:30",
        }
        data.update(overrides)
        return data

    def test_valid_sale_data(self):
        form = SaleForm(user=self.login_manager, data=self.data())
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["car"], self.car)
        self.assertEqual(form.cleaned_data["customer"], self.customer)
        self.assertEqual(form.cleaned_data["agent"], self.agent)
        self.assertEqual(form.cleaned_data["sale_price"], Decimal("1300000.00"))
        sold_at = timezone.localtime(form.cleaned_data["sold_at"])
        self.assertEqual(sold_at.strftime("%Y-%m-%dT%H:%M"), "2026-01-15T10:30")

    def test_agent_must_be_allowed_to_sell_car(self):
        form = SaleForm(user=self.login_manager, data=self.data(agent=str(self.other_agent.pk)))
        self.assertFalse(form.is_valid())
        self.assertIn("agent", form.errors)
        self.assertIn("not allowed to sell", form.errors["agent"][0])

    def test_sold_car_is_not_selectable(self):
        self.car.status = Car.Status.SOLD
        self.car.save(update_fields=["status"])
        form = SaleForm(user=self.login_manager)
        self.assertNotIn(self.car, form.fields["car"].queryset)

    def test_reserved_car_is_selectable(self):
        self.car.status = Car.Status.RESERVED
        self.car.save(update_fields=["status"])
        form = SaleForm(user=self.login_manager)
        self.assertIn(self.car, form.fields["car"].queryset)

    def test_sold_car_post_is_rejected(self):
        self.car.status = Car.Status.SOLD
        self.car.save(update_fields=["status"])
        form = SaleForm(user=self.login_manager, data=self.data())
        self.assertFalse(form.is_valid())
        self.assertIn("car", form.errors)

    def test_zero_price_is_rejected(self):
        form = SaleForm(user=self.login_manager, data=self.data(sale_price="0.00"))
        self.assertFalse(form.is_valid())
        self.assertIn("sale_price", form.errors)
        self.assertEqual(form.errors["sale_price"], ["Sale price must be greater than zero."])

    def test_typed_sale_time_is_read_as_manila_time(self):
        self.assertEqual(settings.TIME_ZONE, "Asia/Manila")
        form = SaleForm(user=self.login_manager, data=self.data(sold_at="2026-01-15T14:00"))
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["sold_at"], datetime(2026, 1, 15, 6, 0, tzinfo=UTC))

    def test_sale_at_current_local_time_is_accepted(self):
        now_local = timezone.localtime(timezone.now()).strftime("%Y-%m-%dT%H:%M")
        form = SaleForm(user=self.login_manager, data=self.data(sold_at=now_local))
        self.assertTrue(form.is_valid(), form.errors)

    def test_sale_dated_tomorrow_is_rejected_on_sold_at(self):
        tomorrow = timezone.localtime(timezone.now() + timedelta(days=1))
        form = SaleForm(
            user=self.login_manager, data=self.data(sold_at=tomorrow.strftime("%Y-%m-%dT%H:%M"))
        )
        self.assertFalse(form.is_valid())
        self.assertIn("sold_at", form.errors)

    def test_inactive_agents_are_not_offered(self):
        self.other_agent.is_active = False
        self.other_agent.save(update_fields=["is_active"])
        form = SaleForm(user=self.login_manager)
        self.assertIn(self.agent, form.fields["agent"].queryset)
        self.assertNotIn(self.other_agent, form.fields["agent"].queryset)

    def test_inactive_agent_post_is_rejected_on_agent(self):
        self.agent.is_active = False
        self.agent.save(update_fields=["is_active"])
        form = SaleForm(user=self.login_manager, data=self.data())
        self.assertFalse(form.is_valid())
        self.assertIn("agent", form.errors)


class AgentChoicesTests(TestCase):
    def setUp(self):
        self.login_manager = make_login("maria-login", manager=True)
        manager = Manager.objects.create(name="Maria Santos")
        self.active = Agent.objects.create(manager=manager, name="Juan Dela Cruz")
        self.retired = Agent.objects.create(manager=manager, name="Ana Reyes", is_active=False)
        self.left = Agent.objects.create(manager=manager, name="Rico Lim", is_active=False)
        self.car = Car.objects.create(
            vin="JTDB0000000000203",
            make="Toyota",
            model="Corolla Altis",
            year=2024,
            price=Decimal("1350000.00"),
        )
        self.car.agents.add(self.retired)
        self.customer = Customer.objects.create(name="Carlo Ramos", agent=self.retired)

    def car_data(self, agents):
        return {
            "vin": self.car.vin,
            "make": "Toyota",
            "model": "Corolla Altis",
            "year": "2024",
            "price": "1350000.00",
            "color": "",
            "mileage": "0",
            "status": Car.Status.AVAILABLE,
            "description": "",
            "agents": [str(agent.pk) for agent in agents],
        }

    def test_car_form_offers_active_agents_and_the_cars_own_inactive_agent(self):
        queryset = CarForm(instance=self.car).fields["agents"].queryset
        self.assertIn(self.active, queryset)
        self.assertIn(self.retired, queryset)
        self.assertNotIn(self.left, queryset)

    def test_car_form_keeps_existing_inactive_agent_on_save(self):
        form = CarForm(self.car_data([self.active, self.retired]), instance=self.car)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.assertEqual(set(self.car.agents.all()), {self.active, self.retired})

    def test_car_form_rejects_newly_added_inactive_agent(self):
        form = CarForm(self.car_data([self.left]), instance=self.car)
        self.assertFalse(form.is_valid())
        self.assertIn("agents", form.errors)

    def add_second_car(self):
        other_car = Car.objects.create(
            vin="JTDB0000000000205",
            make="Honda",
            model="Civic",
            year=2024,
            price=Decimal("1200000.00"),
        )
        other_car.agents.add(self.active)
        return other_car

    def test_car_form_lists_each_agent_once_when_agent_has_several_cars(self):
        self.add_second_car()
        self.car.agents.add(self.active)
        pks = [agent.pk for agent in CarForm(instance=self.car).fields["agents"].queryset]
        self.assertEqual(len(pks), len(set(pks)))
        self.assertIn(self.active.pk, pks)
        self.assertIn(self.retired.pk, pks)
        self.assertNotIn(self.left.pk, pks)

    def test_unticking_agent_with_several_cars_removes_only_this_car(self):
        other_car = self.add_second_car()
        self.car.agents.add(self.active)
        form = CarForm(self.car_data([self.retired]), instance=self.car)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.assertEqual(set(self.car.agents.all()), {self.retired})
        self.assertEqual(set(other_car.agents.all()), {self.active})

    def test_customer_form_offers_active_agents_and_the_customers_own_inactive_agent(self):
        queryset = (
            CustomerForm(instance=self.customer, user=self.login_manager).fields["agent"].queryset
        )
        self.assertIn(self.active, queryset)
        self.assertIn(self.retired, queryset)
        self.assertNotIn(self.left, queryset)

    def test_customer_form_keeps_existing_inactive_agent_on_save(self):
        form = CustomerForm(
            {"name": "Carlo Ramos", "agent": str(self.retired.pk)},
            instance=self.customer,
            user=self.login_manager,
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.agent, self.retired)

    def test_customer_form_rejects_newly_assigned_inactive_agent(self):
        form = CustomerForm(
            {"name": "Carlo Ramos", "agent": str(self.left.pk)},
            instance=self.customer,
            user=self.login_manager,
        )
        self.assertFalse(form.is_valid())
        self.assertIn("agent", form.errors)


class CarPhotoFormSetTests(TempMediaMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.car = Car.objects.create(
            vin="JTDB0000000000202",
            make="Toyota",
            model="Corolla Altis",
            year=2024,
            price=Decimal("1350000.00"),
        )

    def make_formset(self, photos):
        data = formset_management("photos", total=len(photos))
        files = {}
        for index, photo in enumerate(photos):
            files[f"photos-{index}-image"] = make_image(f"car-{index}.jpg")
            data[f"photos-{index}-is_primary"] = "on" if photo.get("is_primary") else ""
            data[f"photos-{index}-caption"] = photo.get("caption", "")
            data[f"photos-{index}-position"] = str(photo.get("position", index))
        return CarPhotoFormSet(data, files, instance=self.car, prefix="photos")

    def test_single_primary_photo_is_valid(self):
        formset = self.make_formset([{"is_primary": True, "caption": "Front"}])
        self.assertTrue(formset.is_valid(), formset.errors)
        saved = formset.save()
        self.assertEqual(len(saved), 1)
        photo = saved[0]
        self.assertEqual(photo.car, self.car)
        self.assertTrue(photo.is_primary)
        self.assertEqual(photo.caption, "Front")
        self.assertTrue(photo.image.name.startswith("cars/"))

    def test_two_primary_photos_rejected(self):
        formset = self.make_formset([{"is_primary": True}, {"is_primary": True}])
        self.assertFalse(formset.is_valid())
        self.assertIn(
            "Only one photo per car can be marked as primary.",
            formset.non_form_errors(),
        )
        self.assertEqual(CarPhoto.objects.count(), 0)

    def test_photo_without_image_is_rejected(self):
        data = formset_management("photos", total=1)
        data["photos-0-position"] = "0"
        data["photos-0-caption"] = "Missing image"
        formset = CarPhotoFormSet(data, {}, instance=self.car, prefix="photos")
        self.assertFalse(formset.is_valid())
        self.assertIn("image", formset.errors[0])
