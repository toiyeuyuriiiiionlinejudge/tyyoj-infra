#!/usr/bin/env bash
# Sourced by the top-level production deploy and QA commands. A single rootless
# user can share one Podman store across otherwise independent checkouts.
#
# Acquires the flock in a dedicated Python lock-holder using O_CLOEXEC so that
# child processes spawned by the parent shell (conmon, rootlessport, aardvark-dns,
# background jobs) NEVER inherit the lock FD and cause stale exit-75 deadlocks.
command -v flock >/dev/null || { echo "Install flock (util-linux) first" >&2; exit 1; }
command -v python3 >/dev/null || { echo "Install python3 first" >&2; exit 1; }

# Allow nested scripts (e.g. update.sh -> deploy_*.sh) to reuse the active parent lock cleanly.
if [[ "${TYYOJ_MAINTENANCE_LOCK_HELD:-0}" == "1" ]]; then
  return 0 2>/dev/null || exit 0
fi

mkdir -p -- "$HOME/.cache/tyyoj"

_tyyoj_lock_file="$HOME/.cache/tyyoj/podman-maintenance.lock"
_tyyoj_lock_rc=0
_tyyoj_lock_holder_pid="$(python3 - "$_tyyoj_lock_file" "$BASHPID" <<'PYEOF'
import fcntl
import os
import select
import signal
import sys

lock_path = sys.argv[1]
parent_pid = int(sys.argv[2])

fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
try:
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    os.close(fd)
    sys.exit(75)

pid = os.fork()
if pid > 0:
    os.close(fd)
    print(pid, flush=True)
    sys.exit(0)

# Child lock-holder: detach stdio so parent command substitution returns immediately.
try:
    devnull = os.open(os.devnull, os.O_RDWR | os.O_CLOEXEC)
    for target_fd in (0, 1, 2):
        os.dup2(devnull, target_fd)
    if devnull > 2:
        os.close(devnull)
except OSError:
    pass

try:
    os.setsid()
except OSError:
    pass

stopping = False


def _handle_sig(_signum, _frame):
    global stopping
    stopping = True


signal.signal(signal.SIGTERM, _handle_sig)
signal.signal(signal.SIGINT, _handle_sig)

try:
    pidfd = os.pidfd_open(parent_pid)
except OSError:
    pidfd = None

try:
    if pidfd is not None:
        while not stopping:
            try:
                r, _, _ = select.select([pidfd], [], [], 1.0)
                if r:
                    break
            except InterruptedError:
                break
            except OSError:
                break
    else:
        while not stopping:
            try:
                os.kill(parent_pid, 0)
            except ProcessLookupError:
                break
            except PermissionError:
                pass
            select.select([], [], [], 0.05)
finally:
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass
    try:
        os.close(fd)
    except OSError:
        pass
    if pidfd is not None:
        try:
            os.close(pidfd)
        except OSError:
            pass
    os._exit(0)
PYEOF
)" || _tyyoj_lock_rc=$?

if [[ "$_tyyoj_lock_rc" -eq 75 ]]; then
  echo "Another TYYOJ deployment or test suite is using this user's Podman store. Retry after it exits." >&2
  exit 75
elif [[ "$_tyyoj_lock_rc" -ne 0 ]] || ! [[ "$_tyyoj_lock_holder_pid" =~ ^[0-9]+$ ]]; then
  echo "Failed to acquire Podman maintenance lock (rc=$_tyyoj_lock_rc)." >&2
  exit 1
fi
export TYYOJ_MAINTENANCE_LOCK_HELD=1

_tyyoj_release_maintenance_lock() {
  local rc=$?
  unset TYYOJ_MAINTENANCE_LOCK_HELD || true
  if [[ -n "${_tyyoj_lock_holder_pid:-}" ]]; then
    kill -TERM "$_tyyoj_lock_holder_pid" 2>/dev/null || true
    # Wait briefly for holder to exit and release flock synchronously before shell returns.
    local _i=0
    while kill -0 "$_tyyoj_lock_holder_pid" 2>/dev/null && (( _i < 20 )); do
      # Stop waiting early if process already became zombie awaiting init reap.
      if [[ -r "/proc/${_tyyoj_lock_holder_pid}/stat" ]] && grep -q ' Z ' "/proc/${_tyyoj_lock_holder_pid}/stat" 2>/dev/null; then
        break
      fi
      sleep 0.01 2>/dev/null || break
      (( _i += 1 ))
    done
    _tyyoj_lock_holder_pid=""
  fi
  return "$rc"
}

_tyyoj_prev_exit_trap="$(trap -p EXIT || true)"
if [[ -n "$_tyyoj_prev_exit_trap" ]]; then
  _tyyoj_prev_cmd="${_tyyoj_prev_exit_trap#trap -- \'}"
  _tyyoj_prev_cmd="${_tyyoj_prev_cmd%\' EXIT}"
  trap "_tyyoj_release_maintenance_lock; eval $(printf '%q' "$_tyyoj_prev_cmd")" EXIT
else
  trap '_tyyoj_release_maintenance_lock' EXIT
fi
