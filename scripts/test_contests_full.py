#!/usr/bin/env python3
"""
test_contests_full.py
End-to-end verification suite for the TYYOJ Complete Contest Subsystem:
- Admin & curator contest creation with extended metadata (ICPC format, frozen_last_minutes,
  access_code, max_submissions, announcements, SSRF image URL checks)
- Private contest access restrictions & non-admin RBAC 403 enforcement
- Contest detail API, access_code registration gate, problem listing & announcements
- Contest submission enforcement (max_submissions=2 -> 3rd returns 400 Bad Request)
- Live ICPC scoreboard aggregation, freeze masking, statistics & clarifications Q&A
- Clone, make-problems-public, ZIP data export, Elo rating calculation, soft-delete & recovery
"""

import io
import os
import zipfile
from datetime import datetime, timedelta, timezone

from test_common import (
    API_BASE,
    BASE_URL,
    api_json as http_json,
    http_bytes,
    login,
    print_fail,
    print_pass,
    rand_suffix,
    register_temp_user as _register_user_raw,
)


def register_temp_user(username, password):
    """Register a temporary contestant account (ignoring duplicates) and return its bearer token."""
    _register_user_raw(username, password, email=f"{username}@example.org", check_status=False)
    return login(username, password)


def main():
    print("=== TESTING FULL CONTEST SUBSYSTEM (USER HUB, DETAIL VIEW & ADMIN MANAGER) ===")
    admin_token = login("admin", "admin")
    suffix = rand_suffix()
    u1_name = f"ctu1_{suffix}"
    u2_name = f"ctu2_{suffix}"
    u_pwd = f"Tyyoj#Pass9_{suffix}"
    u1_token = register_temp_user(u1_name, u_pwd)
    u2_token = register_temp_user(u2_name, u_pwd)
    print_pass(f"Authenticated admin and temp contestants {u1_name}, {u2_name}")

    prob_code = f"ctprob_{suffix}"
    contest_key = f"ctround_{suffix}"
    private_key = f"ctpriv_{suffix}"
    cloned_key = f"{contest_key}_clone"

    # 1. Create a hidden temporary problem to test contest attachment + make-problems-public
    http_json(
        "/admin/problems",
        method="POST",
        data={
            "code": prob_code,
            "name": f"Contest Sum Problem {suffix}",
            "description": "Compute $a + b$.",
            "time_limit": 1.0,
            "memory_limit": 65536,
            "points": 100,
            "is_public": False,
        },
        token=admin_token,
        expected_status=201,
    )
    print_pass(f"Created temporary problem '{prob_code}' (initially private)")

    now = datetime.now(timezone.utc)
    # 2. Validate SSRF/XSS image URL rejection on admin contest creation
    for bad_url in ["javascript:alert(1)", "http://127.0.0.1/secret.png"]:
        http_json(
            "/admin/contests",
            method="POST",
            data={
                "key": f"bad_{suffix}",
                "name": "Bad Image Contest",
                "start_time": (now - timedelta(minutes=10)).isoformat(),
                "end_time": (now + timedelta(minutes=30)).isoformat(),
                "og_image": bad_url,
            },
            token=admin_token,
            expected_status=400,
        )
    print_pass("Rejected XSS/SSRF image URLs on contest creation (400)")

    # 3. Create full contest with ICPC format, frozen_last_minutes=60, access_code, max_submissions=2, announcement
    access_code = f"JOIN_{suffix}"
    http_json(
        "/admin/contests",
        method="POST",
        data={
            "key": contest_key,
            "name": f"TYYOJ Full Test Round {suffix}",
            "summary": "Automated verification contest",
            "tags": ["icpc", "test"],
            "description": "# Welcome\nSolve problem A in $O(1)$.",
            "start_time": (now - timedelta(minutes=10)).isoformat(),
            "end_time": (now + timedelta(minutes=45)).isoformat(),
            "format_name": "icpc",
            "frozen_last_minutes": 60,
            "points_precision": 2,
            "is_rated": True,
            "is_public": True,
            "use_clarifications": True,
            "access_code": access_code,
            "authors": ["admin"],
            "curators": ["admin"],
            "problems": [
                {
                    "code": prob_code,
                    "order_index": 1,
                    "label": "A",
                    "points": 100,
                    "partial": False,
                    "max_submissions": 2,
                }
            ],
            "announcements": [
                {
                    "title": "Welcome Notice",
                    "content": "Good luck and have fun!",
                }
            ],
        },
        token=admin_token,
        expected_status=200,
    )
    print_pass(f"Created ICPC contest '{contest_key}' with frozen_last_minutes=60, access_code, problem max_submissions=2")

    # 4. Create strict private contest and verify non-admin RBAC & private gating
    http_json(
        "/admin/contests",
        method="POST",
        data={
            "key": private_key,
            "name": "Private Whitelist Contest",
            "start_time": (now - timedelta(minutes=5)).isoformat(),
            "end_time": (now + timedelta(minutes=55)).isoformat(),
            "is_public": False,
            "is_private": True,
            "is_private_users": True,
            "private_users": ["admin"],
        },
        token=admin_token,
        expected_status=200,
    )
    http_json(f"/contest/{private_key}", token=u1_token, expected_status=403)
    http_json(f"/contest/{private_key}/export-statements", token=u1_token, expected_status=403)
    http_json(f"/contest/{private_key}/export-statements", expected_status=403)
    priv_export = http_json(f"/contest/{private_key}/export-statements", token=admin_token, expected_status=200)
    assert priv_export["contest"]["key"] == private_key
    http_json("/admin/contests", method="POST", data={"key": "x", "name": "x"}, token=u1_token, expected_status=403)
    http_json(f"/admin/contests/{contest_key}", method="PUT", data={"name": "hack"}, token=u1_token, expected_status=403)
    http_json(f"/admin/contests/{contest_key}", method="DELETE", token=u1_token, expected_status=403)
    print_pass("Verified private contest & statement export RBAC (403 for guests/regulars, 200 for admins)")

    # 5. Access-code & pre-start gates on GET /contest/:key & /export-statements
    pre_detail = http_json(f"/contest/{contest_key}", token=u1_token, expected_status=200)["data"]
    assert pre_detail["requires_access_code_unlock"] is True
    assert pre_detail["problems"] == []
    assert "access_code" not in pre_detail  # raw secret never leaked
    http_json(f"/contest/{contest_key}/export-statements", token=u1_token, expected_status=403)

    future_export_key = f"ctfut_{suffix}"
    http_json(
        "/admin/contests",
        method="POST",
        data={
            "key": future_export_key,
            "name": "Upcoming Export Lock Contest",
            "start_time": (now + timedelta(hours=2)).isoformat(),
            "end_time": (now + timedelta(hours=5)).isoformat(),
            "is_public": True,
            "problems": [{"code": prob_code, "order_index": 1, "label": "A", "points": 100}],
        },
        token=admin_token,
        expected_status=200,
    )
    http_json(f"/contest/{future_export_key}/export-statements", token=u1_token, expected_status=403)
    http_json(f"/contest/{future_export_key}/export-statements", expected_status=403)
    fut_admin_pkt = http_json(f"/contest/{future_export_key}/export-statements", token=admin_token, expected_status=200)
    assert fut_admin_pkt["contest"]["key"] == future_export_key
    assert len(fut_admin_pkt["problems"]) == 1 and "editorial" not in fut_admin_pkt["problems"][0]
    http_json(f"/admin/contests/{future_export_key}?hard=true", method="DELETE", token=admin_token, expected_status=200)
    print_pass("Verified export-statements returns 403 before start_time for regulars/guests and 200 for organizers")

    http_json(
        f"/contest/{contest_key}/register",
        method="POST",
        data={"access_code": "WRONG_CODE"},
        token=u1_token,
        expected_status=403,
    )
    http_json(
        f"/contest/{contest_key}/register",
        method="POST",
        data={"access_code": access_code},
        token=u1_token,
        expected_status=200,
    )
    http_json(
        f"/contest/{contest_key}/register",
        method="POST",
        data={"access_code": access_code},
        token=u2_token,
        expected_status=200,
    )

    detail = http_json(f"/contest/{contest_key}", token=u1_token, expected_status=200)["data"]
    assert len(detail["problems"]) == 1 and detail["problems"][0]["code"] == prob_code
    assert len(detail["announcements"]) >= 1
    export_pkt = http_json(f"/contest/{contest_key}/export-statements?lang=vi", token=u1_token, expected_status=200)
    assert export_pkt["contest"]["key"] == contest_key
    assert export_pkt["contest"]["duration_minutes"] > 0
    assert len(export_pkt["problems"]) == 1
    exp_p = export_pkt["problems"][0]
    assert exp_p["label"] == "A" and exp_p["code"] == prob_code
    assert exp_p["input_file"] == "stdin" and exp_p["output_file"] == "stdout"
    assert "statement" in exp_p and "editorial" not in exp_p
    print_pass("Verified access_code gate unlocks contest problems, announcements & clean export-statements packet")

    # 6. Verify max_submissions=2 enforcement on POST /api/v2/submissions
    ac_cpp = "#include <iostream>\nusing namespace std;\nint main(){long long a,b;if(cin>>a>>b)cout<<a+b<<endl;return 0;}\n"
    wa_cpp = "#include <iostream>\nusing namespace std;\nint main(){cout<<999999<<endl;return 0;}\n"

    http_json(
        "/submissions",
        method="POST",
        data={"problem_code": prob_code, "language": "CPP14", "source_code": wa_cpp, "contest_key": contest_key},
        token=u1_token,
        expected_status=201,
    )
    http_json(
        "/submissions",
        method="POST",
        data={"problem_code": prob_code, "language": "CPP14", "source_code": ac_cpp, "contest_key": contest_key},
        token=u1_token,
        expected_status=201,
    )
    limit_resp = http_json(
        "/submissions",
        method="POST",
        data={"problem_code": prob_code, "language": "CPP14", "source_code": ac_cpp, "contest_key": contest_key},
        token=u1_token,
        expected_status=400,
    )
    assert "Maximum submission limit" in limit_resp.get("error", ""), f"Unexpected error: {limit_resp}"

    # Second contestant also submits once (masked as '?' to u1 due to frozen_last_minutes=60!)
    http_json(
        "/submissions",
        method="POST",
        data={"problem_code": prob_code, "language": "CPP14", "source_code": ac_cpp, "contest_key": contest_key},
        token=u2_token,
        expected_status=201,
    )
    print_pass("Enforced contest max_submissions=2 limit (3rd rejected with 400 Bad Request)")

    # 7. Scoreboard freeze masking vs curator/admin unmasked view + statistics
    sb_u1 = http_json(f"/contest/{contest_key}/scoreboard", token=u1_token, expected_status=200)["data"]
    assert sb_u1["is_currently_frozen"] is True
    u2_row_for_u1 = next((r for r in sb_u1["standings"] if r["username"] == u2_name), None)
    assert u2_row_for_u1 is not None
    assert u2_row_for_u1["problem_scores"][prob_code]["frozen"] is True
    assert u2_row_for_u1["problem_scores"][prob_code]["verdict"] == "?"

    sb_admin = http_json(f"/contest/{contest_key}/scoreboard", token=admin_token, expected_status=200)["data"]
    assert sb_admin["is_currently_frozen"] is False
    assert len(sb_admin["standings"]) >= 2

    stats = http_json(f"/contest/{contest_key}/statistics", token=admin_token, expected_status=200)["data"]
    assert len(stats["problems"]) == 1
    assert stats["problems"][0]["total_submissions"] == 3
    print_pass("Verified live ICPC scoreboard, end-of-round freeze masking, and contest statistics")

    # 8. Clarifications Q&A + Announcements
    clar = http_json(
        f"/contest/{contest_key}/clarifications",
        method="POST",
        data={"problem_code": prob_code, "question": "Do numbers fit in 64-bit int?"},
        token=u1_token,
        expected_status=201,
    )
    http_json(
        f"/contest/{contest_key}/clarifications/{clar['id']}/answer",
        method="POST",
        data={"answer": "Yes, 64-bit signed integer suffices.", "is_public": True},
        token=admin_token,
        expected_status=200,
    )
    clars = http_json(f"/contest/{contest_key}/clarifications", token=u2_token, expected_status=200)["data"]
    assert any(c.get("answer") == "Yes, 64-bit signed integer suffices." for c in clars)
    print_pass("Verified clarifications Q&A workflow")

    # 9. Admin Clone, Make Problems Public, Download Data ZIP & Rating
    clone_res = http_json(
        f"/admin/contests/{contest_key}/clone",
        method="POST",
        data={"new_key": cloned_key},
        token=admin_token,
        expected_status=201,
    )
    assert clone_res["key"] == cloned_key

    pub_res = http_json(
        f"/admin/contests/{contest_key}/make-problems-public",
        method="POST",
        token=admin_token,
        expected_status=200,
    )
    assert pub_res["updated_problems"] == 1
    prob_after = http_json(f"/problem/{prob_code}", token=u2_token, expected_status=200)["data"]
    assert prob_after["is_public"] is True

    ctype, zip_bytes = http_bytes(f"/admin/contests/{contest_key}/download-data", token=admin_token, expected_status=200)
    assert "application/zip" in ctype
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        names = zf.namelist()
        assert "contest.json" in names
        assert f"problems/{prob_code}/statement.md" in names

    rate_res = http_json(f"/admin/contests/{contest_key}/rate", method="POST", token=admin_token, expected_status=200)
    assert rate_res["participants_rated"] == 2
    sb_rated = http_json(f"/contest/{contest_key}/scoreboard", token=admin_token, expected_status=200)["data"]
    assert all(r.get("rating_delta") is not None for r in sb_rated["standings"])
    for uname in (u1_name, u2_name):
        prof = http_json(f"/user/{uname}", token=admin_token, expected_status=200)["data"]
        assert prof.get("rating", 0) >= 1450, (
            f"Expected unrated newcomer '{uname}' seeded at 1500 after first rated contest, got rating={prof.get('rating')}"
        )
    print_pass("Verified contest clone, make-problems-public, ZIP archive download, and newcomer 1500-seeded Elo rating updates")

    # 10. Soft-delete, Recover, and Hard Cleanup
    http_json(f"/admin/contests/{contest_key}", method="DELETE", token=admin_token, expected_status=200)
    http_json(f"/contest/{contest_key}", token=admin_token, expected_status=404)
    rec = http_json(
        "/admin/contests/recover",
        method="POST",
        data={"keys": [contest_key]},
        token=admin_token,
        expected_status=200,
    )
    assert contest_key in rec.get("recovered_keys", [])
    http_json(f"/contest/{contest_key}", token=admin_token, expected_status=200)
    print_pass("Verified soft-delete & contest recovery")

    # Cleanup all temporary test artifacts
    for ck in [contest_key, private_key, cloned_key]:
        http_json(f"/admin/contests/{ck}?hard=true", method="DELETE", token=admin_token, expected_status=200)
    http_json(f"/admin/problem/{prob_code}", method="DELETE", token=admin_token, expected_status=200)

    # Verify compiled frontend assets include our Contest subsystem components
    root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
    js_files = [
        os.path.join(root_dir, "tyyoj-frontend/dist/assets", f)
        for f in os.listdir(os.path.join(root_dir, "tyyoj-frontend/dist/assets"))
        if f.endswith(".js")
    ]
    bundle_blob = "".join(open(p, "r", encoding="utf-8", errors="ignore").read() for p in js_files)
    for token_str in [
        "Contest Announcements",
        "Recover deleted contests",
        "Make All Problems Public",
        "Export Contest PDF",
        "Export PDF",
        "olymp-sample-table",
        "exam-cover-block",
        "exam-overview-table",
        "total-pages-slot",
    ]:
        if token_str not in bundle_blob:
            print_fail(f"Frontend build missing expected contest UI string: '{token_str}'")
    for util_name in ["olympiadPrintTemplate.ts", "olympiadPdfExporter.ts"]:
        util_path = os.path.join(root_dir, "tyyoj-frontend/src/utils", util_name)
        with open(util_path, "r", encoding="utf-8") as uf:
            for lineno, line in enumerate(uf, 1):
                stripped = line.lstrip()
                if stripped.startswith(("*", "//", "/*")):
                    continue
                lower = line.lower()
                if "<script" in lower:
                    print_fail(f"Inline script tag forbidden in {util_name}:{lineno} (CSP script-src 'self')")
    print_pass("Frontend production bundle includes Contest Hub, Detail View, Admin Contest Manager & Olympiad PDF Exporter")
    print("\nALL FULL CONTEST SUBSYSTEM CHECKS PASSED!")


if __name__ == "__main__":
    main()
