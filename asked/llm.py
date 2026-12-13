"""The one place that calls an LLM. Only the weekly jobs and `asked canon` use it (keywords,
synthesize, canon proposals), never the per-prompt hook. The command is configurable ([llm] command),
so any CLI that reads a prompt on stdin and prints the answer works (`claude -p`, `llm`, an API wrapper).

Every prompt is masked (guard.py) right before it leaves, and [llm] enabled = false stops all calls.
The run happens in an empty temporary directory with ASKED_DISABLE=1, so a `claude -p`
run neither logs itself through the hooks nor reads a project's files.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile

from . import guard

OFF = "switched off ([llm] enabled = false)"


class Disabled(RuntimeError):
    pass


def enabled(cfg: dict) -> bool:
    return bool(cfg["llm"]["enabled"])


def run(cfg: dict, prompt: str, model: str | None = None, timeout: int | None = None) -> str:
    llm = cfg["llm"]
    if not enabled(cfg):
        raise Disabled(f"LLM calls are {OFF}")
    prompt, _ = guard.redact_document(prompt)
    cmd = [part.replace("{model}", model or llm["model"]) for part in llm["command"]]
    env = dict(os.environ, ASKED_DISABLE="1")
    with tempfile.TemporaryDirectory() as cwd:
        done = subprocess.run(cmd, input=prompt, capture_output=True, text=True, cwd=cwd, env=env,
                              timeout=timeout or llm["timeout"])
    if done.returncode != 0:
        raise RuntimeError(f"{cmd[0]} exited {done.returncode}: {done.stderr.strip()[-500:]}")
    return done.stdout.strip()


def parse_json(text: str) -> dict:
    """The JSON object in an answer, with or without code fences around it."""
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    start, end = text.find("{"), text.rfind("}")
    return json.loads(text[start:end + 1])


def run_json(cfg: dict, prompt: str, label: str, model: str | None = None) -> dict | None:
    """A JSON answer, with one retry; None when both attempts fail."""
    for attempt in (1, 2):
        try:
            return parse_json(run(cfg, prompt, model))
        except Disabled:
            raise
        except Exception as e:  # noqa: BLE001
            print(f"  {label} attempt {attempt} failed: {e}", flush=True)
    return None
