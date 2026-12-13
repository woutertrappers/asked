# Tuning

Thresholds are only as good as the judgement behind them. Use your own:

1. `asked label <scope> --replay`: run the whole log through the matcher.
2. `asked label <scope>`: label 40 blind pairs (useful / partly / not; in doubt, the strictest).
3. `asked label <scope> --report`: usefulness per route, score bucket and rank.
4. Raise a route's threshold where its low scores are rarely useful.

Testing a variant (another stemmer, embeddings)? Write its extra pairs, with their own route name, to
`<data_dir>/.state/replay-<scope>-<variant>.json` and label them blind with the rest, or alone with
`asked label <scope> --route <variant>`. Already labelled with an older rubric: `--redo`.

The embedding route (`[embeddings] enabled = true`) is replayed and labelled like the others; raise
`threshold` when its low scores are rarely useful. In a first try with ten translated questions the
default model ranked all ten right, but the similarity of a right pair went from 0.22 to 0.77 (median
0.59), so the default threshold of 0.50 misses some.

Do not tune on an LLM judge: in the reference setup it agreed with the user on 1 of 12 pairs.
