"""Reservations at the same time as another reservation or a sale (CD-21).

PostgreSQL only: the locks and the committed rows are what is being tested.
"""

import time
import unittest
from decimal import Decimal
from threading import Event, Thread

from django.db import connection, transaction
from django.test import Client, TransactionTestCase
from django.urls import reverse

from dealership.models import Agent, Car, Customer, Manager, Reservation, Sale
from dealership.services import create_sale, reserve_car

from .test_sale_cancel import make_user

WAIT = 20
RESERVED_OTHER = "This car is reserved for another customer."
SOLD = "This car is already marked as sold."


@unittest.skipUnless(connection.vendor == "postgresql", "Needs PostgreSQL row locks.")
class ReservationRaceTests(TransactionTestCase):
    def setUp(self):
        manager = Manager.objects.create(name="Maria Santos")
        self.ana = Agent.objects.create(manager=manager, name="Ana Reyes", user=make_user("ana"))
        self.ben = Agent.objects.create(manager=manager, name="Ben Cruz", user=make_user("ben"))
        self.ana_customer = Customer.objects.create(name="Carlo Ramos", agent=self.ana)
        self.ben_customer = Customer.objects.create(name="Liza Mercado", agent=self.ben)
        self.car = Car.objects.create(
            vin="JTDB0000000000950",
            make="Toyota",
            model="Vios",
            year=2024,
            price=Decimal("900000.00"),
        )
        self.car.agents.add(self.ana, self.ben)
        self.manager_user = make_user("maria", manager=True)
        self.threads = []

    def tearDown(self):
        for thread in self.threads:
            thread.join(timeout=WAIT)

    def hold_transaction_open(self, action, outcomes):
        """Run `action` in a transaction on another connection; hold its locks until released."""
        holding = Event()
        release = Event()

        def run():
            try:
                with transaction.atomic():
                    outcomes["holder"] = action()
                    holding.set()
                    release.wait(timeout=WAIT)
            except Exception as error:  # Recorded so the test can report it.
                outcomes["holder_error"] = error
                holding.set()
            finally:
                connection.close()

        thread = Thread(target=run)
        self.threads.append(thread)
        thread.start()
        self.assertTrue(holding.wait(timeout=WAIT), "The first transaction never started.")
        self.assertNotIn("holder_error", outcomes)
        return release

    def send_in_thread(self, name, call, outcomes):
        def run():
            try:
                outcomes[name] = call()
            except Exception as error:
                outcomes[name + "_error"] = error
            finally:
                connection.close()

        thread = Thread(target=run)
        self.threads.append(thread)
        thread.start()
        return thread

    def wait_until_blocked(self):
        """Wait until some other connection is waiting for a row lock."""
        deadline = time.monotonic() + WAIT
        while time.monotonic() < deadline:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND wait_event_type = 'Lock'"
                )
                if cursor.fetchone()[0]:
                    return
            time.sleep(0.05)
        self.fail("The second request never waited for the car lock.")

    def test_two_people_reserving_the_same_car_give_one_reservation(self):
        outcomes = {}
        release = self.hold_transaction_open(
            lambda: reserve_car(
                car=self.car,
                customer=self.ana_customer,
                agent=self.ana,
                user=self.ana.user,
            ),
            outcomes,
        )
        client = Client()
        client.force_login(self.ben.user)
        url = reverse("dealership:car_reserve", args=[self.car.pk])
        data = {"customer": str(self.ben_customer.pk), "agent": str(self.ben.pk)}
        sender = self.send_in_thread("second", lambda: client.post(url, data), outcomes)
        self.wait_until_blocked()
        release.set()
        sender.join(timeout=WAIT)

        self.assertNotIn("second_error", outcomes)
        response = outcomes["second"]
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, RESERVED_OTHER)
        self.assertEqual(Reservation.objects.filter(car=self.car).count(), 1)
        self.assertEqual(Reservation.objects.get().customer, self.ana_customer)

    def test_a_sale_to_another_customer_waits_for_a_reservation_and_is_refused(self):
        outcomes = {}
        release = self.hold_transaction_open(
            lambda: reserve_car(
                car=self.car,
                customer=self.ana_customer,
                agent=self.ana,
                user=self.manager_user,
            ),
            outcomes,
        )
        sender = self.send_in_thread(
            "sale",
            lambda: create_sale(
                car=self.car,
                customer=self.ben_customer,
                agent=self.ben,
                sale_price=Decimal("850000.00"),
            ),
            outcomes,
        )
        self.wait_until_blocked()
        release.set()
        sender.join(timeout=WAIT)

        error = outcomes.get("sale_error")
        self.assertIsNotNone(error, "The sale should have been refused.")
        self.assertIn(RESERVED_OTHER, str(error))
        self.assertFalse(Sale.objects.exists())
        self.assertEqual(Reservation.objects.get().ended_at, None)

    def test_a_reservation_waits_for_a_sale_and_is_refused(self):
        outcomes = {}
        release = self.hold_transaction_open(
            lambda: create_sale(
                car=self.car,
                customer=self.ben_customer,
                agent=self.ben,
                sale_price=Decimal("850000.00"),
            ),
            outcomes,
        )
        sender = self.send_in_thread(
            "reserve",
            lambda: reserve_car(
                car=self.car,
                customer=self.ana_customer,
                agent=self.ana,
                user=self.manager_user,
            ),
            outcomes,
        )
        self.wait_until_blocked()
        release.set()
        sender.join(timeout=WAIT)

        error = outcomes.get("reserve_error")
        self.assertIsNotNone(error, "The reservation should have been refused.")
        self.assertIn(SOLD, str(error))
        self.assertFalse(Reservation.objects.exists())
        self.assertEqual(Sale.objects.count(), 1)
