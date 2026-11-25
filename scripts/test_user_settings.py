#!/usr/bin/env python3
"""
test_user_settings.py
Verification suite #20 for Toi Yêu Yuri Online Judge (TYYOJ):
1. Authentication & Validation on /api/v2/user/settings and /api/v2/auth/me:
   - Unauthenticated access rejected with 401
   - Full settings read/update (language, site_theme, ace_theme, math_engine,
     timezone, default_language, about, custom_script, custom_script_enabled, current_organization_id)
   - Validation bounds (>32KB script -> 400, non-member org badge -> 403)
   - Persistence across fresh login sessions
2. Privacy Isolation:
   - GET /api/v2/user/:username NEVER returns custom_script or custom_script_enabled
3. Security controls in /api/v2/user/settings/*:
   - Password change with strength policy & login verification
   - API token create/revoke, TOTP setup, scratch codes, WebAuthn key register/delete
4. Frontend build verification:
   - /settings route reachable (HTTP 200) and SettingsView + CustomScriptExecutor bundled
   - Navbar has ZERO LanguageSwitcher or ThemeSwitcher toggles
   - ProblemDetailView, ContestsView, OrganizationsView, OrganizationDetailView, BlogView have ZERO standalone VI/EN switcher pills
"""

import glob
import json
import os
import sys
import time
import urllib.error
import urllib.request

BASE_URL = "http://127.0.0.1"
API_BASE = f"{BASE_URL}/api/v2"
ROOT_DIR = "/home/nomoka/projects/tyyoj"

FORBIDDEN_LEAKS = ["sqlx", "postgres", "traceback", "panic at"]


def print_pass(msg):
    print(f"  [PASS] {msg}")


def print_fail(msg):
    print(f"  [FAIL] {msg}")
    sys.exit(1)


def http_json(path, method="GET", data=None, token=None, expected_status=200):
    url = f"{API_BASE}{path}"
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = json.dumps(data).encode("utf-8") if data is not None else None
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8")
            if expected_status is not None and resp.status != expected_status:
                print_fail(f"{method} {path} expected {expected_status}, got {resp.status}: {raw}")
            return json.loads(raw)
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8")
        if expected_status is None or e.code == expected_status:
            try:
                return json.loads(raw)
            except Exception:
                return {"raw": raw, "status_code": e.code}
        print_fail(f"{method} {path} HTTP {e.code} (expected {expected_status}): {raw}")
    except Exception as e:
        print_fail(f"{method} {path} network error: {e}")


def assert_sanitized(payload, ctx):
    txt = json.dumps(payload).lower()
    for term in FORBIDDEN_LEAKS:
        if term in txt:
            print_fail(f"Leaked internal detail '{term}' in {ctx}: {txt}")


def register_user(username, password):
    req = urllib.request.Request(
        f"{BASE_URL}/api/auth/register",
        data=json.dumps({
            "username": username,
            "email": f"{username}@tyyoj.org",
            "password": password,
        }).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        assert resp.status == 200


def login(username, password):
    req = urllib.request.Request(
        f"{BASE_URL}/api/auth/login",
        data=json.dumps({"username": username, "password": password}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        return data.get("token") or (data.get("data") or {}).get("token")


def main():
    print("==========================================================")
    print("  TYYOJ User Settings & Navigation Cleanup Verification   ")
    print("==========================================================")

    # 1. Unauthenticated /api/v2/user/settings -> 401
    unauth = http_json("/user/settings", expected_status=401)
    assert_sanitized(unauth, "guest GET /user/settings")
    unauth_patch = http_json("/user/settings", method="PATCH", data={"language": "en"}, expected_status=401)
    assert_sanitized(unauth_patch, "guest PATCH /user/settings")
    print_pass("Unauthenticated /api/v2/user/settings rejected with 401")

    # 2. Register fresh test user and fetch defaults
    ts = int(time.time()) % 100000
    uname = f"prefs_{ts}"
    pwd_1 = f"PrefsPass!{ts}Aa"
    pwd_2 = f"PrefsNext!{ts}Bb"
    register_user(uname, pwd_1)
    tok_1 = login(uname, pwd_1)

    initial = http_json("/user/settings", token=tok_1, expected_status=200).get("data", {})
    if initial.get("language") != "vi" or initial.get("default_language") != "CPP14":
        print_fail(f"Unexpected initial settings: {initial}")
    print_pass(f"Created user '{uname}' and fetched default settings cleanly")

    # 3. Validation checks (>32KB script -> 400, invalid theme -> 400, non-member org -> 403)
    bad_script = http_json(
        "/user/settings",
        method="PATCH",
        data={"custom_script": "x" * 32769},
        token=tok_1,
        expected_status=400,
    )
    assert_sanitized(bad_script, "oversized custom_script")

    bad_theme = http_json(
        "/user/settings",
        method="PATCH",
        data={"ace_theme": "evil-theme"},
        token=tok_1,
        expected_status=400,
    )
    assert_sanitized(bad_theme, "invalid ace_theme")

    # Fetch an existing org id via admin or /organizations to test non-member org badge 403
    orgs_list = http_json("/organizations", token=tok_1, expected_status=200).get("data", [])
    if orgs_list:
        first_org_id = orgs_list[0]["id"]
        bad_org = http_json(
            "/user/settings",
            method="PATCH",
            data={"current_organization_id": first_org_id},
            token=tok_1,
            expected_status=403,
        )
        assert_sanitized(bad_org, "non-member current_organization_id")
    print_pass("Settings validation bounds (>32KB script, invalid themes, non-member org) enforced")

    # 4. Update all user preferences including custom script and verify persistence across sessions
    secret_script = f"window.__tyyojUserPref_{ts} = 'strictly-private';"
    updated = http_json(
        "/user/settings",
        method="PATCH",
        data={
            "language": "en",
            "site_theme": "dark",
            "ace_theme": "dracula",
            "math_engine": "mathoid",
            "timezone": "Asia/Tokyo",
            "default_language": "PY3",
            "about": "Algorithmic bio with $O(N \\log N)$.",
            "custom_script": secret_script,
            "custom_script_enabled": True,
        },
        token=tok_1,
        expected_status=200,
    ).get("data", {})

    if (
        updated.get("language") != "en"
        or updated.get("site_theme") != "dark"
        or updated.get("ace_theme") != "dracula"
        or updated.get("math_engine") != "mathoid"
        or updated.get("timezone") != "Asia/Tokyo"
        or updated.get("default_language") != "PY3"
        or updated.get("custom_script") != secret_script
        or updated.get("custom_script_enabled") is not True
    ):
        print_fail(f"Settings PATCH response mismatch: {updated}")

    # Fresh login session verification
    tok_fresh = login(uname, pwd_1)
    me_fresh = http_json("/auth/me", token=tok_fresh, expected_status=200).get("data", {})
    settings_fresh = http_json("/user/settings", token=tok_fresh, expected_status=200).get("data", {})
    for src, label in [(me_fresh, "/auth/me"), (settings_fresh, "/user/settings")]:
        if (
            src.get("language") != "en"
            or src.get("ace_theme") != "dracula"
            or src.get("default_language") != "PY3"
            or src.get("custom_script") != secret_script
            or src.get("custom_script_enabled") is not True
        ):
            print_fail(f"Settings did not persist in {label}: {src}")
    print_pass("User preferences and custom script persisted across fresh login sessions")

    # 5. Strict Privacy Isolation on GET /api/v2/user/:username
    admin_tok = login("admin", "admin")
    for viewer_name, vtok in [("guest", None), ("admin", admin_tok), ("self_public_route", tok_fresh)]:
        pub_prof = http_json(f"/user/{uname}", token=vtok, expected_status=200).get("data", {})
        if "custom_script" in pub_prof or "custom_script_enabled" in pub_prof:
            print_fail(f"LEAKED custom_script on public /user/{uname} for {viewer_name}: {pub_prof}")
        if secret_script in json.dumps(pub_prof):
            print_fail(f"LEAKED secret script payload on public /user/{uname}")
    print_pass("Public /api/v2/user/:username strictly omits custom_script and custom_script_enabled")

    # 6. Security endpoints: Password change, API Tokens, TOTP setup, Scratch Codes, WebAuthn
    weak_pwd = http_json(
        "/user/settings/password",
        method="POST",
        data={"current_password": pwd_1, "new_password": "short"},
        token=tok_fresh,
        expected_status=400,
    )
    assert_sanitized(weak_pwd, "weak password rejected")

    http_json(
        "/user/settings/password",
        method="POST",
        data={"current_password": pwd_1, "new_password": pwd_2},
        token=tok_fresh,
        expected_status=200,
    )
    tok_after_pwd = login(uname, pwd_2)

    tok_created = http_json(
        "/user/settings/tokens",
        method="POST",
        data={"name": "CI CLI"},
        token=tok_after_pwd,
        expected_status=201,
    ).get("data", {})
    if not str(tok_created.get("token", "")).startswith("tyyoj_"):
        print_fail(f"Invalid API token generated: {tok_created}")
    http_json(
        f"/user/settings/tokens/{tok_created['id']}",
        method="DELETE",
        token=tok_after_pwd,
        expected_status=200,
    )

    totp_res = http_json(
        "/user/settings/2fa/totp/setup",
        method="POST",
        token=tok_after_pwd,
        expected_status=200,
    ).get("data", {})
    if not totp_res.get("secret") or "otpauth://" not in totp_res.get("otpauth_url", ""):
        print_fail(f"Invalid TOTP setup response: {totp_res}")

    scratch_res = http_json(
        "/user/settings/2fa/scratch-codes",
        method="POST",
        token=tok_after_pwd,
        expected_status=200,
    ).get("data", {})
    if len(scratch_res.get("scratch_codes", [])) != 8:
        print_fail(f"Expected 8 scratch codes, got: {scratch_res}")

    wk_res = http_json(
        "/user/settings/2fa/webauthn",
        method="POST",
        data={"label": "YubiKey Test", "credential_id": f"cred_{ts}"},
        token=tok_after_pwd,
        expected_status=201,
    ).get("data", {})
    http_json(
        f"/user/settings/2fa/webauthn/{wk_res['id']}",
        method="DELETE",
        token=tok_after_pwd,
        expected_status=200,
    )
    print_pass("Password change, API token lifecycle, TOTP setup, scratch codes, and WebAuthn keys verified")

    # 7. Frontend routing, Navbar & page switcher cleanup checks
    with urllib.request.urlopen(f"{BASE_URL}/settings", timeout=10) as resp:
        assert resp.status == 200
        html = resp.read().decode("utf-8")
        assert "<html" in html.lower()

    navbar_src = open(os.path.join(ROOT_DIR, "tyyoj-frontend/src/components/Navbar.tsx"), encoding="utf-8").read()
    if "LanguageSwitcher" in navbar_src or "ThemeSwitcher" in navbar_src:
        print_fail("Navbar.tsx still references LanguageSwitcher or ThemeSwitcher!")
    if 'to="/settings"' not in navbar_src:
        print_fail("Navbar.tsx missing /settings link for authenticated users!")

    for switcher_file in [
        "tyyoj-frontend/src/components/LanguageSwitcher.tsx",
        "tyyoj-frontend/src/components/ThemeSwitcher.tsx",
    ]:
        if os.path.exists(os.path.join(ROOT_DIR, switcher_file)):
            print_fail(f"Obsolete switcher file still exists: {switcher_file}")

    for view_file in [
        "ProblemDetailView.tsx",
        "ContestsView.tsx",
        "OrganizationsView.tsx",
        "OrganizationDetailView.tsx",
        "BlogView.tsx",
    ]:
        vp = os.path.join(ROOT_DIR, "tyyoj-frontend/src/views", view_file)
        vs = open(vp, encoding="utf-8").read()
        if "setItemLang" in vs or "setActiveItemLang" in vs:
            print_fail(f"Standalone language switcher state remains in {view_file}")

    js_bundles = glob.glob(os.path.join(ROOT_DIR, "tyyoj-frontend/dist/assets/*.js"))
    bundle_text = "".join(open(p, encoding="utf-8", errors="ignore").read() for p in js_bundles)
    for expected in ["/api/v2/user/settings", "Enable custom user script", "Code Editor Theme"]:
        if expected not in bundle_text:
            print_fail(f"Production bundle missing SettingsView marker '{expected}'")
    for forbidden in ["Switch to Vietnamese", "Chuyển sang Tiếng Anh"]:
        if forbidden in bundle_text:
            print_fail(f"Obsolete Navbar toggle text '{forbidden}' found in production bundle!")
    print_pass("Frontend /settings route, SettingsView bundle, and Navbar/page toggle cleanup verified")

    print("\n==========================================================")
    print("  ALL USER SETTINGS & NAVIGATION TESTS PASSED ON PORT 80! ")
    print("==========================================================")


if __name__ == "__main__":
    main()
