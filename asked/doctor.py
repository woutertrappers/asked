"""asked doctor: does this setup do what you think it does?   asked keygen <scope>: a key for a scope."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from . import config, embeddings, install, store, sync


def _public_keys(scope: dict) -> list[str]:
    """The public key(s) of this laptop's identity."""
    args, stdin = sync.identity(scope)
    if not args:
        return []
    r = subprocess.run(["age-keygen", "-y", *([] if stdin else [args[1]])], input=stdin, capture_output=True,
                       timeout=30)
    return r.stdout.decode().split() if r.returncode == 0 else []


def doctor(cfg: dict) -> tuple[str, bool]:
    """-> (report, everything fine)."""
    out, fine = [], True

    def check(ok: bool, text: str, hint: str = "") -> None:
        nonlocal fine
        fine &= ok
        out.append(f"{'ok ' if ok else '!! '} {text}" + (f" — {hint}" if hint and not ok else ""))

    path = config.config_path()
    out.append(f"    config: {path if path.exists() else 'none, defaults'}")
    for problem in config.problems():
        check(False, problem)
    d = store.data_dir(cfg)
    check(not d.exists() or not d.stat().st_mode & 0o077, f"data_dir {d} is private", "chmod 700")
    out.append(f"    this laptop's folder: {store.host(cfg)}")
    settings = install.settings_path()
    try:
        hooks = json.loads(settings.read_text()).get("hooks", {})
    except (OSError, ValueError):
        hooks = {}
    mine = any(install._ours(h.get("command", "")) for groups in hooks.values() for g in groups
               for h in g.get("hooks", []))
    check(mine, f"hooks in {settings}", "asked install")
    out.append(f"    gitleaks: {'found' if shutil.which('gitleaks') else 'not installed (only the built-in masking rules)'}")
    out.append(f"    LLM calls: {'on' if cfg['llm']['enabled'] else 'off'}")
    if embeddings.enabled(cfg):
        failed = store.state_dir(cfg) / "embed-failed"
        check(not failed.exists(), "embedding server", failed.read_text().strip() if failed.exists() else "")
    if not cfg["vault_dir"]:
        out.append("    sync: off (no vault_dir)")
        return "\n".join(out), fine
    for tool in ("git", "age", "age-keygen"):
        check(bool(shutil.which(tool)), f"{tool} installed")
    vault = Path(cfg["vault_dir"]).expanduser()
    check((vault / ".git").exists(), f"vault {vault} is a git repo")
    if (vault / ".git").exists():
        check("origin" in sync.Sync(cfg).git("remote").stdout.split(), "vault has a remote 'origin'")
    check(bool(cfg["scopes"]), "[[scopes]] configured", "without scopes nothing is synced")
    for scope in cfg["scopes"]:
        name = scope["name"]
        recips = sync.recipients_file(scope)
        check(bool(recips), f"{name}: recipients file with a key", f"asked keygen {name}")
        if recips:
            lines = [x.split() for x in recips.read_text().splitlines() if x.strip() and not x.lstrip().startswith("#")]
            old = [x for x in lines if len(x) > 1 and x[1].startswith("age1")]
            check(not old, f"{name}: standard age recipients format",
                  'a line "name age1..." must become "# name" and then "age1..."')
        try:
            keys = _public_keys(scope) if shutil.which("age-keygen") else []
        except Exception as e:  # noqa: BLE001
            check(False, f"{name}: key: {e}")
            continue
        if not keys:
            out.append(f"    {name}: no key here, so this laptop cannot read it (ssh keys are not checked)")
        elif recips:
            check(any(k in recips.read_text() for k in keys), f"{name}: your key is among the recipients",
                  "add your public key, or you cannot read what you write")
    return "\n".join(out), fine


def keygen(cfg: dict, name: str) -> str:
    scope = next((s for s in cfg["scopes"] if s["name"] == name), None)
    if not scope or not scope.get("identity") or not scope.get("recipients"):
        return f'keygen: give scope "{name}" an identity and a recipients path in [[scopes]] first'
    key, recips = Path(scope["identity"]).expanduser(), Path(scope["recipients"]).expanduser()
    if key.exists():
        return f"keygen: {key} exists; it stays as it is"
    key.parent.mkdir(parents=True, exist_ok=True)
    old = os.umask(0o077)
    try:
        subprocess.run(["age-keygen", "-o", str(key)], check=True, capture_output=True)
    finally:
        os.umask(old)
    public = subprocess.run(["age-keygen", "-y", str(key)], check=True, capture_output=True, text=True).stdout.strip()
    recips.parent.mkdir(parents=True, exist_ok=True)
    with recips.open("a") as f:
        f.write(f"# {store.host(cfg)}\n{public}\n")
    return (f"keygen: private key in {key} (keep a copy somewhere safe), public key added to {recips}.\n"
            "Give that file to your other laptops, so they encrypt for this one too.")
