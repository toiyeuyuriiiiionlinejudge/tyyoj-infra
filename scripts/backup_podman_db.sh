#!/usr/bin/env bash
# Script: backup_podman_db.sh
# Description: Dumps compressed PostgreSQL backups from the TYYOJ Podman DB container or host.
set -e

BACKUP_DIR="$HOME/backups/tyyoj"
mkdir -p "$BACKUP_DIR"
TIMESTAMP="$(date +%Y%m%d_%H%M%S)"
BACKUP_FILE="$BACKUP_DIR/tyyoj_db_backup_${TIMESTAMP}.sql.gz"

echo "=== TYYOJ PODMAN DATABASE BACKUP ==="
echo "Dumping database from container 'tyyoj-postgres'..."

if podman ps --format "{{.Names}}" | grep -q "tyyoj-postgres"; then
    podman exec -t tyyoj-postgres pg_dump -U tyyoj -d tyyoj | gzip > "$BACKUP_FILE"
    echo "SUCCESS: Database backup saved to $BACKUP_FILE ($(du -h "$BACKUP_FILE" | cut -f1))"
else
    # Fallback to local host PostgreSQL if running dev mode
    echo "Container tyyoj-postgres not active, backing up local PostgreSQL..."
    pg_dump -U tyyoj -h localhost -d tyyoj | gzip > "$BACKUP_FILE"
    echo "SUCCESS: Host database backup saved to $BACKUP_FILE ($(du -h "$BACKUP_FILE" | cut -f1))"
fi
