"""Reservations (CD-21): a car held for one customer for 7 days. The rules and the services."""

from datetime import UTC, date, datetime
from decimal import Decimal
from unittest import mock
from zoneinfo import ZoneInfo

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.test import TestCase

from dealership.models import (
    Agent,
    Car,
    Customer,
    Manager,
    Reservation,
    Sale,
    close_lapsed_reservations,
)
from dealership.services import (
    cancel_sale,
    create_sale,
    extend_reservation,
    release_reservation,
    reserve_car,
)

from .helpers import make_login

MANILA = ZoneInfo("Asia/Manila")
JAN_1 = date(2027, 1, 1)
JAN_8 = date(2027, 1, 8)  # Reserved on Jan 1: the last day held.
JAN_9 = date(2027, 1, 9)  # Free from 12:00 AM on this day.

RESERVED_OTHER = "This car is reserved for another customer."
SAME_CUSTOMER = "This car is already reserved for this customer."
AGENT_AGAIN = "This car was reserved for this customer before. Ask a manager to reserve it again."
SOLD = "This car is already marked as sold."
ENDED_EXTEND = "This reservation has ended, so it cannot be extended."
ENDED_RELEASE = "This reservation has already ended. Nothing was changed."


def on_day(day):
    """Pretend today is `day` in the dealership's time zone. Nothing else is changed."""
    return mock.patch("dealership.models.dealership_today", return_value=day)


class ReservationFixtureMixin:
    def setUp(self):
        super().setUp()
        # Today is Jan 1 unless a test says otherwise, so the tests never depend on the real clock.
        self.clock = on_day(JAN_1)
        self.clock.start()
        self.clock_running = True
        self.addCleanup(self.stop_fixed_day)

        self.maria = Manager.objects.create(name="Maria Santos")
        self.ana = Agent.objects.create(
            manager=self.maria, name="Ana Reyes", user=make_login("ana")
        )
        self.ben = Agent.objects.create(manager=self.maria, name="Ben Cruz", user=make_login("ben"))
        self.manager_user = make_login("maria", manager=True)
        self.no_role = make_login("nobody")
        self.ana_customer = Customer.objects.create(
            name="Carlo Ramos", agent=self.ana, phone="0917 000 0001"
        )
        self.ben_customer = Customer.objects.create(
            name="Liza Mercado", agent=self.ben, email="liza@example.com"
        )
        # Assigned to Ana only.
        self.ana_car = self.make_car("JTDB0000000000901")
        self.ana_car.agents.add(self.ana)
        # Assigned to both agents.
        self.shared_car = self.make_car("JTDB0000000000902")
        self.shared_car.agents.add(self.ana, self.ben)
        # Assigned to Ben only.
        self.ben_car = self.make_car("JTDB0000000000903")
        self.ben_car.agents.add(self.ben)

    def stop_fixed_day(self):
        """Back to the real dealership date, for tests that need it."""
        if self.clock_running:
            self.clock.stop()
            self.clock_running = False

    def make_car(self, vin):
        return Car.objects.create(
            vin=vin, make="Toyota", model="Vios", year=2024, price=Decimal("900000.00")
        )

    def reserve_for_ana(self, day=JAN_1):
        with on_day(day):
            return reserve_car(
                car=self.ana_car,
                customer=self.ana_customer,
                agent=self.ana,
                user=self.ana.user,
            )

    def shown(self, car):
        return Car.objects.with_reservation().get(pk=car.pk).shown_status


class ReservationLengthAndEndTests(ReservationFixtureMixin, TestCase):
    def test_new_reservation_ends_seven_days_later(self):
        reservation = self.reserve_for_ana(JAN_1)
        self.assertEqual(reservation.end_date, JAN_8)
        self.assertEqual(reservation.agent, self.ana)
        self.assertEqual(reservation.customer, self.ana_customer)
        self.assertEqual(reservation.made_by, self.ana.user)
        self.assertIsNone(reservation.ended_at)
        self.assertEqual(reservation.ended_how, "")

    def test_car_is_still_held_on_the_last_day_and_free_the_day_after_with_no_job(self):
        reservation = self.reserve_for_ana(JAN_1)
        with on_day(JAN_8):
            self.assertTrue(reservation.is_current)
            self.assertEqual(self.shown(self.ana_car), Car.Status.RESERVED)
            with self.assertRaisesMessage(ValidationError, RESERVED_OTHER):
                create_sale(
                    car=self.ana_car,
                    customer=self.ben_customer,
                    agent=self.ana,
                    sale_price=Decimal("1000000.00"),
                )
        # Nothing has been run. The stored row is still open, but the car is free.
        with on_day(JAN_9):
            self.assertFalse(reservation.is_current)
            self.assertEqual(self.shown(self.ana_car), Car.Status.AVAILABLE)
            sale = create_sale(
                car=self.ana_car,
                customer=self.ben_customer,
                agent=self.ana,
                sale_price=Decimal("1000000.00"),
            )
        self.assertEqual(sale.customer, self.ben_customer)

    def test_a_lapsed_reservation_is_closed_as_expired_at_midnight_manila(self):
        reservation = self.reserve_for_ana(JAN_1)
        with on_day(JAN_9):
            close_lapsed_reservations(self.ana_car)
        reservation.refresh_from_db()
        self.assertEqual(
            reservation.ended_at, datetime(2027, 1, 9, 0, 0, tzinfo=ZoneInfo("Asia/Manila"))
        )
        self.assertEqual(reservation.ended_how, Reservation.EndedHow.EXPIRED)
        self.assertIsNone(reservation.ended_by)
        self.assertIsNone(reservation.ended_sale)

    def test_reserving_never_writes_the_stored_reserved_value(self):
        self.reserve_for_ana(JAN_1)
        self.ana_car.refresh_from_db()
        self.assertNotEqual(self.ana_car.status, Car.Status.RESERVED)
        self.assertEqual(self.ana_car.status, Car.Status.AVAILABLE)


class ReservationDatabaseRuleTests(ReservationFixtureMixin, TestCase):
    def test_database_refuses_two_open_reservations_for_one_car(self):
        self.reserve_for_ana(JAN_1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Reservation.objects.create(
                car=self.ana_car,
                customer=self.ben_customer,
                agent=self.ben,
                made_by=self.manager_user,
                end_date=JAN_8,
            )

    def test_database_refuses_inconsistent_ended_fields(self):
        now = datetime(2027, 1, 2, 10, 0, tzinfo=ZoneInfo("Asia/Manila"))
        bad_cases = {
            "ended without how": {"ended_at": now},
            "how without ended": {"ended_how": "released", "ended_by": self.manager_user},
            "released without who": {"ended_at": now, "ended_how": "released"},
            "expired with a person": {
                "ended_at": now,
                "ended_how": "expired",
                "ended_by": self.manager_user,
            },
            "sold without a sale": {"ended_at": now, "ended_how": "sold"},
            "who without ended": {"ended_by": self.manager_user},
        }
        for name, extra in bad_cases.items():
            with self.subTest(case=name):
                extra = {key: value for key, value in extra.items() if value is not None}
                with self.assertRaises(IntegrityError), transaction.atomic():
                    Reservation.objects.create(
                        car=self.shared_car,
                        customer=self.ben_customer,
                        agent=self.ben,
                        made_by=self.manager_user,
                        end_date=JAN_8,
                        **extra,
                    )

    def test_a_login_that_made_or_ended_a_reservation_cannot_be_deleted(self):
        reservation = self.reserve_for_ana(JAN_1)
        with self.assertRaises(ProtectedError):
            self.ana.user.delete()
        release_reservation(reservation=reservation, user=self.manager_user)
        with self.assertRaises(ProtectedError):
            self.manager_user.delete()

    def test_reservations_cannot_be_deleted_with_their_car_or_customer(self):
        self.reserve_for_ana(JAN_1)
        with self.assertRaises(ProtectedError):
            self.ana_car.delete()
        with self.assertRaises(ProtectedError):
            self.ana_customer.delete()


class ReserveRuleTests(ReservationFixtureMixin, TestCase):
    def test_agent_reserves_own_customer_for_own_car_only(self):
        with self.assertRaises(PermissionDenied):
            reserve_car(
                car=self.ana_car,
                customer=self.ben_customer,
                agent=self.ana,
                user=self.ana.user,
            )
        with self.assertRaises(PermissionDenied):
            reserve_car(
                car=self.ana_car,
                customer=self.ana_customer,
                agent=self.ben,
                user=self.ana.user,
            )
        with self.assertRaises(PermissionDenied):
            reserve_car(
                car=self.ben_car,
                customer=self.ana_customer,
                agent=self.ana,
                user=self.ana.user,
            )
        with self.assertRaises(PermissionDenied):
            reserve_car(
                car=self.ana_car,
                customer=self.ana_customer,
                agent=self.ana,
                user=self.no_role,
            )
        self.assertFalse(Reservation.objects.exists())

    def test_manager_reserves_any_customer_under_an_active_agent_assigned_to_the_car(self):
        reservation = reserve_car(
            car=self.shared_car,
            customer=self.ana_customer,
            agent=self.ben,
            user=self.manager_user,
        )
        self.assertEqual(reservation.agent, self.ben)
        self.assertEqual(reservation.customer, self.ana_customer)
        self.assertEqual(reservation.made_by, self.manager_user)

    def test_manager_cannot_use_an_agent_that_is_not_assigned_or_not_active(self):
        with self.assertRaises(PermissionDenied):
            reserve_car(
                car=self.ana_car,
                customer=self.ben_customer,
                agent=self.ben,
                user=self.manager_user,
            )
        self.ana.is_active = False
        self.ana.save(update_fields=["is_active"])
        with self.assertRaises(PermissionDenied):
            reserve_car(
                car=self.ana_car,
                customer=self.ana_customer,
                agent=self.ana,
                user=self.manager_user,
            )
        self.assertFalse(Reservation.objects.exists())

    def test_sold_car_cannot_be_reserved_even_if_the_label_is_sold_with_no_sale(self):
        create_sale(
            car=self.ana_car,
            customer=self.ana_customer,
            agent=self.ana,
            sale_price=Decimal("900000.00"),
        )
        with self.assertRaisesMessage(ValidationError, SOLD):
            reserve_car(
                car=self.ana_car,
                customer=self.ana_customer,
                agent=self.ana,
                user=self.ana.user,
            )
        Car.objects.filter(pk=self.shared_car.pk).update(status=Car.Status.SOLD)
        with self.assertRaisesMessage(ValidationError, SOLD):
            reserve_car(
                car=self.shared_car,
                customer=self.ben_customer,
                agent=self.ben,
                user=self.ben.user,
            )

    def test_second_reservation_is_refused_without_naming_the_holder(self):
        reserve_car(
            car=self.shared_car,
            customer=self.ana_customer,
            agent=self.ana,
            user=self.manager_user,
        )
        with self.assertRaises(ValidationError) as raised:
            reserve_car(
                car=self.shared_car,
                customer=self.ben_customer,
                agent=self.ben,
                user=self.ben.user,
            )
        self.assertIn(RESERVED_OTHER, str(raised.exception))
        self.assertNotIn("Carlo", str(raised.exception))
        self.assertNotIn("Liza", str(raised.exception))
        self.assertEqual(Reservation.objects.count(), 1)

    def test_same_customer_cannot_be_reserved_twice_while_held(self):
        self.reserve_for_ana(JAN_1)
        with self.assertRaisesMessage(ValidationError, SAME_CUSTOMER):
            reserve_car(
                car=self.ana_car,
                customer=self.ana_customer,
                agent=self.ana,
                user=self.manager_user,
            )
        self.assertEqual(Reservation.objects.count(), 1)

    def test_agent_cannot_reserve_again_after_a_release_but_a_manager_can(self):
        reservation = self.reserve_for_ana(JAN_1)
        release_reservation(reservation=reservation, user=self.ana.user)
        with self.assertRaisesMessage(ValidationError, AGENT_AGAIN):
            reserve_car(
                car=self.ana_car,
                customer=self.ana_customer,
                agent=self.ana,
                user=self.ana.user,
            )
        again = reserve_car(
            car=self.ana_car,
            customer=self.ana_customer,
            agent=self.ana,
            user=self.manager_user,
        )
        self.assertIsNone(again.ended_at)

    def test_agent_cannot_reserve_again_after_the_end_date_whichever_agent_made_it(self):
        # A manager made the earlier one, under Ben. Ana is refused all the same.
        with on_day(JAN_1):
            reserve_car(
                car=self.shared_car,
                customer=self.ana_customer,
                agent=self.ben,
                user=self.manager_user,
            )
        with on_day(JAN_9):
            with self.assertRaisesMessage(ValidationError, AGENT_AGAIN):
                reserve_car(
                    car=self.shared_car,
                    customer=self.ana_customer,
                    agent=self.ana,
                    user=self.ana.user,
                )
            manager_again = reserve_car(
                car=self.shared_car,
                customer=self.ana_customer,
                agent=self.ana,
                user=self.manager_user,
            )
        self.assertEqual(manager_again.end_date, date(2027, 1, 16))

    def test_a_lapsed_open_reservation_is_closed_as_expired_when_the_car_is_reserved_again(self):
        first = self.reserve_for_ana(JAN_1)
        with on_day(JAN_9):
            second = reserve_car(
                car=self.ana_car,
                customer=self.ana_customer,
                agent=self.ana,
                user=self.manager_user,
            )
        first.refresh_from_db()
        self.assertEqual(first.ended_how, Reservation.EndedHow.EXPIRED)
        self.assertEqual(first.ended_at, datetime(2027, 1, 9, 0, 0, tzinfo=ZoneInfo("Asia/Manila")))
        self.assertIsNone(first.ended_by)
        self.assertIsNone(second.ended_at)


class ExtendRuleTests(ReservationFixtureMixin, TestCase):
    def test_manager_extends_to_a_later_date_with_no_maximum(self):
        reservation = self.reserve_for_ana(JAN_1)
        with on_day(JAN_8):
            extend_reservation(
                reservation=reservation, end_date=date(2027, 3, 31), user=self.manager_user
            )
        reservation.refresh_from_db()
        self.assertEqual(reservation.end_date, date(2027, 3, 31))
        with on_day(date(2027, 3, 1)):
            self.assertTrue(reservation.is_current)

    def test_agent_cannot_extend(self):
        reservation = self.reserve_for_ana(JAN_1)
        with self.assertRaises(PermissionDenied):
            extend_reservation(
                reservation=reservation, end_date=date(2027, 2, 1), user=self.ana.user
            )
        reservation.refresh_from_db()
        self.assertEqual(reservation.end_date, JAN_8)

    def test_extension_must_be_later_than_the_current_end_date(self):
        reservation = self.reserve_for_ana(JAN_1)
        for day in (JAN_8, date(2026, 12, 1)):
            with self.subTest(day=day):
                with self.assertRaises(ValidationError):
                    extend_reservation(
                        reservation=reservation, end_date=day, user=self.manager_user
                    )
        reservation.refresh_from_db()
        self.assertEqual(reservation.end_date, JAN_8)

    def test_an_ended_reservation_cannot_be_extended(self):
        reservation = self.reserve_for_ana(JAN_1)
        release_reservation(reservation=reservation, user=self.manager_user)
        with self.assertRaisesMessage(ValidationError, ENDED_EXTEND):
            extend_reservation(
                reservation=reservation, end_date=date(2027, 2, 1), user=self.manager_user
            )

    def test_a_lapsed_reservation_cannot_be_extended(self):
        reservation = self.reserve_for_ana(JAN_1)
        with on_day(JAN_9):
            with self.assertRaisesMessage(ValidationError, ENDED_EXTEND):
                extend_reservation(
                    reservation=reservation, end_date=date(2027, 2, 1), user=self.manager_user
                )


class ReleaseRuleTests(ReservationFixtureMixin, TestCase):
    def test_agent_releases_own_reservation_and_the_car_is_free(self):
        reservation = self.reserve_for_ana(JAN_1)
        release_reservation(reservation=reservation, user=self.ana.user)
        reservation.refresh_from_db()
        self.assertEqual(reservation.ended_how, Reservation.EndedHow.RELEASED)
        self.assertEqual(reservation.ended_by, self.ana.user)
        self.assertIsNotNone(reservation.ended_at)
        self.assertEqual(self.shown(self.ana_car), Car.Status.AVAILABLE)
        sale = create_sale(
            car=self.ana_car,
            customer=self.ben_customer,
            agent=self.ana,
            sale_price=Decimal("1000000.00"),
        )
        self.assertEqual(sale.customer, self.ben_customer)

    def test_agent_cannot_release_another_agents_reservation(self):
        reservation = reserve_car(
            car=self.shared_car,
            customer=self.ben_customer,
            agent=self.ben,
            user=self.manager_user,
        )
        with self.assertRaises(PermissionDenied):
            release_reservation(reservation=reservation, user=self.ana.user)
        reservation.refresh_from_db()
        self.assertIsNone(reservation.ended_at)

    def test_manager_releases_any_reservation(self):
        reservation = reserve_car(
            car=self.shared_car,
            customer=self.ben_customer,
            agent=self.ben,
            user=self.ben.user,
        )
        release_reservation(reservation=reservation, user=self.manager_user)
        reservation.refresh_from_db()
        self.assertEqual(reservation.ended_by, self.manager_user)

    def test_releasing_twice_is_refused_and_changes_nothing(self):
        reservation = self.reserve_for_ana(JAN_1)
        release_reservation(reservation=reservation, user=self.ana.user)
        first_end = Reservation.objects.get().ended_at
        with self.assertRaisesMessage(ValidationError, ENDED_RELEASE):
            release_reservation(reservation=reservation, user=self.manager_user)
        reservation.refresh_from_db()
        self.assertEqual(reservation.ended_at, first_end)
        self.assertEqual(reservation.ended_by, self.ana.user)

    def test_inactive_agent_keeps_the_reservation_until_the_end_date(self):
        reservation = self.reserve_for_ana(JAN_1)
        self.ana.is_active = False
        self.ana.save(update_fields=["is_active"])
        with on_day(JAN_8):
            self.assertTrue(reservation.is_current)
            self.assertEqual(self.shown(self.ana_car), Car.Status.RESERVED)
            with self.assertRaises(PermissionDenied):
                release_reservation(reservation=reservation, user=self.ana.user)
            release_reservation(reservation=reservation, user=self.manager_user)
        reservation.refresh_from_db()
        self.assertEqual(reservation.ended_by, self.manager_user)


class SaleRuleTests(ReservationFixtureMixin, TestCase):
    def test_a_sale_to_another_customer_is_refused_and_nothing_is_saved(self):
        reserve_car(
            car=self.shared_car,
            customer=self.ana_customer,
            agent=self.ana,
            user=self.manager_user,
        )
        with self.assertRaisesMessage(ValidationError, RESERVED_OTHER):
            create_sale(
                car=self.shared_car,
                customer=self.ben_customer,
                agent=self.ben,
                sale_price=Decimal("1000000.00"),
            )
        self.assertFalse(Sale.objects.exists())
        self.assertEqual(self.shown(self.shared_car), Car.Status.RESERVED)
        self.ben_customer.refresh_from_db()
        self.assertEqual(self.ben_customer.agent, self.ben)

    def test_the_model_refuses_the_sale_on_full_clean_and_on_plain_save(self):
        reserve_car(
            car=self.shared_car,
            customer=self.ana_customer,
            agent=self.ana,
            user=self.manager_user,
        )
        sale = Sale(
            car=self.shared_car,
            customer=self.ben_customer,
            agent=self.ben,
            sale_price=Decimal("1000000.00"),
        )
        with self.assertRaisesMessage(ValidationError, RESERVED_OTHER):
            sale.full_clean()
        with self.assertRaisesMessage(ValidationError, RESERVED_OTHER):
            Sale.objects.create(
                car=self.shared_car,
                customer=self.ben_customer,
                agent=self.ben,
                sale_price=Decimal("1000000.00"),
            )
        self.assertFalse(Sale.objects.exists())

    def test_the_reserved_customer_can_buy_and_the_reservation_ends_by_the_sale(self):
        reservation = self.reserve_for_ana(JAN_1)
        with on_day(JAN_8):
            sale = create_sale(
                car=self.ana_car,
                customer=self.ana_customer,
                agent=self.ana,
                sale_price=Decimal("1000000.00"),
            )
        reservation.refresh_from_db()
        self.assertEqual(reservation.ended_how, Reservation.EndedHow.SOLD)
        self.assertEqual(reservation.ended_sale, sale)
        self.assertIsNone(reservation.ended_by)
        self.assertIsNotNone(reservation.ended_at)
        self.assertEqual(self.shown(self.ana_car), Car.Status.SOLD)

    def test_a_lapsed_reservation_is_closed_as_expired_when_the_car_is_sold(self):
        reservation = self.reserve_for_ana(JAN_1)
        with on_day(JAN_9):
            create_sale(
                car=self.ana_car,
                customer=self.ben_customer,
                agent=self.ana,
                sale_price=Decimal("1000000.00"),
            )
        reservation.refresh_from_db()
        self.assertEqual(reservation.ended_how, Reservation.EndedHow.EXPIRED)
        self.assertIsNone(reservation.ended_by)
        self.assertIsNone(reservation.ended_sale)

    def test_cancelling_the_sale_does_not_bring_the_reservation_back(self):
        reservation = self.reserve_for_ana(JAN_1)
        sale = create_sale(
            car=self.ana_car,
            customer=self.ana_customer,
            agent=self.ana,
            sale_price=Decimal("1000000.00"),
        )
        cancel_sale(sale=sale, user=self.manager_user, reason="Financing fell through")
        reservation.refresh_from_db()
        self.assertEqual(reservation.ended_how, Reservation.EndedHow.SOLD)
        self.assertEqual(self.shown(self.ana_car), Car.Status.AVAILABLE)
        # Free again: a new reservation for someone else is allowed.
        reserve_car(
            car=self.ana_car,
            customer=self.ben_customer,
            agent=self.ana,
            user=self.manager_user,
        )


class LegacyLabelTests(ReservationFixtureMixin, TestCase):
    def test_a_hand_set_reserved_label_shows_as_available_and_can_be_sold_or_reserved(self):
        Car.objects.filter(pk=self.shared_car.pk).update(status=Car.Status.RESERVED)
        self.assertEqual(self.shown(self.shared_car), Car.Status.AVAILABLE)
        self.assertEqual(
            Car.objects.with_reservation().filter(shown_status=Car.Status.RESERVED).count(), 0
        )
        reservation = reserve_car(
            car=self.shared_car,
            customer=self.ben_customer,
            agent=self.ben,
            user=self.ben.user,
        )
        self.assertEqual(self.shown(self.shared_car), Car.Status.RESERVED)
        release_reservation(reservation=reservation, user=self.ben.user)
        sale = create_sale(
            car=self.shared_car,
            customer=self.ben_customer,
            agent=self.ben,
            sale_price=Decimal("1000000.00"),
        )
        self.assertEqual(sale.car, self.shared_car)

    def test_a_car_marked_sold_with_no_sale_stays_sold(self):
        Car.objects.filter(pk=self.shared_car.pk).update(status=Car.Status.SOLD)
        self.assertEqual(self.shown(self.shared_car), Car.Status.SOLD)


class ManilaClockTests(ReservationFixtureMixin, TestCase):
    """The real dealership date, from the clock: not the fixed day the other tests use."""

    def setUp(self):
        super().setUp()
        self.stop_fixed_day()

    def at(self, moment):
        return mock.patch("django.utils.timezone.now", return_value=moment)

    def test_last_day_is_held_until_manila_midnight_not_utc_midnight(self):
        # Jan 1 at 12:00 UTC is 8:00 PM in Manila, so the hold runs through Jan 8 in Manila.
        with self.at(datetime(2027, 1, 1, 12, 0, tzinfo=UTC)):
            reservation = reserve_car(
                car=self.ana_car,
                customer=self.ana_customer,
                agent=self.ana,
                user=self.ana.user,
            )
        self.assertEqual(reservation.end_date, JAN_8)
        # 15:59 UTC on Jan 8 is 11:59 PM in Manila on Jan 8: still held.
        with self.at(datetime(2027, 1, 8, 15, 59, tzinfo=UTC)):
            self.assertTrue(reservation.is_current)
            self.assertEqual(self.shown(self.ana_car), Car.Status.RESERVED)
        # 16:00 UTC on Jan 8 is 12:00 AM in Manila on Jan 9: free.
        with self.at(datetime(2027, 1, 8, 16, 0, tzinfo=UTC)):
            self.assertFalse(reservation.is_current)
            self.assertEqual(self.shown(self.ana_car), Car.Status.AVAILABLE)


class EndedByTests(ReservationFixtureMixin, TestCase):
    def test_a_sale_records_the_login_that_ended_the_hold(self):
        reservation = self.reserve_for_ana(JAN_1)
        sale = create_sale(
            car=self.ana_car,
            customer=self.ana_customer,
            agent=self.ana,
            sale_price=Decimal("1000000.00"),
            user=self.manager_user,
        )
        reservation.refresh_from_db()
        self.assertEqual(reservation.ended_how, Reservation.EndedHow.SOLD)
        self.assertEqual(reservation.ended_sale, sale)
        self.assertEqual(reservation.ended_by, self.manager_user)

    def test_a_sale_from_code_with_no_login_leaves_ended_by_empty(self):
        reservation = self.reserve_for_ana(JAN_1)
        create_sale(
            car=self.ana_car,
            customer=self.ana_customer,
            agent=self.ana,
            sale_price=Decimal("1000000.00"),
        )
        reservation.refresh_from_db()
        self.assertEqual(reservation.ended_how, Reservation.EndedHow.SOLD)
        self.assertIsNone(reservation.ended_by)

    def test_a_sold_reservation_may_name_the_login_that_sold_the_car(self):
        sale = create_sale(
            car=self.ben_car,
            customer=self.ben_customer,
            agent=self.ben,
            sale_price=Decimal("1000000.00"),
        )
        Reservation.objects.create(
            car=self.shared_car,
            customer=self.ben_customer,
            agent=self.ben,
            made_by=self.manager_user,
            end_date=JAN_8,
            ended_at=datetime(2027, 1, 2, 10, 0, tzinfo=ZoneInfo("Asia/Manila")),
            ended_how=Reservation.EndedHow.SOLD,
            ended_sale=sale,
            ended_by=self.manager_user,
        )

    def test_an_expired_reservation_never_has_a_person(self):
        reservation = self.reserve_for_ana(JAN_1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Reservation.objects.filter(pk=reservation.pk).update(
                ended_at=datetime(2027, 1, 9, 0, 0, tzinfo=ZoneInfo("Asia/Manila")),
                ended_how=Reservation.EndedHow.EXPIRED,
                ended_by=self.manager_user,
            )
