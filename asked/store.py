"""The log: one markdown entry per question and answer, per scope, per laptop, per month.

    <data_dir>/<scope>/<host>/<YYYY-MM>.md              entries (readable, local only)
    <data_dir>/<scope>/<host>/keywords/<YYYY-MM>.md     search words per entry (keywords.py)
    <data_dir>/<scope>/<host>/canon/<kind>.md           approved items: memory, decisions, lessons
    <data_dir>/<scope>/<host>/canon/_keywords.md        search words per canon item
    <data_dir>/<scope>/<host>/canon/_removed.md         canon items removed here, of any laptop
    <data_dir>/<scope>/<host>/canon/_proposals.json     proposals waiting for review
    <data_dir>/.state/                                  hook state, index, trusted items (not synced)

Entry:
    ## 2026-12-10 13:04 · [project] title
    **Meta:** session 1a2b3c4d · dir ~/src/app (main) · edited: ... · actions: ... · tools: ... · tickets: ...
    **Follow-up of:** <earlier question>      (only for short follow-ups such as "ok, do that")
    **Question:** ...
    **Answer:**
    ...
    ---

Each laptop writes only its own <host> folder, so a sync never merges a file two laptops changed.
"""
from __future__ import annotations

import hashlib
import json
import platform
import re
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

ENTRY_START = re.compile(r"^## \d{4}-\d{2}-\d{2} \d{2}:\d{2} · \[[^\]]*\]", re.M)
META, FOLLOWUP, QUESTION, ANSWER = "**Meta:**", "**Follow-up of:**", "**Question:**", "**Answer:**"
CANON_KINDS = ("memory", "decisions", "lessons")

# Editor context that Claude Code adds to a prompt (<ide_opened_file>, <ide_selection>, ...) is not
# part of the question, and made unrelated questions look alike. Unclosed: only to the end of the line.
IDE_CONTEXT = re.compile(r"<(ide_[a-z_]+)>.*?</\1>", re.S)
IDE_UNCLOSED = re.compile(r"<ide_[a-z_]+>[^\n]*")
PASTE_TAG = re.compile(r"</?pasted_content[^>]*>")   # the tags, not the pasted text


# ---------- places ----------

def data_dir(cfg: dict) -> Path:
    return Path(cfg["data_dir"]).expanduser()


def state_dir(cfg: dict) -> Path:
    return data_dir(cfg) / ".state"


def host(cfg: dict) -> str:
    """This laptop's folder name: [host] in the config, else the hostname at first use. It is
    remembered, because a hostname can change (macOS does so with the network)."""
    if cfg.get("host"):
        return re.sub(r"[^A-Za-z0-9_.-]", "-", cfg["host"]).strip(".") or "unknown"
    f = state_dir(cfg) / "host"
    try:
        if name := f.read_text().strip():
            return name
    except OSError:
        pass
    name = platform.node().split(".")[0] or "unknown"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(name + "\n")
    return name


def secure(cfg: dict) -> None:
    """Only the owner gets into data_dir, also when it was created before this rule."""
    d = data_dir(cfg)
    try:
        if d.stat().st_mode & 0o077:
            d.chmod(0o700)
    except OSError:
        pass


# ---------- entries ----------

def strip_context(text: str) -> str:
    return PASTE_TAG.sub(" ", IDE_UNCLOSED.sub("", IDE_CONTEXT.sub("", text or ""))).strip()


class Entry:
    """One log entry; `text` is the markdown, everything else is read from it."""

    def __init__(self, text: str):
        self.text = text

    def __eq__(self, other) -> bool:
        return isinstance(other, Entry) and self.text == other.text

    def __hash__(self) -> int:
        return hash(self.text)

    def __repr__(self) -> str:
        return f"Entry({self.header!r})"

    def _field(self, label: str) -> str:
        m = re.search(rf"^{re.escape(label)}\s*(.*)$", self.text, re.M)
        return m.group(1).strip() if m else ""

    @cached_property
    def header(self) -> str:
        return self.text.splitlines()[0] if self.text else ""

    @cached_property
    def time(self) -> str:
        """"YYYY-MM-DD HH:MM", or ""."""
        m = re.match(r"## (\d{4}-\d{2}-\d{2} \d{2}:\d{2})", self.text)
        return m.group(1) if m else ""

    @cached_property
    def question(self) -> str:
        m = re.search(rf"{re.escape(QUESTION)}\s*(.*?)\n{re.escape(ANSWER)}", self.text, re.S)
        return m.group(1).strip() if m else ""

    @cached_property
    def followup(self) -> str:
        return self._field(FOLLOWUP)

    @cached_property
    def answer(self) -> str:
        answer = self.text.split(ANSWER, 1)[1].strip() if ANSWER in self.text else ""
        return re.sub(r"\n---\s*$", "", answer)

    @cached_property
    def meta(self) -> str:
        return self._field(META)

    @cached_property
    def meta_parts(self) -> list[str]:
        return [p.strip() for p in self.meta.split(" · ")] if self.meta else []

    @cached_property
    def session(self) -> str:
        m = re.search(rf"^{re.escape(META)} session (\w+)", self.text, re.M)
        return m.group(1) if m else ""

    @cached_property
    def match_text(self) -> str:
        """The question plus the question it follows up on (a short follow-up has no content of its own)."""
        return f"{self.question} {self.followup}".strip()

    def content_text(self, answer_chars: int) -> str:
        """Question, edited files, actions and tickets (paths as loose words) and the start of the answer."""
        parts = [p.split(":", 1)[1] for p in self.meta_parts if p.startswith(("edited:", "actions:", "tickets:"))]
        meta = re.sub(r"[/~]", " ", " ".join(parts))
        return f"{self.match_text} {meta} {self.answer[:answer_chars]}"

    @cached_property
    def thread(self) -> str:
        """One hit per thread: a follow-up carries the text of the question that started it."""
        return (self.followup or self.question)[:60]

    @cached_property
    def id(self) -> str:
        """Time + session + question without editor context. Not the header: it may be rewritten."""
        q = re.sub(r"\s+", " ", strip_context(self.question))[:200]
        key = f"{self.time or self.header}|{self.session}|{q}"
        return "e-" + hashlib.sha256(key.encode()).hexdigest()[:8]


def split_entries(md: str) -> list[Entry]:
    """Headings inside an answer do not split an entry."""
    starts = [m.start() for m in ENTRY_START.finditer(md)]
    return [Entry(md[a:b].strip()) for a, b in zip(starts, [*starts[1:], len(md)])]


def scope_entries(cfg: dict, scope: str):
    for f in sorted((data_dir(cfg) / scope).glob("*/*.md")):
        try:
            text = f.read_text()
        except OSError:
            continue
        yield from split_entries(text)


def append_entry(cfg: dict, scope: str, month: str, entry: str) -> Path:
    target = data_dir(cfg) / scope / host(cfg) / f"{month}.md"
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a") as f:
        f.write(entry.rstrip() + "\n\n")
    return target


# ---------- "- id: words" files ----------

KEYWORD_LINE = re.compile(r"^- ([ce]-[0-9a-f]{6,8}): (.+)$")


def read_id_lines(files) -> dict[str, str]:
    out: dict[str, str] = {}
    for f in sorted(files):
        try:
            lines = f.read_text().splitlines()
        except OSError:
            continue
        for line in lines:
            if (m := KEYWORD_LINE.match(line)):
                out[m.group(1)] = m.group(2)
    return out


def write_id_lines(path: Path, title: str, lines: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# {title}\n\n" + "".join(f"- {k}: {v}\n" for k, v in sorted(lines.items())))


def entry_keywords(cfg: dict, scope: str) -> dict[str, str]:
    """{entry id: search words} from every laptop of the scope (keywords.py)."""
    return read_id_lines((data_dir(cfg) / scope).glob("*/keywords/*.md"))


def canon_keywords(cfg: dict, scope: str) -> dict[str, str]:
    return read_id_lines((data_dir(cfg) / scope).glob("*/canon/_keywords.md"))


# ---------- canon ----------

# A line written by hand has no source, date or id: it counts all the same.
CANON_LINE = re.compile(r"^- (?P<text>.+?)(?: · source: (?P<source>[^·]*?) · approved (?P<date>\d{4}-\d{2}-\d{2})"
                        r" · (?P<id>c-[0-9a-f]{6}))?$")
REMOVED_LINE = re.compile(r"^- (c-[0-9a-f]{6}): ")


@dataclass(frozen=True)
class CanonItem:
    kind: str
    topic: str
    text: str
    source: str
    date: str
    id: str
    host: str

    @property
    def line(self) -> str:
        """As shown to Claude."""
        return f"[{self.kind}/{self.topic}] {self.text}"

    @property
    def key(self) -> str:
        """What "trusted" is recorded for: a changed text or topic asks again."""
        return hashlib.sha256(f"{self.kind}|{self.topic}|{self.text}".encode()).hexdigest()


def canon_item_id(text: str) -> str:
    return "c-" + hashlib.sha256(text.strip().lower().encode()).hexdigest()[:6]


def parse_canon(md: str, kind: str, host_name: str) -> list[CanonItem]:
    out, topic = [], "general"
    for line in md.splitlines():
        if line.startswith("## "):
            topic = line[3:].strip()
        elif (m := CANON_LINE.match(line.rstrip())):
            text = m["text"].strip()
            out.append(CanonItem(kind, topic, text, m["source"] or "by hand", m["date"] or "",
                                 m["id"] or canon_item_id(text), host_name))
    return out


def removed_canon(cfg: dict, scope: str) -> dict[str, str]:
    """{item id: laptop that removed it}."""
    out = {}
    for f in sorted((data_dir(cfg) / scope).glob("*/canon/_removed.md")):
        for line in f.read_text().splitlines():
            if (m := REMOVED_LINE.match(line)):
                out[m.group(1)] = f.parent.parent.name
    return out


def canon_items(cfg: dict, scope: str, kinds=CANON_KINDS) -> list[CanonItem]:
    """Every laptop's items that were not removed, trusted or not."""
    removed, out, seen = removed_canon(cfg, scope), [], set()
    own = host(cfg)
    for kind in kinds:
        files = sorted((data_dir(cfg) / scope).glob(f"*/canon/{kind}.md"),
                       key=lambda f: (f.parent.parent.name != own, f))   # own first: it wins a duplicate
        for f in files:
            for item in parse_canon(f.read_text(), kind, f.parent.parent.name):
                if item.id not in removed and (kind, item.id) not in seen:
                    seen.add((kind, item.id))
                    out.append(item)
    return out


def trusted_file(cfg: dict, scope: str) -> Path:
    return state_dir(cfg) / f"trusted-{scope}.json"


def trusted_keys(cfg: dict, scope: str) -> set[str]:
    try:
        return set(json.loads(trusted_file(cfg, scope).read_text()))
    except (OSError, ValueError):
        return set()


def split_trust(cfg: dict, scope: str, kinds=CANON_KINDS) -> tuple[list[CanonItem], list[CanonItem]]:
    """-> (items to put in front of Claude, items of another laptop that wait for an ok here).
    Whoever can push to the vault can write another laptop's files, so those need one yes."""
    items = canon_items(cfg, scope, kinds)
    if cfg["canon"]["trust_other_hosts"]:
        return items, []
    own, trusted = host(cfg), trusted_keys(cfg, scope)
    ok = [i for i in items if i.host == own or i.key in trusted]
    return ok, [i for i in items if i not in ok]


def pending_proposals(cfg: dict, scope: str) -> int:
    n = 0
    for f in (data_dir(cfg) / scope).glob("*/canon/_proposals.json"):
        try:
            n += len(json.loads(f.read_text()))
        except (OSError, ValueError):
            pass
    return n
