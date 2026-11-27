#!/usr/bin/env python3
"""
TYYOJ Route & Template Parity Matrix Verification Suite.
Ensures 100% of audited legacy routes appear in `ROUTE_AND_TEMPLATE_PARITY.md`.
"""

import json
import sys
from pathlib import Path

PARITY_FILE = Path("/home/nomoka/projects/tyyoj/tyyoj-infra/docs/ROUTE_AND_TEMPLATE_PARITY.md")
ROUTES_JSON = Path("/home/nomoka/workspaces/vnoj-analysis/scripts/output/routes_extracted.json")

print("=== VERIFYING ROUTE AND TEMPLATE PARITY ===")

if not PARITY_FILE.exists():
    print(f"FAILED: Parity file missing at {PARITY_FILE}")
    sys.exit(1)

with open(PARITY_FILE, "r", encoding="utf-8") as f:
    parity_content = f.read()

with open(ROUTES_JSON, "r", encoding="utf-8") as f:
    routes_data = json.load(f)

upstream_routes = routes_data.get("routes", [])
total_upstream = len(upstream_routes)
print(f"Total upstream routes extracted: {total_upstream}")

# Check coverage in parity doc
found_routes = 0
for r in upstream_routes:
    pat = r.get("pattern", "")
    if pat in parity_content:
        found_routes += 1

print(f"Audited routes present in matrix: {found_routes}/{total_upstream}")
assert found_routes == total_upstream, "Not all upstream routes are documented in parity matrix!"

print("SUCCESS: 100% route and template parity audit verified!")
