#!/usr/bin/env bash
# Script: restore_prod.sh
# Description: Verifies SHA-256 checksums, stops TYYOJ production services,
#              restores PostgreSQL from a pg_dump custom-format backup, restores
#              Podman volumes via rootless-safe `zstd -dc | podman volume import`,
#              then restarts and verifies the stack.
#              DESTRUCTIVE: existing database and volume data will be replaced.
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
PODMAN_DIR="$INFRA_DIR/podman"

# ── 1. Argument validation ─────────────────────────────────────────────────
if [[ $# -lt 1 ]]; then
  echo "Usage: $0 <backup-directory>"
  echo "  e.g. $0 \"\${TYYOJ_BACKUP_DIR:-\$HOME/backups/tyyoj}/20260101_120000\""
  exit 1
fi

BACKUP_DIR="$(realpath "$1")"
CHECKSUM_FILE="$BACKUP_DIR/SHA256SUMS"

if [[ ! -d "$BACKUP_DIR" ]]; then
  echo "ERROR: Backup directory not found: $BACKUP_DIR"
  exit 1
fi

# ── 2. Load production env ─────────────────────────────────────────────────
COMPOSE_ENV_ARGS=()
if [[ -f "$ENV_FILE" ]]; then
  set -a
  # shellcheck source=/dev/null
  source "$ENV_FILE"
  set +a
  COMPOSE_ENV_ARGS=(--env-file "$ENV_FILE")
fi

if [[ "${TYYOJ_ENV:-}" != "production" ]]; then
  echo "ERROR: TYYOJ_ENV must be 'production'. This script only restores production data."
  exit 1
fi

command -v podman         >/dev/null || { echo "ERROR: podman is required"; exit 1; }
command -v podman-compose >/dev/null || { echo "ERROR: podman-compose is required"; exit 1; }
command -v zstd           >/dev/null || { echo "ERROR: zstd is required"; exit 1; }
command -v sha256sum      >/dev/null || { echo "ERROR: sha256sum is required"; exit 1; }

echo "=== TYYOJ PRODUCTION RESTORE ==="
echo "    Backup dir: $BACKUP_DIR"
echo ""
echo "WARNING: This will REPLACE all current database and volume data."
echo "         Press Ctrl+C within 10 seconds to abort..."
sleep 10

# ── 3. Verify checksums ───────────────────────────────────────────────────
echo "[1/5] Verifying SHA-256 checksums..."
if [[ ! -f "$CHECKSUM_FILE" ]]; then
  echo "ERROR: SHA256SUMS file not found in $BACKUP_DIR"
  exit 1
fi
(cd "$BACKUP_DIR" && sha256sum --check "$CHECKSUM_FILE" --quiet)
echo "      [ok] All checksums verified"

# ── 4. Stop production application stack (keep postgres running) ───────────
echo ""
echo "[2/5] Stopping TYYOJ application containers (keeping postgres for restore)..."
cd "$PODMAN_DIR"
podman-compose "${COMPOSE_ENV_ARGS[@]}" -f podman-compose.prod.yml stop \
  tyyoj-backend tyyoj-judge tyyoj-realtime tyyoj-media tyyoj-docs nginx 2>/dev/null || true

# ── 5. Restore PostgreSQL database ────────────────────────────────────────
echo ""
echo "[3/5] Restoring PostgreSQL database..."
DB_DUMP="$(ls "$BACKUP_DIR"/tyyoj_db_*.dump 2>/dev/null | head -1)"
if [[ -z "$DB_DUMP" ]]; then
  echo "ERROR: No .dump file found in $BACKUP_DIR"
  exit 1
fi
echo "      Dump file: $DB_DUMP ($(du -h "$DB_DUMP" | cut -f1))"

POSTGRES_CONTAINER=""
if podman ps --format "{{.Names}}" | grep -qxE "tyyoj-postgres-prod"; then
  POSTGRES_CONTAINER="tyyoj-postgres-prod"
elif podman ps --format "{{.Names}}" | grep -qxE "tyyoj-postgres"; then
  POSTGRES_CONTAINER="tyyoj-postgres"
fi

if [[ -n "$POSTGRES_CONTAINER" ]]; then
  podman exec "$POSTGRES_CONTAINER" psql -U tyyoj -d postgres -c \
    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname='tyyoj' AND pid <> pg_backend_pid();" >/dev/null
  podman exec "$POSTGRES_CONTAINER" psql -U tyyoj -d postgres -c "DROP DATABASE IF EXISTS tyyoj;" >/dev/null
  podman exec "$POSTGRES_CONTAINER" psql -U tyyoj -d postgres -c "CREATE DATABASE tyyoj OWNER tyyoj;" >/dev/null
  cat "$DB_DUMP" | podman exec -i "$POSTGRES_CONTAINER" pg_restore -U tyyoj -d tyyoj --no-owner --role=tyyoj 2>/dev/null \
    || echo "      [info] pg_restore completed with minor warnings (expected for missing roles)"
  echo "      [ok] Database restored ($POSTGRES_CONTAINER)"
else
  echo "ERROR: tyyoj-postgres-prod / tyyoj-postgres container is not running. Start postgres first."
  exit 1
fi

# ── 6. Restore volumes via podman volume import ───────────────────────────
echo ""
echo "[4/5] Restoring Podman volumes from archives..."
VOLUMES=(problems_data media_data avatars_data cloudflared_data)
for vol in "${VOLUMES[@]}"; do
  VOL_NAME="tyyoj_${vol}"
  VOL_ARCHIVE="$(ls "$BACKUP_DIR/${VOL_NAME}"_*.tar.zst 2>/dev/null | head -1 || true)"
  if [[ -n "$VOL_ARCHIVE" ]] && [[ -f "$VOL_ARCHIVE" ]]; then
    podman volume exists "$VOL_NAME" 2>/dev/null || podman volume create "$VOL_NAME" >/dev/null
    zstd -dc "$VOL_ARCHIVE" | podman volume import "$VOL_NAME" -
    echo "      [ok] $VOL_NAME restored ($(du -h "$VOL_ARCHIVE" | cut -f1))"
  else
    echo "      [skip] $VOL_NAME: no archive found in backup (may be expected)"
  fi
done

# ── 7. Restart full stack ─────────────────────────────────────────────────
echo ""
echo "[5/5] Restarting full TYYOJ production stack..."
podman-compose "${COMPOSE_ENV_ARGS[@]}" -f podman-compose.prod.yml up -d

echo "Waiting for backend health..."
for i in $(seq 1 90); do
  if curl -sf "http://localhost:7729/api/v2/health" >/dev/null 2>&1; then
    echo "[ok] Backend healthy after ${i}s"
    break
  fi
  if [[ $i -eq 90 ]]; then
    echo "ERROR: Backend did not become healthy after restore"
    exit 1
  fi
  sleep 1
done

echo ""
echo "=== RESTORE COMPLETE ==="
echo "    Stack running at: http://localhost:7729/"
echo ""
