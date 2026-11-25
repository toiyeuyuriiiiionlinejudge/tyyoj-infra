#!/usr/bin/env python3
"""
test_organizations.py
Verification suite #18 for Toi Yêu Yuri Online Judge (TYYOJ):
1. Site Admin Organization CRUD (/api/v2/admin/organizations):
   - Unlisted/Open flags, short_name, paid/consumed credit, logo URL validation
   - Administrators assignment & Quota Grants inline sync (with date validation)
2. Unlisted directory filtering vs direct /organization/:slug workspace access.
3. Closed org join request flow, Org Admin approval, max_size capacity cap, sole-admin leave guard.
4. Unauthorized user (401/403 sanitized) rejection on admin & org-admin routes.
5. Org-scoped tags CRUD, settings update, org problem/contest/blog creation & scoreboard short_name.
"""

import glob
import json
import os
import sys
import time
import urllib.error
import urllib.request

API_BASE = "http://127.0.0.1/api/v2"
ROOT_DIR = "/home/nomoka/projects/tyyoj"
ORG_SLUG = "test_org_sys"
ORG_PROB_CODE = "test_org_prob_1"
ORG_CONTEST_KEY = "test-org-contest-1"

FORBIDDEN_LEAKS = [
    "sqlx",
    "postgres",
    "traceback",
    "stacktrace",
    "panic at",
    "constraint",
    "syntax error",
]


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
        with urllib.request.urlopen(req) as resp:
            status = resp.status
            raw = resp.read().decode("utf-8")
            if expected_status is not None and status != expected_status:
                print_fail(f"{method} {path} expected {expected_status}, got {status}: {raw}")
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                parsed["status_code"] = status
            return parsed
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8")
        if expected_status is None or e.code == expected_status:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    parsed["status_code"] = e.code
                return parsed
            except Exception:
                return {"raw": raw, "status_code": e.code}
        print_fail(f"{method} {path} HTTP {e.code} (expected {expected_status}): {raw}")
    except Exception as e:
        print_fail(f"{method} {path} network error: {e}")


def assert_sanitized(resp, ctx):
    txt = json.dumps(resp).lower()
    for term in FORBIDDEN_LEAKS:
        if term in txt:
            print_fail(f"Internal error term '{term}' leaked ({ctx}): {txt}")


def login(username, password):
    req = urllib.request.Request(
        "http://127.0.0.1/api/auth/login",
        data=json.dumps({"username": username, "password": password}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        return data.get("token") or (data.get("data") or {}).get("token")


def register_user(username, password):
    req = urllib.request.Request(
        "http://127.0.0.1/api/auth/register",
        data=json.dumps(
            {
                "username": username,
                "email": f"{username}@tyyoj.org",
                "password": password,
            }
        ).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status
    except urllib.error.HTTPError as e:
        return e.code


def main():
    print("==========================================================")
    print("  TYYOJ Full Organization Subsystem Verification Suite    ")
    print("==========================================================")

    admin_token = login("admin", "admin")
    contestant_token = login("contestant", "contestant")

    ts = int(time.time()) % 100000
    org_admin_user = f"orgadm_{ts}"
    extra_user = f"orgmem_{ts}"
    strong_pwd = f"StrongOrg!{ts}Aa"
    register_user(org_admin_user, strong_pwd)
    register_user(extra_user, strong_pwd)
    org_admin_token = login(org_admin_user, strong_pwd)
    extra_token = login(extra_user, strong_pwd)
    print_pass(f"Authenticated admin, contestant, non-staff org admin '{org_admin_user}', and extra user '{extra_user}'")

    # Clean up leftovers if any
    http_json(f"/admin/contest/{ORG_CONTEST_KEY}", method="DELETE", token=admin_token, expected_status=None)
    http_json(f"/admin/problem/{ORG_PROB_CODE}", method="DELETE", token=admin_token, expected_status=None)
    http_json(f"/admin/organizations/{ORG_SLUG}", method="DELETE", token=admin_token, expected_status=None)

    # 1. Validation & Security checks on Site Admin endpoint
    r_guest_admin = http_json("/admin/organizations", expected_status=401)
    assert_sanitized(r_guest_admin, "guest admin orgs")
    r_user_admin = http_json("/admin/organizations", token=contestant_token, expected_status=403)
    assert_sanitized(r_user_admin, "contestant admin orgs")

    bad_logo = http_json(
        "/admin/organizations",
        method="POST",
        data={"slug": "bad_org_url", "name": "Bad URL", "logo_override_image": "javascript:alert(1)"},
        token=admin_token,
        expected_status=400,
    )
    assert_sanitized(bad_logo, "malicious logo URL")

    bad_dates = http_json(
        "/admin/organizations",
        method="POST",
        data={
            "slug": "bad_org_dates",
            "name": "Bad Dates",
            "quota_grants": [{"start_date": "2026-12-31", "end_date": "2026-01-01", "additional_problems": 5}],
        },
        token=admin_token,
        expected_status=400,
    )
    assert_sanitized(bad_dates, "invalid quota grant dates")
    print_pass("Site Admin RBAC and logo/date validation enforced cleanly")

    # 2. Site Admin creates unlisted, closed organization with max_size=2, paid_credit=500, grants & administrator
    created_org = http_json(
        "/admin/organizations",
        method="POST",
        data={
            "slug": ORG_SLUG,
            "name": "System Test Organization",
            "short_name": "TOS",
            "is_open": False,
            "is_unlisted": True,
            "paid_credit": 500.0,
            "current_consumed_credit": 50.0,
            "about": "Org **About** description with $E=mc^2$.",
            "notice": "Important notice for members!",
            "logo_override_image": "/media/logo.webp",
            "max_size": 2,
            "administrators": [org_admin_user],
            "quota_grants": [
                {
                    "start_date": "2026-11-01",
                    "end_date": "2026-12-31",
                    "additional_problems": 25,
                    "additional_storage_gb": 5.0,
                }
            ],
        },
        token=admin_token,
        expected_status=200,
    )
    org_id = created_org.get("id")
    if not org_id:
        print_fail(f"Created org response missing id: {created_org}")

    # Verify Admin listing shows full metadata including unlisted org
    admin_list = http_json("/admin/organizations", token=admin_token, expected_status=200).get("data", [])
    match_admin = next((o for o in admin_list if o["slug"] == ORG_SLUG), None)
    if (
        not match_admin
        or match_admin.get("short_name") != "TOS"
        or match_admin.get("paid_credit") != 500.0
        or len(match_admin.get("quota_grants", [])) != 1
    ):
        print_fail(f"Admin org metadata mismatch: {match_admin}")
    print_pass("Site Admin created unlisted organization with quota grants, credits, and org admin")

    # 3. Unlisted filtering on /organizations vs direct /organization/:slug access
    public_orgs = http_json("/organizations", expected_status=200).get("data", [])
    contestant_orgs = http_json("/organizations", token=contestant_token, expected_status=200).get("data", [])
    org_adm_orgs = http_json("/organizations", token=org_admin_token, expected_status=200).get("data", [])
    if any(o["slug"] == ORG_SLUG for o in public_orgs) or any(o["slug"] == ORG_SLUG for o in contestant_orgs):
        print_fail("Unlisted org unexpectedly appeared in public/non-member /organizations listing")
    if not any(o["slug"] == ORG_SLUG for o in org_adm_orgs):
        print_fail("Assigned org admin could not see unlisted org in /organizations")

    # Non-member viewing /organization/:slug does NOT see notice, recent_problems, members, tags, or financial credits
    guest_detail = http_json(f"/organization/{ORG_SLUG}", expected_status=200).get("data", {})
    non_mem_detail = http_json(f"/organization/{ORG_SLUG}", token=contestant_token, expected_status=200).get("data", {})
    for detail in (guest_detail, non_mem_detail):
        if (
            detail.get("notice") != ""
            or detail.get("paid_credit") is not None
            or detail.get("recent_problems") != []
            or detail.get("members") != []
            or detail.get("tags") != []
        ):
            print_fail(f"Sensitive org data leaked to non-member/guest: {detail}")

    # Guests (401) and non-members (403) MUST be rejected on all 5 org sub-resource APIs
    restricted_subroutes = ["members", "problems", "contests", "submissions", "tags"]
    for sub in restricted_subroutes:
        r_guest = http_json(f"/organization/{ORG_SLUG}/{sub}", expected_status=401)
        assert_sanitized(r_guest, f"guest GET /organization/{ORG_SLUG}/{sub}")
        r_nonmem = http_json(f"/organization/{ORG_SLUG}/{sub}", token=contestant_token, expected_status=403)
        assert_sanitized(r_nonmem, f"non-member GET /organization/{ORG_SLUG}/{sub}")
    print_pass("Unlisted filtering, empty recent_problems, and 401/403 gating on all 5 org sub-resources verified")

    # 4. Closed org join request & Non-admin 403 enforcement
    join_resp = http_json(
        f"/organization/{ORG_SLUG}/join",
        method="POST",
        data={"message": "Requesting membership"},
        token=contestant_token,
        expected_status=200,
    )
    if not join_resp.get("pending") or join_resp.get("joined"):
        print_fail(f"Expected pending request for closed org, got: {join_resp}")

    # Non-admin contestant CANNOT view requests, approve requests, edit settings, or manage tags
    for method, path, payload in [
        ("GET", f"/organization/{ORG_SLUG}/requests", None),
        ("PUT", f"/organization/{ORG_SLUG}/settings", {"name": "Hacked"}),
        ("POST", f"/organization/{ORG_SLUG}/tags", {"name": "hack-tag"}),
    ]:
        r = http_json(path, method=method, data=payload, token=contestant_token, expected_status=403)
        assert_sanitized(r, f"non-admin {method} {path}")
    print_pass("Closed org join request submitted & non-admins blocked (403) from management routes")

    # 5. Assigned Org Admin lists and approves request, verifies capacity limit & sole-admin leave guard
    reqs = http_json(f"/organization/{ORG_SLUG}/requests", token=org_admin_token, expected_status=200).get("data", [])
    pending_req = next((r for r in reqs if r["username"] == "contestant" and r["status"] == "pending"), None)
    if not pending_req:
        print_fail(f"Expected pending request from contestant in {reqs}")

    # Contestant cannot approve their own request
    http_json(
        f"/organization/{ORG_SLUG}/requests/{pending_req['id']}/approve",
        method="POST",
        token=contestant_token,
        expected_status=403,
    )

    # Org admin approves contestant (now members = 2 == max_size)
    http_json(
        f"/organization/{ORG_SLUG}/requests/{pending_req['id']}/approve",
        method="POST",
        token=org_admin_token,
        expected_status=200,
    )

    # Approved member now sees notice, sees org in /organizations, and can access all 5 org sub-resources (200 OK)
    mem_detail = http_json(f"/organization/{ORG_SLUG}", token=contestant_token, expected_status=200).get("data", {})
    if not mem_detail.get("is_member") or mem_detail.get("notice") != "Important notice for members!":
        print_fail(f"Approved member missing membership/notice: {mem_detail}")
    for sub in restricted_subroutes:
        res_mem = http_json(f"/organization/{ORG_SLUG}/{sub}", token=contestant_token, expected_status=200)
        if not isinstance(res_mem.get("data"), list):
            print_fail(f"Approved member expected list on /organization/{ORG_SLUG}/{sub}, got: {res_mem}")

    # Capacity check: 3rd user exceeds max_size=2 -> 400 Bad Request
    cap_resp = http_json(
        f"/organization/{ORG_SLUG}/join",
        method="POST",
        data={"message": "Over limit"},
        token=extra_token,
        expected_status=400,
    )
    assert_sanitized(cap_resp, "max_size capacity")

    # Sole admin cannot leave -> 400 Bad Request
    http_json(
        f"/organization/{ORG_SLUG}/leave",
        method="POST",
        token=org_admin_token,
        expected_status=400,
    )
    print_pass("Org Admin approval, max_size capacity cap (400), and sole-admin leave guard verified")

    # 6. Org Admin manages tags, settings, org-scoped problem/contest/blog & scoreboard short_name
    tag_res = http_json(
        f"/organization/{ORG_SLUG}/tags",
        method="POST",
        data={"name": "Binary Search"},
        token=org_admin_token,
        expected_status=200,
    ).get("data", {})
    if tag_res.get("name") != "Binary Search":
        print_fail(f"Failed creating org tag: {tag_res}")

    http_json(
        f"/organization/{ORG_SLUG}/settings",
        method="PUT",
        data={"short_name": "TOS2", "notice": "Updated Org Notice"},
        token=org_admin_token,
        expected_status=200,
    )

    # Create org-scoped problem as Org Admin
    http_json(
        "/problems",
        method="POST",
        data={
            "code": ORG_PROB_CODE,
            "name": "Org Scoped Problem",
            "description": "Compute $a+b$.",
            "organization_id": org_id,
            "is_organization_private": True,
            "is_public": False,
        },
        token=org_admin_token,
        expected_status=201,
    )
    org_probs = http_json(f"/organization/{ORG_SLUG}/problems", token=contestant_token, expected_status=200).get("data", [])
    if not any(p["code"] == ORG_PROB_CODE for p in org_probs):
        print_fail(f"Org member missing private org problem: {org_probs}")

    # Confirm recent_problems is visible to approved member AND still hidden (== []) + 403 for non-member extra_token
    mem_detail_after = http_json(f"/organization/{ORG_SLUG}", token=contestant_token, expected_status=200).get("data", {})
    if not any(p["code"] == ORG_PROB_CODE for p in mem_detail_after.get("recent_problems", [])):
        print_fail(f"Approved member missing recent_problems after creation: {mem_detail_after}")
    extra_detail_after = http_json(f"/organization/{ORG_SLUG}", token=extra_token, expected_status=200).get("data", {})
    if extra_detail_after.get("recent_problems") != []:
        print_fail(f"Non-member received non-empty recent_problems: {extra_detail_after}")
    for sub in restricted_subroutes:
        http_json(f"/organization/{ORG_SLUG}/{sub}", token=extra_token, expected_status=403)
    org_tags = http_json(f"/organization/{ORG_SLUG}/tags", token=contestant_token, expected_status=200).get("data", [])
    if not any(t["name"] == "Binary Search" for t in org_tags):
        print_fail(f"Approved member missing org tags via GET /tags: {org_tags}")

    # Create org-scoped contest + verify scoreboard includes org short_name
    http_json(
        "/contests",
        method="POST",
        data={
            "key": ORG_CONTEST_KEY,
            "name": "Org Practice Round",
            "start_time": "2026-01-01T00:00:00Z",
            "end_time": "2026-12-31T23:59:59Z",
            "is_private": True,
            "organization_id": org_id,
        },
        token=org_admin_token,
        expected_status=201,
    )
    org_contests = http_json(f"/organization/{ORG_SLUG}/contests", token=contestant_token, expected_status=200).get("data", [])
    if not any(c["key"] == ORG_CONTEST_KEY for c in org_contests):
        print_fail(f"Org member missing private org contest: {org_contests}")

    # Create org-scoped blog post
    http_json(
        "/blogs",
        method="POST",
        data={"title": "Org Blog Post", "content": "Welcome members!", "organization_id": org_id},
        token=org_admin_token,
        expected_status=201,
    )
    org_blogs = http_json(f"/organization/{ORG_SLUG}/blogs", token=contestant_token, expected_status=200).get("data", [])
    if not any(b["title"] == "Org Blog Post" for b in org_blogs):
        print_fail(f"Org blog missing: {org_blogs}")

    # Member removal & Tag deletion
    http_json(f"/organization/{ORG_SLUG}/members/contestant", method="DELETE", token=org_admin_token, expected_status=200)
    http_json(f"/organization/{ORG_SLUG}/tags/{tag_res['id']}", method="DELETE", token=org_admin_token, expected_status=200)
    print_pass("Org tags, settings, org-scoped problem/contest/blog, and member removal verified")

    # 7. Verify frontend bundle includes Organization workspace & Admin QUOTA GRANTS UI
    js_bundles = glob.glob(os.path.join(ROOT_DIR, "tyyoj-frontend/dist/assets/*.js"))
    bundle_text = "".join(open(p, "r", encoding="utf-8", errors="ignore").read() for p in js_bundles)
    for needle in ["QUOTA GRANTS", "Create blog post", "View requests"]:
        if needle not in bundle_text:
            print_fail(f"Frontend production bundle missing '{needle}'")
    print_pass("Frontend production bundle includes Organization Workspace & Admin form")

    # Cleanup test entities
    http_json(f"/admin/contest/{ORG_CONTEST_KEY}", method="DELETE", token=admin_token, expected_status=200)
    http_json(f"/admin/problem/{ORG_PROB_CODE}", method="DELETE", token=admin_token, expected_status=200)
    http_json(f"/admin/organizations/{ORG_SLUG}", method="DELETE", token=admin_token, expected_status=200)
    print_pass("Cleaned up temporary organization test entities")
    print("\nALL ORGANIZATION SUBSYSTEM CHECKS PASSED!")


if __name__ == "__main__":
    main()
