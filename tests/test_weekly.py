"""Weekly jobs and encrypted sync, with a fake LLM and real age + git."""
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from asked import config, keywords, store, synthesize
from asked.sync import Sync

FAKE = [sys.executable, str(Path(__file__).with_name("fake_llm.py"))]


def entry(ts, q, a, session="s1"):
    return f"## {ts} · [app] {q}\n\n**Meta:** session {session}\n\n**Question:** {q}\n\n**Answer:**\n{a}\n\n---"


@pytest.fixture
def cfg(tmp_path):
    c = config._merge(config.DEFAULTS, {"data_dir": str(tmp_path / "data"), "default_scope": "work",
                                         "languages": {"languages": ["nl", "en"]}})
    c["llm"]["command"] = FAKE
    for ts, q in [("2026-12-01 10:00", "waarom verdween de tabel"), ("2026-12-02 11:00", "redis cache legen")]:
        store.append_entry(c, "work", "2026-12", entry(ts, q, "answer"))
    return c


def test_keywords_fill_once(cfg):
    assert keywords.fill(cfg, "work") == "keywords work: 2/2 added"
    assert keywords.fill(cfg, "work") == "keywords work: nothing to add"
    kw = store.entry_keywords(cfg, "work")
    assert len(kw) == 2 and all("table" in v for v in kw.values())


def test_keywords_prompt_names_every_language():
    p = keywords.build_prompt(["nl", "fr", "en"], {"e-1": "q"}, "web development")
    assert "Dutch, French and English" in p and "(web development)" in p


def test_synthesize_writes_topics_and_remembers_where_it_stopped(cfg):
    assert "2 files" in synthesize.run(cfg, "work").message
    tdir = synthesize.topics_dir(cfg, "work")
    assert (tdir / "image-upload.md").exists() and (tdir / "_digest.md").exists()
    assert synthesize.run(cfg, "work") == (False, "synthesize work: no new items")


@pytest.mark.skipif(not shutil.which("age-keygen"), reason="age not installed")
def test_sync_between_two_laptops(tmp_path, monkeypatch):
    git = lambda *a, cwd=tmp_path: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)
    git("init", "-q", "--bare", "-b", "main", "remote.git")
    key = tmp_path / "key.txt"
    subprocess.run(["age-keygen", "-o", str(key)], check=True, capture_output=True)
    pub = subprocess.run(["age-keygen", "-y", str(key)], check=True, capture_output=True, text=True).stdout.strip()
    (tmp_path / "recipients.txt").write_text(f"# laptop\n{pub}\n")
    laptops = {}
    for name in ("a", "b"):
        git("clone", "-q", "remote.git", f"vault-{name}")
        for k, v in (("user.email", "t@example.com"), ("user.name", "t")):
            git("config", k, v, cwd=tmp_path / f"vault-{name}")
        laptops[name] = config._merge(config.DEFAULTS, {
            "data_dir": str(tmp_path / f"data-{name}"), "vault_dir": str(tmp_path / f"vault-{name}"),
            "scopes": [{"name": "work", "recipients": str(tmp_path / "recipients.txt"), "identity": str(key)}]})

    monkeypatch.setattr(store, "host", lambda cfg: "laptop-a")
    store.append_entry(laptops["a"], "work", "2026-12", entry("2026-12-01 10:00", "secret plan", "answer"))
    Sync(laptops["a"]).run()
    pushed = subprocess.run(["git", "ls-tree", "-r", "--name-only", "origin/main"], cwd=tmp_path / "vault-a",
                            capture_output=True, text=True).stdout.split()
    assert pushed == ["enc/work/laptop-a/2026-12.md.age"]   # only the encrypted file
    assert b"secret plan" not in (tmp_path / "vault-a" / pushed[0]).read_bytes()

    monkeypatch.setattr(store, "host", lambda cfg: "laptop-b")
    Sync(laptops["b"]).run()
    assert "secret plan" in (tmp_path / "data-b" / "work" / "laptop-a" / "2026-12.md").read_text()


def test_sync_refuses_a_plain_file_in_enc(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path / "v")], check=True)
    (tmp_path / "v" / "enc").mkdir()
    (tmp_path / "v" / "enc" / "oops.md").write_text("plain")
    cfg = config._merge(config.DEFAULTS, {"data_dir": str(tmp_path / "d"), "vault_dir": str(tmp_path / "v")})
    assert Sync(cfg).commit_enc() is False
    assert "STOPPED" in (tmp_path / "d" / "sync.log").read_text()
