#!/usr/bin/env bash
# Script: check_autostart_status.sh
# Description: Displays systemd unit enabled/active state, loginctl linger status,
#              Podman container states & restart policies, Cloudflared status, and live :7729 health.
set -euo pipefail

USER_UNIT="${HOME}/.config/systemd/user/tyyoj-stack.service"
SYS_UNIT="/etc/systemd/system/tyyoj-stack.service"

sys_state() {
  local val
  val="$("$@" 2>/dev/null || true)"
  val="$(printf '%s' "$val" | head -n 1 | tr -d '\r\n')"
  echo "${val:-unknown}"
}

echo "=========================================================="
echo "   TYYOJ AUTO-STARTUP & SERVICE HEALTH STATUS"
echo "=========================================================="

echo "[1] Systemd Units:"
if [[ -f "$USER_UNIT" ]]; then
  u_en="$(sys_state systemctl --user is-enabled tyyoj-stack.service)"
  u_ac="$(sys_state systemctl --user is-active tyyoj-stack.service)"
  echo "  - User unit ($USER_UNIT): enabled=$u_en active=$u_ac"
else
  echo "  - User unit: not installed ($USER_UNIT)"
fi

if [[ -f "$SYS_UNIT" ]]; then
  s_en="$(sys_state systemctl is-enabled tyyoj-stack.service)"
  s_ac="$(sys_state systemctl is-active tyyoj-stack.service)"
  echo "  - System unit ($SYS_UNIT): enabled=$s_en active=$s_ac"
else
  echo "  - System unit: not installed ($SYS_UNIT)"
fi

echo ""
echo "[2] User Lingering & Podman Socket:"
linger_state="$(sys_state loginctl show-user "${USER}" -p Linger --value)"
sock_user="$(sys_state systemctl --user is-active podman.socket)"
sock_user_en="$(sys_state systemctl --user is-enabled podman.socket)"
pg_en="$(sys_state systemctl is-enabled postgresql)"
pg_ac="$(sys_state systemctl is-active postgresql)"
rd_en="$(sys_state systemctl is-enabled redis-server)"
rd_ac="$(sys_state systemctl is-active redis-server)"
echo "  - loginctl linger (${USER}): $linger_state"
echo "  - podman.socket (--user): enabled=$sock_user_en active=$sock_user"
echo "  - postgresql.service: enabled=$pg_en active=$pg_ac"
echo "  - redis-server.service: enabled=$rd_en active=$rd_ac"

echo ""
echo "[3] Podman Containers & Restart Policies:"
if podman info >/dev/null 2>&1; then
  podman ps -a --filter "name=tyyoj-" --format "  - {{.Names}}: status={{.Status}} | net={{.Networks}}" 2>/dev/null || true
  for cname in $(podman ps -a --filter "name=tyyoj-" --format "{{.Names}}" 2>/dev/null | grep -vE '^tyyoj-judge-' || true); do
    rpol="$(podman inspect "$cname" --format '{{.HostConfig.RestartPolicy.Name}}' 2>/dev/null || echo none)"
    echo "    restart_policy($cname) = $rpol"
  done
else
  echo "  - Podman socket unavailable for current user."
fi

echo ""
echo "[4] Port 7729 Live Health Check:"
if health_json="$(curl -fsS --max-time 3 http://127.0.0.1:7729/api/health 2>/dev/null)"; then
  echo "  - http://127.0.0.1:7729/api/health -> $health_json"
else
  echo "  - http://127.0.0.1:7729/api/health -> UNREACHABLE"
fi
echo "=========================================================="
