#!/usr/bin/env python3
"""
TYYOJ Admin Hierarchy, Storage Quotas & Media Library Verification Suite (Port 80)
Verifies:
1. Multi-tier admin hierarchy & /api/v2/auth/me exposes admin_tier & media_quota_bytes.
2. Regular users (admin_tier == 'none') are strictly blocked (403) from ALL media endpoints.
3. Owner has Unlimited storage (quota_bytes is None), can customize media_base_url (with validation),
   upload all arbitrary file types (*/*) -> 64-char hex IDs + relative & absolute URLs.
4. GET /media/<64_char_id> serves inline only for safe raster/PDF, attachment for scripts/HTML/ZIP/CPP,
   with X-Content-Type-Options: nosniff; invalid IDs return 404.
5. Lower admin tier (curator with 1024-byte cap) is enforced strictly on quota exceed (413),
   cannot delete owner's files (403), modify media_base_url (403), or alter owner accounts (403).
6. Frontend source & built dist/ bundle reflect UI isolation and Media Library workspace.
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE_URL = "http://localhost:80"


def print_pass(msg):
    print(f"  [PASS] {msg}")


def print_fail(msg):
    print(f"  [FAIL] {msg}")
    sys.exit(1)


def request_json(method, path, data=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = json.dumps(data).encode("utf-8") if data is not None else None
    req = urllib.request.Request(f"{BASE_URL}{path}", data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"error": raw}


def upload_multipart(path, filename, content_bytes, content_type="application/octet-stream", token=None):
    boundary = f"----TyyojBoundary{int(time.time() * 1000)}"
    lines = [
        f"--{boundary}\r\n".encode("utf-8"),
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'.encode("utf-8"),
        f"Content-Type: {content_type}\r\n\r\n".encode("utf-8"),
        content_bytes,
        f"\r\n--{boundary}--\r\n".encode("utf-8"),
    ]
    body = b"".join(lines)
    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(f"{BASE_URL}{path}", data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"error": raw}


def fetch_raw(path):
    req = urllib.request.Request(f"{BASE_URL}{path}", method="GET")
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def login(username, password):
    code, res = request_json("POST", "/api/v2/auth/login", {"username": username, "password": password})
    if code != 200 or not res.get("token"):
        print_fail(f"Login failed for {username}: {code} {res}")
    return res["token"]


def register_user(username, password, email):
    code, res = request_json(
        "POST",
        "/api/auth/register",
        {"username": username, "password": password, "email": email},
    )
    if code not in (200, 201):
        print_fail(f"Registration failed for {username}: {code} {res}")


def main():
    print("==========================================================")
    print("   TYYOJ ADMIN HIERARCHY & MEDIA LIBRARY TEST SUITE       ")
    print("==========================================================")

    owner_token = login("admin", "admin")
    contestant_token = login("contestant", "contestant")

    # 1. Verify /api/v2/auth/me returns admin_tier & media_quota_bytes
    code, me_owner = request_json("GET", "/api/v2/auth/me", token=owner_token)
    assert code == 200 and me_owner["data"]["admin_tier"] == "owner", f"Unexpected owner /me: {me_owner}"
    assert me_owner["data"]["media_quota_bytes"] is None, f"Owner must have null/unlimited quota: {me_owner}"

    code, me_user = request_json("GET", "/api/v2/auth/me", token=contestant_token)
    assert code == 200 and me_user["data"]["admin_tier"] == "none", f"Unexpected user /me: {me_user}"
    assert me_user["data"]["media_quota_bytes"] == 0, f"Regular user must have 0 media quota: {me_user}"
    print_pass("Owner ('owner', unlimited quota) and regular user ('none', 0 quota) verified via /api/v2/auth/me")

    # 2. Verify Regular Users Have ZERO Access to Media Endpoints (403) & Guests (401)
    fake_id = "0" * 64
    for method, ep in [
        ("GET", "/api/v2/admin/media"),
        ("DELETE", f"/api/v2/admin/media/{fake_id}"),
        ("PUT", "/api/v2/admin/media/base-url"),
        ("PUT", "/api/v2/admin/user/contestant/tier"),
    ]:
        g_code, _ = request_json(method, ep, data={})
        assert g_code == 401, f"Guest expected 401 on {method} {ep}, got {g_code}"
        u_code, u_res = request_json(method, ep, data={"media_base_url": "", "admin_tier": "curator"}, token=contestant_token)
        assert u_code == 403, f"Regular user expected 403 on {method} {ep}, got {u_code}: {u_res}"
        assert u_res.get("error") == "You do not have permission to perform this action.", f"Expected sanitized 403 error, got: {u_res}"

    for upload_ep in ["/api/v2/admin/media/upload", "/api/media/upload"]:
        g_code, _ = upload_multipart(upload_ep, "test.txt", b"hello")
        assert g_code == 401, f"Guest upload expected 401 on {upload_ep}, got {g_code}"
        u_code, u_res = upload_multipart(upload_ep, "test.txt", b"hello", "text/plain", token=contestant_token)
        assert u_code == 403, f"Regular user upload expected 403 on {upload_ep}, got {u_code}: {u_res}"
        assert u_res.get("error") == "You do not have permission to perform this action.", f"Expected sanitized 403 error, got: {u_res}"
    print_pass("Unauthenticated (401) & regular user (403) blocks strictly verified across all media endpoints")

    # 3. Verify Owner Customizable Media Base URL & Input Validation
    bad_urls = ["javascript:alert(1)", "data:text/html,hi", "ftp://bad.example.com", "https://bad host/path"]
    for bu in bad_urls:
        b_code, _ = request_json("PUT", "/api/v2/admin/media/base-url", {"media_base_url": bu}, token=owner_token)
        assert b_code == 400, f"Invalid base URL {bu!r} expected 400, got {b_code}"

    custom_base = "https://cdn-media.example.com"
    c_code, c_res = request_json(
        "PUT",
        "/api/v2/admin/media/base-url",
        {"media_base_url": f"{custom_base}/"},
        token=owner_token,
    )
    assert c_code == 200 and c_res["data"]["media_base_url"] == custom_base, f"Base URL save failed: {c_code} {c_res}"
    print_pass("Owner updated Media Base URL to https://cdn-media.example.com & rejected unsafe schemes")

    uploaded_ids = []
    try:
        # 4. Verify Owner Universal File Uploads (*/*), 64-char hex IDs, Dual URLs & Safe /media/:id Serving
        logo_bytes = Path("/home/nomoka/projects/tyyoj/tyyoj-frontend/public/logo.webp").read_bytes()
        test_files = [
            ("brand_logo.webp", logo_bytes, "image/webp", "inline"),
            ("statement.pdf", b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF", "application/pdf", "inline"),
            ("testdata.zip", b"PK\x03\x04\x14\x00\x00\x00dummyzip", "application/zip", "attachment"),
            ("solution.cpp", b"#include <iostream>\nint main(){return 0;}\n", "text/x-c++src", "attachment"),
            ("xss_probe.html", b"<script>alert('xss')</script>", "text/html", "attachment"),
        ]

        for fname, fbytes, ctype, expected_disp in test_files:
            up_code, up_res = upload_multipart("/api/v2/admin/media/upload", fname, fbytes, ctype, token=owner_token)
            assert up_code == 201, f"Upload failed for {fname}: {up_code} {up_res}"
            fid = up_res.get("id", "")
            assert len(fid) == 64 and re.fullmatch(r"[0-9a-f]{64}", fid), f"Expected 64-char hex ID, got {fid!r}"
            uploaded_ids.append(fid)

            assert up_res["relative_url"] == f"/media/{fid}", f"Wrong relative_url: {up_res}"
            assert up_res["absolute_url"] == f"{custom_base}/media/{fid}", f"Wrong absolute_url: {up_res}"
            assert up_res["file_size"] == len(fbytes)

            # Verify /media/<id> serving over Port 80
            s_code, s_hdrs, s_body = fetch_raw(f"/media/{fid}")
            assert s_code == 200, f"GET /media/{fid} failed: {s_code}"
            assert s_body == fbytes, f"Downloaded bytes mismatch for {fname}"
            hdr_lower = {k.lower(): v for k, v in s_hdrs.items()}
            assert hdr_lower.get("x-content-type-options", "").lower() == "nosniff", f"Missing nosniff: {hdr_lower}"
            disp = hdr_lower.get("content-disposition", "")
            assert disp.startswith(expected_disp), f"Expected Content-Disposition {expected_disp} for {fname}, got {disp!r}"

        # Also test legacy /api/media/upload works for authorized owner & invalid /media/ IDs 404
        leg_code, leg_res = upload_multipart("/api/media/upload", "notes.txt", b"legacy ok", "text/plain", token=owner_token)
        assert leg_code == 201 and re.fullmatch(r"[0-9a-f]{64}", leg_res.get("id", "")), f"Legacy upload failed: {leg_res}"
        uploaded_ids.append(leg_res["id"])

        for bad_id in ["short", "Z" * 64, "A" * 64, "bad/path"]:
            b_code, _, _ = fetch_raw(f"/media/{bad_id}")
            assert b_code == 404, f"Expected 404 on /media/{bad_id}, got {b_code}"

        # Owner listing shows unlimited quota & all uploaded files
        l_code, l_res = request_json("GET", "/api/v2/admin/media", token=owner_token)
        assert l_code == 200
        assert l_res["data"]["quota"]["unlimited"] is True
        assert l_res["data"]["quota"]["quota_bytes"] is None
        print_pass("Owner uploaded 6 file types (.webp, .pdf, .zip, .cpp, .html, .txt), verified 64-char hex IDs, dual URLs & XSS-safe headers")

        # 5. Admin Tier Hierarchy & Quota Cap Enforcement (curator with 1024-byte cap)
        suffix = int(time.time()) % 100000
        curator_name = f"curator_{suffix}"
        curator_pass = f"Curator!{suffix}pass"
        register_user(curator_name, curator_pass, f"{curator_name}@tyyoj.org")
        curator_token = login(curator_name, curator_pass)

        # Assign curator tier + 1024 bytes quota by owner
        t_code, t_res = request_json(
            "PUT",
            f"/api/v2/admin/user/{curator_name}/tier",
            {"admin_tier": "curator", "media_quota_bytes": 1024},
            token=owner_token,
        )
        assert t_code == 200 and t_res["data"]["admin_tier"] == "curator", f"Tier assign failed: {t_code} {t_res}"
        assert t_res["data"]["media_quota_bytes"] == 1024

        # Curator uploads 600 bytes -> 201 Created
        c_up1, c_res1 = upload_multipart("/api/v2/admin/media/upload", "small1.bin", b"A" * 600, "application/octet-stream", token=curator_token)
        assert c_up1 == 201, f"Curator within-quota upload failed: {c_up1} {c_res1}"
        cur_id1 = c_res1["id"]
        uploaded_ids.append(cur_id1)

        # Curator tries uploading another 600 bytes -> exceeds 1024 -> 413 Payload Too Large
        c_up2, c_res2 = upload_multipart("/api/v2/admin/media/upload", "small2.bin", b"B" * 600, "application/octet-stream", token=curator_token)
        assert c_up2 in (400, 413), f"Quota exceed expected 413/400, got {c_up2}: {c_res2}"

        # Curator cannot see owner's files, delete owner's file, modify media_base_url, or touch owner account
        c_list_code, c_list_res = request_json("GET", "/api/v2/admin/media", token=curator_token)
        assert c_list_code == 200
        cur_file_ids = {f["id"] for f in c_list_res["data"]["files"]}
        assert cur_id1 in cur_file_ids and uploaded_ids[0] not in cur_file_ids, "Curator should only see own files"

        d_own_code, _ = request_json("DELETE", f"/api/v2/admin/media/{uploaded_ids[0]}", token=curator_token)
        assert d_own_code == 403, f"Curator expected 403 deleting owner media, got {d_own_code}"

        bu_cur_code, _ = request_json("PUT", "/api/v2/admin/media/base-url", {"media_base_url": "https://evil.com"}, token=curator_token)
        assert bu_cur_code == 403, f"Curator expected 403 changing media_base_url, got {bu_cur_code}"

        tier_cur_code, _ = request_json("PUT", "/api/v2/admin/user/admin/tier", {"admin_tier": "none"}, token=curator_token)
        assert tier_cur_code == 403, f"Curator expected 403 modifying owner tier, got {tier_cur_code}"

        perm_cur_code, _ = request_json("POST", "/api/v2/admin/user/admin/permissions", {"permissions": []}, token=curator_token)
        assert perm_cur_code == 403, f"Curator expected 403 modifying owner permissions, got {perm_cur_code}"

        mute_cur_code, _ = request_json("POST", "/api/v2/admin/user/admin/mute", token=curator_token)
        assert mute_cur_code == 403, f"Curator expected 403 muting owner, got {mute_cur_code}"

        # Curator deletes own file -> frees quota -> can upload 900 bytes cleanly
        del_self_code, _ = request_json("DELETE", f"/api/v2/admin/media/{cur_id1}", token=curator_token)
        assert del_self_code == 200
        uploaded_ids.remove(cur_id1)

        c_up3, c_res3 = upload_multipart("/api/v2/admin/media/upload", "small3.bin", b"C" * 900, "application/octet-stream", token=curator_token)
        assert c_up3 == 201, f"Post-delete upload failed: {c_up3} {c_res3}"
        uploaded_ids.append(c_res3["id"])
        print_pass("Admin tier hierarchy, quota enforcement (1024 B), file scoping & owner protections verified")

        # Reset curator to regular user 'none'
        request_json("PUT", f"/api/v2/admin/user/{curator_name}/tier", {"admin_tier": "none"}, token=owner_token)

        # 6. Verify frontend source & production dist/ bundle
        dist_assets = list(Path("/home/nomoka/projects/tyyoj/tyyoj-frontend/dist/assets").glob("*.js"))
        assert dist_assets, "Frontend dist bundle missing"
        bundle = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in dist_assets)
        assert (
            ("/api/v2/admin/media/upload" in bundle or "/api/v2/uploads/init" in bundle)
            and "/api/v2/admin/media/base-url" in bundle
        ), "Admin Media Library missing from frontend bundle"
        assert "admin_tier" in bundle, "admin_tier hierarchy missing from frontend bundle"
        print_pass("Frontend production bundle includes Admin Media Library, Base URL config & Tier controls")

    finally:
        # Clean up test uploads and restore default media_base_url = ""
        for fid in uploaded_ids:
            request_json("DELETE", f"/api/v2/admin/media/{fid}", token=owner_token)
        request_json("PUT", "/api/v2/admin/media/base-url", {"media_base_url": ""}, token=owner_token)

    print("\nALL ADMIN HIERARCHY & MEDIA LIBRARY TESTS PASSED ON PORT 80!")


if __name__ == "__main__":
    main()
