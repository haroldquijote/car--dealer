from decimal import Decimal

from django.core.management import call_command
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder
from django.test import TransactionTestCase
from django.utils import timezone

from dealership.models import Agent, Car, Customer, Manager

from .test_sale_cancel import REASON, make_user

LATEST = "0003_sale_previous_agent"
BEFORE = "0002_sale_cancellation"


def insert_sale_like_the_older_image(car, customer, agent):
    """Insert a sale with only the columns that existed before 0003, as the older image does."""
    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO dealership_sale "
            "(car_id, customer_id, agent_id, sale_price, sold_at, cancel_reason) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            [car.pk, customer.pk, agent.pk, "1300000.00", timezone.now(), ""],
        )
        cursor.execute("SELECT max(id) FROM dealership_sale")
        return cursor.fetchone()[0]


def sale_columns(sale_id):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT previous_agent_id, previous_agent_recorded FROM dealership_sale WHERE id = %s",
            [sale_id],
        )
        return cursor.fetchone()


def applied(name):
    return ("dealership", name) in MigrationRecorder(connection).applied_migrations()


class MigrationFixtureMixin:
    def setUp(self):
        super().setUp()
        # Always leave the database at the latest migration, even if a test fails midway.
        self.addCleanup(call_command, "migrate", "dealership", verbosity=0)
        manager = Manager.objects.create(name="Maria Santos")
        self.agent = Agent.objects.create(manager=manager, name="Juan Dela Cruz")
        self.other_agent = Agent.objects.create(manager=manager, name="Liza Mercado")
        self.customer = Customer.objects.create(name="Carlo Ramos", agent=self.other_agent)
        self.car = Car.objects.create(
            vin="JTDB0000000000901",
            make="Toyota",
            model="Corolla",
            year=2024,
            price=Decimal("1350000.00"),
        )
        self.car.agents.add(self.agent)
        self.manager_user = make_user("maria", manager=True)


class ForwardMigrationTests(MigrationFixtureMixin, TransactionTestCase):
    def test_existing_sales_are_not_recorded_and_are_not_rewritten(self):
        call_command("migrate", "dealership", "0002", verbosity=0)
        sale_id = insert_sale_like_the_older_image(self.car, self.customer, self.agent)
        call_command("migrate", "dealership", verbosity=0)
        self.assertTrue(applied(LATEST))
        self.assertEqual(sale_columns(sale_id), (None, False))

    def test_the_older_image_can_still_record_a_sale_after_the_forward_migration(self):
        call_command("migrate", "dealership", verbosity=0)
        sale_id = insert_sale_like_the_older_image(self.car, self.customer, self.agent)
        self.assertEqual(sale_columns(sale_id), (None, False))

    def test_the_older_image_can_still_cancel_a_sale_after_the_forward_migration(self):
        call_command("migrate", "dealership", verbosity=0)
        sale_id = insert_sale_like_the_older_image(self.car, self.customer, self.agent)
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE dealership_sale SET cancelled_at = %s, cancelled_by_id = %s, "
                "cancel_reason = %s WHERE id = %s",
                [timezone.now(), self.manager_user.pk, REASON, sale_id],
            )
        self.assertEqual(sale_columns(sale_id), (None, False))


class ReverseMigrationTests(MigrationFixtureMixin, TransactionTestCase):
    def test_reverse_to_0002_works_with_sales_and_none_cancelled(self):
        call_command("migrate", "dealership", verbosity=0)
        sale_id = insert_sale_like_the_older_image(self.car, self.customer, self.agent)
        call_command("migrate", "dealership", "0002", verbosity=0)
        self.assertFalse(applied(LATEST))
        self.assertTrue(applied(BEFORE))
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM dealership_sale WHERE id = %s", [sale_id])
            self.assertEqual(cursor.fetchone()[0], 1)

    def test_reverse_to_0001_is_refused_by_0003_before_anything_is_dropped(self):
        call_command("migrate", "dealership", verbosity=0)
        sale_id = insert_sale_like_the_older_image(self.car, self.customer, self.agent)
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE dealership_sale SET cancelled_at = %s, cancelled_by_id = %s, "
                "cancel_reason = %s WHERE id = %s",
                [timezone.now(), self.manager_user.pk, REASON, sale_id],
            )
        with self.assertRaisesMessage(RuntimeError, "Cannot reverse migration 0003"):
            call_command("migrate", "dealership", "0001", verbosity=0)
        self.assertTrue(applied(LATEST))
        self.assertTrue(applied(BEFORE))
        self.assertEqual(sale_columns(sale_id), (None, False))

    def test_0002_guard_still_refuses_when_it_is_reached(self):
        # Reversing 0003 is allowed while nothing is cancelled. Then an older image cancels a
        # sale, and reversing 0002 must still be refused.
        call_command("migrate", "dealership", "0002", verbosity=0)
        sale_id = insert_sale_like_the_older_image(self.car, self.customer, self.agent)
        with connection.cursor() as cursor:
            cursor.execute(
                "UPDATE dealership_sale SET cancelled_at = %s, cancelled_by_id = %s, "
                "cancel_reason = %s WHERE id = %s",
                [timezone.now(), self.manager_user.pk, REASON, sale_id],
            )
        with self.assertRaisesMessage(RuntimeError, "Cannot reverse migration 0002"):
            call_command("migrate", "dealership", "0001", verbosity=0)
        self.assertTrue(applied(BEFORE))
