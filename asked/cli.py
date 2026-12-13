"""`asked` command."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import config, store


def cmd_tokens(cfg, args):
    """Show how a text is tokenized with your [languages] settings."""
    from .text import Tokenizer
    return " ".join(sorted(Tokenizer(config.text_config(cfg)).tokens(" ".join(args.text))))


def cmd_config(cfg, args):
    if args.example:
        return Path(__file__).with_name("config.example.toml").read_text().rstrip("\n")
    return json.dumps(cfg, indent=2)


def cmd_keywords(cfg, args):
    from . import keywords
    return keywords.fill(cfg, args.scope, args.limit)


def cmd_synthesize(cfg, args):
    from . import synthesize
    return synthesize.run(cfg, args.scope, args.all, args.dry_run).message


def cmd_canon(cfg, args):
    from . import canon
    s, rest = args.scope, args.rest
    if args.action == "add":
        if len(rest) < 3:
            sys.exit("usage: asked canon add <scope> <memory|decisions|lessons> <topic> <text>")
        return canon.add(cfg, s, rest[0], rest[1], " ".join(rest[2:]), args.source, args.force)
    if args.action == "remove":
        if len(rest) < 2:
            sys.exit("usage: asked canon remove <scope> <id> <reason>")
        return canon.remove(cfg, s, rest[0], " ".join(rest[1:]))
    return {"propose": canon.propose, "review": canon.review, "trust": canon.trust, "status": canon.status,
            "keywords": canon.fill_keywords}[args.action](cfg, s)


def cmd_label(cfg, args):
    from . import label
    if args.replay:
        print(label.write_replay(cfg, args.scope))
    if args.report:
        return label.report(cfg, args.scope)
    if not args.replay:
        return label.label(cfg, args.scope, args.n, args.redo, args.route)


def cmd_scrub(cfg, args):
    from . import maintain
    return maintain.scrub(cfg, args.scope, args.dry_run)


def cmd_forget(cfg, args):
    from . import maintain
    return maintain.forget(cfg, args.scope, args.which, args.all, args.dry_run)


def cmd_keygen(cfg, args):
    from . import doctor
    return doctor.keygen(cfg, args.scope)


def cmd_doctor(cfg, args):
    from . import doctor
    report, fine = doctor.doctor(cfg)
    if not fine:
        print(report)
        sys.exit(1)
    return report


def cmd_index(cfg, args):
    """Build or update the match index; with embeddings on, fetch the model and fill the vectors."""
    from . import embeddings, match
    from .weekly import scope_names
    encoder = embeddings.load(cfg, offline=False) if embeddings.enabled(cfg) else None
    if encoder:
        (store.state_dir(cfg) / "embed-failed").unlink(missing_ok=True)
    out = []
    for scope in ([args.scope] if args.scope else scope_names(cfg)):
        if args.rebuild:
            (store.state_dir(cfg) / f"index-{scope}.sqlite").unlink(missing_ok=True)
        index = match.scope_index(cfg, scope, match.make_tokens(cfg))
        vectors = f", {embeddings.backfill(index, encoder)} new vectors" if encoder else ""
        out.append(f"index {scope}: {index.size()} entries{vectors}")
    return "\n".join(out)


def cmd_hook(cfg, args):
    from . import hook
    hook.main(args.event)


def cmd_sync(cfg, args):
    from . import sync
    sync.main(args.mode)


def cmd_weekly(cfg, args):
    from . import weekly
    weekly.run(args.scopes)


def cmd_install(cfg, args):
    from . import install
    fn = install.install if args.cmd == "install" else install.uninstall
    return fn(args.settings, timer=not args.no_timer, dry_run=args.dry_run)


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="asked", description="Claude remembers what you asked before.")
    sub = p.add_subparsers(dest="cmd", required=True)

    def command(name: str, fn, help: str) -> argparse.ArgumentParser:
        c = sub.add_parser(name, help=help)
        c.set_defaults(func=fn)
        return c

    command("tokens", cmd_tokens, "show the match tokens of a text").add_argument("text", nargs="+")
    command("config", cmd_config, "show the effective config").add_argument(
        "--example", action="store_true", help="print the annotated example config")
    command("doctor", cmd_doctor, "check the config, hooks, keys and vault")
    command("hook", cmd_hook, "Claude Code hook: prompt | stop | start (reads the event on stdin)").add_argument(
        "event", choices=["prompt", "stop", "start"])
    command("sync", cmd_sync, "pull | push | now | restore: encrypted sync through your vault repo").add_argument(
        "mode", choices=["pull", "push", "now", "restore"])
    command("keygen", cmd_keygen, "an age key for a scope").add_argument("scope")
    command("weekly", cmd_weekly, "sync, topics and search words for every scope, sync").add_argument(
        "scopes", nargs="*")
    k = command("keywords", cmd_keywords, "add search words in every language to new entries")
    k.add_argument("scope")
    k.add_argument("--limit", type=int)
    z = command("synthesize", cmd_synthesize, "topics and digest from the log")
    z.add_argument("scope")
    z.add_argument("--all", action="store_true", help="all items, not only new ones")
    z.add_argument("--dry-run", action="store_true", help="count only, no LLM calls")
    c = command("canon", cmd_canon, "approved knowledge: propose | review | trust | add | remove | status | keywords")
    c.add_argument("action", choices=["propose", "review", "trust", "add", "remove", "status", "keywords"])
    c.add_argument("scope")
    c.add_argument("rest", nargs="*", help="add: <kind> <topic> <text>; remove: <id> <reason>")
    c.add_argument("--source", action="append", help='add: where it comes from, e.g. "2026-12-10 13:04"')
    c.add_argument("--force", action="store_true", help="add: approve even if it looks like a todo")
    b = command("label", cmd_label, "judge blind pairs yourself; replay and report")
    b.add_argument("scope")
    b.add_argument("--n", type=int, default=40)
    b.add_argument("--redo", action="store_true", help="label the already labelled pairs again")
    b.add_argument("--route", help="only pairs of this route")
    b.add_argument("--replay", action="store_true", help="replay the log through the matcher first")
    b.add_argument("--report", action="store_true", help="usefulness per route, score and rank")
    i = command("index", cmd_index, "build the match index (and fetch the embedding model)")
    i.add_argument("scope", nargs="?")
    i.add_argument("--rebuild", action="store_true")
    s = command("scrub", cmd_scrub, "mask secrets that are already in the log")
    s.add_argument("scope", nargs="?")
    s.add_argument("--dry-run", action="store_true", help="count only, write nothing")
    f = command("forget", cmd_forget, "remove an entry from the log")
    f.add_argument("scope")
    f.add_argument("which", help='entry id (e-…) or its time, "2026-12-10 13:04"')
    f.add_argument("--all", action="store_true", help="every entry of that time")
    f.add_argument("--dry-run", action="store_true")
    for name, keep in (("install", "--no-timer"), ("uninstall", "--keep-timer")):
        i = command(name, cmd_install, f"{name} the Claude Code hooks and the weekly timer")
        i.add_argument(keep, dest="no_timer", action="store_true", help="leave the weekly timer alone")
        i.add_argument("--dry-run", action="store_true", help="show what would change, write nothing")
        i.add_argument("--settings", type=Path, help="Claude Code settings.json (default: $CLAUDE_CONFIG_DIR or ~/.claude)")
    return p


def main(argv: list[str] | None = None) -> None:
    args = parser().parse_args(argv)
    os.umask(0o077)   # the log, keys and state are for this user only
    if args.func in (cmd_hook, cmd_sync, cmd_weekly):   # these load the config themselves and never fail on it
        args.func(None, args)
        return
    if args.func is cmd_config and args.example:
        print(cmd_config(None, args))
        return
    for problem in config.problems() if args.func is not cmd_doctor else []:
        print(f"config: {problem}", file=sys.stderr)
    cfg = config.load()
    store.secure(cfg)
    try:
        out = args.func(cfg, args)
    except (RuntimeError, ImportError) as e:
        sys.exit(f"asked: {e}")
    if out is not None:
        print(out)


if __name__ == "__main__":
    main()
