"""Who may see and do what: an agent, a manager and a login with no role, for every page."""

import tempfile
from decimal import Decimal

from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.urls import URLResolver, reverse

from dealership.access import is_manager
from dealership.forms import CustomerForm, SaleForm
from dealership.models import Agent, Car, CarPhoto, Customer, Manager, Reservation, Sale
from dealership.services import create_sale, reserve_car

from .helpers import TempMediaMixin, make_image, make_login

PASSWORD = "pass12345"

# Every page of the site, as the URL pattern is written. Each row gives the status for
# (agent, manager, login with no role) on a GET, and which object fills the <pk> or <path>.
# A new page that is not in this table fails the test below.
PAGES = {
    "": (None, (200, 200, 403)),
    "healthz/": (None, (200, 200, 200)),
    "accounts/login/": (None, (200, 200, 200)),
    "accounts/logout/": (None, (405, 405, 405)),  # Logout is a POST only.
    "accounts/password_change/": (None, (200, 200, 403)),
    "accounts/password_change/done/": (None, (200, 200, 403)),
    "cars/": (None, (200, 200, 403)),
    "cars/new/": (None, (403, 200, 403)),
    "cars/<int:pk>/": ("car", (200, 200, 403)),
    "cars/<int:pk>/edit/": ("car", (403, 200, 403)),
    "sales/": (None, (200, 200, 403)),
    "sales/new/": (None, (200, 200, 403)),
    "sales/<int:pk>/": ("sale", (200, 200, 403)),
    "sales/<int:pk>/cancel/": ("sale", (403, 200, 403)),
    "customers/": (None, (200, 200, 403)),
    "customers/new/": (None, (200, 200, 403)),
    "customers/<int:pk>/": ("customer", (200, 200, 403)),
    "customers/<int:pk>/edit/": ("customer", (200, 200, 403)),
    "cars/<int:pk>/reserve/": ("car", (200, 200, 403)),
    "reservations/<int:pk>/extend/": ("reservation", (403, 200, 403)),
    "reservations/<int:pk>/release/": ("reservation", (200, 200, 403)),
    "reports/": (None, (403, 200, 403)),
    "media/<path:path>": ("photo", (200, 200, 403)),
}


def site_routes(patterns, prefix=""):
    """Every URL pattern in the site, as text. The admin has its own checks, so it is skipped."""
    for entry in patterns:
        if isinstance(entry, URLResolver):
            route = prefix + str(entry.pattern)
            if route.startswith("admin/"):
                continue
            yield from site_routes(entry.url_patterns, route)
        else:
            route = prefix + str(entry.pattern)
            if not route.startswith("admin/"):
                yield route


class StaffFixtureMixin(TempMediaMixin):
    def setUp(self):
        super().setUp()
        # No reports file, so the reports page is checked on its own, not on old data.
        empty_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(empty_dir.cleanup)
        override = override_settings(ANALYTICS_DB_PATH=f"{empty_dir.name}/analytics.duckdb")
        override.enable()
        self.addCleanup(override.disable)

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
        self.free_customer = Customer.objects.create(name="Pedro Santos")

        self.car_ana = self.make_car("JTDB0000000000701")
        self.car_ana.agents.add(self.ana)
        self.car_ben = self.make_car("JTDB0000000000702")
        self.car_ben.agents.add(self.ben)
        self.car_sold_ana = self.make_car("JTDB0000000000703")
        self.car_sold_ana.agents.add(self.ana)
        self.car_sold_ben = self.make_car("JTDB0000000000704")
        self.car_sold_ben.agents.add(self.ben)
        self.car_held = self.make_car("JTDB0000000000705")
        self.car_held.agents.add(self.ana)

        self.ana_sale = create_sale(
            car=self.car_sold_ana,
            customer=self.ana_customer,
            agent=self.ana,
            sale_price=Decimal("1300000.00"),
        )
        self.ben_sale = create_sale(
            car=self.car_sold_ben,
            customer=self.ben_customer,
            agent=self.ben,
            sale_price=Decimal("1200000.00"),
        )
        self.photo = CarPhoto.objects.create(
            car=self.car_ana, image=make_image("front.jpg"), is_primary=True
        )
        # Made by the manager, so Ana's login can still be deleted in the login tests below.
        self.ana_reservation = reserve_car(
            car=self.car_held,
            customer=self.ana_customer,
            agent=self.ana,
            user=self.manager_user,
        )

    def make_car(self, vin):
        return Car.objects.create(
            vin=vin, make="Toyota", model="Vios", year=2024, price=Decimal("900000.00")
        )

    def login_as(self, user):
        # Accepts a login or an agent, whose login is signed in.
        self.client.force_login(user.user if isinstance(user, Agent) else user)


class RoleTableTests(StaffFixtureMixin, TestCase):
    """The agent, manager and no-role columns of the rules table, on every page."""

    def objects_for(self, kind):
        return {
            None: None,
            "car": self.car_ana.pk,
            "sale": self.ana_sale.pk,
            "customer": self.ana_customer.pk,
            "photo": self.photo.image.name,
            "reservation": self.ana_reservation.pk,
        }[kind]

    def url_for(self, route, kind):
        value = self.objects_for(kind)
        if value is None:
            return "/" + route
        return "/" + route.replace("<int:pk>", str(value)).replace("<path:path>", str(value))

    def test_every_page_has_its_rule_for_each_role(self):
        roles = (
            ("agent", self.ana),
            ("manager", self.manager_user),
            ("no role", self.no_role),
        )
        for route, (kind, expected) in PAGES.items():
            for index, (role, user) in enumerate(roles):
                with self.subTest(route=route, role=role):
                    self.client.logout()
                    self.login_as(user)
                    response = self.client.get(self.url_for(route, kind))
                    self.assertEqual(response.status_code, expected[index])

    def test_managers_only_page_shows_for_an_agent(self):
        self.login_as(self.ana)
        response = self.client.get(reverse("dealership:car_create"))
        self.assertContains(response, "Managers only", status_code=403)
        response = self.client.get(reverse("analytics:reports"))
        self.assertContains(response, "Managers only", status_code=403)

    def test_login_with_no_role_sees_not_set_up_page_and_can_log_out(self):
        self.login_as(self.no_role)
        response = self.client.get(reverse("dealership:home"))
        self.assertContains(response, "Not set up yet", status_code=403)
        self.assertNotContains(response, "Recent sales", status_code=403)
        self.assertNotContains(response, 'href="/cars/"', status_code=403)
        response = self.client.post(reverse("logout"))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.get(reverse("dealership:home")).status_code, 302)

    def test_inactive_agent_is_stopped_on_the_next_page(self):
        self.login_as(self.ana)
        self.assertEqual(self.client.get(reverse("dealership:home")).status_code, 200)
        self.ana.is_active = False
        self.ana.save(update_fields=["is_active"])
        response = self.client.get(reverse("dealership:home"))
        self.assertContains(response, "Not set up yet", status_code=403)

    def test_login_that_is_both_manager_and_agent_is_a_manager(self):
        self.ben.user.groups.add(Group.objects.get(name="Managers"))
        self.login_as(self.ben)
        self.assertTrue(is_manager(self.ben.user))
        self.assertEqual(self.client.get(reverse("dealership:car_create")).status_code, 200)

    def test_nav_hides_reports_for_agents_and_shows_it_for_managers(self):
        self.login_as(self.ana)
        self.assertNotContains(self.client.get(reverse("dealership:home")), "/reports/")
        self.login_as(self.manager_user)
        self.assertContains(self.client.get(reverse("dealership:home")), "/reports/")


class OtherPeoplesRecordsTests(StaffFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.login_as(self.ana)

    def test_another_agents_sale_is_not_found(self):
        response = self.client.get(reverse("dealership:sale_detail", args=[self.ben_sale.pk]))
        self.assertEqual(response.status_code, 404)

    def test_another_agents_customer_is_not_found(self):
        for name in ("customer_detail", "customer_edit"):
            with self.subTest(name=name):
                response = self.client.get(
                    reverse(f"dealership:{name}", args=[self.ben_customer.pk])
                )
                self.assertEqual(response.status_code, 404)

    def test_customer_with_no_agent_is_not_found(self):
        response = self.client.get(
            reverse("dealership:customer_detail", args=[self.free_customer.pk])
        )
        self.assertEqual(response.status_code, 404)

    def test_sale_and_customer_lists_show_only_own_records(self):
        sales = self.client.get(reverse("dealership:sale_list"))
        self.assertEqual(list(sales.context["sales"]), [self.ana_sale])
        self.assertNotContains(sales, "Liza Mercado")
        customers = self.client.get(reverse("dealership:customer_list"))
        self.assertEqual(list(customers.context["customers"]), [self.ana_customer])
        self.assertNotContains(customers, "Liza Mercado")

    def test_dashboard_shows_counts_for_everyone_but_only_own_recent_sales(self):
        agent_view = self.client.get(reverse("dealership:home"))
        self.login_as(self.manager_user)
        manager_view = self.client.get(reverse("dealership:home"))
        self.assertEqual(agent_view.context["counts"], manager_view.context["counts"])
        self.assertEqual(agent_view.context["stock_value"], manager_view.context["stock_value"])
        self.assertEqual(list(agent_view.context["recent_sales"]), [self.ana_sale])
        self.assertEqual(len(manager_view.context["recent_sales"]), 2)

    def test_car_page_shows_sold_but_hides_buyer_and_price_of_another_sale(self):
        response = self.client.get(reverse("dealership:car_detail", args=[self.car_sold_ben.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context["sale"])
        self.assertContains(response, "Sold")
        self.assertNotContains(response, "Liza Mercado")
        self.assertNotContains(response, "1,200,000.00")
        self.assertNotContains(response, reverse("dealership:sale_detail", args=[self.ben_sale.pk]))

    def test_car_page_shows_buyer_and_link_for_own_sale(self):
        response = self.client.get(reverse("dealership:car_detail", args=[self.car_sold_ana.pk]))
        self.assertEqual(response.context["sale"], self.ana_sale)
        self.assertContains(response, "Carlo Ramos")
        self.assertContains(response, reverse("dealership:sale_detail", args=[self.ana_sale.pk]))

    def test_car_page_offers_record_sale_only_for_own_free_cars(self):
        free = self.client.get(reverse("dealership:car_detail", args=[self.car_ana.pk]))
        self.assertTrue(free.context["can_record_sale"])
        other = self.client.get(reverse("dealership:car_detail", args=[self.car_ben.pk]))
        self.assertFalse(other.context["can_record_sale"])
        sold = self.client.get(reverse("dealership:car_detail", args=[self.car_sold_ana.pk]))
        self.assertFalse(sold.context["can_record_sale"])

    def test_sale_from_a_customer_who_changed_agent_has_no_customer_link(self):
        # Ben's sale stays Ben's, even though Ana is now the customer's agent.
        Customer.objects.filter(pk=self.ben_customer.pk).update(agent=self.ana)
        self.login_as(self.ben)
        response = self.client.get(reverse("dealership:sale_detail", args=[self.ben_sale.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Liza Mercado")
        self.assertNotContains(
            response, reverse("dealership:customer_detail", args=[self.ben_customer.pk])
        )
        self.assertEqual(
            self.client.get(
                reverse("dealership:customer_detail", args=[self.ben_customer.pk])
            ).status_code,
            404,
        )

    def test_name_without_link_shows_on_the_dashboard_and_sales_list_too(self):
        Customer.objects.filter(pk=self.ben_customer.pk).update(agent=self.ana)
        customer_url = reverse("dealership:customer_detail", args=[self.ben_customer.pk])
        self.login_as(self.ben)
        for name in ("dealership:home", "dealership:sale_list"):
            with self.subTest(page=name):
                response = self.client.get(reverse(name))
                self.assertContains(response, "Liza Mercado")
                self.assertNotContains(response, customer_url)

    def test_sale_count_counts_only_the_sales_the_login_may_see(self):
        # Ben sold to this customer. A manager then moves the customer to Ana.
        self.login_as(self.manager_user)
        self.client.post(
            reverse("dealership:customer_edit", args=[self.ben_customer.pk]),
            {
                "name": "Liza Mercado",
                "email": "liza@example.com",
                "phone": "",
                "address": "",
                "notes": "",
                "agent": str(self.ana.pk),
            },
        )
        self.ben_customer.refresh_from_db()
        self.assertEqual(self.ben_customer.agent, self.ana)

        def count_for(user):
            self.login_as(user)
            response = self.client.get(reverse("dealership:customer_list"))
            customers = {c.pk: c for c in response.context["customers"]}
            return customers[self.ben_customer.pk].sale_count

        self.assertEqual(count_for(self.ana), 0)
        self.assertEqual(count_for(self.manager_user), 1)

    def test_customer_page_shows_only_the_sales_this_agent_made(self):
        Sale.objects.filter(pk=self.ben_sale.pk).update(customer=self.ana_customer)
        response = self.client.get(
            reverse("dealership:customer_detail", args=[self.ana_customer.pk])
        )
        self.assertEqual(list(response.context["sales"]), [self.ana_sale])

    def test_media_photo_is_visible_to_agents(self):
        response = self.client.get(self.photo.image.url)
        self.assertEqual(response.status_code, 200)


class AgentWriteRulesTests(StaffFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.login_as(self.ana)

    def car_fields(self, **overrides):
        fields = {
            "vin": "JM3KFBCM0L0000801",
            "make": "Mazda",
            "model": "CX-5",
            "year": "2025",
            "price": "1500000.00",
            "color": "Red",
            "mileage": "100",
            "status": "available",
            "description": "",
            "agents": [str(self.ana.pk)],
            "photos-TOTAL_FORMS": "0",
            "photos-INITIAL_FORMS": "0",
            "photos-MIN_NUM_FORMS": "0",
            "photos-MAX_NUM_FORMS": "1000",
        }
        fields.update(overrides)
        return fields

    def test_agent_cannot_add_or_edit_a_car(self):
        count = Car.objects.count()
        response = self.client.post(reverse("dealership:car_create"), self.car_fields())
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Car.objects.count(), count)
        response = self.client.post(
            reverse("dealership:car_edit", args=[self.car_ana.pk]),
            self.car_fields(vin=self.car_ana.vin, price="1"),
        )
        self.assertEqual(response.status_code, 403)
        self.car_ana.refresh_from_db()
        self.assertEqual(self.car_ana.price, Decimal("900000.00"))

    def test_agent_cannot_cancel_a_sale(self):
        response = self.client.post(
            reverse("dealership:sale_cancel", args=[self.ana_sale.pk]), {"reason": "No"}
        )
        self.assertEqual(response.status_code, 403)
        self.ana_sale.refresh_from_db()
        self.assertFalse(self.ana_sale.is_cancelled)

    def test_sale_form_has_only_own_agent_and_own_lists(self):
        response = self.client.get(reverse("dealership:sale_create"))
        form = response.context["form"]
        self.assertIsInstance(form, SaleForm)
        self.assertIsInstance(form.fields["agent"].widget, forms.HiddenInput)
        self.assertEqual(list(form.fields["agent"].queryset), [self.ana])
        # Held for Ana's own customer, so Ana may sell it to them.
        self.assertEqual(set(form.fields["car"].queryset), {self.car_ana, self.car_held})
        self.assertEqual(list(form.fields["customer"].queryset), [self.ana_customer])

    def sale_data(self, **overrides):
        data = {
            "car": str(self.car_ana.pk),
            "customer": str(self.ana_customer.pk),
            "sale_price": "1250000.00",
            "sold_at": "2026-01-15T10:30",
        }
        data.update(overrides)
        return data

    def test_agent_records_a_sale_to_own_customer_under_own_name(self):
        response = self.client.post(
            reverse("dealership:sale_create"), self.sale_data(agent=str(self.ana.pk))
        )
        sale = Sale.objects.get(car=self.car_ana, cancelled_at=None)
        self.assertRedirects(response, reverse("dealership:sale_detail", args=[sale.pk]))
        self.assertEqual(sale.agent, self.ana)
        self.car_ana.refresh_from_db()
        self.assertEqual(self.car_ana.status, Car.Status.SOLD)

    def test_agent_cannot_record_a_sale_under_another_agent(self):
        response = self.client.post(
            reverse("dealership:sale_create"), self.sale_data(agent=str(self.ben.pk))
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("agent", response.context["form"].errors)
        self.car_ana.refresh_from_db()
        self.assertEqual(self.car_ana.status, Car.Status.AVAILABLE)
        self.assertEqual(Sale.objects.count(), 2)

    def test_agent_cannot_sell_another_agents_customer(self):
        response = self.client.post(
            reverse("dealership:sale_create"),
            self.sale_data(customer=str(self.ben_customer.pk)),
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("customer", response.context["form"].errors)
        self.assertEqual(Sale.objects.count(), 2)

    def test_agent_cannot_sell_a_customer_with_no_agent(self):
        response = self.client.post(
            reverse("dealership:sale_create"),
            self.sale_data(customer=str(self.free_customer.pk)),
        )
        self.assertIn("customer", response.context["form"].errors)
        self.assertEqual(Sale.objects.count(), 2)

    def test_agent_cannot_sell_a_car_not_assigned_to_them(self):
        response = self.client.post(
            reverse("dealership:sale_create"), self.sale_data(car=str(self.car_ben.pk))
        )
        self.assertIn("car", response.context["form"].errors)
        self.car_ben.refresh_from_db()
        self.assertEqual(self.car_ben.status, Car.Status.AVAILABLE)
        self.assertEqual(Sale.objects.count(), 2)

    def test_agent_cannot_change_the_customers_agent(self):
        response = self.client.post(
            reverse("dealership:customer_edit", args=[self.ana_customer.pk]),
            {
                "name": "Carlo Ramos",
                "email": "",
                "phone": "0917 000 0001",
                "address": "",
                "notes": "",
                "agent": str(self.ben.pk),
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("agent", response.context["form"].errors)
        self.ana_customer.refresh_from_db()
        self.assertEqual(self.ana_customer.agent, self.ana)

    def test_agent_add_customer_is_always_theirs(self):
        response = self.client.post(
            reverse("dealership:customer_create"),
            {"name": "Nina Cruz", "phone": "0917 000 0009", "agent": str(self.ana.pk)},
        )
        customer = Customer.objects.get(name="Nina Cruz")
        self.assertRedirects(response, reverse("dealership:customer_detail", args=[customer.pk]))
        self.assertEqual(customer.agent, self.ana)

    def test_agent_cannot_add_a_customer_under_another_agent(self):
        response = self.client.post(
            reverse("dealership:customer_create"),
            {"name": "Nina Cruz", "phone": "0917 000 0009", "agent": str(self.ben.pk)},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("agent", response.context["form"].errors)
        self.assertFalse(Customer.objects.filter(name="Nina Cruz").exists())

    def test_agent_customer_needs_a_phone_or_an_email(self):
        response = self.client.post(
            reverse("dealership:customer_create"), {"name": "Nina Cruz", "phone": "  "}
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Enter a phone number or an email address.")
        self.assertFalse(Customer.objects.filter(name="Nina Cruz").exists())


class AgentLinkConstraintTests(StaffFixtureMixin, TestCase):
    def test_one_login_cannot_be_linked_to_two_agents(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            Agent.objects.create(manager=self.maria, name="Second", user=self.ana.user)

    def test_deleting_the_login_keeps_the_agent(self):
        login = self.ana.user
        login.delete()
        self.ana.refresh_from_db()
        self.assertIsNone(self.ana.user)

    def test_model_validation_refuses_a_login_linked_to_another_agent(self):
        agent = Agent(manager=self.maria, name="Third", user=self.ana.user)
        with self.assertRaises(ValidationError):
            agent.validate_unique()


class EveryPageHasARuleTests(StaffFixtureMixin, TestCase):
    def test_every_site_address_is_in_the_rules_table(self):
        from config.urls import urlpatterns

        routes = set(site_routes(urlpatterns))
        self.assertEqual(routes - set(PAGES), set(), "Add a rule for each new page.")
        self.assertEqual(set(PAGES) - routes, set(), "Remove rules for pages that are gone.")

    def test_admin_is_limited_to_managers_with_staff_status(self):
        admin_index = reverse("admin:index")
        self.login_as(self.no_role)
        self.assertContains(self.client.get(admin_index), "Not set up yet", status_code=403)
        self.login_as(self.ana)
        self.assertEqual(self.client.get(admin_index).status_code, 302)
        self.login_as(self.manager_user)
        self.assertEqual(self.client.get(admin_index).status_code, 302)


class NoRoleWritesTests(StaffFixtureMixin, TestCase):
    """A login with no role is stopped before any write, on POST as well as GET."""

    def setUp(self):
        super().setUp()
        self.login_as(self.no_role)

    def test_every_write_is_refused_and_nothing_is_saved(self):
        sales = Sale.objects.count()
        customers = Customer.objects.count()
        cars = Car.objects.count()
        sale_data = {
            "car": str(self.car_ana.pk),
            "customer": str(self.ana_customer.pk),
            "agent": str(self.ana.pk),
            "sale_price": "1250000.00",
            "sold_at": "2026-01-15T10:30",
        }
        car_data = {
            "vin": "JM3KFBCM0L0000901",
            "make": "Mazda",
            "model": "CX-5",
            "year": "2025",
            "price": "1",
            "status": "available",
            "agents": [str(self.ana.pk)],
            "photos-TOTAL_FORMS": "0",
            "photos-INITIAL_FORMS": "0",
            "photos-MIN_NUM_FORMS": "0",
            "photos-MAX_NUM_FORMS": "1000",
        }
        customer_data = {"name": "Nina Cruz", "phone": "0917 000 0099", "agent": str(self.ana.pk)}
        writes = [
            (reverse("dealership:sale_create"), sale_data),
            (reverse("dealership:customer_create"), customer_data),
            (
                reverse("dealership:customer_edit", args=[self.ana_customer.pk]),
                {**customer_data, "name": "Changed Name"},
            ),
            (reverse("dealership:car_create"), car_data),
            (
                reverse("dealership:car_edit", args=[self.car_ana.pk]),
                {**car_data, "vin": self.car_ana.vin},
            ),
            (
                reverse("dealership:sale_cancel", args=[self.ana_sale.pk]),
                {"reason": "Changed mind"},
            ),
            (
                reverse("dealership:car_reserve", args=[self.car_ana.pk]),
                {"customer": str(self.ana_customer.pk), "agent": str(self.ana.pk)},
            ),
            (
                reverse("dealership:reservation_extend", args=[self.ana_reservation.pk]),
                {"end_date": "2027-06-01"},
            ),
            (reverse("dealership:reservation_release", args=[self.ana_reservation.pk]), {}),
            (
                reverse("password_change"),
                {
                    "old_password": PASSWORD,
                    "new_password1": "another-pass-777",
                    "new_password2": "another-pass-777",
                },
            ),
        ]
        for url, data in writes:
            with self.subTest(url=url):
                self.assertEqual(self.client.post(url, data).status_code, 403)
        self.assertEqual(Sale.objects.count(), sales)
        self.assertEqual(Customer.objects.count(), customers)
        self.assertEqual(Car.objects.count(), cars)
        self.ana_customer.refresh_from_db()
        self.assertEqual(self.ana_customer.name, "Carlo Ramos")
        self.ana_sale.refresh_from_db()
        self.assertFalse(self.ana_sale.is_cancelled)
        self.ana_reservation.refresh_from_db()
        self.assertIsNone(self.ana_reservation.ended_at)
        self.assertEqual(Reservation.objects.count(), 1)
        self.no_role.refresh_from_db()
        self.assertTrue(self.no_role.check_password(PASSWORD))


class NoRoleFormChoicesTests(StaffFixtureMixin, TestCase):
    """Second layer behind the middleware: a login with no role is offered no choices."""

    def test_sale_form_offers_no_car_customer_or_agent(self):
        form = SaleForm(user=self.no_role)
        for name in ("car", "customer", "agent"):
            with self.subTest(field=name):
                self.assertEqual(list(form.fields[name].queryset), [])

    def test_customer_form_offers_no_agent(self):
        form = CustomerForm(user=self.no_role)
        self.assertEqual(list(form.fields["agent"].queryset), [])


class AgentLoginFieldAdminTests(StaffFixtureMixin, TestCase):
    """Only a superuser may change which login an agent uses. Other admin staff see it read-only."""

    def setUp(self):
        super().setUp()
        self.office = make_login("office", manager=True)
        self.office.is_staff = True
        self.office.save(update_fields=["is_staff"])
        self.office.user_permissions.add(Permission.objects.get(codename="change_agent"))
        self.url = reverse("admin:dealership_agent_change", args=[self.ana.pk])

    def agent_data(self, login):
        return {
            "manager": str(self.maria.pk),
            "name": "Ana Reyes",
            "email": "",
            "phone": "",
            "date_joined_0": "2026-01-01",
            "date_joined_1": "10:00:00",
            "is_active": "on",
            "user": str(login.pk),
        }

    def test_staff_manager_sees_the_login_field_read_only_and_cannot_change_it(self):
        self.client.force_login(self.office)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("user", response.context["adminform"].form.fields)
        other = make_login("spare")
        self.client.post(self.url, self.agent_data(other))
        self.ana.refresh_from_db()
        self.assertEqual(self.ana.user.username, "ana")

    def test_superuser_can_change_the_login_field(self):
        admin_user = get_user_model().objects.create_superuser("root", "root@example.com", PASSWORD)
        other = make_login("spare")
        self.client.force_login(admin_user)
        response = self.client.get(self.url)
        self.assertIn("user", response.context["adminform"].form.fields)
        response = self.client.post(self.url, self.agent_data(other))
        self.assertEqual(response.status_code, 302)
        self.ana.refresh_from_db()
        self.assertEqual(self.ana.user, other)
