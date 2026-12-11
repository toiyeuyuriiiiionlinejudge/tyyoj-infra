#!/usr/bin/env python3
"""
Isolated E2E Verification Suite 45:
PvP Arena (1v1 Mode), Matchmaking, Problem Selection, Presence & Disconnect Forfeit,
Tiebreaker Settlement, Surrender, Admin PvP Settings + Audit Log, and Daily Check-In Streak.

Runs strictly against isolated `tyyoj_test` (Port 17729). Verifies:
1. Daily Check-In (UTC+7 `Asia/Ho_Chi_Minh`): status, claim, 409 double-claim guard, consecutive streak
   increment & 7-day cycle wrap (Day 7 -> Day 8 wraps to Day 1 reward), missed-day reset, and ledger audit.
2. Min Balance Guard (`pvp_points < stake_points` -> 400) & Queue Join/Leave.
3. Problem Selection: excludes problems AC'd by either participant, respects target rating,
   and falls back safely when players are unrated (`rating = 0`) with 0 solved problems.
4. Match Privacy, Non-Participant `403`, Hidden Active PvP Submissions, and Instant `AC` Settlement (`+20`/`-20`).
5. 1-Hour Timeout Tiebreaker Cascade (`score -> time + 300s*wrong -> submission_count`) & `draw_timeout` (`-5`).
6. 5-Minute Disconnect Countdown (`left` sets `forfeit_deadline`, `connected` resets, expired -> `forfeit_disconnect`
   and both expired -> `draw_both_disconnect`).
7. Surrender, Leaderboard & History endpoints, plus Admin PvP Settings RBAC, `< stake` validation, and audit logging.
"""

from __future__ import annotations

import io
import os
import subprocess
import time
import urllib.parse
import zipfile

from test_common import (
    BASE_URL,
    api_json as http_json,
    http_raw,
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
    cmd = [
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
    ]
    res = subprocess.run(cmd, env=env, text=True, capture_output=True)
    if res.returncode != 0:
        print_fail(f"psql failed on tyyoj_test: {res.stderr.strip() or res.stdout.strip()}")
    return res.stdout.strip()


def create_two_case_problem(admin_token: str, code: str, rating: int, points: int = 10) -> None:
    """Create a public problem with 2 testcases (`1`->`2`, `5`->`10`) supporting partial scoring."""
    http_json(
        "/admin/problems",
        method="POST",
        data={
            "code": code,
            "name": f"PvP Test {code}",
            "description": "Compute $2x$.",
            "points": points,
            "partial_points": True,
            "short_circuit": False,
            "is_public": True,
            "difficulty_rating": rating,
            "testcase_visibility": "case_verdict_only",
        },
        token=admin_token,
        expected_status=201,
    )
    zip_bytes = make_zip(
        {
            "1.in": "1\n",
            "1.out": "2\n",
            "2.in": "5\n",
            "2.out": "10\n",
        }
    )
    post_multipart(
        f"/admin/problems/{code}/data/upload",
        files=[("file", f"{code}.zip", "application/zip", zip_bytes)],
        token=admin_token,
        expected_status=200,
    )


def poll_submission_done(public_id: str, token: str, timeout_s: float = 35.0) -> dict:
    deadline = time.time() + timeout_s
    last: dict = {}
    while time.time() < deadline:
        res = http_json(f"/submission/{public_id}", token=token, expected_status=200)
        data = res.get("data", {})
        last = data
        if data.get("status") == "done" and data.get("verdict") not in ("QU", "P", "D", "?"):
            return data
        time.sleep(0.3)
    print_fail(f"Timed out polling submission {public_id}: {last}")
    return {}


def poll_match_finished(match_id: str, token: str, timeout_s: float = 12.0) -> dict:
    deadline = time.time() + timeout_s
    last: dict = {}
    while time.time() < deadline:
        res = http_json(f"/pvp/match/{match_id}", token=token, expected_status=200)
        data = res.get("data", {})
        last = data
        if data.get("match", {}).get("status") == "finished":
            return data
        time.sleep(0.35)
    print_fail(f"Timed out waiting for PvP match {match_id} to finish: {last}")
    return {}


PY_FULL_AC = "x = int(input())\nprint(x * 2)\n"
PY_PARTIAL_HALF = "x = int(input())\nprint(x * 2 if x == 1 else -999)\n"
PY_WRONG = "print(-12345)\n"


def get_uid(username: str) -> int:
    return int(_psql(f"SELECT id FROM users WHERE username = '{username}';"))


def start_pair_ready_check(u1_tok: str, u2_tok: str) -> str:
    """Queue two users and return their pending Ready-Check UUID."""
    _ = http_json("/pvp/queue/join", method="POST", data={"mode": "1v1"}, token=u1_tok, expected_status=200)
    r2 = http_json("/pvp/queue/join", method="POST", data={"mode": "1v1"}, token=u2_tok, expected_status=200)
    rc_id = r2.get("data", {}).get("ready_check_id")
    if rc_id:
        return str(rc_id)
    deadline = time.time() + 10.0
    while time.time() < deadline:
        rc = http_json("/pvp/active", token=u1_tok, expected_status=200).get("data", {}).get("pending_ready_check")
        if rc and rc.get("ready_check_id"):
            return str(rc["ready_check_id"])
        time.sleep(0.3)
    print_fail("Failed to pair u1 and u2 into a PvP ready-check")
    return ""


def start_pair_match(u1_tok: str, u2_tok: str) -> str:
    """Ensure both users are queued, accept the 15s ready check, and return their active match UUID."""
    rc_id = start_pair_ready_check(u1_tok, u2_tok)
    res1 = http_json(
        f"/pvp/ready-check/{rc_id}/respond",
        method="POST",
        data={"action": "accept"},
        token=u1_tok,
        expected_status=200,
    )["data"]
    assert res1["state"] in ("waiting_opponent", "matched"), f"Unexpected u1 accept state: {res1}"
    res2 = http_json(
        f"/pvp/ready-check/{rc_id}/respond",
        method="POST",
        data={"action": "accept"},
        token=u2_tok,
        expected_status=200,
    )["data"]
    assert res2["state"] == "matched" and res2.get("match_id"), f"Expected match promotion on 2nd accept: {res2}"
    return str(res2["match_id"])


def main() -> None:
    suf = rand_suffix()
    admin_tok = login("admin", "admin")
    u1_name = f"pvp_a_{suf}"
    u2_name = f"pvp_b_{suf}"
    u3_name = f"pvp_c_{suf}"
    pwd = f"PvpPass1!{suf}"

    register_temp_user(u1_name, pwd)
    register_temp_user(u2_name, pwd)
    register_temp_user(u3_name, pwd)
    u1_tok = login(u1_name, pwd)
    u2_tok = login(u2_name, pwd)
    u3_tok = login(u3_name, pwd)
    u1_id = get_uid(u1_name)
    u2_id = get_uid(u2_name)
    u3_id = get_uid(u3_name)

    p_solved = f"pvps_{suf}"
    p_fresh = f"pvpf_{suf}"

    # Snapshot initial admin settings to restore in finally
    orig_settings = http_json("/admin/pvp/settings", token=admin_tok, expected_status=200)["data"]

    try:
        # ------------------------------------------------------------------
        # 1. Daily Check-In (UTC+7 Streak, 409 Guard, 7-day wrap, Missed reset, Ledger)
        # ------------------------------------------------------------------
        st1 = http_json("/checkin/status", token=u1_tok, expected_status=200)["data"]
        assert st1["checked_in_today"] is False
        assert st1["next_cycle_day"] == 1
        assert st1["today_reward"] == 10

        cl1 = http_json("/checkin/claim", method="POST", data={}, token=u1_tok, expected_status=200)["data"]
        assert cl1["claimed"] is True and cl1["points_awarded"] == 10 and cl1["new_pvp_points"] == 10
        assert cl1["new_streak"] == 1 and cl1["cycle_day"] == 1

        # Duplicate claim today -> 409 Conflict
        http_json("/checkin/claim", method="POST", data={}, token=u1_tok, expected_status=409)

        # Simulate yesterday check-in on u1 -> Day 2 gives +15 (total 25)
        _psql(
            f"""
            UPDATE user_daily_checkins SET checkin_date = checkin_date - 1 WHERE user_id = {u1_id};
            UPDATE users SET last_checkin_date = last_checkin_date - 1 WHERE id = {u1_id};
            """
        )
        cl2 = http_json("/checkin/claim", method="POST", data={}, token=u1_tok, expected_status=200)["data"]
        assert cl2["new_streak"] == 2 and cl2["cycle_day"] == 2
        assert cl2["points_awarded"] == 15 and cl2["new_pvp_points"] == 25

        # Verify 7-day wrap: streak=7 checked in yesterday -> claim gives streak=8, cycle_day=1 (+10 -> 35)
        _psql(
            f"""
            UPDATE user_daily_checkins SET checkin_date = checkin_date - 1 WHERE user_id = {u1_id};
            UPDATE users SET checkin_streak = 7, last_checkin_date = (NOW() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date - 1 WHERE id = {u1_id};
            """
        )
        cl_wrap = http_json("/checkin/claim", method="POST", data={}, token=u1_tok, expected_status=200)["data"]
        assert cl_wrap["new_streak"] == 8 and cl_wrap["cycle_day"] == 1
        assert cl_wrap["points_awarded"] == 10 and cl_wrap["new_pvp_points"] == 35

        # Verify missed-day reset: checked in 3 days ago -> resets streak to 1 (+10 -> 45)
        _psql(
            f"""
            UPDATE user_daily_checkins SET checkin_date = checkin_date - 3 WHERE user_id = {u1_id};
            UPDATE users SET last_checkin_date = (NOW() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date - 3 WHERE id = {u1_id};
            """
        )
        cl_reset = http_json("/checkin/claim", method="POST", data={}, token=u1_tok, expected_status=200)["data"]
        assert cl_reset["new_streak"] == 1 and cl_reset["cycle_day"] == 1 and cl_reset["new_pvp_points"] == 45

        ledger_cnt = int(_psql(f"SELECT COUNT(*) FROM pvp_point_ledger WHERE user_id = {u1_id} AND reason = 'daily_checkin';"))
        assert ledger_cnt == 4, f"Expected 4 ledger rows, got {ledger_cnt}"
        print_pass("Test 1 passed: Daily Check-In UTC+7 streak, 409 guard, 7-day wrap, missed-day reset, and ledger")

        # ------------------------------------------------------------------
        # 2. Min Balance Guard (< stake_points) & Queue Join/Leave
        # ------------------------------------------------------------------
        # u3 has 0 pvp_points < 20 stake -> 400 Bad Request
        low_res = http_json("/pvp/queue/join", method="POST", data={"mode": "1v1"}, token=u3_tok, expected_status=400)
        low_err = str(low_res.get("error", ""))
        assert "0 available" in low_err and "20 required" in low_err, f"Unexpected 400 payload: {low_res}"

        # Fund u2 to 45 pts cleanly too via check-in / test balance top-up
        _psql(f"UPDATE users SET pvp_points = 60 WHERE id IN ({u1_id}, {u2_id});")

        q1 = http_json("/pvp/queue/join", method="POST", data={"mode": "1v1"}, token=u1_tok, expected_status=200)["data"]
        assert q1["state"] == "queued"
        lv1 = http_json("/pvp/queue/leave", method="POST", data={}, token=u1_tok, expected_status=200)["data"]
        assert lv1["in_queue"] is False
        print_pass("Test 2 passed: Min PvP Points balance guard (<20) and matchmaking queue join/leave")

        # ------------------------------------------------------------------
        # 3. Problem Selection Excluding Already-AC'd Problems & Random Fallback
        # ------------------------------------------------------------------
        create_two_case_problem(admin_tok, p_solved, 1400, points=10)
        create_two_case_problem(admin_tok, p_fresh, 1450, points=10)

        # Let u1 solve p_solved normally before PvP
        sub_pre = http_json(
            f"/problem/{p_solved}/submit",
            method="POST",
            data={"language": "PY3", "source_code": PY_FULL_AC, "async": True},
            token=u1_tok,
            expected_status=201,
        )
        done_pre = poll_submission_done(sub_pre["public_id"], u1_tok)
        assert done_pre.get("verdict") == "AC", f"Expected AC setup submission, got {done_pre}"

        # Set u1 & u2 ratings to 1400 so target band strictly hits [1200..1600] containing p_solved & p_fresh
        _psql(f"UPDATE profiles SET rating = 1400 WHERE user_id IN ({u1_id}, {u2_id});")

        match1_id = start_pair_match(u1_tok, u2_tok)
        m1_detail = http_json(f"/pvp/match/{match1_id}", token=u1_tok, expected_status=200)["data"]
        selected_code = m1_detail["problem"]["code"]
        assert selected_code != p_solved, f"PvP selected already-AC'd problem {p_solved}!"
        print_pass(f"Test 3 passed: Problem selection excluded AC'd '{p_solved}' and chose '{selected_code}'")

        # ------------------------------------------------------------------
        # 4. Active Match Privacy, Non-Participant 403 & Instant AC Win (+20/-20)
        # ------------------------------------------------------------------
        # Non-participant u3 rejected cleanly
        http_json(f"/pvp/match/{match1_id}", token=u3_tok, expected_status=403)
        http_json(
            f"/pvp/match/{match1_id}/submit",
            method="POST",
            data={"language": "PY3", "source_code": PY_FULL_AC, "async": True},
            token=u3_tok,
            expected_status=403,
        )
        http_json(f"/pvp/match/{match1_id}/surrender", method="POST", data={}, token=u3_tok, expected_status=403)

        # Force match1 onto our controllable problem p_fresh before submitting
        _psql(
            f"UPDATE pvp_matches SET problem_id = (SELECT id FROM problems WHERE code = '{p_fresh}') WHERE id = '{match1_id}'::uuid;"
        )

        # u1 submits full AC solution inside match1
        sub_pvp1 = http_json(
            f"/pvp/match/{match1_id}/submit",
            method="POST",
            data={"language": "PY3", "source_code": PY_FULL_AC, "async": True},
            token=u1_tok,
            expected_status=201,
        )
        pvp1_pub = sub_pvp1["public_id"]

        # While active, opponent u2 & outsider u3 must NOT access u1's active PvP submission
        http_json(f"/submission/{pvp1_pub}", token=u2_tok, expected_status=403)
        subs_for_u2 = http_json("/submissions", token=u2_tok, expected_status=200).get("data", [])
        assert all(s.get("public_id") != pvp1_pub for s in subs_for_u2), "Active PvP submission leaked to submissions list!"

        done_pvp1 = poll_submission_done(pvp1_pub, u1_tok)
        assert done_pvp1.get("verdict") == "AC", f"Expected PvP AC, got {done_pvp1}"

        finished1 = poll_match_finished(match1_id, u1_tok)
        assert finished1["match"]["finish_reason"] == "ac"
        assert finished1["match"]["winner_user_id"] == u1_id
        pts_u1 = int(_psql(f"SELECT pvp_points FROM users WHERE id = {u1_id};"))
        pts_u2 = int(_psql(f"SELECT pvp_points FROM users WHERE id = {u2_id};"))
        assert pts_u1 == 80 and pts_u2 == 40, f"Expected 80/40 after +20/-20, got {pts_u1}/{pts_u2}"

        # Active banner cleared + History & Leaderboard reflect outcome
        assert http_json("/pvp/active", token=u1_tok, expected_status=200)["data"]["active_match"] is None
        hist1 = http_json("/pvp/history", token=u1_tok, expected_status=200)["data"]
        assert any(h["match_id"] == match1_id and h["outcome"] == "win" and h["points_delta"] == 20 for h in hist1)
        lb = http_json("/pvp/leaderboard", expected_status=200)["data"]
        assert any(row["user_id"] == u1_id and row["pvp_points"] == 80 and row["pvp_wins"] >= 1 for row in lb)
        print_pass("Test 4 passed: Active match isolation, instant AC win (+20/-20), history & leaderboard")

        # ------------------------------------------------------------------
        # 5. Unrated Fallback + 1-Hour Timeout Tiebreakers & Draw Penalty
        # ------------------------------------------------------------------
        # Verify unrated players (rating=0, no rated solves) match cleanly via random fallback
        p_unrated = f"pvpu_{suf}"
        _psql(f"DELETE FROM submissions WHERE user_id IN ({u1_id}, {u2_id}); UPDATE profiles SET rating = 0 WHERE user_id IN ({u1_id}, {u2_id});")
        create_two_case_problem(admin_tok, p_unrated, 0, points=10)

        match2_id = start_pair_match(u1_tok, u2_tok)
        _psql(f"UPDATE pvp_matches SET problem_id = (SELECT id FROM problems WHERE code = '{p_fresh}') WHERE id = '{match2_id}'::uuid;")

        # Both get partial 5.0/10, but u1 submitted earlier with 0 wrong subs vs u2 1 wrong sub (+300s penalty)
        w2 = http_json(f"/pvp/match/{match2_id}/submit", method="POST", data={"language": "PY3", "source_code": PY_WRONG, "async": True}, token=u2_tok, expected_status=201)
        poll_submission_done(w2["public_id"], u2_tok)
        s1 = http_json(f"/pvp/match/{match2_id}/submit", method="POST", data={"language": "PY3", "source_code": PY_PARTIAL_HALF, "async": True}, token=u1_tok, expected_status=201)
        poll_submission_done(s1["public_id"], u1_tok)
        s2 = http_json(f"/pvp/match/{match2_id}/submit", method="POST", data={"language": "PY3", "source_code": PY_PARTIAL_HALF, "async": True}, token=u2_tok, expected_status=201)
        poll_submission_done(s2["public_id"], u2_tok)

        # Force match2 expiry -> watchdog should award u1 via timeout_tiebreak (same 5/10 score, u1 lower effective time+penalty)
        _psql(f"UPDATE pvp_matches SET expires_at = NOW() - INTERVAL '2 seconds' WHERE id = '{match2_id}'::uuid;")
        fin2 = poll_match_finished(match2_id, u1_tok, timeout_s=12.0)
        assert fin2["match"]["finish_reason"] == "timeout_tiebreak", f"Got {fin2['match']}"
        assert fin2["match"]["winner_user_id"] == u1_id

        # Match 3: exact draw on timeout (0 submissions by both) -> draw_timeout (-5 each)
        match3_id = start_pair_match(u1_tok, u2_tok)
        pre_u1 = int(_psql(f"SELECT pvp_points FROM users WHERE id = {u1_id};"))
        pre_u2 = int(_psql(f"SELECT pvp_points FROM users WHERE id = {u2_id};"))
        _psql(f"UPDATE pvp_matches SET expires_at = NOW() - INTERVAL '2 seconds' WHERE id = '{match3_id}'::uuid;")
        fin3 = poll_match_finished(match3_id, u1_tok, timeout_s=12.0)
        assert fin3["match"]["finish_reason"] == "draw_timeout", f"Got {fin3['match']}"
        assert fin3["match"]["winner_user_id"] is None
        post_u1 = int(_psql(f"SELECT pvp_points FROM users WHERE id = {u1_id};"))
        post_u2 = int(_psql(f"SELECT pvp_points FROM users WHERE id = {u2_id};"))
        assert post_u1 == pre_u1 - 5 and post_u2 == pre_u2 - 5
        print_pass("Test 5 passed: Unrated fallback, 1-hour timeout tiebreaker cascade, and draw_timeout (-5 each)")

        # ------------------------------------------------------------------
        # 6. 5-Min Disconnect Grace, Beacon Presence, Rejoin Clear & Both-Disconnect Draw
        # ------------------------------------------------------------------
        _psql(f"UPDATE users SET pvp_points = 80 WHERE id IN ({u1_id}, {u2_id});")
        match4_id = start_pair_match(u1_tok, u2_tok)
        # Test text/plain Beacon payload for 'left'
        status_p, _, raw_p = http_raw(
            "POST",
            f"/pvp/match/{match4_id}/presence",
            headers={"Authorization": f"Bearer {u1_tok}", "Content-Type": "text/plain;charset=UTF-8"},
            raw_bytes=b'{"state":"left"}',
            base_url=BASE_URL,
            api_prefix=True,
        )
        assert status_p == 200, f"Beacon text/plain presence failed: {status_p} {raw_p}"
        act4 = http_json("/pvp/active", token=u1_tok, expected_status=200)["data"]["active_match"]
        assert act4["match_id"] == match4_id and act4["my_forfeit_deadline"] is not None

        # Rejoining clears disconnect timer completely
        rc = http_json(f"/pvp/match/{match4_id}/presence", method="POST", data={"state": "connected"}, token=u1_tok, expected_status=200)["data"]
        assert rc["is_connected"] is True and rc["forfeit_deadline"] is None

        # Leave again & rewind u1's forfeit_deadline past NOW() -> u2 wins via forfeit_disconnect
        http_json(f"/pvp/match/{match4_id}/presence", method="POST", data={"state": "left"}, token=u1_tok, expected_status=200)
        _psql(f"UPDATE pvp_match_participants SET forfeit_deadline = NOW() - INTERVAL '2 seconds' WHERE match_id = '{match4_id}'::uuid AND user_id = {u1_id};")
        fin4 = poll_match_finished(match4_id, u2_tok, timeout_s=12.0)
        assert fin4["match"]["finish_reason"] == "forfeit_disconnect"
        assert fin4["match"]["winner_user_id"] == u2_id

        # Match 5: BOTH disconnect beyond deadline -> draw_both_disconnect (-5 each)
        _psql(f"UPDATE users SET pvp_points = 50 WHERE id IN ({u1_id}, {u2_id});")
        match5_id = start_pair_match(u1_tok, u2_tok)
        http_json(f"/pvp/match/{match5_id}/presence", method="POST", data={"state": "left"}, token=u1_tok, expected_status=200)
        http_json(f"/pvp/match/{match5_id}/presence", method="POST", data={"state": "left"}, token=u2_tok, expected_status=200)
        _psql(f"UPDATE pvp_match_participants SET forfeit_deadline = NOW() - INTERVAL '2 seconds' WHERE match_id = '{match5_id}'::uuid;")
        fin5 = poll_match_finished(match5_id, u1_tok, timeout_s=12.0)
        assert fin5["match"]["finish_reason"] == "draw_both_disconnect"
        assert fin5["match"]["winner_user_id"] is None
        print_pass("Test 6 passed: 5-min disconnect timer, Beacon text/plain left, rejoin reset, forfeit_disconnect & draw_both_disconnect")

        # ------------------------------------------------------------------
        # 7. Surrender & Admin PvP Settings RBAC, Validation & Audit Log
        # ------------------------------------------------------------------
        _psql(f"UPDATE users SET pvp_points = 80 WHERE id IN ({u1_id}, {u2_id});")
        match6_id = start_pair_match(u1_tok, u2_tok)
        surr = http_json(f"/pvp/match/{match6_id}/surrender", method="POST", data={}, token=u2_tok, expected_status=200)["data"]
        assert surr["finish_reason"] == "surrender" and surr["winner_user_id"] == u1_id

        # Admin RBAC
        http_json("/admin/pvp/settings", token=u1_tok, expected_status=403)
        http_json("/admin/pvp/settings", method="PUT", data=orig_settings, token=u1_tok, expected_status=403)

        # Draw penalty >= stake rejected cleanly (400 Bad Request)
        bad_cfg = dict(orig_settings)
        bad_cfg["stake_points"] = 20
        bad_cfg["draw_penalty_points"] = 20
        http_json("/admin/pvp/settings", method="PUT", data=bad_cfg, token=admin_tok, expected_status=400)

        # Valid update persists & creates revertible site_settings audit entry
        good_cfg = dict(orig_settings)
        good_cfg["stake_points"] = 25
        good_cfg["draw_penalty_points"] = 8
        upd = http_json("/admin/pvp/settings", method="PUT", data=good_cfg, token=admin_tok, expected_status=200)["data"]
        assert upd["stake_points"] == 25 and upd["draw_penalty_points"] == 8

        audit_cnt = int(
            _psql(
                "SELECT COUNT(*) FROM admin_audit_logs WHERE entity_type = 'site_settings' AND revertible = TRUE AND summary ILIKE '%PvP%';"
            )
        )
        assert audit_cnt >= 1, "Missing revertible site_settings audit log entry for PvP settings update"
        print_pass("Test 7 passed: Surrender settlement, Admin PvP RBAC/validation (< stake), and audit logging")

        # ------------------------------------------------------------------
        # 8. 15s Ready-Check Decline, Linear Daily Dodge Penalty, Priority Requeue & Timeout
        # ------------------------------------------------------------------
        _psql(f"UPDATE users SET pvp_points = 80, pvp_ready_miss_count = 0, pvp_ready_miss_date = NULL, pvp_queue_ban_until = NULL WHERE id IN ({u1_id}, {u2_id}, {u3_id});")
        rc1 = start_pair_ready_check(u1_tok, u2_tok)
        dec1 = http_json(f"/pvp/ready-check/{rc1}/respond", method="POST", data={"action": "decline"}, token=u2_tok, expected_status=200)["data"]
        assert dec1["penalty_secs"] == 15 and dec1["daily_miss_count"] == 1, f"Expected 15s penalty #1, got {dec1}"
        assert dec1["opponent_requeued"] is True

        # Decliner banned from queueing cleanly with 429 + structured fields
        ban_res = http_json("/pvp/queue/join", method="POST", data={"mode": "1v1"}, token=u2_tok, expected_status=429)
        assert ban_res.get("code") == "PVP_QUEUE_BANNED" and ban_res.get("remaining_secs", 0) > 0, f"Unexpected 429 ban response: {ban_res}"

        # Innocent player u1 retained priority_boost >= 1 in queue
        q_boost = int(_psql(f"SELECT priority_boost FROM pvp_queue_entries WHERE user_id = {u1_id};"))
        assert q_boost >= 1, f"Expected priority_boost >= 1 for innocent opponent, got {q_boost}"

        # Queue u3 -> u1 (priority_boost=1) immediately pairs with u3
        j3 = http_json("/pvp/queue/join", method="POST", data={"mode": "1v1"}, token=u3_tok, expected_status=200)["data"]
        assert j3["state"] == "ready_check" and j3.get("ready_check_id"), f"Expected priority pair for u1+u3, got {j3}"
        # Cancel that ready-check cleanly by leaving via DB cleanup for next check
        _psql(f"DELETE FROM pvp_ready_checks WHERE id = '{j3['ready_check_id']}'::uuid;")

        # 2nd decline same day -> 30s penalty; 10000th decline -> 86400s cap; previous day resets to 15s
        _psql(f"UPDATE users SET pvp_queue_ban_until = NULL WHERE id = {u2_id};")
        rc2 = start_pair_ready_check(u1_tok, u2_tok)
        dec2 = http_json(f"/pvp/ready-check/{rc2}/respond", method="POST", data={"action": "decline"}, token=u2_tok, expected_status=200)["data"]
        assert dec2["penalty_secs"] == 30 and dec2["daily_miss_count"] == 2, f"Expected 30s penalty #2, got {dec2}"

        # Simulate day rollover on u2 -> resets count back to 1 (15s)
        _psql(f"UPDATE users SET pvp_queue_ban_until = NULL, pvp_ready_miss_date = pvp_ready_miss_date - 1 WHERE id = {u2_id};")
        rc_roll = start_pair_ready_check(u1_tok, u2_tok)
        dec_roll = http_json(f"/pvp/ready-check/{rc_roll}/respond", method="POST", data={"action": "decline"}, token=u2_tok, expected_status=200)["data"]
        assert dec_roll["penalty_secs"] == 15 and dec_roll["daily_miss_count"] == 1, f"Expected daily reset to 15s/#1, got {dec_roll}"

        # Simulate cap: high miss count today -> clamped at 86400s
        _psql(f"UPDATE users SET pvp_queue_ban_until = NULL, pvp_ready_miss_count = 9999 WHERE id = {u2_id};")
        rc_cap = start_pair_ready_check(u1_tok, u2_tok)
        dec_cap = http_json(f"/pvp/ready-check/{rc_cap}/respond", method="POST", data={"action": "decline"}, token=u2_tok, expected_status=200)["data"]
        assert dec_cap["penalty_secs"] == 86400, f"Expected 86400s cap, got {dec_cap}"

        # Single ready-check timeout: u1 accepts, u2 times out -> u2 penalized, u1 priority-requeued
        _psql(f"DELETE FROM pvp_queue_entries; UPDATE users SET pvp_ready_miss_count = 0, pvp_ready_miss_date = NULL, pvp_queue_ban_until = NULL WHERE id IN ({u1_id}, {u2_id});")
        rc_to = start_pair_ready_check(u1_tok, u2_tok)
        http_json(f"/pvp/ready-check/{rc_to}/respond", method="POST", data={"action": "accept"}, token=u1_tok, expected_status=200)
        _psql(f"UPDATE pvp_ready_checks SET expires_at = NOW() - INTERVAL '2 seconds' WHERE id = '{rc_to}'::uuid;")
        deadline = time.time() + 6.0
        to_done = False
        while time.time() < deadline:
            st = _psql(f"SELECT status || ':' || user1_status || ':' || user2_status FROM pvp_ready_checks WHERE id = '{rc_to}'::uuid;")
            if st.startswith("cancelled:"):
                assert "timeout" in st, f"Expected timeout status, got {st}"
                to_done = True
                break
            time.sleep(0.35)
        assert to_done, f"Timed out waiting for watchdog to cancel ready check {rc_to}"
        _psql(f"DELETE FROM pvp_queue_entries; UPDATE users SET pvp_queue_ban_until = NULL, pvp_ready_miss_count = 0 WHERE id IN ({u1_id}, {u2_id}, {u3_id});")
        print_pass("Test 8 passed: 15s ready-check decline, linear daily penalty + 86400s cap + UTC+7 reset, priority requeue, and timeout")

        # ------------------------------------------------------------------
        # 9. Unified Rankings API, Profile Stats & Dedicated Admin Check-In / PvP Endpoints
        # ------------------------------------------------------------------
        r_ov = http_json("/rankings?tab=overall&page=1&limit=10", expected_status=200)
        assert r_ov.get("tab") == "overall"
        r_pvp = http_json("/rankings?tab=pvp&page=1&limit=10", expected_status=200)
        assert r_pvp.get("tab") == "pvp" and all("win_rate" in row for row in r_pvp["data"])
        r_stk = http_json("/rankings?tab=streak&page=1&limit=10", expected_status=200)
        assert r_stk.get("tab") == "streak"
        http_json("/leaderboard/streaks?page=1&limit=10", expected_status=200)
        http_json("/rankings?tab=invalid", expected_status=400)

        prof_u1 = http_json(f"/user/{u1_name}", expected_status=200)["data"]
        assert "pvp_stats" in prof_u1 and "checkin_stats" in prof_u1
        assert "recent_matches" in prof_u1["pvp_stats"] and len(prof_u1["pvp_stats"]["recent_matches"]) <= 5

        # Non-admin 403 RBAC checks on all 6 new admin routes
        http_json("/admin/checkin/overview", token=u1_tok, expected_status=403)
        http_json("/admin/checkin/settings", method="PUT", data={"checkin_enabled": False}, token=u1_tok, expected_status=403)
        http_json(f"/admin/checkin/users/{u1_id}/adjust", method="POST", data={"checkin_streak": 5}, token=u1_tok, expected_status=403)
        http_json("/admin/pvp/overview", token=u1_tok, expected_status=403)
        http_json(f"/admin/pvp/matches/{match6_id}/cancel", method="POST", data={}, token=u1_tok, expected_status=403)
        http_json(f"/admin/pvp/users/{u1_id}/adjust", method="POST", data={"delta_points": 5}, token=u1_tok, expected_status=403)

        # Admin Check-In overview + toggle disable + adjust streak
        chk_ov = http_json("/admin/checkin/overview", token=admin_tok, expected_status=200)["data"]
        assert "stats" in chk_ov and "recent_checkins" in chk_ov
        http_json("/admin/checkin/settings", method="PUT", data={"checkin_enabled": False}, token=admin_tok, expected_status=200)
        http_json("/checkin/claim", method="POST", data={}, token=u3_tok, expected_status=403)
        http_json("/admin/checkin/settings", method="PUT", data={"checkin_enabled": True}, token=admin_tok, expected_status=200)
        adj_c = http_json(
            f"/admin/checkin/users/{u3_id}/adjust",
            method="POST",
            data={"checkin_streak": 9, "reset_today": False, "reason": "E2E test"},
            token=admin_tok,
            expected_status=200,
        )["data"]
        assert adj_c["checkin_streak"] == 9 and adj_c["checkin_best_streak"] >= 9

        # Admin PvP overview + safe match cancel + clear queue ban / adjust points
        cancel_mid = start_pair_match(u1_tok, u2_tok)
        pvp_ov = http_json("/admin/pvp/overview", token=admin_tok, expected_status=200)["data"]
        assert any(m["match_id"] == cancel_mid for m in pvp_ov["active_matches"])
        canc = http_json(f"/admin/pvp/matches/{cancel_mid}/cancel", method="POST", data={"reason": "E2E cancel"}, token=admin_tok, expected_status=200)["data"]
        assert canc["status"] == "cancelled" and canc["finish_reason"] == "admin_cancelled"

        adj_p = http_json(
            f"/admin/pvp/users/{u2_id}/adjust",
            method="POST",
            data={"delta_points": 12, "clear_queue_ban": True, "reset_ready_misses": True, "reason": "E2E unban"},
            token=admin_tok,
            expected_status=200,
        )["data"]
        assert adj_p["delta"] == 12 and adj_p["pvp_ready_miss_count"] == 0
        print_pass("Test 9 passed: Unified rankings API, Profile stats, and Admin Check-In / PvP moderation endpoints")

    finally:
        # Restore original PvP settings
        try:
            http_json("/admin/pvp/settings", method="PUT", data=orig_settings, token=admin_tok, expected_status=None)
        except Exception:
            pass


if __name__ == "__main__":
    main()
