#!/usr/bin/env bash
set -euo pipefail

BACKUP_DIR="${BACKUP_DIR:-backups}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"
TIMESTAMP="$(date -u +%Y%m%d-%H%M%S)"
DB_FILE="$BACKUP_DIR/db-$TIMESTAMP.dump"
MEDIA_FILE="$BACKUP_DIR/media-$TIMESTAMP.tar.gz"

mkdir -p "$BACKUP_DIR"

echo "Backing up database to $DB_FILE"
docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --format=custom' > "$DB_FILE"

echo "Backing up media to $MEDIA_FILE"
docker compose exec -T web tar czf - -C /app media > "$MEDIA_FILE"

find "$BACKUP_DIR" -type f \( -name 'db-*.dump' -o -name 'media-*.tar.gz' \) -mtime +"$RETENTION_DAYS" -delete

echo "Backup complete: $DB_FILE and $MEDIA_FILE"
