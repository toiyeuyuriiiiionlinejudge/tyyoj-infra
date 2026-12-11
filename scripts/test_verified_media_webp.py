#!/usr/bin/env python3
"""
Isolated E2E Verification Suite 46:
Verified User role (50 MiB quota), Email verification ("in_development" placeholder),
max-effort lossless WebP compression (cwebp / gif2webp / Pillow), quota enforcement
(403 / 413 / reclaim on delete), admin backward compatibility, and audit logging.
"""

from __future__ import annotations

import os
import struct
import urllib.parse
import subprocess
import zlib

from test_common import (
    BASE_URL,
    api_json,
    http_bytes,
    http_raw,
    login,
    post_multipart,
    print_fail,
    print_pass,
    rand_suffix,
    register_temp_user,
)


def _test_db_url() -> str:
    url = os.environ.get("TYYOJ_DATABASE_URL", "postgres://tyyoj:tyyoj@127.0.0.1:5432/tyyoj_test")
    parsed = urllib.parse.urlparse(url)
    dbname = (parsed.path or "").lstrip("/").split("?")[0]
    if dbname != "tyyoj_test":
        print_fail(f"ABORT: DB guard rejected non-test database '{dbname}'")
    return url


def _psql(sql: str) -> str:
    url = _test_db_url()
    u = urllib.parse.urlparse(url)
    env = os.environ.copy()
    env["PGPASSWORD"] = urllib.parse.unquote(u.password or "tyyoj")
    res = subprocess.run(
        [
            "psql",
            "-h",
            u.hostname or "127.0.0.1",
            "-p",
            str(u.port or 5432),
            "-U",
            urllib.parse.unquote(u.username or "tyyoj"),
            "-d",
            "tyyoj_test",
            "-v",
            "ON_ERROR_STOP=1",
            "-tAc",
            sql,
        ],
        env=env,
        text=True,
        capture_output=True,
    )
    if res.returncode != 0:
        print_fail(f"psql failed on tyyoj_test: {res.stderr.strip() or res.stdout.strip()}")
    return res.stdout.strip()


def make_test_png(width: int = 32, height: int = 24) -> bytes:
    """Create a valid RGBA PNG using only Python stdlib zlib/struct."""
    def chunk(tag: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        for x in range(width):
            raw.extend([(x * 17 + y * 5) % 256, (y * 23) % 256, (x * 11) % 256, 255])
    idat = zlib.compress(bytes(raw), level=6)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def make_animated_gif() -> bytes:
    """Create a valid 2-frame 2x2 GIF89a animation using pure stdlib bytes."""
    header = b"GIF89a" + struct.pack("<HHBBB", 2, 2, 0x80, 0, 0)
    gct = b"\xff\x00\x00\x00\x00\xff"  # red, blue
    netscape = b"\x21\xff\x0bNETSCAPE2.0\x03\x01\x00\x00\x00"
    gce = b"\x21\xf9\x04\x04\x0a\x00\x00\x00"
    # LZW min code size 2, 4 pixels [0,0,0,0] or [1,1,1,1]
    img1 = b"\x2c\x00\x00\x00\x00\x02\x00\x02\x00\x00\x02\x02\x84\x51\x00"
    img2 = b"\x2c\x00\x00\x00\x00\x02\x00\x02\x00\x00\x02\x02\x8c\x53\x00"
    return header + gct + netscape + gce + img1 + gce + img2 + b"\x3b"


def assert_webp_payload(data: bytes, expect_lossless_vp8l: bool = False) -> None:
    assert len(data) >= 16, f"WebP too short: {len(data)}"
    assert data[:4] == b"RIFF" and data[8:12] == b"WEBP", f"Invalid WebP header: {data[:16]!r}"
    if expect_lossless_vp8l:
        assert data[12:16] == b"VP8L", f"Expected lossless VP8L chunk, got {data[12:16]!r}"


def main() -> None:
    print("==========================================================")
    print("  SUITE 46: VERIFIED USER, 50MB QUOTA & LOSSLESS WEBP     ")
    print("==========================================================")

    admin_token = login("admin", "admin")
    unverified_user = f"verif_{rand_suffix()}"
    unverified_pass = "TyyojVerif#12345"
    register_temp_user(unverified_user, unverified_pass)
    user_token = login(unverified_user, unverified_pass)
    user_id = int(api_json("/auth/me", token=user_token)["data"]["id"])

    other_user = f"verif_other_{rand_suffix()}"
    register_temp_user(other_user, unverified_pass)
    other_token = login(other_user, unverified_pass)

    # 1. Verify SMTP placeholder & unverified default quota = 0
    vstatus = api_json("/auth/verification-status", token=user_token)
    assert vstatus["data"]["is_verified"] is False
    assert vstatus["data"]["smtp_status"] == "in_development"
    assert vstatus["data"]["quota_bytes"] == 0

    st_smtp, _, body_smtp = http_raw(
        "POST",
        "/auth/verification/smtp/request",
        headers={"Authorization": f"Bearer {user_token}"},
        raw_bytes=b"",
        api_prefix=True,
    )
    smtp_text = body_smtp.decode("utf-8", errors="replace")
    assert st_smtp == 501, f"Expected 501 for placeholder SMTP endpoint, got {st_smtp}: {smtp_text}"
    assert "in_development" in smtp_text, f"Expected 'in_development' in SMTP placeholder response, got: {smtp_text!r}"
    print_pass("1. SMTP verification placeholder returns in_development & 501")

    # 2. Unverified regular user rejected with 403 VERIFIED_ROLE_REQUIRED
    png_bytes = make_test_png(32, 24)
    up_unverified = post_multipart(
        "/media/me/upload?source_context=public_vault",
        files=[("file", "sample.png", "image/png", png_bytes)],
        token=user_token,
        expected_status=403,
    )
    assert up_unverified.get("code") == "VERIFIED_ROLE_REQUIRED", f"Unexpected body: {up_unverified}"
    print_pass("2. Unverified user blocked from /media/me/upload (403 VERIFIED_ROLE_REQUIRED)")

    # 3. Verify non-owner cannot call admin verify endpoint (403)
    api_json(
        f"/admin/users/{user_id}/verified",
        method="PUT",
        data={"is_verified": True},
        token=other_token,
        expected_status=403,
    )

    # 4. Owner verifies user -> 50 MiB quota unlocked & audit log recorded
    verified_resp = api_json(
        f"/admin/users/{user_id}/verified",
        method="PUT",
        data={"is_verified": True},
        token=admin_token,
    )
    assert verified_resp["data"]["is_verified"] is True
    assert verified_resp["data"]["storage_quota_bytes"] == 52428800

    me_data = api_json("/auth/me", token=user_token)["data"]
    assert me_data["is_verified"] is True
    assert me_data["media_quota_bytes"] == 52428800

    audit_resp = api_json(
        f"/admin/audit-logs?entity_type=user&entity_id={user_id}&limit=10",
        token=admin_token,
    )
    audit_items = audit_resp.get("data") or []
    assert any("Verified" in str(a.get("summary", "")) or "verified" in str(a.get("summary", "")).lower() for a in audit_items), (
        f"Expected audit entry for verification toggle, got: {audit_items}"
    )
    print_pass("3. Owner verify unlocks 50 MiB (52428800 B) quota & logs admin audit trail")

    # 5. Verified user uploads PNG -> converted to lossless VP8L WebP with exact dimensions
    up_png = post_multipart(
        "/media/me/upload?source_context=public_vault",
        files=[("file", "diagram.png", "image/png", png_bytes)],
        token=user_token,
        expected_status=201,
    )
    png_media_id = up_png["id"]
    assert up_png["mime_type"] == "image/webp"
    assert up_png["width"] == 32 and up_png["height"] == 24, f"Unexpected dims: {up_png}"
    assert up_png["is_animated"] is False
    assert up_png["size_bytes"] > 0 and up_png["original_size_bytes"] == len(png_bytes)

    ct_served, served_bytes = http_bytes(f"/media/{png_media_id}", api_prefix=False)
    assert "image/webp" in ct_served.lower(), f"Expected image/webp, got {ct_served}"
    assert_webp_payload(served_bytes, expect_lossless_vp8l=True)
    assert len(served_bytes) == up_png["size_bytes"]
    print_pass(f"4. PNG -> pure VP8L lossless WebP ({len(png_bytes)}B -> {len(served_bytes)}B, 32x24)")

    # 6. Verified user uploads animated GIF -> animated WebP preserved
    gif_bytes = make_animated_gif()
    up_gif = post_multipart(
        "/media/me/upload?source_context=public_vault",
        files=[("file", "sparkle.gif", "image/gif", gif_bytes)],
        token=user_token,
        expected_status=201,
    )
    gif_media_id = up_gif["id"]
    assert up_gif["mime_type"] == "image/webp"
    assert up_gif["is_animated"] is True, f"Expected animated flag true, got {up_gif}"
    ct_gif, served_gif = http_bytes(f"/media/{gif_media_id}", api_prefix=False)
    assert "image/webp" in ct_gif.lower()
    assert_webp_payload(served_gif, expect_lossless_vp8l=False)
    print_pass("5. Animated GIF -> lossless animated WebP preserved")

    # 7. Reject spoofed / non-image file
    spoof_resp = post_multipart(
        "/media/me/upload?source_context=public_vault",
        files=[("file", "payload.png", "image/png", b"<script>alert(1)</script>not_an_image")],
        token=user_token,
        expected_status=400,
    )
    assert spoof_resp.get("code") == "UNSUPPORTED_IMAGE_FORMAT", f"Expected UNSUPPORTED_IMAGE_FORMAT, got {spoof_resp}"
    print_pass("6. Spoofed non-image rejected by magic bytes filter")

    # 8. Cross-user delete blocked (403) + quota exhaustion (413) + delete reclaim
    api_json(
        f"/media/me/{png_media_id}",
        method="DELETE",
        token=other_token,
        expected_status=403,
    )

    my_vault = api_json("/media/me", token=user_token)["data"]
    expected_used = up_png["size_bytes"] + up_gif["size_bytes"]
    assert my_vault["used_bytes"] == expected_used, f"Expected used={expected_used}, got {my_vault}"
    assert my_vault["remaining_bytes"] == 52428800 - expected_used

    # Temporarily cap quota via DB on tyyoj_test to deterministically test 413 exhaustion + reclaim
    _psql(f"UPDATE users SET storage_quota_bytes = {expected_used + 10} WHERE id = {user_id};")
    large_png = make_test_png(128, 128)
    over_resp = post_multipart(
        "/media/me/upload?source_context=public_vault",
        files=[("file", "too_big_for_remaining.png", "image/png", large_png)],
        token=user_token,
        expected_status=413,
    )
    assert over_resp.get("code") == "STORAGE_QUOTA_EXCEEDED", f"Expected 413 STORAGE_QUOTA_EXCEEDED, got {over_resp}"

    # Delete PNG -> reclaims quota cleanly
    api_json(f"/media/me/{png_media_id}", method="DELETE", token=user_token)
    _psql(f"UPDATE users SET storage_quota_bytes = NULL WHERE id = {user_id};")
    after_del = api_json("/media/me", token=user_token)["data"]
    assert after_del["used_bytes"] == up_gif["size_bytes"]
    print_pass("7. Non-owner DELETE blocked (403), quota overflow returns 413 & DELETE reclaims space")

    # 9. Admin unlimited quota + backward compatibility vs opt-in x-tyyoj-compress-webp
    admin_vault = api_json("/media/me", token=admin_token)["data"]
    assert admin_vault["is_unlimited"] is True

    st_raw, _, body_raw = http_raw(
        "POST",
        "/admin/media/upload",
        headers={
            "Authorization": f"Bearer {admin_token}",
            "Content-Type": "image/png",
            "x-filename": "exact.png",
        },
        raw_bytes=png_bytes,
        api_prefix=True,
    )
    assert st_raw == 201
    _, raw_served = http_bytes(f"/media/{urllib.parse.quote(eval_json_id := __import__('json').loads(body_raw)['id'])}", api_prefix=False)
    assert raw_served == png_bytes, "Admin default upload must remain byte-exact unless x-tyyoj-compress-webp=true"

    st_opt, _, body_opt = http_raw(
        "POST",
        "/admin/media/upload",
        headers={
            "Authorization": f"Bearer {admin_token}",
            "Content-Type": "image/png",
            "x-filename": "opt.png",
            "x-tyyoj-compress-webp": "true",
        },
        raw_bytes=png_bytes,
        api_prefix=True,
    )
    assert st_opt == 201
    opt_json = __import__("json").loads(body_opt)
    assert opt_json["mime_type"] == "image/webp"
    _, opt_served = http_bytes(f"/media/{opt_json['id']}", api_prefix=False)
    assert_webp_payload(opt_served, expect_lossless_vp8l=True)
    print_pass(f"8. Admin upload keeps byte-exact default & opt-in lossless VP8L WebP ({eval_json_id[:8]} / {opt_json['id'][:8]})")

    print("SUITE 46 PASSED!")


if __name__ == "__main__":
    main()
