"""Find earlier entries that fit a new question. No LLM, no network.

Routes, each with its own threshold (config [matching]):
- question:  IDF-weighted cosine between the new question and earlier questions.
- content:   coverage: how much of the question (IDF-weighted) is in an earlier question, meta,
             start of the answer, and its search words.
- keywords:  the same coverage on the earlier question plus its search words in every language.
- ticket:    the question names a ticket that earlier entries worked on: the latest of those.
- embedding: optional ([embeddings]): the questions' vectors are close, in whatever language.

Words in more than `common_frac` of the entries weigh little, and a match must share at least
`min_rare_shared` uncommon words, so "yes, add the WARN" does not match on one common word.
"""
from __future__ import annotations

import getpass
import math
import re
import sqlite3
from pathlib import Path
from typing import Callable

from . import store
from .config import text_config
from .index import CONTENT, KEYWORDS, QUESTION, Index
from .text import Tokenizer

Tokens = Callable[[str], set[str]]


def make_tokens(cfg: dict) -> Tokens:
    """Tokens of a prompt or entry: editor context and paste tags removed; the user and host name,
    and bare confirmations, say nothing about the topic."""
    tk = Tokenizer(text_config(cfg))
    noise = {getpass.getuser().lower(), store.host(cfg).lower()}
    return lambda text: tk.tokens(store.strip_context(text)) - noise


class Weights:
    """IDF over one field of the index, for the words of one question: {word: entry ids}."""

    def __init__(self, postings: dict[str, set[int]], n: int, common_frac: float):
        self.postings, self.n = postings, n
        self.df = {t: len(ids) for t, ids in postings.items()}
        self.common = max(3, int(common_frac * n))

    def idf(self, t: str) -> float:
        return math.log((self.n + 1) / (self.df.get(t, 0) + 0.5))

    def weight(self, s: set[str]) -> float:
        return sum(self.idf(t) ** 2 for t in s)

    def rare(self, shared: set[str]) -> int:
        return sum(1 for t in shared if self.df.get(t, 0) <= self.common)

    def shared(self) -> dict[int, set[str]]:
        """{entry id: the question's words in it}"""
        out: dict[int, set[str]] = {}
        for t, ids in self.postings.items():
            for i in ids:
                out.setdefault(i, set()).add(t)
        return out


TICKET = re.compile(r"\b([A-Z][A-Z0-9]{1,9}-\d{1,6})\b")


def tickets_in(cfg: dict, text: str) -> list[str]:
    if not cfg["languages"]["ticket_pattern"]:
        return []
    skip = set(cfg["matching"]["not_tickets"])
    out: list[str] = []
    for t in TICKET.findall(text):
        if t.split("-")[0] not in skip and t not in out:
            out.append(t)
    return out[:10]


def ticket_keys(cfg: dict, entry: store.Entry) -> set[str]:
    """Tickets from question, follow-up, dir/branch and edited files. Not from the answer or the
    tickets: field, which also takes tickets the answer only mentions in passing."""
    meta = [p for p in entry.meta_parts if not p.startswith(("tickets:", "actions:"))]
    return set(tickets_in(cfg, f"{entry.match_text} {' '.join(meta)}"))


def tickets_asked(cfg: dict, text: str, known: set[str]) -> set[str]:
    """Tickets named in the question, as key (any case) or bare number, if the log knows them."""
    by_number = {k.split("-")[1]: k for k in known}
    found = {k for k in tickets_in(cfg, text.upper()) if k in known}
    return found | {by_number[n] for n in re.findall(r"\b(\d{3,6})\b", text) if n in by_number}


def open_index(cfg: dict, tokens: Tokens, path: Path | str) -> Index:
    """An index that tokenizes like `tokens`; another language or ticket setting rebuilds it."""
    signature = repr((cfg["languages"], cfg["matching"]["not_tickets"], cfg["embeddings"]["model"],
                      getpass.getuser(), store.host(cfg)))
    return Index(path, tokens, lambda entry: ticket_keys(cfg, entry), cfg["matching"]["content_answer_chars"],
                 signature)


def scope_index(cfg: dict, scope: str, tokens: Tokens) -> Index:
    """The scope's index, up to date with the log. A damaged index file is rebuilt."""
    path = store.state_dir(cfg) / f"index-{scope}.sqlite"
    for attempt in (1, 2):
        try:
            index = open_index(cfg, tokens, path)
            index.refresh(store.data_dir(cfg) / scope)
            return index
        except sqlite3.DatabaseError as e:
            if attempt == 2 or isinstance(e, sqlite3.OperationalError):   # locked, disk full: keep the file
                raise
            path.unlink(missing_ok=True)


def find_hits(cfg: dict, q: set[str], asked_text: str, index: Index, seen: set[str], exclude_session: str = "",
              vector: bytes | None = None):
    """-> ([(score, route, entry)], content weights to weigh canon lines with).
    Entries of `exclude_session` do not exist for this search (they are already in its context).
    `vector` is the question's embedding, when that route is on."""
    with index.reading():
        return _find_hits(cfg, q, asked_text, index, seen, exclude_session, vector)


def _find_hits(cfg: dict, q: set[str], asked_text: str, index: Index, seen: set[str], exclude_session: str,
               vector: bytes | None):
    m = cfg["matching"]
    excluded = index.excluded(exclude_session)
    n = index.size() - len(excluded)
    postings = {field: {t: ids - excluded for t, ids in by.items() if ids - excluded}
                for field, by in index.postings(q).items()}
    on_question = Weights(postings[QUESTION], n, m["common_frac"])
    on_content = Weights(postings[CONTENT], n, m["content_rare_frac"])
    on_keywords = Weights(postings[KEYWORDS], n, m["content_rare_frac"])
    scores: dict[int, dict[str, float]] = {}

    # Cosine: question against question, both short.
    close = {i: s for i, s in on_question.shared().items() if on_question.rare(s) >= m["min_rare_shared"]}
    theirs = index.question_tokens(close)
    df = index.question_df(set().union(*theirs.values()), excluded) if theirs else {}
    weigh_entry = Weights({}, n, m["common_frac"])
    weigh_entry.df = df
    for i, shared in close.items():
        below = math.sqrt(on_question.weight(q) * weigh_entry.weight(theirs[i]))
        scores.setdefault(i, {})["question"] = on_question.weight(shared) / below

    # Coverage: share of the question that is in the (long) entry; the entry's length does not count.
    for name, weights in (("content", on_content), ("keywords", on_keywords)):
        for i, shared in weights.shared().items():
            if len(shared) >= m["content_min_shared"] and weights.rare(shared):
                c = weights.weight(shared) / weights.weight(q)
                if c >= m["content_min_cover"]:
                    scores.setdefault(i, {})[name] = c * m["content_weight"]

    by_ticket = {t: [i for i in ids if i not in excluded] for t, ids in index.ticket_entries().items()}
    by_ticket = {t: ids for t, ids in by_ticket.items() if ids}
    for ticket in tickets_asked(cfg, asked_text, set(by_ticket)):
        rows, threads = index.rows(by_ticket[ticket]), set()
        for i in by_ticket[ticket]:   # latest first
            _, header, thread, _ = rows[i]
            if header not in seen and thread not in threads:
                threads.add(thread)
                scores.setdefault(i, {})["ticket"] = m["ticket_score"]
                if len(threads) == m["ticket_hits"]:
                    break

    if vector:
        for i, sim in index.similarities(vector, cfg["embeddings"]["threshold"]).items():
            if i not in excluded:
                scores.setdefault(i, {})["embedding"] = sim

    best = {}
    for i, routes in scores.items():
        # ties between routes go to the first of this order
        ordered = {r: routes[r] for r in ("question", "content", "keywords", "ticket", "embedding") if r in routes}
        route = max(ordered, key=ordered.get)
        if ordered[route] >= m["min_score"]:
            best[i] = (ordered[route], route)
    rows = index.rows(best)

    hits, threads = [], set()
    for i in sorted(best, key=lambda i: (best[i], rows[i][0]), reverse=True):   # ties: latest first
        if len(hits) == m["max_hits"]:
            break
        _, header, thread, entry = rows[i]
        if header in seen or thread in threads:
            continue
        threads.add(thread)
        hits.append((*best[i], entry))
    return hits, on_content


def canon_hits(cfg: dict, scope: str, tokens: Tokens, q: set[str], weigh: Weights) -> list[str]:
    """Canon lines are long and the question short: the share of the question in the line, weighed
    with the log's word frequencies, with at least 2 shared words. No rare-word rule: the canon is
    small and on topic."""
    keywords, scored = store.canon_keywords(cfg, scope), []
    for item in store.split_trust(cfg, scope)[0]:
        shared = q & tokens(f"{item.topic.replace('-', ' ')} {item.text} {keywords.get(item.id, '')}")
        if len(shared) >= 2:
            scored.append((weigh.weight(shared) / weigh.weight(q), item.line))
    return [line for s, line in sorted(scored, reverse=True) if s >= cfg["matching"]["canon_min_cover"]][:6]
