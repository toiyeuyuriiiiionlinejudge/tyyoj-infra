#!/usr/bin/env python3
"""
Isolated E2E Verification Suite 40:
  Phase 1: Minimal problem creation (code+name -> 201 Created), nullable Unrated (None) rating,
           unrated=true filtering, NULLS LAST sorting, clearing rating back to None.
  Phase 2: Bundled testlib.h custom checker compile-on-upload validation, invalid syntax rejection,
           no silent fallback to standard diff (IE on broken/missing checker), and Polygon quitp()
           partial scoring (PA + checker_feedback + scaled points).
  Phase 3: Problem I/O format metadata (standard vs file I/O) and caller-scoped last_submission
           auto-load (GET /problem/:code and /problem/:code/my-last-submission) with privacy isolation.
  Phase 4: 64-char SHA-256 hashed submission public_id, 7-char short_id, problem+hash resolution,
           7-char prefix & legacy numeric resolution, and Socket.IO submission_update fields.
"""

from __future__ import annotations

import io
import json
import re
import time
import urllib.request
import zipfile

from test_common import (
    BASE_URL,
    api_json as http_json,
    login,
    post_multipart,
    print_fail,
    print_pass,
    rand_suffix,
    register_temp_user,
)


def make_zip(files: dict[str, str]) -> bytes:
    """Create an in-memory ZIP archive from filename->content mapping."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in files.items():
            zf.writestr(name, content.encode("utf-8"))
    return buf.getvalue()


def poll_submission_done(lookup_key: str | int, token: str, timeout_s: float = 30.0) -> dict:
    """Poll GET /api/v2/submission/{lookup_key} until status == 'done'."""
    deadline = time.time() + timeout_s
    last_payload: dict = {}
    while time.time() < deadline:
        res = http_json(f"/submission/{lookup_key}", token=token, expected_status=200)
        data = res.get("data", {})
        last_payload = data
        if data.get("status") == "done" and data.get("verdict") not in ("QU", "?"):
            return data
        time.sleep(0.35)
    print_fail(f"Timed out waiting for submission {lookup_key}: {last_payload}")
    return {}


class PollingSocketClient:
    """Minimal pure-stdlib Engine.IO v4 / Socket.IO HTTP long-polling test client."""

    def __init__(self, base_url: str, token: str):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.sid = ""

    def connect_and_join(self, rooms: list[str]) -> None:
        with urllib.request.urlopen(f"{self.base_url}/socket.io/?EIO=4&transport=polling", timeout=5) as resp:
            raw = resp.read().decode("utf-8")
        if not raw.startswith("0"):
            raise RuntimeError(f"Unexpected Engine.IO handshake: {raw}")
        handshake = json.loads(raw[1:])
        self.sid = handshake["sid"]

        # Send Socket.IO CONNECT packet with auth token
        self._post(f"40{json.dumps({'token': self.token})}")
        self._read_once()
        for room in rooms:
            self._post(f"42{json.dumps(['join_room', {'room': room, 'token': self.token}])}")

    def _post(self, payload: str) -> None:
        req = urllib.request.Request(
            f"{self.base_url}/socket.io/?EIO=4&transport=polling&sid={self.sid}",
            data=payload.encode("utf-8"),
            headers={"Content-Type": "text/plain;charset=UTF-8"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            resp.read()

    def _read_once(self, timeout_s: float = 3.0) -> list[tuple[str, dict]]:
        events: list[tuple[str, dict]] = []
        with urllib.request.urlopen(
            f"{self.base_url}/socket.io/?EIO=4&transport=polling&sid={self.sid}",
            timeout=timeout_s,
        ) as resp:
            raw = resp.read().decode("utf-8")
        for chunk in raw.split("\x1e"):
            if chunk == "2":
                self._post("3")
            elif chunk.startswith("42"):
                try:
                    arr = json.loads(chunk[2:])
                    if isinstance(arr, list) and len(arr) >= 2 and isinstance(arr[1], dict):
                        events.append((str(arr[0]), arr[1]))
                except Exception:
                    pass
        return events

    def collect_until(self, predicate, timeout_s: float = 15.0) -> list[tuple[str, dict]]:
        collected: list[tuple[str, dict]] = []
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            try:
                batch = self._read_once(timeout_s=2.5)
                collected.extend(batch)
                if any(predicate(ev, pl) for ev, pl in collected):
                    return collected
            except Exception:
                time.sleep(0.25)
        return collected


VALID_TESTLIB_CHECKER_CPP = r'''
#include "testlib.h"
#include <string>

int main(int argc, char* argv[]) {
    registerTestlibCmd(argc, argv);
    std::string mode = ans.readWord();
    std::string out = ouf.readWord();
    if (mode == "EXACT") {
        if (out == "EXACT") {
            quitf(_ok, "Exact DNA repeat accepted");
        }
        quitf(_wa, "Expected EXACT got %s", out.c_str());
    } else if (mode == "HALF") {
        if (out == "HALF") {
            quitp(0.5, "Halfway tandem repeat score");
        }
        quitf(_wa, "Expected HALF got %s", out.c_str());
    } else {
        if (out == "VALID") {
            quitf(_ok, "Full repeat");
        }
        quitf(_wa, "Wrong tandem repeat");
    }
}
'''

DNA_SOLUTION_CPP = r'''
#include <iostream>
#include <string>

int main() {
    std::string s;
    if (std::cin >> s) {
        if (s == "exact") std::cout << "EXACT\n";
        else if (s == "half") std::cout << "HALF\n";
        else std::cout << "BAD\n";
    }
    return 0;
}
'''


def main() -> None:
    print("=================================================================")
    print("  TYYOJ Custom Checker, Unrated, Last Code & Sub Hash E2E Tests  ")
    print("=================================================================")

    admin_token = login("admin", "admin")
    suf = rand_suffix(5)
    user_a = f"phaseusera_{suf}"
    user_b = f"phaseuserb_{suf}"
    pw_a = "StrongPass!123"
    register_temp_user(user_a, pw_a)
    register_temp_user(user_b, pw_a)
    token_a = login(user_a, pw_a)
    token_b = login(user_b, pw_a)
    me_a = http_json("/auth/me", token=token_a, expected_status=200).get("data", {})
    user_a_id = me_a.get("id")

    p_unrated = f"MIN_UNRATED_{suf.upper()}"
    p_rated = f"RATED_SORT_{suf.upper()}"
    p_dna = f"DNA_CHECKER_{suf.upper()}"

    try:
        # ------------------------------------------------------------------
        # PHASE 1: Minimal Problem Create, Nullable Rating, Clear, Filter, NULLS LAST
        # ------------------------------------------------------------------
        created_min = http_json(
            "/admin/problems",
            method="POST",
            data={"code": p_unrated, "name": f"Minimal Unrated {suf}"},
            token=admin_token,
            expected_status=201,
        )
        if created_min.get("difficulty_rating") is not None or created_min.get("difficulty_tier") != "unrated":
            print_fail(f"Expected unrated None on minimal create, got {created_min}")
        min_detail = http_json(f"/admin/problem/{p_unrated}", token=admin_token, expected_status=200).get("data", {})
        if min_detail.get("is_public") is not False or min_detail.get("description") != "":
            print_fail(f"Expected is_public=False and empty description on minimal create, got {min_detail}")
        http_json(f"/problem/{p_unrated}", token=token_a, expected_status=403)

        # Set to 1700 + publish, then clear back to None (Unrated)
        http_json(
            f"/admin/problem/{p_unrated}",
            method="PUT",
            data={"difficulty_rating": 1700, "is_public": True},
            token=admin_token,
            expected_status=200,
        )
        mid = http_json(f"/problem/{p_unrated}", token=admin_token, expected_status=200).get("data", {})
        if mid.get("difficulty_rating") != 1700 or mid.get("difficulty_tier") != "expert":
            print_fail(f"Expected 1700/'expert', got {mid}")

        http_json(
            f"/admin/problem/{p_unrated}",
            method="PUT",
            data={"difficulty_rating": None},
            token=admin_token,
            expected_status=200,
        )
        cleared = http_json(f"/problem/{p_unrated}", token=admin_token, expected_status=200).get("data", {})
        if cleared.get("difficulty_rating") is not None or cleared.get("difficulty_tier") != "unrated":
            print_fail(f"Expected cleared rating None/'unrated', got {cleared}")

        http_json(
            "/admin/problems",
            method="POST",
            data={
                "code": p_rated,
                "name": f"Rated Control {suf}",
                "difficulty_rating": 1400,
                "is_public": True,
            },
            token=admin_token,
            expected_status=201,
        )

        unrated_list = http_json("/problems?unrated=true&limit=100", expected_status=200).get("data", [])
        unrated_codes = [p.get("code") for p in unrated_list]
        if p_unrated not in unrated_codes or p_rated in unrated_codes:
            print_fail(f"unrated=true filter failed: {unrated_codes}")

        for sort_dir in ("rating_asc", "rating_desc"):
            sorted_list = http_json(f"/problems?sort={sort_dir}&limit=100", expected_status=200).get("data", [])
            sorted_codes = [p.get("code") for p in sorted_list]
            if p_rated not in sorted_codes or p_unrated not in sorted_codes:
                print_fail(f"Missing problems in sort={sort_dir}: {sorted_codes}")
            if sorted_codes.index(p_rated) >= sorted_codes.index(p_unrated):
                print_fail(f"Expected {p_unrated} NULLS LAST after {p_rated} on sort={sort_dir}")
        print_pass("Phase 1: minimal 201 create, Unrated None clear/persist, unrated=true filter & NULLS LAST verified.")

        # ------------------------------------------------------------------
        # PHASE 2: Local testlib.h, Compile-on-Upload, Invalid Rejection, NO Silent Downgrade & quitp
        # ------------------------------------------------------------------
        http_json(
            "/admin/problems",
            method="POST",
            data={
                "code": p_dna,
                "name": f"DNA Tandem Repeat {suf}",
                "description": "Custom checker testlib.h verification.",
                "points": 100,
                "partial_points": True,
                "short_circuit": False,
                "is_public": True,
                "testcase_visibility": "full_detail",
            },
            token=admin_token,
            expected_status=201,
        )
        dna_zip = make_zip({
            "1.in": "exact\n",
            "1.out": "EXACT\n",
            "2.in": "half\n",
            "2.out": "HALF\n",
            "3.in": "fail\n",
            "3.out": "FAIL\n",
        })
        post_multipart(
            f"/admin/problems/{p_dna}/data/upload",
            fields=[("format", "auto"), ("auto_populate", "true")],
            files=[("zip_file", "dna.zip", "application/zip", dna_zip)],
            token=admin_token,
            expected_status=200,
        )
        http_json(
            f"/admin/problems/{p_dna}/data",
            method="PUT",
            data={
                "checker": "custom",
                "partial_points": True,
                "short_circuit": False,
                "testcase_visibility": "full_detail",
            },
            token=admin_token,
            expected_status=200,
        )

        # 2a. Broken checker must fail compilation with diagnostics & never fall back to standard diff
        bad_chk_res = http_json(
            f"/admin/problems/{p_dna}/checker",
            method="POST",
            data={
                "filename": "check.cpp",
                "source_code": '#include "testlib.h"\nint main() { broken_token ??? }\n',
            },
            token=admin_token,
            expected_status=200,
        )
        if bad_chk_res.get("valid") is not False or bad_chk_res.get("status") != "error":
            print_fail(f"Expected invalid checker compile failure, got {bad_chk_res}")
        if not bad_chk_res.get("compiler_output"):
            print_fail(f"Expected compiler diagnostic output on syntax error, got {bad_chk_res}")

        # Submitting while checker is broken MUST result in IE (never silent fallback to standard diff AC)
        ie_sub = http_json(
            f"/problem/{p_dna}/submit",
            method="POST",
            data={"language": "CPP14", "source_code": DNA_SOLUTION_CPP},
            token=token_a,
            expected_status=201,
        )
        ie_done = poll_submission_done(ie_sub["public_id"], token_a)
        if ie_done.get("verdict") != "IE":
            print_fail(f"Broken custom checker must yield IE (no silent downgrade), got {ie_done}")
        print_pass("Phase 2a: invalid checker rejected on upload with diagnostics; broken checker yields IE without fallback.")

        # 2b. Upload valid testlib.h DNA checker and verify immediate compilation + quitp partial scoring
        good_chk_res = post_multipart(
            f"/admin/problems/{p_dna}/checker",
            fields=[],
            files=[("checker", "check.cpp", "text/x-c++src", VALID_TESTLIB_CHECKER_CPP.encode("utf-8"))],
            token=admin_token,
            expected_status=200,
        )
        if not good_chk_res.get("valid") or good_chk_res.get("status") != "compiled":
            print_fail(f"Valid testlib.h checker failed compile-on-upload: {good_chk_res}")

        data_after_chk = http_json(f"/admin/problems/{p_dna}/data", token=admin_token, expected_status=200).get("data", {})
        if data_after_chk.get("checker_status") != "compiled" or not data_after_chk.get("checker_source"):
            print_fail(f"Expected persisted checker_status='compiled' & checker_source, got {data_after_chk}")

        # Subscribe to Socket.IO submission_update BEFORE submitting so Phase 4 realtime check rides on same run
        sio = PollingSocketClient(BASE_URL, token_a)
        sio.connect_and_join([f"user:{user_a_id}", "submissions_feed"])

        pa_sub = http_json(
            f"/problem/{p_dna}/submit",
            method="POST",
            data={"language": "CPP14", "source_code": DNA_SOLUTION_CPP},
            token=token_a,
            expected_status=201,
        )
        pub_id = pa_sub.get("public_id", "")
        short_id = pa_sub.get("short_id", "")
        if not re.fullmatch(r"[0-9a-f]{64}", str(pub_id)) or short_id != pub_id[:7]:
            print_fail(f"Invalid public_id/short_id in submit response: {pa_sub}")
        if pa_sub.get("problem_code") != p_dna:
            print_fail(f"Expected problem_code='{p_dna}', got {pa_sub}")

        sio_events = sio.collect_until(
            lambda ev, pl: ev == "submission_update" and pl.get("public_id") == pub_id and pl.get("status") == "done",
            timeout_s=20.0,
        )
        matched_sio = [pl for ev, pl in sio_events if ev == "submission_update" and pl.get("public_id") == pub_id]
        if not matched_sio or not any(
            pl.get("short_id") == short_id and (pl.get("problem_code") == p_dna or pl.get("problem") == p_dna)
            for pl in matched_sio
        ):
            print_fail(f"Socket.IO submission_update missing public_id/short_id/problem_code: {sio_events}")
        print_pass(f"Socket.IO submission_update delivered public_id={pub_id[:12]}... short_id={short_id} problem_code={p_dna}.")

        pa_done = poll_submission_done(pub_id, token_a)
        tcs = pa_done.get("testcases", [])
        if len(tcs) != 3:
            print_fail(f"Expected 3 testcases on DNA problem, got {pa_done}")
        if tcs[0]["verdict"] != "AC" or tcs[1]["verdict"] != "PA" or tcs[2]["verdict"] != "WA":
            print_fail(f"Expected [AC, PA, WA] from testlib.h quitp(0.5) checker, got {[c['verdict'] for c in tcs]}")
        if "Halfway tandem repeat score" not in (tcs[1].get("checker_feedback") or ""):
            print_fail(f"Expected quitp checker_feedback on case 2, got {tcs[1]}")
        if not (49.5 <= float(pa_done.get("points", 0.0)) <= 50.5):
            print_fail(f"Expected ~50.0 scaled points (1 + 0.5 + 0 of 3 cases), got {pa_done.get('points')}")
        print_pass(f"Phase 2b: local testlib.h compiled cleanly and scored [AC, PA, WA] with {pa_done.get('points')} pts!")

        # 2c. [AC, PA, AC] -> overall submission verdict MUST be PA
        pa_overall_cpp = DNA_SOLUTION_CPP.replace('std::cout << "BAD\\n"', 'std::cout << "VALID\\n"')
        pa_ov_sub = http_json(
            f"/problem/{p_dna}/submit",
            method="POST",
            data={"language": "CPP14", "source_code": pa_overall_cpp},
            token=token_a,
            expected_status=201,
        )
        pa_ov_done = poll_submission_done(pa_ov_sub["public_id"], token_a)
        if pa_ov_done.get("verdict") != "PA":
            print_fail(f"Expected overall PA verdict for [AC, PA, AC], got {pa_ov_done}")
        if not (82.5 <= float(pa_ov_done.get("points", 0.0)) <= 84.0):
            print_fail(f"Expected ~83.33 scaled points (2.5 / 3 * 100), got {pa_ov_done.get('points')}")
        print_pass(f"Phase 2c: overall submission verdict PA with {pa_ov_done.get('points')} pts verified!")

        # ------------------------------------------------------------------
        # PHASE 3: I/O Format Metadata & Caller-Scoped last_submission
        # ------------------------------------------------------------------
        http_json(
            f"/admin/problems/{p_dna}/data",
            method="PUT",
            data={
                "io_method": "file",
                "io_input_file": "DNA.INP",
                "io_output_file": "DNA.OUT",
                "checker": "custom",
            },
            token=admin_token,
            expected_status=200,
        )
        # Submit a newer PY3 code from User A
        latest_py = "print('EXACT')  # unique-user-a-last-code\n"
        py_sub = http_json(
            f"/problem/{p_dna}/submit",
            method="POST",
            data={"language": "PY3", "source_code": latest_py},
            token=token_a,
            expected_status=201,
        )
        py_pub = py_sub["public_id"]

        prob_a = http_json(f"/problem/{p_dna}", token=token_a, expected_status=200).get("data", {})
        if prob_a.get("io_method") != "file" or prob_a.get("io_input_file") != "DNA.INP" or prob_a.get("io_output_file") != "DNA.OUT":
            print_fail(f"Expected File I/O metadata on /problem/{p_dna}, got {prob_a}")
        last_a = prob_a.get("last_submission") or {}
        if last_a.get("source_code") != latest_py or last_a.get("language") != "PY3" or last_a.get("public_id") != py_pub:
            print_fail(f"Expected caller-scoped last_submission for User A, got {last_a}")

        my_last_ep = http_json(f"/problem/{p_dna}/my-last-submission", token=token_a, expected_status=200).get("data", {})
        if my_last_ep.get("source_code") != latest_py or my_last_ep.get("public_id") != py_pub:
            print_fail(f"Expected matching /my-last-submission response, got {my_last_ep}")

        prob_b = http_json(f"/problem/{p_dna}", token=token_b, expected_status=200).get("data", {})
        prob_guest = http_json(f"/problem/{p_dna}", token=None, expected_status=200).get("data", {})
        if prob_b.get("last_submission") is not None or prob_guest.get("last_submission") is not None:
            print_fail(f"Privacy leak: User A's last_submission leaked! b={prob_b.get('last_submission')} guest={prob_guest.get('last_submission')}")
        print_pass("Phase 3: File I/O metadata & caller-scoped last_submission (zero cross-user leak) verified.")

        # ------------------------------------------------------------------
        # PHASE 4: 64-char public_id, 7-char prefix, problem+hash & legacy lookups
        # ------------------------------------------------------------------
        sub_num_id = py_sub["submission_id"]
        py_short = py_sub["short_id"]

        by_prob_hash = http_json(f"/problem/{p_dna}/submission/{py_pub}", token=token_a, expected_status=200).get("data", {})
        by_full_hash = http_json(f"/submission/{py_pub}", token=token_a, expected_status=200).get("data", {})
        by_prefix = http_json(f"/submission/{py_short}", token=token_a, expected_status=200).get("data", {})
        by_legacy_id = http_json(f"/submission/{sub_num_id}", token=token_a, expected_status=200).get("data", {})
        for label, item in [
            ("problem+hash", by_prob_hash),
            ("full_hash", by_full_hash),
            ("7-char prefix", by_prefix),
            ("legacy numeric id", by_legacy_id),
        ]:
            if item.get("id") != sub_num_id or item.get("public_id") != py_pub or item.get("short_id") != py_short:
                print_fail(f"Submission lookup mismatch ({label}): expected id={sub_num_id} pub={py_pub}, got {item}")

        # Problem-scoped route must 404 when problem code does not match submission's problem
        http_json(f"/problem/{p_rated}/submission/{py_pub}", token=token_a, expected_status=404)

        subs_list = http_json("/submissions", token=token_a, expected_status=200).get("data", [])
        matching_list_items = [s for s in subs_list if s.get("id") == sub_num_id]
        if not matching_list_items or matching_list_items[0].get("public_id") != py_pub or matching_list_items[0].get("short_id") != py_short:
            print_fail(f"Submissions feed missing public_id/short_id: {matching_list_items}")
        print_pass("Phase 4: 64-char SHA-256 public_id, 7-char prefix, problem+hash route, and wrong-problem 404 verified.")

        print("=================================================================")
        print("  ALL CUSTOM CHECKER, UNRATED, LAST-CODE & HASH SUITES PASSED!   ")
        print("=================================================================")
    finally:
        for code in (p_dna, p_rated, p_unrated):
            http_json(f"/admin/problem/{code}", method="DELETE", token=admin_token, expected_status=None)


if __name__ == "__main__":
    main()
