#!/usr/bin/env python3
"""
test_admin_accounts_and_bootstrap.py
Verification suite for Toi Yêu Yuri Online Judge (TYYOJ):
1. Strict One-Time `.env` Initial Owner Bootstrap Lock (`INITIAL_OWNER_*` + `misc_config('initial_owner_bootstrapped')`):
   - Production startup fails without valid `INITIAL_OWNER_*` on an unbootstrapped DB.
   - First `--seed-only` creates the initial owner and locks `misc_config('initial_owner_bootstrapped') = 'true'`.
   - Renaming the owner username and rotating its password via `/api/v2/admin/users/:id*` persists across
     subsequent `--seed-only` runs (both WITH original `.env` credentials and WITH cleared `.env` credentials).
2. Admin Account & Profile Management (`/api/v2/admin/users*`, `/api/v2/admin/groups`):
   - Non-owner accounts (`contestant` and `super_admin`) receive `403` when touching `owner` or assigning `owner`.
   - RBAC group creation, user creation with password/script/IP-allowlist validation, full detail inspection,
     moderation updates (`comment_mute`, `is_unlisted`, `is_banned`, `ban_reason`, `internal_notes`), immediate
     session revocation, IP allowlist enforcement, public profile visibility filtering, and safe deletion.
3. Frontend production bundle includes Admin User Studio symbols.
"""

import glob
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse

from test_common import (
    BASE_URL,
    ROOT_DIR,
    api_json,
    login,
    print_fail,
    print_pass,
    rand_suffix,
    request_json_tuple,
)


def _pick_free_port() -> int:
    """Bind an ephemeral loopback TCP socket cleanly to obtain a free port number."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _find_backend_binary() -> str:
    """Return the compiled `tyyoj-backend` executable path (release preferred)."""
    release_bin = os.path.join(ROOT_DIR, "tyyoj-backend", "target", "release", "tyyoj-backend")
    if os.path.isfile(release_bin) and os.access(release_bin, os.X_OK):
        return release_bin
    debug_bin = os.path.join(ROOT_DIR, "tyyoj-backend", "target", "debug", "tyyoj-backend")
    if os.path.isfile(debug_bin) and os.access(debug_bin, os.X_OK):
        return debug_bin
    print_fail("Compiled tyyoj-backend binary not found; build tyyoj-backend before running tests.")
    return ""


def _psql_run(db_url: str, sql: str, quiet: bool = True) -> str:
    """Execute SQL via `psql` against `db_url` parsed into host/port/user/dbname cleanly."""
    parsed = urllib.parse.urlparse(db_url)
    host = parsed.hostname or "127.0.0.1"
    port = str(parsed.port or 5432)
    user = urllib.parse.unquote(parsed.username or "tyyoj")
    password = urllib.parse.unquote(parsed.password or "tyyoj")
    dbname = (parsed.path or "/postgres").lstrip("/").split("?")[0] or "postgres"

    env = os.environ.copy()
    env["PGPASSWORD"] = password
    cmd = ["psql", "-h", host, "-p", port, "-U", user, "-d", dbname, "-v", "ON_ERROR_STOP=1", "-tAc", sql]
    res = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=20)
    if res.returncode != 0:
        print_fail(f"psql command failed on '{dbname}': {res.stderr.strip() or res.stdout.strip()}")
    if not quiet:
        return res.stdout.strip()
    return res.stdout.strip()


def _replace_db_in_url(db_url: str, new_db: str) -> str:
    """Return a copy of PostgreSQL URL `db_url` pointing to `new_db`."""
    parsed = urllib.parse.urlparse(db_url)
    return urllib.parse.urlunparse(parsed._replace(path=f"/{new_db}"))


def _boot_redis_url() -> tuple[str, int | None]:
    """Return an isolated Redis URL (DB index + 1 when numeric) for transient bootstrap verification."""
    raw = os.environ.get("TYYOJ_REDIS_URL", "redis://127.0.0.1:6379/1")
    parsed = urllib.parse.urlparse(raw)
    tail = (parsed.path or "/1").lstrip("/")
    if tail.isdigit():
        idx = int(tail) + 1
        return urllib.parse.urlunparse(parsed._replace(path=f"/{idx}")), idx
    return raw, None


def _flush_redis_db(db_index: int | None) -> None:
    """Flush isolated test Redis DB if `redis-cli` and a dedicated numeric DB index are available."""
    if db_index is None or db_index < 2 or not shutil.which("redis-cli"):
        return
    subprocess.run(
        ["redis-cli", "-n", str(db_index), "FLUSHDB"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=5,
        check=False,
    )


def _wait_backend_health(base_url: str, proc: subprocess.Popen[str]) -> None:
    """Wait until transient `tyyoj-backend` responds 200 on `/api/health` or fail fast."""
    deadline = time.time() + 20.0
    while time.time() < deadline:
        rc = proc.poll()
        if rc is not None:
            out = proc.stdout.read() if proc.stdout else ""
            print_fail(f"Transient tyyoj-backend exited prematurely (rc={rc}): {out}")
        status, payload = request_json_tuple("GET", "/api/health", base_url=base_url, timeout=3)
        if status == 200 and isinstance(payload, dict) and payload.get("status") == "ok":
            return
        time.sleep(0.25)
    print_fail(f"Timed out waiting for transient tyyoj-backend at {base_url}/api/health")


def _stop_proc(proc: subprocess.Popen[str] | None) -> None:
    """Terminate child backend process cleanly."""
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def test_1_one_time_env_bootstrap_lock() -> None:
    """Verify strict one-time `.env` initial owner bootstrap lock across renames and restarts."""
    print("[1/3] Testing strict one-time .env initial owner bootstrap lock...")
    backend_bin = _find_backend_binary()
    base_db_url = os.environ.get("TYYOJ_DATABASE_URL", "postgres://tyyoj:tyyoj@127.0.0.1:5432/tyyoj_test")
    admin_db_url = _replace_db_in_url(base_db_url, "postgres")
    boot_db = f"tyyoj_bootstrap_lock_{os.getpid()}"
    assert boot_db.startswith("tyyoj_bootstrap_lock_")
    boot_db_url = _replace_db_in_url(base_db_url, boot_db)
    redis_url, redis_idx = _boot_redis_url()

    orig_user = f"boot_owner_{rand_suffix(4)}"
    orig_email = f"{orig_user}@example.com"
    orig_pass = "TyyojBootSecret#9182!@"
    renamed_user = f"renamed_owner_{rand_suffix(4)}"
    rotated_pass = "TyyojRotatedOwner#7341!@"

    tmpdir = tempfile.mkdtemp(prefix="tyyoj_boot_lock_")
    proc: subprocess.Popen[str] | None = None

    def make_env(extra: dict[str, str] | None = None, strip_owner: bool = False) -> dict[str, str]:
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("INITIAL_OWNER_", "ADMIN_"))
        }
        if not strip_owner and extra:
            env.update(extra)
        elif extra:
            for k, v in extra.items():
                if not k.startswith(("INITIAL_OWNER_", "ADMIN_")):
                    env[k] = v
        env.update(
            {
                "TYYOJ_ENV": "production",
                "TYYOJ_DATABASE_URL": boot_db_url,
                "DATABASE_URL": boot_db_url,
                "TYYOJ_REDIS_URL": redis_url,
                "TYYOJ_PROBLEMS_DIR": os.path.join(tmpdir, "problems"),
                "TYYOJ_MEDIA_DIR": os.path.join(tmpdir, "media"),
                "TYYOJ_AVATARS_DIR": os.path.join(tmpdir, "avatars"),
                "TYYOJ_UPLOAD_TMP_DIR": os.path.join(tmpdir, "uploads"),
                "TYYOJ_CLOUDFLARED_DIR": os.path.join(tmpdir, "cloudflared"),
                "RUST_LOG": "info",
            }
        )
        return env

    for sub in ("problems", "media", "avatars", "uploads", "cloudflared"):
        os.makedirs(os.path.join(tmpdir, sub), exist_ok=True)

    try:
        _psql_run(admin_db_url, f'DROP DATABASE IF EXISTS "{boot_db}" WITH (FORCE);')
        _psql_run(admin_db_url, f'CREATE DATABASE "{boot_db}" OWNER "{urllib.parse.urlparse(base_db_url).username or "tyyoj"}";')
        _flush_redis_db(redis_idx)

        # 1a. Migrate ephemeral DB cleanly
        res_mig = subprocess.run(
            [backend_bin, "--migrate-only"],
            env=make_env(strip_owner=True),
            capture_output=True,
            text=True,
            timeout=30,
        )
        if res_mig.returncode != 0:
            print_fail(f"--migrate-only failed on ephemeral bootstrap DB: {res_mig.stdout}\n{res_mig.stderr}")

        # 1b. Missing INITIAL_OWNER_* in production MUST fail
        res_missing = subprocess.run(
            [backend_bin, "--seed-only"],
            env=make_env(strip_owner=True),
            capture_output=True,
            text=True,
            timeout=20,
        )
        if res_missing.returncode == 0:
            print_fail("--seed-only in production unexpectedly succeeded with empty INITIAL_OWNER_*")

        # 1c. Weak / placeholder INITIAL_OWNER_* in production MUST fail
        for bad_pw in ("admin", "CHANGE_ME_123456"):
            res_weak = subprocess.run(
                [backend_bin, "--seed-only"],
                env=make_env(
                    {
                        "INITIAL_OWNER_USERNAME": orig_user,
                        "INITIAL_OWNER_EMAIL": orig_email,
                        "INITIAL_OWNER_PASSWORD": bad_pw,
                    }
                ),
                capture_output=True,
                text=True,
                timeout=20,
            )
            if res_weak.returncode == 0:
                print_fail(f"--seed-only unexpectedly accepted invalid initial owner password '{bad_pw}'")

        # 1d. Initial valid --seed-only succeeds and sets misc_config lock
        res_seed1 = subprocess.run(
            [backend_bin, "--seed-only"],
            env=make_env(
                {
                    "INITIAL_OWNER_USERNAME": orig_user,
                    "INITIAL_OWNER_EMAIL": orig_email,
                    "INITIAL_OWNER_PASSWORD": orig_pass,
                }
            ),
            capture_output=True,
            text=True,
            timeout=30,
        )
        if res_seed1.returncode != 0:
            print_fail(f"Initial --seed-only failed: {res_seed1.stdout}\n{res_seed1.stderr}")

        lock_val = _psql_run(
            boot_db_url,
            "SELECT value FROM misc_config WHERE key = 'initial_owner_bootstrapped';",
            quiet=False,
        )
        if lock_val != "true":
            print_fail(f"Expected misc_config('initial_owner_bootstrapped') == 'true', got '{lock_val}'")

        # 1e. Launch transient loopback backend, log in as initial owner, rename + rotate password
        api_port = _pick_free_port()
        bridge_port = _pick_free_port()
        boot_url = f"http://127.0.0.1:{api_port}"
        proc = subprocess.Popen(
            [backend_bin],
            env=make_env(
                {
                    "TYYOJ_API_PORT": str(api_port),
                    "TYYOJ_BRIDGE_PORT": str(bridge_port),
                },
                strip_owner=True,
            ),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        _wait_backend_health(boot_url, proc)

        orig_tok = login(orig_user, orig_pass, base_url=boot_url)
        listed = api_json(f"/admin/users?q={orig_user}", token=orig_tok, base_url=boot_url)
        rows = listed.get("data") or []
        if len(rows) != 1:
            print_fail(f"Expected 1 bootstrapped owner named '{orig_user}', got {listed}")
        owner_id = int(rows[0]["id"])

        api_json(
            f"/admin/users/{owner_id}",
            method="PUT",
            token=orig_tok,
            base_url=boot_url,
            data={"username": renamed_user, "first_name": "Root", "last_name": "Owner"},
        )
        api_json(
            f"/admin/users/{owner_id}/password",
            method="POST",
            token=orig_tok,
            base_url=boot_url,
            data={"new_password": rotated_pass},
        )

        # Password reset revokes old session token; old username/password fail; renamed owner succeeds
        st_revoked, _ = request_json_tuple("GET", "/api/v2/auth/me", token=orig_tok, base_url=boot_url)
        if st_revoked != 401:
            print_fail(f"Expected 401 after owner password reset revoked token, got {st_revoked}")
        st_old, _ = request_json_tuple(
            "POST",
            "/api/auth/login",
            {"username": orig_user, "password": orig_pass},
            base_url=boot_url,
        )
        if st_old == 200:
            print_fail("Old bootstrapped username unexpectedly logged in after rename")

        login(renamed_user, rotated_pass, base_url=boot_url)
        _stop_proc(proc)
        proc = None

        # 1f. Re-run --seed-only WITH original INITIAL_OWNER_* env vars -> must NOT recreate/reset!
        res_seed2 = subprocess.run(
            [backend_bin, "--seed-only"],
            env=make_env(
                {
                    "INITIAL_OWNER_USERNAME": orig_user,
                    "INITIAL_OWNER_EMAIL": orig_email,
                    "INITIAL_OWNER_PASSWORD": orig_pass,
                }
            ),
            capture_output=True,
            text=True,
            timeout=30,
        )
        if res_seed2.returncode != 0:
            print_fail(f"Second locked --seed-only failed: {res_seed2.stdout}\n{res_seed2.stderr}")
        combined_logs = res_seed2.stdout + "\n" + res_seed2.stderr
        if "Initial owner bootstrap already completed" not in combined_logs:
            print_fail(f"Expected one-time lock skip log message in --seed-only output, got:\n{combined_logs}")

        # 1g. Re-run --seed-only WITH cleared INITIAL_OWNER_* env vars -> must also succeed cleanly!
        res_seed3 = subprocess.run(
            [backend_bin, "--seed-only"],
            env=make_env(strip_owner=True),
            capture_output=True,
            text=True,
            timeout=30,
        )
        if res_seed3.returncode != 0:
            print_fail(f"--seed-only with cleared .env INITIAL_OWNER_* failed: {res_seed3.stdout}\n{res_seed3.stderr}")

        owner_count = _psql_run(boot_db_url, "SELECT COUNT(*) FROM users WHERE admin_tier = 'owner';", quiet=False)
        if owner_count != "1":
            print_fail(f"Expected strictly 1 owner row after locked re-seeding, got '{owner_count}'")

        # 1h. Restart transient backend without INITIAL_OWNER_* -> renamed/rotated creds still hold, orig rejected
        api_port2 = _pick_free_port()
        bridge_port2 = _pick_free_port()
        boot_url2 = f"http://127.0.0.1:{api_port2}"
        proc = subprocess.Popen(
            [backend_bin],
            env=make_env(
                {
                    "TYYOJ_API_PORT": str(api_port2),
                    "TYYOJ_BRIDGE_PORT": str(bridge_port2),
                },
                strip_owner=True,
            ),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        _wait_backend_health(boot_url2, proc)

        st_orig_after, _ = request_json_tuple(
            "POST",
            "/api/auth/login",
            {"username": orig_user, "password": orig_pass},
            base_url=boot_url2,
        )
        if st_orig_after == 200:
            print_fail("Initial .env owner was recreated or accepted after lock & restart!")
        st_old_pw, _ = request_json_tuple(
            "POST",
            "/api/auth/login",
            {"username": renamed_user, "password": orig_pass},
            base_url=boot_url2,
        )
        if st_old_pw == 200:
            print_fail("Initial .env password was reset onto renamed owner after restart!")

        login(renamed_user, rotated_pass, base_url=boot_url2)
        print_pass("One-time .env initial owner bootstrap lock verified across rename, password rotation, and restarts")
    finally:
        _stop_proc(proc)
        _psql_run(admin_db_url, f'DROP DATABASE IF EXISTS "{boot_db}" WITH (FORCE);')
        _flush_redis_db(redis_idx)
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_2_admin_users_crud_rbac_and_owner_guards() -> None:
    """Verify full `/api/v2/admin/users*` CRUD, group RBAC, strict `owner` 403 guards, and session/IP policies."""
    print("[2/3] Testing Admin User & Profile CRUD, RBAC groups, and strict owner 403 guards...")
    owner_tok = login("admin", "admin")
    contestant_tok = login("contestant", "contestant")
    suffix = rand_suffix(5)

    # 2a. Non-staff contestant must receive 403 across user/group management endpoints
    for method, path, body in (
        ("GET", "/api/v2/admin/users", None),
        ("POST", "/api/v2/admin/users", {"username": f"blocked_{suffix}", "email": "b@example.com", "password": "TyyojUserSecret#6152!@"}),
        ("GET", "/api/v2/admin/groups", None),
    ):
        st, _ = request_json_tuple(method, path, data=body, token=contestant_tok)
        if st != 403:
            print_fail(f"Non-staff contestant {method} {path} returned HTTP {st}, expected 403")

    # 2b. Locate owner ID and verify group creation + permission attachment
    owner_list = api_json("/admin/users?q=admin", token=owner_tok)
    owner_rows = [r for r in (owner_list.get("data") or []) if r.get("username") == "admin"]
    if not owner_rows:
        print_fail(f"Could not locate seeded owner 'admin' via /admin/users: {owner_list}")
    owner_id = int(owner_rows[0]["id"])

    groups_meta = api_json("/admin/groups", token=owner_tok)
    perms = groups_meta.get("permissions") or []
    view_perm_ids = [int(p["id"]) for p in perms if p.get("codename") in ("view_user", "change_profile")]
    if len(view_perm_ids) < 2:
        print_fail(f"Expected seeded view_user/change_profile permissions in /admin/groups pickers: {perms}")

    created_group = api_json(
        "/admin/groups",
        method="POST",
        token=owner_tok,
        expected_status=201,
        data={"name": f"Moderators_{suffix}", "permission_ids": view_perm_ids},
    )
    group_id = int((created_group.get("data") or {})["id"])

    # 2c. Owner creates a super_admin user and verifies owner-protection guards
    sadmin_user = f"sadmin_{suffix}"
    sadmin_pass = "TyyojStaffSecret#4829!@"
    sadmin_res = api_json(
        "/admin/users",
        method="POST",
        token=owner_tok,
        expected_status=201,
        data={
            "username": sadmin_user,
            "first_name": "Super",
            "last_name": "Moderator",
            "email": f"{sadmin_user}@example.com",
            "password": sadmin_pass,
            "is_active": True,
            "admin_tier": "super_admin",
            "group_ids": [group_id],
        },
    )
    sadmin_id = int(((sadmin_res.get("data") or {}).get("user") or {})["id"])
    sadmin_tok = login(sadmin_user, sadmin_pass)

    # Super admin CANNOT assign admin_tier='owner' or modify/delete/reset an owner account (must be 403)
    owner_escalate_payload = {
        "username": f"fake_owner_{suffix}",
        "email": f"fake_owner_{suffix}@example.com",
        "password": sadmin_pass,
        "admin_tier": "owner",
    }
    st_escalate, _ = request_json_tuple("POST", "/api/v2/admin/users", data=owner_escalate_payload, token=sadmin_tok)
    if st_escalate != 403:
        print_fail(f"Super admin creating owner returned HTTP {st_escalate}, expected 403")

    for method, path, body in (
        ("PUT", f"/api/v2/admin/users/{owner_id}", {"first_name": "Tampered"}),
        ("POST", f"/api/v2/admin/users/{owner_id}/password", {"new_password": rotated_dummy()}),
        ("POST", f"/api/v2/admin/users/{owner_id}/reset-2fa", {}),
        ("DELETE", f"/api/v2/admin/users/{owner_id}/avatar", None),
        ("DELETE", f"/api/v2/admin/users/{owner_id}", None),
    ):
        st_guard, _ = request_json_tuple(method, path, data=body, token=sadmin_tok)
        if st_guard != 403:
            print_fail(f"Super admin {method} {path} against owner returned HTTP {st_guard}, expected 403")

    # Owner cannot delete self cleanly
    st_self_del, _ = request_json_tuple("DELETE", f"/api/v2/admin/users/{owner_id}", token=owner_tok)
    if st_self_del not in (400, 403):
        print_fail(f"Owner deleting own account returned HTTP {st_self_del}, expected 400 or 403")

    # 2d. Create target regular user + validate weak password, script injection, and bad IP CIDR rejection
    target_user = f"usr_{suffix}"
    target_pass = "TyyojUserSecret#6152!@"

    st_weak_pw, _ = request_json_tuple(
        "POST",
        "/api/v2/admin/users",
        data={
            "username": f"weak_{suffix}",
            "email": f"weak_{suffix}@example.com",
            "password": "123",
        },
        token=owner_tok,
    )
    if st_weak_pw != 400:
        print_fail(f"Weak password on admin create returned HTTP {st_weak_pw}, expected 400")

    target_res = api_json(
        "/admin/users",
        method="POST",
        token=owner_tok,
        expected_status=201,
        data={
            "username": target_user,
            "first_name": "Haruki",
            "last_name": "Kashima",
            "email": f"{target_user}@example.com",
            "password": target_pass,
            "is_active": True,
            "admin_tier": "none",
            "group_ids": [group_id],
            "display_name_override": "Haruki ⭐",
            "badges": ["verified", "tester"],
            "display_badge": "verified",
            "about": "Clean bio about Yuri contests.",
            "comment_mute": False,
            "is_unlisted": False,
            "allow_tagging": True,
        },
    )
    target_id = int(((target_res.get("data") or {}).get("user") or {})["id"])

    # Reject script injection and invalid IP CIDR allowlist on PUT
    st_xss, _ = request_json_tuple(
        "PUT",
        f"/api/v2/admin/users/{target_id}",
        data={"about": "<script>alert(1)</script>"},
        token=owner_tok,
    )
    if st_xss != 400:
        print_fail(f"Script injection in profile about returned HTTP {st_xss}, expected 400")

    st_bad_cidr, _ = request_json_tuple(
        "PUT",
        f"/api/v2/admin/users/{target_id}",
        data={"ip_allowlist": "10.0.0.1/33"},
        token=owner_tok,
    )
    if st_bad_cidr != 400:
        print_fail(f"Invalid IP CIDR allowlist returned HTTP {st_bad_cidr}, expected 400")

    # 2e. User logs in -> populates last_login / last_access_time / last_ip; public profile omits private fields
    user_tok = login(target_user, target_pass)
    detail = api_json(f"/admin/users/{target_id}", token=owner_tok)
    d_user = (detail.get("data") or {}).get("user") or {}
    d_prof = (detail.get("data") or {}).get("profile") or {}
    if not d_user.get("last_login") or not d_prof.get("last_access_time"):
        print_fail(f"Expected last_login & last_access_time to be recorded after login: {detail}")
    if "view_user" not in (d_user.get("effective_permissions") or []):
        print_fail(f"Expected group-inherited permission 'view_user' in effective_permissions: {d_user}")

    pub_prof = api_json(f"/user/{target_user}")
    pub_json_str = json.dumps(pub_prof)
    pub_data = pub_prof.get("data") or pub_prof
    if pub_data.get("display_name_override") != "Haruki ⭐" or pub_data.get("display_badge") != "verified":
        print_fail(f"Public profile missing display_name_override/display_badge: {pub_prof}")
    for private_key in ("internal_notes", "ip_allowlist", "ban_reason"):
        if private_key in pub_json_str:
            print_fail(f"Private admin field '{private_key}' leaked into public profile: {pub_json_str}")

    pub_list = api_json(f"/users?search={target_user}")
    if not any(item.get("username") == target_user for item in (pub_list.get("data") or [])):
        print_fail(f"Listed active non-unlisted user '{target_user}' missing from public /users: {pub_list}")

    # 2f. Apply moderation + ban + internal notes -> revokes token, hides from public /users, blocks login
    api_json(
        f"/admin/users/{target_id}",
        method="PUT",
        token=owner_tok,
        data={
            "comment_mute": True,
            "is_unlisted": True,
            "is_banned": True,
            "ban_reason": "Automated moderation test ban",
            "internal_notes": "Staff internal audit note",
            "ip_allowlist": "127.0.0.0/8",
        },
    )
    st_revoked_user, _ = request_json_tuple("GET", "/api/v2/auth/me", token=user_tok)
    if st_revoked_user != 401:
        print_fail(f"Expected 401 for banned user's previously active token, got {st_revoked_user}")

    st_banned_login, _ = request_json_tuple(
        "POST",
        "/api/auth/login",
        {"username": target_user, "password": target_pass},
    )
    if st_banned_login != 403:
        print_fail(f"Expected 403 login rejection for banned user, got {st_banned_login}")

    pub_list_after = api_json(f"/users?search={target_user}")
    if any(item.get("username") == target_user for item in (pub_list_after.get("data") or [])):
        print_fail(f"Banned/unlisted user '{target_user}' unexpectedly appeared in public /users!")

    # 2g. Unban + narrow IP allowlist blocking 127.0.0.1 -> 403 -> clear allowlist -> reset password revokes session
    api_json(
        f"/admin/users/{target_id}",
        method="PUT",
        token=owner_tok,
        data={
            "is_banned": False,
            "is_unlisted": False,
            "ban_reason": "",
            "ip_allowlist": "203.0.113.0/24",
        },
    )
    st_ip_denied, _ = request_json_tuple(
        "POST",
        "/api/auth/login",
        {"username": target_user, "password": target_pass},
    )
    if st_ip_denied != 403:
        print_fail(f"Expected 403 when loopback IP is outside ip_allowlist '203.0.113.0/24', got {st_ip_denied}")

    api_json(
        f"/admin/users/{target_id}",
        method="PUT",
        token=owner_tok,
        data={"ip_allowlist": ""},
    )
    user_tok2 = login(target_user, target_pass)

    new_target_pass = "TyyojResetPass#8923!@"
    api_json(
        f"/admin/users/{target_id}/password",
        method="POST",
        token=owner_tok,
        data={"new_password": new_target_pass},
    )
    st_revoked_pw, _ = request_json_tuple("GET", "/api/v2/auth/me", token=user_tok2)
    if st_revoked_pw != 401:
        print_fail(f"Expected 401 after admin password reset revoked session, got {st_revoked_pw}")
    login(target_user, new_target_pass)

    # 2h. Clean up test users via DELETE /admin/users/{id} and confirm 404
    api_json(f"/admin/users/{target_id}", method="DELETE", token=owner_tok)
    api_json(f"/admin/users/{sadmin_id}", method="DELETE", token=owner_tok)
    st_deleted, _ = request_json_tuple("GET", f"/api/v2/admin/users/{target_id}", token=owner_tok)
    if st_deleted != 404:
        print_fail(f"Expected 404 for deleted user detail, got {st_deleted}")

    print_pass("Admin users/groups CRUD, strict owner 403 isolation, IP allowlist, and token revocation verified")


def rotated_dummy() -> str:
    """Return a high-entropy test password string for rejected owner-reset probes."""
    return "TyyojRejectedProbe#9911!@"


def test_3_frontend_dist_user_studio() -> None:
    """Verify compiled AdminView bundle includes Two-Tab Admin User Studio routes and endpoints."""
    print("[3/3] Checking compiled frontend bundle for Admin User Studio assets...")
    admin_bundles = sorted(glob.glob(os.path.join(ROOT_DIR, "tyyoj-frontend", "dist", "assets", "AdminView-*.js")))
    if not admin_bundles:
        print_fail("AdminView-*.js not found in tyyoj-frontend/dist/assets/")
    combined = "\n".join(open(p, "r", encoding="utf-8", errors="ignore").read() for p in admin_bundles)
    for needle in ("/api/v2/admin/users", "/api/v2/admin/groups", "ip_allowlist", "display_name_override"):
        if needle not in combined:
            print_fail(f"Expected User Studio symbol '{needle}' in built AdminView bundle")
    print_pass("Frontend dist bundle verified for Admin User Studio integration")


def main() -> int:
    test_1_one_time_env_bootstrap_lock()
    test_2_admin_users_crud_rbac_and_owner_guards()
    test_3_frontend_dist_user_studio()
    print_pass("Admin Account/Profile Management & One-Time .env Bootstrap Lock suite passed 100%!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
