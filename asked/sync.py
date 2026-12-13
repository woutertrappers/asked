"""Sync the log between your laptops through your own private git repo: the vault.

    asked sync pull      SessionStart hook: encrypt, commit enc/, pull, decrypt, push if ahead
    asked sync push      SessionEnd hook: the same, detached, so closing a session stays fast
    asked sync now       the same, in the foreground (by hand, and in `asked weekly`)
    asked sync restore   decrypt your own files that are missing here (a new or wiped laptop)

Readable text lives only in <data_dir>/<scope>/<host>/. The vault holds
enc/<scope>/<host>/<file>.md.age (gzip + age), encrypted to the scope's recipients: a standard age
recipients file ([[scopes]] recipients: one public key per line, "#" comments; age or ssh keys).
A laptop decrypts a scope only when it holds a key: [[scopes]] identity (a file) or
identity_command (prints the key, e.g. from a password manager).

Each laptop writes only its own <host> folder, so two laptops never change the same file. Your own
files never come back from the vault by themselves: whoever can push there could otherwise write
"your own" canon, and what you removed would return.

Only enc/ is committed, and only *.age: if anything else is there, nothing is committed.
Silent on stdout (SessionStart output would land in Claude's context); log in <data_dir>/sync.log.
"""
from __future__ import annotations

import fcntl
import gzip
import hashlib
import os
import shlex
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from . import config, store


def recipients_file(scope: dict) -> Path | None:
    """The scope's recipients file, when it names at least one key."""
    if not scope.get("recipients"):
        return None
    path = Path(scope["recipients"]).expanduser()
    if not path.is_file():
        return None
    has_key = any(x.strip() and not x.lstrip().startswith("#") for x in path.read_text().splitlines())
    return path if has_key else None


def identity(scope: dict) -> tuple[list[str], bytes | None]:
    """-> (age arguments, key to put on stdin). ([], None): this laptop cannot read the scope.
    Raises when identity_command fails; its output is never logged."""
    if command := scope.get("identity_command"):
        cmd = shlex.split(command) if isinstance(command, str) else list(command)
        done = subprocess.run(cmd, capture_output=True, timeout=30, stdin=subprocess.DEVNULL)
        if done.returncode != 0 or not done.stdout:
            raise RuntimeError(f"identity_command ({cmd[0]}) exited {done.returncode}")
        return ["-i", "-"], done.stdout
    path = Path(scope.get("identity", "")).expanduser()
    return (["-i", str(path)], None) if scope.get("identity") and path.is_file() else ([], None)


class Sync:
    def __init__(self, cfg: dict, out=None):
        self.cfg = cfg
        self.data = store.data_dir(cfg)
        self.vault = Path(cfg["vault_dir"]).expanduser() if cfg["vault_dir"] else None
        self.state = store.state_dir(cfg)
        self.host = store.host(cfg)
        self.out = out

    def log(self, msg: str) -> None:
        line = f"{datetime.now().isoformat(timespec='seconds')} {msg}\n"
        if self.out:
            self.out.write(line)
        else:
            self.data.mkdir(parents=True, exist_ok=True)
            with (self.data / "sync.log").open("a") as f:
                f.write(line)

    def git(self, *args: str, timeout: int = 20) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(self.vault), *args], capture_output=True, text=True, timeout=timeout)

    def _mark(self, kind: str, rel: Path) -> Path:
        return self.state / kind / f"{str(rel).replace('/', '__')}.sha"

    def encrypt_own(self) -> int:
        n = 0
        for scope in self.cfg["scopes"]:
            name = scope["name"]
            own = self.data / name / self.host
            if not own.is_dir():
                continue
            recips = recipients_file(scope)
            if not recips:
                self.log(f"no recipients for {name}: nothing encrypted")
                continue
            keys = recips.read_bytes()
            for f in sorted(own.rglob("*.md")):
                rel = f.relative_to(self.data)
                out = self.vault / "enc" / rel.parent / f"{rel.name}.age"
                raw = f.read_bytes()
                h = hashlib.sha256(raw + hashlib.sha256(keys).digest()).hexdigest()
                mark = self._mark("enc", rel)
                if out.exists() and mark.exists() and mark.read_text() == h:
                    continue
                out.parent.mkdir(parents=True, exist_ok=True)
                done = subprocess.run(["age", "-R", str(recips), "-o", f"{out}.tmp"],
                                      input=gzip.compress(raw, mtime=0), capture_output=True)
                if done.returncode == 0:
                    os.replace(f"{out}.tmp", out)
                    mark.parent.mkdir(parents=True, exist_ok=True)
                    mark.write_text(h)
                    n += 1
                else:
                    Path(f"{out}.tmp").unlink(missing_ok=True)
                    self.log(f"encrypt failed: {rel}: {done.stderr.decode(errors='replace').strip()[:200]}")
        return n

    def decrypt_readable(self, own_missing: bool = False) -> int:
        """Other laptops' files that changed; with `own_missing`, instead your own files not here."""
        n = 0
        for scope in self.cfg["scopes"]:
            enc = self.vault / "enc" / scope["name"]
            if not enc.is_dir():
                continue
            key = None
            for e in sorted(enc.rglob("*.md.age")):
                rel = e.relative_to(self.vault / "enc").with_suffix("")   # <scope>/<host>/<file>.md
                plain = self.data / rel
                # casefold: on a case-insensitive disk "Laptop" and "laptop" are one folder
                mine = rel.parts[1].casefold() == self.host.casefold()
                if len(rel.parts) < 3 or mine != own_missing or (own_missing and plain.exists()):
                    continue
                mark, h = self._mark("dec", rel), hashlib.sha256(e.read_bytes()).hexdigest()
                if not own_missing and plain.exists() and mark.exists() and mark.read_text() == h:
                    continue
                if key is None:
                    try:
                        key = identity(scope)
                    except Exception as err:  # noqa: BLE001
                        self.log(f"no key for {scope['name']}: {err}")
                        break
                args, stdin = key
                if not args:
                    break   # this laptop may not read this scope
                cmd = ["age", "-d", *args, str(e)]
                done = subprocess.run(cmd, input=stdin, capture_output=True,
                                      stdin=subprocess.DEVNULL if stdin is None else None)
                if done.returncode != 0:
                    self.log(f"decrypt failed: {rel}")
                    continue
                plain.parent.mkdir(parents=True, exist_ok=True)
                tmp = plain.with_name(plain.name + ".tmp")
                tmp.write_bytes(gzip.decompress(done.stdout))
                os.replace(tmp, plain)
                mark.parent.mkdir(parents=True, exist_ok=True)
                mark.write_text(h)
                n += 1
        return n

    def commit_enc(self) -> bool:
        status = self.git("status", "--porcelain", "--untracked-files=all", "--", "enc").stdout.splitlines()
        if not status:
            return False
        if any(not line.rstrip('"').endswith(".age") for line in status):
            self.log("STOPPED: a file in enc/ is not *.age; nothing committed")
            return False
        self.git("add", "-A", "--", "enc")
        self.git("commit", "-qm", f"sync: {self.host} {datetime.now():%Y-%m-%d %H:%M}", "--", "enc")
        return True

    def _upstream(self) -> bool:
        """True when the branch tracks origin; sets that up when origin already has the branch
        (a vault cloned while it was still empty)."""
        if self.git("rev-parse", "-q", "--verify", "@{u}").returncode == 0:
            return True
        branch = self.git("symbolic-ref", "--short", "HEAD").stdout.strip()
        if branch and self.git("fetch", "-q", "origin", branch).returncode == 0:
            if self.git("rev-parse", "-q", "--verify", "HEAD").returncode != 0:
                self.git("reset", "-q", "--hard", f"origin/{branch}")   # nothing local yet: take the remote
            return self.git("branch", "-q", f"--set-upstream-to=origin/{branch}").returncode == 0
        return False

    def ready(self) -> bool:
        if self.vault and (self.vault / ".git").exists():
            return True
        self.log("no vault_dir with a git repo configured: nothing synced")
        return False

    def run(self) -> None:
        if not self.ready():
            return
        self.state.mkdir(parents=True, exist_ok=True)
        with open(self.state / "sync.lock", "w") as lock:   # one sync at a time per laptop
            fcntl.flock(lock, fcntl.LOCK_EX)
            enc = self.encrypt_own()
            committed = self.commit_enc()
            has_remote = "origin" in self.git("remote").stdout.split()
            upstream = has_remote and self._upstream()
            if upstream and self.git("pull", "-q", "--rebase", "--autostash").returncode != 0:
                self.git("rebase", "--abort")
                self.log(f"pull/rebase failed: resolve by hand in {self.vault}")
                return
            dec = self.decrypt_readable()
            has_commits = self.git("rev-parse", "-q", "--verify", "HEAD").returncode == 0
            if upstream and self.git("log", "@{u}..", "--oneline").stdout.strip():
                pushed = self.git("push", "-q")
            elif has_remote and not upstream and has_commits:   # first push of a new vault
                pushed = self.git("push", "-q", "-u", "origin", "HEAD")
            else:
                pushed = None
            if pushed is not None and pushed.returncode != 0:
                self.log("push failed")
            self.log(f"sync: {enc} encrypted, {'committed' if committed else 'nothing to commit'}, {dec} decrypted")


def main(mode: str) -> None:
    os.umask(0o077)
    if os.environ.get("ASKED_DISABLE"):
        return
    if mode == "push":   # detached: the session closes at once
        subprocess.Popen([sys.executable, "-m", "asked.sync", "_run"], start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return
    cfg = config.load()
    store.secure(cfg)
    try:
        sync = Sync(cfg, out=sys.stdout if mode in ("now", "restore") else None)
        if mode != "restore":
            sync.run()
        elif sync.ready():
            sync.log(f"restored {sync.decrypt_readable(own_missing=True)} of your own files from the vault. "
                     "Check the canon: whoever can push to the vault could have written them.")
    except Exception as e:  # noqa: BLE001  a hook never breaks a session
        Sync(cfg).log(f"sync error: {e!r}")


if __name__ == "__main__":
    main("pull" if sys.argv[1:] == ["_run"] else (sys.argv[1] if len(sys.argv) > 1 else "now"))
