#!/usr/bin/env python3
"""
TYYOJ Routes, Profile Parity, Role-Based Judge Telemetry & Bilingual Verification Suite
Verifies:
1. /submissions and /status routes are served.
2. /api/v2/status strictly redacts internal telemetry for guests and non-admins.
3. /api/v2/status exposes full telemetry to authenticated admins.
4. /api/v2/user/:username returns public profile, stats, rating_brackets, solved problems, and omits private data.
5. Translation dictionaries (vi and en) are 100% complete with zero missing keys.
6. AI_REQUIREMENTS.md is strictly ignored and untracked across all 9 repositories.
"""
import json
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

from test_common import BASE_URL, ROOT_DIR, request_json_tuple as request

print("=== VERIFYING ROUTES, USER PROFILE, JUDGE STATUS & BILINGUAL PARITY ===")

# 1. Verify frontend routes return HTTP 200 (HTML)
for path in ["/submissions", "/status", "/user/admin"]:
    req = urllib.request.Request(f"{BASE_URL}{path}")
    with urllib.request.urlopen(req) as resp:
        assert resp.status == 200, f"Route {path} failed: status {resp.status}"
        html = resp.read().decode("utf-8")
        assert "<html" in html.lower(), f"Route {path} did not return HTML"
print("✓ 1. Frontend routes (/submissions, /status, /user/admin) successfully verified.")

# 2. Verify unauthenticated /api/v2/status has strict role-based redaction
for status_endpoint in ["/api/v2/status", "/api/status"]:
    code, res = request("GET", status_endpoint)
    assert code == 200, f"{status_endpoint} unauthenticated failed: {code} {res}"
    assert res.get("status") == "success", f"Status not success: {res}"
    judges = res.get("data", [])
    assert len(judges) > 0, f"No judge servers returned by {status_endpoint}"

    sensitive_keys = ["ping_ms", "load", "storage_roots", "grading_slots", "auth_key", "is_blocked", "description", "start_time"]
    for j in judges:
        assert "name" in j, "Judge missing name"
        assert "online" in j, "Judge missing online status"
        assert "languages" in j, "Judge missing languages"
        for sk in sensitive_keys:
            assert sk not in j, f"LEAKED SENSITIVE KEY {sk} in unauthenticated {status_endpoint}: {j}"

    res_str = json.dumps(res)
    assert "/var/" not in res_str, f"Leaked filesystem path /var/ in {status_endpoint}"
    assert "judge-secret" not in res_str, f"Leaked auth key in {status_endpoint}"
print("✓ 2. Unauthenticated /api/v2/status role-based redaction strictly verified (0 leaked internals).")

# 3. Authenticate as admin and verify admin telemetry on /api/v2/status
code, auth_res = request("POST", "/api/v2/auth/login", {"username": "admin", "password": "admin"})
assert code == 200, f"Admin login failed: {code} {auth_res}"
admin_token = auth_res.get("token")
assert admin_token, "No token returned for admin"

code, admin_status_res = request("GET", "/api/v2/status", token=admin_token)
assert code == 200, f"Admin status failed: {code} {admin_status_res}"
admin_judges = admin_status_res.get("data", [])
assert len(admin_judges) > 0, "No judges returned for admin"
primary_judge = admin_judges[0]

admin_keys = ["name", "online", "languages", "ping_ms", "load", "storage_roots", "grading_slots"]
for ak in admin_keys:
    assert ak in primary_judge, f"Missing expected admin telemetry field {ak} in admin view: {primary_judge}"
print("✓ 3. Authenticated admin telemetry on /api/v2/status verified.")

# 4. Verify /api/v2/user/:username public profile
code, profile_res = request("GET", "/api/v2/user/admin")
assert code == 200, f"User profile failed: {code} {profile_res}"
assert profile_res.get("status") == "success", "Profile status not success"
pdata = profile_res.get("data", {})

required_public_fields = [
    "username", "display_rank", "rating", "points", "performance_points",
    "problem_count", "about", "organizations", "badges", "rating_history",
    "solved_problems", "submissions", "rating_brackets"
]
for rf in required_public_fields:
    assert rf in pdata, f"Missing public profile field {rf}: {pdata}"

expected_brackets = [
    "<1000", "1000-1199", "1200-1399", "1400-1599",
    "1600-1899", "1900-2099", "2100-2399", "2400+"
]
rating_brackets = pdata.get("rating_brackets")
assert isinstance(rating_brackets, dict), f"rating_brackets must be a dict, got {type(rating_brackets).__name__}: {rating_brackets}"
for bracket in expected_brackets:
    assert bracket in rating_brackets, f"Missing canonical rating bracket '{bracket}' in rating_brackets: {rating_brackets}"
    bval = rating_brackets[bracket]
    assert isinstance(bval, int) and not isinstance(bval, bool) and bval >= 0, (
        f"Invalid count for rating bracket '{bracket}': {bval!r}"
    )

forbidden_private_fields = ["email", "password", "password_hash", "user_notes", "two_factor_secret", "token", "ip"]
for ff in forbidden_private_fields:
    assert ff not in pdata, f"LEAKED PRIVATE FIELD {ff} in public profile: {pdata}"

# 4b. Verify nonexistent user returns 404
code_404, res_404 = request("GET", "/api/v2/user/nonexistent_user_xyz999")
assert code_404 == 404, f"Expected 404 for nonexistent user, got {code_404}"
print("✓ 4. Public profile /api/v2/user/:username verified (complete fields, 8 rating_brackets, 0 private leaks, 404 on invalid).")

# 5. Verify bilingual dictionary completeness (vi and en)
i18n_path = Path(ROOT_DIR) / "tyyoj-frontend/src/context/I18nContext.tsx"
assert i18n_path.exists(), "I18nContext.tsx missing"
i18n_content = i18n_path.read_text(encoding="utf-8")

vi_match = re.search(r'vi:\s*\{([^}]+(?:\{[^}]+\}[^}]+)*)\},\s*en:', i18n_content, re.DOTALL)
en_match = re.search(r'en:\s*\{([^}]+(?:\{[^}]+\}[^}]+)*)\}\s*,?\s*\};', i18n_content, re.DOTALL)
assert vi_match, "Could not extract vi translation dictionary"
assert en_match, "Could not extract en translation dictionary"

vi_keys = set(re.findall(r"'([^']+)':", vi_match.group(1)))
en_keys = set(re.findall(r"'([^']+)':", en_match.group(1)))

assert len(vi_keys) >= 40, f"vi translation dictionary has too few keys: {len(vi_keys)}"
assert len(en_keys) >= 40, f"en translation dictionary has too few keys: {len(en_keys)}"

missing_in_en = vi_keys - en_keys
missing_in_vi = en_keys - vi_keys
assert not missing_in_en, f"Keys missing in en translations: {missing_in_en}"
assert not missing_in_vi, f"Keys missing in vi translations: {missing_in_vi}"
print(f"✓ 5. Bilingual dictionaries verified: {len(vi_keys)} identical keys with 0 missing keys.")

# 6. Verify .gitignore and git tracking across all 9 repositories
repos = [
    "tyyoj", "tyyoj-docs", "tyyoj-shared", "tyyoj-backend",
    "tyyoj-judge", "tyyoj-realtime", "tyyoj-frontend", "tyyoj-media", "tyyoj-infra"
]
for repo in repos:
    repo_dir = Path(ROOT_DIR) / repo
    gitignore_file = repo_dir / ".gitignore"
    assert gitignore_file.exists(), f".gitignore missing in {repo}"
    gi_text = gitignore_file.read_text(encoding="utf-8")
    assert "AI_REQUIREMENTS.md" in gi_text, f"AI_REQUIREMENTS.md missing from {repo}/.gitignore"

    # Verify file is on disk
    req_file = repo_dir / "AI_REQUIREMENTS.md"
    assert req_file.exists(), f"AI_REQUIREMENTS.md missing from disk in {repo}"

    # Verify file is not tracked by git
    res = subprocess.run(["git", "ls-files", "AI_REQUIREMENTS.md"], cwd=repo_dir, capture_output=True, text=True)
    assert res.stdout.strip() == "", f"AI_REQUIREMENTS.md is still tracked in {repo}: {res.stdout}"
print("✓ 6. .gitignore and untracked status of AI_REQUIREMENTS.md verified across all 9 repositories.")

# 7. Verify zero manual Refresh buttons remain & React Query automatic sync is wired
frontend_src = Path(ROOT_DIR) / "tyyoj-frontend/src"
for tsx_file in list((frontend_src / "views").glob("*.tsx")) + list((frontend_src / "components").glob("*.tsx")):
    content = tsx_file.read_text(encoding="utf-8")
    for btn_match in re.finditer(r"<button\b[^>]*>.*?</button>", content, re.DOTALL):
        btn_html = btn_match.group(0)
        assert not re.search(r">\s*(Refresh|Refreshing\.\.\.|Làm mới)\s*<", btn_html), (
            f"Found forbidden manual Refresh button in {tsx_file}: {btn_html}"
        )

for sync_file in ["JudgeStatusView.tsx", "SubmissionsView.tsx", "ContestsView.tsx", "AdminView.tsx"]:
    text = (frontend_src / "views" / sync_file).read_text(encoding="utf-8")
    assert "useQuery" in text, f"{sync_file} missing React Query useQuery automatic sync"
    assert "refetchIntervalInBackground: false" in text, f"{sync_file} must pause background polling when tab is hidden"
    assert "refetchOnWindowFocus: true" in text and "refetchOnReconnect: true" in text, (
        f"{sync_file} missing focus/reconnect sync configuration"
    )

dist_assets = list((Path(ROOT_DIR) / "tyyoj-frontend/dist/assets").glob("*.js"))
assert len(dist_assets) > 0, "Built frontend dist/assets JS bundle missing"
bundle_text = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in dist_assets)
assert "Refreshing..." not in bundle_text, "Stale 'Refreshing...' manual button label found in built bundle"
print("✓ 7. Zero manual Refresh buttons & automatic React Query sync verified in source and built dist bundle.")

# 8. Verify zero web/infra tech mentions or comparative disclaimers in UI copy & compiled non-vendor JS
forbidden_tech_re = re.compile(
    r"\b(Podman|Axum|PostgreSQL|Postgres|SQLx|Redis|Socket\.IO|WebSocket|Tailwind|CodeMirror|KaTeX|CDN|Nginx|Docker|cgroup|ptrace|seccomp|Mathoid|RabbitMQ|WebP)\b"
)
forbidden_disclaimer_re = re.compile(
    r"không sử dụng cơ chế|không dùng .*(mà|thay vào đó)|thay vì dùng|we don't use|zero external CDN",
    re.IGNORECASE,
)
for label, dict_blob in [("vi", vi_match.group(1)), ("en", en_match.group(1))]:
    val_strings = re.findall(r":\s*'((?:\\'|[^'])*)'", dict_blob)
    for vs in val_strings:
        m = forbidden_tech_re.search(vs)
        assert not m, f"Forbidden tech-stack mention '{m.group(0)}' in i18n ({label}): {vs!r}"
        d = forbidden_disclaimer_re.search(vs)
        assert not d, f"Forbidden comparative disclaimer '{d.group(0)}' in i18n ({label}): {vs!r}"

for js_path in dist_assets:
    if any(tok in js_path.name for tok in ("vendor", "codemirror-", "katex-")):
        continue
    js_txt = js_path.read_text(encoding="utf-8", errors="ignore")
    m = forbidden_tech_re.search(js_txt)
    assert not m, f"Forbidden tech-stack string '{m.group(0)}' in built bundle {js_path.name}"
    d = forbidden_disclaimer_re.search(js_txt)
    assert not d, f"Forbidden comparative disclaimer '{d.group(0)}' in built bundle {js_path.name}"
print("✓ 8. Zero web/infra tech mentions and comparative disclaimers verified in UI dictionaries & compiled bundle.")

assert "/contest/:key/problem/:code" in (frontend_src / "App.tsx").read_text(encoding="utf-8"), (
    "App.tsx missing /contest/:key/problem/:code route"
)
print("✓ 9. Contest problem route parity verified in frontend.")

# 10. Verify static promotional feature cards and admin telemetry banner remain removed
removed_promo_strings = [
    "Máy chấm tự động siêu tốc",
    "Cập nhật thời gian thực",
    "Hiển thị công thức toán học và biểu đồ hình học",
    "6 Hệ Thức Chấm Thi",
    "Đóng Băng Bảng Xếp Hạng",
    "Thuật Toán Elo MMR",
    "Thi Ảo & Theo Dõi",
    "Lớp Học & Đội Tuyển",
    "Kỳ Thi Nội Bộ Nhóm",
    "Kho Đề Dùng Chung",
    "Lời Giải Chi Tiết",
    "Tổng Kết Kỳ Thi",
    "Thông Báo Kỳ Thi",
    "Thông số kỹ thuật (Chỉ Quản trị viên)",
    "Đang hiển thị thông số quản trị viên.",
]
for promo in removed_promo_strings:
    assert promo not in bundle_text, f"Removed promotional/telemetry copy '{promo}' leaked back into built dist bundle!"
    assert promo not in i18n_content, f"Removed promotional/telemetry copy '{promo}' still present in I18nContext.tsx!"
print("✓ 10. Removed promotional feature cards & admin telemetry banner verified absent from source & dist bundle.")

print("\nSUCCESS: All routes, profile, status redaction, auto-sync, bilingual & gitignore requirements verified!")
