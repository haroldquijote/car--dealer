"""Browser checks against a running app. Run them with `python scripts/e2e.py`."""

import io
import json
import os
import random
import re
import unittest
import uuid
from contextlib import contextmanager

from PIL import Image
from playwright.sync_api import expect, sync_playwright

BASE_URL = os.environ.get("E2E_BASE_URL", "http://localhost:8765")
USERNAME = os.environ.get("E2E_USERNAME", "e2e")
PASSWORD = os.environ.get("E2E_PASSWORD", "e2e-only-password")
AGENT_USERNAME = os.environ.get("E2E_AGENT_USERNAME", "e2e-agent")
AGENT_PASSWORD = os.environ.get("E2E_AGENT_PASSWORD", "e2e-only-agent-password")
# The seeded agent the agent login is linked to. scripts/e2e.py sets it.
AGENT_NAME = os.environ.get("E2E_AGENT_NAME", "")


def photo_file(name="front.jpg", color="red"):
    buffer = io.BytesIO()
    Image.new("RGB", (80, 60), color).save(buffer, format="JPEG")
    return {"name": name, "mimeType": "image/jpeg", "buffer": buffer.getvalue()}


class BrowserTestCase(unittest.TestCase):
    """Starts one browser for a test class, with shared helpers. Holds no tests itself."""

    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def add_customer(self, agent_name=None, phone=None):
        name = f"E2E Customer {uuid.uuid4().hex[:6]}"
        self.page.goto("/customers/new/")
        self.page.fill("#id_name", name)
        if phone:
            self.page.fill("#id_phone", phone)
        if agent_name:
            self.page.select_option("#id_agent", label=agent_name)
        self.page.get_by_role("button", name="Save").click()
        expect(self.page.get_by_role("heading", name=name)).to_be_visible()
        return name

    def add_car(self, agent_name=None):
        """Add a car with a photo. Returns (car detail URL, allowed agent name).

        The VIN uses wide letters, so the phone test sees the widest case.
        """
        self.page.goto("/cars/new/")
        self.page.fill("#id_vin", "".join(random.choices("WMGDHN", k=17)))
        self.page.fill("#id_make", "Toyota")
        self.page.fill("#id_model", "Vios")
        self.page.fill("#id_year", "2024")
        self.page.fill("#id_price", "800000")
        if agent_name:
            self.page.get_by_label(agent_name, exact=True).check()
            agent = agent_name
        else:
            self.page.check("#id_agents_0")
            agent = self.page.locator("label[for=id_agents_0]").inner_text().strip()
        self.page.set_input_files("#id_photos-0-image", photo_file())
        self.page.check("#id_photos-0-is_primary")
        self.page.get_by_role("button", name="Save").click()
        expect(self.page.get_by_text("Car saved.")).to_be_visible()
        return self.page.url, agent


class BrowserFlowTests(BrowserTestCase):
    """Every page as the manager (the superuser login)."""

    def setUp(self):
        context = self.browser.new_context(base_url=BASE_URL)
        self.addCleanup(context.close)
        self.page = context.new_page()
        self.page.goto("/accounts/login/")
        self.page.fill("#id_username", USERNAME)
        self.page.fill("#id_password", PASSWORD)
        self.page.get_by_role("button", name=re.compile("log ?in", re.I)).click()
        expect(self.page.get_by_role("button", name="Log out")).to_be_visible()

    def test_dashboard_after_login(self):
        expect(self.page.get_by_role("link", name="Dashboard")).to_be_visible()

    def test_add_customer(self):
        self.add_customer()

    def test_car_photo_loads(self):
        self.add_car()
        image = self.page.locator("main img").first
        expect(image).to_be_visible()
        width = image.evaluate("img => img.decode().then(() => img.naturalWidth)")
        self.assertEqual(width, 80)

    def test_small_photo_shows_large_with_its_caption(self):
        car_url, _ = self.add_car()
        self.page.goto(f"{car_url}edit/")
        self.page.set_input_files("#id_photos-1-image", photo_file("side.jpg", "blue"))
        self.page.fill("#id_photos-1-caption", "Side view")
        self.page.get_by_role("button", name="Save").click()
        main = self.page.locator("#main-photo")
        expect(main).to_have_attribute("src", re.compile("front"))
        pick = self.page.get_by_role("button", name="Show photo 2")
        pick.focus()
        self.page.keyboard.press("Enter")
        expect(main).to_have_attribute("src", re.compile("side"))
        expect(pick).to_have_attribute("aria-pressed", "true")
        expect(self.page.locator("#photo-caption")).to_have_text("Side view")
        self.page.get_by_role("button", name="Show photo 1").click()
        expect(main).to_have_attribute("src", re.compile("front"))
        expect(self.page.locator("#photo-caption")).to_have_text("")

    def test_back_returns_to_the_filtered_car_list(self):
        self.page.goto("/cars/?q=toyota&status=sold")
        self.page.locator(".car-card a").first.focus()
        self.page.keyboard.press("Enter")
        self.page.get_by_role("link", name="Back", exact=True).click()
        expect(self.page).to_have_url(re.compile(r"/cars/\?q=toyota&status=sold$"))
        # Opened directly, there is no list to return to, so Back shows all cars.
        car_url = self.page.locator(".car-card a").first.get_attribute("href")
        self.page.goto(car_url)
        self.page.get_by_role("link", name="Back", exact=True).click()
        expect(self.page).to_have_url(re.compile(r"/cars/$"))

    def test_car_cards_per_row(self):
        for width, expected in ((1280, 3), (768, 2), (390, 1)):
            self.page.set_viewport_size({"width": width, "height": 800})
            self.page.goto("/cars/")
            columns = self.page.locator(".car-grid").evaluate(
                "grid => getComputedStyle(grid).gridTemplateColumns.split(' ').length"
            )
            self.assertEqual(columns, expected, width)

    def test_record_sale_marks_car_sold(self):
        customer = self.add_customer()
        car_url, agent = self.add_car()
        self.page.get_by_role("link", name="Record sale").click()
        self.page.select_option("#id_customer", label=customer)
        self.page.select_option("#id_agent", label=agent)
        self.page.fill("#id_sale_price", "790000")
        self.page.get_by_role("button", name="Record sale").click()
        expect(self.page.get_by_text("Sale recorded.")).to_be_visible()
        self.page.goto(car_url)
        expect(self.page.get_by_text("Sold", exact=True).first).to_be_visible()
        expect(self.page.get_by_role("link", name="Record sale")).to_have_count(0)

    def test_reserve_extend_and_release_a_car(self):
        customer = self.add_customer()
        car_url, agent = self.add_car()
        self.page.goto(car_url)
        self.page.get_by_role("link", name="Reserve", exact=True).click()
        self.page.select_option("#id_customer", label=customer)
        self.page.select_option("#id_agent", label=agent)
        self.page.get_by_role("button", name="Reserve car").click()
        expect(self.page.get_by_text("Car reserved until")).to_be_visible()
        expect(self.page.get_by_text(customer).first).to_be_visible()
        self.page.get_by_role("link", name="Extend", exact=True).click()
        self.page.fill("#id_end_date", "2099-12-31")
        self.page.get_by_role("button", name="Save new date").click()
        expect(self.page.get_by_text("Dec 31, 2099").first).to_be_visible()
        self.page.get_by_role("link", name="Release", exact=True).click()
        self.page.get_by_role("button", name="Release car").click()
        expect(self.page.get_by_text("Reservation released")).to_be_visible()
        expect(self.page.get_by_text("Reserved until")).to_have_count(0)

    def test_a_reserved_car_cannot_be_sold_to_another_customer(self):
        holder = self.add_customer()
        other = self.add_customer()
        car_url, agent = self.add_car()
        self.page.goto(car_url)
        self.page.get_by_role("link", name="Reserve", exact=True).click()
        self.page.select_option("#id_customer", label=holder)
        self.page.select_option("#id_agent", label=agent)
        self.page.get_by_role("button", name="Reserve car").click()
        expect(self.page.get_by_text("Car reserved until")).to_be_visible()
        self.page.goto(car_url)
        self.page.get_by_role("link", name="Record sale").click()
        self.page.select_option("#id_customer", label=other)
        self.page.select_option("#id_agent", label=agent)
        self.page.fill("#id_sale_price", "790000")
        self.page.get_by_role("button", name="Record sale").click()
        expect(self.page.get_by_text("This car is reserved for another customer.")).to_be_visible()
        expect(self.page.get_by_text("Sale recorded.")).to_have_count(0)

    def test_chart_tooltip_shows_full_peso_format(self):
        self.page.goto("/reports/")
        self.page.wait_for_function("window.Chart && Chart.getChart('monthly-chart')")
        for chart in ("monthly-chart", "brand-chart"):
            label = self.page.evaluate(
                """id => {
                    const chart = Chart.getChart(id);
                    const first = { datasetIndex: 0, index: 0 };
                    chart.tooltip.setActiveElements([first], { x: 0, y: 0 });
                    chart.update();
                    return chart.tooltip.body[0].lines[0];
                }""",
                chart,
            )
            self.assertRegex(label, r"₱[\d,]+\.\d{2}$")

    def test_monthly_charts_name_their_months(self):
        self.page.goto("/reports/")
        self.page.wait_for_function("window.Chart && Chart.getChart('inventory-chart')")
        for chart, value in (("monthly-chart", r"₱[\d,]+\.\d{2}"), ("units-chart", r"\d+")):
            title = self.page.evaluate(
                """id => {
                    const chart = Chart.getChart(id);
                    const first = { datasetIndex: 0, index: 0 };
                    chart.tooltip.setActiveElements([first], { x: 0, y: 0 });
                    chart.update();
                    return chart.tooltip.title[0];
                }""",
                chart,
            )
            self.assertRegex(title, r"^[A-Z][a-z]+ \d{4}$")
            # Screen readers get the same figures as text.
            expect(self.page.locator(f"#{chart}")).to_have_attribute(
                "aria-label", re.compile(rf"by month: [A-Z][a-z]+ \d{{4}} {value}")
            )

    def test_month_axis_always_shows_each_year(self):
        months = [f"{year}-{month:02d}" for year in (2025, 2026) for month in range(1, 13)][1:]
        monthly = {"labels": months, "revenue": [1000000] * 23, "units": [1] * 23}

        def use_two_years(route):
            response = route.fetch()
            start = '<script id="chart-data" type="application/json">'
            before, rest = response.text().split(start)
            data, after = rest.split("</script>", 1)
            data = json.dumps({**json.loads(data), "monthly": monthly})
            route.fulfill(response=response, body=f"{before}{start}{data}</script>{after}")

        self.page.route("**/reports/", use_two_years)
        for width in (1280, 390, 320):
            self.page.set_viewport_size({"width": width, "height": 800})
            self.page.goto("/reports/")
            self.page.wait_for_function("window.Chart && Chart.getChart('units-chart')")
            for chart in ("monthly-chart", "units-chart"):
                labels, rotation = self.page.evaluate(
                    """id => {
                        const axis = Chart.getChart(id).scales.x;
                        return [axis.ticks.map(tick => tick.label), axis.labelRotation];
                    }""",
                    chart,
                )
                years = [label[1] for label in labels if isinstance(label, list)]
                self.assertEqual(years, ["2025", "2026"], (width, chart, labels))
                self.assertEqual(rotation, 0, (width, chart))

    def test_ring_popup_is_above_the_total(self):
        self.page.goto("/reports/")
        self.page.wait_for_function("window.Chart && Chart.getChart('brand-chart')")
        on_top = self.page.locator(".ring-total strong").evaluate(
            """total => {
                total.scrollIntoView({ block: "center" });
                const box = total.getBoundingClientRect();
                return document.elementFromPoint(
                    box.x + box.width / 2, box.y + box.height / 2
                ).id;
            }"""
        )
        self.assertEqual(on_top, "brand-chart")

    def test_brand_list_matches_the_ring(self):
        self.page.goto("/reports/")
        self.page.wait_for_function("window.Chart && Chart.getChart('brand-chart')")
        labels = self.page.evaluate("Chart.getChart('brand-chart').data.labels")
        expect(self.page.locator(".share-list .brand-name")).to_have_text(labels)
        total = self.page.locator(".kpi", has_text="Total sales").locator("dd").inner_text()
        expect(self.page.locator(".ring-total strong")).to_have_text(total)

    def test_reports_page_shows_data(self):
        self.page.goto("/reports/")
        expect(self.page.get_by_text("Cars sold")).to_be_visible()
        expect(self.page.get_by_text("Reports are not ready yet")).to_have_count(0)

    def assert_fits(self, path):
        self.page.goto(path)
        width = self.page.evaluate("document.documentElement.scrollWidth")
        self.assertLessEqual(width, self.page.viewport_size["width"], path)
        # Cards hide what sticks out, so the page width alone would miss it.
        cut_off = self.page.locator(".card").evaluate_all(
            "cards => cards.filter(card => card.scrollWidth > card.clientWidth).length"
        )
        self.assertEqual(cut_off, 0, path)

    def test_phone_menu_and_page_width(self):
        car_url, _ = self.add_car()
        for width in (390, 375, 320):
            self.page.set_viewport_size({"width": width, "height": 800})
            for path in (
                "/",
                "/cars/",
                "/cars/new/",
                car_url,
                f"{car_url}edit/",
                "/sales/",
                "/sales/new/",
                "/customers/",
                "/customers/new/",
                "/reports/",
            ):
                self.assert_fits(path)
        logout = self.page.get_by_role("button", name="Log out")
        expect(logout).to_be_hidden()
        menu = self.page.get_by_role("button", name="Menu")
        menu.focus()
        self.page.keyboard.press("Enter")
        expect(logout).to_be_visible()
        self.page.get_by_role("link", name="Customers", exact=True).click()
        expect(self.page.get_by_role("heading", name="Customers")).to_be_visible()
        menu.click()
        logout.click()
        expect(self.page.get_by_role("heading", name="Log in")).to_be_visible()
        self.assert_fits("/accounts/login/")

    def test_refused_vin_says_why_and_saves_nothing(self):
        self.page.goto("/cars/new/")
        self.page.fill("#id_vin", "JM3KFBCM0L0000O30")
        self.page.fill("#id_make", "Toyota")
        self.page.fill("#id_model", "Vios")
        self.page.fill("#id_year", "2024")
        self.page.fill("#id_price", "800000")
        self.page.get_by_role("button", name="Save").click()
        expect(self.page.get_by_text("A VIN cannot contain the letters I, O or Q.")).to_be_visible()
        expect(self.page.get_by_text("Car saved.")).to_have_count(0)
        self.page.fill("#id_vin", "JM3KFBCM0L000")
        self.page.get_by_role("button", name="Save").click()
        expect(
            self.page.get_by_text("A VIN has 17 letters and numbers. This one has 13.")
        ).to_be_visible()
        expect(self.page.get_by_text("Car saved.")).to_have_count(0)

    def test_car_search_needs_every_word_to_match(self):
        self.add_car()
        self.page.goto("/cars/")
        self.page.fill("#id_q", "Toyota Vios")
        self.page.get_by_role("button", name="Filter").click()
        expect(self.page.locator(".car-card").first).to_be_visible()
        self.page.fill("#id_q", "Toyota Nobody")
        self.page.get_by_role("button", name="Filter").click()
        expect(self.page.get_by_text("No cars match “Toyota Nobody”.")).to_be_visible()

    def test_customer_search_finds_a_phone_however_it_is_typed(self):
        digits = "".join(random.choices("0123456789", k=4))
        name = self.add_customer(phone=f"0917 555 {digits}")
        self.page.goto("/customers/")
        self.page.fill("#id_q", f"+63 917-555-{digits}")
        self.page.get_by_role("button", name="Search").click()
        expect(self.page.get_by_role("link", name=name)).to_be_visible()
        self.page.fill("#id_q", "Nobody Here")
        self.page.get_by_role("button", name="Search").click()
        expect(self.page.get_by_text("No customers match “Nobody Here”.")).to_be_visible()

    def test_sales_search_finds_a_car_and_a_customer_together(self):
        customer = self.add_customer()
        car_url, agent = self.add_car()
        self.page.goto(car_url)
        self.page.get_by_role("link", name="Record sale").click()
        self.page.select_option("#id_customer", label=customer)
        self.page.select_option("#id_agent", label=agent)
        self.page.fill("#id_sale_price", "790000")
        self.page.get_by_role("button", name="Record sale").click()
        expect(self.page.get_by_text("Sale recorded.")).to_be_visible()
        self.page.goto("/sales/")
        self.page.fill("#id_q", f"Vios {customer}")
        self.page.get_by_role("button", name="Search").click()
        expect(self.page.get_by_role("link", name=customer)).to_be_visible()
        self.page.fill("#id_q", "Civic Nobody")
        self.page.get_by_role("button", name="Search").click()
        expect(self.page.get_by_text("No sales match “Civic Nobody”.")).to_be_visible()

    def test_changing_page_keeps_the_filter(self):
        # The seeded demo has 24 sold cars, so the sold filter has two pages.
        self.page.goto("/cars/?status=sold")
        self.page.get_by_role("link", name="Next page").click()
        expect(self.page).to_have_url(re.compile(r"/cars/\?status=sold&page=2$"))
        expect(self.page.get_by_text("Page 2 of 2")).to_be_visible()
        self.page.get_by_role("link", name="Previous page").click()
        expect(self.page).to_have_url(re.compile(r"/cars/\?status=sold&page=1$"))

    def test_page_links_fit_a_phone_screen(self):
        # The seeded demo has more than 20 cars, customers and sales, so each list has page links.
        for width in (390, 320):
            self.page.set_viewport_size({"width": width, "height": 800})
            for path in ("/cars/", "/customers/", "/sales/"):
                with self.subTest(width=width, path=path):
                    self.assert_fits(path)
                    expect(self.page.get_by_role("navigation", name="Pages")).to_be_visible()


class AgentFlowTests(BrowserTestCase):
    """One agent login, and the manager login that sets up the records the agent works on."""

    def setUp(self):
        self.agent_page = self.new_logged_in_page(AGENT_USERNAME, AGENT_PASSWORD)
        self.manager_page = self.new_logged_in_page(USERNAME, PASSWORD)
        self.page = self.agent_page

    def new_logged_in_page(self, username, password):
        context = self.browser.new_context(base_url=BASE_URL)
        self.addCleanup(context.close)
        page = context.new_page()
        page.goto("/accounts/login/")
        page.fill("#id_username", username)
        page.fill("#id_password", password)
        page.get_by_role("button", name=re.compile("log ?in", re.I)).click()
        expect(page.get_by_role("button", name="Log out")).to_be_visible()
        return page

    @contextmanager
    def acting_as(self, page):
        """Run the helper methods (which use self.page) on another login's page."""
        previous, self.page = self.page, page
        try:
            yield
        finally:
            self.page = previous

    def unique_phone(self):
        return f"0917 {random.randint(100, 999)} {random.randint(1000, 9999)}"

    def test_agent_has_no_reports_link_and_sees_managers_only_pages(self):
        expect(self.agent_page.get_by_role("link", name="Reports")).to_have_count(0)
        for path in ("/reports/", "/cars/new/"):
            with self.subTest(path=path):
                self.agent_page.goto(path)
                expect(self.agent_page.get_by_role("heading", name="Managers only")).to_be_visible()

    def test_agent_records_a_sale_to_own_customer_without_a_manager(self):
        self.assertTrue(AGENT_NAME, "scripts/e2e.py should set the agent's name")
        with self.acting_as(self.manager_page):
            customer = self.add_customer(agent_name=AGENT_NAME, phone=self.unique_phone())
            car_url, _ = self.add_car(agent_name=AGENT_NAME)
        self.agent_page.goto(car_url)
        self.agent_page.get_by_role("link", name="Record sale").click()
        expect(self.agent_page.locator("select#id_agent")).to_have_count(0)
        self.agent_page.select_option("#id_customer", label=customer)
        self.agent_page.fill("#id_sale_price", "790000")
        self.agent_page.get_by_role("button", name="Record sale").click()
        expect(self.agent_page.get_by_text("Sale recorded.")).to_be_visible()
        expect(self.agent_page.get_by_text(AGENT_NAME).first).to_be_visible()

    def test_agent_reserves_own_car_for_own_customer_and_releases_it(self):
        self.assertTrue(AGENT_NAME, "scripts/e2e.py should set the agent's name")
        with self.acting_as(self.manager_page):
            customer = self.add_customer(agent_name=AGENT_NAME, phone=self.unique_phone())
            car_url, _ = self.add_car(agent_name=AGENT_NAME)
        self.agent_page.goto(car_url)
        self.agent_page.get_by_role("link", name="Reserve", exact=True).click()
        expect(self.agent_page.locator("select#id_agent")).to_have_count(0)
        self.agent_page.select_option("#id_customer", label=customer)
        self.agent_page.get_by_role("button", name="Reserve car").click()
        expect(self.agent_page.get_by_text("Car reserved until")).to_be_visible()
        # Only a manager may extend a reservation.
        expect(self.agent_page.get_by_role("link", name="Extend", exact=True)).to_have_count(0)
        self.agent_page.get_by_role("link", name="Release", exact=True).click()
        self.agent_page.get_by_role("button", name="Release car").click()
        expect(self.agent_page.get_by_text("Reservation released")).to_be_visible()
        expect(self.agent_page.get_by_text("Reserved until")).to_have_count(0)

    def test_agent_is_refused_a_customer_who_is_already_in_the_system(self):
        self.assertTrue(AGENT_NAME, "scripts/e2e.py should set the agent's name")
        phone = self.unique_phone()
        with self.acting_as(self.manager_page):
            self.add_customer(agent_name=AGENT_NAME, phone=phone)
        self.agent_page.goto("/customers/new/")
        self.agent_page.fill("#id_name", "Someone Else")
        self.agent_page.fill("#id_phone", phone)
        self.agent_page.get_by_role("button", name="Save").click()
        expect(self.agent_page.get_by_text("Please ask a manager.")).to_be_visible()
        expect(self.agent_page.get_by_text("Someone Else")).to_have_count(0)


if __name__ == "__main__":
    unittest.main()
