#!/usr/bin/env python3
"""UserPromptSubmit hook: remind Claude to offer Kimi delegation for suitable work.

Reads the cache written by usage_statusline.py.
- Usage at or above a threshold: says usage is high and asks Claude to offer Kimi and recommend it.
- Otherwise (usage low, cache missing or stale, window reset): adds a short nudge (~50 tokens) to
  offer Kimi for substantial self-contained work only. Without it Claude does such work itself: a
  skill description alone did not make it offer (evals: 0 offers in 6 runs).

Thresholds: KIMI_USAGE_5H (default 70) and KIMI_USAGE_7D (default 85), in percent.
KIMI_OFFER_NUDGE=off drops the low-usage nudge (the hook then prints nothing below the thresholds).
KIMI_USAGE_HOOK=off disables the hook entirely without editing settings.json.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

STALE_AFTER = 6 * 3600  # ignore a cache no status line has refreshed for this long
NUDGE = ("If this request is substantial self-contained work (a multi-file feature, a test suite, a "
         "refactor, a bulk edit, a broad codebase review), offer in one line, before starting, to "
         "delegate it to Kimi with the kimi-subagent skill, and wait for a yes. Don't offer for "
         "questions, small fixes, or work that needs back-and-forth with the user, and don't "
         "offer again for a task you already offered for or the user declined.")


def emit(msg: str) -> int:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": msg}}))
    return 0


def nudge() -> int:
    if os.environ.get("KIMI_OFFER_NUDGE", "").lower() in ("off", "0", "false"):
        return 0
    return emit(NUDGE)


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
        return nudge()
    now = time.time()
    try:
        stale = now - float(data.get("updated_at", 0)) > STALE_AFTER
    except (TypeError, ValueError, AttributeError):
        stale = True
    if stale:
        return nudge()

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
        return nudge()

    msg = (f"Claude plan usage is high ({'; '.join(over)}). "
           "If this request involves substantial work that Kimi could do (a feature, fix, tests, "
           "refactor, bulk edit, broad exploration or review), offer in one line to delegate it "
           "with the kimi-subagent skill, and recommend it. Delegate only if the user agrees. "
           "If you delegate, keep your own token use minimal as that skill describes.")
    return emit(msg)


if __name__ == "__main__":
    sys.exit(main())
