#!/usr/bin/env bash
# Stop ingress and workers before the API, keeping storage available until last.
prod_apps=(tyyoj-nginx-prod tyyoj-backup-prod tyyoj-judge-prod tyyoj-backend-prod tyyoj-ide-runner-prod
           tyyoj-realtime-prod tyyoj-media-prod tyyoj-docs-prod)

stop_prod_apps() {
  local app
  for app in "${prod_apps[@]}"; do
    podman stop --ignore --time 30 "$app"
  done
}

prod_http_url() {
  local host="${TYYOJ_HTTP_BIND:-127.0.0.1}"
  local port="${TYYOJ_HTTP_PORT:-7729}"
  if [[ "$host" == 0.0.0.0 ]]; then host=127.0.0.1; fi
  printf 'http://%s:%s' "$host" "$port"
}

check_prod_ports() {
  local http bridge exp_http exp_bridge
  exp_http="${TYYOJ_HTTP_BIND:-127.0.0.1}:${TYYOJ_HTTP_PORT:-7729}"
  exp_bridge="${TYYOJ_BRIDGE_BIND:-127.0.0.1}:${TYYOJ_BRIDGE_PORT:-9999}"
  http="$(podman port tyyoj-nginx-prod 7729/tcp)"
  bridge="$(podman port tyyoj-backend-prod 9999/tcp)"
  if [[ "$http" != "$exp_http" || "$bridge" != "$exp_bridge" ]]; then
    echo "Unexpected published addresses (HTTP $http, bridge $bridge). Stopping ingress and API." >&2
    podman stop --ignore --time 30 tyyoj-nginx-prod tyyoj-backend-prod
    return 1
  fi
}
