#!/usr/bin/env python3
"""
TYYOJ Verification Suite #28:
1. Strict Production Data Isolation Guards (env vars, DB target, `/api/health` production check).
2. Owner-Only Cloudflared Web UI Configuration API, Secret Masking/Encryption, Validation,
   `config.yml` Synthesis (`http://tyyoj-nginx:7729`), and Podman Container Lifecycle.
3. Live Port 7729 Read-Only Ingress Verification (`/`, `/docs/`, `/logo.webp`, `/api/health`, `/api/v2/problems`).
"""

import glob
import http.server
import json
import os
import stat
import subprocess
import sys
import threading
import time
import urllib.request

from test_common import (
    BASE_URL,
    ROOT_DIR,
    api_json,
    login,
    print_fail,
    print_pass,
)


def run_guard_probe(extra_env: dict[str, str], label: str) -> None:
    """Verify importing `test_common` aborts immediately (non-zero exit) for unsafe env configs."""
    env = os.environ.copy()
    env.pop("TYYOJ_ENV", None)
    env.pop("NODE_ENV", None)
    env.pop("TYYOJ_DATABASE_URL", None)
    env.pop("DATABASE_URL", None)
    env["TYYOJ_IMPORT_NO_GUARD"] = "0"
    env.update(extra_env)

    script_dir = os.path.dirname(os.path.abspath(__file__))
    proc = subprocess.run(
        [sys.executable, "-c", "import test_common"],
        cwd=script_dir,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )
    if proc.returncode == 0:
        print_fail(f"Production guard failed to abort on {label}!")
    combined = (proc.stdout + proc.stderr).upper()
    if "ABORT" not in combined:
        print_fail(f"Production guard abort message missing for {label}: {proc.stdout} {proc.stderr}")
    print_pass(f"Production guard cleanly aborted on {label} (exit {proc.returncode})")


def test_production_guards() -> None:
    """Verify environment, database, script-level, and remote `/api/health` production blocks."""
    print("[1/4] Verifying strict production isolation guards...")
    run_guard_probe({"TYYOJ_ENV": "production", "TYYOJ_SKIP_HEALTH_GUARD": "1"}, "TYYOJ_ENV=production")
    run_guard_probe({"NODE_ENV": "production", "TYYOJ_SKIP_HEALTH_GUARD": "1"}, "NODE_ENV=production")
    run_guard_probe(
        {
            "TYYOJ_ENV": "test",
            "TYYOJ_DATABASE_URL": "postgres://tyyoj:tyyoj@127.0.0.1:5432/tyyoj",
            "TYYOJ_SKIP_HEALTH_GUARD": "1",
        },
        "TYYOJ_DATABASE_URL targeting primary '/tyyoj' DB",
    )

    # Mock /api/health returning environment='production'
    class MockHealthHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            body = json.dumps({"status": "ok", "environment": "production"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

    server = http.server.HTTPServer(("127.0.0.1", 0), MockHealthHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        run_guard_probe(
            {
                "TYYOJ_ENV": "test",
                "TYYOJ_DATABASE_URL": "postgres://tyyoj:tyyoj@127.0.0.1:5432/tyyoj_test",
                "TYYOJ_BASE_URL": f"http://127.0.0.1:{port}",
                "TYYOJ_SKIP_HEALTH_GUARD": "0",
            },
            "remote /api/health reporting environment='production'",
        )
    finally:
        server.shutdown()
        server.server_close()

    # Verify top-level test_all.sh aborts immediately under TYYOJ_ENV=production
    test_all_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "test_all.sh")
    env = os.environ.copy()
    env["TYYOJ_ENV"] = "production"
    proc = subprocess.run(["bash", test_all_path], env=env, capture_output=True, text=True, timeout=10)
    if proc.returncode == 0 or "ABORT" not in (proc.stdout + proc.stderr).upper():
        print_fail(f"test_all.sh failed to abort on TYYOJ_ENV=production: rc={proc.returncode} {proc.stdout} {proc.stderr}")
    print_pass("test_all.sh top-level guard aborted on TYYOJ_ENV=production")

    # Verify active target reports isolated test environment
    health = api_json("/health", expected_status=200)
    if health.get("environment") != "test" or health.get("database") != "up" or health.get("redis") != "up":
        print_fail(f"Isolated target health mismatch: {health}")
    print_pass(f"Isolated test target verified: environment={health.get('environment')}, db={health.get('database')}, redis={health.get('redis')}")


def find_existing_nginx_container() -> tuple[str | None, list[str]]:
    """Return running Nginx container name and its Podman networks if present (test-only under TYYOJ_ENV=test)."""
    ps = subprocess.run(["podman", "ps", "--format", "{{.Names}}"], capture_output=True, text=True, timeout=10)
    if ps.returncode != 0:
        return None, []
    is_test = os.environ.get("TYYOJ_ENV", "").strip().lower() == "test"
    names = [n.strip() for n in ps.stdout.splitlines() if n.strip()]
    preferred = ("tyyoj-nginx-test",) if is_test else ("tyyoj-nginx", "tyyoj-nginx-prod")
    for name in preferred:
        if name in names:
            insp = subprocess.run(
                ["podman", "inspect", name, "--format", "{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            return name, [x for x in insp.stdout.split() if x]
    for name in names:
        low = name.lower()
        is_nginx = "_tyyoj-nginx" in low or "-tyyoj-nginx" in low
        env_ok = ("test" in low or "probe" in low) if is_test else ("test" not in low and "probe" not in low)
        if is_nginx and env_ok:
            insp = subprocess.run(
                ["podman", "inspect", name, "--format", "{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            return name, [x for x in insp.stdout.split() if x]
    return None, []


def test_cloudflared_rbac_and_lifecycle() -> None:
    """Verify Owner-only RBAC, encrypted secret masking, YAML generation, Nginx network attachment, and lifecycle."""
    print("[2/4] Verifying Cloudflared RBAC, validation, secret masking & Podman container lifecycle...")
    owner_tok = login("admin", "admin")
    user_tok = login("contestant", "contestant")

    # Non-owner must receive 403 across all Cloudflared endpoints
    for method, ep, payload in [
        ("GET", "/admin/cloudflared", None),
        ("PUT", "/admin/cloudflared", {"enabled": False}),
        ("POST", "/admin/cloudflared/restart", {}),
        ("GET", "/admin/cloudflared/logs", None),
    ]:
        api_json(ep, method=method, data=payload, token=user_tok, expected_status=403)
    print_pass("Non-owner user blocked with 403 on all /admin/cloudflared endpoints")

    # Initial GET by owner returns default ingress http://tyyoj-nginx:7729 and origin health telemetry
    initial = api_json("/admin/cloudflared", token=owner_tok, expected_status=200)
    cfg = initial.get("data", {})
    ingress = cfg.get("ingress_rules", [])
    if not any(r.get("service") == "http://tyyoj-nginx:7729" for r in ingress):
        print_fail(f"Default ingress rule http://tyyoj-nginx:7729 missing: {ingress}")
    yaml_preview = cfg.get("config_yml_preview", "")
    if "http://tyyoj-nginx:7729" not in yaml_preview or "ingress:" not in yaml_preview:
        print_fail(f"Generated YAML preview missing default ingress: {yaml_preview}")
    init_rt = cfg.get("runtime", {})
    if init_rt.get("origin_url") != "http://tyyoj-nginx:7729/api/health":
        print_fail(f"Expected initial origin_url='http://tyyoj-nginx:7729/api/health', got: {init_rt}")
    print_pass("Owner GET /admin/cloudflared defaults to catch-all ingress http://tyyoj-nginx:7729")

    # Invalid protocol & invalid ingress scheme rejected with 400
    api_json(
        "/admin/cloudflared",
        method="PUT",
        data={"protocol": "invalid-proto"},
        token=owner_tok,
        expected_status=400,
    )
    api_json(
        "/admin/cloudflared",
        method="PUT",
        data={"ingress_rules": [{"hostname": "bad.example.com", "path": "", "service": "file:///etc/passwd"}]},
        token=owner_tok,
        expected_status=400,
    )
    print_pass("Invalid Cloudflared protocol and unsafe file:// ingress rejected cleanly with 400")

    # Owner configures QUIC tunnel with syntactically valid synthetic JWT/base64 JSON token
    # so the real cloudflared runtime stays active cleanly during socket lifecycle probes.
    secret_payload = json.dumps(
        {
            "a": "0" * 32,
            "t": "00000000-0000-4000-8000-000000000000",
            "s": "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
        },
        separators=(",", ":"),
    ).encode("utf-8")
    import base64

    secret_token = base64.b64encode(secret_payload).decode("ascii")
    cname = os.environ.get("TYYOJ_CLOUDFLARED_CONTAINER", "tyyoj-cloudflared")
    cf_dir = os.environ.get("TYYOJ_CLOUDFLARED_DIR", "/var/cloudflared")

    existing_nginx, existing_nets = find_existing_nginx_container()
    probe_net = None
    probe_nginx = None

    if existing_nginx and existing_nets:
        expected_nginx = existing_nginx
        expected_net = next((n for n in existing_nets if n not in ("podman", "bridge", "host", "none")), existing_nets[0])
    else:
        # Spin up a disposable isolated Podman network & compose-prefixed Nginx health stub
        # so Podman network inspection, aardvark-dns resolution & upstream check are proven end-to-end.
        pid = os.getpid()
        probe_net = f"tyyoj_cf_probe_net_{pid}"
        probe_nginx = f"probe_tyyoj-nginx_{pid}"
        subprocess.run(["podman", "rm", "-f", "-t", "0", probe_nginx], capture_output=True, text=True, timeout=15)
        subprocess.run(["podman", "network", "rm", probe_net], capture_output=True, text=True, timeout=15)
        subprocess.run(["podman", "network", "create", probe_net], check=True, capture_output=True, text=True, timeout=10)
        stub_py = (
            "import http.server, json\n"
            "class H(http.server.BaseHTTPRequestHandler):\n"
            "    def do_GET(self):\n"
            "        b = b'{\"status\":\"ok\"}'\n"
            "        self.send_response(200 if self.path == '/api/health' else 404)\n"
            "        self.send_header('Content-Type', 'application/json')\n"
            "        self.send_header('Content-Length', str(len(b)))\n"
            "        self.end_headers()\n"
            "        self.wfile.write(b)\n"
            "    def log_message(self, *a): pass\n"
            "http.server.HTTPServer(('0.0.0.0', 7729), H).serve_forever()\n"
        )
        run_stub = subprocess.run(
            [
                "podman",
                "run",
                "-d",
                "--name",
                probe_nginx,
                "--network",
                probe_net,
                "--network-alias",
                "tyyoj-nginx",
                "--pull=never",
                "--entrypoint",
                "python3",
                "localhost/tyyoj-judge:latest",
                "-c",
                stub_py,
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if run_stub.returncode != 0:
            print_fail(f"Failed starting probe Nginx container '{probe_nginx}': {run_stub.stderr}")
        for _ in range(25):
            hc = subprocess.run(
                [
                    "podman",
                    "exec",
                    probe_nginx,
                    "python3",
                    "-c",
                    "import urllib.request; urllib.request.urlopen('http://127.0.0.1:7729/api/health', timeout=1)",
                ],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if hc.returncode == 0:
                break
            time.sleep(0.2)
        else:
            print_fail(f"Probe Nginx container '{probe_nginx}' did not become healthy on port 7729")
        expected_nginx = probe_nginx
        expected_net = probe_net

    try:
        updated = api_json(
            "/admin/cloudflared",
            method="PUT",
            data={
                "enabled": True,
                "auth_mode": "token",
                "tunnel_token": secret_token,
                "protocol": "quic",
                "edge_ip_version": "4",
                "ha_connections": 4,
                "loglevel": "info",
                "transport_loglevel": "warn",
                "metrics_enabled": True,
                "metrics_port": 2000,
                "no_autoupdate": True,
                "grace_period_seconds": 30,
                "retries": 5,
                "ingress_rules": [
                    {
                        "hostname": "oj.example.com",
                        "path": "",
                        "service": "http://tyyoj-nginx:7729",
                        "origin_server_name": "oj.example.com",
                        "http_host_header": "oj.example.com",
                    },
                    {"hostname": "", "path": "", "service": "http_status:404"},
                ],
            },
            token=owner_tok,
            expected_status=200,
        )

        if secret_token in json.dumps(updated):
            print_fail("Plaintext tunnel_token leaked in PUT response!")
        up_cfg = updated.get("data", {})
        if not up_cfg.get("has_token") or up_cfg.get("protocol") != "quic" or up_cfg.get("ha_connections") != 4:
            print_fail(f"Unexpected Cloudflared config after PUT: {up_cfg}")

        fetched = api_json("/admin/cloudflared", token=owner_tok, expected_status=200)
        if secret_token in json.dumps(fetched):
            print_fail("Plaintext tunnel_token leaked in subsequent GET response!")
        gen_yaml = fetched.get("data", {}).get("config_yml_preview", "")
        for expected_snippet in ("protocol: quic", "edge-ip-version: 4", "ha-connections: 4", "http://tyyoj-nginx:7729", "http_status:404"):
            if expected_snippet not in gen_yaml:
                print_fail(f"Generated config.yml missing '{expected_snippet}':\n{gen_yaml}")

        cfg_path = os.path.join(cf_dir, "config.yml")
        if not os.path.isfile(cfg_path):
            print_fail(f"Persisted config.yml not created at {cfg_path}")
        cfg_mode = stat.S_IMODE(os.stat(cfg_path).st_mode)
        if cfg_mode != 0o600:
            print_fail(f"Expected 0600 permissions on {cfg_path}, got {oct(cfg_mode)}")
        with open(cfg_path, "r", encoding="utf-8") as f:
            disk_yaml = f.read()
        if secret_token in disk_yaml:
            print_fail(f"Tunnel secret leaked into on-disk {cfg_path}!")

        # Inspect real Podman container provisioned by backend: security + network attachment
        insp = subprocess.run(["podman", "inspect", cname], capture_output=True, text=True, timeout=15)
        if insp.returncode != 0:
            print_fail(f"Podman container '{cname}' was not provisioned: {insp.stderr}")
        insp_data = json.loads(insp.stdout)[0]
        host_cfg = insp_data.get("HostConfig", {})
        net_map = insp_data.get("NetworkSettings", {}).get("Networks") or {}
        if expected_net not in net_map:
            print_fail(f"Expected '{cname}' attached to Nginx network '{expected_net}', got {list(net_map.keys())}")
        cfg_cmd = [str(x) for x in (insp_data.get("Config", {}).get("CreateCommand") or [])]
        if not host_cfg.get("ReadonlyRootfs"):
            print_fail(f"Expected ReadonlyRootfs=true on {cname}: {host_cfg}")
        cap_drop = [str(c).upper() for c in (host_cfg.get("CapDrop") or [])]
        if "ALL" not in cap_drop and "--cap-drop=ALL" not in cfg_cmd and not {"CAP_NET_BIND_SERVICE", "CAP_SETUID", "CAP_CHOWN"}.issubset(set(cap_drop)):
            print_fail(f"Expected all capabilities dropped on {cname}: CapDrop={cap_drop} cmd={cfg_cmd}")

        # Verify GET /admin/cloudflared reports accurate network, nginx_container & upstream reachability
        rt_get = fetched.get("data", {}).get("runtime", {})
        if rt_get.get("network") != expected_net or expected_net not in (rt_get.get("networks") or []):
            print_fail(f"Expected GET runtime.network='{expected_net}', got {rt_get}")
        if rt_get.get("nginx_container") != expected_nginx:
            print_fail(f"Expected GET runtime.nginx_container='{expected_nginx}', got {rt_get}")
        if rt_get.get("resolution_mode") != "nginx_container_dns":
            print_fail(f"Expected resolution_mode='nginx_container_dns', got {rt_get}")
        if rt_get.get("origin_reachable") is not True:
            print_fail(f"Expected origin_reachable=True on '{expected_net}', got {rt_get}")
        print_pass(f"Provisioned hardened Podman container '{cname}' on Nginx network '{expected_net}' (ReadonlyRootfs=True, CapDrop=ALL, origin reachable)")

        # Restart & inspect logs with secret redaction check
        time.sleep(0.5)
        rest_resp = api_json("/admin/cloudflared/restart", method="POST", data={}, token=owner_tok, expected_status=200)
        if rest_resp.get("status") != "success":
            print_fail(f"Unexpected restart response: {rest_resp}")
        rest_rt = rest_resp.get("runtime", {})
        if rest_rt.get("network") != expected_net or rest_rt.get("origin_reachable") is not True:
            print_fail(f"Restart runtime missing network/reachability: {rest_rt}")
        logs_resp = api_json("/admin/cloudflared/logs", token=owner_tok, expected_status=200)
        if not isinstance(logs_resp.get("logs"), list):
            print_fail(f"Expected logs array from /admin/cloudflared/logs: {logs_resp}")
        if secret_token in json.dumps(logs_resp):
            print_fail("Plaintext secret leaked in /admin/cloudflared/logs response!")
        print_pass("Cloudflared restart preserved Nginx network and sanitized log streaming")

        # Disable tunnel -> Podman container must be stopped and removed
        disabled = api_json(
            "/admin/cloudflared",
            method="PUT",
            data={"enabled": False},
            token=owner_tok,
            expected_status=200,
        )
        if disabled.get("data", {}).get("enabled") is not False:
            print_fail(f"Failed disabling Cloudflared: {disabled}")
        insp_after = subprocess.run(["podman", "inspect", cname], capture_output=True, text=True, timeout=10)
        if insp_after.returncode == 0:
            print_fail(f"Container '{cname}' still exists after disabling Cloudflared!")
        print_pass(f"Disabling Cloudflared stopped and removed Podman container '{cname}'")
    finally:
        if probe_nginx:
            subprocess.run(["podman", "rm", "-f", "-t", "0", probe_nginx], capture_output=True, text=True, timeout=15)
        if probe_net:
            subprocess.run(["podman", "network", "rm", probe_net], capture_output=True, text=True, timeout=15)

    if probe_nginx:
        fallback_get = api_json("/admin/cloudflared", token=owner_tok, expected_status=200).get("data", {}).get("runtime", {})
        if fallback_get.get("resolution_mode") != "host_gateway_fallback":
            print_fail(f"Expected resolution_mode='host_gateway_fallback' after probe Nginx removal, got {fallback_get}")
        print_pass("Verified host_gateway_fallback telemetry when no Podman Nginx container is running")


def test_live_port7729_readonly() -> None:
    """Verify the live Port 7729 ingress responds cleanly to read-only GET probes."""
    live_url = os.environ.get("TYYOJ_LIVE_URL", "http://127.0.0.1:7729").rstrip("/")
    print(f"[3/4] Checking live Port 7729 read-only ingress at {live_url}...")
    for path, marker in [
        ("/", "<div id=\"root\""),
        ("/docs/", "docsify"),
        ("/logo.webp", None),
        ("/api/health", "\"database\":\"up\""),
        ("/api/v2/problems", "\"data\""),
    ]:
        try:
            with urllib.request.urlopen(f"{live_url}{path}", timeout=5) as resp:
                if resp.status != 200:
                    print_fail(f"Live GET {live_url}{path} returned HTTP {resp.status}")
                raw = resp.read()
                if path == "/logo.webp":
                    if not (raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"):
                        print_fail(f"Invalid WebP bytes at {live_url}{path}")
                elif marker:
                    txt = raw.decode("utf-8", errors="ignore").lower()
                    if marker.lower() not in txt:
                        print_fail(f"Live GET {live_url}{path} missing marker '{marker}'")
        except Exception as e:
            print_fail(f"Live Port 7729 probe {live_url}{path} failed: {e}")
    print_pass(f"Live Port 7729 ingress healthy across SPA, /docs/, WebP logo, health, and REST API")


def test_frontend_cloudflared_bundle() -> None:
    """Confirm compiled Vite bundle exposes the Owner Cloudflared Admin tab & ingress defaults."""
    print("[4/4] Verifying frontend production bundle contains Cloudflared Admin UI...")
    js_files = glob.glob(os.path.join(ROOT_DIR, "tyyoj-frontend/dist/assets/*.js"))
    joined = "".join(open(p, encoding="utf-8", errors="ignore").read() for p in js_files)
    for marker in ("/api/v2/admin/cloudflared", "http://tyyoj-nginx:7729", "Cloudflared"):
        if marker not in joined:
            print_fail(f"Frontend dist bundle missing Cloudflared marker: {marker}")
    print_pass("Frontend dist bundle verified for Cloudflared Owner Admin UI")


def main() -> None:
    print("==========================================================")
    print("  TYYOJ CLOUDFLARED, PORT 7729 & PROD ISOLATION SUITE     ")
    print("==========================================================")
    test_production_guards()
    test_cloudflared_rbac_and_lifecycle()
    test_live_port7729_readonly()
    test_frontend_cloudflared_bundle()
    print("\n==========================================================")
    print("  ALL CLOUDFLARED & PRODUCTION ISOLATION CHECKS PASSED!   ")
    print("==========================================================")


if __name__ == "__main__":
    main()
