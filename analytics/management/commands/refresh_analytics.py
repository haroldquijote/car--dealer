from django.core.management.base import BaseCommand, CommandError

from analytics.etl import PipelineError, refresh_warehouse


class Command(BaseCommand):
    help = "Run the reporting pipeline: extract, build and test with dbt, publish."

    def add_arguments(self, parser):
        parser.add_argument(
            "--db-path",
            default=None,
            help="Optional path to the DuckDB file (defaults to settings.ANALYTICS_DB_PATH).",
        )
        parser.add_argument(
            "--demo-bad-record",
            action="store_true",
            help="Duplicate a sale in the temporary copy to show the tests blocking publication.",
        )

    def handle(self, *args, **options):
        try:
            result = refresh_warehouse(
                db_path=options["db_path"], demo_bad_record=options["demo_bad_record"]
            )
        except PipelineError as error:
            raise CommandError(
                f"Nothing was published; the previous reports are unchanged.\n{error}"
            ) from error
        tables = ", ".join(f"{name}={count}" for name, count in result.tables.items())
        self.stdout.write(
            self.style.SUCCESS(f"Refreshed analytics warehouse at {result.db_path}: {tables}")
        )
