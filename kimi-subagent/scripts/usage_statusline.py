#!/usr/bin/env python3
"""Claude Code status line that records Claude plan usage for the kimi-subagent usage hook.

Claude Code passes plan usage (rate_limits.five_hour / seven_day) only to the status line
command, not to hooks. This script saves those numbers to a small cache file that
usage_hook.py reads, and prints a compact status line such as "5h 42% · 7d 18%".

  usage_statusline.py                     print usage only
  usage_statusline.py --chain "<cmd>"     run your previous status line command too
                                          (same stdin) and print its output first

Cache: $XDG_CACHE_HOME/kimi-subagent/usage.json (default ~/.cache/...).
Thresholds for the "→kimi" marker: KIMI_USAGE_5H (default 70), KIMI_USAGE_7D (default 85).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def cache_path() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return Path(base) / "kimi-subagent" / "usage.json"


def thresholds() -> dict:
    def num(name, default):
        try:
            return float(os.environ.get(name, default))
        except ValueError:
            return float(default)
    return {"five_hour": num("KIMI_USAGE_5H", 70), "seven_day": num("KIMI_USAGE_7D", 85)}


def save(rate_limits: dict) -> None:
    windows = {k: v for k, v in rate_limits.items()
               if k in ("five_hour", "seven_day") and isinstance(v, dict) and "used_percentage" in v}
    if not windows:
        return
    p = cache_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    data = {"updated_at": time.time(), **windows}
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".usage-")
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
    os.replace(tmp, p)  # atomic: the hook never reads a half-written file


def main() -> int:
    raw = sys.stdin.read()
    chain = None
    if len(sys.argv) >= 3 and sys.argv[1] == "--chain":
        chain = sys.argv[2]

    parts = []
    if chain:
        try:
            r = subprocess.run(chain, shell=True, input=raw, capture_output=True, text=True, timeout=5)
            if r.stdout.strip():
                parts.append(r.stdout.rstrip("\n"))
        except Exception:
            pass

    try:
        data = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        data = {}
    rl = data.get("rate_limits") or {}
    try:
        save(rl)
    except OSError:
        pass

    lim = thresholds()
    bits, high = [], False
    for key, label in (("five_hour", "5h"), ("seven_day", "7d")):
        w = rl.get(key)
        if isinstance(w, dict) and isinstance(w.get("used_percentage"), (int, float)):
            pct = w["used_percentage"]
            bits.append(f"{label} {pct:.0f}%")
            high = high or pct >= lim[key]
    if bits:
        parts.append(" · ".join(bits) + (" →kimi" if high else ""))
    print("  |  ".join(parts) if len(parts) > 1 else (parts[0] if parts else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
