# Privacy and security

## What stays, what leaves

- **The readable log never leaves the laptop as it is.** `data_dir` is readable for your user only.
  Only age-encrypted files go to your vault repo, and `asked sync` commits only `enc/*.age`.
- **LLM calls** happen in `asked weekly`, `keywords`, `synthesize` and `canon` (`add` and `review` ask
  for search words). They send log and canon text to the model in `[llm] command`, masked first. Use a
  model your organisation allows for that data, or set `[llm] enabled = false`: then nothing is sent.
- **Per prompt nothing leaves the laptop.** The embedding route runs a local model and its hooks and
  server never use the network; only `asked index` downloads the model, once, from Hugging Face.

## Masking, and its limits

guard.py masks passwords, tokens and keys before an entry is written, again before text goes to a
model, and again before it is put in front of Claude. It works on patterns: a password named in plain
prose ("the password is ...") or shorter than 6 characters is not recognised. Install
[gitleaks](https://github.com/gitleaks/gitleaks) for more rules.

Already in the log: `asked scrub`. One entry: `asked forget`. Neither rewrites the vault's git history,
so **rotate every secret that was ever in the log**.

## Who can put text in front of Claude

- **Scopes.** Work and personal (or client A and client B) are separate scopes with separate keys.
  A question in one scope never matches another, and a laptop decrypts only the scopes it has a key for.
- **The vault.** age encrypts, it does not sign: whoever can push to your vault and knows a public key
  can add files. Therefore canon from another laptop is used only after `asked canon trust`, and your
  own files never come back from the vault unless you run `asked sync restore`. Protect the vault repo
  like a password store.
- **Old answers** can quote a web page or a file. They are injected between `<asked-record>` tags and
  labelled as reference data, not instructions. That lowers the risk of prompt injection; it does not
  remove it.

## Files

`data_dir` is mode 0700. `.state/index-<scope>.sqlite` is a copy of the log for fast matching: mode
0600, never synced, removed text is overwritten.
