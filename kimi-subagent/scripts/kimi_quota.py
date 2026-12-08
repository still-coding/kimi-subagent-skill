#!/usr/bin/env python3
"""Check Kimi Code plan limits (5-hour, weekly, monthly) before delegating to Kimi.

Calls the same endpoint as Kimi Code's `/usage` command: GET {base}/usages with the OAuth access
token from ~/.kimi-code/credentials/. Source: MoonshotAI/kimi-code, packages/oauth/src/managed-usage.ts.
The endpoint is experimental, so every failure is reported as status "unknown" and never blocks.

  kimi_quota.py                  print JSON: status, per-window used_percent, resets_at, resets_in
  kimi_quota.py --max-5h 90      also exit 3 when the 5-hour window is at least 90% used
  kimi_quota.py --max-7d 95      same for the weekly window
  kimi_quota.py --refresh        ignore the 60 s cache

Exit codes: 0 ok or unknown, 3 a --max-* threshold was reached. The token is never printed.
Env: KIMI_CODE_HOME, KIMI_CODE_BASE_URL.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_BASE = "https://api.kimi.com/coding/v1"
CACHE_TTL = 60
WINDOWS = {"five_hour": "limit_5h", "weekly": "limit_7d", "monthly": "limit_month_total"}


def home() -> Path:
    return Path(os.environ.get("KIMI_CODE_HOME") or os.path.expanduser("~/.kimi-code"))


def base_url() -> str:
    env = os.environ.get("KIMI_CODE_BASE_URL")
    if env:
        return env.rstrip("/")
    try:
        import tomllib

        cfg = tomllib.loads((home() / "config.toml").read_text())
        for prov in (cfg.get("providers") or {}).values():
            if prov.get("type") == "kimi" and prov.get("base_url"):
                return str(prov["base_url"]).rstrip("/")
    except Exception:
        pass
    return DEFAULT_BASE


def load_token() -> tuple[str | None, str]:
    """Return (access_token, problem). Picks the credentials file with the latest expiry."""
    best = None
    for f in sorted((home() / "credentials").glob("*.json")):
        try:
            d = json.loads(f.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        tok = d.get("accessToken") or d.get("access_token")
        if not isinstance(tok, str) or not tok:
            continue
        exp = d.get("expiresAt") or d.get("expires_at") or 0
        try:
            exp = float(exp)
        except (TypeError, ValueError):
            exp = 0.0
        if exp > 1e11:  # milliseconds
            exp /= 1000
        if best is None or exp > best[1]:
            best = (tok, exp)
    if best is None:
        return None, "no Kimi login found (run `kimi login`)"
    if best[1] and best[1] < time.time():
        return None, "access token expired (any `kimi` run refreshes it)"
    return best[0], ""


def _ratio(v):
    try:
        r = float(v)
    except (TypeError, ValueError):
        return None
    return r if r == r else None


def _parse_time(s):
    if not isinstance(s, str) or not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def fmt_delta(sec: float) -> str:
    sec = int(max(0, sec))
    d, r = divmod(sec, 86400)
    h, r = divmod(r, 3600)
    m = r // 60
    parts = [f"{d}d" if d else "", f"{h}h" if h else "", f"{m}m" if m else ""]
    return " ".join(p for p in parts if p) or "0m"


def parse_payload(payload, now: float | None = None) -> dict:
    """Turn the /usages JSON into a compact summary. Tolerates missing or odd fields."""
    now = time.time() if now is None else now
    usages = payload.get("usages") if isinstance(payload, dict) else None
    out: dict = {"status": "ok"}
    if not isinstance(usages, dict):
        usages = {}
    for name, key in WINDOWS.items():
        e = usages.get(key)
        r = _ratio(e.get("used_ratio")) if isinstance(e, dict) else None
        if r is None:
            continue
        item = {"used_percent": round(min(max(r, 0), 1) * 100, 1)}
        ts = _parse_time(e.get("reset_time"))
        if ts is not None:
            item["resets_at"] = datetime.fromtimestamp(ts, timezone.utc).isoformat()
            # A reset time in the past means the window has rolled over.
            item["resets_in"] = fmt_delta(ts - now)
            if ts <= now:
                item["used_percent"] = 0.0
        out[name] = item
    wallet = payload.get("boosterWallet") if isinstance(payload, dict) else None
    bal = wallet.get("balance") if isinstance(wallet, dict) else None
    if isinstance(bal, dict) and bal.get("type") == "BOOSTER":
        out["extra_usage_pack"] = True  # fuel pack present: hitting a limit may still be billable
    if not any(k in out for k in WINDOWS):
        out["status"] = "unknown"
        out["reason"] = "response had no recognised limit fields"
    return out


def fetch(token: str, url: str) -> dict:
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            # urllib's default "Python-urllib" agent gets HTTP 403 from Kimi's edge.
            "User-Agent": "kimi-subagent-quota/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            return parse_payload(json.loads(r.read().decode("utf-8", "replace")))
    except urllib.error.HTTPError as e:
        why = {401: "unauthorized (try `kimi login`)", 404: "usage endpoint not available on this plan"}
        return {"status": "unknown", "reason": why.get(e.code, f"HTTP {e.code}")}
    except Exception as e:  # network, timeout, bad JSON
        return {"status": "unknown", "reason": f"{type(e).__name__}: {e}"[:200]}


def cache_path() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return Path(base) / "kimi-subagent" / "kimi-quota.json"


def get_quota(refresh: bool = False) -> dict:
    cp = cache_path()
    if not refresh:
        try:
            c = json.loads(cp.read_text())
            if time.time() - c["fetched_at"] < CACHE_TTL and c["base"] == base_url():
                return c["result"]
        except Exception:
            pass
    token, problem = load_token()
    if token is None:
        return {"status": "unknown", "reason": problem}
    result = fetch(token, base_url() + "/usages")
    if result["status"] == "ok":
        try:
            cp.parent.mkdir(parents=True, exist_ok=True)
            cp.write_text(json.dumps({"fetched_at": time.time(), "base": base_url(), "result": result}))
        except OSError:
            pass
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--max-5h", type=float, help="exit 3 if the 5-hour window is at least this %% used")
    ap.add_argument("--max-7d", type=float, help="exit 3 if the weekly window is at least this %% used")
    ap.add_argument("--refresh", action="store_true", help="ignore the cache")
    a = ap.parse_args()
    res = get_quota(a.refresh)
    blocked = []
    for name, limit in (("five_hour", a.max_5h), ("weekly", a.max_7d)):
        w = res.get(name)
        if limit is not None and w and w["used_percent"] >= limit:
            blocked.append(f"{name} {w['used_percent']:.0f}% used, resets in {w.get('resets_in', '?')}")
    if blocked:
        res["blocked"] = blocked
    print(json.dumps(res, indent=2))
    return 3 if blocked else 0


if __name__ == "__main__":
    sys.exit(main())
