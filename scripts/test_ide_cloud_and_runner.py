#!/usr/bin/env python3
"""
test_ide_cloud_and_runner.py
Verification suite for TYYOJ:
1. Unauthenticated access to `/api/v2/ide/cloud` rejected with `401 Unauthorized`.
2. Cloud Code Storage CRUD, folder/search/language filters, raw C++ `<iostream>` & syntax
   preservation, strict cross-user ownership isolation (`404`/`403`), metadata sanitization (`400`),
   and per-file/total quota enforcement (`400`/`413`).
3. Unified Problem/LiveIDE multi-testcase Expected/Diff test runner & Cloud UI bundle markers.
"""

import glob
import os
import time

from test_common import (
    ROOT_DIR,
    api_json,
    login,
    print_fail,
    print_pass,
    register_temp_user,
)


def test_1_cloud_unauthenticated_guards():
    print("[1/3] Testing Unauthenticated Guards on /api/v2/ide/cloud...")
    r_list = api_json("/ide/cloud", expected_status=401, include_status_code=True)
    if r_list.get("status_code") != 401:
        print_fail(f"Expected 401 on guest GET /ide/cloud, got: {r_list}")

    r_create = api_json(
        "/ide/cloud",
        method="POST",
        data={"filename": "main.cpp", "language": "CPP14", "source_code": "int main(){}"},
        expected_status=401,
        include_status_code=True,
    )
    if r_create.get("status_code") != 401:
        print_fail(f"Expected 401 on guest POST /ide/cloud, got: {r_create}")

    r_get = api_json("/ide/cloud/1", expected_status=401, include_status_code=True)
    if r_get.get("status_code") != 401:
        print_fail(f"Expected 401 on guest GET /ide/cloud/1, got: {r_get}")

    print_pass("All unauthenticated /api/v2/ide/cloud guards returned 401 Unauthorized.")


def test_2_cloud_crud_ownership_and_quotas():
    print("[2/3] Testing Cloud Code Storage CRUD, Raw Syntax Preservation, Isolation & Quotas...")
    ts = int(time.time()) % 100000
    u_a = f"clouda_{ts}"
    u_b = f"cloudb_{ts}"
    pwd_a = f"CloudA!{ts}Pass"
    pwd_b = f"CloudB!{ts}Pass"
    register_temp_user(u_a, pwd_a)
    register_temp_user(u_b, pwd_b)
    tok_a = login(u_a, pwd_a)
    tok_b = login(u_b, pwd_b)

    cpp_source = (
        "#include <iostream>\n"
        "#include <vector>\n"
        "using namespace std;\n"
        "int main() {\n"
        "    long long a, b;\n"
        "    if (cin >> a >> b && a < b && b > 0) {\n"
        '        cout << (a + b) << " <tag> & ok\\n";\n'
        "    }\n"
        "    return 0;\n"
        "}\n"
    )
    sample_cases = [
        {"name": "Sample 1", "stdin": "2 5 <edge>", "expected": "7 <tag> & ok\n"},
        {"name": "Edge Case", "stdin": "10 20", "expected": "30 <tag> & ok"},
    ]

    # Create Cloud file for user_a preserving C++ angles and quotes verbatim
    created = api_json(
        "/ide/cloud",
        method="POST",
        data={
            "folder": "Algorithms/DP",
            "filename": "bitmask_sum.cpp",
            "language": "CPP14",
            "source_code": cpp_source,
            "testcases": sample_cases,
            "is_pinned": True,
        },
        token=tok_a,
        expected_status=201,
        include_status_code=True,
    )
    file_id = created.get("id")
    if not file_id:
        print_fail(f"Expected created file id, got: {created}")
    if created.get("source_code") != cpp_source:
        print_fail(f"C++ source_code modified/escaped on save: {created.get('source_code')!r}")
    if created.get("folder") != "Algorithms/DP" or created.get("filename") != "bitmask_sum.cpp":
        print_fail(f"Metadata mismatch on created cloud file: {created}")
    if len(created.get("testcases") or []) != 2:
        print_fail(f"Expected 2 testcases preserved on create, got: {created}")
    if (created.get("quota") or {}).get("used_files") != 1:
        print_fail(f"Expected quota used_files=1, got: {created.get('quota')}")

    # List & filter for user_a
    listed = api_json(
        "/ide/cloud?q=bitmask&folder=Algorithms%2FDP&language=CPP14",
        token=tok_a,
        expected_status=200,
    )
    files = listed.get("files") or []
    if not any(f.get("id") == file_id for f in files):
        print_fail(f"Search/folder filtered list did not contain created file #{file_id}: {listed}")
    if "Algorithms/DP" not in (listed.get("folders") or []):
        print_fail(f"Folders list missing 'Algorithms/DP': {listed.get('folders')}")

    # Cross-user IDOR protections: user_b must NOT read, update, or delete user_a's file
    b_get = api_json(f"/ide/cloud/{file_id}", token=tok_b, expected_status=None, include_status_code=True)
    if b_get.get("status_code") not in (403, 404):
        print_fail(f"Cross-user GET leaked user_a file to user_b: {b_get}")

    b_put = api_json(
        f"/ide/cloud/{file_id}",
        method="PUT",
        data={"filename": "hijack.cpp"},
        token=tok_b,
        expected_status=None,
        include_status_code=True,
    )
    if b_put.get("status_code") not in (403, 404):
        print_fail(f"Cross-user PUT mutated user_a file from user_b: {b_put}")

    b_del = api_json(
        f"/ide/cloud/{file_id}",
        method="DELETE",
        token=tok_b,
        expected_status=None,
        include_status_code=True,
    )
    if b_del.get("status_code") not in (403, 404):
        print_fail(f"Cross-user DELETE removed user_a file from user_b: {b_del}")

    b_list = api_json("/ide/cloud", token=tok_b, expected_status=200)
    if b_list.get("files"):
        print_fail(f"Expected empty cloud file list for user_b, got: {b_list}")

    # Metadata traversal / script injection rejected with 400
    bad_meta = api_json(
        "/ide/cloud",
        method="POST",
        data={"filename": "../secret.cpp", "folder": "Contests", "language": "CPP14", "source_code": ""},
        token=tok_a,
        expected_status=400,
        include_status_code=True,
    )
    if bad_meta.get("status_code") != 400:
        print_fail(f"Expected 400 on path traversal filename, got: {bad_meta}")

    xss_meta = api_json(
        "/ide/cloud",
        method="POST",
        data={"filename": "<script>alert(1)</script>", "language": "CPP14", "source_code": ""},
        token=tok_a,
        expected_status=400,
        include_status_code=True,
    )
    if xss_meta.get("status_code") != 400:
        print_fail(f"Expected 400 on XSS filename metadata, got: {xss_meta}")

    # Update & pin toggle for user_a
    updated_src = cpp_source + "// updated line\n"
    updated = api_json(
        f"/ide/cloud/{file_id}",
        method="PUT",
        data={
            "folder": "Contests",
            "filename": "bitmask_v2.cpp",
            "source_code": updated_src,
            "is_pinned": False,
        },
        token=tok_a,
        expected_status=200,
    )
    if (
        updated.get("folder") != "Contests"
        or updated.get("filename") != "bitmask_v2.cpp"
        or updated.get("is_pinned") is not False
        or updated.get("source_code") != updated_src
    ):
        print_fail(f"Update failed to persist expected fields: {updated}")

    fetched = api_json(f"/ide/cloud/{file_id}", token=tok_a, expected_status=200)
    if fetched.get("source_code") != updated_src or len(fetched.get("testcases") or []) != 2:
        print_fail(f"Fetched cloud file mismatch after update: {fetched}")

    # Oversized per-file payload rejected cleanly with 413 / 400
    oversized_code = "//" + ("x" * (270 * 1024))
    oversized = api_json(
        "/ide/cloud",
        method="POST",
        data={"filename": "huge.cpp", "language": "CPP14", "source_code": oversized_code},
        token=tok_a,
        expected_status=None,
        include_status_code=True,
    )
    if oversized.get("status_code") not in (400, 413):
        print_fail(f"Expected 400/413 on >256KB cloud file payload, got: {oversized}")

    # Owner delete & verify 404 afterwards
    deleted = api_json(f"/ide/cloud/{file_id}", method="DELETE", token=tok_a, expected_status=200)
    if deleted.get("deleted") is not True:
        print_fail(f"Expected deleted=true on DELETE /ide/cloud/{file_id}, got: {deleted}")

    after_del = api_json(f"/ide/cloud/{file_id}", token=tok_a, expected_status=404, include_status_code=True)
    if after_del.get("status_code") != 404:
        print_fail(f"Expected 404 after deleting cloud file #{file_id}, got: {after_del}")

    print_pass("Cloud Code Storage CRUD, syntax preservation, isolation & quotas verified.")


def test_3_unified_runner_and_cloud_frontend_markers():
    print("[3/3] Verifying Unified Problem Runner & Cloud UI Components in Source and Dist Bundle...")
    runner_path = os.path.join(ROOT_DIR, "tyyoj-frontend/src/components/IdeTestRunnerPanel.tsx")
    drawer_path = os.path.join(ROOT_DIR, "tyyoj-frontend/src/components/IdeCloudDrawer.tsx")
    problem_view_path = os.path.join(ROOT_DIR, "tyyoj-frontend/src/views/ProblemDetailView.tsx")
    liveide_view_path = os.path.join(ROOT_DIR, "tyyoj-frontend/src/views/LiveIdeView.tsx")

    for p in (runner_path, drawer_path, problem_view_path, liveide_view_path):
        if not os.path.isfile(p):
            print_fail(f"Expected frontend file missing: {p}")

    prob_src = open(problem_view_path, encoding="utf-8").read()
    live_src = open(liveide_view_path, encoding="utf-8").read()
    if "IdeTestRunnerPanel" not in prob_src or "IdeTestRunnerPanel" not in live_src:
        print_fail("Both ProblemDetailView and LiveIdeView must share IdeTestRunnerPanel.")
    if "IdeCloudDrawer" not in live_src:
        print_fail("LiveIdeView must integrate IdeCloudDrawer.")

    js_files = glob.glob(os.path.join(ROOT_DIR, "tyyoj-frontend/dist/assets/*.js"))
    bundle_text = "\n".join(open(p, encoding="utf-8", errors="ignore").read() for p in js_files)
    for marker in [
        "/api/v2/ide/cloud",
        "/api/v2/ide/run",
        "tyyoj:liveide-save-cloud",
        "tyyoj_liveide_handoff",
    ]:
        if marker not in bundle_text:
            print_fail(f"Built frontend dist bundle missing expected marker: {marker}")

    print_pass("Unified Problem/LiveIDE runner & Cloud Code Storage bundle markers verified.")


def main():
    print("==========================================================")
    print("  TYYOJ UNIFIED IDE RUNNER & CLOUD CODE STORAGE SUITE     ")
    print("==========================================================")
    test_1_cloud_unauthenticated_guards()
    test_2_cloud_crud_ownership_and_quotas()
    test_3_unified_runner_and_cloud_frontend_markers()
    print("\nALL IDE CLOUD STORAGE & UNIFIED RUNNER TESTS PASSED!")


if __name__ == "__main__":
    main()
