"""The embedding route with a stand-in model: matching, the server on its socket, the backfill."""
import shutil
import struct
import tempfile
import threading
import time

import pytest

from asked import config, embeddings, match, store

pytest.importorskip("numpy")

request_cleanup: list[str] = []
CONCEPTS = [{"thumbnail", "miniatuur"}, {"upload", "foto"}, {"nginx", "betaalpagina"}]


@pytest.fixture(autouse=True)
def cleanup():
    yield
    while request_cleanup:
        shutil.rmtree(request_cleanup.pop(), ignore_errors=True)


def fake(texts):
    """One dimension per concept, so a translated question gets the same vector."""
    out = []
    for text in texts:
        v = [1.0 if c & set(text.lower().split()) else 0.0 for c in CONCEPTS] + [0.01]
        norm = sum(x * x for x in v) ** 0.5
        out.append(struct.pack(f"{len(v)}f", *(x / norm for x in v)))
    return out


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    short = tempfile.mkdtemp(dir="/tmp")   # a unix socket path is short, pytest's tmp_path is not
    monkeypatch.setenv("XDG_RUNTIME_DIR", short)
    request_cleanup.append(short)
    c = config._merge(config.DEFAULTS, {"data_dir": str(tmp_path / "data"), "default_scope": "work"})
    c["embeddings"].update(enabled=True, idle_minutes=0.05)
    for n, q in enumerate(["thumbnail lost after upload", "nginx gives 502"]):
        store.append_entry(c, "work", "2026-12",
                           f"## 2026-12-01 10:0{n} · [a] {q}\n\n**Meta:** session s\n\n**Question:** {q}\n\n"
                           f"**Answer:**\na\n\n---")
    return c


def test_translated_question_is_found(cfg):
    tokens = match.make_tokens(cfg)
    index = match.scope_index(cfg, "work", tokens)
    assert embeddings.backfill(index, fake) == 2 and embeddings.backfill(index, fake) == 0
    asked = "miniatuur weg na foto"
    hits, _ = match.find_hits(cfg, tokens(asked), asked, index, set())
    assert hits == []
    hits, _ = match.find_hits(cfg, tokens(asked), asked, index, set(), vector=fake([asked])[0])
    assert [(route, e.question) for _, route, e in hits] == [("embedding", "thumbnail lost after upload")]


def test_server_answers_and_stops_when_idle(cfg, monkeypatch):
    started = []
    monkeypatch.setattr(embeddings, "start_server", lambda c: started.append(1))
    assert embeddings.encode(cfg, ["x"]) is None and started   # no server yet: the route is skipped
    thread = threading.Thread(target=embeddings.serve, args=(cfg, fake))
    thread.start()
    path = embeddings.socket_path(cfg)
    for _ in range(100):
        if path.exists():
            break
        time.sleep(0.02)
    assert embeddings.encode(cfg, ["nginx", "foto"], timeout=5) == fake(["nginx", "foto"])
    thread.join(timeout=10)
    assert not thread.is_alive() and not path.exists()
