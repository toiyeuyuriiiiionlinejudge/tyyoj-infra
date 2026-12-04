# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]
### Added
- Hardened production Podman Compose stack (`podman/podman-compose.prod.yml`) on `tyyoj-net-prod` with `read_only: true` + `tmpfs`, `cap_drop: ALL`, network aliases, and internal-only PostgreSQL, Redis, and backend HTTP (`:8000`).
- Production deployment, backup, and restore automation (`scripts/deploy_prod_port7729.sh`, `scripts/backup_prod.sh`, `scripts/restore_prod.sh`) featuring secret/owner password validation, frontend build, `--migrate-only` & `--seed-only` lifecycle, rootless-safe `podman volume export/import | zstd`, and `SHA256SUMS` verification.
- `.env.production.example` template and `podman/systemd/tyyoj-docs.container` Quadlet unit.
- Offline CDN audit expansion in `scripts/test_no_cdn_assets.sh` covering `tyyoj-docs/docs` (`index.html`, `docsify-init.js`, `vendor/`), plus `podman-compose.prod.yml` config validation in `scripts/test_all.sh`.

### Changed
- Standardized unified Nginx reverse proxy ingress on Port `7729` (removing Port `80`/`443` bindings and updating `scripts/test_*.py` banners/comments to Port `7729` / isolated Port `17729`).
- Migrated `podman/nginx.conf`, compose files, and systemd Quadlet mounts to `/srv/tyyoj/*` container paths with writable `/tmp` Nginx directives (`pid`, `error_log`, `*_temp_path`) and network aliases in `podman/podman-compose.test.yml`.
- Adopted Redis-First architecture (`Redis 7.4`) across Compose stacks, `.env.example`, and `NOTICE.md`, removing unused RabbitMQ references.

## [0.1.0] - 2026-11-21
### Added
- Initial release of Toi Yêu Yuri Online Judge (TYYOJ).
- Multi-repository architecture bootstrap and complete upstream parity.
