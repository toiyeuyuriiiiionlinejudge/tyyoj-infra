#!/usr/bin/env python3
"""
test_rejudge_no_sc_and_visibility.py
Isolated E2E verification suite for:
1. Phase 1: Removing implicit SC short-circuiting unless explicitly enabled
   (both standalone and batched problems grade all cases when short_circuit=false,
   while batch failure still awards 0 batch points, and explicit short_circuit=true stops early).
2. Phase 2: Rejudge queue reliability (single submission, bulk problem rejudge,
   and bulk contest rejudge via priority Redis Streams p3 without sticking in queued,
   resetting stale rows & caches and updating rejudged_at).
3. Phase 3: Configurable submission detail visibility (`summary_only`, `subtask_only`,
   `case_verdict_only`, `full_detail`), contest-level `testcase_visibility` override
   (`inherit` vs explicit override), and unrestricted admin full diagnostic view
   (`is_admin_view`, `judge_node`, `checker_feedback`, I/O previews).
"""

import glob
import io
import os
import time
import zipfile
from datetime import datetime, timedelta, timezone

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
    """Create an in-memory ZIP archive from `{path: text}` pairs."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return buf.getvalue()


def poll_submission_done(sub_id: int, token: str, timeout_s: float = 20.0) -> dict:
    """Poll `GET /api/v2/submission/{id}` until evaluation completes."""
    deadline = time.time() + timeout_s
    last = {}
    while time.time() < deadline:
        res = http_json(f"/submission/{sub_id}", token=token, expected_status=200)
        data = res.get("data", {})
        last = data
        if data.get("status") == "done" and data.get("verdict") != "QU":
            return data
        time.sleep(0.25)
    print_fail(f"Submission #{sub_id} stuck in status={last.get('status')} verdict={last.get('verdict')} after {timeout_s}s: {last}")
    return last


def main() -> None:
    print("==========================================================")
    print("  TYYOJ No-SC, Rejudge Queue & Visibility E2E Verification ")
    print("==========================================================")

    admin_token = login("admin", "admin")
    suffix = rand_suffix()
    user_name = f"visuser_{suffix}"
    user_pass = f"Tyyoj#Vis9_{suffix}"
    st, _ = register_temp_user(user_name, user_pass)
    if st not in (200, 201):
        print_fail(f"Failed to register temp user {user_name}: HTTP {st}")
    user_token = login(user_name, user_pass)
    print_pass(f"Authenticated admin and contestant '{user_name}'")

    standalone_code = f"NOSC_{suffix}"
    batched_code = f"NOSCB_{suffix}"
    contest_key = f"VISC_{suffix}"

    # 1. Verify default schema/API settings: short_circuit=False, testcase_visibility='case_verdict_only'
    for code in (standalone_code, batched_code):
        http_json(f"/admin/problem/{code}", method="DELETE", token=admin_token, expected_status=None)

    created_standalone = http_json(
        "/admin/problems",
        method="POST",
        data={
            "code": standalone_code,
            "name": f"No-SC Standalone {suffix}",
            "description": "Read two integers $a, b$ and print $a + b$.",
            "time_limit": 2.0,
            "memory_limit": 65536,
            "points": 100,
            "is_public": True,
            "partial_points": True,
        },
        token=admin_token,
        expected_status=201,
    )
    if created_standalone.get("status") != "success":
        print_fail(f"Failed creating {standalone_code}: {created_standalone}")

    meta_get = http_json(f"/admin/problem/{standalone_code}", token=admin_token, expected_status=200).get("data", {})
    if meta_get.get("short_circuit") is not False:
        print_fail(f"Expected default short_circuit=False, got {meta_get.get('short_circuit')}")
    if meta_get.get("testcase_visibility") != "case_verdict_only":
        print_fail(f"Expected default testcase_visibility='case_verdict_only', got {meta_get.get('testcase_visibility')}")
    print_pass("Verified default problem flags: short_circuit=false, testcase_visibility='case_verdict_only'")

    # Upload 4 standalone testcases
    standalone_zip_v1 = make_zip({
        "1.in": "1 1\n",
        "1.out": "2\n",
        "2.in": "2 2\n",
        "2.out": "4\n",
        "3.in": "3 3\n",
        "3.out": "6\n",
        "4.in": "4 4\n",
        "4.out": "8\n",
    })
    post_multipart(
        f"/admin/problems/{standalone_code}/data/upload",
        [("format", "auto"), ("auto_populate", "true")],
        [("zip_file", f"{standalone_code}.zip", "application/zip", standalone_zip_v1)],
        token=admin_token,
        expected_status=200,
    )
    http_json(
        f"/admin/problems/{standalone_code}/data",
        method="PUT",
        data={
            "short_circuit": False,
            "partial_points": True,
            "testcase_visibility": "full_detail",
        },
        token=admin_token,
        expected_status=200,
    )

    # Solution fails ONLY testcase #1 (1 1 -> 999 instead of 2), passes cases #2, #3, #4
    fail_case1_cpp = (
        "#include <iostream>\n"
        "int main() {\n"
        "    long long a, b;\n"
        "    if (std::cin >> a >> b) {\n"
        "        if (a == 1 && b == 1) std::cout << 999 << \"\\n\";\n"
        "        else std::cout << (a + b) << \"\\n\";\n"
        "    }\n"
        "    return 0;\n"
        "}\n"
    )
    sub_stand_res = http_json(
        f"/problem/{standalone_code}/submit",
        method="POST",
        data={"language": "CPP14", "source_code": fail_case1_cpp},
        token=user_token,
        expected_status=201,
    )
    sub_stand_id = sub_stand_res["submission_id"]
    stand_user_view = poll_submission_done(sub_stand_id, user_token)
    verdicts_stand = [tc["verdict"] for tc in stand_user_view.get("testcases", [])]
    if verdicts_stand != ["WA", "AC", "AC", "AC"]:
        print_fail(f"Expected standalone full evaluation [WA, AC, AC, AC] without SC, got {verdicts_stand}")
    if stand_user_view.get("points") != 75.0 or stand_user_view.get("passed_cases") != 3 or stand_user_view.get("total_cases") != 4:
        print_fail(f"Expected 75.0 pts (3/4 passed), got {stand_user_view}")
    first_tc = stand_user_view["testcases"][0]
    if not first_tc.get("input_preview") or not first_tc.get("expected_preview") or not first_tc.get("output_preview"):
        print_fail(f"Expected full_detail previews on failing case #1, got {first_tc}")
    if not first_tc.get("checker_feedback"):
        print_fail(f"Expected checker_feedback on WA case #1, got {first_tc}")
    print_pass("Standalone short_circuit=false evaluated all 4 cases [WA, AC, AC, AC] with 75.0 pts and full diagnostics")

    # 2. Batched problem with short_circuit=false
    http_json(
        "/admin/problems",
        method="POST",
        data={
            "code": batched_code,
            "name": f"No-SC Batched {suffix}",
            "description": "Compute $a + b$ in 2 batches.",
            "time_limit": 2.0,
            "memory_limit": 65536,
            "points": 100,
            "is_public": True,
            "partial_points": True,
            "short_circuit": False,
        },
        token=admin_token,
        expected_status=201,
    )
    batch_zip = make_zip({
        "1.in": "1 1\n",
        "1.out": "2\n",
        "2.in": "2 2\n",
        "2.out": "4\n",
        "3.in": "3 3\n",
        "3.out": "6\n",
        "4.in": "4 4\n",
        "4.out": "8\n",
    })
    post_multipart(
        f"/admin/problems/{batched_code}/data/upload",
        [("format", "auto"), ("auto_populate", "false")],
        [("zip_file", f"{batched_code}.zip", "application/zip", batch_zip)],
        token=admin_token,
        expected_status=200,
    )
    http_json(
        f"/admin/problems/{batched_code}/data",
        method="PUT",
        data={
            "grader": "standard",
            "io_method": "standard",
            "checker": "standard",
            "short_circuit": False,
            "partial_points": True,
            "testcase_visibility": "case_verdict_only",
            "testcases": [
                {"case_type": "batch_start", "input_file": "", "output_file": "", "points": 50, "is_pretest": False},
                {"case_type": "normal", "input_file": "1.in", "output_file": "1.out", "points": 0, "is_pretest": False},
                {"case_type": "normal", "input_file": "2.in", "output_file": "2.out", "points": 0, "is_pretest": False},
                {"case_type": "batch_end", "input_file": "", "output_file": "", "points": 0, "is_pretest": False},
                {"case_type": "batch_start", "input_file": "", "output_file": "", "points": 50, "is_pretest": False},
                {"case_type": "normal", "input_file": "3.in", "output_file": "3.out", "points": 0, "is_pretest": False},
                {"case_type": "normal", "input_file": "4.in", "output_file": "4.out", "points": 0, "is_pretest": False},
                {"case_type": "batch_end", "input_file": "", "output_file": "", "points": 0, "is_pretest": False},
            ],
        },
        token=admin_token,
        expected_status=200,
    )
    sub_batch_res = http_json(
        f"/problem/{batched_code}/submit",
        method="POST",
        data={"language": "CPP14", "source_code": fail_case1_cpp},
        token=user_token,
        expected_status=201,
    )
    sub_batch_id = sub_batch_res["submission_id"]
    batch_user_view = poll_submission_done(sub_batch_id, user_token)
    batch_verdicts = [tc["verdict"] for tc in batch_user_view.get("testcases", [])]
    if batch_verdicts != ["WA", "AC", "AC", "AC"]:
        print_fail(f"Expected batched short_circuit=false to grade all 4 cases [WA, AC, AC, AC] without SC, got {batch_verdicts}")
    if batch_user_view.get("points") != 50.0:
        print_fail(f"Expected batched partial score 50.0 (batch 1=0, batch 2=50), got {batch_user_view.get('points')}")
    if len(batch_user_view.get("subtasks", [])) != 2:
        print_fail(f"Expected 2 subtasks in response, got {batch_user_view.get('subtasks')}")
    if batch_user_view["testcases"][0].get("input_preview") is not None:
        print_fail(f"case_verdict_only should strip input_preview for contestant, got {batch_user_view['testcases'][0]}")
    print_pass("Batched short_circuit=false evaluated case #2 after case #1 WA (no SC) and awarded 0 + 50 = 50.0 pts")

    # 3. Verify explicit short_circuit=true DOES stop early when enabled
    http_json(
        f"/admin/problems/{standalone_code}/data",
        method="PUT",
        data={"short_circuit": True},
        token=admin_token,
        expected_status=200,
    )
    sub_sc_id = http_json(
        f"/problem/{standalone_code}/submit",
        method="POST",
        data={"language": "CPP14", "source_code": fail_case1_cpp},
        token=user_token,
        expected_status=201,
    )["submission_id"]
    sc_detail = poll_submission_done(sub_sc_id, admin_token)
    sc_verdicts = [tc["verdict"] for tc in sc_detail.get("testcases", [])]
    evaluated_count = sum(1 for v in sc_verdicts if v in ("AC", "WA"))
    if evaluated_count != 1 or "SC" not in sc_verdicts:
        print_fail(f"Expected explicit short_circuit=true to stop after 1st WA with SC, got verdicts={sc_verdicts}")
    print_pass(f"Explicit short_circuit=true honored early stop: {sc_verdicts}")

    # 4. Phase 2: Rejudge Pipeline (Single + Problem Bulk + Stale Result Clearing)
    # Restore short_circuit=false and update case #1 output from 2 -> 999 so fail_case1_cpp flips WA (75) -> AC (100)!
    standalone_zip_v2 = make_zip({
        "1.in": "1 1\n",
        "1.out": "999\n",
        "2.in": "2 2\n",
        "2.out": "4\n",
        "3.in": "3 3\n",
        "3.out": "6\n",
        "4.in": "4 4\n",
        "4.out": "8\n",
    })
    post_multipart(
        f"/admin/problems/{standalone_code}/data/upload",
        [("format", "auto"), ("auto_populate", "false")],
        [("zip_file", f"{standalone_code}_v2.zip", "application/zip", standalone_zip_v2)],
        token=admin_token,
        expected_status=200,
    )
    http_json(
        f"/admin/problems/{standalone_code}/data",
        method="PUT",
        data={
            "short_circuit": False,
            "partial_points": True,
            "testcase_visibility": "full_detail",
        },
        token=admin_token,
        expected_status=200,
    )

    # Regular contestant cannot rejudge
    http_json(f"/submission/{sub_stand_id}/rejudge", method="POST", token=user_token, expected_status=403)

    rej_single = http_json(
        f"/submission/{sub_stand_id}/rejudge",
        method="POST",
        token=admin_token,
        expected_status=200,
    )
    if rej_single.get("submission_id") != sub_stand_id:
        print_fail(f"Unexpected rejudge response: {rej_single}")

    rejudged_stand = poll_submission_done(sub_stand_id, admin_token, timeout_s=20.0)
    if rejudged_stand.get("verdict") != "AC" or rejudged_stand.get("points") != 100.0 or rejudged_stand.get("passed_cases") != 4:
        print_fail(f"Single rejudge did not recompute AC=100 after test update: {rejudged_stand}")
    if not rejudged_stand.get("rejudged_at"):
        print_fail(f"Expected non-null rejudged_at after rejudge, got {rejudged_stand}")
    if [tc["verdict"] for tc in rejudged_stand.get("testcases", [])] != ["AC", "AC", "AC", "AC"]:
        print_fail(f"Expected old WA rows to be cleared and replaced by 4 AC rows, got {rejudged_stand.get('testcases')}")
    print_pass(f"Single submission rejudge #{sub_stand_id} completed via p3 stream queue (WA 75 -> AC 100, not stuck in queued)")

    # Bulk problem rejudge
    rej_prob = http_json(
        f"/admin/problems/{standalone_code}/rejudge",
        method="POST",
        token=admin_token,
        expected_status=200,
    )
    if rej_prob.get("queued_count", 0) < 2:
        print_fail(f"Expected >= 2 submissions queued on problem bulk rejudge, got {rej_prob}")
    for qid in rej_prob.get("submission_ids", []):
        res_q = poll_submission_done(qid, admin_token, timeout_s=20.0)
        if res_q.get("verdict") != "AC" or res_q.get("points") != 100.0:
            print_fail(f"Expected bulk-rejudged submission #{qid} to become AC 100, got {res_q}")
    print_pass(f"Problem bulk rejudge queued and completed {rej_prob.get('queued_count')} submissions cleanly")

    # 5. Phase 3: Visibility Levels & Admin Override
    # case_verdict_only -> contestant sees verdict/points only (no previews), admin sees full details + judge_node
    for vis_level in ("summary_only", "subtask_only", "case_verdict_only", "full_detail"):
        http_json(
            f"/admin/problems/{batched_code}/data",
            method="PUT",
            data={"testcase_visibility": vis_level},
            token=admin_token,
            expected_status=200,
        )
        u_d = http_json(f"/submission/{sub_batch_id}", token=user_token, expected_status=200).get("data", {})
        a_d = http_json(f"/submission/{sub_batch_id}", token=admin_token, expected_status=200).get("data", {})

        if u_d.get("effective_visibility") != vis_level or u_d.get("is_admin_view") is not False:
            print_fail(f"Contestant view mismatch under {vis_level}: eff={u_d.get('effective_visibility')} admin={u_d.get('is_admin_view')}")
        if u_d.get("judge_node") is not None:
            print_fail(f"Contestant must not see judge_node: {u_d.get('judge_node')}")
        if vis_level == "summary_only" and (u_d.get("subtasks") or u_d.get("testcases")):
            print_fail(f"summary_only leaked subtasks/testcases to contestant: {u_d}")
        if vis_level == "subtask_only" and (len(u_d.get("subtasks", [])) != 2 or u_d.get("testcases")):
            print_fail(f"subtask_only should return 2 subtasks and [] testcases, got {u_d}")
        if vis_level == "case_verdict_only" and (len(u_d.get("testcases", [])) != 4 or u_d["testcases"][0].get("input_preview") is not None):
            print_fail(f"case_verdict_only should return 4 cases with null previews, got {u_d.get('testcases')}")
        if vis_level == "full_detail" and not u_d["testcases"][0].get("input_preview"):
            print_fail(f"full_detail must return input_preview to contestant, got {u_d.get('testcases')}")

        # Admin must ALWAYS receive full view regardless of problem setting!
        if a_d.get("is_admin_view") is not True:
            print_fail(f"Expected is_admin_view=True for admin under {vis_level}")
        if not a_d.get("judge_node"):
            print_fail(f"Expected judge_node populated for admin under {vis_level}")
        if len(a_d.get("testcases", [])) != 4 or not a_d["testcases"][0].get("input_preview"):
            print_fail(f"Expected full testcases & previews for admin under {vis_level}, got {a_d.get('testcases')}")

    print_pass("Verified all 4 problem testcase_visibility levels for contestant vs unrestricted is_admin_view + judge_node")

    # 6. Contest-level testcase_visibility override ('inherit' vs 'summary_only' vs 'full_detail') + contest rejudge
    now = datetime.now(timezone.utc)
    http_json(
        "/admin/contests",
        method="POST",
        data={
            "key": contest_key,
            "name": f"Visibility Override Contest {suffix}",
            "start_time": (now - timedelta(minutes=10)).isoformat(),
            "end_time": (now + timedelta(minutes=60)).isoformat(),
            "format_name": "ioi",
            "is_frozen": False,
            "frozen_last_minutes": 0,
            "is_public": True,
            "testcase_visibility": "inherit",
            "authors": ["admin"],
            "curators": ["admin"],
            "problems": [
                {
                    "code": standalone_code,
                    "order_index": 1,
                    "label": "A",
                    "points": 100,
                    "partial": True,
                }
            ],
        },
        token=admin_token,
        expected_status=200,
    )
    http_json(f"/contest/{contest_key}/register", method="POST", data={}, token=user_token, expected_status=200)
    http_json(f"/admin/problems/{standalone_code}/data", method="PUT", data={"testcase_visibility": "full_detail"}, token=admin_token, expected_status=200)

    c_sub_res = http_json(
        f"/contest/{contest_key}/problem/{standalone_code}/submit",
        method="POST",
        data={"language": "CPP14", "source_code": fail_case1_cpp},
        token=user_token,
        expected_status=201,
    )
    c_sub_id = c_sub_res["submission_id"]
    c_inherit_u = poll_submission_done(c_sub_id, user_token)
    if c_inherit_u.get("effective_visibility") != "full_detail" or len(c_inherit_u.get("testcases", [])) != 4:
        print_fail(f"Contest 'inherit' should mirror problem 'full_detail', got {c_inherit_u}")

    # Contest override -> summary_only (even though problem is full_detail!)
    http_json(
        f"/admin/contests/{contest_key}",
        method="PUT",
        data={"testcase_visibility": "summary_only"},
        token=admin_token,
        expected_status=200,
    )
    c_over_u = http_json(f"/submission/{c_sub_id}", token=user_token, expected_status=200).get("data", {})
    c_over_a = http_json(f"/submission/{c_sub_id}", token=admin_token, expected_status=200).get("data", {})
    if c_over_u.get("effective_visibility") != "summary_only" or c_over_u.get("testcases") or c_over_u.get("subtasks"):
        print_fail(f"Contest override summary_only must hide testcases/subtasks from contestant, got {c_over_u}")
    if c_over_a.get("is_admin_view") is not True or len(c_over_a.get("testcases", [])) != 4 or not c_over_a["testcases"][0].get("input_preview"):
        print_fail(f"Admin must retain full detail when contest overrides to summary_only, got {c_over_a}")

    # Reverse override: problem='summary_only', contest='full_detail'
    http_json(f"/admin/problems/{standalone_code}/data", method="PUT", data={"testcase_visibility": "summary_only"}, token=admin_token, expected_status=200)
    http_json(f"/admin/contests/{contest_key}", method="PUT", data={"testcase_visibility": "full_detail"}, token=admin_token, expected_status=200)
    c_rev_u = http_json(f"/submission/{c_sub_id}", token=user_token, expected_status=200).get("data", {})
    s_rev_u = http_json(f"/submission/{sub_stand_id}", token=user_token, expected_status=200).get("data", {})
    if c_rev_u.get("effective_visibility") != "full_detail" or len(c_rev_u.get("testcases", [])) != 4:
        print_fail(f"Contest full_detail override failed to unlock contest submission details: {c_rev_u}")
    if s_rev_u.get("effective_visibility") != "summary_only" or s_rev_u.get("testcases"):
        print_fail(f"Practice submission outside contest should still honor problem summary_only: {s_rev_u}")

    # Contest bulk rejudge RBAC & execution
    http_json(f"/contest/{contest_key}/rejudge", method="POST", token=user_token, expected_status=403)
    c_rej = http_json(f"/contest/{contest_key}/rejudge", method="POST", token=admin_token, expected_status=200)
    if c_rej.get("queued_count", 0) < 1:
        print_fail(f"Expected contest bulk rejudge to queue >= 1 submission, got {c_rej}")
    c_rej_done = poll_submission_done(c_sub_id, admin_token, timeout_s=20.0)
    if c_rej_done.get("verdict") != "AC" or not c_rej_done.get("rejudged_at"):
        print_fail(f"Expected contest-rejudged submission #{c_sub_id} to complete with AC, got {c_rej_done}")
    print_pass("Verified contest testcase_visibility override ('inherit'/'summary_only'/'full_detail') and contest bulk rejudge")

    # 7. Frontend Bundle Presence Checks
    js_bundles = glob.glob(os.path.join(ROOT_DIR, "tyyoj-frontend/dist/assets/*.js"))
    bundle_text = "".join(open(p, "r", encoding="utf-8", errors="ignore").read() for p in js_bundles)
    for marker in [
        "testcase_visibility",
        "short_circuit",
        "effective_visibility",
        "submission-admin-view-badge",
        "data-submission-row-id",
    ]:
        if marker not in bundle_text:
            print_fail(f"Frontend dist bundle missing expected feature marker '{marker}'")
    print_pass("Frontend compiled bundle contains all clickable-row, short-circuit, and visibility UI controls")

    # Cleanup
    http_json(f"/admin/contests/{contest_key}", method="DELETE", token=admin_token, expected_status=200)
    for code in (standalone_code, batched_code):
        http_json(f"/admin/problem/{code}", method="DELETE", token=admin_token, expected_status=200)
    print_pass("Cleaned up temporary verification contest and problems")
    print("\nALL NO-SC, REJUDGE QUEUE & SUBMISSION VISIBILITY CHECKS PASSED!")


if __name__ == "__main__":
    main()
