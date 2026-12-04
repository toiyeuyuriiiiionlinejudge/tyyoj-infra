#!/usr/bin/env python3
"""
TYYOJ Comprehensive Security Hardening, Rate Limiting, 2FA Anti-Replay,
SSRF Defense & Chunked Upload E2E Verification Suite (Port 7729 / isolated Port 17729).
"""
import base64
import hashlib
import hmac
import io
import json
import os
import re
import struct
import time
import urllib.error
import urllib.request
import zipfile

from test_common import BASE_URL as BASE, MEDIA_URL, ROOT_DIR, http_raw


def http_req(
    method: str,
    path: str,
    body=None,
    headers=None,
    raw_bytes=None,
    follow_redirects=False,
):
    """Execute a raw HTTP request returning `(status, headers_dict, body_bytes)`."""
    del follow_redirects
    return http_raw(method, path, body=body, headers=headers, raw_bytes=raw_bytes, base_url=BASE)


def generate_totp(secret_b32: str, for_time: int | None = None) -> str:
    padded = secret_b32.strip().upper()
    padded += "=" * ((8 - len(padded) % 8) % 8)
    key = base64.b32decode(padded)
    counter = int((for_time if for_time is not None else time.time()) // 30)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % 1_000_000
    return f"{code:06d}"


def check_security_headers():
    print("[1/7] Verifying Nginx security headers, standard Permissions-Policy, no-transform & strict CSP...")
    expected_pp = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
    forbidden_pp_tokens = (
        "attribution-reporting",
        "private-aggregation",
        "join-ad-interest-group",
        "run-ad-auction",
        "browsing-topics",
        "interest-cohort",
    )
    for path in ["/", "/index.html", "/problems", "/api/v2/problems"]:
        status, hdrs, _ = http_req("GET", path)
        assert status == 200, f"Expected 200 for {path}, got {status}"
        lower = {k.lower(): v for k, v in hdrs.items()}
        assert lower.get("x-content-type-options") == "nosniff", f"Missing nosniff on {path}"
        assert lower.get("x-frame-options") in ("DENY", "SAMEORIGIN"), f"Missing/weak X-Frame-Options on {path}: {lower.get('x-frame-options')}"
        csp = lower.get("content-security-policy", "")
        assert "default-src 'self'" in csp and "script-src 'self'" in csp, (
            f"Missing or relaxed CSP on {path}: {csp}"
        )
        assert "unsafe-inline" not in csp.split("script-src")[1].split(";")[0], (
            f"Unsafe script-src directive on {path}: {csp}"
        )
        pp = lower.get("permissions-policy", "")
        assert pp == expected_pp, f"Unexpected Permissions-Policy on {path}: {pp!r} != {expected_pp!r}"
        for tok in forbidden_pp_tokens:
            assert tok not in pp.lower(), f"Forbidden experimental Permissions-Policy token '{tok}' on {path}: {pp}"
        if path != "/api/v2/problems":
            cc = lower.get("cache-control", "").lower()
            for directive in ("no-cache", "no-store", "must-revalidate", "no-transform"):
                assert directive in cc, f"HTML entry {path} missing Cache-Control directive '{directive}': {cc!r}"
        else:
            assert "x-ratelimit-limit" in lower, f"Missing X-RateLimit-Limit on {path}"
    print("  OK: Standard W3C Permissions-Policy, HTML no-transform, strict CSP, and rate-limit headers verified.")


def login_user(username: str, password: str):
    status, hdrs, raw = http_req(
        "POST", "/api/auth/login", body={"username": username, "password": password}
    )
    data = json.loads(raw.decode("utf-8"))
    return status, {k.lower(): v for k, v in hdrs.items()}, data


def register_user(username: str, password: str):
    return http_req(
        "POST",
        "/api/auth/register",
        body={
            "username": username,
            "email": f"{username}@example.org",
            "password": password,
        },
    )


def check_sessions_cookies_and_idor():
    print("[2/7] Testing HttpOnly session cookies, logout revocation, and /api/auth/tokens IDOR...")
    # Unauthenticated /api/auth/tokens must fail with 401 (no hardcoded user_id = 1)
    st_unauth, _, _ = http_req("GET", "/api/auth/tokens")
    assert st_unauth == 401, f"Unauthenticated GET /api/auth/tokens must return 401, got {st_unauth}"
    st_post_unauth, _, _ = http_req("POST", "/api/auth/tokens", body={"name": "hacked"})
    assert st_post_unauth == 401, f"Unauthenticated POST /api/auth/tokens must return 401, got {st_post_unauth}"

    # Login admin -> expect HttpOnly; SameSite=Lax; Path=/ cookie
    st, hdrs, data = login_user("admin", "admin")
    assert st == 200, f"Admin login failed: {st} {data}"
    admin_token = data["token"]
    set_cookie = hdrs.get("set-cookie", "")
    assert "tyyoj_session=" in set_cookie, f"Missing tyyoj_session cookie: {set_cookie}"
    assert "HttpOnly" in set_cookie and "SameSite=Lax" in set_cookie and "Path=/" in set_cookie, (
        f"Cookie flags insecure: {set_cookie}"
    )

    # Authenticate with Cookie only
    cookie_val = set_cookie.split(";")[0]
    st_me, _, me_raw = http_req("GET", "/api/v2/auth/me", headers={"Cookie": cookie_val})
    assert st_me == 200, f"Cookie authentication failed: {st_me}"
    assert json.loads(me_raw)["data"]["username"] == "admin"

    # Logout must invalidate that token in DB and expire cookie
    st_out, hdrs_out, _ = http_req("POST", "/api/auth/logout", headers={"Cookie": cookie_val})
    assert st_out == 200, f"Logout failed: {st_out}"
    assert "Max-Age=0" in hdrs_out.get("set-cookie", ""), f"Logout did not clear cookie: {hdrs_out}"

    st_after, _, _ = http_req("GET", "/api/v2/auth/me", headers={"Authorization": f"Bearer {admin_token}"})
    assert st_after == 401, f"Token must be rejected after /api/auth/logout, got {st_after}"

    # Re-login admin & create a dedicated test regular user
    _, _, data = login_user("admin", "admin")
    admin_token = data["token"]

    suffix = str(int(time.time() * 1000))[-6:]
    reg_user = f"secuser_{suffix}"
    st_r, _, r_raw = register_user(reg_user, "StrongSec!9944")
    assert st_r == 200, f"Registration failed: {st_r} {r_raw}"
    st_u, _, u_data = login_user(reg_user, "StrongSec!9944")
    assert st_u == 200, f"Regular user login failed: {st_u}"
    user_token = u_data["token"]

    # Regular user /api/auth/tokens only lists/creates its own tokens
    st_ct, _, ct_raw = http_req(
        "POST",
        "/api/auth/tokens",
        body={"name": f"ScopedTok-{suffix}"},
        headers={"Authorization": f"Bearer {user_token}"},
    )
    assert st_ct == 200, f"POST /api/auth/tokens failed: {st_ct} {ct_raw}"
    st_lt, _, lt_raw = http_req(
        "GET",
        "/api/auth/tokens",
        headers={"Authorization": f"Bearer {user_token}"},
    )
    assert st_lt == 200, f"GET /api/auth/tokens failed: {st_lt}"
    names = [t["name"] for t in json.loads(lt_raw)["data"]]
    assert f"ScopedTok-{suffix}" in names, f"Expected user's own token in {names}"

    print("  OK: HttpOnly cookies, logout revocation, and IDOR isolation verified.")
    return admin_token, reg_user, user_token


def check_ssrf_and_sanitization(admin_token: str):
    print("[3/7] Testing SSRF defenses & sanitized error responses...")
    auth_hdr = {"Authorization": f"Bearer {admin_token}"}
    ssrf_urls = [
        "http://127.0.0.1:8000/api/v2/admin/users",
        "http://localhost:5432/",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/secret",
        "http://0x7f000001/",
        "javascript:alert(1)",
        "file:///etc/passwd",
    ]
    for bad_url in ssrf_urls:
        st, _, _ = http_req("POST", "/api/v2/shorten", body={"target_url": bad_url})
        assert st == 400, f"SSRF shortener accepted dangerous URL {bad_url!r}: {st}"

    st_ok, _, ok_raw = http_req("POST", "/api/v2/shorten", body={"target_url": "https://example.org/docs"})
    assert st_ok == 200, f"Valid shortener URL rejected: {st_ok} {ok_raw}"

    # Problem PDF SSRF check
    st_p, _, _ = http_req(
        "POST",
        "/api/v2/admin/problems",
        body={"code": "SEC_TEST_INVALID_PDF", "name": "Bad PDF", "pdf_url": "http://127.0.0.1/secret.pdf"},
        headers=auth_hdr,
    )
    assert st_p == 400, f"Problem creation accepted localhost pdf_url: {st_p}"

    # Organization logo SSRF check
    st_o, _, _ = http_req(
        "POST",
        "/api/v2/admin/organizations",
        body={"slug": "sec-ssrf-org", "name": "SSRF Org", "logo_override_image": "http://169.254.169.254/meta"},
        headers=auth_hdr,
    )
    assert st_o == 400, f"Org creation accepted metadata logo URL: {st_o}"

    # Sanitized malformed JSON error
    st_json, _, raw_json = http_req(
        "POST",
        "/api/v2/shorten",
        raw_bytes=b"{invalid json!!!",
        headers={"Content-Type": "application/json"},
    )
    assert st_json == 400
    body_txt = raw_json.decode("utf-8", errors="ignore").lower()
    assert "serde" not in body_txt and "expected" not in body_txt and "postgres" not in body_txt, (
        f"Raw deserialization error leaked: {body_txt}"
    )

    # Direct Camo SSRF/HMAC rejection on tyyoj-media
    try:
        with urllib.request.urlopen(f"{MEDIA_URL}/camo/deadbeef/http://127.0.0.1:8000/", timeout=5) as r:
            raise AssertionError(f"Expected 403 on bad Camo HMAC, got {r.status}")
    except urllib.error.HTTPError as e:
        assert e.code in (400, 403), f"Unexpected Camo error code: {e.code}"

    print("  OK: SSRF targets blocked across API/Media and error details sanitized.")


def check_2fa_and_webauthn_hardening(user_token: str):
    print("[4/7] Testing TOTP anti-replay step lock & WebAuthn monotonic sign_count...")
    hdr = {"Authorization": f"Bearer {user_token}"}

    st_s, _, s_raw = http_req("POST", "/api/v2/user/settings/2fa/totp/setup", headers=hdr)
    assert st_s == 200, f"TOTP setup failed: {st_s} {s_raw}"
    secret = json.loads(s_raw)["data"]["secret"]
    totp_code = generate_totp(secret)

    st_e, _, e_raw = http_req(
        "POST",
        "/api/v2/user/settings/2fa/totp/enable",
        body={"code": totp_code},
        headers=hdr,
    )
    assert st_e == 200, f"First TOTP enable failed: {st_e} {e_raw}"

    # Reusing the same TOTP code within the same 30-second window must be blocked by last_totp_step!
    st_replay, _, replay_raw = http_req(
        "POST",
        "/api/v2/user/settings/2fa/totp/disable",
        body={"code": totp_code},
        headers=hdr,
    )
    assert st_replay == 400, f"TOTP code replay was NOT rejected! status={st_replay} body={replay_raw}"

    # Cleanly disable with password so user state remains clean
    st_dis, _, _ = http_req(
        "POST",
        "/api/v2/user/settings/2fa/totp/disable",
        body={"password": "StrongSec!9944"},
        headers=hdr,
    )
    assert st_dis == 200, f"TOTP password disable failed: {st_dis}"

    # WebAuthn monotonic sign_count check
    cred_id = f"cred-{int(time.time())}"
    st_w1, _, w1_raw = http_req(
        "POST",
        "/api/v2/user/settings/2fa/webauthn",
        body={"label": "YubiKey 5", "credential_id": cred_id, "public_key": "pk1", "sign_count": 10},
        headers=hdr,
    )
    assert st_w1 == 201, f"WebAuthn register failed: {st_w1} {w1_raw}"

    st_w_clone, _, clone_raw = http_req(
        "POST",
        "/api/v2/user/settings/2fa/webauthn",
        body={"label": "YubiKey Clone", "credential_id": cred_id, "public_key": "pk1", "sign_count": 10},
        headers=hdr,
    )
    assert st_w_clone == 400, f"Non-increasing sign_count must be rejected, got {st_w_clone}: {clone_raw}"

    st_w_ok, _, _ = http_req(
        "POST",
        "/api/v2/user/settings/2fa/webauthn",
        body={"label": "YubiKey 5", "credential_id": cred_id, "public_key": "pk1", "sign_count": 11},
        headers=hdr,
    )
    assert st_w_ok == 201, f"Monotonic sign_count increment rejected: {st_w_ok}"
    print("  OK: TOTP replay blocked and WebAuthn sign_count monotonicity enforced.")


def check_chunked_uploads(admin_token: str, user_token: str):
    print("[5/7] Testing multi-chunk Media & Problem ZIP uploads + SHA-256 verification...")
    admin_hdr = {"Authorization": f"Bearer {admin_token}"}
    user_hdr = {"Authorization": f"Bearer {user_token}"}

    # 1. Regular user must be forbidden from media chunk init
    st_forb, _, _ = http_req(
        "POST",
        "/api/v2/uploads/init",
        body={
            "purpose": "media",
            "filename": "forbidden.bin",
            "content_type": "application/octet-stream",
            "total_size": 1024,
        },
        headers=user_hdr,
    )
    assert st_forb == 403, f"Regular user should be denied media chunk init, got {st_forb}"

    # 2. Multi-chunk (> 2.5 MB with 1 MB chunks = 3 chunks) media upload as owner
    chunk_size = 1024 * 1024  # 1 MB (MIN_CHUNK_SIZE_BYTES)
    payload_bytes = (b"TYYOJ_CHUNK_VERIFY_DATA_" * 110_000)  # ~2.64 MB
    full_sha = hashlib.sha256(payload_bytes).hexdigest()

    st_init, _, init_raw = http_req(
        "POST",
        "/api/v2/uploads/init",
        body={
            "purpose": "media",
            "filename": "large-chunked-sample.bin",
            "content_type": "application/octet-stream",
            "total_size": len(payload_bytes),
            "chunk_size": chunk_size,
            "expected_sha256": full_sha,
        },
        headers=admin_hdr,
    )
    assert st_init == 201, f"Chunk init failed: {st_init} {init_raw}"
    init_json = json.loads(init_raw)
    upload_id = init_json["upload_id"]
    total_chunks = init_json["total_chunks"]
    assert total_chunks == 3, f"Expected 3 chunks for 2.64MB @ 1MB, got {total_chunks}"

    # Tampered chunk checksum must be rejected
    bad_hdr = {
        **admin_hdr,
        "Content-Type": "application/octet-stream",
        "X-Chunk-SHA256": "0" * 64,
    }
    st_tamper, _, _ = http_req(
        "PUT",
        f"/api/v2/uploads/{upload_id}/chunk/0",
        raw_bytes=payload_bytes[:chunk_size],
        headers=bad_hdr,
    )
    assert st_tamper == 400, f"Tampered X-Chunk-SHA256 should return 400, got {st_tamper}"

    # Upload all 3 valid chunks
    for idx in range(total_chunks):
        part = payload_bytes[idx * chunk_size : (idx + 1) * chunk_size]
        part_sha = hashlib.sha256(part).hexdigest()
        st_part, _, part_raw = http_req(
            "PUT",
            f"/api/v2/uploads/{upload_id}/chunk/{idx}",
            raw_bytes=part,
            headers={
                **admin_hdr,
                "Content-Type": "application/octet-stream",
                "X-Chunk-SHA256": part_sha,
            },
        )
        assert st_part == 200, f"Chunk {idx} failed: {st_part} {part_raw}"

    st_comp, _, comp_raw = http_req(
        "POST", f"/api/v2/uploads/{upload_id}/complete", headers=admin_hdr
    )
    assert st_comp == 201, f"Media chunk completion failed: {st_comp} {comp_raw}"
    comp_json = json.loads(comp_raw)
    media_id = comp_json["id"]
    assert len(media_id) == 64, f"Expected 64-char hex ID, got {media_id}"

    # Verify downloaded media bytes equal original full SHA-256
    st_get, get_hdrs, fetched_bytes = http_req("GET", f"/media/{media_id}")
    assert st_get == 200, f"GET /media/{media_id} returned {st_get}"
    assert hashlib.sha256(fetched_bytes).hexdigest() == full_sha, "Assembled media SHA-256 mismatch!"
    lower_hdrs = {k.lower(): v for k, v in get_hdrs.items()}
    assert lower_hdrs.get("x-content-type-options") == "nosniff"
    assert "attachment" in lower_hdrs.get("content-disposition", ""), (
        f"Binary octet-stream must be served as attachment, got {lower_hdrs.get('content-disposition')}"
    )

    # Cleanup media file via admin delete
    http_req("DELETE", f"/api/v2/admin/media/{media_id}", headers=admin_hdr)

    # 3. Cancel upload test
    st_c_init, _, c_raw = http_req(
        "POST",
        "/api/v2/uploads/init",
        body={
            "purpose": "media",
            "filename": "cancelled.bin",
            "total_size": 100,
        },
        headers=admin_hdr,
    )
    assert st_c_init == 201
    cancel_id = json.loads(c_raw)["upload_id"]
    st_del, _, _ = http_req("DELETE", f"/api/v2/uploads/{cancel_id}", headers=admin_hdr)
    assert st_del == 200
    st_after_del, _, _ = http_req("POST", f"/api/v2/uploads/{cancel_id}/complete", headers=admin_hdr)
    assert st_after_del in (400, 404), f"Cancelled session should not complete: {st_after_del}"

    # 4. Multi-chunk (> 2.2 MB) Problem Testdata ZIP upload via chunked pipeline
    prob_code = f"CHUNKZIP_{int(time.time()) % 100000}"
    st_cp, _, cp_raw = http_req(
        "POST",
        "/api/v2/admin/problems",
        body={"code": prob_code, "name": "Chunked ZIP Test", "is_public": False},
        headers=admin_hdr,
    )
    assert st_cp in (200, 201), f"Create problem failed: {st_cp} {cp_raw}"

    zbuf = io.BytesIO()
    # Use STORED compression so 2.2 MB random-ish padding stays > 2 MB (3 chunks @ 1 MB)
    with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("Test01/aplusb.inp", "10 20\n")
        zf.writestr("Test01/aplusb.out", "30\n")
        zf.writestr("Test02/aplusb.inp", "100 200\n")
        zf.writestr("Test02/aplusb.out", "300\n")
        # Padded README > 2.2 MB to force 3 chunks through nginx & backend
        zf.writestr("README_PAD.txt", os.urandom(2_300_000))
    zip_bytes = zbuf.getvalue()
    zip_sha = hashlib.sha256(zip_bytes).hexdigest()

    st_zi, _, zi_raw = http_req(
        "POST",
        "/api/v2/uploads/init",
        body={
            "purpose": "problem_data",
            "target_code": prob_code,
            "filename": f"{prob_code}.zip",
            "content_type": "application/zip",
            "total_size": len(zip_bytes),
            "chunk_size": chunk_size,
            "expected_sha256": zip_sha,
            "archive_format": "themis",
            "auto_populate": True,
        },
        headers=admin_hdr,
    )
    assert st_zi == 201, f"Problem chunk init failed: {st_zi} {zi_raw}"
    z_upload_id = json.loads(zi_raw)["upload_id"]
    z_chunks = json.loads(zi_raw)["total_chunks"]
    assert z_chunks >= 3, f"Expected >=3 chunks for ZIP, got {z_chunks}"

    for idx in range(z_chunks):
        part = zip_bytes[idx * chunk_size : (idx + 1) * chunk_size]
        part_sha = hashlib.sha256(part).hexdigest()
        st_zp, _, zp_raw = http_req(
            "PUT",
            f"/api/v2/uploads/{z_upload_id}/chunk/{idx}",
            raw_bytes=part,
            headers={**admin_hdr, "Content-Type": "application/octet-stream", "X-Chunk-SHA256": part_sha},
        )
        assert st_zp == 200, f"Problem ZIP chunk {idx} failed: {st_zp} {zp_raw}"

    st_zc, _, zc_raw = http_req("POST", f"/api/v2/uploads/{z_upload_id}/complete", headers=admin_hdr)
    assert st_zc == 200, f"Problem ZIP complete failed: {st_zc} {zc_raw}"
    zc_data = json.loads(zc_raw)["data"]
    assert len(zc_data["testcases"]) == 2, f"Expected 2 auto-populated testcases, got {zc_data}"

    print("  OK: Chunked Media & Problem ZIP uploads + SHA-256 verification passed.")


def check_rate_limits_and_lockout():
    print("[6/7] Testing per-account brute-force lockout & 10/60s IP auth rate limiter...")
    # Note: execute at the end since the IP auth bucket (`10 req / 60s`) will intentionally saturate!
    lock_user = f"lock_{int(time.time()) % 100000}"
    st_reg, _, reg_raw = register_user(lock_user, "ValidPass!9988")
    assert st_reg == 200, f"Registration for lockout test failed: {st_reg} {reg_raw}"

    # 5 consecutive bad passwords trigger per-account 300s lockout (429) on attempt #6 even with VALID password!
    for attempt in range(5):
        st, hdrs, _ = login_user(lock_user, "WrongPassword!00")
        assert st == 401, f"Attempt #{attempt + 1} expected 401, got {st}"

    st_locked, hdrs_locked, _ = login_user(lock_user, "ValidPass!9988")
    assert st_locked == 429, f"Expected per-account 429 lockout even with correct password, got {st_locked}"
    assert "retry-after" in hdrs_locked, f"429 lockout missing Retry-After: {hdrs_locked}"

    # Continue hitting auth until IP sliding-window cap (10 req/60s) explicitly fires 429
    got_429 = False
    for _ in range(12):
        st, hdrs, _ = login_user("nonexistent_probe_user", "probe123")
        if st == 429:
            assert "retry-after" in hdrs, "429 response missing Retry-After"
            assert "x-ratelimit-remaining" in hdrs, "429 response missing X-RateLimit-Remaining"
            got_429 = True
            break
    assert got_429, "Auth IP rate limiter (10 req / 60s) did not trigger 429"
    print("  OK: Account lockout & Redis sliding-window IP auth rate limit verified.")


def check_docs_and_brand_audit():
    print("[7/7] Verifying live security docs endpoints & brand compliance across docs/SECURITY.md...")
    doc_paths = [
        "/docs/security/THREAT_MODEL_AND_ARCHITECTURE.md",
        "/docs/security/RATE_LIMITING_AND_ABUSE_PREVENTION.md",
        "/docs/security/PODMAN_AND_HOST_HARDENING.md",
        "/docs/security/INCIDENT_RESPONSE_RUNBOOK.md",
        "/docs/vi/security/THREAT_MODEL_AND_ARCHITECTURE.md",
        "/docs/vi/security/RATE_LIMITING_AND_ABUSE_PREVENTION.md",
        "/docs/vi/security/PODMAN_AND_HOST_HARDENING.md",
        "/docs/vi/security/INCIDENT_RESPONSE_RUNBOOK.md",
    ]
    forbidden_re = re.compile(r"Toi\s+Y[êe]u\s+Yurii+|Tôi\s+Yêu\s+Yuri", re.IGNORECASE)
    for dp in doc_paths:
        st, _, raw = http_req("GET", dp)
        assert st == 200, f"Security doc {dp} returned {st}"
        text = raw.decode("utf-8")
        assert len(text) > 500, f"Security doc {dp} unexpectedly empty"
        assert not forbidden_re.search(text), f"Forbidden brand variant found in {dp}"

    # Verify chunked upload bundle presence in built frontend assets
    import pathlib
    dist_js = list((pathlib.Path(ROOT_DIR) / "tyyoj-frontend/dist/assets").glob("*.js"))
    assert dist_js, "Missing built JS assets in dist/assets/"
    bundle_txt = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in dist_js)
    assert "/api/v2/uploads/init" in bundle_txt and "X-Chunk-SHA256" in bundle_txt, (
        "Frontend bundle missing chunked upload endpoints!"
    )
    print("  OK: All 8 security docs & frontend chunked upload bundle verified.")


def main():
    check_security_headers()
    admin_token, _, user_token = check_sessions_cookies_and_idor()
    check_ssrf_and_sanitization(admin_token)
    check_2fa_and_webauthn_hardening(user_token)
    check_chunked_uploads(admin_token, user_token)
    check_docs_and_brand_audit()
    check_rate_limits_and_lockout()
    print("\nALL SECURITY HARDENING & CHUNKED UPLOAD TESTS PASSED ON PORT 7729!")


if __name__ == "__main__":
    main()
