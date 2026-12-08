#!/usr/bin/env python3
"""Zero-dependency SQLite AI Brain, Compression Engine, Skill/Rule Scanner, and Code Indexer.

Manages 4 split WAL+zlib SQLite databases under `$TYYOJ_ROOT/.ai_memory/`:
  - `code_index.db`: Incremental AST-lite codebase, route, table & compose index + FTS5
  - `context_memory.db`: Compressed AI docs, TODO ledger, prompt history & decisions + FTS5
  - `skills_rules.db`: Auto-scanned workspace & global skills/rules + FTS5
  - `exec_logs.db`: Secret-scrubbed, deduplicated, zlib-compressed command logs & error signatures + FTS5
"""

from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import zlib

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

SKIP_DIRS = {
    ".git",
    "target",
    "node_modules",
    "dist",
    "dist-ssr",
    ".ai_memory",
    ".runtime",
    "build",
    "coverage",
    ".next",
    "__pycache__",
    ".vite",
    ".cache",
}

GEMINI_RUNTIME_SKIP_DIRS = {
    "brain",
    "annotations",
    "presence",
    "crashes",
    "plugin_data",
    "updater",
    "extensions",
}

LOCKFILE_NAMES = {
    "package-lock.json",
    "cargo.lock",
    "pnpm-lock.yaml",
    "yarn.lock",
}

SUPPORTED_CODE_EXTS = {
    ".rs",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".css",
    ".html",
    ".sql",
    ".toml",
    ".yml",
    ".yaml",
    ".json",
    ".sh",
    ".py",
    ".md",
    ".mdx",
    ".mdc",
    ".conf",
    ".txt",
}

SUPPORTED_FILENAMES = {
    "containerfile",
    "dockerfile",
    "makefile",
    "nginx.conf",
}

MAX_SKILL_RESOURCE_BYTES = 512 * 1024

BINARY_EXTS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".ico",
    ".woff",
    ".woff2",
    ".ttf",
    ".eot",
    ".otf",
    ".pdf",
    ".zip",
    ".gz",
    ".tar",
    ".tgz",
    ".wasm",
    ".so",
    ".a",
    ".db",
    ".sqlite",
    ".sqlite3",
    ".pyc",
}

ANSI_RE = re.compile(r"\x1b(?:\[[0-9;?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))")
PEM_RE = re.compile(r"-----BEGIN [^-]+-----.*?-----END [^-]+-----", re.DOTALL)
CRED_URL_RE = re.compile(r"\b((?:postgres(?:ql)?|rediss?|amqps?|https?)://)([^/\s:@\"']+:[^/\s@\"']+)@", re.IGNORECASE)
AUTH_HDR_RE = re.compile(r"(?i)\b(authorization:\s*(?:bearer|token)|set-cookie:|cookie:)\s*([^\n\r,;]+)")
TYYOJ_TOK_RE = re.compile(r"\btyyoj_[0-9a-fA-F]{16,}\b")
LONG_HEX_RE = re.compile(r"\b[0-9a-fA-F]{48,}\b")
JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
KV_SECRET_RE = re.compile(
    r"(?i)\b(tunnel_token|password|passwd|pwd|pg_password|tyyoj_pg_password|redis_password|"
    r"session_secret|tyyoj_session_secret|jwt_secret|tyyoj_bridge_auth_key|bridge_hmac_secret|"
    r"cloudflared_encryption_key|tyyoj_cloudflared_encryption_key|tyyoj_internal_broadcast_secret|"
    r"ide_runner_secret|camo_key|auth_key|api_key|secret_key|encryption_key|access_token|"
    r"refresh_token|bearer_token|token)\b(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|[^\s,;)}\]]+)"
)

ERROR_LINE_RE = re.compile(
    r"(?i)\b(error|failed|fail|fatal|panic|traceback|exception|violation|abort|assertion|"
    r"denied|unauthorized|forbidden|timeout|oomkilled|exit code|exited with code)\b|error\[e\d+\]|\[fail\]"
)
HIGHLIGHT_FAIL_RE = re.compile(r"(?i)(error|\[fail\]|traceback|panic|assert|exception|fatal|exit code)")

RUST_FN_RE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?fn\s+([A-Za-z_][A-Za-z0-9_]*)")
RUST_TYPE_RE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(struct|enum|trait|mod)\s+([A-Za-z_][A-Za-z0-9_]*)")
RUST_IMPL_RE = re.compile(r"^\s*impl(?:<[^>]+>)?\s+(?:[A-Za-z0-9_:<>]+\s+for\s+)?([A-Za-z_][A-Za-z0-9_]*)")
RUST_ROUTE_RE = re.compile(r"""\.route\(\s*"([^"]+)"\s*,""")
TS_EXPORT_RE = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?(function|class|interface|type|const)\s+([A-Za-z_$][A-Za-z0-9_$]*)"
)
TS_ROUTE_RE = re.compile(r"""<Route\b[^>]*path=["']([^"']+)["']""")
SQL_OBJ_RE = re.compile(
    r"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?(?:UNIQUE\s+)?(TABLE|INDEX|VIEW)\s+(?:IF\s+NOT\s+EXISTS\s+)?([A-Za-z_][A-Za-z0-9_]*)",
    re.IGNORECASE,
)
SQL_ALTER_RE = re.compile(
    r"^\s*ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?([A-Za-z_][A-Za-z0-9_]*)",
    re.IGNORECASE,
)
MD_HEADING_RE = re.compile(r"^(#{1,2})\s+(.+?)\s*$")
PY_DEF_RE = re.compile(r"^\s*(?:async\s+)?(def|class)\s+([A-Za-z_][A-Za-z0-9_]*)")
SH_FN_RE = re.compile(r"^\s*(?:function\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*\(\s*\)\s*\{")
COMPOSE_SVC_RE = re.compile(r"^  ([a-zA-Z][a-zA-Z0-9_-]*):\s*$")

BOOTSTRAP_POINTER_STUB = """# TYYOJ Agent Session Bootstrap
# Local gitignored pointer — full rules, skills, TODOs & architecture live in `.ai_memory/*.db`.

1. Start EVERY task by running:
   python3 tyyoj-infra/scripts/ai_brain.py boot --task "<current user task>"
2. Load matched skills with: `python3 tyyoj-infra/scripts/ai_brain.py skill-read <name>`
3. Search code & routes selectively with: `python3 tyyoj-infra/scripts/ai_brain.py query "<terms>"`
4. Run all builds/tests/deploys through: `tyyoj-infra/scripts/run_logged.sh <task_name> -- <cmd...>`
5. Before finishing, record outcomes (`record-prompt`), resolve errors (`log-resolve`), and run `ai_brain.py rebuild && ai_brain.py compact`.
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def resolve_root(explicit_root: str | None = None) -> Path:
    if explicit_root:
        return Path(explicit_root).expanduser().resolve()
    env_root = os.environ.get("TYYOJ_ROOT", "").strip()
    if env_root:
        return Path(env_root).expanduser().resolve()
    return Path(__file__).resolve().parent.parent.parent


def memory_dir(root: Path) -> Path:
    d = root / ".ai_memory"
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def scrub_secrets(text: str) -> str:
    if not text:
        return ""
    s = PEM_RE.sub("[REDACTED_PEM]", text)
    s = CRED_URL_RE.sub(r"\1[REDACTED]@", s)
    s = AUTH_HDR_RE.sub(lambda m: f"{m.group(1)} [REDACTED]", s)
    s = KV_SECRET_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}[REDACTED]", s)
    s = TYYOJ_TOK_RE.sub("[REDACTED]", s)
    s = JWT_RE.sub("[REDACTED]", s)
    s = LONG_HEX_RE.sub("[REDACTED]", s)
    return s


def zcompress(text: str) -> bytes:
    return zlib.compress(text.encode("utf-8", errors="replace"), level=9)


def zdecompress(blob: bytes | None) -> str:
    if not blob:
        return ""
    return zlib.decompress(bytes(blob)).decode("utf-8", errors="replace")


def fts_query_expr(raw: str) -> str:
    tokens = re.findall(r"[A-Za-z0-9_]{2,}", raw)
    if not tokens:
        cleaned = re.sub(r'["\'*]+', "", raw).strip()
        if not cleaned:
            return ""
        tokens = [cleaned]
    seen: list[str] = []
    for tok in tokens[:12]:
        low = tok.lower()
        if low not in seen:
            seen.append(low)
    return " OR ".join(f'"{t}"' for t in seen)


def clean_cr_and_ansi(raw: str) -> str:
    no_ansi = ANSI_RE.sub("", raw)
    out_lines: list[str] = []
    for phys in no_ansi.splitlines():
        if "\r" in phys:
            parts = [p for p in phys.split("\r") if p]
            phys = parts[-1] if parts else ""
        out_lines.append(phys.rstrip())
    return "\n".join(out_lines)


def clean_and_dedupe_log(raw: str) -> tuple[str, int]:
    cleaned = scrub_secrets(clean_cr_and_ansi(raw))
    lines = cleaned.splitlines()
    if not lines:
        return "", 0
    deduped: list[str] = []
    prev = lines[0]
    count = 1
    for line in lines[1:]:
        if line == prev:
            count += 1
        else:
            deduped.append(f"{prev} [repeated {count}x]" if count > 1 else prev)
            prev = line
            count = 1
    deduped.append(f"{prev} [repeated {count}x]" if count > 1 else prev)
    joined = "\n".join(deduped)
    return joined, len(lines)


def open_db(root: Path, db_name: str) -> sqlite3.Connection:
    mdir = memory_dir(root)
    db_path = mdir / db_name
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA auto_vacuum=INCREMENTAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    init_schema(conn, db_name)
    try:
        os.chmod(db_path, 0o600)
    except OSError:
        pass
    return conn


def init_schema(conn: sqlite3.Connection, db_name: str) -> None:
    if db_name == "code_index.db":
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS repos (
                name TEXT PRIMARY KEY,
                branch TEXT NOT NULL DEFAULT '',
                head_sha TEXT NOT NULL DEFAULT '',
                file_count INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                summary TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                repo TEXT NOT NULL,
                rel_path TEXT NOT NULL,
                lang TEXT NOT NULL,
                line_count INTEGER NOT NULL,
                sha256 TEXT NOT NULL,
                role_summary TEXT NOT NULL DEFAULT '',
                UNIQUE(repo, rel_path)
            );
            CREATE TABLE IF NOT EXISTS symbols (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                repo TEXT NOT NULL,
                rel_path TEXT NOT NULL,
                kind TEXT NOT NULL,
                name TEXT NOT NULL,
                start_line INTEGER NOT NULL,
                end_line INTEGER NOT NULL,
                signature TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_files_repo ON files(repo);
            CREATE INDEX IF NOT EXISTS idx_symbols_repo_path ON symbols(repo, rel_path);
            CREATE VIRTUAL TABLE IF NOT EXISTS symbols_fts USING fts5(
                repo, rel_path, kind, name, signature
            );
            """
        )
    elif db_name == "context_memory.db":
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS ai_docs (
                doc_key TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                category TEXT NOT NULL,
                content_z BLOB NOT NULL,
                summary TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS todos (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                phase TEXT NOT NULL DEFAULT '',
                title TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','in_progress','done','cancelled')),
                commit_sha TEXT NOT NULL DEFAULT '',
                repo TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS prompt_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_tag TEXT NOT NULL DEFAULT '',
                user_prompt_z BLOB NOT NULL,
                distilled_intent TEXT NOT NULL,
                key_outcomes TEXT NOT NULL DEFAULT '',
                touched_repos TEXT NOT NULL DEFAULT '',
                touched_files TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS decisions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                topic TEXT NOT NULL UNIQUE,
                summary TEXT NOT NULL,
                refs TEXT NOT NULL DEFAULT '',
                tags TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );
            CREATE VIRTUAL TABLE IF NOT EXISTS context_fts USING fts5(
                source_kind, source_id, title, body
            );
            """
        )
    elif db_name == "skills_rules.db":
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS skills (
                name TEXT PRIMARY KEY,
                source_path TEXT NOT NULL,
                scope TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                triggers TEXT NOT NULL DEFAULT '',
                body_z BLOB NOT NULL,
                sha256 TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS skill_resources (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                skill_name TEXT NOT NULL,
                rel_path TEXT NOT NULL,
                content_z BLOB NOT NULL,
                sha256 TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(skill_name, rel_path)
            );
            CREATE INDEX IF NOT EXISTS idx_skill_resources_name ON skill_resources(skill_name);
            CREATE TABLE IF NOT EXISTS rules (
                rule_key TEXT PRIMARY KEY,
                category TEXT NOT NULL,
                priority INTEGER NOT NULL DEFAULT 10,
                summary TEXT NOT NULL,
                body_z BLOB NOT NULL,
                source TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL
            );
            CREATE VIRTUAL TABLE IF NOT EXISTS skills_rules_fts USING fts5(
                entry_type, item_key, category, summary, triggers
            );
            """
        )
    elif db_name == "exec_logs.db":
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS exec_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_name TEXT NOT NULL,
                command TEXT NOT NULL,
                cwd TEXT NOT NULL,
                exit_code INTEGER NOT NULL,
                duration_ms INTEGER NOT NULL DEFAULT 0,
                started_at TEXT NOT NULL,
                line_count INTEGER NOT NULL DEFAULT 0,
                summary_text TEXT NOT NULL DEFAULT '',
                error_signatures TEXT NOT NULL DEFAULT '',
                raw_log_z BLOB NULL,
                raw_bytes INTEGER NOT NULL DEFAULT 0,
                compressed_bytes INTEGER NOT NULL DEFAULT 0,
                resolved INTEGER NOT NULL DEFAULT 0,
                resolution_note TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_exec_runs_status_time ON exec_runs(exit_code, resolved, started_at);
            CREATE VIRTUAL TABLE IF NOT EXISTS exec_logs_fts USING fts5(
                task_name, command, summary_text, error_signatures
            );
            """
        )
    conn.commit()


# ---------------------------------------------------------------------------
# Codebase Indexer (`code_index.db`)
# ---------------------------------------------------------------------------

def detect_lang(rel_path: str) -> str:
    fname = Path(rel_path).name.lower()
    if fname in LOCKFILE_NAMES:
        return "lockfile"
    if fname in ("containerfile", "dockerfile"):
        return "containerfile"
    if fname == "makefile":
        return "makefile"
    if fname == "nginx.conf":
        return "nginx"
    ext = Path(rel_path).suffix.lower()
    mapping = {
        ".rs": "rust",
        ".ts": "typescript",
        ".tsx": "tsx",
        ".js": "javascript",
        ".jsx": "jsx",
        ".mjs": "javascript",
        ".cjs": "javascript",
        ".css": "css",
        ".html": "html",
        ".sql": "sql",
        ".py": "python",
        ".sh": "shell",
        ".yml": "yaml",
        ".yaml": "yaml",
        ".toml": "toml",
        ".json": "json",
        ".md": "markdown",
        ".mdx": "markdown",
        ".mdc": "markdown",
        ".conf": "nginx",
        ".txt": "text",
    }
    return mapping.get(ext, ext.lstrip(".") or "text")


def is_supported_repo_file(rel_path: str) -> bool:
    fname = Path(rel_path).name.lower()
    if fname in SUPPORTED_FILENAMES or fname in LOCKFILE_NAMES:
        return True
    if ".github/workflows/" in rel_path:
        return True
    return Path(rel_path).suffix.lower() in SUPPORTED_CODE_EXTS


def find_block_end(lines: list[str], start_idx: int, lang: str) -> int:
    total = len(lines)
    if lang in ("rust", "typescript", "tsx", "javascript", "jsx", "shell"):
        depth = 0
        seen_brace = False
        limit = min(total, start_idx + 220)
        for j in range(start_idx, limit):
            ln = lines[j]
            opens = ln.count("{")
            closes = ln.count("}")
            if opens > 0:
                seen_brace = True
            depth += opens - closes
            if seen_brace and depth <= 0:
                return j + 1
            if not seen_brace and ";" in ln and j > start_idx:
                return j + 1
        return min(total, start_idx + 1)
    if lang == "sql":
        limit = min(total, start_idx + 80)
        for j in range(start_idx, limit):
            if ";" in lines[j]:
                return j + 1
    return min(total, start_idx + 1)


def extract_symbols(repo: str, rel_path: str, lang: str, text: str) -> list[tuple[str, str, int, int, str]]:
    if lang == "lockfile":
        return []
    lines = text.splitlines()
    out: list[tuple[str, str, int, int, str]] = []
    if lang == "rust":
        for i, line in enumerate(lines):
            rm = RUST_ROUTE_RE.search(line)
            if rm:
                out.append(("route", rm.group(1), i + 1, i + 1, line.strip()[:180]))
            m_fn = RUST_FN_RE.match(line)
            if m_fn:
                end_l = find_block_end(lines, i, lang)
                out.append(("fn", m_fn.group(1), i + 1, end_l, line.strip()[:180]))
                continue
            m_ty = RUST_TYPE_RE.match(line)
            if m_ty:
                end_l = find_block_end(lines, i, lang)
                out.append((m_ty.group(1), m_ty.group(2), i + 1, end_l, line.strip()[:180]))
                continue
            m_imp = RUST_IMPL_RE.match(line)
            if m_imp:
                end_l = find_block_end(lines, i, lang)
                out.append(("impl", m_imp.group(1), i + 1, end_l, line.strip()[:180]))
    elif lang in ("typescript", "tsx", "javascript", "jsx"):
        for i, line in enumerate(lines):
            rt = TS_ROUTE_RE.search(line)
            if rt:
                out.append(("ui_route", rt.group(1), i + 1, i + 1, line.strip()[:180]))
            m_ts = TS_EXPORT_RE.match(line)
            if m_ts and ("export " in line or m_ts.group(1) != "const"):
                end_l = find_block_end(lines, i, lang)
                out.append((m_ts.group(1), m_ts.group(2), i + 1, end_l, line.strip()[:180]))
    elif lang == "sql":
        for i, line in enumerate(lines):
            ms = SQL_OBJ_RE.match(line)
            if ms:
                end_l = find_block_end(lines, i, lang)
                out.append((ms.group(1).lower(), ms.group(2), i + 1, end_l, line.strip()[:180]))
                continue
            ma = SQL_ALTER_RE.match(line)
            if ma:
                end_l = find_block_end(lines, i, lang)
                out.append(("alter_table", ma.group(1), i + 1, end_l, line.strip()[:180]))
    elif lang == "python":
        for i, line in enumerate(lines):
            mp = PY_DEF_RE.match(line)
            if mp:
                out.append((mp.group(1), mp.group(2), i + 1, i + 1, line.strip()[:180]))
    elif lang == "shell":
        for i, line in enumerate(lines):
            ms = SH_FN_RE.match(line)
            if ms:
                end_l = find_block_end(lines, i, lang)
                out.append(("fn", ms.group(1), i + 1, end_l, line.strip()[:180]))
    elif lang == "yaml" and ("compose" in rel_path or "workflow" in rel_path):
        in_services = False
        for i, line in enumerate(lines):
            stripped = line.strip()
            if stripped == "services:":
                in_services = True
                continue
            if in_services and line and not line.startswith(" ") and not stripped.startswith("#"):
                in_services = False
            if in_services:
                mc = COMPOSE_SVC_RE.match(line)
                if mc:
                    out.append(("service", mc.group(1), i + 1, i + 1, stripped[:160]))
    elif lang == "nginx":
        loc_re = re.compile(r"^\s*location\s+(?:=\s+)?([^\s{]+)")
        for i, line in enumerate(lines):
            ml = loc_re.match(line)
            if ml:
                out.append(("location", ml.group(1), i + 1, i + 1, line.strip()[:180]))
    elif lang == "markdown":
        in_fence = False
        for i, line in enumerate(lines):
            if line.strip().startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            mh = MD_HEADING_RE.match(line)
            if mh:
                out.append(("heading", mh.group(2)[:100], i + 1, i + 1, line.strip()[:180]))
    return out


def summarize_file_role(rel_path: str, lines: list[str], syms: list[tuple[str, str, int, int, str]]) -> str:
    if Path(rel_path).name.lower() in LOCKFILE_NAMES:
        return f"{Path(rel_path).name}: dependency lockfile (metadata only)"
    for line in lines[:8]:
        clean = line.strip()
        if clean.startswith("//!") or clean.startswith("# ") or clean.startswith("* "):
            txt = clean.lstrip("/!*# ").strip()
            if len(txt) > 12:
                return txt[:180]
    if syms:
        names = ", ".join(s[1] for s in syms[:5])
        return f"{Path(rel_path).name}: defines {names}"[:180]
    return Path(rel_path).name


def rebuild_code_index(root: Path, full: bool = False) -> dict[str, int]:
    now = now_iso()
    stats = {"repos": 0, "files_indexed": 0, "files_skipped": 0, "files_total": 0, "symbols": 0, "removed": 0}
    repo_rows_summary: list[tuple[str, str, str, int]] = []
    with closing(open_db(root, "code_index.db")) as conn:
        if full:
            conn.execute("DELETE FROM symbols")
            conn.execute("DELETE FROM files")
        existing = {
            (r["repo"], r["rel_path"]): r["sha256"]
            for r in conn.execute("SELECT repo, rel_path, sha256 FROM files").fetchall()
        }
        seen_paths: set[tuple[str, str]] = set()
        dirty_fts = full

        for repo in REPOS:
            rdir = root / repo
            if not rdir.is_dir():
                continue
            branch = ""
            head_sha = ""
            if (rdir / ".git").exists():
                b_res = subprocess.run(
                    ["git", "-C", str(rdir), "rev-parse", "--abbrev-ref", "HEAD"],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                h_res = subprocess.run(
                    ["git", "-C", str(rdir), "rev-parse", "--short", "HEAD"],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                branch = b_res.stdout.strip()
                head_sha = h_res.stdout.strip()

            repo_files = 0
            for dp, dns, fns in os.walk(rdir):
                dns[:] = [d for d in sorted(dns) if d not in SKIP_DIRS]
                for fn in sorted(fns):
                    if (fn.startswith(".env") and fn != ".env.example") or fn in (
                        "AI_REQUIREMENTS.md",
                        "TODO.md",
                        "GITHUB_AUDIT_REPORT.md",
                    ):
                        continue
                    fp = Path(dp) / fn
                    if fp.suffix.lower() in BINARY_EXTS:
                        continue
                    rel = fp.relative_to(rdir).as_posix()
                    if not is_supported_repo_file(rel):
                        continue
                    try:
                        raw_bytes = fp.read_bytes()
                    except OSError:
                        continue
                    if b"\x00" in raw_bytes[:1024]:
                        continue
                    repo_files += 1
                    seen_paths.add((repo, rel))
                    digest = hashlib.sha256(raw_bytes).hexdigest()
                    if not full and existing.get((repo, rel)) == digest:
                        stats["files_skipped"] += 1
                        continue
                    raw_text = raw_bytes.decode("utf-8", errors="replace")
                    clean_text = scrub_secrets(raw_text)
                    lines = clean_text.splitlines()
                    lang = detect_lang(rel)
                    syms = extract_symbols(repo, rel, lang, clean_text)
                    role = scrub_secrets(summarize_file_role(rel, lines, syms))
                    conn.execute(
                        """
                        INSERT INTO files (repo, rel_path, lang, line_count, sha256, role_summary)
                        VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(repo, rel_path) DO UPDATE SET
                            lang=excluded.lang,
                            line_count=excluded.line_count,
                            sha256=excluded.sha256,
                            role_summary=excluded.role_summary
                        """,
                        (repo, rel, lang, len(lines), digest, role),
                    )
                    conn.execute("DELETE FROM symbols WHERE repo=? AND rel_path=?", (repo, rel))
                    conn.executemany(
                        "INSERT INTO symbols (repo, rel_path, kind, name, start_line, end_line, signature) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        [(repo, rel, k, scrub_secrets(n), sl, el, scrub_secrets(sig)) for (k, n, sl, el, sig) in syms],
                    )
                    stats["files_indexed"] += 1
                    dirty_fts = True

            conn.execute(
                """
                INSERT INTO repos (name, branch, head_sha, file_count, updated_at, summary)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    branch=excluded.branch,
                    head_sha=excluded.head_sha,
                    file_count=excluded.file_count,
                    updated_at=excluded.updated_at,
                    summary=excluded.summary
                """,
                (repo, branch, head_sha, repo_files, now, f"{repo} ({branch}@{head_sha})"),
            )
            repo_rows_summary.append((repo, branch, head_sha, repo_files))
            stats["repos"] += 1

        for stale_repo, stale_rel in set(existing.keys()) - seen_paths:
            conn.execute("DELETE FROM files WHERE repo=? AND rel_path=?", (stale_repo, stale_rel))
            conn.execute("DELETE FROM symbols WHERE repo=? AND rel_path=?", (stale_repo, stale_rel))
            stats["removed"] += 1
            dirty_fts = True

        if dirty_fts:
            conn.execute("DELETE FROM symbols_fts")
            conn.execute(
                "INSERT INTO symbols_fts (rowid, repo, rel_path, kind, name, signature) SELECT id, repo, rel_path, kind, name, signature FROM symbols"
            )
        stats["files_total"] = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        stats["symbols"] = conn.execute("SELECT COUNT(*) FROM symbols").fetchone()[0]
        conn.commit()

    # Keep context_memory.db live architecture/repo snapshot synchronized
    if repo_rows_summary:
        snapshot_lines = [
            f"# TYYOJ Live 9-Repo Inventory ({now})",
            "",
            f"- Repositories: {stats['repos']}",
            f"- Indexed files: {stats['files_total']}",
            f"- Extracted symbols: {stats['symbols']}",
            "",
            "| Repository | Branch | HEAD | Files |",
            "|---|---|---|---:|",
        ]
        for r_name, r_br, r_sha, r_cnt in repo_rows_summary:
            snapshot_lines.append(f"| `{r_name}` | `{r_br or '-'}` | `{r_sha or '-'}` | {r_cnt} |")
        snapshot_md = "\n".join(snapshot_lines)
        compact_desc = (
            f"Live 9-repo index refreshed at {now}: "
            + ", ".join(f"{r}@{s or '?'}({c})" for r, _, s, c in repo_rows_summary)
            + f" [files={stats['files_total']}, symbols={stats['symbols']}]."
        )
        with closing(open_db(root, "context_memory.db")) as ctx_conn:
            upsert_ai_doc(ctx_conn, "system:repo_inventory", "TYYOJ 9-Repository Live Snapshot", "architecture", snapshot_md)
            upsert_decision(
                ctx_conn,
                "tyyoj.inventory.repos",
                compact_desc,
                refs=",".join(REPOS),
                tags="repos,inventory,architecture,snapshot",
            )
            rebuild_context_fts(ctx_conn)
            ctx_conn.commit()

    return stats


# ---------------------------------------------------------------------------
# Context Memory (`context_memory.db`) & Migration
# ---------------------------------------------------------------------------

def rebuild_context_fts(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM context_fts")
    conn.execute(
        "INSERT INTO context_fts (source_kind, source_id, title, body) SELECT 'doc', doc_key, title, summary FROM ai_docs"
    )
    conn.execute(
        "INSERT INTO context_fts (source_kind, source_id, title, body) SELECT 'todo', CAST(id AS TEXT), phase || ': ' || title, status || ' ' || notes FROM todos"
    )
    conn.execute(
        "INSERT INTO context_fts (source_kind, source_id, title, body) SELECT 'decision', topic, topic, summary || ' ' || refs || ' ' || tags FROM decisions"
    )
    conn.execute(
        "INSERT INTO context_fts (source_kind, source_id, title, body) SELECT 'prompt', CAST(id AS TEXT), distilled_intent, key_outcomes || ' ' || touched_repos || ' ' || touched_files FROM prompt_history"
    )


def upsert_ai_doc(conn: sqlite3.Connection, doc_key: str, title: str, category: str, text: str) -> None:
    clean = scrub_secrets(text)
    sha = hashlib.sha256(clean.encode("utf-8")).hexdigest()
    first_nonempty = next((ln.strip().lstrip("# ").strip() for ln in clean.splitlines() if ln.strip()), title)
    summary = f"{title} ({len(clean.splitlines())} lines): {first_nonempty}"[:240]
    conn.execute(
        """
        INSERT INTO ai_docs (doc_key, title, category, content_z, summary, sha256, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(doc_key) DO UPDATE SET
            title=excluded.title,
            category=excluded.category,
            content_z=excluded.content_z,
            summary=excluded.summary,
            sha256=excluded.sha256,
            updated_at=excluded.updated_at
        """,
        (doc_key, title, category, zcompress(clean), summary, sha, now_iso()),
    )


def upsert_decision(conn: sqlite3.Connection, topic: str, summary: str, refs: str = "", tags: str = "") -> None:
    conn.execute(
        """
        INSERT INTO decisions (topic, summary, refs, tags, updated_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(topic) DO UPDATE SET
            summary=excluded.summary,
            refs=excluded.refs,
            tags=excluded.tags,
            updated_at=excluded.updated_at
        """,
        (topic, scrub_secrets(summary), refs, tags, now_iso()),
    )


def parse_todo_markdown(raw: str) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    phase = "General"
    status_map = {"x": "done", "X": "done", " ": "pending", "~": "in_progress", "!": "pending"}
    cb_re = re.compile(r"^\s*-\s+\[([ xX~!])\]\s+(.*)$")
    sha_re = re.compile(r"\[([0-9a-f]{7,40})\]")
    for line in raw.splitlines():
        if line.startswith("## "):
            phase = line[3:].strip()[:120]
            continue
        m = cb_re.match(line)
        if not m:
            continue
        mark, body = m.group(1), scrub_secrets(m.group(2).strip())
        title = re.sub(r"\*\*([^*]+)\*\*", r"\1", body)[:220]
        sha_m = sha_re.search(body)
        commit_sha = sha_m.group(1) if sha_m else ""
        mentioned = [r for r in REPOS if r in body]
        items.append(
            {
                "phase": phase,
                "title": title,
                "status": status_map.get(mark, "pending"),
                "commit_sha": commit_sha,
                "repo": ",".join(mentioned),
                "notes": body if len(body) > len(title) else "",
            }
        )
    return items


def seed_default_rules(conn: sqlite3.Connection, root_ai_text: str | None = None) -> int:
    now = now_iso()
    mandatory_rules = [
        (
            "rule.token.boot_first",
            "token-discipline",
            100,
            "Always run `ai_brain.py boot --task \"<task>\"` at session start before opening files.",
            "Run `python3 tyyoj-infra/scripts/ai_brain.py boot --task \"<current user task>\"` first to auto-discover repo SHAs, rules, matched skills, relevant files/lines, open TODOs, and unresolved past errors.",
            "mandatory-policy",
        ),
        (
            "rule.token.use_matched_skills",
            "skills",
            95,
            "Decompress and apply every matched skill via `ai_brain.py skill-read <name>` before acting.",
            "Whenever `boot` or `skills --match` surfaces relevant skills for the active task, load the exact skill instructions via `python3 tyyoj-infra/scripts/ai_brain.py skill-read <name>` and follow them strictly.",
            "mandatory-policy",
        ),
        (
            "rule.token.selective_reads",
            "token-discipline",
            90,
            "Never dump files >200 lines; use `ai_brain.py query`, bounded `rg -m 20`, and ranged `sed -n 'a,bp'`.",
            "Preserve context budget: inspect symbols/routes with `ai_brain.py query \"<terms>\"`, search with `rg -n -m 20`, and read only targeted ranges rather than dumping full large files.",
            "mandatory-policy",
        ),
        (
            "rule.token.run_logged",
            "logging",
            90,
            "Run build/test/deploy commands via `run_logged.sh` so full compressed logs go directly to `exec_logs.db`.",
            "Invoke `tyyoj-infra/scripts/run_logged.sh <task_name> -- <command...>` (and use `TYYOJ_COMPACT_LOG=1` on heavy suites) so raw logs compress into `.ai_memory/exec_logs.db` and stdout stays <= 25 lines.",
            "mandatory-policy",
        ),
        (
            "rule.token.end_of_task_sync",
            "token-discipline",
            85,
            "Before finishing, update todos, record prompt/outcomes, resolve fixed errors, and run `rebuild && compact`.",
            "Update `todo-done` / `todo-add`, save outcomes via `record-prompt`, mark resolved errors via `log-resolve`, and run `ai_brain.py rebuild && ai_brain.py compact` before final delivery.",
            "mandatory-policy",
        ),
        (
            "rule.infra.podman_rootless_portability",
            "architecture",
            80,
            "Use rootless Podman only (zero Docker), bundle zero external CDNs, resolve TYYOJ_ROOT dynamically, and keep secrets/.ai_memory/*.db* untracked.",
            "Strictly no Docker, no external CDNs in frontend/docs, no hardcoded personal/workspace paths in tracked files, use Nginx `/api/` + `/socket.io/` ingress on Port 7729, and keep `.ai_memory/`, `*.db*`, `AI_REQUIREMENTS.md`, `TODO.md`, `GITHUB_AUDIT_REPORT.md`, and `.env*` ignored across all 9 repos.",
            "AI_REQUIREMENTS.md",
        ),
    ]
    count = 0
    for key, cat, prio, summary, body, src in mandatory_rules:
        conn.execute(
            """
            INSERT INTO rules (rule_key, category, priority, summary, body_z, source, enabled, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, 1, ?)
            ON CONFLICT(rule_key) DO UPDATE SET
                category=excluded.category,
                priority=excluded.priority,
                summary=excluded.summary,
                body_z=excluded.body_z,
                source=excluded.source,
                updated_at=excluded.updated_at
            """,
            (key, cat, prio, summary, zcompress(body), src, now),
        )
        count += 1

    if root_ai_text:
        section_re = re.compile(r"^##\s+([^\n]+)\n(.*?)(?=^##\s+|\Z)", re.MULTILINE | re.DOTALL)
        for m in section_re.finditer(root_ai_text):
            heading = m.group(1).strip()
            body = scrub_secrets(m.group(2).strip())
            if not body or "TASK CHECKLIST" in heading or "MVP SCOPE" in heading:
                continue
            slug = re.sub(r"[^a-z0-9]+", "_", heading.lower()).strip("_")[:48]
            rkey = f"rule.project.{slug}"
            first_line = next((ln.strip("-* ").strip() for ln in body.splitlines() if ln.strip()), heading)
            conn.execute(
                """
                INSERT INTO rules (rule_key, category, priority, summary, body_z, source, enabled, updated_at)
                VALUES (?, 'project-requirements', 70, ?, ?, 'AI_REQUIREMENTS.md', 1, ?)
                ON CONFLICT(rule_key) DO UPDATE SET
                    summary=excluded.summary,
                    body_z=excluded.body_z,
                    updated_at=excluded.updated_at
                """,
                (rkey, f"{heading}: {first_line}"[:200], zcompress(body), now),
            )
            count += 1
    return count


def sync_skills_rules_fts(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM skills_rules_fts")
    conn.execute(
        """
        INSERT INTO skills_rules_fts (entry_type, item_key, category, summary, triggers)
        SELECT
            'skill',
            s.name,
            s.scope,
            s.description,
            TRIM(s.triggers || ' ' || COALESCE((
                SELECT GROUP_CONCAT(r.rel_path, ' ')
                FROM skill_resources r
                WHERE r.skill_name = s.name
            ), ''))
        FROM skills s
        WHERE s.enabled = 1
        """
    )
    conn.execute(
        "INSERT INTO skills_rules_fts (entry_type, item_key, category, summary, triggers) "
        "SELECT 'rule', rule_key, category, summary, '' FROM rules WHERE enabled = 1"
    )


def migrate_ai_files(root: Path) -> dict[str, int]:
    now = now_iso()
    imported_docs = 0
    imported_todos = 0
    root_ai_text = ""

    ai_candidates: list[tuple[str, str, str, Path]] = []
    root_ai = root / "AI_REQUIREMENTS.md"
    if root_ai.is_file():
        ai_candidates.append(("root:AI_REQUIREMENTS.md", "TYYOJ Master AI Requirements", "requirements", root_ai))
    for repo in REPOS:
        sub_ai = root / repo / "AI_REQUIREMENTS.md"
        if sub_ai.is_file():
            ai_candidates.append((f"{repo}:AI_REQUIREMENTS.md", f"{repo} AI Requirements", "requirements", sub_ai))
    todo_path = root / "TODO.md"
    if todo_path.is_file():
        ai_candidates.append(("root:TODO.md", "TYYOJ Legacy Master Task Ledger", "todo_archive", todo_path))
    audit_path = root / "GITHUB_AUDIT_REPORT.md"
    if audit_path.is_file():
        ai_candidates.append(("root:GITHUB_AUDIT_REPORT.md", "GitHub 9-Repo Audit Report", "audit", audit_path))
    mdir = memory_dir(root)
    for md_file in sorted(mdir.glob("*.md")):
        ai_candidates.append((f"legacy:{md_file.name}", md_file.stem, "legacy_memory", md_file))

    expected_hashes: dict[str, str] = {}
    with closing(open_db(root, "context_memory.db")) as ctx_conn:
        for doc_key, title, cat, fpath in ai_candidates:
            txt = fpath.read_text(encoding="utf-8", errors="replace")
            if txt.strip().startswith("# TYYOJ Agent Session Bootstrap") and doc_key.endswith("AI_REQUIREMENTS.md"):
                continue
            if doc_key == "root:AI_REQUIREMENTS.md":
                root_ai_text = txt
            clean = scrub_secrets(txt)
            expected_hashes[doc_key] = hashlib.sha256(clean.encode("utf-8")).hexdigest()
            upsert_ai_doc(ctx_conn, doc_key, title, cat, txt)
            imported_docs += 1

        if todo_path.is_file():
            todo_txt = todo_path.read_text(encoding="utf-8", errors="replace")
            existing_titles = {
                (r["phase"], r["title"])
                for r in ctx_conn.execute("SELECT phase, title FROM todos").fetchall()
            }
            for item in parse_todo_markdown(todo_txt):
                if (item["phase"], item["title"]) in existing_titles:
                    continue
                ctx_conn.execute(
                    """
                    INSERT INTO todos (phase, title, status, commit_sha, repo, notes, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item["phase"],
                        item["title"],
                        item["status"],
                        item["commit_sha"],
                        item["repo"],
                        item["notes"],
                        now,
                        now,
                    ),
                )
                existing_titles.add((item["phase"], item["title"]))
                imported_todos += 1

        # Seed core architectural invariants into `decisions`
        default_decisions = [
            (
                "tyyoj.architecture.ingress_and_ports",
                "Unified Nginx reverse proxy serves HTTP/API (/api/) and Socket.IO (/socket.io/) on Port 7729 in prod and Port 17729 in isolated tests; TCP Judge Bridge listens on 9999 (19999 test); IDE Runner isolated on internal 8090.",
                "tyyoj-infra/podman/podman-compose.prod.yml,tyyoj-infra/nginx.conf",
                "nginx,port7729,bridge,ide-runner",
            ),
            (
                "tyyoj.database.consolidated_sqlx",
                "All schema changes go into both migrations/001_consolidated_schema.sql and an idempotent incremental SQLx migration; legacy 001 SHA-384 digests are appended to LEGACY_CONSOLIDATED_SCHEMA_SHA384_LIST in tyyoj-backend/src/main.rs and tested in test_db_consolidated_migrations.sh.",
                "tyyoj-backend/migrations/001_consolidated_schema.sql,tyyoj-backend/src/main.rs,tyyoj-infra/scripts/test_db_consolidated_migrations.sh",
                "postgres,sqlx,migrations,checksum",
            ),
            (
                "tyyoj.security.rbac_and_redaction",
                "Privileged admin endpoints enforce owner/super_admin/is_superuser strictly (401 guest, 403 contestant/staff without global tier); public judge status strips container_name, auto_start, and crash fields; all errors/logs pass redact_secrets before DB persistence or HTTP shaping.",
                "tyyoj-backend/src/error.rs,tyyoj-backend/src/middleware/error_logger.rs,tyyoj-backend/src/api/admin_routes.rs",
                "rbac,security,redaction,error_id",
            ),
            (
                "tyyoj.judge.autostart_circuit_breaker",
                "Per-judge auto-start watchdog inspects judge_judge via Podman Unix socket, enters 25s verification + 3s stabilization, and on failure/404 trips auto_start=FALSE, auto_start_disabled_by_crash=TRUE, logs critical ERR-YYYYMMDD-XXXXXX to system_error_logs, and emits judge_status_update.",
                "tyyoj-backend/src/api/judge_watchdog.rs,tyyoj-backend/src/api/podman_socket.rs,tyyoj-backend/migrations/015_judge_autostart_crash_circuit_breaker.sql",
                "judge,watchdog,podman,circuit-breaker",
            ),
        ]
        for topic, summary, refs, tags in default_decisions:
            upsert_decision(ctx_conn, topic, summary, refs, tags)

        # Verify 100% SQLite integrity before removing redundant local files
        for dkey, exp_sha in expected_hashes.items():
            row = ctx_conn.execute("SELECT content_z, sha256 FROM ai_docs WHERE doc_key=?", (dkey,)).fetchone()
            if not row or row["sha256"] != exp_sha:
                raise RuntimeError(f"Integrity verification hash mismatch for {dkey}")
            decompressed = zdecompress(row["content_z"])
            if hashlib.sha256(decompressed.encode("utf-8")).hexdigest() != exp_sha:
                raise RuntimeError(f"Decompression round-trip check failed for {dkey}")

        rebuild_context_fts(ctx_conn)
        ctx_conn.commit()

    with closing(open_db(root, "skills_rules.db")) as sr_conn:
        rules_seeded = seed_default_rules(sr_conn, root_ai_text or None)
        sync_skills_rules_fts(sr_conn)
        sr_conn.commit()
    with closing(open_db(root, "code_index.db")):
        pass
    with closing(open_db(root, "exec_logs.db")):
        pass

    # Remove bulky redundant local AI-only files ONLY after verified DB persistence
    removed_files = 0
    for stale in [todo_path, audit_path, *sorted(mdir.glob("*.md"))]:
        if stale.exists():
            stale.unlink()
            removed_files += 1

    # Write concise <= 15-line bootstrap pointer stub at $TYYOJ_ROOT/AI_REQUIREMENTS.md
    # Keep concise gitignored stub in child repos only where needed by untracked/ignore parity tests without keeping bulky content.
    root_ai.write_text(BOOTSTRAP_POINTER_STUB, encoding="utf-8")
    for repo in REPOS:
        sub_ai = root / repo / "AI_REQUIREMENTS.md"
        if sub_ai.is_file():
            sub_ai.write_text(BOOTSTRAP_POINTER_STUB, encoding="utf-8")

    return {
        "docs_imported": imported_docs,
        "todos_imported": imported_todos,
        "rules_seeded": rules_seeded,
        "files_removed": removed_files,
    }


# ---------------------------------------------------------------------------
# Skill & Rule Scanner (`skills_rules.db`)
# ---------------------------------------------------------------------------

def parse_skill_markdown(raw: str, fallback_name: str) -> tuple[str, str, str, str]:
    text = raw.replace("\r\n", "\n").strip()
    name = fallback_name
    desc = ""
    triggers = ""
    body = text

    if text.startswith("---"):
        end_idx = text.find("\n---", 3)
        if end_idx != -1:
            fm = text[3:end_idx]
            body = text[end_idx + 4 :].strip()
            current_key = ""
            lines_fm = fm.splitlines()
            for ln in lines_fm:
                if re.match(r"^[A-Za-z0-9_-]+:\s*", ln):
                    k, v = ln.split(":", 1)
                    current_key = k.strip().lower()
                    val = v.strip().strip("'\"")
                    if current_key == "name" and val:
                        name = val
                    elif current_key == "description":
                        if val and val not in ("|", ">", "|-", ">-"):
                            desc = val
                    elif current_key in ("triggers", "trigger", "tags", "keywords") and val:
                        if val not in ("|", ">", "|-", ">-"):
                            triggers = val
                elif current_key == "description" and ln.startswith(" "):
                    desc = (desc + " " + ln.strip()).strip()
                elif current_key in ("triggers", "trigger", "tags", "keywords") and ln.strip().startswith("- "):
                    triggers = (triggers + ", " + ln.strip()[2:].strip()).strip(", ")

    if not desc:
        for ln in body.splitlines():
            clean = ln.strip().lstrip("# ").strip()
            if clean and not clean.startswith("<!--"):
                desc = clean[:220]
                break
    if not triggers:
        triggers = " ".join(re.findall(r"[A-Za-z0-9_-]{3,}", f"{name} {desc}")[:18])
    return name[:100], desc[:400], triggers[:300], body


SKILL_RESOURCE_TEXT_EXTS = {
    ".md",
    ".mdx",
    ".mdc",
    ".txt",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".sh",
    ".bash",
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".css",
    ".html",
    ".sql",
    ".rs",
}

GEMINI_EXCLUDE_FILES = {
    "antigravity-oauth-token",
    "installation_id",
    "last_check.timestamp",
    ".migrated",
}


def _format_display_path(fp: Path, root: Path, home: Path) -> str:
    try:
        return fp.relative_to(root).as_posix()
    except ValueError:
        pass
    try:
        return f"~/{fp.relative_to(home).as_posix()}"
    except ValueError:
        pass
    return str(fp)


def _safe_walk_files(scan_dir: Path, is_gemini: bool = False) -> list[Path]:
    found: list[Path] = []
    visited_realdirs: set[str] = set()
    for dp, dns, fns in os.walk(scan_dir, followlinks=True):
        real_dp = os.path.realpath(dp)
        if real_dp in visited_realdirs:
            dns[:] = []
            continue
        visited_realdirs.add(real_dp)

        kept_dirs: list[str] = []
        for d in sorted(dns):
            if d in SKIP_DIRS:
                continue
            if is_gemini and d in GEMINI_RUNTIME_SKIP_DIRS:
                continue
            sub_real = os.path.realpath(os.path.join(dp, d))
            if sub_real not in visited_realdirs:
                kept_dirs.append(d)
        dns[:] = kept_dirs

        for fn in sorted(fns):
            if fn in GEMINI_EXCLUDE_FILES:
                continue
            if is_gemini and (fn.endswith((".pb", ".pbtxt", ".lock")) or "oauth" in fn.lower()):
                continue
            if fn.startswith(".env") and fn != ".env.example":
                continue
            fp = Path(dp) / fn
            suf = fp.suffix.lower()
            if suf in BINARY_EXTS or suf == ".svg":
                continue
            try:
                if fp.stat().st_size > MAX_SKILL_RESOURCE_BYTES:
                    continue
            except OSError:
                continue
            found.append(fp)
    return found


def _classify_rule_category(rel_label: str) -> str:
    low = rel_label.lower()
    if ".skill-lock" in low:
        return "skill-lock"
    if "conversion_tools" in low:
        return "conversion-tools"
    if "/workflows/" in f"/{low}" or low.startswith("workflows/"):
        return "workflows"
    if "/prompts/" in f"/{low}" or low.startswith("prompts/"):
        return "prompts"
    if "/examples/" in f"/{low}" or low.startswith("examples/"):
        return "examples"
    if "/commands/" in f"/{low}" or low.startswith("commands/"):
        return "commands"
    if "/rules/" in f"/{low}" or low.endswith(".mdc") or ".cursorrules" in low:
        return "rules"
    return "workspace-rules"


def _is_rule_candidate(fp: Path, is_gemini: bool) -> bool:
    name = fp.name
    suf = fp.suffix.lower()
    special_names = {
        "AGENTS.md",
        "CLAUDE.md",
        "GEMINI.md",
        ".cursorrules",
        "copilot-instructions.md",
        "AI_REQUIREMENTS.md",
        ".skill-lock.json",
        "CONVERSION_PROCESS.md",
        "requirements.txt",
    }
    if is_gemini:
        posix = fp.as_posix().lower()
        return (
            name in {"AGENTS.md", "CLAUDE.md", "GEMINI.md", "copilot-instructions.md"}
            or suf == ".mdc"
            or (
                suf in SKILL_RESOURCE_TEXT_EXTS
                and any(seg in posix for seg in ("/rules/", "/workflows/", "/prompts/", "/commands/", "/examples/", "/guidelines"))
            )
        )
    return name in special_names or suf in SKILL_RESOURCE_TEXT_EXTS


def scan_skills_and_rules(root: Path, extra_skill_dirs: list[str] | None = None) -> dict[str, int]:
    home = Path.home()
    scan_roots: list[tuple[str, Path, bool]] = []
    standalone_rule_files: list[tuple[str, str, Path]] = []

    def _add_root(scope: str, path_obj: Path, is_gemini_flag: bool = False) -> None:
        if path_obj.is_dir():
            scan_roots.append((scope, path_obj, is_gemini_flag))

    # Global home directories (lowest priority so workspace/repo overrides if duplicate name)
    _add_root("global", home / ".gemini", True)
    _add_root("global", home / ".cursor", False)
    _add_root("global", home / ".codex", False)
    _add_root("global", home / ".claude", False)
    _add_root("global", home / ".agent", False)
    _add_root("global", home / ".agents", False)

    env_extras = [d.strip() for d in os.environ.get("AI_BRAIN_SKILL_DIRS", "").split(":") if d.strip()]
    for raw_dir in [*env_extras, *(extra_skill_dirs or [])]:
        p = Path(raw_dir).expanduser().resolve()
        if not p.is_dir():
            continue
        scope = "global"
        try:
            rel_ws = p.relative_to(root).as_posix()
            first_part = rel_ws.split("/", 1)[0]
            scope = f"repo:{first_part}" if first_part in REPOS and first_part != "tyyoj" else "workspace"
        except ValueError:
            pass
        _add_root(scope, p, ".gemini" in p.parts)

    for repo in REPOS:
        rpath = root / repo
        if not rpath.is_dir():
            continue
        rscope = f"repo:{repo}"
        for sub in (".agents", ".agent", ".claude", ".cursor"):
            _add_root(rscope, rpath / sub, False)
        for rname in (".cursorrules", "AGENTS.md", "CLAUDE.md", ".github/copilot-instructions.md", "AI_REQUIREMENTS.md"):
            rf = rpath / rname
            if rf.is_file():
                standalone_rule_files.append((rscope, rname, rf))

    for sub in (".agents", ".agent", ".claude", ".cursor"):
        _add_root("workspace", root / sub, False)
    for rname in (".cursorrules", "AGENTS.md", "CLAUDE.md", ".github/copilot-instructions.md", "AI_REQUIREMENTS.md"):
        rf = root / rname
        if rf.is_file():
            standalone_rule_files.append(("workspace", rname, rf))

    # Deduplicate scan roots by realpath while preserving highest-priority scope
    dedup_roots: dict[str, tuple[str, Path, bool]] = {}
    for scope, sdir, is_gem in scan_roots:
        rkey = os.path.realpath(sdir)
        dedup_roots[rkey] = (scope, sdir, is_gem)

    now = now_iso()
    # name -> (disp_path, scope, desc, triggers, clean_body, sha, skill_dir, skill_realdir)
    seen_skills: dict[str, tuple[str, str, str, str, str, str, Path, Path]] = {}
    claimed_skill_realdirs: set[Path] = set()
    walked_by_root: list[tuple[str, Path, bool, list[Path]]] = []

    for scope, sdir, is_gem in dedup_roots.values():
        files = _safe_walk_files(sdir, is_gemini=is_gem)
        walked_by_root.append((scope, sdir, is_gem, files))
        for fp in files:
            if fp.name != "SKILL.md":
                continue
            try:
                raw = fp.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if "\x00" in raw[:1024]:
                continue
            skill_dir = fp.parent
            skill_real = Path(os.path.realpath(skill_dir))
            claimed_skill_realdirs.add(skill_real)

            name, desc, triggers, body = parse_skill_markdown(raw, skill_dir.name)
            clean_body = scrub_secrets(body)
            sha = hashlib.sha256(clean_body.encode("utf-8")).hexdigest()
            if name in seen_skills and scope == "global" and seen_skills[name][1] != "global":
                continue
            disp_path = _format_display_path(fp, root, home)
            seen_skills[name] = (disp_path, scope, desc, triggers, clean_body, sha, skill_dir, skill_real)

    # Collect standalone rule/workflow/prompt/instruction files outside claimed skill subtrees
    for scope, sdir, is_gem, files in walked_by_root:
        for fp in files:
            if fp.name == "SKILL.md":
                continue
            fp_real = Path(os.path.realpath(fp))
            if any(sd == fp_real.parent or sd in fp_real.parents for sd in claimed_skill_realdirs):
                continue
            if not _is_rule_candidate(fp, is_gem):
                continue
            try:
                rel_lbl = fp.relative_to(sdir).as_posix()
            except ValueError:
                rel_lbl = fp.name
            standalone_rule_files.append((scope, f"{sdir.name}/{rel_lbl}", fp))

    resources_total = 0
    with closing(open_db(root, "skills_rules.db")) as conn:
        seed_default_rules(conn)

        for name, (spath, scope, desc, triggers, body, sha, skill_dir, _) in seen_skills.items():
            conn.execute(
                """
                INSERT INTO skills (name, source_path, scope, description, triggers, body_z, sha256, enabled, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                ON CONFLICT(name) DO UPDATE SET
                    source_path=excluded.source_path,
                    scope=excluded.scope,
                    description=excluded.description,
                    triggers=excluded.triggers,
                    body_z=excluded.body_z,
                    sha256=excluded.sha256,
                    enabled=1,
                    updated_at=excluded.updated_at
                """,
                (name, spath, scope, desc, triggers, zcompress(body), sha, now),
            )

            existing_res = {
                r["rel_path"]: r["sha256"]
                for r in conn.execute("SELECT rel_path, sha256 FROM skill_resources WHERE skill_name = ?", (name,)).fetchall()
            }
            active_res_paths: set[str] = set()
            for rfp in _safe_walk_files(skill_dir, is_gemini=False):
                if rfp.name == "SKILL.md":
                    continue
                if rfp.suffix.lower() not in SKILL_RESOURCE_TEXT_EXTS and rfp.name not in ("Dockerfile", "Containerfile", "Makefile", "LICENSE", "README", "requirements.txt"):
                    continue
                try:
                    raw_res_bytes = rfp.read_bytes()
                except OSError:
                    continue
                if b"\x00" in raw_res_bytes[:1024]:
                    continue
                rel_res = rfp.relative_to(skill_dir).as_posix()
                clean_res = scrub_secrets(raw_res_bytes.decode("utf-8", errors="replace"))
                res_sha = hashlib.sha256(clean_res.encode("utf-8")).hexdigest()
                active_res_paths.add(rel_res)
                if existing_res.get(rel_res) != res_sha:
                    conn.execute(
                        """
                        INSERT INTO skill_resources (skill_name, rel_path, content_z, sha256, updated_at)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(skill_name, rel_path) DO UPDATE SET
                            content_z=excluded.content_z,
                            sha256=excluded.sha256,
                            updated_at=excluded.updated_at
                        """,
                        (name, rel_res, zcompress(clean_res), res_sha, now),
                    )
            for stale_rel in set(existing_res.keys()) - active_res_paths:
                conn.execute("DELETE FROM skill_resources WHERE skill_name = ? AND rel_path = ?", (name, stale_rel))

        # Remove stale skills no longer present in any scanned location
        existing_skill_names = {r["name"] for r in conn.execute("SELECT name FROM skills").fetchall()}
        for stale_skill in existing_skill_names - set(seen_skills.keys()):
            conn.execute("DELETE FROM skills WHERE name = ?", (stale_skill,))
            conn.execute("DELETE FROM skill_resources WHERE skill_name = ?", (stale_skill,))

        rules_scanned = 0
        for scope, label, rf in standalone_rule_files:
            try:
                raw_rule = rf.read_bytes()
            except OSError:
                continue
            if b"\x00" in raw_rule[:1024]:
                continue
            rtext = scrub_secrets(raw_rule.decode("utf-8", errors="replace"))
            if not rtext.strip():
                continue
            if rtext.strip().startswith("# TYYOJ Agent Session Bootstrap") and rf.name == "AI_REQUIREMENTS.md":
                continue
            clean_label = re.sub(r"[^A-Za-z0-9_.-]+", "_", label).strip("_")
            rkey = f"rule.file.{scope.replace(':', '_')}.{clean_label}"[:180]
            cat = _classify_rule_category(label)
            prio = 75 if scope != "global" else 65
            summary = next((ln.strip("#* ").strip() for ln in rtext.splitlines() if ln.strip()), label)[:200]
            disp_src = _format_display_path(rf, root, home)
            conn.execute(
                """
                INSERT INTO rules (rule_key, category, priority, summary, body_z, source, enabled, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 1, ?)
                ON CONFLICT(rule_key) DO UPDATE SET
                    category=excluded.category,
                    priority=excluded.priority,
                    summary=excluded.summary,
                    body_z=excluded.body_z,
                    source=excluded.source,
                    updated_at=excluded.updated_at
                """,
                (rkey, cat, prio, summary, zcompress(rtext), disp_src, now),
            )
            rules_scanned += 1

        sync_skills_rules_fts(conn)
        conn.commit()
        total_skills = conn.execute("SELECT COUNT(*) FROM skills WHERE enabled = 1").fetchone()[0]
        resources_total = conn.execute("SELECT COUNT(*) FROM skill_resources").fetchone()[0]
        total_rules = conn.execute("SELECT COUNT(*) FROM rules WHERE enabled = 1").fetchone()[0]

    return {
        "skills_total": total_skills,
        "skill_resources_total": resources_total,
        "rules_total": total_rules,
        "external_rule_files": rules_scanned,
    }


# ---------------------------------------------------------------------------
# Execution Log Storage & Compression (`exec_logs.db`)
# ---------------------------------------------------------------------------

def summarize_log_run(clean_text: str, exit_code: int) -> tuple[str, str]:
    lines = clean_text.splitlines()
    err_lines: list[str] = []
    seen_err: set[str] = set()
    for ln in lines:
        if ERROR_LINE_RE.search(ln):
            sig = ln.strip()[:220]
            if sig and sig not in seen_err:
                seen_err.add(sig)
                err_lines.append(sig)
            if len(err_lines) >= 25:
                break
    if exit_code == 0:
        tail = [ln for ln in lines[-12:] if ln.strip()]
        summary = "\n".join(tail)[:2000]
    else:
        chosen = err_lines[:15] or [ln for ln in lines[-15:] if ln.strip()]
        summary = "\n".join(chosen)[:2000]
    return summary, "\n".join(err_lines[:15])


def ingest_exec_log(
    root: Path,
    task_name: str,
    command: str,
    cwd: str,
    exit_code: int,
    duration_ms: int,
    raw_output: str,
) -> dict[str, int]:
    deduped, line_count = clean_and_dedupe_log(raw_output)
    raw_bytes = len(deduped.encode("utf-8"))
    blob = zcompress(deduped)
    comp_bytes = len(blob)
    summary_text, error_sigs = summarize_log_run(deduped, exit_code)
    clean_cmd = scrub_secrets(command)[:500]
    now = now_iso()

    with closing(open_db(root, "exec_logs.db")) as conn:
        cur = conn.execute(
            """
            INSERT INTO exec_runs (
                task_name, command, cwd, exit_code, duration_ms, started_at,
                line_count, summary_text, error_signatures, raw_log_z,
                raw_bytes, compressed_bytes, resolved, resolution_note
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, '')
            """,
            (
                task_name[:120],
                clean_cmd,
                cwd[:300],
                exit_code,
                duration_ms,
                now,
                line_count,
                summary_text,
                error_sigs,
                blob,
                raw_bytes,
                comp_bytes,
            ),
        )
        run_id = int(cur.lastrowid or 0)
        conn.execute(
            "INSERT INTO exec_logs_fts (rowid, task_name, command, summary_text, error_signatures) VALUES (?, ?, ?, ?, ?)",
            (run_id, task_name[:120], clean_cmd, summary_text, error_sigs),
        )
        conn.commit()
        total_size = db_total_size_bytes(root / ".ai_memory" / "exec_logs.db")

    if total_size > 32 * 1024 * 1024:
        compact_databases(root, max_mb=32)

    return {
        "run_id": run_id,
        "raw_bytes": raw_bytes,
        "compressed_bytes": comp_bytes,
        "line_count": line_count,
    }


def db_total_size_bytes(db_path: Path) -> int:
    total = 0
    for p in (db_path, db_path.with_name(db_path.name + "-wal"), db_path.with_name(db_path.name + "-shm")):
        if p.exists():
            total += p.stat().st_size
    return total


def compact_databases(
    root: Path,
    max_mb: int = 32,
    pass_days: int = 7,
    pass_keep: int = 100,
    fail_days: int = 30,
) -> dict[str, object]:
    mdir = memory_dir(root)
    db_names = ["code_index.db", "context_memory.db", "skills_rules.db", "exec_logs.db"]
    before_total = sum(db_total_size_bytes(mdir / n) for n in db_names)

    pruned_blobs = 0
    pass_cutoff = (datetime.now(timezone.utc) - timedelta(days=pass_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    fail_cutoff = (datetime.now(timezone.utc) - timedelta(days=fail_days)).strftime("%Y-%m-%dT%H:%M:%SZ")

    raw_sum = 0
    comp_sum = 0
    with closing(open_db(root, "exec_logs.db")) as conn:
        # 1. Clear raw blobs on old PASS runs beyond retention age or latest `pass_keep`
        pass_keep_ids = {
            r[0]
            for r in conn.execute(
                "SELECT id FROM exec_runs WHERE exit_code = 0 ORDER BY id DESC LIMIT ?",
                (pass_keep,),
            ).fetchall()
        }
        pass_candidates = conn.execute(
            "SELECT id, started_at FROM exec_runs WHERE exit_code = 0 AND raw_log_z IS NOT NULL"
        ).fetchall()
        for row in pass_candidates:
            rid = row["id"]
            if rid not in pass_keep_ids or row["started_at"] < pass_cutoff:
                conn.execute("UPDATE exec_runs SET raw_log_z = NULL, compressed_bytes = 0 WHERE id = ?", (rid,))
                pruned_blobs += 1

        # 2. Clear raw blobs on resolved FAIL runs past `fail_days`
        cur_fail = conn.execute(
            """
            UPDATE exec_runs SET raw_log_z = NULL, compressed_bytes = 0
            WHERE exit_code != 0 AND resolved = 1 AND raw_log_z IS NOT NULL AND started_at < ?
            """,
            (fail_cutoff,),
        )
        pruned_blobs += cur_fail.rowcount if cur_fail.rowcount > 0 else 0
        conn.commit()

        # 3. Hard size budget enforcement (`max_mb` for exec_logs.db)
        budget_bytes = max_mb * 1024 * 1024
        if db_total_size_bytes(mdir / "exec_logs.db") > budget_bytes:
            # First evict remaining PASS blobs oldest-first, then resolved FAIL blobs oldest-first
            for order_sql in (
                "SELECT id FROM exec_runs WHERE exit_code = 0 AND raw_log_z IS NOT NULL ORDER BY id ASC",
                "SELECT id FROM exec_runs WHERE exit_code != 0 AND resolved = 1 AND raw_log_z IS NOT NULL ORDER BY id ASC",
            ):
                if db_total_size_bytes(mdir / "exec_logs.db") <= budget_bytes:
                    break
                for row in conn.execute(order_sql).fetchall():
                    conn.execute("UPDATE exec_runs SET raw_log_z = NULL, compressed_bytes = 0 WHERE id = ?", (row["id"],))
                    pruned_blobs += 1
                    conn.commit()
                    if pruned_blobs % 10 == 0:
                        conn.execute("PRAGMA incremental_vacuum")
                        if db_total_size_bytes(mdir / "exec_logs.db") <= budget_bytes:
                            break

        sums = conn.execute(
            "SELECT COALESCE(SUM(raw_bytes), 0), COALESCE(SUM(compressed_bytes), 0) FROM exec_runs WHERE raw_log_z IS NOT NULL"
        ).fetchone()
        raw_sum, comp_sum = int(sums[0]), int(sums[1])
        conn.execute("INSERT INTO exec_logs_fts(exec_logs_fts) VALUES('optimize')")
        conn.commit()

    for n in db_names:
        with closing(open_db(root, n)) as c:
            if n == "code_index.db":
                c.execute("INSERT INTO symbols_fts(symbols_fts) VALUES('optimize')")
            elif n == "context_memory.db":
                c.execute("INSERT INTO context_fts(context_fts) VALUES('optimize')")
            elif n == "skills_rules.db":
                c.execute("INSERT INTO skills_rules_fts(skills_rules_fts) VALUES('optimize')")
            c.commit()
            c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            freelist = c.execute("PRAGMA freelist_count").fetchone()[0]
            page_cnt = max(1, c.execute("PRAGMA page_count").fetchone()[0])
            c.execute("PRAGMA incremental_vacuum")
            if pruned_blobs > 0 or (freelist / page_cnt) > 0.15:
                c.execute("VACUUM")
            c.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    after_total = sum(db_total_size_bytes(mdir / n) for n in db_names)
    ratio = (raw_sum / comp_sum) if comp_sum > 0 else 0.0
    return {
        "before_bytes": before_total,
        "after_bytes": after_total,
        "pruned_blobs": pruned_blobs,
        "active_raw_bytes": raw_sum,
        "active_compressed_bytes": comp_sum,
        "compression_ratio": round(ratio, 2),
        "per_db_kb": {n: round(db_total_size_bytes(mdir / n) / 1024.0, 1) for n in db_names},
    }


# ---------------------------------------------------------------------------
# Retrieval CLI (`boot`, `query`, `skills`, `skill-read`, `errors`, `log-read`, ...)
# ---------------------------------------------------------------------------

def cmd_boot(root: Path, task: str, max_lines: int) -> None:
    lines: list[str] = []
    lines.append(f"=== TYYOJ AI BRAIN BOOT (task: {task[:90]}) ===")

    # 1. Compact 9-repo status + active production health check
    with closing(open_db(root, "code_index.db")) as code_conn:
        repos = code_conn.execute("SELECT name, branch, head_sha, file_count FROM repos ORDER BY name").fetchall()
        repo_bits = [f"{r['name']}@{r['head_sha'] or '?'}({r['file_count']})" for r in repos]
        lines.append("[Repos] " + (" | ".join(repo_bits) if repo_bits else "unindexed (run rebuild)"))

        # 4a. Top 5 code symbols matching task
        expr = fts_query_expr(task)
        sym_hits: list[sqlite3.Row] = []
        if expr:
            sym_hits = code_conn.execute(
                """
                SELECT s.repo, s.rel_path, s.kind, s.name, s.start_line, s.end_line
                FROM symbols_fts f
                JOIN symbols s ON s.id = f.rowid
                WHERE symbols_fts MATCH ?
                ORDER BY f.rank
                LIMIT 5
                """,
                (expr,),
            ).fetchall()

    # Check live containers count cheaply if podman exists
    try:
        ps = subprocess.run(
            ["podman", "ps", "--filter", "name=tyyoj-", "--format", "{{.Names}}:{{.State}}"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        if ps.returncode == 0 and ps.stdout.strip():
            running_n = sum(1 for ln in ps.stdout.splitlines() if ":running" in ln)
            lines.append(f"[Runtime] Podman running containers={running_n}/{len(ps.stdout.splitlines())}")
    except Exception:
        pass

    # 2. Top-priority active rules & matched skills
    with closing(open_db(root, "skills_rules.db")) as sr_conn:
        top_rules = sr_conn.execute(
            "SELECT rule_key, priority, summary FROM rules WHERE enabled = 1 ORDER BY priority DESC, rule_key ASC LIMIT 6"
        ).fetchall()
        lines.append("[Rules]")
        for r in top_rules:
            lines.append(f"  - ({r['priority']}) {r['rule_key']}: {r['summary']}")

        expr = fts_query_expr(task)
        matched_skills: list[sqlite3.Row] = []
        if expr:
            matched_skills = sr_conn.execute(
                """
                SELECT s.name, s.scope, s.description
                FROM skills_rules_fts f
                JOIN skills s ON s.name = f.item_key
                WHERE f.entry_type = 'skill' AND skills_rules_fts MATCH ?
                ORDER BY rank
                LIMIT 5
                """,
                (expr,),
            ).fetchall()
        lines.append("[Matched Skills]")
        if matched_skills:
            for sk in matched_skills:
                lines.append(f"  - {sk['name']} [{sk['scope']}]: {sk['description'][:130]} -> skill-read {sk['name']}")
        else:
            lines.append("  - (none matched; run `ai_brain.py skills --match ...` if needed)")

    # 3. Symbols, decisions/prompt_history & open TODOs
    lines.append("[Relevant Code Symbols]")
    if sym_hits:
        for s in sym_hits:
            lines.append(f"  - {s['repo']}/{s['rel_path']}:{s['start_line']}-{s['end_line']} [{s['kind']} {s['name']}]")
    else:
        lines.append("  - (no symbol matches)")

    with closing(open_db(root, "context_memory.db")) as ctx_conn:
        expr = fts_query_expr(task)
        ctx_hits: list[sqlite3.Row] = []
        if expr:
            ctx_hits = ctx_conn.execute(
                "SELECT source_kind, source_id, title, body FROM context_fts WHERE context_fts MATCH ? ORDER BY rank LIMIT 5",
                (expr,),
            ).fetchall()
        lines.append("[Decisions & History]")
        if ctx_hits:
            for c in ctx_hits:
                snippet = c["body"].replace("\n", " ")[:130]
                lines.append(f"  - [{c['source_kind']}#{c['source_id']}] {c['title'][:65]} :: {snippet}")
        else:
            lines.append("  - (no matching history/decisions yet)")

        open_todos = ctx_conn.execute(
            "SELECT id, phase, title, status FROM todos WHERE status IN ('pending','in_progress') ORDER BY id DESC LIMIT 6"
        ).fetchall()
        lines.append(f"[Open TODOs ({len(open_todos)})]")
        for td in open_todos:
            lines.append(f"  - #{td['id']} [{td['status']}] {td['title'][:110]}")

    # 5. Unresolved past errors in exec_logs.db matching task
    with closing(open_db(root, "exec_logs.db")) as log_conn:
        expr = fts_query_expr(task)
        err_hits: list[sqlite3.Row] = []
        if expr:
            err_hits = log_conn.execute(
                """
                SELECT e.id, e.task_name, e.exit_code, e.started_at, e.error_signatures
                FROM exec_logs_fts f
                JOIN exec_runs e ON e.id = f.rowid
                WHERE e.exit_code != 0 AND e.resolved = 0 AND exec_logs_fts MATCH ?
                ORDER BY e.id DESC
                LIMIT 5
                """,
                (expr,),
            ).fetchall()
        if not err_hits:
            err_hits = log_conn.execute(
                "SELECT id, task_name, exit_code, started_at, error_signatures FROM exec_runs WHERE exit_code != 0 AND resolved = 0 ORDER BY id DESC LIMIT 3"
            ).fetchall()
        lines.append("[Unresolved Past Exec Errors]")
        if err_hits:
            for e in err_hits:
                first_sig = (e["error_signatures"] or "").splitlines()[0:1]
                sig_txt = first_sig[0][:110] if first_sig else ""
                lines.append(
                    f"  - run #{e['id']} [{e['task_name']} exit={e['exit_code']} @ {e['started_at']}]: {sig_txt} -> log-read {e['id']}"
                )
        else:
            lines.append("  - (none unresolved)")

    print("\n".join(lines[:max_lines]))


def cmd_query(root: Path, terms: str, repo: str | None, kind: str | None, limit: int) -> None:
    with closing(open_db(root, "code_index.db")) as conn:
        expr = fts_query_expr(terms)
        clauses = []
        params: list[object] = []
        if expr:
            clauses.append("symbols_fts MATCH ?")
            params.append(expr)
        if repo:
            clauses.append("s.repo = ?")
            params.append(repo)
        if kind:
            clauses.append("s.kind = ?")
            params.append(kind)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        order_sql = "ORDER BY f.rank" if expr else ""
        sql = (
            "SELECT s.repo, s.rel_path, s.kind, s.name, s.start_line, s.end_line, s.signature "
            "FROM symbols_fts f JOIN symbols s ON s.id = f.rowid "
            f"{where_sql} {order_sql} LIMIT ?"
        )
        params.append(limit)
        rows = conn.execute(sql, params).fetchall()
        if not rows and not expr:
            rows = conn.execute(
                "SELECT repo, rel_path, kind, name, start_line, end_line, signature FROM symbols LIMIT ?",
                (limit,),
            ).fetchall()
        for r in rows:
            print(f"{r['repo']}/{r['rel_path']}:{r['start_line']}-{r['end_line']} [{r['kind']} {r['name']}] {r['signature']}")


def cmd_skills(root: Path, match_kw: str, limit: int | None = None, list_all: bool = False) -> None:
    eff_limit = limit if limit is not None else (10000 if list_all else 5)
    with closing(open_db(root, "skills_rules.db")) as conn:
        expr = fts_query_expr(match_kw) if (match_kw and not list_all) else ""
        if expr:
            rows = conn.execute(
                """
                SELECT s.name, s.scope, s.description, s.triggers,
                       (SELECT COUNT(*) FROM skill_resources r WHERE r.skill_name = s.name) AS res_cnt
                FROM skills_rules_fts f
                JOIN skills s ON s.name = f.item_key
                WHERE f.entry_type = 'skill' AND skills_rules_fts MATCH ?
                ORDER BY rank
                LIMIT ?
                """,
                (expr, eff_limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT s.name, s.scope, s.description, s.triggers,
                       (SELECT COUNT(*) FROM skill_resources r WHERE r.skill_name = s.name) AS res_cnt
                FROM skills s
                WHERE s.enabled = 1
                ORDER BY s.name
                LIMIT ?
                """,
                (eff_limit,),
            ).fetchall()
        for r in rows:
            res_tag = f" ({r['res_cnt']} resources)" if r["res_cnt"] else ""
            if list_all:
                print(f"- {r['name']} [{r['scope']}{res_tag}]: {r['description'][:120]}")
            else:
                print(f"- {r['name']} [{r['scope']}{res_tag}]: {r['description']}\n  triggers: {r['triggers']}")
        if list_all:
            rules_rows = conn.execute(
                "SELECT rule_key, category, source, summary FROM rules WHERE enabled = 1 ORDER BY priority DESC, rule_key ASC"
            ).fetchall()
            print(f"\n=== Rules ({len(rules_rows)}) ===")
            for rr in rules_rows:
                print(f"- {rr['rule_key']} [{rr['category']} @ {rr['source']}]: {rr['summary'][:120]}")


def cmd_skill_read(root: Path, name: str, with_resources: bool = False) -> int:
    with closing(open_db(root, "skills_rules.db")) as conn:
        row = conn.execute("SELECT name, scope, source_path, body_z FROM skills WHERE name = ?", (name,)).fetchone()
        if not row:
            print(f"Skill '{name}' not found in skills_rules.db.", file=sys.stderr)
            return 1
        print(f"# Skill: {row['name']} ({row['scope']}: {row['source_path']})\n")
        print(zdecompress(row["body_z"]))
        res_rows = conn.execute(
            "SELECT rel_path, content_z FROM skill_resources WHERE skill_name = ? ORDER BY rel_path",
            (name,),
        ).fetchall()
        if with_resources and res_rows:
            for r in res_rows:
                print(f"\n---\n## Resource: {r['rel_path']}\n")
                print(zdecompress(r["content_z"]))
        elif res_rows:
            print(f"\n[skill_resources: {len(res_rows)} supplementary files stored — pass --with-resources to view]")
        return 0


def cmd_errors(root: Path, unresolved: bool, task: str | None, limit: int) -> None:
    with closing(open_db(root, "exec_logs.db")) as conn:
        clauses = ["exit_code != 0"]
        params: list[object] = []
        if unresolved:
            clauses.append("resolved = 0")
        if task:
            clauses.append("task_name = ?")
            params.append(task)
        sql = (
            "SELECT id, task_name, exit_code, duration_ms, started_at, resolved, error_signatures, resolution_note "
            f"FROM exec_runs WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT ?"
        )
        params.append(limit)
        rows = conn.execute(sql, params).fetchall()
        if not rows:
            print("(no matching error runs)")
            return
        for r in rows:
            state = "RESOLVED" if r["resolved"] else "UNRESOLVED"
            first_sig = (r["error_signatures"] or "").splitlines()[:2]
            print(f"run_id={r['id']} [{state}] task={r['task_name']} exit={r['exit_code']} dur={r['duration_ms']}ms @ {r['started_at']}")
            for sig in first_sig:
                print(f"  {sig}")
            if r["resolution_note"]:
                print(f"  note: {r['resolution_note']}")


def cmd_log_read(root: Path, run_id: int, grep_pat: str | None, head_n: int | None, tail_n: int | None) -> int:
    with closing(open_db(root, "exec_logs.db")) as conn:
        row = conn.execute(
            "SELECT id, task_name, exit_code, started_at, raw_log_z, summary_text FROM exec_runs WHERE id = ?",
            (run_id,),
        ).fetchone()
        if not row:
            print(f"Run ID {run_id} not found.", file=sys.stderr)
            return 1
        text = zdecompress(row["raw_log_z"]) if row["raw_log_z"] else row["summary_text"]
        lines = text.splitlines()
        if grep_pat:
            rx = re.compile(grep_pat, re.IGNORECASE)
            lines = [f"L{idx}: {ln}" for idx, ln in enumerate(lines, 1) if rx.search(ln)]
        if head_n is not None and head_n > 0:
            lines = lines[:head_n]
        if tail_n is not None and tail_n > 0:
            lines = lines[-tail_n:]
        print(f"=== run #{row['id']} task={row['task_name']} exit={row['exit_code']} lines={len(lines)} ===")
        print("\n".join(lines[:200]))
        return 0


def cmd_log_resolve(root: Path, run_id: int, note: str) -> int:
    with closing(open_db(root, "exec_logs.db")) as conn:
        cur = conn.execute(
            "UPDATE exec_runs SET resolved = 1, resolution_note = ? WHERE id = ?",
            (scrub_secrets(note)[:400], run_id),
        )
        conn.commit()
        if cur.rowcount == 0:
            print(f"Run ID {run_id} not found.", file=sys.stderr)
            return 1
    print(f"Resolved run #{run_id}: {note}")
    return 0


def cmd_record_prompt(
    root: Path,
    intent: str,
    prompt_text: str,
    outcomes: str,
    repos: str,
    files: str,
    session_tag: str,
) -> int:
    clean_prompt = scrub_secrets(prompt_text)
    clean_intent = scrub_secrets(intent)[:300]
    clean_outcomes = scrub_secrets(outcomes)[:1500]
    with closing(open_db(root, "context_memory.db")) as conn:
        cur = conn.execute(
            """
            INSERT INTO prompt_history (
                session_tag, user_prompt_z, distilled_intent, key_outcomes,
                touched_repos, touched_files, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                session_tag[:64],
                zcompress(clean_prompt),
                clean_intent,
                clean_outcomes,
                repos[:300],
                files[:600],
                now_iso(),
            ),
        )
        pid = int(cur.lastrowid or 0)
        rebuild_context_fts(conn)
        conn.commit()
    print(f"Recorded prompt_history #{pid}: {clean_intent}")
    return 0


def cmd_todo_add(root: Path, title: str, phase: str, repo: str, notes: str) -> int:
    now = now_iso()
    with closing(open_db(root, "context_memory.db")) as conn:
        cur = conn.execute(
            """
            INSERT INTO todos (phase, title, status, commit_sha, repo, notes, created_at, updated_at)
            VALUES (?, ?, 'pending', '', ?, ?, ?, ?)
            """,
            (phase[:120], scrub_secrets(title)[:240], repo[:120], scrub_secrets(notes)[:600], now, now),
        )
        tid = int(cur.lastrowid or 0)
        rebuild_context_fts(conn)
        conn.commit()
    print(f"Added todo #{tid}: {title}")
    return 0


def cmd_todo_done(root: Path, todo_id: int, commit_sha: str, notes: str) -> int:
    with closing(open_db(root, "context_memory.db")) as conn:
        cur = conn.execute(
            """
            UPDATE todos
            SET status = 'done',
                commit_sha = COALESCE(NULLIF(?, ''), commit_sha),
                notes = CASE WHEN ? != '' THEN ? ELSE notes END,
                updated_at = ?
            WHERE id = ?
            """,
            (commit_sha[:40], notes, scrub_secrets(notes)[:600], now_iso(), todo_id),
        )
        if cur.rowcount == 0:
            print(f"Todo #{todo_id} not found.", file=sys.stderr)
            return 1
        rebuild_context_fts(conn)
        conn.commit()
    print(f"Marked todo #{todo_id} done.")
    return 0


def cmd_todo_list(root: Path, status: str) -> None:
    with closing(open_db(root, "context_memory.db")) as conn:
        if status == "all":
            rows = conn.execute("SELECT id, phase, title, status, commit_sha, repo FROM todos ORDER BY id DESC LIMIT 40").fetchall()
        else:
            rows = conn.execute(
                "SELECT id, phase, title, status, commit_sha, repo FROM todos WHERE status = ? ORDER BY id DESC LIMIT 40",
                (status,),
            ).fetchall()
        for r in rows:
            sha = f" [{r['commit_sha']}]" if r["commit_sha"] else ""
            rep = f" ({r['repo']})" if r["repo"] else ""
            print(f"#{r['id']} [{r['status']}] {r['phase']} :: {r['title']}{rep}{sha}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="TYYOJ Split SQLite AI Brain CLI")
    p.add_argument("--root", default="", help="Override workspace root (defaults to TYYOJ_ROOT / script parent)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s_mig = sub.add_parser("migrate-ai-files", help="Import AI_REQUIREMENTS.md, TODO.md, GITHUB_AUDIT_REPORT.md into SQLite")
    s_mig.set_defaults(_fn="migrate")

    s_scan = sub.add_parser("scan-skills", help="Recursively scan workspace and home agent skills, resources & rules into skills_rules.db")
    s_scan.add_argument("--extra-skill-dir", action="append", default=[], help="Additional skill/rule directory to scan recursively")
    s_scan.set_defaults(_fn="scan")

    s_reb = sub.add_parser("rebuild", help="Incrementally rebuild code_index.db across all 9 repos")
    s_reb.add_argument("--full", action="store_true")
    s_reb.set_defaults(_fn="rebuild")

    s_boot = sub.add_parser("boot", help="Compact session bootstrap summary tailored to <task>")
    s_boot.add_argument("--task", required=True)
    s_boot.add_argument("--max-lines", type=int, default=120)
    s_boot.set_defaults(_fn="boot")

    s_q = sub.add_parser("query", help="Selective code/route search in code_index.db")
    s_q.add_argument("terms")
    s_q.add_argument("--repo", default=None)
    s_q.add_argument("--kind", default=None)
    s_q.add_argument("--limit", type=int, default=15)
    s_q.set_defaults(_fn="query")

    s_sk = sub.add_parser("skills", help="Search or list installed skills & rules in skills_rules.db")
    s_sk.add_argument("--match", default="")
    s_sk.add_argument("--list", action="store_true", dest="list_all", help="List all ingested skills & rules")
    s_sk.add_argument("--limit", type=int, default=None)
    s_sk.set_defaults(_fn="skills")

    s_sr = sub.add_parser("skill-read", help="Read decompressed body of a single skill")
    s_sr.add_argument("name")
    s_sr.add_argument("--with-resources", action="store_true", help="Include decompressed supplementary files from skill_resources")
    s_sr.set_defaults(_fn="skill_read")

    s_ing = sub.add_parser("ingest-log", help="Ingest command output from --log-file or stdin into exec_logs.db")
    s_ing.add_argument("--task-name", required=True)
    s_ing.add_argument("--command", required=True)
    s_ing.add_argument("--cwd", default="")
    s_ing.add_argument("--exit-code", type=int, required=True)
    s_ing.add_argument("--duration-ms", type=int, default=0)
    s_ing.add_argument("--log-file", default="")
    s_ing.add_argument("--json", action="store_true")
    s_ing.set_defaults(_fn="ingest_log")

    s_err = sub.add_parser("errors", help="List historical error signatures from exec_logs.db")
    s_err.add_argument("--unresolved", action="store_true")
    s_err.add_argument("--task", default=None)
    s_err.add_argument("--limit", type=int, default=10)
    s_err.set_defaults(_fn="errors")

    s_lr = sub.add_parser("log-read", help="Read targeted lines/grep matches from a compressed log run")
    s_lr.add_argument("run_id", type=int)
    s_lr.add_argument("--grep", default=None)
    s_lr.add_argument("--head", type=int, default=None)
    s_lr.add_argument("--tail", type=int, default=None)
    s_lr.set_defaults(_fn="log_read")

    s_lres = sub.add_parser("log-resolve", help="Mark an exec_logs run resolved")
    s_lres.add_argument("run_id", type=int)
    s_lres.add_argument("--note", default="")
    s_lres.set_defaults(_fn="log_resolve")

    s_cmp = sub.add_parser("compact", help="Prune old blobs, optimize FTS5, and vacuum SQLite DBs")
    s_cmp.add_argument("--max-mb", type=int, default=int(os.environ.get("AI_BRAIN_EXEC_MAX_MB", "32")))
    s_cmp.add_argument("--pass-days", type=int, default=int(os.environ.get("AI_BRAIN_PASS_RETENTION_DAYS", "7")))
    s_cmp.add_argument("--pass-keep", type=int, default=int(os.environ.get("AI_BRAIN_PASS_KEEP_COUNT", "100")))
    s_cmp.add_argument("--fail-days", type=int, default=int(os.environ.get("AI_BRAIN_FAIL_RESOLVED_DAYS", "30")))
    s_cmp.set_defaults(_fn="compact")

    s_rp = sub.add_parser("record-prompt", help="Save prompt intent and outcomes in context_memory.db")
    s_rp.add_argument("--intent", required=True)
    s_rp.add_argument("--prompt", default="")
    s_rp.add_argument("--outcomes", default="")
    s_rp.add_argument("--repos", default="")
    s_rp.add_argument("--files", default="")
    s_rp.add_argument("--session-tag", default="agent")
    s_rp.set_defaults(_fn="record_prompt")

    s_ta = sub.add_parser("todo-add", help="Add a TODO item into context_memory.db")
    s_ta.add_argument("title")
    s_ta.add_argument("--phase", default="Active")
    s_ta.add_argument("--repo", default="")
    s_ta.add_argument("--notes", default="")
    s_ta.set_defaults(_fn="todo_add")

    s_td = sub.add_parser("todo-done", help="Mark a TODO item done in context_memory.db")
    s_td.add_argument("todo_id", type=int)
    s_td.add_argument("--commit", default="")
    s_td.add_argument("--notes", default="")
    s_td.set_defaults(_fn="todo_done")

    s_tl = sub.add_parser("todo-list", help="List TODO items from context_memory.db")
    s_tl.add_argument("--status", default="pending")
    s_tl.set_defaults(_fn="todo_list")

    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    root = resolve_root(args.root or None)

    if args._fn == "migrate":
        res = migrate_ai_files(root)
        print(
            f"[ok] Migrated docs={res['docs_imported']} todos={res['todos_imported']} "
            f"rules={res['rules_seeded']} removed_redundant={res['files_removed']}"
        )
        return 0
    if args._fn == "scan":
        res = scan_skills_and_rules(root, extra_skill_dirs=args.extra_skill_dir)
        print(
            f"[ok] Scanned skills={res['skills_total']} skill_resources={res['skill_resources_total']} "
            f"rules={res['rules_total']} external_rule_files={res['external_rule_files']}"
        )
        return 0
    if args._fn == "rebuild":
        res = rebuild_code_index(root, full=args.full)
        print(
            f"[ok] Code index: repos={res['repos']} total={res['files_total']} indexed={res['files_indexed']} "
            f"skipped_unchanged={res['files_skipped']} removed={res['removed']} symbols={res['symbols']}"
        )
        return 0
    if args._fn == "boot":
        cmd_boot(root, args.task, args.max_lines)
        return 0
    if args._fn == "query":
        cmd_query(root, args.terms, args.repo, args.kind, args.limit)
        return 0
    if args._fn == "skills":
        cmd_skills(root, args.match, args.limit, list_all=args.list_all)
        return 0
    if args._fn == "skill_read":
        return cmd_skill_read(root, args.name, with_resources=args.with_resources)
    if args._fn == "ingest_log":
        raw_out = (
            Path(args.log_file).read_text(encoding="utf-8", errors="replace")
            if args.log_file
            else sys.stdin.read()
        )
        res = ingest_exec_log(
            root,
            args.task_name,
            args.command,
            args.cwd or str(root),
            args.exit_code,
            args.duration_ms,
            raw_out,
        )
        if args.json:
            import json

            print(json.dumps(res))
        else:
            print(
                f"run_id={res['run_id']} lines={res['line_count']} "
                f"raw={res['raw_bytes']}B gz={res['compressed_bytes']}B"
            )
        return 0
    if args._fn == "errors":
        cmd_errors(root, args.unresolved, args.task, args.limit)
        return 0
    if args._fn == "log_read":
        return cmd_log_read(root, args.run_id, args.grep, args.head, args.tail)
    if args._fn == "log_resolve":
        return cmd_log_resolve(root, args.run_id, args.note)
    if args._fn == "compact":
        res = compact_databases(
            root,
            max_mb=args.max_mb,
            pass_days=args.pass_days,
            pass_keep=args.pass_keep,
            fail_days=args.fail_days,
        )
        print(
            f"[compact] before={res['before_bytes'] / 1024.0:.1f}KB after={res['after_bytes'] / 1024.0:.1f}KB "
            f"pruned_blobs={res['pruned_blobs']} ratio={res['compression_ratio']}x "
            f"dbs_kb={res['per_db_kb']}"
        )
        return 0
    if args._fn == "record_prompt":
        return cmd_record_prompt(
            root, args.intent, args.prompt, args.outcomes, args.repos, args.files, args.session_tag
        )
    if args._fn == "todo_add":
        return cmd_todo_add(root, args.title, args.phase, args.repo, args.notes)
    if args._fn == "todo_done":
        return cmd_todo_done(root, args.todo_id, args.commit, args.notes)
    if args._fn == "todo_list":
        cmd_todo_list(root, args.status)
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
