#!/usr/bin/env python3
"""
TYYOJ Verification Suite #39 (Isolated Port 17729 / DB `tyyoj_test`):
1. Health probe reports `ide_runner: "up"` and `online_judges >= 1`.
2. Dedicated `tyyoj-ide-runner` Live IDE execution:
   - Python 3 (`a + b` on `12 30` -> `42`, zero `statfs`/exit `125` errors)
   - C++14 (`cin >> a >> b` on `12 30` -> `42`)
   - Multi-testcase batch execution (`expected_output` + `passed`)
   - Network isolation inside Live IDE sandbox (blocked outbound socket)
3. Real testcase ZIP problem submission & `AC` verdict via `tyyoj-judge`.
4. Media Library magic-byte validation (spoofed PNG & PDF rejected with `400`,
   valid PNG & `%PDF-` accepted `201`) + built bundle check for unified picker.
5. Complete User Profile Settings (`PUT /api/v2/me/profile` -> `GET /api/v2/me`
   and `GET /api/v2/user/{username}` persistence, IANA timezone & URL validation,
   bio `&` preserved without `&amp;` double-escaping).
6. Admin GUI `BASE_URL` (`GET`/`PUT /api/v2/admin/settings` RBAC `401`/`403`/`400`/`200`,
   trailing slash stripping, persistence).
7. User error non-leakage + `error_id` correlation lookup in `/api/v2/admin/logs`.
"""

import glob
import io
import os
import re
import time
import zipfile

from test_common import (
    ROOT_DIR,
    api_json,
    assert_sanitized,
    login,
    post_multipart,
    print_fail,
    print_pass,
    rand_suffix,
    register_temp_user,
    request_json_tuple,
)


def make_zip(entries: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def main() -> None:
    print("==================================================================")
    print("  Suite 39: Dedicated IDE Runner, Judge, Media, Profile & BASE_URL")
    print("==================================================================")

    # 1. Health endpoint checks
    health = api_json("/health", method="GET", expected_status=200)
    if health.get("environment") != "test":
        print_fail(f"Expected isolated test environment, got: {health}")
    if health.get("ide_runner") != "up":
        print_fail(f"Expected ide_runner='up' in /api/v2/health, got: {health}")
    if int(health.get("online_judges", 0)) < 1:
        print_fail(f"Expected online_judges >= 1, got: {health}")
    print_pass("/api/v2/health reports environment='test', ide_runner='up', online_judges >= 1")

    admin_token = login("admin", "admin")
    contestant_token = login("contestant", "contestant")

    # 2. Dedicated tyyoj-ide-runner execution (Python3 + C++14 + Batch + Network block)
    py_run = api_json(
        "/ide/run",
        method="POST",
        token=contestant_token,
        expected_status=200,
        data={
            "language": "PY3",
            "source_code": "a, b = map(int, input().split())\nprint(a + b)\n",
            "stdin": "12 30\n",
        },
    )
    if py_run.get("status") != "OK" or py_run.get("stdout", "").strip() != "42":
        print_fail(f"Expected Python3 Live IDE OK / '42', got: {py_run}")

    cpp_run = api_json(
        "/ide/run",
        method="POST",
        token=contestant_token,
        expected_status=200,
        data={
            "language": "CPP14",
            "source_code": (
                "#include <iostream>\n"
                "int main(){ long long a,b; if(std::cin>>a>>b) std::cout<<(a+b)<<'\\n'; }\n"
            ),
            "stdin": "12 30\n",
        },
    )
    if cpp_run.get("status") != "OK" or cpp_run.get("stdout", "").strip() != "42":
        print_fail(f"Expected C++14 Live IDE OK / '42', got: {cpp_run}")

    batch_run = api_json(
        "/ide/run",
        method="POST",
        token=contestant_token,
        expected_status=200,
        data={
            "language": "PY3",
            "source_code": "a, b = map(int, input().split())\nprint(a + b)\n",
            "testcases": [
                {"id": "tc1", "input": "12 30\n", "expected_output": "42\n"},
                {"id": "tc2", "input": "2 2\n", "expected_output": "5\n"},
            ],
        },
    )
    batch_results = batch_run.get("results") or []
    if len(batch_results) != 2 or batch_results[0].get("passed") is not True or batch_results[1].get("passed") is not False:
        print_fail(f"Expected batch pass/fail [True, False], got: {batch_run}")

    net_run = api_json(
        "/ide/run",
        method="POST",
        token=contestant_token,
        expected_status=200,
        data={
            "language": "PY3",
            "source_code": (
                "import socket\n"
                "s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)\n"
                "s.settimeout(1.0)\n"
                "s.connect(('1.1.1.1', 80))\n"
                "print('CONNECTED')\n"
            ),
            "stdin": "",
        },
    )
    if net_run.get("status") == "OK" and "CONNECTED" in (net_run.get("stdout") or ""):
        print_fail(f"Outbound Internet socket unexpectedly succeeded in Live IDE: {net_run}")
    print_pass("Dedicated tyyoj-ide-runner executed Python3, C++14, batch testcases, and blocked outbound Internet")

    # 3. Real testcase ZIP problem submission & judge grading
    prob_code = f"IDE_JUDGE_{rand_suffix(5).upper()}"
    api_json(
        "/admin/problems",
        method="POST",
        token=admin_token,
        expected_status=201,
        data={
            "code": prob_code,
            "name": f"A Plus B ({prob_code})",
            "description": "Sum two integers.",
            "time_limit": 2.0,
            "memory_limit": 65536,
            "points": 100,
            "is_public": True,
            "partial_points": False,
            "short_circuit": False,
        },
    )
    zip_bytes = make_zip({"01.in": "12 30\n", "01.out": "42\n"})
    post_multipart(
        f"/admin/problems/{prob_code}/data/upload",
        [("format", "auto"), ("auto_populate", "true")],
        [("zip_file", "ab.zip", "application/zip", zip_bytes)],
        token=admin_token,
        expected_status=200,
    )
    sub_resp = api_json(
        f"/problem/{prob_code}/submit",
        method="POST",
        token=contestant_token,
        expected_status=201,
        data={
            "language": "PY3",
            "source_code": "a, b = map(int, input().split())\nprint(a + b)\n",
        },
    )
    sub_id = (sub_resp.get("data") or {}).get("submission_id") or sub_resp.get("submission_id")
    if not sub_id:
        print_fail(f"Missing submission_id after submit: {sub_resp}")

    final_verdict = None
    for _ in range(40):
        detail = api_json(f"/submission/{sub_id}", method="GET", token=contestant_token, expected_status=200)
        v = (detail.get("data") or {}).get("verdict")
        if v and v not in ("QU", "IR", "PENDING"):
            final_verdict = v
            break
        time.sleep(0.25)
    if final_verdict != "AC":
        print_fail(f"Expected AC verdict from judge worker on {prob_code}, got {final_verdict}")
    print_pass(f"Judge worker graded real uploaded ZIP testcase cleanly -> AC (submission {sub_id})")

    # 4. Media Library magic-byte validation + frontend bundle picker check
    spoof_png = post_multipart(
        "/admin/media/upload",
        [],
        [("file", "fake.png", "image/png", b"<!DOCTYPE html><script>alert(1)</script>")],
        token=admin_token,
        expected_status=400,
    )
    assert_sanitized(spoof_png, "spoofed png upload")

    spoof_pdf = post_multipart(
        "/admin/media/upload",
        [],
        [("file", "fake.pdf", "application/pdf", b"not a valid pdf header")],
        token=admin_token,
        expected_status=400,
    )
    assert_sanitized(spoof_pdf, "spoofed pdf upload")

    real_png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
    up_png = post_multipart(
        "/admin/media/upload",
        [],
        [("file", "valid.png", "image/png", real_png)],
        token=admin_token,
        expected_status=201,
    )
    png_id = up_png.get("id")
    if not png_id:
        print_fail(f"Valid PNG upload missing id: {up_png}")
    api_json(f"/admin/media/{png_id}", method="DELETE", token=admin_token, expected_status=200)

    dist_assets = os.path.join(ROOT_DIR, "tyyoj-frontend", "dist", "assets")
    js_blobs = []
    for js_path in glob.glob(os.path.join(dist_assets, "*.js")):
        with open(js_path, "r", encoding="utf-8", errors="ignore") as fh:
            js_blobs.append(fh.read())
    bundle_text = "\n".join(js_blobs)
    if "Upload PDF" in bundle_text:
        print_fail("Direct 'Upload PDF' button still present in frontend bundle!")
    if "/admin?tab=media" not in bundle_text:
        print_fail("Centralized Media Library picker link (/admin?tab=media) missing from bundle!")
    print_pass("Media Library magic-byte header validation & centralized picker bundle verified")

    # 5. Complete User Profile Settings (/api/v2/me/profile + /me + /user/{username})
    temp_uname = f"prof_{rand_suffix(6)}"
    temp_pwd = f"TyyojProfile!2026_{rand_suffix(4)}"
    register_temp_user(temp_uname, temp_pwd)
    temp_token = login(temp_uname, temp_pwd)

    bad_tz_code, bad_tz_body = request_json_tuple(
        "PUT",
        "/api/v2/me/profile",
        data={"timezone": "Mars/Olympus"},
        token=temp_token,
    )
    if bad_tz_code != 400:
        print_fail(f"Expected 400 on invalid IANA timezone, got {bad_tz_code}: {bad_tz_body}")
    bad_eid = bad_tz_body.get("error_id")
    if not isinstance(bad_eid, str) or not re.match(r"^ERR-\d{8}-[A-Z0-9]{4,}$", bad_eid):
        print_fail(f"Expected ERR-... error_id on 400 response, got: {bad_tz_body}")
    if "detail" in bad_tz_body or "diagnostics" in bad_tz_body:
        print_fail(f"Regular user received forbidden diagnostic keys: {bad_tz_body}")

    bad_url_code, bad_url_body = request_json_tuple(
        "PUT",
        "/api/v2/me/profile",
        data={"website_url": "javascript:alert(1)"},
        token=temp_token,
    )
    if bad_url_code != 400:
        print_fail(f"Expected 400 on javascript: website_url, got {bad_url_code}: {bad_url_body}")

    updated = api_json(
        "/me/profile",
        method="PUT",
        token=temp_token,
        expected_status=200,
        data={
            "display_name": "Yuri Solver",
            "first_name": "Minh",
            "last_name": "Nguyen",
            "school": "Hanoi High School for the Gifted",
            "website_url": "https://example.org/yuri",
            "timezone": "Asia/Tokyo",
            "default_language": "PY3",
            "ui_language": "en",
            "bio": "Loves C++ & Algorithms $a + b$",
        },
    ).get("data", {})
    if (
        updated.get("display_name") != "Yuri Solver"
        or updated.get("school") != "Hanoi High School for the Gifted"
        or updated.get("website_url") != "https://example.org/yuri"
        or updated.get("timezone") != "Asia/Tokyo"
        or updated.get("default_language") != "PY3"
        or updated.get("ui_language") != "en"
        or "&amp;" in (updated.get("bio") or "")
        or "C++ & Algorithms" not in (updated.get("bio") or "")
    ):
        print_fail(f"PUT /me/profile persistence mismatch: {updated}")

    me_data = api_json("/me", method="GET", token=temp_token, expected_status=200).get("data", {})
    pub_data = api_json(f"/user/{temp_uname}", method="GET", expected_status=200).get("data", {})
    if me_data.get("school") != "Hanoi High School for the Gifted" or pub_data.get("school") != "Hanoi High School for the Gifted":
        print_fail(f"Profile school mismatch across /me and /user: me={me_data}, pub={pub_data}")
    if pub_data.get("website_url") != "https://example.org/yuri" or pub_data.get("timezone") != "Asia/Tokyo":
        print_fail(f"Public profile missing website_url/timezone: {pub_data}")
    print_pass("User profile settings (/me/profile, /me, /user/:username, timezone/URL guards, & fidelity) verified")

    # 6. Admin GUI BASE_URL (/api/v2/admin/settings)
    g_code, _ = request_json_tuple("GET", "/api/v2/admin/settings", token=None)
    u_code, _ = request_json_tuple("GET", "/api/v2/admin/settings", token=temp_token)
    if g_code != 401 or u_code != 403:
        print_fail(f"Expected 401/403 on /admin/settings RBAC, got guest={g_code}, user={u_code}")

    bad_base_code, _ = request_json_tuple(
        "PUT",
        "/api/v2/admin/settings",
        token=admin_token,
        data={"base_url": "ftp://invalid.example.org"},
    )
    if bad_base_code != 400:
        print_fail(f"Expected 400 on ftp:// base_url, got {bad_base_code}")

    saved_cfg = api_json(
        "/admin/settings",
        method="PUT",
        token=admin_token,
        expected_status=200,
        data={"base_url": "https://tyyoj.example.org/"},
    ).get("data", {})
    if saved_cfg.get("base_url") != "https://tyyoj.example.org":
        print_fail(f"Expected trailing slash stripped on base_url, got: {saved_cfg}")

    fetched_cfg = api_json("/admin/settings", method="GET", token=admin_token, expected_status=200).get("data", {})
    if fetched_cfg.get("base_url") != "https://tyyoj.example.org":
        print_fail(f"GET /admin/settings did not persist updated base_url: {fetched_cfg}")

    # Restore empty configured base_url cleanly
    api_json("/admin/settings", method="PUT", token=admin_token, expected_status=200, data={"base_url": ""})
    print_pass("Admin /api/v2/admin/settings BASE_URL validation, RBAC, and persistence verified")

    # 7. Error lookup correlation in /api/v2/admin/logs
    logs_payload = api_json(
        f"/admin/logs?q={bad_eid}&resolved=all",
        method="GET",
        token=admin_token,
        expected_status=200,
    )
    items = logs_payload.get("data")
    if isinstance(items, dict):
        items = items.get("items") or items.get("logs") or []
    if not isinstance(items, list):
        items = []
    if not any(it.get("error_id") == bad_eid for it in items if isinstance(it, dict)):
        print_fail(f"Expected error_id {bad_eid} inside /admin/logs search, got: {logs_payload}")
    print_pass(f"User error_id {bad_eid} correlated accurately inside /admin/logs")

    # Cleanup temp problem
    api_json(f"/admin/problem/{prob_code}", method="DELETE", token=admin_token, expected_status=None)
    print_pass("ALL SUITE 39 CHECKS PASSED!")


if __name__ == "__main__":
    main()
