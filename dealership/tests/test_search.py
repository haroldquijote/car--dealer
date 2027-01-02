import re
from datetime import UTC, datetime
from decimal import Decimal
from urllib.parse import quote_plus

from django.test import SimpleTestCase
from django.urls import reverse

from dealership.models import Agent, Car, Customer, Sale
from dealership.search import PAGE_SIZE, clean_query, readings
from dealership.services import cancel_sale, create_sale

from .helpers import make_login
from .test_views import DealershipViewTestCase

CAR_LIST = "dealership:car_list"
CUSTOMER_LIST = "dealership:customer_list"
SALE_LIST = "dealership:sale_list"


def bulk_cars(start, count, **fields):
    return Car.objects.bulk_create(
        Car(
            vin=f"JTDB{number:013d}",
            make=fields.get("make", "Toyota"),
            model=fields.get("model", "Vios"),
            year=2023,
            price=Decimal("850000.00"),
            color="Red",
        )
        for number in range(start, start + count)
    )


def same_time_for_all_cars(timestamp):
    # Equal timestamps are the case that repeats or hides rows unless the id breaks the tie.
    Car.objects.update(created_at=timestamp)


class QueryReadingTests(SimpleTestCase):
    def test_a_country_code_is_also_read_as_the_trunk_zero(self):
        for typed, expected in (
            ("+63 917 123 4567", "0917 123 4567"),
            ("+639171234567", "09171234567"),
            ("+63 917-123-4567", "0917-123-4567"),
            ("+ 63 917 123 4567", "0917 123 4567"),
            ("(+63) 917 123 4567", "0917 123 4567"),
            ("+63 (0) 917 123 4567", "0917 123 4567"),
            ("+63 (0) 917", "0917"),
            ("+63 2 8123 4567", "02 8123 4567"),
            ("0063 917 123 4567", "0917 123 4567"),
            ("63 917 123 4567", "0917 123 4567"),
            ("639171234567", "09171234567"),
            ("Team 2 +63 919 222 3333", "Team 2 0919 222 3333"),
            ("\uff0b\uff16\uff13 \uff19\uff11\uff17", "0917"),
        ):
            with self.subTest(typed=typed):
                self.assertEqual(readings(typed), [typed.split(), expected.split()])

    def test_anything_else_is_read_only_as_typed(self):
        for typed in ("634", "63 917", "0063", "00634", "0063 917", "+63", "+63 Carlo", "Room 63"):
            with self.subTest(typed=typed):
                self.assertEqual(readings(typed), [typed.split()])

    def test_an_empty_search_has_no_reading(self):
        self.assertEqual(readings("  "), [])

    def test_a_nul_byte_is_removed_from_a_query(self):
        self.assertEqual(clean_query("Toyota\x00 Vios "), "Toyota Vios")
        self.assertEqual(clean_query("\x00"), "")


class CarSearchTests(DealershipViewTestCase):
    def setUp(self):
        super().setUp()
        self.vios = Car.objects.create(
            vin="JTDB0000000000311",
            make="Toyota",
            model="Vios",
            year=2023,
            price=Decimal("850000.00"),
            color="Red",
        )
        self.civic = Car.objects.create(
            vin="1HGCM82633A004352",
            make="Honda",
            model="Civic",
            year=2022,
            price=Decimal("900000.00"),
            color="White",
        )
        self.vios.agents.add(self.agent)

    def found(self, query, **extra):
        response = self.client.get(reverse(CAR_LIST), {"q": query, **extra})
        self.assertEqual(response.status_code, 200)
        return response, [car.pk for car in response.context["cars"]]

    def test_toyota_vios_finds_the_car_made_by_toyota_with_that_model(self):
        _, found = self.found("Toyota Vios")
        self.assertEqual(found, [self.vios.pk])

    def test_words_match_in_any_case_and_in_any_order(self):
        for query in ("toyota VIOS", "VIOS toyota", "vIoS TOYOTA"):
            with self.subTest(query=query):
                _, found = self.found(query)
                self.assertEqual(found, [self.vios.pk])

    def test_vin_color_and_year_are_searched(self):
        for query in ("JTDB0000000000311", "red", "2023", "Red 2023"):
            with self.subTest(query=query):
                _, found = self.found(query)
                self.assertEqual(found, [self.vios.pk])

    def test_a_word_that_matches_nothing_finds_nothing(self):
        _, found = self.found("Red 2022")
        self.assertEqual(found, [])
        _, found = self.found("Toyota Civic")
        self.assertEqual(found, [])

    def test_a_search_that_finds_nothing_says_so(self):
        response, _ = self.found("Toyota Civic")
        self.assertContains(response, "No cars match “Toyota Civic”.")

    def test_the_search_keeps_the_status_filter(self):
        _, found = self.found("Toyota", status="sold")
        self.assertEqual(found, [])
        _, found = self.found("Toyota", status="available")
        self.assertEqual(sorted(found), sorted([self.car.pk, self.vios.pk]))


class CarPagingTests(DealershipViewTestCase):
    def setUp(self):
        super().setUp()
        bulk_cars(700, 44)
        same_time_for_all_cars(datetime(2026, 6, 1, 9, 0, tzinfo=UTC))

    def pages_of(self, query, **extra):
        first = self.client.get(reverse(CAR_LIST), {"q": query, **extra})
        total = first.context["page"].paginator.num_pages
        seen = []
        for number in range(1, total + 1):
            response = self.client.get(reverse(CAR_LIST), {"q": query, "page": number, **extra})
            seen.append([car.pk for car in response.context["cars"]])
        return seen

    def test_there_are_twenty_per_page(self):
        pages = self.pages_of("Toyota")
        self.assertEqual([len(page) for page in pages], [PAGE_SIZE, PAGE_SIZE, 5])

    def test_every_car_is_on_exactly_one_page(self):
        pages = self.pages_of("Toyota")
        seen = [pk for page in pages for pk in page]
        self.assertEqual(len(seen), len(set(seen)))
        self.assertEqual(sorted(seen), sorted(Car.objects.values_list("pk", flat=True)))

    def test_page_links_keep_the_search_and_the_filter(self):
        response = self.client.get(
            reverse(CAR_LIST), {"q": "Toyota", "status": "available", "page": 2}
        )
        self.assertContains(response, 'href="?q=Toyota&amp;status=available&amp;page=3"')
        self.assertContains(response, 'href="?q=Toyota&amp;status=available&amp;page=1"')

    def test_search_text_is_url_encoded_in_the_links(self):
        Car.objects.filter(model="Vios").update(model="Vios & Co")
        query = "Vios & Co"
        response = self.client.get(reverse(CAR_LIST), {"q": query})
        self.assertContains(response, f'href="?q={quote_plus(query)}&amp;page=2"')

    def test_wrong_page_numbers_show_the_nearest_valid_page(self):
        for raw, expected in (
            ("0", 1),
            ("-3", 1),
            ("abc", 1),
            ("", 1),
            ("99", 3),
            ("9" * 400, 3),
        ):
            with self.subTest(page=raw):
                response = self.client.get(reverse(CAR_LIST), {"page": raw})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["page"].number, expected)

    def test_the_search_form_does_not_carry_the_page(self):
        response = self.client.get(reverse(CAR_LIST), {"q": "Toyota", "page": 2})
        self.assertNotContains(response, 'name="page"')

    def test_page_links_are_labelled_and_the_current_page_is_marked(self):
        response = self.client.get(reverse(CAR_LIST), {"page": 2})
        self.assertContains(response, 'aria-label="Previous page"')
        self.assertContains(response, 'aria-label="Next page"')
        self.assertContains(response, 'aria-label="Page 1"')
        self.assertContains(response, 'aria-current="page"')

    def test_long_page_ranges_are_shortened(self):
        bulk_cars(1000, 400)
        response = self.client.get(reverse(CAR_LIST), {"page": 12})
        self.assertLessEqual(len(response.context["page_range"]), 7)
        self.assertContains(response, "…")

    def test_nothing_found_on_a_later_page_shows_the_first_page(self):
        response = self.client.get(reverse(CAR_LIST), {"q": "Honda", "page": 5})
        self.assertEqual(response.context["page"].number, 1)
        self.assertContains(response, "No cars match “Honda”.")


class CustomerSearchTests(DealershipViewTestCase):
    def setUp(self):
        super().setUp()
        self.customer.phone = "+63 917 123 4567"
        self.customer.email = "carlo@example.com"
        self.customer.save()
        self.ana = Customer.objects.create(
            name="Ana Lim", agent=self.other_agent, phone="0918 555 0101"
        )
        self.garage = Customer.objects.create(name="Team 2 Garage", agent=self.agent)

    def found(self, query):
        response = self.client.get(reverse(CUSTOMER_LIST), {"q": query})
        self.assertEqual(response.status_code, 200)
        return response, sorted(customer.name for customer in response.context["customers"])

    def test_name_email_and_agent_are_searched(self):
        self.assertEqual(self.found("Carlo")[1], ["Carlo Ramos"])
        self.assertEqual(self.found("carlo@EXAMPLE")[1], ["Carlo Ramos"])
        self.assertEqual(self.found("Reyes")[1], ["Ana Lim"])

    def test_words_can_come_from_different_fields(self):
        self.assertEqual(self.found("Carlo Juan")[1], ["Carlo Ramos"])
        self.assertEqual(self.found("Carlo Reyes")[1], [])

    def test_a_phone_number_is_found_however_it_is_typed(self):
        for query in (
            "09171234567",
            "0917 123 4567",
            "0917-123-4567",
            "+63 917 123 4567",
            "+63 917-123-4567",
            "63 917 123 4567",
            "(0917) 123 4567",
            "+63 (0) 917 123 4567",
            "0917123",
        ):
            with self.subTest(query=query):
                self.assertEqual(self.found(query)[1], ["Carlo Ramos"])
        self.assertEqual(self.found("0918 555 0101")[1], ["Ana Lim"])

    def test_a_query_without_digits_does_not_match_every_phone(self):
        self.assertEqual(self.found("Nobody")[1], [])
        self.assertEqual(self.found("Ramos")[1], ["Carlo Ramos"])

    def test_names_with_digits_are_found(self):
        self.assertEqual(self.found("Team 2")[1], ["Team 2 Garage"])

    def test_sale_counts_are_the_same_while_searching(self):
        create_sale(
            car=self.car, customer=self.customer, agent=self.agent, sale_price=Decimal("1300000")
        )
        response, _ = self.found("Carlo")
        self.assertEqual(
            [(customer.name, customer.sale_count) for customer in response.context["customers"]],
            [("Carlo Ramos", 1)],
        )

    def test_a_search_that_finds_nothing_says_so(self):
        response, _ = self.found("Nobody")
        self.assertContains(response, "No customers match “Nobody”.")

    def test_customers_with_the_same_name_each_appear_once_across_pages(self):
        Customer.objects.bulk_create(
            Customer(name="Same Name", agent=self.agent) for _ in range(45)
        )
        seen = []
        for number in (1, 2, 3):
            response = self.client.get(reverse(CUSTOMER_LIST), {"q": "Same Name", "page": number})
            seen.extend(customer.pk for customer in response.context["customers"])
        self.assertEqual(len(seen), 45)
        self.assertEqual(len(set(seen)), 45)


class SaleSearchTests(DealershipViewTestCase):
    def setUp(self):
        super().setUp()
        self.ana = Customer.objects.create(name="Ana Lim", agent=self.other_agent)
        self.sale = create_sale(
            car=self.car, customer=self.customer, agent=self.agent, sale_price=Decimal("1300000")
        )
        self.civic = Car.objects.create(
            vin="1HGCM82633A004352",
            make="Honda",
            model="Civic",
            year=2022,
            price=Decimal("900000.00"),
        )
        self.civic.agents.add(self.other_agent)
        self.civic_sale = create_sale(
            car=self.civic, customer=self.ana, agent=self.other_agent, sale_price=Decimal("880000")
        )

    def found(self, query):
        response = self.client.get(reverse(SALE_LIST), {"q": query})
        self.assertEqual(response.status_code, 200)
        return response, [sale.pk for sale in response.context["sales"]]

    def test_car_make_model_year_and_vin_are_searched(self):
        self.assertEqual(self.found("Corolla")[1], [self.sale.pk])
        self.assertEqual(self.found("Civic 2022")[1], [self.civic_sale.pk])
        self.assertEqual(self.found("1HGCM82633A004352")[1], [self.civic_sale.pk])
        self.assertEqual(self.found("2024")[1], [self.sale.pk])

    def test_customer_and_agent_names_are_searched_and_words_combine(self):
        self.assertEqual(self.found("Ana")[1], [self.civic_sale.pk])
        self.assertEqual(self.found("Juan")[1], [self.sale.pk])
        self.assertEqual(self.found("Carlo Corolla")[1], [self.sale.pk])
        self.assertEqual(self.found("Carlo Civic")[1], [])

    def test_cancelled_sales_are_still_listed(self):
        cancel_sale(sale=self.sale, user=self.user, reason="Buyer backed out")
        response, found = self.found("Carlo")
        self.assertEqual(found, [self.sale.pk])
        self.assertContains(response, "Cancelled")

    def test_a_search_that_finds_nothing_says_so(self):
        response, _ = self.found("Nobody")
        self.assertContains(response, "No sales match “Nobody”.")

    def test_every_sale_is_on_exactly_one_page(self):
        cars = bulk_cars(800, 41)
        for car in cars:
            car.agents.add(self.agent)
        for car in cars:
            create_sale(car=car, customer=self.customer, agent=self.agent, sale_price=Decimal("1"))
        Sale.objects.update(sold_at=datetime(2026, 6, 1, 9, 0, tzinfo=UTC))
        seen = []
        for number in (1, 2, 3):
            response = self.client.get(reverse(SALE_LIST), {"q": "Vios", "page": number})
            seen.extend(sale.pk for sale in response.context["sales"])
        self.assertEqual(len(seen), 41)
        self.assertEqual(len(set(seen)), 41)


class AgentSearchTests(DealershipViewTestCase):
    """An agent searches only its own customers and sales. Another agent's record never shows."""

    def setUp(self):
        super().setUp()
        self.agent_user = make_login("juan-login")
        self.agent.user = self.agent_user
        self.agent.save(update_fields=["user"])
        self.client.force_login(self.agent_user)
        create_sale(car=self.car, customer=self.customer, agent=self.agent, sale_price=Decimal("1"))
        self.ana = Customer.objects.create(name="Ana Lim", agent=self.other_agent)
        self.civic = Car.objects.create(
            vin="1HGCM82633A004352",
            make="Honda",
            model="Civic",
            year=2022,
            price=Decimal("900000.00"),
        )
        self.civic.agents.add(self.other_agent)
        self.civic_sale = create_sale(
            car=self.civic, customer=self.ana, agent=self.other_agent, sale_price=Decimal("880000")
        )

    def test_another_agents_customer_is_not_found(self):
        response = self.client.get(reverse(CUSTOMER_LIST), {"q": "Ana Lim"})
        self.assertEqual(list(response.context["customers"]), [])
        self.assertNotContains(response, reverse("dealership:customer_detail", args=[self.ana.pk]))

    def test_another_agents_customer_is_not_found_by_phone(self):
        Customer.objects.filter(pk=self.ana.pk).update(phone="0918 555 0101")
        for query in ("0918 555 0101", "+63 918 555 0101", "0101"):
            with self.subTest(query=query):
                response = self.client.get(reverse(CUSTOMER_LIST), {"q": query})
                self.assertEqual(list(response.context["customers"]), [])

    def test_nothing_found_reads_the_same_as_for_a_record_that_does_not_exist(self):
        # The query is echoed in the box and the message, and the CSRF token changes per page.
        def page_for(query):
            html = self.client.get(reverse(CUSTOMER_LIST), {"q": query}).content.decode()
            html = re.sub(r'csrfmiddlewaretoken" value="[^"]+"', "TOKEN", html)
            return html.replace(query, "QUERY")

        self.assertEqual(page_for("Ana Lim"), page_for("Zed Zorro"))

    def test_another_agents_sale_is_not_found_by_car_customer_or_agent(self):
        for query in ("Civic", "Ana Lim", "Reyes"):
            with self.subTest(query=query):
                response = self.client.get(reverse(SALE_LIST), {"q": query})
                self.assertEqual(list(response.context["sales"]), [])

    def test_agent_finds_its_own_customer_and_sale(self):
        response = self.client.get(reverse(CUSTOMER_LIST), {"q": "Carlo"})
        self.assertEqual([c.name for c in response.context["customers"]], ["Carlo Ramos"])
        response = self.client.get(reverse(SALE_LIST), {"q": "Corolla Carlo"})
        self.assertEqual(len(response.context["sales"]), 1)


class ListPagesKeepNoPageInTheFormTests(DealershipViewTestCase):
    def test_no_list_has_the_page_in_its_search_form(self):
        for name in (CAR_LIST, CUSTOMER_LIST, SALE_LIST):
            with self.subTest(name=name):
                response = self.client.get(reverse(name), {"q": "x", "page": 2})
                self.assertNotContains(response, 'name="page"')
                self.assertContains(response, 'name="q"')


class PhoneSearchTests(DealershipViewTestCase):
    """Tina 0917-163-4567, Walter 0918 045 1111, Olga 0920 000 7777, Carlo 0917 123 4567."""

    def setUp(self):
        super().setUp()
        self.customer.phone = "0917 123 4567"
        self.customer.save()
        Customer.objects.create(name="Tina Cruz", agent=self.agent, phone="0917-163-4567")
        Customer.objects.create(name="Walter Uy", agent=self.agent, phone="0918 045 1111")
        Customer.objects.create(name="Olga Ruiz", agent=self.agent, phone="0920 000 7777")
        Customer.objects.create(name="Room 2 Office", agent=self.agent, phone="")

    def names(self, query):
        response = self.client.get(reverse(CUSTOMER_LIST), {"q": query})
        return sorted(customer.name for customer in response.context["customers"])

    def test_digits_are_matched_as_typed(self):
        self.assertEqual(self.names("634"), ["Tina Cruz"])
        self.assertEqual(self.names("6345"), ["Tina Cruz"])
        self.assertEqual(self.names("6300"), [])

    def test_a_real_country_code_finds_the_number_with_its_trunk_zero(self):
        self.assertEqual(self.names("+63 917 123 4567"), ["Carlo Ramos"])
        self.assertEqual(self.names("+63 (0) 917 123 4567"), ["Carlo Ramos"])
        self.assertEqual(self.names("+63 (0) 917"), ["Carlo Ramos", "Tina Cruz"])

    def test_plus_63_alone_finds_nothing(self):
        self.assertEqual(self.names("+63"), [])

    def test_a_name_and_a_spaced_number_find_the_customer_in_any_order(self):
        for query in (
            "Carlo +63 917 123 4567",
            "+63 917 123 4567 Carlo",
            "Carlo 0917 123 4567",
            "Carlo +63 (0) 917 123 4567",
        ):
            with self.subTest(query=query):
                self.assertEqual(self.names(query), ["Carlo Ramos"])

    def test_a_right_number_with_a_wrong_name_finds_nothing(self):
        self.assertEqual(self.names("Tina +63 917 123 4567"), [])
        self.assertEqual(self.names("Walter 0917 123 4567"), [])

    def test_names_with_digits_are_still_found(self):
        self.assertEqual(self.names("Room 2"), ["Room 2 Office"])


class MixedNumberSearchTests(DealershipViewTestCase):
    """Numbers from a name, an email, an agent and a phone in one search, each matched by itself."""

    def setUp(self):
        super().setUp()
        self.customer.phone = "0917 123 4567"
        self.customer.email = "carlo.ramos.7@example.com"
        self.customer.save()
        agent_2 = Agent.objects.create(manager=self.manager, name="Agent 2")
        for name, agent, phone, email in (
            ("Team 2 Garage", self.agent, "0919 222 3333", ""),
            ("Team 63 Garage", self.agent, "0921 888 9999", ""),
            ("Ben Yu", agent_2, "0918 765 4321", ""),
            ("Tina Cruz", self.agent, "0917-163-4567", ""),
            ("Sam Go", self.agent, "0917 100 6345", ""),
            ("Lia Tan", self.agent, "+63 922 000 4444", ""),
            ("Mia Sy", self.agent, "", "639175550000@example.com"),
        ):
            Customer.objects.create(name=name, agent=agent, phone=phone, email=email)

    def assert_finds(self, names, *queries):
        for query in queries:
            with self.subTest(query=query):
                response = self.client.get(reverse(CUSTOMER_LIST), {"q": query})
                found = sorted(customer.name for customer in response.context["customers"])
                self.assertEqual(found, names)

    def test_a_number_in_a_name_and_a_phone(self):
        self.assert_finds(
            ["Team 2 Garage"],
            "Team 2 0919 222 3333",
            "0919 222 3333 Team 2",
            "Team 2 +63 919 222 3333",
            "+63 919 222 3333 Team 2",
            "2 +63 (0) 919 222 3333 Team",
            "Team 2 63 919 222 3333",
            "Team 2 0063 919 222 3333",
        )
        self.assert_finds(
            ["Team 63 Garage"],
            "Team 63",
            "Team 63 0921 888 9999",
            "Team 63 +63 921 888 9999",
        )

    def test_a_number_in_an_agent_name_and_a_phone(self):
        self.assert_finds(
            ["Ben Yu"],
            "Ben 2 4321",
            "Ben 2 0918 765 4321",
            "Ben 2 +63 918 765 4321",
            "+63 918 765 4321 Ben 2",
        )

    def test_a_number_in_an_email_and_a_phone(self):
        self.assert_finds(["Carlo Ramos"], "Carlo 7 4567", "ramos.7 +63 917 123 4567")
        self.assert_finds(["Mia Sy"], "639175550000", "Mia 639175550000")
        Customer.objects.filter(name="Mia Sy").update(phone="0922 111 2222")
        self.assert_finds(["Mia Sy"], "639175550000 +63 922 111 2222")

    def test_parts_of_a_phone_in_any_order(self):
        self.assert_finds(["Carlo Ramos", "Tina Cruz"], "0917 4567", "4567 0917", "+63 917 4567")
        self.assert_finds(["Carlo Ramos"], "0917 Carlo 4567", "+63 917 Carlo 4567")

    def test_loose_punctuation_in_a_phone_is_ignored(self):
        self.assert_finds(["Carlo Ramos"], "0917 - 123 - 4567", "( 0917 ) 123 4567")

    def test_every_number_must_match_something(self):
        self.assert_finds(
            [],
            "Team 5 +63 919 222 3333",
            "Ben 2 +63 919 222 3333",
            "Tina +63 917 123 4567",
            "0917 9999",
        )

    def test_a_fragment_that_starts_like_a_country_code_is_matched_as_typed(self):
        self.assert_finds(["Sam Go"], "0063", "00634")


class SaleCarMakeTests(DealershipViewTestCase):
    def test_the_car_make_is_searched(self):
        car = Car.objects.create(
            vin="JM3KFBCM0L0000302",
            make="Mazda",
            model="CX-5",
            year=2022,
            price=Decimal("1500000.00"),
        )
        car.agents.add(self.agent)
        sale = create_sale(
            car=car, customer=self.customer, agent=self.agent, sale_price=Decimal("1")
        )
        response = self.client.get(reverse(SALE_LIST), {"q": "Mazda"})
        self.assertEqual([found.pk for found in response.context["sales"]], [sale.pk])


class ListOrderTests(DealershipViewTestCase):
    """Equal times and names keep one fixed order, by id, so paging cannot repeat or drop rows."""

    def test_cars_with_the_same_time_are_listed_newest_id_first(self):
        bulk_cars(900, 5)
        same_time_for_all_cars(datetime(2026, 6, 1, 9, 0, tzinfo=UTC))
        response = self.client.get(reverse(CAR_LIST))
        expected = sorted(Car.objects.values_list("pk", flat=True), reverse=True)
        self.assertEqual([car.pk for car in response.context["cars"]], expected)

    def test_customers_with_the_same_name_are_listed_oldest_id_first(self):
        # Thirty rows, so the unsorted order of the database is not likely to be id order by chance.
        Customer.objects.bulk_create(
            Customer(name="Same Name", agent=self.agent) for _ in range(30)
        )
        expected = sorted(Customer.objects.filter(name="Same Name").values_list("pk", flat=True))
        first = self.client.get(reverse(CUSTOMER_LIST), {"q": "Same Name"})
        second = self.client.get(reverse(CUSTOMER_LIST), {"q": "Same Name", "page": 2})
        listed = [customer.pk for customer in first.context["customers"]]
        listed += [customer.pk for customer in second.context["customers"]]
        self.assertEqual(listed, expected)

    def test_sales_with_the_same_time_are_listed_newest_id_first(self):
        for number in range(5):
            car = Car.objects.create(
                vin=f"JTDB{800 + number:013d}",
                make="Toyota",
                model="Vios",
                year=2023,
                price=Decimal("850000.00"),
            )
            car.agents.add(self.agent)
            create_sale(car=car, customer=self.customer, agent=self.agent, sale_price=Decimal("1"))
        Sale.objects.update(sold_at=datetime(2026, 6, 1, 9, 0, tzinfo=UTC))
        response = self.client.get(reverse(SALE_LIST))
        expected = sorted(Sale.objects.values_list("pk", flat=True), reverse=True)
        self.assertEqual([sale.pk for sale in response.context["sales"]], expected)


class ListOrderingRuleTests(DealershipViewTestCase):
    """The ordering each list asks the database for. The id comes last, so ties have one order."""

    def order_of(self, name, **params):
        response = self.client.get(reverse(name), params)
        return response.context["page"].paginator.object_list.query.order_by

    def test_each_list_orders_ties_by_id(self):
        self.assertEqual(self.order_of(CAR_LIST), ("-created_at", "-id"))
        self.assertEqual(self.order_of(CUSTOMER_LIST), ("name", "id"))
        self.assertEqual(self.order_of(SALE_LIST), ("-sold_at", "-id"))


class AgentPageCountTests(DealershipViewTestCase):
    """An agent's page count covers only its own customers and sales, not other agents' records."""

    def setUp(self):
        super().setUp()
        self.agent_user = make_login("juan-login")
        self.agent.user = self.agent_user
        self.agent.save(update_fields=["user"])
        self.client.force_login(self.agent_user)
        create_sale(car=self.car, customer=self.customer, agent=self.agent, sale_price=Decimal("1"))
        Customer.objects.bulk_create(Customer(name=f"Own {n}", agent=self.agent) for n in range(2))
        others = Customer.objects.bulk_create(
            Customer(name=f"Other {n}", agent=self.other_agent) for n in range(25)
        )
        cars = bulk_cars(1200, 25)
        for car, customer in zip(cars, others, strict=True):
            car.agents.add(self.other_agent)
            create_sale(car=car, customer=customer, agent=self.other_agent, sale_price=Decimal("1"))

    def test_customer_page_count_covers_only_own_customers(self):
        response = self.client.get(reverse(CUSTOMER_LIST))
        self.assertEqual(response.context["page"].paginator.count, 3)
        self.assertEqual(response.context["page"].paginator.num_pages, 1)

    def test_sales_page_count_covers_only_own_sales(self):
        response = self.client.get(reverse(SALE_LIST))
        self.assertEqual(response.context["page"].paginator.count, 1)
        self.assertEqual(response.context["page"].paginator.num_pages, 1)


class NulByteSearchTests(DealershipViewTestCase):
    def test_a_nul_byte_in_the_search_loads_every_list(self):
        for name in (CAR_LIST, CUSTOMER_LIST, SALE_LIST):
            with self.subTest(name=name):
                response = self.client.get(reverse(name), {"q": "Toyota\x00 Carlo"})
                self.assertEqual(response.status_code, 200)
                only_nul = self.client.get(reverse(name), {"q": "\x00"})
                self.assertEqual(only_nul.status_code, 200)
