"""The weekly run, started by the timer (`asked install`): sync, then per scope topics, canon proposals
(only when there were new topics) and search words, then sync again so the other laptops get them.
Approving canon proposals stays with you: `asked canon review <scope>`."""
from __future__ import annotations

from datetime import datetime

from . import canon, config, keywords, store, synthesize, sync


def step(scope: str, name: str, fn, failed=None):
    """One step; a failing step does not stop the others."""
    try:
        return fn()
    except Exception as e:  # noqa: BLE001
        print(f"!! {scope} {name}: {e}", flush=True)
        return failed


def scope_names(cfg: dict) -> list[str]:
    """The configured scopes, and the default one when it has a log of its own."""
    names = [s["name"] for s in cfg["scopes"]]
    default = cfg["default_scope"]
    if default not in names and (not names or (store.data_dir(cfg) / default).is_dir()):
        names.append(default)
    return names


def run(scopes: list[str] | None = None) -> None:
    cfg = config.load()
    names = scopes or scope_names(cfg)
    print(f"== {datetime.now():%Y-%m-%d %H:%M} weekly {names}", flush=True)
    sync.main("now")
    for scope in names:
        topics = step(scope, "synthesize", lambda: synthesize.run(cfg, scope))
        if topics:
            print(topics.message, flush=True)
        if cfg["canon"]["propose_weekly"] and topics and topics.wrote:
            print(step(scope, "canon", lambda: canon.propose(cfg, scope), ""), flush=True)
        print(step(scope, "keywords", lambda: keywords.fill(cfg, scope), ""), flush=True)
    sync.main("now")
    print(f"== {datetime.now():%Y-%m-%d %H:%M} done", flush=True)
