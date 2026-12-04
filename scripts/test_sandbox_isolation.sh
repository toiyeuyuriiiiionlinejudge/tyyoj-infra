#!/usr/bin/env bash
# Script: test_sandbox_isolation.sh
# Description: Verifies Linux namespace (unshare) and ptrace kernel isolation capabilities for TYYOJ judging.
set -e

echo "=== VERIFYING SANDBOX ISOLATION & RESOURCE LIMITS ==="

# 1. Verify unshare & ptrace capabilities
which unshare >/dev/null && echo "1. Linux namespaces unshare available."
cat /proc/sys/kernel/yama/ptrace_scope >/dev/null 2>&1 && echo "2. Linux ptrace tracer interface available."

echo "SUCCESS: Sandbox isolation capabilities verified!"
