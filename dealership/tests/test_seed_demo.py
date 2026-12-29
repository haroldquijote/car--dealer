import tempfile
from io import StringIO

from django.core.management import call_command
from django.db.models import Count
from django.test import TestCase, override_settings

from dealership.models import Agent, Car, CarPhoto, Customer, Manager, Sale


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

    def test_seed_creates_expected_data_and_skips_when_present(self):
        call_command("seed_demo", stdout=StringIO())
        first = demo_counts()
        self.assertEqual(first, (2, 6, 24, 36, 36, 24))
        self.assertEqual(Car.objects.filter(status=Car.Status.SOLD).count(), 24)
        self.assertEqual(Car.objects.filter(status=Car.Status.RESERVED).count(), 6)
        self.assertEqual(Car.objects.filter(status=Car.Status.AVAILABLE).count(), 6)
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

    def test_seed_reset_recreates_data(self):
        call_command("seed_demo", stdout=StringIO())
        first = demo_counts()
        call_command("seed_demo", "--reset", stdout=StringIO())
        self.assertEqual(demo_counts(), first)
