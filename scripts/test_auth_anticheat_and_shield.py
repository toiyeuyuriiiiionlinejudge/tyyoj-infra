#!/usr/bin/env python3
"""
test_auth_anticheat_and_shield.py
End-to-end verification suite #33 for Toi Yêu Yuri Online Judge (TYYOJ):
1. Authentication, `/register` SPA entry, special-character passwords (`<script>&"'!99Aa`),
   `/api/v2/register`, `/api/v2/login`, `/api/v2/me` & `/api/v2/auth/*` aliases, XSS username
   rejection, mismatched `confirm_password` validation, and admin `allow_registration` toggle.
2. Contest Winnowing similarity anti-cheat, Socket.IO `contest_admin:<id>` room ACLs,
   real-time `anticheat_flag` & `anticheat_ban` events, automatic temporary submission bans,
   organizer review/dismiss/unban APIs, and RBAC 403 enforcement.
3. Contest problem RBAC gating (401 guest, 403 unregistered & pre-start, 200 active registered
   contestants and privileged admins with clean unwatermarked descriptions & samples), and
   profile bio HTML-entity `&` preservation (`TYYOJ Administrator & System Operator`).
"""

from datetime import datetime, timedelta, timezone
import glob
import io
import json
import os
import select
import subprocess
import tempfile
import time
import zipfile

from test_common import (
    ROOT_DIR,
    api_json,
    assert_sanitized,
    http_raw,
    login,
    post_multipart,
    print_fail,
    print_pass,
    rand_suffix,
    request_json_tuple,
)

U1_CPP_SOLUTION = """#include <iostream>
#include <vector>
#include <algorithm>
using namespace std;

// Reference contest solution computing sorted prefix accumulation
int main() {
    long long first_val = 0, second_val = 0;
    if (!(cin >> first_val >> second_val)) {
        return 0;
    }
    vector<long long> sequence = {
        first_val,
        second_val,
        first_val + second_val,
        first_val * 2 + 3,
        second_val * 3 + 5,
        first_val - second_val + 7
    };
    sort(sequence.begin(), sequence.end());
    vector<long long> prefix_sums(sequence.size(), 0);
    for (size_t idx = 0; idx < sequence.size(); ++idx) {
        prefix_sums[idx] = sequence[idx] + (idx > 0 ? prefix_sums[idx - 1] : 0);
        if (prefix_sums[idx] < 0) {
            prefix_sums[idx] += 1;
        }
    }
    cout << first_val + second_val << endl;
    return 0;
}
"""

U2_DISTINCT_CPP = """#include <iostream>
#include <queue>
#include <map>
using namespace std;

// Independent BFS + frequency bucket simulation
int main() {
    long long x = 0, y = 0;
    if (!(cin >> x >> y)) {
        return 0;
    }
    map<int, int> freq;
    queue<int> bfs;
    for (int step = 1; step <= 6; step++) {
        bfs.push(step * 2);
        freq[step] = step % 3;
    }
    while (!bfs.empty()) {
        int cur = bfs.front();
        bfs.pop();
        switch (cur % 3) {
            case 0:
                freq[0] += cur;
                break;
            case 1:
                freq[1] += cur;
                break;
            default:
                freq[2] += cur;
                break;
        }
    }
    long long answer = x;
    answer += y;
    cout << answer << "\\n";
    return 0;
}
"""

U2_COPY1_CPP = """#include <bits/stdc++.h>
using namespace std;
/* Renamed identifiers and reformatted braces */
int main()
{
    long long alpha = 0, beta = 0;
    if (!(cin >> alpha >> beta)) return 0;
    vector<long long> arr = {
        alpha, beta, alpha + beta, alpha * 2 + 3, beta * 3 + 5, alpha - beta + 7
    };
    sort(arr.begin(), arr.end());
    vector<long long> pref(arr.size(), 0);
    for (size_t k = 0; k < arr.size(); ++k)
    {
        pref[k] = arr[k] + (k > 0 ? pref[k - 1] : 0);
        if (pref[k] < 0) { pref[k] += 1; }
    }
    cout << alpha + beta << endl;
    return 0;
}
"""

U2_COPY2_CPP = """#include <iostream>
#include <vector>
#include <algorithm>
using namespace std;
// Second plagiarized copy with renamed locals and spacing
int main() {
    long long num_a = 0, num_b = 0;
    if (!(cin >> num_a >> num_b)) { return 0; }
    vector<long long> values = { num_a, num_b, num_a + num_b, num_a * 2 + 3, num_b * 3 + 5, num_a - num_b + 7 };
    sort(values.begin(), values.end());
    vector<long long> acc(values.size(), 0);
    for (size_t pos = 0; pos < values.size(); ++pos) {
        acc[pos] = values[pos] + (pos > 0 ? acc[pos - 1] : 0);
        if (acc[pos] < 0)
            acc[pos] += 1;
    }
    cout << num_a + num_b << endl;
    return 0;
}
"""

U2_POST_UNBAN_CPP = """#include <iostream>
#include <stack>
#include <set>
using namespace std;

int main() {
    long long lhs = 0, rhs = 0;
    if (!(cin >> lhs >> rhs)) {
        return 0;
    }
    stack<long long> st;
    set<long long> seen;
    for (int i = 1; i <= 5; ++i) {
        st.push(i * 10);
        seen.insert(i);
    }
    while (!st.empty()) {
        seen.erase(st.top() / 10);
        st.pop();
    }
    cout << lhs + rhs << endl;
    return 0;
}
"""


def _lower_headers(headers: dict[str, str]) -> dict[str, str]:
    """Return a copy of HTTP headers with lowercase keys."""
    return {str(k).lower(): str(v) for k, v in headers.items()}


def _req_v2(
    method: str,
    path: str,
    data=None,
    token: str | None = None,
) -> tuple[int, object, dict[str, str]]:
    """Send an `/api/v2` JSON request returning `(status, decoded_body, lowercase_headers)`."""
    full_path = path if path.startswith("/api/") else f"/api/v2{path}"
    status, body, hdrs = request_json_tuple(
        method,
        full_path,
        data=data,
        token=token,
        include_headers=True,
    )
    return status, body, _lower_headers(hdrs)


def _unwrap_data(payload: object) -> dict:
    """Return `payload['data']` when nested, or `payload` itself when already flat."""
    if not isinstance(payload, dict):
        return {}
    inner = payload.get("data")
    return inner if isinstance(inner, dict) else payload


def _assert_error_json(status: int, body: object, expected_status: int, ctx: str) -> dict:
    """Assert HTTP status matches `expected_status` with sanitized JSON `{ 'error': ... }`."""
    if status != expected_status:
        print_fail(f"{ctx}: expected HTTP {expected_status}, got {status}: {body}")
    if not isinstance(body, dict) or not isinstance(body.get("error"), str) or not body["error"].strip():
        print_fail(f"{ctx}: expected non-empty JSON 'error' field, got: {body}")
    assert_sanitized(body, ctx)
    return body


def _make_sample_zip() -> bytes:
    """Create a minimal in-memory testcase ZIP (`1.in` / `1.out`) for sample preservation tests."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("1.in", "2 3\n")
        zf.writestr("1.out", "5\n")
    return buf.getvalue()


def _register_v2_user(username: str, password: str, confirm_password: str | None = None) -> tuple[int, dict, dict[str, str]]:
    """Register a user via `POST /api/v2/register` and return `(status, body, headers)`."""
    payload = {
        "username": username,
        "email": f"{username}@example.org",
        "password": password,
    }
    if confirm_password is not None:
        payload["confirm_password"] = confirm_password
    status, body, hdrs = _req_v2("POST", "/register", data=payload)
    if not isinstance(body, dict):
        print_fail(f"POST /api/v2/register for {username} returned non-JSON body ({status}): {body!r}")
    return status, body, hdrs


def _register_verified_user(username: str, password: str) -> dict:
    """Register a clean contestant via `POST /api/v2/register` and return `{id, username, token}`."""
    status, body, hdrs = _register_v2_user(username, password, confirm_password=password)
    if status != 200:
        print_fail(f"Expected 200 registering {username}, got {status}: {body}")
    token = body.get("token")
    user_obj = body.get("user")
    if not isinstance(token, str) or not token.startswith("tyyoj_"):
        print_fail(f"Invalid tyyoj_ token for {username}: {body}")
    if not isinstance(user_obj, dict) or user_obj.get("username") != username:
        print_fail(f"Missing/mismatched user object for {username}: {body}")
    if "tyyoj_session=" not in hdrs.get("set-cookie", ""):
        print_fail(f"Missing Set-Cookie tyyoj_session= for {username}: {hdrs}")
    return {
        "id": int(user_obj["id"]),
        "username": username,
        "token": token,
    }


class SocketIoAnticheatMonitor:
    """Manages a Node.js `socket.io-client` subprocess subscribed to `contest_admin:<id>`."""

    def __init__(self, base_url: str, contest_id: int, admin_token: str, user_token: str) -> None:
        self.base_url = base_url
        self.contest_id = contest_id
        self.admin_token = admin_token
        self.user_token = user_token
        self._script_path: str | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        self._buf = bytearray()
        self.events: list[dict] = []

    def __enter__(self) -> "SocketIoAnticheatMonitor":
        sio_path = os.path.join(ROOT_DIR, "tyyoj-realtime", "node_modules", "socket.io-client")
        if not os.path.exists(sio_path):
            print_fail(f"Missing socket.io-client package at {sio_path}")

        node_script = r"""
const { io } = require(process.env.SIO_CLIENT_PATH);

const baseUrl = process.env.BASE_URL;
const adminToken = process.env.ADMIN_TOKEN;
const userToken = process.env.USER_TOKEN;
const room = `contest_admin:${process.env.CONTEST_ID}`;

function emitLine(obj) {
  process.stdout.write(JSON.stringify(obj) + '\n');
}

async function main() {
  const regular = io(baseUrl, { path: '/socket.io/', transports: ['websocket'], auth: { token: userToken } });
  const admin = io(baseUrl, { path: '/socket.io/', transports: ['websocket'], auth: { token: adminToken } });

  const safetyTimer = setTimeout(() => {
    console.error('Socket.IO monitor safety timeout reached');
    process.exit(2);
  }, 60000);
  safetyTimer.unref();

  await Promise.all([
    new Promise((resolve, reject) => {
      regular.on('connect', resolve);
      regular.on('connect_error', (err) => reject(new Error(`regular connect_error: ${err.message}`)));
      setTimeout(() => reject(new Error('regular connect timeout')), 5000);
    }),
    new Promise((resolve, reject) => {
      admin.on('connect', resolve);
      admin.on('connect_error', (err) => reject(new Error(`admin connect_error: ${err.message}`)));
      setTimeout(() => reject(new Error('admin connect timeout')), 5000);
    }),
  ]);

  // Verify non-staff contestant cannot join contest_admin:<contest_id>
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(`Timed out waiting for FORBIDDEN on ${room}`)), 5000);
    regular.on('error', (err) => {
      if (err && err.room === room && err.code === 'FORBIDDEN') {
        clearTimeout(timer);
        resolve();
      }
    });
    regular.on('joined', (d) => {
      if (d && d.room === room) {
        clearTimeout(timer);
        reject(new Error(`Regular user unexpectedly joined ${room}`));
      }
    });
    regular.emit('join_room', room);
  });
  regular.disconnect();

  // Attach anti-cheat event listeners BEFORE admin joins room
  for (const evName of ['anticheat_flag', 'anticheat_ban']) {
    admin.on(evName, (payload) => {
      emitLine({ event: evName, payload: payload || {} });
    });
  }

  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error(`Timed out joining ${room} as admin`)), 5000);
    admin.on('joined', (d) => {
      if (d && d.room === room) {
        clearTimeout(timer);
        resolve();
      }
    });
    admin.on('error', (err) => {
      if (err && err.room === room) {
        clearTimeout(timer);
        reject(new Error(`Admin failed joining ${room}: ${JSON.stringify(err)}`));
      }
    });
    admin.emit('join_room', room);
  });

  emitLine({ event: 'READY', room });

  process.stdin.resume();
  process.stdin.on('data', (chunk) => {
    if (chunk.toString('utf8').includes('QUIT')) {
      admin.disconnect();
      process.exit(0);
    }
  });
  process.stdin.on('end', () => {
    admin.disconnect();
    process.exit(0);
  });
}

main().catch((err) => {
  console.error(err && err.stack ? err.stack : String(err));
  process.exit(1);
});
"""
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tf:
            tf.write(node_script)
            self._script_path = tf.name

        env = os.environ.copy()
        env["SIO_CLIENT_PATH"] = sio_path
        env["BASE_URL"] = self.base_url
        env["ADMIN_TOKEN"] = self.admin_token
        env["USER_TOKEN"] = self.user_token
        env["CONTEST_ID"] = str(self.contest_id)

        self._proc = subprocess.Popen(
            ["node", self._script_path],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            env=env,
        )
        self.wait_for(lambda evs: any(ev.get("event") == "READY" for ev in evs), timeout=12.0)
        return self

    def _drain_available(self, wait_secs: float) -> bool:
        """Read available stdout lines from the monitor process, returning False on EOF."""
        assert self._proc is not None and self._proc.stdout is not None
        fd = self._proc.stdout.fileno()
        ready, _, _ = select.select([fd], [], [], max(0.0, wait_secs))
        if ready:
            chunk = os.read(fd, 4096)
            if not chunk:
                return False
            self._buf.extend(chunk)
            while b"\n" in self._buf:
                nl = self._buf.index(b"\n")
                raw_line = bytes(self._buf[:nl]).decode("utf-8", errors="replace").strip()
                del self._buf[: nl + 1]
                if raw_line:
                    try:
                        self.events.append(json.loads(raw_line))
                    except json.JSONDecodeError as exc:
                        print_fail(f"Malformed Socket.IO monitor output {raw_line!r}: {exc}")
        return True

    def drain(self, window_secs: float = 0.6) -> list[dict]:
        """Collect any events emitted over `window_secs` without failing when none arrive."""
        deadline = time.monotonic() + window_secs
        while time.monotonic() < deadline:
            if not self._drain_available(min(0.15, max(0.0, deadline - time.monotonic()))):
                break
        return [ev for ev in self.events if ev.get("event") != "READY"]

    def wait_for(self, predicate, timeout: float = 10.0) -> list[dict]:
        """Wait up to `timeout` seconds until `predicate(events)` becomes True."""
        deadline = time.monotonic() + timeout
        while True:
            if predicate(self.events):
                return [ev for ev in self.events if ev.get("event") != "READY"]
            rem = deadline - time.monotonic()
            if rem <= 0:
                stderr_txt = ""
                if self._proc is not None and self._proc.poll() is not None and self._proc.stderr:
                    stderr_txt = self._proc.stderr.read().decode("utf-8", errors="replace")
                print_fail(
                    f"Timed out waiting for Socket.IO condition after {timeout}s; "
                    f"events={self.events!r} stderr={stderr_txt!r}"
                )
            if not self._drain_available(min(0.25, rem)):
                stderr_txt = ""
                if self._proc is not None and self._proc.stderr:
                    stderr_txt = self._proc.stderr.read().decode("utf-8", errors="replace")
                print_fail(f"Socket.IO monitor exited prematurely: events={self.events!r} stderr={stderr_txt!r}")

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if self._proc is not None:
            try:
                if self._proc.poll() is None and self._proc.stdin is not None:
                    self._proc.stdin.write(b"QUIT\n")
                    self._proc.stdin.flush()
                    self._proc.stdin.close()
                self._proc.wait(timeout=5)
            except Exception:
                self._proc.kill()
                self._proc.wait(timeout=2)
        if self._script_path and os.path.exists(self._script_path):
            os.unlink(self._script_path)


def test_auth_registration_and_toggles(admin_token: str, suffix: str) -> tuple[dict, dict, dict]:
    """Verify `/register` SPA route, special-char password auth, aliases, validation & config toggle."""
    print("[1/3] Testing Auth, Registration, Special-Char Passwords, Aliases & Toggle...")

    # 1. Verify /register SPA route returns HTTP 200 HTML
    spa_status, spa_hdrs, spa_body = http_raw("GET", "/register")
    spa_hdrs_l = _lower_headers(spa_hdrs)
    spa_html = spa_body.decode("utf-8", errors="replace")
    if spa_status != 200 or "text/html" not in spa_hdrs_l.get("content-type", "").lower():
        print_fail(f"GET /register SPA expected 200 text/html, got {spa_status} {spa_hdrs_l}")
    if '<div id="root">' not in spa_html:
        print_fail("GET /register HTML missing <div id=\"root\"> SPA shell")
    print_pass("GET /register SPA route serves HTTP 200 frontend HTML")

    # 2. Special-char password registration via POST /api/v2/register + immediate /me & /auth/me
    special_user = f"spauth_{suffix}"
    special_pwd = f"<script>&\"'!99Aa#{rand_suffix(4)}"
    st_reg, body_reg, hdrs_reg = _register_v2_user(
        special_user,
        special_pwd,
        confirm_password=special_pwd,
    )
    if st_reg != 200:
        print_fail(f"POST /api/v2/register with special-char password failed: {st_reg} {body_reg}")
    reg_token = body_reg.get("token")
    reg_user = body_reg.get("user")
    if not isinstance(reg_token, str) or not reg_token.startswith("tyyoj_"):
        print_fail(f"POST /api/v2/register missing valid tyyoj_ token: {body_reg}")
    if not isinstance(reg_user, dict) or reg_user.get("username") != special_user:
        print_fail(f"POST /api/v2/register missing valid user object: {body_reg}")
    set_cookie = hdrs_reg.get("set-cookie", "")
    if "tyyoj_session=" not in set_cookie or reg_token not in set_cookie:
        print_fail(f"POST /api/v2/register missing Set-Cookie tyyoj_session= header: {hdrs_reg}")

    for me_path in ("/me", "/auth/me"):
        me_resp = api_json(me_path, method="GET", token=reg_token, expected_status=200)
        me_data = _unwrap_data(me_resp)
        if me_data.get("username") != special_user:
            print_fail(f"GET /api/v2{me_path} did not authenticate returned token: {me_resp}")
    print_pass("Special-char password registration returns tyyoj_ token, user, Set-Cookie, and works on /me & /auth/me")

    # 3. XSS attempt in username rejected with 400 Bad Request
    st_xss, body_xss, _ = _register_v2_user(
        "<script>alert(1)</script>",
        special_pwd,
        confirm_password=special_pwd,
    )
    _assert_error_json(st_xss, body_xss, 400, "XSS username on POST /api/v2/register")
    print_pass("XSS payload in registration username rejected with 400 Bad Request")

    # 4. Mismatched confirm_password rejected with 400 JSON error
    st_mismatch, body_mismatch, _ = _register_v2_user(
        f"mism_{suffix}",
        special_pwd,
        confirm_password=f"{special_pwd}X",
    )
    _assert_error_json(st_mismatch, body_mismatch, 400, "Mismatched confirm_password")
    print_pass("Mismatched confirm_password rejected with 400 JSON error")

    # 5. Login via BOTH /api/v2/login and /api/v2/auth/login + wrong password 401
    for login_path in ("/login", "/auth/login"):
        st_l, body_l, hdrs_l = _req_v2(
            "POST",
            login_path,
            data={"username": special_user, "password": special_pwd},
        )
        if st_l != 200 or not isinstance(body_l, dict) or not str(body_l.get("token", "")).startswith("tyyoj_"):
            print_fail(f"POST /api/v2{login_path} failed for special-char password: {st_l} {body_l}")
        if "tyyoj_session=" not in hdrs_l.get("set-cookie", ""):
            print_fail(f"POST /api/v2{login_path} missing Set-Cookie tyyoj_session=: {hdrs_l}")

    st_bad, body_bad, _ = _req_v2(
        "POST",
        "/auth/login",
        data={"username": special_user, "password": f"{special_pwd}_wrong"},
    )
    _assert_error_json(st_bad, body_bad, 401, "Wrong password login")
    print_pass("POST /api/v2/login & /api/v2/auth/login succeed (200) and wrong password returns 401 JSON error")

    # 6. Admin allow_registration toggle via GET/PUT /api/admin/config (always restore in finally)
    st_cfg, cfg_resp, _ = _req_v2("GET", "/api/admin/config", token=admin_token)
    if st_cfg != 200 or not isinstance(cfg_resp, dict) or not isinstance(cfg_resp.get("data"), dict):
        print_fail(f"GET /api/admin/config failed: {st_cfg} {cfg_resp}")
    base_cfg = dict(cfg_resp["data"])

    try:
        disabled_cfg = dict(base_cfg)
        disabled_cfg["registration_open"] = False
        st_put_off, put_off, _ = _req_v2("PUT", "/api/admin/config", data=disabled_cfg, token=admin_token)
        if st_put_off != 200 or _unwrap_data(put_off).get("registration_open") is not False:
            print_fail(f"Failed disabling registration_open via PUT /api/admin/config: {st_put_off} {put_off}")

        st_closed, body_closed, _ = _register_v2_user(
            f"closed_{suffix}",
            special_pwd,
            confirm_password=special_pwd,
        )
        _assert_error_json(st_closed, body_closed, 403, "Registration while registration_open=False")

        restored_cfg = dict(base_cfg)
        restored_cfg["registration_open"] = True
        st_put_on, put_on, _ = _req_v2("PUT", "/api/admin/config", data=restored_cfg, token=admin_token)
        if st_put_on != 200 or _unwrap_data(put_on).get("registration_open") is not True:
            print_fail(f"Failed restoring registration_open via PUT /api/admin/config: {st_put_on} {put_on}")
    finally:
        ensure_open_cfg = dict(base_cfg)
        ensure_open_cfg["registration_open"] = True
        _req_v2("PUT", "/api/admin/config", data=ensure_open_cfg, token=admin_token)

    contestant_pwd = f"Contestant!99_{rand_suffix(4)}"
    u1 = _register_verified_user(f"acu1_{suffix}", contestant_pwd)
    u2 = _register_verified_user(f"acu2_{suffix}", contestant_pwd)
    u3 = _register_verified_user(f"acu3_{suffix}", contestant_pwd)
    print_pass("Admin registration_open toggle verified (403 when disabled, 200 after restore)")
    return u1, u2, u3


def test_contest_anticheat_and_realtime(
    admin_token: str,
    u1: dict,
    u2: dict,
    suffix: str,
    created_contests: list[str],
    created_problems: list[str],
) -> tuple[str, str]:
    """Verify Winnowing anti-cheat, Socket.IO room ACLs/alerts, auto-ban, and dismiss/unban controls."""
    print("[2/3] Testing Contest Similarity Anti-Cheat, Real-Time Alerts, Auto-Ban & Organizer Controls...")

    prob_code = f"acprob_{suffix}"
    contest_key = f"acround_{suffix}"

    # Create private problem with real testcase sample (is_pretest=True)
    api_json(
        "/admin/problems",
        method="POST",
        data={
            "code": prob_code,
            "name": f"Anti-Cheat Shield Problem {suffix}",
            "description": (
                "Read the input values carefully.\n\n"
                "Given integers $a, b \\le 10^9$, compute their sum.\n\n"
                "Print a single integer."
            ),
            "time_limit": 1.0,
            "memory_limit": 65536,
            "points": 100,
            "is_public": False,
            "testcase_visibility": "everyone",
        },
        token=admin_token,
        expected_status=201,
    )
    created_problems.append(prob_code)

    up_resp = post_multipart(
        f"/admin/problems/{prob_code}/data/upload",
        fields=[("format", "auto"), ("auto_populate", "true")],
        files=[("zip_file", f"{prob_code}.zip", "application/zip", _make_sample_zip())],
        token=admin_token,
        expected_status=200,
    )
    tcs = _unwrap_data(up_resp).get("testcases", [])
    if not tcs:
        print_fail(f"Failed uploading sample testcase for {prob_code}: {up_resp}")
    tcs[0]["is_pretest"] = True
    api_json(
        f"/admin/problems/{prob_code}/data",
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

    now = datetime.now(timezone.utc)
    contest_created = api_json(
        "/admin/contests",
        method="POST",
        data={
            "key": contest_key,
            "name": f"Anti-Cheat Verification Round {suffix}",
            "start_time": (now - timedelta(minutes=5)).isoformat(),
            "end_time": (now + timedelta(hours=1)).isoformat(),
            "is_public": True,
            "anticheat_enabled": True,
            "anticheat_auto_ban": True,
            "anticheat_similarity_threshold": 0.75,
            "anticheat_flag_threshold": 2,
            "anticheat_ban_duration_minutes": 60,
            "problems": [
                {
                    "code": prob_code,
                    "order_index": 1,
                    "label": "A",
                    "points": 100,
                    "partial": False,
                }
            ],
        },
        token=admin_token,
        expected_status=200,
    )
    created_contests.append(contest_key)
    contest_id = contest_created.get("id")
    if not isinstance(contest_id, int):
        contest_detail = api_json(f"/contest/{contest_key}", token=admin_token, expected_status=200)["data"]
        contest_id = int(contest_detail["id"])

    api_json(f"/contest/{contest_key}/register", method="POST", data={}, token=u1["token"], expected_status=200)
    api_json(f"/contest/{contest_key}/register", method="POST", data={}, token=u2["token"], expected_status=200)
    print_pass(f"Created private problem '{prob_code}', contest '{contest_key}' (id={contest_id}), and registered u1/u2")

    base_url = os.environ.get("TYYOJ_BASE_URL", "http://127.0.0.1:7729").rstrip("/")
    with SocketIoAnticheatMonitor(base_url, contest_id, admin_token, u1["token"]) as monitor:
        print_pass(f"Verified Socket.IO ACLs: u1 denied contest_admin:{contest_id} (FORBIDDEN), admin joined")

        # u1 submits nontrivial 30-line C++ reference solution
        api_json(
            "/submissions",
            method="POST",
            data={
                "problem_code": prob_code,
                "language": "CPP14",
                "source_code": U1_CPP_SOLUTION,
                "contest_key": contest_key,
            },
            token=u1["token"],
            expected_status=201,
        )

        # u2 submits distinct unrelated algorithm -> ZERO anti-cheat flag triggered
        api_json(
            "/submissions",
            method="POST",
            data={
                "problem_code": prob_code,
                "language": "CPP14",
                "source_code": U2_DISTINCT_CPP,
                "contest_key": contest_key,
            },
            token=u2["token"],
            expected_status=201,
        )
        early_events = monitor.drain(0.6)
        if any(ev.get("event") in ("anticheat_flag", "anticheat_ban") for ev in early_events):
            print_fail(f"Distinct algorithm unexpectedly triggered anti-cheat event: {early_events}")
        ac_clean = _unwrap_data(api_json(f"/contest/{contest_key}/anticheat", token=admin_token, expected_status=200))
        if ac_clean.get("flags"):
            print_fail(f"Distinct algorithm unexpectedly created anti-cheat flag: {ac_clean}")
        print_pass("Distinct unrelated algorithm produced zero anti-cheat flags")

        # u2 copy #1 via POST /api/v2/submissions -> anticheat_flag Socket.IO event
        api_json(
            "/submissions",
            method="POST",
            data={
                "problem_code": prob_code,
                "language": "CPP14",
                "source_code": U2_COPY1_CPP,
                "contest_key": contest_key,
            },
            token=u2["token"],
            expected_status=201,
        )
        evs_after_1 = monitor.wait_for(
            lambda evs: sum(1 for e in evs if e.get("event") == "anticheat_flag") >= 1,
            timeout=10.0,
        )
        if any(e.get("event") == "anticheat_ban" for e in evs_after_1):
            print_fail(f"Auto-ban fired prematurely after 1 flag (threshold=2): {evs_after_1}")

        # u2 copy #2 via POST /api/v2/contest/{key}/problem/{code}/submit -> 2nd flag + anticheat_ban
        api_json(
            f"/contest/{contest_key}/problem/{prob_code}/submit",
            method="POST",
            data={
                "problem_code": prob_code,
                "language": "CPP14",
                "source_code": U2_COPY2_CPP,
            },
            token=u2["token"],
            expected_status=201,
        )
        monitor.wait_for(
            lambda evs: (
                sum(1 for e in evs if e.get("event") == "anticheat_flag") >= 2
                and any(e.get("event") == "anticheat_ban" for e in evs)
            ),
            timeout=10.0,
        )
        print_pass("Received real-time Socket.IO anticheat_flag & anticheat_ban events on contest_admin room")

    # 3rd submission attempt by banned u2 must return 403 Forbidden
    st_banned, body_banned, _ = _req_v2(
        "POST",
        f"/contest/{contest_key}/problem/{prob_code}/submit",
        data={
            "problem_code": prob_code,
            "language": "CPP14",
            "source_code": U2_POST_UNBAN_CPP,
        },
        token=u2["token"],
    )
    _assert_error_json(st_banned, body_banned, 403, "Auto-banned u2 submission attempt")
    print_pass("Auto-banned contestant u2 received 403 Forbidden on subsequent submission attempt")

    # Non-organizer u1 must receive 403 on GET /api/v2/contest/{key}/anticheat
    api_json(f"/contest/{contest_key}/anticheat", token=u1["token"], expected_status=403)

    # Admin inspects GET /api/v2/contest/{key}/anticheat
    ac_data = _unwrap_data(api_json(f"/contest/{contest_key}/anticheat", token=admin_token, expected_status=200))
    flags = ac_data.get("flags", [])
    bans = ac_data.get("bans", [])
    u2_flags = [
        f for f in flags
        if f.get("username") == u2["username"] and f.get("matched_username") == u1["username"]
    ]
    if len(u2_flags) < 2:
        print_fail(f"Expected >= 2 anti-cheat flags for u2 matching u1, got: {flags}")
    for flag in u2_flags:
        sim = float(flag.get("similarity", flag.get("similarity_score", 0.0)))
        if sim < 0.75:
            print_fail(f"Expected flag similarity >= 0.75, got {sim}: {flag}")
        if not flag.get("source_code") or not flag.get("matched_source_code"):
            print_fail(f"Expected flag source_code & matched_source_code populated, got: {flag}")

    active_u2_bans = [
        b for b in bans
        if int(b.get("user_id", -1)) == u2["id"] and b.get("is_active") is not False
    ]
    if not active_u2_bans:
        print_fail(f"Expected active ban row for u2 (id={u2['id']}), got bans: {bans}")
    print_pass("GET /api/v2/contest/{key}/anticheat enforces RBAC (403) and exposes flags + active ban")

    # Dismiss flag and unban u2, then confirm u2 can submit again (201 Created)
    target_flag_id = int(u2_flags[0]["id"])
    api_json(
        f"/contest/{contest_key}/anticheat/flags/{target_flag_id}/dismiss",
        method="POST",
        data={},
        token=admin_token,
        expected_status=200,
    )
    api_json(
        f"/contest/{contest_key}/anticheat/bans/{u2['id']}/unban",
        method="POST",
        data={},
        token=admin_token,
        expected_status=200,
    )

    ac_after = _unwrap_data(api_json(f"/contest/{contest_key}/anticheat", token=admin_token, expected_status=200))
    dismissed = next((f for f in ac_after.get("flags", []) if int(f.get("id", -1)) == target_flag_id), None)
    if not dismissed or dismissed.get("status") != "dismissed":
        print_fail(f"Expected flag {target_flag_id} status='dismissed' after dismiss, got: {dismissed}")

    api_json(
        f"/contest/{contest_key}/problem/{prob_code}/submit",
        method="POST",
        data={
            "problem_code": prob_code,
            "language": "CPP14",
            "source_code": U2_POST_UNBAN_CPP,
        },
        token=u2["token"],
        expected_status=201,
    )
    print_pass("Organizer flag dismiss & unban restored u2 submission capability (201 Created)")
    return prob_code, contest_key


def test_contest_problem_gating_and_bio_ampersands(
    admin_token: str,
    u1: dict,
    u2: dict,
    u3: dict,
    prob_code: str,
    contest_key: str,
    created_contests: list[str],
    suffix: str,
) -> None:
    """Verify contest problem access gating, unwatermarked descriptions/samples, and clean bio `&` handling."""
    print("[3/3] Testing Contest Problem Access Gating, Clean Statements & Bio Entity Handling...")

    # 1. Guest -> 401 Unauthorized on both contest problem routes
    st_g1, body_g1, _ = _req_v2("GET", f"/contest/{contest_key}/problem/{prob_code}")
    _assert_error_json(st_g1, body_g1, 401, "Guest GET contest problem")
    st_g2, body_g2, _ = _req_v2("GET", f"/problem/{prob_code}?contest={contest_key}")
    _assert_error_json(st_g2, body_g2, 401, "Guest GET problem?contest=")

    # 2. Unregistered user u3 -> 403 Forbidden
    st_u3, body_u3, _ = _req_v2("GET", f"/contest/{contest_key}/problem/{prob_code}", token=u3["token"])
    _assert_error_json(st_u3, body_u3, 403, "Unregistered u3 GET contest problem")

    # 3. Future-contest registered user -> 403 Forbidden
    future_key = f"acfut_{suffix}"
    now = datetime.now(timezone.utc)
    api_json(
        "/admin/contests",
        method="POST",
        data={
            "key": future_key,
            "name": f"Future Gated Contest {suffix}",
            "start_time": (now + timedelta(hours=2)).isoformat(),
            "end_time": (now + timedelta(hours=4)).isoformat(),
            "is_public": True,
            "anticheat_enabled": True,
            "problems": [{"code": prob_code, "order_index": 1, "label": "A", "points": 100}],
        },
        token=admin_token,
        expected_status=200,
    )
    created_contests.append(future_key)
    api_json(f"/contest/{future_key}/register", method="POST", data={}, token=u3["token"], expected_status=200)
    st_fut, body_fut, _ = _req_v2("GET", f"/contest/{future_key}/problem/{prob_code}", token=u3["token"])
    _assert_error_json(st_fut, body_fut, 403, "Future contest registered u3 GET contest problem")
    print_pass("Contest problem access enforces 401 (guest) and 403 (unregistered & pre-start contestant)")

    # 4. Registered contestants & admin receive clean statements without screenshot_protection or zero-width chars
    for label, tok in [("u1", u1["token"]), ("u2", u2["token"]), ("admin", admin_token)]:
        st, resp, _ = _req_v2("GET", f"/contest/{contest_key}/problem/{prob_code}", token=tok)
        if st != 200 or not isinstance(resp, dict):
            print_fail(f"{label} GET contest problem failed: {st} {resp}")
        d = _unwrap_data(resp)
        if "screenshot_protection" in d and d["screenshot_protection"] is not None:
            print_fail(f"Expected screenshot_protection removed for {label}, got: {d['screenshot_protection']}")
        desc = str(d.get("description", ""))
        for zw in ("\u200b", "\u200c", "\u200d"):
            if zw in desc:
                print_fail(f"Unexpected zero-width watermark char in {label} description")
        if d.get("samples") != [{"input": "2 3\n", "output": "5\n"}]:
            print_fail(f"Expected clean sample I/O for {label}, got: {d.get('samples')!r}")
    print_pass("Contest problem statements and samples render cleanly without screenshot locks or watermarks")

    # 5. Profile bio `&` round-trips without `&amp;` entity double-escaping
    sample_bio = "TYYOJ Organizer & Problem Author — solving $a < b$ cleanly!"
    api_json(
        "/user/settings",
        method="PATCH",
        data={"about": sample_bio},
        token=u1["token"],
        expected_status=200,
    )
    u1_profile = _unwrap_data(api_json(f"/user/{u1['username']}", token=u1["token"], expected_status=200))
    if u1_profile.get("about") != sample_bio:
        print_fail(f"Expected clean unescaped bio {sample_bio!r}, got: {u1_profile.get('about')!r}")
    print_pass("Profile bio preserves '&' and '$a < b$' without '&amp;' HTML-entity escaping")

    # 6. Compiled frontend bundle includes Auth & Anti-Cheat symbols and excludes screenshot shields
    asset_glob = os.path.join(ROOT_DIR, "tyyoj-frontend", "dist", "assets", "*.js")
    bundle_blob = ""
    for path in glob.glob(asset_glob):
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            bundle_blob += f.read() + "\n"
    for marker in ("contest_admin:", "anticheat_flag", "anticheat_ban", "confirm_password"):
        if marker not in bundle_blob:
            print_fail(f"Compiled frontend bundle missing expected marker '{marker}'")
    for removed_marker in ("screenshot_protection", "tyyoj-contest-shielded", "ContestFullPageShield"):
        if removed_marker in bundle_blob:
            print_fail(f"Removed screenshot shield marker '{removed_marker}' still present in frontend bundle")
    print_pass("Compiled frontend production bundle verified for Auth & Anti-Cheat without screenshot shield")


def main() -> None:
    """Execute Auth, Contest Similarity Anti-Cheat, and Access Gating E2E verification."""
    print("=================================================================")
    print("  TYYOJ Auth, Contest Similarity Anti-Cheat & Gating E2E Suite   ")
    print("=================================================================")

    admin_token = login("admin", "admin")
    suffix = f"{int(time.time()) % 100000}_{rand_suffix(4)}"
    created_contests: list[str] = []
    created_problems: list[str] = []

    try:
        u1, u2, u3 = test_auth_registration_and_toggles(admin_token, suffix)
        prob_code, contest_key = test_contest_anticheat_and_realtime(
            admin_token,
            u1,
            u2,
            suffix,
            created_contests,
            created_problems,
        )
        test_contest_problem_gating_and_bio_ampersands(
            admin_token,
            u1,
            u2,
            u3,
            prob_code,
            contest_key,
            created_contests,
            suffix,
        )
    finally:
        for ck in created_contests:
            api_json(f"/admin/contests/{ck}?hard=true", method="DELETE", token=admin_token, expected_status=None)
        for pc in created_problems:
            api_json(f"/admin/problem/{pc}", method="DELETE", token=admin_token, expected_status=None)

    print("\nALL AUTH & CONTEST ANTI-CHEAT CHECKS PASSED!")


if __name__ == "__main__":
    main()
