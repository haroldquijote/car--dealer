from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from dealership.forms import CarForm, CarPhotoFormSet, SaleForm
from dealership.models import Agent, Car, CarPhoto, Customer, Manager, Sale
from dealership.services import create_sale, reserve_car

from .helpers import TempMediaMixin, formset_management, make_image, make_login


class DealershipViewTestCase(TempMediaMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.manager = Manager.objects.create(name="Maria Santos")
        self.agent = Agent.objects.create(manager=self.manager, name="Juan Dela Cruz")
        self.other_agent = Agent.objects.create(manager=self.manager, name="Ana Reyes")
        self.customer = Customer.objects.create(name="Carlo Ramos", agent=self.agent)
        self.user = make_login("staff", manager=True)
        self.car = Car.objects.create(
            vin="JTDB0000000000301",
            make="Toyota",
            model="Corolla",
            year=2024,
            price=Decimal("1350000.00"),
        )
        self.car.agents.add(self.agent)
        self.client.force_login(self.user)

    def car_fields(self, **overrides):
        fields = {
            "vin": "JM3KFBCM0L0000302",
            "make": "Mazda",
            "model": "CX-5",
            "year": "2025",
            "price": "1500000.00",
            "color": "Red",
            "mileage": "100",
            "status": "available",
            "description": "",
            "agents": [str(self.agent.pk)],
        }
        fields.update(overrides)
        return fields

    def with_photos(self, fields, photos):
        data = dict(fields)
        data.update(formset_management("photos", total=len(photos)))
        for index, photo in enumerate(photos):
            data[f"photos-{index}-image"] = make_image(f"car-{index}.jpg")
            data[f"photos-{index}-is_primary"] = "on" if photo.get("is_primary") else ""
            data[f"photos-{index}-caption"] = photo.get("caption", "")
            data[f"photos-{index}-position"] = str(photo.get("position", index))
        return data


class LoginRequiredTests(DealershipViewTestCase):
    def test_all_views_require_login(self):
        self.client.logout()
        routes = [
            reverse("dealership:home"),
            reverse("dealership:car_list"),
            reverse("dealership:car_create"),
            reverse("dealership:car_detail", args=[self.car.pk]),
            reverse("dealership:car_edit", args=[self.car.pk]),
            reverse("dealership:sale_list"),
            reverse("dealership:sale_create"),
            reverse("dealership:sale_detail", args=[1]),
            reverse("dealership:customer_list"),
            reverse("dealership:customer_detail", args=[self.customer.pk]),
            reverse("dealership:customer_create"),
            reverse("dealership:customer_edit", args=[self.customer.pk]),
        ]
        for url in routes:
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 302)
                self.assertIn("/accounts/login/", response["Location"])


class DashboardViewTests(DealershipViewTestCase):
    def test_dashboard_shows_counts_stock_value_and_recent_sales(self):
        held = Car.objects.create(
            vin="JTDB0000000000302",
            make="Honda",
            model="Civic",
            year=2023,
            price=Decimal("900000.00"),
        )
        held.agents.add(self.agent)
        reserve_car(car=held, customer=self.customer, agent=self.agent, user=self.user)
        sold_car = Car.objects.create(
            vin="JTDB0000000000303",
            make="Mazda",
            model="CX-5",
            year=2022,
            price=Decimal("800000.00"),
        )
        sold_car.agents.add(self.agent)
        sale = create_sale(
            car=sold_car,
            customer=self.customer,
            agent=self.agent,
            sale_price=Decimal("780000.00"),
        )
        response = self.client.get(reverse("dealership:home"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["counts"], {"available": 1, "reserved": 1, "sold": 1})
        self.assertEqual(response.context["stock_value"], Decimal("1350000.00"))
        self.assertEqual(list(response.context["recent_sales"]), [sale])
        self.assertContains(response, self.customer.name)
        self.assertContains(response, "1,350,000.00")


class CarListViewTests(DealershipViewTestCase):
    def setUp(self):
        super().setUp()
        self.other_car = Car.objects.create(
            vin="1HGCM82633A004352",
            make="Honda",
            model="Civic",
            year=2023,
            price=Decimal("900000.00"),
        )

    def test_lists_all_cars(self):
        response = self.client.get(reverse("dealership:car_list"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Corolla")
        self.assertContains(response, "Civic")

    def test_card_shows_the_main_photo_price_status_and_mileage(self):
        CarPhoto.objects.create(car=self.car, image=make_image("side.jpg"), position=0)
        main = CarPhoto.objects.create(
            car=self.car, image=make_image("front.jpg"), is_primary=True, position=1
        )
        Car.objects.filter(pk=self.car.pk).update(mileage=45000, color="White")
        response = self.client.get(reverse("dealership:car_list"))
        self.assertContains(response, reverse("dealership:car_detail", args=[self.car.pk]))
        self.assertContains(response, "2024 Toyota Corolla")
        self.assertContains(response, "₱1,350,000.00")
        self.assertContains(response, "45,000 km · White")
        self.assertContains(response, f'src="{main.image.url}" alt="" loading="lazy"', count=1)
        self.assertNotContains(response, "side")
        self.assertContains(response, "No photo", count=1)  # The other car.

    def test_search_filters_by_make_model_vin_or_color(self):
        response = self.client.get(reverse("dealership:car_list"), {"q": "corolla"})
        self.assertContains(response, "Corolla")
        self.assertNotContains(response, "Civic")

        response = self.client.get(reverse("dealership:car_list"), {"q": "1HGCM82633A004352"})
        self.assertContains(response, "Civic")
        self.assertNotContains(response, "Corolla")

    def test_status_filter(self):
        reserve_car(car=self.car, customer=self.customer, agent=self.agent, user=self.user)
        response = self.client.get(reverse("dealership:car_list"), {"status": "reserved"})
        self.assertEqual(response.context["status"], "reserved")
        self.assertContains(response, "Corolla")
        self.assertNotContains(response, "Civic")

    def test_unknown_status_does_not_hide_cars(self):
        response = self.client.get(reverse("dealership:car_list"), {"status": "bogus"})
        self.assertContains(response, "Corolla")
        self.assertContains(response, "Civic")


class CarCreateViewTests(DealershipViewTestCase):
    def test_get_renders_form(self):
        response = self.client.get(reverse("dealership:car_create"))
        self.assertEqual(response.status_code, 200)
        self.assertIsInstance(response.context["form"], CarForm)
        self.assertIsInstance(response.context["formset"], CarPhotoFormSet)

    def test_create_car_without_photos(self):
        data = self.car_fields()
        data.update(formset_management("photos", total=0))
        response = self.client.post(reverse("dealership:car_create"), data)
        new_car = Car.objects.get(vin="JM3KFBCM0L0000302")
        self.assertRedirects(response, reverse("dealership:car_detail", args=[new_car.pk]))
        self.assertEqual(new_car.make, "Mazda")
        self.assertEqual(list(new_car.agents.all()), [self.agent])
        self.assertEqual(new_car.photos.count(), 0)

    def test_duplicate_vin_is_rejected(self):
        data = self.car_fields(vin=self.car.vin)
        data.update(formset_management("photos", total=0))
        response = self.client.post(reverse("dealership:car_create"), data)
        self.assertEqual(response.status_code, 200)
        self.assertIn("vin", response.context["form"].errors)
        self.assertEqual(Car.objects.count(), 1)

    def test_create_car_with_primary_photo(self):
        data = self.with_photos(self.car_fields(), [{"is_primary": True, "caption": "Front"}])
        response = self.client.post(reverse("dealership:car_create"), data)
        new_car = Car.objects.get(vin="JM3KFBCM0L0000302")
        self.assertRedirects(response, reverse("dealership:car_detail", args=[new_car.pk]))
        photo = new_car.photos.get()
        self.assertTrue(photo.is_primary)
        self.assertEqual(photo.caption, "Front")
        self.assertTrue(photo.image.name.startswith("cars/"))

    def test_two_primary_photos_prevent_car_creation(self):
        data = self.with_photos(
            self.car_fields(),
            [{"is_primary": True}, {"is_primary": True}],
        )
        response = self.client.post(reverse("dealership:car_create"), data)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Car.objects.filter(vin="JM3KFBCM0L0000302").exists())
        self.assertIn(
            "Only one photo per car can be marked as primary.",
            response.context["formset"].non_form_errors(),
        )


class CarEditViewTests(DealershipViewTestCase):
    def test_get_prefills_car_data(self):
        response = self.client.get(reverse("dealership:car_edit", args=[self.car.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["form"].instance, self.car)
        self.assertEqual(response.context["formset"].instance, self.car)

    def test_edit_updates_car(self):
        data = self.car_fields(
            vin=self.car.vin,
            make="Toyota",
            model="Corolla Altis",
            price="1400000.00",
            status="available",
        )
        data.update(formset_management("photos", total=0))
        response = self.client.post(reverse("dealership:car_edit", args=[self.car.pk]), data)
        self.assertRedirects(response, reverse("dealership:car_detail", args=[self.car.pk]))
        self.car.refresh_from_db()
        self.assertEqual(self.car.model, "Corolla Altis")
        self.assertEqual(self.car.price, Decimal("1400000.00"))
        self.assertEqual(self.car.status, Car.Status.AVAILABLE)

    def test_edit_missing_car_returns_404(self):
        response = self.client.get(reverse("dealership:car_edit", args=[9999]))
        self.assertEqual(response.status_code, 404)


class CarMainPhotoTests(DealershipViewTestCase):
    """Changing which photo is the main one, in a single save."""

    def setUp(self):
        super().setUp()
        self.old = CarPhoto.objects.create(car=self.car, image=make_image("a.jpg"), is_primary=True)

    def save_photos(self, existing, new=()):
        data = self.car_fields(vin=self.car.vin)
        data.update(formset_management("photos", total=len(existing) + len(new)))
        data["photos-INITIAL_FORMS"] = str(len(existing))
        for index, (photo, extra) in enumerate(existing):
            data[f"photos-{index}-id"] = str(photo.pk)
            data[f"photos-{index}-position"] = str(index)
            data.update({f"photos-{index}-{key}": value for key, value in extra.items()})
        for index, extra in enumerate(new, start=len(existing)):
            data[f"photos-{index}-image"] = make_image("new.jpg")
            data[f"photos-{index}-position"] = str(index)
            data.update({f"photos-{index}-{key}": value for key, value in extra.items()})
        return self.client.post(reverse("dealership:car_edit", args=[self.car.pk]), data)

    def main_photo(self):
        return self.car.photos.get(is_primary=True)

    def test_new_photo_replaces_main_photo(self):
        response = self.save_photos([(self.old, {})], new=[{"is_primary": "on"}])
        self.assertEqual(response.status_code, 302)
        self.assertNotEqual(self.main_photo(), self.old)
        self.assertEqual(self.car.photos.count(), 2)

    def test_delete_main_photo_and_add_new_main_photo(self):
        ticked = {"is_primary": "on", "DELETE": "on"}
        response = self.save_photos([(self.old, ticked)], new=[{"is_primary": "on"}])
        self.assertEqual(response.status_code, 302)
        self.assertNotEqual(self.main_photo(), self.old)
        self.assertEqual(self.car.photos.count(), 1)

    def test_existing_photo_becomes_main_photo(self):
        other = CarPhoto.objects.create(car=self.car, image=make_image("b.jpg"), position=1)
        response = self.save_photos([(self.old, {}), (other, {"is_primary": "on"})])
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.main_photo(), other)

    def test_two_main_photos_are_rejected_and_nothing_changes(self):
        response = self.save_photos([(self.old, {"is_primary": "on"})], new=[{"is_primary": "on"}])
        self.assertContains(response, "Only one photo per car can be marked as primary.")
        self.assertEqual(self.main_photo(), self.old)
        self.assertEqual(self.car.photos.count(), 1)


class CarDetailViewTests(DealershipViewTestCase):
    def test_shows_car_details_without_photos(self):
        response = self.client.get(reverse("dealership:car_detail", args=[self.car.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context["primary_photo"])
        self.assertIsNone(response.context["sale"])
        self.assertContains(response, self.car.vin)
        self.assertContains(response, "Juan Dela Cruz")
        self.assertContains(response, "No photos")
        self.assertContains(response, f"?car={self.car.pk}")

    def test_mileage_shows_km(self):
        Car.objects.filter(pk=self.car.pk).update(mileage=45000)
        response = self.client.get(reverse("dealership:car_detail", args=[self.car.pk]))
        self.assertContains(response, "45,000 km")

    def test_has_a_back_button_to_the_car_list(self):
        response = self.client.get(reverse("dealership:car_detail", args=[self.car.pk]))
        self.assertContains(
            response,
            f'<a id="back" class="btn btn-outline-primary mb-3 no-print" '
            f'href="{reverse("dealership:car_list")}">Back</a>',
            html=True,
        )

    def test_one_photo_shows_its_caption_and_no_small_photos(self):
        CarPhoto.objects.create(
            car=self.car, image=make_image(), is_primary=True, caption="Photo: A <b>, CC0"
        )
        response = self.client.get(reverse("dealership:car_detail", args=[self.car.pk]))
        self.assertContains(response, "Photo: A &lt;b&gt;, CC0")
        self.assertNotContains(response, "photo-picks")

    def test_shows_primary_photo_and_other_photos(self):
        primary = CarPhoto.objects.create(
            car=self.car,
            image=make_image("primary.jpg"),
            is_primary=True,
        )
        secondary = CarPhoto.objects.create(
            car=self.car,
            image=make_image("secondary.jpg"),
            is_primary=False,
            position=1,
        )
        response = self.client.get(reverse("dealership:car_detail", args=[self.car.pk]))
        self.assertEqual(response.context["primary_photo"], primary)
        self.assertContains(response, primary.image.url)
        self.assertContains(response, secondary.image.url)

    def test_shows_sale_and_hides_record_sale_link_when_sold(self):
        sale = create_sale(
            car=self.car,
            customer=self.customer,
            agent=self.agent,
            sale_price=Decimal("1300000.00"),
        )
        response = self.client.get(reverse("dealership:car_detail", args=[self.car.pk]))
        self.assertEqual(response.context["sale"], sale)
        self.assertContains(response, reverse("dealership:sale_detail", args=[sale.pk]))
        self.assertNotContains(response, f"?car={self.car.pk}")


class SaleCreateViewTests(DealershipViewTestCase):
    def sale_data(self, **overrides):
        data = {
            "car": str(self.car.pk),
            "customer": str(self.customer.pk),
            "agent": str(self.agent.pk),
            "sale_price": "1300000.00",
            "sold_at": "2026-01-15T10:30",
        }
        data.update(overrides)
        return data

    def test_get_renders_form(self):
        response = self.client.get(reverse("dealership:sale_create"))
        self.assertEqual(response.status_code, 200)
        self.assertIsInstance(response.context["form"], SaleForm)

    def test_get_preselects_car_from_query_string(self):
        response = self.client.get(reverse("dealership:sale_create"), {"car": self.car.pk})
        self.assertEqual(response.context["form"].initial, {"car": str(self.car.pk)})
        self.assertContains(response, f'value="{self.car.pk}" selected')

    def test_invalid_car_query_param_is_ignored(self):
        response = self.client.get(reverse("dealership:sale_create"), {"car": "abc"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["form"].initial, {})

    def test_create_sale_marks_car_sold(self):
        response = self.client.post(reverse("dealership:sale_create"), self.sale_data())
        sale = Sale.objects.get()
        self.assertRedirects(response, reverse("dealership:sale_detail", args=[sale.pk]))
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.SOLD)
        self.assertEqual(sale.sale_price, Decimal("1300000.00"))
        self.assertEqual(sale.customer, self.customer)
        self.assertEqual(sale.agent, self.agent)
        sold_at = timezone.localtime(sale.sold_at)
        self.assertEqual(sold_at.strftime("%Y-%m-%dT%H:%M"), "2026-01-15T10:30")

    def test_create_sale_assigns_selling_agent_to_customer(self):
        unassigned = Customer.objects.create(name="Liza Mercado")
        response = self.client.post(
            reverse("dealership:sale_create"),
            self.sale_data(customer=str(unassigned.pk)),
        )
        self.assertEqual(response.status_code, 302)
        unassigned.refresh_from_db()
        self.assertEqual(unassigned.agent, self.agent)
        self.assertEqual(Sale.objects.count(), 1)

    def test_agent_not_allowed_for_car(self):
        response = self.client.post(
            reverse("dealership:sale_create"),
            self.sale_data(agent=str(self.other_agent.pk)),
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("agent", response.context["form"].errors)
        self.assertEqual(Sale.objects.count(), 0)
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.AVAILABLE)

    def test_sold_car_is_excluded_and_rejected(self):
        response = self.client.get(reverse("dealership:sale_create"))
        self.assertIn(self.car, response.context["form"].fields["car"].queryset)

        self.car.status = Car.Status.SOLD
        self.car.save(update_fields=["status"])
        response = self.client.get(reverse("dealership:sale_create"))
        self.assertNotIn(self.car, response.context["form"].fields["car"].queryset)

        response = self.client.post(reverse("dealership:sale_create"), self.sale_data())
        self.assertEqual(response.status_code, 200)
        self.assertIn("car", response.context["form"].errors)
        self.assertEqual(Sale.objects.count(), 0)

    def test_zero_price_is_rejected(self):
        response = self.client.post(
            reverse("dealership:sale_create"),
            self.sale_data(sale_price="0.00"),
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("sale_price", response.context["form"].errors)
        self.assertEqual(Sale.objects.count(), 0)
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.AVAILABLE)


class SaleListAndDetailViewTests(DealershipViewTestCase):
    def setUp(self):
        super().setUp()
        self.sale = create_sale(
            car=self.car,
            customer=self.customer,
            agent=self.agent,
            sale_price=Decimal("1300000.00"),
        )

    def test_sale_list_shows_sales(self):
        response = self.client.get(reverse("dealership:sale_list"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["sales"]), [self.sale])
        self.assertContains(response, self.customer.name)
        self.assertContains(response, "Juan Dela Cruz")
        self.assertContains(response, "₱1,300,000.00")

    def test_sale_detail_shows_sale(self):
        response = self.client.get(reverse("dealership:sale_detail", args=[self.sale.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["sale"], self.sale)
        self.assertIsNone(response.context["primary_photo"])
        self.assertContains(response, self.customer.name)
        self.assertContains(response, "Juan Dela Cruz")
        self.assertContains(response, self.car.vin)
        self.assertContains(response, "No photos")

    def test_sale_detail_shows_primary_photo(self):
        photo = CarPhoto.objects.create(
            car=self.car,
            image=make_image("primary.jpg"),
            is_primary=True,
        )
        response = self.client.get(reverse("dealership:sale_detail", args=[self.sale.pk]))
        self.assertEqual(response.context["primary_photo"], photo)
        self.assertContains(response, photo.image.url)


class CustomerViewTests(DealershipViewTestCase):
    def test_customer_list_counts_sales(self):
        other_customer = Customer.objects.create(name="Liza Mercado")
        create_sale(
            car=self.car,
            customer=self.customer,
            agent=self.agent,
            sale_price=Decimal("1300000.00"),
        )
        response = self.client.get(reverse("dealership:customer_list"))
        self.assertEqual(response.status_code, 200)
        customers = {customer.pk: customer for customer in response.context["customers"]}
        self.assertEqual(customers[self.customer.pk].sale_count, 1)
        self.assertEqual(customers[other_customer.pk].sale_count, 0)
        self.assertContains(response, "Carlo Ramos")
        self.assertContains(response, "Liza Mercado")

    def test_customer_detail_lists_sales(self):
        other_customer = Customer.objects.create(name="Liza Mercado")
        sale = create_sale(
            car=self.car,
            customer=self.customer,
            agent=self.agent,
            sale_price=Decimal("1300000.00"),
        )
        response = self.client.get(reverse("dealership:customer_detail", args=[self.customer.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["sales"]), [sale])
        self.assertContains(response, self.customer.name)
        self.assertContains(response, "Corolla")
        self.assertNotContains(response, "No sales yet.")

        response = self.client.get(reverse("dealership:customer_detail", args=[other_customer.pk]))
        self.assertContains(response, "No sales yet.")


class CustomerFormViewTests(DealershipViewTestCase):
    def fields(self, **overrides):
        data = {
            "name": "Liza Mercado",
            "email": "liza@example.com",
            "phone": "0917 000 0000",
            "address": "Quezon City",
            "notes": "",
            "agent": str(self.agent.pk),
        }
        data.update(overrides)
        return data

    def test_create_customer(self):
        response = self.client.post(reverse("dealership:customer_create"), self.fields())
        customer = Customer.objects.get(name="Liza Mercado")
        self.assertRedirects(response, reverse("dealership:customer_detail", args=[customer.pk]))
        self.assertEqual(customer.agent, self.agent)

    def test_missing_name_saves_nothing(self):
        count = Customer.objects.count()
        response = self.client.post(reverse("dealership:customer_create"), self.fields(name=""))
        self.assertEqual(response.status_code, 200)
        self.assertIn("name", response.context["form"].errors)
        self.assertEqual(Customer.objects.count(), count)

    def test_edit_customer(self):
        url = reverse("dealership:customer_edit", args=[self.customer.pk])
        self.assertContains(self.client.get(url), "Carlo Ramos")
        response = self.client.post(url, self.fields(name="Carlo R. Ramos", agent=""))
        self.assertRedirects(
            response, reverse("dealership:customer_detail", args=[self.customer.pk])
        )
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.name, "Carlo R. Ramos")
        self.assertIsNone(self.customer.agent)

    def test_list_and_detail_link_to_the_forms(self):
        self.assertContains(
            self.client.get(reverse("dealership:customer_list")),
            reverse("dealership:customer_create"),
        )
        self.assertContains(
            self.client.get(reverse("dealership:customer_detail", args=[self.customer.pk])),
            reverse("dealership:customer_edit", args=[self.customer.pk]),
        )
