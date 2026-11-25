#!/usr/bin/env python3
"""
TYYOJ End-to-End Feature Verification Suite
Validates registration, problem creation, code submission, contest registration,
scoreboard evaluation, Elo rating recalculation, comments, tickets, and URL shortener on Port 80.
"""
import urllib.request
import urllib.error
import json
import time
import random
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
    print("=== 1. USER REGISTRATION & AUTHENTICATION ===")
    rand_id = random.randint(1000, 9999)
    test_user = f"coder_{rand_id}"
    test_pass = f"Pass_{rand_id}!safe"

    # Register
    status, resp = request("POST", "/api/auth/register", {
        "username": test_user,
        "email": f"{test_user}@tyyoj.org",
        "password": test_pass
    })
    print(f"  Register '{test_user}' -> HTTP {status}")
    assert status in (200, 201), f"Registration failed: {resp}"

    # Login
    status, resp = request("POST", "/api/auth/login", {
        "username": test_user,
        "password": test_pass
    })
    print(f"  Login '{test_user}' -> HTTP {status}")
    assert status == 200, f"Login failed: {resp}"
    user_token = resp["token"]
    assert user_token.startswith("tyyoj_"), "Token must follow tyyoj_<hex> format"

    print("\n=== 2. PROBLEM CREATION (WITH LATEX) BY ADMIN ===")
    # Login admin
    _, resp = request("POST", "/api/auth/login", {"username": "admin", "password": "admin"})
    admin_token = resp["token"]

    prob_code = f"sum_{rand_id}"
    status, resp = request("POST", "/api/v2/problems", {
        "code": prob_code,
        "name": f"Summation Round {rand_id}",
        "description": "Calculate $a + b$ given two integers $a, b \\le 10^9$. Display: $$\\sum_{i=1}^n i$$",
        "points": 100,
        "time_limit": 1.5,
        "memory_limit": 65536,
        "is_public": True
    }, token=admin_token)
    print(f"  Create problem '{prob_code}' -> HTTP {status}")
    assert status in (200, 201), f"Problem creation failed: {resp}"

    # Verify problem statement retrieval
    status, resp = request("GET", f"/api/v2/problem/{prob_code}", token=user_token)
    assert status == 200, f"Problem retrieval failed: {resp}"
    assert resp["data"]["code"] == prob_code
    print(f"  Problem '{prob_code}' verified with LaTeX statement.")

    print("\n=== 3. CODE SUBMISSION DISPATCH & VERDICT PIPELINE ===")
    cpp_source = """#include <iostream>
using namespace std;
int main() {
    long long a, b;
    if (cin >> a >> b) cout << a + b << endl;
    return 0;
}
"""
    status, resp = request("POST", "/api/v2/submissions", {
        "problem_code": prob_code,
        "language": "CPP20",
        "source_code": cpp_source,
    }, token=user_token)
    print(f"  Submit solution for '{prob_code}' -> HTTP {status}")
    assert status in (200, 201), f"Submission dispatch failed: {resp}"
    sub_id = resp["submission_id"]
    print(f"  Submission created: #{sub_id}, Initial Verdict: {resp.get('verdict')}")

    # Verify submission source access for author -> 200
    status, resp = request("GET", f"/api/v2/submission/{sub_id}/source", token=user_token)
    print(f"  Author viewing submission #{sub_id} source -> HTTP {status}")
    assert status == 200, f"Author source access failed: {resp}"
    assert "iostream" in resp["data"]["source_code"]

    print("\n=== 4. CONTEST REGISTRATION, SCOREBOARD & ELO CALCULATION ===")
    contest_key = "tyyoj-round-1"
    # Register user in contest
    status, resp = request("POST", f"/api/v2/contest/{contest_key}/register", {
        "is_virtual": False
    }, token=user_token)
    print(f"  Register '{test_user}' in contest '{contest_key}' -> HTTP {status}")
    assert status in (200, 201), f"Contest registration failed: {resp}"

    # Retrieve scoreboard
    status, resp = request("GET", f"/api/v2/contest/{contest_key}/scoreboard", token=user_token)
    print(f"  Retrieve scoreboard for '{contest_key}' -> HTTP {status}")
    assert status == 200, f"Scoreboard retrieval failed: {resp}"
    print(f"  Scoreboard format: {resp['data']['format']}, Standings count: {len(resp['data']['standings'])}")

    # Admin triggers Elo rating recalculation
    status, resp = request("POST", f"/api/v2/contest/{contest_key}/rate", token=admin_token)
    print(f"  Recalculate contest ratings for '{contest_key}' -> HTTP {status}")
    assert status == 200, f"Rating recalculation failed: {resp}"
    print(f"  Participants rated: {resp.get('participants_rated')}")

    print("\n=== 5. THREADED COMMENTS WITH LATEX ===")
    comment_body = "This problem can be solved in $O(1)$ time complexity using $\\frac{n(n+1)}{2}$."
    status, resp = request("POST", "/api/v2/comments", {
        "problem_code": prob_code,
        "body": comment_body
    }, token=user_token)
    print(f"  Post comment on '{prob_code}' -> HTTP {status}")
    assert status in (200, 201), f"Comment posting failed: {resp}"

    # Retrieve comments
    status, resp = request("GET", f"/api/v2/comments?problem={prob_code}")
    assert status == 200, f"Comments retrieval failed: {resp}"
    assert len(resp["data"]) > 0
    print("  Comment verified on problem thread.")

    print("\n=== 6. SUPPORT TICKETS ===")
    status, resp = request("POST", "/api/v2/tickets", {
        "title": f"Help needed with testcases {rand_id}",
        "message": "Sample 2 seems to exceed the integer range."
    }, token=user_token)
    print(f"  Open support ticket -> HTTP {status}")
    assert status in (200, 201), f"Ticket creation failed: {resp}"
    ticket_id = resp["ticket_id"]

    # Reply to ticket
    status, resp = request("POST", f"/api/v2/ticket/{ticket_id}/reply", {
        "message": "Thank you for the report, checking with the curator."
    }, token=admin_token)
    print(f"  Staff reply to ticket #{ticket_id} -> HTTP {status}")
    assert status == 200, f"Ticket reply failed: {resp}"

    print("\n=== 7. URL SHORTENER ===")
    status, resp = request("POST", "/api/v2/shorten", {
        "target_url": f"/problem/{prob_code}"
    })
    print(f"  Create short URL -> HTTP {status}")
    assert status == 200, f"URL shortening failed: {resp}"
    short_code = resp["code"]

    # Resolve short URL
    status, resp = request("GET", f"/api/v2/s/{short_code}")
    print(f"  Resolve short code '{short_code}' -> HTTP {status}")
    assert status == 200, f"Short URL resolution failed: {resp}"
    assert resp["target_url"] == f"/problem/{prob_code}"

    print("\nSUCCESS: All End-to-End feature verification workflows passed!")

if __name__ == "__main__":
    main()
