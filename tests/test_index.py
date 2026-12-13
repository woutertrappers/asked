"""The index follows the log: new, changed and removed text, other settings, a damaged file."""
import stat

import pytest

from asked import config, match, store
from asked import index as index_module


def entry(n, q, session="s1"):
    return f"## 2026-12-01 10:{n:02d} · [app] {q}\n\n**Meta:** session {session}\n\n**Question:** {q}\n\n**Answer:**\nanswer {n}\n\n---"


@pytest.fixture
def cfg(tmp_path):
    return config._merge(config.DEFAULTS, {"data_dir": str(tmp_path / "data"), "default_scope": "work"})


QUESTION = "image upload loses thumbnail"


def hits(cfg, question=QUESTION, **kw):
    tokens = match.make_tokens(cfg)
    index = match.scope_index(cfg, "work", tokens)
    found, _ = match.find_hits(cfg, tokens(question), question, index, set(), **kw)
    return [e.question for _, _, e in found]


def path(cfg):
    return store.state_dir(cfg) / "index-work.sqlite"


def test_follows_added_changed_and_removed_text(cfg):
    assert hits(cfg) == []
    log = store.append_entry(cfg, "work", "2026-12", entry(1, "why does the image upload lose the thumbnail"))
    assert len(hits(cfg)) == 1
    log.write_text(entry(1, "how do I rotate the nginx logs") + "\n\n")
    assert hits(cfg) == []
    log.unlink()
    assert hits(cfg, "how do I rotate the nginx logs") == []


def test_removed_text_leaves_the_index_file(cfg):
    log = store.append_entry(cfg, "work", "2026-12", entry(1, "forget zebracorn upload thumbnail"))
    hits(cfg)
    assert b"zebracorn" in path(cfg).read_bytes()
    log.unlink()
    hits(cfg)
    assert b"zebracorn" not in path(cfg).read_bytes()
    assert stat.S_IMODE(path(cfg).stat().st_mode) == 0o600


def test_search_words_added_later_count(cfg):
    store.append_entry(cfg, "work", "2026-12", entry(1, "waarom verdween de tabel"))
    english = "table vanished suddenly"
    assert hits(cfg, english) == []
    eid = next(store.scope_entries(cfg, "work")).id
    f = store.data_dir(cfg) / "work" / store.host(cfg) / "keywords" / "2026-12.md"
    f.parent.mkdir()
    f.write_text(f"- {eid}: table vanished suddenly missing\n")
    assert hits(cfg, english) == ["waarom verdween de tabel"]


def test_own_session_does_not_count(cfg):
    store.append_entry(cfg, "work", "2026-12", entry(1, "image upload loses thumbnail", session="abc12345"))
    assert hits(cfg) and hits(cfg, exclude_session="abc12345") == []


def test_other_language_setting_rebuilds(cfg):
    store.append_entry(cfg, "work", "2026-12", entry(1, "image uploads lose thumbnails"))
    assert hits(cfg)
    cfg["languages"] = {**cfg["languages"], "stemmer": "none"}
    assert hits(cfg) == []


def test_damaged_index_is_rebuilt(cfg):
    store.append_entry(cfg, "work", "2026-12", entry(1, "image upload loses thumbnail"))
    hits(cfg)
    path(cfg).write_bytes(b"not a database" * 100)
    assert hits(cfg)


def test_a_stopped_build_goes_on(cfg, monkeypatch):
    for n in range(5):
        store.append_entry(cfg, "work", "2026-12", entry(n, f"question number{n} about uploads"))
    monkeypatch.setattr(index_module, "_BATCH", 2)
    real, calls = index_module.Index._load_entries, []

    def stop_after_one_batch(self, path, entries):
        if calls:
            raise KeyboardInterrupt
        calls.append(path)
        return real(self, path, entries)

    monkeypatch.setattr(index_module.Index, "_load_entries", stop_after_one_batch)
    with pytest.raises(KeyboardInterrupt):
        hits(cfg)
    monkeypatch.setattr(index_module.Index, "_load_entries", real)
    index = match.scope_index(cfg, "work", match.make_tokens(cfg))
    assert index.size() == 5
