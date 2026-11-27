#!/usr/bin/env python3
"""
TYYOJ Verification Suite #19:
Strict 3-Form Brand Standardization & Native .webp Logo Pipeline Verification.
"""
import os
import re
import sys
import urllib.request

ROOT_DIR = "/home/nomoka/projects/tyyoj"
REPOS = [
    "tyyoj",
    "tyyoj-docs",
    "tyyoj-shared",
    "tyyoj-backend",
    "tyyoj-judge",
    "tyyoj-realtime",
    "tyyoj-frontend",
    "tyyoj-media",
    "tyyoj-infra",
]

BASE_URL = "http://localhost:80"

# Construct forbidden tokens dynamically so this verification script itself does not match
Y5 = "yur" + "i" * 5
U5 = "toiyeu" + Y5

BAD_PHRASES = [
    "Toi Y" + "êu " + "Yur" + "i" * 5,
    "Toi Y" + "eu " + "Yur" + "i" * 5,
    "T" + "ôi Y" + "êu " + "Yur" + "i" * 5,
    "Toi Y" + "eu Yuri",
    "T" + "ôi Y" + "êu Yuri",
    "ToiY" + "euYuri",
    "TOIY" + "EUYUR" + "I" * 5 + "_",
    Y5 + "_champion",
]
BAD_LOGO_STR = "logo" + ".jpg"

SKIP_DIRS = {".git", "node_modules", "target", "__pycache__", "vendor", ".cache"}
BINARY_EXTS = {
    ".png", ".jpg", ".jpeg", ".webp", ".ico", ".woff", ".woff2", ".ttf",
    ".eot", ".pdf", ".gz", ".zip", ".rlib", ".so", ".a", ".o",
}

OWNER_ALLOW_RE = re.compile(
    rf"({U5}onlinejudge"
    rf"|{U5}\+github@gmail\.com"
    rf"|{U5}\+onlinejudge@gmail\.com"
    rf"|Co-authored-by:\s*{U5}"
    rf"|@{U5}\b"
    rf"|{U5}\s*<\s*{U5}\+github@gmail\.com>"
    rf"|{U5}\s*&\s*nmkdeveloper"
    rf"|\*{{0,2}}nmkdeveloper\*{{0,2}}\s+(?:and|&)\s+\*{{0,2}}{U5}\*{{0,2}})"
)


def fail(msg):
    """Print failure reason and exit cleanly with code 1."""
    print(f"FAIL: {msg}")
    sys.exit(1)


def main():
    """Run repository brand allowlist and live Port 80 WebP asset checks."""
    print("==========================================================")
    print("  BRAND STANDARDIZATION & WEBP LOGO VERIFICATION SUITE")
    print("==========================================================")

    # 1. Brand Allowlist & Zero logo.jpg scan across all 9 repos (including frontend dist/)
    print("[1/4] Scanning all 9 repositories + frontend dist/ for brand allowlist & zero legacy logo refs...")
    violations = []
    scan_dirs = [os.path.join(ROOT_DIR, r) for r in REPOS]

    for repo_dir in scan_dirs:
        if not os.path.isdir(repo_dir):
            fail(f"Missing repository directory: {repo_dir}")
        for dp, dns, fns in os.walk(repo_dir):
            dns[:] = [d for d in dns if d not in SKIP_DIRS]
            for fn in fns:
                p = os.path.join(dp, fn)
                if fn == BAD_LOGO_STR:
                    violations.append(f"Legacy image file exists: {p}")
                    continue
                if fn in ("AI_REQUIREMENTS.md", "test_brand_and_webp.py") or any(fn.endswith(ext) for ext in BINARY_EXTS):
                    continue
                try:
                    with open(p, "r", encoding="utf-8") as f:
                        content = f.read()
                except Exception:
                    continue

                rel = os.path.relpath(p, ROOT_DIR)
                if BAD_LOGO_STR in content.lower():
                    violations.append(f"Legacy '{BAD_LOGO_STR}' reference in {rel}")

                for idx, line in enumerate(content.splitlines(), 1):
                    # Strip valid owner/org tokens on this line first so valid owner/org IDs are not substring-flagged
                    cleaned = OWNER_ALLOW_RE.sub("", line)
                    cleaned_lower = cleaned.lower()
                    for bad in BAD_PHRASES:
                        if bad.lower() in cleaned_lower:
                            violations.append(f"Invalid brand phrase '{bad}' in {rel}:{idx}: {line.strip()[:100]}")

                    if ("yuri" + "iiii") in cleaned_lower:
                        violations.append(f"Stray '{'yuri' + 'iiii'}' token in {rel}:{idx}: {line.strip()[:100]}")

    if violations:
        for v in violations[:20]:
            print("  -", v)
        fail(f"Found {len(violations)} brand/legacy-logo violations.")
    print("  -> PASS: Zero invalid brand variants and zero legacy logo refs across all 9 repositories.")

    # 2. Verify physical WebP magic bytes and Nginx config (no .jpg redirect)
    print("[2/4] Verifying genuine WebP binary assets & Nginx native .webp config...")
    webp_paths = [
        os.path.join(ROOT_DIR, "tyyoj-frontend/public/logo.webp"),
        os.path.join(ROOT_DIR, "tyyoj-frontend/dist/logo.webp"),
        os.path.join(ROOT_DIR, "tyyoj-backend/assets/logo.webp"),
        os.path.join(ROOT_DIR, "tyyoj-docs/docs/logo.webp"),
        os.path.join(ROOT_DIR, "tyyoj/assets/logo.webp"),
    ]
    for wp in webp_paths:
        if not os.path.isfile(wp):
            fail(f"Missing WebP asset: {wp}")
        with open(wp, "rb") as f:
            hdr = f.read(12)
        if not (len(hdr) == 12 and hdr[:4] == b"RIFF" and hdr[8:12] == b"WEBP"):
            fail(f"Invalid RIFF/WEBP magic header in {wp}: {hdr!r}")

    nginx_conf = os.path.join(ROOT_DIR, "tyyoj-infra/nginx.conf")
    with open(nginx_conf, "r", encoding="utf-8") as f:
        nc = f.read()
    if "location = /logo.webp" not in nc or "image/webp" not in nc:
        fail("nginx.conf does not configure location = /logo.webp with image/webp")
    if BAD_LOGO_STR in nc or "rewrite" in nc.lower():
        fail("nginx.conf must not contain legacy jpg route or rewrite rules")
    print("  -> PASS: All 5 WebP files verified (RIFF WEBP) and nginx.conf serves /logo.webp natively.")

    # 3. Live Port 80 WebP & HTML Brand Verification
    print("[3/4] Testing live Port 80 WebP endpoints and HTML output...")
    for path in ["/logo.webp", "/media/logo.webp", "/docs/logo.webp"]:
        req = urllib.request.Request(f"{BASE_URL}{path}", method="GET")
        with urllib.request.urlopen(req, timeout=10) as resp:
            ctype = resp.headers.get("Content-Type", "")
            data = resp.read()
            assert resp.status == 200, f"GET {path} returned {resp.status}"
            assert "image/webp" in ctype.lower(), f"GET {path} Content-Type={ctype!r}, expected image/webp"
            assert data[:4] == b"RIFF" and data[8:12] == b"WEBP", f"GET {path} returned invalid WebP bytes"
            print(f"     GET {path} -> HTTP 200, Content-Type: {ctype}, {len(data)} bytes OK")

    with urllib.request.urlopen(f"{BASE_URL}/", timeout=10) as resp:
        html = resp.read().decode("utf-8")
        assert resp.status == 200
        assert "Toi Yêu Yuri Online Judge" in html, "Homepage HTML missing 'Toi Yêu Yuri Online Judge'"
        assert "/logo.webp" in html, "Homepage HTML missing '/logo.webp'"
        assert 'property="og:image" content="/logo.webp"' in html, "Homepage HTML missing og:image=/logo.webp"
        assert BAD_LOGO_STR not in html.lower(), f"Homepage HTML contains {BAD_LOGO_STR}"
        assert ("toi yêu yuri" + "iiii") not in html.lower(), "Homepage HTML contains unstandardized brand"
    print("  -> PASS: Port 80 serves genuine image/webp and standardized title/og:image.")

    # 4. Verify seeded database blog & contest reflect standardized brand
    print("[4/4] Checking seeded API content for standardized brand...")
    with urllib.request.urlopen(f"{BASE_URL}/api/v2/blog/welcome-to-tyyoj?lang=en", timeout=10) as resp:
        body = resp.read().decode("utf-8")
        assert "Welcome to Toi Yêu Yuri Online Judge" in body, f"Unexpected blog EN payload: {body[:200]}"
        assert ("yuri" + "iiii") not in body.lower(), f"Old brand still in EN blog API: {body[:200]}"
    with urllib.request.urlopen(f"{BASE_URL}/api/v2/blog/welcome-to-tyyoj?lang=vi", timeout=10) as resp:
        body = resp.read().decode("utf-8")
        assert "Chào Mừng Đến Với Toi Yêu Yuri Online Judge" in body, f"Unexpected blog VI payload: {body[:200]}"
        assert ("yuri" + "iiii") not in body.lower(), f"Old brand still in VI blog API: {body[:200]}"
    print("  -> PASS: Seeded bilingual API content matches 'Toi Yêu Yuri Online Judge'.")

    print("\n==========================================================")
    print("  ALL BRAND & WEBP LOGO CHECKS PASSED 100% ON PORT 80!  ")
    print("==========================================================")


if __name__ == "__main__":
    main()
