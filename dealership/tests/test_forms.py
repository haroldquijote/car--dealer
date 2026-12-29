from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from dealership.forms import CarPhotoFormSet, SaleForm
from dealership.models import Agent, Car, CarPhoto, Customer, Manager

from .helpers import TempMediaMixin, formset_management, make_image


class SaleFormTests(TestCase):
    def setUp(self):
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
        form = SaleForm(self.data())
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["car"], self.car)
        self.assertEqual(form.cleaned_data["customer"], self.customer)
        self.assertEqual(form.cleaned_data["agent"], self.agent)
        self.assertEqual(form.cleaned_data["sale_price"], Decimal("1300000.00"))
        sold_at = timezone.localtime(form.cleaned_data["sold_at"])
        self.assertEqual(sold_at.strftime("%Y-%m-%dT%H:%M"), "2026-01-15T10:30")

    def test_agent_must_be_allowed_to_sell_car(self):
        form = SaleForm(self.data(agent=str(self.other_agent.pk)))
        self.assertFalse(form.is_valid())
        self.assertIn("agent", form.errors)
        self.assertIn("not allowed to sell", form.errors["agent"][0])

    def test_sold_car_is_not_selectable(self):
        self.car.status = Car.Status.SOLD
        self.car.save(update_fields=["status"])
        form = SaleForm()
        self.assertNotIn(self.car, form.fields["car"].queryset)

    def test_reserved_car_is_selectable(self):
        self.car.status = Car.Status.RESERVED
        self.car.save(update_fields=["status"])
        form = SaleForm()
        self.assertIn(self.car, form.fields["car"].queryset)

    def test_sold_car_post_is_rejected(self):
        self.car.status = Car.Status.SOLD
        self.car.save(update_fields=["status"])
        form = SaleForm(self.data())
        self.assertFalse(form.is_valid())
        self.assertIn("car", form.errors)

    def test_zero_price_is_rejected(self):
        form = SaleForm(self.data(sale_price="0.00"))
        self.assertFalse(form.is_valid())
        self.assertIn("sale_price", form.errors)
        self.assertEqual(form.errors["sale_price"], ["Sale price must be greater than zero."])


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
