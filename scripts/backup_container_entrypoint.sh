#!/usr/bin/env bash
# Least-privilege backup container entrypoint (`tyyoj-backup-prod`).
# - Scheduled daily at 03:00 (TZ=Asia/Ho_Chi_Minh, UTC+7)
# - Supports immediate one-shot execution via `/usr/local/bin/tyyoj-backup-now` or `--now`
# - Produces output 100% compatible with `restore_prod.sh --verify-only <backup_dir>`
set -euo pipefail
umask 077

export TZ="${TZ:-Asia/Ho_Chi_Minh}"
BACKUP_BASE="${TYYOJ_BACKUP_DIR:-/backups}"
SOURCE_ROOT="${TYYOJ_BACKUP_SOURCE_DIR:-/source}"
RETENTION_DAYS="${TYYOJ_BACKUP_RETENTION_DAYS:-7}"
PGHOST="${PGHOST:-postgres}"
PGPORT="${PGPORT:-5432}"
PGUSER="${PGUSER:-tyyoj}"
PGDATABASE="${PGDATABASE:-tyyoj}"
VOLUMES=(pg_data redis_data problems_data media_data avatars_data cloudflared_data)

log() {
  printf '[tyyoj-backup %s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S %z')" "$*"
}

archive_volume() {
  local vol="$1"
  local out_file="$2"
  local src_dir="$SOURCE_ROOT/$vol"
  if [[ ! -d "$src_dir" ]]; then
    echo "ERROR: Missing read-only source volume mount: $src_dir" >&2
    return 1
  fi
  local tar_rc=0
  local tar_err="/tmp/tyyoj_tar_err.$$"
  # GNU tar exits 1 when a live file (e.g. WAL/RDB) changes mid-read; exit >= 2 is a real error.
  tar --warning=no-file-changed -C "$src_dir" -cf - . 2>"$tar_err" | zstd -T0 -3 -q > "$out_file" || tar_rc=${PIPESTATUS[0]}
  if [[ "$tar_rc" -gt 1 ]]; then
    cat "$tar_err" >&2 || true
    rm -f "$tar_err"
    echo "ERROR: tar failed for volume $vol (rc=$tar_rc)" >&2
    return "$tar_rc"
  fi
  rm -f "$tar_err"
}

run_backup() {
  [[ "$RETENTION_DAYS" =~ ^[0-9]+$ ]] || { echo "ERROR: Invalid TYYOJ_BACKUP_RETENTION_DAYS=$RETENTION_DAYS" >&2; return 1; }
  local pg_pw="${TYYOJ_PG_PASSWORD:-${PGPASSWORD:-}}"
  if [[ -z "$pg_pw" ]]; then
    echo "ERROR: TYYOJ_PG_PASSWORD is unset; cannot authenticate to ${PGHOST}:${PGPORT}" >&2
    return 1
  fi

  mkdir -p -- "$BACKUP_BASE"
  local stamp backup_dir pending dump
  stamp="$(date +%Y%m%d_%H%M%S)"
  backup_dir="$BACKUP_BASE/$stamp"
  if [[ -e "$backup_dir" ]]; then
    echo "ERROR: Backup already exists at $backup_dir" >&2
    return 1
  fi

  local i
  for i in $(seq 1 30); do
    if pg_isready -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -d "$PGDATABASE" -q 2>/dev/null; then
      break
    fi
    if [[ "$i" -eq 30 ]]; then
      echo "ERROR: PostgreSQL at ${PGHOST}:${PGPORT} is not ready" >&2
      return 1
    fi
    sleep 1
  done

  pending="$(mktemp -d -- "$BACKUP_BASE/.pending.XXXXXXXX")"
  trap 'rm -rf -- "${pending:-}"' RETURN

  log "Dumping PostgreSQL (${PGHOST}:${PGPORT}/${PGDATABASE})..."
  dump="$pending/tyyoj_db_${stamp}.dump"
  PGPASSWORD="$pg_pw" pg_dump -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -Fc -d "$PGDATABASE" > "$dump"
  pg_restore --list "$dump" </dev/null >/dev/null

  local vol
  for vol in "${VOLUMES[@]}"; do
    log "Archiving read-only volume ${vol}..."
    archive_volume "$vol" "$pending/tyyoj_${vol}_${stamp}.tar.zst"
  done

  (
    cd -- "$pending"
    sha256sum ./*.dump ./*.tar.zst > SHA256SUMS
    sha256sum -c --strict SHA256SUMS >/dev/null
  )
  mv -T -- "$pending" "$backup_dir"
  pending=""
  log "Backup complete at $backup_dir"

  # Prune expired timestamped backups while never touching unrelated or pending directories.
  # Uses POSIX glob pattern compatible with both GNU find and BusyBox find.
  find "$BACKUP_BASE" -mindepth 1 -maxdepth 1 -type d \
    -name '[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]_[0-9][0-9][0-9][0-9][0-9][0-9]' \
    -mtime "+$RETENTION_DAYS" -print0 |
  while IFS= read -r -d '' old; do
    if [[ -f "$old/SHA256SUMS" && -f "$old/tyyoj_db_${old##*/}.dump" ]]; then
      log "Pruning expired backup $old (retention=${RETENTION_DAYS}d)"
      rm -rf -- "$old"
    fi
  done
}

SCHEDULE_HOUR="${TYYOJ_BACKUP_SCHEDULE_HOUR:-3}"
SCHEDULE_MINUTE="${TYYOJ_BACKUP_SCHEDULE_MINUTE:-0}"

seconds_until_next_schedule() {
  [[ "$SCHEDULE_HOUR" =~ ^[0-9]+$ ]] && (( SCHEDULE_HOUR >= 0 && SCHEDULE_HOUR <= 23 )) || SCHEDULE_HOUR=3
  [[ "$SCHEDULE_MINUTE" =~ ^[0-9]+$ ]] && (( SCHEDULE_MINUTE >= 0 && SCHEDULE_MINUTE <= 59 )) || SCHEDULE_MINUTE=0
  local hh_mm now_epoch target_epoch
  printf -v hh_mm '%02d:%02d:00' "$SCHEDULE_HOUR" "$SCHEDULE_MINUTE"
  now_epoch="$(date +%s)"
  target_epoch="$(date -d "today ${hh_mm}" +%s)"
  if [[ "$target_epoch" -le "$now_epoch" ]]; then
    target_epoch="$(date -d "tomorrow ${hh_mm}" +%s)"
  fi
  echo $(( target_epoch - now_epoch ))
}

case "${0##*/}:${1:-}" in
  tyyoj-backup-now:*|*:--now|*:run-now)
    run_backup
    exit 0
    ;;
esac

_stop_daemon=0
_sleep_pid=""
_handle_term() {
  _stop_daemon=1
  if [[ -n "${_sleep_pid:-}" ]]; then
    kill -TERM "$_sleep_pid" 2>/dev/null || true
  fi
}
trap _handle_term TERM INT

printf -v _sched_fmt '%02d:%02d' "$SCHEDULE_HOUR" "$SCHEDULE_MINUTE"
log "Backup daemon started (TZ=$TZ, schedule=${_sched_fmt} daily, retention=${RETENTION_DAYS}d, dest=$BACKUP_BASE)"
case "${BACKUP_ON_START:-false}" in
  true|TRUE|1|yes|YES)
    run_backup || log "WARNING: initial BACKUP_ON_START backup failed"
    ;;
esac

while [[ "$_stop_daemon" -eq 0 ]]; do
  wait_secs="$(seconds_until_next_schedule)"
  log "Next scheduled backup in ${wait_secs}s (at ${_sched_fmt} $TZ)"
  sleep "$wait_secs" &
  _sleep_pid=$!
  wait "$_sleep_pid" 2>/dev/null || true
  _sleep_pid=""
  [[ "$_stop_daemon" -eq 0 ]] || break
  run_backup || log "ERROR: scheduled backup failed; will retry at next ${_sched_fmt} $TZ"
done

log "Backup daemon exiting cleanly."
