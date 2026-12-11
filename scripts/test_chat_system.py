#!/usr/bin/env python3
"""
Isolated E2E Verification Suite 47:
5-channel realtime Chat system (Global, DM, Org, PvP, Contest), DM privacy & user blocks,
authoritative PvP & Contest anti-cheat external chat locks, contest clarification isolation,
post-contest auto-open discussion, Verified-only lossless WebP chat uploads, rate limits,
admin mutes, and admin audit logs on isolated `tyyoj_test`.
"""

from __future__ import annotations

import os
import struct
import subprocess
import time
import urllib.parse
import zlib

from test_common import (
    api_json,
    http_bytes,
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


def make_test_png(width: int = 24, height: int = 24) -> bytes:
    def chunk(tag: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        for x in range(width):
            raw.extend([(x * 13 + y * 7) % 256, 120, 210, 255])
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b"")


def main() -> None:
    print("==========================================================")
    print("  SUITE 47: 5-CHANNEL REALTIME CHAT & ANTI-CHEAT LOCKS    ")
    print("==========================================================")

    admin_token = login("admin", "admin")
    # Ensure permissive rate limit during functional setup
    api_json(
        "/admin/chat/settings",
        method="PUT",
        data={
            "chat_enabled": True,
            "chat_global_enabled": True,
            "chat_dm_enabled": True,
            "chat_org_enabled": True,
            "chat_pvp_enabled": True,
            "chat_contest_enabled": True,
            "chat_rate_limit_count": 30,
            "chat_rate_limit_window_secs": 10,
        },
        token=admin_token,
    )

    suf = rand_suffix()
    u_a_name = f"chata_{suf}"
    u_b_name = f"chatb_{suf}"
    u_c_name = f"chatc_{suf}"
    pwd = "TyyojChat#12345"

    register_temp_user(u_a_name, pwd)
    register_temp_user(u_b_name, pwd)
    register_temp_user(u_c_name, pwd)

    tok_a = login(u_a_name, pwd)
    tok_b = login(u_b_name, pwd)
    tok_c = login(u_c_name, pwd)
    uid_a = int(api_json("/auth/me", token=tok_a)["data"]["id"])
    uid_b = int(api_json("/auth/me", token=tok_b)["data"]["id"])

    # Ensure at least one public problem exists for PvP matchmaking
    prob_code = f"chatpvp_{suf}"
    api_json(
        "/admin/problems",
        method="POST",
        data={
            "code": prob_code,
            "name": f"Chat PvP Probe {suf}",
            "description": "Print 1.",
            "points": 10,
            "is_public": True,
            "difficulty_rating": 800,
        },
        token=admin_token,
        expected_status=201,
    )

    # Verify A so A can upload images into chat
    api_json(f"/admin/users/{uid_a}/verified", method="PUT", data={"is_verified": True}, token=admin_token)

    # 1. Global Lobby CRUD + Reply + Edit + Reaction + Pin + Soft Delete
    boot_a = api_json("/chat/bootstrap", token=tok_a)["data"]
    global_ch = next(c for c in boot_a["channels"] if c["channel_type"] == "global")
    global_id = global_ch["id"]

    msg1 = api_json(
        f"/chat/channels/{global_id}/messages",
        method="POST",
        data={"content": f"Hello **global** $x^2$ [{suf}]"},
        token=tok_a,
        expected_status=201,
    )["data"]
    msg1_id = int(msg1["id"])
    assert msg1["sender"]["is_verified"] is True

    # Edit message
    edited = api_json(
        f"/chat/messages/{msg1_id}",
        method="PUT",
        data={"content": f"Updated global [{suf}]"},
        token=tok_a,
    )["data"]
    assert "Updated global" in edited["content"]

    # Reply from B
    reply_msg = api_json(
        f"/chat/channels/{global_id}/messages",
        method="POST",
        data={"content": "Reply works", "reply_to_message_id": msg1_id},
        token=tok_b,
        expected_status=201,
    )["data"]
    assert reply_msg["reply_to"]["id"] == msg1_id

    # Toggle emoji reaction ❤️
    react_add = api_json(
        f"/chat/messages/{msg1_id}/reactions",
        method="POST",
        data={"emoji": "❤️"},
        token=tok_b,
    )
    assert any(r["emoji"] == "❤️" and r["count"] == 1 for r in react_add["reactions"])
    react_rm = api_json(
        f"/chat/messages/{msg1_id}/reactions",
        method="POST",
        data={"emoji": "❤️"},
        token=tok_b,
    )
    assert not any(r["emoji"] == "❤️" for r in react_rm["reactions"])

    # Admin Pin & Delete
    pinned = api_json(f"/chat/messages/{msg1_id}/pin", method="POST", token=admin_token)["data"]
    assert pinned["is_pinned"] is True
    api_json(f"/chat/messages/{reply_msg['id']}", method="DELETE", token=admin_token)
    feed = api_json(f"/chat/channels/{global_id}/messages", token=tok_a)["data"]
    del_item = next(m for m in feed["messages"] if m["id"] == reply_msg["id"])
    assert del_item["is_deleted"] is True and del_item["content"] == ""
    print_pass("1. Global chat: send, reply, edit, emoji toggle, pin, and soft-delete")

    # 2. Direct Messages + Read Receipts + Privacy + User Blocks
    dm_open = api_json(
        "/chat/dm",
        method="POST",
        data={"target_username": u_b_name},
        token=tok_a,
    )["data"]
    dm_id = dm_open["id"]

    dm_msg = api_json(
        f"/chat/channels/{dm_id}/messages",
        method="POST",
        data={"content": "Private DM hello"},
        token=tok_a,
        expected_status=201,
    )["data"]
    api_json(
        f"/chat/channels/{dm_id}/read",
        method="POST",
        data={"last_read_message_id": int(dm_msg["id"])},
        token=tok_b,
    )
    dm_feed = api_json(f"/chat/channels/{dm_id}/messages", token=tok_a)["data"]
    assert int(dm_feed["channel"]["peer_last_read_message_id"]) >= int(dm_msg["id"])

    # Privacy: none blocks new DM
    api_json("/chat/privacy", method="PUT", data={"allow_dm": "none"}, token=tok_b)
    dm_none = api_json(
        "/chat/dm",
        method="POST",
        data={"target_username": u_b_name},
        token=tok_c,
        expected_status=403,
    )
    assert dm_none.get("code") == "CHAT_DM_DISABLED"

    # Org channel + org_only DM privacy
    org_slug = f"chatorg-{suf}"
    org_res = api_json(
        "/admin/organizations",
        method="POST",
        data={
            "slug": org_slug,
            "name": f"Chat Org {suf}",
            "short_name": "CO",
            "is_open": True,
        },
        token=admin_token,
        expected_status=200,
    )
    org_id = int((org_res.get("data") or org_res).get("id"))
    for tok in (tok_a, tok_b):
        api_json(f"/organization/{org_slug}/join", method="POST", data={}, token=tok)

    api_json("/chat/privacy", method="PUT", data={"allow_dm": "org_only"}, token=tok_b)
    dm_org_fail = api_json(
        "/chat/dm",
        method="POST",
        data={"target_username": u_b_name},
        token=tok_c,
        expected_status=403,
    )
    assert dm_org_fail.get("code") == "CHAT_DM_ORG_ONLY"
    api_json("/chat/dm", method="POST", data={"target_username": u_b_name}, token=tok_a)

    # User block stops DM sends & opens cleanly
    api_json("/chat/blocks", method="POST", data={"username": u_a_name}, token=tok_b)
    blk_dm_err = api_json(
        f"/chat/channels/{dm_id}/messages",
        method="POST",
        data={"content": "Should be blocked"},
        token=tok_a,
        expected_status=403,
    )
    assert blk_dm_err.get("code") == "CHAT_USER_BLOCKED"
    api_json(f"/chat/blocks/{uid_a}", method="DELETE", token=tok_b)
    api_json("/chat/privacy", method="PUT", data={"allow_dm": "everyone"}, token=tok_b)
    print_pass("2. DM read receipts, privacy policies (everyone/org_only/none) & user blocks")

    # 3. Organization Channel RBAC
    boot_a2 = api_json("/chat/bootstrap", token=tok_a)["data"]
    org_ch = next(c for c in boot_a2["channels"] if c["channel_type"] == "org" and c["organization_id"] == org_id)
    org_ch_id = org_ch["id"]
    api_json(
        f"/chat/channels/{org_ch_id}/messages",
        method="POST",
        data={"content": "Org squad message"},
        token=tok_a,
        expected_status=201,
    )
    api_json(f"/chat/channels/{org_ch_id}/messages", token=tok_c, expected_status=403)
    print_pass("3. Organization chat channel restricted strictly to members")

    # 4. PvP 1v1 Match Anti-Cheat Lock & Match Channel
    api_json(
        f"/admin/pvp/users/{uid_a}/adjust",
        method="POST",
        data={"set_points": 50, "clear_queue_ban": True, "reason": "chat pvp test"},
        token=admin_token,
    )
    api_json(
        f"/admin/pvp/users/{uid_b}/adjust",
        method="POST",
        data={"set_points": 50, "clear_queue_ban": True, "reason": "chat pvp test"},
        token=admin_token,
    )
    api_json("/pvp/queue/join", method="POST", data={"mode": "1v1"}, token=tok_a)
    q_b = api_json("/pvp/queue/join", method="POST", data={"mode": "1v1"}, token=tok_b)
    rc_id = q_b.get("data", {}).get("ready_check_id")
    if not rc_id:
        deadline = time.time() + 8.0
        while time.time() < deadline:
            rc_obj = (api_json("/pvp/active", token=tok_a).get("data") or {}).get("pending_ready_check")
            if rc_obj and rc_obj.get("ready_check_id"):
                rc_id = rc_obj["ready_check_id"]
                break
            time.sleep(0.25)
    assert rc_id, f"Expected pending ready-check between {u_a_name} and {u_b_name}, got {q_b}"

    api_json(f"/pvp/ready-check/{rc_id}/respond", method="POST", data={"action": "accept"}, token=tok_a)
    resp_b = api_json(f"/pvp/ready-check/{rc_id}/respond", method="POST", data={"action": "accept"}, token=tok_b)["data"]
    match_id = resp_b.get("match_id")
    assert match_id, f"Expected active PvP match_id, got {resp_b}"

    # Verify external channels locked with 403 CHAT_LOCKED_IN_PVP
    lock_boot = api_json("/chat/bootstrap", token=tok_a)["data"]
    assert lock_boot["lock_status"]["locked"] is True
    assert lock_boot["lock_status"]["code"] == "CHAT_LOCKED_IN_PVP"
    ext_err = api_json(
        f"/chat/channels/{global_id}/messages",
        method="POST",
        data={"content": "Cheat leak?"},
        token=tok_a,
        expected_status=403,
    )
    assert ext_err.get("code") == "CHAT_LOCKED_IN_PVP"

    # Match chat channel accessible by participants & blocked for outsider C
    pvp_ch = api_json(f"/chat/pvp/{match_id}/channel", token=tok_a)["data"]
    pvp_ch_id = pvp_ch["id"]
    api_json(
        f"/chat/channels/{pvp_ch_id}/messages",
        method="POST",
        data={"content": "GLHF!"},
        token=tok_a,
        expected_status=201,
    )
    api_json(f"/chat/pvp/{match_id}/channel", token=tok_c, expected_status=403)

    # Surrender -> external chat immediately unlocks!
    api_json(f"/pvp/match/{match_id}/surrender", method="POST", data={}, token=tok_a)
    unlocked_boot = api_json("/chat/bootstrap", token=tok_a)["data"]
    assert unlocked_boot["lock_status"]["locked"] is False
    print_pass("4. PvP 1v1 match locks Global/DM/Org (403 CHAT_LOCKED_IN_PVP), allows Match Chat, and unlocks on end")

    # 5. Contest Anti-Cheat Lock + Clarification Isolation + Post-End Auto-Open
    ckey = f"chatcon-{suf}"
    now_epoch = int(time.time())
    start_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_epoch - 600))
    end_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_epoch + 3600))
    api_json(
        "/admin/contests",
        method="POST",
        data={
            "key": ckey,
            "name": f"Chat Contest {suf}",
            "start_time": start_iso,
            "end_time": end_iso,
            "is_public": True,
            "is_rated": False,
            "lock_external_chat": True,
            "contest_chat_mode": "clarification_only",
            "problems": [],
        },
        token=admin_token,
        expected_status=200,
    )
    api_json(f"/contest/{ckey}/register", method="POST", data={"mode": "live"}, token=tok_a)
    api_json(f"/contest/{ckey}/register", method="POST", data={"mode": "live"}, token=tok_c)

    con_boot = api_json("/chat/bootstrap", token=tok_a)["data"]
    assert con_boot["lock_status"]["locked"] is True
    assert con_boot["lock_status"]["code"] == "CHAT_LOCKED_IN_CONTEST"
    con_ext = api_json(
        f"/chat/channels/{global_id}/messages",
        method="POST",
        data={"content": "External leak during contest"},
        token=tok_a,
        expected_status=403,
    )
    assert con_ext.get("code") == "CHAT_LOCKED_IN_CONTEST"

    c_ch = api_json(f"/chat/contest/{ckey}/channel", token=tok_a)["data"]
    assert c_ch["effective_mode"] == "clarification_only"
    c_ch_id = c_ch["id"]

    clar_a = api_json(
        f"/chat/channels/{c_ch_id}/messages",
        method="POST",
        data={"content": f"Private clarification from A {suf}"},
        token=tok_a,
        expected_status=201,
    )["data"]
    assert clar_a["visibility"] == "clarification"

    ann = api_json(
        f"/chat/channels/{c_ch_id}/messages",
        method="POST",
        data={"content": f"Official announcement {suf}", "visibility": "announcement"},
        token=admin_token,
        expected_status=201,
    )["data"]
    assert ann["visibility"] == "announcement"

    # Organizer replies to A's clarification -> private to A + organizer
    clar_reply = api_json(
        f"/chat/channels/{c_ch_id}/messages",
        method="POST",
        data={"content": "Use 64-bit integers", "reply_to_message_id": int(clar_a["id"])},
        token=admin_token,
        expected_status=201,
    )["data"]
    assert clar_reply["visibility"] == "clarification"

    feed_c = api_json(f"/chat/channels/{c_ch_id}/messages", token=tok_c)["data"]["messages"]
    assert any(m["id"] == ann["id"] for m in feed_c), "Contestant C should see public announcements"
    assert not any(m["id"] == clar_a["id"] for m in feed_c), "Contestant C must NEVER see A's clarification!"
    assert not any(m["id"] == clar_reply["id"] for m in feed_c), "Contestant C must NEVER see reply to A!"

    feed_a = api_json(f"/chat/channels/{c_ch_id}/messages", token=tok_a)["data"]["messages"]
    assert any(m["id"] == clar_reply["id"] for m in feed_a)

    # End contest -> unlocks external chat & transitions to open mode
    _psql(f"UPDATE contests SET end_time = NOW() - INTERVAL '1 second' WHERE key = '{ckey}';")
    c_ch_after = api_json(f"/chat/contest/{ckey}/channel", token=tok_a)["data"]
    assert c_ch_after["effective_mode"] == "open"
    post_end_boot = api_json("/chat/bootstrap", token=tok_a)["data"]
    assert post_end_boot["lock_status"]["locked"] is False
    print_pass("5. Contest anti-cheat lock (CHAT_LOCKED_IN_CONTEST), clarification isolation & post-end unlock")

    # 6. Verified-only Chat Image Upload (Lossless WebP) + Shared Quota Pool
    png_bytes = make_test_png()
    post_multipart(
        f"/chat/channels/{global_id}/messages",
        fields=[("content", "Unverified image")],
        files=[("file", "unver.png", "image/png", png_bytes)],
        token=tok_c,
        expected_status=403,
    )
    quota_before = api_json("/media/me", token=tok_a)["data"]["used_bytes"]
    chat_img_msg = post_multipart(
        f"/chat/channels/{global_id}/messages",
        fields=[("content", "Verified lossless WebP attachment")],
        files=[("file", "diagram.png", "image/png", png_bytes)],
        token=tok_a,
        expected_status=201,
    )["data"]
    att = chat_img_msg["attachment"]
    assert att and att["mime_type"] == "image/webp" and att["width"] == 24 and att["height"] == 24
    ct_att, raw_att = http_bytes(att["url"], api_prefix=False)
    assert "image/webp" in ct_att.lower() and raw_att[12:16] == b"VP8L"
    quota_after = api_json("/media/me", token=tok_a)["data"]["used_bytes"]
    assert quota_after - quota_before == len(raw_att)
    print_pass("6. Chat attachment enforces Verified Role, outputs lossless VP8L WebP & shares 50MB pool")

    # 7. Rate Limiting (429), Admin Mutes & Audit Logs
    u_rl_name = f"chatrl_{suf}"
    register_temp_user(u_rl_name, pwd)
    tok_rl = login(u_rl_name, pwd)
    api_json(
        "/admin/chat/settings",
        method="PUT",
        data={"chat_rate_limit_count": 2, "chat_rate_limit_window_secs": 30},
        token=admin_token,
    )
    api_json(f"/chat/channels/{global_id}/messages", method="POST", data={"content": "rl1"}, token=tok_rl, expected_status=201)
    api_json(f"/chat/channels/{global_id}/messages", method="POST", data={"content": "rl2"}, token=tok_rl, expected_status=201)
    rl_hit = api_json(f"/chat/channels/{global_id}/messages", method="POST", data={"content": "rl3"}, token=tok_rl, expected_status=429)
    assert rl_hit.get("code") == "CHAT_RATE_LIMITED"
    api_json(
        "/admin/chat/settings",
        method="PUT",
        data={"chat_rate_limit_count": 30, "chat_rate_limit_window_secs": 10},
        token=admin_token,
    )

    mute_res = api_json(
        "/admin/chat/mutes",
        method="POST",
        data={"user_id": uid_a, "duration_secs": 3600, "reason": "Spam check"},
        token=admin_token,
        expected_status=201,
    )["data"]
    mute_id = int(mute_res["id"])
    muted_err = api_json(
        f"/chat/channels/{global_id}/messages",
        method="POST",
        data={"content": "While muted"},
        token=tok_a,
        expected_status=403,
    )
    assert muted_err.get("code") == "CHAT_MUTED"

    api_json(f"/admin/chat/mutes/{mute_id}/lift", method="POST", data={}, token=admin_token)
    api_json(
        f"/chat/channels/{global_id}/messages",
        method="POST",
        data={"content": "After unmute"},
        token=tok_a,
        expected_status=201,
    )

    audit_mutes = api_json(f"/admin/audit-logs?entity_type=chat_mute&entity_id={mute_id}&limit=10", token=admin_token)["data"]
    assert len(audit_mutes) >= 2, f"Expected audit entries for mute + lift, got {audit_mutes}"
    print_pass("7. Chat rate limit (429), admin mute/unmute, and admin_audit_logs verified")

    print("SUITE 47 PASSED!")


if __name__ == "__main__":
    main()
