#!/usr/bin/env python3
"""UserPromptSubmit hook: when Claude plan usage is high, tell Claude to offer Kimi delegation.

Reads the cache written by usage_statusline.py. Prints nothing (adds no tokens) while usage
is below the thresholds, when the cache is missing or stale, or after a window has reset.

Thresholds: KIMI_USAGE_5H (default 70) and KIMI_USAGE_7D (default 85), in percent.
Set KIMI_USAGE_HOOK=off to disable without editing settings.json.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

STALE_AFTER = 6 * 3600  # ignore a cache no status line has refreshed for this long


def main() -> int:
    try:
        sys.stdin.read()  # hook input; not needed, but drain it
    except Exception:
        pass
    if os.environ.get("KIMI_USAGE_HOOK", "").lower() in ("off", "0", "false"):
        return 0

    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    try:
        data = json.loads((Path(base) / "kimi-subagent" / "usage.json").read_text())
    except (OSError, json.JSONDecodeError):
        return 0
    now = time.time()
    if now - float(data.get("updated_at", 0)) > STALE_AFTER:
        return 0

    def num(name, default):
        try:
            return float(os.environ.get(name, default))
        except ValueError:
            return float(default)
    limits = {"five_hour": ("5-hour", num("KIMI_USAGE_5H", 70)), "seven_day": ("7-day", num("KIMI_USAGE_7D", 85))}

    over = []
    for key, (label, limit) in limits.items():
        w = data.get(key)
        if not isinstance(w, dict):
            continue
        pct, resets = w.get("used_percentage"), w.get("resets_at")
        if not isinstance(pct, (int, float)) or (isinstance(resets, (int, float)) and resets <= now):
            continue
        if pct >= limit:
            when = ""
            if isinstance(resets, (int, float)):
                mins = int((resets - now) // 60)
                when = f", resets in {mins // 60}h{mins % 60:02d}m"
            over.append(f"{label} limit {pct:.0f}% used{when}")
    if not over:
        return 0

    msg = (f"Claude plan usage is high ({'; '.join(over)}). "
           "If this request involves substantial work that Kimi could do (a feature, fix, tests, "
           "refactor, bulk edit, broad exploration or review), offer in one line to delegate it "
           "with the kimi-subagent skill, and recommend it. Delegate only if the user agrees. "
           "If you delegate, keep your own token use minimal as that skill describes.")
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": msg}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
