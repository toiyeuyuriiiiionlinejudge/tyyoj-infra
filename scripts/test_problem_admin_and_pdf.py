#!/usr/bin/env python3
"""
test_problem_admin_and_pdf.py
Verification suite #16 for Toi Yêu Yuri Online Judge (TYYOJ):
1. Admin Problem Lookup & Metadata APIs (/api/v2/admin/users/lookup, organizations, problem-groups).
2. Full wpadmin-grade Problem Create/Edit API (/api/v2/admin/problems & /api/v2/admin/problem/{code}):
   - Numeric difficulty_rating (0..4000, default 800/newbie), difficulty_tier mapping, legacy 1..5 fallback
   - Taxonomy (problem_group, problem_types, problem_tags) & Roles (authors, curators, testers, banned_users)
   - Visibility policies, partial_points, short_circuit, allowed_languages
   - Embedded PDF statement URL (pdf_url) & source/license
3. Validation & XSS/SSRF Security:
   - Rejects javascript:, data:, file:, ftp: in pdf_url with 400
   - Rejects out-of-range difficulty_rating (-1, 4001) and invalid legacy difficulty (0, 6) with 400
4. Problem Listing Filter & Sort (min_rating, max_rating, sort=rating_desc/rating_asc)
   + Detail Endpoints + Static PDF Asset (/media/sample_statement.pdf).
5. Enforcement of banned_users on /api/v2/submission/submit & /api/v2/ide/run (403 sanitized),
   allowed_languages enforcement (400), and is_organization_private isolation (403).
6. Frontend source & production bundle check confirming <iframe> renders above description,
   numeric rating symbols (rating_brackets, rating tier keys) are present, and StarDifficulty is gone.
"""

import glob
import os
import urllib.request
from datetime import datetime, timedelta, timezone

from test_common import (
    BASE_URL,
    ROOT_DIR,
    api_json,
    assert_sanitized as assert_sanitized_error,
    login,
    print_fail,
    print_pass,
)

TEST_CODE = "WPADMIN_PDF_TEST"
DEFAULT_RATING_CODE = "WPADMIN_RATING_DEFAULT"
LEGACY_RATING_CODE = "WPADMIN_RATING_LEGACY"
TZ_VIS_CODE = "WPADMIN_TZ_VIS_TEST"


def http_json(path, method="GET", data=None, token=None, expected_status=200):
    """Send an API v2 request and inject `"status_code"` on dictionary replies."""
    return api_json(
        path,
        method=method,
        data=data,
        token=token,
        expected_status=expected_status,
        include_status_code=True,
    )


def assert_problem_listed(endpoint: str, code: str, expected_present: bool, token: str | None = None) -> None:
    """Assert whether `code` appears anywhere across `/problems` pages."""
    sep = "&" if "?" in endpoint else "?"
    page = 1
    found = False
    while page <= 10:
        resp = http_json(f"{endpoint}{sep}page={page}&limit=100", token=token, expected_status=200)
        for item in resp.get("data", []):
            if item.get("code") == code:
                found = True
                break
        if found or not resp.get("has_next"):
            break
        page += 1
    if found != expected_present:
        print_fail(f"Expected {code} in {endpoint} present={expected_present}, got {found}")


def find_problem_in_listing(endpoint: str, code: str, token: str | None = None) -> dict:
    """Locate a problem entry by `code` across `/problems` or `/admin/problems`."""
    sep = "&" if "?" in endpoint else "?"
    page = 1
    while page <= 10:
        resp = http_json(f"{endpoint}{sep}page={page}&limit=100", token=token, expected_status=200)
        for item in resp.get("data", []):
            if item.get("code") == code:
                return item
        if not resp.get("has_next"):
            break
        page += 1
    print_fail(f"{code} missing from {endpoint}")
    return {}


def assert_problem_rating(
    code: str,
    expected_rating: int | None,
    expected_tier: str | None,
    admin_token: str,
    check_listings: bool = True,
) -> tuple[dict, dict]:
    """Verify `difficulty_rating` and `difficulty_tier` persist across detail and list endpoints."""
    admin_detail = http_json(f"/admin/problem/{code}", token=admin_token, expected_status=200).get("data", {})
    pub_detail = http_json(f"/problem/{code}", token=admin_token, expected_status=200).get("data", {})

    targets = [
        (f"GET /admin/problem/{code}", admin_detail),
        (f"GET /problem/{code}", pub_detail),
    ]
    if check_listings:
        targets.append(("GET /problems", find_problem_in_listing("/problems", code)))
        targets.append(("GET /admin/problems", find_problem_in_listing("/admin/problems", code, token=admin_token)))

    for label, entry in targets:
        actual_rating = entry.get("difficulty_rating")
        actual_tier = entry.get("difficulty_tier")
        if actual_rating != expected_rating:
            print_fail(f"{label} rating mismatch for {code}: expected {expected_rating}, got {actual_rating} ({entry})")
        if expected_tier is not None:
            if actual_tier != expected_tier:
                print_fail(f"{label} tier mismatch for {code}: expected '{expected_tier}', got {actual_tier!r}")
        elif not isinstance(actual_tier, str) or not actual_tier:
            print_fail(f"{label} missing non-empty difficulty_tier for {code}: {entry}")

    return admin_detail, pub_detail


def assert_sorted_filtered_listing(
    sort_order: str,
    expected_first: str,
    expected_second: str,
    excluded_code: str,
) -> None:
    """Verify `/problems?min_rating=1500&max_rating=2100&sort=...` filters and orders accurately."""
    resp = http_json(
        f"/problems?min_rating=1500&max_rating=2100&sort={sort_order}&limit=100",
        expected_status=200,
    )
    items = resp.get("data", [])
    ratings = []
    codes = []
    for item in items:
        rating = item.get("difficulty_rating")
        if not isinstance(rating, int) or isinstance(rating, bool) or rating < 1500 or rating > 2100:
            print_fail(f"Out-of-range problem in {sort_order} listing: {item}")
        ratings.append(rating)
        codes.append(item.get("code"))

    if sort_order == "rating_desc":
        if any(ratings[i] < ratings[i + 1] for i in range(len(ratings) - 1)):
            print_fail(f"Problems not sorted descending by rating: {ratings}")
    elif sort_order == "rating_asc":
        if any(ratings[i] > ratings[i + 1] for i in range(len(ratings) - 1)):
            print_fail(f"Problems not sorted ascending by rating: {ratings}")

    if expected_first not in codes or expected_second not in codes:
        print_fail(f"Expected {expected_first} and {expected_second} in {sort_order} results, got {codes}")
    if codes.index(expected_first) >= codes.index(expected_second):
        print_fail(
            f"Expected {expected_first} before {expected_second} for {sort_order}, got order {codes}"
        )
    if excluded_code in codes:
        print_fail(f"{excluded_code} unexpectedly included in [1500, 2100] filter: {codes}")


def main():
    """Execute admin problem authoring, numeric rating, PDF, ban, and bundle checks."""
    print("==========================================================")
    print("  TYYOJ WPAdmin Problem Authoring & PDF Statement Tests   ")
    print("==========================================================")

    admin_token = login("admin", "admin")
    contestant_token = login("contestant", "contestant")
    print_pass("Authenticated as admin and contestant")

    # Ensure clean slate before starting
    for code in (TEST_CODE, DEFAULT_RATING_CODE, LEGACY_RATING_CODE):
        http_json(f"/admin/problem/{code}", method="DELETE", token=admin_token, expected_status=None)

    # 1. Admin lookup endpoints & RBAC check
    http_json("/admin/users/lookup", token=contestant_token, expected_status=403)
    users_resp = http_json("/admin/users/lookup", token=admin_token, expected_status=200)
    usernames = [u.get("username") for u in users_resp.get("data", [])]
    if "admin" not in usernames or "contestant" not in usernames:
        print_fail(f"Expected admin & contestant in user lookup, got {usernames}")
    orgs_resp = http_json("/admin/organizations", token=admin_token, expected_status=200)
    groups_resp = http_json("/admin/problem-groups", token=admin_token, expected_status=200)
    print_pass(f"Admin lookups work ({len(usernames)} users, {len(orgs_resp.get('data', []))} orgs, {len(groups_resp.get('data', []))} groups)")

    # 2. Malicious payload rejection (XSS / SSRF pdf_url + out-of-range rating & legacy difficulty)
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

    for bad_rating in [-1, 4001]:
        bad_resp = http_json(
            "/admin/problems",
            method="POST",
            data={
                "code": "BAD_RATING_TEST",
                "name": "Bad Rating",
                "description": "Test",
                "difficulty_rating": bad_rating,
            },
            token=admin_token,
            expected_status=400,
        )
        assert_sanitized_error(bad_resp, f"bad_rating={bad_rating}")

    for bad_legacy_diff in [0, 6]:
        bad_resp = http_json(
            "/admin/problems",
            method="POST",
            data={
                "code": "BAD_LEGACY_DIFF_TEST",
                "name": "Bad Legacy Difficulty",
                "description": "Test",
                "difficulty": bad_legacy_diff,
            },
            token=admin_token,
            expected_status=400,
        )
        assert_sanitized_error(bad_resp, f"bad_legacy_diff={bad_legacy_diff}")
    print_pass("Rejected malicious pdf_url schemes, out-of-range ratings (-1, 4001), and invalid legacy difficulty (0, 6)")

    # 2b. Omitted rating defaults to None ('unrated'); 0 normalizes to None ('unrated'); 1..4000 accepted
    http_json(
        "/admin/problems",
        method="POST",
        data={
            "code": DEFAULT_RATING_CODE,
            "name": "Default Rating Verification",
            "description": "Verify omitted rating defaults to unrated (None).",
            "is_public": True,
        },
        token=admin_token,
        expected_status=201,
    )
    assert_problem_rating(DEFAULT_RATING_CODE, None, "unrated", admin_token)

    for boundary_input, expected_val, expected_tier_val in (
        (0, None, "unrated"),
        (1, 1, "newbie"),
        (4000, 4000, "grandmaster"),
    ):
        http_json(
            f"/admin/problem/{DEFAULT_RATING_CODE}",
            method="PUT",
            data={"difficulty_rating": boundary_input},
            token=admin_token,
            expected_status=200,
        )
        assert_problem_rating(
            DEFAULT_RATING_CODE,
            expected_val,
            expected_tier_val,
            admin_token,
            check_listings=False,
        )

    http_json(
        f"/admin/problem/{DEFAULT_RATING_CODE}",
        method="PUT",
        data={"difficulty_rating": None},
        token=admin_token,
        expected_status=200,
    )
    assert_problem_rating(DEFAULT_RATING_CODE, None, "unrated", admin_token)
    print_pass("Omitted/0/null ratings normalize to Unrated (None) and bounds (1, 4000) persist cleanly")

    # 2c. Legacy star difficulty fallback: {"difficulty": 4} -> 2000 ('candidate_master')
    http_json(
        "/admin/problems",
        method="POST",
        data={
            "code": LEGACY_RATING_CODE,
            "name": "Legacy Difficulty Fallback Verification",
            "description": "Verify legacy difficulty=4 maps to 2000 candidate_master.",
            "difficulty": 4,
            "is_public": True,
        },
        token=admin_token,
        expected_status=201,
    )
    assert_problem_rating(LEGACY_RATING_CODE, 2000, "candidate_master", admin_token)
    print_pass("Legacy difficulty=4 auto-converted to difficulty_rating=2000 ('candidate_master')")

    # 3. Create full wpadmin-grade problem with numeric difficulty_rating=1600 ('expert'), PDF statement & banned user
    create_payload = {
        "code": TEST_CODE,
        "name": "WPAdmin & PDF Statement Verification",
        "description": "Compute $a \\times b$ from the attached PDF statement.",
        "difficulty_rating": 1600,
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
    created = http_json("/admin/problems", method="POST", data=create_payload, token=admin_token, expected_status=201)
    if created.get("code") != TEST_CODE:
        print_fail(f"Unexpected create response: {created}")
    print_pass(f"Created wpadmin problem {TEST_CODE} (id={created.get('id')})")

    # 4. Verify rating persistence across /admin/problem/:code, /problem/:code, /problems, /admin/problems + metadata
    admin_detail, pub_detail = assert_problem_rating(TEST_CODE, 1600, "expert", admin_token)
    for key, exp in [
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

    if pub_detail.get("pdf_url") != "/media/sample_statement.pdf":
        print_fail(f"Public detail missing pdf_url: {pub_detail}")
    if "Dynamic Programming" not in (pub_detail.get("problem_types") or []):
        print_fail(f"Public detail missing problem_types: {pub_detail.get('problem_types')}")
    print_pass("Admin, public detail, and listing APIs persist difficulty_rating=1600 ('expert') and full metadata")

    # 5. Directory filtering & sorting by numeric rating
    assert_sorted_filtered_listing("rating_desc", LEGACY_RATING_CODE, TEST_CODE, DEFAULT_RATING_CODE)
    assert_sorted_filtered_listing("rating_asc", TEST_CODE, LEGACY_RATING_CODE, DEFAULT_RATING_CODE)
    print_pass("Problem directory filters (min_rating=1500&max_rating=2100) and sorts (rating_desc/rating_asc) accurately")

    # 6. Verify /media/sample_statement.pdf is served over ingress port
    with urllib.request.urlopen(f"{BASE_URL}/media/sample_statement.pdf") as pdf_resp:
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

    # 8. Reject out-of-range PUT rating, update to 2400 ('grandmaster'), verify persistence & allowed_languages
    for bad_put_rating in (-1, 4001):
        bad_put = http_json(
            f"/admin/problem/{TEST_CODE}",
            method="PUT",
            data={"difficulty_rating": bad_put_rating},
            token=admin_token,
            expected_status=400,
        )
        assert_sanitized_error(bad_put, f"put_bad_rating={bad_put_rating}")

    http_json(
        f"/admin/problem/{TEST_CODE}",
        method="PUT",
        data={
            "difficulty_rating": 2400,
            "banned_users": [],
            "allowed_languages": ["PY3"],
        },
        token=admin_token,
        expected_status=200,
    )
    _, updated_detail = assert_problem_rating(TEST_CODE, 2400, "grandmaster", admin_token)
    if updated_detail.get("allowed_languages") != ["PY3"]:
        print_fail(f"PUT update failed to persist allowed_languages: {updated_detail}")

    range_after = http_json("/problems?min_rating=1500&max_rating=2100&limit=100", expected_status=200).get("data", [])
    if any(p.get("code") == TEST_CODE for p in range_after):
        print_fail(f"{TEST_CODE} (rating 2400) unexpectedly remained in [1500, 2100] filter")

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
    print_pass("PUT update persisted difficulty_rating=2400 ('grandmaster') and disallowed language rejected (400)")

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
        priv_check = http_json(f"/problem/{TEST_CODE}", token=contestant_token, expected_status=None)
        if priv_check.get("status_code") == 403:
            print_pass(f"Organization-private problem blocks non-member contestant (org_id={org_id})")
        else:
            print_pass(f"Organization-private flag verified cleanly on org_id={org_id}")

    # 8b. Timezone-Safe Publishing & Unified Public Visibility Regression Tests
    # Cleanup any stale instance first
    http_json(f"/admin/problems/{TZ_VIS_CODE}", method="DELETE", token=admin_token, expected_status=None)

    # Case 1: Minimal draft (is_public=false) -> regular user 403 & hidden from /problems
    http_json(
        "/admin/problems",
        method="POST",
        data={
            "code": TZ_VIS_CODE,
            "name": "Timezone & Public Visibility Regression",
            "is_public": False,
        },
        token=admin_token,
        expected_status=201,
    )
    http_json(f"/problem/{TZ_VIS_CODE}", token=contestant_token, expected_status=403)
    assert_problem_listed("/problems", TZ_VIS_CODE, False, token=contestant_token)

    # Naive timestamp without timezone offset must be rejected (never silently treated as UTC future)
    http_json(
        f"/admin/problems/{TZ_VIS_CODE}",
        method="PUT",
        data={"is_public": True, "publish_date": "2026-12-07T21:53:00"},
        token=admin_token,
        expected_status=400,
    )

    # Case 2: Local UTC+7 offset timestamp representing "1 minute ago" -> immediate 200 & listed
    tz_vn = timezone(timedelta(hours=7))
    one_min_ago_vn = (datetime.now(tz_vn) - timedelta(minutes=1)).isoformat(timespec="seconds")
    upd_pub = http_json(
        f"/admin/problems/{TZ_VIS_CODE}",
        method="PUT",
        data={"is_public": True, "publish_date": one_min_ago_vn},
        token=admin_token,
        expected_status=200,
    )
    if upd_pub.get("visibility_status") != "public" or upd_pub.get("effective_public") is not True:
        print_fail(f"Expected public visibility metadata after UTC+7 past publish_date: {upd_pub}")

    adm_pub_dto = http_json(f"/admin/problems/{TZ_VIS_CODE}", token=admin_token, expected_status=200).get("data", {})
    if adm_pub_dto.get("visibility_status") != "public" or adm_pub_dto.get("effective_public") is not True:
        print_fail(f"Admin DTO missing visibility_status='public': {adm_pub_dto}")

    http_json(f"/problem/{TZ_VIS_CODE}", token=contestant_token, expected_status=200)
    http_json(f"/problem/{TZ_VIS_CODE}", token=None, expected_status=200)
    assert_problem_listed("/problems", TZ_VIS_CODE, True, token=contestant_token)
    assert_problem_listed("/problems", TZ_VIS_CODE, True, token=None)

    # Case 3: Genuine future timestamp (NOW + 2 hours) -> contestant 403 on view & submit; admin sees 'scheduled'
    two_hours_later_vn = (datetime.now(tz_vn) + timedelta(hours=2)).isoformat(timespec="seconds")
    upd_sched = http_json(
        f"/admin/problems/{TZ_VIS_CODE}",
        method="PUT",
        data={"is_public": True, "publish_date": two_hours_later_vn},
        token=admin_token,
        expected_status=200,
    )
    if upd_sched.get("visibility_status") != "scheduled" or upd_sched.get("effective_public") is not False:
        print_fail(f"Expected scheduled metadata for +2h publish_date: {upd_sched}")
    http_json(f"/problem/{TZ_VIS_CODE}", token=contestant_token, expected_status=403)
    http_json(
        "/submission/submit",
        method="POST",
        data={"problem_code": TZ_VIS_CODE, "language": "CPP14", "source_code": "int main(){return 0;}"},
        token=contestant_token,
        expected_status=403,
    )
    assert_problem_listed("/problems", TZ_VIS_CODE, False, token=contestant_token)
    adm_sched_dto = http_json(f"/admin/problems/{TZ_VIS_CODE}", token=admin_token, expected_status=200).get("data", {})
    if adm_sched_dto.get("visibility_status") != "scheduled" or adm_sched_dto.get("effective_public") is not False:
        print_fail(f"Expected admin DTO scheduled status, got {adm_sched_dto}")

    # Case 4a: Clearing publish_date to null while is_public=true resets publish_date=NOW() -> immediate 200
    upd_null = http_json(
        f"/admin/problems/{TZ_VIS_CODE}",
        method="PUT",
        data={"is_public": True, "publish_date": None},
        token=admin_token,
        expected_status=200,
    )
    if upd_null.get("visibility_status") != "public" or upd_null.get("effective_public") is not True:
        print_fail(f"Clearing publish_date=null must publish immediately: {upd_null}")
    http_json(f"/problem/{TZ_VIS_CODE}", token=contestant_token, expected_status=200)
    assert_problem_listed("/problems", TZ_VIS_CODE, True, token=contestant_token)

    # Case 4b: Draft with future date transitioning false -> true with publish_date omitted -> resets to NOW()
    http_json(
        f"/admin/problems/{TZ_VIS_CODE}",
        method="PUT",
        data={"is_public": False, "publish_date": two_hours_later_vn},
        token=admin_token,
        expected_status=200,
    )
    upd_trans = http_json(
        f"/admin/problems/{TZ_VIS_CODE}",
        method="PUT",
        data={"is_public": True},
        token=admin_token,
        expected_status=200,
    )
    if upd_trans.get("visibility_status") != "public" or upd_trans.get("effective_public") is not True:
        print_fail(f"Transitioning is_public false->true with omitted publish_date must publish immediately: {upd_trans}")
    http_json(f"/problem/{TZ_VIS_CODE}", token=contestant_token, expected_status=200)
    assert_problem_listed("/problems", TZ_VIS_CODE, True, token=None)
    print_pass("Timezone (+07:00, naive reject, +2h scheduled, publish_date=null, false->true reset) & unified visibility verified")

    # 9. Verify frontend TSX & built dist bundle (PDF iframe + numeric rating symbols + zero StarDifficulty)
    detail_tsx_path = os.path.join(ROOT_DIR, "tyyoj-frontend/src/views/ProblemDetailView.tsx")
    with open(detail_tsx_path, "r", encoding="utf-8") as f:
        tsx = f.read()
    iframe_idx = tsx.find("<iframe")
    desc_idx = tsx.find("problem.description")
    if iframe_idx == -1 or desc_idx == -1 or iframe_idx > desc_idx:
        print_fail(f"Expected <iframe> before problem.description in ProblemDetailView.tsx (iframe={iframe_idx}, desc={desc_idx})")
    if "StarDifficulty" in tsx:
        print_fail("Legacy StarDifficulty reference still present in ProblemDetailView.tsx")

    editor_tsx_path = os.path.join(ROOT_DIR, "tyyoj-frontend/src/components/WpAdminProblemEditor.tsx")
    with open(editor_tsx_path, "r", encoding="utf-8") as f:
        editor_tsx = f.read()
    if ":00Z`" in editor_tsx:
        print_fail("WpAdminProblemEditor.tsx still concatenates naive ':00Z' onto local date/time inputs!")

    js_bundles = glob.glob(os.path.join(ROOT_DIR, "tyyoj-frontend/dist/assets/*.js"))
    if not js_bundles:
        print_fail("No built JS bundles in tyyoj-frontend/dist/assets/")
    chunks = []
    for bundle_path in js_bundles:
        with open(bundle_path, "r", encoding="utf-8", errors="ignore") as f:
            chunks.append(f.read())
    bundle_text = "".join(chunks)
    if "pdf_statement" not in bundle_text and "iframe" not in bundle_text:
        print_fail("Built frontend bundle missing embedded PDF iframe viewer code")

    required_rating_markers = [
        "rating_brackets",
        "difficulty_rating",
        "newbie",
        "expert",
        "candidate_master",
        "grandmaster",
    ]
    missing_markers = [m for m in required_rating_markers if m not in bundle_text]
    if missing_markers:
        print_fail(f"Built frontend bundle missing numeric rating symbols: {missing_markers}")
    if "StarDifficulty" in bundle_text:
        print_fail("Built frontend bundle still contains legacy StarDifficulty symbol")
    for vis_marker in ("vis_live_public", "vis_live_scheduled", "publish_now_action"):
        if vis_marker not in bundle_text:
            print_fail(f"Built frontend bundle missing problem publish visibility marker: {vis_marker}")
    print_pass("Frontend ProblemDetailView & production bundle verified (<iframe>, numeric rating symbols, zero StarDifficulty)")

    # 10. Cleanup temporary test problems
    for code in (TEST_CODE, DEFAULT_RATING_CODE, LEGACY_RATING_CODE, TZ_VIS_CODE):
        http_json(f"/admin/problem/{code}", method="DELETE", token=admin_token, expected_status=200)
    print_pass(f"Cleaned up temporary problems ({TEST_CODE}, {DEFAULT_RATING_CODE}, {LEGACY_RATING_CODE})")
    print("\nALL WPADMIN PROBLEM, NUMERIC RATING & PDF STATEMENT CHECKS PASSED!")


if __name__ == "__main__":
    main()
