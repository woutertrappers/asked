"""Weekly: add search words in every configured language to each log entry.

    asked keywords <scope> [--limit N]

Why: the matcher compares words, so a question in one language does not find an earlier one in
another. One LLM call per batch of entries adds the key words in all languages once; after that,
every prompt is matched locally at no token cost.

Writes <data_dir>/<scope>/<host>/keywords/<month>.md with lines `- e-xxxxxxxx: word word ...`.
Each laptop fills only its own entries; sync encrypts the files like the log. Every line passes
guard.py. Written per batch, so an interrupted run loses only the running batches.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import guard, llm, store
from .text import SNOWBALL_NAMES

QUESTION_CHARS = 600
ANSWER_CHARS = 500

# The names of the stemmer's languages, plus those matched on character pairs (no stemmer).
LANGUAGE_NAMES = {code: name.capitalize() for code, name in SNOWBALL_NAMES.items()} | {
    "zh": "Chinese", "ja": "Japanese", "ko": "Korean"}

PROMPT = """Below are questions from someone's work log with an AI assistant{domain}. They are written in {langs}.
Later, a new question in any of these languages must find the right earlier question through shared words.

For each question give 10 to 20 search words about its TOPIC (the start of the answer only helps to
understand the question):
- every key word in {each};
- plus a few synonyms someone would type;
- technical terms and tool names as they are;
- single words, no sentences; no names of people, no passwords or other secrets, no customer data.

Answer with JSON only, no explanation: {{"<id>": "word word ...", ...}}

Questions:
{items}"""


def language_list(languages: list[str]) -> str:
    """["nl", "fr", "en"] -> "Dutch, French and English"."""
    names = [LANGUAGE_NAMES.get(l, l) for l in languages]
    return " and ".join(names) if len(names) < 3 else ", ".join(names[:-1]) + " and " + names[-1]


def build_prompt(languages: list[str], items: dict[str, str], domain: str = "") -> str:
    langs = language_list(languages)
    body = "\n\n".join(f"[{i}]\n{text}" for i, text in items.items())
    return PROMPT.format(langs=langs, each=langs, items=body, domain=f" ({domain})" if domain else "")


CANON_PROMPT = """Below are items from a personal knowledge base{domain}. The questions that must find them
later are written in {langs}.

For each item give 8 to 15 search words: the words someone would type in a question when this item
is the answer.
- Key words and terms in {langs}, including those not literally in the text.
- Single words or fixed technical terms (e.g. rate-limit, cache-busting), no sentences.
- No names of people, no passwords or other secrets, no customer data.

Answer with JSON only, no explanation: {{"<id>": "word word ...", ...}}

Items:
{items}
"""


def build_canon_prompt(cfg: dict, items: dict[str, str]) -> str:
    domain = cfg["keywords"]["domain"]
    return CANON_PROMPT.format(domain=f" ({domain})" if domain else "",
                               langs=language_list(cfg["languages"]["languages"]),
                               items="\n".join(f"[{k}] {t}" for k, t in items.items()))


def clean_words(cfg: dict, words) -> str:
    """One line of search words from a model's answer; "" when the guard refuses it."""
    words = re.sub(r"\s+", " ", str(words)).replace(" · ", " ").strip()
    return "" if guard.blocked(words, tuple(cfg["guard"]["allowed_email_domains"])) else words


def item_text(entry: store.Entry) -> str:
    q = re.sub(r"\s+", " ", store.strip_context(entry.question))[:QUESTION_CHARS]
    follow = store.strip_context(entry.followup)
    a = re.sub(r"\s+", " ", entry.answer)[:ANSWER_CHARS]
    return f"QUESTION: {q}" + (f"\nFOLLOW-UP OF: {follow}" if follow else "") + f"\nSTART OF ANSWER: {a}"


def _run_batch(cfg: dict, batch: list[tuple[str, str]]) -> dict:
    prompt = build_prompt(cfg["languages"]["languages"], dict(batch), cfg["keywords"]["domain"])
    return llm.run_json(cfg, prompt, "batch") or {}


def fill(cfg: dict, scope: str, limit: int | None = None) -> str:
    kc = cfg["keywords"]
    if not (kc["enabled"] and llm.enabled(cfg)):
        return f"keywords {scope}: switched off"
    have = store.entry_keywords(cfg, scope)
    own = store.data_dir(cfg) / scope / store.host(cfg)
    items = [(f.stem, e.id, item_text(e))
             for f in sorted(own.glob("*.md"))
             for e in store.split_entries(f.read_text())
             if e.question and e.id not in have][:limit]
    if not items:
        return f"keywords {scope}: nothing to add"
    month_of = {k: m for m, k, _ in items}
    batches = [items[i:i + kc["batch"]] for i in range(0, len(items), kc["batch"])]
    added = 0
    with ThreadPoolExecutor(kc["parallel"]) as ex:
        futures = [ex.submit(_run_batch, cfg, [(k, t) for _, k, t in b]) for b in batches]
        for done, fut in enumerate(as_completed(futures), 1):
            months: dict[str, dict[str, str]] = {}
            for k, words in fut.result().items():
                if k in month_of and (words := clean_words(cfg, words)):
                    months.setdefault(month_of[k], {})[k] = words
                    added += 1
            for month, lines in months.items():
                target = own / "keywords" / f"{month}.md"
                store.write_id_lines(target, f"Search words per log question ({scope}, {month})",
                                     store.read_id_lines([target]) | lines)
            print(f"  batch {done}/{len(batches)}: {added} so far", flush=True)
    return f"keywords {scope}: {added}/{len(items)} added"
