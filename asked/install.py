"""Install or remove the hooks and the weekly timer, from the package itself (no checkout needed).

    asked install   [--no-timer] [--dry-run] [--settings PATH]
    asked uninstall [--keep-timer] [--dry-run] [--settings PATH]

Hooks go into Claude Code's settings.json: $CLAUDE_CONFIG_DIR/settings.json, else
~/.claude/settings.json. Other settings and hooks stay as they are; a copy of the file is kept
next to it (settings.json.asked-backup) before the first change. Running install twice changes
nothing; running it from another environment points the hooks at the new `asked`.

The hooks call `asked` by its absolute path, so they work even when it is not on the PATH Claude
Code runs hooks with (a virtualenv, pipx).

The weekly timer: a systemd user timer on Linux, a launchd agent on macOS. The unit carries the PATH
of the shell you install from, so the weekly run finds `claude` (or your [llm] command) without a
login shell. No systemd (e.g. WSL without systemd): the timer is skipped with a hint; run
`asked weekly` from cron or by hand.

Your data (data_dir, vault) is never touched.
"""
from __future__ import annotations

import json
import os
import platform
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

HOOKS = [("SessionStart", "sync pull"), ("SessionStart", "hook start"), ("UserPromptSubmit", "hook prompt"),
         ("Stop", "hook stop"), ("SessionEnd", "sync push")]
TIMEOUT = 30
UNIT = "asked-weekly"
AGENT = "com.asked.weekly"
PASS_ENV = ("ASKED_CONFIG", "CLAUDE_CONFIG_DIR")


def settings_path() -> Path:
    base = os.environ.get("CLAUDE_CONFIG_DIR")
    return (Path(base).expanduser() if base else Path.home() / ".claude") / "settings.json"


def asked_bin() -> str:
    """Absolute path of the `asked` command; next to this Python if it is not on PATH."""
    found = shutil.which("asked") or str(Path(sys.executable).with_name("asked"))
    return str(Path(found).resolve()) if Path(found).exists() else "asked"


def _ours(command: str) -> bool:
    """A hook command this package wrote: `<…/>asked hook …` or `<…/>asked sync …`."""
    try:
        parts = shlex.split(command)
    except ValueError:
        return False
    return len(parts) >= 3 and Path(parts[0]).name == "asked" and parts[1] in ("hook", "sync")


def add_hooks(data: dict, binary: str) -> list[str]:
    """Add the hooks that are missing; returns the commands added."""
    hooks, added = data.setdefault("hooks", {}), []
    for event, args in HOOKS:
        cmd = f"{shlex.quote(binary)} {args}"
        groups = hooks.setdefault(event, [])
        present = {" ".join(shlex.split(h.get("command", ""))[1:]) for g in groups for h in g.get("hooks", [])
                   if _ours(h.get("command", ""))}
        if args not in present:
            groups.append({"hooks": [{"type": "command", "command": cmd, "timeout": TIMEOUT}]})
            added.append(f"{event}: {cmd}")
    return added


def remove_hooks(data: dict) -> list[str]:
    """Remove this package's hooks; other hooks stay. Returns the commands removed."""
    removed = []
    for event, groups in list(data.get("hooks", {}).items()):
        for g in groups:
            keep = [h for h in g.get("hooks", []) if not _ours(h.get("command", ""))]
            removed += [f"{event}: {h['command']}" for h in g.get("hooks", []) if h not in keep]
            g["hooks"] = keep
        data["hooks"][event] = [g for g in groups if g.get("hooks")]
        if not data["hooks"][event]:
            del data["hooks"][event]
    if "hooks" in data and not data["hooks"]:
        del data["hooks"]
    return removed


def _write_settings(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = path.with_name(path.name + ".asked-backup")
    if path.exists() and not backup.exists():
        shutil.copy2(path, backup)
    target = path.resolve()   # a symlinked settings.json (dotfiles) stays a symlink
    tmp = target.with_name(target.name + ".asked-tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    if target.exists():
        shutil.copymode(target, tmp)
    tmp.replace(target)


def _env() -> dict[str, str]:
    env = {"PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin")}
    env.update({k: os.environ[k] for k in PASS_ENV if os.environ.get(k)})
    return env


def systemd_units(binary: str, env: dict[str, str]) -> dict[str, str]:
    env_lines = "".join(f"Environment={shlex.quote(f'{k}={v}')}\n" for k, v in env.items())
    return {
        f"{UNIT}.service": (
            "[Unit]\nDescription=asked: sync, topics, canon proposals, search words\n\n"
            f"[Service]\nType=oneshot\n{env_lines}ExecStart={shlex.quote(binary)} weekly\nTimeoutStartSec=3h\n"),
        f"{UNIT}.timer": (
            "[Unit]\nDescription=asked weekly run (caught up at next boot if the laptop was off)\n\n"
            "[Timer]\nOnCalendar=Mon *-*-* 08:00:00\nPersistent=true\nRandomizedDelaySec=10m\n\n"
            "[Install]\nWantedBy=timers.target\n"),
    }


def launchd_plist(binary: str, env: dict[str, str], log: Path) -> str:
    esc = lambda s: s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    env_xml = "".join(f"<key>{esc(k)}</key><string>{esc(v)}</string>" for k, v in env.items())
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{AGENT}</string>
  <key>ProgramArguments</key><array><string>{esc(binary)}</string><string>weekly</string></array>
  <key>StartCalendarInterval</key><dict><key>Weekday</key><integer>1</integer><key>Hour</key><integer>8</integer></dict>
  <key>EnvironmentVariables</key><dict>{env_xml}</dict>
  <key>StandardOutPath</key><string>{esc(str(log))}</string>
  <key>StandardErrorPath</key><string>{esc(str(log))}</string>
</dict>
</plist>
"""


def _run(cmd: list[str]) -> tuple[bool, str]:
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)
    return done.returncode == 0, (done.stderr or done.stdout).strip()


def _systemd_ok() -> bool:
    return bool(shutil.which("systemctl")) and _run(["systemctl", "--user", "show-environment"])[0]


def install_timer(binary: str, dry_run: bool) -> str:
    system = platform.system()
    if system == "Linux":
        if not _systemd_ok():
            return ("timer skipped: no systemd user session (on WSL: set systemd=true in /etc/wsl.conf). "
                    "Run `asked weekly` from cron or by hand.")
        target = Path.home() / ".config" / "systemd" / "user"
        if dry_run:
            return f"would write {UNIT}.service/.timer to {target} and enable the timer"
        target.mkdir(parents=True, exist_ok=True)
        for name, text in systemd_units(binary, _env()).items():
            (target / name).write_text(text)
        for cmd in (["systemctl", "--user", "daemon-reload"], ["systemctl", "--user", "enable", "--now", f"{UNIT}.timer"]):
            ok, msg = _run(cmd)
            if not ok:
                return f"timer not enabled ({msg}); units are in {target}"
        return f"weekly timer enabled: systemctl --user list-timers {UNIT}.timer"
    if system == "Darwin":
        plist = Path.home() / "Library" / "LaunchAgents" / f"{AGENT}.plist"
        if dry_run:
            return f"would write {plist} and load it"
        plist.parent.mkdir(parents=True, exist_ok=True)
        log = Path.home() / "Library" / "Logs" / "asked-weekly.log"
        plist.write_text(launchd_plist(binary, _env(), log))
        _run(["launchctl", "unload", str(plist)])
        ok, msg = _run(["launchctl", "load", "-w", str(plist)])
        return f"weekly agent loaded: {plist}" if ok else f"agent not loaded ({msg}); plist is {plist}"
    return f"timer skipped: {system} not supported; run `asked weekly` from your scheduler"


def remove_timer(dry_run: bool) -> str:
    system = platform.system()
    if system == "Linux":
        target = Path.home() / ".config" / "systemd" / "user"
        files = [target / f"{UNIT}.service", target / f"{UNIT}.timer"]
        if not any(f.exists() for f in files):
            return "no timer installed"
        if dry_run:
            return f"would disable {UNIT}.timer and remove its units"
        if _systemd_ok():
            _run(["systemctl", "--user", "disable", "--now", f"{UNIT}.timer"])
        for f in files:
            f.unlink(missing_ok=True)
        if _systemd_ok():
            _run(["systemctl", "--user", "daemon-reload"])
        return "weekly timer removed"
    if system == "Darwin":
        plist = Path.home() / "Library" / "LaunchAgents" / f"{AGENT}.plist"
        if not plist.exists():
            return "no agent installed"
        if dry_run:
            return f"would unload and remove {plist}"
        _run(["launchctl", "unload", "-w", str(plist)])
        plist.unlink()
        return "weekly agent removed"
    return "no timer on this system"


def install(settings: Path | None = None, timer: bool = True, dry_run: bool = False) -> str:
    path, binary = settings or settings_path(), asked_bin()
    data = json.loads(path.read_text()) if path.exists() else {}
    before = json.dumps(data, sort_keys=True)
    remove_hooks(data)                      # so a new path (another venv) replaces the old one
    added = add_hooks(data, binary)
    changed = json.dumps(data, sort_keys=True) != before
    out = [f"hooks in {path}: " + (f"{len(added)} set" if changed else "already there")]
    out += [f"  + {a}" for a in added] if changed else []
    if changed and not dry_run:
        _write_settings(path, data)
    if binary == "asked":
        out.append("! `asked` not found as a file; the hooks call it by name, so it must be on Claude Code's PATH")
    if timer:
        out.append(install_timer(binary, dry_run))
    if not Path(os.environ.get("ASKED_CONFIG", "~/.config/asked/config.toml")).expanduser().exists():
        out.append("no config yet (the defaults work for a first try); to set languages and scopes: "
                   "mkdir -p ~/.config/asked && asked config --example > ~/.config/asked/config.toml")
    return "\n".join(["(dry run, nothing written)"] * dry_run + out)


def uninstall(settings: Path | None = None, timer: bool = True, dry_run: bool = False) -> str:
    path = settings or settings_path()
    out = []
    if path.exists():
        data = json.loads(path.read_text())
        removed = remove_hooks(data)
        out.append(f"hooks in {path}: " + (f"{len(removed)} removed" if removed else "none of ours"))
        out += [f"  - {r}" for r in removed]
        if removed and not dry_run:
            _write_settings(path, data)
    else:
        out.append(f"no {path}")
    if timer:
        out.append(remove_timer(dry_run))
    out.append("your data (data_dir, vault) is untouched")
    return "\n".join(["(dry run, nothing written)"] * dry_run + out)
