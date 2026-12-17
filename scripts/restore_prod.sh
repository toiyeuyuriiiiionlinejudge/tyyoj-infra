#!/usr/bin/env bash
# Rehearse in isolated storage, or recover a deployed stack on a recovery host.
set -euo pipefail
umask 077

verify_only=false
if [[ "${1:-}" == --verify-only ]]; then
  verify_only=true
  shift
fi
[[ $# == 1 ]] || { echo "Usage: $0 [--verify-only] <backup-directory>" >&2; exit 1; }
backup="$(realpath -e -- "$1")"
[[ -d "$backup" ]] || { echo "Expected a backup directory" >&2; exit 1; }
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/prod_containers.sh"

# Pin the exact inputs before reading anything named in the manifest.
apps=(problems_data media_data avatars_data cloudflared_data)
volumes=(pg_data redis_data "${apps[@]}")
dumps=("$backup"/tyyoj_db_*.dump)
[[ ${#dumps[@]} == 1 && "${dumps[0]##*/}" =~ ^tyyoj_db_([0-9]{8}_[0-9]{6})\.dump$ ]] || {
  echo "Expected one timestamped PostgreSQL dump" >&2
  exit 1
}
stamp="${BASH_REMATCH[1]}"
archive() { printf 'tyyoj_%s_%s.tar.zst' "$1" "$stamp"; }
files=("${dumps[0]##*/}")
for vol in "${volumes[@]}"; do files+=("$(archive "$vol")"); done
(
  cd -- "$backup"
  for file in SHA256SUMS "${files[@]}"; do
    [[ -s "$file" && ! -L "$file" ]] || { echo "Invalid or missing $file" >&2; exit 1; }
  done
  # Both old and new backups use sha256sum ./*.dump ./*.tar.zst.
  diff -u <(printf './%s\n' "${files[@]}" | sort) <(cut -c 67- SHA256SUMS | sort)
  sha256sum --check --strict SHA256SUMS
  for vol in "${volumes[@]}"; do
    zstd -dc "$(archive "$vol")" | tar -tf - >/dev/null
  done
)

restore_db() {
  podman exec -i "$1" pg_restore --exit-on-error --single-transaction \
    --no-owner --role=tyyoj -U tyyoj -d "$2" < "${dumps[0]}"
}

suffix="$(date +%Y%m%d_%H%M%S)_$$"
previous="tyyoj_before_$suffix"
stage=""
stage_database() {
  podman exec "$pg" createdb -U tyyoj -T template0 "tyyoj_restore_$suffix"
  stage="tyyoj_restore_$suffix"
  restore_db "$pg" "$stage"
  podman exec "$pg" psql -X -v ON_ERROR_STOP=1 -U tyyoj -d "$stage" \
    -c 'SELECT count(*) AS migrations FROM _sqlx_migrations WHERE success; SELECT count(*) AS users FROM users;'
}

switch_database() {
  # Switch both names atomically. Keep the original database for manual recovery.
  podman exec -i "$pg" psql -X -v ON_ERROR_STOP=1 -U tyyoj -d postgres <<SQL
BEGIN;
SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = 'tyyoj';
ALTER DATABASE tyyoj RENAME TO $previous;
ALTER DATABASE $stage RENAME TO tyyoj;
COMMIT;
SQL
  stage=""
}

if "$verify_only"; then
  # Never open the production env, connect to the live DB, or use live volumes.
  scratch=""
  pg=""
  cleanup() {
    if [[ -n "$scratch" ]]; then podman volume rm "$scratch" >/dev/null; fi
    if [[ -n "$pg" ]]; then podman rm -f -v "$pg" >/dev/null; fi
  }
  trap cleanup EXIT
  POSTGRES_PASSWORD="$(openssl rand -hex 32)"
  export POSTGRES_PASSWORD
  pg="$(podman run --network none -d -e POSTGRES_USER=tyyoj -e POSTGRES_DB=tyyoj \
    -e POSTGRES_PASSWORD docker.io/library/postgres:17-alpine)"
  unset POSTGRES_PASSWORD
  for i in {1..60}; do
    if podman exec "$pg" pg_isready -q -h 127.0.0.1 -U tyyoj -d tyyoj; then break; fi
    if (( i == 60 )); then echo "Temporary PostgreSQL unavailable" >&2; exit 1; fi
    sleep 1
  done
  stage_database
  for vol in "${volumes[@]}"; do
    scratch="$(podman volume create)"
    zstd -dc "$backup/$(archive "$vol")" | podman volume import "$scratch" -
    podman volume rm "$scratch" >/dev/null
    scratch=""
    echo "Test import passed for $vol"
  done
  switch_database
  podman exec "$pg" psql -X -v ON_ERROR_STOP=1 -U tyyoj -d tyyoj -c 'SELECT count(*) AS users FROM users;'
  echo "Backup rehearsal complete"
  exit 0
fi

INFRA_DIR="${TYYOJ_INFRA_DIR:-${TYYOJ_ROOT:+$TYYOJ_ROOT/tyyoj-infra}}"
INFRA_DIR="${INFRA_DIR:-$SCRIPT_DIR/..}"
cd -- "$INFRA_DIR/podman"
ENV_FILE="$(realpath -e ../.env.production)"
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
[[ "${TYYOJ_ENV:-}" == production ]] || { echo "Expected production environment" >&2; exit 1; }
# Compose reads PODMAN_SOCK. Keep recovery on the socket configured at deploy time.
if (( EUID == 0 )); then
  default_socket=/run/podman/podman.sock
else
  default_socket="${XDG_RUNTIME_DIR:-/run/user/$EUID}/podman/podman.sock"
fi
export PODMAN_SOCK="${PODMAN_SOCK:-${TYYOJ_PODMAN_SOCK:-$default_socket}}"
[[ -S "$PODMAN_SOCK" ]] || { echo "Configured Podman socket is unavailable" >&2; exit 1; }
command -v podman-compose >/dev/null
command -v curl >/dev/null
pg=tyyoj-postgres-prod
[[ "$(podman container inspect --format '{{.State.Running}}' "$pg")" == true ]] || {
  echo "Start $pg first" >&2
  exit 1
}
for vol in "${apps[@]}"; do
  podman volume exists "tyyoj_$vol" || { echo "Missing volume tyyoj_$vol" >&2; exit 1; }
done

echo "WARNING: Recovery will replace the active database and overlay four application volumes."
echo "Use a separate recovery host with clean volumes. Press Ctrl+C within 10 seconds to abort."
sleep 10
trap 'if [[ -n "$stage" ]]; then podman exec "$pg" dropdb -U tyyoj --if-exists "$stage"; fi' EXIT
stage_database
echo "Stopping services. If import fails, keep traffic offline and recover from a clean target." >&2
podman stop --ignore --time 20 tyyoj-cloudflared
stop_prod_apps
for vol in "${apps[@]}"; do
  zstd -dc "$backup/$(archive "$vol")" | podman volume import "tyyoj_$vol" -
done
switch_database
trap - EXIT
echo "Previous database retained as $previous"
if [[ -n "${TYYOJ_PG_PASSWORD:-}" ]]; then
  printf '%s\n' "$TYYOJ_PG_PASSWORD" | podman exec -i "$pg" sh -c '
    IFS= read -r pw
    psql -X -v ON_ERROR_STOP=1 -U tyyoj -d postgres -v pw="$pw" >/dev/null <<'\''SQL'\''
ALTER ROLE tyyoj WITH PASSWORD :'\''pw'\'';
SQL
  ' || { echo "ERROR: Failed to sync tyyoj PostgreSQL role password after restore." >&2; exit 1; }
  podman exec -e PGPASSWORD="$TYYOJ_PG_PASSWORD" "$pg" \
    psql -X -v ON_ERROR_STOP=1 -h 127.0.0.1 -U tyyoj -d tyyoj -Atc "SELECT 1" >/dev/null || {
    echo "ERROR: PostgreSQL TCP scram-sha-256 auth check failed after restore." >&2
    exit 1
  }
fi
podman-compose --env-file "$ENV_FILE" -f podman-compose.prod.yml up -d --no-build
check_prod_ports
curl --retry 30 --retry-delay 2 --retry-connrefused -fsS "$(prod_http_url)/api/v2/health"
echo "Recovery complete. Check application data and tunnel settings before reopening traffic."
