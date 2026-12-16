#!/usr/bin/env bash
# Publish a complete PostgreSQL dump and all six rootless Podman archives.
set -euo pipefail
umask 077

BACKUP_BASE="${TYYOJ_BACKUP_DIR:-$HOME/backups/tyyoj}"
RETENTION_DAYS="${TYYOJ_BACKUP_RETENTION_DAYS:-7}"
TIMESTAMP="$(date +%Y%m%d_%H%M%S)"
BACKUP_DIR="$BACKUP_BASE/$TIMESTAMP"
POSTGRES=tyyoj-postgres-prod
VOLUMES=(pg_data redis_data problems_data media_data avatars_data cloudflared_data)

[[ "$RETENTION_DAYS" =~ ^[0-9]+$ ]] || { echo "Invalid retention period" >&2; exit 1; }
[[ "$(podman container inspect --format '{{.State.Running}}' "$POSTGRES")" == true ]] || {
  echo "Production PostgreSQL must be running in $POSTGRES" >&2
  exit 1
}
for vol in "${VOLUMES[@]}"; do
  podman volume exists "tyyoj_$vol" || { echo "Missing volume tyyoj_$vol" >&2; exit 1; }
done

mkdir -p -- "$BACKUP_BASE"
[[ ! -e "$BACKUP_DIR" ]] || { echo "Backup already exists at $BACKUP_DIR" >&2; exit 1; }
pending="$(mktemp -d -- "$BACKUP_BASE/.pending.XXXXXXXX")"
trap 'rm -rf -- "$pending"' EXIT

echo "Dumping PostgreSQL from $POSTGRES..."
dump="$pending/tyyoj_db_$TIMESTAMP.dump"
podman exec "$POSTGRES" pg_dump -U tyyoj -Fc -d tyyoj > "$dump"
podman exec -i "$POSTGRES" pg_restore --list < "$dump" >/dev/null

for vol in "${VOLUMES[@]}"; do
  echo "Archiving tyyoj_$vol..."
  podman volume export "tyyoj_$vol" | zstd -T0 -3 > "$pending/tyyoj_${vol}_$TIMESTAMP.tar.zst"
done
(
  cd -- "$pending"
  sha256sum ./*.dump ./*.tar.zst > SHA256SUMS
  sha256sum -c --strict SHA256SUMS
)
mv -T -- "$pending" "$BACKUP_DIR"
trap - EXIT
echo "Backup complete at $BACKUP_DIR"

# Never prune unrelated directories or in-progress backups under a shared base.
find "$BACKUP_BASE" -regextype posix-extended -mindepth 1 -maxdepth 1 -type d \
  -regex '.*/[0-9]{8}_[0-9]{6}' -mtime "+$RETENTION_DAYS" -print0 |
while IFS= read -r -d '' old; do
  if [[ -f "$old/SHA256SUMS" && -f "$old/tyyoj_db_${old##*/}.dump" ]]; then
    echo "Removing expired backup $old"
    rm -rf -- "$old"
  fi
done
