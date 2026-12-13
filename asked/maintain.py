"""Take things out of the log again.

    asked scrub [scope] [--dry-run]            mask secrets in what is already there (newer rules)
    asked forget <scope> <id | time> [--all]   remove an entry: id "e-…" or "YYYY-MM-DD HH:MM"

Neither reaches the vault's git history, which keeps the earlier encrypted versions: a secret that
was in the log must be rotated.
"""
from __future__ import annotations

import json
from pathlib import Path

from . import guard, store

HISTORY = ("The vault's git history still holds the earlier encrypted versions: rotate every secret "
           "that was in the log.")


def _scopes(cfg: dict, scope: str | None) -> list[Path]:
    base = store.data_dir(cfg)
    if scope:
        return [base / scope] if (base / scope).is_dir() else []
    return sorted(p for p in base.iterdir() if p.is_dir() and not p.name.startswith(".")) if base.is_dir() else []


def scrub(cfg: dict, scope: str | None = None, dry_run: bool = False) -> str:
    own, changed, rules, others, skipped = store.host(cfg), 0, {}, 0, []
    for folder in _scopes(cfg, scope):
        for f in sorted(p for p in folder.rglob("*") if p.suffix in (".md", ".json", ".txt")):
            text = f.read_text(errors="replace")
            new, found = guard.redact_document(text)
            if new == text:
                continue
            if f.suffix == ".json":
                try:
                    json.loads(new)
                except ValueError:
                    skipped.append(str(f))
                    continue
            changed += 1
            others += f.relative_to(folder).parts[0] != own
            for r in found:
                rules[r] = rules.get(r, 0) + 1
            if not dry_run:
                f.write_text(new)
    if not dry_run:   # prompts kept for a running session
        for f in store.state_dir(cfg).glob("*"):
            if f.suffix in (".json", ".last") and not f.name.startswith(("trusted-", "labels-", "replay-")):
                f.unlink(missing_ok=True)
    out = [("(dry run, nothing written)\n" if dry_run else "")
           + f"scrub: {changed} files {'would be ' if dry_run else ''}masked"
           + (f" ({', '.join(f'{r} {n}' for r, n in sorted(rules.items()))})" if rules else "")]
    if others:
        out.append(f"{others} of them belong to another laptop: masked only here until that laptop runs scrub too.")
    out += [f"! not changed, mask by hand: {p}" for p in skipped]
    if changed:
        out.append(HISTORY)
        if not dry_run:
            out.append("`asked sync now` puts the masked files in the vault.")
    return "\n".join(out)


def forget(cfg: dict, scope: str, which: str, every: bool = False, dry_run: bool = False) -> str:
    own = store.data_dir(cfg) / scope / store.host(cfg)
    files = {f: store.split_entries(f.read_text()) for f in sorted(own.glob("*.md"))}
    hits = [(f, e) for f, entries in files.items() for e in entries if which in (e.id, e.time)]
    if not hits:
        others = any(which in (e.id, e.time) for e in store.scope_entries(cfg, scope))
        return (f"forget: {which} is another laptop's entry; run this there" if others
                else f"forget: no entry {which} in {scope}")
    listing = "\n".join(f"  {e.id}  {e.time}  {store.strip_context(e.question)[:60]}" for _, e in hits)
    if len(hits) > 1 and not every:
        return f"forget: {len(hits)} entries match; give the id, or --all\n{listing}"
    if dry_run:
        return f"(dry run, nothing written)\nwould forget:\n{listing}"
    gone = {e.id for _, e in hits}
    for f in {f for f, _ in hits}:
        keep = [e for e in files[f] if e.id not in gone]
        if keep:
            f.write_text("".join(e.text + "\n\n" for e in keep))
        else:
            f.unlink()
            if cfg["vault_dir"]:   # the next sync commits the removal
                rel = f.relative_to(store.data_dir(cfg))
                (Path(cfg["vault_dir"]).expanduser() / "enc" / rel.parent / f"{rel.name}.age").unlink(missing_ok=True)
    for f in (own / "keywords").glob("*.md"):
        have = store.read_id_lines([f])
        if gone & have.keys():
            store.write_id_lines(f, f"Search words per log question ({scope}, {f.stem})",
                                 {k: v for k, v in have.items() if k not in gone})
    return (f"forgot:\n{listing}\nTopics and canon made from it keep their text: check `asked canon status "
            f"{scope}`.\n{HISTORY}")
