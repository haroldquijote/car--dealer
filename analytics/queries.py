from pathlib import Path

import duckdb
from django.conf import settings


def warehouse_path():
    return Path(settings.ANALYTICS_DB_PATH)


def _money(value):
    return f"{value:,.2f}"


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
        "total_revenue": _money(total_revenue),
        "units_sold": f"{units_sold:,}",
        "avg_sale_price": _money(avg_sale_price),
        "avg_discount_pct": f"{avg_discount_pct:.1f}%",
        "available_units": f"{int(available['units']):,}",
        "available_value": _money(float(available["total_value"])),
    }

    chart_data = {
        "monthly": {
            "labels": monthly["sold_month"].tolist(),
            "revenue": [float(value) for value in monthly["revenue"].tolist()],
            "units": [int(value) for value in monthly["units_sold"].tolist()],
        },
        "by_make": {
            "labels": by_make["make"].tolist(),
            "revenue": [float(value) for value in by_make["revenue"].tolist()],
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
            "revenue": _money(float(row["revenue"])),
            "avg_sale_price": _money(float(row["avg_sale_price"])),
            "avg_discount_pct": f"{float(row['avg_discount_pct']):.1f}%",
        }
        for row in agents.to_dict("records")
    ]

    last_refreshed = runs.iloc[0]["refreshed_at"] if not runs.empty else ""

    return {
        "kpis": kpis,
        "last_refreshed": last_refreshed,
        "chart_data": chart_data,
        "agent_rows": agent_rows,
    }
