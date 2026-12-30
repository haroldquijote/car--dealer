import tempfile
from datetime import UTC, datetime
from decimal import Decimal
from io import StringIO
from pathlib import Path

import duckdb
import pandas as pd
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.test import TestCase, override_settings

from analytics.etl import refresh_warehouse
from dealership.models import Agent, Car, Customer, Manager
from dealership.services import cancel_sale, create_sale


def make_user(username, *, manager=False):
    user = get_user_model().objects.create_user(username, password="pass12345")
    if manager:
        group, _ = Group.objects.get_or_create(name="Managers")
        user.groups.add(group)
    return user


class WarehouseDirMixin:
    def setUp(self):
        super().setUp()
        self.temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temp_dir.cleanup)
        self.db_path = Path(self.temp_dir.name) / "analytics.duckdb"
        override = override_settings(ANALYTICS_DB_PATH=self.db_path)
        override.enable()
        self.addCleanup(override.disable)

    def query(self, sql):
        connection = duckdb.connect(str(self.db_path), read_only=True)
        try:
            return connection.execute(sql).fetch_df()
        finally:
            connection.close()


class WarehouseETLTests(WarehouseDirMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.manager = Manager.objects.create(name="Maria Santos")
        self.juan = Agent.objects.create(manager=self.manager, name="Juan Dela Cruz")
        self.ana = Agent.objects.create(manager=self.manager, name="Ana Reyes")
        self.carlo = Customer.objects.create(name="Carlo Ramos", agent=self.juan)
        self.liza = Customer.objects.create(name="Liza Mercado", agent=self.juan)

        toyota = Car.objects.create(
            vin="JTDB0000000000901",
            make="Toyota",
            model="Corolla",
            year=2024,
            price=Decimal("1350000.00"),
            color="White",
        )
        toyota.agents.add(self.juan)
        honda = Car.objects.create(
            vin="JTDB0000000000902",
            make="Honda",
            model="Civic",
            year=2023,
            price=Decimal("1000000.00"),
            color="Red",
        )
        honda.agents.add(self.juan)
        Car.objects.create(
            vin="JTDB0000000000903",
            make="Mazda",
            model="CX-5",
            year=2025,
            price=Decimal("500000.00"),
            status=Car.Status.RESERVED,
        )
        Car.objects.create(
            vin="JTDB0000000000904",
            make="Mazda",
            model="Mazda3",
            year=2025,
            price=Decimal("700000.00"),
            color="Blue",
        )

        self.toyota_sale = create_sale(
            car=toyota,
            customer=self.carlo,
            agent=self.juan,
            sale_price=Decimal("1215000.00"),
            sold_at=datetime(2026, 1, 15, 10, 0, tzinfo=UTC),
        )
        self.honda_sale = create_sale(
            car=honda,
            customer=self.liza,
            agent=self.juan,
            sale_price=Decimal("950000.00"),
            sold_at=datetime(2026, 2, 10, 9, 30, tzinfo=UTC),
        )

    def test_refresh_builds_expected_marts(self):
        refresh_warehouse()

        sales = self.query("SELECT * FROM sales ORDER BY sold_at")
        self.assertEqual(len(sales), 2)
        self.assertEqual(sales["sale_id"].tolist(), [self.toyota_sale.pk, self.honda_sale.pk])
        self.assertEqual(sales["sold_month"].tolist(), ["2026-01", "2026-02"])
        self.assertEqual(sales["make"].tolist(), ["Toyota", "Honda"])
        self.assertEqual(sales["manager_name"].tolist(), ["Maria Santos"] * 2)
        self.assertAlmostEqual(sales.loc[0, "discount_amount"], 135000.0)
        self.assertAlmostEqual(sales.loc[0, "discount_pct"], 10.0)
        self.assertAlmostEqual(sales.loc[1, "discount_amount"], 50000.0)
        self.assertAlmostEqual(sales.loc[1, "discount_pct"], 5.0)

        monthly = self.query("SELECT * FROM monthly_sales ORDER BY sold_month")
        self.assertEqual(monthly["sold_month"].tolist(), ["2026-01", "2026-02"])
        self.assertEqual(monthly["units_sold"].tolist(), [1, 1])
        self.assertEqual(monthly["revenue"].tolist(), [1215000.0, 950000.0])
        self.assertAlmostEqual(monthly.loc[0, "avg_discount_pct"], 10.0)

        by_make = self.query("SELECT * FROM sales_by_make ORDER BY revenue DESC, make")
        self.assertEqual(by_make["make"].tolist(), ["Toyota", "Honda"])
        self.assertEqual(by_make["revenue"].tolist(), [1215000.0, 950000.0])
        self.assertEqual(by_make["units_sold"].tolist(), [1, 1])

        agents = self.query("SELECT * FROM agent_performance ORDER BY agent_name")
        self.assertEqual(agents["agent_name"].tolist(), ["Ana Reyes", "Juan Dela Cruz"])
        ana = agents[agents["agent_name"] == "Ana Reyes"].iloc[0]
        self.assertEqual(int(ana["sales_count"]), 0)
        self.assertEqual(float(ana["revenue"]), 0.0)
        self.assertEqual(int(ana["customer_count"]), 0)
        juan = agents[agents["agent_name"] == "Juan Dela Cruz"].iloc[0]
        self.assertEqual(int(juan["sales_count"]), 2)
        self.assertEqual(float(juan["revenue"]), 2165000.0)
        self.assertEqual(int(juan["customer_count"]), 2)
        self.assertAlmostEqual(float(juan["avg_discount_pct"]), 7.5)

        inventory = self.query("SELECT * FROM inventory_summary ORDER BY status")
        self.assertEqual(inventory["status"].tolist(), ["available", "reserved", "sold"])
        self.assertEqual(inventory["status_label"].tolist(), ["Available", "Reserved", "Sold"])
        self.assertEqual(inventory["units"].tolist(), [1, 1, 2])
        self.assertEqual(inventory["total_value"].tolist(), [700000.0, 500000.0, 2350000.0])

        runs = self.query("SELECT * FROM etl_runs")
        self.assertEqual(len(runs), 1)
        self.assertEqual(int(runs.loc[0, "sales_count"]), 2)
        self.assertEqual(int(runs.loc[0, "agent_count"]), 2)
        self.assertEqual(int(runs.loc[0, "car_count"]), 4)

    def test_refresh_is_repeatable(self):
        refresh_warehouse()
        tables = [
            "sales",
            "monthly_sales",
            "sales_by_make",
            "agent_performance",
            "inventory_summary",
        ]
        first = {name: self.query(f"SELECT * FROM {name}") for name in tables}
        refresh_warehouse()
        for name in tables:
            pd.testing.assert_frame_equal(first[name], self.query(f"SELECT * FROM {name}"))
        self.assertEqual(len(self.query("SELECT * FROM etl_runs")), 1)

    def test_cancelled_sale_drops_out_of_reports_and_car_is_available(self):
        refresh_warehouse()
        before = self.query("SELECT * FROM monthly_sales ORDER BY sold_month")
        manager = make_user("maria", manager=True)

        cancel_sale(sale=self.honda_sale, user=manager, reason="Financing fell through")
        refresh_warehouse()

        sales = self.query("SELECT * FROM sales ORDER BY sold_at")
        self.assertEqual(sales["sale_id"].tolist(), [self.toyota_sale.pk])
        monthly = self.query("SELECT * FROM monthly_sales ORDER BY sold_month")
        self.assertEqual(monthly["sold_month"].tolist(), ["2026-01"])
        self.assertEqual(monthly["units_sold"].tolist(), [1])
        self.assertEqual(monthly["revenue"].tolist(), [1215000.0])
        self.assertEqual(
            float(before["revenue"].sum()) - float(monthly["revenue"].sum()),
            950000.0,
        )
        by_make = self.query("SELECT * FROM sales_by_make ORDER BY make")
        self.assertEqual(by_make["make"].tolist(), ["Toyota"])
        juan = self.query("SELECT * FROM agent_performance WHERE agent_name = 'Juan Dela Cruz'")
        self.assertEqual(int(juan.loc[0, "sales_count"]), 1)
        self.assertEqual(float(juan.loc[0, "revenue"]), 1215000.0)

        inventory = self.query("SELECT * FROM inventory_summary ORDER BY status")
        self.assertEqual(inventory["status"].tolist(), ["available", "reserved", "sold"])
        self.assertEqual(inventory["units"].tolist(), [2, 1, 1])
        self.assertEqual(inventory["total_value"].tolist(), [1700000.0, 500000.0, 1350000.0])

        runs = self.query("SELECT * FROM etl_runs")
        self.assertEqual(int(runs.loc[0, "sales_count"]), 1)

    def test_refresh_leaves_only_warehouse_file_in_directory(self):
        refresh_warehouse()
        names = [path.name for path in Path(self.temp_dir.name).iterdir()]
        self.assertEqual(names, ["analytics.duckdb"])


class EmptyWarehouseTests(WarehouseDirMixin, TestCase):
    def test_refresh_with_no_data(self):
        refresh_warehouse()
        self.assertEqual(len(self.query("SELECT * FROM sales")), 0)
        self.assertEqual(len(self.query("SELECT * FROM monthly_sales")), 0)
        self.assertEqual(len(self.query("SELECT * FROM sales_by_make")), 0)
        self.assertEqual(len(self.query("SELECT * FROM agent_performance")), 0)
        inventory = self.query("SELECT * FROM inventory_summary ORDER BY status")
        self.assertEqual(inventory["status"].tolist(), ["available", "reserved", "sold"])
        self.assertEqual(inventory["units"].tolist(), [0, 0, 0])
        self.assertEqual(len(self.query("SELECT * FROM etl_runs")), 1)

    def test_refresh_analytics_command(self):
        out = StringIO()
        call_command("refresh_analytics", stdout=out)
        self.assertTrue(self.db_path.is_file())
        self.assertIn("Refreshed analytics warehouse", out.getvalue())
        self.assertIn("sales=0", out.getvalue())

    def test_refresh_analytics_command_accepts_db_path(self):
        other = Path(self.temp_dir.name) / "other" / "custom.duckdb"
        call_command("refresh_analytics", "--db-path", str(other), stdout=StringIO())
        self.assertTrue(other.is_file())
        self.assertFalse(self.db_path.exists())
