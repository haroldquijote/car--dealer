from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core.management import call_command
from django.db import DataError, IntegrityError, connection, transaction
from django.db.migrations.recorder import MigrationRecorder
from django.test import TransactionTestCase
from django.utils import timezone

from dealership.models import (
    Agent,
    Car,
    CarPhoto,
    Customer,
    Manager,
    Reservation,
    Sale,
    dealership_today,
)
from dealership.services import create_sale

from .test_sale_cancel import make_user

LATEST = "0006_car_rules"
BEFORE = "0005_reservation"


def applied(name):
    return ("dealership", name) in MigrationRecorder(connection).applied_migrations()


def make_car(vin, year=2024, price=Decimal("850000.00"), make="Toyota", model="Vios"):
    return Car.objects.create(vin=vin, make=make, model=model, year=year, price=price)


class CarRulesMigrationTests(TransactionTestCase):
    def setUp(self):
        super().setUp()
        # Always leave the database at the latest migration, even if a test fails midway.
        self.addCleanup(call_command, "migrate", "dealership", verbosity=0)
        # Runs before the migrate above: a bad car left in place would stop that migrate.
        self.addCleanup(self.remove_cars)
        # Build the data while the database is still on the older schema, without the new rules.
        call_command("migrate", "dealership", BEFORE, verbosity=0)
        self.manager = Manager.objects.create(name="Maria Santos")
        self.agent = Agent.objects.create(manager=self.manager, name="Juan Dela Cruz")
        self.customer = Customer.objects.create(name="Carlo Ramos", agent=self.agent)
        self.user = make_user("maria", manager=True)

    def remove_cars(self):
        Reservation.objects.all().delete()
        Sale.objects.all().delete()
        CarPhoto.objects.all().delete()
        Car.objects.all().delete()

    def run_forward(self):
        call_command("migrate", "dealership", verbosity=0)

    def vins(self):
        return sorted(Car.objects.values_list("vin", flat=True))


class ConvertingDemoVinsTests(CarRulesMigrationTests):
    def test_demo_vins_are_converted_and_sales_reservations_and_photos_are_kept(self):
        demo = make_car("DEMO0000000000007")
        demo.agents.add(self.agent)
        sale = create_sale(
            car=demo, customer=self.customer, agent=self.agent, sale_price=Decimal("1")
        )
        photo = CarPhoto.objects.create(car=demo, image="cars/2026/01/demo.jpg", is_primary=True)
        held = make_car("DEMO0000000000008", model="Fortuner")
        held.agents.add(self.agent)
        reservation = Reservation.objects.create(
            car=held,
            customer=self.customer,
            agent=self.agent,
            end_date=timezone.localdate() + timedelta(days=7),
        )
        self.run_forward()
        self.assertTrue(applied(LATEST))
        demo.refresh_from_db()
        held.refresh_from_db()
        self.assertEqual(demo.vin, "DEM00000000000007")
        self.assertEqual(held.vin, "DEM00000000000008")
        sale.refresh_from_db()
        self.assertEqual(sale.car_id, demo.pk)
        self.assertEqual(CarPhoto.objects.get(pk=photo.pk).car_id, demo.pk)
        self.assertEqual(Reservation.objects.get(pk=reservation.pk).car_id, held.pk)

    def test_a_vin_that_is_already_converted_is_left_alone(self):
        make_car("DEM00000000000009")
        self.run_forward()
        self.assertEqual(self.vins(), ["DEM00000000000009"])


class StopsOnBadCarsTests(CarRulesMigrationTests):
    def test_another_bad_car_stops_the_update_and_changes_nothing(self):
        make_car("DEMO0000000000007")
        bad = make_car("jtdb0000000000901")
        with self.assertRaisesMessage(RuntimeError, "Migration 0006 stopped"):
            self.run_forward()
        self.assertFalse(applied(LATEST))
        self.assertEqual(self.vins(), ["DEMO0000000000007", "jtdb0000000000901"])
        self.assertTrue(Car.objects.filter(pk=bad.pk).exists())

    def test_every_bad_car_is_listed_with_what_is_wrong(self):
        lower = make_car("jtdb0000000000901")
        old = make_car("JTDB0000000000902", year=1979)
        free = make_car("JTDB0000000000903", price=Decimal("0"))
        short = make_car("JTDB000000000904")
        with self.assertRaises(RuntimeError) as raised:
            self.run_forward()
        message = str(raised.exception)
        self.assertIn(f"Car {lower.pk} (", message)
        self.assertIn("lower-case", message)
        self.assertIn(f"Car {old.pk} (", message)
        self.assertIn("year 1979 is before 1981", message)
        self.assertIn(f"Car {free.pk} (", message)
        self.assertIn("price must be above zero", message)
        self.assertIn(f"Car {short.pk} (", message)
        self.assertIn("has 16 characters, not 17", message)
        self.assertEqual(
            self.vins(),
            sorted(
                ["jtdb0000000000901", "JTDB0000000000902", "JTDB0000000000903", "JTDB000000000904"]
            ),
        )

    def test_a_converted_vin_that_would_collide_stops_the_update(self):
        make_car("DEMO0000000000007")
        make_car("DEM00000000000007", model="Fortuner")
        with self.assertRaisesMessage(RuntimeError, "already has"):
            self.run_forward()
        self.assertFalse(applied(LATEST))
        self.assertEqual(self.vins(), ["DEM00000000000007", "DEMO0000000000007"])

    def test_next_year_passes(self):
        make_car("JTDB0000000000905", year=dealership_today().year + 1)
        self.run_forward()
        self.assertTrue(applied(LATEST))

    def test_the_year_after_next_stops_the_update_and_changes_nothing(self):
        newest = dealership_today().year + 1
        make_car("DEMO0000000000007")
        allowed = make_car("JTDB0000000000905", year=newest)
        future = make_car("JTDB0000000000906", year=newest + 1)
        with self.assertRaises(RuntimeError) as raised:
            self.run_forward()
        message = str(raised.exception)
        self.assertIn(f"Car {future.pk} (", message)
        self.assertIn(f"year {newest + 1} is after {newest}, the newest year allowed", message)
        self.assertNotIn(f"Car {allowed.pk} (", message)
        self.assertFalse(applied(LATEST))
        self.assertEqual(
            self.vins(), ["DEMO0000000000007", "JTDB0000000000905", "JTDB0000000000906"]
        )
        future.refresh_from_db()
        self.assertEqual(future.year, newest + 1)

    def test_a_demo_car_with_a_year_too_far_ahead_is_listed_too(self):
        demo = make_car("DEMO0000000000007", year=2099)
        with self.assertRaisesMessage(RuntimeError, f"Car {demo.pk} (2099 "):
            self.run_forward()
        self.assertFalse(applied(LATEST))
        self.assertEqual(self.vins(), ["DEMO0000000000007"])


class NewestYearFollowsManilaTests(CarRulesMigrationTests):
    def run_forward_at(self, *moment):
        with patch("django.utils.timezone.now", return_value=datetime(*moment, tzinfo=UTC)):
            self.run_forward()

    def test_after_midnight_in_manila_the_new_year_counts(self):
        # 17:00 UTC on 31 December 2026 is 1:00 AM on 1 January 2027 in Manila.
        make_car("JTDB0000000000905", year=2028)
        self.run_forward_at(2026, 12, 31, 17, 0)
        self.assertTrue(applied(LATEST))

    def test_before_midnight_in_manila_the_old_year_counts(self):
        # 15:00 UTC on 31 December 2026 is 11:00 PM on 31 December 2026 in Manila.
        make_car("JTDB0000000000905", year=2028)
        with self.assertRaisesMessage(RuntimeError, "year 2028 is after 2027"):
            self.run_forward_at(2026, 12, 31, 15, 0)
        self.assertFalse(applied(LATEST))


class ConstraintsAfterTheUpdateTests(CarRulesMigrationTests):
    def test_the_database_refuses_bad_cars_after_the_update(self):
        self.run_forward()
        cases = {
            "small letters": {"vin": "jtdb0000000000901"},
            "letter O": {"vin": "JTDB000000000O901"},
            "year 1980": {"vin": "JTDB0000000000906", "year": 1980},
            "price 0": {"vin": "JTDB0000000000907", "price": Decimal("0")},
        }
        for label, fields in cases.items():
            with self.subTest(label):
                with self.assertRaises((IntegrityError, DataError)):
                    with transaction.atomic():
                        make_car(
                            **{
                                "vin": fields["vin"],
                                "year": fields.get("year", 2024),
                                "price": fields.get("price", Decimal("1")),
                            }
                        )
        self.assertEqual(self.vins(), [])


class ReverseMigrationTests(CarRulesMigrationTests):
    def test_reversing_drops_the_rules_and_keeps_the_converted_vins(self):
        make_car("DEMO0000000000007")
        self.run_forward()
        call_command("migrate", "dealership", BEFORE, verbosity=0)
        self.assertFalse(applied(LATEST))
        self.assertEqual(self.vins(), ["DEM00000000000007"])
        # The old rules are back: a price of zero is allowed, a negative price is not.
        make_car("jtdb0000000000901", price=Decimal("0"))
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                make_car("JTDB0000000000902", price=Decimal("-1"))

    def test_updating_again_after_a_reverse_accepts_next_year_and_lists_a_later_one(self):
        newest = dealership_today().year + 1
        make_car("JTDB0000000000905", year=newest)
        self.run_forward()
        call_command("migrate", "dealership", BEFORE, verbosity=0)
        self.run_forward()
        self.assertTrue(applied(LATEST))
        # The database never limits the newest year, so a car can be saved past the form's check.
        make_car("JTDB0000000000906", year=newest + 1)
        call_command("migrate", "dealership", BEFORE, verbosity=0)
        with self.assertRaisesMessage(RuntimeError, f"year {newest + 1} is after {newest}"):
            self.run_forward()
        self.assertFalse(applied(LATEST))
