from decimal import Decimal
from threading import Thread
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, transaction
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from dealership.forms import CarForm
from dealership.models import Agent, Car, Customer, Manager, Sale
from dealership.services import create_sale

from .helpers import TempMediaMixin, formset_management, make_image, make_login

SOLD_WITH_NO_SALE_MESSAGE = "Only recording a sale can mark a car as Sold"
SALE_LOCKS_STATUS_MESSAGE = "This car has a sale, so its status must stay Sold."
SOLD_CHOICE_MESSAGE = "Choose Available"
RESERVED_BY_HAND_MESSAGE = "A car is Reserved only while a reservation holds it."
STALE_PAGE_MESSAGE = "This car has been sold, so its status stays Sold."
STALE_PHOTO_SENTENCE = "Any new photos must be chosen again before saving."


class CarStatusBase(TestCase):
    def setUp(self):
        self.manager = Manager.objects.create(name="Maria Santos")
        self.agent = Agent.objects.create(manager=self.manager, name="Juan Dela Cruz")
        self.customer = Customer.objects.create(name="Carlo Ramos", agent=self.agent)
        self.car = Car.objects.create(
            vin="JTDB0000000000401",
            make="Toyota",
            model="Corolla",
            year=2024,
            price=Decimal("1350000.00"),
        )
        self.car.agents.add(self.agent)

    def sell(self):
        return create_sale(
            car=self.car,
            customer=self.customer,
            agent=self.agent,
            sale_price=Decimal("1300000.00"),
        )

    def set_status(self, status):
        # Fixture helper: writes the status directly, as the existing tests do.
        self.car.status = status
        self.car.save(update_fields=["status"])

    def car_data(self, **overrides):
        data = {
            "vin": self.car.vin,
            "make": "Toyota",
            "model": "Corolla",
            "year": "2024",
            "price": "1350000.00",
            "color": "",
            "mileage": "0",
            "status": "available",
            "description": "",
            "agents": [str(self.agent.pk)],
        }
        data.update(overrides)
        return data

    def assertStatusError(self, car, fragment):
        with self.assertRaises(ValidationError) as error:
            car.full_clean()
        self.assertIn("status", error.exception.message_dict)
        self.assertIn(fragment, error.exception.message_dict["status"][0])

    def assertNoStatusError(self, car):
        try:
            car.full_clean()
        except ValidationError as error:
            self.assertNotIn("status", error.message_dict)


class CarStatusRuleTests(CarStatusBase):
    def test_new_car_cannot_be_sold(self):
        car = Car(
            vin="JTDB0000000000402",
            make="Toyota",
            model="Corolla",
            year=2024,
            price=Decimal("1350000.00"),
            status=Car.Status.SOLD,
        )
        self.assertStatusError(car, SOLD_WITH_NO_SALE_MESSAGE)

    def test_unsold_car_cannot_be_changed_to_sold(self):
        self.car.status = Car.Status.SOLD
        self.assertStatusError(self.car, SOLD_WITH_NO_SALE_MESSAGE)

    def test_car_with_sale_cannot_be_set_available(self):
        self.sell()
        car = Car.objects.get(pk=self.car.pk)
        car.status = Car.Status.AVAILABLE
        self.assertStatusError(car, SALE_LOCKS_STATUS_MESSAGE)

    def test_car_with_sale_can_change_other_details_and_stay_sold(self):
        self.sell()
        car = Car.objects.get(pk=self.car.pk)
        car.description = "Full service history"
        car.status = Car.Status.SOLD
        self.assertNoStatusError(car)

    def test_sold_car_without_sale_can_be_corrected(self):
        self.set_status(Car.Status.SOLD)
        car = Car.objects.get(pk=self.car.pk)
        car.status = Car.Status.AVAILABLE
        self.assertNoStatusError(car)

    def test_reserved_cannot_be_set_by_hand(self):
        car = Car.objects.get(pk=self.car.pk)
        car.status = Car.Status.RESERVED
        self.assertStatusError(car, RESERVED_BY_HAND_MESSAGE)

    def test_recording_sale_marks_reserved_car_sold(self):
        self.set_status(Car.Status.RESERVED)
        self.sell()
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.SOLD)
        self.assertEqual(Sale.objects.filter(car=self.car).count(), 1)


class CarStatusFormTests(CarStatusBase):
    def status_values(self, form):
        return [value for value, _label in form.fields["status"].choices if value]

    def test_unsold_car_form_offers_only_available(self):
        form = CarForm(instance=self.car)
        self.assertEqual(self.status_values(form), ["available"])

    def test_new_car_form_does_not_offer_sold_or_reserved(self):
        self.assertEqual(self.status_values(CarForm()), ["available"])

    def test_new_car_cannot_be_posted_as_sold(self):
        form = CarForm(
            self.car_data(vin="JTDB0000000000403", status="sold"),
            instance=Car(),
        )
        self.assertFalse(form.is_valid())
        self.assertIn("status", form.errors)
        self.assertIn(SOLD_CHOICE_MESSAGE, form.errors["status"][0])

    def test_unsold_car_cannot_be_posted_as_sold(self):
        form = CarForm(self.car_data(status="sold"), instance=self.car)
        self.assertFalse(form.is_valid())
        self.assertIn("status", form.errors)

    def test_car_with_sale_offers_only_sold(self):
        self.sell()
        form = CarForm(instance=self.car)
        self.assertEqual(self.status_values(form), ["sold"])

    def test_car_with_sale_rejects_available_with_clear_message(self):
        self.sell()
        form = CarForm(self.car_data(status="available"), instance=self.car)
        self.assertFalse(form.is_valid())
        self.assertIn(STALE_PAGE_MESSAGE, form.errors["status"][0])

    def test_car_with_sale_saves_other_details_while_sold(self):
        self.sell()
        form = CarForm(
            self.car_data(status="sold", description="Clean, one owner"),
            instance=self.car,
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.car.refresh_from_db()
        self.assertEqual(self.car.description, "Clean, one owner")
        self.assertEqual(self.car.status, Car.Status.SOLD)

    def test_form_opened_before_sale_cannot_save_available(self):
        # The page was opened while the car was unsold, so its choices include Available.
        form = CarForm(self.car_data(status="available", description="Changed"), instance=self.car)
        self.sell()
        self.assertFalse(form.is_valid())
        self.assertIn(SALE_LOCKS_STATUS_MESSAGE, form.errors["status"][0])
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.SOLD)
        self.assertEqual(self.car.description, "")

    def test_sold_car_without_sale_form_has_no_preselected_status(self):
        self.set_status(Car.Status.SOLD)
        form = CarForm(instance=self.car)
        self.assertEqual(self.status_values(form), ["available"])
        self.assertNotIn("selected", str(form["status"]))

    def test_sold_car_without_sale_must_be_corrected_on_save(self):
        self.set_status(Car.Status.SOLD)
        form = CarForm(self.car_data(status=""), instance=self.car)
        self.assertFalse(form.is_valid())
        self.assertIn("status", form.errors)

    def test_sold_car_without_sale_can_be_set_available(self):
        self.set_status(Car.Status.SOLD)
        form = CarForm(self.car_data(status="available"), instance=self.car)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.AVAILABLE)

    def test_reserved_cannot_be_posted_on_the_car_form(self):
        form = CarForm(self.car_data(status="reserved"), instance=self.car)
        self.assertFalse(form.is_valid())
        self.assertIn("status", form.errors)

    def test_sold_car_without_sale_cannot_be_posted_as_sold(self):
        self.set_status(Car.Status.SOLD)
        form = CarForm(self.car_data(status="sold"), instance=self.car)
        self.assertFalse(form.is_valid())
        self.assertIn(SOLD_CHOICE_MESSAGE, form.errors["status"][0])


class CarStatusViewTests(TempMediaMixin, CarStatusBase):
    def setUp(self):
        super().setUp()
        self.user = make_login("staff", manager=True)
        self.client.force_login(self.user)
        self.edit_url = reverse("dealership:car_edit", args=[self.car.pk])

    def with_photos(self, fields, photos):
        data = dict(fields)
        data.update(formset_management("photos", total=len(photos)))
        for index, photo in enumerate(photos):
            data[f"photos-{index}-image"] = make_image(f"car-{index}.jpg")
            data[f"photos-{index}-is_primary"] = "on" if photo.get("is_primary") else ""
            data[f"photos-{index}-caption"] = ""
            data[f"photos-{index}-position"] = str(index)
        return data

    def test_add_car_cannot_be_sold(self):
        data = self.with_photos(self.car_data(vin="JTDB0000000000404", status="sold"), [])
        response = self.client.post(reverse("dealership:car_create"), data)
        self.assertEqual(response.status_code, 200)
        self.assertIn("status", response.context["form"].errors)
        self.assertFalse(Car.objects.filter(vin="JTDB0000000000404").exists())

    def test_edit_page_for_sold_car_offers_only_sold(self):
        self.sell()
        response = self.client.get(self.edit_url)
        self.assertEqual(response.context["form"].fields["status"].choices[-1][0], "sold")
        values = [v for v, _ in response.context["form"].fields["status"].choices if v]
        self.assertEqual(values, ["sold"])

    def test_stale_edit_page_cannot_make_sold_car_available(self):
        self.client.get(self.edit_url)  # Page opened while the car was unsold.
        self.sell()
        data = self.car_data(status="available", description="Changed")
        data.update(formset_management("photos", total=0))
        response = self.client.post(self.edit_url, data)
        self.assertEqual(response.status_code, 200)
        self.assertIn("status", response.context["form"].errors)
        self.assertContains(response, STALE_PAGE_MESSAGE)
        self.assertContains(response, STALE_PHOTO_SENTENCE)
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.SOLD)
        self.assertEqual(self.car.description, "")

    def test_sold_car_details_and_photos_can_be_saved(self):
        self.sell()
        data = self.with_photos(
            self.car_data(status="sold", description="Good condition"),
            [{"is_primary": True}],
        )
        response = self.client.post(self.edit_url, data)
        self.assertRedirects(response, reverse("dealership:car_detail", args=[self.car.pk]))
        self.car.refresh_from_db()
        self.assertEqual(self.car.description, "Good condition")
        self.assertEqual(self.car.status, Car.Status.SOLD)
        self.assertEqual(self.car.photos.count(), 1)

    def test_sold_car_without_sale_opens_and_can_be_corrected(self):
        self.set_status(Car.Status.SOLD)
        response = self.client.get(self.edit_url)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'value="available" selected')
        self.assertNotContains(response, 'value="reserved" selected')
        data = self.car_data(status="available")
        data.update(formset_management("photos", total=0))
        response = self.client.post(self.edit_url, data)
        self.assertRedirects(response, reverse("dealership:car_detail", args=[self.car.pk]))
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.AVAILABLE)

    def test_staff_cannot_post_reserved_but_can_set_available(self):
        data = self.car_data(status="reserved")
        data.update(formset_management("photos", total=0))
        response = self.client.post(self.edit_url, data)
        self.assertEqual(response.status_code, 200)
        self.assertIn("status", response.context["form"].errors)
        data = self.car_data(status="available")
        data.update(formset_management("photos", total=0))
        response = self.client.post(self.edit_url, data)
        self.assertEqual(response.status_code, 302)
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.AVAILABLE)


class CarStatusAdminTests(CarStatusBase):
    def setUp(self):
        super().setUp()
        self.admin_user = get_user_model().objects.create_superuser(
            "owner", "owner@example.com", "pass12345"
        )
        self.client.force_login(self.admin_user)
        self.url = reverse("admin:dealership_car_change", args=[self.car.pk])

    def admin_data(self, **overrides):
        data = self.car_data(**overrides)
        data.update(
            {
                "photos-TOTAL_FORMS": "0",
                "photos-INITIAL_FORMS": "0",
                "photos-MIN_NUM_FORMS": "0",
                "photos-MAX_NUM_FORMS": "1000",
            }
        )
        return data

    def test_admin_rejects_sold_for_unsold_car(self):
        response = self.client.post(self.url, self.admin_data(status="sold"))
        self.assertEqual(response.status_code, 200)
        errors = response.context["adminform"].form.errors
        self.assertIn(SOLD_WITH_NO_SALE_MESSAGE, errors["status"][0])
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.AVAILABLE)

    def test_admin_rejects_available_for_car_with_sale(self):
        self.sell()
        response = self.client.post(self.url, self.admin_data(status="available"))
        self.assertEqual(response.status_code, 200)
        errors = response.context["adminform"].form.errors
        self.assertIn(SALE_LOCKS_STATUS_MESSAGE, errors["status"][0])
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.SOLD)

    def test_admin_saves_details_of_sold_car(self):
        self.sell()
        response = self.client.post(
            self.url,
            self.admin_data(status="sold", description="Sold with warranty"),
        )
        self.assertEqual(response.status_code, 302)
        self.car.refresh_from_db()
        self.assertEqual(self.car.description, "Sold with warranty")
        self.assertEqual(self.car.status, Car.Status.SOLD)

    def test_admin_corrects_sold_car_without_sale(self):
        self.set_status(Car.Status.SOLD)
        response = self.client.post(self.url, self.admin_data(status="available"))
        self.assertEqual(response.status_code, 302)
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.AVAILABLE)


class CarStatusErrorTests(CarStatusBase):
    def setUp(self):
        super().setUp()
        self.set_status(Car.Status.SOLD)

    def test_sold_car_without_sale_blank_status_gives_one_error(self):
        form = CarForm(self.car_data(status=""), instance=self.car)
        self.assertFalse(form.is_valid())
        self.assertEqual(len(form.errors["status"]), 1)

    def test_sold_car_without_sale_sold_status_gives_one_error(self):
        form = CarForm(self.car_data(status="sold"), instance=self.car)
        self.assertFalse(form.is_valid())
        self.assertEqual(len(form.errors["status"]), 1)
        self.assertIn(SOLD_CHOICE_MESSAGE, form.errors["status"][0])


class SaleStatusTests(CarStatusBase):
    def sale(self, car=None):
        return Sale(
            car=car or self.car,
            customer=self.customer,
            agent=self.agent,
            sale_price=Decimal("1300000.00"),
        )

    def test_sale_save_updates_the_callers_car_instance(self):
        self.set_status(Car.Status.RESERVED)
        sale = self.sale()
        sale.save()
        self.assertEqual(sale.car.status, Car.Status.SOLD)

    def test_sale_save_checks_the_locked_row_not_a_stale_copy(self):
        self.set_status(Car.Status.SOLD)
        self.car.status = Car.Status.AVAILABLE  # The caller's copy is out of date.
        with self.assertRaises(ValidationError):
            self.sale().save()
        self.assertFalse(Sale.objects.exists())


class CarRowLockTests(TransactionTestCase):
    """Row locks need committed rows and a second connection, so these run on PostgreSQL only."""

    def setUp(self):
        self.manager = Manager.objects.create(name="Maria Santos")
        self.agent = Agent.objects.create(manager=self.manager, name="Juan Dela Cruz")
        self.customer = Customer.objects.create(name="Carlo Ramos", agent=self.agent)
        self.car = Car.objects.create(
            vin="JTDB0000000000451",
            make="Toyota",
            model="Corolla",
            year=2024,
            price=Decimal("1350000.00"),
        )
        self.car.agents.add(self.agent)
        self.user = get_user_model().objects.create_superuser(
            "owner", "owner@example.com", "pass12345"
        )
        self.client.force_login(self.user)

    def other_connection_lock_result(self):
        """Try to lock the car from a second connection, without waiting."""
        result = []

        def attempt():
            try:
                with transaction.atomic():
                    Car.objects.select_for_update(nowait=True).get(pk=self.car.pk)
                result.append("free")
            except DatabaseError:
                result.append("blocked")
            finally:
                connection.close()

        thread = Thread(target=attempt)
        thread.start()
        thread.join()
        return result

    def edit_data(self):
        return {
            "vin": self.car.vin,
            "make": "Toyota",
            "model": "Corolla",
            "year": "2024",
            "price": "1350000.00",
            "color": "",
            "mileage": "0",
            "status": "available",
            "description": "",
            "agents": [str(self.agent.pk)],
            **formset_management("photos", total=0),
        }

    @skipUnlessDBFeature("has_select_for_update")
    def test_car_edit_holds_the_car_lock_through_validation_and_save(self):
        seen = []
        real_clean, real_save = Car.clean, Car.save

        def clean(instance):
            seen.append(("validate", self.other_connection_lock_result()))
            return real_clean(instance)

        def save(instance, *args, **kwargs):
            seen.append(("save", self.other_connection_lock_result()))
            return real_save(instance, *args, **kwargs)

        url = reverse("dealership:car_edit", args=[self.car.pk])
        with mock.patch.object(Car, "clean", clean), mock.patch.object(Car, "save", save):
            response = self.client.post(url, self.edit_data())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(seen, [("validate", ["blocked"]), ("save", ["blocked"])])

    @skipUnlessDBFeature("has_select_for_update")
    def test_admin_car_page_holds_the_car_lock_through_validation_and_save(self):
        seen = []
        real_clean, real_save = Car.clean, Car.save

        def clean(instance):
            seen.append(("validate", self.other_connection_lock_result()))
            return real_clean(instance)

        def save(instance, *args, **kwargs):
            seen.append(("save", self.other_connection_lock_result()))
            return real_save(instance, *args, **kwargs)

        url = reverse("admin:dealership_car_change", args=[self.car.pk])
        data = {
            "vin": self.car.vin,
            "make": "Toyota",
            "model": "Corolla",
            "year": "2024",
            "price": "1350000.00",
            "color": "",
            "mileage": "0",
            "status": "available",
            "description": "",
            "agents": [str(self.agent.pk)],
            **formset_management("photos", total=0),
        }
        with mock.patch.object(Car, "clean", clean), mock.patch.object(Car, "save", save):
            response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(seen, [("validate", ["blocked"]), ("save", ["blocked"])])

    @skipUnlessDBFeature("has_select_for_update")
    def test_create_sale_holds_the_car_lock_through_checks_and_insert(self):
        seen = []
        real_clean, real_save = Sale.clean, Sale.save

        def clean(instance):
            seen.append(("validate", self.other_connection_lock_result()))
            return real_clean(instance)

        def save(instance, *args, **kwargs):
            seen.append(("insert", self.other_connection_lock_result()))
            return real_save(instance, *args, **kwargs)

        with mock.patch.object(Sale, "clean", clean), mock.patch.object(Sale, "save", save):
            create_sale(
                car=self.car,
                customer=self.customer,
                agent=self.agent,
                sale_price=Decimal("1300000.00"),
            )
        self.assertEqual(seen, [("validate", ["blocked"]), ("insert", ["blocked"])])


@skipUnlessDBFeature("has_select_for_update")
class SaleLockOrderTests(TestCase):
    def test_sale_locks_the_car_before_inserting_the_sale_row(self):
        manager = Manager.objects.create(name="Maria Santos")
        agent = Agent.objects.create(manager=manager, name="Juan Dela Cruz")
        customer = Customer.objects.create(name="Carlo Ramos", agent=agent)
        car = Car.objects.create(
            vin="JTDB0000000000452",
            make="Toyota",
            model="Corolla",
            year=2024,
            price=Decimal("1350000.00"),
        )
        with CaptureQueriesContext(connection) as context:
            Sale(
                car=car,
                customer=customer,
                agent=agent,
                sale_price=Decimal("1300000.00"),
            ).save()
        sql = [query["sql"] for query in context.captured_queries]
        lock = next(
            i for i, text in enumerate(sql) if "FOR UPDATE" in text and "dealership_car" in text
        )
        insert = next(
            i for i, text in enumerate(sql) if text.startswith('INSERT INTO "dealership_sale"')
        )
        self.assertLess(lock, insert)


class CarStatusMessageTests(CarStatusBase):
    def test_sold_without_sale_message_offers_only_available(self):
        self.car.status = Car.Status.SOLD
        with self.assertRaises(ValidationError) as error:
            self.car.full_clean()
        message = error.exception.message_dict["status"][0]
        self.assertIn("Choose Available.", message)
        self.assertNotIn("Reserved", message)
