#!/usr/bin/env python3
"""Isolated verification for Split SQLite AI Brain (`ai_brain.py`), `run_logged.sh`, and 9-repo gitignore hygiene."""

from __future__ import annotations

import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
INFRA_DIR = SCRIPT_DIR.parent
ROOT_DIR = INFRA_DIR.parent
AI_BRAIN = SCRIPT_DIR / "ai_brain.py"
RUN_LOGGED = SCRIPT_DIR / "run_logged.sh"

REPOS = (
    "tyyoj",
    "tyyoj-docs",
    "tyyoj-shared",
    "tyyoj-backend",
    "tyyoj-judge",
    "tyyoj-realtime",
    "tyyoj-frontend",
    "tyyoj-media",
    "tyyoj-infra",
)


def fail(msg: str) -> None:
    print(f"  [FAIL] {msg}", file=sys.stderr)
    raise SystemExit(1)


def run_cli(cmd: list[str], env: dict[str, str] | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
    merged = os.environ.copy()
    if env:
        merged.update(env)
    proc = subprocess.run(cmd, capture_output=True, text=True, env=merged, check=False)
    if check and proc.returncode != 0:
        fail(f"Command failed ({proc.returncode}): {' '.join(cmd)}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
    return proc


def check_repo_hygiene() -> None:
    required_patterns = {
        ".ai_memory/",
        "*.db",
        "*.db-wal",
        "*.db-shm",
        "*.sqlite*",
        "TODO.md",
        "AI_REQUIREMENTS.md",
        "GITHUB_AUDIT_REPORT.md",
    }
    for repo in REPOS:
        repo_dir = ROOT_DIR / repo
        if not repo_dir.is_dir():
            fail(f"Missing expected repo directory: {repo_dir}")
        gi = repo_dir / ".gitignore"
        if not gi.is_file():
            fail(f"Missing .gitignore in {repo}")
        lines = {ln.strip() for ln in gi.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.strip().startswith("#")}
        missing = sorted(required_patterns - lines)
        if missing:
            fail(f"{repo}/.gitignore missing required ignore rules: {missing}")

        tracked = run_cli(
            [
                "git", "-C", str(repo_dir), "ls-files",
                ".ai_memory", "*.db", "*.db-wal", "*.db-shm", "*.sqlite*",
                "AI_REQUIREMENTS*", "TODO.md", "GITHUB_AUDIT_REPORT.md", ".env.production",
            ]
        ).stdout.strip()
        if tracked:
            fail(f"{repo} has forbidden local/secret/AI file tracked in git: {tracked}")
    print("  [PASS] All 9 repositories enforce .gitignore rules with zero tracked AI/DB/secret files")


def check_isolated_ai_brain_and_runner() -> None:
    with tempfile.TemporaryDirectory(prefix="tyyoj_brain_test_") as td:
        troot = Path(td)
        for repo in REPOS:
            rdir = troot / repo
            rdir.mkdir(parents=True, exist_ok=True)
            if repo == "tyyoj-backend":
                (rdir / "src" / "api").mkdir(parents=True, exist_ok=True)
                (rdir / "src" / "api" / "judge_routes.rs").write_text(
                    'pub async fn list_judge_containers() {}\n.route("/judges/containers", get(list_judge_containers))\n',
                    encoding="utf-8",
                )
            elif repo == "tyyoj-frontend":
                (rdir / "src" / "components").mkdir(parents=True, exist_ok=True)
                (rdir / "src" / "components" / "SamplePanel.tsx").write_text(
                    "export const SamplePanel = () => null;\n",
                    encoding="utf-8",
                )

        # Synthetic local AI markdown files to test migration, compression & cleanup
        (troot / "AI_REQUIREMENTS.md").write_text(
            "# Requirements\n- Never leak secrets.\n- Always run run_logged.sh before push.\n" * 10,
            encoding="utf-8",
        )
        (troot / "TODO.md").write_text(
            "## Phase 1: Test Phase (tyyoj-infra)\n- [ ] Sample pending item\n- [x] Completed item (`abc1234`)\n",
            encoding="utf-8",
        )
        (troot / "GITHUB_AUDIT_REPORT.md").write_text("# Audit\nAll clean.\n" * 20, encoding="utf-8")

        # Synthetic extra skill tree with supplementary resource + standalone rule
        extra_dir = Path(tempfile.mkdtemp(prefix="tyyoj_extra_skills_"))
        try:
            nested_skill = extra_dir / "skills" / "deep-test-skill"
            (nested_skill / "references").mkdir(parents=True, exist_ok=True)
            (nested_skill / "SKILL.md").write_text(
                "---\nname: deep-test-skill\ndescription: Isolated deep scan test skill\n---\nMain skill instructions.",
                encoding="utf-8",
            )
            (nested_skill / "references" / "patterns.md").write_text(
                "# Reference Patterns\nNever hardcode secrets.",
                encoding="utf-8",
            )
            (extra_dir / "rules").mkdir(parents=True, exist_ok=True)
            (extra_dir / "rules" / "deep-rule.md").write_text(
                "# Deep Test Rule\nEnforce clean modular architecture.",
                encoding="utf-8",
            )

            base_cmd = [sys.executable, "-W", "error::SyntaxWarning", "-W", "error::DeprecationWarning", str(AI_BRAIN), "--root", str(troot)]
            run_cli([*base_cmd, "migrate-ai-files"])
            run_cli([*base_cmd, "scan-skills", "--extra-skill-dir", str(extra_dir)])
            run_cli([*base_cmd, "rebuild", "--full"])
            # Run a second full rebuild so AUTOINCREMENT symbol IDs shift past count and verify FTS rowid join stays exact
            run_cli([*base_cmd, "rebuild", "--full"])

            list_out = run_cli([*base_cmd, "skills", "--list"]).stdout
            if "deep-test-skill" not in list_out or "deep-rule.md" not in list_out:
                fail(f"Expected deep-test-skill and deep-rule.md in skills --list:\n{list_out[:600]}")

            sr_out = run_cli([*base_cmd, "skill-read", "deep-test-skill", "--with-resources"]).stdout
            if "Main skill instructions." not in sr_out or "Never hardcode secrets." not in sr_out:
                fail(f"Expected SKILL.md + references/patterns.md in skill-read --with-resources:\n{sr_out}")
        finally:
            shutil.rmtree(extra_dir, ignore_errors=True)

        mdir = troot / ".ai_memory"
        if stat.S_IMODE(mdir.stat().st_mode) != 0o700:
            fail(f"Expected .ai_memory mode 0700, got {oct(stat.S_IMODE(mdir.stat().st_mode))}")
        for db_name in ("code_index.db", "context_memory.db", "skills_rules.db", "exec_logs.db"):
            dbp = mdir / db_name
            if not dbp.is_file():
                fail(f"Missing SQLite brain file: {dbp}")
            if stat.S_IMODE(dbp.stat().st_mode) != 0o600:
                fail(f"Expected {db_name} mode 0600, got {oct(stat.S_IMODE(dbp.stat().st_mode))}")

        if (troot / "TODO.md").exists() or (troot / "GITHUB_AUDIT_REPORT.md").exists():
            fail("Redundant TODO.md / GITHUB_AUDIT_REPORT.md were not removed after verified DB import")

        stub_lines = (troot / "AI_REQUIREMENTS.md").read_text(encoding="utf-8").splitlines()
        if len(stub_lines) > 15 or len(stub_lines) < 3:
            fail(f"Expected concise 3..15 line bootstrap stub at AI_REQUIREMENTS.md, got {len(stub_lines)} lines")

        q_out = run_cli([*base_cmd, "query", "list_judge_containers"]).stdout
        if "list_judge_containers" not in q_out:
            fail(f"Selective code query did not find list_judge_containers: {q_out}")

        boot_out = run_cli([*base_cmd, "boot", "--task", "judge_routes"]).stdout
        if "TYYOJ AI BRAIN BOOT" not in boot_out or len(boot_out.splitlines()) > 120:
            fail(f"Boot summary unexpected or too long:\n{boot_out}")

        # Verify secret scrubbing, compression, and error lifecycle
        secret_tok = "super_secret_bridge_token_987654321"
        db_pw = "UltraSecretDbPass123"
        noisy_log = (
            f"Initializing...\rProgress 10%\rProgress 99%\n"
            f"TYYOJ_BRIDGE_AUTH_KEY={secret_tok}\n"
            f"postgresql://tyyoj:{db_pw}@127.0.0.1:5432/tyyoj\n"
            + ("Repeated healthy check ok\n" * 60)
            + "ERROR: Podman container 'tyyoj-judge-missing' not found\n"
        )
        ing = run_cli(
            [*base_cmd, "ingest-log", "--task-name", "unit-fail", "--command", "false", "--exit-code", "1", "--duration-ms", "15"],
            env=None,
        ) if False else subprocess.run(
            [*base_cmd, "ingest-log", "--task-name", "unit-fail", "--command", "false", "--exit-code", "1", "--duration-ms", "15"],
            input=noisy_log,
            capture_output=True,
            text=True,
            check=True,
        )
        if "run_id=" not in ing.stdout:
            fail(f"Unexpected ingest-log output: {ing.stdout}")

        lr = run_cli([*base_cmd, "log-read", "1"]).stdout
        if secret_tok in lr or db_pw in lr or "[REDACTED]" not in lr:
            fail(f"Secret scrubbing failed in log-read:\n{lr}")

        with sqlite3.connect(str(mdir / "exec_logs.db")) as conn:
            row = conn.execute("SELECT raw_bytes, compressed_bytes, resolved FROM exec_runs WHERE id = 1").fetchone()
            if not row or row[1] >= row[0] or row[2] != 0:
                fail(f"Expected zlib compression and unresolved state on exec_runs row 1, got {row}")

        errs = run_cli([*base_cmd, "errors", "--unresolved"]).stdout
        if "unit-fail" not in errs:
            fail(f"Expected unit-fail in unresolved errors output:\n{errs}")
        run_cli([*base_cmd, "log-resolve", "1", "--note", "Fixed in test"])
        errs_after = run_cli([*base_cmd, "errors", "--unresolved"]).stdout
        if "unit-fail" in errs_after:
            fail(f"Resolved run still appeared in --unresolved errors:\n{errs_after}")

        run_cli([*base_cmd, "todo-add", "Verify isolated todo lifecycle", "--phase", "Test"])
        tlist = run_cli([*base_cmd, "todo-list", "--status", "pending"]).stdout
        if "Verify isolated todo lifecycle" not in tlist:
            fail(f"todo-add/todo-list failed:\n{tlist}")
        run_cli([*base_cmd, "record-prompt", "--intent", "Verify brain CLI", "--outcomes", "All passed"])
        run_cli([*base_cmd, "compact"])

        # Verify run_logged.sh exits cleanly with exact return code (isolated root)
        infra_copy = troot / "tyyoj-infra" / "scripts"
        infra_copy.mkdir(parents=True, exist_ok=True)
        shutil.copy2(AI_BRAIN, infra_copy / "ai_brain.py")
        shutil.copy2(RUN_LOGGED, infra_copy / "run_logged.sh")
        (infra_copy / "run_logged.sh").chmod(0o755)
        (infra_copy / "ai_brain.py").chmod(0o755)

        isolated_env = {"TYYOJ_ROOT": str(troot), "TYYOJ_INFRA_DIR": str(troot / "tyyoj-infra")}
        p_ok = run_cli(
            [str(infra_copy / "run_logged.sh"), "isolated-ok", "--tail", "3", "--", "python3", "-c", "print('a\\nb\\nc\\nd')"],
            env=isolated_env,
        )
        if "[PASS]" not in p_ok.stdout:
            fail(f"Expected [PASS] from run_logged.sh:\n{p_ok.stdout}")
        p_fail = run_cli(
            [str(infra_copy / "run_logged.sh"), "isolated-fail", "--tail", "2", "--", "python3", "-c", "import sys; print('boom'); sys.exit(17)"],
            env=isolated_env,
            check=False,
        )
        if p_fail.returncode != 17 or "[FAIL]" not in p_fail.stdout:
            fail(f"Expected rc=17 and [FAIL] from run_logged.sh, got rc={p_fail.returncode}:\n{p_fail.stdout}")

    print("  [PASS] Isolated AI Brain (4 DBs, FTS5, zlib, scrub, compact) & run_logged.sh verified")


def main() -> None:
    print("=== AI BRAIN, RUN_LOGGED & 9-REPO HYGIENE CHECK ===")
    check_repo_hygiene()
    check_isolated_ai_brain_and_runner()
    print("ALL AI BRAIN & HYGIENE CHECKS PASSED!")


if __name__ == "__main__":
    main()
