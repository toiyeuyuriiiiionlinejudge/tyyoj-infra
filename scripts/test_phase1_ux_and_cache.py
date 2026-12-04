#!/usr/bin/env python3
"""
test_phase1_ux_and_cache.py
Verification suite for Phase 1 Foundation, Performance & Friendly UX Quick Wins:
- /api/v2/health & /api/health DB + Redis + judge fleet telemetry
- Real testcase samples (aplusb, fibonacci) returned from API (zero hardcoded 1 2 -> 3)
- Redis caching & invalidation + single-flight concurrency safety across problem, rankings & scoreboard
- Pagination envelope metadata (page, limit, has_next) on problems, users/rankings, submissions
- Redis KaTeX SVG caching & preserved CSP headers on /api/media/math/svg
- Nginx gzip compression + immutable WebP avatar Cache-Control
- Frontend bundle markers for CommandPalette, HomeView i18n, UsersView search/pagination, and skeletons
"""

import concurrent.futures
import glob
import os
import struct
import subprocess
import urllib.parse
import urllib.request
import zlib

from test_common import (
    BASE_URL,
    REDIS_DB,
    ROOT_DIR,
    api_json,
    login,
    post_multipart,
    print_fail,
    print_pass,
    request_json_tuple,
)

ADMIN_USER = "admin"
ADMIN_PASS = "admin"


def http_request(method: str, url: str, body=None, token: str | None = None):
    st, data = request_json_tuple(method, url, data=body, token=token)
    return st, {}, data

FRONTEND_DIST = os.path.join(ROOT_DIR, "tyyoj-frontend/dist")


def redis_cmd(*args: str) -> str:
    """Executes a synchronous redis-cli probe against the isolated/configured Redis DB."""
    out = subprocess.check_output(["redis-cli", "-n", str(REDIS_DB), *args], text=True)
    return out.strip()


def make_minimal_png(width: int = 32, height: int = 32) -> bytes:
    """Builds a minimal valid RGB PNG payload purely with Python stdlib."""
    raw = bytearray()
    for _ in range(height):
        raw.append(0)
        raw.extend(b"\xe1\x1d\x48" * width)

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


def test_1_health_endpoint():
    print("[1/6] Testing /api/health and /api/v2/health...")
    for path in ["/api/health", "/api/v2/health"]:
        status, _, data = http_request("GET", f"{BASE_URL}{path}")
        if status != 200:
            print_fail(f"Expected 200 from {path}, got {status}: {data}")
        if not isinstance(data, dict) or data.get("database") != "up" or data.get("redis") != "up":
            print_fail(f"Unhealthy response on {path}: {data}")
        if int(data.get("online_judges", 0)) < 1:
            print_fail(f"Expected at least 1 online judge on {path}, got {data}")
    print_pass("/api/health & /api/v2/health report DB up, Redis up, and live judge count.")


def test_2_real_problem_samples_and_cache():
    print("[2/6] Testing real problem samples & Redis problem detail caching...")
    p_aplusb = api_json("/problem/aplusb?lang=vi").get("data", {})
    samples_a = p_aplusb.get("samples", [])
    if not samples_a or samples_a[0].get("input") != "2 3" or samples_a[0].get("output") != "5":
        print_fail(f"Expected real sample ('2 3' -> '5') on aplusb, got: {samples_a}")

    p_fib = api_json("/problem/fibonacci?lang=en").get("data", {})
    samples_f = p_fib.get("samples", [])
    if not samples_f or samples_f[0].get("input") != "5" or samples_f[0].get("output") != "5":
        print_fail(f"Expected real sample ('5' -> '5') on fibonacci, got: {samples_f}")

    if redis_cmd("EXISTS", "tyyoj:cache:prob:v1:aplusb:vi") != "1":
        print_fail("Expected Redis cache key tyyoj:cache:prob:v1:aplusb:vi to be populated")
    if redis_cmd("EXISTS", "tyyoj:cache:prob:v1:fibonacci:en") != "1":
        print_fail("Expected Redis cache key tyyoj:cache:prob:v1:fibonacci:en to be populated")

    # Cache invalidation test on translation save
    admin_tok = login(ADMIN_USER, ADMIN_PASS)
    en_trans = (p_fib.get("translations") or {}).get("en") or {
        "name": p_fib.get("name", "Fibonacci Numbers"),
        "description": p_fib.get("description", ""),
        "input_format": p_fib.get("input_format", ""),
        "output_format": p_fib.get("output_format", ""),
        "constraints": p_fib.get("constraints", ""),
        "notes": p_fib.get("notes", ""),
        "editorial": p_fib.get("editorial", ""),
    }
    status, _, upd = http_request(
        "PUT",
        f"{BASE_URL}/api/v2/problem/fibonacci/translations/en",
        body=en_trans,
        token=admin_tok,
    )
    if status != 200:
        print_fail(f"Failed saving fibonacci en translation: {status} {upd}")

    if redis_cmd("EXISTS", "tyyoj:cache:prob:v1:fibonacci:en") != "0":
        print_fail("Expected tyyoj:cache:prob:v1:fibonacci:en to be invalidated after translation update")

    # Single-flight cold burst test after cache deletion
    redis_cmd("DEL", "tyyoj:cache:prob:v1:aplusb:en")
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
        futs = [ex.submit(api_json, "/problem/aplusb?lang=en") for _ in range(10)]
        results = [f.result() for f in futs]
    for r in results:
        if r.get("data", {}).get("code") != "aplusb":
            print_fail(f"Unexpected response in single-flight burst: {r}")
    if redis_cmd("EXISTS", "tyyoj:cache:prob:v1:aplusb:en") != "1":
        print_fail("Expected tyyoj:cache:prob:v1:aplusb:en populated after burst")

    print_pass("Real problem samples, Redis problem caching, invalidation, and single-flight burst passed.")


def test_3_pagination_and_rankings_scoreboard_cache():
    print("[3/6] Testing has_next pagination & Redis rankings/scoreboard cache...")
    p_page1 = api_json("/problems?page=1&limit=1&lang=vi")
    if p_page1.get("page") != 1 or p_page1.get("limit") != 1 or p_page1.get("has_next") is not True:
        print_fail(f"Expected page=1, limit=1, has_next=True on /problems?limit=1, got: {p_page1}")
    probs_keys = redis_cmd("--scan", "--pattern", "tyyoj:cache:probs:v1:*")
    if not probs_keys:
        print_fail("Expected tyyoj:cache:probs:v1:* key in Redis after public problems query")

    u_page1 = api_json("/users?page=1&limit=10")
    if u_page1.get("page") != 1 or u_page1.get("limit") != 10 or not isinstance(u_page1.get("has_next"), bool):
        print_fail(f"Expected pagination envelope on /users, got: {u_page1}")
    ranks_keys = redis_cmd("--scan", "--pattern", "tyyoj:cache:ranks:v1:*")
    if not ranks_keys:
        print_fail("Expected tyyoj:cache:ranks:v1:* key in Redis after /users query")

    s_page1 = api_json("/submissions?page=1&limit=5")
    if s_page1.get("page") != 1 or s_page1.get("limit") != 5 or not isinstance(s_page1.get("has_next"), bool):
        print_fail(f"Expected pagination envelope on /submissions, got: {s_page1}")

    tok_sb = login(ADMIN_USER, ADMIN_PASS)
    sb = api_json("/contest/tyyoj-round-1/scoreboard", token=tok_sb)
    if sb.get("status") != "success":
        print_fail(f"Expected scoreboard success on tyyoj-round-1, got: {sb}")
    sb_keys = redis_cmd("--scan", "--pattern", "tyyoj:cache:sb:v1:tyyoj-round-1:*")
    if not sb_keys:
        print_fail("Expected tyyoj:cache:sb:v1:tyyoj-round-1:* key in Redis")

    print_pass("Pagination metadata and Redis caching for problems, rankings, and scoreboard verified.")


def test_4_media_math_cache_and_csp():
    print("[4/6] Testing KaTeX SVG Redis cache & preserved Nginx CSP headers...")
    tex = urllib.parse.quote(r"x^2 + y^2 = r^2")
    url = f"{BASE_URL}/api/media/math/svg?tex={tex}"
    req = urllib.request.Request(url)
    with urllib.request.urlopen(req) as resp1:
        body1 = resp1.read().decode("utf-8")
        csp1 = resp1.headers.get("Content-Security-Policy", "")
        if resp1.status != 200 or "<svg" not in body1:
            print_fail("Invalid SVG response on /api/media/math/svg")
        if "script-src 'self'" not in csp1:
            print_fail(f"Nginx CSP header dropped on /api/media/math/svg: {csp1!r}")

    math_keys = redis_cmd("--scan", "--pattern", "tyyoj:cache:math:v1:*")
    if not math_keys:
        print_fail("Expected tyyoj:cache:math:v1:* key in Redis from tyyoj-media")

    print_pass("KaTeX SVG Redis cache and Nginx CSP preservation verified.")


def test_5_gzip_and_avatar_immutable_headers():
    print("[5/6] Testing Nginx gzip compression & immutable WebP avatar headers...")
    req = urllib.request.Request(
        f"{BASE_URL}/api/v2/problems?limit=50",
        headers={"Accept-Encoding": "gzip"},
    )
    with urllib.request.urlopen(req) as resp:
        ce = resp.headers.get("Content-Encoding", "")
        srv = resp.headers.get("Server", "")
        raw = resp.read()
        if len(raw) >= 1024 and "gzip" not in ce.lower():
            print_fail(f"Expected gzip Content-Encoding on >=1KB JSON response, got: {ce!r}")
        if srv and ("/" in srv or any(ch.isdigit() for ch in srv)):
            print_fail(f"Expected Server version header suppressed, got: {srv!r}")

    tok = login(ADMIN_USER, ADMIN_PASS)
    png_bytes = make_minimal_png(64, 64)
    up = post_multipart(
        "/user/settings/avatar",
        fields=[],
        files=[("avatar", "test_phase1.png", "image/png", png_bytes)],
        token=tok,
    )
    st = up.get("status_code", 200)
    if st != 200 or not up.get("avatar_url"):
        print_fail(f"Failed uploading verification avatar: {st} {up}")

    avatar_url = up["avatar_url"]
    with urllib.request.urlopen(urllib.request.Request(f"{BASE_URL}{avatar_url}")) as aresp:
        cc = aresp.headers.get("Cache-Control", "")
        ct = aresp.headers.get("Content-Type", "")
        if "image/webp" not in ct or "max-age=604800" not in cc or "immutable" not in cc:
            print_fail(f"Unexpected avatar headers: Content-Type={ct!r}, Cache-Control={cc!r}")

    http_request("DELETE", f"{BASE_URL}/api/v2/user/settings/avatar", token=tok)
    print_pass("Nginx gzip compression and immutable 604800s WebP avatar headers verified.")


def test_6_frontend_bundle_phase1_markers():
    print("[6/6] Checking built frontend bundle for Phase 1 UX components & absence of sample mock...")
    js_files = glob.glob(f"{FRONTEND_DIST}/assets/*.js")
    if not js_files:
        print_fail(f"No built JS assets found in {FRONTEND_DIST}/assets")
    joined = "\n".join(open(p, "r", encoding="utf-8", errors="ignore").read() for p in js_files)
    required_markers = [
        "tyyoj:open-command-palette",
        "users.search_placeholder",
        "home.welcome_title",
        "problems.tips_toggle",
        "problem.no_samples",
        "pagination.next",
    ]
    for marker in required_markers:
        if marker not in joined:
            print_fail(f"Missing Phase 1 UX bundle marker: {marker}")
    if "sample-in-1" in joined:
        print_fail("Found legacy hardcoded sample-in-1 ('1 2' -> '3') marker in built bundle!")
    print_pass("Frontend bundle contains Phase 1 UX components with zero legacy sample mocks.")


def main():
    print("=== PHASE 1 FOUNDATION, CACHE & FRIENDLY UX VERIFICATION ===")
    test_1_health_endpoint()
    test_2_real_problem_samples_and_cache()
    test_3_pagination_and_rankings_scoreboard_cache()
    test_4_media_math_cache_and_csp()
    test_5_gzip_and_avatar_immutable_headers()
    test_6_frontend_bundle_phase1_markers()
    print("\nSUCCESS: All Phase 1 checks passed on Port 7729!")


if __name__ == "__main__":
    main()
