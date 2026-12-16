# tyyoj-infra

Production container orchestration, Nginx ingress routing, systemd auto-startup, and automated rootless backups for **Toi Yêu Yuri Online Judge (`TYYOJ`)**.

## Repository Layout

| Path | Role |
|---|---|
| `nginx.conf` | Host Nginx reverse proxy configuration (`:7729`) |
| `podman/nginx.conf` | Hardened read-only container Nginx configuration (`:7729`) |
| `podman/podman-compose.prod.yml` | Hardened production Podman Compose stack (`10` services on `tyyoj-net-prod` & `tyyoj-ide-net`) |
| `podman/Containerfile.*` | OCI container build definitions (`backend`, `judge`, `ide-runner`, `realtime`, `media`, `docs`, `backup`) |
| `systemd/` | `tyyoj-stack.service.in` reboot-recovery service template & `tyyoj-cloudflared.container` |
| `.env.example` / `.env.production.example` | Environment variable templates |
| `scripts/deploy_prod_port7729.sh` | Turnkey hardened Podman production build, migrate, seed, and health-verified deploy (`--skip-migrate`, `--fast`) |
| `scripts/backup_prod.sh` / `restore_prod.sh` | Checksummed PostgreSQL + Podman volume backup and isolated verification/restore (`--verify-only`) |
| `scripts/reset_prod_clean.sh` | Explicit `--yes-wipe-prod` clean environment reset |
| `scripts/install_autostart.sh` | Rootless `--user` or `--system` systemd service installer |

## Quick Usage

```bash
cp .env.production.example .env.production
chmod 600 .env.production
./scripts/deploy_prod_port7729.sh
```
