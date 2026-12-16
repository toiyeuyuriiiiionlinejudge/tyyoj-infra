# `tyyoj-infra` Production Deployment & Operations Guide

## 1. Unified Port `7729` Ingress

Nginx listens on `7729` (`podman/nginx.conf`), preserving `$http_host` and mounting static frontend assets under `/srv/tyyoj/`. Runtime state (`/tmp`) stays separated so containers run cleanly with `read_only: true`.

## 2. Hardened Podman Production Deployment (`deploy_prod_port7729.sh`)

```bash
cp .env.production.example .env.production
chmod 600 .env.production
# Set secrets (`openssl rand -hex 32`), DB/Redis passwords, and INITIAL_OWNER_* credentials
./scripts/deploy_prod_port7729.sh
```

The deploy entrypoint acquires an `O_CLOEXEC` maintenance lock (`scripts/maintenance_lock.sh`), builds `tyyoj-frontend/dist`, prepares networks/volumes, synchronizes PostgreSQL role authentication, runs SQLx schema setup (`001_initial_schema.sql`), seeds the initial `owner` account once, starts all 10 containers (including `tyyoj-backup-prod`), and verifies `/api/v2/health`.

Useful flags:
- `--skip-migrate`: Skip `--migrate-only` and `--seed-only` on code/UI-only rebuilds.
- `--fast`: Reuse `node_modules` when `package-lock.json` is unchanged.

## 3. Automated Backup & Restore

- `tyyoj-backup-prod` runs strictly read-only (`cap_drop: ALL`, `DAC_READ_SEARCH`, zero `podman.sock` access) at `03:00` (`Asia/Ho_Chi_Minh`) with 7-day retention.
- Manual backup: `podman exec tyyoj-backup-prod /usr/local/bin/tyyoj-backup-now` or `./scripts/backup_prod.sh`.
- Dry-run verification: `./scripts/restore_prod.sh --verify-only <backup_dir>`.
- Clean wipe: `./scripts/reset_prod_clean.sh --yes-wipe-prod`.
