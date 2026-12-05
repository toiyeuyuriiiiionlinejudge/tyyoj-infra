#!/usr/bin/env python3
"""
TYYOJ Verification Suite #38:
1. Strict DB-verified RBAC error response shaping:
   - Guests, regular users, and content_admin/curator receive ONLY `{ error, error_id }`
     even when spoofed headers (`X-Debug`, `X-Admin`) or `?debug=1` query params are sent.
   - Only DB-verified global admins (`owner` / `super_admin` / `is_superuser`) receive
     `subsystem`, `detail`, and `diagnostics`.
2. Central DB error logging (`system_error_logs`), `error_id` correlation (`ERR-YYYYMMDD-XXXXXX`),
   write-only `POST /api/v2/client-errors`, secret redaction (`[REDACTED]`), resolve toggle,
   and log pruning (`/api/v2/admin/logs*`).
3. Structured Cloudflared container failure diagnostics (early crash exit code + redacted logs)
   and rootless Podman Unix socket health check.
4. Frontend production bundle verification for `/admin?tab=logs` & `error_id` alerts.
"""

import glob
import json
import os
import re
import socket
import subprocess

from test_common import (
    BASE_URL,
    ROOT_DIR,
    api_json,
    assert_sanitized,
    http_raw,
    login,
    print_fail,
    print_pass,
    rand_suffix,
    request_json_tuple,
)

ERROR_ID_RE = re.compile(r"^ERR-\d{8}-[A-Z0-9]{4,}$")


def _extract_error_id(payload: object, label: str) -> str:
    """Assert payload has `error` + matching `error_id` and return `error_id`."""
    if not isinstance(payload, dict):
        print_fail(f"Expected dict error JSON for {label}, got {type(payload).__name__}: {payload}")
    err = payload.get("error")
    eid = payload.get("error_id")
    if not isinstance(err, str) or not err.strip():
        print_fail(f"Missing generic 'error' string for {label}: {payload}")
    if not isinstance(eid, str) or not ERROR_ID_RE.match(eid):
        print_fail(f"Missing or malformed 'error_id' for {label}: {payload}")
    return eid


def _assert_no_admin_fields(payload: dict, label: str) -> None:
    """Assert non-global-admin callers never see diagnostic or internal error keys."""
    forbidden = (
        "detail",
        "diagnostics",
        "subsystem",
        "stderr",
        "stdout",
        "hint",
        "admin_detail",
        "diagnostics_json",
    )
    leaked = [k for k in forbidden if k in payload and payload[k] is not None]
    if leaked:
        print_fail(f"Admin diagnostic keys leaked to {label}: {leaked} -> {payload}")
    assert_sanitized(payload, label)


def _create_staff_user(owner_tok: str, role_tier: str, prefix: str) -> tuple[int, str]:
    """Create a fresh account with `role_tier` (`content_admin` or `super_admin`) and log in."""
    uname = f"{prefix}_{rand_suffix(6)}"
    pwd = f"TyyojTest!2026_{rand_suffix(4)}"
    created = api_json(
        "/admin/users",
        method="POST",
        token=owner_tok,
        expected_status=201,
        data={
            "username": uname,
            "first_name": "Suite",
            "last_name": role_tier,
            "email": f"{uname}@example.com",
            "password": pwd,
            "is_active": True,
            "admin_tier": role_tier,
        },
    )
    data_obj = created.get("data") if isinstance(created.get("data"), dict) else {}
    user_obj = (
        data_obj.get("user")
        if isinstance(data_obj.get("user"), dict)
        else created.get("user")
        if isinstance(created.get("user"), dict)
        else data_obj or created
    )
    uid = int(user_obj.get("id") or 0)
    if uid <= 0:
        print_fail(f"Failed reading user ID from created {role_tier}: {created}")
    tok = login(uname, pwd)
    return uid, tok


def main() -> None:
    """Run all DB error logging, RBAC shaping, and Cloudflared diagnostics assertions."""
    print("==========================================================")
    print("  TYYOJ ERROR LOGGING, RBAC DIAGNOSTICS & CLOUDFLARED     ")
    print("==========================================================")

    owner_tok = login("admin", "admin")
    user_tok = login("contestant", "contestant")
    _, content_tok = _create_staff_user(owner_tok, "content_admin", "errlog_cadmin")
    _, sadmin_tok = _create_staff_user(owner_tok, "super_admin", "errlog_sadmin")

    # [1/6] Non-global-admin error response shaping + header/query spoofing immunity
    print("[1/6] Verifying non-admin responses never expose internals (even with spoofed flags)...")
    recorded_user_eid = None
    spoof_headers_base = {
        "X-Debug": "true",
        "X-Admin": "true",
        "X-Show-Diagnostics": "1",
        "Accept": "application/json",
    }
    for label, tok, method, path in [
        ("guest", None, "GET", "/api/v2/problem/no_such_prob_errlog_999?debug=1&diagnostics=1"),
        ("contestant", user_tok, "POST", "/api/v2/problem/no_such_prob_errlog_999/submit?debug=1"),
        ("content_admin", content_tok, "GET", "/api/v2/problem/no_such_prob_errlog_999?debug=1"),
    ]:
        hdrs = dict(spoof_headers_base)
        if tok:
            hdrs["Authorization"] = f"Bearer {tok}"
        body = {} if method == "POST" else None
        status, _, raw = http_raw(method, path, body=body, headers=hdrs, base_url=BASE_URL)
        if status < 400:
            print_fail(f"Expected >= 400 error status for {label} on {method} {path}, got {status}")
        payload = json.loads(raw.decode("utf-8"))
        eid = _extract_error_id(payload, label)
        _assert_no_admin_fields(payload, label)
        if label == "contestant":
            recorded_user_eid = eid
    assert recorded_user_eid is not None
    print_pass(f"Non-admin callers received sanitized error + error_id only (e.g. {recorded_user_eid})")

    # [2/6] Strict RBAC on /api/v2/admin/logs*
    print("[2/6] Verifying /api/v2/admin/logs* blocks guests (401) and non-global-admins (403)...")
    for method, ep, payload in [
        ("GET", "/api/v2/admin/logs", None),
        ("GET", "/api/v2/admin/logs/1", None),
        ("POST", "/api/v2/admin/logs/1/resolve", {"is_resolved": True}),
        ("DELETE", "/api/v2/admin/logs/prune?older_than_days=30", None),
    ]:
        st_guest, _ = request_json_tuple(method, ep, data=payload, token=None)
        if st_guest != 401:
            print_fail(f"Expected 401 for guest on {method} {ep}, got {st_guest}")
        for role_label, rtok in [("contestant", user_tok), ("content_admin", content_tok)]:
            st_non_admin, _ = request_json_tuple(method, ep, data=payload, token=rtok)
            if st_non_admin != 403:
                print_fail(f"Expected 403 for {role_label} on {method} {ep}, got {st_non_admin}")

    sadmin_logs = api_json("/admin/logs?per_page=10", token=sadmin_tok, expected_status=200)
    if not isinstance(sadmin_logs.get("data"), list) or not isinstance(sadmin_logs.get("summary"), dict):
        print_fail(f"Expected paginated data + summary for super_admin on /admin/logs: {sadmin_logs}")
    print_pass("/api/v2/admin/logs* strictly enforces RequireGlobalAdmin (owner & super_admin only)")

    # [3/6] Write-only client error reporting + automatic secret redaction
    print("[3/6] Verifying POST /api/v2/client-errors and [REDACTED] secret scrubbing...")
    st_g_ce, _ = request_json_tuple(
        "POST",
        "/api/v2/client-errors",
        data={"user_message": "unauthenticated probe"},
        token=None,
    )
    if st_g_ce != 401:
        print_fail(f"Expected 401 for guest on POST /api/v2/client-errors, got {st_g_ce}")

    sim_secret = "SuperSecretTokenValue9999999999999999"
    sim_db_pwd = "SuperDbSecretPass987"
    sim_bearer = "tyyoj_0123456789abcdef0123456789abcdef"
    ce_resp = api_json(
        "/client-errors",
        method="POST",
        token=user_tok,
        expected_status=201,
        data={
            "severity": "error",
            "subsystem": "problem",
            "path": "/problem/ERR_PROBE",
            "user_message": "Problem submit button failed",
            "detail": (
                f"TUNNEL_TOKEN={sim_secret} "
                f"postgres://tyyoj:{sim_db_pwd}@127.0.0.1:5432/tyyoj"
            ),
            "context": {
                "auth_header": f"Authorization: Bearer {sim_bearer}",
                "route": "/problem/ERR_PROBE",
            },
        },
    )
    ce_eid = ce_resp.get("error_id")
    if not isinstance(ce_eid, str) or not ERROR_ID_RE.match(ce_eid):
        print_fail(f"Unexpected client-errors 201 payload: {ce_resp}")
    for secret in (sim_secret, sim_db_pwd, sim_bearer):
        if secret in json.dumps(ce_resp):
            print_fail(f"Secret echoed in POST /client-errors response: {ce_resp}")

    # Contestant must still get 403 when reading logs
    api_json(f"/admin/logs?q={ce_eid}", token=user_tok, expected_status=403)

    # Admin inspects persisted client error & checks redaction
    ce_list = api_json(f"/admin/logs?q={ce_eid}", token=sadmin_tok, expected_status=200)
    ce_rows = ce_list.get("data") or []
    if len(ce_rows) != 1:
        print_fail(f"Expected 1 persisted client error for '{ce_eid}', got {ce_rows}")
    ce_item = ce_rows[0]
    ce_detail = api_json(f"/admin/logs/{ce_item['id']}", token=owner_tok, expected_status=200).get("data", {})
    serialized_ce = json.dumps(ce_detail)
    for secret in (sim_secret, sim_db_pwd, sim_bearer):
        if secret in serialized_ce:
            print_fail(f"Raw secret '{secret}' leaked into system_error_logs detail: {serialized_ce}")
    if "[REDACTED]" not in serialized_ce:
        print_fail(f"Expected [REDACTED] marker in scrubbed client error log: {serialized_ce}")
    if ce_detail.get("username") != "contestant":
        print_fail(f"Expected username='contestant' on logged error, got {ce_detail}")
    print_pass(f"Client error {ce_eid} recorded cleanly with all embedded secrets replaced by [REDACTED]")

    # [4/6] Server error DB lookup, resolve toggle, and prune
    print("[4/6] Verifying server error correlation, resolve workflow & prune...")
    srv_list = api_json(f"/admin/logs?q={recorded_user_eid}", token=owner_tok, expected_status=200)
    srv_rows = srv_list.get("data") or []
    if len(srv_rows) != 1:
        print_fail(f"Expected 1 persisted server error row for '{recorded_user_eid}', got {srv_rows}")
    srv_row = srv_rows[0]
    if srv_row.get("username") != "contestant" or int(srv_row.get("status_code") or 0) < 400:
        print_fail(f"Unexpected persisted server error attributes: {srv_row}")

    api_json(
        f"/admin/logs/{srv_row['id']}/resolve",
        method="POST",
        token=owner_tok,
        expected_status=200,
        data={"is_resolved": True},
    )
    resolved_check = api_json(f"/admin/logs/{srv_row['id']}", token=owner_tok, expected_status=200).get("data", {})
    if resolved_check.get("is_resolved") is not True:
        print_fail(f"Failed marking error log resolved in DB: {resolved_check}")
    api_json(
        f"/admin/logs/{srv_row['id']}/resolve",
        method="POST",
        token=owner_tok,
        expected_status=200,
        data={"is_resolved": False},
    )
    reopened_check = api_json(f"/admin/logs/{srv_row['id']}", token=owner_tok, expected_status=200).get("data", {})
    if reopened_check.get("is_resolved") is not False:
        print_fail(f"Failed reopening error log in DB: {reopened_check}")

    pruned = api_json("/admin/logs/prune?older_than_days=30", method="DELETE", token=owner_tok, expected_status=200)
    if not isinstance(pruned.get("deleted_count"), int):
        print_fail(f"Expected integer deleted_count from /admin/logs/prune, got {pruned}")
    print_pass(f"Verified DB error correlation, resolve/reopen toggle, and log pruning ({recorded_user_eid})")

    # [5/6] Admin full diagnostics + Cloudflared malformed-token failure capture & Podman socket
    print("[5/6] Verifying owner diagnostic responses & Cloudflared failure diagnostics...")
    st_adm, adm_err = request_json_tuple(
        "POST",
        "/api/v2/admin/problems/no_such_problem_errlog_999/rejudge",
        data={},
        token=owner_tok,
    )
    if st_adm < 400 or not isinstance(adm_err, dict):
        print_fail(f"Expected admin error JSON for missing problem rejudge, got {st_adm} {adm_err}")
    adm_eid = _extract_error_id(adm_err, "owner problem rejudge error")
    if not (adm_err.get("detail") or adm_err.get("subsystem")):
        print_fail(f"Expected owner response to include 'detail' or 'subsystem': {adm_err}")

    bad_cf_token = "eyJhIjoiInvalidMalformedTokenMustCrash999888777999888777999888777"
    st_cf, cf_err = request_json_tuple(
        "PUT",
        "/api/v2/admin/cloudflared",
        data={
            "enabled": True,
            "auth_mode": "token",
            "tunnel_token": bad_cf_token,
            "protocol": "quic",
        },
        token=owner_tok,
        timeout=30,
    )
    try:
        if st_cf < 400 or not isinstance(cf_err, dict):
            print_fail(f"Expected Cloudflared failure status >= 400 on malformed token, got {st_cf}: {cf_err}")
        cf_eid = _extract_error_id(cf_err, "cloudflared malformed token")
        if cf_err.get("subsystem") != "cloudflared" or not cf_err.get("detail"):
            print_fail(f"Expected subsystem='cloudflared' + detail for owner failure: {cf_err}")
        diag = cf_err.get("diagnostics")
        if not isinstance(diag, dict) or not (diag.get("step") or diag.get("stderr") or diag.get("hint")):
            print_fail(f"Expected structured diagnostics on Cloudflared failure: {cf_err}")
        if bad_cf_token in json.dumps(cf_err):
            print_fail(f"Raw bad tunnel token leaked in Cloudflared error payload: {cf_err}")
        cf_db_rows = (api_json(f"/admin/logs?q={cf_eid}", token=owner_tok, expected_status=200).get("data")) or []
        if len(cf_db_rows) != 1 or bad_cf_token in json.dumps(cf_db_rows[0]):
            print_fail(f"Cloudflared error log missing or leaked secret in DB: {cf_db_rows}")
    finally:
        # Leave isolated test Cloudflared container clean/disabled
        request_json_tuple(
            "PUT",
            "/api/v2/admin/cloudflared",
            data={"enabled": False},
            token=owner_tok,
            timeout=20,
        )

    xdg_rt = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    sock_path = os.environ.get("PODMAN_SOCKET_PATH") or os.path.join(xdg_rt, "podman/podman.sock")
    if os.path.exists(sock_path):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(5)
            s.connect(sock_path)
            s.sendall(b"GET /_ping HTTP/1.0\r\nHost: d\r\n\r\n")
            resp_bytes = s.recv(1024)
            if b"OK" not in resp_bytes:
                print_fail(f"Unix socket {sock_path} ping unexpected response: {resp_bytes!r}")
        print_pass(f"Rootless Podman Unix socket verified via HTTP ping ({sock_path})")

    prod_running = subprocess.run(
        ["podman", "ps", "--filter", "name=^tyyoj-backend-prod$", "--format", "{{.Names}}"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    if "tyyoj-backend-prod" in (prod_running.stdout or ""):
        ping_in_ctr = subprocess.run(
            ["podman", "exec", "tyyoj-backend-prod", "curl", "--unix-socket", "/run/podman/podman.sock", "-fsS", "http://d/_ping"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if ping_in_ctr.returncode == 0 and "OK" in ping_in_ctr.stdout:
            print_pass("Live tyyoj-backend-prod can reach /run/podman/podman.sock")
    print_pass(f"Owner diagnostics & Cloudflared failure telemetry verified ({adm_eid}, {cf_eid})")

    # [6/6] Frontend production bundle contains System Logs & Error Alerts UI markers
    print("[6/6] Verifying compiled frontend bundle exposes System Logs Admin tab & client error reporter...")
    js_files = glob.glob(os.path.join(ROOT_DIR, "tyyoj-frontend/dist/assets/*.js"))
    joined = "".join(open(p, encoding="utf-8", errors="ignore").read() for p in js_files)
    for marker in ("/api/v2/admin/logs", "/api/v2/client-errors", "error_id"):
        if marker not in joined:
            print_fail(f"Frontend dist bundle missing expected error-logging marker: {marker}")
    print_pass("Frontend bundle verified for System Logs UI & client-errors telemetry")

    print("")
    print("  ALL ERROR LOGGING, RBAC DIAGNOSTICS & CLOUDFLARED CHECKS PASSED!  ")


if __name__ == "__main__":
    main()
