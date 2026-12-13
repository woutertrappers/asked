"""Tune on your own judgement, not on an LLM judge.

    asked label <scope> [--n 40]       blind pairs: a past question and the earlier entry the hook
                                       would have injected, without route or score. 1 useful,
                                       2 partly, 3 not, s skip, q stop. Saved after every answer.
    asked label <scope> --redo         label the already labelled pairs again (overwrites)
    asked label <scope> --route NAME   only pairs of one route (e.g. the extra pairs of a variant)
    asked label <scope> --replay       replay the whole log through match.find_hits (after a change)
    asked label <scope> --report       usefulness per route, score bucket and rank -> thresholds

The pairs come from a replay over the log with match.find_hits, the exact scoring of the hook: for
each question, the earlier entries of other sessions it would have received. Pairs of a variant you
are testing (another stemmer, embeddings) can be added as <state>/replay-<scope>-<variant>.json with
their own route name; they are shown mixed in, so you judge blind which route delivers.

Everything stays in <data_dir>/.state/ (replay-<scope>.json, labels-<scope>.json), never synced.
Why: in the reference setup an LLM judge agreed with the user on 1 of 12 pairs.
"""
from __future__ import annotations

import collections
import json
import random
import re
import textwrap
from pathlib import Path
from typing import Callable

from . import embeddings, match, store

VALUE = {"useful": 1.0, "partly": 0.5, "not": 0.0}
KEYS = {"1": "useful", "2": "partly", "3": "not"}
RUBRIC = """  1 useful  you want Claude to read this before answering: it holds something that changes or speeds up
            the answer (an earlier outcome, fact, decision, path or pitfall).
  2 partly  right topic, but the answer would have been as good without it.
  3 not     another topic, or it distracts.
  In doubt between two? Pick the strictest."""


def replay_file(cfg: dict, scope: str) -> Path:
    return store.state_dir(cfg) / f"replay-{scope}.json"


def labels_file(cfg: dict, scope: str) -> Path:
    return store.state_dir(cfg) / f"labels-{scope}.json"


def replay(cfg: dict, scope: str) -> list[dict]:
    """Per question in the log: what the hook would inject (only earlier entries of other sessions)."""
    tokens, m = match.make_tokens(cfg), cfg["matching"]
    entries = [e for e in store.scope_entries(cfg, scope) if e.match_text]
    encoder = embeddings.load(cfg) if embeddings.enabled(cfg) else None
    index = match.open_index(cfg, tokens, ":memory:")   # grows entry by entry: only what was there then
    index.add_keywords(store.entry_keywords(cfg, scope))
    seen, out = collections.defaultdict(set), []
    for i, e in enumerate(entries):
        qt, prev, session = store.strip_context(e.question), e.followup, e.session
        followup = len(tokens(qt)) < m["short_prompt_tokens"] and bool(prev)
        q = tokens(qt) | (tokens(prev) if followup else set())
        if i:
            index.add(entries[i - 1], i - 1)
            if encoder:
                embeddings.backfill(index, encoder)
        if len(q) < 2 or index.size() == len(index.excluded(session)):
            continue
        key = session or f"x{i}"
        asked = f"{qt} {prev if followup else ''}".strip()
        hits, _ = match.find_hits(cfg, q, asked, index, seen[key], exclude_session=session,
                                  vector=encoder([asked])[0] if encoder else None)
        seen[key] |= {x.header for _, _, x in hits}
        out += [{"q": e.header, "e": x.header, "score": round(s, 3), "route": r, "rank": n}
                for n, (s, r, x) in enumerate(hits)]
    return out


def write_replay(cfg: dict, scope: str) -> str:
    pairs = replay(cfg, scope)
    f = replay_file(cfg, scope)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(pairs, indent=1, ensure_ascii=False))
    routes = collections.Counter(p["route"] for p in pairs)
    return f"replay {scope}: {len(pairs)} pairs ({', '.join(f'{r} {n}' for r, n in sorted(routes.items()))})"


def candidates(cfg: dict, scope: str) -> list[dict]:
    """The hook's pairs plus those of variants under test (replay-<scope>-<variant>.json)."""
    if not replay_file(cfg, scope).exists():
        write_replay(cfg, scope)
    hits = json.loads(replay_file(cfg, scope).read_text())
    for f in sorted(store.state_dir(cfg).glob(f"replay-{scope}-*.json")):
        hits += json.loads(f.read_text())
    return hits


def load_labels(cfg: dict, scope: str) -> dict[str, str]:
    f = labels_file(cfg, scope)
    return json.loads(f.read_text()) if f.exists() else {}


def pair_key(h: dict) -> str:
    return f"{h['q']} || {h['e']}"


def _short(text: str, n: int) -> str:
    t = re.sub(r"\s+", " ", store.strip_context(text)).strip()
    return t if len(t) <= n else t[:n] + " …"


def pick(todo: list[dict], n: int, seed: int = 7) -> list[dict]:
    """Spread over the routes, so a small route still gets enough pairs; then shuffled."""
    rnd, per_route = random.Random(seed), collections.defaultdict(list)
    for h in todo:
        per_route[h["route"]].append(h)
    for lst in per_route.values():
        rnd.shuffle(lst)
    out: list[dict] = []
    while len(out) < n and any(per_route.values()):
        for r in sorted(per_route):
            if per_route[r] and len(out) < n:
                out.append(per_route[r].pop())
    rnd.shuffle(out)
    return out


def show(q: store.Entry, e: store.Entry) -> str:
    w = lambda t: textwrap.fill(t, 110, initial_indent="  ", subsequent_indent="  ")
    body = [ln for ln in store.strip_context(e.answer).splitlines()
            if ln.strip() and not re.fullmatch(r"[|\-: ]+", ln.strip())]   # table rules carry nothing
    body = [ln if len(ln) <= 150 else ln[:150] + " …" for ln in body[:16]] + (["…"] if len(body) > 16 else [])
    return (f"Say you asked this ({q.time}):\n{w(_short(q.match_text, 400))}\n\n"
            f"  … and Claude automatically got this earlier conversation ({e.time}):\n"
            f"{w('Question: ' + _short(e.match_text, 300))}\n  Answer:\n"
            + "\n".join("    " + ln for ln in body))


def label(cfg: dict, scope: str, n: int = 40, redo: bool = False, route: str | None = None,
          ask: Callable[[str], str] = input) -> str:
    by = {e.header: e for e in store.scope_entries(cfg, scope)}
    labels = load_labels(cfg, scope)
    todo = [h for h in candidates(cfg, scope) if (not route or h["route"] == route)
            and (pair_key(h) in labels) == redo and h["q"] in by and h["e"] in by]
    chosen = pick(todo, n)
    if not chosen:
        return f"label {scope}: nothing to label" + (f" on route {route}" if route else "")
    print("\nRubric:\n" + RUBRIC)
    done = 0
    for k, h in enumerate(chosen, 1):
        print(f"\n{'=' * 110}\n[{k}/{len(chosen)}]  " + show(by[h["q"]], by[h["e"]]))
        while True:
            try:
                a = ask("\n  Would that have helped?  1 useful · 2 partly · 3 not · s skip · ? rubric · q stop > ")
            except EOFError:
                a = "q"
            a = a.strip().lower()
            if a == "?":
                print(RUBRIC)
            elif a in KEYS or a in ("s", "q"):
                break
        if a == "q":
            break
        if a in KEYS:
            labels[pair_key(h)] = KEYS[a]
            done += 1
            labels_file(cfg, scope).parent.mkdir(parents=True, exist_ok=True)
            labels_file(cfg, scope).write_text(json.dumps(labels, indent=1, ensure_ascii=False))
    return f"label {scope}: {done} labelled now, {len(labels)} in total. Overview: asked label {scope} --report"


def report(cfg: dict, scope: str) -> str:
    hits, labels, m = candidates(cfg, scope), load_labels(cfg, scope), cfg["matching"]
    rows = [dict(h, mine=VALUE[labels[pair_key(h)]]) for h in hits if labels.get(pair_key(h)) in VALUE]
    if not rows:
        return f"label {scope}: nothing labelled yet"
    out = [f"{len(rows)} labelled of {len(hits)} pairs"]

    def line(name: str, rs: list[dict]) -> None:
        if rs:
            good = sum(r["mine"] >= 0.5 for r in rs)
            out.append(f"  {name:28} n={len(rs):3}  mean {sum(r['mine'] for r in rs) / len(rs):.2f}"
                       f"  useful or partly {good:3} ({good / len(rs):.0%})")

    line("all", rows)
    for r in sorted({x["route"] for x in rows}):
        line(f"route {r}", [x for x in rows if x["route"] == r])
    edges = sorted({m["min_score"], 0.45, 0.6, m["strong_score"], 1.01})
    for lo, hi in zip(edges, edges[1:]):
        line(f"score {lo:.2f}-{hi:.2f} (no ticket)", [x for x in rows if x["route"] != "ticket" and lo <= x["score"] < hi])
    for k in range(m["max_hits"]):
        line(f"rank {k + 1}", [x for x in rows if x["rank"] == k])
    return "\n".join(out)
