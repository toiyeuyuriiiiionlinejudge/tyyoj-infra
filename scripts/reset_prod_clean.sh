#!/usr/bin/env bash
# Script: reset_prod_clean.sh
# Description: Destructive production wipe script for clean VM / fresh deployment verification.
#              Requires explicit `--yes-wipe-prod`. Removes only TYYOJ runtime containers,
#              volumes, networks, and local Podman maintenance caches.
set -euo pipefail

CONFIRMED=0
for arg in "$@"; do
  case "$arg" in
    --yes-wipe-prod) CONFIRMED=1 ;;
    -h|--help)
      cat <<'EOF'
Usage: reset_prod_clean.sh --yes-wipe-prod

Stops tyyoj-stack.service (if active), removes all TYYOJ production containers
(including tyyoj-backup-prod, tyyoj-cloudflared, and orphan tyyoj-judge-*),
removes all 6 named production volumes and prod networks, and clears
$HOME/.cache/tyyoj/ and stray $TYYOJ_ROOT/.deploy.* temp directories.
EOF
      exit 0
      ;;
    *)
      echo "Unknown argument: $arg" >&2
      exit 2
      ;;
  esac
done

if [[ "$CONFIRMED" -ne 1 ]]; then
  echo "REFUSED: reset_prod_clean.sh destroys all production containers and volumes." >&2
  echo "Pass --yes-wipe-prod explicitly to confirm." >&2
  exit 2
fi

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT_INFRA_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd)"
if [[ -n "${TYYOJ_ROOT:-}" ]]; then
  TYYOJ_ROOT="$(cd -- "$TYYOJ_ROOT" && pwd)"
else
  TYYOJ_ROOT="$(cd -- "$SCRIPT_INFRA_DIR/.." && pwd)"
fi

echo "=== TYYOJ CLEAN PRODUCTION WIPE (TYYOJ_ROOT=$TYYOJ_ROOT) ==="

# 1. Stop tyyoj-stack.service if active (user or system)
if command -v systemctl >/dev/null 2>&1; then
  if systemctl --user is-active --quiet tyyoj-stack.service 2>/dev/null; then
    echo "Stopping user tyyoj-stack.service..."
    systemctl --user stop tyyoj-stack.service || true
  fi
  if systemctl is-active --quiet tyyoj-stack.service 2>/dev/null; then
    echo "Stopping system tyyoj-stack.service..."
    sudo -n systemctl stop tyyoj-stack.service 2>/dev/null || true
  fi
fi

# 2. Stop & remove all prod containers + backup + cloudflared + orphan judges
if command -v podman >/dev/null 2>&1; then
  prod_containers=(
    tyyoj-nginx-prod
    tyyoj-backup-prod
    tyyoj-cloudflared
    tyyoj-judge-prod
    tyyoj-backend-prod
    tyyoj-ide-runner-prod
    tyyoj-realtime-prod
    tyyoj-media-prod
    tyyoj-docs-prod
    tyyoj-redis-prod
    tyyoj-postgres-prod
  )
  for c in "${prod_containers[@]}"; do
    if podman container exists "$c" 2>/dev/null; then
      echo "Removing container: $c"
      podman stop --ignore --time 15 "$c" >/dev/null 2>&1 || true
      podman rm -f --ignore "$c" >/dev/null 2>&1 || true
    fi
  done

  while IFS= read -r orphan_j; do
    [[ -n "$orphan_j" ]] || continue
    echo "Removing managed worker container: $orphan_j"
    podman stop --ignore --time 15 "$orphan_j" >/dev/null 2>&1 || true
    podman rm -f --ignore "$orphan_j" >/dev/null 2>&1 || true
  done < <(
    {
      podman ps -a --filter "label=tyyoj.managed=true" --format '{{.Names}}' 2>/dev/null || true
      podman ps -a --format '{{.Names}}' 2>/dev/null | grep -E '^tyyoj-(judge|ide-runner)-' || true
    } | sort -u
  )

  # 3. Remove all 6 named prod volumes
  prod_volumes=(
    tyyoj_pg_data
    tyyoj_redis_data
    tyyoj_problems_data
    tyyoj_media_data
    tyyoj_avatars_data
    tyyoj_cloudflared_data
  )
  for v in "${prod_volumes[@]}"; do
    if podman volume exists "$v" 2>/dev/null; then
      echo "Removing volume: $v"
      podman volume rm -f "$v" >/dev/null 2>&1 || true
    fi
  done

  # 4. Remove prod networks
  for n in tyyoj-net-prod tyyoj-ide-net; do
    if podman network exists "$n" 2>/dev/null; then
      echo "Removing network: $n"
      podman network rm -f "$n" >/dev/null 2>&1 || true
    fi
  done
fi

# 5. Clean cache markers and stray .deploy.* temp directories (never touch ~/.local/share/tyyoj-ai-tools)
rm -f -- "$HOME/.cache/tyyoj/podman-maintenance.lock"
if [[ -d "$TYYOJ_ROOT" ]]; then
  find "$TYYOJ_ROOT" -maxdepth 1 -type d -name '.deploy.*' -exec rm -rf -- {} + 2>/dev/null || true
fi

echo "[ok] Clean production wipe complete."
