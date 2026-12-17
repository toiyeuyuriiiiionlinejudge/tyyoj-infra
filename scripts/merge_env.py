#!/usr/bin/env python3
"""Non-destructive .env.production merge and backup helper for TYYOJ updates."""

from __future__ import annotations

import argparse
import datetime
import os
import pathlib
import re
import shutil
import sys

KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def parse_active_keys(lines: list[str]) -> tuple[set[str], list[tuple[str, str]]]:
    keys: set[str] = set()
    entries: list[tuple[str, str]] = []
    for raw in lines:
        s = raw.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        k = k.strip()
        if not KEY_RE.fullmatch(k) or k in keys:
            continue
        keys.add(k)
        entries.append((k, v.strip()))
    return keys, entries


def create_env_backup(target: pathlib.Path) -> pathlib.Path:
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    bak = target.with_name(f"{target.name}.bak.{ts}")
    idx = 1
    while bak.exists():
        bak = target.with_name(f"{target.name}.bak.{ts}_{idx}")
        idx += 1
    shutil.copy2(target, bak)
    os.chmod(bak, 0o600)
    return bak


def atomic_write_env(target: pathlib.Path, content: str) -> None:
    tmp = target.with_name(f".{target.name}.tmp.{os.getpid()}")
    tmp.write_text(content, encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, target)


def merge_env_files(
    example_path: pathlib.Path,
    target_path: pathlib.Path,
    set_vars: dict[str, str] | None = None,
) -> tuple[list[str], list[str], pathlib.Path | None]:
    if not example_path.is_file():
        raise FileNotFoundError(f"Template not found: {example_path}")
    if not target_path.is_file():
        raise FileNotFoundError(f"Target env file not found: {target_path}")

    target_text = target_path.read_text(encoding="utf-8")
    target_lines = target_text.splitlines()
    existing_keys, _ = parse_active_keys(target_lines)
    _, template_entries = parse_active_keys(example_path.read_text(encoding="utf-8").splitlines())

    missing_entries = [(k, v) for k, v in template_entries if k not in existing_keys]
    requested_updates = set_vars or {}

    if not missing_entries and not requested_updates:
        return [], [], None

    bak_path = create_env_backup(target_path)

    updated_keys: list[str] = []
    if requested_updates:
        seen_updates: set[str] = set()
        rewritten: list[str] = []
        for raw in target_lines:
            s = raw.strip()
            if s and not s.startswith("#") and "=" in s:
                k = s.split("=", 1)[0].strip()
                if k in requested_updates and KEY_RE.fullmatch(k):
                    rewritten.append(f"{k}={requested_updates[k]}")
                    seen_updates.add(k)
                    updated_keys.append(k)
                    continue
            rewritten.append(raw)
        for k, v in requested_updates.items():
            if k not in seen_updates and KEY_RE.fullmatch(k):
                rewritten.append(f"{k}={v}")
                updated_keys.append(k)
        content = "\n".join(rewritten)
    else:
        content = target_text

    added_keys: list[str] = []
    if missing_entries:
        now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if content and not content.endswith("\n"):
            content += "\n"
        content += f"\n# Added by update.sh on {now_str}\n"
        for k, v in missing_entries:
            val = requested_updates.get(k, v)
            content += f"{k}={val}\n"
            added_keys.append(k)
    elif content and not content.endswith("\n"):
        content += "\n"

    atomic_write_env(target_path, content)
    return added_keys, updated_keys, bak_path


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Non-destructive .env.production updater")
    parser.add_argument("example", type=pathlib.Path)
    parser.add_argument("target", type=pathlib.Path)
    parser.add_argument("--set", dest="sets", action="append", default=[], help="Explicit KEY=VALUE override")
    args = parser.parse_args(argv)

    set_vars: dict[str, str] = {}
    for item in args.sets:
        if "=" not in item:
            print(f"Invalid --set argument: {item}", file=sys.stderr)
            return 2
        k, v = item.split("=", 1)
        k = k.strip()
        if not KEY_RE.fullmatch(k):
            print(f"Invalid env key name: {k}", file=sys.stderr)
            return 2
        set_vars[k] = v

    added, updated, bak = merge_env_files(args.example, args.target, set_vars)
    if bak is not None:
        print(f"[ok] Created .env.production backup: {bak.name}")
    if added:
        print(f"[ok] Added {len(added)} new variable(s) to {args.target.name}: {', '.join(added)}")
    else:
        print(f"[ok] {args.target.name} already contains all keys from {args.example.name}")
    if updated:
        print(f"[ok] Updated variable(s): {', '.join(updated)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
