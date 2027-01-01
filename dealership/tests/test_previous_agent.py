from datetime import timedelta
from decimal import Decimal

from django.db import IntegrityError, connection, transaction
from django.db.models import ProtectedError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from dealership.models import Agent, Car, Customer, CustomerAgentOutcome, Manager, Sale
from dealership.services import cancel_sale, create_sale

from .test_sale_cancel import REASON, make_user, record_row_locks

VIN_PREFIX = "JTDB00000000006"


def make_car(suffix):
    return Car.objects.create(
        vin=VIN_PREFIX + suffix,
        make="Toyota",
        model="Corolla",
        year=2024,
        price=Decimal("1350000.00"),
    )


class AgentFixtureMixin:
    def setUp(self):
        super().setUp()
        manager = Manager.objects.create(name="Maria Santos")
        self.agent_a = Agent.objects.create(manager=manager, name="Juan Dela Cruz")
        self.agent_b = Agent.objects.create(manager=manager, name="Liza Mercado")
        self.agent_c = Agent.objects.create(manager=manager, name="Paolo Reyes")
        # The customer's agent before any sale in these tests is B.
        self.customer = Customer.objects.create(name="Carlo Ramos", agent=self.agent_b)
        self.car = make_car("01")
        self.car.agents.add(self.agent_a, self.agent_b)
        self.car2 = make_car("02")
        self.car2.agents.add(self.agent_a, self.agent_b)
        self.manager_user = make_user("maria", manager=True)
        self.owner = make_user("owner", superuser=True)

    def sell(self, car=None, customer=None, agent=None):
        return create_sale(
            car=car or self.car,
            customer=customer or self.customer,
            agent=agent or self.agent_a,
            sale_price=Decimal("1300000.00"),
        )

    def customer_agent(self):
        self.customer.refresh_from_db()
        return self.customer.agent

    def cancel(self, sale):
        cancel_sale(sale=sale, user=self.manager_user, reason=REASON)
        return self.customer_agent()


class CustomerAgentRuleTests(AgentFixtureMixin, TestCase):
    def test_cancel_returns_the_customer_to_the_agent_before_the_sale(self):
        sale = self.sell()
        self.assertEqual(self.customer_agent(), self.agent_a)
        self.assertEqual(self.cancel(sale), self.agent_b)

    def test_no_agent_before_the_sale_means_no_agent_after_cancelling(self):
        self.customer.agent = None
        self.customer.save()
        sale = self.sell()
        self.assertEqual(self.customer_agent(), self.agent_a)
        sale.refresh_from_db()
        self.assertTrue(sale.previous_agent_recorded)
        self.assertIsNone(sale.previous_agent_id)
        self.assertIsNone(self.cancel(sale))

    def test_sale_recorded_before_this_change_keeps_the_current_agent(self):
        sale = self.sell()
        Sale.objects.filter(pk=sale.pk).update(
            previous_agent=None, previous_agent_recorded=False, given_agent=None
        )
        self.assertEqual(self.cancel(sale), self.agent_a)

    def test_agent_changed_after_the_sale_is_left_alone(self):
        sale = self.sell()
        self.customer.agent = self.agent_c
        self.customer.save()
        self.assertEqual(self.cancel(sale), self.agent_c)

    def test_later_counting_sale_keeps_the_current_agent(self):
        sale = self.sell()
        self.sell(car=self.car2)  # Recorded later, still counts.
        self.assertEqual(self.cancel(sale), self.agent_a)

    def test_later_sale_that_is_itself_cancelled_does_not_block_the_return(self):
        first = self.sell()
        second = self.sell(car=self.car2)
        cancel_sale(sale=second, user=self.manager_user, reason=REASON)
        self.assertEqual(self.cancel(first), self.agent_b)

    def test_later_counting_sale_is_judged_by_recording_order_not_sold_at(self):
        sale = self.sell()
        later = self.sell(car=self.car2)
        # Backdating the later sale must not make it count as earlier.
        Sale.objects.filter(pk=later.pk).update(sold_at=timezone.now() - timedelta(days=9))
        self.assertEqual(self.cancel(sale), self.agent_a)

    def test_inactive_previous_agent_leaves_the_current_agent(self):
        sale = self.sell()
        self.agent_b.is_active = False
        self.agent_b.save()
        self.assertEqual(self.cancel(sale), self.agent_a)

    def test_same_agent_before_and_after_is_left_as_it_is(self):
        self.customer.agent = self.agent_a
        self.customer.save()
        sale = self.sell()
        outcome = sale.customer_agent_outcome(self.customer)
        self.assertEqual(outcome.kind, CustomerAgentOutcome.STAYS)
        self.assertEqual(self.cancel(sale), self.agent_a)

    def test_sale_remembers_the_agent_read_from_the_locked_customer_row(self):
        stale = Customer.objects.get(pk=self.customer.pk)  # Agent B, as the caller saw it.
        Customer.objects.filter(pk=self.customer.pk).update(agent=None)
        sale = create_sale(
            car=self.car,
            customer=stale,
            agent=self.agent_a,
            sale_price=Decimal("1300000.00"),
        )
        sale.refresh_from_db()
        self.assertTrue(sale.previous_agent_recorded)
        self.assertIsNone(sale.previous_agent_id)

    def test_saving_a_new_sale_directly_remembers_the_agent_too(self):
        sale = Sale(
            car=self.car,
            customer=self.customer,
            agent=self.agent_a,
            sale_price=Decimal("1300000.00"),
        )
        sale.save()
        sale.refresh_from_db()
        self.assertEqual(sale.previous_agent, self.agent_b)
        self.assertTrue(sale.previous_agent_recorded)

    def test_admin_change_of_customer_forgets_the_remembered_agent(self):
        sale = self.sell()
        self.client.force_login(self.owner)
        other = Customer.objects.create(name="Liza Mercado")
        sold_at = timezone.localtime(sale.sold_at)
        response = self.client.post(
            reverse("admin:dealership_sale_change", args=[sale.pk]),
            {
                "car": str(self.car.pk),
                "customer": str(other.pk),
                "agent": str(self.agent_a.pk),
                "sale_price": "1300000.00",
                "sold_at_0": sold_at.strftime("%Y-%m-%d"),
                "sold_at_1": sold_at.strftime("%H:%M:%S"),
            },
        )
        self.assertEqual(response.status_code, 302)
        sale.refresh_from_db()
        self.assertEqual(sale.customer, other)
        self.assertFalse(sale.previous_agent_recorded)
        self.assertIsNone(sale.previous_agent_id)
        self.assertIsNone(sale.given_agent_id)
        # Not recorded, so cancelling leaves the new customer's agent (none) as it is.
        cancel_sale(sale=sale, user=self.manager_user, reason=REASON)
        other.refresh_from_db()
        self.assertIsNone(other.agent)
        self.assertEqual(self.customer_agent(), self.agent_a)


class RememberedAgentAdminTests(AgentFixtureMixin, TestCase):
    def test_remembered_agents_cannot_be_set_in_the_admin(self):
        sale = self.sell()  # Remembers B as the earlier agent, and gives A.
        self.client.force_login(self.owner)
        sold_at = timezone.localtime(sale.sold_at)
        response = self.client.post(
            reverse("admin:dealership_sale_change", args=[sale.pk]),
            {
                "car": str(self.car.pk),
                "customer": str(self.customer.pk),
                "agent": str(self.agent_a.pk),
                "sale_price": "1300000.00",
                "sold_at_0": sold_at.strftime("%Y-%m-%d"),
                "sold_at_1": sold_at.strftime("%H:%M:%S"),
                # Valid values (the flag is on), so only the admin form can stop them.
                "previous_agent": str(self.agent_c.pk),
                "previous_agent_recorded": "on",
                "given_agent": str(self.agent_c.pk),
            },
        )
        self.assertEqual(response.status_code, 302)
        sale.refresh_from_db()
        self.assertEqual(sale.previous_agent, self.agent_b)
        self.assertTrue(sale.previous_agent_recorded)
        self.assertEqual(sale.given_agent, self.agent_a)


class AdminAgentCorrectionTests(AgentFixtureMixin, TestCase):
    """Correcting a sale's agent in the admin never changes what cancelling does."""

    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner)

    def move_customer(self, agent):
        response = self.client.post(
            reverse("admin:dealership_customer_change", args=[self.customer.pk]),
            {
                "name": self.customer.name,
                "email": "",
                "phone": "",
                "address": "",
                "notes": "",
                "agent": str(agent.pk),
            },
        )
        self.assertEqual(response.status_code, 302)

    def correct_sale_agent(self, sale, agent):
        sold_at = timezone.localtime(sale.sold_at)
        response = self.client.post(
            reverse("admin:dealership_sale_change", args=[sale.pk]),
            {
                "car": str(self.car.pk),
                "customer": str(self.customer.pk),
                "agent": str(agent.pk),
                "sale_price": "1300000.00",
                "sold_at_0": sold_at.strftime("%Y-%m-%d"),
                "sold_at_1": sold_at.strftime("%H:%M:%S"),
            },
        )
        self.assertEqual(response.status_code, 302)
        sale.refresh_from_db()
        self.assertEqual(sale.agent, agent)
        self.assertEqual(sale.given_agent, self.agent_a)

    def cancel_page(self, sale):
        return self.client.get(reverse("dealership:sale_cancel", args=[sale.pk]))

    def test_customer_moved_then_sale_corrected_to_the_new_agent_stays_with_it(self):
        sale = self.sell()  # Customer goes from B to A.
        self.move_customer(self.agent_c)
        self.correct_sale_agent(sale, self.agent_c)
        response = self.cancel_page(sale)
        self.assertContains(response, "The customer's agent stays with")
        self.assertContains(response, "<strong>Paolo Reyes</strong>")
        self.assertContains(response, "their agent was changed after this sale")
        cancel_sale(sale=sale, user=self.manager_user, reason=REASON)
        self.assertEqual(self.customer_agent(), self.agent_c)

    def test_sale_corrected_to_another_agent_still_returns_the_customer(self):
        sale = self.sell()
        self.correct_sale_agent(sale, self.agent_c)
        response = self.cancel_page(sale)
        self.assertContains(response, "The customer's agent returns to")
        self.assertContains(response, "<strong>Liza Mercado</strong>")
        self.assertNotContains(response, "changed after this sale")
        cancel_sale(sale=sale, user=self.manager_user, reason=REASON)
        self.assertEqual(self.customer_agent(), self.agent_b)

    def test_sale_corrected_back_to_the_earlier_agent_returns_the_customer(self):
        sale = self.sell()
        self.correct_sale_agent(sale, self.agent_b)
        response = self.cancel_page(sale)
        self.assertContains(response, "The customer's agent returns to")
        self.assertContains(response, "<strong>Liza Mercado</strong>")
        cancel_sale(sale=sale, user=self.manager_user, reason=REASON)
        self.assertEqual(self.customer_agent(), self.agent_b)


class RememberedAgentConstraintTests(AgentFixtureMixin, TestCase):
    def test_database_refuses_an_agent_remembered_without_the_flag(self):
        sale = self.sell()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Sale.objects.filter(pk=sale.pk).update(
                previous_agent=self.agent_c, previous_agent_recorded=False
            )

    def test_database_refuses_a_given_agent_without_the_flag(self):
        sale = self.sell()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Sale.objects.filter(pk=sale.pk).update(
                previous_agent=None, previous_agent_recorded=False
            )

    def test_database_refuses_a_recorded_sale_without_a_given_agent(self):
        sale = self.sell()
        with self.assertRaises(IntegrityError), transaction.atomic():
            Sale.objects.filter(pk=sale.pk).update(given_agent=None)

    def test_no_agent_before_is_allowed_when_recorded(self):
        sale = self.sell()
        Sale.objects.filter(pk=sale.pk).update(previous_agent=None, previous_agent_recorded=True)
        sale.refresh_from_db()
        self.assertTrue(sale.previous_agent_recorded)

    def test_insert_without_the_new_columns_is_not_recorded(self):
        # The rolled-back image inserts sales without these columns.
        with connection.cursor() as cursor:
            cursor.execute(
                f"INSERT INTO {Sale._meta.db_table} "
                "(car_id, customer_id, agent_id, sale_price, sold_at, cancel_reason) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                [self.car.pk, self.customer.pk, self.agent_a.pk, "1300000.00", timezone.now(), ""],
            )
        sale = Sale.objects.get(car=self.car)
        self.assertFalse(sale.previous_agent_recorded)
        self.assertIsNone(sale.previous_agent_id)


class CancelPageWordingTests(AgentFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.manager_user)

    def page(self, sale):
        return self.client.get(reverse("dealership:sale_cancel", args=[sale.pk]))

    def test_page_says_the_agent_returns(self):
        sale = self.sell()
        response = self.page(sale)
        self.assertContains(response, "The customer's agent returns to")
        self.assertContains(response, "<strong>Liza Mercado</strong>")

    def test_page_says_there_will_be_no_agent(self):
        self.customer.agent = None
        self.customer.save()
        sale = self.sell()
        self.assertContains(self.page(sale), "will have no agent")

    def test_page_says_the_agent_stays_and_why(self):
        sale = self.sell()
        self.customer.agent = self.agent_c
        self.customer.save()
        response = self.page(sale)
        self.assertContains(response, "stays with")
        self.assertContains(response, "<strong>Paolo Reyes</strong>")
        self.assertContains(response, "their agent was changed after this sale")

    def test_page_says_same_agent_before_and_after(self):
        self.customer.agent = self.agent_a
        self.customer.save()
        sale = self.sell()
        response = self.page(sale)
        self.assertContains(response, "stays with")
        self.assertContains(response, "they had the same agent before this sale")

    def test_page_and_cancel_agree(self):
        sale = self.sell()
        self.assertContains(self.page(sale), "returns to")
        self.client.post(reverse("dealership:sale_cancel", args=[sale.pk]), {"reason": REASON})
        self.assertEqual(self.customer_agent(), self.agent_b)

    def test_cancelled_sale_page_has_no_agent_text(self):
        sale = self.sell()
        cancel_sale(sale=sale, user=self.manager_user, reason=REASON)
        self.assertNotContains(self.page(sale), "The customer's agent")


class CancelSaleLockOrderTests(AgentFixtureMixin, TestCase):
    def test_recording_a_sale_takes_the_car_lock_then_the_customer_lock(self):
        locks = record_row_locks(self)
        self.sell()
        # The car is locked in create_sale and again in save, then the customer, then the car's
        # holds (checked and closed under the car lock).
        self.assertEqual(locks, ["Car", "Car", "Customer", "Reservation", "Reservation"])


class CancelledSaleAdminLockTests(AgentFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner)
        self.sale = self.sell()
        self.url = reverse("admin:dealership_sale_change", args=[self.sale.pk])

    def change_data(self, **overrides):
        sold_at = timezone.localtime(self.sale.sold_at)
        data = {
            "car": str(self.car.pk),
            "customer": str(self.customer.pk),
            "agent": str(self.agent_a.pk),
            "sale_price": "1100000.00",
            "sold_at_0": sold_at.strftime("%Y-%m-%d"),
            "sold_at_1": sold_at.strftime("%H:%M:%S"),
        }
        data.update(overrides)
        return data

    def test_counting_sale_can_still_be_corrected(self):
        response = self.client.post(self.url, self.change_data())
        self.assertEqual(response.status_code, 302)
        self.sale.refresh_from_db()
        self.assertEqual(self.sale.sale_price, Decimal("1100000.00"))

    def test_cancelled_sale_opens_read_only_in_the_admin(self):
        cancel_sale(sale=self.sale, user=self.manager_user, reason=REASON)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'name="_save"')

    def test_superuser_cannot_save_a_cancelled_sale(self):
        cancel_sale(sale=self.sale, user=self.manager_user, reason=REASON)
        response = self.client.post(self.url, self.change_data(), follow=True)
        self.assertRedirects(response, self.url)
        self.assertContains(response, "This sale was cancelled, so it cannot be changed.")
        self.sale.refresh_from_db()
        self.assertEqual(self.sale.sale_price, Decimal("1300000.00"))
        self.assertIsNotNone(self.sale.cancelled_at)

    def test_sale_cancelled_while_the_edit_page_was_open_is_not_saved(self):
        self.assertEqual(self.client.get(self.url).status_code, 200)
        cancel_sale(sale=self.sale, user=self.manager_user, reason=REASON)
        response = self.client.post(self.url, self.change_data())
        self.assertEqual(response.status_code, 302)
        self.sale.refresh_from_db()
        self.assertEqual(self.sale.sale_price, Decimal("1300000.00"))
        self.assertIsNotNone(self.sale.cancelled_at)
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.AVAILABLE)


class AgentProtectionTests(AgentFixtureMixin, TestCase):
    def test_agent_remembered_by_a_sale_cannot_be_deleted(self):
        self.sell()
        with self.assertRaises(ProtectedError):
            self.agent_b.delete()


class SeveralCancelledSalesTests(AgentFixtureMixin, TestCase):
    """A customer with several sales, cancelled one after another in any order."""

    def setUp(self):
        super().setUp()
        self.car3 = make_car("03")
        self.car3.agents.add(self.agent_a, self.agent_b, self.agent_c)
        self.car2.agents.add(self.agent_c)
        self.agent_d = Agent.objects.create(manager=Manager.objects.get(), name="Dante Lim")
        self.client.force_login(self.manager_user)

    def cancel(self, sale):
        cancel_sale(sale=sale, user=self.manager_user, reason=REASON)

    def page(self, sale):
        return self.client.get(reverse("dealership:sale_cancel", args=[sale.pk]))

    def test_two_sales_cancelled_in_order_end_with_the_agent_before_the_first(self):
        # Customer on B. A sells, then A sells again.
        first = self.sell(agent=self.agent_a)
        second = self.sell(car=self.car2, agent=self.agent_a)
        self.assertContains(self.page(first), "stays with")
        self.cancel(first)
        self.assertEqual(self.customer_agent(), self.agent_a)
        second.refresh_from_db()
        self.assertEqual(second.previous_agent, self.agent_b)  # Passed on by the first cancel.
        # The page for the second sale now tells the truth: cancelling it returns B.
        self.assertContains(self.page(second), "returns to")
        self.assertContains(self.page(second), "<strong>Liza Mercado</strong>")
        self.cancel(second)
        self.assertEqual(self.customer_agent(), self.agent_b)

    def test_a_then_c_sells_cancelled_in_order_stays_with_c_then_ends_with_b(self):
        first = self.sell(agent=self.agent_a)
        second = self.sell(car=self.car2, agent=self.agent_c)
        self.cancel(first)
        self.assertEqual(self.customer_agent(), self.agent_c)
        self.assertContains(self.page(second), "<strong>Liza Mercado</strong>")
        self.cancel(second)
        self.assertEqual(self.customer_agent(), self.agent_b)

    def test_a_then_c_sells_cancelled_in_reverse_order_ends_with_a_then_b(self):
        first = self.sell(agent=self.agent_a)
        second = self.sell(car=self.car2, agent=self.agent_c)
        self.cancel(second)
        self.assertEqual(self.customer_agent(), self.agent_a)
        self.cancel(first)
        self.assertEqual(self.customer_agent(), self.agent_b)

    def test_three_sales_cancelled_in_every_order_end_with_the_agent_before_the_first(self):
        from itertools import permutations

        for order in permutations([0, 1, 2]):
            with self.subTest(order=order), transaction.atomic():
                cars = [self.car, self.car2, self.car3]
                sales = [self.sell(car=car, agent=self.agent_a) for car in cars]
                for index in order:
                    self.cancel(sales[index])
                self.assertEqual(self.customer_agent(), self.agent_b)
                transaction.set_rollback(True)

    def test_staff_move_between_two_sales_is_kept(self):
        first = self.sell(agent=self.agent_a)  # B -> A
        self.customer.agent = self.agent_d  # Staff move the customer to D.
        self.customer.save()
        second = self.sell(car=self.car2, agent=self.agent_c)  # Remembers D.
        self.cancel(first)
        self.assertEqual(self.customer_agent(), self.agent_c)
        self.cancel(second)
        self.assertEqual(self.customer_agent(), self.agent_d)

    def test_staff_move_between_two_sales_is_kept_in_reverse_order(self):
        first = self.sell(agent=self.agent_a)
        self.customer.agent = self.agent_d
        self.customer.save()
        second = self.sell(car=self.car2, agent=self.agent_c)
        self.cancel(second)
        self.assertEqual(self.customer_agent(), self.agent_d)
        self.cancel(first)
        self.assertEqual(self.customer_agent(), self.agent_d)

    def test_agent_set_by_hand_after_a_cancel_is_kept(self):
        first = self.sell(agent=self.agent_a)
        self.cancel(first)
        self.assertEqual(self.customer_agent(), self.agent_b)
        self.customer.agent = self.agent_a  # Staff choose A by hand.
        self.customer.save()
        second = self.sell(car=self.car2, agent=self.agent_c)
        self.cancel(second)
        self.assertEqual(self.customer_agent(), self.agent_a)

    def test_sale_that_was_not_recorded_passes_nothing_on(self):
        first = self.sell(agent=self.agent_a)
        Sale.objects.filter(pk=first.pk).update(
            previous_agent=None, previous_agent_recorded=False, given_agent=None
        )
        second = self.sell(car=self.car2, agent=self.agent_a)
        self.cancel(first)
        second.refresh_from_db()
        self.assertEqual(second.previous_agent, self.agent_a)
        self.assertEqual(self.customer_agent(), self.agent_a)

    def test_agent_is_passed_to_the_next_counting_sale_not_the_latest(self):
        # Three sales for A on B's customer. Cancel the first, then the third: the second still
        # counts, so the customer stays with A, and the remembered agent goes to the second sale.
        first = self.sell(agent=self.agent_a)
        second = self.sell(car=self.car2, agent=self.agent_a)
        third = self.sell(car=self.car3, agent=self.agent_a)
        self.cancel(first)
        second.refresh_from_db()
        third.refresh_from_db()
        self.assertEqual(second.previous_agent, self.agent_b)
        self.assertEqual(third.previous_agent, self.agent_a)
        self.cancel(third)
        self.assertEqual(self.customer_agent(), self.agent_a)
        self.cancel(second)
        self.assertEqual(self.customer_agent(), self.agent_b)
