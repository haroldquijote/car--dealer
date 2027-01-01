import json
import tempfile
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db.models import Count
from django.test import SimpleTestCase, TestCase, override_settings
from PIL import Image

from dealership.management.commands.seed_demo import CAR_MODELS, DEMO_PHOTOS
from dealership.models import Agent, Car, CarPhoto, Customer, Manager, Reservation, Sale


def demo_counts():
    return (
        Manager.objects.count(),
        Agent.objects.count(),
        Customer.objects.count(),
        Car.objects.count(),
        CarPhoto.objects.count(),
        Sale.objects.count(),
    )


class SeedDemoTests(TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.override = override_settings(MEDIA_ROOT=self.temp_dir.name)
        self.override.enable()

    def tearDown(self):
        self.override.disable()
        self.temp_dir.cleanup()

    def test_seed_creates_no_logins(self):
        call_command("seed_demo", stdout=StringIO())
        self.assertEqual(get_user_model().objects.count(), 0)

    def test_seed_creates_expected_data_and_skips_when_present(self):
        call_command("seed_demo", stdout=StringIO())
        first = demo_counts()
        self.assertEqual(first, (2, 6, 24, 36, 36, 24))
        # Reserved comes from six real reservations, not from a stored label.
        shown = Car.objects.with_reservation()
        self.assertEqual(shown.filter(shown_status=Car.Status.SOLD).count(), 24)
        self.assertEqual(shown.filter(shown_status=Car.Status.RESERVED).count(), 6)
        self.assertEqual(shown.filter(shown_status=Car.Status.AVAILABLE).count(), 6)
        self.assertEqual(Reservation.objects.count(), 6)
        self.assertEqual(Reservation.objects.current().count(), 6)
        for sale in Sale.objects.select_related("car", "customer", "agent"):
            self.assertIn(sale.agent, sale.car.agents.all())
            self.assertEqual(sale.customer.agent, sale.agent)
        self.assertFalse(Customer.objects.filter(agent__isnull=True).exists())
        customers = Customer.objects.annotate(sale_total=Count("sales"))
        self.assertFalse(customers.filter(sale_total=0).exists())
        self.assertFalse(customers.exclude(sale_total=1).exists())
        agents = Agent.objects.annotate(sale_total=Count("sales"))
        self.assertFalse(agents.filter(sale_total=0).exists())

        call_command("seed_demo", stdout=StringIO())
        self.assertEqual(demo_counts(), first)

    def test_each_model_has_two_cars_that_match_its_photo(self):
        call_command("seed_demo", stdout=StringIO())
        credits = {
            credit["car"]: credit
            for credit in json.loads((DEMO_PHOTOS / "credits.json").read_text(encoding="utf-8"))
        }
        for make, model, _, color, (first_year, last_year) in CAR_MODELS:
            cars = Car.objects.filter(make=make, model=model)
            self.assertEqual(cars.count(), 2, model)
            credit = credits[f"{make} {model}"]
            for car in cars:
                self.assertEqual(car.color, color)
                self.assertTrue(first_year <= car.year <= last_year, car)
                photo = car.photos.get()
                self.assertTrue(photo.is_primary)
                self.assertIn(credit["author"], photo.caption)
                self.assertIn(credit["licence"], photo.caption)
                with photo.image.open() as stored:
                    self.assertEqual(stored.read(), (DEMO_PHOTOS / credit["file"]).read_bytes())

    def test_seed_reset_recreates_data(self):
        call_command("seed_demo", stdout=StringIO())
        first = demo_counts()
        call_command("seed_demo", "--reset", stdout=StringIO())
        self.assertEqual(demo_counts(), first)
        self.assertEqual(Reservation.objects.current().count(), 6)


class DemoPhotoFilesTests(SimpleTestCase):
    def test_every_model_has_one_small_photo_and_a_full_credit(self):
        credits = json.loads((DEMO_PHOTOS / "credits.json").read_text(encoding="utf-8"))
        models = [f"{make} {model}" for make, model, *_ in CAR_MODELS]
        self.assertCountEqual([credit["car"] for credit in credits], models)
        files = [path.name for path in DEMO_PHOTOS.iterdir() if path.name != "credits.json"]
        self.assertCountEqual([credit["file"] for credit in credits], files)
        for credit in credits:
            for key in ("title", "author", "licence", "licence_url", "source", "edits"):
                self.assertTrue(credit[key], f"{credit['car']}: {key}")
            path = DEMO_PHOTOS / credit["file"]
            self.assertLess(path.stat().st_size, 200_000, credit["file"])
            with Image.open(path) as image:
                self.assertEqual(image.size, (1200, 750), credit["file"])
