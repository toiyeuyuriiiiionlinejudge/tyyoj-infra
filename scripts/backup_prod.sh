#!/usr/bin/env bash
# Script: backup_prod.sh
# Description: Creates timestamped, compressed, checksummed backups of the TYYOJ
#              production PostgreSQL database (pg_dump -Fc) and all persistent
#              Podman volumes using rootless-safe `podman volume export | zstd`.
#              Applies a 7-day retention policy, removing older backups automatically.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT_INFRA_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd)"
if [[ -n "${TYYOJ_ROOT:-}" ]]; then
  TYYOJ_ROOT="$(cd -- "$TYYOJ_ROOT" && pwd)"
  INFRA_DIR="${TYYOJ_INFRA_DIR:-$TYYOJ_ROOT/tyyoj-infra}"
else
  INFRA_DIR="${TYYOJ_INFRA_DIR:-$SCRIPT_INFRA_DIR}"
  TYYOJ_ROOT="$(cd -- "$INFRA_DIR/.." && pwd)"
fi
ENV_FILE="$INFRA_DIR/.env.production"

# ── Configuration ──────────────────────────────────────────────────────────
BACKUP_BASE="${TYYOJ_BACKUP_DIR:-$HOME/backups/tyyoj}"
RETENTION_DAYS="${TYYOJ_BACKUP_RETENTION_DAYS:-7}"
TIMESTAMP="$(date +%Y%m%d_%H%M%S)"
BACKUP_DIR="$BACKUP_BASE/$TIMESTAMP"
CHECKSUM_FILE="$BACKUP_DIR/SHA256SUMS"

# ── Load production env if available ──────────────────────────────────────
if [[ -f "$ENV_FILE" ]]; then
  set -a
  # shellcheck source=/dev/null
  source "$ENV_FILE"
  set +a
fi

command -v podman    >/dev/null || { echo "ERROR: podman is required"; exit 1; }
command -v zstd      >/dev/null || { echo "ERROR: zstd is required"; exit 1; }
command -v sha256sum >/dev/null || { echo "ERROR: sha256sum is required"; exit 1; }

echo "=== TYYOJ PRODUCTION BACKUP ==="
echo "    Timestamp : $TIMESTAMP"
echo "    Backup dir: $BACKUP_DIR"
echo "    Retention : ${RETENTION_DAYS} days"

mkdir -p "$BACKUP_DIR"

# ── 1. PostgreSQL custom-format dump ──────────────────────────────────────
DB_BACKUP="$BACKUP_DIR/tyyoj_db_${TIMESTAMP}.dump"
echo ""
echo "[1/3] Dumping PostgreSQL database..."
CONTAINER=""
if podman ps --format "{{.Names}}" | grep -qxE "tyyoj-postgres-prod"; then
  CONTAINER="tyyoj-postgres-prod"
elif podman ps --format "{{.Names}}" | grep -qxE "tyyoj-postgres"; then
  CONTAINER="tyyoj-postgres"
fi

if [[ -n "$CONTAINER" ]]; then
  podman exec "$CONTAINER" pg_dump -U tyyoj -Fc -d tyyoj > "$DB_BACKUP"
  echo "      [ok] DB dump ($CONTAINER): $(du -h "$DB_BACKUP" | cut -f1)"
else
  echo "      [warn] Container tyyoj-postgres-prod/tyyoj-postgres not running; using host pg_dump"
  pg_dump -U tyyoj -h localhost -Fc -d tyyoj > "$DB_BACKUP"
  echo "      [ok] Host DB dump: $(du -h "$DB_BACKUP" | cut -f1)"
fi

# ── 2. Volume archives (rootless-safe podman volume export + zstd) ────────
echo ""
echo "[2/3] Archiving Podman volumes..."
VOLUMES=(pg_data redis_data problems_data media_data avatars_data cloudflared_data)
for vol in "${VOLUMES[@]}"; do
  VOL_NAME="tyyoj_${vol}"
  VOL_ARCHIVE="$BACKUP_DIR/${VOL_NAME}_${TIMESTAMP}.tar.zst"
  if podman volume exists "$VOL_NAME" 2>/dev/null; then
    podman volume export "$VOL_NAME" | zstd -T0 -3 > "$VOL_ARCHIVE"
    echo "      [ok] $VOL_NAME: $(du -h "$VOL_ARCHIVE" | cut -f1)"
  else
    echo "      [skip] Volume $VOL_NAME does not exist"
  fi
done

# ── 3. SHA-256 checksums ───────────────────────────────────────────────────
echo ""
echo "[3/3] Computing SHA-256 checksums..."
(cd "$BACKUP_DIR" && sha256sum ./*.dump ./*.tar.zst 2>/dev/null > "$CHECKSUM_FILE")
echo "      [ok] $CHECKSUM_FILE"
cat "$CHECKSUM_FILE"

# ── 4. Retention rotation ─────────────────────────────────────────────────
echo ""
echo "[cleanup] Removing backups older than ${RETENTION_DAYS} days from $BACKUP_BASE..."
find "$BACKUP_BASE" -maxdepth 1 -mindepth 1 -type d -mtime "+${RETENTION_DAYS}" \
  -exec echo "  Removing: {}" \; -exec rm -rf {} +

# ── 5. Summary ────────────────────────────────────────────────────────────
echo ""
TOTAL_SIZE="$(du -sh "$BACKUP_DIR" | cut -f1)"
echo "=== BACKUP COMPLETE ==="
echo "    Location  : $BACKUP_DIR"
echo "    Total size: $TOTAL_SIZE"
echo "    Checksums : $CHECKSUM_FILE"
echo ""
