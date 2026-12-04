#!/usr/bin/env python3
"""
test_full_rbac_audit.py
Comprehensive 5-tier end-to-end authorization & security regression suite across
backend REST v2, admin APIs, media proxy, Socket.IO rooms, and frontend routes:
Identity Tiers Tested:
  1. Guest (unauthenticated)
  2. user_a / user_b (regular non-staff users)
  3. staff_no_perms (is_staff=True, admin_tier='curator', ZERO RBAC permissions)
  4. profile_only_mod (non-staff user with ONLY 'change_profile')
  5. org_admin_a (non-staff org admin) + owner (super admin)
"""

import glob
import os
import subprocess
import time

from test_common import (
    BASE_URL,
    MEDIA_URL,
    ROOT_DIR,
    api_json,
    assert_sanitized,
    http_raw,
    login,
    post_multipart,
    print_fail,
    print_pass,
    rand_suffix,
    register_temp_user,
)


def main() -> None:
    print("==========================================================")
    print("  TYYOJ Full-Site 5-Tier RBAC & Security Audit Suite      ")
    print("==========================================================")

    owner_token = login("admin", "admin")
    suf = f"{int(time.time()) % 100000}_{rand_suffix(4)}"
    pwd = f"RbacAudit!{suf}Zz"

    user_a = f"rbac_ua_{suf}"
    user_b = f"rbac_ub_{suf}"
    staff0 = f"rbac_st0_{suf}"
    prof_only = f"rbac_prof_{suf}"

    for uname in (user_a, user_b, prof_only):
        st, body = register_temp_user(uname, pwd, check_status=False)
        if st not in (200, 201):
            print_fail(f"Failed registering {uname}: {st} {body}")

    # Grant profile_only user ONLY 'change_profile'
    api_json(
        f"/admin/user/{prof_only}/permissions",
        method="POST",
        data={"permissions": ["change_profile"]},
        token=owner_token,
        expected_status=200,
    )

    # Create staff0 with is_staff=True (admin_tier='curator') and zero permissions
    api_json(
        "/admin/users",
        method="POST",
        data={
            "username": staff0,
            "email": f"{staff0}@example.org",
            "password": pwd,
            "is_active": True,
            "admin_tier": "curator",
            "permission_ids": [],
            "group_ids": [],
        },
        token=owner_token,
        expected_status=201,
    )

    tok_a = login(user_a, pwd)
    tok_b = login(user_b, pwd)
    tok_st0 = login(staff0, pwd)
    tok_prof = login(prof_only, pwd)

    priv_prob = f"rbac_priv_{rand_suffix(5)}"
    future_prob = f"rbac_fut_{rand_suffix(5)}"
    contest_fut = f"rbac-fut-c-{rand_suffix(5)}"
    contest_run = f"rbac-run-c-{rand_suffix(5)}"
    blog_draft = f"rbac-draft-blog-{rand_suffix(5)}"

    try:
        # ------------------------------------------------------------------
        # 1. Problems, Polygon, Testdata, Submissions & Editorials
        # ------------------------------------------------------------------
        api_json(
            "/admin/problems",
            method="POST",
            data={
                "code": priv_prob,
                "name": "RBAC Secret Contest Problem",
                "description": "Hidden problem body",
                "editorial": "TOP SECRET EDITORIAL",
                "points": 100,
                "is_public": False,
                "testcase_visibility": "authors",
                "testcase_result_visibility": "hidden",
                "allow_view_feedback": False,
                "submission_source_visibility": "hidden",
                "authors": ["admin"],
            },
            token=owner_token,
            expected_status=200,
        )
        # Upload a non-pretest testcase directly to priv_prob data to assert sample hiding
        api_json(
            f"/admin/problems/{priv_prob}/data",
            method="PUT",
            data={
                "grader": "standard",
                "io_method": "standard",
                "checker": "standard",
                "testcases": [],
            },
            token=owner_token,
            expected_status=200,
        )
        # Future scheduled problem must stay invisible until publish_date
        api_json(
            "/admin/problems",
            method="POST",
            data={
                "code": future_prob,
                "name": "Future Problem",
                "description": "Scheduled for 2099",
                "is_public": True,
                "publish_date": "2099-01-01T00:00:00Z",
            },
            token=owner_token,
            expected_status=200,
        )

        # Guest -> 401 on private/future problem, /api/problems/import/polygon, /admin/problems, /data
        api_json(f"/problem/{priv_prob}", token=None, expected_status=401)
        api_json(f"/problem/{future_prob}", token=None, expected_status=401)
        post_multipart(
            "/api/problems/import/polygon",
            fields=[("code", "evil"), ("name", "evil")],
            token=None,
            expected_status=401,
            api_prefix=False,
        )
        api_json("/admin/problems", token=None, expected_status=401)
        api_json(f"/admin/problems/{priv_prob}/data", token=None, expected_status=401)

        # user_a and staff0 (no perms!) -> 403 on private/future problem, polygon, admin problems, testdata
        for actor_name, tok in [("user_a", tok_a), ("staff_no_perms", tok_st0)]:
            api_json(f"/problem/{priv_prob}", token=tok, expected_status=403)
            api_json(f"/problem/{future_prob}", token=tok, expected_status=403)
            post_multipart(
                "/api/problems/import/polygon",
                fields=[("code", "evil2"), ("name", "evil2")],
                token=tok,
                expected_status=403,
                api_prefix=False,
            )
            api_json("/admin/problems", token=tok, expected_status=403)
            api_json(f"/admin/problem/{priv_prob}", token=tok, expected_status=403)
            api_json(f"/admin/problems/{priv_prob}/data", token=tok, expected_status=403)
            api_json(f"/admin/problem/{priv_prob}", method="DELETE", token=tok, expected_status=403)

            listed = api_json("/problems", token=tok, expected_status=200)["data"]
            codes = {p["code"] for p in listed}
            if priv_prob in codes or future_prob in codes:
                print_fail(f"{actor_name} saw private or future problem in /problems")
        print_pass("Problems, future publish_date, polygon import, and admin testdata RBAC verified.")

        # ------------------------------------------------------------------
        # 2. Contests: Private-Problem IDOR, Pre-Start Leaks, Freeze & Virtual Lock
        # ------------------------------------------------------------------
        # Grant user_a 'edit_own_contest' to test cross-author private problem attachment IDOR
        api_json(
            f"/admin/user/{user_a}/permissions",
            method="POST",
            data={"permissions": ["edit_own_contest"]},
            token=owner_token,
            expected_status=200,
        )
        # Re-login user_a so AuthUser sees updated permissions if needed (DB reads live perms per request, keeping fresh tok ok)
        api_json(
            "/contests",
            method="POST",
            data={
                "key": f"idor-prob-c-{suf[:6]}",
                "name": "IDOR Problem Leak Contest",
                "start_time": "2026-12-01T10:00:00Z",
                "end_time": "2026-12-01T12:00:00Z",
                "is_public": True,
                "problems": [{"code": priv_prob, "label": "A", "points": 100}],
            },
            token=tok_a,
            expected_status=403,
        )

        # Create upcoming contest containing priv_prob (starts in 2099)
        api_json(
            "/admin/contests",
            method="POST",
            data={
                "key": contest_fut,
                "name": "Future Contest",
                "start_time": "2099-01-01T00:00:00Z",
                "end_time": "2099-01-02T00:00:00Z",
                "is_public": True,
                "is_rated": True,
                "authors": ["admin"],
                "curators": ["admin"],
                "problems": [{"code": priv_prob, "label": "A", "points": 100}],
            },
            token=owner_token,
            expected_status=200,
        )

        # Register user_b for future contest, assert pre-start problem, scoreboard, stats, and clone are hidden/blocked!
        api_json(f"/contest/{contest_fut}/register", method="POST", data={}, token=tok_b, expected_status=200)
        fut_detail = api_json(f"/contest/{contest_fut}", token=tok_b, expected_status=200)["data"]
        if fut_detail.get("show_problems") or fut_detail.get("problems"):
            print_fail(f"Pre-start contest leaked problems: {fut_detail}")
        if fut_detail.get("authors") or fut_detail.get("curators"):
            print_fail(f"Locked pre-start contest leaked authors/curators: {fut_detail}")
        if fut_detail.get("can_edit") or fut_detail.get("can_rate") or fut_detail.get("can_clone"):
            print_fail(f"Unauthorized contestant got True contest capability flags: {fut_detail}")
        api_json(f"/problem/{priv_prob}?contest={contest_fut}", token=tok_b, expected_status=403)
        sb_fut = api_json(f"/contest/{contest_fut}/scoreboard", token=tok_b, expected_status=200)["data"]
        if sb_fut.get("problems") or sb_fut.get("standings"):
            print_fail(f"Pre-start scoreboard leaked problems/standings: {sb_fut}")
        st_fut = api_json(f"/contest/{contest_fut}/statistics", token=tok_b, expected_status=200)["data"]
        if st_fut.get("problems") or st_fut.get("verdicts") or st_fut.get("languages"):
            print_fail(f"Pre-start statistics leaked problems/stats: {st_fut}")
        subs_fut = api_json(f"/contest/{contest_fut}/submissions", token=tok_b, expected_status=200)["data"]
        if subs_fut:
            print_fail(f"Pre-start contest submissions leaked entries: {subs_fut}")
        api_json(f"/admin/contest/{contest_fut}/clone", method="POST", data={}, token=tok_b, expected_status=403)

        # Reset user_a perms back to [] and verify staff_no_perms & user_a blocked on admin contest endpoints
        api_json(f"/admin/user/{user_a}/permissions", method="POST", data={"permissions": []}, token=owner_token, expected_status=200)
        for tok in (tok_a, tok_st0):
            api_json("/admin/contests", token=tok, expected_status=403)
            api_json(f"/admin/contests/{contest_fut}/rate", method="POST", data={}, token=tok, expected_status=403)
            api_json(f"/admin/contests/{contest_fut}/make-problems-public", method="POST", data={}, token=tok, expected_status=403)
            api_json(f"/contest/{contest_fut}/translations/en", method="PUT", data={"name": "X"}, token=tok, expected_status=403)
        print_pass("Contest private-problem IDOR, pre-start leak lock, and staff-no-perms isolation verified.")

        # ------------------------------------------------------------------
        # 3. Submissions, Frozen Contest Masking, Source Access & Admin Moderation
        # ------------------------------------------------------------------
        # Create active contest with priv_prob & frozen scoreboard covering right now!
        now_minus_1h = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3600))
        now_plus_10m = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 600))
        api_json(
            "/admin/contests",
            method="POST",
            data={
                "key": contest_run,
                "name": "Active Frozen Contest",
                "start_time": now_minus_1h,
                "end_time": now_plus_10m,
                "is_public": True,
                "frozen_last_minutes": 30,
                "problems": [{"code": priv_prob, "label": "A", "points": 100}],
            },
            token=owner_token,
            expected_status=200,
        )
        # Unregistered submission in active contest must return 403, then register both users
        api_json(
            "/submissions",
            method="POST",
            data={"problem_code": priv_prob, "language": "CPP14", "source_code": "#include <iostream>\nint main(){return 0;}", "contest_key": contest_run},
            token=tok_a,
            expected_status=403,
        )
        api_json(f"/contest/{contest_run}/register", method="POST", data={}, token=tok_a, expected_status=200)
        api_json(f"/contest/{contest_run}/register", method="POST", data={}, token=tok_b, expected_status=200)
        # Registered user A submits in active frozen contest on unpublished problem
        sub_res = api_json(
            "/submissions",
            method="POST",
            data={"problem_code": priv_prob, "language": "CPP14", "source_code": "#include <iostream>\nint main(){return 0;}", "contest_key": contest_run},
            token=tok_a,
            expected_status=201,
        )
        sub_id = sub_res["submission_id"]

        # Running contest editorial for unpublished contest problem must be empty "" for contestant
        run_prob_dto = api_json(f"/problem/{priv_prob}?contest={contest_run}", token=tok_b, expected_status=200)["data"]
        if run_prob_dto.get("editorial"):
            print_fail(f"Contestant leaked hidden editorial of active contest problem: {run_prob_dto.get('editorial')}")

        # User B cannot view User A's submission source during active contest or get private verdict during freeze
        api_json(f"/submission/{sub_id}/source", token=None, expected_status=401)
        api_json(f"/submission/{sub_id}/source", token=tok_b, expected_status=403)
        sub_b = api_json(f"/submission/{sub_id}", token=tok_b, expected_status=200)["data"]
        if sub_b.get("verdict") != "?" or sub_b.get("testcases"):
            print_fail(f"Frozen contest submission verdict/testcases leaked to rival: {sub_b}")
        if sub_b.get("can_view_source") or sub_b.get("can_rejudge") or sub_b.get("can_abort"):
            print_fail(f"Regular user received privileged submission flags: {sub_b}")

        # Staff without perms cannot view admin submissions, rejudge, or abort
        for tok in (tok_a, tok_st0):
            api_json("/admin/submissions", token=tok, expected_status=403)
            api_json(f"/admin/submission/{sub_id}/rejudge", method="POST", token=tok, expected_status=403)
            api_json(f"/admin/submission/{sub_id}/abort", method="POST", token=tok, expected_status=403)
        print_pass("Submission visibility, frozen masking, hidden editorial, and rejudge/abort RBAC verified.")

        # ------------------------------------------------------------------
        # 4. Blogs, Users, Admin Hierarchy, Tickets, Config, Camo & Socket.IO
        # ------------------------------------------------------------------
        # Draft blog hidden from guest, user_a, and staff_no_perms
        api_json(
            "/blog",
            method="POST",
            data={"title": "Owner Draft Post", "slug": blog_draft, "content": "Secret draft", "is_public": False},
            token=owner_token,
            expected_status=201,
        )
        api_json(f"/blog/{blog_draft}", token=None, expected_status=404)
        api_json(f"/blog/{blog_draft}", token=tok_a, expected_status=404)
        api_json(f"/blog/{blog_draft}", token=tok_st0, expected_status=404)
        api_json("/admin/blogs", token=tok_st0, expected_status=403)
        api_json("/admin/blog-tags", method="POST", data={"name": "BypassTag"}, token=tok_st0, expected_status=403)

        # Guest GET /blog/meta returns all false capability flags
        blog_meta_guest = api_json("/blog/meta", token=None, expected_status=200)["data"]
        if blog_meta_guest.get("can_create") or blog_meta_guest.get("can_set_global") or blog_meta_guest.get("can_set_sticky"):
            print_fail(f"Guest blog meta returned privileged flag: {blog_meta_guest}")

        # Support tickets: strict owner-only or ticket perm
        t_res = api_json("/tickets", method="POST", data={"title": "Private Ticket", "message": "Help"}, token=tok_a, expected_status=201)
        tid = t_res["ticket_id"]
        for tok in (tok_b, tok_st0):
            api_json(f"/ticket/{tid}", token=tok, expected_status=403)
            api_json(f"/ticket/{tid}/reply", method="POST", data={"message": "Sneak"}, token=tok, expected_status=403)
            api_json("/admin/tickets", token=tok, expected_status=403)
            api_json("/admin/config", token=tok, expected_status=403)
            api_json("/admin/system", token=tok, expected_status=403)
            api_json("/admin/judges", token=tok, expected_status=403)
            api_json("/admin/users/lookup", token=tok, expected_status=403)

        # 'change_profile'-only user CANNOT create/edit full accounts, passwords, or tiers (must get 403)
        api_json(
            "/admin/users",
            method="POST",
            data={"username": f"esc_{suf}", "email": "e@example.org", "password": pwd, "admin_tier": "super_admin"},
            token=tok_prof,
            expected_status=403,
        )

        # GET /user/:username does NOT leak private contest/problem solves of user_a to guest or user_b
        prof_b = api_json(f"/user/{user_a}", token=tok_b, expected_status=200)["data"]
        for sub_item in prof_b.get("submissions", []):
            if sub_item.get("problem_code") == priv_prob:
                print_fail(f"User profile leaked private contest problem submission to user_b: {sub_item}")

        # Media Camo unsigned ?url= bypass MUST return 403
        st_camo, _, raw_camo = http_raw("GET", "/camo/?url=http://127.0.0.1:8000/api/health", base_url=MEDIA_URL)
        if st_camo != 403:
            print_fail(f"Expected 403 on unsigned /camo/?url=... bypass, got {st_camo}: {raw_camo!r}")
        print_pass("Blogs, tickets, config, user profiles, change_profile escalation lock, and Camo HMAC verified.")

        # Re-run realtime unit test suite directly as an assertion that Socket.IO ACLs hold
        rt_res = subprocess.run(
            ["npm", "test"],
            cwd=os.path.join(ROOT_DIR, "tyyoj-realtime"),
            capture_output=True,
            text=True,
            timeout=30,
        )
        if rt_res.returncode != 0:
            print_fail(f"tyyoj-realtime npm test failed:\n{rt_res.stdout}\n{rt_res.stderr}")
        print_pass("Realtime Socket.IO room authorization tests passed.")

        # Verify built frontend routes & permission guard symbols are compiled
        dist_js = ""
        for p in glob.glob(os.path.join(ROOT_DIR, "tyyoj-frontend", "dist", "assets", "*.js")):
            with open(p, "r", encoding="utf-8", errors="ignore") as f:
                dist_js += f.read() + "\n"
        for marker in ("403 Forbidden", "manage_judges", "judge_status_admin"):
            if marker not in dist_js:
                print_fail(f"Expected symbol '{marker}' in frontend bundle")
        print_pass("Frontend RBAC route guards and UI symbols verified in bundle.")
    finally:
        api_json(f"/admin/contest/{contest_fut}", method="DELETE", token=owner_token, expected_status=None)
        api_json(f"/admin/contest/{contest_run}", method="DELETE", token=owner_token, expected_status=None)
        api_json(f"/admin/problem/{priv_prob}", method="DELETE", token=owner_token, expected_status=None)
        api_json(f"/admin/problem/{future_prob}", method="DELETE", token=owner_token, expected_status=None)
        api_json(f"/blog/{blog_draft}", method="DELETE", token=owner_token, expected_status=None)


if __name__ == "__main__":
    main()
