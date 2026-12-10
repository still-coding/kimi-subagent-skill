#!/usr/bin/env python3
"""Add or remove kimi-subagent hooks in a Claude Code settings.json.

  setup_usage_hook.py install          [--settings PATH] [--scripts DIR]
  setup_usage_hook.py uninstall        [--settings PATH]
  setup_usage_hook.py install-update   [--settings PATH] [--scripts DIR]
  setup_usage_hook.py uninstall-update [--settings PATH]

install: backs up settings.json to settings.json.bak-<timestamp>, sets statusLine to
usage_statusline.py (keeping an existing status line command through --chain), and adds
usage_hook.py under hooks.UserPromptSubmit. Running it twice changes nothing.
uninstall: removes both and restores the chained status line command, if any.
install-update and uninstall-update manage self_update.py under hooks.SessionStart.
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import sys
import tempfile
import time
from pathlib import Path

MARK_STATUS = "usage_statusline.py"
MARK_HOOK = "usage_hook.py"
MARK_UPDATE = "self_update.py"


class SettingsError(ValueError):
    pass


def event_groups(data: dict, event: str, create: bool):
    if "hooks" not in data:
        if not create:
            return {}, []
        data["hooks"] = {}
    hooks = data["hooks"]
    if not isinstance(hooks, dict):
        raise SettingsError("'hooks' must be a JSON object")
    if event not in hooks:
        if not create:
            return hooks, []
        hooks[event] = []
    groups = hooks[event]
    if not isinstance(groups, list):
        raise SettingsError(f"'hooks.{event}' must be a JSON array")
    return hooks, groups


def installed_hook(hook, marker: str) -> bool:
    if not isinstance(hook, dict) or not isinstance(hook.get("command"), str):
        return False
    try:
        parts = shlex.split(hook["command"])
    except ValueError:
        return False
    return len(parts) == 2 and parts[0] == "python3" and Path(parts[1]).name == marker


def load(p: Path) -> dict:
    if not p.exists():
        return {}
    text = p.read_text()
    return json.loads(text) if text.strip() else {}


def write(p: Path, data: dict) -> bool:
    if p.is_symlink():
        p = p.resolve()
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    if p.exists():
        if json.loads(p.read_text() or "{}") == data:
            return False  # nothing to change: no write, no backup
        stamp = time.strftime('%Y%m%d-%H%M%S')
        bak, n = p.with_name(f"{p.name}.bak-{stamp}"), 1
        while bak.exists():  # never overwrite an earlier backup
            bak, n = p.with_name(f"{p.name}.bak-{stamp}-{n}"), n + 1
        shutil.copy2(p, bak)
        print(f"backup: {bak}")
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{p.name}.", dir=p.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        if p.exists():
            os.chmod(tmp, p.stat().st_mode)
        os.replace(tmp, p)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
    return True


def chained_command(cmd: str) -> str | None:
    """Return the previous command wrapped by our status line, if any."""
    try:
        parts = shlex.split(cmd)
    except ValueError:
        return None
    if "--chain" in parts:
        i = parts.index("--chain")
        if i + 1 < len(parts):
            return parts[i + 1]
    return None


def install(settings: Path, scripts: Path) -> None:
    data = load(settings)
    status_py = shlex.quote(str(scripts / "usage_statusline.py"))
    hook_cmd = f"python3 {shlex.quote(str(scripts / 'usage_hook.py'))}"

    sl = data.get("statusLine")
    prev = sl.get("command") if isinstance(sl, dict) and sl.get("type") == "command" else None
    if prev and MARK_STATUS in prev:
        prev = chained_command(prev)  # already ours: keep whatever it chains
    cmd = f"python3 {status_py}" + (f" --chain {shlex.quote(prev)}" if prev else "")
    new_sl = {"type": "command", "command": cmd}
    if isinstance(sl, dict) and "padding" in sl:
        new_sl["padding"] = sl["padding"]
    data["statusLine"] = new_sl

    _, groups = event_groups(data, "UserPromptSubmit", create=True)
    present = any(MARK_HOOK in h.get("command", "") for g in groups for h in g.get("hooks", []))
    if not present:
        groups.append({"hooks": [{"type": "command", "command": hook_cmd, "timeout": 5}]})

    if not write(settings, data):
        print("already set up; settings.json unchanged")
    print(f"statusLine: {cmd}")
    print(f"UserPromptSubmit hook: {hook_cmd}" + (" (already present)" if present else ""))
    if prev:
        print(f"your previous status line is kept and shown first: {prev}")


def uninstall(settings: Path) -> None:
    data = load(settings)
    changed = False
    sl = data.get("statusLine")
    if isinstance(sl, dict) and MARK_STATUS in sl.get("command", ""):
        prev = chained_command(sl["command"])
        if prev:
            data["statusLine"] = {**{k: v for k, v in sl.items() if k != "command"}, "command": prev}
        else:
            del data["statusLine"]
        changed = True
    hooks, groups = event_groups(data, "UserPromptSubmit", create=False)
    kept = []
    for g in groups:
        hs = [h for h in g.get("hooks", []) if not installed_hook(h, MARK_HOOK)]
        if hs:
            kept.append({**g, "hooks": hs})
    if kept != groups:
        changed = True
        if kept:
            hooks["UserPromptSubmit"] = kept
        else:
            hooks.pop("UserPromptSubmit", None)
        if not hooks:
            data.pop("hooks", None)
    if changed:
        write(settings, data)
        print("removed the kimi-subagent status line and hook")
    else:
        print("nothing to remove")


def install_update(settings: Path, scripts: Path) -> None:
    data = load(settings)
    hook_cmd = f"python3 {shlex.quote(str(scripts / MARK_UPDATE))}"
    _, groups = event_groups(data, "SessionStart", create=True)
    present = any(
        MARK_UPDATE in hook.get("command", "")
        for group in groups
        for hook in group.get("hooks", [])
    )
    if not present:
        groups.append({"hooks": [{"type": "command", "command": hook_cmd, "timeout": 5}]})
    if not write(settings, data):
        print("already set up; settings.json unchanged")
    print(f"SessionStart hook: {hook_cmd}" + (" (already present)" if present else ""))


def uninstall_update(settings: Path) -> None:
    data = load(settings)
    hooks, groups = event_groups(data, "SessionStart", create=False)
    kept = []
    for group in groups:
        commands = [
            hook
            for hook in group.get("hooks", [])
            if not installed_hook(hook, MARK_UPDATE)
        ]
        if commands:
            kept.append({**group, "hooks": commands})
    if kept == groups:
        print("nothing to remove")
        return
    if kept:
        hooks["SessionStart"] = kept
    else:
        hooks.pop("SessionStart", None)
    if not hooks:
        data.pop("hooks", None)
    write(settings, data)
    print("removed the kimi-subagent auto-update hook")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=["install", "uninstall", "install-update", "uninstall-update"])
    ap.add_argument("--settings", default="~/.claude/settings.json")
    ap.add_argument("--scripts", default=str(Path(__file__).resolve().parent),
                    help="directory holding the hook scripts")
    a = ap.parse_args()
    settings = Path(a.settings).expanduser()
    try:
        if a.action == "install":
            install(settings, Path(a.scripts).expanduser())
        elif a.action == "uninstall":
            uninstall(settings)
        elif a.action == "install-update":
            install_update(settings, Path(a.scripts).expanduser())
        else:
            uninstall_update(settings)
    except json.JSONDecodeError as e:
        sys.exit(f"setup_usage_hook: {settings} is not valid JSON ({e}); fix it first")
    except SettingsError as e:
        sys.exit(f"setup_usage_hook: {settings}: {e}; settings unchanged")
    return 0


if __name__ == "__main__":
    sys.exit(main())
