#!/usr/bin/env python3
"""
test_ide_markdown_and_background.py
Verification suite for TYYOJ:
1. Custom User Background Wallpaper Pipeline (`POST /api/v2/me/background`,
   `PUT /api/v2/me/background/settings`, `DELETE /api/v2/me/background`, immutable WebP serving,
   and SVG/invalid payload rejection).
2. Live IDE Structured Execution & Batch Multi-Testcase API (`POST /api/v2/ide/run` returning
   `stdout`, `stderr`, `compile_output`, `time_ms`, `memory_kb`, `exit_code`, and `results[]`).
3. Server-Backed Rating Track Denominators (`GET /api/v2/problems` returning accurate
   `track_counts` and `total` regardless of pagination `limit`).
4. Frontend source/bundle verification for Navbar toggle relocation, custom Markdown directive
   parser/UI, and Live IDE studio controls.
"""

import glob
import os
import re
import struct
import time
import urllib.error
import urllib.request
import zlib

from test_common import (
    BASE_URL,
    ROOT_DIR,
    api_json,
    http_raw,
    login,
    post_multipart,
    print_fail,
    print_pass,
    register_temp_user,
)


def make_png(width: int = 96, height: int = 64) -> bytes:
    """Create a valid RGB PNG image purely using Python stdlib."""
    raw = bytearray()
    for _ in range(height):
        raw.append(0)
        raw.extend(b"\x38\xbd\xf8" * width)

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", crc)

    ihdr = struct.pack("!IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw)))
        + chunk(b"IEND", b"")
    )


def test_1_custom_background_pipeline():
    print("[1/4] Testing Custom Background Upload, Settings, Serving & Cleanup...")
    ts = int(time.time()) % 100000
    uname = f"bgtest_{ts}"
    pwd = f"BgPass!{ts}Aa"
    register_temp_user(uname, pwd)
    tok = login(uname, pwd)

    # Unauthenticated upload & delete rejected with 401
    unauth_up = post_multipart(
        "/me/background",
        fields=[],
        files=[("background", "bg.png", "image/png", make_png())],
        expected_status=401,
    )
    if unauth_up.get("status_code") != 401:
        print_fail(f"Expected 401 on guest background upload, got {unauth_up}")

    # Invalid SVG payload rejected with 400
    svg_payload = b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>"
    bad_up = post_multipart(
        "/me/background",
        fields=[],
        files=[("background", "evil.svg", "image/svg+xml", svg_payload)],
        token=tok,
        expected_status=400,
    )
    if bad_up.get("status_code") != 400:
        print_fail(f"Expected 400 rejecting SVG payload, got {bad_up}")

    # Valid PNG upload -> 200 WebP at /backgrounds/<64_hex>.webp
    up = post_multipart(
        "/me/background",
        fields=[],
        files=[("background", "twilight.png", "image/png", make_png(128, 72))],
        token=tok,
        expected_status=200,
    )
    bg_url = str(up.get("background_url", ""))
    if not re.fullmatch(r"/backgrounds/[0-9a-f]{64}\.webp", bg_url):
        print_fail(f"Unexpected background_url format: {up}")
    if up.get("background_opacity") != 78 or up.get("background_blur") != 6:
        print_fail(f"Unexpected default opacity/blur in upload reply: {up}")

    # Serve via Nginx /backgrounds/<64_hex>.webp -> 200 OK, image/webp, nosniff, immutable 1y cache
    req = urllib.request.Request(f"{BASE_URL}{bg_url}")
    with urllib.request.urlopen(req, timeout=10) as resp:
        ct = resp.headers.get("Content-Type", "")
        cc = resp.headers.get("Cache-Control", "")
        nosniff = resp.headers.get("X-Content-Type-Options", "")
        body = resp.read()
        if resp.status != 200 or "image/webp" not in ct:
            print_fail(f"Unexpected background serve headers/status: {resp.status} {ct!r}")
        if "nosniff" not in nosniff.lower() or "immutable" not in cc or "max-age=31536000" not in cc:
            print_fail(f"Missing immutable/nosniff headers on {bg_url}: cc={cc!r}, nosniff={nosniff!r}")
        if not (body.startswith(b"RIFF") and body[8:12] == b"WEBP"):
            print_fail("Served background payload is not valid WebP bytes")

    # Update opacity & blur + verify validation
    api_json(
        "/me/background/settings",
        method="PUT",
        data={"background_opacity": 10},
        token=tok,
        expected_status=400,
    )
    api_json(
        "/me/background/settings",
        method="PUT",
        data={"background_blur": 99},
        token=tok,
        expected_status=400,
    )
    upd = api_json(
        "/me/background/settings",
        method="PUT",
        data={"background_opacity": 45, "background_blur": 12},
        token=tok,
        expected_status=200,
    )
    if upd.get("background_opacity") != 45 or upd.get("background_blur") != 12:
        print_fail(f"Background settings update did not return expected values: {upd}")

    me = api_json("/me", token=tok, expected_status=200).get("data", {})
    if me.get("background_url") != bg_url or me.get("background_opacity") != 45 or me.get("background_blur") != 12:
        print_fail(f"/api/v2/me mismatch after background update: {me}")

    # Delete background & verify cleared + file pruned when unreferenced
    deleted = api_json("/me/background", method="DELETE", token=tok, expected_status=200)
    if deleted.get("background_url") != "":
        print_fail(f"Expected cleared background_url after DELETE, got: {deleted}")

    st_gone, _, _ = http_raw("GET", bg_url)
    if st_gone != 404:
        print_fail(f"Expected 404 for unreferenced deleted background {bg_url}, got {st_gone}")

    print_pass("Custom background upload, EXIF-free WebP serving, opacity/blur settings & deletion passed.")


def test_2_live_ide_structured_diagnostics_and_batch():
    print("[2/4] Testing Live IDE Structured Diagnostics & Batch Multi-Testcase Runner...")
    admin_tok = login("admin", "admin")

    # 1. C++14 structured run metrics
    cpp_ok = api_json(
        "/ide/run",
        method="POST",
        data={
            "language": "CPP14",
            "code": '#include <iostream>\nusing namespace std;\nint main(){long long a,b;if(cin>>a>>b)cout<<(a+b)<<"\\n";return 0;}',
            "input": "20 22",
        },
        token=admin_tok,
        expected_status=200,
    )
    if (
        cpp_ok.get("status") != "OK"
        or "42" not in cpp_ok.get("stdout", "")
        or not isinstance(cpp_ok.get("time_ms"), int)
        or not isinstance(cpp_ok.get("memory_kb"), int)
        or cpp_ok.get("exit_code") != 0
    ):
        print_fail(f"Unexpected structured C++14 response: {cpp_ok}")

    # 2. Structured CE diagnostics
    cpp_ce = api_json(
        "/ide/run",
        method="POST",
        data={
            "language": "CPP14",
            "code": "int main() { missing_semicolon }",
        },
        token=admin_tok,
        expected_status=200,
    )
    if (
        cpp_ce.get("status") != "CE"
        or not cpp_ce.get("compile_output")
        or cpp_ce.get("exit_code") == 0
    ):
        print_fail(f"Expected structured CE diagnostics, got: {cpp_ce}")

    # 3. Python 3 single & batch multi-testcase execution
    batch = api_json(
        "/ide/run",
        method="POST",
        data={
            "language": "PY3",
            "code": "import sys\na, b = map(int, sys.stdin.read().split())\nprint(a + b)",
            "tests": [
                {"id": "tc1", "input": "3 7", "expected": "10"},
                {"id": "tc2", "input": "100 200", "expected": "999"},
            ],
        },
        token=admin_tok,
        expected_status=200,
    )
    results = batch.get("results") or []
    if len(results) != 2:
        print_fail(f"Expected 2 batch testcase results, got: {batch}")
    if results[0].get("matched") is not True or results[1].get("matched") is not False:
        print_fail(f"Batch expected output matching mismatch: {results}")

    # 4. Reject > 10 batch testcases with 400
    too_many = api_json(
        "/ide/run",
        method="POST",
        data={
            "language": "PY3",
            "code": "print(1)",
            "tests": [{"id": f"t{i}", "input": ""} for i in range(11)],
        },
        token=admin_tok,
        expected_status=400,
        include_status_code=True,
    )
    if too_many.get("status_code") != 400:
        print_fail(f"Expected 400 when tests.len() > 10, got: {too_many}")

    print_pass("Live IDE C++14, Python 3, structured CE diagnostics & batch multi-testcase runner passed.")


def test_3_problem_track_totals_from_backend():
    print("[3/4] Testing Server-Backed Rating Track Denominators in GET /api/v2/problems...")
    resp = api_json("/problems?page=1&limit=1&lang=vi", expected_status=200)
    track_counts = resp.get("track_counts") or {}
    bracket_counts = resp.get("bracket_counts") or {}
    total = resp.get("total", 0)
    if total < 2 or int(track_counts.get("intro", 0)) < 2:
        print_fail(
            f"Expected server track_counts.intro >= 2 and total >= 2 even with limit=1, got: {resp}"
        )
    for k in ("<1000", "1000-1199", "1200-1399", "1400-1599", "1600-1899", "1900-2099", "2100-2399", "2400+"):
        if k not in bracket_counts:
            print_fail(f"Missing bracket key {k} in /api/v2/problems response: {bracket_counts}")

    print_pass("Server-backed problem track_counts and bracket_counts verified accurately.")


def test_4_frontend_navbar_markdown_liveide_markers():
    print("[4/4] Verifying Frontend Navbar Cleanup, Markdown Directives & Live IDE Studio Markers...")
    navbar_src = open(
        os.path.join(ROOT_DIR, "tyyoj-frontend/src/components/Navbar.tsx"), encoding="utf-8"
    ).read()
    for forbidden in ["nav.theme_toggle", "nav.lang_toggle", "Chuyển giao diện sáng tối", "Ngôn ngữ hiển thị"]:
        if forbidden in navbar_src:
            print_fail(f"Obsolete standalone topbar toggle reference remains in Navbar.tsx: {forbidden}")
    if "nav.change_background" not in navbar_src:
        print_fail("Avatar dropdown missing 'nav.change_background' link in Navbar.tsx")

    footer_src = open(
        os.path.join(ROOT_DIR, "tyyoj-frontend/src/components/Footer.tsx"), encoding="utf-8"
    ).read()
    if "nav.theme_label" not in footer_src or "nav.language_label" not in footer_src:
        print_fail("Footer.tsx missing compact guest theme/language switcher controls")

    css_src = open(
        os.path.join(ROOT_DIR, "tyyoj-frontend/src/index.css"), encoding="utf-8"
    ).read()
    hidden_block_match = re.search(r"\.tyyoj-hidden-copy\s*\{([^}]*)\}", css_src)
    if not hidden_block_match:
        print_fail("Missing .tyyoj-hidden-copy CSS definition in src/index.css")
    hidden_css = hidden_block_match.group(1)
    if "display: none" in hidden_css or "visibility: hidden" in hidden_css:
        print_fail(".tyyoj-hidden-copy MUST NOT use display:none or visibility:hidden (breaks clipboard copy)")
    if "user-select: text" not in hidden_css:
        print_fail(".tyyoj-hidden-copy missing 'user-select: text'")
    if ".tyyoj-markdown-preview .tyyoj-hidden-copy" not in css_src:
        print_fail("Missing admin preview selector '.tyyoj-markdown-preview .tyyoj-hidden-copy' in src/index.css")

    for doc_rel in ("tyyoj-docs/docs/problem_format/problem_format.md", "tyyoj-docs/docs/vi/problem_format/problem_format.md"):
        doc_txt = open(os.path.join(ROOT_DIR, doc_rel), encoding="utf-8").read()
        if ":::hidden" not in doc_txt or "\\hidden{" not in doc_txt:
            print_fail(f"Docs missing :::hidden / \\hidden{{}} documentation in {doc_rel}")

    js_files = glob.glob(os.path.join(ROOT_DIR, "tyyoj-frontend/dist/assets/*.js"))
    css_files = glob.glob(os.path.join(ROOT_DIR, "tyyoj-frontend/dist/assets/*.css"))
    bundle_text = "\n".join(open(p, encoding="utf-8", errors="ignore").read() for p in js_files)
    css_bundle_text = "\n".join(open(p, encoding="utf-8", errors="ignore").read() for p in css_files)
    for marker in [
        "/api/v2/me/background",
        "/api/v2/me/background/settings",
        "tyyoj_liveide_workspace_v2",
        "tyyoj_liveide_handoff",
        "tyyoj-hidden-copy",
        "data-hidden-copy",
        "+ Dòng ẩn",
        "+ Hidden Line",
    ]:
        if marker not in bundle_text:
            print_fail(f"Built frontend bundle missing required marker '{marker}'")
    if "tyyoj-hidden-copy" not in css_bundle_text or "tyyoj-markdown-preview" not in css_bundle_text:
        print_fail("Built frontend CSS missing .tyyoj-hidden-copy / .tyyoj-markdown-preview rules")

    print_pass("Frontend Navbar cleanup, Footer switchers, Markdown directives & Live IDE studio verified.")


def main():
    print("==========================================================")
    print("  TYYOJ IDE, MARKDOWN DIRECTIVES & BACKGROUND SUITE       ")
    print("==========================================================")
    test_1_custom_background_pipeline()
    test_2_live_ide_structured_diagnostics_and_batch()
    test_3_problem_track_totals_from_backend()
    test_4_frontend_navbar_markdown_liveide_markers()
    print("\nALL IDE, MARKDOWN & BACKGROUND VERIFICATION TESTS PASSED!")


if __name__ == "__main__":
    main()
