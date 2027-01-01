import time
from decimal import Decimal
from threading import Event, Thread, current_thread
from unittest import mock

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser, Group
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.db import IntegrityError, connection, transaction
from django.db.migrations.recorder import MigrationRecorder
from django.db.models import QuerySet
from django.test import Client, TestCase, TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone

from dealership.formatting import when as format_when
from dealership.models import Agent, Car, Customer, Manager, Sale
from dealership.services import cancel_sale, create_sale, is_manager

from .helpers import formset_management

REASON = "Customer changed their mind"
ALREADY_CANCELLED = "already cancelled"


def make_user(username, *, manager=False, superuser=False, active=True):
    user_model = get_user_model()
    if superuser:
        user = user_model.objects.create_superuser(username, f"{username}@example.com", "pass12345")
    else:
        user = user_model.objects.create_user(username, password="pass12345")
    if not active:
        user.is_active = False
        user.save(update_fields=["is_active"])
    if manager:
        group, _ = Group.objects.get_or_create(name="Managers")
        user.groups.add(group)
    return user


class SaleFixtureMixin:
    def setUp(self):
        super().setUp()
        self.dealer_manager = Manager.objects.create(name="Maria Santos")
        self.agent = Agent.objects.create(manager=self.dealer_manager, name="Juan Dela Cruz")
        self.customer = Customer.objects.create(name="Carlo Ramos", agent=self.agent)
        self.car = Car.objects.create(
            vin="JTDB0000000000501",
            make="Toyota",
            model="Corolla",
            year=2024,
            price=Decimal("1350000.00"),
        )
        self.car.agents.add(self.agent)
        self.sale = create_sale(
            car=self.car,
            customer=self.customer,
            agent=self.agent,
            sale_price=Decimal("1300000.00"),
        )
        self.manager_user = make_user("maria", manager=True)
        # An agent login linked to this agent: the sale is its own, so it can see it.
        self.staff_user = make_user("staff")
        self.agent.user = self.staff_user
        self.agent.save(update_fields=["user"])

    def cancel_in_db(self):
        """Mark the sale cancelled and the car available, without the service."""
        Sale.objects.filter(pk=self.sale.pk).update(
            cancelled_at=timezone.now(),
            cancelled_by=self.manager_user,
            cancel_reason=REASON,
        )
        Car.objects.filter(pk=self.car.pk).update(status=Car.Status.AVAILABLE)


class SaleCancellationRuleTests(SaleFixtureMixin, TestCase):
    def test_only_one_sale_that_counts_per_car_is_enforced_by_the_database(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Sale.objects.bulk_create(
                [
                    Sale(
                        car=self.car,
                        customer=self.customer,
                        agent=self.agent,
                        sale_price=Decimal("1.00"),
                    )
                ]
            )

    def test_cancelled_sale_does_not_block_a_later_sale_of_the_same_car(self):
        self.cancel_in_db()
        second = create_sale(
            car=self.car,
            customer=self.customer,
            agent=self.agent,
            sale_price=Decimal("1200000.00"),
        )
        self.assertEqual(Sale.objects.count(), 2)
        self.assertEqual(list(Sale.objects.active()), [second])

    def test_database_rejects_a_half_filled_cancellation(self):
        now = timezone.now()
        half_filled = [
            {"cancelled_at": now},
            {"cancelled_at": now, "cancelled_by": self.manager_user, "cancel_reason": ""},
            {"cancel_reason": REASON},
            {"cancelled_by": self.manager_user},
        ]
        for values in half_filled:
            with self.subTest(values=values):
                with self.assertRaises(IntegrityError), transaction.atomic():
                    Sale.objects.filter(pk=self.sale.pk).update(**values)

    def test_active_queryset_leaves_out_cancelled_sales(self):
        self.cancel_in_db()
        self.assertFalse(Sale.objects.active().exists())
        self.assertEqual(Sale.objects.count(), 1)

    def test_new_sale_validates_for_a_car_with_a_past_cancelled_sale(self):
        self.cancel_in_db()
        sale = Sale(
            car=self.car,
            customer=self.customer,
            agent=self.agent,
            sale_price=Decimal("1200000.00"),
        )
        sale.full_clean()

    def test_resaving_cancelled_sale_does_not_mark_the_car_sold(self):
        self.cancel_in_db()
        old = Sale.objects.get(pk=self.sale.pk)
        old.save()
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.AVAILABLE)
        self.assertIsNotNone(Sale.objects.get(pk=self.sale.pk).cancelled_at)

    def test_resaving_cancelled_sale_after_car_sold_elsewhere_changes_nothing(self):
        self.cancel_in_db()
        other = Customer.objects.create(name="Liza Mercado", agent=self.agent)
        new_sale = create_sale(
            car=self.car,
            customer=other,
            agent=self.agent,
            sale_price=Decimal("1250000.00"),
        )
        old = Sale.objects.get(pk=self.sale.pk)
        old.save()
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.SOLD)
        self.assertEqual(list(Sale.objects.active()), [new_sale])


class OlderCodeInsertTests(SaleFixtureMixin, TestCase):
    def test_insert_without_cancel_reason_gets_an_empty_reason(self):
        # A rolled-back image inserts sales without the cancellation columns.
        second_car = Car.objects.create(
            vin="JTDB0000000000504",
            make="Honda",
            model="Civic",
            year=2023,
            price=Decimal("900000.00"),
        )
        with connection.cursor() as cursor:
            cursor.execute(
                f"INSERT INTO {Sale._meta.db_table} "
                "(car_id, customer_id, agent_id, sale_price, sold_at) VALUES (%s, %s, %s, %s, %s)",
                [second_car.pk, self.customer.pk, self.agent.pk, "900000.00", timezone.now()],
            )
        sale = Sale.objects.get(car=second_car)
        self.assertEqual(sale.cancel_reason, "")
        self.assertIsNone(sale.cancelled_at)


class IsManagerTests(TestCase):
    def test_who_counts_as_manager(self):
        cases = [
            (make_user("boss", superuser=True), True),
            (make_user("maria", manager=True), True),
            (make_user("staff"), False),
            (make_user("old-boss", superuser=True, active=False), False),
            (make_user("former", manager=True, active=False), False),
            (AnonymousUser(), False),
        ]
        for user, expected in cases:
            with self.subTest(user=getattr(user, "username", "anonymous")):
                self.assertEqual(is_manager(user), expected)


class CancelSaleServiceTests(SaleFixtureMixin, TestCase):
    def test_manager_cancels_sale_and_car_becomes_available(self):
        cancel_sale(sale=self.sale, user=self.manager_user, reason="  " + REASON + "  ")
        self.sale.refresh_from_db()
        self.assertIsNotNone(self.sale.cancelled_at)
        self.assertEqual(self.sale.cancelled_by, self.manager_user)
        self.assertEqual(self.sale.cancel_reason, REASON)
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.AVAILABLE)
        self.assertEqual(Sale.objects.count(), 1)

    def test_blank_reason_is_rejected_and_nothing_changes(self):
        for reason in ["", "   "]:
            with self.subTest(reason=reason):
                with self.assertRaises(ValidationError):
                    cancel_sale(sale=self.sale, user=self.manager_user, reason=reason)
                self.sale.refresh_from_db()
                self.assertIsNone(self.sale.cancelled_at)
                self.car.refresh_from_db()
                self.assertEqual(self.car.status, Car.Status.SOLD)

    def test_non_manager_cannot_cancel(self):
        with self.assertRaises(PermissionDenied):
            cancel_sale(sale=self.sale, user=self.staff_user, reason=REASON)
        self.sale.refresh_from_db()
        self.assertIsNone(self.sale.cancelled_at)
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.SOLD)

    def test_cancelled_sale_cannot_be_cancelled_again(self):
        cancel_sale(sale=self.sale, user=self.manager_user, reason=REASON)
        other_manager = make_user("second", manager=True)
        stale = Sale.objects.get(pk=self.sale.pk)
        stale.cancelled_at = None  # The caller's copy is from before the first cancel.
        with self.assertRaisesMessage(ValidationError, ALREADY_CANCELLED):
            cancel_sale(sale=stale, user=other_manager, reason="Different reason")
        self.sale.refresh_from_db()
        self.assertEqual(self.sale.cancelled_by, self.manager_user)
        self.assertEqual(self.sale.cancel_reason, REASON)

    def test_car_can_be_sold_again_and_history_keeps_both_sales(self):
        cancel_sale(sale=self.sale, user=self.manager_user, reason=REASON)
        other = Customer.objects.create(name="Liza Mercado", agent=self.agent)
        create_sale(
            car=self.car,
            customer=other,
            agent=self.agent,
            sale_price=Decimal("1250000.00"),
        )
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.SOLD)
        self.assertEqual(Sale.objects.count(), 2)
        self.assertEqual(Sale.objects.active().count(), 1)
        self.assertIsNotNone(Sale.objects.get(pk=self.sale.pk).cancelled_at)


def record_row_locks(test):
    """Record the model name of each select_for_update() call, in order, on any database."""
    locks = []
    real = QuerySet.select_for_update

    def spy(queryset, *args, **kwargs):
        locks.append(queryset.model.__name__)
        return real(queryset, *args, **kwargs)

    patcher = mock.patch.object(QuerySet, "select_for_update", spy)
    patcher.start()
    test.addCleanup(patcher.stop)
    return locks


class CancelSaleLockOrderTests(SaleFixtureMixin, TestCase):
    def test_cancel_takes_the_car_then_sale_then_customer_lock(self):
        # Fails if a lock is removed, or if they are taken in another order.
        locks = record_row_locks(self)
        cancel_sale(sale=self.sale, user=self.manager_user, reason=REASON)
        self.assertEqual(locks, ["Car", "Sale", "Customer"])


class CancelSaleRaceTests(TransactionTestCase):
    """Two managers at once need committed rows and a second connection: PostgreSQL only."""

    def setUp(self):
        manager = Manager.objects.create(name="Maria Santos")
        agent = Agent.objects.create(manager=manager, name="Juan Dela Cruz")
        customer = Customer.objects.create(name="Carlo Ramos", agent=agent)
        car = Car.objects.create(
            vin="JTDB0000000000502",
            make="Toyota",
            model="Corolla",
            year=2024,
            price=Decimal("1350000.00"),
        )
        car.agents.add(agent)
        self.sale = create_sale(
            car=car,
            customer=customer,
            agent=agent,
            sale_price=Decimal("1300000.00"),
        )
        self.first = make_user("first-manager", manager=True)
        self.second = make_user("second-manager", manager=True)

    @skipUnlessDBFeature("has_select_for_update")
    def test_two_managers_cancelling_at_once_give_one_cancellation(self):
        holding = Event()
        release = Event()
        real_save = Sale.save
        outcomes = {}

        def save(instance, *args, **kwargs):
            # Hold the first manager inside its transaction, after it has locked the car.
            if current_thread().name == "first" and instance.cancelled_at is not None:
                holding.set()
                release.wait(timeout=10)
            return real_save(instance, *args, **kwargs)

        def attempt(name, user):
            try:
                sale = Sale.objects.get(pk=self.sale.pk)
                cancel_sale(sale=sale, user=user, reason=f"Reason from {name}")
                outcomes[name] = "cancelled"
            except ValidationError as error:
                outcomes[name] = " ".join(error.messages)
            finally:
                connection.close()

        with mock.patch.object(Sale, "save", save):
            first = Thread(target=attempt, args=("first", self.first), name="first")
            second = Thread(target=attempt, args=("second", self.second), name="second")
            first.start()
            self.assertTrue(holding.wait(timeout=10))
            second.start()
            time.sleep(0.5)
            self.assertNotIn("second", outcomes)  # Still waiting for the car lock.
            release.set()
            first.join(timeout=10)
            second.join(timeout=10)

        self.assertEqual(outcomes["first"], "cancelled")
        self.assertIn(ALREADY_CANCELLED, outcomes["second"])
        self.sale.refresh_from_db()
        self.assertEqual(self.sale.cancelled_by, self.first)
        self.assertEqual(self.sale.cancel_reason, "Reason from first")


class CancelSaleViewTests(SaleFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("dealership:sale_cancel", args=[self.sale.pk])
        self.detail_url = reverse("dealership:sale_detail", args=[self.sale.pk])

    def car_data(self, **overrides):
        data = {
            "vin": self.car.vin,
            "make": "Toyota",
            "model": "Corolla",
            "year": "2024",
            "price": "1350000.00",
            "color": "",
            "mileage": "0",
            "status": "sold",
            "description": "",
            "agents": [str(self.agent.pk)],
            **formset_management("photos", total=0),
        }
        data.update(overrides)
        return data

    def assertNotCancelled(self):
        self.sale.refresh_from_db()
        self.assertIsNone(self.sale.cancelled_at)
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.SOLD)

    def test_cancel_page_requires_login(self):
        self.client.logout()
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])
        response = self.client.post(self.url, {"reason": REASON})
        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])
        self.assertNotCancelled()

    def test_non_manager_is_refused_on_page_and_submit(self):
        self.client.force_login(self.staff_user)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(self.url, {"reason": REASON}).status_code, 403)
        self.assertNotCancelled()

    def test_opening_the_page_does_not_cancel(self):
        self.client.force_login(self.manager_user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="reason"')
        self.assertNotCancelled()

    def test_manager_cancels_with_reason_and_is_sent_to_the_sale(self):
        self.client.force_login(self.manager_user)
        response = self.client.post(self.url, {"reason": REASON})
        self.assertRedirects(response, self.detail_url)
        self.sale.refresh_from_db()
        self.assertEqual(self.sale.cancelled_by, self.manager_user)
        self.assertEqual(self.sale.cancel_reason, REASON)
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.AVAILABLE)

    def test_blank_reason_is_rejected_and_nothing_changes(self):
        self.client.force_login(self.manager_user)
        response = self.client.post(self.url, {"reason": "   "})
        self.assertEqual(response.status_code, 200)
        self.assertIn("reason", response.context["form"].errors)
        self.assertNotCancelled()

    def test_cancelled_sale_shows_message_and_no_form(self):
        self.cancel_in_db()
        self.client.force_login(self.manager_user)
        response = self.client.get(self.url)
        self.assertContains(response, ALREADY_CANCELLED)
        self.assertNotContains(response, 'name="reason"')

    def test_posting_to_a_cancelled_sale_shows_message_and_changes_nothing(self):
        self.cancel_in_db()
        self.client.force_login(self.manager_user)
        response = self.client.post(self.url, {"reason": "Another reason"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, ALREADY_CANCELLED)
        self.sale.refresh_from_db()
        self.assertEqual(self.sale.cancel_reason, REASON)

    def test_cancel_while_car_edit_page_is_open(self):
        self.client.force_login(self.manager_user)
        edit_url = reverse("dealership:car_edit", args=[self.car.pk])
        self.assertEqual(self.client.get(edit_url).status_code, 200)

        self.client.post(self.url, {"reason": REASON})

        response = self.client.post(
            edit_url,
            self.car_data(status="sold", description="Saved from the old page"),
        )
        self.assertEqual(response.status_code, 200)
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.AVAILABLE)
        self.assertEqual(self.car.description, "")

        response = self.client.post(
            edit_url,
            self.car_data(status="available", description="Saved after cancel"),
        )
        self.assertEqual(response.status_code, 302)
        self.car.refresh_from_db()
        self.assertEqual(self.car.description, "Saved after cancel")


class CancelSaleDisplayTests(SaleFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.manager_user)
        self.detail_url = reverse("dealership:sale_detail", args=[self.sale.pk])
        self.cancel_url = reverse("dealership:sale_cancel", args=[self.sale.pk])

    def test_manager_sees_cancel_button_on_a_sale_that_counts(self):
        response = self.client.get(self.detail_url)
        self.assertContains(response, f'href="{self.cancel_url}"')

    def test_non_manager_sees_no_cancel_button(self):
        self.client.force_login(self.staff_user)
        response = self.client.get(self.detail_url)
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, f'href="{self.cancel_url}"')

    def test_cancelled_sale_page_shows_who_when_why_to_another_user(self):
        cancel_sale(sale=self.sale, user=self.manager_user, reason=REASON)
        self.sale.refresh_from_db()
        # Viewed by a different manager, so the navbar can't supply the canceller's name.
        self.client.force_login(make_user("ana", manager=True))
        response = self.client.get(self.detail_url)
        when = format_when(timezone.localtime(self.sale.cancelled_at))
        self.assertContains(response, "Cancelled")
        self.assertContains(response, f"by {self.manager_user.get_username()} on {when}")
        self.assertContains(response, REASON)
        self.assertNotContains(response, f'href="{self.cancel_url}"')

    def test_sale_list_and_customer_page_mark_cancelled_sales(self):
        cancel_sale(sale=self.sale, user=self.manager_user, reason=REASON)
        sales = self.client.get(reverse("dealership:sale_list"))
        self.assertEqual(list(sales.context["sales"]), [self.sale])
        self.assertContains(sales, "Cancelled")
        customer = self.client.get(reverse("dealership:customer_detail", args=[self.customer.pk]))
        self.assertContains(customer, "Cancelled")

    def test_customer_list_counts_only_sales_that_count(self):
        self.assertEqual(self.customer_count(), 1)
        cancel_sale(sale=self.sale, user=self.manager_user, reason=REASON)
        self.assertEqual(self.customer_count(), 0)

    def customer_count(self):
        response = self.client.get(reverse("dealership:customer_list"))
        customers = {customer.pk: customer for customer in response.context["customers"]}
        return customers[self.customer.pk].sale_count

    def test_dashboard_recent_sales_leave_out_cancelled_sales(self):
        cancel_sale(sale=self.sale, user=self.manager_user, reason=REASON)
        response = self.client.get(reverse("dealership:home"))
        self.assertEqual(list(response.context["recent_sales"]), [])

    def test_car_page_shows_no_sale_after_cancel(self):
        cancel_sale(sale=self.sale, user=self.manager_user, reason=REASON)
        response = self.client.get(reverse("dealership:car_detail", args=[self.car.pk]))
        self.assertIsNone(response.context["sale"])
        self.assertNotContains(response, "Sold to")


class CancelSaleAdminTests(SaleFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.admin_user = make_user("owner", superuser=True)
        self.client.force_login(self.admin_user)
        self.change_url = reverse("admin:dealership_sale_change", args=[self.sale.pk])

    def change_data(self, **overrides):
        sold_at = timezone.localtime(self.sale.sold_at)
        data = {
            "car": str(self.car.pk),
            "customer": str(self.customer.pk),
            "agent": str(self.agent.pk),
            "sale_price": "1300000.00",
            "sold_at_0": sold_at.strftime("%Y-%m-%d"),
            "sold_at_1": sold_at.strftime("%H:%M:%S"),
        }
        data.update(overrides)
        return data

    def test_sale_cannot_be_deleted_one_by_one_or_in_bulk(self):
        delete_url = reverse("admin:dealership_sale_delete", args=[self.sale.pk])
        self.assertEqual(self.client.get(delete_url).status_code, 403)
        self.assertEqual(self.client.post(delete_url, {"post": "yes"}).status_code, 403)
        changelist = reverse("admin:dealership_sale_changelist")
        self.assertNotContains(self.client.get(changelist), "Delete selected")
        self.client.post(
            changelist,
            {"action": "delete_selected", "_selected_action": [self.sale.pk], "post": "yes"},
        )
        self.assertEqual(Sale.objects.count(), 1)

    def test_car_is_read_only_on_an_existing_sale(self):
        other_car = Car.objects.create(
            vin="JTDB0000000000503",
            make="Honda",
            model="Civic",
            year=2023,
            price=Decimal("900000.00"),
        )
        response = self.client.post(self.change_url, self.change_data(car=str(other_car.pk)))
        self.assertEqual(response.status_code, 302)
        self.sale.refresh_from_db()
        self.assertEqual(self.sale.car, self.car)

    def test_cancellation_fields_are_read_only_in_admin(self):
        response = self.client.post(
            self.change_url,
            self.change_data(cancel_reason="Typed in admin", cancelled_at="2026-01-01 10:00:00"),
        )
        self.assertEqual(response.status_code, 302)
        self.sale.refresh_from_db()
        self.assertIsNone(self.sale.cancelled_at)
        self.assertEqual(self.sale.cancel_reason, "")

    def test_cancelled_sale_is_not_saved_in_admin_even_after_car_sold_elsewhere(self):
        cancel_sale(sale=self.sale, user=self.manager_user, reason=REASON)
        other = Customer.objects.create(name="Liza Mercado", agent=self.agent)
        create_sale(
            car=self.car, customer=other, agent=self.agent, sale_price=Decimal("1250000.00")
        )
        response = self.client.post(self.change_url, self.change_data(sale_price="1100000.00"))
        self.assertEqual(response.status_code, 302)
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.SOLD)
        self.sale.refresh_from_db()
        self.assertIsNotNone(self.sale.cancelled_at)
        self.assertEqual(self.sale.sale_price, Decimal("1300000.00"))

    def test_admin_list_shows_cancelled_state(self):
        cancel_sale(sale=self.sale, user=self.manager_user, reason=REASON)
        response = self.client.get(reverse("admin:dealership_sale_changelist"))
        self.assertContains(response, "Cancelled")

    def test_admin_change_takes_the_car_lock_then_the_sale_lock(self):
        locks = record_row_locks(self)
        self.client.post(self.change_url, self.change_data(sale_price="1250000.00"))
        self.assertEqual(locks, ["Car", "Sale"])

    def test_admin_is_registered_without_delete(self):
        model_admin = admin.site._registry[Sale]
        self.assertFalse(model_admin.has_delete_permission(mock.Mock(user=self.admin_user)))


class CancelSaleAdminRaceTests(TransactionTestCase):
    """An admin save overlapping a cancel must not undo it. PostgreSQL only: needs row locks."""

    def setUp(self):
        manager = Manager.objects.create(name="Maria Santos")
        self.agent = Agent.objects.create(manager=manager, name="Juan Dela Cruz")
        self.customer = Customer.objects.create(name="Carlo Ramos", agent=self.agent)
        self.car = Car.objects.create(
            vin="JTDB0000000000505",
            make="Toyota",
            model="Corolla",
            year=2024,
            price=Decimal("1350000.00"),
        )
        self.car.agents.add(self.agent)
        self.sale = create_sale(
            car=self.car,
            customer=self.customer,
            agent=self.agent,
            sale_price=Decimal("1300000.00"),
        )
        self.first = make_user("first-manager", manager=True)
        self.owner = make_user("owner", superuser=True)
        self.client_for_admin = Client()
        self.client_for_admin.force_login(self.owner)
        self.url = reverse("admin:dealership_sale_change", args=[self.sale.pk])

    def admin_data(self):
        sold_at = timezone.localtime(self.sale.sold_at)
        return {
            "car": str(self.car.pk),
            "customer": str(self.customer.pk),
            "agent": str(self.agent.pk),
            "sale_price": "1250000.00",
            "sold_at_0": sold_at.strftime("%Y-%m-%d"),
            "sold_at_1": sold_at.strftime("%H:%M:%S"),
        }

    def run_admin_post(self, outcomes):
        try:
            response = self.client_for_admin.post(self.url, self.admin_data())
            outcomes["admin"] = response.status_code
        finally:
            connection.close()

    def run_cancel(self, outcomes):
        try:
            sale = Sale.objects.get(pk=self.sale.pk)
            cancel_sale(sale=sale, user=self.first, reason=REASON)
            outcomes["cancel"] = "cancelled"
        except ValidationError as error:
            outcomes["cancel"] = " ".join(error.messages)
        finally:
            connection.close()

    def assert_cancellation_kept(self):
        self.sale.refresh_from_db()
        self.assertIsNotNone(self.sale.cancelled_at)
        self.assertEqual(self.sale.cancelled_by, self.first)
        self.assertEqual(self.sale.cancel_reason, REASON)
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.AVAILABLE)

    @skipUnlessDBFeature("has_select_for_update")
    def test_cancel_committing_after_the_admin_request_started_is_kept(self):
        admin_in_save = Event()
        release_admin = Event()
        real_save = Sale.save
        outcomes = {}

        def save(instance, *args, **kwargs):
            # The admin request pauses inside its save, holding whatever locks it has taken.
            if current_thread().name == "admin":
                admin_in_save.set()
                release_admin.wait(timeout=10)
            return real_save(instance, *args, **kwargs)

        with mock.patch.object(Sale, "save", save):
            admin_thread = Thread(target=self.run_admin_post, args=(outcomes,), name="admin")
            admin_thread.start()
            self.assertTrue(admin_in_save.wait(timeout=10))
            cancel_thread = Thread(target=self.run_cancel, args=(outcomes,), name="cancel")
            cancel_thread.start()
            time.sleep(0.5)
            release_admin.set()
            admin_thread.join(timeout=10)
            cancel_thread.join(timeout=10)

        self.assertEqual(outcomes["cancel"], "cancelled")
        self.assertEqual(outcomes["admin"], 302)
        self.assert_cancellation_kept()

    @skipUnlessDBFeature("has_select_for_update")
    def test_cancel_still_uncommitted_when_the_admin_request_starts_is_kept(self):
        cancel_in_save = Event()
        release_cancel = Event()
        real_save = Sale.save
        outcomes = {}

        def save(instance, *args, **kwargs):
            # The cancel pauses before committing, holding its locks.
            if current_thread().name == "cancel" and instance.cancelled_at is not None:
                cancel_in_save.set()
                release_cancel.wait(timeout=10)
            return real_save(instance, *args, **kwargs)

        with mock.patch.object(Sale, "save", save):
            cancel_thread = Thread(target=self.run_cancel, args=(outcomes,), name="cancel")
            cancel_thread.start()
            self.assertTrue(cancel_in_save.wait(timeout=10))
            admin_thread = Thread(target=self.run_admin_post, args=(outcomes,), name="admin")
            admin_thread.start()
            time.sleep(0.5)
            self.assertNotIn("admin", outcomes)  # Waiting for the cancel to finish.
            release_cancel.set()
            cancel_thread.join(timeout=10)
            admin_thread.join(timeout=10)

        self.assertEqual(outcomes["cancel"], "cancelled")
        self.assertEqual(outcomes["admin"], 302)
        self.assert_cancellation_kept()


class ReverseMigrationGuardTests(TransactionTestCase):
    """Reversing migration 0002 must be refused while a sale is cancelled. Runs real migrations."""

    def setUp(self):
        self.addCleanup(call_command, "migrate", "dealership", verbosity=0)
        manager = Manager.objects.create(name="Maria Santos")
        self.agent = Agent.objects.create(manager=manager, name="Juan Dela Cruz")
        self.customer = Customer.objects.create(name="Carlo Ramos", agent=self.agent)
        self.car = Car.objects.create(
            vin="JTDB0000000000506",
            make="Toyota",
            model="Corolla",
            year=2024,
            price=Decimal("1350000.00"),
        )
        self.car.agents.add(self.agent)
        self.sale = create_sale(
            car=self.car,
            customer=self.customer,
            agent=self.agent,
            sale_price=Decimal("1300000.00"),
        )
        self.manager_user = make_user("maria", manager=True)

    def applied(self):
        return ("dealership", "0002_sale_cancellation") in MigrationRecorder(
            connection
        ).applied_migrations()

    def test_reverse_is_refused_with_data_intact_while_a_sale_is_cancelled(self):
        cancel_sale(sale=self.sale, user=self.manager_user, reason=REASON)
        # 0003 is reversed first and refuses before it drops anything, so 0002 stays applied.
        with self.assertRaisesMessage(RuntimeError, "Cannot reverse migration 0003"):
            call_command("migrate", "dealership", "0001", verbosity=0)
        self.assertTrue(self.applied())
        self.assertTrue(
            ("dealership", "0003_sale_previous_agent")
            in MigrationRecorder(connection).applied_migrations()
        )
        self.sale.refresh_from_db()
        self.assertIsNotNone(self.sale.cancelled_at)
        self.assertEqual(self.sale.cancelled_by, self.manager_user)
        self.assertEqual(self.sale.cancel_reason, REASON)
        self.car.refresh_from_db()
        self.assertEqual(self.car.status, Car.Status.AVAILABLE)

    def test_reverse_works_when_no_sale_was_cancelled(self):
        call_command("migrate", "dealership", "0001", verbosity=0)
        self.assertFalse(self.applied())
        self.assertTrue(Sale.objects.filter(pk=self.sale.pk).exists())
