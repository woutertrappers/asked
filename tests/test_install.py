"""asked install / uninstall: only our hooks change, twice is once, other settings stay."""
import json

import pytest

from asked import cli, install


@pytest.fixture
def settings(tmp_path, monkeypatch):
    monkeypatch.setattr(install, "asked_bin", lambda: "/opt/my env/bin/asked")
    monkeypatch.setenv("ASKED_CONFIG", str(tmp_path / "config.toml"))
    f = tmp_path / "settings.json"
    f.write_text(json.dumps({"model": "opus", "hooks": {"UserPromptSubmit": [
        {"hooks": [{"type": "command", "command": "python3 other-hook.py", "timeout": 5}]}]}}))
    return f


def commands(f):
    data = json.loads(f.read_text())
    return {e: [h["command"] for g in gs for h in g["hooks"]] for e, gs in data.get("hooks", {}).items()}


def test_install_adds_hooks_and_keeps_the_rest(settings):
    out = install.install(settings, timer=False)
    assert "5 set" in out and "asked config --example" in out
    cmds = commands(settings)
    assert cmds["UserPromptSubmit"] == ["python3 other-hook.py", "'/opt/my env/bin/asked' hook prompt"]
    assert cmds["SessionStart"] == ["'/opt/my env/bin/asked' sync pull", "'/opt/my env/bin/asked' hook start"]
    assert json.loads(settings.read_text())["model"] == "opus"
    assert "python3 other-hook.py" in settings.with_name("settings.json.asked-backup").read_text()


def test_install_twice_changes_nothing_and_new_path_replaces(settings, monkeypatch):
    install.install(settings, timer=False)
    first = settings.read_text()
    assert "already there" in install.install(settings, timer=False)
    assert settings.read_text() == first
    monkeypatch.setattr(install, "asked_bin", lambda: "/new/bin/asked")
    install.install(settings, timer=False)
    assert commands(settings)["Stop"] == ["/new/bin/asked hook stop"]


def test_dry_run_writes_nothing(settings):
    before = settings.read_text()
    assert install.install(settings, timer=False, dry_run=True).startswith("(dry run")
    assert settings.read_text() == before and not settings.with_name("settings.json.asked-backup").exists()


def test_uninstall_removes_only_ours(settings):
    install.install(settings, timer=False)
    assert "5 removed" in install.uninstall(settings, timer=False)
    assert commands(settings) == {"UserPromptSubmit": ["python3 other-hook.py"]}
    assert "none of ours" in install.uninstall(settings, timer=False)


def test_units_carry_path_and_binary():
    units = install.systemd_units("/opt/my env/bin/asked", {"PATH": "/a:/b", "ASKED_CONFIG": "/c.toml"})
    service = units["asked-weekly.service"]
    assert "ExecStart='/opt/my env/bin/asked' weekly" in service and "Environment=PATH=/a:/b" in service
    assert "OnCalendar=Mon" in units["asked-weekly.timer"]
    plist = install.launchd_plist("/x/asked", {"PATH": "/a&b"}, "/tmp/log")
    assert "<string>/x/asked</string>" in plist and "/a&amp;b" in plist


def test_cli_install(settings, capsys):
    cli.main(["install", "--no-timer", "--settings", str(settings)])
    assert "5 set" in capsys.readouterr().out
    cli.main(["config", "--example"])
    assert "[languages]" in capsys.readouterr().out
