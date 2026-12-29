#!/usr/bin/env bash
set -euo pipefail

if [ "$#" -lt 1 ]; then
  echo "Usage: $0 <db-backup.dump> [media-backup.tar.gz]" >&2
  exit 1
fi

DB_DUMP="$1"
MEDIA_ARCHIVE="${2:-}"

if [ ! -f "$DB_DUMP" ]; then
  echo "Database backup not found: $DB_DUMP" >&2
  exit 1
fi
if [ -n "$MEDIA_ARCHIVE" ] && [ ! -f "$MEDIA_ARCHIVE" ]; then
  echo "Media backup not found: $MEDIA_ARCHIVE" >&2
  exit 1
fi

echo "Stopping web..."
docker compose stop web

echo "Restoring database from $DB_DUMP"
docker compose exec -T db sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists --no-owner' < "$DB_DUMP"

if [ -n "$MEDIA_ARCHIVE" ]; then
  echo "Restoring media from $MEDIA_ARCHIVE"
  docker compose run --rm --no-deps -T --entrypoint sh web -c 'tar xzf - -C /app' < "$MEDIA_ARCHIVE"
fi

echo "Starting web..."
docker compose start web

echo "Restore complete. Refresh reports with: docker compose exec web python manage.py refresh_analytics"
