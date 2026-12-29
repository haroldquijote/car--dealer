from django.core.management.base import BaseCommand

from analytics.etl import refresh_warehouse


class Command(BaseCommand):
    help = "Rebuild the analytics warehouse (DuckDB) from the dealership database."

    def add_arguments(self, parser):
        parser.add_argument(
            "--db-path",
            default=None,
            help="Optional path to the DuckDB file (defaults to settings.ANALYTICS_DB_PATH).",
        )

    def handle(self, *args, **options):
        result = refresh_warehouse(db_path=options["db_path"])
        tables = ", ".join(f"{name}={count}" for name, count in result.tables.items())
        self.stdout.write(
            self.style.SUCCESS(f"Refreshed analytics warehouse at {result.db_path}: {tables}")
        )
