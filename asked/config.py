"""Load the user's config (TOML) over the defaults below.

Location: $ASKED_CONFIG, else ~/.config/asked/config.toml. Example: `asked config --example`.
"""
from __future__ import annotations

import copy
import os
import re
import tomllib
from fnmatch import fnmatchcase as fnmatch
from pathlib import Path

from .text import TextConfig

DEFAULTS: dict = {
    "data_dir": "~/.local/share/asked",   # plain log, local only; never in a repo
    "vault_dir": "",                            # git checkout of your private, encrypted vault repo
    "default_scope": "default",
    "scopes": [],                               # [{name, path_prefixes, folders, recipients, identity | identity_command}]
    "host": "",                                 # this laptop's folder name; empty: the hostname at first use
    "languages": {
        "languages": ["en"],
        "stemmer": "snowball",
        "stopwords": "builtin",
        "extra_stopwords": [],
        "keep_words": [],
        "cjk_bigrams": False,
        "ticket_pattern": r"[a-z][a-z0-9]*-(\d{3,})",
    },
    "matching": {
        "min_score": 0.30,          # IDF-weighted cosine for "you asked this before"
        "min_rare_shared": 2,       # shared words that are not common in the log
        "common_frac": 0.02,        # a word in more than 2% of entries counts as common
        "content_answer_chars": 1000,  # start of the answer that the content route searches
        "content_min_cover": 0.7,   # share of the question (IDF-weighted) found in an earlier entry
        "content_min_shared": 3,    # two words meet too easily in a long answer
        "content_rare_frac": 0.05,
        "content_weight": 0.6,      # a match on the question itself weighs more
        "strong_score": 0.65,       # from here Claude is asked to mention the match
        "max_hits": 3,
        "ticket_hits": 2,           # a question naming a ticket gets its latest entries
        "ticket_score": 0.5,
        "canon_min_cover": 0.4,
        "short_prompt_tokens": 3,   # fewer content words = a follow-up ("ok, do that")
        "not_tickets": ["UTF", "SHA", "ISO", "RFC", "TLS", "HTTP", "AES", "GPT", "WCAG", "CVE", "COVID", "ES", "EN"],
    },
    "inject": {"max_chars": 1500, "question_chars": 300, "canon_max_chars": 2500, "approver": "the user"},
    "log": {"answer_chars": 3000, "state_max_days": 7},
    "guard": {"allowed_email_domains": ["example.com"]},
    # A local embedding route (pip install "asked[embeddings]"); `asked index` fetches the model once.
    "embeddings": {"enabled": False, "model": "minishlab/potion-multilingual-128M", "threshold": 0.50,
                   "idle_minutes": 60},
    # Only the weekly jobs call an LLM. The command reads the prompt on stdin and prints the answer;
    # {model} is replaced by `model` (map steps, keywords) or `reduce_model` (topics).
    "llm": {"enabled": True,          # false: nothing is ever sent to a model
            "command": ["claude", "-p", "--model", "{model}", "--tools", "", "--setting-sources", "project",
                        "--no-session-persistence", "--output-format", "text"],
            "model": "sonnet", "reduce_model": "opus", "timeout": 1800},
    "keywords": {"enabled": True, "batch": 30, "parallel": 3, "domain": ""},
    "synthesize": {"enabled": True, "batch_chars": 120_000, "parallel": 4, "language": "English",
                   "max_topics": 25},
    # Proposals are made weekly (after new topics); only `asked canon review` puts them in the canon.
    "canon": {"propose_weekly": True, "max_proposals": 15, "todo_words": [], "trust_other_hosts": False},
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)   # a config must never share a table with DEFAULTS
    for k, v in over.items():
        out[k] = _merge(base[k], v) if isinstance(v, dict) and isinstance(base.get(k), dict) else v
    return out


def config_path() -> Path:
    return Path(os.environ.get("ASKED_CONFIG", "~/.config/asked/config.toml")).expanduser()


def load(path: Path | None = None) -> dict:
    path = path or config_path()
    user = tomllib.loads(path.read_text()) if path.exists() else {}
    return _merge(DEFAULTS, user)


SCOPE_KEYS = {"name", "path_prefixes", "folders", "recipients", "identity", "identity_command"}


def problems(path: Path | None = None) -> list[str]:
    """Settings in the user's file that do nothing or cannot work: load() takes them silently."""
    path = path or config_path()
    if not path.exists():
        return []
    try:
        user = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as e:
        return [f"{path}: {e}"]
    out: list[str] = []

    def walk(got: dict, known: dict, at: str) -> None:
        for k, v in got.items():
            if k not in known:
                out.append(f"unknown setting: {at}{k}")
            elif isinstance(known[k], dict) != isinstance(v, dict):
                out.append(f"{at}{k} should be {'a table' if isinstance(known[k], dict) else 'a value'}")
            elif isinstance(v, dict):
                walk(v, known[k], f"{at}{k}.")

    walk(user, DEFAULTS, "")
    for n, scope in enumerate(user.get("scopes", []), 1):
        name = scope.get("name", "")
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", str(name)):
            out.append(f"scope {n}: a name of letters, digits, - _ . is required")
        out += [f"scope {name or n}: unknown setting {k}" for k in scope.keys() - SCOPE_KEYS]
    return out


def text_config(cfg: dict) -> TextConfig:
    l = cfg["languages"]
    return TextConfig(
        languages=tuple(l["languages"]),
        stemmer=l["stemmer"],
        stopwords=l["stopwords"],
        extra_stopwords=frozenset(w.lower() for w in l["extra_stopwords"]),
        keep_words=frozenset(w.lower() for w in l["keep_words"]),
        cjk_bigrams=l["cjk_bigrams"],
        ticket_pattern=l["ticket_pattern"] or None,
    )


def scope_for_path(cfg: dict, path: Path) -> str:
    """First scope that claims `path`, by a path prefix or by a folder name anywhere in it (a pattern,
    any case: "acme*" also takes ~/work/acme-api); else the default scope."""
    path = path.expanduser().resolve()
    for scope in cfg["scopes"]:
        if any(fnmatch(part.lower(), pattern.lower()) for pattern in scope.get("folders", []) for part in path.parts):
            return scope["name"]
        for prefix in scope.get("path_prefixes", []):
            if path.is_relative_to(Path(prefix).expanduser().resolve()):
                return scope["name"]
    return cfg["default_scope"]
