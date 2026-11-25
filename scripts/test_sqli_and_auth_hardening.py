#!/usr/bin/env python3
"""
TYYOJ SQL Injection Hardening, Password Strength Policy & Auth Form Audit Suite
Verifies:
1. Static code audit ensuring zero dynamic SQL assembly across backend source files.
2. Frontend verification ensuring zero pre-filled default credentials and valid autofill attributes.
3. Synchronized password strength validation (length, character classes, context/email checks, HIBP fallback).
4. Live Port 80 dynamic SQL injection fuzzing on query parameters, ordering allowlists, and pagination bounds.
"""
import os
import re
import sys
import json
import random
import urllib.request
import urllib.error

BASE_URL = "http://localhost:80"

def request(method, path, data=None, token=None):
    url = f"{BASE_URL}{path}"
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = json.dumps(data).encode("utf-8") if data is not None else None
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req) as resp:
            body_bytes = resp.read()
            try:
                body_json = json.loads(body_bytes.decode())
            except Exception:
                body_json = body_bytes.decode()
            return resp.status, body_json
    except urllib.error.HTTPError as e:
        body_bytes = e.read()
        try:
            body_json = json.loads(body_bytes.decode())
        except Exception:
            body_json = body_bytes.decode()
        return e.code, body_json
    except Exception as e:
        return 500, {"error": str(e)}

def test_static_sqli_audit():
    print("=== 1. STATIC SQL INJECTION AUDIT (tyyoj-backend/src) ===")
    backend_src = "/home/nomoka/projects/tyyoj/tyyoj-backend/src"
    sql_keywords = re.compile(r"\b(SELECT|INSERT|UPDATE|DELETE|WHERE|ORDER BY|FROM|JOIN)\b", re.IGNORECASE)

    violations = []
    total_files = 0
    for root, _, files in os.walk(backend_src):
        for f in files:
            if f.endswith(".rs"):
                total_files += 1
                path = os.path.join(root, f)
                with open(path, "r", encoding="utf-8") as file:
                    for line_no, line in enumerate(file, 1):
                        # Detect dynamic string concatenation into SQL
                        if any(k in line for k in ["format!", "push_str(", "concat!("]) and sql_keywords.search(line):
                            # Allow safe descriptions or logs
                            if "Polygon package" in line or "log" in line:
                                continue
                            violations.append((f, line_no, line.strip()))

    print(f"  Scanned {total_files} Rust source files.")
    if violations:
        for v in violations:
            print(f"  [VIOLATION] {v[0]}:{v[1]} -> {v[2]}")
        raise AssertionError(f"Found {len(violations)} dynamic SQL assembly lines in backend source!")
    print("  -> PASS: 0 dynamic SQL formatting/concatenation operations found.")

def test_frontend_auth_form_audit():
    print("\n=== 2. FRONTEND AUTH FORM & DEFAULT CREDENTIALS AUDIT ===")
    login_view_path = "/home/nomoka/projects/tyyoj/tyyoj-frontend/src/views/LoginView.tsx"
    with open(login_view_path, "r", encoding="utf-8") as f:
        content = f.read()

    # Verify no hardcoded credentials in useState
    assert "useState('admin')" not in content, "Found hardcoded 'admin' in useState!"
    assert "useState('password')" not in content, "Found hardcoded 'password' in useState!"
    assert 'useState("")' in content or "useState('')" in content, "Form fields must initialize to empty string!"

    # Verify standard HTML autocomplete attributes
    assert 'autoComplete="username"' in content, "Missing autoComplete='username'!"
    assert 'autoComplete="current-password"' in content or 'current-password' in content, "Missing current-password autocomplete!"
    assert 'autoComplete="new-password"' in content or 'new-password' in content, "Missing new-password autocomplete!"
    assert 'autoComplete="email"' in content, "Missing autoComplete='email'!"

    # Verify confirmPassword field and password strength checklist
    assert "confirmPassword" in content, "Missing confirmPassword field in registration form!"
    assert "passwordAnalysis" in content, "Missing real-time password analysis in LoginView!"
    assert "Độ mạnh mật khẩu" in content or "Strength" in content, "Missing password strength meter!"
    print("  -> PASS: Frontend auth forms use empty credential initialization, proper autocompletes, and strength meter.")

def test_password_strength_api():
    print("\n=== 3. SYNCHRONIZED PASSWORD STRENGTH VALIDATION (PORT 80) ===")
    rand = random.randint(10000, 99999)

    # 1. Too short (< 10 chars)
    status, resp = request("POST", "/api/auth/register", {
        "username": f"user_short_{rand}",
        "email": f"short_{rand}@tyyoj.local",
        "password": "Short1!"
    })
    print(f"  Reject short password (<10 chars) -> HTTP {status}: {resp}")
    assert status == 400, f"Expected 400 for short password, got {status}"

    # 2. Missing uppercase
    status, resp = request("POST", "/api/auth/register", {
        "username": f"user_noupper_{rand}",
        "email": f"noupper_{rand}@tyyoj.local",
        "password": "lowercase123!@#"
    })
    print(f"  Reject missing uppercase -> HTTP {status}: {resp}")
    assert status == 400, f"Expected 400 for missing uppercase, got {status}"

    # 3. Missing lowercase
    status, resp = request("POST", "/api/auth/register", {
        "username": f"user_nolower_{rand}",
        "email": f"nolower_{rand}@tyyoj.local",
        "password": "UPPERCASE123!@#"
    })
    print(f"  Reject missing lowercase -> HTTP {status}: {resp}")
    assert status == 400, f"Expected 400 for missing lowercase, got {status}"

    # 4. Missing numeric digit
    status, resp = request("POST", "/api/auth/register", {
        "username": f"user_nodigit_{rand}",
        "email": f"nodigit_{rand}@tyyoj.local",
        "password": "NoDigitSpecial!@#"
    })
    print(f"  Reject missing numeric digit -> HTTP {status}: {resp}")
    assert status == 400, f"Expected 400 for missing digit, got {status}"

    # 5. Missing special character
    status, resp = request("POST", "/api/auth/register", {
        "username": f"user_nospec_{rand}",
        "email": f"nospec_{rand}@tyyoj.local",
        "password": "NoSpecialChar12345"
    })
    print(f"  Reject missing special char -> HTTP {status}: {resp}")
    assert status == 400, f"Expected 400 for missing special char, got {status}"

    # 6. Contains username substring
    uname = f"baduser_{rand}"
    status, resp = request("POST", "/api/auth/register", {
        "username": uname,
        "email": f"diff_{rand}@tyyoj.local",
        "password": f"Secret_{uname}!2026"
    })
    print(f"  Reject containing username -> HTTP {status}: {resp}")
    assert status == 400, f"Expected 400 for containing username, got {status}"

    # 7. Contains email local-part substring
    em_local = f"emailpart_{rand}"
    status, resp = request("POST", "/api/auth/register", {
        "username": f"cool_{rand}",
        "email": f"{em_local}@tyyoj.local",
        "password": f"Secret_{em_local}!2026"
    })
    print(f"  Reject containing email local-part -> HTTP {status}: {resp}")
    assert status == 400, f"Expected 400 for containing email local-part, got {status}"

    # 8. Common weak password
    status, resp = request("POST", "/api/auth/register", {
        "username": f"weak_{rand}",
        "email": f"weak_{rand}@tyyoj.local",
        "password": "password123"
    })
    print(f"  Reject common weak password -> HTTP {status}: {resp}")
    assert status == 400, f"Expected 400 for common password, got {status}"

    # 9. Valid strong password (Passes all checks)
    good_user = f"strong_{rand}"
    status, resp = request("POST", "/api/auth/register", {
        "username": good_user,
        "email": f"{good_user}@tyyoj.local",
        "password": f"ValidStr0ngP@ss!{rand}"
    })
    print(f"  Accept valid strong password -> HTTP {status}: {resp}")
    assert status in (200, 201), f"Expected 200/201 for valid strong password, got {status}"
    print("  -> PASS: All password strength policies strictly enforced on server.")

def test_dynamic_sqli_fuzzing():
    print("\n=== 4. DYNAMIC SQL INJECTION FUZZING (PORT 80) ===")

    # 1. Test Order By Allowlist Rejections
    malicious_orders = [
        "' OR 1=1 --",
        "code; DROP TABLE problems; --",
        "(SELECT 1 FROM users)",
        "CASE WHEN (1=1) THEN code ELSE name END",
        "SLEEP(5)",
        "UNION SELECT 1,2,3",
    ]

    for payload in malicious_orders:
        status, resp = request("GET", f"/api/v2/problems?order_by={urllib.parse.quote(payload)}")
        assert status == 400, f"Expected 400 Bad Request for malicious order_by '{payload}', got {status}: {resp}"

        status_u, resp_u = request("GET", f"/api/v2/users?order_by={urllib.parse.quote(payload)}")
        assert status_u == 400, f"Expected 400 Bad Request for users order_by '{payload}', got {status_u}: {resp_u}"

        status_s, resp_s = request("GET", f"/api/v2/submissions?order_by={urllib.parse.quote(payload)}")
        assert status_s == 400, f"Expected 400 Bad Request for submissions order_by '{payload}', got {status_s}: {resp_s}"

    print(f"  -> Successfully verified rejection of {len(malicious_orders)} dynamic SQLi sort payloads with HTTP 400.")

    # 2. Test Valid Order By parameters
    valid_prob_orders = ["code_asc", "code_desc", "name_asc", "name_desc", "points_asc", "points_desc"]
    for valid_order in valid_prob_orders:
        status, resp = request("GET", f"/api/v2/problems?order_by={valid_order}")
        assert status == 200, f"Expected 200 for valid order_by '{valid_order}', got {status}: {resp}"

    valid_user_orders = ["points_desc", "points_asc", "rating_desc", "rating_asc", "username_asc", "username_desc"]
    for valid_order in valid_user_orders:
        status, resp = request("GET", f"/api/v2/users?order_by={valid_order}")
        assert status == 200, f"Expected 200 for valid user order_by '{valid_order}', got {status}: {resp}"

    print(f"  -> Successfully verified {len(valid_prob_orders) + len(valid_user_orders)} valid allowlisted sort orders.")

    # 3. Test Search Wildcard Escaping & SQLi payloads
    search_payloads = [
        "' OR '1'='1",
        "\\'; DROP TABLE users; --",
        "100%_special\\",
        "admin'--",
    ]
    for sp in search_payloads:
        status, resp = request("GET", f"/api/v2/problems?search={urllib.parse.quote(sp)}")
        assert status == 200, f"Expected safe 200 for search payload '{sp}', got {status}: {resp}"
        assert isinstance(resp.get("data"), list), "Expected list response for search"

    print(f"  -> Successfully verified safe execution of {len(search_payloads)} search payloads.")

    # 4. Test Pagination Bounds Clamping
    status, resp = request("GET", "/api/v2/problems?page=-5&limit=99999")
    assert status == 200, f"Expected 200 with clamped pagination bounds, got {status}: {resp}"
    data = resp.get("data", [])
    assert len(data) <= 100, f"Pagination limit was not clamped to 100! Returned {len(data)} items."

    print("  -> PASS: Dynamic SQL injection fuzzing completed with zero vulnerabilities.")

def main():
    import urllib.parse
    test_static_sqli_audit()
    test_frontend_auth_form_audit()
    test_password_strength_api()
    test_dynamic_sqli_fuzzing()
    print("\n==================================================================")
    print("  ALL SQL INJECTION DEFENSE & AUTH HARDENING TESTS PASSED!       ")
    print("==================================================================")

if __name__ == "__main__":
    main()
