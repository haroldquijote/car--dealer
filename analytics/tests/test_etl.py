import shutil
import tempfile
from datetime import UTC, date, datetime
from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest import mock

import duckdb
import pandas as pd
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.test import TestCase, override_settings

from analytics import etl
from analytics.etl import refresh_warehouse
from dealership.models import Agent, Car, Customer, Manager
from dealership.services import cancel_sale, create_sale, reserve_car


def make_user(username, *, manager=False):
    user = get_user_model().objects.create_user(username, password="pass12345")
    if manager:
        group, _ = Group.objects.get_or_create(name="Managers")
        user.groups.add(group)
    return user


def refresh_at(*when):
    """Refresh the reports as if it were this UTC time."""
    with mock.patch.object(etl.timezone, "now", return_value=datetime(*when, tzinfo=UTC)):
        return refresh_warehouse()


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
        # Reserved by a real reservation, not by the label.
        cx5 = Car.objects.create(
            vin="JTDB0000000000903",
            make="Mazda",
            model="CX-5",
            year=2025,
            price=Decimal("500000.00"),
        )
        cx5.agents.add(self.juan)
        reserve_car(
            car=cx5, customer=self.liza, agent=self.juan, user=make_user("planner", manager=True)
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
        refresh_at(2026, 2, 20, 4, 0)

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
        refresh_at(2026, 2, 20, 4, 0)
        before = self.query("SELECT * FROM monthly_sales ORDER BY sold_month")
        manager = make_user("maria", manager=True)

        cancel_sale(sale=self.honda_sale, user=manager, reason="Financing fell through")
        refresh_at(2026, 2, 20, 4, 0)

        sales = self.query("SELECT * FROM sales ORDER BY sold_at")
        self.assertEqual(sales["sale_id"].tolist(), [self.toyota_sale.pk])
        monthly = self.query("SELECT * FROM monthly_sales ORDER BY sold_month")
        self.assertEqual(monthly["sold_month"].tolist(), ["2026-01", "2026-02"])
        self.assertEqual(monthly["units_sold"].tolist(), [1, 0])
        self.assertEqual(monthly["revenue"].tolist(), [1215000.0, 0.0])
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

    def test_reserved_units_come_from_current_reservations_not_the_old_label(self):
        # An old hand-set label: Available in the reports.
        Car.objects.create(
            vin="JTDB0000000000905",
            make="Mazda",
            model="Mazda6",
            year=2024,
            price=Decimal("400000.00"),
            status=Car.Status.RESERVED,
        )
        # A reservation that ended on Jan 8, 2026: Available in the reports.
        lapsed = Car.objects.create(
            vin="JTDB0000000000906",
            make="Mazda",
            model="Mazda2",
            year=2024,
            price=Decimal("300000.00"),
        )
        lapsed.agents.add(self.juan)
        with mock.patch("dealership.models.dealership_today", return_value=date(2026, 1, 1)):
            reserve_car(
                car=lapsed,
                customer=self.carlo,
                agent=self.juan,
                user=make_user("maria2", manager=True),
            )
        refresh_warehouse()
        inventory = self.query("SELECT * FROM inventory_summary ORDER BY status")
        units = dict(zip(inventory["status"], inventory["units"].tolist(), strict=True))
        # Available: Mazda3, Mazda6 and Mazda2 (lapsed). Reserved: CX-5 only.
        self.assertEqual(units["available"], 3)
        self.assertEqual(units["reserved"], 1)
        self.assertEqual(units["sold"], 2)

    def test_refresh_leaves_only_warehouse_file_in_directory(self):
        refresh_warehouse()
        names = [path.name for path in Path(self.temp_dir.name).iterdir()]
        self.assertEqual(names, ["analytics.duckdb"])


class ReportMonthTests(WarehouseDirMixin, TestCase):
    """Report months follow Manila time (UTC+8) and have no gaps."""

    def setUp(self):
        super().setUp()
        manager = Manager.objects.create(name="Maria Santos")
        self.agent = Agent.objects.create(manager=manager, name="Juan Dela Cruz")
        self.customer = Customer.objects.create(name="Carlo Ramos", agent=self.agent)

    def sell(self, *sold_at):
        car = Car.objects.create(
            vin=f"JTDB{Car.objects.count():013d}",
            make="Toyota",
            model="Vios",
            year=2024,
            price=Decimal("800000.00"),
        )
        car.agents.add(self.agent)
        create_sale(
            car=car,
            customer=self.customer,
            agent=self.agent,
            sale_price=Decimal("800000.00"),
            sold_at=datetime(*sold_at, tzinfo=UTC),
        )

    def months(self):
        rows = self.query("SELECT * FROM monthly_sales ORDER BY sold_month")
        return list(
            zip(rows["sold_month"], rows["units_sold"].tolist(), rows["revenue"], strict=True)
        )

    def test_sales_around_midnight_count_in_their_manila_month(self):
        self.sell(2025, 12, 31, 15, 59)  # Dec 31, 11:59 PM in Manila
        self.sell(2025, 12, 31, 16, 0)  # Jan 1, 12:00 AM
        self.sell(2026, 2, 28, 15, 59)  # Feb 28, 11:59 PM
        self.sell(2026, 2, 28, 16, 30)  # Mar 1, 12:30 AM
        refresh_at(2026, 3, 10, 4, 0)
        self.assertEqual(
            self.months(),
            [
                ("2025-12", 1, 800000.0),
                ("2026-01", 1, 800000.0),
                ("2026-02", 1, 800000.0),
                ("2026-03", 1, 800000.0),
            ],
        )
        sales = self.query("SELECT * FROM sales ORDER BY sold_at")
        self.assertEqual(
            sales["sold_date"].tolist(), ["2025-12-31", "2026-01-01", "2026-02-28", "2026-03-01"]
        )
        self.assertEqual(sales["sold_at"].tolist()[-1], "2026-02-28 16:30:00")

    def test_months_without_sales_are_zero_up_to_the_manila_refresh_month(self):
        self.sell(2025, 11, 10, 4, 0)
        self.sell(2026, 1, 10, 4, 0)
        refresh_at(2026, 2, 28, 16, 30)  # Mar 1, 12:30 AM in Manila
        self.assertEqual(
            self.months(),
            [
                ("2025-11", 1, 800000.0),
                ("2025-12", 0, 0.0),
                ("2026-01", 1, 800000.0),
                ("2026-02", 0, 0.0),
                ("2026-03", 0, 0.0),
            ],
        )

    def test_sale_recorded_just_after_the_refresh_started_is_kept(self):
        self.sell(2026, 2, 28, 16, 0)  # Mar 1, 12:00 AM in Manila
        refresh_at(2026, 2, 28, 15, 59)
        self.assertEqual(self.months(), [("2026-03", 1, 800000.0)])

    def test_missing_month_blocks_publication(self):
        project = Path(self.temp_dir.name) / "dbt"
        shutil.copytree(etl.DBT_DIR, project, ignore=shutil.ignore_patterns("target", "logs"))
        model = project / "models" / "marts" / "monthly_sales.sql"
        sql = model.read_text(encoding="utf-8")
        broken = sql.replace("left join", "inner join")  # drops the months with no sales
        self.assertNotEqual(sql, broken)
        model.write_text(broken, encoding="utf-8")
        self.sell(2026, 1, 10, 4, 0)
        with mock.patch.object(etl, "DBT_DIR", project):
            # Only the months after the last sale are missing.
            with self.assertRaisesMessage(etl.PipelineError, "monthly_sales_has_every_month"):
                refresh_at(2026, 4, 20, 4, 0)
            # Only February, between two sales, is missing.
            self.sell(2026, 3, 10, 4, 0)
            with self.assertRaisesMessage(etl.PipelineError, "monthly_sales_has_every_month"):
                refresh_at(2026, 3, 20, 4, 0)
        self.assertFalse(self.db_path.exists())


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


class LoginDetailsStayOutOfReportsTests(WarehouseDirMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.manager = Manager.objects.create(name="Maria Santos")
        self.login = get_user_model().objects.create_user(
            "secret-login", email="secret@example.com", password="pass12345"
        )
        self.ana = Agent.objects.create(manager=self.manager, name="Ana Reyes", user=self.login)

    def test_extract_copies_no_login_details(self):
        text = repr(etl.extract())
        self.assertNotIn("secret-login", text)
        self.assertNotIn("secret@example.com", text)
        self.assertNotIn(self.login.password, text)
        self.assertIn("Ana Reyes", text)

    def test_warehouse_has_no_login_columns_or_values(self):
        etl.load_raw(self.db_path, {**etl.extract(), "refresh": []})
        columns = self.query(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = 'raw'"
        )["column_name"].tolist()
        for name in columns:
            with self.subTest(column=name):
                for word in ("user", "login", "email", "password"):
                    self.assertNotIn(word, name.lower())
        rows = self.query("SELECT * FROM raw.agents").to_string()
        self.assertNotIn("secret", rows)
        self.assertIn("Ana Reyes", rows)
