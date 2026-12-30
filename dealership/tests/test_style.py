from datetime import UTC, datetime
from decimal import Decimal

from django.test import SimpleTestCase
from django.urls import reverse

from dealership.formatting import peso, when
from dealership.services import create_sale

from .helpers import formset_management
from .test_views import DealershipViewTestCase


class PesoTests(SimpleTestCase):
    def test_format(self):
        self.assertEqual(peso(Decimal("1350000.00")), "₱1,350,000.00")
        self.assertEqual(peso(0), "₱0.00")
        self.assertEqual(peso(Decimal("0.50")), "₱0.50")
        self.assertEqual(peso(Decimal("-1200.5")), "-₱1,200.50")


class WhenTests(SimpleTestCase):
    def test_format(self):
        self.assertEqual(when(datetime(2026, 12, 28, 14, 10)), "Dec 28, 2026, 2:10 PM")
        self.assertEqual(when(datetime(2026, 5, 3, 0, 5)), "May 3, 2026, 12:05 AM")
        self.assertEqual(when(datetime(2026, 5, 3, 12, 0)), "May 3, 2026, 12:00 PM")


class DatePagesTests(DealershipViewTestCase):
    def test_every_page_shows_the_sale_date_in_manila_time(self):
        sale = create_sale(
            car=self.car,
            customer=self.customer,
            agent=self.agent,
            sale_price=Decimal("1300000"),
            sold_at=datetime(2026, 1, 5, 17, 30, tzinfo=UTC),
        )
        pages = [
            reverse("dealership:home"),
            reverse("dealership:car_detail", args=[self.car.pk]),
            reverse("dealership:sale_list"),
            reverse("dealership:sale_detail", args=[sale.pk]),
            reverse("dealership:customer_detail", args=[self.customer.pk]),
        ]
        for url in pages:
            with self.subTest(url=url):
                self.assertContains(self.client.get(url), "Jan 6, 2026, 1:30 AM")


class PricePagesTests(DealershipViewTestCase):
    def test_every_page_with_a_price_shows_pesos(self):
        pages = [
            reverse("dealership:home"),
            reverse("dealership:car_list"),
            reverse("dealership:car_detail", args=[self.car.pk]),
        ]
        for url in pages:
            with self.subTest(url=url):
                self.assertContains(self.client.get(url), "₱1,350,000.00")

        sale = create_sale(
            car=self.car, customer=self.customer, agent=self.agent, sale_price=Decimal("1300000")
        )
        self.user.is_superuser = True
        self.user.save()
        pages = [
            reverse("dealership:home"),
            reverse("dealership:car_detail", args=[self.car.pk]),
            reverse("dealership:sale_list"),
            reverse("dealership:sale_detail", args=[sale.pk]),
            reverse("dealership:sale_cancel", args=[sale.pk]),
            reverse("dealership:customer_detail", args=[self.customer.pk]),
        ]
        for url in pages:
            with self.subTest(url=url):
                self.assertContains(self.client.get(url), "₱1,300,000.00")


class MenuTests(DealershipViewTestCase):
    def test_current_section_is_marked_on_its_pages(self):
        pages = {
            "Dashboard": [reverse("dealership:home")],
            "Cars": [
                reverse("dealership:car_list"),
                reverse("dealership:car_create"),
                reverse("dealership:car_detail", args=[self.car.pk]),
                reverse("dealership:car_edit", args=[self.car.pk]),
            ],
            "Sales": [reverse("dealership:sale_list"), reverse("dealership:sale_create")],
            "Customers": [
                reverse("dealership:customer_list"),
                reverse("dealership:customer_detail", args=[self.customer.pk]),
            ],
            "Reports": [reverse("analytics:reports")],
        }
        for label, urls in pages.items():
            for url in urls:
                with self.subTest(url=url):
                    html = self.client.get(url).content.decode()
                    self.assertEqual(html.count('aria-current="true"'), 1)
                    marked = html.split('aria-current="true"')[1].split("</a>")[0]
                    self.assertTrue(marked.endswith(f">{label}"), marked)

    def test_logged_out_page_has_no_menu(self):
        self.client.logout()
        response = self.client.get(reverse("login"))
        self.assertNotContains(response, "navbar-toggler")
        # The form is on this page already, so the menu has no link to it.
        self.assertNotContains(response, f'href="{reverse("login")}"')

    def test_login_returns_to_the_page_first_asked_for(self):
        self.client.logout()
        self.user.set_password("pass12345")
        self.user.save()
        login_url = self.client.get(reverse("dealership:sale_list"))["Location"]
        # Without an action, the form posts to its own address, which holds the page asked for.
        self.assertNotContains(self.client.get(login_url), "action=")
        response = self.client.post(
            login_url, {"username": self.user.get_username(), "password": "pass12345"}
        )
        self.assertRedirects(response, reverse("dealership:sale_list"))


class FormFieldTests(DealershipViewTestCase):
    def test_error_is_linked_to_its_input_and_typed_values_stay(self):
        response = self.client.post(
            reverse("dealership:sale_create"),
            {
                "car": self.car.pk,
                "customer": self.customer.pk,
                "agent": self.agent.pk,
                "sale_price": "0",
                "sold_at": "2026-01-05T10:30",
            },
        )
        self.assertContains(
            response,
            '<ul class="errorlist" id="id_sale_price_error">'
            "<li>Sale price must be greater than zero.</li></ul>",
            html=True,
        )
        self.assertContains(response, 'aria-describedby="id_sale_price_error"')
        self.assertContains(response, 'value="2026-01-05T10:30"')
        self.assertContains(
            response, f'<option value="{self.customer.pk}" selected>Carlo Ramos</option>', html=True
        )

    def test_help_text_is_linked_to_its_input(self):
        create_sale(
            car=self.car, customer=self.customer, agent=self.agent, sale_price=Decimal("1300000")
        )
        response = self.client.get(reverse("dealership:car_edit", args=[self.car.pk]))
        self.assertContains(response, 'aria-describedby="id_status_helptext"')
        self.assertContains(response, 'id="id_status_helptext"')

    def test_hidden_initial_date_is_kept(self):
        response = self.client.get(reverse("dealership:sale_create"))
        self.assertContains(response, 'name="initial-sold_at"')

    def test_wrong_login_shows_the_general_error(self):
        self.client.logout()
        response = self.client.post(reverse("login"), {"username": "staff", "password": "no"})
        self.assertContains(response, "Please enter a correct username and password")

    def test_every_car_and_photo_field_is_drawn(self):
        response = self.client.post(
            reverse("dealership:car_create"),
            {**self.car_fields(agents=["999999"]), **formset_management("photos", total=1)},
        )
        for bound in response.context["form"]:
            if bound.name != "agents":
                self.assertContains(response, f'id="{bound.id_for_label}"')
        for bound in response.context["formset"].forms[0]:
            self.assertContains(response, f'id="{bound.auto_id}"')
        self.assertContains(response, 'id="id_agents_0"')
        self.assertContains(response, 'id="id_agents_error"')
