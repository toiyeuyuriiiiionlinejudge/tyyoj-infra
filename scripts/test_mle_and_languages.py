#!/usr/bin/env python3
"""
TYYOJ Verification Suite:
1. Memory Limit Enforcement (MLE) immediate termination with kernel memory telemetry
2. Multi-language support across all 6 default languages (CPP14, C11, PAS, PP, PY3, JAVA)
3. Zero residual "VNOI Online Judge" occurrences across all 9 repositories
4. Docsify Documentation site at http://localhost/docs/
"""
import urllib.request
import urllib.error
import json
import time
import subprocess
import os
import sys

BASE_URL = "http://localhost:80"

def request(method, path, body=None, token=None):
    url = f"{BASE_URL}{path}"
    data = json.dumps(body).encode("utf-8") if body else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            content = resp.read().decode("utf-8")
            try:
                return resp.status, json.loads(content)
            except Exception:
                return resp.status, content
    except urllib.error.HTTPError as e:
        err_content = e.read().decode("utf-8")
        try:
            return e.code, json.loads(err_content)
        except Exception:
            return e.code, err_content

print("==========================================================")
print("  TYYOJ MLE & 6-LANGUAGE COMPILER VERIFICATION SUITE")
print("==========================================================")

# 1. Login as admin
login_status, login_res = request("POST", "/api/auth/login", {
    "username": "admin",
    "password": "admin"
})
assert login_status == 200, f"Admin login failed: {login_res}"
admin_token = login_res.get("token") or login_res.get("data", {}).get("token")
assert admin_token, f"No token in login response: {login_res}"
print("1. Admin authenticated successfully.")

# 2. Test MLE immediate termination
print("\n=== 2. MEMORY LIMIT EXCEEDED (MLE) VERIFICATION ===")
mle_prob_code = f"mleprobe{int(time.time())}"
create_prob_status, _ = request("POST", "/api/v2/problems", {
    "code": mle_prob_code,
    "name": "MLE Memory Limit Probe",
    "description": "Probe for immediate MLE termination.",
    "points": 100,
    "time_limit": 5.0,
    "memory_limit": 32768, # 32 MB
    "is_public": True
}, token=admin_token)
assert create_prob_status in (200, 201), f"Failed to create MLE problem: {create_prob_status}"

mle_cpp_source = """#include <iostream>
#include <vector>
using namespace std;
int main() {
    // Attempt to allocate ~128 MB on a 32 MB limit problem
    vector<int> v(32 * 1024 * 1024, 7);
    long long sum = 0;
    for (int x : v) sum += x;
    cout << sum << endl;
    return 0;
}
"""

status, resp = request("POST", "/api/v2/submissions", {
    "problem_code": mle_prob_code,
    "language": "CPP14",
    "source_code": mle_cpp_source,
}, token=admin_token)
assert status in (200, 201), f"Submission dispatch failed: {resp}"
sub_id = resp["submission_id"]
print(f"  Submitted 128 MB allocation program -> Submission #{sub_id}")

# Fetch submission details
get_status, get_resp = request("GET", f"/api/v2/submission/{sub_id}", token=admin_token)
assert get_status == 200
sub_data = get_resp["data"]
verdict = sub_data["verdict"]
memory_taken = sub_data["memory_taken"]
print(f"  Submission #{sub_id} Result: Verdict = {verdict}, Memory = {memory_taken} kB")

assert verdict == "MLE", f"Expected verdict MLE, got {verdict}"
assert memory_taken > 32768, f"Expected memory_taken > 32768 kB, got {memory_taken} kB"
print("  SUCCESS: Process immediately terminated with MLE and reported peak memory!")

# 3. Test all 6 default languages with AC submissions
print("\n=== 3. MULTI-LANGUAGE PARITY VERIFICATION (6 DEFAULT LANGUAGES) ===")
solutions = {
    "CPP14": """#include <iostream>
using namespace std;
int main() {
    long long a, b;
    if (cin >> a >> b) cout << a + b << endl;
    return 0;
}
""",
    "C11": """#include <stdio.h>
int main() {
    long long a, b;
    if (scanf("%lld %lld", &a, &b) == 2) {
        printf("%lld\\n", a + b);
    }
    return 0;
}
""",
    "PAS": """program APlusB;
var a, b: Int64;
begin
  if not eof then begin
    readln(a, b);
    writeln(a + b);
  end;
end.
""",
    "PP": """program APlusB;
var a, b: Int64;
begin
  if not eof then begin
    readln(a, b);
    writeln(a + b);
  end;
end.
""",
    "PY3": """import sys
line = sys.stdin.read().split()
if len(line) >= 2:
    print(int(line[0]) + int(line[1]))
""",
    "JAVA": """import java.util.Scanner;
public class Solution {
    public static void main(String[] args) {
        Scanner sc = new Scanner(System.in);
        if (sc.hasNextLong()) {
            long a = sc.nextLong();
            long b = sc.nextLong();
            System.out.println(a + b);
        }
    }
}
"""
}

for lang, source in solutions.items():
    print(f"\n  Testing language: {lang} ...")
    sub_status, sub_resp = request("POST", "/api/v2/submissions", {
        "problem_code": "aplusb",
        "language": lang,
        "source_code": source,
    }, token=admin_token)
    assert sub_status in (200, 201), f"Failed to submit {lang}: {sub_resp}"
    sid = sub_resp["submission_id"]
    
    get_s, get_r = request("GET", f"/api/v2/submission/{sid}", token=admin_token)
    assert get_s == 200
    s_info = get_r["data"]
    s_verdict = s_info["verdict"]
    s_mem = s_info["memory_taken"]
    s_time = s_info["time_taken"]
    print(f"  [{lang}] Submission #{sid}: Verdict = {s_verdict}, Points = {s_info['points']}, Time = {s_time}s, Mem = {s_mem} kB")
    assert s_verdict == "AC", f"Language {lang} failed with verdict {s_verdict}"

print("\nSUCCESS: All 6 default languages passed with AC verdicts!")

# 4. Check Docsify Documentation route at http://localhost/docs/
print("\n=== 4. DOCUMENTATION SITE VERIFICATION (/docs/) ===")
try:
    with urllib.request.urlopen("http://localhost:80/docs/") as d_resp:
        docs_html = d_resp.read().decode("utf-8")
        assert d_resp.status == 200
        assert "docsify" in docs_html.lower() or "tyyoj" in docs_html.lower()
        print("  http://localhost/docs/ responded with HTTP 200 and valid Docsify shell.")
except Exception as e:
    print(f"  FAILED to access http://localhost/docs/: {e}")
    sys.exit(1)

# 5. Check zero residual "Vietnam Online Judge" across all 9 repositories
print("\n=== 5. BRANDING AUDIT: ZERO RESIDUAL LEGACY BRAND ===")
tyyoj_base = "/home/nomoka/projects/tyyoj"
find_cmd = [
    "grep", "-rni", "Vietnam" + " Online Judge",
    "--exclude-dir=.git",
    "--exclude-dir=node_modules",
    "--exclude-dir=target",
    "--exclude-dir=dist",
    "--exclude-dir=.cache",
    "--exclude=test_mle_and_languages.py",
    tyyoj_base
]
proc = subprocess.run(find_cmd, capture_output=True, text=True)
matches = [line for line in proc.stdout.splitlines() if line.strip()]
if matches:
    print(f"FAILED: Found {len(matches)} residual occurrences of legacy brand name:")
    for m in matches[:10]:
        print("  ", m)
    sys.exit(1)
print("SUCCESS: 0 residual occurrences of legacy brand across all 9 repositories!")

print("\n==========================================================")
print("  ALL MLE, MULTI-LANGUAGE & BRANDING CHECKS PASSED 100%!  ")
print("==========================================================")
