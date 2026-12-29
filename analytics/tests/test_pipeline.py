from datetime import UTC, datetime
from decimal import Decimal
from io import StringIO
from unittest import mock

from django.core.management import CommandError, call_command
from django.test import TestCase

from analytics import etl
from analytics.models import PipelineRun
from dealership.models import Agent, Car, Customer, Manager
from dealership.services import create_sale

from .test_etl import WarehouseDirMixin


class PipelineSafetyTests(WarehouseDirMixin, TestCase):
    def setUp(self):
        super().setUp()
        manager = Manager.objects.create(name="Maria Santos")
        agent = Agent.objects.create(manager=manager, name="Juan Dela Cruz")
        customer = Customer.objects.create(
            name="Carlo Ramos", agent=agent, email="carlo@example.com"
        )
        car = Car.objects.create(
            vin="JTDB0000000001101",
            make="Toyota",
            model="Vios",
            year=2024,
            price=Decimal("800000.00"),
        )
        car.agents.add(agent)
        create_sale(
            car=car,
            customer=customer,
            agent=agent,
            sale_price=Decimal("790000.55"),
            sold_at=datetime(2026, 4, 1, 8, 0, tzinfo=UTC),
        )

    def assert_old_file_kept(self, published):
        self.assertEqual(self.db_path.read_bytes(), published)
        self.assertEqual([path.name for path in self.db_path.parent.iterdir()], [self.db_path.name])

    def test_successful_run_is_recorded(self):
        etl.refresh_warehouse()
        run = PipelineRun.objects.get()
        self.assertTrue(run.succeeded)
        self.assertEqual((run.sales_count, run.agent_count, run.car_count), (1, 1, 1))

    def test_duplicate_sale_blocks_publication(self):
        etl.refresh_warehouse()
        published = self.db_path.read_bytes()
        with self.assertRaises(CommandError) as error:
            call_command("refresh_analytics", "--demo-bad-record", stdout=StringIO())
        self.assertIn("unique_stg_sales_sale_id", str(error.exception))
        self.assert_old_file_kept(published)
        failed = PipelineRun.objects.get(succeeded=False)
        self.assertTrue(failed.demo)
        self.assertIn("unique_stg_sales_sale_id", failed.message)

    def test_totals_that_differ_from_the_app_database_block_publication(self):
        etl.refresh_warehouse()
        published = self.db_path.read_bytes()
        data = etl.extract()
        data["source_totals"] = [(1, Decimal("1.00"), 1)]
        with mock.patch.object(etl, "extract", return_value=data):
            with self.assertRaisesMessage(etl.PipelineError, "reports_match_source"):
                etl.refresh_warehouse()
        self.assert_old_file_kept(published)

    def test_warehouse_holds_no_customer_contact_details(self):
        etl.refresh_warehouse()
        columns = self.query(
            "SELECT column_name FROM information_schema.columns "
            "WHERE column_name IN ('email', 'phone', 'address', 'notes')"
        )
        self.assertEqual(len(columns), 0)
