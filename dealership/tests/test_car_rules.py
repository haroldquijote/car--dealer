from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import DataError, IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse

from dealership.forms import CarForm
from dealership.models import Car, dealership_today, newest_car_year
from dealership.services import create_sale

from .helpers import TempMediaMixin, formset_management
from .test_views import DealershipViewTestCase

GOOD_VIN = "JM3KFBCM0L0000302"
NEWEST_YEAR = dealership_today().year + 1
YEAR_AFTER_NEXT = NEWEST_YEAR + 1


def car_form_data(**overrides):
    data = {
        "vin": GOOD_VIN,
        "make": "Mazda",
        "model": "CX-5",
        "year": "2025",
        "price": "1500000.00",
        "color": "Red",
        "mileage": "100",
        "status": "available",
        "description": "",
        "agents": [],
    }
    data.update(overrides)
    return data


class CarFormVinTests(TestCase):
    def errors_for(self, **overrides):
        form = CarForm(data=car_form_data(**overrides), instance=Car())
        self.assertFalse(form.is_valid())
        return form.errors

    def test_a_good_car_is_accepted(self):
        form = CarForm(data=car_form_data(), instance=Car())
        self.assertTrue(form.is_valid(), form.errors)

    def test_a_vin_that_is_too_short_is_refused_with_its_length(self):
        errors = self.errors_for(vin="JM3KFBCM0L000030")
        self.assertEqual(errors["vin"], ["A VIN has 17 letters and numbers. This one has 16."])

    def test_a_vin_that_is_too_long_is_refused_with_its_length(self):
        errors = self.errors_for(vin=GOOD_VIN + "2")
        self.assertEqual(errors["vin"], ["A VIN has 17 letters and numbers. This one has 18."])

    def test_letters_i_o_and_q_are_refused(self):
        for letter in "IOQ":
            with self.subTest(letter=letter):
                errors = self.errors_for(vin=GOOD_VIN[:-1] + letter)
                self.assertEqual(errors["vin"], ["A VIN cannot contain the letters I, O or Q."])

    def test_a_symbol_is_refused(self):
        errors = self.errors_for(vin=GOOD_VIN[:-1] + "-")
        self.assertEqual(
            errors["vin"], ["A VIN has only letters and numbers, with no spaces or symbols."]
        )

    def test_a_blank_vin_is_refused(self):
        errors = self.errors_for(vin="")
        self.assertEqual(errors["vin"], ["This field is required."])

    def test_a_small_letter_vin_is_saved_in_capitals(self):
        form = CarForm(data=car_form_data(vin=GOOD_VIN.lower()), instance=Car())
        self.assertTrue(form.is_valid(), form.errors)
        car = form.save()
        self.assertEqual(car.vin, GOOD_VIN)

    def test_spaces_at_the_ends_of_a_vin_are_removed(self):
        form = CarForm(data=car_form_data(vin=f"  {GOOD_VIN}  "), instance=Car())
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().vin, GOOD_VIN)

    def test_a_small_letter_copy_of_a_saved_vin_is_a_field_error_not_a_crash(self):
        Car.objects.create(
            vin="JTDB0000000000301", make="Toyota", model="Corolla", year=2024, price=Decimal("1")
        )
        form = CarForm(data=car_form_data(vin="jtdb0000000000301"), instance=Car())
        self.assertFalse(form.is_valid())
        self.assertEqual(len(form.errors["vin"]), 1)
        self.assertIn("already exists", form.errors["vin"][0])
        self.assertEqual(form.non_field_errors(), [])

    def test_the_vin_input_has_no_browser_length_limit(self):
        # A browser maxlength would cut a pasted VIN that has spaces at its ends.
        self.assertNotIn("maxlength", str(CarForm(instance=Car())["vin"]))


class CarFormYearAndPriceTests(TestCase):
    def errors_for(self, **overrides):
        form = CarForm(data=car_form_data(**overrides), instance=Car())
        self.assertFalse(form.is_valid())
        return form.errors

    def test_1980_is_refused(self):
        errors = self.errors_for(year="1980")
        self.assertEqual(errors["year"], [f"Year must be from 1981 to {NEWEST_YEAR}."])

    def test_the_year_after_next_is_refused(self):
        errors = self.errors_for(year=str(YEAR_AFTER_NEXT))
        self.assertEqual(errors["year"], [f"Year must be from 1981 to {NEWEST_YEAR}."])

    def test_1981_and_next_year_are_accepted(self):
        for year in (1981, NEWEST_YEAR):
            with self.subTest(year=year):
                form = CarForm(data=car_form_data(year=str(year)), instance=Car())
                self.assertTrue(form.is_valid(), form.errors)

    def test_a_price_of_zero_or_less_is_refused(self):
        for price in ("0", "0.00", "-1"):
            with self.subTest(price=price):
                errors = self.errors_for(price=price)
                self.assertEqual(errors["price"], ["Price must be greater than zero."])

    def test_a_small_positive_price_is_accepted(self):
        form = CarForm(data=car_form_data(price="0.01"), instance=Car())
        self.assertTrue(form.is_valid(), form.errors)

    def test_each_bad_field_shows_one_message(self):
        errors = self.errors_for(vin="JM3KFBCM0L0000O30", year="1900", price="0")
        self.assertEqual(len(errors["vin"]), 1)
        self.assertEqual(len(errors["year"]), 1)
        self.assertEqual(len(errors["price"]), 1)


class CarAdminRulesTests(TestCase):
    def setUp(self):
        self.admin_user = get_user_model().objects.create_superuser(
            "root", "root@example.com", "pass12345"
        )
        self.client.force_login(self.admin_user)
        self.url = reverse("admin:dealership_car_add")

    def post(self, **overrides):
        data = {
            "vin": GOOD_VIN,
            "make": "Mazda",
            "model": "CX-5",
            "year": "2025",
            "price": "1500000.00",
            "color": "",
            "mileage": "0",
            "status": "available",
            "description": "",
            **formset_management("photos"),
        }
        data.update(overrides)
        return self.client.post(self.url, data)

    def test_the_admin_refuses_a_bad_vin(self):
        response = self.post(vin="JM3KFBCM0L0000O30")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context["adminform"].form.errors["vin"],
            ["A VIN cannot contain the letters I, O or Q."],
        )
        self.assertFalse(Car.objects.exists())

    def test_the_admin_refuses_a_year_before_1981_and_a_zero_price(self):
        response = self.post(year="1980", price="0")
        form = response.context["adminform"].form
        self.assertEqual(form.errors["year"], [f"Year must be from 1981 to {NEWEST_YEAR}."])
        self.assertEqual(form.errors["price"], ["Price must be greater than zero."])
        self.assertFalse(Car.objects.exists())

    def test_the_admin_saves_a_small_letter_vin_in_capitals(self):
        response = self.post(vin=GOOD_VIN.lower())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Car.objects.get().vin, GOOD_VIN)


class CarDatabaseRulesTests(TestCase):
    def fields(self, **overrides):
        data = {
            "vin": GOOD_VIN,
            "make": "Mazda",
            "model": "CX-5",
            "year": 2025,
            "price": Decimal("1500000.00"),
        }
        data.update(overrides)
        return data

    def assert_refused(self, **overrides):
        # PostgreSQL refuses a VIN longer than 17 characters with DataError, not IntegrityError.
        with self.assertRaises((IntegrityError, DataError)):
            with transaction.atomic():
                Car.objects.create(**self.fields(**overrides))
        self.assertFalse(Car.objects.exists())

    def test_the_database_refuses_a_bad_vin(self):
        for label, vin in (
            ("too short", "JM3KFBCM0L000030"),
            ("too long", GOOD_VIN + "2"),
            ("letter I", "JM3KFBCM0L000I302"),
            ("letter O", "JM3KFBCM0L000O302"),
            ("letter Q", "JM3KFBCM0L000Q302"),
            ("symbol", "JM3KFBCM0L00003-2"),
            ("small letters", GOOD_VIN.lower()),
            # The 17 good characters and a newline: Python's "$" would match before the newline.
            ("trailing new line", GOOD_VIN + "\n"),
        ):
            with self.subTest(label):
                self.assert_refused(vin=vin)

    def test_the_database_refuses_a_year_before_1981(self):
        self.assert_refused(year=1980)

    def test_the_database_refuses_a_price_of_zero_or_less(self):
        self.assert_refused(price=Decimal("0"))
        self.assert_refused(price=Decimal("-1"))

    def test_the_database_accepts_1981(self):
        Car.objects.create(**self.fields(year=1981))
        self.assertEqual(Car.objects.get().year, 1981)

    def test_the_database_does_not_check_the_newest_year(self):
        # The newest year changes each year, so only the form and the admin check it.
        Car.objects.create(**self.fields(year=YEAR_AFTER_NEXT))
        self.assertEqual(Car.objects.get().year, YEAR_AFTER_NEXT)


class DemoVinTests(TempMediaMixin, TestCase):
    def test_seed_demo_makes_valid_cars_with_converted_vins(self):
        call_command("seed_demo", verbosity=0)
        self.assertEqual(Car.objects.count(), 36)
        for car in Car.objects.all():
            with self.subTest(car=car.pk):
                self.assertRegex(car.vin, r"^DEM0[0-9]{13}$")
                car.full_clean()


class ExistingSaleCarTests(DealershipViewTestCase):
    def test_the_car_page_still_opens_for_a_car_with_a_sale(self):
        # create_sale saves the car with update_fields, which the new rules must not break.
        create_sale(car=self.car, customer=self.customer, agent=self.agent, sale_price=Decimal("1"))
        response = self.client.get(reverse("dealership:car_detail", args=[self.car.pk]))
        self.assertEqual(response.status_code, 200)


class NextYearFollowsManilaTests(TestCase):
    def test_the_newest_year_changes_when_it_is_new_year_in_manila_but_not_in_utc(self):
        # 17:00 UTC on 31 December 2026 is 1:00 AM on 1 January 2027 in Manila.
        with patch(
            "django.utils.timezone.now", return_value=datetime(2026, 12, 31, 17, 0, tzinfo=UTC)
        ):
            self.assertEqual(newest_car_year(), 2028)
            self.assertTrue(CarForm(data=car_form_data(year="2028"), instance=Car()).is_valid())
            self.assertFalse(CarForm(data=car_form_data(year="2029"), instance=Car()).is_valid())

    def test_before_new_year_in_manila_the_newest_year_is_still_the_current_year_plus_one(self):
        # 15:00 UTC on 31 December 2026 is 11:00 PM on 31 December 2026 in Manila.
        with patch(
            "django.utils.timezone.now", return_value=datetime(2026, 12, 31, 15, 0, tzinfo=UTC)
        ):
            self.assertEqual(newest_car_year(), 2027)
            self.assertFalse(CarForm(data=car_form_data(year="2028"), instance=Car()).is_valid())
