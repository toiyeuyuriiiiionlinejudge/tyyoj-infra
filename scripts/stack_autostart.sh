#!/usr/bin/env bash
# Script: stack_autostart.sh
# Description: Ordered startup/shutdown entrypoint invoked by tyyoj-stack.service
#              for both hardened Podman production (.env.production) and local host/hybrid mode.
#              Strict boot order: Network/Socket -> Postgres+Redis -> Core Services -> Nginx (:7729) -> Cloudflared.
#              Never re-triggers .env owner bootstrap on initialized DBs and never wipes volumes.
set -euo pipefail

ACTION=""
ROOT_ARG=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --root-dir)
      [[ $# -ge 2 ]] || { echo "ERROR: --root-dir requires an argument" >&2; exit 1; }
      ROOT_ARG="$2"; shift 2 ;;
    --root-dir=*)
      ROOT_ARG="${1#--root-dir=}"; shift ;;
    start|stop)
      ACTION="$1"; shift ;;
    -h|--help)
      echo "Usage: $0 {start|stop} [--root-dir <path>]"
      exit 0 ;;
    *)
      echo "Usage: $0 {start|stop} [--root-dir <path>]" >&2
      exit 1 ;;
  esac
done
ACTION="${ACTION:-start}"

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT_INFRA_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd)"
normalize_abs_path() {
  python3 -c 'import os, sys; print(os.path.abspath(sys.argv[1]))' "$1"
}
if [[ -n "$ROOT_ARG" ]]; then
  TYYOJ_ROOT="$(normalize_abs_path "$ROOT_ARG")"
  INFRA_DIR="$TYYOJ_ROOT/tyyoj-infra"
elif [[ -n "${TYYOJ_ROOT:-}" ]]; then
  TYYOJ_ROOT="$(normalize_abs_path "$TYYOJ_ROOT")"
  INFRA_DIR="${TYYOJ_INFRA_DIR:-$TYYOJ_ROOT/tyyoj-infra}"
else
  INFRA_DIR="${TYYOJ_INFRA_DIR:-$SCRIPT_INFRA_DIR}"
  TYYOJ_ROOT="$(cd -- "$INFRA_DIR/.." && pwd)"
fi
PROJECT_DIR="$TYYOJ_ROOT"
PODMAN_DIR="$INFRA_DIR/podman"
ENV_FILE="$INFRA_DIR/.env.production"
MODE="${TYYOJ_AUTOSTART_MODE:-auto}"

log() {
  echo "[tyyoj-autostart] $*"
}

resolve_podman_sock() {
  if [[ -n "${TYYOJ_PODMAN_SOCK:-}" ]]; then
    echo "$TYYOJ_PODMAN_SOCK"
    return
  fi
  if [[ "$(id -u)" -eq 0 ]]; then
    echo "/run/podman/podman.sock"
  else
    echo "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/podman/podman.sock"
  fi
}

wait_for_podman_ready() {
  local sock
  sock="$(resolve_podman_sock)"
  export PODMAN_SOCK="${PODMAN_SOCK:-$sock}"
  export TYYOJ_PODMAN_SOCK="${TYYOJ_PODMAN_SOCK:-$sock}"
  export PODMAN_SOCKET_PATH="${PODMAN_SOCKET_PATH:-/run/podman/podman.sock}"

  if [[ "$(id -u)" -eq 0 ]]; then
    systemctl enable --now podman.socket >/dev/null 2>&1 || true
  else
    systemctl --user enable --now podman.socket >/dev/null 2>&1 || true
  fi

  local i
  for i in $(seq 1 30); do
    if podman info >/dev/null 2>&1; then
      return 0
    fi
    sleep 1
  done
  log "ERROR: Podman daemon/socket did not become ready within 30s ($sock)"
  return 1
}

detect_mode() {
  if [[ "$MODE" == "prod" || "$MODE" == "dev" ]]; then
    echo "$MODE"
    return
  fi
  if [[ -f "$ENV_FILE" ]]; then
    local env_val
    env_val="$(grep -E '^[[:space:]]*TYYOJ_ENV=' "$ENV_FILE" | tail -n 1 | cut -d= -f2- | tr -d "\"'[:space:]")"
    if [[ "$env_val" == "production" ]]; then
      echo "prod"
      return
    fi
  fi
  echo "dev"
}

ensure_cloudflared_if_enabled() {
  local cf_enabled="$1"
  local target_net="$2"
  local use_host_gw="$3"

  if [[ "$cf_enabled" != "t" && "$cf_enabled" != "true" && "$cf_enabled" != "1" ]]; then
    log "Cloudflared tunnel disabled in DB — skipping tyyoj-cloudflared startup."
    return 0
  fi

  if ! podman container exists tyyoj-cloudflared 2>/dev/null; then
    log "NOTE: cloudflared_config.enabled=true in DB, but container 'tyyoj-cloudflared' does not exist yet (re-save/start once in Admin -> Cloudflared)."
    return 0
  fi

  if [[ -n "$target_net" ]]; then
    podman network exists "$target_net" 2>/dev/null || podman network create "$target_net" >/dev/null 2>&1 || true
    local cur_nets
    cur_nets="$(podman inspect tyyoj-cloudflared --format '{{range $k,$v := .NetworkSettings.Networks}}{{$k}} {{end}}' 2>/dev/null || true)"
    if [[ " $cur_nets " != *" $target_net "* ]]; then
      podman network connect "$target_net" tyyoj-cloudflared >/dev/null 2>&1 || true
    fi
  fi

  podman update --restart=unless-stopped tyyoj-cloudflared >/dev/null 2>&1 || true
  local cf_state
  cf_state="$(podman inspect tyyoj-cloudflared --format '{{.State.Status}}' 2>/dev/null || echo "")"
  if [[ "$cf_state" != "running" ]]; then
    log "Starting enabled container tyyoj-cloudflared (network=$target_net, host_gw=$use_host_gw)..."
    podman start tyyoj-cloudflared >/dev/null
  else
    log "Container tyyoj-cloudflared already running."
  fi
}

start_prod() {
  source "$SCRIPT_DIR/prod_containers.sh"
  log "Starting TYYOJ hardened Podman production stack..."
  if [[ ! -f "$ENV_FILE" ]]; then
    log "ERROR: Production mode requested but $ENV_FILE is missing."
    return 1
  fi

  eval "$(python3 - "$ENV_FILE" <<'PYEOF'
import pathlib, re, shlex, sys
for line in pathlib.Path(sys.argv[1]).read_text().splitlines():
    s = line.strip()
    if not s or s.startswith("#") or "=" not in s:
        continue
    k, v = s.split("=", 1)
    k = k.strip()
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k):
        continue
    v = v.strip()
    if len(v) >= 2 and ((v[0] == '"' and v[-1] == '"') or (v[0] == "'" and v[-1] == "'")):
        v = v[1:-1]
    print(f"export {k}={shlex.quote(v)}")
PYEOF
)"

  wait_for_podman_ready
  podman network exists tyyoj-net-prod 2>/dev/null || podman network create tyyoj-net-prod >/dev/null
  podman network exists tyyoj-ide-net 2>/dev/null || podman network create --internal tyyoj-ide-net >/dev/null
  export CLOUDFLARED_NETWORK="${CLOUDFLARED_NETWORK:-tyyoj-net-prod}"
  export TYYOJ_CLOUDFLARED_NETWORK="${TYYOJ_CLOUDFLARED_NETWORK:-$CLOUDFLARED_NETWORK}"
  export TYYOJ_IDE_NETWORK="${TYYOJ_IDE_NETWORK:-tyyoj-ide-net}"
  export TYYOJ_PROD_NETWORK="${TYYOJ_PROD_NETWORK:-tyyoj-net-prod}"
  export TYYOJ_JUDGE_IMAGE="${TYYOJ_JUDGE_IMAGE:-localhost/tyyoj-judge:latest}"
  export TYYOJ_IDE_RUNNER_IMAGE="${TYYOJ_IDE_RUNNER_IMAGE:-localhost/tyyoj-ide-runner:latest}"
  export TYYOJ_HTTP_BIND="${TYYOJ_HTTP_BIND:-127.0.0.1}"
  export TYYOJ_HTTP_PORT="${TYYOJ_HTTP_PORT:-7729}"
  export TYYOJ_BRIDGE_BIND="${TYYOJ_BRIDGE_BIND:-127.0.0.1}"
  export TYYOJ_BRIDGE_PORT="${TYYOJ_BRIDGE_PORT:-9999}"
  export REDIS_PASSWORD="${REDIS_PASSWORD:-${TYYOJ_REDIS_PASSWORD:-}}"
  for vol in pg_data redis_data problems_data media_data avatars_data cloudflared_data; do
    podman volume exists "tyyoj_${vol}" 2>/dev/null || podman volume create "tyyoj_${vol}" >/dev/null
  done
  export TYYOJ_BACKUP_HOST_DIR="${TYYOJ_BACKUP_HOST_DIR:-$HOME/backups/tyyoj}"
  mkdir -p -- "$TYYOJ_BACKUP_HOST_DIR"
  chmod 700 "$TYYOJ_BACKUP_HOST_DIR" 2>/dev/null || true

  cd "$PODMAN_DIR"
  log "Stage 1: Starting PostgreSQL + Redis..."
  podman-compose --env-file "$ENV_FILE" -f podman-compose.prod.yml up -d --no-build postgres redis

  local i
  for i in $(seq 1 60); do
    if podman exec tyyoj-postgres-prod pg_isready -U tyyoj -d tyyoj -q 2>/dev/null \
      && podman exec tyyoj-redis-prod redis-cli ping 2>/dev/null | grep -q PONG; then
      break
    fi
    if [[ $i -eq 60 ]]; then
      log "ERROR: PostgreSQL/Redis did not become healthy within 60s."
      return 1
    fi
    sleep 1
  done

  # Confirm reboot safety: never wipe volumes or re-run initial owner seed once locked
  local owner_locked
  owner_locked="$(podman exec tyyoj-postgres-prod psql -U tyyoj -d tyyoj -Atc \
    "SELECT CASE WHEN EXISTS(SELECT 1 FROM misc_config WHERE key='initial_owner_bootstrapped' AND value='true') OR EXISTS(SELECT 1 FROM users WHERE admin_tier='owner') THEN '1' ELSE '0' END;" 2>/dev/null || echo '0')"
  log "Owner bootstrap lock state: $owner_locked (never overwritten on reboot)."

  log "Stage 2: Starting core services (backend reconciles managed Judges and IDE Runners)..."
  podman-compose --env-file "$ENV_FILE" -f podman-compose.prod.yml up -d --no-build tyyoj-backend tyyoj-realtime tyyoj-media tyyoj-docs tyyoj-backup

  log "Stage 3: Starting Nginx (:7729)..."
  podman-compose --env-file "$ENV_FILE" -f podman-compose.prod.yml up -d --no-build nginx
  check_prod_ports

  for c in tyyoj-postgres-prod tyyoj-redis-prod tyyoj-backend-prod tyyoj-realtime-prod tyyoj-media-prod tyyoj-docs-prod tyyoj-backup-prod tyyoj-nginx-prod; do
    podman update --restart=unless-stopped "$c" >/dev/null 2>&1 || true
  done

  for i in $(seq 1 60); do
    if curl -fsS "$(prod_http_url)/api/health" >/dev/null 2>&1; then
      break
    fi
    if [[ $i -eq 60 ]]; then
      log "ERROR: $(prod_http_url)/api/health did not become healthy within 60s."
      return 1
    fi
    sleep 1
  done

  log "Stage 4: Checking Cloudflared state..."
  local cf_enabled nginx_net
  cf_enabled="$(podman exec tyyoj-postgres-prod psql -U tyyoj -d tyyoj -Atc \
    "SELECT COALESCE(enabled, false)::text FROM cloudflared_config WHERE id = 1;" 2>/dev/null || echo 'false')"
  nginx_net="$(podman inspect tyyoj-nginx-prod --format '{{range $k,$v := .NetworkSettings.Networks}}{{$k}} {{end}}' 2>/dev/null | awk '{print $1}')"
  ensure_cloudflared_if_enabled "$cf_enabled" "${nginx_net:-tyyoj-net-prod}" "false"
  log "Production auto-startup complete."
}

stop_prod() {
  log "Stopping TYYOJ Podman production stack (preserving all data volumes)..."
  source "$SCRIPT_DIR/prod_containers.sh"
  podman stop --ignore --time 20 tyyoj-cloudflared
  stop_prod_apps
  podman stop --ignore --time 30 tyyoj-redis-prod tyyoj-postgres-prod
}

run_root_cmd() {
  if [[ "$(id -u)" -eq 0 ]]; then
    "$@"
  elif sudo -n true 2>/dev/null; then
    sudo -n "$@"
  else
    return 1
  fi
}

start_dev() {
  log "Starting TYYOJ host/hybrid stack on Port 7729..."
  wait_for_podman_ready

  local run_user
  run_user="${USER:-$(id -un)}"
  run_root_cmd mkdir -p /var/problems /var/media/avatars /var/media/backgrounds /var/cloudflared /tmp/tyyoj_uploads /tmp/tyyoj_nginx_cache || true
  run_root_cmd chown -R "${run_user}":"${run_user}" /var/problems /var/media /var/cloudflared /tmp/tyyoj_uploads /tmp/tyyoj_nginx_cache 2>/dev/null || true
  chmod 700 /var/cloudflared 2>/dev/null || true

  log "Stage 1: Waiting for PostgreSQL + Redis..."
  run_root_cmd systemctl start postgresql 2>/dev/null || true
  run_root_cmd systemctl start redis-server 2>/dev/null || true

  local i
  for i in $(seq 1 60); do
    if pg_isready -h 127.0.0.1 -p 5432 -U tyyoj -d tyyoj -q 2>/dev/null \
      && redis-cli -h 127.0.0.1 -p 6379 ping 2>/dev/null | grep -q PONG; then
      break
    fi
    if [[ $i -eq 60 ]]; then
      log "ERROR: PostgreSQL/Redis did not respond within 60s."
      return 1
    fi
    sleep 1
  done

  if ! podman image exists localhost/tyyoj-judge:latest 2>/dev/null; then
    log "Building missing localhost/tyyoj-judge:latest image..."
    podman build -f "$PODMAN_DIR/Containerfile.judge" -t localhost/tyyoj-judge:latest "$PROJECT_DIR"
  fi

  # Clean stale app processes safely (never touches postgres/redis/volumes)
  run_root_cmd nginx -s stop >/dev/null 2>&1 || true
  pkill -x tyyoj-ide-runner 2>/dev/null || true
  pkill -x tyyoj-judge 2>/dev/null || true
  pkill -x tyyoj-backend 2>/dev/null || true
  pkill -f "node src/server.js" 2>/dev/null || true
  sleep 1

  export TYYOJ_ENV="development"
  export TYYOJ_PORT="7729"
  export TYYOJ_API_PORT="8000"
  export TYYOJ_BRIDGE_PORT="9999"
  export TYYOJ_DATABASE_URL="postgres://tyyoj:tyyoj@localhost:5432/tyyoj"
  export TYYOJ_REDIS_URL="redis://127.0.0.1:6379/0"
  export TYYOJ_PROBLEMS_DIR="/var/problems"
  export TYYOJ_MEDIA_DIR="/var/media"
  export TYYOJ_AVATARS_DIR="/var/media/avatars"
  export TYYOJ_BACKGROUNDS_DIR="/var/media/backgrounds"
  export TYYOJ_UPLOAD_TMP_DIR="/tmp/tyyoj_uploads"
  export TYYOJ_CLOUDFLARED_DIR="/var/cloudflared"
  export IDE_RUNNER_URL="http://127.0.0.1:8090"
  export IDE_RUNNER_PORT="8090"
  export IDE_RUNNER_WORK_DIR="/tmp/tyyoj_ide_runner_work"
  export IDE_RUNNER_SECRET="${IDE_RUNNER_SECRET:-tyyoj-dev-ide-runner-secret}"
  export MEDIA_BASE_URL="http://localhost:7729"

  local backend_bin="$PROJECT_DIR/tyyoj-backend/target/release/tyyoj-backend"
  [[ -f "$backend_bin" ]] || backend_bin="$PROJECT_DIR/tyyoj-backend/target/debug/tyyoj-backend"
  if [[ ! -x "$backend_bin" ]]; then
    log "ERROR: Compiled tyyoj-backend binary not found."
    return 1
  fi

  local judge_bin="$PROJECT_DIR/tyyoj-judge/target/release/tyyoj-judge"
  [[ -f "$judge_bin" ]] || judge_bin="$PROJECT_DIR/tyyoj-judge/target/debug/tyyoj-judge"
  if [[ ! -x "$judge_bin" ]]; then
    log "ERROR: Compiled tyyoj-judge binary not found."
    return 1
  fi

  local ide_runner_bin="$PROJECT_DIR/tyyoj-judge/target/release/tyyoj-ide-runner"
  [[ -f "$ide_runner_bin" ]] || ide_runner_bin="$PROJECT_DIR/tyyoj-judge/target/debug/tyyoj-ide-runner"
  if [[ ! -x "$ide_runner_bin" ]]; then
    log "ERROR: Compiled tyyoj-ide-runner binary not found."
    return 1
  fi

  log "Stage 2: Starting tyyoj-ide-runner (:8090) and tyyoj-backend (:8000 / bridge :9999)..."
  mkdir -p "$IDE_RUNNER_WORK_DIR"
  (cd "$PROJECT_DIR/tyyoj-judge" && setsid "$ide_runner_bin" </dev/null >/tmp/tyyoj-ide-runner.log 2>&1 &)
  (cd "$PROJECT_DIR/tyyoj-backend" && setsid "$backend_bin" </dev/null >/tmp/tyyoj-backend.log 2>&1 &)
  for i in $(seq 1 45); do
    if curl -fsS http://127.0.0.1:8000/api/health >/dev/null 2>&1; then
      break
    fi
    if [[ $i -eq 45 ]]; then
      log "ERROR: tyyoj-backend failed to become healthy within 45s."
      return 1
    fi
    sleep 1
  done

  log "Stage 2b: Starting tyyoj-realtime (:3000), tyyoj-media (:8081), and tyyoj-judge..."
  (cd "$PROJECT_DIR/tyyoj-realtime" && PORT=3000 setsid node src/server.js </dev/null >/tmp/tyyoj-realtime.log 2>&1 &)
  (cd "$PROJECT_DIR/tyyoj-media" && PORT=8081 setsid node src/server.js </dev/null >/tmp/tyyoj-media.log 2>&1 &)
  (cd "$PROJECT_DIR/tyyoj-judge" && setsid "$judge_bin" </dev/null >/tmp/tyyoj-judge.log 2>&1 &)

  for i in $(seq 1 20); do
    if curl -fsS http://127.0.0.1:8081/health >/dev/null 2>&1; then
      break
    fi
    sleep 1
  done

  log "Stage 3: Starting Nginx on Port 7729 (prefix=$TYYOJ_ROOT)..."
  if ! run_root_cmd nginx -p "$TYYOJ_ROOT" -c "$INFRA_DIR/nginx.conf"; then
    log "ERROR: Starting host nginx requires root privileges or passwordless sudo for nginx, OR use Podman production mode."
    return 1
  fi

  for i in $(seq 1 30); do
    if curl -fsS http://127.0.0.1:7729/api/health >/dev/null 2>&1; then
      break
    fi
    if [[ $i -eq 30 ]]; then
      log "ERROR: http://127.0.0.1:7729/api/health did not respond within 30s."
      return 1
    fi
    sleep 1
  done

  log "Stage 4: Checking Cloudflared state..."
  local cf_enabled nginx_net
  cf_enabled="$(psql "$TYYOJ_DATABASE_URL" -Atc \
    "SELECT COALESCE(enabled, false)::text FROM cloudflared_config WHERE id = 1;" 2>/dev/null || echo 'false')"
  nginx_net="tyyoj-net"
  if podman container exists tyyoj-nginx 2>/dev/null; then
    nginx_net="$(podman inspect tyyoj-nginx --format '{{range $k,$v := .NetworkSettings.Networks}}{{$k}} {{end}}' 2>/dev/null | awk '{print $1}')"
  fi
  ensure_cloudflared_if_enabled "$cf_enabled" "${nginx_net:-tyyoj-net}" "true"
  log "Host/hybrid auto-startup complete."
}

stop_dev() {
  log "Stopping TYYOJ host/hybrid stack (preserving PostgreSQL/Redis & volumes)..."
  podman stop tyyoj-cloudflared >/dev/null 2>&1 || true
  run_root_cmd nginx -s stop >/dev/null 2>&1 || true
  pkill -x tyyoj-ide-runner 2>/dev/null || true
  pkill -x tyyoj-judge 2>/dev/null || true
  pkill -f "node src/server.js" 2>/dev/null || true
  pkill -x tyyoj-backend 2>/dev/null || true
}

RESOLVED_MODE="$(detect_mode)"
case "$ACTION" in
  start)
    if [[ "$RESOLVED_MODE" == "prod" ]]; then
      start_prod
    else
      start_dev
    fi
    ;;
  stop)
    if [[ "$RESOLVED_MODE" == "prod" ]]; then
      stop_prod
    else
      stop_dev
    fi
    ;;
  *)
    echo "Usage: $0 {start|stop}" >&2
    exit 1
    ;;
esac
