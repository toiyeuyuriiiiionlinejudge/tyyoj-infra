#!/usr/bin/env python3
"""
gh_audit_report.py
Comprehensive GitHub history, Actions workflow telemetry, Check Run annotation,
error/warning extraction, and repository health auditor across all 9 TYYOJ repositories.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
import re
import subprocess
import sys
import threading
from typing import Any

DEFAULT_OWNER = "toiyeuyuriiiiionlinejudge"
REPOS = [
    "tyyoj",
    "tyyoj-docs",
    "tyyoj-shared",
    "tyyoj-backend",
    "tyyoj-judge",
    "tyyoj-realtime",
    "tyyoj-frontend",
    "tyyoj-media",
    "tyyoj-infra",
]

TS_PREFIX_RE = re.compile(r"^(?:[^\t]+\t[^\t]+\t)?\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z\s*")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")
HEX_OR_RUN_RE = re.compile(r"\b[0-9a-f]{40}\b")


def run_cmd(cmd: list[str], cwd: str | None = None, timeout: int = 60) -> tuple[int, str, str]:
    proc = subprocess.run(
        cmd,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=timeout,
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def gh_json(args: list[str], timeout: int = 45) -> tuple[int, Any, str]:
    rc, out, err = run_cmd(["gh", *args], timeout=timeout)
    if rc != 0:
        return rc, None, err.strip() or out.strip()
    if not out.strip():
        return 0, None, ""
    try:
        return 0, json.loads(out), ""
    except json.JSONDecodeError as exc:
        return 1, None, f"JSON parse error: {exc}"


def normalize_message(msg: str) -> str:
    cleaned = ANSI_RE.sub("", msg)
    cleaned = TS_PREFIX_RE.sub("", cleaned).strip()
    cleaned = re.sub(r"^##\[(error|warning)\]", "", cleaned).strip()
    cleaned = re.sub(r"^Error:\s+", "", cleaned).strip()
    cleaned = HEX_OR_RUN_RE.sub("<sha>", cleaned)
    cleaned = re.sub(r"/_temp/[0-9a-f-]+/", "/_temp/<id>/", cleaned)
    cleaned = re.sub(r"--ram=\d+", "--ram=<MB>", cleaned)
    cleaned = re.sub(r"/network/updates/\d+", "/network/updates/<id>", cleaned)
    cleaned = re.sub(r"\(node:\d+\)", "(node:<pid>)", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned[:260]


def normalize_workflow_name(wf: str) -> str:
    if " - Update #" in wf:
        base = re.sub(r"\s*-\s*Update\s*#\d+$", "", wf).strip()
        return f"Dependabot ({base})"
    return wf


def classify_error(text: str) -> str:
    low = text.lower()
    if "resource not accessible by integration" in low or "permission" in low:
        return "workflow/permission"
    if "advanced security must be enabled" in low or "codeql" in low or "sarif" in low:
        return "workflow/codeql-ghas"
    if "dependabot encountered an error" in low or "write access to the repository" in low:
        return "dependabot/config"
    if "clippy" in low or "eslint" in low or "tsc" in low or "ts(" in low:
        return "lint/static-analysis"
    if "error[e" in low or "cargo" in low or "compile" in low or "vite" in low:
        return "build/compile"
    if "test" in low or "assert" in low or "exit code" in low:
        return "test/failure"
    if "podman" in low or "docker" in low or "container" in low:
        return "container/runtime"
    return "workflow/error"


def classify_warning(text: str) -> tuple[str, str]:
    low = text.lower()
    if "node.js 20 is deprecated" in low or "node.js 16" in low or "set-output" in low:
        return (
            "deprecation/node-runtime",
            "Nâng cấp Action lên phiên bản hỗ trợ Node 24+ (ví dụ actions/checkout@v5+, actions/stale@v10+, github/codeql-action@v4).",
        )
    if "codeql action v3 will be deprecated" in low or "codeql-action" in low:
        return (
            "deprecation/action-version",
            "Cập nhật `github/codeql-action/init` và `github/codeql-action/analyze` từ `@v3` lên `@v4` trong `.github/workflows/codeql.yml`.",
        )
    if "advanced security must be enabled" in low:
        return (
            "workflow/codeql-ghas",
            "Bật GitHub Advanced Security trong Repository/Org Settings (nếu dùng gói hỗ trợ cho private repo) hoặc giới hạn CodeQL.",
        )
    if "punycode" in low or "url.parse" in low or "deprecationwarning" in low:
        return (
            "deprecation/nodejs-api",
            "Cập nhật phiên bản GitHub Action (`actions/stale` mới hơn) để loại bỏ lời gọi `punycode` / `url.parse()` đã lỗi thời.",
        )
    if "clippy" in low or "warning:" in low or "deprecated" in low:
        return (
            "compiler/tool-warning",
            "Xử lý cảnh báo biên dịch / linter để duy trì chính sách zero-warning.",
        )
    return ("workflow/warning", "Kiểm tra lại bước workflow phát sinh cảnh báo.")


@dataclass
class IssueBucket:
    repo: str
    workflow: str
    job: str
    category: str
    normalized: str
    sample_raw: str
    count: int = 0
    first_seen: str = ""
    last_seen: str = ""
    sample_url: str = ""
    recommendation: str = ""
    active: bool = False

    def add(self, raw: str, ts: str, url: str, is_active: bool) -> None:
        self.count += 1
        if not self.first_seen or ts < self.first_seen:
            self.first_seen = ts
        if not self.last_seen or ts >= self.last_seen:
            self.last_seen = ts
            self.sample_url = url
            self.sample_raw = raw[:300]
        if is_active:
            self.active = True


@dataclass
class RepoAudit:
    name: str
    default_branch: str = "main"
    is_private: bool = True
    commit_count: int = 0
    latest_sha: str = ""
    latest_date: str = ""
    latest_msg: str = ""
    dirty_count: int = 0
    ahead: int = 0
    behind: int = 0
    sync_note: str = ""
    total_runs: int = 0
    success_runs: int = 0
    failure_runs: int = 0
    cancelled_runs: int = 0
    timed_out_runs: int = 0
    skipped_runs: int = 0
    other_runs: int = 0
    latest_by_workflow: dict[str, dict[str, str]] = field(default_factory=dict)
    open_issues: int = 0
    open_prs: int = 0
    dependabot_alerts: str = "N/A"
    code_scanning_alerts: str = "N/A"
    secret_scanning_alerts: str = "N/A"
    errors: dict[tuple[str, str, str], IssueBucket] = field(default_factory=dict)
    warnings: dict[tuple[str, str, str], IssueBucket] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)


def inspect_local_git(repo_dir: str, audit: RepoAudit) -> None:
    if not os.path.isdir(os.path.join(repo_dir, ".git")):
        audit.sync_note = "Missing local .git"
        return
    rc, branch, _ = run_cmd(["git", "-C", repo_dir, "branch", "--show-current"])
    if rc == 0 and branch.strip():
        audit.default_branch = branch.strip()
    rc, cnt, _ = run_cmd(["git", "-C", repo_dir, "rev-list", "--count", "HEAD"])
    if rc == 0 and cnt.strip().isdigit():
        audit.commit_count = int(cnt.strip())
    rc, log_line, _ = run_cmd(["git", "-C", repo_dir, "log", "-1", "--format=%h\t%ci\t%s"])
    if rc == 0 and "\t" in log_line:
        sha, dt, msg = log_line.rstrip("\n").split("\t", 2)
        audit.latest_sha = sha
        audit.latest_date = dt
        audit.latest_msg = msg
    rc, st, _ = run_cmd(["git", "-C", repo_dir, "status", "--porcelain"])
    if rc == 0:
        audit.dirty_count = len([ln for ln in st.splitlines() if ln.strip()])
    rc, lr, _ = run_cmd(["git", "-C", repo_dir, "rev-list", "--left-right", "--count", "HEAD...@{u}"])
    if rc == 0 and len(lr.strip().split()) == 2:
        a, b = lr.strip().split()
        audit.ahead, audit.behind = int(a), int(b)
        if audit.ahead == 0 and audit.behind == 0 and audit.dirty_count == 0:
            audit.sync_note = "Đồng bộ hoàn toàn với `origin`"
        else:
            audit.sync_note = f"dirty={audit.dirty_count}, ahead={audit.ahead}, behind={audit.behind}"
    else:
        audit.sync_note = f"dirty={audit.dirty_count} (no upstream ref)"


def query_security_count(owner: str, repo: str, endpoint: str) -> str:
    rc, data, err = gh_json(["api", f"repos/{owner}/{repo}/{endpoint}?state=open&per_page=100"])
    if rc != 0:
        if any(code in err for code in ("403", "404", "disabled", "Advanced Security", "Must be")):
            return "N/A - disabled/no scope"
        return f"N/A ({err[:48]})"
    if isinstance(data, list):
        return str(len(data))
    return "0"


def record_error(
    audit: RepoAudit,
    workflow: str,
    job: str,
    raw_msg: str,
    ts: str,
    url: str,
    is_active: bool,
) -> None:
    norm = normalize_message(raw_msg)
    if not norm:
        return
    key = (workflow, job, norm)
    with audit.lock:
        bucket = audit.errors.get(key)
        if not bucket:
            bucket = IssueBucket(
                repo=audit.name,
                workflow=workflow,
                job=job,
                category=classify_error(norm),
                normalized=norm,
                sample_raw=raw_msg.strip(),
            )
            audit.errors[key] = bucket
        bucket.add(raw_msg, ts, url, is_active)


def record_warning(
    audit: RepoAudit,
    workflow: str,
    job: str,
    raw_msg: str,
    ts: str,
    url: str,
    is_active: bool,
) -> None:
    norm = normalize_message(raw_msg)
    if not norm:
        return
    cat, rec = classify_warning(norm)
    key = (workflow, job, norm)
    with audit.lock:
        bucket = audit.warnings.get(key)
        if not bucket:
            bucket = IssueBucket(
                repo=audit.name,
                workflow=workflow,
                job=job,
                category=cat,
                normalized=norm,
                sample_raw=raw_msg.strip(),
                recommendation=rec,
            )
            audit.warnings[key] = bucket
        bucket.add(raw_msg, ts, url, is_active)


def fetch_all_runs(owner: str, repo: str, max_runs: int) -> list[dict[str, Any]]:
    runs: list[dict[str, Any]] = []
    page = 1
    while len(runs) < max_runs:
        rc, payload, _ = gh_json(
            ["api", f"repos/{owner}/{repo}/actions/runs?per_page=100&page={page}"],
            timeout=45,
        )
        if rc != 0 or not isinstance(payload, dict):
            break
        batch = payload.get("workflow_runs") or []
        if not batch:
            break
        runs.extend(batch)
        if len(batch) < 100 or len(runs) >= int(payload.get("total_count") or 0):
            break
        page += 1
    return runs[:max_runs]


def inspect_single_run(
    owner: str,
    audit: RepoAudit,
    run: dict[str, Any],
    is_latest_wf: bool,
    fetch_failed_log: bool,
) -> None:
    rid = int(run["id"])
    wf = normalize_workflow_name(str(run.get("name") or "Workflow"))
    ts = str(run.get("created_at") or "")
    url = str(run.get("html_url") or "")
    concl = str(run.get("conclusion") or "").lower()
    is_active_failure = is_latest_wf and concl == "failure"

    rc_jobs, job_info, _ = gh_json(
        ["api", f"repos/{owner}/{audit.name}/actions/runs/{rid}/jobs?per_page=50"]
    )
    jobs = (job_info or {}).get("jobs", []) if rc_jobs == 0 and isinstance(job_info, dict) else []

    got_failure_ann = False
    for job in jobs:
        job_id = job.get("id")
        job_name = str(job.get("name") or "job")
        if not job_id:
            continue
        rc_ann, anns, _ = gh_json(
            ["api", f"repos/{owner}/{audit.name}/check-runs/{job_id}/annotations?per_page=50"]
        )
        if rc_ann == 0 and isinstance(anns, list):
            for ann in anns:
                lvl = str(ann.get("annotation_level") or "").lower()
                msg = str(ann.get("message") or "").strip()
                if not msg:
                    continue
                if lvl in ("failure", "error"):
                    got_failure_ann = True
                    record_error(audit, wf, job_name, msg, ts, url, is_active_failure)
                elif lvl == "warning":
                    record_warning(audit, wf, job_name, msg, ts, url, is_latest_wf)

    if concl == "failure" and (fetch_failed_log or not got_failure_ann):
        rc_log, log_out, _ = run_cmd(
            ["gh", "run", "view", str(rid), "-R", f"{owner}/{audit.name}", "--log-failed"],
            timeout=45,
        )
        if rc_log == 0 and log_out:
            err_lines = []
            warn_lines = []
            for line in log_out.splitlines():
                clean_line = ANSI_RE.sub("", line)
                if "##[error]" in clean_line or re.search(r"\berror\[E\d+\]|\bfatal error:", clean_line, re.I):
                    err_lines.append(clean_line)
                elif "##[warning]" in clean_line or "DeprecationWarning" in clean_line:
                    warn_lines.append(clean_line)

            if not got_failure_ann:
                for el in err_lines[:6]:
                    record_error(audit, wf, "failed-step", el, ts, url, is_active_failure)
                if not err_lines:
                    failed_steps = [
                        str(step.get("name"))
                        for job in jobs
                        for step in (job.get("steps") or [])
                        if str(step.get("conclusion") or "").lower() == "failure"
                    ]
                    fallback_msg = (
                        f"Job step failed without annotation: {', '.join(failed_steps)}"
                        if failed_steps
                        else "Workflow job concluded with failure"
                    )
                    record_error(audit, wf, jobs[0].get("name", "job") if jobs else "job", fallback_msg, ts, url, is_active_failure)

            for wl in warn_lines[:6]:
                if "DeprecationWarning" in wl:
                    record_warning(audit, wf, wf, wl, ts, url, is_latest_wf)


def audit_single_repo(owner: str, workspace: str, repo: str, max_runs: int) -> RepoAudit:
    print(f"[audit] Inspecting {owner}/{repo}...", file=sys.stderr, flush=True)
    audit = RepoAudit(name=repo)
    inspect_local_git(os.path.join(workspace, repo), audit)

    rc, meta, _ = gh_json(["repo", "view", f"{owner}/{repo}", "--json", "defaultBranchRef,isPrivate"])
    if rc == 0 and isinstance(meta, dict):
        audit.is_private = bool(meta.get("isPrivate", True))
        dbr = meta.get("defaultBranchRef") or {}
        if isinstance(dbr, dict) and dbr.get("name"):
            audit.default_branch = dbr["name"]

    rc, issues_data, _ = gh_json(
        ["issue", "list", "-R", f"{owner}/{repo}", "--state", "open", "--limit", "100", "--json", "number"]
    )
    if rc == 0 and isinstance(issues_data, list):
        audit.open_issues = len(issues_data)

    rc, prs_data, _ = gh_json(
        ["pr", "list", "-R", f"{owner}/{repo}", "--state", "open", "--limit", "100", "--json", "number"]
    )
    if rc == 0 and isinstance(prs_data, list):
        audit.open_prs = len(prs_data)

    audit.dependabot_alerts = query_security_count(owner, repo, "dependabot/alerts")
    audit.code_scanning_alerts = query_security_count(owner, repo, "code-scanning/alerts")
    audit.secret_scanning_alerts = query_security_count(owner, repo, "secret-scanning/alerts")

    runs = fetch_all_runs(owner, repo, max_runs)
    audit.total_runs = len(runs)

    latest_run_id_per_wf: dict[str, int] = {}
    failed_count_per_wf: dict[str, int] = {}
    to_inspect: list[tuple[dict[str, Any], bool, bool]] = []
    seen_ids: set[int] = set()

    for run in runs:
        wf = normalize_workflow_name(str(run.get("name") or "Workflow"))
        concl = str(run.get("conclusion") or run.get("status") or "unknown").lower()
        rid = int(run["id"])

        is_latest_wf = wf not in audit.latest_by_workflow
        if is_latest_wf:
            audit.latest_by_workflow[wf] = {
                "conclusion": concl,
                "createdAt": str(run.get("created_at") or ""),
                "url": str(run.get("html_url") or ""),
                "headSha": str(run.get("head_sha") or "")[:7],
            }
            latest_run_id_per_wf[wf] = rid

        if concl == "success":
            audit.success_runs += 1
        elif concl == "failure":
            audit.failure_runs += 1
        elif concl == "cancelled":
            audit.cancelled_runs += 1
        elif concl == "timed_out":
            audit.timed_out_runs += 1
        elif concl == "skipped":
            audit.skipped_runs += 1
        else:
            audit.other_runs += 1

        if (concl == "failure" or is_latest_wf) and rid not in seen_ids:
            seen_ids.add(rid)
            fetch_log = False
            if concl == "failure":
                fc = failed_count_per_wf.get(wf, 0) + 1
                failed_count_per_wf[wf] = fc
                fetch_log = fc <= 2
            to_inspect.append((run, is_latest_wf, fetch_log))

    with ThreadPoolExecutor(max_workers=8) as job_pool:
        futs = [
            job_pool.submit(inspect_single_run, owner, audit, run, is_latest, fetch_log)
            for run, is_latest, fetch_log in to_inspect
        ]
        for fut in as_completed(futs):
            fut.result()

    return audit


def render_markdown_report(audits: list[RepoAudit], owner: str) -> str:
    now_str = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    lines: list[str] = []
    lines.append(f"# Báo Cáo Kiểm Toán Toàn Diện 9 Kho Mã Nguồn TYYOJ (`{owner}`)")
    lines.append("")
    lines.append(f"- **Thời điểm tạo:** `{now_str}`")
    lines.append(f"- **Phạm vi:** {len(audits)} kho mã nguồn (`{', '.join(a.name for a in audits)}`)")
    lines.append("")

    # 1. Executive Summary Table
    lines.append("## 1. Bảng Tóm Tắt Điều Hành (Executive Summary)")
    lines.append("")
    lines.append("| Kho mã nguồn | Commits | Tổng CI Runs | Pass | Fail | Cancelled/Skip | Tỉ lệ Pass | Lỗi (duy nhất / tổng) | Cảnh báo (duy nhất / tổng) | Issues / PRs mở | Security Alerts (Dep / Code / Secret) |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|")

    tot_commits = tot_runs = tot_pass = tot_fail = tot_other = tot_err_u = tot_err_c = tot_warn_u = tot_warn_c = tot_iss = tot_prs = 0
    for a in audits:
        rate = f"{(a.success_runs / a.total_runs * 100):.1f}%" if a.total_runs > 0 else "N/A"
        other = a.cancelled_runs + a.timed_out_runs + a.skipped_runs + a.other_runs
        err_u = len(a.errors)
        err_c = sum(b.count for b in a.errors.values())
        warn_u = len(a.warnings)
        warn_c = sum(b.count for b in a.warnings.values())
        sec_str = f"{a.dependabot_alerts} / {a.code_scanning_alerts} / {a.secret_scanning_alerts}"
        lines.append(
            f"| `{a.name}` | {a.commit_count} | {a.total_runs} | {a.success_runs} | {a.failure_runs} | {other} | {rate} | {err_u} / {err_c} | {warn_u} / {warn_c} | {a.open_issues} / {a.open_prs} | {sec_str} |"
        )
        tot_commits += a.commit_count
        tot_runs += a.total_runs
        tot_pass += a.success_runs
        tot_fail += a.failure_runs
        tot_other += other
        tot_err_u += err_u
        tot_err_c += err_c
        tot_warn_u += warn_u
        tot_warn_c += warn_c
        tot_iss += a.open_issues
        tot_prs += a.open_prs

    tot_rate = f"{(tot_pass / tot_runs * 100):.1f}%" if tot_runs > 0 else "N/A"
    lines.append(
        f"| **TỔNG CỘNG (9 repos)** | **{tot_commits}** | **{tot_runs}** | **{tot_pass}** | **{tot_fail}** | **{tot_other}** | **{tot_rate}** | **{tot_err_u} / {tot_err_c}** | **{tot_warn_u} / {tot_warn_c}** | **{tot_iss} / {tot_prs}** | — |"
    )
    lines.append("")

    # 2. Git & Latest Workflow Matrix
    lines.append("## 2. Trạng Thái Git Cục Bộ & Workflow Mới Nhất")
    lines.append("")
    lines.append("| Kho mã nguồn | Branch | Commit mới nhất | Đồng bộ Git | Trạng thái mới nhất theo Workflow |")
    lines.append("|---|---|---|---|---|")
    for a in audits:
        wf_parts = []
        for wf, info in sorted(a.latest_by_workflow.items()):
            icon = "✅" if info["conclusion"] == "success" else ("❌" if info["conclusion"] == "failure" else ("⏭️" if info["conclusion"] == "skipped" else "⚠️"))
            wf_parts.append(f"{icon} [{wf}]({info['url']}) (`{info['conclusion']}`)")
        wf_summary = "<br>".join(wf_parts) if wf_parts else "_Không có run_"
        msg_short = a.latest_msg[:55].replace("|", "\\|")
        lines.append(
            f"| `{a.name}` | `{a.default_branch}` | `{a.latest_sha}` — {msg_short} | {a.sync_note} | {wf_summary} |"
        )
    lines.append("")

    # 3. Detailed Unique Errors
    lines.append("## 3. Chi Tiết Toàn Bộ Lỗi Duy Nhất (Unique Errors Breakdown)")
    lines.append("")
    all_errors = [b for a in audits for b in a.errors.values()]
    all_errors.sort(key=lambda b: (not b.active, -b.count, b.repo))
    if not all_errors:
        lines.append("_Không ghi nhận lỗi CI nào trên toàn bộ lịch sử 9 kho._")
    else:
        lines.append("| Repo | Workflow / Job | Phân loại | Số lần | Lần đầu → Lần cuối | Trạng thái | Trích đoạn nguyên nhân & Run URL |")
        lines.append("|---|---|---|---:|---|---|---|")
        for b in all_errors:
            status_txt = "🔴 **Đang lỗi (Active)**" if b.active else "🟢 Đã khắc phục (Resolved)"
            excerpt = b.normalized.replace("|", "\\|")
            lines.append(
                f"| `{b.repo}` | `{b.workflow}` / `{b.job}` | `{b.category}` | {b.count} | `{b.first_seen[:10]}` → `{b.last_seen[:10]}` | {status_txt} | `{excerpt}` — [Xem Run]({b.sample_url}) |"
            )
    lines.append("")

    # 4. Detailed Warnings & Deprecations
    lines.append("## 4. Chi Tiết Toàn Bộ Cảnh Báo & Deprecations (Warnings Breakdown)")
    lines.append("")
    all_warnings = [b for a in audits for b in a.warnings.values()]
    all_warnings.sort(key=lambda b: (-b.count, b.repo))
    if not all_warnings:
        lines.append("_Không ghi nhận cảnh báo nào._")
    else:
        lines.append("| Repo | Workflow / Job | Phân loại | Số lần | Nội dung cảnh báo | Khuyến nghị khắc phục |")
        lines.append("|---|---|---|---:|---|---|")
        for b in all_warnings:
            msg_clean = b.normalized.replace("|", "\\|")
            rec_clean = b.recommendation.replace("|", "\\|")
            lines.append(
                f"| `{b.repo}` | `{b.workflow}` / `{b.job}` | `{b.category}` | {b.count} | `{msg_clean}` | {rec_clean} |"
            )
    lines.append("")

    # 5. Prioritized Remediation Plan
    lines.append("## 5. Kế Hoạch Khắc Phục Ưu Tiên (P0 → P1 → P2)")
    lines.append("")
    active_perm = [b for b in all_errors if b.active and b.category == "workflow/permission"]
    active_ghas = [b for b in all_errors if b.active and b.category == "workflow/codeql-ghas"]
    active_dep = [b for b in all_errors if b.active and b.category == "dependabot/config"]
    active_other = [
        b
        for b in all_errors
        if b.active and b.category not in ("workflow/permission", "workflow/codeql-ghas", "dependabot/config")
    ]

    lines.append("### P0 — Lỗi CI đang hoạt động (Active Failures on `main` / Scheduled)")
    if active_perm:
        repos_str = ", ".join(sorted({f"`{b.repo}`" for b in active_perm}))
        lines.append(
            f"- **Quyền token `stale.yml` ({repos_str}):** `actions/stale@v9` thất bại với lỗi `Resource not accessible by integration` do thiếu `permissions: issues: write` và `pull-requests: write`. **Khắc phục trong repo:** Thêm block `permissions` và nâng cấp `actions/stale@v11`."
        )
    if active_dep:
        repos_str = ", ".join(sorted({f"`{b.repo}`" for b in active_dep}))
        lines.append(
            f"- **Cấu hình sai ecosystem `dependabot.yml` ({repos_str}):** Các kho Rust bị cấu hình nhầm `npm`, kho Node bị cấu hình nhầm `cargo`, hoặc thiếu quyền tạo nhánh cho bản cập nhật chéo repo. **Khắc phục trong repo:** Chỉ giữ đúng ecosystem thực tế của từng repo (`cargo`/`npm`/`github-actions`)."
        )
    if active_ghas:
        repos_str = ", ".join(sorted({f"`{b.repo}`" for b in active_ghas}))
        lines.append(
            f"- **CodeQL trên kho Private chưa bật GHAS ({repos_str}):** Bước `github/codeql-action/analyze` thất bại vì `Advanced Security must be enabled for this repository to use code scanning` (hoặc cấu hình nhầm `javascript-typescript` trên kho Rust). **Yêu cầu cấu hình ngoài (Settings):** Bật GitHub Advanced Security + `vars.ENABLE_CODEQL = 'true'` trong Organization/Repo Settings (hoặc chuyển sang Public); trong repo giữ `codeql-action@v4`, đúng ngôn ngữ (`rust` / `javascript-typescript` / `python`) và guard `if` khi private chưa bật GHAS."
        )
    if active_other:
        for b in active_other:
            lines.append(f"- **`{b.repo}` (`{b.workflow}`):** `{b.normalized}` ([Run]({b.sample_url}))")
    if not (active_perm or active_dep or active_ghas or active_other):
        lines.append("- ✅ Không còn lỗi Active nào trên `main` hoặc scheduled runs.")
    lines.append("")

    lines.append("### P1 — Cảnh báo Deprecation (Node.js 20 & Action Versions)")
    if all_warnings:
        lines.append(
            "- **Node.js 20 Runner Deprecation & CodeQL v3 Deprecation (tháng 12/2026):** Cập nhật `actions/checkout`, `actions/stale`, và `github/codeql-action/*` từ `@v3`/`@v4`/`@v9` lên bản mới nhất hỗ trợ Node 24 (`github/codeql-action@v4`, `actions/checkout@v5`+, `actions/stale@v10`)."
        )
    else:
        lines.append("- ✅ Không còn cảnh báo deprecation.")
    lines.append("")

    lines.append("### P2 — Vệ sinh Kho & Bảo mật (Repository Hygiene & Alerts)")
    lines.append(
        "- Kích hoạt Dependabot & Code Scanning alerts ngay khi bật GHAS hoặc công khai mã nguồn."
    )
    lines.append("- Duy trì `.gitignore` cho các tệp nội bộ (`TODO.md`, `AI_REQUIREMENTS.md`, `GITHUB_AUDIT_REPORT.md`, `.env*`).")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit all 9 TYYOJ GitHub repositories via gh CLI.")
    parser.add_argument("--owner", default=DEFAULT_OWNER, help="GitHub organization/owner name")
    parser.add_argument(
        "--workspace",
        default=os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")),
        help="Workspace root containing all 9 cloned repos",
    )
    parser.add_argument(
        "--output",
        default="",
        help="Optional Markdown file path to write the full report (defaults to <workspace>/GITHUB_AUDIT_REPORT.md)",
    )
    parser.add_argument("--json", action="store_true", help="Print structured JSON summary instead of Markdown")
    parser.add_argument("--quiet-log", action="store_true", help="Print compact per-repo summary instead of full Markdown (also controlled via TYYOJ_COMPACT_LOG=1)")
    parser.add_argument("--limit", type=int, default=200, help="Max workflow runs per repo via REST pagination")
    args = parser.parse_args()
    quiet_log = bool(args.quiet_log or os.environ.get("TYYOJ_COMPACT_LOG") == "1")

    rc, _, auth_err = run_cmd(["gh", "auth", "status"])
    if rc != 0:
        print(f"ERROR: gh CLI is not authenticated: {auth_err}", file=sys.stderr)
        return 1

    audits_map: dict[str, RepoAudit] = {}
    with ThreadPoolExecutor(max_workers=3) as repo_pool:
        futs = {
            repo_pool.submit(audit_single_repo, args.owner, args.workspace, repo, args.limit): repo
            for repo in REPOS
        }
        for fut in as_completed(futs):
            repo = futs[fut]
            audits_map[repo] = fut.result()

    ordered_audits = [audits_map[r] for r in REPOS]

    if args.json:
        payload = [
            {
                "name": a.name,
                "commit_count": a.commit_count,
                "latest_sha": a.latest_sha,
                "total_runs": a.total_runs,
                "success": a.success_runs,
                "failure": a.failure_runs,
                "errors": [b.__dict__ for b in a.errors.values()],
                "warnings": [b.__dict__ for b in a.warnings.values()],
            }
            for a in ordered_audits
        ]
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0

    md = render_markdown_report(ordered_audits, args.owner)
    out_path = args.output or os.path.join(args.workspace, "GITHUB_AUDIT_REPORT.md")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(md)

    if quiet_log:
        print(f"=== TYYOJ GITHUB AUDIT SUMMARY (owner={args.owner}, repos={len(ordered_audits)}) ===")
        for a in ordered_audits:
            print(
                f"  - {a.name}: commits={a.commit_count} runs={a.total_runs} "
                f"(ok={a.success_runs}, fail={a.failure_runs}) active_err={len(a.errors)} warn={len(a.warnings)}"
            )
        print(f"[ok] Full audit report saved to: {out_path}")
    else:
        print(md)
        print(f"\n[ok] Full audit report saved to: {out_path}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
