#!/usr/bin/env python3
"""Check Kimi Code plan limits (5-hour, weekly, monthly) before delegating to Kimi.

Calls the same endpoint as Kimi Code's `/usage` command: GET {base}/usages with the OAuth access
token from ~/.kimi-code/credentials/. Source: MoonshotAI/kimi-code, packages/oauth/src/managed-usage.ts.
The endpoint is experimental, so every failure is reported as status "unknown" and never blocks.

  kimi_quota.py                  print JSON: status, per-window used_percent, resets_at, resets_in
  kimi_quota.py --max-5h 90      also exit 3 when the 5-hour window is at least 90% used
  kimi_quota.py --max-7d 95      same for the weekly window and, by default, the monthly window
  kimi_quota.py --max-month 90   override the monthly threshold
  kimi_quota.py --refresh        ignore the 60 s cache

An expired login token is reported as unknown by default. --token-refresh or
KIMI_QUOTA_TOKEN_REFRESH=1 enables the standard OAuth refresh grant, as Kimi itself does, and saves
new credentials back to ~/.kimi-code/credentials/ (the server rotates refresh tokens).
--no-token-refresh and KIMI_QUOTA_NO_TOKEN_REFRESH are accepted no-ops kept for compatibility.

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
import urllib.parse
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


CLIENT_ID = "17e5f671-d194-4dfb-9706-5516cb48c098"  # Kimi Code's public OAuth client id
DEFAULT_OAUTH_HOST = "https://auth.kimi.com"
UA = {"User-Agent": "kimi-subagent-quota/1.0"}  # urllib's default agent gets HTTP 403 at Kimi's edge


def oauth_host() -> str:
    env = os.environ.get("KIMI_CODE_OAUTH_HOST") or os.environ.get("KIMI_OAUTH_HOST")
    if env:
        return env.rstrip("/")
    try:
        import tomllib

        cfg = tomllib.loads((home() / "config.toml").read_text())
        for prov in (cfg.get("providers") or {}).values():
            host = (prov.get("oauth") or {}).get("oauth_host")
            if prov.get("type") == "kimi" and host:
                return str(host).rstrip("/")
    except Exception:
        pass
    return DEFAULT_OAUTH_HOST


def _expiry(d: dict) -> float:
    exp = d.get("expires_at") or d.get("expiresAt") or 0
    try:
        exp = float(exp)
    except (TypeError, ValueError):
        return 0.0
    return exp / 1000 if exp > 1e11 else exp  # tolerate milliseconds


def _read_creds() -> tuple[Path, dict] | None:
    """The credentials file with the latest expiry that holds an access token."""
    best = None
    for f in sorted((home() / "credentials").glob("*.json")):
        try:
            d = json.loads(f.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(d, dict) or not (d.get("access_token") or d.get("accessToken")):
            continue
        if best is None or _expiry(d) > _expiry(best[1]):
            best = (f, d)
    return best


def _save_atomic(path: Path, data: dict) -> None:
    """Same recipe as Kimi's FileTokenStorage: 0600 temp file, fsync, rename."""
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(json.dumps(data, indent=2) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def refresh_token(path: Path, d: dict) -> tuple[dict | None, str]:
    """Refresh an expired token and save it. Returns (new creds, problem).

    The server rotates refresh tokens, so the new one MUST be saved or Kimi would be logged out.
    If another process (a running kimi) refreshed meanwhile, its token wins and ours is dropped.
    """
    old_rt = d.get("refresh_token") or d.get("refreshToken")
    if not isinstance(old_rt, str) or not old_rt:
        return None, "no refresh token (run `kimi login`)"
    body = urllib.parse.urlencode(
        {"client_id": CLIENT_ID, "grant_type": "refresh_token", "refresh_token": old_rt}
    ).encode()
    headers = {**UA, "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}
    try:
        with open(home() / "device_id") as fh:
            headers["X-Msh-Device-Id"] = fh.read().strip()
    except OSError:
        pass
    req = urllib.request.Request(oauth_host() + "/api/oauth/token", data=body, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            resp = json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        if e.code in (400, 401, 403):
            return None, "login expired (run `kimi login`)"
        return None, f"token refresh failed: HTTP {e.code}"
    except Exception as e:
        return None, f"token refresh failed: {type(e).__name__}"
    try:
        access, new_rt, ttl = resp["access_token"], resp["refresh_token"], float(resp["expires_in"])
        assert isinstance(access, str) and access and isinstance(new_rt, str) and new_rt and ttl > 0
    except Exception:
        return None, "token refresh failed: unexpected response"  # nothing saved, nothing lost
    now_on_disk = _read_creds()
    if now_on_disk and now_on_disk[0] == path:
        cur = now_on_disk[1]
        if (cur.get("refresh_token") or cur.get("refreshToken")) != old_rt:
            return cur, ""  # someone else refreshed first; keep theirs
    new = dict(d)
    for k in ("accessToken", "refreshToken", "expiresAt"):  # drop camelCase twins, if any
        new.pop(k, None)
    new.update(
        access_token=access,
        refresh_token=new_rt,
        expires_at=int(time.time() + ttl),
        expires_in=int(ttl),
    )
    for k in ("scope", "token_type"):
        if isinstance(resp.get(k), str):
            new[k] = resp[k]
    _save_atomic(path, new)
    return new, ""


def load_token(allow_refresh: bool = False) -> tuple[str | None, str]:
    """Return (access_token, problem), refreshing an expired token only when enabled."""
    found = _read_creds()
    if found is None:
        return None, "no Kimi login found (run `kimi login`)"
    path, d = found
    if _expiry(d) and _expiry(d) < time.time() + 30:
        if not allow_refresh:
            return None, "token expired"
        d, problem = refresh_token(path, d)
        if d is None:
            return None, problem
    return d.get("access_token") or d.get("accessToken"), ""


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
            **UA,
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


def get_quota(refresh: bool = False, allow_token_refresh: bool = False) -> dict:
    cp = cache_path()
    if not refresh:
        try:
            c = json.loads(cp.read_text())
            if time.time() - c["fetched_at"] < CACHE_TTL and c["base"] == base_url():
                return c["result"]
        except Exception:
            pass
    token, problem = load_token(allow_token_refresh)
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
    ap.add_argument("--max-month", type=float,
                    help="exit 3 if the monthly window is at least this %% used (defaults to --max-7d)")
    ap.add_argument("--refresh", action="store_true", help="ignore the cache")
    ap.add_argument("--token-refresh", action="store_true",
                    help="renew an expired login token (also KIMI_QUOTA_TOKEN_REFRESH=1)")
    ap.add_argument("--no-token-refresh", action="store_true",
                    help="accepted for compatibility; token refresh is already off by default")
    a = ap.parse_args()
    allow_token_refresh = a.token_refresh or os.environ.get("KIMI_QUOTA_TOKEN_REFRESH") == "1"
    res = get_quota(a.refresh, allow_token_refresh)
    blocked = []
    monthly_limit = a.max_month if a.max_month is not None else a.max_7d
    for name, limit in (
        ("five_hour", a.max_5h),
        ("weekly", a.max_7d),
        ("monthly", monthly_limit),
    ):
        w = res.get(name)
        if limit is not None and w and w["used_percent"] >= limit:
            blocked.append(f"{name} {w['used_percent']:.0f}% used, resets in {w.get('resets_in', '?')}")
    if blocked:
        res["blocked"] = blocked
    print(json.dumps(res, indent=2))
    return 3 if blocked else 0


if __name__ == "__main__":
    sys.exit(main())
