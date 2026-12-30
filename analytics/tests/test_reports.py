from datetime import UTC, datetime
from decimal import Decimal
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from analytics.etl import refresh_warehouse
from analytics.queries import BRAND_COLORS, OTHER_COLOR, brand_shares
from dealership.models import Agent, Car, Customer, Manager, Sale
from dealership.services import create_sale

from .test_etl import WarehouseDirMixin, refresh_at


class BrandSharesTests(SimpleTestCase):
    def test_share_of_total_value(self):
        rows = brand_shares([("Toyota", 600000.0), ("Honda", 300000.0), ("Kia", 50000.0)])
        self.assertEqual([row["share"] for row in rows], ["63.2%", "31.6%", "5.3%"])
        self.assertEqual([row["color"] for row in rows], BRAND_COLORS[:3])

    def test_seven_brands_are_all_shown(self):
        rows = brand_shares([(f"Brand {n}", 100.0) for n in range(7)])
        self.assertEqual([row["brand"] for row in rows], [f"Brand {n}" for n in range(7)])
        self.assertEqual([row["color"] for row in rows], BRAND_COLORS)

    def test_eighth_brand_groups_the_smallest_as_other(self):
        brands = [(f"Brand {n}", float(value)) for n, value in enumerate(range(80, 0, -10))]
        rows = brand_shares(brands)
        self.assertEqual(
            [row["brand"] for row in rows], [f"Brand {n}" for n in range(6)] + ["Other"]
        )
        self.assertEqual(
            rows[-1], {"brand": "Other", "revenue": 30.0, "color": OTHER_COLOR, "share": "8.3%"}
        )
        self.assertEqual(sum(row["revenue"] for row in rows), 360.0)

    def test_no_brands(self):
        self.assertEqual(brand_shares([]), [])


class ReportViewTests(WarehouseDirMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.user = get_user_model().objects.create_user("staff", password="pass12345")
        self.manager = Manager.objects.create(name="Maria Santos")
        self.agent = Agent.objects.create(manager=self.manager, name="Juan Dela Cruz")
        self.new_hire = Agent.objects.create(manager=self.manager, name="Ana Reyes")
        self.customer = Customer.objects.create(name="Carlo Ramos", agent=self.agent)
        car = Car.objects.create(
            vin="JTDB0000000001001",
            make="Toyota",
            model="Corolla",
            year=2024,
            price=Decimal("1350000.00"),
        )
        car.agents.add(self.agent)
        Car.objects.create(
            vin="JTDB0000000001002",
            make="Mazda",
            model="CX-5",
            year=2025,
            price=Decimal("800000.00"),
        )
        create_sale(
            car=car,
            customer=self.customer,
            agent=self.agent,
            sale_price=Decimal("1200000.00"),
            sold_at=datetime(2026, 3, 5, 8, 0, tzinfo=UTC),
        )
        self.url = reverse("analytics:reports")

    def test_reports_requires_login(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])

    def test_reports_empty_state_without_warehouse(self):
        self.client.force_login(self.user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context["warehouse_ready"])
        self.assertContains(response, "not ready yet")
        self.assertContains(response, "refresh_analytics")

    def test_reports_renders_kpis_charts_and_agents(self):
        # 1:30 AM on Apr 2 in Manila, a day ahead of UTC.
        refresh_at(2026, 4, 1, 17, 30)
        self.client.force_login(self.user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["warehouse_ready"])
        self.assertEqual(
            response.context["kpis"],
            {
                "total_revenue": "₱1,200,000.00",
                "units_sold": "1",
                "avg_sale_price": "₱1,200,000.00",
                "avg_discount_pct": "11.1%",
                "available_units": "1",
                "available_value": "₱800,000.00",
            },
        )
        self.assertContains(response, "Last refreshed: Apr 2, 2026, 1:30 AM</span>")
        self.assertContains(response, "Total sales")
        self.assertContains(response, "₱1,200,000.00")
        self.assertContains(response, "Juan Dela Cruz")
        self.assertContains(response, "Ana Reyes")
        self.assertContains(response, 'id="chart-data"')
        self.assertContains(response, "monthly-chart")
        self.assertContains(response, "units-chart")
        self.assertContains(response, "brand-chart")
        self.assertContains(response, "Share of sales value")
        self.assertContains(response, "<strong>₱1,200,000.00</strong><span>Total sales</span>")
        self.assertContains(response, '<span class="share">100.0%</span>')
        self.assertNotContains(response, "No sales yet")
        self.assertContains(response, "inventory-chart")

        rows = {row["agent_name"]: row for row in response.context["agent_rows"]}
        self.assertEqual(rows["Juan Dela Cruz"]["sales_count"], 1)
        self.assertEqual(rows["Ana Reyes"]["sales_count"], 0)
        self.assertEqual(rows["Ana Reyes"]["revenue"], "₱0.00")

        chart_data = response.context["chart_data"]
        self.assertEqual(chart_data["monthly"]["labels"], ["2026-03", "2026-04"])
        self.assertEqual(chart_data["monthly"]["revenue"], [1200000.0, 0.0])
        self.assertEqual(chart_data["monthly"]["units"], [1, 0])
        self.assertEqual(
            chart_data["by_make"],
            {"labels": ["Toyota"], "revenue": [1200000.0], "colors": [BRAND_COLORS[0]]},
        )
        self.assertEqual(chart_data["inventory"]["labels"], ["Available", "Reserved", "Sold"])
        self.assertEqual(chart_data["inventory"]["units"], [1, 0, 1])

    def test_reports_without_sales(self):
        Sale.objects.all().delete()
        Car.objects.filter(make="Toyota").update(status=Car.Status.AVAILABLE)
        refresh_warehouse()
        self.client.force_login(self.user)
        response = self.client.get(self.url)
        self.assertContains(response, "No sales yet.", count=3)
        self.assertEqual(response.context["kpis"]["total_revenue"], "₱0.00")
        for chart in ("monthly-chart", "units-chart", "brand-chart"):
            self.assertNotContains(response, f'<canvas id="{chart}"')
        self.assertContains(response, '<canvas id="inventory-chart"')

    def test_refresh_command_then_reports_show_data(self):
        call_command("refresh_analytics", stdout=StringIO())
        self.client.force_login(self.user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["warehouse_ready"])
