# asked

**Claude remembers what you asked before: locally, encrypted, in your languages, and only what you approve.**

A set of Claude Code hooks. When you ask something you (or Claude) already worked out, the earlier
answer is put in front of Claude before it answers. Lessons you approve become a canon that every
new session starts with.

> Status: 0.0.1, not on PyPI yet. Hooks, language options, encrypted sync, the weekly run, canon review,
> labeling and an optional local embedding route work. Tested on Linux; CI also covers macOS.

## Why this one

| | |
|---|---|
| **Human-approved canon** | Nothing becomes standing knowledge without your yes. |
| **Local and encrypted** | The readable log stays on your laptop; laptops sync through your own private git repo, age-encrypted. No service in between. |
| **Scopes** | Work and personal (or two clients) never mix: separate matching, separate keys. |
| **No LLM per prompt** | Word matching from a local index in ~0.25 s; tokens are spent only on what gets injected. LLM calls run weekly. |
| **Your languages** | Ask in Dutch, find the English answer: Snowball stemming per language, plus weekly search words in every language you set. |
| **Tuned on your judgement** | Replay the log and label pairs yourself; no LLM judge. |

## Install

Needs Python 3.11+, Claude Code, and for sync `git` and [age](https://age-encryption.org).
[gitleaks](https://github.com/gitleaks/gitleaks) is optional and finds more secrets.

```bash
pipx install asked          # or: uv tool install asked   (until the first release: pipx install <checkout>)
asked install --dry-run     # what it would change
asked install               # hooks in Claude Code's settings.json + weekly timer
mkdir -p ~/.config/asked && asked config --example > ~/.config/asked/config.toml   # optional
asked doctor                # does the setup do what you think?
asked tokens "Waarom faalt de build?"       # check your language settings
```

Install it in a lasting place (pipx, uv tool, a virtualenv you keep), not with `uvx`: the hooks call
`asked` by its absolute path. `asked install` keeps your other settings and hooks, and saves a copy as
`settings.json.asked-backup` first. The timer is a systemd user timer on Linux (on WSL: enable systemd
in `/etc/wsl.conf`), a launchd agent on macOS. `asked uninstall` removes both; your data stays.

## Use

Day to day you do nothing: the hooks log, match and inject. Now and then:

```bash
asked canon review work          # approve, edit or reject the weekly proposals
asked canon trust work           # ok what your other laptop added
asked canon add work lessons deploy "Run database migrations before the new image starts."
asked canon status work          # counts and ids
asked label work                 # judge 40 blind pairs; then: asked label work --report
asked weekly                     # what the timer runs: sync, topics, proposals, search words, sync
asked forget work "2026-12-10 13:04"    # take an entry out of the log
asked scrub --dry-run            # secrets that are already in the log
```

## Sync between laptops

Make an empty private git repo (the vault), set `vault_dir` and a scope in the config, then:

```bash
asked keygen work                # an age key here, its public key in the recipients file
asked sync now
asked doctor
```

On the second laptop: clone the vault, `asked keygen work`, add its public key to the recipients file
on the first one, and run `asked sync now` on both. A new or wiped laptop gets its own old files back
with `asked sync restore`.

## Embeddings (optional)

Finds a question asked earlier in other words or another language.

```bash
pipx install "asked[embeddings]"
# config: [embeddings] enabled = true
asked index                      # fetches the model once (~500 MB) and fills the vectors
```

A small local server keeps the model in memory (**about 2 GB**) and stops after an hour without
questions. A prompt takes about 0.4 s instead of 0.25 s. Tune the threshold with
`asked label work --replay`, then `asked label work --route embedding`.

## Privacy and security

See [docs/privacy.md](docs/privacy.md): what is masked, what leaves the laptop, and who can write what.

## Layout

```
asked/
  hook.py        Claude Code hooks: match and inject, log, inject canon
  match.py       routes: question, content, keywords, ticket, embedding
  index.py       SQLite index of the log, so a prompt does not re-read it
  text.py        tokens: languages, stemming, stopwords
  store.py       the log and canon format
  guard.py       mask secrets before anything is written or sent
  embeddings.py  optional: the local model and its server
  keywords.py    weekly: search words in every language
  synthesize.py  weekly: topics
  canon.py       propose, review, trust, add, remove
  label.py       replay, label, report
  maintain.py    scrub, forget
  doctor.py      doctor, keygen
  llm.py         the one place that calls an LLM (configurable command)
  sync.py        encrypt -> your vault repo, commit enc/ only
  weekly.py      the weekly run
  config.py      config loader (config.example.toml: every option, annotated)
  install.py     asked install / uninstall: hooks + weekly timer
docs/            design, privacy, languages, tuning
```

Your data is not in this repo: it lives in `data_dir` and in your own private vault repo.

## License

MIT
