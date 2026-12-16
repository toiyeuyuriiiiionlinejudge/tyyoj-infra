# Security Policy

## Supported Versions

| Version | Supported          |
| ------- | ------------------ |
| 0.1.x   | :white_check_mark: |

## Security Architecture & Runbooks

Toi Yêu Yuri Online Judge (`TYYOJ` / `toiyeuyuriiiiionlinejudge`) enforces defense-in-depth controls across edge rate limiting (Nginx + Redis sliding window), isolated execution sandboxes, Argon2id + `HttpOnly`/`SameSite=Lax` sessions, TOTP anti-replay, WebAuthn monotonic `sign_count`, SSRF filtering, encrypted Cloudflared credentials (`TYYOJ_CLOUDFLARED_ENCRYPTION_KEY`), and integrity-verified chunked uploads:

- **Live IDE Sandbox (`tyyoj-ide-runner` + `ide_runner` proxy):** Executes short user snippets (`/api/v2/ide/run`, up to 10 testcases) inside a dedicated unprivileged HTTP runner container (`tyyoj-ide-runner:latest` on port `8090`, internal-only `tyyoj-ide-net` bridge network) authenticated via `X-IDE-Runner-Secret` with `read_only: true`, `/work` `tmpfs` (`exec`), `cap_drop: [ALL]`, `no-new-privileges: true`, per-child `unshare(CLONE_NEWUSER | CLONE_NEWNET)` + kernel `RLIMIT_*`, strict output/memory caps, and guaranteed per-run directory cleanup. Runner `IE`/connectivity failures persist redacted diagnostics into `system_error_logs` (`subsystem = "ide"`) without exposing internals to regular users.
- **Submission Grading Sandbox (`tyyoj-judge`):** Compiles and grades problem submissions in an isolated Linux child-process sandbox (`sandbox.rs`) enforcing kernel `setrlimit` bounds (`RLIMIT_STACK`, `RLIMIT_FSIZE`, `RLIMIT_AS`, `RLIMIT_DATA`), `setpgid` process-group isolation, active `/proc/<pid>/status` peak-memory (`VmHWM`/`VmPeak`) and output-limit supervision, and wall-clock timeouts. In production Compose (`podman/podman-compose.prod.yml`), the `tyyoj-judge` container runs with `read_only: true`, an `exec`-enabled bounded `/tmp` tmpfs for compiled artifacts, `cap_drop: [ALL]`, `cap_add: [SYS_PTRACE, SYS_ADMIN]`, and `seccomp=unconfined` required by `cptbox`/namespace tracing.
- **Production Container Hardening (`podman-compose.prod.yml`):** Application services (`tyyoj-backend`, `tyyoj-realtime`, `tyyoj-media`, `tyyoj-docs`, `nginx`) run with `read_only: true`, bounded `tmpfs` mounts, and `cap_drop: [ALL]` (`nginx` adds only `NET_BIND_SERVICE`, `CHOWN`, `SETGID`, `SETUID`). PostgreSQL, Redis, and backend HTTP (`:8000`) remain internal-only on `tyyoj-net-prod`, while production seeding (`--seed-only`) provisions solely the initial `owner` account (`INITIAL_OWNER_*`, password `>= 12` chars) and baseline languages with zero demo credentials.

### Security Documentation (`tyyoj-docs`)
- Threat Model & Security Architecture: `/docs/#/security/THREAT_MODEL_AND_ARCHITECTURE.md` (`tyyoj-docs`)
- Rate Limiting & Abuse Prevention: `/docs/#/security/RATE_LIMITING_AND_ABUSE_PREVENTION.md`
- Podman & Host Hardening Guide: `/docs/#/security/PODMAN_AND_HOST_HARDENING.md`
- Incident Response Runbook: `/docs/#/security/INCIDENT_RESPONSE_RUNBOOK.md`

## Reporting a Vulnerability

The Toi Yêu Yuri Online Judge (`TYYOJ`) team takes the security of our platform and sandbox execution engine seriously.

If you believe you have found a security vulnerability (such as a sandbox escape, privilege escalation, SSRF, or unauthorized data access):

1. **Do NOT open a public GitHub issue.**
2. Email full vulnerability details, reproduction steps, and proof-of-concept steps to:
   - `toiyeuyuriiiii+onlinejudge@gmail.com`
   - `nguyenminhkhoi.nmk.dev@gmail.com`
3. We will acknowledge receipt within 24 hours and coordinate remediation per the Incident Response Runbook.
