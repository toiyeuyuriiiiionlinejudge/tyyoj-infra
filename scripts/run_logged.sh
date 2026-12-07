#!/usr/bin/env bash
# Script: run_logged.sh
# Description: Executes a command with full stdout/stderr captured into an ephemeral temp file,
#              scrubs/compresses and indexes the log directly into `$TYYOJ_ROOT/.ai_memory/exec_logs.db`
#              via `ai_brain.py ingest-log`, prints a bounded tail summary, deletes the temp file,
#              and exits with the exact command status code.
set -uo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT_INFRA_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd)"
if [[ -n "${TYYOJ_ROOT:-}" ]]; then
    TYYOJ_ROOT="$(cd -- "$TYYOJ_ROOT" && pwd)"
    INFRA_DIR="${TYYOJ_INFRA_DIR:-$TYYOJ_ROOT/tyyoj-infra}"
else
    INFRA_DIR="${TYYOJ_INFRA_DIR:-$SCRIPT_INFRA_DIR}"
    TYYOJ_ROOT="$(cd -- "$INFRA_DIR/.." && pwd)"
fi
export TYYOJ_ROOT TYYOJ_INFRA_DIR="$INFRA_DIR"

TAIL_LINES="${TYYOJ_TAIL_LINES:-25}"

usage() {
    cat <<'EOF'
Usage: run_logged.sh <task_name> [--tail N] -- <command...>

Captures complete stdout+stderr to `.ai_memory/exec_logs.db` (zlib-compressed + secret-scrubbed)
and prints only `[PASS|FAIL] run_id=<id> ...` plus the last N lines (default: 25).
EOF
}

if [[ $# -lt 1 ]] || [[ "${1:-}" == "-h" ]] || [[ "${1:-}" == "--help" ]]; then
    usage
    [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]] && exit 0
    exit 2
fi

TASK_NAME="$1"
shift

while [[ $# -gt 0 ]]; do
    case "$1" in
        --)
            shift
            break
            ;;
        --tail)
            if [[ $# -lt 2 ]]; then
                echo "run_logged.sh: --tail requires a positive integer" >&2
                exit 2
            fi
            TAIL_LINES="$2"
            shift 2
            ;;
        --tail=*)
            TAIL_LINES="${1#*=}"
            shift
            ;;
        -t)
            if [[ $# -lt 2 ]]; then
                echo "run_logged.sh: -t requires a positive integer" >&2
                exit 2
            fi
            TAIL_LINES="$2"
            shift 2
            ;;
        *)
            break
            ;;
    esac
done

if [[ $# -eq 0 ]]; then
    echo "run_logged.sh: missing command after task name '$TASK_NAME'" >&2
    usage >&2
    exit 2
fi

if ! [[ "$TAIL_LINES" =~ ^[0-9]+$ ]]; then
    echo "run_logged.sh: --tail must be a non-negative integer (got '$TAIL_LINES')" >&2
    exit 2
fi

TMP_LOG="$(mktemp "${TMPDIR:-/tmp}/tyyoj_run_logged_XXXXXX.log")"
trap 'rm -f "$TMP_LOG"' EXIT

START_MS="$(python3 -c 'import time; print(time.monotonic_ns() // 1_000_000)')"
CMD_RC=0
"$@" >"$TMP_LOG" 2>&1 || CMD_RC=$?
END_MS="$(python3 -c 'import time; print(time.monotonic_ns() // 1_000_000)')"
DUR_MS=$(( END_MS - START_MS ))
if [[ "$DUR_MS" -lt 0 ]]; then
    DUR_MS=0
fi

# Format readable command string safely without evaluating or truncating args
CMD_STR=""
for arg in "$@"; do
    if [[ -n "$CMD_STR" ]]; then
        CMD_STR="$CMD_STR "
    fi
    CMD_STR="${CMD_STR}${arg}"
done

INGEST_JSON="$(python3 -W error::SyntaxWarning -W error::DeprecationWarning \
    "$SCRIPT_DIR/ai_brain.py" --root "$TYYOJ_ROOT" ingest-log \
    --task-name "$TASK_NAME" \
    --command "$CMD_STR" \
    --cwd "$PWD" \
    --exit-code "$CMD_RC" \
    --duration-ms "$DUR_MS" \
    --log-file "$TMP_LOG" \
    --json)"

STATUS_TAG="PASS"
if [[ "$CMD_RC" -ne 0 ]]; then
    STATUS_TAG="FAIL"
fi

SUMMARY_LINE="$(python3 - "$INGEST_JSON" "$STATUS_TAG" "$TASK_NAME" "$CMD_RC" "$DUR_MS" "$TAIL_LINES" <<'PYEOF'
import json, sys
data = json.loads(sys.argv[1])
tag, task, rc, dur, tail = sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5], sys.argv[6]
print(
    f"[{tag}] run_id={data['run_id']} task={task} rc={rc} duration_ms={dur} "
    f"lines={data['line_count']} raw={data['raw_bytes']}B gz={data['compressed_bytes']}B (tail={tail})"
)
PYEOF
)"

RUN_ID="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["run_id"])' "$INGEST_JSON")"

echo "$SUMMARY_LINE"
if [[ "$TAIL_LINES" -gt 0 ]]; then
    python3 - "$SCRIPT_DIR/ai_brain.py" "$TYYOJ_ROOT" "$RUN_ID" "$TAIL_LINES" <<'PYEOF'
import subprocess, sys
brain, root, run_id, tail_n = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
p = subprocess.run(
    [sys.executable, brain, "--root", root, "log-read", run_id, "--tail", tail_n],
    capture_output=True, text=True, check=False,
)
lines = p.stdout.splitlines()
for ln in lines[1:]:
    print(ln)
PYEOF
fi

if [[ "$CMD_RC" -ne 0 ]]; then
    echo "Debug: python3 tyyoj-infra/scripts/ai_brain.py log-read ${RUN_ID} --grep 'error|fail|panic|traceback'" >&2
fi

if (( RUN_ID % 50 == 0 )); then
    python3 "$SCRIPT_DIR/ai_brain.py" --root "$TYYOJ_ROOT" compact >/dev/null 2>&1 || true
fi

exit "$CMD_RC"
