"""Label: replay finds what the hook would inject; blind labelling is saved; report per route."""
import json

import pytest

from asked import config, label, store


def entry(ts, q, a, session):
    return f"## {ts} · [app] {q}\n\n**Meta:** session {session}\n\n**Question:** {q}\n\n**Answer:**\n{a}\n\n---"


@pytest.fixture
def cfg(tmp_path):
    c = config._merge(config.DEFAULTS, {"data_dir": str(tmp_path / "data"), "default_scope": "work",
                                         "languages": {"languages": ["nl", "en"]}})
    for ts, q, a, s in [
        ("2026-12-01 10:00", "why does the image upload lose the thumbnail after a resize", "The thumbnail was written first.", "s1"),
        ("2026-12-02 10:00", "how do I clear the redis session cache", "redis-cli FLUSHDB on the session database", "s2"),
        ("2026-12-03 10:00", "checkout page returns a 502 from nginx", "Raise proxy_read_timeout to 60s.", "s3"),
        ("2026-12-04 10:00", "image upload loses thumbnail after resize again", "Same cause as before.", "s4"),
        ("2026-12-04 10:05", "image upload loses thumbnail after resize, more detail", "Also in this session.", "s4"),
    ]:
        store.append_entry(c, "work", "2026-12", entry(ts, q, a, s))
    return c


def answers(*seq):
    it = iter(seq)
    return lambda prompt: next(it)


def test_replay_is_what_the_hook_would_inject(cfg):
    assert label.write_replay(cfg, "work").startswith("replay work: 1 pairs")
    pairs = json.loads(label.replay_file(cfg, "work").read_text())
    # s4 finds the s1 entry once: not again for its second question (already in that session),
    # and never an entry of its own session
    assert [(p["q"][3:19], p["e"][3:19]) for p in pairs] == [("2026-12-04 10:00", "2026-12-01 10:00")]


def test_label_saves_after_each_answer_and_report(cfg, capsys):
    out = label.label(cfg, "work", ask=answers("?", "1"))
    assert out.startswith("label work: 1 labelled now, 1 in total")
    assert "Pick the strictest" in capsys.readouterr().out
    assert list(label.load_labels(cfg, "work").values()) == ["useful"]
    assert label.label(cfg, "work") == "label work: nothing to label"
    assert label.label(cfg, "work", redo=True, ask=answers("3")).startswith("label work: 1 labelled now, 1 in total")
    report = label.report(cfg, "work")
    assert report.startswith("1 labelled of 1 pairs") and "mean 0.00" in report


def test_variant_pairs_are_mixed_in_and_filterable(cfg):
    label.write_replay(cfg, "work")
    variant = [{"q": "## 2026-12-03 10:00 · [app] checkout page returns a 502 from nginx",
                "e": "## 2026-12-02 10:00 · [app] how do I clear the redis session cache",
                "score": 0.31, "route": "snowball", "rank": 0}]
    (store.state_dir(cfg) / "replay-work-snowball.json").write_text(json.dumps(variant))
    assert label.label(cfg, "work", route="snowball", ask=answers("3")).startswith("label work: 1 labelled now")
    assert "route snowball" in label.report(cfg, "work")
