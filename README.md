# `tyyoj-infra` — Port 7729 Nginx Ingress, Podman Orchestration & Isolated Test Harness

Infrastructure, reverse proxy, rootless Podman Compose/Quadlet orchestration, production deployment/backup automation, and production-isolated automated verification framework (**Suites 1–28**) for **Toi Yêu Yuri Online Judge (`TYYOJ`)**.

---

## 🗂️ Repository Layout

| Path | Role |
|---|---|
| `nginx.conf` | Host development Nginx reverse proxy on **Port `7729`** (`gzip`, `proxy_cache`, strict CSP `script-src 'self'`, `$http_host` forwarding, `/docs/`, `/avatars/`, `/socket.io/`) |
| `podman/nginx.conf` | Container-network Nginx reverse proxy targeting `tyyoj-backend:8000`, `tyyoj-realtime:3000`, `tyyoj-media:8081` on **Port `7729`** with writable `/tmp` directives (`read_only: true` safe) and `/srv/tyyoj/*` asset paths |
| `podman/podman-compose.yml` & `podman-compose.yml` | Development/reference Podman stack (`postgres`, `redis`, `tyyoj-backend`, `tyyoj-judge`, `tyyoj-realtime`, `tyyoj-media`, `tyyoj-docs`, `nginx` `:7729`) — **RabbitMQ removed (Redis-First)** |
| `podman/podman-compose.prod.yml` | Hardened production Podman stack on `tyyoj-net-prod` (`read_only: true` + `tmpfs`, `cap_drop: ALL`, internal-only Postgres/Redis/Backend `:8000`, network aliases, named volumes `tyyoj_*`) |
| `podman/podman-compose.test.yml` | Isolated Podman CI stack (`POSTGRES_DB=tyyoj_test`, `TYYOJ_ENV=test`, `17729:7729`, network aliases, `*_test_data` volumes) |
| `podman/systemd/` | Rootless systemd Quadlet `.container` + `.network` units and templates (`install_systemd_quadlet.sh`, `tyyoj-nginx.container.in`, `tyyoj-backend.container`, `tyyoj-judge.container`, `tyyoj-docs.container`, etc.) |
| `systemd/` | Parameterized `tyyoj-stack.service.in` reboot-recovery template (`@TYYOJ_ROOT@`, `@TYYOJ_INFRA_DIR@`, `@TYYOJ_USER@`) & `tyyoj-cloudflared.container` Quadlet template |
| `.env.example` & `.env.production.example` | Sanitized environment configuration templates (`TYYOJ_*`, `CAMO_KEY`, `INITIAL_OWNER_*`) |
| `scripts/deploy_port7729.sh` | Live host dev deployment on `http://localhost:7729/` (`deploy_dev_port80.sh` forwards here with notice) |
| `scripts/deploy_prod_port7729.sh` | Turnkey hardened Podman production deployment (`tyyoj-frontend` build, `tyyoj-net-prod`, `--migrate-only`, `--seed-only`, `:7729` health check) |
| `scripts/install_autostart.sh`, `uninstall_autostart.sh`, `check_autostart_status.sh` & `stack_autostart.sh` | One-command rootless `--user` (+ `linger`) or `--system` reboot auto-startup installer, ordered stack runner, status inspector, and safe uninstaller |
| `scripts/gh_audit_report.py` | 9-repository GitHub git history, CI workflow runs, Check Run annotations, deprecation warnings, issues/PRs & security alert auditor |
| `scripts/backup_prod.sh` & `scripts/restore_prod.sh` | Checksummed PostgreSQL (`pg_dump -Fc`) + rootless `podman volume export/import \| zstd` backup/restore with 7-day retention |
| `scripts/run_isolated_tests.sh` | Ephemeral isolated test harness (`tyyoj_test` DB, Redis DB `1`, `/tmp/tyyoj_test_*`, unprivileged Nginx `:17729`) |
| `scripts/test_all.sh` | Zero-warning quality gate + production safety guards + Suites `1–28` |

---

## 🛡️ Production Data Isolation Guarantees

1. **`test_all.sh` & `test_common.py` abort immediately (exit `1`) if:**
   - `TYYOJ_ENV=production` or `NODE_ENV=production`
   - `TYYOJ_DATABASE_URL` / `DATABASE_URL` targets any DB other than `tyyoj_test`
   - `GET $TYYOJ_BASE_URL/api/health` returns `"environment": "production"`
2. **Every mutating suite (`5–28`) executes solely inside `run_isolated_tests.sh`** against `http://127.0.0.1:17729` (DB `tyyoj_test`, Redis DB `1`, test container `tyyoj-cloudflared-test`), leaving live/production `:7729` data and volumes completely untouched.

---

## 🚀 Usage

```bash
# Run from your TYYOJ workspace root (all scripts auto-resolve $TYYOJ_ROOT dynamically)
cd /path/to/tyyoj/tyyoj-infra

# 1. Production deployment (Podman-first, hardened compose on Port 7729)
cp .env.production.example .env.production
# Populate real secrets (`openssl rand -hex 32`) & INITIAL_OWNER_PASSWORD (>= 12 chars)
./scripts/deploy_prod_port7729.sh

# 2. Backup & restore production PostgreSQL + Podman volumes
./scripts/backup_prod.sh
./scripts/restore_prod.sh "$HOME/backups/tyyoj/<timestamp>"

# 3. Development host deployment on Port 7729
./scripts/deploy_port7729.sh

# 4. Install or check full-system reboot auto-startup (Rootless systemd --user + linger, or --system)
./scripts/install_autostart.sh --dry-run
# Optional explicit workspace relocation override (e.g. TYYOJ_ROOT=/opt/tyyoj or --root-dir /opt/tyyoj)
./scripts/install_autostart.sh --dry-run --root-dir /opt/tyyoj
./scripts/install_autostart.sh
./scripts/check_autostart_status.sh

# 5. Run full 9-repository GitHub Actions & repository audit
./scripts/gh_audit_report.py --output ../GITHUB_AUDIT_REPORT.md

# 6. Run full zero-warning gate + all isolated verification suites
./scripts/test_all.sh
```

See [Deployment & Operations Guide](docs/DEPLOYMENT.md) and [Auto-Startup Guide](../tyyoj-docs/docs/operations/auto-startup.md).
