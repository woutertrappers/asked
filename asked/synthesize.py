"""Weekly: turn the log of a scope into topics and a digest.

    asked synthesize <scope> [--all] [--dry-run]

1. map:    the new entries (since the last run, or --all) in batches to the LLM ([llm] model):
           per topic what was done or decided, what is open, lessons, what is coming, plus
           recurring problems and skill candidates. Every claim with its source.
2. reduce: all of it, with the existing topic files, to the LLM ([llm] reduce_model): updated
           topic files and a digest.
3. writes <data_dir>/<scope>/<host>/topics/<slug>.md and topics/_digest.md (+ digest/<date>.md).
   Sync encrypts them like the log. Your own corrections in topics/_corrections.md always win.

log (every question) -> topics (what keeps coming back) -> canon proposals (canon.py) -> canon.
"""
from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

from . import llm, store

MAX_Q, MAX_A = 1500, 2500

SAFETY = ("NEVER copy passwords, tokens, API keys, private keys, connection strings with credentials, "
          "personal data of customers or their clients, or HR data. At most say that a credential is "
          "needed and where it is kept.")

MAP_PROMPT = """You analyse a log of questions a user asked an AI coding assistant, and its answers (scope: {scope}).
Each item starts with '## <date time> · [project] title'; the date+time is the SOURCE id of the item.

Extract per topic what is useful to continue the work later. A topic is a project, system or line
of work (e.g. 'image-upload', 'deploy-pipeline', 'dev-environment'), not a single question. Use short
kebab-case slugs. Ignore small talk and items without content.

Per topic:
- done: what was built, solved or found out (facts, concrete: files, commands, tickets)
- decisions: decisions and why
- open: what still has to happen, what is stuck, who or what it waits for
- lessons: pitfalls and insights that save time next time
- upcoming: what is coming (announced releases, deadlines, dependencies)
Across topics:
- recurring_problems: problems that come back more than once (expired tokens, auth, ports)
- skill_candidates: tasks the user asks for repeatedly that could become a skill

Every claim gets 'source': a list of source ids ("2026-12-10 13:04"). No source = leave it out.
{safety}

Answer with ONLY valid JSON, no explanation or code fences:
{{"topics":[{{"slug":"...","title":"...","done":[{{"text":"...","source":["..."]}}],"decisions":[...],"open":[...],"lessons":[...],"upcoming":[...]}}],
 "recurring_problems":[{{"text":"...","source":["..."]}}],"skill_candidates":[{{"text":"...","source":["..."]}}]}}

=== ITEMS ===
{items}
"""

REDUCE_PROMPT = """You turn partial analyses of a user's AI-assistant log (scope: {scope}) into a maintained knowledge base per topic.
Today is {today}.

Input:
1. EXISTING TOPICS: the current topic files (may be empty on a first run).
2. NEW ANALYSES: JSON per batch with topics, recurring problems and skill candidates, each with source ids.

Task:
- Merge topics with the same meaning (different slugs for the same thing = one topic). Aim for at most
  about {max_topics} topics; very small topics go into a related topic or into 'misc'.
- Update existing topics: add new work, move solved open points to 'Done'; for conflicting facts the
  newest wins, and say that it changed.
- Keep each topic short and useful (guideline: at most ~60 lines). Sources as [YYYY-MM-DD HH:MM], comma-separated.
- Write in {language}, short sentences, bullets.
{safety}

Format per topic (exactly these headings; leave out empty sections):

=== TOPIC: <slug> | <title> ===
# <title>
Last updated: {today} · Items: <number of source ids> · Period: <first> – <last>

## Status
<2-4 sentences: where this stands now>
## Done
## Decisions
## Open
## Lessons
## Coming up

Then exactly one digest:

=== DIGEST ===
# Digest {scope} — {today}
## Topics
<table: topic | status in one line | open points (count)>
## Recurring problems
<with sources and a proposal to solve it for good>
## Open threads
<the most important open points across topics, oldest first>
## Coming up
## Skill candidates
<per candidate: what, how often asked (sources), proposal. Only tasks for which NO installed skill
exists (see EXISTING SKILLS); count 'how often' only from the sources you name.>
## Installed skills to use better
<installed skills where the items show the work was still done by hand, or a step is missing:
which skill, what went wrong (sources), proposal. Leave out if there is nothing.>

Give ONLY these blocks, nothing before or after.

=== EXISTING SKILLS ===
{skills}

=== EXISTING TOPICS ===
{existing}

=== NEW ANALYSES ===
{analyses}
"""

SKILL_GLOBS = ["skills/*/SKILL.md", "plugins/**/SKILL.md"]


def installed_skills() -> str:
    """Name + short description of the Claude Code skills on disk, so the digest does not propose
    a skill that already exists."""
    found: dict[str, str] = {}
    base = Path.home() / ".claude"
    for pattern in SKILL_GLOBS:
        for f in sorted(base.glob(pattern)):
            text = f.read_text(errors="ignore")
            fm = text.split("---", 2)[1] if text.startswith("---") else ""
            name = re.search(r"^name:\s*(.+)$", fm, re.M)
            desc = re.search(r"^description:[ \t]*(.+)$", fm, re.M)
            if name:
                found.setdefault(name.group(1).strip().strip("'\""), (desc.group(1).strip().strip("'\"") if desc else "")[:160])
    return "\n".join(f"- {n}: {d}" for n, d in sorted(found.items())) or "(none)"


class Result(NamedTuple):
    wrote: bool      # new topics were written
    message: str


def topics_dir(cfg: dict, scope: str) -> Path:
    return store.data_dir(cfg) / scope / store.host(cfg) / "topics"


def clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n] + " …"


def compact(entry: store.Entry) -> str:
    parts = [entry.header]
    if entry.meta:
        parts.append(f"{store.META} {entry.meta}")
    if entry.followup:
        parts.append(f"{store.FOLLOWUP} {entry.followup}")
    return "\n".join(parts + [f"Question: {clip(entry.question, MAX_Q)}",
                              f"Answer: {clip(entry.answer.rstrip('-').strip(), MAX_A)}"])


def new_entries(cfg: dict, scope: str, state: dict) -> list[store.Entry]:
    """What no earlier run has seen, by id: entries that another laptop's sync brings in late
    are older than the last one. (`last_entry` is what an imported state holds.)"""
    done, last = set(state.get("done", [])), state.get("last_entry") if "done" not in state else None
    out = [e for e in store.scope_entries(cfg, scope)
           if e.time and e.id not in done and not (last and e.time <= last)]
    return sorted(out, key=lambda e: e.time)


def batches(texts: list[str], max_chars: int) -> list[list[int]]:
    """Indexes of the texts per batch."""
    out: list[list[int]] = []
    size = 0
    for i, text in enumerate(texts):
        if not out or size + len(text) > max_chars:
            out.append([])
            size = 0
        out[-1].append(i)
        size += len(text) + 2
    return out


def _map(cfg: dict, scope: str, batch: str, i: int, n: int) -> dict:
    out = llm.run_json(cfg, MAP_PROMPT.format(scope=scope, safety=SAFETY, items=batch), f"map {i}/{n}")
    if out is None:
        return {"topics": [], "recurring_problems": [], "skill_candidates": [], "error": f"batch {i}"}
    print(f"  map {i}/{n} ok: {len(out.get('topics', []))} topics", flush=True)
    return out


def write_outputs(tdir: Path, text: str, today: str) -> list[str]:
    tdir.mkdir(parents=True, exist_ok=True)
    written = []
    blocks = re.split(r"^=== (TOPIC: .+?|DIGEST) ===\s*$", text, flags=re.M)
    for label, body in zip(blocks[1::2], blocks[2::2]):
        body = body.strip() + "\n"
        if label == "DIGEST":
            (tdir / "_digest.md").write_text(body)
            (tdir / "digest").mkdir(exist_ok=True)
            (tdir / "digest" / f"{today}.md").write_text(body)
            written.append("_digest.md")
        else:
            slug = re.sub(r"[^a-z0-9-]", "-", label[len("TOPIC:"):].split("|")[0].strip().lower()).strip("-")
            if slug:
                (tdir / f"{slug}.md").write_text(body)
                written.append(f"{slug}.md")
    return written


def run(cfg: dict, scope: str, all_entries: bool = False, dry_run: bool = False) -> Result:
    sc = cfg["synthesize"]
    if not (sc["enabled"] and llm.enabled(cfg)):
        return Result(False, f"synthesize {scope}: switched off")
    tdir = topics_dir(cfg, scope)
    sf = tdir / "_state.json"
    state = json.loads(sf.read_text()) if sf.exists() else {}
    entries = new_entries(cfg, scope, {} if all_entries else state)
    if not entries:
        return Result(False, f"synthesize {scope}: no new items")
    texts = [compact(e) for e in entries]
    groups = batches(texts, sc["batch_chars"])
    parts = ["\n\n".join(texts[i] for i in g) for g in groups]
    print(f"{scope}: {len(entries)} items ({entries[0].time} – {entries[-1].time}), {len(parts)} batches, "
          f"{sum(map(len, parts)) // 1000}k characters", flush=True)
    if dry_run:
        return Result(False, f"synthesize {scope}: dry run")
    with ThreadPoolExecutor(sc["parallel"]) as ex:
        analyses = list(ex.map(lambda ip: _map(cfg, scope, ip[1], ip[0], len(parts)), enumerate(parts, 1)))
    failed = [n for n, a in enumerate(analyses) if "error" in a]
    if len(failed) == len(parts):
        return Result(False, f"synthesize {scope}: every batch failed, nothing written")
    existing = "\n\n".join(f"=== TOPIC: {f.stem} ===\n{f.read_text()}"
                           for f in sorted(tdir.glob("*.md")) if not f.name.startswith("_")) if tdir.exists() else ""
    corrections = tdir / "_corrections.md"
    if corrections.exists():
        existing = f"=== CORRECTIONS BY THE USER (always win) ===\n{corrections.read_text()}\n\n{existing}"
    today = datetime.now().strftime("%Y-%m-%d")
    print("  reduce …", flush=True)
    result = llm.run(cfg, REDUCE_PROMPT.format(
        scope=scope, today=today, safety=SAFETY, skills=installed_skills(), existing=existing or "(none)",
        analyses=json.dumps(analyses, ensure_ascii=False), language=sc["language"], max_topics=sc["max_topics"]),
        model=cfg["llm"]["reduce_model"], timeout=3600)
    written = write_outputs(tdir, result, today)
    if not written:
        raw = tdir / f"_reduce-raw-{today}.txt"
        raw.write_text(result)
        raise RuntimeError(f"reduce returned no recognisable blocks; raw output in {raw}")
    # Items of a failed batch stay new, so the next run takes them again.
    lost = {i for n in failed for i in groups[n]}
    done = set(state.get("done", []))
    if "done" not in state and state.get("last_entry"):
        done |= {e.id for e in store.scope_entries(cfg, scope) if e.time and e.time <= state["last_entry"]}
    done |= {e.id for i, e in enumerate(entries) if i not in lost}
    sf.write_text(json.dumps({"done": sorted(done), "last_run": datetime.now().isoformat(timespec="minutes")}))
    return Result(True, f"synthesize {scope}: {len(written)} files in {tdir}"
                  + (f"; FAILED batches: {len(failed)} (their items come again)" if failed else ""))
