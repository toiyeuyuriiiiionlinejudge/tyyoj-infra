#!/usr/bin/env python3
"""
TYYOJ Verification Suite #25:
1:1 WebP User Avatar Processing Pipeline, Crop/Serving Headers & XSS/CSP Hardening.
"""

import glob
import os
import re
import struct
import time
import zlib

from test_common import (
    ROOT_DIR,
    api_json,
    http_raw,
    login,
    post_multipart,
    print_fail,
    print_pass,
    register_temp_user,
)


def make_png(width: int, height: int, rgba: tuple[int, int, int, int] = (225, 29, 72, 255)) -> bytes:
    """Builds a valid RGBA PNG byte buffer purely with standard-library `zlib`."""
    row = b"\x00" + bytes(rgba) * width
    raw = row * height
    compressed = zlib.compress(raw, level=1)

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", compressed) + chunk(b"IEND", b"")


def parse_webp_dimensions(data: bytes) -> tuple[int, int]:
    """Parses `(width, height)` from a RIFF WEBP VP8/VP8L/VP8X bitstream."""
    if len(data) < 28 or data[0:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise ValueError("Not a valid RIFF WEBP container")
    fourcc = data[12:16]
    if fourcc == b"VP8 ":
        w = int.from_bytes(data[26:28], "little") & 0x3FFF
        h = int.from_bytes(data[28:30], "little") & 0x3FFF
        return w, h
    if fourcc == b"VP8L":
        bits = int.from_bytes(data[21:25], "little")
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    if fourcc == b"VP8X" and len(data) >= 30:
        w = int.from_bytes(data[24:27] + b"\x00", "little") + 1
        h = int.from_bytes(data[27:30] + b"\x00", "little") + 1
        return w, h
    raise ValueError(f"Unsupported WebP chunk: {fourcc!r}")


def main() -> None:
    print("==========================================================")
    print("  TYYOJ 1:1 WebP Avatar & Strict CSP/XSS Suite (Port 7729) ")
    print("==========================================================")

    suffix = str(int(time.time()) % 100000)
    uname = f"avatar_u_{suffix}"
    pwd = f"AvtPass!{suffix}Aa"
    register_temp_user(uname, pwd, email=f"{uname}@tyyoj.org")
    tok = login(uname, pwd)

    # 1. Unauthenticated upload rejected
    post_multipart(
        "/user/settings/avatar",
        files=[("avatar", "unauth.png", "image/png", make_png(64, 64))],
        token=None,
        expected_status=401,
    )
    print_pass("Unauthenticated POST /api/v2/user/settings/avatar rejected with 401")

    # 2. Large rectangular image (1200x800 PNG) -> centered 1:1 512x512 WebP
    big_png = make_png(1200, 800)
    up_big = post_multipart(
        "/user/settings/avatar",
        files=[("avatar", "banner.png", "image/png", big_png)],
        token=tok,
        expected_status=200,
    )
    big_url = up_big.get("avatar_url", "")
    if (
        up_big.get("format") != "webp"
        or up_big.get("width") != 512
        or up_big.get("height") != 512
        or not re.fullmatch(r"/avatars/[0-9a-f]{64}\.webp", big_url)
    ):
        print_fail(f"Unexpected 1200x800 avatar result: {up_big}")

    st, hdrs, webp_bytes = http_raw("GET", big_url)
    hdrs_low = {k.lower(): v for k, v in hdrs.items()}
    if st != 200:
        print_fail(f"Failed to fetch avatar {big_url}: HTTP {st}")
    if "image/webp" not in hdrs_low.get("content-type", "") or hdrs_low.get("x-content-type-options") != "nosniff":
        print_fail(f"Insecure avatar response headers: {hdrs_low}")
    w, h = parse_webp_dimensions(webp_bytes)
    if (w, h) != (512, 512):
        print_fail(f"Expected 512x512 WebP bitstream, got {w}x{h}")
    print_pass(f"1200x800 PNG compressed cleanly to {w}x{h} WebP ({len(webp_bytes)} bytes) at {big_url}")

    # 3. Verify avatar_url propagation across user and submission endpoints
    me = api_json("/auth/me", token=tok, expected_status=200).get("data", {})
    pub = api_json(f"/user/{uname}", token=tok, expected_status=200).get("data", {})
    ranks = api_json(f"/rankings?search={uname}", expected_status=200).get("data", [])
    subs = api_json("/submissions?limit=5", expected_status=200).get("data", [])
    if me.get("avatar_url") != big_url or pub.get("avatar_url") != big_url:
        print_fail(f"avatar_url missing from /auth/me or /user/{uname}")
    if not any(u.get("username") == uname and u.get("avatar_url") == big_url for u in ranks):
        print_fail(f"avatar_url missing in /api/v2/rankings for {uname}: {ranks}")
    if subs and "avatar_url" not in subs[0]:
        print_fail(f"avatar_url key missing from /api/v2/submissions items: {subs[0]}")
    print_pass("avatar_url exposed accurately across /auth/me, /user/:username, /rankings, and /submissions")

    # 3b. Explicit crop coordinates (crop_x=100, crop_y=50, crop_size=300 on 800x400 PNG) -> exact 300x300 WebP
    crop_png = make_png(800, 400, (59, 130, 246, 255))
    up_crop = post_multipart(
        "/user/settings/avatar",
        fields=[("crop_x", "100"), ("crop_y", "50"), ("crop_size", "300")],
        files=[("avatar", "crop.png", "image/png", crop_png)],
        token=tok,
        expected_status=200,
    )
    crop_url = up_crop.get("avatar_url", "")
    st_crop, _, crop_bytes = http_raw("GET", crop_url)
    st_big_old, _, _ = http_raw("GET", big_url)
    if (
        up_crop.get("width") != 300
        or up_crop.get("height") != 300
        or st_crop != 200
        or parse_webp_dimensions(crop_bytes) != (300, 300)
        or st_big_old != 404
    ):
        print_fail(f"Explicit square crop failed: res={up_crop}, st={st_crop}, old_evicted={st_big_old}")
    print_pass("Explicit square crop coordinates (300x300) processed cleanly and evicted previous WebP")

    # 4. Smaller image (300x200) crops without upscaling -> 200x200 WebP, old file deleted
    small_png = make_png(300, 200, (16, 185, 129, 255))
    up_small = post_multipart(
        "/user/settings/avatar",
        files=[("avatar", "small.png", "image/png", small_png)],
        token=tok,
        expected_status=200,
    )
    small_url = up_small.get("avatar_url", "")
    if up_small.get("width") != 200 or up_small.get("height") != 200 or small_url == crop_url:
        print_fail(f"Expected 200x200 WebP without upscaling: {up_small}")
    st_small, _, small_bytes = http_raw("GET", small_url)
    st_old, _, _ = http_raw("GET", crop_url)
    if st_small != 200 or parse_webp_dimensions(small_bytes) != (200, 200) or st_old != 404:
        print_fail(f"Replacement verification failed: small={st_small}, old={st_old}")
    print_pass("300x200 PNG cropped to 200x200 WebP without upscaling and evicted prior file")

    # 5. Reject SVG / HTML polyglot + path traversal
    svg_poly = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
    post_multipart(
        "/user/settings/avatar",
        files=[("avatar", "evil.png", "image/png", svg_poly)],
        token=tok,
        expected_status=400,
    )
    for bad_path in ["/avatars/not-valid-hex.webp", "/avatars/..%2f..%2fetc%2fpasswd.webp"]:
        bst, _, _ = http_raw("GET", bad_path)
        if bst not in (400, 404):
            print_fail(f"Unexpected status {bst} for malformed avatar path {bad_path}")
    print_pass("Rejected SVG/HTML polyglots (400) and invalid avatar filenames/traversal")

    # 6. Delete avatar restores empty avatar_url and removes file
    api_json("/user/settings/avatar", method="DELETE", token=tok, expected_status=200)
    me_after = api_json("/auth/me", token=tok, expected_status=200).get("data", {})
    st_deleted, _, _ = http_raw("GET", small_url)
    if me_after.get("avatar_url") != "" or st_deleted != 404:
        print_fail(f"DELETE avatar failed: me={me_after.get('avatar_url')}, st={st_deleted}")
    print_pass("DELETE /api/v2/user/settings/avatar cleared DB state and removed WebP asset")

    # 7. Strict Nginx CSP (no 'unsafe-inline' in script-src), externalized scripts & sandbox
    for page_path in ["/", "/docs/"]:
        st_p, h_p, b_p = http_raw("GET", page_path)
        if st_p != 200:
            print_fail(f"GET {page_path} returned {st_p}")
        hl = {k.lower(): v for k, v in h_p.items()}
        csp = hl.get("content-security-policy", "")
        script_dir = ""
        for part in csp.split(";"):
            p = part.strip()
            if p.startswith("script-src"):
                script_dir = p
        if "'self'" not in script_dir or "'unsafe-inline'" in script_dir or "frame-ancestors 'self'" not in csp:
            print_fail(f"Weak CSP on {page_path}: {csp}")
        if hl.get("x-content-type-options") != "nosniff":
            print_fail(f"Missing nosniff on {page_path}")
        html_txt = b_p.decode("utf-8", errors="replace")
        if re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html_txt, flags=re.IGNORECASE):
            print_fail(f"Inline <script> remains in {page_path}!")

    for ext_js in ["/theme-init.js", "/docs/docsify-init.js", "/custom-script-sandbox.html", "/custom-script-sandbox.js"]:
        est, _, _ = http_raw("GET", ext_js)
        if est != 200:
            print_fail(f"Missing externalized script asset {ext_js}: HTTP {est}")

    js_bundles = glob.glob(os.path.join(ROOT_DIR, "tyyoj-frontend/dist/assets/*.js"))
    bundle_text = "".join(open(p, encoding="utf-8", errors="ignore").read() for p in js_bundles)
    for marker in ["allow-scripts", "custom-script-sandbox.html", "/api/v2/user/settings/avatar", "DOMPurify"]:
        if marker not in bundle_text:
            print_fail(f"Production bundle missing XSS/Avatar defense marker: {marker}")
    print_pass("Strict CSP (script-src 'self'), externalized scripts, sandbox iframe & DOMPurify verified")

    print("\n==========================================================")
    print("  ALL AVATAR & XSS HARDENING TESTS PASSED ON PORT 7729!   ")
    print("==========================================================")


if __name__ == "__main__":
    main()
