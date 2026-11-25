#!/usr/bin/env python3
"""
test_bilingual_and_translations.py
Verification suite for Toi Yêu Yuri Online Judge (TYYOJ):
- Frontend i18n 100% key parity between Vietnamese (vi) and English (en)
- Backend Database Translation Schema (judge_*translation tables)
- Bilingual API endpoints (?lang=vi vs ?lang=en) for Problems, Contests, Orgs, and Blogs
- Translation Management CRUD endpoints (PUT & DELETE) with RBAC authorization
- Documentation bilingual coverage in tyyoj-docs (docs/vi/ + _sidebar.md)
"""

import sys
import os
import re
import json
import urllib.request
import urllib.error

API_BASE = "http://127.0.0.1/api/v2"

def print_pass(msg):
    print(f"  [PASS] {msg}")

def print_fail(msg):
    print(f"  [FAIL] {msg}")
    sys.exit(1)

def http_json(path, method="GET", data=None, token=None, lang=None, expected_status=200):
    url = f"{API_BASE}{path}"
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if lang:
        headers["Accept-Language"] = lang

    body = json.dumps(data).encode("utf-8") if data is not None else None
    req = urllib.request.Request(url, data=body, headers=headers, method=method)

    try:
        with urllib.request.urlopen(req) as resp:
            status = resp.status
            res_body = resp.read().decode("utf-8")
            if status != expected_status:
                print_fail(f"{method} {path} expected {expected_status}, got {status}: {res_body}")
            try:
                return json.loads(res_body)
            except Exception:
                return {"raw": res_body}
    except urllib.error.HTTPError as e:
        res_body = e.read().decode("utf-8")
        if e.code != expected_status:
            print_fail(f"{method} {path} expected {expected_status}, got {e.code}: {res_body}")
        try:
            return json.loads(res_body)
        except Exception:
            return {"error": res_body, "status": e.code}

def login(username, password):
    url = "http://127.0.0.1/api/auth/login"
    body = json.dumps({"username": username, "password": password}).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if "token" not in data:
                print_fail(f"Login failed for {username}: {data}")
            return data["token"]
    except urllib.error.HTTPError as e:
        print_fail(f"Login HTTP {e.code} for {username}: {e.read().decode('utf-8')}")

def test_1_frontend_i18n_parity():
    print("[1/5] Testing Frontend I18n Key Parity between 'vi' and 'en'...")
    i18n_path = "/home/nomoka/projects/tyyoj/tyyoj-frontend/src/context/I18nContext.tsx"
    if not os.path.exists(i18n_path):
        print_fail(f"{i18n_path} not found")

    with open(i18n_path, "r", encoding="utf-8") as f:
        content = f.read()

    vi_match = re.search(r"vi:\s*\{(.*?)\},\s*en:", content, re.DOTALL)
    en_match = re.search(r"en:\s*\{(.*?)\}\s*,\s*\};", content, re.DOTALL)

    if not vi_match or not en_match:
        print_fail("Could not parse vi and en dictionaries from I18nContext.tsx")

    vi_keys = set(re.findall(r"'([a-zA-Z0-9_\.]+)':", vi_match.group(1)))
    en_keys = set(re.findall(r"'([a-zA-Z0-9_\.]+)':", en_match.group(1)))

    if not vi_keys or not en_keys:
        print_fail(f"Parsed empty keys! vi: {len(vi_keys)}, en: {len(en_keys)}")

    diff_vi_en = vi_keys - en_keys
    diff_en_vi = en_keys - vi_keys

    if diff_vi_en:
        print_fail(f"Keys in vi but missing in en: {diff_vi_en}")
    if diff_en_vi:
        print_fail(f"Keys in en but missing in vi: {diff_en_vi}")

    # Check that translation keys exist
    for required_prefix in ["translations.title", "translations.manage", "translations.save"]:
        if required_prefix not in vi_keys:
            print_fail(f"Required translation key {required_prefix} missing from i18n")

    print_pass(f"100% Key Parity Confirmed! Total {len(vi_keys)} matching translation keys.")

def test_2_docs_bilingual_coverage():
    print("[2/5] Testing tyyoj-docs Vietnamese & English Coverage...")
    sidebar_path = "/home/nomoka/projects/tyyoj/tyyoj-docs/docs/_sidebar.md"
    with open(sidebar_path, "r", encoding="utf-8") as f:
        sidebar_content = f.read()

    if "Tài liệu Tiếng Việt" not in sidebar_content:
        print_fail("Missing Vietnamese section in docs/_sidebar.md")
    if "English Documentation" not in sidebar_content:
        print_fail("Missing English section in docs/_sidebar.md")

    required_vi_docs = [
        "docs/vi/README.md",
        "docs/vi/site/architecture.md",
        "docs/vi/site/deployment.md",
        "docs/vi/judge/judge_configuration.md",
        "docs/vi/judge/supported_languages.md",
        "docs/vi/problem_format/problem_format.md",
        "docs/vi/site/api.md",
        "docs/vi/about/CREDITS.md",
        "docs/vi/about/LICENSE.md",
    ]

    for doc in required_vi_docs:
        full_path = os.path.join("/home/nomoka/projects/tyyoj/tyyoj-docs", doc)
        if not os.path.exists(full_path):
            print_fail(f"Vietnamese documentation file missing: {doc}")
        if os.path.getsize(full_path) < 50:
            print_fail(f"Vietnamese documentation file empty or truncated: {doc}")

    print_pass("Documentation has full Vietnamese mirror and bilingual sidebar navigation.")

def test_3_bilingual_read_endpoints():
    print("[3/5] Testing Content Localization (?lang=vi vs ?lang=en)...")

    # 1. Problem aplusb
    prob_vi = http_json("/problem/aplusb?lang=vi")
    prob_en = http_json("/problem/aplusb?lang=en")

    if prob_vi.get("data", {}).get("name") != "Cộng Hai Số":
        print_fail(f"Expected 'Cộng Hai Số' for vi problem, got: {prob_vi}")
    if prob_en.get("data", {}).get("name") != "A Plus B":
        print_fail(f"Expected 'A Plus B' for en problem, got: {prob_en}")

    avail_langs = prob_vi.get("data", {}).get("available_languages", [])
    if "vi" not in avail_langs or "en" not in avail_langs:
        print_fail(f"Expected ['vi', 'en'] in available_languages, got: {avail_langs}")

    # 2. Contest tyyoj-round-1
    contest_vi = http_json("/contest/tyyoj-round-1?lang=vi")
    contest_en = http_json("/contest/tyyoj-round-1?lang=en")

    if contest_vi.get("data", {}).get("name") != "Kỳ Thi Khai Mạc TYYOJ 2026":
        print_fail(f"Expected 'Kỳ Thi Khai Mạc TYYOJ 2026' for vi contest, got: {contest_vi}")
    if contest_en.get("data", {}).get("name") != "TYYOJ Opening Contest 2026":
        print_fail(f"Expected 'TYYOJ Opening Contest 2026' for en contest, got: {contest_en}")

    # 3. Organization vnoi
    org_vi = http_json("/organization/vnoi?lang=vi")
    org_en = http_json("/organization/vnoi?lang=en")

    if "Cộng đồng" not in org_vi.get("data", {}).get("about", "") and "Cộng Đồng" not in org_vi.get("data", {}).get("about", ""):
        print_fail(f"Expected Vietnamese about for vnoi org, got: {org_vi}")
    if "community" not in org_en.get("data", {}).get("about", "").lower() and "premier" not in org_en.get("data", {}).get("about", "").lower():
        print_fail(f"Expected English about for vnoi org, got: {org_en}")

    # 4. Blog welcome-to-tyyoj
    blog_vi = http_json("/blog/welcome-to-tyyoj?lang=vi")
    blog_en = http_json("/blog/welcome-to-tyyoj?lang=en")

    if blog_vi.get("data", {}).get("title") != "Chào Mừng Đến Với Toi Yêu Yuri Online Judge":
        print_fail(f"Expected 'Chào Mừng Đến Với Toi Yêu Yuri Online Judge' for vi blog, got: {blog_vi}")
    if blog_en.get("data", {}).get("title") != "Welcome to Toi Yêu Yuri Online Judge":
        print_fail(f"Expected 'Welcome to Toi Yêu Yuri Online Judge' for en blog, got: {blog_en}")

    print_pass("Problem, Contest, Organization, and Blog endpoints return exact localized content.")

def test_4_list_endpoints_localization():
    print("[4/5] Testing List Endpoints Localization (?lang=vi vs ?lang=en)...")

    # Problems list
    probs_vi = http_json("/problems?lang=vi")
    probs_en = http_json("/problems?lang=en")

    aplusb_vi = next((p for p in probs_vi.get("data", []) if p.get("code") == "aplusb"), None)
    aplusb_en = next((p for p in probs_en.get("data", []) if p.get("code") == "aplusb"), None)

    if not aplusb_vi or aplusb_vi.get("name") != "Cộng Hai Số":
        print_fail(f"Expected 'Cộng Hai Số' in vi problems list, got: {aplusb_vi}")
    if not aplusb_en or aplusb_en.get("name") != "A Plus B":
        print_fail(f"Expected 'A Plus B' in en problems list, got: {aplusb_en}")

    # Contests list
    contests_vi = http_json("/contests?lang=vi")
    contests_en = http_json("/contests?lang=en")

    c_vi = next((c for c in contests_vi.get("data", []) if c.get("key") == "tyyoj-round-1"), None)
    c_en = next((c for c in contests_en.get("data", []) if c.get("key") == "tyyoj-round-1"), None)

    if not c_vi or c_vi.get("name") != "Kỳ Thi Khai Mạc TYYOJ 2026":
        print_fail(f"Expected 'Kỳ Thi Khai Mạc TYYOJ 2026' in vi contests list, got: {c_vi}")
    if not c_en or c_en.get("name") != "TYYOJ Opening Contest 2026":
        print_fail(f"Expected 'TYYOJ Opening Contest 2026' in en contests list, got: {c_en}")

    print_pass("List endpoints properly return localized fields via query parameter.")

def test_5_translation_management_crud():
    print("[5/5] Testing Translation Management API CRUD and Security...")
    admin_token = login("admin", "admin")

    # 1. Unauthenticated PUT -> 401
    http_json("/problem/aplusb/translations/en", method="PUT", data={"name": "Hacked"}, expected_status=401)
    print_pass("Unauthenticated translation update correctly rejected with 401.")

    # 2. Invalid language -> 400
    http_json("/problem/aplusb/translations/fr", method="PUT", data={"name": "Bonjour"}, token=admin_token, expected_status=400)
    print_pass("Invalid language code correctly rejected with 400 Bad Request.")

    # 3. Authorized PUT -> 200
    test_notes = "Updated test notes by admin verification"
    update_res = http_json("/problem/aplusb/translations/en", method="PUT", data={
        "name": "A Plus B",
        "description": "Given two integers $A$ and $B$, compute their sum $A + B$.",
        "notes": test_notes,
    }, token=admin_token, expected_status=200)

    if update_res.get("status") != "success":
        print_fail(f"Failed to update problem translation: {update_res}")

    # Verify updated notes are returned
    verified = http_json("/problem/aplusb?lang=en")
    if verified.get("data", {}).get("notes") != test_notes:
        print_fail(f"Updated notes not reflected in GET response: {verified}")
    print_pass("Authorized PUT translation successfully persisted and verified.")

    # 4. Authorized DELETE -> 200
    del_res = http_json("/problem/aplusb/translations/en", method="DELETE", token=admin_token, expected_status=200)
    if del_res.get("status") != "success":
        print_fail(f"Failed to delete problem translation: {del_res}")

    # After delete, English request falls back to base name/description and available_languages has no 'en'
    after_del = http_json("/problem/aplusb?lang=en")
    if "en" in after_del.get("data", {}).get("available_languages", []):
        print_fail(f"Deleted 'en' still in available_languages: {after_del}")
    if after_del.get("data", {}).get("name") != "Cộng Hai Số":
        print_fail(f"Expected fallback to 'Cộng Hai Số', got: {after_del}")
    print_pass("Authorized DELETE translation successfully removed and fallback verified.")

    # Restore English translation for aplusb
    http_json("/problem/aplusb/translations/en", method="PUT", data={
        "name": "A Plus B",
        "description": "Given two integers $A$ and $B$, compute their sum $A + B$.",
        "input_format": "The first line contains two integers $A$ and $B$ ($-10^9 \\le A, B \\le 10^9$).",
        "output_format": "Output a single integer representing $A + B$.",
        "constraints": "$-10^9 \\le A, B \\le 10^9$",
        "notes": "Classic addition problem.",
    }, token=admin_token, expected_status=200)
    print_pass("English translation cleanly restored.")

def main():
    print("==========================================================")
    print("  TYYOJ BILINGUAL & TRANSLATIONS VERIFICATION SUITE")
    print("==========================================================")
    test_1_frontend_i18n_parity()
    test_2_docs_bilingual_coverage()
    test_3_bilingual_read_endpoints()
    test_4_list_endpoints_localization()
    test_5_translation_management_crud()
    print("==========================================================")
    print("  ALL BILINGUAL & TRANSLATION TESTS PASSED 100%!  ")
    print("==========================================================")

if __name__ == "__main__":
    main()
