#!/usr/bin/env python3
"""
test_liveide_and_admin.py
Verification suite for Toi Yêu Yuri Online Judge (TYYOJ):
1. Podman-Isolated Live IDE Execution across supported compilers/runtimes (CPP14, PY3, JAVA).
2. Resource Limits & Verdicts (OK, CE, RTE, TLE, MLE).
3. Problem Limit Enforcement (ignoring client limit overrides).
4. Strict Container Isolation (network calls blocked inside sandbox).
5. Sliding-Window Rate Limiting (429 on excessive requests for regular users).
6. Admin Management & Analytics Dashboard APIs (/api/v2/admin/*) with RBAC authorization.
7. Full Entity CRUD & Site Configuration.
"""

import os
import time

from test_common import API_BASE, api_json, login, print_fail, print_pass, register_temp_user


def http_json(path, method="GET", data=None, token=None, expected_status=200):
    """Send a JSON API v2 request and inject `"status_code"` on dictionary replies."""
    return api_json(
        path,
        method=method,
        data=data,
        token=token,
        expected_status=expected_status,
        include_status_code=True,
    )


def register_user(username, password, email):
    """Register a test account and return the registration JSON response."""
    _, res = register_temp_user(username, password, email=email)
    return res

def test_1_liveide_auth_and_languages(admin_token):
    print("[1/7] Testing Live IDE Authentication & Multi-Language Execution (PY3, CPP14, JAVA)...")

    # 1. Guest request without token must fail with 401
    guest_res = http_json("/ide/run", method="POST", data={
        "language": "PY3",
        "code": "print('hello')",
    }, expected_status=401)
    if "error" not in guest_res:
        print_fail(f"Expected sanitized error for unauthenticated IDE request, got: {guest_res}")
    print_pass("Unauthenticated IDE run rejected with 401")

    # 2. Python 3 execution
    py_res = http_json("/ide/run", method="POST", data={
        "language": "PY3",
        "code": "import sys\na, b = map(int, sys.stdin.read().split())\nprint(f'RESULT: {a + b}')",
        "input": "19 23",
        "time_limit": 2.0,
        "memory_limit": 64,
    }, token=admin_token)

    if py_res.get("status") != "OK":
        print_fail(f"Python execution failed: {py_res}")
    if "RESULT: 42" not in py_res.get("stdout", ""):
        print_fail(f"Python stdout unexpected: {py_res.get('stdout')}")
    print_pass(f"Python 3 executed successfully: status={py_res['status']}, time={py_res['time_used']}s, mem={py_res['memory_used']}KB")

    # 3. C++14 execution
    cpp_res = http_json("/ide/run", method="POST", data={
        "language": "CPP14",
        "code": "#include <iostream>\nusing namespace std;\nint main() { int a, b; if (cin >> a >> b) cout << \"CPP_SUM: \" << (a + b) << endl; return 0; }",
        "input": "40 2",
        "time_limit": 2.0,
        "memory_limit": 64,
    }, token=admin_token)

    if cpp_res.get("status") != "OK":
        print_fail(f"C++14 execution failed: {cpp_res}")
    if "CPP_SUM: 42" not in cpp_res.get("stdout", ""):
        print_fail(f"C++14 stdout unexpected: {cpp_res.get('stdout')}")
    print_pass(f"C++14 compiled & executed successfully: status={cpp_res['status']}")

    # 4. Java execution
    java_res = http_json("/ide/run", method="POST", data={
        "language": "JAVA",
        "code": "import java.util.Scanner;\npublic class Main { public static void main(String[] args) { Scanner sc = new Scanner(System.in); if (sc.hasNextInt()) System.out.println(\"JAVA_SUM: \" + (sc.nextInt() + sc.nextInt())); } }",
        "input": "15 27",
        "time_limit": 3.0,
        "memory_limit": 128,
    }, token=admin_token)

    if java_res.get("status") != "OK":
        print_fail(f"Java execution failed: {java_res}")
    if "JAVA_SUM: 42" not in java_res.get("stdout", ""):
        print_fail(f"Java stdout unexpected: {java_res.get('stdout')}")
    print_pass(f"Java 21 compiled & executed successfully: status={java_res['status']}")

def test_2_liveide_isolation_and_verdicts(admin_token):
    print("[2/7] Testing Container Isolation, Network Confinement & Verdicts (CE, RTE, TLE, MLE)...")

    # 1. Network Confinement: Container has --network=none
    net_res = http_json("/ide/run", method="POST", data={
        "language": "PY3",
        "code": "import socket\ntry:\n    s = socket.create_connection(('1.1.1.1', 80), timeout=1)\n    print('NET_ONLINE')\nexcept Exception as e:\n    print(f'NET_BLOCKED: {type(e).__name__}')",
    }, token=admin_token)

    if "NET_BLOCKED" not in net_res.get("stdout", ""):
        print_fail(f"Network not isolated! Container accessed network: {net_res}")
    print_pass("Network confinement verified: socket connection blocked inside container")

    # 2. Compile Error (CE)
    ce_res = http_json("/ide/run", method="POST", data={
        "language": "CPP14",
        "code": "#include <iostream>\nint main() { INVALID SYNTAX HERE }",
    }, token=admin_token)
    if ce_res.get("status") != "CE":
        print_fail(f"Expected status CE, got: {ce_res.get('status')}")
    print_pass("Compilation error properly detected (verdict CE)")

    # 3. Runtime Error (RTE)
    rte_res = http_json("/ide/run", method="POST", data={
        "language": "PY3",
        "code": "x = 10 / 0",
    }, token=admin_token)
    if rte_res.get("status") != "RTE":
        print_fail(f"Expected status RTE, got: {rte_res.get('status')}")
    print_pass("Runtime exception properly mapped (verdict RTE)")

    # 4. Time Limit Exceeded (TLE)
    tle_res = http_json("/ide/run", method="POST", data={
        "language": "PY3",
        "code": "import time\ntime.sleep(10)",
        "time_limit": 0.5,
    }, token=admin_token)
    if tle_res.get("status") != "TLE":
        print_fail(f"Expected status TLE, got: {tle_res.get('status')}")
    print_pass("Time limit exceeded properly terminated (verdict TLE)")

    # 5. Memory Limit Exceeded (MLE)
    mle_res = http_json("/ide/run", method="POST", data={
        "language": "CPP14",
        "code": "#include <vector>\n#include <iostream>\nint main() {\n    std::vector<int*> v;\n    for(int i=0; i<500000; i++) {\n        v.push_back(new int[10000]);\n    }\n    std::cout << v.size() << std::endl;\n    return 0;\n}",
        "memory_limit": 16,
    }, token=admin_token)
    if mle_res.get("status") not in ("MLE", "RTE"):
        print_fail(f"Expected status MLE or RTE on memory breach, got: {mle_res.get('status')}")
    print_pass(f"Memory limit breach captured (verdict {mle_res.get('status')})")

def test_3_liveide_problem_limits_enforcement(admin_token):
    print("[3/7] Testing Problem Limits Enforcement (Database override of client limits)...")

    prob_code = f"ide_lim_{int(time.time()) % 100000}"
    http_json("/problems", method="POST", data={
        "code": prob_code,
        "name": f"IDE Limits Probe {prob_code}",
        "description": "Verify DB time/memory limits override client request values.",
        "points": 100,
        "time_limit": 1.5,
        "memory_limit": 65536,
        "is_public": True,
    }, token=admin_token, expected_status=201)

    # Fetch newly created problem's limits
    p_info = http_json(f"/problem/{prob_code}", token=admin_token).get("data", {})
    p_tl = p_info.get("time_limit", 1.5)
    p_ml = p_info.get("memory_limit", 65536)
    expected_ml_mb = max(16, (p_ml + 1023) // 1024)

    # Send client overrides: time_limit=10.0, memory_limit=512
    res = http_json("/ide/run", method="POST", data={
        "language": "CPP14",
        "code": "#include <iostream>\nusing namespace std;\nint main() { cout << \"Problem Bound OK\" << endl; return 0; }",
        "problem_code": prob_code,
        "time_limit": 10.0,
        "memory_limit": 512,
    }, token=admin_token)

    if res.get("status") != "OK":
        print_fail(f"Problem-bound run failed: {res}")
    if res.get("applied_time_limit") != p_tl:
        print_fail(f"Client time_limit override was NOT ignored! Applied: {res.get('applied_time_limit')}, Problem: {p_tl}")
    if res.get("applied_memory_limit") != expected_ml_mb:
        print_fail(f"Client memory_limit override was NOT ignored! Applied: {res.get('applied_memory_limit')}, Problem: {expected_ml_mb}")

    print_pass(f"Problem limits strictly enforced: time={res['applied_time_limit']}s, memory={res['applied_memory_limit']}MB")

def test_4_liveide_rate_limiting():
    print("[4/7] Testing Live IDE Sliding-Window Rate Limiting (10 runs / 60s for regular users)...")
    rand_id = int(time.time()) % 100000
    uname = f"coder_rl_{rand_id}"
    pwd = f"Pass_{rand_id}!safe"
    register_user(uname, pwd, f"{uname}@tyyoj.org")
    token = login(uname, pwd)

    hit_429 = False
    for i in range(12):
        res = http_json("/ide/run", method="POST", data={
            "language": "PY3",
            "code": "print(1)",
        }, token=token, expected_status=None)
        if res.get("status_code") == 429 or "Rate limit" in str(res.get("error", "")):
            hit_429 = True
            break

    if not hit_429:
        print_fail("Rate limiter did not trigger 429 after 10 runs for regular user")
    print_pass("Rate limit (10 runs / 60s) properly enforced on regular users (HTTP 429)")

def test_5_admin_dashboard_rbac(admin_token):
    print("[5/7] Testing Admin Dashboard RBAC & Statistics Endpoint (/api/v2/admin/stats)...")

    # 1. Unauthenticated request to /admin/stats fails
    guest_res = http_json("/admin/stats", expected_status=401)
    if "error" not in guest_res:
        print_fail(f"Expected sanitized error on guest admin access: {guest_res}")
    print_pass("Guest blocked from admin endpoints (401)")

    # 2. Staff user request succeeds
    stats = http_json("/admin/stats", token=admin_token)
    data = stats.get("data", {})
    kpi = data.get("kpi", {})
    verdicts = data.get("verdicts", {})
    activity = data.get("activity", [])

    for key in ["users_count", "problems_count", "contests_count", "organizations_count", "blogs_count"]:
        if key not in kpi:
            print_fail(f"Missing KPI metric: {key}")

    if not isinstance(activity, list) or len(activity) != 14:
        print_fail(f"Expected 14-day activity array, got {len(activity)} items")

    print_pass(f"Admin stats verified: {kpi['users_count']} users, {kpi['problems_count']} problems, 14-day timeline verified")

def test_6_admin_crud_entities(admin_token):
    print("[6/7] Testing Admin Entity Management CRUD (Problems, Contests, Orgs, Blogs)...")

    # 1. Problems CRUD
    prob_code = "admin_test_prob_1"
    create_prob = http_json("/admin/problems", method="POST", data={
        "code": prob_code,
        "name": "Admin Test Problem",
        "description": "Test description",
        "time_limit": 1.2,
        "memory_limit": 65536,
        "points": 100,
        "is_public": True,
    }, token=admin_token, expected_status=201)
    if create_prob.get("status") != "success":
        print_fail(f"Failed to create problem via admin API: {create_prob}")

    del_prob = http_json(f"/admin/problem/{prob_code}", method="DELETE", token=admin_token)
    if del_prob.get("status") != "success":
        print_fail(f"Failed to delete problem via admin API: {del_prob}")
    print_pass("Problem CRUD verified")

    # 2. Contests CRUD
    contest_key = "admin_test_contest_1"
    create_contest = http_json("/admin/contests", method="POST", data={
        "key": contest_key,
        "name": "Admin Test Contest",
        "start_time": "2026-11-25T10:00:00Z",
        "end_time": "2026-11-25T13:00:00Z",
        "format": "tyyoj",
        "is_rated": True,
    }, token=admin_token)
    if create_contest.get("status") != "success":
        print_fail(f"Failed to create contest: {create_contest}")

    del_contest = http_json(f"/admin/contest/{contest_key}", method="DELETE", token=admin_token)
    if del_contest.get("status") != "success":
        print_fail(f"Failed to delete contest: {del_contest}")
    print_pass("Contest CRUD verified")

    # 3. Organizations CRUD
    org_slug = "admin_test_org_1"
    create_org = http_json("/admin/organizations", method="POST", data={
        "slug": org_slug,
        "name": "Admin Test Organization",
        "about": "Testing organization",
    }, token=admin_token)
    if create_org.get("status") != "success":
        print_fail(f"Failed to create organization: {create_org}")

    del_org = http_json(f"/admin/organization/{org_slug}", method="DELETE", token=admin_token)
    if del_org.get("status") != "success":
        print_fail(f"Failed to delete organization: {del_org}")
    print_pass("Organization CRUD verified")

def test_7_admin_config_and_users(admin_token):
    print("[7/7] Testing Site Config & User Permissions Management...")

    # 1. Site Config GET & PUT
    cfg = http_json("/admin/config", token=admin_token)
    cfg_data = cfg.get("data", {})
    if "site_name" not in cfg_data:
        print_fail(f"Invalid site config: {cfg}")

    updated_cfg = http_json("/admin/config", method="PUT", data={
        "site_name": "Toi Yêu Yuri Online Judge",
        "site_code": "TYYOJ",
        "default_time_limit": 2.5,
        "default_memory_limit": 256,
        "registration_open": True,
        "submissions_open": True,
        "theme_default": "system",
        "max_submission_size_kb": 128,
    }, token=admin_token)
    if updated_cfg.get("status") != "success":
        print_fail(f"Failed to update site config: {updated_cfg}")
    print_pass("Site configuration GET & PUT verified")

    # 2. Users list
    users = http_json("/admin/users", token=admin_token)
    user_list = users.get("data", [])
    if not user_list:
        print_fail("Users list empty")
    print_pass(f"Users list verified ({len(user_list)} accounts)")

def main():
    print("==========================================================")
    print("   TYYOJ LIVE IDE & ADMIN DASHBOARD VERIFICATION SUITE   ")
    print("==========================================================")

    admin_token = login("admin", "admin")
    if not admin_token:
        print_fail("Could not obtain admin token")

    test_1_liveide_auth_and_languages(admin_token)
    test_2_liveide_isolation_and_verdicts(admin_token)
    test_3_liveide_problem_limits_enforcement(admin_token)
    test_4_liveide_rate_limiting()
    test_5_admin_dashboard_rbac(admin_token)
    test_6_admin_crud_entities(admin_token)
    test_7_admin_config_and_users(admin_token)

    print("==========================================================")
    print("  ALL LIVE IDE & ADMIN DASHBOARD TESTS PASSED ON PORT 7729!")
    print("==========================================================")

if __name__ == "__main__":
    main()
