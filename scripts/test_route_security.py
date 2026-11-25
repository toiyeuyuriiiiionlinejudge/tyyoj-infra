#!/usr/bin/env python3
"""
TYYOJ Route Security & Authorization Suite
Verifies 401/403 rejections on unauthorized requests and confirms privileged operations succeed.
"""
import urllib.request
import urllib.error
import json
import sys

BASE_URL = "http://localhost:80"

def request(method, path, data=None, token=None):
    url = f"{BASE_URL}{path}"
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = json.dumps(data).encode("utf-8") if data else None
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode())
        except Exception:
            return e.code, {}
    except Exception as e:
        return 500, {"error": str(e)}

def main():
    print("=== 1. VERIFYING UNAUTHENTICATED ROUTE SECURITY ===")
    
    # 1. Unauthenticated request to staff diagnostics
    status, _ = request("GET", "/api/admin/system")
    print(f"  GET /api/admin/system [No Auth] -> HTTP {status}")
    assert status in (401, 403), f"Expected 401/403, got {status}"
    
    # 2. Unauthenticated request to admin user list
    status, _ = request("GET", "/api/admin/users")
    print(f"  GET /api/admin/users [No Auth] -> HTTP {status}")
    assert status in (401, 403), f"Expected 401/403, got {status}"

    # 3. Unauthenticated request to staff impersonation
    status, _ = request("POST", "/api/admin/impersonate", {"target_username": "contestant"})
    print(f"  POST /api/admin/impersonate [No Auth] -> HTTP {status}")
    assert status in (401, 403), f"Expected 401/403, got {status}"

    # 4. Unauthenticated request to rejudge
    status, _ = request("POST", "/api/admin/rejudge/1")
    print(f"  POST /api/admin/rejudge/1 [No Auth] -> HTTP {status}")
    assert status in (401, 403), f"Expected 401/403, got {status}"

    print("  -> Unauthenticated guards verified successfully.")

    print("\n=== 2. VERIFYING CONTESTANT (NON-STAFF) RBAC REJECTIONS ===")
    
    # Login as contestant
    status, resp = request("POST", "/api/auth/login", {"username": "contestant", "password": "contestant"})
    assert status == 200, f"Contestant login failed: {resp}"
    contestant_token = resp["token"]
    print(f"  Contestant logged in. Token: {contestant_token[:16]}...")

    # Contestant attempts to access staff diagnostics -> MUST return 403
    status, resp = request("GET", "/api/admin/system", token=contestant_token)
    print(f"  GET /api/admin/system [Contestant] -> HTTP {status}")
    assert status == 403, f"Expected 403 for non-staff, got {status}: {resp}"

    # Contestant attempts to impersonate -> MUST return 403
    status, resp = request("POST", "/api/admin/impersonate", {"target_username": "admin"}, token=contestant_token)
    print(f"  POST /api/admin/impersonate [Contestant] -> HTTP {status}")
    assert status == 403, f"Expected 403 for non-staff, got {status}: {resp}"

    # Contestant attempts to rejudge -> MUST return 403
    status, resp = request("POST", "/api/admin/rejudge/1", token=contestant_token)
    print(f"  POST /api/admin/rejudge/1 [Contestant] -> HTTP {status}")
    assert status == 403, f"Expected 403 for non-staff, got {status}: {resp}"

    # Contestant attempts to ban a user -> MUST return 403
    status, resp = request("POST", "/api/admin/ban", {"username": "admin"}, token=contestant_token)
    print(f"  POST /api/admin/ban [Contestant] -> HTTP {status}")
    assert status == 403, f"Expected 403 for non-staff, got {status}: {resp}"

    print("  -> Non-staff RBAC restrictions verified successfully.")

    print("\n=== 3. VERIFYING ADMIN AUTHORIZED ACTIONS & SECURITY BOUNDARIES ===")
    
    # Login as admin
    status, resp = request("POST", "/api/auth/login", {"username": "admin", "password": "admin"})
    assert status == 200, f"Admin login failed: {resp}"
    admin_token = resp["token"]
    print(f"  Admin logged in. Token: {admin_token[:16]}...")

    # Admin accesses staff diagnostics -> MUST return 200
    status, resp = request("GET", "/api/admin/system", token=admin_token)
    print(f"  GET /api/admin/system [Admin] -> HTTP {status}")
    assert status == 200, f"Expected 200 for admin, got {status}: {resp}"

    # Admin accesses judges list -> MUST return 200
    status, resp = request("GET", "/api/admin/judges", token=admin_token)
    print(f"  GET /api/admin/judges [Admin] -> HTTP {status}")
    assert status == 200, f"Expected 200 for admin, got {status}: {resp}"

    # Admin impersonating regular user 'contestant' -> MUST succeed (200)
    status, resp = request("POST", "/api/admin/impersonate", {"target_username": "contestant"}, token=admin_token)
    print(f"  POST /api/admin/impersonate (target: contestant) [Admin] -> HTTP {status}")
    assert status == 200, f"Expected 200 for impersonating contestant, got {status}: {resp}"

    # Admin attempting to impersonate another staff/admin -> MUST return 403 (security rule)
    status, resp = request("POST", "/api/admin/impersonate", {"target_username": "admin"}, token=admin_token)
    print(f"  POST /api/admin/impersonate (target: admin) [Admin] -> HTTP {status}")
    assert status == 403, f"Expected 403 for impersonating staff/admin, got {status}: {resp}"

    # Admin checks effective permissions via /api/v2/auth/me
    status, resp = request("GET", "/api/v2/auth/me", token=admin_token)
    print(f"  GET /api/v2/auth/me [Admin] -> HTTP {status}")
    assert status == 200, f"Expected 200, got {status}"
    assert resp["data"]["is_superuser"] is True, "Admin must be superuser"

    print("  -> Admin capabilities and impersonation guards verified successfully.")

    print("\nSUCCESS: All route security and RBAC authorization tests passed!")

if __name__ == "__main__":
    main()
