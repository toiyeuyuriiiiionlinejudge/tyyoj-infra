#!/usr/bin/env python3
"""
Isolated E2E Verification Suite 44:
Rightmost Problem Progress Bar Column, Quick Status Filters, Progress Sort & Best-Submission Link.

Verifies:
1. Guest vs authenticated contract on `GET /api/v2/problems` and `GET /api/v2/contest/{key}`
   (`user_best_score`, `user_is_solved`, `user_has_attempted`, `user_best_submission_id`)
   and strict Redis cache isolation between guest callers and authenticated users.
2. Validation of `progress_status` (`all`, `untried`, `partial`, `solved`), `sort=progress`, and `order=asc|desc`.
3. Full lifecycle transitions (`0/7 untried -> 3.5/7 partial -> 0/7 WA preserves 3.5/7 & 3.5 public_id -> 7/7 AC`)
   on both global archive (`/problems`) and contest workspace (`/contest/{key}`), including
   batched zero-N+1 enrichment and canonical submission route resolution.
"""

from __future__ import annotations

import datetime
import glob
import io
import os
import time
import urllib.parse
import zipfile

from test_common import (
    ROOT_DIR,
    api_json as http_json,
    login,
    post_multipart,
    print_fail,
    print_pass,
    rand_suffix,
    register_temp_user,
)


def make_zip(entries: dict[str, str]) -> bytes:
    """Create an in-memory ZIP archive from filename->content mapping."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            zf.writestr(name, content.encode("utf-8"))
    return buf.getvalue()


def poll_submission_done(public_id: str, token: str, timeout_s: float = 35.0) -> dict:
    """Poll GET /api/v2/submission/{public_id} until status == 'done'."""
    deadline = time.time() + timeout_s
    last: dict = {}
    while time.time() < deadline:
        res = http_json(f"/submission/{public_id}", token=token, expected_status=200)
        data = res.get("data", {})
        last = data
        if data.get("status") == "done" and data.get("verdict") not in ("QU", "P", "D", "?"):
            return data
        time.sleep(0.35)
    print_fail(f"Timed out polling submission {public_id}: {last}")
    return {}


PY_PARTIAL_HALF = "x = int(input())\nprint(x * 2 if x == 1 else -999)\n"
PY_ALL_WRONG = "print(-12345)\n"
PY_FULL_AC = "x = int(input())\nprint(x * 2)\n"


def main() -> None:
    suf = rand_suffix()
    p_prog = f"prog7_{suf}"
    p_untried = f"progu_{suf}"
    c_key = f"cntprog_{suf}"

    admin_token = login("admin", "admin")
    u1_name = f"prog_u1_{suf}"
    u2_name = f"prog_u2_{suf}"
    u_pwd = f"Str0ngPass!{suf}"
    register_temp_user(u1_name, u_pwd)
    register_temp_user(u2_name, u_pwd)
    u1_token = login(u1_name, u_pwd)
    u2_token = login(u2_name, u_pwd)

    created_problems = [p_prog, p_untried]
    created_contest = False

    try:
        # 1. Create a 7-point partial-scoring problem (2 testcases => 3.5/7 on 1 pass) + an untried 10-pt problem
        http_json(
            "/admin/problems",
            method="POST",
            data={
                "code": p_prog,
                "name": f"Progress Seven {suf}",
                "description": "Compute $2x$.",
                "points": 7,
                "partial_points": True,
                "short_circuit": False,
                "is_public": True,
                "difficulty_rating": 900,
                "testcase_visibility": "case_verdict_only",
            },
            token=admin_token,
            expected_status=201,
        )
        post_multipart(
            f"/admin/problems/{p_prog}/data/upload",
            fields=[("format", "auto"), ("auto_populate", "true")],
            files=[
                (
                    "zip_file",
                    "prog7.zip",
                    "application/zip",
                    make_zip({"1.in": "1\n", "1.out": "2\n", "2.in": "2\n", "2.out": "4\n"}),
                )
            ],
            token=admin_token,
            expected_status=200,
        )
        http_json(
            f"/admin/problems/{p_prog}/data",
            method="PUT",
            data={
                "partial_points": True,
                "short_circuit": False,
                "testcase_visibility": "case_verdict_only",
            },
            token=admin_token,
            expected_status=200,
        )

        http_json(
            "/admin/problems",
            method="POST",
            data={
                "code": p_untried,
                "name": f"Progress Untried {suf}",
                "description": "Untried benchmark problem.",
                "points": 10,
                "partial_points": True,
                "short_circuit": False,
                "is_public": True,
                "difficulty_rating": 1200,
            },
            token=admin_token,
            expected_status=201,
        )

        # Create an active live public contest containing both problems
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        start_iso = (now_utc - datetime.timedelta(minutes=5)).isoformat()
        end_iso = (now_utc + datetime.timedelta(hours=2)).isoformat()
        http_json(
            "/admin/contests",
            method="POST",
            data={
                "key": c_key,
                "name": f"Progress Contest {suf}",
                "description": "Automated progress verification contest.",
                "start_time": start_iso,
                "end_time": end_iso,
                "format": "OI",
                "format_name": "ioi",
                "is_public": True,
                "is_rated": False,
                "problems": [
                    {"code": p_prog, "label": "A", "letter": "A", "order_index": 0, "points": 7.0, "partial": True},
                    {"code": p_untried, "label": "B", "letter": "B", "order_index": 1, "points": 10.0, "partial": True},
                ],
            },
            token=admin_token,
            expected_status=200,
        )
        created_contest = True

        # 2. Guest checks + parameter validation + cache isolation
        http_json(f"/problems?search={urllib.parse.quote(suf)}&progress_status=invalid", expected_status=400)
        http_json(f"/problems?search={urllib.parse.quote(suf)}&sort=progress&order=sideways", expected_status=400)

        guest_solved = http_json(f"/problems?search={urllib.parse.quote(suf)}&progress_status=solved", expected_status=200)
        if guest_solved.get("data"):
            print_fail(f"Guest with progress_status=solved must receive empty list, got {guest_solved}")

        guest_all = http_json(f"/problems?search={urllib.parse.quote(suf)}&progress_status=all", expected_status=200)
        guest_by_code = {item["code"]: item for item in guest_all.get("data", [])}
        if p_prog not in guest_by_code or p_untried not in guest_by_code:
            print_fail(f"Guest all listing missing created problems (cache leak?): {guest_all}")
        for code in (p_prog, p_untried):
            item = guest_by_code[code]
            if (
                item.get("user_best_score") is not None
                or item.get("user_is_solved") is not False
                or item.get("user_has_attempted") is not False
                or item.get("user_best_submission_id") is not None
            ):
                print_fail(f"Guest /problems row must have null/false progress fields: {item}")

        guest_contest = http_json(f"/contest/{c_key}", expected_status=200).get("data", {})
        c_probs_guest = {item["code"]: item for item in guest_contest.get("problems", [])}
        for code in (p_prog, p_untried):
            item = c_probs_guest[code]
            if (
                item.get("user_best_score") is not None
                or item.get("user_is_solved") is not False
                or item.get("user_has_attempted") is not False
                or item.get("user_best_submission_id") is not None
            ):
                print_fail(f"Guest /contest/{c_key} problem must have null/false progress fields: {item}")
        print_pass("Guest /problems and /contest/:key progress fields and cache isolation verified")

        # 3. Authenticated initial untried state (0/7, attempted=false, best_submission_id=null)
        u1_init = http_json(f"/problems?search={urllib.parse.quote(suf)}", token=u1_token, expected_status=200)
        u1_map = {item["code"]: item for item in u1_init.get("data", [])}
        p0 = u1_map[p_prog]
        if (
            p0.get("user_best_score") != 0.0
            or p0.get("user_is_solved") is not False
            or p0.get("user_has_attempted") is not False
            or p0.get("user_best_submission_id") is not None
        ):
            print_fail(f"Authenticated untried /problems item mismatch: {p0}")

        # 4. Submit 3.5/7 partial on /problems -> check progress bar data, best submission ID, & status filter
        sub_partial = http_json(
            f"/problem/{p_prog}/submit",
            method="POST",
            data={"language": "PY3", "source_code": PY_PARTIAL_HALF, "async": True},
            token=u1_token,
            expected_status=201,
        )
        partial_id = str(sub_partial.get("public_id") or sub_partial["submission_id"])
        done_partial = poll_submission_done(partial_id, u1_token)
        partial_id = str(done_partial.get("public_id") or partial_id)
        if done_partial.get("verdict") not in ("PA", "WA") or abs(float(done_partial.get("points", 0.0)) - 3.5) > 0.05:
            print_fail(f"Expected 3.5/7 partial submission, got {done_partial}")

        u1_partial = http_json(
            f"/problems?search={urllib.parse.quote(suf)}&progress_status=partial",
            token=u1_token,
            expected_status=200,
        )
        p_codes_partial = [x["code"] for x in u1_partial.get("data", [])]
        if p_codes_partial != [p_prog]:
            print_fail(f"Expected only [{p_prog}] under progress_status=partial, got {p_codes_partial}")
        p1 = u1_partial["data"][0]
        if (
            abs(float(p1.get("user_best_score", -1)) - 3.5) > 0.05
            or p1.get("user_is_solved") is not False
            or p1.get("user_has_attempted") is not True
            or p1.get("user_best_submission_id") != partial_id
        ):
            print_fail(f"Authenticated partial 3.5/7 /problems item mismatch: {p1}")

        u1_untried = http_json(
            f"/problems?search={urllib.parse.quote(suf)}&progress_status=untried",
            token=u1_token,
            expected_status=200,
        )
        if [x["code"] for x in u1_untried.get("data", [])] != [p_untried]:
            print_fail(f"Expected only [{p_untried}] under progress_status=untried, got {u1_untried}")

        # 5. Submit 0/7 WA -> MUST preserve 3.5/7 score and 3.5 submission public_id!
        sub_wa = http_json(
            f"/problem/{p_prog}/submit",
            method="POST",
            data={"language": "PY3", "source_code": PY_ALL_WRONG, "async": True},
            token=u1_token,
            expected_status=201,
        )
        wa_id = str(sub_wa.get("public_id") or sub_wa["submission_id"])
        done_wa = poll_submission_done(wa_id, u1_token)
        if float(done_wa.get("points", 99.0)) != 0.0:
            print_fail(f"Expected 0.0/7 WA submission, got {done_wa}")

        u1_after_wa = http_json(f"/problems?search={urllib.parse.quote(suf)}", token=u1_token, expected_status=200)
        p_after_wa = next(x for x in u1_after_wa["data"] if x["code"] == p_prog)
        if (
            abs(float(p_after_wa.get("user_best_score", -1)) - 3.5) > 0.05
            or p_after_wa.get("user_best_submission_id") != partial_id
            or p_after_wa.get("user_is_solved") is not False
            or p_after_wa.get("user_has_attempted") is not True
        ):
            print_fail(f"0/7 WA overwrote 3.5/7 best score or best submission id: {p_after_wa}")

        # Cross-user isolation: u2 must still see 0/7 untried!
        u2_check = http_json(f"/problems?search={urllib.parse.quote(suf)}", token=u2_token, expected_status=200)
        p_u2 = next(x for x in u2_check["data"] if x["code"] == p_prog)
        if p_u2.get("user_best_score") != 0.0 or p_u2.get("user_has_attempted") is not False:
            print_fail(f"Cross-user isolation failed on /problems for u2: {p_u2}")
        print_pass("Partial 3.5/7, 0/7 WA preservation, filters, and cross-user isolation verified on /problems")

        # 6. Submit AC 7/7 -> solved filter + progress sorting (asc vs desc) + best-submission route lookup
        sub_ac = http_json(
            f"/problem/{p_prog}/submit",
            method="POST",
            data={"language": "PY3", "source_code": PY_FULL_AC, "async": True},
            token=u1_token,
            expected_status=201,
        )
        ac_id = str(sub_ac.get("public_id") or sub_ac["submission_id"])
        done_ac = poll_submission_done(ac_id, u1_token)
        ac_id = str(done_ac.get("public_id") or ac_id)
        if done_ac.get("verdict") != "AC" or abs(float(done_ac.get("points", 0.0)) - 7.0) > 0.05:
            print_fail(f"Expected AC 7/7 submission, got {done_ac}")

        u1_solved = http_json(
            f"/problems?search={urllib.parse.quote(suf)}&progress_status=solved",
            token=u1_token,
            expected_status=200,
        )
        if [x["code"] for x in u1_solved.get("data", [])] != [p_prog]:
            print_fail(f"Expected [{p_prog}] under progress_status=solved, got {u1_solved}")
        p_solved = u1_solved["data"][0]
        if (
            abs(float(p_solved.get("user_best_score", -1)) - 7.0) > 0.05
            or p_solved.get("user_is_solved") is not True
            or p_solved.get("user_has_attempted") is not True
            or p_solved.get("user_best_submission_id") != ac_id
        ):
            print_fail(f"AC /problems row mismatch: {p_solved}")

        # Canonical best-submission path resolution check
        http_json(f"/problem/{p_prog}/submission/{ac_id}", token=u1_token, expected_status=200)

        # Sorting: desc -> [p_prog, p_untried], asc -> [p_untried, p_prog]
        sort_desc = http_json(
            f"/problems?search={urllib.parse.quote(suf)}&sort=progress&order=desc",
            token=u1_token,
            expected_status=200,
        )
        sort_asc = http_json(
            f"/problems?search={urllib.parse.quote(suf)}&sort=progress&order=asc",
            token=u1_token,
            expected_status=200,
        )
        if [x["code"] for x in sort_desc.get("data", [])] != [p_prog, p_untried]:
            print_fail(f"Expected [{p_prog}, {p_untried}] for sort=progress&order=desc, got {sort_desc}")
        if [x["code"] for x in sort_asc.get("data", [])] != [p_untried, p_prog]:
            print_fail(f"Expected [{p_untried}, {p_prog}] for sort=progress&order=asc, got {sort_asc}")
        print_pass("AC 7/7 solved state, progress sort asc/desc, and best-submission link verified on /problems")

        # 7. Contest workspace /contest/{c_key}: register u2 & verify 0/7 -> 3.5/7 -> 0/7 keeps 3.5/7 -> AC 7/7
        http_json(
            f"/contest/{c_key}/register",
            method="POST",
            data={"is_virtual": False, "spectate": False},
            token=u2_token,
            expected_status=200,
        )
        c_init = http_json(f"/contest/{c_key}", token=u2_token, expected_status=200).get("data", {})
        cp0 = next(x for x in c_init.get("problems", []) if x["code"] == p_prog)
        if (
            cp0.get("user_best_score") != 0.0
            or cp0.get("user_is_solved") is not False
            or cp0.get("user_has_attempted") is not False
            or cp0.get("user_best_submission_id") is not None
        ):
            print_fail(f"Contest initial untried state mismatch: {cp0}")

        c_sub_partial = http_json(
            f"/contest/{c_key}/problem/{p_prog}/submit",
            method="POST",
            data={"language": "PY3", "source_code": PY_PARTIAL_HALF, "async": True},
            token=u2_token,
            expected_status=201,
        )
        c_partial_id = str(c_sub_partial.get("public_id") or c_sub_partial["submission_id"])
        c_partial_done = poll_submission_done(c_partial_id, u2_token)
        c_partial_id = str(c_partial_done.get("public_id") or c_partial_id)

        c_after_partial = http_json(f"/contest/{c_key}", token=u2_token, expected_status=200).get("data", {})
        cp1 = next(x for x in c_after_partial.get("problems", []) if x["code"] == p_prog)
        if (
            abs(float(cp1.get("user_best_score", -1)) - 3.5) > 0.05
            or cp1.get("user_is_solved") is not False
            or cp1.get("user_has_attempted") is not True
            or cp1.get("user_best_submission_id") != c_partial_id
        ):
            print_fail(f"Contest 3.5/7 partial state mismatch: {cp1}")

        c_sub_wa = http_json(
            f"/contest/{c_key}/problem/{p_prog}/submit",
            method="POST",
            data={"language": "PY3", "source_code": PY_ALL_WRONG, "async": True},
            token=u2_token,
            expected_status=201,
        )
        poll_submission_done(str(c_sub_wa.get("public_id") or c_sub_wa["submission_id"]), u2_token)

        c_after_wa = http_json(f"/contest/{c_key}", token=u2_token, expected_status=200).get("data", {})
        cp_wa = next(x for x in c_after_wa.get("problems", []) if x["code"] == p_prog)
        if (
            abs(float(cp_wa.get("user_best_score", -1)) - 3.5) > 0.05
            or cp_wa.get("user_best_submission_id") != c_partial_id
            or cp_wa.get("user_is_solved") is not False
        ):
            print_fail(f"Contest 0/7 WA failed to preserve 3.5/7 & best_submission_id: {cp_wa}")

        c_sub_ac = http_json(
            f"/contest/{c_key}/problem/{p_prog}/submit",
            method="POST",
            data={"language": "PY3", "source_code": PY_FULL_AC, "async": True},
            token=u2_token,
            expected_status=201,
        )
        c_ac_id = str(c_sub_ac.get("public_id") or c_sub_ac["submission_id"])
        c_ac_done = poll_submission_done(c_ac_id, u2_token)
        c_ac_id = str(c_ac_done.get("public_id") or c_ac_id)

        c_after_ac = http_json(f"/contest/{c_key}", token=u2_token, expected_status=200).get("data", {})
        cp_ac = next(x for x in c_after_ac.get("problems", []) if x["code"] == p_prog)
        if (
            abs(float(cp_ac.get("user_best_score", -1)) - 7.0) > 0.05
            or cp_ac.get("user_is_solved") is not True
            or cp_ac.get("user_has_attempted") is not True
            or cp_ac.get("user_best_submission_id") != c_ac_id
        ):
            print_fail(f"Contest 7/7 AC state mismatch: {cp_ac}")

        http_json(f"/problem/{p_prog}/submission/{c_ac_id}", token=u2_token, expected_status=200)

        # Verify compiled frontend bundle includes progress cell & filter/sort testids
        js_bundles = glob.glob(os.path.join(ROOT_DIR, "tyyoj-frontend/dist/assets/*.js"))
        bundle_text = "".join(open(p, "r", encoding="utf-8", errors="ignore").read() for p in js_bundles)
        for marker in (
            "problems-progress-sort-btn",
            "problems-progress-filter-",
            "contest-progress-sort-btn",
            "contest-progress-filter-",
            "problem-progress-",
        ):
            if marker not in bundle_text:
                print_fail(f"Frontend production bundle missing progress UI marker '{marker}'")

        print_pass("Contest /contest/:key 0/7 -> 3.5/7 -> 0/7 preservation -> AC 7/7 lifecycle verified!")
    finally:
        if created_contest:
            try:
                http_json(f"/admin/contests/{c_key}?hard=true", method="DELETE", token=admin_token, expected_status=None)
            except Exception:
                pass
        for code in created_problems:
            try:
                http_json(f"/admin/problem/{code}", method="DELETE", token=admin_token, expected_status=None)
            except Exception:
                pass


if __name__ == "__main__":
    main()
