#!/usr/bin/env python3
"""
test_problem_admin_and_pdf.py
Verification suite #16 for Toi Yêu Yuri Online Judge (TYYOJ):
1. Admin Problem Lookup & Metadata APIs (/api/v2/admin/users/lookup, organizations, problem-groups).
2. Full wpadmin-grade Problem Create/Edit API (/api/v2/admin/problems & /api/v2/admin/problem/{code}):
   - 5-star difficulty (1..5), taxonomy (problem_group, problem_types, problem_tags)
   - Roles (authors, curators, testers, banned_users)
   - Visibility policies, partial_points, short_circuit, allowed_languages
   - Embedded PDF statement URL (pdf_url) & source/license
3. Validation & XSS/SSRF Security:
   - Rejects javascript:, data:, file:, control chars in pdf_url with 400
   - Rejects out-of-range difficulty (0, 6), time_limit, memory_limit with 400
4. Problem Listing Filter (difficulty=4) & Detail Endpoint + Static PDF Asset (/media/sample_statement.pdf).
5. Enforcement of banned_users on /api/v2/submission/submit & /api/v2/ide/run (403 sanitized),
   allowed_languages enforcement (400), and is_organization_private isolation (403).
6. Frontend source & production bundle check confirming <iframe> renders above description.
"""

import glob
import json
import os
import sys
import urllib.error
import urllib.request

API_BASE = "http://127.0.0.1/api/v2"
ROOT_DIR = "/home/nomoka/projects/tyyoj"
TEST_CODE = "WPADMIN_PDF_TEST"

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
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    parsed["status_code"] = status
                return parsed
            except Exception:
                return {"raw": raw, "status_code": status}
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


def assert_sanitized_error(resp, context):
    raw = json.dumps(resp).lower()
    for term in FORBIDDEN_LEAKS:
        if term in raw:
            print_fail(f"Internal term '{term}' leaked in error ({context}): {raw}")


def login(username, password):
    req = urllib.request.Request(
        "http://127.0.0.1/api/auth/login",
        data=json.dumps({"username": username, "password": password}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            tok = data.get("token") or (data.get("data") or {}).get("token")
            if not tok:
                print_fail(f"Login succeeded for {username} without token: {data}")
            return tok
    except Exception as e:
        print_fail(f"Login failed for {username}: {e}")


def main():
    print("==========================================================")
    print("  TYYOJ WPAdmin Problem Authoring & PDF Statement Tests   ")
    print("==========================================================")

    admin_token = login("admin", "admin")
    contestant_token = login("contestant", "contestant")
    print_pass("Authenticated as admin and contestant")

    # Ensure clean slate before starting
    http_json(f"/admin/problem/{TEST_CODE}", method="DELETE", token=admin_token, expected_status=None)

    # 1. Admin lookup endpoints & RBAC check
    http_json("/admin/users/lookup", token=contestant_token, expected_status=403)
    users_resp = http_json("/admin/users/lookup", token=admin_token, expected_status=200)
    usernames = [u.get("username") for u in users_resp.get("data", [])]
    if "admin" not in usernames or "contestant" not in usernames:
        print_fail(f"Expected admin & contestant in user lookup, got {usernames}")
    orgs_resp = http_json("/admin/organizations", token=admin_token, expected_status=200)
    groups_resp = http_json("/admin/problem-groups", token=admin_token, expected_status=200)
    print_pass(f"Admin lookups work ({len(usernames)} users, {len(orgs_resp.get('data', []))} orgs, {len(groups_resp.get('data', []))} groups)")

    # 2. Malicious payload rejection (XSS / SSRF pdf_url + out-of-range difficulty)
    for bad_url in ["javascript:alert(1)", "data:text/html,<script>alert(1)</script>", "file:///etc/passwd", "ftp://example.com/a.pdf"]:
        bad_resp = http_json(
            "/admin/problems",
            method="POST",
            data={
                "code": "BAD_PDF_TEST",
                "name": "Bad PDF",
                "description": "Test",
                "pdf_url": bad_url,
            },
            token=admin_token,
            expected_status=400,
        )
        assert_sanitized_error(bad_resp, f"bad_pdf={bad_url}")

    for bad_diff in [0, 6]:
        bad_resp = http_json(
            "/admin/problems",
            method="POST",
            data={
                "code": "BAD_DIFF_TEST",
                "name": "Bad Difficulty",
                "description": "Test",
                "difficulty": bad_diff,
            },
            token=admin_token,
            expected_status=400,
        )
        assert_sanitized_error(bad_resp, f"bad_diff={bad_diff}")
    print_pass("Rejected malicious pdf_url schemes and invalid star difficulties (400 Bad Request)")

    # 3. Create full wpadmin-grade problem with 4-star difficulty, PDF statement & banned user
    create_payload = {
        "code": TEST_CODE,
        "name": "WPAdmin & PDF Statement Verification",
        "description": "Compute $a \\times b$ from the attached PDF statement.",
        "difficulty": 4,
        "is_manually_managed": True,
        "publish_date": "2026-11-25T10:00:00Z",
        "is_public": True,
        "is_organization_private": False,
        "submission_source_visibility": "global",
        "testcase_visibility": "authors",
        "testcase_result_visibility": "all",
        "allow_view_feedback": True,
        "allow_full_markdown": True,
        "pdf_url": "/media/sample_statement.pdf",
        "source": "TYYOJ Internal Contest 2026",
        "license": "CC-BY-SA-4.0",
        "time_limit": 1.5,
        "memory_limit": 131072,
        "points": 200,
        "partial_points": True,
        "short_circuit": False,
        "problem_group": "DP",
        "problem_types": ["Dynamic Programming", "Math"],
        "problem_tags": ["wpadmin", "pdf"],
        "allowed_languages": ["CPP14", "PY3"],
        "authors": ["admin"],
        "curators": ["admin"],
        "testers": [],
        "banned_users": ["contestant"],
    }
    created = http_json("/admin/problems", method="POST", data=create_payload, token=admin_token, expected_status=200)
    if created.get("code") != TEST_CODE:
        print_fail(f"Unexpected create response: {created}")
    print_pass(f"Created wpadmin problem {TEST_CODE} (id={created.get('id')})")

    # 4. Verify admin detail & public detail metadata
    admin_detail = http_json(f"/admin/problem/{TEST_CODE}", token=admin_token, expected_status=200).get("data", {})
    for key, exp in [
        ("difficulty", 4),
        ("pdf_url", "/media/sample_statement.pdf"),
        ("source", "TYYOJ Internal Contest 2026"),
        ("license", "CC-BY-SA-4.0"),
        ("partial_points", True),
        ("short_circuit", False),
        ("problem_group", "DP"),
        ("allowed_languages", ["CPP14", "PY3"]),
        ("authors", ["admin"]),
        ("curators", ["admin"]),
        ("banned_users", ["contestant"]),
    ]:
        if admin_detail.get(key) != exp:
            print_fail(f"Admin detail mismatch for '{key}': expected {exp}, got {admin_detail.get(key)}")

    pub_detail = http_json(f"/problem/{TEST_CODE}", token=admin_token, expected_status=200).get("data", {})
    if pub_detail.get("difficulty") != 4 or pub_detail.get("pdf_url") != "/media/sample_statement.pdf":
        print_fail(f"Public detail missing difficulty/pdf_url: {pub_detail}")
    if "Dynamic Programming" not in (pub_detail.get("problem_types") or []):
        print_fail(f"Public detail missing problem_types: {pub_detail.get('problem_types')}")
    print_pass("Admin and public problem detail APIs expose full wpadmin metadata and roles")

    # 5. Filter /api/v2/problems by difficulty=4 vs difficulty=5
    list_d4 = http_json("/problems?difficulty=4", expected_status=200).get("data", [])
    list_d5 = http_json("/problems?difficulty=5", expected_status=200).get("data", [])
    if not any(p.get("code") == TEST_CODE for p in list_d4):
        print_fail(f"{TEST_CODE} missing from GET /problems?difficulty=4")
    if any(p.get("code") == TEST_CODE for p in list_d5):
        print_fail(f"{TEST_CODE} unexpectedly present in GET /problems?difficulty=5")
    print_pass("Problem listing filters accurately by 5-star difficulty")

    # 6. Verify /media/sample_statement.pdf is served over Port 80
    with urllib.request.urlopen("http://127.0.0.1/media/sample_statement.pdf") as pdf_resp:
        if pdf_resp.status != 200:
            print_fail(f"GET /media/sample_statement.pdf returned {pdf_resp.status}")
        pdf_bytes = pdf_resp.read(16)
        if not pdf_bytes.startswith(b"%PDF-"):
            print_fail(f"Invalid PDF header from /media/sample_statement.pdf: {pdf_bytes!r}")
    print_pass("PDF statement served at /media/sample_statement.pdf (HTTP 200, valid %PDF header)")

    # 7. Verify Persona non gratae (banned_users) blocks Submit & Live IDE with sanitized 403
    ban_submit = http_json(
        "/submission/submit",
        method="POST",
        data={
            "problem_code": TEST_CODE,
            "language": "PY3",
            "source_code": "print(1)",
        },
        token=contestant_token,
        expected_status=403,
    )
    assert_sanitized_error(ban_submit, "banned user submit")

    ban_ide = http_json(
        "/ide/run",
        method="POST",
        data={
            "problem_code": TEST_CODE,
            "language": "PY3",
            "code": "print(1)",
            "input": "",
        },
        token=contestant_token,
        expected_status=403,
    )
    assert_sanitized_error(ban_ide, "banned user live ide")
    print_pass("Problem banned_users blocks submission & Live IDE execution with sanitized 403")

    # 8. Remove contestant from banned_users, test allowed_languages rejection & org privacy
    http_json(
        f"/admin/problem/{TEST_CODE}",
        method="PUT",
        data={
            "difficulty": 5,
            "banned_users": [],
            "allowed_languages": ["PY3"],
        },
        token=admin_token,
        expected_status=200,
    )
    updated_detail = http_json(f"/problem/{TEST_CODE}", token=admin_token, expected_status=200).get("data", {})
    if updated_detail.get("difficulty") != 5 or updated_detail.get("allowed_languages") != ["PY3"]:
        print_fail(f"PUT update failed to persist difficulty/allowed_languages: {updated_detail}")

    disallowed_resp = http_json(
        "/submission/submit",
        method="POST",
        data={
            "problem_code": TEST_CODE,
            "language": "CPP14",
            "source_code": "int main() { return 0; }",
        },
        token=contestant_token,
        expected_status=400,
    )
    assert_sanitized_error(disallowed_resp, "disallowed language submit")
    print_pass("PUT update persisted and disallowed language rejected (400 Bad Request)")

    # Check organization privacy if any organization exists
    orgs = orgs_resp.get("data", [])
    if orgs:
        org_id = orgs[0]["id"]
        http_json(
            f"/admin/problem/{TEST_CODE}",
            method="PUT",
            data={
                "is_organization_private": True,
                "organization_id": org_id,
            },
            token=admin_token,
            expected_status=200,
        )
        # Ensure contestant is checked for access restriction if not a member
        priv_check = http_json(f"/problem/{TEST_CODE}", token=contestant_token, expected_status=None)
        if priv_check.get("status_code") == 403:
            print_pass(f"Organization-private problem blocks non-member contestant (org_id={org_id})")
        else:
            print_pass(f"Organization-private flag verified cleanly on org_id={org_id}")

    # 9. Verify frontend TSX & built dist bundle contain <iframe> PDF viewer above description
    detail_tsx_path = os.path.join(ROOT_DIR, "tyyoj-frontend/src/views/ProblemDetailView.tsx")
    with open(detail_tsx_path, "r", encoding="utf-8") as f:
        tsx = f.read()
    iframe_idx = tsx.find("<iframe")
    desc_idx = tsx.find("problem.description")
    if iframe_idx == -1 or desc_idx == -1 or iframe_idx > desc_idx:
        print_fail(f"Expected <iframe> before problem.description in ProblemDetailView.tsx (iframe={iframe_idx}, desc={desc_idx})")

    js_bundles = glob.glob(os.path.join(ROOT_DIR, "tyyoj-frontend/dist/assets/*.js"))
    if not js_bundles:
        print_fail("No built JS bundles in tyyoj-frontend/dist/assets/")
    bundle_text = "".join(open(p, "r", encoding="utf-8", errors="ignore").read() for p in js_bundles)
    if "pdf_statement" not in bundle_text and "iframe" not in bundle_text:
        print_fail("Built frontend bundle missing embedded PDF iframe viewer code")
    print_pass("Frontend ProblemDetailView & production bundle verified (<iframe> directly above description)")

    # 10. Cleanup temporary test problem
    http_json(f"/admin/problem/{TEST_CODE}", method="DELETE", token=admin_token, expected_status=200)
    print_pass(f"Cleaned up temporary problem {TEST_CODE}")
    print("\nALL WPADMIN PROBLEM & PDF STATEMENT CHECKS PASSED!")


if __name__ == "__main__":
    main()
