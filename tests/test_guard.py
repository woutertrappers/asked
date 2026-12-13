"""Secrets are masked without gitleaks, wherever in an entry they end up."""
import json

import pytest

from asked import config, guard, hook, store

S = "Zx9Qk3mPv7Lr2Tn8"   # a made-up secret value

LEAKS = [
    f"DB_PASSWORD={S}",
    f"POSTGRES_PASSWORD: {S}",
    f"PGPASSWORD={S} psql -h db",
    f"AWS_SECRET_ACCESS_KEY={S}{S}",
    f"dbPassword: '{S}'",
    f'{{"client_secret": "{S}"}}',
    f'{{\\"api_key\\": \\"{S}\\"}}',
    f'password = "correct horse {S}"',
    f"SECRET_KEY_BASE={S}",
    f"'password' => '{S}'",
    f"wachtwoord: {S}",
    f"Server=db;Password={S};Encrypt=true",
    f"redis://:{S}@cache:6379",
    f"postgres://app:p@{S}@db/x",
    f"Authorization: Bearer {S}{S}",
    f"Authorization: Basic {S}==",
    f"curl -H 'x: Bearer {S}{S}'",
    f"mytool --password {S}",
    f"mytool --token={S}",
    f"curl -u admin:{S} https://example.com",
    "npm_" + "a1" * 18,
    "sk_live_" + "a1B2" * 6,
]

HARMLESS = [
    "password=$DB_PASSWORD",
    "password: ${{ secrets.DB }}",
    'token = os.environ["TOKEN"]',
    "token: process.env.TOKEN",
    "api_key=<your-key>",
    "password_file: /run/secrets/db",
    "max_tokens: 100000000",
    "the bearer authentication_middleware rejects it",
    "docker run -u 1000:1000 image",
    "git push -u origin feat/x",
    "mytool --token --verbose",
    "password=[REDACTED:assigned-secret]",
    "how do I reset a password: click the link",
]


@pytest.fixture(autouse=True)
def no_gitleaks(monkeypatch):
    """The default install has no gitleaks: the built-in rules must do the work."""
    monkeypatch.setattr(guard, "_gitleaks", lambda text: [])


@pytest.mark.parametrize("text", LEAKS)
def test_secret_is_masked(text):
    secret = text if text.startswith(("npm_", "sk_live_")) else S
    out, rules = guard.redact(text)
    assert secret not in out and rules
    assert guard.redact(out)[0] == out   # masking twice changes nothing


@pytest.mark.parametrize("text", HARMLESS)
def test_harmless_text_stays(text):
    assert guard.redact(text) == (text, [])


@pytest.fixture
def cfg(tmp_path):
    return config._merge(config.DEFAULTS, {"data_dir": str(tmp_path / "data"), "default_scope": "work"})


def everything(cfg) -> str:
    return "".join(p.read_bytes().decode(errors="replace")   # the SQLite index too
                   for p in store.data_dir(cfg).rglob("*") if p.is_file())


def test_no_secret_in_log_or_state_through_followup_or_action(cfg, tmp_path, capsys):
    token = "ghp_" + "a" * 36
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "Bash", "input": {"description": "x" * 80 + f" log in with {token}"}}]}}) + "\n")
    base = {"session_id": "s", "cwd": str(tmp_path)}
    for prompt in (f"deploy the upload service using {token} now please", "yes do"):
        hook.on_prompt(cfg, {**base, "prompt": prompt})
        assert token not in everything(cfg)          # state files
        hook.on_stop(cfg, {**base, "last_assistant_message": "done", "transcript_path": str(transcript)})
    text = everything(cfg)
    assert "**Follow-up of:**" in text and "[REDACTED:github-token]" in text
    assert "ghp_" not in text.replace("[REDACTED:github-token]", "")   # not even a cut-off half
