#!/usr/bin/env bash
# Restore drill: dump the database, restore it into a new scratch database, compare row
# counts, then drop the scratch database. The real database is only read.
#
# Run from the project directory. Uses the compose `db` service, or the server named by
# DB_HOST in .env (RDS on AWS).
set -euo pipefail

DRILL_DB="restore_drill_$(date -u +%Y%m%d%H%M%S)"

env_value() {
  if [ -f .env ]; then
    sed -n "s/^$1=//p" .env | tail -1 | tr -d '\r'
  fi
}

DB_HOST="$(env_value DB_HOST)"

pg() {
  if [ -n "$DB_HOST" ]; then
    PGHOST="$DB_HOST" \
    PGUSER="$(env_value POSTGRES_USER)" \
    PGPASSWORD="$(env_value POSTGRES_PASSWORD)" \
    PGDATABASE="$(env_value POSTGRES_DB)" \
      docker run --rm -i -e PGHOST -e PGUSER -e PGPASSWORD -e PGDATABASE \
      postgres:17-alpine sh -c "$1"
  else
    docker compose exec -T db sh -c 'export PGUSER="$POSTGRES_USER" PGDATABASE="$POSTGRES_DB"; '"$1"
  fi
}

row_counts() {
  pg "psql -v ON_ERROR_STOP=1 -At $1" <<'SQL'
select table_name || ' ' || (xpath(
         '/row/c/text()',
         query_to_xml(format('select count(*) as c from public.%I', table_name), false, true, '')
       ))[1]::text
from information_schema.tables
where table_schema = 'public' and table_type = 'BASE TABLE'
order by table_name;
SQL
}

pg "createdb $DRILL_DB" </dev/null
trap 'pg "dropdb $DRILL_DB" </dev/null' EXIT

echo "Dumping and restoring into $DRILL_DB"
pg "pg_dump --format=custom" </dev/null | pg "pg_restore -d $DRILL_DB --no-owner --exit-on-error"

source_counts="$(row_counts '')"
restored_counts="$(row_counts "-d $DRILL_DB")"

if [ -z "$source_counts" ] || [ "$source_counts" != "$restored_counts" ]; then
  echo "Restore drill FAILED. Source and restored row counts differ:" >&2
  diff <(echo "$source_counts") <(echo "$restored_counts") >&2 || true
  echo "(Records added during the drill also cause this; run it again when quiet.)" >&2
  exit 1
fi

echo "Restore drill passed: $(echo "$source_counts" | wc -l | tr -d ' ') tables match."
