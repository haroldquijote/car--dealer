from datetime import UTC, datetime
from pathlib import Path

import duckdb
from django.conf import settings
from django.utils import timezone

from dealership.formatting import peso, when

# Neighbours in the ring stay easy to tell apart, also with red-green colour blindness.
# Red, green and amber are left out: the site uses them for errors and car status.
BRAND_COLORS = ["#1D4ED8", "#EA580C", "#5BB8F0", "#A21CAF", "#F08CB5", "#8B3A12", "#0D9488"]
OTHER_COLOR = "#CBD5E1"


def warehouse_path():
    return Path(settings.ANALYTICS_DB_PATH)


def brand_shares(brands):
    """Each brand's share of total sales value, for the ring chart and its list.

    `brands` is (name, revenue) pairs, largest first. When there are more brands than colours,
    the smallest ones become one "Other" row.
    """
    rows = [
        {"brand": name, "revenue": revenue, "color": color}
        for (name, revenue), color in zip(brands, BRAND_COLORS, strict=False)
    ]
    if len(brands) > len(BRAND_COLORS):
        rest = brands[len(BRAND_COLORS) - 1 :]
        rows[-1] = {
            "brand": "Other",
            "revenue": sum(revenue for _, revenue in rest),
            "color": OTHER_COLOR,
        }
    total = sum(row["revenue"] for row in rows)
    for row in rows:
        row["share"] = f"{row['revenue'] / total * 100:.1f}%"
    return rows


def load_report_data():
    path = warehouse_path()
    if not path.is_file():
        return None
    connection = duckdb.connect(str(path), read_only=True)
    try:
        sales = connection.execute("SELECT * FROM sales").fetch_df()
        monthly = connection.execute("SELECT * FROM monthly_sales ORDER BY sold_month").fetch_df()
        by_make = connection.execute(
            "SELECT * FROM sales_by_make ORDER BY revenue DESC, make"
        ).fetch_df()
        agents = connection.execute(
            "SELECT * FROM agent_performance ORDER BY revenue DESC, agent_name"
        ).fetch_df()
        inventory = connection.execute("SELECT * FROM inventory_summary ORDER BY status").fetch_df()
        runs = connection.execute(
            "SELECT * FROM etl_runs ORDER BY refreshed_at DESC LIMIT 1"
        ).fetch_df()
    except duckdb.Error:
        return None
    finally:
        connection.close()

    units_sold = int(len(sales))
    if units_sold:
        total_revenue = float(sales["sale_price"].sum())
        avg_sale_price = float(sales["sale_price"].mean())
        avg_discount_pct = float(sales["discount_pct"].mean())
    else:
        total_revenue = 0.0
        avg_sale_price = 0.0
        avg_discount_pct = 0.0

    inventory_by_status = {row["status"]: row for row in inventory.to_dict("records")}
    available = inventory_by_status.get("available", {"units": 0, "total_value": 0.0})

    kpis = {
        "total_revenue": peso(total_revenue),
        "units_sold": f"{units_sold:,}",
        "avg_sale_price": peso(avg_sale_price),
        "avg_discount_pct": f"{avg_discount_pct:.1f}%",
        "available_units": f"{int(available['units']):,}",
        "available_value": peso(float(available["total_value"])),
    }

    shares = brand_shares(
        [(row["make"], float(row["revenue"])) for row in by_make.to_dict("records")]
    )

    chart_data = {
        "monthly": {
            "labels": monthly["sold_month"].tolist(),
            "revenue": [float(value) for value in monthly["revenue"].tolist()],
            "units": [int(value) for value in monthly["units_sold"].tolist()],
        },
        "by_make": {
            "labels": [row["brand"] for row in shares],
            "revenue": [row["revenue"] for row in shares],
            "colors": [row["color"] for row in shares],
        },
        "inventory": {
            "labels": inventory["status_label"].tolist(),
            "units": [int(value) for value in inventory["units"].tolist()],
            "values": [float(value) for value in inventory["total_value"].tolist()],
        },
    }

    agent_rows = [
        {
            "agent_name": row["agent_name"],
            "manager_name": row["manager_name"],
            "is_active": bool(row["is_active"]),
            "customer_count": int(row["customer_count"]),
            "sales_count": int(row["sales_count"]),
            "revenue": peso(float(row["revenue"])),
            "avg_sale_price": peso(float(row["avg_sale_price"])),
            "avg_discount_pct": f"{float(row['avg_discount_pct']):.1f}%",
        }
        for row in agents.to_dict("records")
    ]

    last_refreshed = ""
    if not runs.empty:
        # Stored as UTC text, shown in the site's time zone.
        refreshed_at = datetime.fromisoformat(runs.iloc[0]["refreshed_at"]).replace(tzinfo=UTC)
        last_refreshed = when(timezone.localtime(refreshed_at))

    return {
        "kpis": kpis,
        "last_refreshed": last_refreshed,
        "has_sales": units_sold > 0,
        "brand_shares": shares,
        "chart_data": chart_data,
        "agent_rows": agent_rows,
    }
