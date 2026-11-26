#!/usr/bin/env python3
"""Test Socket.IO ingress, role-based room authorization, telemetry redaction, and TCP Bridge."""
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import urllib.request
import zlib

BASE_URL = "http://localhost:80"


def post_json(path, data):
    req = urllib.request.Request(
        f"{BASE_URL}{path}",
        data=json.dumps(data).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def encode_bridge_packet(obj):
    raw = zlib.compress(json.dumps(obj).encode("utf-8"))
    return struct.pack("!I", len(raw)) + raw


def recv_bridge_packet(sock):
    hdr = b""
    while len(hdr) < 4:
        chunk = sock.recv(4 - len(hdr))
        if not chunk:
            raise RuntimeError("Bridge closed before header")
        hdr += chunk
    length = struct.unpack("!I", hdr)[0]
    body = b""
    while len(body) < length:
        chunk = sock.recv(length - len(body))
        if not chunk:
            raise RuntimeError("Bridge closed before payload")
        body += chunk
    return json.loads(zlib.decompress(body).decode("utf-8"))


# 1. Test Socket.IO HTTP handshake through Nginx on Port 80
url = f"{BASE_URL}/socket.io/?EIO=4&transport=polling"
try:
    with urllib.request.urlopen(url) as resp:
        content = resp.read().decode("utf-8")
        print(f"1. Socket.IO Port 80 Ingress: HTTP {resp.status}")
        assert resp.status == 200
        assert "sid" in content
        print(f"   Handshake response: {content[:40]}...")
except Exception as e:
    print(f"FAILED to reach Socket.IO via Port 80: {e}")
    sys.exit(1)

# 2. Verify /internal/broadcast is not exposed externally on Port 80
req = urllib.request.Request(
    f"{BASE_URL}/internal/broadcast",
    data=json.dumps({"event": "judge_status_update", "payload": {}}).encode("utf-8"),
    headers={"Content-Type": "application/json"},
    method="POST",
)
try:
    with urllib.request.urlopen(req) as resp:
        print(f"FAILED: /internal/broadcast exposed on Port 80 with HTTP {resp.status}")
        sys.exit(1)
except urllib.error.HTTPError as e:
    assert e.code in (403, 404, 405), f"Unexpected status {e.code} on /internal/broadcast"
    print(f"2. Internal broadcast endpoint non-exposure on Port 80 verified (HTTP {e.code}).")

# 3. Test TCP Bridge on Port 9999 (!I + zlib JSON wire format)
try:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(5.0)
    sock.connect(("127.0.0.1", 9999))
    sock.sendall(
        encode_bridge_packet(
            {
                "type": "handshake",
                "name": "test-bridge-probe",
                "key": "judge-secret-key-tyyoj",
                "problems": ["aplusb"],
            }
        )
    )
    resp = recv_bridge_packet(sock)
    sock.close()
    assert resp.get("status") == "OK", f"Unexpected bridge handshake response: {resp}"
    print(f"3. TCP Bridge Port 9999 Handshake verified: {resp}")
except Exception as e:
    print(f"FAILED TCP Bridge handshake: {e}")
    sys.exit(1)

# 4. Verify Live Port 80 Socket.IO room authorization & judge_status_update redaction
code_adm, adm_login = post_json("/api/v2/auth/login", {"username": "admin", "password": "admin"})
assert code_adm == 200 and adm_login.get("token"), f"Admin login failed: {code_adm} {adm_login}"
admin_token = adm_login["token"]

code_usr, usr_login = post_json("/api/v2/auth/login", {"username": "contestant", "password": "contestant"})
assert code_usr == 200 and usr_login.get("token"), f"Contestant login failed: {code_usr} {usr_login}"
user_token = usr_login["token"]

node_script = r"""
const assert = require('assert');
const { io } = require('/home/nomoka/projects/tyyoj/tyyoj-realtime/node_modules/socket.io-client');

const adminToken = process.env.ADMIN_TOKEN;
const userToken = process.env.USER_TOKEN;
const probeJudge = 'test-realtime-live-probe';

async function main() {
  const guest = io('http://localhost:80', { path: '/socket.io/', transports: ['websocket'] });
  const regular = io('http://localhost:80', { path: '/socket.io/', transports: ['websocket'], auth: { token: userToken } });
  const admin = io('http://localhost:80', { path: '/socket.io/', transports: ['websocket'], auth: { token: adminToken } });

  await Promise.all([
    new Promise((r) => guest.on('connect', r)),
    new Promise((r) => regular.on('connect', r)),
    new Promise((r) => admin.on('connect', r)),
  ]);

  // Verify non-admin users are rejected from judge_status_admin
  await new Promise((resolve, reject) => {
    let rejected = 0;
    const onErr = (err) => {
      if (err && err.room === 'judge_status_admin') {
        rejected += 1;
        if (rejected === 2) resolve();
      }
    };
    guest.on('error', onErr);
    regular.on('error', onErr);
    guest.on('joined', (d) => {
      if (d.room === 'judge_status_admin') reject(new Error('Guest unexpectedly joined judge_status_admin'));
    });
    regular.on('joined', (d) => {
      if (d.room === 'judge_status_admin') reject(new Error('Contestant unexpectedly joined judge_status_admin'));
    });
    guest.emit('join_room', 'judge_status_admin');
    regular.emit('join_room', 'judge_status_admin');
    setTimeout(() => reject(new Error('Timed out waiting for admin room rejection')), 4000);
  });

  // Join public & admin rooms
  await Promise.all([
    new Promise((resolve, reject) => {
      guest.on('joined', (d) => d.room === 'judge_status_public' && resolve());
      guest.emit('join_room', 'judge_status_public');
      setTimeout(() => reject(new Error('Guest public join timeout')), 3000);
    }),
    new Promise((resolve, reject) => {
      admin.on('joined', (d) => d.room === 'judge_status_admin' && resolve());
      admin.emit('join_room', 'judge_status_admin');
      setTimeout(() => reject(new Error('Admin room join timeout')), 3000);
    }),
  ]);

  const pubEvent = new Promise((resolve, reject) => {
    guest.on('judge_status_update', (p) => {
      if (p && p.changed_judge === probeJudge) resolve(p);
    });
    setTimeout(() => reject(new Error('Timed out waiting for judge_status_public update')), 5000);
  });

  const admEvent = new Promise((resolve, reject) => {
    admin.on('judge_status_update', (p) => {
      if (p && p.changed_judge === probeJudge) resolve(p);
    });
    setTimeout(() => reject(new Error('Timed out waiting for judge_status_admin update')), 5000);
  });

  process.stdout.write('READY\n');

  const [pubPayload, admPayload] = await Promise.all([pubEvent, admEvent]);
  const pubSerialized = JSON.stringify(pubPayload);
  for (const sensitive of ['ping_ms', 'load', 'storage_roots', 'grading_slots', 'description', 'start_time', 'is_blocked', '/var/']) {
    assert.ok(!pubSerialized.includes(sensitive), `Public Socket.IO event leaked sensitive field: ${sensitive}`);
  }
  assert.ok(Array.isArray(pubPayload.judges) && pubPayload.judges.length > 0);
  assert.strictEqual(typeof pubPayload.judges[0].name, 'string');
  assert.strictEqual(typeof pubPayload.judges[0].online, 'boolean');
  assert.ok(Array.isArray(pubPayload.judges[0].languages));

  assert.strictEqual(typeof admPayload.ping_ms, 'number');
  assert.strictEqual(typeof admPayload.load, 'number');
  assert.ok(Array.isArray(admPayload.judges) && admPayload.judges.length > 0);
  assert.strictEqual(typeof admPayload.judges[0].ping_ms, 'number');
  assert.strictEqual(typeof admPayload.judges[0].grading_slots, 'number');

  guest.disconnect();
  regular.disconnect();
  admin.disconnect();
  process.exit(0);
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""

with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as tf:
    tf.write(node_script)
    script_path = tf.name

try:
    env = os.environ.copy()
    env["ADMIN_TOKEN"] = admin_token
    env["USER_TOKEN"] = user_token
    proc = subprocess.Popen(
        ["node", script_path],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    ready_line = proc.stdout.readline().strip()
    if ready_line != "READY":
        _, stderr = proc.communicate(timeout=5)
        raise RuntimeError(f"Socket.IO verifier failed before READY: stdout={ready_line!r} stderr={stderr}")

    # Trigger live bridge connect & disconnect events after sockets joined rooms
    bridge_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    bridge_sock.settimeout(5.0)
    bridge_sock.connect(("127.0.0.1", 9999))
    bridge_sock.sendall(
        encode_bridge_packet(
            {
                "type": "handshake",
                "name": "test-realtime-live-probe",
                "key": "judge-secret-key-tyyoj",
                "problems": ["aplusb"],
            }
        )
    )
    hs_resp = recv_bridge_packet(bridge_sock)
    assert hs_resp.get("status") == "OK"
    bridge_sock.close()

    stdout_rest, stderr_rest = proc.communicate(timeout=10)
    assert proc.returncode == 0, f"Socket.IO live redaction verifier failed ({proc.returncode}): {stdout_rest}\n{stderr_rest}"
    print("4. Live Port 80 Socket.IO room authorization & judge_status_update redaction verified!")
finally:
    if os.path.exists(script_path):
        os.unlink(script_path)
