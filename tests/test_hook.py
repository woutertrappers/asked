"""End to end on a synthetic log: a question is logged in one session and found in the next."""
import io
import json

import pytest

from asked import config, guard, hook, store


@pytest.fixture
def cfg(tmp_path):
    return config._merge(config.DEFAULTS, {
        "data_dir": str(tmp_path / "data"),
        "default_scope": "personal",
        "scopes": [{"name": "work", "path_prefixes": [str(tmp_path / "work")]}],
        "languages": {"languages": ["nl", "en"]},
        "inject": {"approver": "Alex"},
    })


def ask(cfg, capsys, session, prompt, cwd, answer=None):
    hook.on_prompt(cfg, {"session_id": session, "prompt": prompt, "cwd": cwd})
    out = capsys.readouterr().out
    if answer:
        hook.on_stop(cfg, {"session_id": session, "last_assistant_message": answer, "cwd": cwd})
    return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""


def seed(cfg, capsys, cwd):
    for i, (q, a) in enumerate([
        ("why does the image upload lose the thumbnail after a resize?", "Because the thumbnail was written before the resize finished."),
        ("how do I clear the redis session cache", "Use redis-cli FLUSHDB on the session database."),
        ("checkout page PROJ-4821 returns a 502 from nginx", "Raise proxy_read_timeout to 60s."),
    ]):
        ask(cfg, capsys, f"seed{i}", q, cwd, a)


def test_logged_question_is_found_in_a_new_session(cfg, capsys, tmp_path):
    work = str(tmp_path / "work" / "app")
    seed(cfg, capsys, work)
    ctx = ask(cfg, capsys, "new", "image upload loses thumbnail after resize, why?", work)
    assert "ASKED BEFORE" in ctx and "written before the resize" in ctx


def test_scopes_do_not_mix(cfg, capsys, tmp_path):
    seed(cfg, capsys, str(tmp_path / "work" / "app"))
    assert ask(cfg, capsys, "other", "image upload loses thumbnail after resize, why?", str(tmp_path / "home")) == ""


def test_ticket_number_finds_the_ticket(cfg, capsys, tmp_path):
    work = str(tmp_path / "work" / "app")
    seed(cfg, capsys, work)
    assert "proxy_read_timeout" in ask(cfg, capsys, "t", "status of 4821 please", work)


def test_noise_prompt_injects_nothing(cfg, capsys, tmp_path):
    work = str(tmp_path / "work" / "app")
    seed(cfg, capsys, work)
    assert ask(cfg, capsys, "n", "ok doe maar", work) == ""


def test_secret_is_masked_in_the_log(cfg, capsys, tmp_path):
    work = str(tmp_path / "work" / "app")
    ask(cfg, capsys, "s", "connect with postgres://app:SuperSecret123@db/x", work, "Done, password=SuperSecret123")
    text = "\n".join(e.text for e in store.scope_entries(cfg, "work"))
    assert "SuperSecret123" not in text and "[REDACTED:" in text


def test_canon_lessons_injected_at_start(cfg, capsys, tmp_path):
    canon = store.data_dir(cfg) / "work" / store.host(cfg) / "canon" / "lessons.md"
    canon.parent.mkdir(parents=True)
    canon.write_text("## deploy\n- Run database migrations before the new image starts.\n")
    hook.on_start(cfg, {"session_id": "x", "cwd": str(tmp_path / "work")})
    out = capsys.readouterr().out
    assert "approved by Alex" in out and "database migrations" in out


def test_hook_never_raises(monkeypatch, tmp_path):
    monkeypatch.setenv("ASKED_CONFIG", str(tmp_path / "missing.toml"))
    monkeypatch.setattr("sys.stdin", io.StringIO("not json"))
    monkeypatch.setattr(config, "DEFAULTS", {**config.DEFAULTS, "data_dir": str(tmp_path / "d")})
    hook.main("prompt")


def test_guard_blocks_personal_data():
    assert guard.blocked("mail jan@private.org") == ["email"]
    assert guard.blocked("mail someone@example.com") == []
