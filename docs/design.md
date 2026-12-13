# Design

Three layers, each smaller and more trusted than the one before:

1. **Log**: every question and answer, written by the Stop hook, secrets masked. Matched at every prompt.
2. **Topics**: what keeps coming back, made weekly by an LLM from the log.
3. **Canon**: facts, decisions and lessons a human approved. Lessons are injected at every session
   start of the scope; any canon item is injected when a prompt matches it.

From topics to canon: the weekly run asks the LLM for proposals (only after new topics). They wait in
`canon/_proposals.json` until you go through them with `asked canon review <scope>`: yes, no, edit, keep
for later. A proposal that reads like a todo is held back; a rejected one is remembered so it is not
proposed again; a replaced or removed item goes to `canon/_archive.md`. `asked canon add` writes one
directly, for when you say "remember this" in a session.

Canon files are edited line by line, so what you write by hand stays. A laptop never changes another
laptop's file: removing such an item records its id in `canon/_removed.md`, which hides it everywhere.

Per prompt nothing leaves the laptop and no LLM is called: matching is word-based (IDF, four routes,
see `asked/match.py`), about 0.25 s. LLM calls happen only in the weekly jobs.

The hook reads a SQLite index in `data_dir/.state/`, not the log itself. It follows the log (only changed
entries are tokenized) and can be deleted at any time. Measured on a synthetic log of 10,000 entries:
0.25 s per prompt, a first build of 20 to 30 s (saved in batches, so a stopped hook goes on), 92 MB.

Code and data are split: this repo holds code; your data sits in `data_dir` (readable, local) and in
your own private vault repo (age-encrypted, to sync laptops).
