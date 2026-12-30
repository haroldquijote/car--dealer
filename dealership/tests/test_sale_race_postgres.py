import time
import unittest
from datetime import timedelta
from decimal import Decimal
from threading import Barrier, Event, Thread

from django.db import connection, transaction
from django.test import Client, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from dealership.models import Agent, Car, Customer, Manager, Sale
from dealership.services import cancel_sale, create_sale

from .test_sale_cancel import REASON, make_user

SOLD_MESSAGE = "This car is already marked as sold."
WAIT = 20


@unittest.skipUnless(connection.vendor == "postgresql", "Needs PostgreSQL row locks.")
class TwoPeopleAtOnceTests(TransactionTestCase):
    """Two requests at once for the same car. PostgreSQL only: needs committed rows and locks."""

    def setUp(self):
        manager = Manager.objects.create(name="Maria Santos")
        self.agent = Agent.objects.create(manager=manager, name="Juan Dela Cruz")
        self.other_agent = Agent.objects.create(manager=manager, name="Liza Mercado")
        self.first_buyer = Customer.objects.create(name="Carlo Ramos", agent=self.other_agent)
        self.second_buyer = Customer.objects.create(name="Paolo Reyes", agent=self.other_agent)
        self.car = Car.objects.create(
            vin="JTDB0000000000801",
            make="Toyota",
            model="Corolla",
            year=2024,
            price=Decimal("1350000.00"),
        )
        self.car.agents.add(self.agent, self.other_agent)
        self.owner = make_user("owner", superuser=True)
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

    def sale_form_data(self):
        sold_at = (timezone.localtime() - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
        return {
            "car": str(self.car.pk),
            "customer": str(self.second_buyer.pk),
            "agent": str(self.agent.pk),
            "sale_price": "1250000.00",
            "sold_at": sold_at,
        }

    def admin_add_data(self):
        sold_at = timezone.localtime() - timedelta(hours=1)
        return {
            "car": str(self.car.pk),
            "customer": str(self.second_buyer.pk),
            "agent": str(self.agent.pk),
            "sale_price": "1250000.00",
            "sold_at_0": sold_at.strftime("%Y-%m-%d"),
            "sold_at_1": sold_at.strftime("%H:%M:%S"),
        }

    def logged_in_client(self):
        client = Client()
        client.force_login(self.owner)
        return client

    def assert_one_sale_to_the_first_buyer(self):
        self.assertEqual(Sale.objects.count(), 1)
        sale = Sale.objects.get()
        self.assertEqual(sale.customer, self.first_buyer)
        self.second_buyer.refresh_from_db()
        self.assertEqual(self.second_buyer.agent, self.other_agent)

    def test_two_people_selling_the_same_car_through_the_app_give_one_sale(self):
        outcomes = {}
        release = self.hold_transaction_open(
            lambda: create_sale(
                car=self.car,
                customer=self.first_buyer,
                agent=self.agent,
                sale_price=Decimal("1200000.00"),
            ),
            outcomes,
        )
        client = self.logged_in_client()
        url = reverse("dealership:sale_create")
        data = self.sale_form_data()
        sender = self.send_in_thread("second", lambda: client.post(url, data), outcomes)
        self.wait_until_blocked()
        release.set()
        sender.join(timeout=WAIT)

        self.assertNotIn("second_error", outcomes)
        response = outcomes["second"]
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["form"].errors["car"], [SOLD_MESSAGE])
        self.assertContains(response, SOLD_MESSAGE)
        self.assertContains(response, 'value="1250000.00"')
        self.assertContains(response, f'value="{self.second_buyer.pk}" selected')
        self.assert_one_sale_to_the_first_buyer()

    def test_two_people_selling_the_same_car_through_the_admin_give_one_sale(self):
        outcomes = {}
        release = self.hold_transaction_open(
            lambda: create_sale(
                car=self.car,
                customer=self.first_buyer,
                agent=self.agent,
                sale_price=Decimal("1200000.00"),
            ),
            outcomes,
        )
        client = self.logged_in_client()
        url = reverse("admin:dealership_sale_add")
        data = self.admin_add_data()
        sender = self.send_in_thread("second", lambda: client.post(url, data), outcomes)
        self.wait_until_blocked()
        release.set()
        sender.join(timeout=WAIT)

        self.assertNotIn("second_error", outcomes)
        response = outcomes["second"]
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context["adminform"].form.errors["car"],
            [SOLD_MESSAGE],
        )
        self.assert_one_sale_to_the_first_buyer()

    def test_admin_edit_overlapping_a_cancel_is_refused_and_the_cancel_is_kept(self):
        sale = create_sale(
            car=self.car,
            customer=self.first_buyer,
            agent=self.agent,
            sale_price=Decimal("1200000.00"),
        )
        outcomes = {}
        release = self.hold_transaction_open(
            lambda: cancel_sale(sale=sale, user=self.manager_user, reason=REASON),
            outcomes,
        )
        client = self.logged_in_client()
        url = reverse("admin:dealership_sale_change", args=[sale.pk])
        sold_at = timezone.localtime(sale.sold_at)
        data = {
            "car": str(self.car.pk),
            "customer": str(self.first_buyer.pk),
            "agent": str(self.agent.pk),
            "sale_price": "1100000.00",
            "sold_at_0": sold_at.strftime("%Y-%m-%d"),
            "sold_at_1": sold_at.strftime("%H:%M:%S"),
        }
        sender = self.send_in_thread("admin", lambda: client.post(url, data), outcomes)
        self.wait_until_blocked()
        release.set()
        sender.join(timeout=WAIT)

        self.assertNotIn("admin_error", outcomes)
        self.assertEqual(outcomes["admin"].status_code, 302)
        sale.refresh_from_db()
        self.assertIsNotNone(sale.cancelled_at)
        self.assertEqual(sale.sale_price, Decimal("1200000.00"))
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.AVAILABLE)


@unittest.skipUnless(connection.vendor == "postgresql", "Needs PostgreSQL row locks.")
class TwoCancelsOfOneCustomerTests(TransactionTestCase):
    """Two cancels of one customer's sales at once: no deadlock, and the customer ends with B."""

    def setUp(self):
        manager = Manager.objects.create(name="Maria Santos")
        self.agent_a = Agent.objects.create(manager=manager, name="Juan Dela Cruz")
        self.agent_b = Agent.objects.create(manager=manager, name="Liza Mercado")
        self.customer = Customer.objects.create(name="Carlo Ramos", agent=self.agent_b)
        self.first_car = Car.objects.create(
            vin="JTDB0000000000811",
            make="Toyota",
            model="Corolla",
            year=2024,
            price=Decimal("1350000.00"),
        )
        self.second_car = Car.objects.create(
            vin="JTDB0000000000812",
            make="Honda",
            model="Civic",
            year=2023,
            price=Decimal("900000.00"),
        )
        for car in [self.first_car, self.second_car]:
            car.agents.add(self.agent_a, self.agent_b)
        self.first = create_sale(
            car=self.first_car,
            customer=self.customer,
            agent=self.agent_a,
            sale_price=Decimal("1300000.00"),
        )
        self.second = create_sale(
            car=self.second_car,
            customer=self.customer,
            agent=self.agent_a,
            sale_price=Decimal("850000.00"),
        )
        self.manager_user = make_user("maria", manager=True)
        self.threads = []

    def tearDown(self):
        for thread in self.threads:
            thread.join(timeout=WAIT)

    def test_both_cancelled_at_once_end_with_the_agent_before_the_first(self):
        outcomes = {}
        barrier = Barrier(2)

        def cancel_when_both_are_ready(sale):
            def action():
                barrier.wait(timeout=WAIT)
                return cancel_sale(
                    sale=Sale.objects.get(pk=sale.pk), user=self.manager_user, reason=REASON
                )

            return action

        threads = [
            self.start_inner(sale, cancel_when_both_are_ready(sale), outcomes)
            for sale in (self.first, self.second)
        ]
        for thread in threads:
            thread.join(timeout=WAIT)

        for sale in (self.first, self.second):
            self.assertNotIsInstance(outcomes.get(sale.pk), Exception, outcomes.get(sale.pk))
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.agent, self.agent_b)

    def start_inner(self, sale, action, outcomes):
        def run():
            try:
                outcomes[sale.pk] = action()
            except Exception as error:
                outcomes[sale.pk] = error
            finally:
                connection.close()

        thread = Thread(target=run)
        self.threads.append(thread)
        thread.start()
        return thread

    def test_later_cancel_waits_for_the_earlier_one_then_ends_with_b(self):
        outcomes = {}
        holding, release = Event(), Event()

        def hold_first():
            try:
                with transaction.atomic():
                    cancel_sale(sale=self.first, user=self.manager_user, reason=REASON)
                    holding.set()
                    release.wait(timeout=WAIT)
            except Exception as error:
                outcomes["holder"] = error
                holding.set()
            finally:
                connection.close()

        holder = Thread(target=hold_first)
        self.threads.append(holder)
        holder.start()
        self.assertTrue(holding.wait(timeout=WAIT))
        waiter = self.start_inner(
            self.second,
            lambda: cancel_sale(
                sale=Sale.objects.get(pk=self.second.pk), user=self.manager_user, reason=REASON
            ),
            outcomes,
        )
        self.wait_until_blocked()
        release.set()
        waiter.join(timeout=WAIT)
        holder.join(timeout=WAIT)

        self.assertNotIn("holder", outcomes)
        self.assertNotIsInstance(outcomes.get(self.second.pk), Exception)
        self.customer.refresh_from_db()
        self.assertEqual(self.customer.agent, self.agent_b)

    def wait_until_blocked(self):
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
        self.fail("The second cancel never waited for the first.")


@unittest.skipUnless(connection.vendor == "postgresql", "Needs PostgreSQL row locks.")
class CancelWhileAnotherSaleIsBeingSavedTests(TransactionTestCase):
    """A sale for the customer is saved while an earlier sale is cancelled. PostgreSQL only."""

    def setUp(self):
        manager = Manager.objects.create(name="Maria Santos")
        self.liza = Agent.objects.create(manager=manager, name="Liza Mercado")
        self.juan = Agent.objects.create(manager=manager, name="Juan Dela Cruz")
        self.paolo = Agent.objects.create(manager=manager, name="Paolo Reyes")
        self.customer = Customer.objects.create(name="Carlo Ramos", agent=self.liza)
        self.first_car = Car.objects.create(
            vin="JTDB0000000000821",
            make="Toyota",
            model="Corolla",
            year=2024,
            price=Decimal("1350000.00"),
        )
        self.second_car = Car.objects.create(
            vin="JTDB0000000000822",
            make="Honda",
            model="Civic",
            year=2023,
            price=Decimal("900000.00"),
        )
        self.first_car.agents.add(self.juan, self.liza)
        self.second_car.agents.add(self.paolo, self.juan)
        self.first = create_sale(
            car=self.first_car,
            customer=self.customer,
            agent=self.juan,
            sale_price=Decimal("1300000.00"),
        )
        self.manager_user = make_user("maria", manager=True)
        self.threads = []

    def tearDown(self):
        for thread in self.threads:
            thread.join(timeout=WAIT)

    def test_cancel_waits_for_a_sale_being_saved_and_passes_the_agent_on(self):
        holding, release = Event(), Event()
        outcomes = {}

        def hold_paolos_sale():
            try:
                with transaction.atomic():
                    outcomes["paolo"] = create_sale(
                        car=self.second_car,
                        customer=self.customer,
                        agent=self.paolo,
                        sale_price=Decimal("850000.00"),
                    )
                    holding.set()
                    release.wait(timeout=WAIT)
            except Exception as error:
                outcomes["paolo_error"] = error
                holding.set()
            finally:
                connection.close()

        def cancel_juans_sale():
            try:
                cancel_sale(sale=self.first, user=self.manager_user, reason=REASON)
                outcomes["cancel"] = "cancelled"
            except Exception as error:
                outcomes["cancel_error"] = error
            finally:
                connection.close()

        holder = Thread(target=hold_paolos_sale)
        self.threads.append(holder)
        holder.start()
        self.assertTrue(holding.wait(timeout=WAIT))
        canceller = Thread(target=cancel_juans_sale)
        self.threads.append(canceller)
        canceller.start()
        self.wait_until_blocked()
        release.set()
        holder.join(timeout=WAIT)
        canceller.join(timeout=WAIT)

        self.assertNotIn("paolo_error", outcomes)
        self.assertNotIn("cancel_error", outcomes)
        self.assertEqual(outcomes["cancel"], "cancelled")
        # Paolo's sale committed first and is now the one that counts.
        paolos = Sale.objects.get(car=self.second_car)
        self.assertEqual(self.customer_agent(), self.paolo)
        cancel_sale(sale=paolos, user=self.manager_user, reason=REASON)
        self.assertEqual(self.customer_agent(), self.liza)

    def customer_agent(self):
        self.customer.refresh_from_db()
        return self.customer.agent

    def wait_until_blocked(self):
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
        self.fail("The cancel never waited for the sale being saved.")
