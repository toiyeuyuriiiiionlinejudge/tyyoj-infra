#!/usr/bin/env python3
"""E2E verification of Per-Judge Auto-Start Watchdog, Crash Reporting & Circuit Breaker.

Covers:
1. Strict RBAC (401 guests, 403 regular users & non-privileged staff) + zero public leaks.
2. Container name validation (400 on traversal/injection), auto_start toggle, 409 online delete lock.
3. Live background watchdog auto-disable circuit breaker + persisted system_error_logs entry.
4. Manual POST /api/v2/admin/judges/:id/start pipeline + re-enable clearing active crash fields.
5. Local crashing Podman container diagnostics + secret redaction (when local image is available).
5b. TCP bridge handshake reconnect clearing active crash state while preserving system_error_logs.
6. Stale offline judge cleanup & compiled frontend UI symbol verification.
"""

import glob
import json
import os
import random
import re
import shutil
import socket
import string
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path

BASE_URL = os.environ.get("TYYOJ_BASE_URL", "http://127.0.0.1:17729").rstrip("/")
API_BASE = f"{BASE_URL}/api/v2"
BRIDGE_HOST = os.environ.get("TYYOJ_BRIDGE_HOST", "127.0.0.1")
BRIDGE_PORT = int(os.environ.get("TYYOJ_BRIDGE_PORT", "19999"))
ROOT_DIR = Path(__file__).resolve().parent.parent.parent


def encode_bridge_packet(payload: dict) -> bytes:
    compressed = zlib.compress(json.dumps(payload).encode("utf-8"))
    return struct.pack("!I", len(compressed)) + compressed


def recv_bridge_packet(sock: socket.socket) -> dict:
    hdr = b""
    while len(hdr) < 4:
        chunk = sock.recv(4 - len(hdr))
        if not chunk:
            raise EOFError("Bridge socket closed while reading length header")
        hdr += chunk
    (length,) = struct.unpack("!I", hdr)
    body = b""
    while len(body) < length:
        chunk = sock.recv(length - len(body))
        if not chunk:
            raise EOFError("Bridge socket closed while reading packet payload")
        body += chunk
    return json.loads(zlib.decompress(body).decode("utf-8"))


def rand_suf(n: int = 6) -> str:
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=n))


def print_pass(msg: str) -> None:
    print(f"  [PASS] {msg}")


def print_fail(msg: str) -> None:
    print(f"  [FAIL] {msg}", file=sys.stderr)
    sys.exit(1)


def http_json(
    path: str,
    method: str = "GET",
    data=None,
    token: str | None = None,
    expected_status: int | tuple[int, ...] | None = 200,
    timeout: float = 35.0,
):
    url = path if path.startswith("http") else f"{API_BASE}{path}"
    headers = {"Accept": "application/json"}
    body = None
    if data is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(data).encode("utf-8")
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    status = 0
    raw = b""
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = resp.status
            raw = resp.read()
    except urllib.error.HTTPError as err:
        status = err.code
        raw = err.read()

    if expected_status is not None:
        allowed = (expected_status,) if isinstance(expected_status, int) else expected_status
        if status not in allowed:
            print_fail(
                f"{method} {path} expected HTTP {allowed}, got {status}: {raw.decode('utf-8', 'replace')}"
            )

    try:
        parsed = json.loads(raw.decode("utf-8", "replace")) if raw else {}
    except json.JSONDecodeError:
        parsed = {"raw": raw.decode("utf-8", "replace")}
    return status, parsed


def register_user(username: str, password: str) -> tuple[int, str]:
    email = f"{username}@tyyoj-test.local"
    _, reg = http_json(
        "/register",
        method="POST",
        data={"username": username, "email": email, "password": password},
        expected_status=(200, 201),
    )
    uid = reg.get("user_id") or reg.get("data", {}).get("id")
    _, login = http_json(
        "/auth/login",
        method="POST",
        data={"username": username, "password": password},
        expected_status=200,
    )
    tok = login["token"]
    if not uid:
        _, me = http_json("/me", token=tok, expected_status=200)
        uid = me.get("data", {}).get("id")
    return int(uid), tok


def find_judge(judges: list[dict], jid: int) -> dict | None:
    for j in judges:
        if j.get("id") == jid:
            return j
    return None


def main() -> None:
    print("==========================================================")
    print("  TYYOJ Judge Auto-Start & Crash Circuit Breaker E2E      ")
    print("==========================================================")

    suffix = rand_suf()
    pwd = f"CircuitTest!{suffix}9A"

    # Authenticate admin (owner) & create regular user + curator staff without global admin tier
    _, admin_login = http_json(
        "/auth/login",
        method="POST",
        data={"username": "admin", "password": "admin"},
        expected_status=200,
    )
    admin_tok = admin_login["token"]

    _, regular_tok = register_user(f"jwatch_reg_{suffix}", pwd)
    staff_uid, staff_tok = register_user(f"jwatch_curator_{suffix}", pwd)
    http_json(
        f"/admin/users/{staff_uid}",
        method="PUT",
        data={"is_staff": True, "admin_tier": "curator"},
        token=admin_tok,
        expected_status=200,
    )
    print_pass("Authenticated owner, regular contestant, and curator staff account")

    created_judge_id: int | None = None
    crash_container_name = f"tyyoj-crash-exit137-{suffix}"
    cleanup_crash_container = False

    try:
        # ------------------------------------------------------------------
        # Test 1: Public endpoints redact internals & strict owner/super_admin RBAC
        # ------------------------------------------------------------------
        for ep in ("/status", "/judges"):
            _, pub_guest = http_json(ep, token=None, expected_status=200)
            _, pub_user = http_json(ep, token=regular_tok, expected_status=200)
            for label, payload in (("guest", pub_guest), ("regular", pub_user)):
                rows = payload.get("data", [])
                if not isinstance(rows, list) or len(rows) == 0:
                    print_fail(f"Expected non-empty judge list on {ep} ({label}): {payload}")
                forbidden_keys = {
                    "container_name",
                    "effective_container_name",
                    "auto_start",
                    "auto_start_disabled_by_crash",
                    "last_auto_start_at",
                    "last_crash_at",
                    "last_crash_reason",
                    "last_crash_error_id",
                    "ping_ms",
                    "load",
                    "storage_roots",
                    "grading_slots",
                    "is_blocked",
                    "description",
                    "start_time",
                }
                for item in rows:
                    leaked = forbidden_keys.intersection(item.keys())
                    if leaked:
                        print_fail(f"Public {ep} ({label}) leaked sensitive keys: {sorted(leaked)}")

        # Find an existing online judge to verify 409 deletion protection
        _, initial_admin = http_json("/admin/judges", token=admin_tok, expected_status=200)
        adm_list = initial_admin.get("data", [])
        online_judge = next((j for j in adm_list if j.get("online")), None)
        if not online_judge:
            print_fail(f"Expected at least 1 online judge in test harness: {adm_list}")

        # Guest -> 401; regular & curator -> 403 across all admin judge control endpoints
        target_jid = online_judge["id"]
        rbac_probes = [
            ("GET", "/admin/judges", None),
            ("GET", "/admin/judges/containers", None),
            ("PUT", f"/admin/judges/{target_jid}/auto-start", {"auto_start": False}),
            ("POST", f"/admin/judges/{target_jid}/start", None),
            ("DELETE", f"/admin/judges/{target_jid}", None),
        ]
        for method, path, body in rbac_probes:
            http_json(path, method=method, data=body, token=None, expected_status=401)
            http_json(path, method=method, data=body, token=regular_tok, expected_status=403)
            http_json(path, method=method, data=body, token=staff_tok, expected_status=403)

        _, ctrs_resp = http_json("/admin/judges/containers", token=admin_tok, expected_status=200)
        if not isinstance(ctrs_resp.get("data"), list) or "reachable" not in ctrs_resp:
            print_fail(f"Unexpected /admin/judges/containers payload: {ctrs_resp}")
        for entry in ctrs_resp["data"]:
            for k in ("name", "state", "status", "image"):
                if k not in entry:
                    print_fail(f"Container entry missing '{k}': {entry}")
            low_name = str(entry["name"]).lower()
            if any(bad in low_name for bad in ("postgres", "redis", "nginx", "cloudflared", "backend")):
                print_fail(f"Non-judge container leaked into /admin/judges/containers: {entry}")
        print_pass("Test 1: Strict owner/super_admin RBAC (401/403), container inventory & zero public leaks verified")

        # ------------------------------------------------------------------
        # Test 2: Container name validation, auto_start toggle & online delete lock
        # ------------------------------------------------------------------
        http_json(
            f"/admin/judges/{target_jid}",
            method="DELETE",
            token=admin_tok,
            expected_status=409,
        )

        # Create dedicated offline judge with auto_start = False initially
        test_judge_name = f"cb-watch-{suffix}"
        _, created = http_json(
            "/admin/judges",
            method="POST",
            data={
                "name": test_judge_name,
                "description": "Circuit Breaker Test Judge",
                "supported_languages": ["CPP14", "PY3"],
                "auto_start_container": False,
                "auto_start": False,
                "container_name": "tyyoj-nonexistent-crash-test",
            },
            token=admin_tok,
            expected_status=201,
        )
        created_judge_id = created.get("id") or created.get("judge", {}).get("id")
        if not created_judge_id:
            print_fail(f"Failed retrieving created test judge ID: {created}")
        created_auth_key = str(created.get("auth_key") or "")
        if not created_auth_key:
            print_fail(f"Failed retrieving created judge plaintext auth_key: {created}")

        # Reject invalid container names (path traversal, spaces, shell metachars, >128 chars)
        for bad_cname in ("../evil", "; rm -rf /", "bad name", "-badstart", "x" * 129, "a/../b"):
            http_json(
                f"/admin/judges/{created_judge_id}/auto-start",
                method="PUT",
                data={"auto_start": True, "container_name": bad_cname},
                token=admin_tok,
                expected_status=400,
            )
            http_json(
                f"/admin/judges/{created_judge_id}",
                method="PUT",
                data={"container_name": bad_cname},
                token=admin_tok,
                expected_status=400,
            )

        # Toggle auto_start cleanly on/off and verify fallback to judge name when container_name == ""
        _, cleared = http_json(
            f"/admin/judges/{created_judge_id}/auto-start",
            method="PUT",
            data={"auto_start": False, "container_name": ""},
            token=admin_tok,
            expected_status=200,
        )
        if cleared.get("judge", {}).get("effective_container_name") != test_judge_name:
            print_fail(f"Expected empty container_name to fall back to '{test_judge_name}': {cleared}")
        print_pass("Test 2: Validation, online-delete 409 guard & container fallback verified")

        # ------------------------------------------------------------------
        # Test 3: Live Background Watchdog trips Circuit Breaker & logs crash
        # ------------------------------------------------------------------
        http_json(
            f"/admin/judges/{created_judge_id}/auto-start",
            method="PUT",
            data={
                "auto_start": True,
                "container_name": "tyyoj-nonexistent-crash-test",
            },
            token=admin_tok,
            expected_status=200,
        )

        tripped_row = None
        deadline = time.time() + 20.0
        while time.time() < deadline:
            _, adm_res = http_json("/admin/judges", token=admin_tok, expected_status=200)
            cand = find_judge(adm_res.get("data", []), created_judge_id)
            if cand and cand.get("auto_start_disabled_by_crash") is True:
                tripped_row = cand
                break
            time.sleep(0.5)

        if not tripped_row:
            print_fail("Test 3: Background judge watchdog did not trip circuit breaker within 20s")

        err_id_auto = tripped_row.get("last_crash_error_id", "")
        if (
            tripped_row.get("auto_start") is not False
            or tripped_row.get("auto_start_disabled_by_crash") is not True
            or not tripped_row.get("last_auto_start_at")
            or not tripped_row.get("last_crash_at")
            or not str(tripped_row.get("last_crash_reason", "")).strip()
            or not re.fullmatch(r"ERR-\d{8}-[0-9A-F]{6}", err_id_auto)
        ):
            print_fail(f"Test 3: Unexpected judge state after watchdog circuit break: {tripped_row}")

        _, logs_res = http_json(
            f"/admin/logs?q={urllib.parse.quote(err_id_auto)}&resolved=all",
            token=admin_tok,
            expected_status=200,
        )
        matched_logs = [l for l in logs_res.get("data", []) if l.get("error_id") == err_id_auto]
        if (
            len(matched_logs) != 1
            or matched_logs[0].get("subsystem") != "judge"
            or matched_logs[0].get("severity") != "critical"
            or not matched_logs[0].get("admin_detail")
        ):
            print_fail(f"Test 3: Expected persisted critical judge error log for {err_id_auto}: {logs_res}")
        print_pass(f"Test 3: Live watchdog automatically flipped auto_start=false and logged {err_id_auto}")

        # ------------------------------------------------------------------
        # Test 4: Re-enable clears flag; Manual POST /start shares circuit breaker
        # ------------------------------------------------------------------
        _, re_enabled = http_json(
            f"/admin/judges/{created_judge_id}/auto-start",
            method="PUT",
            data={"auto_start": True, "container_name": "tyyoj-nonexistent-crash-test"},
            token=admin_tok,
            expected_status=200,
        )
        re_judge = re_enabled.get("judge", {})
        if (
            re_judge.get("auto_start") is not True
            or re_judge.get("auto_start_disabled_by_crash") is not False
            or re_judge.get("last_crash_at") is not None
            or re_judge.get("last_crash_reason") not in (None, "")
            or re_judge.get("last_crash_error_id") not in (None, "")
        ):
            print_fail(f"Test 4: Re-enabling auto_start must clear all active crash fields: {re_enabled}")

        _, preserved_auto_logs = http_json(
            f"/admin/logs?q={urllib.parse.quote(err_id_auto)}&resolved=all",
            token=admin_tok,
            expected_status=200,
        )
        if not any(l.get("error_id") == err_id_auto for l in preserved_auto_logs.get("data", [])):
            print_fail(f"Test 4: Historical error {err_id_auto} was deleted when re-enabling auto_start!")

        st_man, man_resp = http_json(
            f"/admin/judges/{created_judge_id}/start",
            method="POST",
            token=admin_tok,
            expected_status=(500, 502),
        )
        err_id_manual = man_resp.get("error_id", "")
        if (
            not re.fullmatch(r"ERR-\d{8}-[0-9A-F]{6}", err_id_manual)
            or man_resp.get("subsystem") != "judge"
            or not man_resp.get("detail")
            or not man_resp.get("diagnostics")
            or "available_judge_containers" not in (man_resp.get("diagnostics", {}).get("extra") or {})
        ):
            print_fail(f"Test 4: Manual start failure ({st_man}) missing error_id/diagnostics: {man_resp}")

        _, post_manual_list = http_json("/admin/judges", token=admin_tok, expected_status=200)
        after_manual = find_judge(post_manual_list.get("data", []), created_judge_id)
        if (
            not after_manual
            or after_manual.get("auto_start") is not False
            or after_manual.get("auto_start_disabled_by_crash") is not True
            or after_manual.get("last_crash_error_id") != err_id_manual
        ):
            print_fail(f"Test 4: Manual start failed to trip circuit breaker cleanly: {after_manual}")

        _, man_logs = http_json(
            f"/admin/logs?q={urllib.parse.quote(err_id_manual)}&resolved=all",
            token=admin_tok,
            expected_status=200,
        )
        if not any(l.get("error_id") == err_id_manual and l.get("subsystem") == "judge" for l in man_logs.get("data", [])):
            print_fail(f"Test 4: Manual crash {err_id_manual} not persisted in system_error_logs: {man_logs}")
        print_pass(f"Test 4: Manual start & shared crash circuit breaker persisted {err_id_manual}")

        # ------------------------------------------------------------------
        # Test 5: Real crashing container exit 137 + secret redaction (if local image exists)
        # ------------------------------------------------------------------
        podman_bin = shutil.which("podman")
        if podman_bin:
            img_check = subprocess.run(
                [podman_bin, "image", "exists", "localhost/tyyoj-judge:latest"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if img_check.returncode == 0:
                fake_secret = f"tyyoj_{'ab12' * 8}"
                mk = subprocess.run(
                    [
                        podman_bin,
                        "create",
                        "--name",
                        crash_container_name,
                        "--entrypoint",
                        "/bin/sh",
                        "localhost/tyyoj-judge:latest",
                        "-c",
                        f"echo 'FATAL crash diag token={fake_secret}' >&2; exit 137",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                if mk.returncode == 0:
                    cleanup_crash_container = True
                    http_json(
                        f"/admin/judges/{created_judge_id}/auto-start",
                        method="PUT",
                        data={"auto_start": True, "container_name": crash_container_name},
                        token=admin_tok,
                        expected_status=200,
                    )
                    _, c_resp = http_json(
                        f"/admin/judges/{created_judge_id}/start",
                        method="POST",
                        token=admin_tok,
                        expected_status=(500, 502),
                    )
                    c_err_id = c_resp.get("error_id", "")
                    serialized = json.dumps(c_resp)
                    if fake_secret in serialized:
                        print_fail(f"Test 5: Leaked secret token in crash diagnostics: {c_resp}")
                    if "137" not in serialized:
                        print_fail(f"Test 5: Expected exit code 137 captured in diagnostics: {c_resp}")
                    _, c_logs = http_json(
                        f"/admin/logs?q={urllib.parse.quote(c_err_id)}&resolved=all",
                        token=admin_tok,
                        expected_status=200,
                    )
                    if fake_secret in json.dumps(c_logs):
                        print_fail("Test 5: Secret leaked into system_error_logs DB row!")
                    print_pass(f"Test 5: Crashing Podman container exit 137 + redacted logs verified ({c_err_id})")
                else:
                    print_pass("Test 5: Podman container create unavailable in test env; skipping exit-137 container subtest")
            else:
                print_pass("Test 5: Local localhost/tyyoj-judge:latest absent; skipping exit-137 container subtest")

        # ------------------------------------------------------------------
        # Test 5b: TCP Bridge Handshake reconnect clears crash alert but keeps audit log
        # ------------------------------------------------------------------
        _, pre_conn_list = http_json("/admin/judges", token=admin_tok, expected_status=200)
        pre_conn = find_judge(pre_conn_list.get("data", []), created_judge_id)
        if not pre_conn or pre_conn.get("online") is not False or not pre_conn.get("last_crash_error_id"):
            print_fail(f"Test 5b: Expected offline crashed judge prior to TCP handshake: {pre_conn}")
        preserved_crash_err = str(pre_conn["last_crash_error_id"])

        with socket.create_connection((BRIDGE_HOST, BRIDGE_PORT), timeout=8.0) as sock:
            sock.settimeout(8.0)
            sock.sendall(
                encode_bridge_packet(
                    {
                        "type": "handshake",
                        "name": test_judge_name,
                        "key": created_auth_key,
                        "problems": [],
                    }
                )
            )
            ack = recv_bridge_packet(sock)
            if str(ack.get("status", "")).upper() != "OK":
                print_fail(f"Test 5b: Unexpected bridge handshake response: {ack}")

            online_row = None
            conn_deadline = time.time() + 8.0
            while time.time() < conn_deadline:
                _, cur_list = http_json("/admin/judges", token=admin_tok, expected_status=200)
                cand = find_judge(cur_list.get("data", []), created_judge_id)
                if cand and cand.get("online") is True:
                    online_row = cand
                    break
                time.sleep(0.2)

            if not online_row:
                print_fail("Test 5b: Judge did not transition to online=true after TCP handshake")

            if (
                online_row.get("auto_start_disabled_by_crash") is not False
                or online_row.get("last_crash_at") is not None
                or online_row.get("last_crash_reason") not in (None, "")
                or online_row.get("last_crash_error_id") not in (None, "")
            ):
                print_fail(f"Test 5b: Online judge still retains stale crash alert fields: {online_row}")

            _, status_res = http_json("/status", token=admin_tok, expected_status=200)
            status_row = find_judge(status_res.get("data", []), created_judge_id)
            if (
                not status_row
                or status_row.get("online") is not True
                or status_row.get("auto_start_disabled_by_crash") is not False
                or status_row.get("last_crash_at") is not None
                or status_row.get("last_crash_reason") not in (None, "")
                or status_row.get("last_crash_error_id") not in (None, "")
            ):
                print_fail(f"Test 5b: /api/v2/status returned stale crash fields for online judge: {status_row}")

            _, preserved_logs = http_json(
                f"/admin/logs?q={urllib.parse.quote(preserved_crash_err)}&resolved=all",
                token=admin_tok,
                expected_status=200,
            )
            if not any(l.get("error_id") == preserved_crash_err for l in preserved_logs.get("data", [])):
                print_fail(f"Test 5b: Historical crash record {preserved_crash_err} lost from system_error_logs!")

        off_deadline = time.time() + 8.0
        went_offline = False
        while time.time() < off_deadline:
            _, after_off = http_json("/admin/judges", token=admin_tok, expected_status=200)
            cand_off = find_judge(after_off.get("data", []), created_judge_id)
            if cand_off and cand_off.get("online") is False:
                went_offline = True
                if cand_off.get("auto_start_disabled_by_crash") is not False or cand_off.get("last_crash_error_id") not in (None, ""):
                    print_fail(f"Test 5b: Crash fields reappeared after clean disconnect: {cand_off}")
                break
            time.sleep(0.2)
        if not went_offline:
            print_fail("Test 5b: Judge did not return to online=false after closing bridge socket")
        print_pass(f"Test 5b: TCP handshake cleared active crash fields while preserving {preserved_crash_err} in logs")

        # ------------------------------------------------------------------
        # Test 6: Offline judge cleanup & compiled Frontend bundle markers
        # ------------------------------------------------------------------
        http_json(
            f"/admin/judges/{created_judge_id}",
            method="DELETE",
            token=admin_tok,
            expected_status=200,
        )
        created_judge_id = None

        dist_js = ""
        for fp in glob.glob(str(ROOT_DIR / "tyyoj-frontend" / "dist" / "assets" / "*.js")):
            dist_js += Path(fp).read_text(encoding="utf-8", errors="ignore") + "\n"
        for marker in (
            "auto_start_disabled_by_crash",
            "judge_crash_banner_title",
            "judge_start_crash_manual_title",
            "judge_view_error_details",
            "judge_autostart_toggle",
            "judge_start_now",
            "judge_container_picker_label",
            "judge_container_auto",
            "judge-container-select-",
            "100cqi",
        ):
            if marker not in dist_js:
                print_fail(f"Test 6: Expected UI symbol '{marker}' missing in frontend production bundle")
        print_pass("Test 6: Stale offline judge deletion & frontend crash circuit-breaker UI verified")

        print("")
        print("ALL JUDGE AUTO-START & CRASH CIRCUIT BREAKER E2E CHECKS PASSED!")
    finally:
        if created_judge_id is not None:
            http_json(f"/admin/judges/{created_judge_id}", method="DELETE", token=admin_tok, expected_status=None)
        if cleanup_crash_container:
            podman_bin = shutil.which("podman")
            if podman_bin:
                subprocess.run([podman_bin, "rm", "-f", crash_container_name], capture_output=True, timeout=10)


if __name__ == "__main__":
    main()
