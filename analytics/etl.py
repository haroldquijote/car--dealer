"""Batch pipeline for the reports page: extract, build and test with dbt, publish.

1. Extract: copy the needed columns from the app database into raw tables, in one snapshot.
2. Build: dbt cleans them (staging) and models the report tables (marts).
3. Test: dbt checks keys, references, prices and totals against the app database.
4. Publish: replace the report file only when every step passed.

Each run is recorded in PipelineRun, including failed ones.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import UTC
from pathlib import Path

import duckdb
import pandas as pd
import sentry_sdk
from django.conf import settings
from django.db import connection, transaction
from django.db.models import Sum
from django.utils import timezone

from analytics.models import PipelineRun
from dealership.models import Agent, Car, Customer, Manager, Sale

DBT_DIR = Path(__file__).resolve().parent / "dbt"

MARTS = ["sales", "monthly_sales", "sales_by_make", "agent_performance", "inventory_summary"]

# Explicit types, so empty tables look the same as full ones.
RAW_TABLES = {
    "managers": "manager_id BIGINT, manager_name VARCHAR",
    "agents": "agent_id BIGINT, manager_id BIGINT, agent_name VARCHAR, is_active BOOLEAN",
    "customers": "customer_id BIGINT, agent_id BIGINT, customer_name VARCHAR",
    "cars": (
        "car_id BIGINT, vin VARCHAR, make VARCHAR, model VARCHAR, year INTEGER, "
        "color VARCHAR, list_price DECIMAL(12, 2), status VARCHAR"
    ),
    "sales": (
        "sale_id BIGINT, car_id BIGINT, customer_id BIGINT, agent_id BIGINT, "
        "sale_price DECIMAL(12, 2), sold_at TIMESTAMP"
    ),
    "refresh": "refreshed_at TIMESTAMP, time_zone VARCHAR",
    "source_totals": "sales_count BIGINT, revenue DECIMAL(18, 2), car_count BIGINT",
}


class PipelineError(Exception):
    """The build or its data tests failed, so nothing was published."""


@dataclass(frozen=True)
class RefreshResult:
    db_path: Path
    refreshed_at: str
    tables: dict[str, int]


def extract():
    """Return rows for every raw table, read from one consistent snapshot."""
    # Postgres needs this to keep all queries on the same snapshot. It is only allowed
    # before the first query of a transaction, so skip it inside an outer one (tests).
    set_snapshot = connection.vendor == "postgresql" and not connection.in_atomic_block
    with transaction.atomic():
        if set_snapshot:
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        # Cancelled sales are left out of the reports and of the totals they are checked against.
        active_sales = Sale.objects.active()
        sales = [
            (*row[:-1], row[-1].astimezone(UTC).replace(tzinfo=None))
            for row in active_sales.order_by("sold_at", "id").values_list(
                "id", "car_id", "customer_id", "agent_id", "sale_price", "sold_at"
            )
        ]
        # The status people see: Reserved from a current reservation, never the stored label.
        cars = list(
            Car.objects.with_reservation()
            .order_by("id")
            .values_list("id", "vin", "make", "model", "year", "color", "price", "shown_status")
        )
        totals = active_sales.aggregate(revenue=Sum("sale_price"))
        return {
            "managers": list(Manager.objects.order_by("id").values_list("id", "name")),
            "agents": list(
                Agent.objects.order_by("id").values_list("id", "manager_id", "name", "is_active")
            ),
            "customers": list(
                Customer.objects.order_by("id").values_list("id", "agent_id", "name")
            ),
            "cars": cars,
            "sales": sales,
            "source_totals": [(active_sales.count(), totals["revenue"] or 0, Car.objects.count())],
        }


def load_raw(database, data):
    warehouse = duckdb.connect(str(database))
    try:
        warehouse.execute("CREATE SCHEMA raw")
        for table, columns in RAW_TABLES.items():
            warehouse.execute(f"CREATE TABLE raw.{table} ({columns})")
            if data[table]:
                frame = pd.DataFrame(data[table], dtype=object)
                warehouse.register("frame", frame)
                warehouse.execute(f"INSERT INTO raw.{table} SELECT * FROM frame")
                warehouse.unregister("frame")
    finally:
        warehouse.close()


def run_dbt(database, work_dir):
    """Run `dbt build` in its own process, so it releases the database file when done."""
    target = work_dir / "target"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "dbt.cli.main",
            "build",
            "--project-dir",
            str(DBT_DIR),
            "--profiles-dir",
            str(DBT_DIR),
            "--target-path",
            str(target),
            "--log-path",
            str(work_dir / "logs"),
        ],
        env={**os.environ, "DBT_DUCKDB_PATH": str(database)},
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode:
        raise PipelineError(_failure_summary(target, result.stdout))


def _failure_summary(target, output):
    try:
        results = json.loads((target / "run_results.json").read_text(encoding="utf-8"))["results"]
    except (OSError, ValueError, KeyError):
        results = []
    failures = [
        f"{item['unique_id']}: {item['message']}"
        for item in results
        if item["status"] in ("error", "fail")
    ]
    return "\n".join(failures) or output[-2000:]


def publish_metadata(database, run):
    warehouse = duckdb.connect(str(database))
    try:
        warehouse.execute(
            "CREATE TABLE etl_runs "
            "(refreshed_at VARCHAR, sales_count BIGINT, agent_count BIGINT, car_count BIGINT)"
        )
        warehouse.execute(
            "INSERT INTO etl_runs VALUES (?, ?, ?, ?)",
            [
                run.started_at.strftime("%Y-%m-%d %H:%M:%S"),
                run.sales_count,
                run.agent_count,
                run.car_count,
            ],
        )
        return {
            table: warehouse.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            for table in MARTS
        }
    finally:
        warehouse.close()


def refresh_warehouse(db_path=None, demo_bad_record=False):
    """Rebuild the report file. Raises PipelineError and keeps the old file on failure.

    `demo_bad_record` duplicates one sale in the temporary raw copy to show the tests
    working. It never publishes and never touches the app database.
    """
    path = Path(db_path) if db_path is not None else Path(settings.ANALYTICS_DB_PATH)
    path = path.resolve()
    run = PipelineRun(started_at=timezone.now(), demo=demo_bad_record)
    path.parent.mkdir(parents=True, exist_ok=True)
    work_dir = Path(tempfile.mkdtemp(prefix=".analytics-", dir=path.parent))
    # Same file name as the published file: DuckDB views refer to the database by that name.
    build_path = work_dir / path.name
    try:
        data = extract()
        started_at = run.started_at.astimezone(UTC).replace(tzinfo=None)
        data["refresh"] = [(started_at, settings.TIME_ZONE)]
        run.sales_count = len(data["sales"])
        run.agent_count = len(data["agents"])
        run.car_count = len(data["cars"])
        if demo_bad_record:
            if not data["sales"]:
                raise PipelineError("The demo needs at least one sale to duplicate.")
            data["sales"] = [*data["sales"], data["sales"][0]]
        load_raw(build_path, data)
        run_dbt(build_path, work_dir)
        if demo_bad_record:
            raise PipelineError("The duplicated sale was not caught by the data tests.")
        tables = publish_metadata(build_path, run)
        os.replace(build_path, path)
    except Exception as error:
        run.succeeded = False
        run.message = str(error)
        run.finished_at = timezone.now()
        run.save()
        if not demo_bad_record:
            sentry_sdk.capture_exception(error)  # does nothing without SENTRY_DSN
        raise
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    run.succeeded = True
    run.finished_at = timezone.now()
    run.save()
    return RefreshResult(
        db_path=path,
        refreshed_at=run.started_at.strftime("%Y-%m-%d %H:%M:%S"),
        tables=tables,
    )
