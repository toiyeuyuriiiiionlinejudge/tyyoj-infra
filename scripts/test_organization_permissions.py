#!/usr/bin/env python3
"""
test_organization_permissions.py
Verification suite for Organization RBAC, server-computed capability flags,
cross-org IDOR locks, admin promotion/demotion, and sole-admin protection:
1. Unauthenticated guest gets all `can_*` / `is_*` flags = false and restricted fields hidden.
2. Member vs non-member capability isolation; regular member blocked (403) on management APIs.
3. Staff user WITHOUT org admin or global org perms (`admin_tier='curator'`, 0 perms) gets 403.
4. Org Admin A cannot create problems, contests, or blogs scoped to Org B (cross-org IDOR).
5. Org admin promote/demote endpoints + sole-admin leave/demotion lock + transactional join cap.
6. Frontend production bundle includes Organization admin promotion/demotion controls.
"""

import glob
import os
import time

from test_common import (
    ROOT_DIR,
    api_json,
    assert_sanitized,
    login,
    print_fail,
    print_pass,
    rand_suffix,
    register_temp_user,
)


def main() -> None:
    print("==========================================================")
    print("  TYYOJ Organization RBAC & Permission Flags Suite        ")
    print("==========================================================")

    admin_token = login("admin", "admin")
    suffix = f"{int(time.time()) % 100000}_{rand_suffix(4)}"
    pwd = f"OrgRbac!{suffix}Aa"

    user_a = f"org_ua_{suffix}"
    user_b = f"org_ub_{suffix}"
    org_adm_a = f"org_adma_{suffix}"
    org_adm_b = f"org_admb_{suffix}"
    staff_noperms = f"org_staff0_{suffix}"

    for uname in (user_a, user_b, org_adm_a, org_adm_b):
        st, body = register_temp_user(uname, pwd, check_status=False)
        if st not in (200, 201):
            print_fail(f"Failed registering {uname}: {st} {body}")

    # Mint staff user with is_staff=true (tier=curator) and ZERO permissions via /admin/users
    st_staff = api_json(
        "/admin/users",
        method="POST",
        data={
            "username": staff_noperms,
            "email": f"{staff_noperms}@example.org",
            "password": pwd,
            "is_active": True,
            "admin_tier": "curator",
            "permission_ids": [],
            "group_ids": [],
        },
        token=admin_token,
        expected_status=None,
        include_status_code=True,
    )
    if st_staff.get("status_code") not in (200, 201):
        print_fail(f"Failed creating curator without perms: {st_staff}")

    tok_a = login(user_a, pwd)
    tok_b = login(user_b, pwd)
    tok_adm_a = login(org_adm_a, pwd)
    tok_adm_b = login(org_adm_b, pwd)
    tok_staff0 = login(staff_noperms, pwd)

    slug_a = f"org_rbac_a_{suffix}"
    slug_b = f"org_rbac_b_{suffix}"
    prob_b_idor = f"org_idor_p_{rand_suffix(5)}"
    contest_b_idor = f"org-idor-c-{rand_suffix(5)}"

    try:
        # 1. Create Org A (closed, max_size=2, admin=org_adm_a) & Org B (open, admin=org_adm_b)
        org_a_resp = api_json(
            "/admin/organizations",
            method="POST",
            data={
                "slug": slug_a,
                "name": "RBAC Alpha Org",
                "short_name": "ALPH",
                "about": "Alpha org",
                "notice": "Secret Alpha Member Notice",
                "is_open": False,
                "is_unlisted": False,
                "max_size": 2,
                "access_code": "ALPHA-CODE",
                "paid_credit": 50.0,
                "administrators": [org_adm_a],
            },
            token=admin_token,
            expected_status=200,
        )
        org_a_id = org_a_resp.get("id") or org_a_resp.get("data", {}).get("id")

        org_b_resp = api_json(
            "/admin/organizations",
            method="POST",
            data={
                "slug": slug_b,
                "name": "RBAC Beta Org",
                "short_name": "BETA",
                "about": "Beta org",
                "is_open": True,
                "administrators": [org_adm_b],
            },
            token=admin_token,
            expected_status=200,
        )
        org_b_id = org_b_resp.get("id") or org_b_resp.get("data", {}).get("id")

        # Create a private org problem inside Org A to verify notice & private problem redaction
        api_json(
            "/problems",
            method="POST",
            data={
                "code": f"priv_{suffix[:8]}",
                "name": "Alpha Org Secret Problem",
                "description": "Secret statement",
                "points": 100,
                "time_limit": 1.0,
                "memory_limit": 65536,
                "is_public": False,
                "is_organization_private": True,
                "organization_id": org_a_id,
            },
            token=tok_adm_a,
            expected_status=201,
        )

        # 2. Verify Guest gets strictly FALSE capability flags & redacted notice/problems/billing
        guest_detail = api_json(f"/organization/{slug_a}", expected_status=200)["data"]
        false_flags = [
            "is_authenticated",
            "is_member",
            "has_pending_join_request",
            "is_org_admin",
            "is_site_admin",
            "can_manage",
            "can_create_problem",
            "can_create_contest",
            "can_post_blog",
            "can_manage_tags",
            "can_manage_translations",
        ]
        for flag in false_flags:
            if guest_detail.get(flag) is not False:
                print_fail(f"Guest org flag '{flag}' leaked non-False value: {guest_detail.get(flag)}")
        if guest_detail.get("notice") not in ("", None):
            print_fail(f"Guest leaked member-only org notice: {guest_detail.get('notice')}")
        if guest_detail.get("recent_problems"):
            print_fail(f"Guest leaked org-private recent_problems: {guest_detail.get('recent_problems')}")
        if guest_detail.get("paid_credit") is not None:
            print_fail(f"Guest leaked org paid_credit: {guest_detail.get('paid_credit')}")
        print_pass("Guest GET /organization/:slug capability flags, notice, billing & private problems redacted.")

        # 3. Verify guest gets 401 and non-member/plain-staff get 403 on protected endpoints
        for method, path, payload in [
            ("PUT", f"/organization/{slug_a}/settings", {"name": "Hijack"}),
            ("POST", f"/organization/{slug_a}/tags", {"name": "EvilTag"}),
            ("GET", f"/organization/{slug_a}/requests", None),
            ("GET", f"/organization/{slug_a}/billing", None),
            ("POST", f"/organization/{slug_a}/admins", {"username": user_b}),
            ("PUT", f"/organization/{slug_a}/translations/en", {"name": "Evil", "about": "", "notice": ""}),
        ]:
            r401 = api_json(path, method=method, data=payload, token=None, expected_status=401, include_status_code=True)
            assert_sanitized(r401, f"guest {method} {path}")
            r_ub = api_json(path, method=method, data=payload, token=tok_b, expected_status=403, include_status_code=True)
            assert_sanitized(r_ub, f"non-member {method} {path}")
            r_st0 = api_json(path, method=method, data=payload, token=tok_staff0, expected_status=403, include_status_code=True)
            assert_sanitized(r_st0, f"staff-no-perms {method} {path}")

        print_pass("Unauthenticated (401), non-member (403), and staff-no-perms (403) blocked across org management APIs.")

        # 4. Closed org approval flow + capacity limit + wrong access code bypass check
        bad_join = api_json(
            f"/organization/{slug_a}/join",
            method="POST",
            data={"access_code": "WRONG-CODE", "message": "Let me in"},
            token=tok_b,
            expected_status=403,
            include_status_code=True,
        )
        assert_sanitized(bad_join, "wrong org access code")

        # Queue pending join requests for both user_a and user_b while member_count (1) < max_size (2)
        api_json(
            f"/organization/{slug_a}/join",
            method="POST",
            data={"message": "Request from A"},
            token=tok_a,
            expected_status=200,
        )
        api_json(
            f"/organization/{slug_a}/join",
            method="POST",
            data={"message": "Request from B"},
            token=tok_b,
            expected_status=200,
        )
        detail_a_pending = api_json(f"/organization/{slug_a}", token=tok_a, expected_status=200)["data"]
        if detail_a_pending.get("is_member") or not detail_a_pending.get("has_pending_join_request"):
            print_fail(f"Closed org join must stay pending for user_a: {detail_a_pending}")

        reqs = api_json(f"/organization/{slug_a}/requests", token=tok_adm_a, expected_status=200)["data"]
        pending_req = next((r for r in reqs if r["username"] == user_a and r["status"] == "pending"), None)
        req_b = next((r for r in reqs if r["username"] == user_b and r["status"] == "pending"), None)
        if not pending_req or not req_b:
            print_fail(f"Expected pending join requests for {user_a} and {user_b}, got: {reqs}")

        api_json(f"/organization/{slug_a}/requests/{pending_req['id']}/approve", method="POST", token=tok_adm_a, expected_status=200)
        # Re-approving an already approved request must fail cleanly
        api_json(f"/organization/{slug_a}/requests/{pending_req['id']}/approve", method="POST", token=tok_adm_a, expected_status=400)

        # Max size is now 2 (org_adm_a + user_a), so approving user_b's queued request must fail at capacity
        api_json(f"/organization/{slug_a}/requests/{req_b['id']}/approve", method="POST", token=tok_adm_a, expected_status=400)

        # Approved regular member sees notice/members/problems, can_manage stays False, gets 403 on settings
        member_view = api_json(f"/organization/{slug_a}", token=tok_a, expected_status=200)["data"]
        if not member_view.get("is_authenticated") or not member_view.get("is_member") or member_view.get("can_manage"):
            print_fail(f"Unexpected member capabilities for user_a: {member_view}")
        if member_view.get("notice") != "Secret Alpha Member Notice":
            print_fail(f"Approved member missing org notice: {member_view.get('notice')}")
        api_json(f"/organization/{slug_a}/settings", method="PUT", data={"name": "Member Edit"}, token=tok_a, expected_status=403)
        print_pass("Member capabilities, capacity enforcement, and approval workflow verified.")

        # 5. Cross-Org IDOR: org_adm_a MUST NOT create problem, contest, or blog targeting Org B
        api_json(
            "/problems",
            method="POST",
            data={
                "code": prob_b_idor,
                "name": "IDOR Problem",
                "description": "Cross-org leak",
                "organization_id": org_b_id,
            },
            token=tok_adm_a,
            expected_status=403,
        )
        api_json(
            "/contests",
            method="POST",
            data={
                "key": contest_b_idor,
                "name": "IDOR Contest",
                "start_time": "2026-12-01T10:00:00Z",
                "end_time": "2026-12-01T12:00:00Z",
                "organization_id": org_b_id,
            },
            token=tok_adm_a,
            expected_status=403,
        )
        api_json(
            "/blog",
            method="POST",
            data={"title": "IDOR Org Blog", "content": "Cross-org blog", "organization_id": org_b_id},
            token=tok_adm_a,
            expected_status=403,
        )
        print_pass("Cross-organization IDOR blocked (403) on problem, contest, and blog creation.")

        # 6. Sole-admin lock + Admin Promotion & Demotion flow
        api_json(f"/organization/{slug_a}/leave", method="POST", token=tok_adm_a, expected_status=400)
        api_json(f"/organization/{slug_a}/admins/{org_adm_a}", method="DELETE", token=tok_adm_a, expected_status=400)

        # Promote user_a -> now user_a has is_org_admin=True & can_manage=True
        api_json(f"/organization/{slug_a}/admins", method="POST", data={"username": user_a}, token=tok_adm_a, expected_status=200)
        promoted_view = api_json(f"/organization/{slug_a}", token=tok_a, expected_status=200)["data"]
        for cap in ["is_org_admin", "can_manage", "can_create_problem", "can_create_contest", "can_post_blog", "can_manage_tags"]:
            if not promoted_view.get(cap):
                print_fail(f"Expected promoted org admin user_a to have '{cap}'=True")

        # user_a demotes org_adm_a -> org_adm_a immediately loses admin access
        api_json(f"/organization/{slug_a}/admins/{org_adm_a}", method="DELETE", token=tok_a, expected_status=200)
        api_json(f"/organization/{slug_a}/settings", method="PUT", data={"name": "Demoted fail"}, token=tok_adm_a, expected_status=403)
        api_json(f"/organization/{slug_a}/billing", token=tok_adm_a, expected_status=403)
        print_pass("Sole-admin lock, promotion, and immediate demotion revocation verified.")

        # 7. Check compiled frontend bundle contains admin promotion UI controls
        js_files = glob.glob(os.path.join(ROOT_DIR, "tyyoj-frontend", "dist", "assets", "*.js"))
        bundle = ""
        for p in js_files:
            with open(p, "r", encoding="utf-8", errors="ignore") as f:
                bundle += f.read() + "\n"
        for marker in ("Manage Administrators", "Promote to Admin", "can_manage"):
            if marker not in bundle:
                print_fail(f"Frontend dist bundle missing expected symbol: {marker}")
        print_pass("Frontend bundle includes Organization admin promotion & server capability checks.")
    finally:
        api_json(f"/admin/problem/priv_{suffix[:8]}", method="DELETE", token=admin_token, expected_status=None)
        api_json(f"/admin/organizations/{slug_a}", method="DELETE", token=admin_token, expected_status=None)
        api_json(f"/admin/organizations/{slug_b}", method="DELETE", token=admin_token, expected_status=None)


if __name__ == "__main__":
    main()
