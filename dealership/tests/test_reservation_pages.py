"""Reservations on the site (CD-21): the role table on each page, the forms, and what staff see."""

from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from dealership.access import can_see_holder
from dealership.forms import SaleForm
from dealership.models import Car, Reservation, Sale
from dealership.services import create_sale, reserve_car

from .test_reservations import JAN_8, JAN_9, ReservationFixtureMixin, on_day

PASSWORD = "pass12345"
UNTIL_JAN_8 = "Reserved until Jan 8, 2027"


def car_url(car):
    return reverse("dealership:car_detail", args=[car.pk])


def reserve_url(car):
    return reverse("dealership:car_reserve", args=[car.pk])


def extend_url(reservation):
    return reverse("dealership:reservation_extend", args=[reservation.pk])


def release_url(reservation):
    return reverse("dealership:reservation_release", args=[reservation.pk])


class PageFixtureMixin(ReservationFixtureMixin):
    def setUp(self):
        super().setUp()
        self.ana_held = self.make_car("JTDB0000000000904")
        self.ana_held.agents.add(self.ana)
        self.ana_reservation = reserve_car(
            car=self.ana_held,
            customer=self.ana_customer,
            agent=self.ana,
            user=self.ana.user,
        )
        self.shared_held = self.make_car("JTDB0000000000905")
        self.shared_held.agents.add(self.ana, self.ben)
        self.ben_reservation = reserve_car(
            car=self.shared_held,
            customer=self.ben_customer,
            agent=self.ben,
            user=self.manager_user,
        )

    def login_as(self, user):
        self.client.force_login(user.user if hasattr(user, "user") else user)

    def car_data(self, car, **overrides):
        data = {
            "vin": car.vin,
            "make": car.make,
            "model": car.model,
            "year": str(car.year),
            "price": "1000000.00",
            "color": "",
            "mileage": "0",
            "status": "available",
            "description": "",
            "agents": [str(agent.pk) for agent in car.agents.all()],
            "photos-TOTAL_FORMS": "0",
            "photos-INITIAL_FORMS": "0",
            "photos-MIN_NUM_FORMS": "0",
            "photos-MAX_NUM_FORMS": "1000",
        }
        data.update(overrides)
        return data

    def sale_data(self, car, customer, agent):
        return {
            "car": str(car.pk),
            "customer": str(customer.pk),
            "agent": str(agent.pk),
            "sale_price": "1000000.00",
            "sold_at": "2026-12-20T10:30",
        }


class CarPageTests(PageFixtureMixin, TestCase):
    def test_agent_sees_the_end_date_and_its_own_holder_with_a_release_button(self):
        self.login_as(self.ana)
        response = self.client.get(car_url(self.ana_held))
        self.assertContains(response, UNTIL_JAN_8)
        self.assertContains(response, "Carlo Ramos")
        self.assertContains(response, release_url(self.ana_reservation))
        self.assertNotContains(response, extend_url(self.ana_reservation))
        self.assertNotContains(response, reserve_url(self.ana_held))

    def test_agent_sees_a_car_held_for_another_agents_customer_but_not_the_name(self):
        self.login_as(self.ana)
        response = self.client.get(car_url(self.shared_held))
        self.assertContains(response, UNTIL_JAN_8)
        self.assertNotContains(response, "Liza Mercado")
        self.assertNotContains(response, release_url(self.ben_reservation))
        self.assertNotContains(response, extend_url(self.ben_reservation))
        self.assertNotContains(response, reserve_url(self.shared_held))

    def test_manager_sees_the_holder_and_can_extend_and_release(self):
        self.login_as(self.manager_user)
        response = self.client.get(car_url(self.shared_held))
        self.assertContains(response, "Liza Mercado")
        self.assertContains(response, extend_url(self.ben_reservation))
        self.assertContains(response, release_url(self.ben_reservation))
        self.assertNotContains(response, reserve_url(self.shared_held))

    def test_a_free_car_offers_reserve_to_a_manager_and_to_its_agent_only(self):
        free = self.ana_car
        self.login_as(self.ana)
        self.assertContains(self.client.get(car_url(free)), reserve_url(free))
        self.login_as(self.ben)
        self.assertNotContains(self.client.get(car_url(free)), reserve_url(free))
        self.login_as(self.manager_user)
        self.assertContains(self.client.get(car_url(free)), reserve_url(free))

    def test_car_page_shows_available_after_the_end_date(self):
        self.login_as(self.manager_user)
        with on_day(JAN_9):
            response = self.client.get(car_url(self.ana_held))
        self.assertNotContains(response, UNTIL_JAN_8)
        self.assertEqual(response.context["car"].shown_status, Car.Status.AVAILABLE)

    def test_car_page_shows_sold_for_a_sold_car_that_had_a_reservation(self):
        self.login_as(self.manager_user)
        create_sale(
            car=self.ana_held,
            customer=self.ana_customer,
            agent=self.ana,
            sale_price=Decimal("1000000.00"),
        )
        response = self.client.get(car_url(self.ana_held))
        self.assertNotContains(response, UNTIL_JAN_8)
        self.assertContains(response, "Sold")


class CarListAndDashboardTests(PageFixtureMixin, TestCase):
    def test_car_list_shows_the_end_date_and_the_reserved_filter_works(self):
        self.login_as(self.manager_user)
        response = self.client.get(reverse("dealership:car_list"))
        self.assertContains(response, UNTIL_JAN_8)
        reserved = self.client.get(reverse("dealership:car_list"), {"status": "reserved"})
        self.assertEqual(
            {car.pk for car in reserved.context["cars"]},
            {self.ana_held.pk, self.shared_held.pk},
        )

    def test_legacy_label_is_not_reserved_in_the_list_or_filter(self):
        Car.objects.filter(pk=self.ana_car.pk).update(status=Car.Status.RESERVED)
        self.login_as(self.manager_user)
        response = self.client.get(reverse("dealership:car_list"), {"status": "reserved"})
        self.assertNotIn(self.ana_car.pk, {car.pk for car in response.context["cars"]})
        available = self.client.get(reverse("dealership:car_list"), {"status": "available"})
        self.assertIn(self.ana_car.pk, {car.pk for car in available.context["cars"]})
        self.assertContains(self.client.get(reverse("dealership:car_list")), "Available")

    def test_list_and_filter_drop_a_reservation_after_its_end_date(self):
        self.login_as(self.manager_user)
        with on_day(JAN_9):
            response = self.client.get(reverse("dealership:car_list"), {"status": "reserved"})
            self.assertEqual(list(response.context["cars"]), [])

    def test_dashboard_counts_use_current_reservations_and_the_legacy_label(self):
        Car.objects.filter(pk=self.ana_car.pk).update(status=Car.Status.RESERVED)
        self.login_as(self.manager_user)
        counts = self.client.get(reverse("dealership:home")).context["counts"]
        self.assertEqual(counts["reserved"], 2)
        self.assertEqual(counts["sold"], 0)
        # Available: the legacy-labelled car, the shared car and Ben's car. Held cars are not.
        self.assertEqual(counts["available"], 3)
        home = self.client.get(reverse("dealership:home"))
        self.assertEqual(home.context["stock_value"], Decimal("2700000.00"))
        with on_day(JAN_9):
            counts = self.client.get(reverse("dealership:home")).context["counts"]
        self.assertEqual(counts["reserved"], 0)
        self.assertEqual(counts["available"], 5)

    def test_customer_page_lists_current_reservations_only(self):
        self.login_as(self.ana)
        response = self.client.get(
            reverse("dealership:customer_detail", args=[self.ana_customer.pk])
        )
        self.assertEqual(list(response.context["reservations"]), [self.ana_reservation])
        self.assertContains(response, self.ana_held.model)
        self.assertContains(response, UNTIL_JAN_8)
        with on_day(JAN_9):
            response = self.client.get(
                reverse("dealership:customer_detail", args=[self.ana_customer.pk])
            )
        self.assertEqual(list(response.context["reservations"]), [])


class ReserveFormTests(PageFixtureMixin, TestCase):
    def test_agent_reserve_page_offers_only_its_own_customer_and_itself(self):
        self.login_as(self.ana)
        form = self.client.get(reserve_url(self.ana_car)).context["form"]
        self.assertEqual(list(form.fields["customer"].queryset), [self.ana_customer])
        self.assertEqual(list(form.fields["agent"].queryset), [self.ana])

    def test_manager_reserve_page_offers_active_agents_assigned_to_the_car(self):
        self.login_as(self.manager_user)
        form = self.client.get(reserve_url(self.shared_car)).context["form"]
        self.assertEqual(set(form.fields["agent"].queryset), {self.ana, self.ben})
        self.assertIn(self.ben_customer, set(form.fields["customer"].queryset))
        self.assertIn(self.ana_customer, set(form.fields["customer"].queryset))

    def test_agent_reserves_for_its_own_customer_and_is_sent_to_the_car(self):
        self.login_as(self.ana)
        response = self.client.post(
            reserve_url(self.ana_car),
            {"customer": str(self.ana_customer.pk), "agent": str(self.ana.pk)},
        )
        self.assertRedirects(response, car_url(self.ana_car))
        reservation = Reservation.objects.get(car=self.ana_car)
        self.assertEqual(reservation.end_date, date(2027, 1, 8))
        self.assertEqual(reservation.made_by, self.ana.user)

    def test_agent_changed_form_with_another_agents_customer_is_refused(self):
        self.login_as(self.ana)
        response = self.client.post(
            reserve_url(self.ana_car),
            {"customer": str(self.ben_customer.pk), "agent": str(self.ana.pk)},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("customer", response.context["form"].errors)
        self.assertFalse(Reservation.objects.filter(car=self.ana_car).exists())

    def test_agent_changed_form_with_another_agent_is_refused(self):
        self.login_as(self.ana)
        response = self.client.post(
            reserve_url(self.ana_car),
            {"customer": str(self.ana_customer.pk), "agent": str(self.ben.pk)},
        )
        self.assertIn("agent", response.context["form"].errors)
        self.assertFalse(Reservation.objects.filter(car=self.ana_car).exists())

    def test_agent_cannot_reserve_a_car_not_assigned_to_it(self):
        self.login_as(self.ana)
        response = self.client.post(
            reserve_url(self.ben_car),
            {"customer": str(self.ana_customer.pk), "agent": str(self.ana.pk)},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "You cannot reserve this car for this customer.")
        self.assertFalse(Reservation.objects.filter(car=self.ben_car).exists())

    def test_reserved_car_refuses_a_second_reservation_on_the_page(self):
        self.login_as(self.manager_user)
        response = self.client.post(
            reserve_url(self.ana_held),
            {"customer": str(self.ben_customer.pk), "agent": str(self.ana.pk)},
        )
        errors = response.context["form"].non_field_errors()
        self.assertEqual(list(errors), ["This car is reserved for another customer."])
        self.assertEqual(Reservation.objects.filter(car=self.ana_held).count(), 1)


class ExtendAndReleasePageTests(PageFixtureMixin, TestCase):
    def test_manager_extends_to_a_later_date(self):
        self.login_as(self.manager_user)
        response = self.client.post(extend_url(self.ana_reservation), {"end_date": "2027-01-20"})
        self.assertRedirects(response, car_url(self.ana_held))
        self.ana_reservation.refresh_from_db()
        self.assertEqual(self.ana_reservation.end_date, date(2027, 1, 20))

    def test_extend_refuses_an_earlier_date_with_a_message(self):
        self.login_as(self.manager_user)
        response = self.client.post(extend_url(self.ana_reservation), {"end_date": "2027-01-02"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("end_date", response.context["form"].errors)
        self.ana_reservation.refresh_from_db()
        self.assertEqual(self.ana_reservation.end_date, JAN_8)

    def test_agent_cannot_open_or_post_the_extend_page(self):
        self.login_as(self.ana)
        self.assertEqual(self.client.get(extend_url(self.ana_reservation)).status_code, 403)
        response = self.client.post(extend_url(self.ana_reservation), {"end_date": "2027-02-01"})
        self.assertEqual(response.status_code, 403)
        self.ana_reservation.refresh_from_db()
        self.assertEqual(self.ana_reservation.end_date, JAN_8)

    def test_release_page_asks_first_and_a_get_changes_nothing(self):
        self.login_as(self.ana)
        response = self.client.get(release_url(self.ana_reservation))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Release")
        self.ana_reservation.refresh_from_db()
        self.assertIsNone(self.ana_reservation.ended_at)

    def test_agent_releases_its_own_reservation(self):
        self.login_as(self.ana)
        response = self.client.post(release_url(self.ana_reservation))
        self.assertRedirects(response, car_url(self.ana_held))
        self.ana_reservation.refresh_from_db()
        self.assertEqual(self.ana_reservation.ended_by, self.ana.user)

    def test_agent_cannot_release_another_agents_reservation(self):
        self.login_as(self.ana)
        self.assertEqual(self.client.get(release_url(self.ben_reservation)).status_code, 404)
        self.assertEqual(self.client.post(release_url(self.ben_reservation)).status_code, 404)
        self.ben_reservation.refresh_from_db()
        self.assertIsNone(self.ben_reservation.ended_at)

    def test_manager_releases_any_reservation(self):
        self.login_as(self.manager_user)
        self.client.post(release_url(self.ben_reservation))
        self.ben_reservation.refresh_from_db()
        self.assertEqual(self.ben_reservation.ended_by, self.manager_user)

    def test_released_car_shows_available_and_a_second_release_changes_nothing(self):
        self.login_as(self.manager_user)
        self.client.post(release_url(self.ana_reservation))
        response = self.client.post(release_url(self.ana_reservation))
        self.assertContains(response, "already ended", status_code=200)
        self.assertNotContains(self.client.get(car_url(self.ana_held)), UNTIL_JAN_8)

    def test_get_of_any_reservation_page_changes_nothing(self):
        self.login_as(self.manager_user)
        before = list(Reservation.objects.values_list("pk", "end_date", "ended_at"))
        for url in (
            reserve_url(self.ana_car),
            extend_url(self.ana_reservation),
            release_url(self.ana_reservation),
        ):
            self.client.get(url)
        self.assertEqual(
            list(Reservation.objects.values_list("pk", "end_date", "ended_at")), before
        )


class SaleFormAndSiteSaleTests(PageFixtureMixin, TestCase):
    def test_agent_sale_form_leaves_out_cars_held_for_other_agents_customers(self):
        self.login_as(self.ana)
        form = self.client.get(reverse("dealership:sale_create")).context["form"]
        cars = set(form.fields["car"].queryset)
        self.assertNotIn(self.shared_held, cars)
        self.assertIn(self.ana_held, cars)
        self.assertIn(self.ana_car, cars)

    def test_agent_sale_form_keeps_a_car_held_for_its_own_customer(self):
        self.login_as(self.ben)
        form = self.client.get(reverse("dealership:sale_create")).context["form"]
        self.assertIn(self.shared_held, set(form.fields["car"].queryset))

    def test_manager_sale_form_offers_held_cars_too(self):
        self.login_as(self.manager_user)
        form = self.client.get(reverse("dealership:sale_create")).context["form"]
        self.assertIsInstance(form, SaleForm)
        self.assertIn(self.shared_held, set(form.fields["car"].queryset))

    def test_site_sale_to_another_customer_is_refused_without_naming_the_holder(self):
        self.login_as(self.manager_user)
        response = self.client.post(
            reverse("dealership:sale_create"),
            self.sale_data(self.ana_held, self.ben_customer, self.ana),
        )
        self.assertEqual(response.status_code, 200)
        # The dropdown lists every customer for a manager, so only the message is checked.
        self.assertEqual(
            list(response.context["form"].errors["car"]),
            ["This car is reserved for another customer."],
        )
        self.assertFalse(Sale.objects.exists())

    def test_holder_buys_the_car_through_the_site_and_the_reservation_ends(self):
        self.login_as(self.ana)
        response = self.client.post(
            reverse("dealership:sale_create"),
            self.sale_data(self.ana_held, self.ana_customer, self.ana),
        )
        sale = Sale.objects.get()
        self.assertRedirects(response, reverse("dealership:sale_detail", args=[sale.pk]))
        self.ana_reservation.refresh_from_db()
        self.assertEqual(self.ana_reservation.ended_sale, sale)

    def test_agent_sale_to_another_agents_customer_on_a_shared_car_is_refused(self):
        self.login_as(self.ana)
        response = self.client.post(
            reverse("dealership:sale_create"),
            self.sale_data(self.shared_held, self.ben_customer, self.ana),
        )
        self.assertIn("customer", response.context["form"].errors)
        self.assertFalse(Sale.objects.exists())


class CarFormAndLegacyLabelTests(PageFixtureMixin, TestCase):
    def test_car_form_does_not_offer_reserved(self):
        self.login_as(self.manager_user)
        form = self.client.get(reverse("dealership:car_edit", args=[self.ana_car.pk])).context[
            "form"
        ]
        values = [value for value, _ in form.fields["status"].choices]
        self.assertNotIn("reserved", values)
        self.assertIn("available", values)

    def test_legacy_reserved_car_can_be_edited_in_other_details(self):
        Car.objects.filter(pk=self.ana_car.pk).update(status=Car.Status.RESERVED)
        self.login_as(self.manager_user)
        self.ana_car.refresh_from_db()
        data = self.car_data(self.ana_car, price="950000.00", status="available")
        response = self.client.post(reverse("dealership:car_edit", args=[self.ana_car.pk]), data)
        self.assertEqual(response.status_code, 302)
        self.ana_car.refresh_from_db()
        self.assertEqual(self.ana_car.price, Decimal("950000.00"))

    def test_editing_a_held_car_does_not_disturb_its_reservation(self):
        self.login_as(self.manager_user)
        self.ana_held.refresh_from_db()
        data = self.car_data(self.ana_held, price="1100000.00", status="available")
        response = self.client.post(reverse("dealership:car_edit", args=[self.ana_held.pk]), data)
        self.assertEqual(response.status_code, 302)
        self.ana_reservation.refresh_from_db()
        self.assertIsNone(self.ana_reservation.ended_at)
        self.assertEqual(self.ana_reservation.end_date, JAN_8)
        self.assertContains(self.client.get(car_url(self.ana_held)), UNTIL_JAN_8)

    def test_a_posted_reserved_status_is_refused_on_the_car_form(self):
        self.login_as(self.manager_user)
        data = self.car_data(self.ana_car, status="reserved")
        response = self.client.post(reverse("dealership:car_edit", args=[self.ana_car.pk]), data)
        self.assertEqual(response.status_code, 200)
        self.assertIn("status", response.context["form"].errors)
        self.ana_car.refresh_from_db()
        self.assertEqual(self.ana_car.status, Car.Status.AVAILABLE)


class AdminReservationTests(PageFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.admin_user = get_user_model().objects.create_superuser(
            "root", "root@example.com", PASSWORD
        )
        self.client.force_login(self.admin_user)

    def test_reservations_can_be_seen_but_not_added_changed_or_deleted(self):
        self.assertEqual(
            self.client.get(reverse("admin:dealership_reservation_changelist")).status_code,
            200,
        )
        url = reverse("admin:dealership_reservation_change", args=[self.ana_reservation.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(
            self.client.get(reverse("admin:dealership_reservation_add")).status_code, 403
        )
        self.client.post(url, {"end_date": "2027-06-01"})
        self.ana_reservation.refresh_from_db()
        self.assertEqual(self.ana_reservation.end_date, JAN_8)
        delete = reverse("admin:dealership_reservation_delete", args=[self.ana_reservation.pk])
        self.assertEqual(self.client.post(delete, {"post": "yes"}).status_code, 403)
        self.assertTrue(Reservation.objects.filter(pk=self.ana_reservation.pk).exists())

    def test_car_admin_does_not_offer_reserved_and_shows_the_current_status(self):
        Car.objects.filter(pk=self.ana_car.pk).update(status=Car.Status.RESERVED)
        url = reverse("admin:dealership_car_change", args=[self.ana_car.pk])
        form = self.client.get(url).context["adminform"].form
        self.assertNotIn("reserved", [value for value, _ in form.fields["status"].choices])
        self.assertEqual(form.initial["status"], Car.Status.AVAILABLE)
        listing = self.client.get(reverse("admin:dealership_car_changelist"))
        self.assertEqual(listing.status_code, 200)
        reserved = self.client.get(
            reverse("admin:dealership_car_changelist"), {"shown_status": "reserved"}
        )
        self.assertNotContains(reserved, self.ana_car.vin)
        self.assertContains(reserved, self.ana_held.vin)


class RoleTableTests(PageFixtureMixin, TestCase):
    """One test per row of the reservation table. Each row is checked for an agent, a manager
    and a login with no role."""

    def roles(self):
        return (("agent", self.ana), ("manager", self.manager_user), ("no role", self.no_role))

    def test_reserve_a_car(self):
        # Agent: own name, own customer, own car. Manager: any customer, any assigned agent.
        # No role: refused by the middleware.
        expected = {"agent": 200, "manager": 200, "no role": 403}
        for role, user in self.roles():
            with self.subTest(role=role):
                self.login_as(user)
                self.assertEqual(
                    self.client.get(reserve_url(self.ana_car)).status_code, expected[role]
                )

    def test_extend(self):
        expected = {"agent": 403, "manager": 200, "no role": 403}
        for role, user in self.roles():
            with self.subTest(role=role):
                self.login_as(user)
                self.assertEqual(
                    self.client.get(extend_url(self.ana_reservation)).status_code, expected[role]
                )

    def test_release(self):
        # Agent: only its own. The other agent's reservation is not found for it.
        expected = {"agent": 200, "manager": 200, "no role": 403}
        for role, user in self.roles():
            with self.subTest(role=role):
                self.login_as(user)
                self.assertEqual(
                    self.client.get(release_url(self.ana_reservation)).status_code, expected[role]
                )
        self.login_as(self.ana)
        self.assertEqual(self.client.get(release_url(self.ben_reservation)).status_code, 404)
        self.login_as(self.manager_user)
        self.assertEqual(self.client.get(release_url(self.ben_reservation)).status_code, 200)

    def test_sell_a_reserved_car_only_to_the_holder(self):
        # Agent: its own customers only, so Ben's customer is refused on the customer field.
        self.login_as(self.ana)
        response = self.client.post(
            reverse("dealership:sale_create"),
            self.sale_data(self.ana_held, self.ben_customer, self.ana),
        )
        self.assertIn("customer", response.context["form"].errors)
        # Manager: any customer, but the car is held for someone else.
        self.login_as(self.manager_user)
        response = self.client.post(
            reverse("dealership:sale_create"),
            self.sale_data(self.ana_held, self.ben_customer, self.ana),
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "This car is reserved for another customer.")
        self.assertFalse(Sale.objects.exists())
        # No role: refused before any sale is looked at.
        self.login_as(self.no_role)
        response = self.client.post(
            reverse("dealership:sale_create"),
            self.sale_data(self.ana_held, self.ana_customer, self.ana),
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Sale.objects.exists())

    def test_see_that_a_car_is_reserved_and_until_when(self):
        for role, user in self.roles():
            with self.subTest(role=role):
                self.login_as(user)
                if role == "no role":
                    self.assertEqual(self.client.get(car_url(self.ana_held)).status_code, 403)
                    continue
                self.assertContains(self.client.get(car_url(self.ana_held)), UNTIL_JAN_8)

    def test_see_who_a_reservation_is_for(self):
        # Agent: only its own reservation or its own customer. Manager: always.
        self.login_as(self.ana)
        self.assertContains(self.client.get(car_url(self.ana_held)), "Carlo Ramos")
        self.assertNotContains(self.client.get(car_url(self.shared_held)), "Liza Mercado")
        self.login_as(self.manager_user)
        self.assertContains(self.client.get(car_url(self.shared_held)), "Liza Mercado")

    def test_the_reserved_customer_can_buy_the_car(self):
        self.login_as(self.ana)
        self.client.post(
            reverse("dealership:sale_create"),
            self.sale_data(self.ana_held, self.ana_customer, self.ana),
        )
        self.assertEqual(Sale.objects.count(), 1)
        self.ana_reservation.refresh_from_db()
        self.assertEqual(self.ana_reservation.ended_sale, Sale.objects.get())


RESERVED_OTHER_TEXT = "This car is reserved for another customer."


class HeldCarSaleAndVisibilityTests(PageFixtureMixin, TestCase):
    def test_agent_sale_on_its_own_car_held_for_another_customer_says_so(self):
        reserve_car(
            car=self.shared_car,
            customer=self.ana_customer,
            agent=self.ana,
            user=self.manager_user,
        )
        # Ben opened the form before the hold. He submits for his own customer.
        self.login_as(self.ben)
        response = self.client.post(
            reverse("dealership:sale_create"),
            self.sale_data(self.shared_car, self.ben_customer, self.ben),
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["form"].errors["car"]), [RESERVED_OTHER_TEXT])
        self.assertNotContains(response, "Carlo Ramos")
        self.assertFalse(Sale.objects.exists())
        self.ben_customer.refresh_from_db()
        self.assertEqual(self.ben_customer.agent, self.ben)

    def test_agent_sale_on_a_car_not_assigned_to_it_keeps_the_generic_refusal(self):
        self.login_as(self.ben)
        for car in (self.ana_car, self.ana_held):
            with self.subTest(car=car.vin):
                response = self.client.post(
                    reverse("dealership:sale_create"),
                    self.sale_data(car, self.ben_customer, self.ben),
                )
                message = response.context["form"].errors["car"][0]
                self.assertIn("Select a valid choice", message)
                self.assertNotIn("reserved", message)
        self.assertFalse(Sale.objects.exists())

    def test_agent_sees_the_holder_when_the_customer_is_its_own_under_another_agents_name(self):
        reservation = reserve_car(
            car=self.shared_car,
            customer=self.ana_customer,
            agent=self.ben,
            user=self.manager_user,
        )
        self.login_as(self.ana)
        response = self.client.get(car_url(self.shared_car))
        self.assertContains(response, "Carlo Ramos")
        self.assertNotContains(response, release_url(reservation))
        self.assertTrue(can_see_holder(self.ana.user, reservation))
        self.assertTrue(can_see_holder(self.ben.user, reservation))
        self.assertFalse(can_see_holder(self.no_role, reservation))

    def test_record_sale_is_hidden_from_an_agent_for_a_car_held_for_someone_elses_customer(self):
        # shared_held is assigned to Ana and Ben, and held for Ben's customer.
        sale_link = reverse("dealership:sale_create") + f"?car={self.shared_held.pk}"
        self.login_as(self.ana)
        response = self.client.get(car_url(self.shared_held))
        self.assertFalse(response.context["can_record_sale"])
        self.assertNotContains(response, sale_link)
        self.login_as(self.ben)
        self.assertTrue(self.client.get(car_url(self.shared_held)).context["can_record_sale"])
        self.login_as(self.manager_user)
        self.assertTrue(self.client.get(car_url(self.shared_held)).context["can_record_sale"])

    def test_record_sale_still_shows_for_the_agents_own_held_customer(self):
        self.login_as(self.ana)
        response = self.client.get(car_url(self.ana_held))
        self.assertTrue(response.context["can_record_sale"])

    def test_agent_sale_through_the_site_records_the_agent_login_as_ended_by(self):
        self.login_as(self.ana)
        self.client.post(
            reverse("dealership:sale_create"),
            self.sale_data(self.ana_held, self.ana_customer, self.ana),
        )
        self.ana_reservation.refresh_from_db()
        self.assertEqual(self.ana_reservation.ended_how, Reservation.EndedHow.SOLD)
        self.assertEqual(self.ana_reservation.ended_by, self.ana.user)


class AdminSaleRuleTests(PageFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.admin_user = get_user_model().objects.create_superuser(
            "root2", "root2@example.com", PASSWORD
        )
        self.client.force_login(self.admin_user)
        self.url = reverse("admin:dealership_sale_add")

    def admin_sale(self, car, customer, agent):
        return {
            "car": str(car.pk),
            "customer": str(customer.pk),
            "agent": str(agent.pk),
            "sale_price": "1000000.00",
            "sold_at_0": "2026-12-20",
            "sold_at_1": "10:30:00",
        }

    def test_admin_add_sale_refuses_a_car_held_for_another_customer(self):
        # shared_held is held for Ben's customer. The admin tries Ana's customer.
        response = self.client.post(
            self.url, self.admin_sale(self.shared_held, self.ana_customer, self.ana)
        )
        self.assertEqual(response.status_code, 200)
        errors = response.context["adminform"].form.errors["car"]
        self.assertEqual(list(errors), [RESERVED_OTHER_TEXT])
        self.assertFalse(Sale.objects.exists())
        self.ben_reservation.refresh_from_db()
        self.assertIsNone(self.ben_reservation.ended_at)

    def test_admin_add_sale_to_the_holder_records_the_admin_login_as_ended_by(self):
        response = self.client.post(
            self.url, self.admin_sale(self.shared_held, self.ben_customer, self.ben)
        )
        self.assertEqual(response.status_code, 302)
        self.ben_reservation.refresh_from_db()
        self.assertEqual(self.ben_reservation.ended_how, Reservation.EndedHow.SOLD)
        self.assertEqual(self.ben_reservation.ended_sale, Sale.objects.get())
        self.assertEqual(self.ben_reservation.ended_by, self.admin_user)
