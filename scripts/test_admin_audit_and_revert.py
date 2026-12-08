#!/usr/bin/env python3
"""
TYYOJ Verification Suite #43:
  1. Server-computed Problem `can_edit` capability + Edit RBAC (`owner`, `super_admin`,
     assigned author vs `403`/hidden for regular user, unprivileged `curator`, guest).
  2. Strict Owner / Super-Admin RBAC on `/api/v2/admin/audit-logs*` (`401` guest,
     `403` regular user / `curator` / `content_admin`), plus append-only no-DELETE guard.
  3. Full Problem lifecycle (`create -> update V1 -> update V2 -> detail & diffs ->
     revert-preview -> revert`), verifying live state restoration and linked `action='revert'`.
  4. Problem Checker snapshot & auto-recompile (`V1 -> V2 -> revert` restoring V1 source
     and `checker_status == 'compiled'`).
  5. Contest & Site Settings (`site_name`, `default_time_limit`) edit & safe revert.
  6. Non-revertible actions (Media upload/delete, Problem ZIP upload, Judge auth-key rotation,
     Cloudflared tunnel token redaction) + secret scrubbing + User Self-Lockout guard.
  7. Compiled frontend production bundle verification for Edit button & Audit Log UI markers.
"""

from __future__ import annotations

import base64
import glob
import io
import json
import os
import re
import zipfile

from test_common import (
    BASE_URL,
    ROOT_DIR,
    api_json,
    assert_sanitized,
    http_raw,
    login,
    post_multipart,
    print_fail,
    print_pass,
    rand_suffix,
)

AUDIT_ID_RE = re.compile(r"^AUD-\d{8}-[A-F0-9]{6}$")
TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)

CHECKER_V1_CPP = r'''
#include "testlib.h"
#include <string>
int main(int argc, char* argv[]) {
    registerTestlibCmd(argc, argv);
    std::string a = ans.readWord();
    std::string b = ouf.readWord();
    if (a == b) quitf(_ok, "CHECKER_V1_MATCH");
    quitf(_wa, "CHECKER_V1_MISMATCH");
}
'''

CHECKER_V2_CPP = r'''
#include "testlib.h"
#include <string>
int main(int argc, char* argv[]) {
    registerTestlibCmd(argc, argv);
    std::string a = ans.readWord();
    std::string b = ouf.readWord();
    if (a == b) quitf(_ok, "CHECKER_V2_MATCH");
    quitf(_wa, "CHECKER_V2_MISMATCH");
}
'''


def _create_staff_user(owner_tok: str, role_tier: str, prefix: str) -> tuple[int, str, str]:
    uname = f"{prefix}_{rand_suffix(6)}"
    pwd = f"TyyojAudit!2026_{rand_suffix(4)}"
    created = api_json(
        "/admin/users",
        method="POST",
        token=owner_tok,
        expected_status=201,
        data={
            "username": uname,
            "first_name": "Audit",
            "last_name": role_tier,
            "email": f"{uname}@example.com",
            "password": pwd,
            "is_active": True,
            "admin_tier": role_tier,
        },
    )
    data_obj = created.get("data") if isinstance(created.get("data"), dict) else {}
    user_obj = (
        data_obj.get("user")
        if isinstance(data_obj.get("user"), dict)
        else created.get("user")
        if isinstance(created.get("user"), dict)
        else data_obj or created
    )
    uid = int((user_obj or {}).get("id") or 0)
    if uid <= 0:
        print_fail(f"Failed creating test user {uname}: {created}")
    tok = login(uname, pwd)
    return uid, uname, tok


def _make_sample_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("1.in", "2 3\n")
        zf.writestr("1.out", "5\n")
    return buf.getvalue()


def main() -> None:
    print("==========================================================")
    print("  TYYOJ PROBLEM EDIT RBAC, AUDIT LOG & SAFE REVERT SUITE  ")
    print("==========================================================")

    owner_tok = login("admin", "admin")
    user_tok = login("contestant", "contestant")
    _, curator_uname, curator_tok = _create_staff_user(owner_tok, "curator", "aud_cur")
    _, cadmin_uname, cadmin_tok = _create_staff_user(owner_tok, "content_admin", "aud_cadmin")
    sadmin_id, sadmin_uname, sadmin_tok = _create_staff_user(owner_tok, "super_admin", "aud_sadmin")

    suf = rand_suffix(6).upper()
    prob_code = f"AUDPROB_{suf}"
    contest_key = f"AUDCON_{suf}"
    judge_name = f"audjudge_{suf.lower()}"
    created_judge_id: int | None = None
    uploaded_media_id: str | None = None

    # Save baseline settings to restore safely on cleanup even if anything fails
    orig_settings = api_json("/admin/settings", token=owner_tok, expected_status=200).get("data", {})

    try:
        # [1/7] Problem `can_edit` + Edit RBAC parity
        print("[1/7] Verifying server-computed `can_edit` & Edit endpoint RBAC...")
        api_json(
            "/admin/problems",
            method="POST",
            token=owner_tok,
            expected_status=201,
            data={
                "code": prob_code,
                "name": "Audit Target V0",
                "description": "Initial problem description",
                "time_limit": 1.0,
                "memory_limit": 262144,
                "points": 100,
                "is_public": True,
                "difficulty_rating": 1200,
            },
        )

        guest_detail = api_json(f"/problem/{prob_code}", expected_status=200).get("data", {})
        if guest_detail.get("can_edit") is not False:
            print_fail(f"Expected guest can_edit=False, got {guest_detail.get('can_edit')}")

        user_detail = api_json(f"/problem/{prob_code}", token=user_tok, expected_status=200).get("data", {})
        if user_detail.get("can_edit") is not False:
            print_fail(f"Expected regular user can_edit=False, got {user_detail.get('can_edit')}")

        curator_detail = api_json(f"/problem/{prob_code}", token=curator_tok, expected_status=200).get("data", {})
        if curator_detail.get("can_edit") is not False:
            print_fail(
                f"Expected unprivileged curator can_edit=False, got {curator_detail.get('can_edit')}"
            )

        owner_detail = api_json(f"/problem/{prob_code}", token=owner_tok, expected_status=200).get("data", {})
        sadmin_detail = api_json(f"/problem/{prob_code}", token=sadmin_tok, expected_status=200).get("data", {})
        if owner_detail.get("can_edit") is not True or sadmin_detail.get("can_edit") is not True:
            print_fail(
                f"Expected owner & super_admin can_edit=True, got owner={owner_detail.get('can_edit')} super_admin={sadmin_detail.get('can_edit')}"
            )

        for label, tok in [
            ("regular user", user_tok),
            ("unprivileged curator", curator_tok),
        ]:
            api_json(
                f"/admin/problems/{prob_code}",
                method="PUT",
                token=tok,
                expected_status=403,
                data={"name": "Unauthorized edit attempt"},
            )
            print_pass(f"Blocked unauthorized problem edit for {label} (403)")

        # Assigning curator_uname explicitly as problem author grants can_edit=True & PUT 200
        api_json(
            f"/admin/problems/{prob_code}",
            method="PUT",
            token=owner_tok,
            expected_status=200,
            data={"authors": [curator_uname]},
        )
        assigned_detail = api_json(f"/problem/{prob_code}", token=curator_tok, expected_status=200).get("data", {})
        if assigned_detail.get("can_edit") is not True:
            print_fail(f"Expected assigned problem author can_edit=True, got {assigned_detail}")
        api_json(
            f"/admin/problems/{prob_code}",
            method="PUT",
            token=curator_tok,
            expected_status=200,
            data={"name": "Audit Target V1 By Author"},
        )
        print_pass("Problem `can_edit` and explicit author edit authorization verified")

        # [2/7] Strict RequireGlobalAdmin RBAC & Append-Only Audit Log Enforcement
        print("[2/7] Verifying strict Owner/Super-Admin RBAC and immutable append-only logs...")
        for path in [
            "/api/v2/admin/audit-logs",
            "/api/v2/admin/audit-logs/1",
            "/api/v2/admin/audit-logs/1/revert-preview",
        ]:
            st_g, _, _ = http_raw("GET", path, base_url=BASE_URL)
            if st_g != 401:
                print_fail(f"Guest GET {path} expected 401, got {st_g}")
            for role_lbl, tok in [
                ("regular", user_tok),
                ("curator", curator_tok),
                ("content_admin", cadmin_tok),
            ]:
                st_r, _ = http_raw("GET", path, headers={"Authorization": f"Bearer {tok}"}, base_url=BASE_URL)[0], None
                if st_r != 403:
                    print_fail(f"{role_lbl} GET {path} expected 403, got {st_r}")

        for role_lbl, tok, exp in [
            ("guest", None, 401),
            ("regular", user_tok, 403),
            ("content_admin", cadmin_tok, 403),
        ]:
            hdrs = {"Authorization": f"Bearer {tok}"} if tok else {}
            st_p, _, _ = http_raw(
                "POST",
                "/api/v2/admin/audit-logs/1/revert",
                body={},
                headers=hdrs,
                base_url=BASE_URL,
            )
            if st_p != exp:
                print_fail(f"{role_lbl} POST revert expected {exp}, got {st_p}")

        # Verify DELETE endpoint is strictly absent (append-only guarantee)
        st_del, _, _ = http_raw(
            "DELETE",
            "/api/v2/admin/audit-logs/1",
            headers={"Authorization": f"Bearer {owner_tok}"},
            base_url=BASE_URL,
        )
        if st_del not in (404, 405):
            print_fail(f"Expected DELETE /admin/audit-logs/1 rejected (404/405), got {st_del}")

        sadmin_list = api_json("/admin/audit-logs?per_page=10", token=sadmin_tok, expected_status=200)
        if not isinstance(sadmin_list.get("data"), list) or not isinstance(sadmin_list.get("summary"), dict):
            print_fail(f"Unexpected super_admin audit-logs payload: {sadmin_list}")
        print_pass("Audit log RBAC & append-only immutability verified")

        # [3/7] Problem Update V1 -> V2 -> Detail Diffs -> Revert Preview -> Transactional Revert
        print("[3/7] Verifying Problem edit diff inspection and safe transactional revert...")
        api_json(
            f"/admin/problems/{prob_code}",
            method="PUT",
            token=owner_tok,
            expected_status=200,
            data={
                "name": "Problem Stable V1",
                "points": 100,
                "time_limit": 1.0,
                "difficulty_rating": 1200,
            },
        )
        api_json(
            f"/admin/problems/{prob_code}",
            method="PUT",
            token=owner_tok,
            expected_status=200,
            data={
                "name": "Problem Overwritten V2",
                "points": 250,
                "time_limit": 2.5,
                "difficulty_rating": 2000,
            },
        )

        logs_res = api_json(
            f"/admin/audit-logs?entity_type=problem&entity_id={prob_code}&action=update",
            token=owner_tok,
            expected_status=200,
        )
        prob_logs = logs_res.get("data") or []
        if not prob_logs:
            print_fail(f"Expected problem update audit entries for {prob_code}, got empty list")
        latest_prob_log = prob_logs[0]
        v2_aud_id = latest_prob_log.get("audit_id", "")
        if not AUDIT_ID_RE.match(v2_aud_id):
            print_fail(f"Invalid audit_id format: {v2_aud_id}")
        if not latest_prob_log.get("revertible"):
            print_fail(f"Expected problem update log to be revertible: {latest_prob_log}")

        detail_res = api_json(f"/admin/audit-logs/{v2_aud_id}", token=owner_tok, expected_status=200).get("data", {})
        diffs = detail_res.get("diffs") or []
        diff_map = {d["field"]: d for d in diffs}
        for req_field in ("name", "points", "time_limit", "difficulty_rating"):
            if req_field not in diff_map:
                print_fail(f"Missing expected diff field '{req_field}' in {diffs}")
        if diff_map["points"]["before"] != 100 or diff_map["points"]["after"] != 250:
            print_fail(f"Unexpected points diff before/after: {diff_map['points']}")

        preview_res = api_json(
            f"/admin/audit-logs/{v2_aud_id}/revert-preview",
            token=owner_tok,
            expected_status=200,
        ).get("data", {})
        if not preview_res.get("can_revert"):
            print_fail(f"Expected can_revert=True in preview: {preview_res}")
        prev_diffs = {d["field"]: d for d in (preview_res.get("diffs") or [])}
        if prev_diffs.get("points", {}).get("before") != 250 or prev_diffs.get("points", {}).get("after") != 100:
            print_fail(f"Unexpected revert-preview points diff: {prev_diffs.get('points')}")

        rev_res = api_json(
            f"/admin/audit-logs/{v2_aud_id}/revert",
            method="POST",
            token=owner_tok,
            expected_status=200,
            data={"note": "Restore stable V1 metadata"},
        ).get("data", {})
        rev_aud_id = rev_res.get("revert_audit_id", "")
        if not AUDIT_ID_RE.match(rev_aud_id):
            print_fail(f"Expected new revert AUD-... id, got {rev_res}")

        restored_prob = api_json(f"/problem/{prob_code}", token=owner_tok, expected_status=200).get("data", {})
        if (
            restored_prob.get("name") != "Problem Stable V1"
            or restored_prob.get("points") != 100
            or abs(float(restored_prob.get("time_limit", 0)) - 1.0) > 1e-6
            or restored_prob.get("difficulty_rating") != 1200
        ):
            print_fail(f"Problem state mismatch after revert: {restored_prob}")

        # Verify new action='revert' audit record links back to v2_aud_id
        rev_detail = api_json(f"/admin/audit-logs/{rev_aud_id}", token=owner_tok, expected_status=200).get("data", {})
        if (
            rev_detail.get("action") != "revert"
            or rev_detail.get("reverted_from_audit_id") != v2_aud_id
        ):
            print_fail(f"Revert entry missing back-link: {rev_detail}")
        print_pass(f"Problem metadata diff preview & revert verified ({v2_aud_id} -> {rev_aud_id})")

        # [4/7] Problem Checker Snapshot + Auto-Recompile on Revert
        print("[4/7] Verifying Problem Checker source diff & automatic recompile on revert...")
        chk1 = api_json(
            f"/admin/problems/{prob_code}/checker",
            method="POST",
            token=owner_tok,
            expected_status=200,
            data={"filename": "check.cpp", "checker": "custom", "source_code": CHECKER_V1_CPP},
        )
        if not chk1.get("valid") or chk1.get("status") != "compiled":
            print_fail(f"Checker V1 compile failed: {chk1}")

        chk2 = api_json(
            f"/admin/problems/{prob_code}/checker",
            method="POST",
            token=owner_tok,
            expected_status=200,
            data={"filename": "check.cpp", "checker": "custom", "source_code": CHECKER_V2_CPP},
        )
        if not chk2.get("valid") or chk2.get("status") != "compiled":
            print_fail(f"Checker V2 compile failed: {chk2}")

        chk_logs = api_json(
            f"/admin/audit-logs?entity_type=problem_checker&entity_id={prob_code}",
            token=owner_tok,
            expected_status=200,
        ).get("data", [])
        if not chk_logs:
            print_fail(f"Missing problem_checker audit log for {prob_code}")
        chk_v2_aud = chk_logs[0]["audit_id"]
        chk_rev = api_json(
            f"/admin/audit-logs/{chk_v2_aud}/revert",
            method="POST",
            token=owner_tok,
            expected_status=200,
            data={"note": "Restore checker V1"},
        ).get("data", {})
        comp = chk_rev.get("checker_compile") or {}
        if comp.get("valid") is not True or comp.get("status") != "compiled":
            print_fail(f"Expected automatic checker recompile valid=True on revert, got {chk_rev}")
        pdata_after = api_json(f"/admin/problems/{prob_code}/data", token=owner_tok, expected_status=200).get("data", {})
        if "CHECKER_V1_MATCH" not in (pdata_after.get("checker_source") or ""):
            print_fail(f"Expected V1 checker source restored on disk/API, got {pdata_after}")
        print_pass(f"Problem Checker snapshot revert & auto-recompile verified ({chk_v2_aud})")

        # [5/7] Contest & Site Settings Lifecycle + Revert
        print("[5/7] Verifying Contest and Site Settings edits & reverts...")
        api_json(
            "/admin/contests",
            method="POST",
            token=owner_tok,
            expected_status=200,
            data={
                "key": contest_key,
                "name": "Contest Original Title",
                "start_time": "2027-01-01T00:00:00Z",
                "end_time": "2027-01-01T03:00:00Z",
                "is_public": True,
                "is_rated": True,
            },
        )
        api_json(
            f"/admin/contests/{contest_key}",
            method="PUT",
            token=owner_tok,
            expected_status=200,
            data={
                "name": "Contest Modified V2",
                "is_rated": False,
            },
        )
        con_logs = api_json(
            f"/admin/audit-logs?entity_type=contest&entity_id={contest_key}&action=update",
            token=owner_tok,
            expected_status=200,
        ).get("data", [])
        if not con_logs:
            print_fail("Missing contest update audit log")
        api_json(
            f"/admin/audit-logs/{con_logs[0]['audit_id']}/revert",
            method="POST",
            token=owner_tok,
            expected_status=200,
            data={},
        )
        con_after = api_json(f"/admin/contests/{contest_key}", token=owner_tok, expected_status=200).get("data", {})
        if con_after.get("name") != "Contest Original Title" or con_after.get("is_rated") is not True:
            print_fail(f"Contest revert failed to restore state: {con_after}")

        # Site Settings edit & revert
        orig_site_name = orig_settings.get("site_name") or "Toi Yêu Yuri Online Judge"
        orig_tl = float(orig_settings.get("default_time_limit") or 2.0)
        api_json(
            "/admin/settings",
            method="PUT",
            token=owner_tok,
            expected_status=200,
            data={"site_name": f"TYYOJ Temp {suf}", "default_time_limit": 4.25},
        )
        set_logs = api_json(
            "/admin/audit-logs?entity_type=site_settings&action=update",
            token=owner_tok,
            expected_status=200,
        ).get("data", [])
        if not set_logs:
            print_fail("Missing site_settings audit log")
        api_json(
            f"/admin/audit-logs/{set_logs[0]['audit_id']}/revert",
            method="POST",
            token=owner_tok,
            expected_status=200,
            data={},
        )
        restored_settings = api_json("/admin/settings", token=owner_tok, expected_status=200).get("data", {})
        if (
            restored_settings.get("site_name") != orig_site_name
            or abs(float(restored_settings.get("default_time_limit", 0)) - orig_tl) > 1e-6
        ):
            print_fail(f"Site settings revert mismatch: {restored_settings} vs orig {orig_settings}")
        print_pass("Contest & Site Settings revert verified")

        # [6/7] Non-Revertible Logs (Media, Problem Data ZIP, Secret Scrubbing) & User Self-Lockout Guard
        print("[6/7] Verifying non-revertible logs, secret scrubbing, and self-lockout protection...")
        up_media = post_multipart(
            "/admin/media/upload",
            files=[("file", f"aud_pixel_{suf}.png", "image/png", TINY_PNG)],
            token=owner_tok,
            expected_status=201,
        )
        uploaded_media_id = up_media.get("id")
        media_logs = api_json(
            f"/admin/audit-logs?entity_type=media&entity_id={uploaded_media_id}",
            token=owner_tok,
            expected_status=200,
        ).get("data", [])
        if not media_logs or media_logs[0].get("revertible") is not False:
            print_fail(f"Expected non-revertible media log, got {media_logs}")
        st_rev_media, _, _ = http_raw(
            "POST",
            f"/api/v2/admin/audit-logs/{media_logs[0]['audit_id']}/revert",
            body={},
            headers={"Authorization": f"Bearer {owner_tok}"},
            base_url=BASE_URL,
        )
        if st_rev_media != 400:
            print_fail(f"Expected 400 reverting non-revertible media log, got {st_rev_media}")

        # Problem Data ZIP upload -> non-revertible metadata only
        post_multipart(
            f"/admin/problems/{prob_code}/data/upload",
            files=[("zip_file", "sample.zip", "application/zip", _make_sample_zip())],
            token=owner_tok,
            expected_status=200,
        )
        pdata_logs = api_json(
            f"/admin/audit-logs?entity_type=problem_data&entity_id={prob_code}",
            token=owner_tok,
            expected_status=200,
        ).get("data", [])
        if not pdata_logs or pdata_logs[0].get("revertible") is not False:
            print_fail(f"Expected non-revertible problem_data log, got {pdata_logs}")

        # Judge create + key rotation secret scrubbing check
        created_judge = api_json(
            "/admin/judges",
            method="POST",
            token=owner_tok,
            expected_status=201,
            data={"name": judge_name, "auto_start": False, "auto_start_container": False},
        )
        created_judge_id = int(created_judge["id"])
        rot_res = api_json(
            f"/admin/judges/{created_judge_id}/regenerate-key",
            method="POST",
            token=owner_tok,
            expected_status=200,
        )
        plaintext_judge_key = rot_res.get("auth_key", "")
        if not plaintext_judge_key:
            print_fail(f"Expected auth_key returned on regenerate-key: {rot_res}")
        judge_logs = api_json(
            f"/admin/audit-logs?entity_type=judge&entity_id={created_judge_id}",
            token=owner_tok,
            expected_status=200,
        ).get("data", [])
        if not judge_logs:
            print_fail("Missing judge audit logs")
        for jl in judge_logs:
            jdet = api_json(f"/admin/audit-logs/{jl['audit_id']}", token=owner_tok, expected_status=200)
            if plaintext_judge_key in json.dumps(jdet):
                print_fail("SECURITY BREACH: Judge auth_key literal leaked into admin_audit_logs!")

        # Cloudflared config save with sensitive token disabled -> must stay non-revertible & redacted
        cf_secret = base64.b64encode(
            json.dumps({
                "a": "testaccount12345",
                "t": "00000000-0000-0000-0000-000000000000",
                "s": f"SecretKeyShouldNeverLeak_{suf}",
            }).encode("utf-8")
        ).decode("ascii")
        st_cf, cf_resp = http_raw(
            "PUT",
            "/api/v2/admin/cloudflared",
            body={"enabled": False, "auth_mode": "token", "tunnel_token": cf_secret},
            headers={"Authorization": f"Bearer {owner_tok}", "Content-Type": "application/json"},
            base_url=BASE_URL,
            timeout=25,
        )[:2]
        if st_cf != 200:
            print_fail(f"Expected 200 saving disabled cloudflared test token, got {st_cf}: {cf_resp}")
        cf_logs = api_json(
            "/admin/audit-logs?entity_type=cloudflared",
            token=owner_tok,
            expected_status=200,
        ).get("data", [])
        if not cf_logs or cf_logs[0].get("revertible") is not False:
            print_fail(f"Expected non-revertible cloudflared log, got {cf_logs}")
        cf_det = api_json(
            f"/admin/audit-logs/{cf_logs[0]['audit_id']}",
            token=owner_tok,
            expected_status=200,
        ).get("data", {})
        if cf_secret in json.dumps(cf_det):
            print_fail("SECURITY BREACH: Cloudflared TUNNEL_TOKEN leaked into admin_audit_logs!")
        if cf_det.get("after_snapshot", {}).get("tunnel_token") != "[REDACTED]":
            print_fail(f"Expected redacted tunnel_token in cloudflared audit log: {cf_det}")

        # User Self-Lockout Safety Guard:
        # Owner promotes sadmin_uname to curator -> then back to super_admin; before_snapshot had curator (< super_admin).
        # Calling revert as `sadmin_tok` MUST be blocked cleanly so sadmin cannot demote themselves!
        api_json(
            f"/admin/user/{sadmin_uname}/tier",
            method="PUT",
            token=owner_tok,
            expected_status=200,
            data={"admin_tier": "curator"},
        )
        api_json(
            f"/admin/user/{sadmin_uname}/tier",
            method="PUT",
            token=owner_tok,
            expected_status=200,
            data={"admin_tier": "super_admin"},
        )
        usr_logs = api_json(
            f"/admin/audit-logs?entity_type=user&entity_id={sadmin_id}&action=update",
            token=owner_tok,
            expected_status=200,
        ).get("data", [])
        if not usr_logs:
            print_fail("Missing user update audit log")
        promote_aud = usr_logs[0]["audit_id"]
        usr_det = api_json(f"/admin/audit-logs/{promote_aud}", token=owner_tok, expected_status=200).get("data", {})
        assert_sanitized(usr_det, "user audit snapshot")
        if "password_hash" in json.dumps(usr_det) or "totp_secret" in json.dumps(usr_det):
            print_fail(f"Sensitive credential fields present in user audit snapshot: {usr_det}")

        self_prev = api_json(
            f"/admin/audit-logs/{promote_aud}/revert-preview",
            token=sadmin_tok,
            expected_status=200,
        ).get("data", {})
        if self_prev.get("can_revert") is not False or not self_prev.get("blocked_reason"):
            print_fail(f"Expected self-demotion/lockout blocked in revert-preview: {self_prev}")
        st_self_rev, _, _ = http_raw(
            "POST",
            f"/api/v2/admin/audit-logs/{promote_aud}/revert",
            body={},
            headers={"Authorization": f"Bearer {sadmin_tok}"},
            base_url=BASE_URL,
        )
        if st_self_rev not in (400, 409):
            print_fail(f"Expected 409/400 blocking self-lockout user revert, got {st_self_rev}")
        print_pass("Non-revertible entries, secret redaction & user self-lockout guard verified")

        # [7/7] Compiled Frontend Bundle Markers Verification
        print("[7/7] Checking compiled frontend bundle for Edit button & Audit Log UI markers...")
        js_files = glob.glob(os.path.join(ROOT_DIR, "tyyoj-frontend/dist/assets/*.js"))
        joined = "".join(open(p, encoding="utf-8", errors="ignore").read() for p in js_files)
        for marker in (
            "/api/v2/admin/audit-logs",
            "revert-preview",
            "problem-edit-btn",
            "audit-logs-panel",
            "audit-revert-preview-modal",
        ):
            if marker not in joined:
                print_fail(f"Frontend dist bundle missing expected UI marker: {marker}")
        print_pass("Compiled frontend bundle contains Edit button & Audit Log UI markers")

        print("")
        print("  ALL PROBLEM EDIT RBAC, AUDIT LOG & SAFE REVERT CHECKS PASSED!  ")
    finally:
        # Clean up test entities cleanly
        http_raw(
            "PUT",
            "/api/v2/admin/settings",
            body={
                "site_name": orig_settings.get("site_name") or "Toi Yêu Yuri Online Judge",
                "default_time_limit": orig_settings.get("default_time_limit") or 2.0,
            },
            headers={"Authorization": f"Bearer {owner_tok}", "Content-Type": "application/json"},
            base_url=BASE_URL,
        )
        if uploaded_media_id:
            http_raw(
                "DELETE",
                f"/api/v2/admin/media/{uploaded_media_id}",
                headers={"Authorization": f"Bearer {owner_tok}"},
                base_url=BASE_URL,
            )
        if created_judge_id is not None:
            http_raw(
                "DELETE",
                f"/api/v2/admin/judges/{created_judge_id}",
                headers={"Authorization": f"Bearer {owner_tok}"},
                base_url=BASE_URL,
            )
        http_raw(
            "DELETE",
            f"/api/v2/admin/contests/{contest_key}?hard=true",
            headers={"Authorization": f"Bearer {owner_tok}"},
            base_url=BASE_URL,
        )
        http_raw(
            "DELETE",
            f"/api/v2/admin/problems/{prob_code}",
            headers={"Authorization": f"Bearer {owner_tok}"},
            base_url=BASE_URL,
        )


if __name__ == "__main__":
    main()
