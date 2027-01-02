"""Stricter car details: a VIN of 17 letters and numbers, a year from 1981 to next year, and a price
above zero.

Every saved car is checked first, with nothing changed. A demo VIN (DEMO and 13 digits) is
converted to the new form, DEM0 and the same 13 digits. Any other car that breaks a rule stops the
update with a list of those cars, and the whole migration is rolled back.

The newest year is next year in Manila time, on the day the migration runs. It is checked here once,
for the saved cars. No database rule is added for it, because it moves every year.

The rules here are a copy, not an import from models.py, so this migration never changes when the
models change.
"""

import re
from zoneinfo import ZoneInfo

from django.db import migrations, models
from django.utils import timezone

OLDEST_YEAR = 1981
DEMO_VIN = re.compile(r"^DEMO[0-9]{13}$")
VIN_SHAPE = re.compile(r"^[A-HJ-NPR-Z0-9]{17}\Z")


def _vin_problem(vin):
    if vin != vin.upper():
        return "VIN has lower-case letters"
    if len(vin) != 17:
        return f"VIN has {len(vin)} characters, not 17"
    if any(letter in vin for letter in "IOQ"):
        return "VIN contains I, O or Q"
    if not VIN_SHAPE.match(vin):
        return "VIN has spaces or symbols"
    return ""


def check_and_convert_vins(apps, schema_editor):
    Car = apps.get_model("dealership", "Car")
    cars = list(Car.objects.order_by("pk").values("pk", "vin", "make", "model", "year", "price"))
    taken = {car["vin"] for car in cars}
    newest_year = timezone.localdate(timezone=ZoneInfo("Asia/Manila")).year + 1
    problems = []
    converted = {}
    for car in cars:
        vin = car["vin"]
        issues = []
        if DEMO_VIN.match(vin):
            target = "DEM0" + vin[4:]
            if target in taken:
                issues.append(f"its VIN would become {target}, which another car already has")
        else:
            target = vin
            issue = _vin_problem(vin)
            if issue:
                issues.append(issue)
        if car["year"] < OLDEST_YEAR:
            issues.append(f"year {car['year']} is before {OLDEST_YEAR}")
        if car["year"] > newest_year:
            issues.append(f"year {car['year']} is after {newest_year}, the newest year allowed")
        if car["price"] <= 0:
            issues.append("price must be above zero")
        if issues:
            problems.append(
                f"- Car {car['pk']} ({car['year']} {car['make']} {car['model']}, "
                f"VIN {vin}): {'; '.join(issues)}"
            )
        elif target != vin:
            converted[car["pk"]] = target

    if problems:
        raise RuntimeError(
            "Migration 0006 stopped and changed nothing. These cars break the new car rules. "
            "Correct each car, then run the update again:\n" + "\n".join(problems)
        )

    for pk, target in converted.items():
        Car.objects.filter(pk=pk).update(vin=target)
    if schema_editor.connection.vendor == "postgresql":
        # Any deferred foreign-key checks from the VIN updates run now. Otherwise the ALTER TABLE
        # steps that follow, in this same transaction, can fail with pending trigger events.
        schema_editor.execute("SET CONSTRAINTS ALL IMMEDIATE")


class Migration(migrations.Migration):
    dependencies = [
        ("dealership", "0005_reservation"),
    ]

    operations = [
        migrations.RunPython(check_and_convert_vins, migrations.RunPython.noop),
        migrations.RemoveConstraint(
            model_name="car",
            name="car_price_non_negative",
        ),
        migrations.AddConstraint(
            model_name="car",
            constraint=models.CheckConstraint(
                condition=models.Q(("price__gt", 0)), name="car_price_positive"
            ),
        ),
        migrations.AddConstraint(
            model_name="car",
            constraint=models.CheckConstraint(
                condition=models.Q(("year__gte", 1981)), name="car_year_from_1981"
            ),
        ),
        migrations.AddConstraint(
            model_name="car",
            constraint=models.CheckConstraint(
                condition=models.Q(("vin__regex", r"^[A-HJ-NPR-Z0-9]{17}\Z")),
                name="car_vin_format",
            ),
        ),
    ]
