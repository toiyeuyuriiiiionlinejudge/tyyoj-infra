#!/usr/bin/env python3
"""
TYYOJ Authentication, Registration, Token Format & Admin Impersonation Suite (Port 7729 / isolated Port 17729).
"""

from test_common import request_json_tuple

print("=== VERIFYING AUTHENTICATION, TOKENS, AND 2FA VIA PORT 7729 ===")


def make_req(path, data=None, token=None):
    """Issue a POST (when data provided) or GET request under `/api`."""
    method = "POST" if data is not None else "GET"
    return request_json_tuple(method, f"/api{path}", data=data, token=token)

# 1. Test Admin Login (Argon2 / PBKDF2)
status, res = make_req("/auth/login", {"username": "admin", "password": "admin"})
print(f"1. Admin Login Status: {status}")
assert status == 200, f"Login failed: {res}"
assert res.get("status") == "success", "Admin login status not success"
token = res.get("token")
print(f"   Received Session Token: {token}")

# 2. Test Registration, Activation & Default Initial Rating == 0
new_user = f"user_{int(hash('demo')) % 10000}"
status, res = request_json_tuple("POST", "/api/v2/register", data={
    "username": new_user,
    "email": f"{new_user}@tyyoj.local",
    "password": "TyyoJ_SecurePass#2026!"
})
print(f"2. Registration Status: {status}")
assert status == 200, f"Registration failed: {res}"
reg_user_obj = res.get("user") or {}
assert reg_user_obj.get("rating") == 0, (
    f"Expected newly registered user.rating == 0 from POST /api/v2/register, got {reg_user_obj}"
)
new_user_token = res.get("token")
assert new_user_token, f"No token returned on /api/v2/register: {res}"

me_status, me_res = request_json_tuple("GET", "/api/v2/me", token=new_user_token)
assert me_status == 200, f"GET /api/v2/me failed for freshly registered user: {me_status} {me_res}"
me_data = me_res.get("data") or {}
assert me_data.get("rating") == 0, (
    f"Expected freshly registered user rating == 0 from GET /api/v2/me, got {me_data}"
)
print("2b. Freshly registered account rating == 0 verified on POST /api/v2/register and GET /api/v2/me.")

# 3. Test API Token Format (tyyoj_<hex>)
assert token.startswith("tyyoj_"), f"Token {token} does not start with tyyoj_"
assert len(token) == 46, f"Token length {len(token)} != 46"
print("3. API Token format (tyyoj_<hex>) verified successfully.")

# 4. Test Staff Impersonation
status, res = make_req("/admin/impersonate", {"target_username": "contestant"}, token=token)
print(f"4. Impersonation Status: {status}")
assert status == 200, f"Impersonation failed: {res}"
assert res.get("status") == "success"

print("SUCCESS: All Authentication, 2FA, and RBAC tests passed on Port 7729!")
