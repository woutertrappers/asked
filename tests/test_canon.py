"""Canon: only a yes writes; guard and todo checks; replace, remove; proposals; review; injection."""
import sys
from pathlib import Path

import pytest

from asked import canon, config, hook, store, synthesize

FAKE = [sys.executable, str(Path(__file__).with_name("fake_llm.py"))]


@pytest.fixture
def cfg(tmp_path):
    c = config._merge(config.DEFAULTS, {"data_dir": str(tmp_path / "data"), "default_scope": "work",
                                         "languages": {"languages": ["nl", "en"]}, "inject": {"approver": "Alex"},
                                         "canon": {"todo_words": ["nog"]}})
    c["llm"]["command"] = FAKE
    return c


def answers(*seq):
    it = iter(seq)
    return lambda prompt: next(it)


def items(cfg):
    return [(i.kind, i.topic, i.text) for i in store.canon_items(cfg, "work")]


def test_add_writes_item_and_search_words(cfg):
    out = canon.add(cfg, "work", "lessons", "Image Upload", "Resize images in the worker, never in the web request.")
    assert out.startswith("approved into lessons/image-upload (c-") and "1 added" in out
    assert items(cfg) == [("lessons", "image-upload", "Resize images in the worker, never in the web request.")]
    assert list(store.canon_keywords(cfg, "work").values()) == ["image resize worker upload afbeelding"]
    assert canon.add(cfg, "work", "lessons", "image-upload", "Resize images in the worker, never in the web request.") \
        == "already in the canon"


def test_guard_and_todo_checks(cfg):
    assert canon.apply(cfg, "work", {"kind": "memory", "topic": "x", "text": "Token ghp_" + "a" * 36})\
        .startswith("REFUSED by guard")
    assert canon.apply(cfg, "work", {"kind": "lessons", "topic": "x", "text": "Check this later"}) == "TODO? (later)"
    assert canon.apply(cfg, "work", {"kind": "lessons", "topic": "x", "text": "Dit moet nog gebeuren"}) == "TODO? (nog)"
    assert canon.apply(cfg, "work", {"kind": "lessons", "topic": "x", "text": "Check this later", "force": True})\
        .startswith("approved")
    assert canon.apply(cfg, "work", {"kind": "rules", "topic": "x", "text": "y"}).startswith("unknown kind")


def test_replace_and_remove_go_to_the_archive(cfg):
    canon.apply(cfg, "work", {"kind": "memory", "topic": "db", "text": "The app runs on Postgres 15."})
    old = store.canon_item_id("The app runs on Postgres 15.")
    canon.apply(cfg, "work", {"kind": "memory", "topic": "db", "text": "The app runs on Postgres 16.",
                              "replaces": old})
    assert [t for _, _, t in items(cfg)] == ["The app runs on Postgres 16."]
    new = store.canon_item_id("The app runs on Postgres 16.")
    assert canon.remove(cfg, "work", new, "moved to the wiki") == f"{new} removed from memory/db"
    archive = (canon.canon_dir(cfg, "work") / "_archive.md").read_text()
    assert f"replaced by {new}" in archive and "removed: moved to the wiki" in archive
    assert items(cfg) == []


def test_propose_then_review(cfg, capsys):
    assert "no topics yet" in canon.propose(cfg, "work")
    tdir = synthesize.topics_dir(cfg, "work")
    tdir.mkdir(parents=True)
    (tdir / "image-upload.md").write_text("# Image upload\n## Lessons\n- resizing in the request timed out\n")
    out = canon.propose(cfg, "work")
    assert out == "canon work: 2 new proposals, 2 waiting for review; refused by guard: {'github-token': 1}"
    assert canon.propose(cfg, "work").startswith("canon work: 0 new proposals")   # no duplicates
    assert store.pending_proposals(cfg, "work") == 2

    # yes to the lesson; the todo-like decision: yes, then "not anyway" -> keeps waiting
    out = canon.review(cfg, "work", answers("y", "y", "n"))
    assert out.startswith("canon work: 1 approved, 1 still waiting")
    assert items(cfg)[0][2] == "Resize images in the worker, never in the web request."
    assert "TODO?" not in out and "looks like a todo" in capsys.readouterr().out

    assert canon.review(cfg, "work", answers("n")) == "canon work: 0 approved, 0 still waiting"
    assert "Maybe move resizing" in (canon.canon_dir(cfg, "work") / "_rejected.md").read_text()


def test_review_edit_and_stop(cfg):
    canon.save_proposals(cfg, "work", [
        {"kind": "lessons", "topic": "a", "text": "first"}, {"kind": "lessons", "topic": "b", "text": "second"}])
    assert canon.review(cfg, "work", answers("e", "Use the edited text.", "s")).startswith("canon work: 1 approved, 1")
    assert items(cfg)[0][2] == "Use the edited text."
    assert [p["text"] for p in canon.load_proposals(cfg, "work")] == ["second"]


def test_approved_lesson_is_injected_at_start(cfg, capsys, tmp_path):
    canon.apply(cfg, "work", {"kind": "lessons", "topic": "deploy", "text": "Run database migrations before the new image starts."})
    canon.save_proposals(cfg, "work", [{"kind": "memory", "topic": "x", "text": "waiting"}])
    hook.on_start(cfg, {"session_id": "s", "cwd": str(tmp_path)})
    out = capsys.readouterr().out
    assert "approved by Alex" in out and "[deploy] Run database migrations" in out
    assert "1 proposals wait for review" in out and "asked canon review work" in out
