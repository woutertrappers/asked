"""The match index of a scope: the tokens of every log entry in SQLite, so a prompt does not
re-read and re-tokenize the whole log.

    <data_dir>/.state/index-<scope>.sqlite     local only, never synced; safe to delete

`refresh` follows the log: only files that changed are read, only entries that changed are
tokenized. Another tokenizer setting (or package version) rebuilds the index. It holds a copy of
the log text, so it is as private as the log: mode 0600, and removed text is overwritten.
A large first build is saved in batches: a hook that is stopped halfway goes on the next time.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from . import __version__, store

QUESTION, CONTENT, KEYWORDS = 0, 1, 2   # tokens.field
SCHEMA_VERSION = 3
_CHUNK = 500                            # values per IN (...)
_BATCH = 500                            # entries tokenized per transaction

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, sig TEXT);
CREATE TABLE IF NOT EXISTS entries(id INTEGER PRIMARY KEY, file TEXT, pos INTEGER, hash TEXT, eid TEXT,
    header TEXT, session TEXT, thread TEXT, text TEXT, words TEXT);
CREATE TABLE IF NOT EXISTS tokens(token TEXT, field INTEGER, entry INTEGER,
    PRIMARY KEY (token, field, entry)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS keywords(eid TEXT, token TEXT, file TEXT);
CREATE TABLE IF NOT EXISTS tickets(ticket TEXT, entry INTEGER);
CREATE TABLE IF NOT EXISTS vectors(entry INTEGER PRIMARY KEY, vec BLOB);
CREATE INDEX IF NOT EXISTS entries_file ON entries(file);
CREATE INDEX IF NOT EXISTS entries_session ON entries(session);
CREATE INDEX IF NOT EXISTS entries_eid ON entries(eid);
CREATE INDEX IF NOT EXISTS keywords_token ON keywords(token, eid);
CREATE INDEX IF NOT EXISTS keywords_eid ON keywords(eid);
CREATE INDEX IF NOT EXISTS keywords_file ON keywords(file);
CREATE INDEX IF NOT EXISTS tickets_entry ON tickets(entry);
CREATE INDEX IF NOT EXISTS tickets_ticket ON tickets(ticket);
"""


def _chunks(values):
    values = list(values)
    for i in range(0, len(values), _CHUNK):
        part = values[i:i + _CHUNK]
        yield part, ",".join("?" * len(part))


class Index:
    """`tokens` and `ticket_keys` are the matcher's own functions: the index only stores what they give."""

    def __init__(self, path: Path | str, tokens, ticket_keys, answer_chars: int, signature: str = ""):
        self.tokens, self.ticket_keys, self.answer_chars = tokens, ticket_keys, answer_chars
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
        self.db = sqlite3.connect(path, timeout=10, isolation_level=None)
        self.db.execute("PRAGMA secure_delete = ON")
        self.db.execute("PRAGMA cache_size = -65536")   # 64 MB: a first build writes millions of rows
        self.db.execute("PRAGMA synchronous = NORMAL")   # a damaged index is rebuilt
        self.db.executescript(SCHEMA)
        self.signature = json.dumps([SCHEMA_VERSION, __version__, answer_chars, signature])
        if self._stale():
            with self._write():   # drop, not delete: the tables themselves may have changed
                if not self._stale():   # another session did it while we waited
                    return
                for table in ("files", "entries", "tokens", "keywords", "tickets", "vectors"):
                    self.db.execute(f"DROP TABLE {table}")
                for statement in SCHEMA.split(";"):
                    if statement.strip():
                        self.db.execute(statement)
                self.db.execute("INSERT OR REPLACE INTO meta VALUES ('signature', ?)", (self.signature,))

    def _stale(self) -> bool:
        row = self.db.execute("SELECT v FROM meta WHERE k = 'signature'").fetchone()
        return not row or row[0] != self.signature

    @contextmanager
    def reading(self):
        """One snapshot for several queries: another session's refresh waits."""
        self.db.execute("BEGIN")
        try:
            yield
        finally:
            self.db.execute("COMMIT")

    def close(self) -> None:
        self.db.close()

    @contextmanager
    def _write(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        self.db.execute("COMMIT")

    # ---------- writing ----------

    def refresh(self, scope_dir: Path) -> None:
        """Bring the index up to date with <scope>/<host>/*.md and <scope>/<host>/keywords/*.md."""
        found = {}
        for f in [*scope_dir.glob("*/*.md"), *scope_dir.glob("*/keywords/*.md")]:
            try:
                st = f.stat()
            except OSError:
                continue
            found[f.relative_to(scope_dir).as_posix()] = f"{st.st_mtime_ns}:{st.st_size}"
        have = dict(self.db.execute("SELECT path, sig FROM files"))
        for path in sorted(have.keys() | found.keys()):
            if have.get(path) == found.get(path):
                continue
            text, sig = "", found.get(path)
            if sig:
                try:
                    text = (scope_dir / path).read_text()
                except OSError:
                    sig = None
            if path.count("/") == 2:
                with self._write():
                    self._load_keywords(path, text)
                    self._mark(path, sig)
            else:
                entries = store.split_entries(text)
                done = False
                while not done:
                    with self._write():
                        done = self._load_entries(path, entries)
                        if done:
                            self._mark(path, sig)

    def _mark(self, path: str, sig: str | None) -> None:
        if sig:
            self.db.execute("INSERT OR REPLACE INTO files VALUES (?, ?)", (path, sig))
        else:
            self.db.execute("DELETE FROM files WHERE path = ?", (path,))

    def _load_keywords(self, path: str, text: str) -> None:
        self.db.execute("DELETE FROM keywords WHERE file = ?", (path,))
        self.db.executemany("INSERT INTO keywords VALUES (?, ?, ?)", [
            (m.group(1), token, path) for line in text.splitlines() if (m := store.KEYWORD_LINE.match(line))
            for token in self.tokens(m.group(2))])

    def _load_entries(self, path: str, entries: list[store.Entry]) -> bool:
        """Add at most one batch of the new entries of a file; True when the file is complete."""
        old: dict[str, list[tuple[int, int]]] = {}
        for rowid, pos, digest in self.db.execute("SELECT id, pos, hash FROM entries WHERE file = ? ORDER BY pos",
                                                  (path,)):
            old.setdefault(digest, []).append((rowid, pos))
        added = 0
        for pos, entry in enumerate(entries):
            digest = hashlib.sha256(entry.text.encode()).hexdigest()
            if old.get(digest):
                rowid, was = old[digest].pop(0)
                if was != pos:
                    self.db.execute("UPDATE entries SET pos = ? WHERE id = ?", (pos, rowid))
            elif added == _BATCH:
                return False
            else:
                added += self._insert(path, pos, entry, digest)
        self._delete([rowid for rows in old.values() for rowid, _ in rows])
        return True

    def _delete(self, ids: list[int]) -> None:
        for part, marks in _chunks(ids):
            postings = [(token, field, rowid)
                        for rowid, words in self.db.execute(f"SELECT id, words FROM entries WHERE id IN ({marks})", part)
                        for field, tokens in zip((QUESTION, CONTENT), json.loads(words)) for token in tokens]
            self.db.executemany("DELETE FROM tokens WHERE token = ? AND field = ? AND entry = ?", postings)
            self.db.execute(f"DELETE FROM tickets WHERE entry IN ({marks})", part)
            self.db.execute(f"DELETE FROM vectors WHERE entry IN ({marks})", part)
            self.db.execute(f"DELETE FROM entries WHERE id IN ({marks})", part)

    def _insert(self, path: str, pos: int, entry: store.Entry, digest: str) -> bool:
        if not entry.match_text:
            return False
        question = sorted(self.tokens(entry.match_text))
        content = sorted(self.tokens(entry.content_text(self.answer_chars)))
        rowid = self.db.execute(
            "INSERT INTO entries(file, pos, hash, eid, header, session, thread, text, words) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (path, pos, digest, entry.id, entry.header, entry.session, entry.thread, entry.text,
             json.dumps([question, content], ensure_ascii=False))).lastrowid
        self.db.executemany("INSERT INTO tokens VALUES (?, ?, ?)",
                            [(t, QUESTION, rowid) for t in question] + [(t, CONTENT, rowid) for t in content])
        self.db.executemany("INSERT INTO tickets VALUES (?, ?)", [(t, rowid) for t in self.ticket_keys(entry)])
        return True

    def add(self, entry: store.Entry, pos: int) -> None:
        """One entry without a file (replay over the log)."""
        with self._write():
            self._insert("", pos, entry, hashlib.sha256(entry.text.encode()).hexdigest())

    def add_keywords(self, keywords: dict[str, str]) -> None:
        with self._write():
            self._load_keywords("", "".join(f"- {k}: {v}\n" for k, v in keywords.items()))

    # ---------- vectors (embeddings.py) ----------

    def without_vector(self, limit: int) -> list[tuple[int, str]]:
        """[(id, question)], newest first: those are asked about soonest."""
        rows = self.db.execute("SELECT id, text FROM entries WHERE id NOT IN (SELECT entry FROM vectors) "
                               "ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [(i, store.Entry(text).match_text) for i, text in rows]

    def set_vectors(self, vectors: list[tuple[int, bytes]]) -> None:
        with self._write():
            self.db.executemany("INSERT OR REPLACE INTO vectors VALUES (?, ?)", vectors)

    def similarities(self, vector: bytes, at_least: float) -> dict[int, float]:
        """{id: cosine} of the entries whose question is that close."""
        import numpy as np
        rows = [r for r in self.db.execute("SELECT entry, vec FROM vectors") if len(r[1]) == len(vector)]
        if not rows:
            return {}
        sims = np.frombuffer(b"".join(v for _, v in rows), dtype=np.float32).reshape(len(rows), -1) \
            @ np.frombuffer(vector, dtype=np.float32)
        return {rows[i][0]: float(sims[i]) for i in np.nonzero(sims >= at_least)[0]}

    # ---------- reading ----------

    def excluded(self, session: str) -> set[int]:
        if not session:
            return set()
        return {r[0] for r in self.db.execute("SELECT id FROM entries WHERE session = ?", (session,))}

    def size(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM entries").fetchone()[0]

    def postings(self, q: set[str]) -> dict[int, dict[str, set[int]]]:
        """{field: {token: entry ids}} for the words of the question. The content and keywords
        fields include the entry's search words."""
        out: dict[int, dict[str, set[int]]] = {QUESTION: {}, CONTENT: {}, KEYWORDS: {}}
        for part, marks in _chunks(q):
            for token, field, entry in self.db.execute(
                    f"SELECT token, field, entry FROM tokens WHERE token IN ({marks})", part):
                out[field].setdefault(token, set()).add(entry)
            for token, entry in self.db.execute(
                    f"SELECT k.token, e.id FROM keywords k JOIN entries e ON e.eid = k.eid "
                    f"WHERE k.token IN ({marks})", part):
                out[CONTENT].setdefault(token, set()).add(entry)
                out[KEYWORDS].setdefault(token, set()).add(entry)
        for token, ids in out[QUESTION].items():   # search words count next to the question too
            out[KEYWORDS].setdefault(token, set()).update(ids)
        return out

    def question_tokens(self, ids) -> dict[int, set[str]]:
        out: dict[int, set[str]] = {}
        for part, marks in _chunks(ids):
            for rowid, words in self.db.execute(f"SELECT id, words FROM entries WHERE id IN ({marks})", part):
                out[rowid] = set(json.loads(words)[0])
        return out

    def question_df(self, tokens: set[str], excluded: set[int]) -> dict[str, int]:
        out: dict[str, int] = {}
        for part, marks in _chunks(tokens):
            out.update(self.db.execute(f"SELECT token, COUNT(*) FROM tokens WHERE token IN ({marks}) "
                                       f"AND field = {QUESTION} GROUP BY token", part))
        for words in self.question_tokens(excluded).values():
            for token in words & out.keys():
                out[token] -= 1
        return out

    def ticket_entries(self) -> dict[str, list[int]]:
        """{ticket: entry ids, latest first} (the log is chronological per file)."""
        rows = self.db.execute("SELECT t.ticket, e.id, e.file, e.pos FROM tickets t JOIN entries e ON e.id = t.entry")
        by: dict[str, list[tuple]] = {}
        for ticket, rowid, file, pos in rows:
            by.setdefault(ticket, []).append((file.split("/"), pos, rowid))
        return {t: [r[2] for r in sorted(v, reverse=True)] for t, v in by.items()}

    def rows(self, ids) -> dict[int, tuple[tuple, str, str, store.Entry]]:
        """{id: (order in the log, header, thread, entry)}"""
        out = {}
        for part, marks in _chunks(ids):
            for rowid, file, pos, header, thread, text in self.db.execute(
                    f"SELECT id, file, pos, header, thread, text FROM entries WHERE id IN ({marks})", part):
                out[rowid] = ((file.split("/"), pos), header, thread, store.Entry(text))
        return out
