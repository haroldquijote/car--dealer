import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

import duckdb
import pandas as pd
from django.conf import settings
from django.db.models import Count, Sum
from django.utils import timezone

from dealership.models import Agent, Car, Sale

SALES_COLUMNS = [
    "sale_id",
    "sold_at",
    "sold_date",
    "sold_month",
    "car_id",
    "vin",
    "make",
    "model",
    "year",
    "color",
    "list_price",
    "sale_price",
    "discount_amount",
    "discount_pct",
    "customer_id",
    "customer_name",
    "agent_id",
    "agent_name",
    "manager_id",
    "manager_name",
]


@dataclass(frozen=True)
class RefreshResult:
    db_path: Path
    refreshed_at: str
    tables: dict[str, int]


def extract_sales():
    rows = list(
        Sale.objects.order_by("sold_at", "id").values(
            "id",
            "sold_at",
            "car_id",
            "car__vin",
            "car__make",
            "car__model",
            "car__year",
            "car__color",
            "car__price",
            "sale_price",
            "customer_id",
            "customer__name",
            "agent_id",
            "agent__name",
            "agent__manager",
            "agent__manager__name",
        )
    )
    sales = pd.DataFrame.from_records(
        rows,
        columns=[
            "id",
            "sold_at",
            "car_id",
            "car__vin",
            "car__make",
            "car__model",
            "car__year",
            "car__color",
            "car__price",
            "sale_price",
            "customer_id",
            "customer__name",
            "agent_id",
            "agent__name",
            "agent__manager",
            "agent__manager__name",
        ],
    ).rename(
        columns={
            "id": "sale_id",
            "car__vin": "vin",
            "car__make": "make",
            "car__model": "model",
            "car__year": "year",
            "car__color": "color",
            "car__price": "list_price",
            "customer__name": "customer_name",
            "agent__name": "agent_name",
            "agent__manager": "manager_id",
            "agent__manager__name": "manager_name",
        }
    )
    for column in ("sale_id", "car_id", "year", "customer_id", "agent_id", "manager_id"):
        sales[column] = sales[column].astype("int64")
    for column in ("list_price", "sale_price"):
        sales[column] = sales[column].astype("float64")

    sold_at = pd.to_datetime(sales["sold_at"], utc=True)
    sales["sold_at"] = sold_at.dt.strftime("%Y-%m-%d %H:%M:%S")
    sales["sold_date"] = sold_at.dt.strftime("%Y-%m-%d")
    sales["sold_month"] = sold_at.dt.strftime("%Y-%m")
    sales["discount_amount"] = (sales["list_price"] - sales["sale_price"]).round(2)
    safe_list_price = sales["list_price"].where(sales["list_price"] > 0)
    sales["discount_pct"] = (sales["discount_amount"] / safe_list_price * 100).fillna(0.0).round(2)
    return sales[SALES_COLUMNS]


def extract_agents():
    rows = list(
        Agent.objects.annotate(customer_count=Count("customers")).values(
            "id",
            "name",
            "manager__name",
            "is_active",
            "customer_count",
        )
    )
    agents = pd.DataFrame.from_records(
        rows,
        columns=["id", "name", "manager__name", "is_active", "customer_count"],
    ).rename(
        columns={
            "id": "agent_id",
            "name": "agent_name",
            "manager__name": "manager_name",
        }
    )
    agents["agent_id"] = agents["agent_id"].astype("int64")
    agents["customer_count"] = agents["customer_count"].astype("int64")
    agents["is_active"] = agents["is_active"].astype(bool)
    return agents


def build_monthly_sales(sales):
    columns = ["sold_month", "units_sold", "revenue", "avg_sale_price", "avg_discount_pct"]
    if sales.empty:
        return pd.DataFrame(columns=columns)
    monthly = (
        sales.groupby("sold_month", as_index=False)
        .agg(
            units_sold=("sale_id", "count"),
            revenue=("sale_price", "sum"),
            avg_sale_price=("sale_price", "mean"),
            avg_discount_pct=("discount_pct", "mean"),
        )
        .sort_values("sold_month")
        .reset_index(drop=True)
    )
    monthly["revenue"] = monthly["revenue"].round(2)
    monthly["avg_sale_price"] = monthly["avg_sale_price"].round(2)
    monthly["avg_discount_pct"] = monthly["avg_discount_pct"].round(2)
    return monthly[columns]


def build_sales_by_make(sales):
    columns = ["make", "units_sold", "revenue", "avg_sale_price"]
    if sales.empty:
        return pd.DataFrame(columns=columns)
    by_make = (
        sales.groupby("make", as_index=False)
        .agg(
            units_sold=("sale_id", "count"),
            revenue=("sale_price", "sum"),
            avg_sale_price=("sale_price", "mean"),
        )
        .sort_values(["revenue", "make"], ascending=[False, True])
        .reset_index(drop=True)
    )
    by_make["revenue"] = by_make["revenue"].round(2)
    by_make["avg_sale_price"] = by_make["avg_sale_price"].round(2)
    return by_make[columns]


def build_agent_performance(sales, agents):
    columns = [
        "agent_id",
        "agent_name",
        "manager_name",
        "is_active",
        "customer_count",
        "sales_count",
        "revenue",
        "avg_sale_price",
        "avg_discount_pct",
    ]
    if sales.empty:
        summary = pd.DataFrame(
            {
                "agent_id": pd.Series(dtype="int64"),
                "sales_count": pd.Series(dtype="int64"),
                "revenue": pd.Series(dtype="float64"),
                "avg_sale_price": pd.Series(dtype="float64"),
                "avg_discount_pct": pd.Series(dtype="float64"),
            }
        )
    else:
        summary = sales.groupby("agent_id", as_index=False).agg(
            sales_count=("sale_id", "count"),
            revenue=("sale_price", "sum"),
            avg_sale_price=("sale_price", "mean"),
            avg_discount_pct=("discount_pct", "mean"),
        )
    performance = agents.merge(summary, on="agent_id", how="left")
    performance["sales_count"] = performance["sales_count"].fillna(0).astype("int64")
    performance["customer_count"] = performance["customer_count"].fillna(0).astype("int64")
    for column in ("revenue", "avg_sale_price", "avg_discount_pct"):
        performance[column] = performance[column].fillna(0.0).astype("float64").round(2)
    performance = performance.sort_values(
        ["revenue", "agent_name"], ascending=[False, True]
    ).reset_index(drop=True)
    return performance[columns]


def build_inventory_summary():
    rows = {
        row["status"]: row
        for row in Car.objects.values("status").annotate(
            units=Count("id"), total_value=Sum("price")
        )
    }
    records = []
    for status in Car.Status.values:
        row = rows.get(status)
        records.append(
            {
                "status": status,
                "status_label": Car.Status(status).label,
                "units": int(row["units"]) if row else 0,
                "total_value": float(row["total_value"] or 0) if row else 0.0,
            }
        )
    return pd.DataFrame.from_records(
        records, columns=["status", "status_label", "units", "total_value"]
    )


def refresh_warehouse(db_path=None):
    path = Path(db_path) if db_path is not None else Path(settings.ANALYTICS_DB_PATH)
    refreshed_at = timezone.now().strftime("%Y-%m-%d %H:%M:%S")

    sales = extract_sales()
    agents = extract_agents()
    tables = {
        "sales": sales,
        "monthly_sales": build_monthly_sales(sales),
        "sales_by_make": build_sales_by_make(sales),
        "agent_performance": build_agent_performance(sales, agents),
        "inventory_summary": build_inventory_summary(),
    }
    runs = pd.DataFrame.from_records(
        [
            {
                "refreshed_at": refreshed_at,
                "sales_count": int(len(sales)),
                "agent_count": int(len(agents)),
                "car_count": int(tables["inventory_summary"]["units"].sum()),
            }
        ]
    )

    path.parent.mkdir(parents=True, exist_ok=True)
    temp_dir = Path(tempfile.mkdtemp(prefix=".analytics-", dir=path.parent))
    temp_path = temp_dir / path.name
    try:
        connection = duckdb.connect(str(temp_path))
        try:
            for name, frame in tables.items():
                connection.register("frame_df", frame)
                connection.execute(f"CREATE TABLE {name} AS SELECT * FROM frame_df")
                connection.unregister("frame_df")
            connection.register("run_df", runs)
            connection.execute("CREATE TABLE etl_runs AS SELECT * FROM run_df")
            connection.unregister("run_df")
        finally:
            connection.close()
        os.replace(temp_path, path)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

    return RefreshResult(
        db_path=path,
        refreshed_at=refreshed_at,
        tables={name: int(len(frame)) for name, frame in tables.items()},
    )
