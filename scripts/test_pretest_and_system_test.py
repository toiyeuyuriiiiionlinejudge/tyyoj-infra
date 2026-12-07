#!/usr/bin/env python3
"""
Isolated E2E Verification Suite 41:
  Test 1: Problem Pretest Config (`is_pretest` via Data API, `init.yml` ZIP export & re-import).
  Test 2: Live Contest Pretest-Only Judging (`grading_phase="pretest"`, `pretest_passed`,
          partial/provisional UI state, non-credited scoreboard solved flag).
  Test 3: Virtual Contest Exception (`is_virtual=true` ALWAYS uses `"full"` & `include_pretest_points=true`).
  Test 4: Manual Full System Test RBAC (`401`/`403`), `pretest_passed_only` skipping vs all-official,
          and `count_pretest_points` (`false` re-normalizing strictly over main cases vs `true` all cases).
  Test 5: Post-Contest Auto System Testing Scheduler (`end_time` passes -> auto `'running' -> 'completed'`).
  Test 6: Standalone Non-Contest Submissions Always Use `"full"` & `include_pretest_points=true`.
"""

from __future__ import annotations

import glob
import io
import os
import time
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone

from test_common import (
    API_BASE,
    ROOT_DIR,
    api_json as http_json,
    login,
    post_multipart,
    print_fail,
    print_pass,
    rand_suffix,
    register_temp_user as _register_user_raw,
)


def make_zip(files: dict[str, str]) -> bytes:
    """Create an in-memory ZIP archive from filename->content mapping."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content.encode("utf-8"))
    return buf.getvalue()


def register_user(username: str, password: str) -> str:
    """Register a temporary contestant account and return bearer token."""
    _register_user_raw(username, password, email=f"{username}@example.org", check_status=False)
    return login(username, password)


def poll_submission(sub_id: int | str, token: str, expected_phase: str | None = None, timeout_s: float = 35.0) -> dict:
    """Poll submission detail until done (and optionally matching grading_phase)."""
    deadline = time.time() + timeout_s
    last: dict = {}
    while time.time() < deadline:
        res = http_json(f"/submission/{sub_id}", token=token, expected_status=200)
        data = res.get("data", {})
        last = data
        if data.get("status") == "done" and data.get("verdict") not in ("QU", "?"):
            if expected_phase is None or data.get("grading_phase") == expected_phase:
                return data
        time.sleep(0.35)
    print_fail(f"Timed out waiting for submission #{sub_id} (phase={expected_phase}): {last}")
    return {}


def poll_system_test_done(contest_key: str, token: str, timeout_s: float = 40.0) -> dict:
    """Poll GET /contest/{key}/system-test/status until system_test_status == 'completed'."""
    deadline = time.time() + timeout_s
    last: dict = {}
    while time.time() < deadline:
        res = http_json(f"/contest/{contest_key}/system-test/status", token=token, expected_status=200)
        last = res
        st = res.get("system_test_status") or res.get("data", {}).get("system_test_status")
        if st == "completed":
            return res
        if st == "failed":
            print_fail(f"System test reported failed status for contest {contest_key}: {res}")
        time.sleep(0.5)
    print_fail(f"Timed out waiting for system test completion on {contest_key}: {last}")
    return {}


# C++ solutions engineered to discriminate between testcase 1 (pretest), testcase 2 (main1), testcase 3 (main2)
CPP_PASS_PRETEST_FAIL_MAIN2 = r"""#include <iostream>
int main() {
    long long a, b;
    if (!(std::cin >> a >> b)) return 0;
    if (a == 2 || a == 10) std::cout << (a + b) << "\n";
    else std::cout << -999999 << "\n";
    return 0;
}
"""

CPP_FAIL_PRETEST_PASS_MAIN = r"""#include <iostream>
int main() {
    long long a, b;
    if (!(std::cin >> a >> b)) return 0;
    if (a == 2) std::cout << -999999 << "\n";
    else std::cout << (a + b) << "\n";
    return 0;
}
"""

CPP_FULL_AC = r"""#include <iostream>
int main() {
    long long a, b;
    if (std::cin >> a >> b) std::cout << (a + b) << "\n";
    return 0;
}
"""


def main() -> None:
    print("==========================================================")
    print("  TYYOJ Pretest Judging & Contest System Testing E2E      ")
    print("==========================================================")

    admin_token = login("admin", "admin")
    suffix = rand_suffix()
    pwd = f"Tyyoj#Pretest9_{suffix}"

    u1_name = f"ptu1_{suffix}"
    u2_name = f"ptu2_{suffix}"
    u3_name = f"ptu3_{suffix}"
    uvirt_name = f"ptvirt_{suffix}"

    u1_token = register_user(u1_name, pwd)
    u2_token = register_user(u2_name, pwd)
    u3_token = register_user(u3_name, pwd)
    uvirt_token = register_user(uvirt_name, pwd)
    print_pass(f"Authenticated admin and isolated test contestants ({u1_name}, {u2_name}, {u3_name}, {uvirt_name})")

    prob_code = f"ptprob_{suffix}"
    zip_clone_code = f"ptzip_{suffix}"
    contest_manual_key = f"ptman_{suffix}"
    contest_auto_key = f"ptauto_{suffix}"

    try:
        # ------------------------------------------------------------------
        # TEST 1: Problem Pretest Configuration, init.yml Export & Re-Import
        # ------------------------------------------------------------------
        for pcode in (prob_code, zip_clone_code):
            http_json(
                "/admin/problems",
                method="POST",
                data={
                    "code": pcode,
                    "name": f"Pretest Math {pcode}",
                    "description": "Compute $a + b$.",
                    "time_limit": 2.0,
                    "memory_limit": 65536,
                    "points": 100,
                    "is_public": True,
                    "partial_points": True,
                    "short_circuit": False,
                    "testcase_visibility": "full_detail",
                },
                token=admin_token,
                expected_status=201,
            )

        raw_zip = make_zip({
            "1.in": "2 3\n",
            "1.out": "5\n",
            "2.in": "10 20\n",
            "2.out": "30\n",
            "3.in": "100 200\n",
            "3.out": "300\n",
        })
        post_multipart(
            f"/admin/problems/{prob_code}/data/upload",
            [("format", "auto"), ("auto_populate", "true")],
            [("zip_file", "sum_cases.zip", "application/zip", raw_zip)],
            token=admin_token,
            expected_status=200,
        )

        # Save explicit pretest flags & weights: Case 1 = Pretest (10), Case 2 = Main (45), Case 3 = Main (45)
        saved_data = http_json(
            f"/admin/problems/{prob_code}/data",
            method="PUT",
            data={
                "partial_points": True,
                "short_circuit": False,
                "testcase_visibility": "full_detail",
                "testcases": [
                    {"order_index": 1, "case_type": "normal", "input_file": "1.in", "output_file": "1.out", "points": 10.0, "is_pretest": True, "batch_number": 0},
                    {"order_index": 2, "case_type": "normal", "input_file": "2.in", "output_file": "2.out", "points": 45.0, "is_pretest": False, "batch_number": 0},
                    {"order_index": 3, "case_type": "normal", "input_file": "3.in", "output_file": "3.out", "points": 45.0, "is_pretest": False, "batch_number": 0},
                ],
            },
            token=admin_token,
            expected_status=200,
        ).get("data", {})

        saved_flags = [bool(tc.get("is_pretest")) for tc in saved_data.get("testcases", [])]
        if saved_flags != [True, False, False]:
            print_fail(f"Test 1: Expected saved is_pretest [True, False, False], got {saved_flags}")
        if "is_pretest: true" not in saved_data.get("generated_yaml", ""):
            print_fail(f"Test 1: Expected generated init.yml to contain 'is_pretest: true': {saved_data.get('generated_yaml')}")

        # Export live ZIP & verify init.yml contains is_pretest, then re-import into zip_clone_code
        dl_req = urllib.request.Request(
            f"{API_BASE}/admin/problems/{prob_code}/data/download",
            headers={"Authorization": f"Bearer {admin_token}"},
        )
        with urllib.request.urlopen(dl_req, timeout=15) as dl_resp:
            exported_bytes = dl_resp.read()
        with zipfile.ZipFile(io.BytesIO(exported_bytes), "r") as zf:
            names = zf.namelist()
            if "init.yml" not in names:
                print_fail(f"Test 1: Exported ZIP missing init.yml: {names}")
            exported_yml = zf.read("init.yml").decode("utf-8")
            if "is_pretest: true" not in exported_yml:
                print_fail(f"Test 1: Exported init.yml missing is_pretest flag:\n{exported_yml}")

        reimported = post_multipart(
            f"/admin/problems/{zip_clone_code}/data/upload",
            [("format", "auto"), ("auto_populate", "true")],
            [("zip_file", "exported_pretests.zip", "application/zip", exported_bytes)],
            token=admin_token,
            expected_status=200,
        ).get("data", {})
        reimported_flags = [bool(tc.get("is_pretest")) for tc in reimported.get("testcases", [])]
        if reimported_flags != [True, False, False]:
            print_fail(f"Test 1: Re-imported ZIP failed to preserve is_pretest [True, False, False]: got {reimported_flags}")
        print_pass("Test 1: Problem pretest flag persistence, init.yml export, and ZIP round-trip verified")

        # ------------------------------------------------------------------
        # TEST 2 & 3: Live Pretest Contest + Virtual Exception
        # ------------------------------------------------------------------
        now = datetime.now(timezone.utc)
        http_json(
            "/admin/contests",
            method="POST",
            data={
                "key": contest_manual_key,
                "name": f"Pretest Manual Contest {suffix}",
                "description": "Live pretest judging verification contest.",
                "start_time": (now - timedelta(minutes=5)).isoformat(),
                "end_time": (now + timedelta(minutes=30)).isoformat(),
                "format": "OI",
                "format_name": "ioi",
                "is_public": True,
                "enable_pretests": True,
                "auto_system_test": False,
                "system_test_pretest_passed_only": True,
                "count_pretest_points": False,
                "testcase_visibility": "full_detail",
                "problems": [
                    {"code": prob_code, "letter": "A", "label": "A", "order_index": 0, "points": 100.0, "partial": True, "is_pretested": False},
                ],
            },
            token=admin_token,
            expected_status=200,
        )

        # Verify list/detail expose enable_pretests
        cdetail = http_json(f"/contest/{contest_manual_key}", token=admin_token, expected_status=200).get("data", {})
        if not cdetail.get("enable_pretests") or cdetail.get("count_pretest_points") is not False:
            print_fail(f"Contest detail returned unexpected pretest config: {cdetail}")

        # Register 3 official users + 1 virtual user during active contest
        for utok in (u1_token, u2_token, u3_token):
            http_json(
                f"/contest/{contest_manual_key}/register",
                method="POST",
                data={"is_virtual": False},
                token=utok,
                expected_status=200,
            )
        http_json(
            f"/contest/{contest_manual_key}/virtual",
            method="POST",
            data={"is_virtual": True},
            token=uvirt_token,
            expected_status=200,
        )

        # Official User 1: passes pretest 1 & main 2, fails main 3 -> live should see ONLY pretest AC!
        sub_u1_resp = http_json(
            f"/contest/{contest_manual_key}/problem/{prob_code}/submit",
            method="POST",
            data={"language": "CPP14", "source_code": CPP_PASS_PRETEST_FAIL_MAIN2, "async": True},
            token=u1_token,
            expected_status=201,
        )
        sub_u1_id = sub_u1_resp["submission_id"]
        sub_u1 = poll_submission(sub_u1_id, u1_token, expected_phase="pretest")
        if (
            sub_u1.get("verdict") != "AC"
            or sub_u1.get("grading_phase") != "pretest"
            or sub_u1.get("pretest_passed") is not True
            or len(sub_u1.get("testcases", [])) != 1
            or sub_u1["testcases"][0].get("is_pretest") is not True
        ):
            print_fail(f"Test 2: Official User 1 pretest submission mismatch: {sub_u1}")

        # Official User 2: fails pretest 1 -> live sees Pretest WA (pretest_passed=False)
        sub_u2_resp = http_json(
            f"/contest/{contest_manual_key}/problem/{prob_code}/submit",
            method="POST",
            data={"language": "CPP14", "source_code": CPP_FAIL_PRETEST_PASS_MAIN, "async": True},
            token=u2_token,
            expected_status=201,
        )
        sub_u2_id = sub_u2_resp["submission_id"]
        sub_u2 = poll_submission(sub_u2_id, u2_token, expected_phase="pretest")
        if (
            sub_u2.get("verdict") != "WA"
            or sub_u2.get("grading_phase") != "pretest"
            or sub_u2.get("pretest_passed") is not False
        ):
            print_fail(f"Test 2: Official User 2 failed-pretest submission mismatch: {sub_u2}")

        # Official User 3: solves everything cleanly (full AC solution)
        sub_u3_resp = http_json(
            f"/contest/{contest_manual_key}/problem/{prob_code}/submit",
            method="POST",
            data={"language": "CPP14", "source_code": CPP_FULL_AC, "async": True},
            token=u3_token,
            expected_status=201,
        )
        sub_u3_id = sub_u3_resp["submission_id"]
        sub_u3 = poll_submission(sub_u3_id, u3_token, expected_phase="pretest")
        if sub_u3.get("verdict") != "AC" or sub_u3.get("pretest_passed") is not True:
            print_fail(f"Test 2: Official User 3 pretest submission mismatch: {sub_u3}")

        # Check live scoreboard: pretest-AC cell must NOT mark solved=True yet!
        sb = http_json(f"/contest/{contest_manual_key}/scoreboard", token=u1_token, expected_status=200).get("data", {})
        rows_by_user = {r["username"]: r for r in sb.get("standings", [])}
        u1_cell = rows_by_user.get(u1_name, {}).get("problem_scores", {}).get(prob_code, {})
        if u1_cell.get("solved") is not False or u1_cell.get("grading_phase") != "pretest" or u1_cell.get("pretest_passed") is not True:
            print_fail(f"Test 2: Live scoreboard cell must reflect pretest status without solved=True: {u1_cell}")

        cprob_dto = http_json(f"/contest/{contest_manual_key}", token=u1_token, expected_status=200).get("data", {})
        prob_entry = next((p for p in cprob_dto.get("problems", []) if p.get("code") == prob_code), {})
        if prob_entry.get("is_solved") is not False or prob_entry.get("is_pretest_passed") is not True:
            print_fail(f"Test 2: Contest problem DTO must set is_solved=False, is_pretest_passed=True during live pretests: {prob_entry}")
        print_pass("Test 2: Live official contest pretest-only judging & scoreboard state verified")

        # Virtual participant exception: submits SAME partial solution -> MUST evaluate ALL 3 cases in full mode with include_pretest_points=True
        sub_virt_resp = http_json(
            f"/contest/{contest_manual_key}/problem/{prob_code}/submit",
            method="POST",
            data={"language": "CPP14", "source_code": CPP_PASS_PRETEST_FAIL_MAIN2, "async": True},
            token=uvirt_token,
            expected_status=201,
        )
        sub_virt_id = sub_virt_resp["submission_id"]
        sub_virt = poll_submission(sub_virt_id, uvirt_token, expected_phase="full")
        if (
            sub_virt.get("is_virtual") is not True
            or sub_virt.get("grading_phase") != "full"
            or sub_virt.get("include_pretest_points") is not True
            or sub_virt.get("verdict") != "WA"
            or sub_virt.get("points") != 55.0
            or len(sub_virt.get("testcases", [])) != 3
        ):
            print_fail(f"Test 3: Virtual participant MUST always use full judging with include_pretest_points=True (expected 55.0 pts, 3 cases): {sub_virt}")
        print_pass("Test 3: Virtual contest participant exception (always full & include_pretest_points=True) verified")

        # ------------------------------------------------------------------
        # TEST 4: RBAC + Manual System Test (Pretest Excluded -> Included)
        # ------------------------------------------------------------------
        # Verify RBAC enforcement on POST /contest/{key}/system-test
        http_json(f"/contest/{contest_manual_key}/system-test", method="POST", data={}, token=None, expected_status=401)
        http_json(f"/contest/{contest_manual_key}/system-test", method="POST", data={}, token=u1_token, expected_status=403)

        # Trigger manual system test (contest default: pretest_passed_only=True, count_pretest_points=False)
        st_trigger = http_json(
            f"/contest/{contest_manual_key}/system-test",
            method="POST",
            data={"pretest_passed_only": True},
            token=admin_token,
            expected_status=200,
        )
        if st_trigger.get("skipped_failed_pretests") != 1:
            print_fail(f"Test 4: Expected 1 skipped failed pretest (User 2), got: {st_trigger}")
        poll_system_test_done(contest_manual_key, admin_token)

        # Check User 1 (passed pretest 1 + main 2, failed main 3; count_pretest_points=False -> 45 / 90 * 100 = 50.0)
        u1_after = poll_submission(sub_u1_id, admin_token, expected_phase="full")
        if (
            u1_after.get("verdict") != "WA"
            or u1_after.get("include_pretest_points") is not False
            or u1_after.get("points") != 50.0
            or u1_after.get("pretest_passed") is not True
            or len(u1_after.get("testcases", [])) != 3
        ):
            print_fail(f"Test 4: User 1 post-system-test (count_pretest_points=False) expected 50.0 pts: {u1_after}")

        # Check User 3 (solved all main cases; count_pretest_points=False -> still 90 / 90 * 100 = 100.0)
        u3_after = poll_submission(sub_u3_id, admin_token, expected_phase="full")
        if u3_after.get("verdict") != "AC" or u3_after.get("points") != 100.0 or u3_after.get("include_pretest_points") is not False:
            print_fail(f"Test 4: User 3 full-AC (count_pretest_points=False) expected 100.0 pts: {u3_after}")

        # Check User 2 (failed pretest -> skipped & finalized cleanly with 0.0 pts)
        u2_after = poll_submission(sub_u2_id, admin_token, expected_phase="full")
        if u2_after.get("grading_phase") != "full" or u2_after.get("points") != 0.0:
            print_fail(f"Test 4: User 2 skipped submission expected full + 0.0 pts: {u2_after}")

        # Check Virtual User stayed untouched (55.0 pts, include_pretest_points=True)
        virt_after = poll_submission(sub_virt_id, admin_token, expected_phase="full")
        if virt_after.get("is_virtual") is not True or virt_after.get("include_pretest_points") is not True or virt_after.get("points") != 55.0:
            print_fail(f"Test 4: Virtual submission must remain untouched by contest system test: {virt_after}")

        # Flip count_pretest_points = True via Admin Contest Update & re-run system test with pretest_passed_only=False
        http_json(
            f"/admin/contests/{contest_manual_key}",
            method="PUT",
            data={"count_pretest_points": True},
            token=admin_token,
            expected_status=200,
        )
        st_trigger_all = http_json(
            f"/contest/{contest_manual_key}/system-test",
            method="POST",
            data={"pretest_passed_only": False},
            token=admin_token,
            expected_status=200,
        )
        if st_trigger_all.get("queued_count", 0) < 3:
            print_fail(f"Test 4: Expected all 3 official submissions queued when pretest_passed_only=False: {st_trigger_all}")
        poll_system_test_done(contest_manual_key, admin_token)

        u1_incl = poll_submission(sub_u1_id, admin_token, expected_phase="full")
        if u1_incl.get("include_pretest_points") is not True or u1_incl.get("points") != 55.0:
            print_fail(f"Test 4: User 1 with count_pretest_points=True expected 55.0 pts: {u1_incl}")

        # Now User 2 WAS evaluated across all 3 testcases -> 0 + 45 + 45 = 90.0 pts, pretest_passed=False!
        u2_incl = poll_submission(sub_u2_id, admin_token, expected_phase="full")
        if (
            u2_incl.get("include_pretest_points") is not True
            or u2_incl.get("points") != 90.0
            or u2_incl.get("pretest_passed") is not False
            or len(u2_incl.get("testcases", [])) != 3
        ):
            print_fail(f"Test 4: User 2 re-evaluated with pretest_passed_only=False expected 90.0 pts & pretest_passed=False: {u2_incl}")
        print_pass("Test 4: Manual full system test RBAC, pretest exclusion (50.0 vs 100.0) & inclusion (55.0 / 90.0) verified")

        # ------------------------------------------------------------------
        # TEST 5: Automatic Post-Contest System Testing Scheduler
        # ------------------------------------------------------------------
        auto_now = datetime.now(timezone.utc)
        http_json(
            "/admin/contests",
            method="POST",
            data={
                "key": contest_auto_key,
                "name": f"Auto System Test {suffix}",
                "description": "Automatic post-contest system test scheduler verification.",
                "start_time": (auto_now - timedelta(seconds=60)).isoformat(),
                "end_time": (auto_now + timedelta(seconds=8)).isoformat(),
                "format": "OI",
                "format_name": "ioi",
                "is_public": True,
                "enable_pretests": True,
                "auto_system_test": True,
                "system_test_pretest_passed_only": True,
                "count_pretest_points": False,
                "testcase_visibility": "full_detail",
                "problems": [
                    {"code": prob_code, "letter": "A", "label": "A", "order_index": 0, "points": 100.0, "partial": True, "is_pretested": False},
                ],
            },
            token=admin_token,
            expected_status=200,
        )
        http_json(
            f"/contest/{contest_auto_key}/register",
            method="POST",
            data={"is_virtual": False},
            token=u1_token,
            expected_status=200,
        )
        auto_sub_resp = http_json(
            f"/contest/{contest_auto_key}/problem/{prob_code}/submit",
            method="POST",
            data={"language": "CPP14", "source_code": CPP_PASS_PRETEST_FAIL_MAIN2, "async": True},
            token=u1_token,
            expected_status=201,
        )
        auto_sub_id = auto_sub_resp["submission_id"]
        auto_live = poll_submission(auto_sub_id, u1_token, expected_phase="pretest")
        if auto_live.get("verdict") != "AC" or auto_live.get("grading_phase") != "pretest":
            print_fail(f"Test 5: Live submission before end_time expected pretest AC: {auto_live}")

        # Wait naturally past end_time + background scheduler tick (3s interval) -> completed
        poll_system_test_done(contest_auto_key, admin_token, timeout_s=45.0)
        auto_after = poll_submission(auto_sub_id, admin_token, expected_phase="full")
        if (
            auto_after.get("grading_phase") != "full"
            or auto_after.get("verdict") != "WA"
            or auto_after.get("points") != 50.0
            or len(auto_after.get("testcases", [])) != 3
        ):
            print_fail(f"Test 5: Auto system test scheduler failed to upgrade submission to 50.0 full: {auto_after}")
        print_pass("Test 5: Automatic post-contest system testing scheduler verified")

        # ------------------------------------------------------------------
        # TEST 6: Standalone Practice Submissions Always Full + Frontend Bundle Check
        # ------------------------------------------------------------------
        standalone_resp = http_json(
            "/submission/submit",
            method="POST",
            data={
                "problem_code": prob_code,
                "language": "CPP14",
                "source_code": CPP_PASS_PRETEST_FAIL_MAIN2,
                "async": True,
            },
            token=u1_token,
            expected_status=201,
        )
        standalone_sub = poll_submission(standalone_resp["submission_id"], u1_token, expected_phase="full")
        if (
            standalone_sub.get("grading_phase") != "full"
            or standalone_sub.get("include_pretest_points") is not True
            or standalone_sub.get("is_virtual") is not False
            or standalone_sub.get("verdict") != "WA"
            or standalone_sub.get("points") != 55.0
            or len(standalone_sub.get("testcases", [])) != 3
        ):
            print_fail(f"Test 6: Standalone practice submission must ALWAYS use full grading + include_pretest_points=True: {standalone_sub}")

        js_bundles = glob.glob(os.path.join(ROOT_DIR, "tyyoj-frontend/dist/assets/*.js"))
        bundle_text = "".join(open(p, "r", encoding="utf-8", errors="ignore").read() for p in js_bundles)
        for needle in ["system-test", "enable_pretests", "count_pretest_points", "pretest_not_counted", "pretest_passed"]:
            if needle not in bundle_text:
                print_fail(f"Test 6: Frontend production bundle missing pretest/system-test identifier '{needle}'")
        print_pass("Test 6: Standalone non-contest full judging invariant & frontend production bundle verified")

    finally:
        for ckey in (contest_manual_key, contest_auto_key):
            http_json(f"/admin/contests/{ckey}?hard=true", method="DELETE", token=admin_token, expected_status=None)
        for pcode in (prob_code, zip_clone_code):
            http_json(f"/admin/problem/{pcode}", method="DELETE", token=admin_token, expected_status=None)

    print("\nALL PRETEST JUDGING & CONTEST SYSTEM TESTING E2E CHECKS PASSED!")


if __name__ == "__main__":
    main()
