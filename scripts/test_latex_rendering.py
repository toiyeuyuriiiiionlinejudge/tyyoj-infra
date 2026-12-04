#!/usr/bin/env python3
"""
TYYOJ Offline LaTeX & KaTeX Rendering Test Suite
Verifies server-side SVG math rendering and confirms local frontend asset bundling with zero CDNs.
"""
import urllib.request
import os
import glob
import sys

from test_common import BASE_URL, ROOT_DIR

FRONTEND_DIST = os.path.join(ROOT_DIR, "tyyoj-frontend/dist")

def main():
    print(f"=== 1. VERIFYING SERVER-SIDE KATEX SVG RENDERING VIA {BASE_URL} ===")
    
    # 1. Inline equation: a^2 + b^2 = c^2
    url_inline = f"{BASE_URL}/api/media/math/svg?tex=a%5E2%20%2B%20b%5E2%20%3D%20c%5E2"
    req = urllib.request.Request(url_inline)
    try:
        with urllib.request.urlopen(req) as resp:
            content_type = resp.headers.get("Content-Type", "")
            body = resp.read().decode("utf-8")
            print(f"  GET /api/media/math/svg (inline) -> HTTP {resp.status}, Content-Type: {content_type}")
            assert resp.status == 200, f"Expected 200, got {resp.status}"
            assert "image/svg+xml" in content_type, f"Expected SVG content type, got {content_type}"
            assert "<svg" in body and "</svg>" in body, "Response must be valid SVG markup"
            assert "katex" in body.lower() or "math" in body.lower(), "SVG must contain KaTeX/MathML payload"
            print("  -> Inline equation rendered successfully.")
    except Exception as e:
        print(f"  FAILED: {e}")
        sys.exit(1)

    # 2. Display formula with summation: \sum_{i=1}^n i = \frac{n(n+1)}{2}
    url_display = f"{BASE_URL}/api/media/math/svg?tex=%5Csum_%7Bi%3D1%7D%5En%20i%20%3D%20%5Cfrac%7Bn(n%2B1)%7D%7B2%7D"
    req = urllib.request.Request(url_display)
    try:
        with urllib.request.urlopen(req) as resp:
            content_type = resp.headers.get("Content-Type", "")
            body = resp.read().decode("utf-8")
            print(f"  GET /api/media/math/svg (display sum) -> HTTP {resp.status}, Content-Type: {content_type}")
            assert resp.status == 200, f"Expected 200, got {resp.status}"
            assert "<svg" in body, "Response must contain SVG tag"
            print("  -> Display summation formula rendered successfully.")
    except Exception as e:
        print(f"  FAILED: {e}")
        sys.exit(1)

    print("\n=== 2. VERIFYING LOCAL OFFLINE KATEX ASSETS IN FRONTEND BUNDLE ===")
    katex_fonts = glob.glob(f"{FRONTEND_DIST}/assets/KaTeX_*.woff2") + glob.glob(f"{FRONTEND_DIST}/assets/KaTeX_*.woff")
    print(f"  Found {len(katex_fonts)} local KaTeX font files in frontend bundle.")
    assert len(katex_fonts) > 0, "No KaTeX fonts found in dist/assets! Fonts must be bundled locally."

    inter_fonts = glob.glob(f"{FRONTEND_DIST}/assets/inter-*.woff2")
    be_vietnam_fonts = glob.glob(f"{FRONTEND_DIST}/assets/be-vietnam-pro-*.woff2")
    playfair_fonts = glob.glob(f"{FRONTEND_DIST}/assets/playfair-display-*.woff2")
    mono_fonts = glob.glob(f"{FRONTEND_DIST}/assets/jetbrains-mono-*.woff2")
    print(
        f"  Found {len(playfair_fonts)} Playfair Display, {len(be_vietnam_fonts)} Be Vietnam Pro, "
        f"{len(inter_fonts)} Inter, and {len(mono_fonts)} JetBrains Mono local .woff2 fonts."
    )
    assert (
        len(playfair_fonts) > 0
        and len(be_vietnam_fonts) > 0
        and len(inter_fonts) > 0
        and len(mono_fonts) > 0
    ), "All self-hosted typography fonts (Playfair Display, Be Vietnam Pro, Inter, JetBrains Mono) must be bundled locally."

    # Verify zero CDN references in built JS and CSS
    for asset in glob.glob(f"{FRONTEND_DIST}/assets/*.js") + glob.glob(f"{FRONTEND_DIST}/assets/*.css"):
        with open(asset, "r", encoding="utf-8", errors="ignore") as f:
            content = f.read()
            for cdn in ["cdnjs.cloudflare.com", "cdn.jsdelivr.net", "unpkg.com", "fonts.googleapis.com"]:
                assert cdn not in content, f"Detected forbidden external CDN ({cdn}) in {asset}!"

    print("  -> 100% offline assets confirmed with zero external CDN references.")

    print("\nSUCCESS: All LaTeX, Mathoid/KaTeX, and offline asset tests passed!")

if __name__ == "__main__":
    main()
