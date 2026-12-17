#!/usr/bin/env bash
# Script: update_prod.sh
# Description: Unified Source update workflow: optional multi-repo fast-forward pull,
#              non-destructive .env.production merge, pre-migration backup, Source deploy
#              (deploy_prod_port7729.sh), health verification, and Podman image pruning.
set -euo pipefail

PULL_ALL=0
DO_BACKUP=1
SKIP_MIGRATE=0
DO_PRUNE=1
DEPLOY_ARGS=()

usage() {
  cat <<'EOF'
Usage: update_prod.sh [options]

Updates a TYYOJ Source deployment cleanly on Port 7729:
  1. Optionally fast-forwards all workspace git repositories (--pull-all).
  2. Non-destructively appends new keys from tyyoj-infra/.env.production.example to .env.production.
  3. Runs a pre-migration backup via tyyoj-backup-prod (unless --skip-backup/--skip-migrate).
  4. Rebuilds & deploys all services via deploy_prod_port7729.sh and verifies /api/v2/health.
  5. Prunes dangling Podman images cleanly (unless --no-prune).

Options:
  --pull-all       Fast-forward (`git pull --ff-only`) all clean component repos first
  --skip-backup    Skip automatic pre-migration backup
  --no-backup      Alias for --skip-backup
  --skip-migrate   Pass --skip-migrate to deploy_prod_port7729.sh
  --fast           Pass --fast (reuse node_modules & Podman layer cache)
  --no-prune       Skip post-health `podman image prune -f`
  --compact        Condense build/migration output logs
  -h, --help       Show this help text
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --pull-all)
      PULL_ALL=1
      shift
      ;;
    --skip-backup|--no-backup)
      DO_BACKUP=0
      shift
      ;;
    --skip-migrate)
      SKIP_MIGRATE=1
      DEPLOY_ARGS+=("--skip-migrate")
      shift
      ;;
    --fast)
      DEPLOY_ARGS+=("--fast")
      shift
      ;;
    --no-prune)
      DO_PRUNE=0
      shift
      ;;
    --compact|--quiet-log)
      DEPLOY_ARGS+=("--compact")
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT_INFRA_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd)"
if [[ -n "${TYYOJ_ROOT:-}" ]]; then
  TYYOJ_ROOT="$(cd -- "$TYYOJ_ROOT" && pwd)"
  INFRA_DIR="${TYYOJ_INFRA_DIR:-$TYYOJ_ROOT/tyyoj-infra}"
else
  INFRA_DIR="${TYYOJ_INFRA_DIR:-$SCRIPT_INFRA_DIR}"
  TYYOJ_ROOT="$(cd -- "$INFRA_DIR/.." && pwd)"
fi
export TYYOJ_ROOT INFRA_DIR

ENV_FILE="$INFRA_DIR/.env.production"
ENV_EXAMPLE="$INFRA_DIR/.env.production.example"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "ERROR: $ENV_FILE not found. Copy $ENV_EXAMPLE and fill real secrets first." >&2
  exit 1
fi

source "$SCRIPT_DIR/maintenance_lock.sh"

REPOS=(
  tyyoj-src
  tyyoj-shared
  tyyoj-backend
  tyyoj-judge
  tyyoj-realtime
  tyyoj-frontend
  tyyoj-media
  tyyoj-docs
  tyyoj-docs-src
  tyyoj-infra
)

if [[ "$PULL_ALL" -eq 1 ]]; then
  echo "Checking workspace repositories before fast-forward pull..."
  for repo in "${REPOS[@]}"; do
    rdir="$TYYOJ_ROOT/$repo"
    [[ -d "$rdir/.git" ]] || continue
    if [[ -n "$(git -C "$rdir" status --porcelain)" ]]; then
      echo "ERROR: $repo has uncommitted local changes. Commit or stash before running --pull-all." >&2
      exit 1
    fi
  done
  for repo in "${REPOS[@]}"; do
    rdir="$TYYOJ_ROOT/$repo"
    [[ -d "$rdir/.git" ]] || continue
    echo "Updating $repo (git pull --ff-only)..."
    git -C "$rdir" pull --ff-only
  done
fi

echo "Syncing new variables into .env.production (non-destructive)..."
python3 "$SCRIPT_DIR/merge_env.py" "$ENV_EXAMPLE" "$ENV_FILE"

if [[ "$DO_BACKUP" -eq 1 && "$SKIP_MIGRATE" -eq 0 ]] && podman container inspect --format '{{.State.Running}}' tyyoj-backup-prod 2>/dev/null | grep -qx true; then
  echo "Creating pre-migration safety backup via tyyoj-backup-prod..."
  podman exec tyyoj-backup-prod /usr/local/bin/tyyoj-backup-now
fi

"$SCRIPT_DIR/deploy_prod_port7729.sh" "${DEPLOY_ARGS[@]}"

if [[ "$DO_PRUNE" -eq 1 ]]; then
  echo "Pruning dangling Podman images..."
  podman image prune -f
fi

echo "[ok] TYYOJ source update complete."
