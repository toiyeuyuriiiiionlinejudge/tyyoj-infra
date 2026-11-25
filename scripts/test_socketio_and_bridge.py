#!/usr/bin/env python3
import socket
import urllib.request
import zlib
import json
import struct
import sys

print("=== VERIFYING SOCKET.IO & TCP BRIDGE PROTOCOL ===")

# 1. Test Socket.IO HTTP handshake through Nginx on Port 80
url = "http://localhost:80/socket.io/?EIO=4&transport=polling"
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

# 2. Test TCP Bridge on Port 9999 (!I + zlib JSON wire format)
try:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.connect(("127.0.0.1", 9999))

    payload = json.dumps({
        "name": "verification-judge",
        "key": "tyyoj-test-key",
        "problems": ["aplusb"]
    }).encode("utf-8")

    compressed = zlib.compress(payload)
    packet = struct.pack(">I", len(compressed)) + compressed
    sock.sendall(packet)

    # Read response
    header = sock.recv(4)
    resp_len = struct.unpack(">I", header)[0]
    resp_data = sock.recv(resp_len)
    resp_json = json.loads(zlib.decompress(resp_data).decode("utf-8"))

    print(f"2. TCP Bridge Wire Framing response: {resp_json}")
    assert resp_json.get("status") == "OK"
    sock.close()
except Exception as e:
    print(f"FAILED to communicate with TCP Bridge on :9999: {e}")
    sys.exit(1)

print("SUCCESS: Socket.IO & TCP Bridge protocol verified!")
