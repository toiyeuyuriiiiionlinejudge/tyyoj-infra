# `tyyoj-infra` Deployment, Port 7729 Topology & CI Isolation Guide

## 1. Ingress Port `7729` Migration

Nginx binds `7729` (both host `nginx.conf` and container `podman/nginx.conf`), passing `$http_host` cleanly so `backend` services compute accurate origin URLs (`http://localhost:7729`). Legacy `scripts/deploy_dev_port80.sh` delegates directly to `scripts/deploy_port7729.sh`.

In container deployments (`podman/nginx.conf`), static assets are mounted under `/srv/tyyoj/` (`frontend/dist`, `docs`, `backend/assets`, `frontend/public/logo.webp`, `frontend/public/favicon.ico`), and all runtime state (`pid`, `error_log`, `*_temp_path`, `proxy_cache_path`) targets `/tmp` so the Nginx container runs cleanly with `read_only: true`.

## 2. Hardened Podman Production Deployment (`deploy_prod_port7729.sh`)

1. **Configure `.env.production`:**
   ```bash
   cp .env.production.example .env.production
   ```
   Generate unique 256-bit keys (`openssl rand -hex 32`) for `TYYOJ_SESSION_SECRET`, `TYYOJ_BRIDGE_AUTH_KEY`, `TYYOJ_INTERNAL_BROADCAST_SECRET`, `TYYOJ_CLOUDFLARED_ENCRYPTION_KEY`, and `CAMO_KEY`. Set `TYYOJ_PG_PASSWORD`, `TYYOJ_DATABASE_URL` (targeting `@postgres:5432/tyyoj` inside `tyyoj-net-prod`), `TYYOJ_REDIS_URL=redis://redis:6379/0`, and `INITIAL_OWNER_USERNAME` / `INITIAL_OWNER_EMAIL` / `INITIAL_OWNER_PASSWORD` (`>= 12` characters, never `"admin"`).

2. **Deploy (`podman/podman-compose.prod.yml`):**
   ```bash
   ./scripts/deploy_prod_port7729.sh
   ```
   The script:
   - Exports and validates `.env.production` (`TYYOJ_ENV=production`, non-placeholder secrets, strong owner password).
   - Builds the offline SPA bundle (`tyyoj-frontend/dist`).
   - Provisions `tyyoj-net-prod` and named volumes (`tyyoj_pg_data`, `tyyoj_redis_data`, `tyyoj_problems_data`, `tyyoj_media_data`, `tyyoj_avatars_data`, `tyyoj_cloudflared_data`).
   - Builds production container images and starts `postgres` + `redis`.
   - Runs `/app/tyyoj-backend --migrate-only` and `/app/tyyoj-backend --seed-only` (creating only the initial `owner` account and baseline languages — zero demo data).
   - Starts the full stack and verifies `http://localhost:7729/api/v2/health`.

   Hardening in `podman/podman-compose.prod.yml`:
   - `postgres`, `redis`, `tyyoj-realtime`, `tyyoj-media`, `tyyoj-docs`, and backend HTTP (`:8000`) are internal-only on `tyyoj-net-prod`.
   - Only Nginx ingress (`7729:7729`) and judge TCP bridge (`9999:9999`) publish host ports.
   - `read_only: true` + bounded `tmpfs` mounts across all application services (`tyyoj-judge` mounts `/tmp` with `exec` allowed for compiled submission binaries).
   - `cap_drop: [ALL]` across services (`nginx` adds only `NET_BIND_SERVICE`, `CHOWN`, `SETGID`, `SETUID`; `tyyoj-judge` adds `SYS_PTRACE`, `SYS_ADMIN` with `seccomp=unconfined`).

## 3. Rootless Backup & Restore

- **Backup (`./scripts/backup_prod.sh`):**
  Dumps PostgreSQL (`pg_dump -Fc`) from `tyyoj-postgres-prod`, archives all 6 `tyyoj_*` volumes via rootless-safe `podman volume export | zstd -T0 -3`, writes `SHA256SUMS`, and prunes backups older than `TYYOJ_BACKUP_RETENTION_DAYS` (default `7` days).
- **Restore (`./scripts/restore_prod.sh <backup-directory>`):**
  Verifies `SHA256SUMS`, stops application services (`tyyoj-backend tyyoj-judge tyyoj-realtime tyyoj-media tyyoj-docs nginx`), restores PostgreSQL via `pg_restore`, imports volume archives via `zstd -dc | podman volume import`, restarts the stack, and verifies `/api/v2/health`.

## 4. Systemd Quadlet Units

```bash
mkdir -p ~/.config/tyyoj
cp .env.production ~/.config/tyyoj/prod.env
# Renders `tyyoj-nginx.container.in` using `$TYYOJ_ROOT` (or `--root-dir <path>`)
./podman/systemd/install_systemd_quadlet.sh
```
Installs `*.container` (`tyyoj-postgres`, `tyyoj-redis`, `tyyoj-backend`, `tyyoj-judge`, `tyyoj-realtime`, `tyyoj-media`, `tyyoj-docs`, plus rendered `tyyoj-nginx.container`) and `tyyoj.network` into `~/.config/containers/systemd/`.

## 5. Isolated Automated Testing Architecture

```text
Live / Production (:7729)          Isolated Test Harness (:17729)
├── DB: tyyoj                      ├── DB: tyyoj_test (dropped & recreated per run)
├── Redis DB: 0                    ├── Redis DB: 1 (flushed per run)
├── Storage: /var/{problems,media} ├── Storage: /tmp/tyyoj_test_* (auto-removed on exit)
└── Tunnel: tyyoj-cloudflared      └── Tunnel: tyyoj-cloudflared-test (auto-removed on exit)
```

Running `./scripts/run_isolated_tests.sh --podman` brings up `podman/podman-compose.test.yml` for full container-level isolation; default host mode boots ephemeral binaries and unprivileged Nginx on `:17729` in under 3 seconds.
