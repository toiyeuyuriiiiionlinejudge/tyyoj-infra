#!/usr/bin/env python3
"""
TYYOJ Verification Suite #26:
Active Script-Injection Rejection (400 Bad Request) Across Comments, Blogs,
Support Tickets, Bios & Clarifications + Web GUI Judge Server Creation/Rotation.
"""

import glob
import json
import os
import re
import socket
import struct
import time
import zlib

from test_common import (
    BRIDGE_HOST,
    BRIDGE_PORT,
    ROOT_DIR,
    api_json,
    login,
    print_fail,
    print_pass,
    register_temp_user,
)


def bridge_handshake(judge_name: str, auth_key: str) -> dict:
    """Performs a `!I` + zlib-compressed JSON Bridge handshake."""
    payload = json.dumps({
        "type": "handshake",
        "name": judge_name,
        "key": auth_key,
        "problems": ["aplusb"],
    }).encode("utf-8")
    compressed = zlib.compress(payload)
    packet = struct.pack("!I", len(compressed)) + compressed

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(5)
    sock.connect((BRIDGE_HOST, BRIDGE_PORT))
    try:
        sock.sendall(packet)
        hdr = sock.recv(4)
        if len(hdr) < 4:
            return {"status": "ERROR", "message": "Closed without response"}
        length = struct.unpack("!I", hdr)[0]
        body = b""
        while len(body) < length:
            chunk = sock.recv(length - len(body))
            if not chunk:
                break
            body += chunk
        return json.loads(zlib.decompress(body).decode("utf-8"))
    finally:
        sock.close()


def main() -> None:
    print("==========================================================")
    print("  TYYOJ Script-Injection Blocking & Judge GUI Suite       ")
    print("==========================================================")

    suffix = str(int(time.time()) % 100000)
    uname = f"sec_u_{suffix}"
    pwd = f"SecUser!{suffix}Aa"
    register_temp_user(uname, pwd, email=f"{uname}@tyyoj.org")
    user_tok = login(uname, pwd)
    admin_tok = login("admin", "admin")

    vectors = [
        "<script>alert(1)</script>",
        '<img src=x onerror="alert(1)">',
        "<svg onload=alert(1)>",
        "[x](javascript:alert(1))",
        "<ScR\0iPt>alert(2)</script>",
        "&lt;iframe src=https://evil.invalid&gt;",
    ]

    # 1. Comments reject all active XSS vectors with 400
    for vec in vectors:
        res = api_json(
            "/comments",
            method="POST",
            data={"problem_code": "aplusb", "body": f"Comment probe {vec}"},
            token=user_tok,
            expected_status=400,
        )
        if "not allowed" not in json.dumps(res).lower():
            print_fail(f"Expected 400 script rejection error message for comment, got: {res}")
    comments_after = api_json("/comments?problem=aplusb", expected_status=200).get("data", [])
    for vec in vectors:
        if vec in json.dumps(comments_after):
            print_fail(f"XSS payload {vec!r} persisted in comments!")
    clean_comment = api_json(
        "/comments",
        method="POST",
        data={"problem_code": "aplusb", "body": f"Clean math comment $a + b$ ({suffix})"},
        token=user_tok,
        expected_status=201,
    )
    cid = clean_comment.get("id")
    api_json(
        f"/comments/{cid}",
        method="PUT",
        data={"problem_code": "aplusb", "body": '<img src=x onerror="alert(1)">'},
        token=user_tok,
        expected_status=400,
    )
    print_pass("Comments (POST & PUT) reject all active script-injection vectors with HTTP 400 (0 persisted)")

    # 2. Blog Posts (user + admin endpoints) reject active XSS vectors with 400
    for vec in vectors:
        api_json(
            "/blogs",
            method="POST",
            data={"title": f"Probe {suffix}", "content": f"Content {vec}"},
            token=admin_tok,
            expected_status=400,
        )
        api_json(
            "/admin/blogs",
            method="POST",
            data={"title": f"Admin {vec}", "content": "Clean body"},
            token=admin_tok,
            expected_status=400,
        )
    blogs_after = api_json("/blogs", expected_status=200).get("data", [])
    if f"Probe {suffix}" in json.dumps(blogs_after):
        print_fail("Rejected XSS blog post appeared in /api/v2/blogs!")
    print_pass("Blog creation endpoints reject active script-injection payloads with HTTP 400")

    # 3. Support Tickets & Ticket Replies reject active XSS vectors with 400
    for vec in vectors[:4]:
        api_json(
            "/tickets",
            method="POST",
            data={"title": "Clean Ticket Title", "message": f"Help {vec}"},
            token=user_tok,
            expected_status=400,
        )
    ticket_created = api_json(
        "/tickets",
        method="POST",
        data={"title": f"Clean Support {suffix}", "message": "Legitimate inquiry with $O(N)$ math."},
        token=user_tok,
        expected_status=201,
    )
    tid = ticket_created.get("ticket_id")
    api_json(
        f"/tickets/{tid}/reply",
        method="POST",
        data={"message": '<img src=x onerror="alert(1)">'},
        token=user_tok,
        expected_status=400,
    )
    api_json(
        f"/admin/tickets/{tid}/reply",
        method="POST",
        data={"message": "<svg onload=alert(1)>"},
        token=admin_tok,
        expected_status=400,
    )
    print_pass("Support tickets and user/admin ticket replies block active script injection with HTTP 400")

    # 4. User Bio & Problem Statements enforce 400 rejection while allowing math
    api_json(
        "/user/settings",
        method="PATCH",
        data={"about": '<img src=x onerror="alert(1)">'},
        token=user_tok,
        expected_status=400,
    )
    api_json(
        "/user/settings",
        method="PATCH",
        data={"about": "Solving problems with $a < b$ and **KaTeX**!"},
        token=user_tok,
        expected_status=200,
    )
    # Contest clarifications/announcements, org settings, and problem updates block script injection
    api_json(
        "/contest/tyyoj-round-1/clarifications",
        method="POST",
        data={"question": "<script>alert(1)</script>"},
        token=admin_tok,
        expected_status=400,
    )
    api_json(
        "/admin/contests/tyyoj-round-1/announcements",
        method="POST",
        data={"title": "Clean Announcement", "content": '<iframe src="https://evil.invalid"></iframe>'},
        token=admin_tok,
        expected_status=400,
    )
    api_json(
        "/admin/problems/aplusb",
        method="PUT",
        data={"description": "<svg onload=alert(1)>"},
        token=admin_tok,
        expected_status=400,
    )
    api_json(
        "/organization/vnoi/settings",
        method="PUT",
        data={"about": "[click](javascript:alert(1))"},
        token=admin_tok,
        expected_status=400,
    )
    print_pass("Profile bio, problems, orgs, and contest clarif/announcements reject script injection (400) while preserving math")

    # 5. Web GUI Judge Creation, Provisioning, Key Rotation, Deletion & RBAC
    api_json(
        "/admin/judges",
        method="POST",
        data={"name": f"unauth-j-{suffix}"},
        token=None,
        expected_status=401,
    )
    api_json(
        "/admin/judges",
        method="POST",
        data={"name": f"forbidden-j-{suffix}"},
        token=user_tok,
        expected_status=403,
    )

    judge_name = f"gui-test-{suffix}"
    manual_judge_name = f"gui-manual-{suffix}"
    # Clean up pre-existing leftover if an earlier interrupted test left it behind
    existing_judges = api_json("/admin/judges", token=admin_tok, expected_status=200).get("data", [])
    for ej in existing_judges:
        if ej.get("name") in (judge_name, manual_judge_name, "tyyoj-judge-gui-test") and ej.get("id"):
            api_json(f"/admin/judges/{ej['id']}", method="DELETE", token=admin_tok, expected_status=200)

    def assert_safe_podman_command(cmd: str) -> None:
        if (
            "localhost/tyyoj-judge:latest" not in cmd
            or re.search(r"(^|\s)tyyoj-judge:latest(\s|$)", cmd) is not None
            or "--pull=never" not in cmd
            or "--network=host" not in cmd
            or 'TYYOJ_BRIDGE_HOST="127.0.0.1"' not in cmd
            or re.search(r"-v\s+\S+:/var/problems:ro\b", cmd) is None
        ):
            print_fail(f"Unsafe or malformed podman_command snippet: {cmd!r}")

    created = api_json(
        "/admin/judges",
        method="POST",
        data={
            "name": judge_name,
            "description": "E2E Provisioned Worker",
            "supported_languages": ["CPP14", "PY3", "JAVA"],
            "is_blocked": False,
        },
        token=admin_tok,
        expected_status=201,
    )
    auth_key = created.get("auth_key", "")
    jid = created.get("id") or created.get("judge", {}).get("id")
    pod_cmd = created.get("podman_command", "")
    if (
        not re.fullmatch(r"[0-9a-f]{64}", auth_key)
        or not jid
        or judge_name not in created.get("judge_yml", "")
        or auth_key not in pod_cmd
        or created.get("container_name") != f"tyyoj-judge-{judge_name}"
        or not isinstance(created.get("container_provisioned"), bool)
        or "container_error" not in created
    ):
        print_fail(f"Invalid judge creation response: {created}")
    if not created["container_provisioned"]:
        c_err = created.get("container_error")
        if not isinstance(c_err, str) or not c_err.strip():
            print_fail(f"Expected non-empty container_error when unprovisioned: {created}")
    assert_safe_podman_command(pod_cmd)

    # RBAC and retry validation for /admin/judges/{id}/provision-container
    api_json(
        f"/admin/judges/{jid}/provision-container",
        method="POST",
        data={},
        token=None,
        expected_status=401,
    )
    api_json(
        f"/admin/judges/{jid}/provision-container",
        method="POST",
        data={},
        token=user_tok,
        expected_status=403,
    )
    api_json(
        f"/admin/judges/{jid}/provision-container",
        method="POST",
        data={"auth_key": "0" * 64},
        token=admin_tok,
        expected_status=400,
    )
    prov_same = api_json(
        f"/admin/judges/{jid}/provision-container",
        method="POST",
        data={"auth_key": auth_key},
        token=admin_tok,
        expected_status=200,
    )
    if (
        prov_same.get("key_rotated") is not False
        or prov_same.get("container_name") != f"tyyoj-judge-{judge_name}"
        or not isinstance(prov_same.get("container_provisioned"), bool)
    ):
        print_fail(f"Unexpected provision-container (matching key) response: {prov_same}")
    assert_safe_podman_command(prov_same.get("podman_command", ""))

    # Duplicate name -> 409/400
    api_json(
        "/admin/judges",
        method="POST",
        data={"name": judge_name},
        token=admin_tok,
        expected_status=409,
    )

    # Visible on /api/v2/status and /api/v2/admin/judges WITHOUT leaking plaintext auth_key
    pub_status = api_json("/status", expected_status=200).get("data", [])
    adm_judges = api_json("/admin/judges", token=admin_tok, expected_status=200).get("data", [])
    if not any(j.get("name") == judge_name for j in pub_status):
        print_fail(f"Newly created judge missing from /api/v2/status: {pub_status}")
    if not any(j.get("name") == judge_name for j in adm_judges):
        print_fail(f"Newly created judge missing from /api/v2/admin/judges: {adm_judges}")
    if auth_key in json.dumps(pub_status) or auth_key in json.dumps(adm_judges):
        print_fail("LEAKED raw judge auth_key in /status or /admin/judges listing!")

    # Bridge Port 9999 handshake accepts generated key and rejects wrong/legacy key
    hs_bad = bridge_handshake(judge_name, "judge-secret-key-tyyoj")
    hs_ok = bridge_handshake(judge_name, auth_key)
    ok_inner = hs_ok.get("HandshakeResponse") or hs_ok
    bad_inner = hs_bad.get("HandshakeResponse") or hs_bad
    if bad_inner.get("status") != "ERROR" or ok_inner.get("status") != "OK":
        print_fail(f"Bridge auth verification failed: bad={hs_bad}, ok={hs_ok}")
    print_pass(f"Created judge '{judge_name}' (#{jid}), verified qualified Podman command & Port 9999 Bridge auth")

    # Update supported languages & description
    upd = api_json(
        f"/admin/judges/{jid}",
        method="PUT",
        data={"description": "Updated Worker Desc", "supported_languages": ["CPP14", "PY3"]},
        token=admin_tok,
        expected_status=200,
    ).get("judge", {})
    if upd.get("languages") != ["CPP14", "PY3"] or upd.get("description") != "Updated Worker Desc":
        print_fail(f"PUT /admin/judges/{jid} failed: {upd}")

    # Regenerate Key invalidates old key on Bridge & accepts new key
    rot = api_json(
        f"/admin/judges/{jid}/regenerate-key",
        method="POST",
        token=admin_tok,
        expected_status=200,
    )
    new_key = rot.get("auth_key", "")
    if not re.fullmatch(r"[0-9a-f]{64}", new_key) or new_key == auth_key:
        print_fail(f"Invalid rotated key: {rot}")
    assert_safe_podman_command(rot.get("podman_command", ""))
    hs_stale = bridge_handshake(judge_name, auth_key)
    hs_new = bridge_handshake(judge_name, new_key)
    if (hs_stale.get("HandshakeResponse") or hs_stale).get("status") != "ERROR":
        print_fail(f"Old rotated judge key still accepted by bridge: {hs_stale}")
    if (hs_new.get("HandshakeResponse") or hs_new).get("status") != "OK":
        print_fail(f"New rotated judge key rejected by bridge: {hs_new}")

    # Provision-container with empty body auto-rotates key cleanly
    prov_rot = api_json(
        f"/admin/judges/{jid}/provision-container",
        method="POST",
        data={},
        token=admin_tok,
        expected_status=200,
    )
    prov_key = prov_rot.get("auth_key", "")
    if (
        prov_rot.get("key_rotated") is not True
        or not re.fullmatch(r"[0-9a-f]{64}", prov_key)
        or prov_key == new_key
        or not isinstance(prov_rot.get("container_provisioned"), bool)
    ):
        print_fail(f"Unexpected empty provision-container key-rotation response: {prov_rot}")
    assert_safe_podman_command(prov_rot.get("podman_command", ""))
    hs_prev = bridge_handshake(judge_name, new_key)
    hs_prov = bridge_handshake(judge_name, prov_key)
    if (hs_prev.get("HandshakeResponse") or hs_prev).get("status") != "ERROR":
        print_fail(f"Previous key still accepted after provision-container rotation: {hs_prev}")
    if (hs_prov.get("HandshakeResponse") or hs_prov).get("status") != "OK":
        print_fail(f"Rotated provision-container key rejected by bridge: {hs_prov}")

    # Toggle-block revokes bridge handshake until unblocked
    blk = api_json(f"/admin/judge/{judge_name}/toggle-block", method="POST", token=admin_tok, expected_status=200)
    if not blk.get("is_blocked"):
        print_fail(f"Expected is_blocked=true after toggle-block: {blk}")
    hs_blocked = bridge_handshake(judge_name, prov_key)
    if (hs_blocked.get("HandshakeResponse") or hs_blocked).get("status") != "ERROR":
        print_fail(f"Blocked judge still accepted on Bridge: {hs_blocked}")
    unblk = api_json(f"/admin/judge/{judge_name}/toggle-block", method="POST", token=admin_tok, expected_status=200)
    if unblk.get("is_blocked"):
        print_fail(f"Expected is_blocked=false after second toggle-block: {unblk}")
    hs_unblocked = bridge_handshake(judge_name, prov_key)
    if (hs_unblocked.get("HandshakeResponse") or hs_unblocked).get("status") != "OK":
        print_fail(f"Unblocked judge rejected on Bridge: {hs_unblocked}")
    print_pass("Updated judge metadata, verified key/provision rotation, and verified block/unblock enforcement")

    # Manual-mode judge creation (auto_start_container=False) skips container launch cleanly
    manual_created = api_json(
        "/admin/judges",
        method="POST",
        data={
            "name": manual_judge_name,
            "auto_start_container": False,
        },
        token=admin_tok,
        expected_status=201,
    )
    manual_id = manual_created.get("id")
    if (
        not manual_id
        or manual_created.get("container_provisioned") is not False
        or manual_created.get("container_error") is not None
    ):
        print_fail(f"Expected skipped auto-start for manual judge: {manual_created}")
    assert_safe_podman_command(manual_created.get("podman_command", ""))
    del_manual = api_json(f"/admin/judges/{manual_id}", method="DELETE", token=admin_tok, expected_status=200)
    if "container_removed" not in del_manual:
        print_fail(f"Expected container_removed key on DELETE judge response: {del_manual}")

    # Delete judge cleanly
    del_main = api_json(f"/admin/judges/{jid}", method="DELETE", token=admin_tok, expected_status=200)
    if "container_removed" not in del_main:
        print_fail(f"Expected container_removed key on DELETE judge response: {del_main}")
    after_del = api_json("/admin/judges", token=admin_tok, expected_status=200).get("data", [])
    if any(j.get("name") == judge_name for j in after_del):
        print_fail(f"Deleted judge {judge_name} still present in /admin/judges")
    print_pass("Deleted test judges cleanly and verified removal")

    # Frontend production bundle check for Judge GUI markers
    js_bundles = glob.glob(os.path.join(ROOT_DIR, "tyyoj-frontend/dist/assets/*.js"))
    bundle_text = "".join(open(p, encoding="utf-8", errors="ignore").read() for p in js_bundles)
    for marker in [
        "/api/v2/admin/judges",
        "regenerate-key",
        "provision-container",
        "--pull=never",
        "Auto-start local judge worker container",
        "Retry Auto-Start",
        "judge.yml",
        "Create Judge Server",
    ]:
        if marker not in bundle_text:
            print_fail(f"Frontend dist bundle missing Judge GUI marker: {marker}")
    print_pass("Frontend production bundle includes bilingual Judge Creation & Auto-Provisioning GUI")

    print("\n==========================================================")
    print("  ALL SCRIPT BLOCKING & JUDGE GUI TESTS PASSED!           ")
    print("==========================================================")


if __name__ == "__main__":
    main()
