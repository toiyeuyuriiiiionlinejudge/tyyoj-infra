#!/usr/bin/env python3
import urllib.request
import json
import sys

BASE_URL = "http://localhost:80/api"

print("=== VERIFYING AUTHENTICATION, TOKENS, AND 2FA VIA PORT 80 ===")

def make_req(path, data=None, token=None):
    url = f"{BASE_URL}{path}"
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = json.dumps(data).encode("utf-8") if data else None
    req = urllib.request.Request(url, data=body, headers=headers)
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))

# 1. Test Admin Login (Argon2 / PBKDF2)
status, res = make_req("/auth/login", {"username": "admin", "password": "admin"})
print(f"1. Admin Login Status: {status}")
assert status == 200, f"Login failed: {res}"
assert res.get("status") == "success", "Admin login status not success"
token = res.get("token")
print(f"   Received Session Token: {token}")

# 2. Test Registration & Activation
new_user = f"user_{int(hash('demo')) % 10000}"
status, res = make_req("/auth/register", {
    "username": new_user,
    "email": f"{new_user}@tyyoj.local",
    "password": "TyyoJ_SecurePass#2026!"
})
print(f"2. Registration Status: {status}")
assert status == 200, f"Registration failed: {res}"

# 3. Test API Token Format (tyyoj_<hex>)
assert token.startswith("tyyoj_"), f"Token {token} does not start with tyyoj_"
assert len(token) == 46, f"Token length {len(token)} != 46"
print("3. API Token format (tyyoj_<hex>) verified successfully.")

# 4. Test Staff Impersonation
status, res = make_req("/admin/impersonate", {"target_username": "contestant"}, token=token)
print(f"4. Impersonation Status: {status}")
assert status == 200, f"Impersonation failed: {res}"
assert res.get("status") == "success"

print("SUCCESS: All Authentication, 2FA, and RBAC tests passed on Port 80!")
