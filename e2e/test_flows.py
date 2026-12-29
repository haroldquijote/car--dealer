"""Browser checks against a running app. Run them with `python scripts/e2e.py`."""

import io
import os
import re
import unittest
import uuid

from PIL import Image
from playwright.sync_api import expect, sync_playwright

BASE_URL = os.environ.get("E2E_BASE_URL", "http://localhost:8765")
USERNAME = os.environ.get("E2E_USERNAME", "e2e")
PASSWORD = os.environ.get("E2E_PASSWORD", "e2e-only-password")


def photo_file():
    buffer = io.BytesIO()
    Image.new("RGB", (80, 60), "red").save(buffer, format="JPEG")
    return {"name": "front.jpg", "mimeType": "image/jpeg", "buffer": buffer.getvalue()}


class BrowserFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()

    def setUp(self):
        context = self.browser.new_context(base_url=BASE_URL)
        self.addCleanup(context.close)
        self.page = context.new_page()
        self.page.goto("/accounts/login/")
        self.page.fill("#id_username", USERNAME)
        self.page.fill("#id_password", PASSWORD)
        self.page.get_by_role("button", name=re.compile("log ?in", re.I)).click()
        expect(self.page.get_by_role("button", name="Log out")).to_be_visible()

    def add_customer(self):
        name = f"E2E Customer {uuid.uuid4().hex[:6]}"
        self.page.goto("/customers/new/")
        self.page.fill("#id_name", name)
        self.page.get_by_role("button", name="Save").click()
        expect(self.page.get_by_role("heading", name=name)).to_be_visible()
        return name

    def add_car(self):
        """Add a car with a photo. Returns (car detail URL, allowed agent name)."""
        self.page.goto("/cars/new/")
        self.page.fill("#id_vin", f"E2E{uuid.uuid4().hex[:14].upper()}")
        self.page.fill("#id_make", "Toyota")
        self.page.fill("#id_model", "Vios")
        self.page.fill("#id_year", "2024")
        self.page.fill("#id_price", "800000")
        self.page.check("#id_agents_0")
        agent = self.page.locator("label[for=id_agents_0]").inner_text().strip()
        self.page.set_input_files("#id_photos-0-image", photo_file())
        self.page.check("#id_photos-0-is_primary")
        self.page.get_by_role("button", name="Save").click()
        expect(self.page.get_by_text("Car saved.")).to_be_visible()
        return self.page.url, agent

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

    def test_reports_page_shows_data(self):
        self.page.goto("/reports/")
        expect(self.page.get_by_text("Cars sold")).to_be_visible()
        expect(self.page.get_by_text("Reports are not ready yet")).to_have_count(0)


if __name__ == "__main__":
    unittest.main()
