#!/usr/bin/env python3
r"""
test_testcase_uploads.py
Verification suite #17 for Toi Yêu Yuri Online Judge (TYYOJ):
1. RBAC & Auth protection on /api/v2/admin/problems/{code}/data* endpoints (401/403 sanitized).
2. Hardened ZIP extraction security: Zip Slip traversal (`../evil.txt`, `C:\evil.txt`) rejected (400).
3. Themis Format ZIP upload (`trappingrain/TEST01/trappingrain.INP & .OUT`, `TEST2`, `TEST10`):
   - Natural numeric ordering (`TEST01`, `TEST2`, `TEST10`)
   - Auto-populated `io_method = file` (`trappingrain.INP` / `trappingrain.OUT`)
   - Live C++14 File I/O judging via Port 80 (`AC`, `WA`, and `OLE` via `output_limit_length`).
4. Codeforces / Polygon Format ZIP (`problem.xml` + `tests/01`, `01.a`, groups/subtasks):
   - Auto-parsed testsets, groups (`batch_start`..`batch_end`), `init.yml` synthesis (`[View YAML]`)
   - Live C++14 standard I/O judging (`AC`, partial subtask points with `SC` on batch failure).
5. Build-ZIP from loose files (`/data/build-zip`), download archive, and Clear ZIP cleanup.
6. Frontend production bundle check for `/admin/problems/` Editing Data UI.
"""

import glob
import io
import json
import os
import sys
import urllib.error
import urllib.request
import uuid
import zipfile

API_BASE = "http://127.0.0.1/api/v2"
ROOT_DIR = "/home/nomoka/projects/tyyoj"
THEMIS_CODE = "TEST_THEMIS_DATA"
CF_CODE = "TEST_CF_DATA"

FORBIDDEN_LEAKS = [
    "sqlx",
    "postgres",
    "traceback",
    "stacktrace",
    "panic at",
    "constraint",
    "syntax error",
]


def print_pass(msg):
    print(f"  [PASS] {msg}")


def print_fail(msg):
    print(f"  [FAIL] {msg}")
    sys.exit(1)


def http_json(path, method="GET", data=None, token=None, expected_status=200):
    url = f"{API_BASE}{path}"
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    body = json.dumps(data).encode("utf-8") if data is not None else None
    req = urllib.request.Request(url, data=body, headers=headers, method=method)

    try:
        with urllib.request.urlopen(req) as resp:
            status = resp.status
            raw = resp.read().decode("utf-8")
            if expected_status is not None and status != expected_status:
                print_fail(f"{method} {path} expected {expected_status}, got {status}: {raw}")
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                parsed["status_code"] = status
            return parsed
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8")
        if expected_status is None or e.code == expected_status:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    parsed["status_code"] = e.code
                return parsed
            except Exception:
                return {"raw": raw, "status_code": e.code}
        print_fail(f"{method} {path} HTTP {e.code} (expected {expected_status}): {raw}")
    except Exception as e:
        print_fail(f"{method} {path} network error: {e}")


def post_multipart(path, fields, files, token=None, expected_status=200):
    boundary = f"----TyyojBoundary{uuid.uuid4().hex}"
    chunks = []
    for k, v in fields:
        chunks.append(f"--{boundary}\r\n".encode())
        chunks.append(f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode())
        chunks.append(str(v).encode("utf-8") + b"\r\n")
    for field_name, filename, content_type, data_bytes in files:
        chunks.append(f"--{boundary}\r\n".encode())
        chunks.append(
            f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'.encode()
        )
        chunks.append(f"Content-Type: {content_type}\r\n\r\n".encode())
        chunks.append(data_bytes + b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode())
    body = b"".join(chunks)

    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(f"{API_BASE}{path}", data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req) as resp:
            status = resp.status
            raw = resp.read().decode("utf-8")
            if expected_status is not None and status != expected_status:
                print_fail(f"POST {path} expected {expected_status}, got {status}: {raw}")
            parsed = json.loads(raw)
            parsed["status_code"] = status
            return parsed
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8")
        if expected_status is None or e.code == expected_status:
            try:
                parsed = json.loads(raw)
                parsed["status_code"] = e.code
                return parsed
            except Exception:
                return {"raw": raw, "status_code": e.code}
        print_fail(f"POST {path} HTTP {e.code} (expected {expected_status}): {raw}")
    except Exception as e:
        print_fail(f"POST {path} network error: {e}")


def assert_sanitized(resp, ctx):
    txt = json.dumps(resp).lower()
    for term in FORBIDDEN_LEAKS:
        if term in txt:
            print_fail(f"Internal error term '{term}' leaked ({ctx}): {txt}")


def login(username, password):
    req = urllib.request.Request(
        "http://127.0.0.1/api/auth/login",
        data=json.dumps({"username": username, "password": password}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req) as resp:
        data = json.loads(resp.read().decode("utf-8"))
        return data.get("token") or (data.get("data") or {}).get("token")


def make_zip(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def main():
    print("==========================================================")
    print("  TYYOJ Testcase ZIP Upload & Live Judging Verification   ")
    print("==========================================================")

    admin_token = login("admin", "admin")
    contestant_token = login("contestant", "contestant")
    print_pass("Authenticated as admin and contestant")

    for code in (THEMIS_CODE, CF_CODE):
        http_json(f"/admin/problem/{code}", method="DELETE", token=admin_token, expected_status=None)
        http_json(
            "/admin/problems",
            method="POST",
            data={
                "code": code,
                "name": f"Test Problem {code}",
                "description": "Automated testcase ZIP verification problem.",
                "time_limit": 2.0,
                "memory_limit": 65536,
                "points": 100,
                "is_public": True,
                "partial_points": True,
                "short_circuit": False,
            },
            token=admin_token,
            expected_status=200,
        )
    print_pass(f"Created temporary problems {THEMIS_CODE} and {CF_CODE}")

    # 1. RBAC & Auth Guards
    for method, path in [
        ("GET", f"/admin/problems/{THEMIS_CODE}/data"),
        ("PUT", f"/admin/problems/{THEMIS_CODE}/data"),
    ]:
        r_guest = http_json(path, method=method, data={} if method == "PUT" else None, expected_status=401)
        assert_sanitized(r_guest, f"guest {method} {path}")
        r_user = http_json(path, method=method, data={} if method == "PUT" else None, token=contestant_token, expected_status=403)
        assert_sanitized(r_user, f"contestant {method} {path}")

    dummy_zip = make_zip({"1.in": "1\n", "1.out": "1\n"})
    post_multipart(f"/admin/problems/{THEMIS_CODE}/data/upload", [], [("zip_file", "d.zip", "application/zip", dummy_zip)], token=None, expected_status=401)
    post_multipart(f"/admin/problems/{THEMIS_CODE}/data/upload", [], [("zip_file", "d.zip", "application/zip", dummy_zip)], token=contestant_token, expected_status=403)
    post_multipart(f"/admin/problems/{THEMIS_CODE}/data/build-zip", [], [("files", "1.in", "text/plain", b"1\n")], token=contestant_token, expected_status=403)
    print_pass("RBAC guards block unauthenticated (401) & contestant (403) on all data endpoints")

    # 2. Zip Slip Traversal Rejection
    evil_zip_dotdot = make_zip({"../evil.txt": "pwn", "TEST01/a.inp": "1\n"})
    r_evil1 = post_multipart(
        f"/admin/problems/{THEMIS_CODE}/data/upload",
        [("format", "auto")],
        [("zip_file", "evil.zip", "application/zip", evil_zip_dotdot)],
        token=admin_token,
        expected_status=400,
    )
    assert_sanitized(r_evil1, "zip slip ../")

    evil_zip_win = make_zip({"C:\\evil.txt": "pwn"})
    r_evil2 = post_multipart(
        f"/admin/problems/{THEMIS_CODE}/data/upload",
        [("format", "auto")],
        [("zip_file", "evil_win.zip", "application/zip", evil_zip_win)],
        token=admin_token,
        expected_status=400,
    )
    assert_sanitized(r_evil2, "zip slip drive prefix")
    print_pass("Zip Slip payloads (../evil.txt, C:\\evil.txt) safely rejected (400 Bad Request)")

    # 3. Themis Format ZIP + Natural Ordering + File I/O Live Judging + OLE
    themis_zip = make_zip({
        "trappingrain/TEST10/trappingrain.INP": "2\n-5 15\n",
        "trappingrain/TEST10/trappingrain.OUT": "10\n",
        "trappingrain/TEST2/trappingrain.INP": "4\n10 20 30 40\n",
        "trappingrain/TEST2/trappingrain.OUT": "100\n",
        "trappingrain/TEST01/trappingrain.INP": "3\n1 2 3\n",
        "trappingrain/TEST01/trappingrain.OUT": "6\n",
    })
    up_themis = post_multipart(
        f"/admin/problems/{THEMIS_CODE}/data/upload",
        [("format", "auto"), ("auto_populate", "true")],
        [("zip_file", "trappingrain.zip", "application/zip", themis_zip)],
        token=admin_token,
        expected_status=200,
    ).get("data", {})

    if up_themis.get("archive_format") != "themis":
        print_fail(f"Expected themis format detection, got {up_themis.get('archive_format')}")
    if up_themis.get("io_method") != "file" or up_themis.get("io_input_file") != "trappingrain.INP" or up_themis.get("io_output_file") != "trappingrain.OUT":
        print_fail(f"Expected auto-populated file I/O (trappingrain.INP/.OUT), got {up_themis}")

    tcs = up_themis.get("testcases", [])
    if len(tcs) != 3:
        print_fail(f"Expected 3 Themis testcases, got {len(tcs)}: {tcs}")
    expected_order = [
        "trappingrain/TEST01/trappingrain.INP",
        "trappingrain/TEST2/trappingrain.INP",
        "trappingrain/TEST10/trappingrain.INP",
    ]
    actual_order = [tc["input_file"] for tc in tcs]
    if actual_order != expected_order:
        print_fail(f"Natural sort failed! Expected {expected_order}, got {actual_order}")

    # Update points cleanly via PUT /data
    tcs[0]["points"] = 30.0
    tcs[1]["points"] = 30.0
    tcs[2]["points"] = 40.0
    saved_themis = http_json(
        f"/admin/problems/{THEMIS_CODE}/data",
        method="PUT",
        data={
            "grader": "standard",
            "io_method": "file",
            "io_input_file": "trappingrain.INP",
            "io_output_file": "trappingrain.OUT",
            "checker": "standard",
            "testcases": tcs,
        },
        token=admin_token,
        expected_status=200,
    ).get("data", {})
    if "io_method: file" not in saved_themis.get("generated_yaml", "") or "trappingrain.INP" not in saved_themis.get("generated_yaml", ""):
        print_fail(f"init.yml YAML missing File I/O fields: {saved_themis.get('generated_yaml')}")
    print_pass("Themis ZIP auto-detected, naturally sorted (TEST01 < TEST2 < TEST10), and configured File I/O + YAML")

    # Judge File I/O AC submission
    themis_ac_cpp = """#include <iostream>
#include <cstdio>
using namespace std;
int main() {
    freopen("trappingrain.INP", "r", stdin);
    freopen("trappingrain.OUT", "w", stdout);
    int n;
    if (!(cin >> n)) return 0;
    long long s = 0, x;
    for (int i = 0; i < n; ++i) { cin >> x; s += x; }
    cout << s << "\\n";
    return 0;
}
"""
    sub_ac = http_json(
        "/submission/submit",
        method="POST",
        data={"problem_code": THEMIS_CODE, "language": "CPP14", "source_code": themis_ac_cpp},
        token=admin_token,
        expected_status=201,
    )
    if sub_ac.get("verdict") != "AC":
        print_fail(f"Expected AC for Themis File I/O submission, got: {sub_ac}")
    print_pass(f"Live judge evaluated File I/O C++14 freopen solution to AC (sub #{sub_ac.get('submission_id')})")

    # Judge File I/O WA submission
    sub_wa = http_json(
        "/submission/submit",
        method="POST",
        data={
            "problem_code": THEMIS_CODE,
            "language": "CPP14",
            "source_code": '#include <cstdio>\nint main(){freopen("trappingrain.INP","r",stdin);freopen("trappingrain.OUT","w",stdout);printf("999\\n");}',
        },
        token=admin_token,
        expected_status=201,
    )
    if sub_wa.get("verdict") != "WA":
        print_fail(f"Expected WA for wrong File I/O solution, got: {sub_wa}")

    # Test Output Limit Length -> OLE
    http_json(
        f"/admin/problems/{THEMIS_CODE}/data",
        method="PUT",
        data={
            "output_limit_length": 256,
        },
        token=admin_token,
        expected_status=200,
    )
    ole_cpp = """#include <cstdio>
int main() {
    freopen("trappingrain.INP", "r", stdin);
    freopen("trappingrain.OUT", "w", stdout);
    for (int i = 0; i < 5000; ++i) printf("0123456789");
    return 0;
}
"""
    sub_ole = http_json(
        "/submission/submit",
        method="POST",
        data={"problem_code": THEMIS_CODE, "language": "CPP14", "source_code": ole_cpp},
        token=admin_token,
        expected_status=201,
    )
    if sub_ole.get("verdict") != "OLE":
        print_fail(f"Expected OLE when exceeding output_limit_length=256 bytes, got: {sub_ole}")
    print_pass("File I/O WA and output_limit_length=256 OLE enforcement verified live")

    # 4. Codeforces / Polygon ZIP (problem.xml + batched subtasks) + Live Judging
    problem_xml = """<?xml version="1.0" encoding="utf-8" standalone="no"?>
<problem revision="1" short-name="cf-sum" url="https://polygon.codeforces.com/p/test">
  <judging cpu-name="Intel Core" cpu-speed="3600" input-file="" output-file="">
    <testset name="tests">
      <time-limit>1000</time-limit>
      <memory-limit>67108864</memory-limit>
      <test-count>3</test-count>
      <input-path-pattern>tests/%02d</input-path-pattern>
      <answer-path-pattern>tests/%02d.a</answer-path-pattern>
      <groups enabled="true">
        <group name="sample" points="20" feedback-policy="complete" points-policy="complete-group"/>
        <group name="main" points="80" feedback-policy="complete" points-policy="complete-group"/>
      </groups>
      <tests>
        <test method="manual" sample="true" group="sample"/>
        <test method="manual" group="main"/>
        <test method="manual" group="main"/>
      </tests>
    </testset>
  </judging>
  <assets>
    <checker name="std::ncmp.cpp" type="testlib">
      <source path="files/check.cpp" type="cpp.g++17"/>
    </checker>
  </assets>
</problem>
"""
    cf_zip = make_zip({
        "problem.xml": problem_xml,
        "files/check.cpp": "// std::ncmp.cpp\n",
        "tests/01": "2 5\n",
        "tests/01.a": "7\n",
        "tests/02": "100 250\n",
        "tests/02.a": "350\n",
        "tests/03": "-10 30\n",
        "tests/03.a": "20\n",
    })
    up_cf = post_multipart(
        f"/admin/problems/{CF_CODE}/data/upload",
        [("format", "auto"), ("auto_populate", "true")],
        [("zip_file", "cf_polygon.zip", "application/zip", cf_zip)],
        token=admin_token,
        expected_status=200,
    ).get("data", {})

    if up_cf.get("archive_format") != "codeforces":
        print_fail(f"Expected codeforces format detection, got {up_cf.get('archive_format')}")
    if "batched:" not in up_cf.get("generated_yaml", ""):
        print_fail(f"Expected batched subtask structure in init.yml: {up_cf.get('generated_yaml')}")
    cf_tcs = up_cf.get("testcases", [])
    case_types = [t["case_type"] for t in cf_tcs]
    if case_types != ["batch_start", "normal", "batch_end", "batch_start", "normal", "normal", "batch_end"]:
        print_fail(f"Unexpected Polygon batch testcase rows: {case_types}")
    print_pass("Codeforces / Polygon ZIP (problem.xml + subtasks + test files) parsed & synthesized YAML cleanly")

    # Live Judge Codeforces AC (full 100 pts)
    cf_ac = http_json(
        "/submission/submit",
        method="POST",
        data={
            "problem_code": CF_CODE,
            "language": "CPP14",
            "source_code": "#include <iostream>\nint main(){long long a,b;if(std::cin>>a>>b)std::cout<<(a+b)<<\"\\n\";}\n",
        },
        token=admin_token,
        expected_status=201,
    )
    if cf_ac.get("verdict") != "AC":
        print_fail(f"Expected AC for Codeforces Polygon submission, got: {cf_ac}")
    cf_detail = http_json(f"/submission/{cf_ac['submission_id']}", token=admin_token, expected_status=200).get("data", {})
    if cf_detail.get("points") != 100.0:
        print_fail(f"Expected 100.0 points across subtasks, got {cf_detail.get('points')}")

    # Partial subtask verification: passes group 1 (sample=20pts), fails group 2 case 1 -> case 2 SC & points=20
    cf_partial = http_json(
        "/submission/submit",
        method="POST",
        data={
            "problem_code": CF_CODE,
            "language": "CPP14",
            "source_code": "#include <iostream>\nint main(){long long a,b;std::cin>>a>>b; if(a==2&&b==5) std::cout<<7; else std::cout<<0; std::cout<<\"\\n\";}\n",
        },
        token=admin_token,
        expected_status=201,
    )
    partial_detail = http_json(f"/submission/{cf_partial['submission_id']}", token=admin_token, expected_status=200).get("data", {})
    partial_verdicts = [tc["verdict"] for tc in partial_detail.get("testcases", [])]
    if partial_detail.get("verdict") != "WA" or partial_detail.get("points") != 20.0 or partial_verdicts != ["AC", "WA", "SC"]:
        print_fail(f"Expected subtask partial=20.0 & verdicts [AC, WA, SC], got pts={partial_detail.get('points')} verdicts={partial_verdicts}")
    print_pass("Live judge evaluated Codeforces solution (AC=100 pts) and subtask partial short-circuit ([AC, WA, SC]=20 pts)")

    # 5. Build-ZIP from loose files + Download + Clear ZIP
    built = post_multipart(
        f"/admin/problems/{CF_CODE}/data/build-zip",
        [("format", "auto"), ("auto_populate", "true")],
        [
            ("files", "1.in", "text/plain", b"10 20\n"),
            ("files", "1.out", "text/plain", b"30\n"),
            ("files", "2.in", "text/plain", b"50 60\n"),
            ("files", "2.out", "text/plain", b"110\n"),
        ],
        token=admin_token,
        expected_status=200,
    ).get("data", {})
    if built.get("zip_filename") != f"{CF_CODE}-data.zip" or len(built.get("testcases", [])) != 2:
        print_fail(f"build-zip mismatch: {built}")

    dl_req = urllib.request.Request(
        f"{API_BASE}/admin/problems/{CF_CODE}/data/download",
        headers={"Authorization": f"Bearer {admin_token}"},
    )
    with urllib.request.urlopen(dl_req) as dl_resp:
        if dl_resp.status != 200 or not dl_resp.read(2).startswith(b"PK"):
            print_fail("Archive download did not return valid ZIP bytes")

    cleared = http_json(
        f"/admin/problems/{CF_CODE}/data",
        method="PUT",
        data={"clear_zip": True, "testcases": []},
        token=admin_token,
        expected_status=200,
    ).get("data", {})
    if cleared.get("zip_filename") != "" or cleared.get("archive_files") != []:
        print_fail(f"clear_zip failed to clean archive metadata: {cleared}")
    print_pass("build-zip, authenticated ZIP download, and clear_zip workflow verified")

    # 6. Check frontend production bundle has Editing Data route & UI labels
    js_bundles = glob.glob(os.path.join(ROOT_DIR, "tyyoj-frontend/dist/assets/*.js"))
    bundle_text = "".join(open(p, "r", encoding="utf-8", errors="ignore").read() for p in js_bundles)
    for needle in ["view_yaml", "/data", "output_limit_length"]:
        if needle not in bundle_text:
            print_fail(f"Frontend production bundle missing '{needle}'")
    print_pass("Frontend production bundle includes Editing Data view, YAML modal, and controls")

    # Cleanup temporary test problems
    for code in (THEMIS_CODE, CF_CODE):
        http_json(f"/admin/problem/{code}", method="DELETE", token=admin_token, expected_status=200)
    print_pass("Cleaned up temporary verification problems")
    print("\nALL TESTCASE ZIP UPLOAD & LIVE JUDGING CHECKS PASSED!")


if __name__ == "__main__":
    main()
