#!/usr/bin/env python3
"""
test_inline_live_judging.py
End-to-end verification for inline live judging progress & score card:
1. Unauthenticated `POST /api/v2/problem/{code}/submit` returns `401`.
2. Authenticated `POST /api/v2/problem/aplusb/submit` returns `201` immediately with
   `status="queued"`, `submission_id`, `total_cases >= 1`, `max_points > 0`, `verdict="QU"`,
   and `result=None`.
3. Redis Pub/Sub (`submission_update`) and Socket.IO (`user:<id>` / `submission:<id>`)
   receive live `submission_update` progress telemetry (`status`, `result`, `current_case`,
   `total_cases`, `passed_cases`, `points`, `max_points`, `time_ms`, `memory_kb`,
   `compile_error`).
4. `GET /api/v2/submission/{id}` accurately reflects final `AC`, `WA`, `CE` (non-empty
   `compile_error`), and `RTE -> RE` normalization, while `GET /api/v2/problem/aplusb`
   flips `is_solved=True` after AC.
5. Frontend compiled bundle includes inline status card markers and bilingual keys.
"""

import glob
import io
import json
import os
import queue
import socket
import subprocess
import tempfile
import threading
import time
import urllib.parse
import zipfile

from test_common import (
    BASE_URL,
    ROOT_DIR,
    api_json,
    assert_non_production_target,
    login,
    post_multipart,
    print_fail,
    print_pass,
    rand_suffix,
    register_temp_user,
)


def make_test_zip(entries: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path, content in entries.items():
            zf.writestr(path, content.encode("utf-8"))
    return buf.getvalue()


class RedisPubSubCapture:
    """Minimal pure-stdlib RESP subscriber capturing `submission_update` messages."""

    def __init__(self, redis_url: str, channel: str = "submission_update") -> None:
        parsed = urllib.parse.urlparse(redis_url)
        self.host = parsed.hostname or "127.0.0.1"
        self.port = parsed.port or 6379
        self.channel = channel
        self.messages: list[dict] = []
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None

    def __enter__(self) -> "RedisPubSubCapture":
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready.wait(timeout=3.0)
        return self

    def _run(self) -> None:
        try:
            sock = socket.create_connection((self.host, self.port), timeout=1.0)
            self._sock = sock
            cmd = (
                f"*2\r\n$9\r\nSUBSCRIBE\r\n${len(self.channel)}\r\n{self.channel}\r\n"
            ).encode("utf-8")
            sock.sendall(cmd)
            self._ready.set()
            buf = b""
            while not self._stop.is_set():
                try:
                    chunk = sock.recv(8192)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                buf += chunk
                for line in buf.splitlines(keepends=True):
                    if line.endswith(b"\n"):
                        decoded = line.decode("utf-8", errors="replace").strip()
                        if decoded.startswith("{") and decoded.endswith("}"):
                            try:
                                self.messages.append(json.loads(decoded))
                            except json.JSONDecodeError:
                                pass
                last_nl = buf.rfind(b"\n")
                if last_nl != -1:
                    buf = buf[last_nl + 1 :]
        except OSError:
            self._ready.set()

    def __exit__(self, *_args) -> None:
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=1.5)


class SocketIoSubmissionMonitor:
    """Subscribes a real Socket.IO client to `user:<id>` and dynamic `submission:<id>` rooms."""

    def __init__(self, base_url: str, token: str, user_id: int) -> None:
        self.base_url = base_url
        self.token = token
        self.user_id = user_id
        self.events: list[dict] = []
        self._proc: subprocess.Popen[bytes] | None = None
        self._script_path: str | None = None
        self._reader: threading.Thread | None = None
        self._ready = threading.Event()
        self._err_q: queue.Queue[str] = queue.Queue()

    def __enter__(self) -> "SocketIoSubmissionMonitor":
        sio_path = os.path.join(
            ROOT_DIR, "tyyoj-realtime", "node_modules", "socket.io-client"
        )
        if not os.path.exists(sio_path):
            print_fail(f"Missing socket.io-client package at {sio_path}")

        script = r"""
const { io } = require(process.env.SIO_CLIENT_PATH);
const baseUrl = process.env.BASE_URL;
const token = process.env.USER_TOKEN;
const userRoom = `user:${process.env.USER_ID}`;

const sock = io(baseUrl, { path: '/socket.io/', transports: ['websocket'], auth: { token } });
sock.on('submission_update', (payload) => {
  process.stdout.write(JSON.stringify({ event: 'submission_update', payload: payload || {} }) + '\n');
});
sock.on('connect_error', (err) => {
  process.stderr.write(`connect_error: ${err.message}\n`);
  process.exit(1);
});
sock.on('connect', () => {
  sock.on('joined', (d) => {
    if (d && d.room === userRoom) {
      process.stdout.write(JSON.stringify({ ready: true }) + '\n');
    }
  });
  sock.emit('join_room', userRoom);
});
setTimeout(() => process.exit(2), 90000).unref();
"""
        fd, self._script_path = tempfile.mkstemp(
            prefix="tyyoj_sio_live_", suffix=".cjs"
        )
        os.write(fd, script.encode("utf-8"))
        os.close(fd)

        env = os.environ.copy()
        env["SIO_CLIENT_PATH"] = sio_path
        env["BASE_URL"] = self.base_url
        env["USER_TOKEN"] = self.token
        env["USER_ID"] = str(self.user_id)

        self._proc = subprocess.Popen(
            ["node", self._script_path],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
        )
        self._reader = threading.Thread(target=self._read_stdout, daemon=True)
        self._reader.start()
        if not self._ready.wait(timeout=8.0):
            print_fail("Timed out waiting for Socket.IO user room subscription")
        return self

    def _read_stdout(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        for raw in self._proc.stdout:
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if obj.get("ready"):
                self._ready.set()
            elif "event" in obj:
                self.events.append(obj)

    def wait_for_done(self, sub_id: int, timeout: float = 15.0) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            for ev in self.events:
                p = ev.get("payload", {})
                if p.get("submission_id") == sub_id and p.get("status") == "done":
                    return p
            time.sleep(0.1)
        print_fail(
            f"Timed out waiting for Socket.IO submission_update status=done for #{sub_id}; captured={self.events}"
        )
        raise AssertionError("unreachable")

    def __exit__(self, *_args) -> None:
        if self._proc is not None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        if self._script_path and os.path.exists(self._script_path):
            try:
                os.unlink(self._script_path)
            except OSError:
                pass


def poll_submission_done(sub_id: int, token: str, timeout: float = 20.0) -> dict:
    deadline = time.time() + timeout
    last_data: dict = {}
    while time.time() < deadline:
        res = api_json(f"/submission/{sub_id}", token=token, expected_status=200)
        data = res.get("data", res)
        last_data = data
        if data.get("status") == "done":
            return data
        time.sleep(0.25)
    print_fail(f"Submission #{sub_id} did not reach status=done in {timeout}s: {last_data}")
    return last_data


def main() -> None:
    assert_non_production_target()
    print("=== INLINE LIVE JUDGING & REALTIME TELEMETRY E2E VERIFICATION ===")

    # 1. Guest submit must return 401
    guest_res = api_json(
        "/problem/aplusb/submit",
        method="POST",
        data={"language": "CPP14", "source_code": "int main(){return 0;}"},
        expected_status=401,
        include_status_code=True,
    )
    if guest_res.get("status_code") != 401:
        print_fail(f"Expected 401 on unauthenticated submit, got: {guest_res}")
    print_pass("Guest POST /api/v2/problem/aplusb/submit rejected with 401 Unauthorized.")

    # 2. Register + login temp test user
    suf = rand_suffix(6)
    username = f"livejudge_{suf}"
    password = f"LiveJudge!{suf}9"
    register_temp_user(username, password)
    token = login(username, password)

    me_res = api_json("/auth/me", token=token, expected_status=200)
    me_user = me_res.get("data", me_res)
    user_id = int(me_user.get("id") or 0)
    if user_id <= 0:
        print_fail(f"Failed to resolve user id from /auth/me: {me_res}")

    prob_before = api_json("/problem/aplusb", token=token, expected_status=200).get("data", {})
    if prob_before.get("is_solved") is not False:
        print_fail(f"Fresh user unexpectedly has is_solved={prob_before.get('is_solved')}")

    redis_url = os.environ.get("TYYOJ_REDIS_URL", "redis://127.0.0.1:6379/1")
    with (
        RedisPubSubCapture(redis_url) as redis_cap,
        SocketIoSubmissionMonitor(BASE_URL, token, user_id) as sio_mon,
    ):
        # 3. AC submission on aplusb
        ac_init = api_json(
            "/problem/aplusb/submit",
            method="POST",
            data={
                "language": "CPP14",
                "source_code": "#include <iostream>\nint main(){long long a,b; if(std::cin>>a>>b) std::cout<<(a+b)<<'\\n'; return 0;}\n",
                "async": True,
            },
            token=token,
            expected_status=201,
        )
        ac_id = int(ac_init.get("submission_id") or 0)
        if (
            ac_id <= 0
            or ac_init.get("status") != "queued"
            or int(ac_init.get("total_cases") or 0) < 1
            or float(ac_init.get("max_points") or 0) <= 0
            or ac_init.get("verdict") != "QU"
            or ac_init.get("result") is not None
        ):
            print_fail(f"Unexpected async queued response on AC submit: {ac_init}")

        ac_final = poll_submission_done(ac_id, token)
        if (
            ac_final.get("result") != "AC"
            or ac_final.get("verdict") != "AC"
            or int(ac_final.get("passed_cases") or 0) != int(ac_final.get("total_cases") or 0)
            or float(ac_final.get("points") or 0) <= 0
            or float(ac_final.get("points") or 0) != float(ac_final.get("max_points") or 0)
            or ac_final.get("compile_error") != ""
        ):
            print_fail(f"Unexpected final AC telemetry: {ac_final}")

        ac_sio = sio_mon.wait_for_done(ac_id)
        for req_key in (
            "submission_id",
            "status",
            "result",
            "current_case",
            "total_cases",
            "passed_cases",
            "points",
            "max_points",
            "time_ms",
            "memory_kb",
            "compile_error",
        ):
            if req_key not in ac_sio:
                print_fail(f"Socket.IO submission_update missing '{req_key}': {ac_sio}")
        print_pass(f"AC submission #{ac_id} streamed queued -> done with full score & Socket.IO telemetry.")

        # Verify is_solved flipped True immediately after AC
        prob_after = api_json("/problem/aplusb", token=token, expected_status=200).get("data", {})
        if prob_after.get("is_solved") is not True:
            print_fail(f"Expected is_solved=True after AC submission, got: {prob_after.get('is_solved')}")
        print_pass("GET /api/v2/problem/aplusb reflected is_solved=True after AC.")

        # 4. WA submission
        wa_init = api_json(
            "/problem/aplusb/submit",
            method="POST",
            data={
                "language": "CPP14",
                "source_code": "#include <iostream>\nint main(){std::cout << -999999 << '\\n'; return 0;}\n",
            },
            token=token,
            expected_status=201,
        )
        wa_id = int(wa_init["submission_id"])
        wa_final = poll_submission_done(wa_id, token)
        if wa_final.get("result") != "WA" or int(wa_final.get("passed_cases") or 0) >= int(wa_final.get("total_cases") or 1):
            print_fail(f"Unexpected final WA telemetry: {wa_final}")
        print_pass(f"WA submission #{wa_id} returned result=WA ({wa_final.get('passed_cases')}/{wa_final.get('total_cases')}).")

        # 5. CE submission with compile_error
        ce_init = api_json(
            "/problem/aplusb/submit",
            method="POST",
            data={"language": "CPP14", "source_code": "int main( { return 0; }"},
            token=token,
            expected_status=201,
        )
        ce_id = int(ce_init["submission_id"])
        ce_final = poll_submission_done(ce_id, token)
        if (
            ce_final.get("result") != "CE"
            or ce_final.get("verdict") != "CE"
            or float(ce_final.get("points") or 0) != 0.0
            or not str(ce_final.get("compile_error") or "").strip()
        ):
            print_fail(f"Unexpected final CE telemetry: {ce_final}")
        print_pass(f"CE submission #{ce_id} returned result=CE with non-empty compile_error diagnostic.")

        # 6. RE normalization (`verdict == "RTE"`, `result == "RE"`)
        re_init = api_json(
            "/problem/aplusb/submit",
            method="POST",
            data={
                "language": "PY3",
                "source_code": "import sys\n_ = sys.stdin.read()\nprint(1 // 0)\n",
            },
            token=token,
            expected_status=201,
        )
        re_id = int(re_init["submission_id"])
        re_final = poll_submission_done(re_id, token)
        if re_final.get("verdict") != "RTE" or re_final.get("result") != "RE":
            print_fail(f"Expected verdict=RTE and result=RE, got: {re_final}")
        print_pass(f"RE submission #{re_id} preserved legacy verdict=RTE while normalizing result=RE.")

        # Verify Redis Pub/Sub received structured updates
        time.sleep(0.2)
        matching_redis = [m for m in redis_cap.messages if m.get("submission_id") in {ac_id, wa_id, ce_id, re_id}]
        if not matching_redis or not any(m.get("status") == "done" for m in matching_redis):
            print_fail(f"Expected Redis Pub/Sub 'submission_update' events, captured={redis_cap.messages}")
        print_pass(f"Redis Pub/Sub 'submission_update' captured {len(matching_redis)} live progress event(s).")

        # 6b. Scaling Regression: 100-pt problem with 40 testcases x 10 raw points (case_total = 400)
        admin_token = login("admin", "admin")
        scale_code = f"scale400_{suf}"
        api_json(
            "/admin/problems",
            method="POST",
            data={
                "code": scale_code,
                "name": f"Scale 400 Test {suf}",
                "description": "Echo i for 1..40.",
                "time_limit": 2.0,
                "memory_limit": 65536,
                "points": 100,
                "is_public": True,
                "partial_points": True,
                "short_circuit": False,
            },
            token=admin_token,
            expected_status=200,
        )
        try:
            zip_files: dict[str, str] = {}
            for idx in range(1, 41):
                zip_files[f"tests/{idx:02d}.in"] = f"{idx}\n"
                zip_files[f"tests/{idx:02d}.out"] = f"{idx}\n"
            uploaded = post_multipart(
                f"/admin/problems/{scale_code}/data/upload",
                [("format", "auto"), ("auto_populate", "true")],
                [("zip_file", "scale400.zip", "application/zip", make_test_zip(zip_files))],
                token=admin_token,
                expected_status=200,
            ).get("data", {})
            tcs = uploaded.get("testcases", [])
            if len(tcs) != 40:
                print_fail(f"Expected 40 auto-detected testcases, got {len(tcs)}")
            if any(float(tc.get("points") or 0) != 1.0 for tc in tcs):
                print_fail(f"Expected clean default 1.0 point per auto-imported case, got: {tcs[0]}")
            for tc in tcs:
                tc["points"] = 10.0
            api_json(
                f"/admin/problems/{scale_code}/data",
                method="PUT",
                data={
                    "grader": "standard",
                    "io_method": "standard",
                    "checker": "standard",
                    "testcases": tcs,
                },
                token=admin_token,
                expected_status=200,
            )

            # Half pass (20/40 cases -> 200 raw / 400 raw_total -> 50/100 scaled)
            half_init = api_json(
                f"/problem/{scale_code}/submit",
                method="POST",
                data={
                    "language": "CPP14",
                    "source_code": "#include <iostream>\nint main(){int x; if(std::cin>>x) std::cout<<(x<=20?x:-1)<<'\\n'; return 0;}\n",
                },
                token=token,
                expected_status=201,
            )
            if float(half_init.get("max_points") or 0) != 100.0 or float(half_init.get("case_total") or 0) != 400.0:
                print_fail(f"Expected initial max_points=100 & case_total=400, got: {half_init}")

            half_id = int(half_init["submission_id"])
            half_final = poll_submission_done(half_id, token, timeout=30.0)
            if (
                float(half_final.get("points") or -1) != 50.0
                or float(half_final.get("max_points") or -1) != 100.0
                or float(half_final.get("case_points") or -1) != 200.0
                or float(half_final.get("case_total") or -1) != 400.0
                or int(half_final.get("passed_cases") or -1) != 20
                or int(half_final.get("total_cases") or -1) != 40
            ):
                print_fail(f"Expected scaled 50/100 and raw 200/400 on half pass, got: {half_final}")

            half_sio = sio_mon.wait_for_done(half_id)
            if (
                float(half_sio.get("points") or -1) != 50.0
                or float(half_sio.get("max_points") or -1) != 100.0
                or float(half_sio.get("case_points") or -1) != 200.0
                or float(half_sio.get("case_total") or -1) != 400.0
            ):
                print_fail(f"Socket.IO final scaled score mismatch on 20/40: {half_sio}")

            for ev in sio_mon.events:
                pl = ev.get("payload", {})
                if pl.get("submission_id") == half_id:
                    if float(pl.get("max_points") or 0) != 100.0 or float(pl.get("points") or 0) > 100.0:
                        print_fail(f"Unscaled realtime point leak detected: {pl}")

            # Full pass (40/40 -> 400 raw / 400 -> 100/100 scaled)
            full_init = api_json(
                f"/problem/{scale_code}/submit",
                method="POST",
                data={
                    "language": "CPP14",
                    "source_code": "#include <iostream>\nint main(){int x; if(std::cin>>x) std::cout<<x<<'\\n'; return 0;}\n",
                },
                token=token,
                expected_status=201,
            )
            full_id = int(full_init["submission_id"])
            full_final = poll_submission_done(full_id, token, timeout=30.0)
            if (
                full_final.get("result") != "AC"
                or float(full_final.get("points") or -1) != 100.0
                or float(full_final.get("max_points") or -1) != 100.0
                or float(full_final.get("case_points") or -1) != 400.0
                or float(full_final.get("case_total") or -1) != 400.0
            ):
                print_fail(f"Expected scaled 100/100 and raw 400/400 on full AC, got: {full_final}")

            prof_after = api_json(f"/user/{username}", token=token, expected_status=200).get("data", {})
            if float(prof_after.get("points") or 0) != 200.0:
                print_fail(f"Expected scaled user total points=200.0 (100+100, never 500), got: {prof_after.get('points')}")

            print_pass(
                f"Scaling verified on 100pt/400raw problem: 20/40 -> 50/100 (raw 200/400), 40/40 -> 100/100 (raw 400/400), user points=200.0."
            )
        finally:
            api_json(f"/admin/problem/{scale_code}", method="DELETE", token=admin_token, expected_status=None)

    # 7. Check compiled frontend bundle markers for InlineSubmissionStatusCard, SubmissionDetailView & i18n keys
    dist_js = sorted(glob.glob(os.path.join(ROOT_DIR, "tyyoj-frontend", "dist", "assets", "*.js")))
    if not dist_js:
        print_fail("Missing built frontend bundle in tyyoj-frontend/dist/assets/")
    chunks = []
    for path in dist_js:
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            chunks.append(fh.read())
    combined_bundle = "\n".join(chunks)
    for marker in (
        "inline-submission-status-card",
        "submission-primary-score",
        "submission-raw-case-score",
        "submission.judging_case",
        "submission.view_compile_error",
        "submission.raw_case_score",
        "problem.solved_badge",
    ):
        if marker not in combined_bundle:
            print_fail(f"Frontend dist bundle missing '{marker}'")
    print_pass("Frontend bundle includes InlineSubmissionStatusCard, SubmissionDetailView & scaling markers.")
    print("ALL INLINE LIVE JUDGING E2E CHECKS PASSED!")


if __name__ == "__main__":
    main()
