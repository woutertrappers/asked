# Languages

Set the languages you write in; the rest follows.

```toml
[languages]
languages = ["nl", "fr", "en"]
stemmer = "snowball"      # the default
stopwords = "builtin"
```

| Option | Values | What it does | Cost |
|---|---|---|---|
| `stemmer` | `snowball` (default) | Snowball stemmer per language (~30 languages); "tabellen" meets "tabel" | ~0.1 ms per entry, cached |
| | `light` | strips a few English endings | none |
| | `none` | exact words only | none |
| `stopwords` | `builtin` | short hand-picked lists (nl, en, fr) | none |
| | `iso` | stopwords-iso (58 languages); `pip install "asked[languages]"` | ~ms to load |
| `keep_words` | list | never dropped | |
| `cjk_bigrams` | bool | Chinese/Japanese/Korean matched on character pairs | |

Notes:
- **Stemming does not translate.** "tabel" and "table" still need the keywords job.
- **stopwords-iso is broad.** Its English list (1298 words) drops `test, run, value, system, state,
  order, group, problem`. Add those to `keep_words`, or stay on `builtin`: the matcher's IDF already
  down-weights frequent words.
- **Several languages:** a word gets the shortest of its stems over those languages (one token per
  word, so one shared word never counts twice).
- **Why Snowball is the default.** Measured on a real Dutch/English log of about 500 entries: of 60
  earlier questions asked again, 36 translated and 36 rephrased ones were found (light: 34 and 34),
  no extra matches on 25 noise prompts, and every pair the user had labelled useful was still found.
- Check the effect: `asked tokens "your question"`, then replay and label (docs/tuning.md).
