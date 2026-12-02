# v1: retained dataset and self-consistency study

The first version of the dataset, kept for history. Its key was built by the five models it evaluated, so
the current benchmark in `hard_benchmark/` replaces it. Run these scripts from `v1/` with `PYTHONPATH=..:.`.

The retained workflow lives in `self_consistency_retained.py` and
`analyze_correlation_retained.py`.

`self_consistency_retained.py` reads `verifier_output/retained_samples.json` (the existing
file is JSON, not JSONL). It uses one ambiguous statement per retained item and
only the selected `representative.clear_nl` per `final_retained` semantic
group, excluding member paraphrases. Currently this
produces 59 ambiguous statements and 124 clear rewrites: 183 statements total.
The loader also accepts JSONL with one verifier sample record per line.

The default models are the five `MODELS` in `dataset_verifier.py`. Each model
translates every statement 10 times at temperature 1.0: 9,150 target calls.
The prompt contains only the statement and its proposition mapping. It does not
reveal ambiguity labels, alternative readings, or gold formulas. Execution sends
these statement texts and mappings to OpenRouter and the selected model providers.

Use the existing Spot environment; the unrelated PyPI `spot` package is unsuitable.
Set `OPENROUTER_API_KEY` in `.env`. No database changes or new dependencies are needed.

Collect translations and evaluate self-consistency (rerun the same command to
resume missing samples):

```sh
/opt/miniconda3/envs/ltl/bin/python self_consistency_retained.py --execute --samples 10
```

Each worker batch is checkpointed atomically. If an entire batch fails, execution
stops; inspect `retained_translations/failures.json` before resuming. Response failures record their category, finish reason, token budget, formula
presence, and usage for each attempt. Other exceptions record only their type;
arbitrary provider error messages are not stored.
Run settings and dataset hashes prevent accidental reuse of incompatible caches.
Use another `--output` directory when changing dataset, models, or sampling settings.
Requests have a 120-second timeout and three SDK retries. The initial token
budget remains 8,192. If a response reports token-limit truncation, the runner
immediately retries that translation once with 32,768 tokens. Both attempts are
recorded in the successful sample or failure diagnostics. A truncated formula is
never cached as a completed translation. If the larger budget is also exhausted,
the call remains a failure for a later run. Other incomplete responses and missing
final formula markers are retried on the next run; syntactically invalid formulas
are retained as translation failures.

Resume existing outputs with the same command above, without changing
`config.json` or passing a different `--max-tokens`. Successful cached samples and
their run fingerprints are preserved. Only missing translations are requested;
new samples may use a larger retry budget, recorded in their `attempts` metadata.
The initial budget and prompt remain unchanged.

Recompute vote accuracy from saved translations without API calls:

```sh
/opt/miniconda3/envs/ltl/bin/python self_consistency_retained.py --evaluate-only --samples 10
```

Compute diversity and paired comparisons after collection:

```sh
/opt/miniconda3/envs/ltl/bin/python analyze_correlation_retained.py retained_translations
```

Outputs in `retained_translations/`:

- `dataset.json`: a local snapshot of the exact selected inputs, keyed by stable
  statement IDs. Each row stores its NL text, proposition mapping, pair/family IDs,
  clear/ambiguous label, and gold formulas for evaluation. It contains selected
  representatives, not every member paraphrase. Gold formulas and labels are
  never sent in translation prompts.
- `config.json`: the run settings (five model IDs, 10 samples, temperature, token
  limit, and system prompt) plus a hash of the selected dataset. The runner checks
  these before resuming to avoid mixing results from different experiments. It
  contains no API key.
- `raw_samples_<model>.json`: statement IDs, pair/family/reading metadata, model
  responses, extracted formulas, returned model IDs, and token usage.
- `per_example_results_<model>.csv`: majority-vote formula and correctness for
  each k from 1 through 10; ties use the earliest sampled equivalence class.
- `accuracy_vs_k_<model>.csv`: accuracy by k, separately for clear and ambiguous NL.
- `metrics_raw_samples_<model>.csv`: semantic classes, normalized entropy,
  majority share among valid formulas, parse failures, and sample-level accuracy.
- `paired_raw_samples_<model>.csv`: ambiguous-minus-mean-clear differences for
  each pair; console output includes paired Wilcoxon statistics. These are
  exploratory, unadjusted comparisons; pairs within a family may be dependent.

Clear NL is scored against its own interpretation. Ambiguous NL is scored as
matching if it is equivalent to **any retained interpretation**, not against one
arbitrarily chosen gold. This measures agreement with the retained reading set,
which may not enumerate every defensible reading. Invalid samples count as
incorrect. Entropy and majority share use only parseable samples; inspect parse
failures alongside them. Vote accuracy and inferential statistics exclude
incomplete statements; paired comparisons require all statements in a pair to
have the requested sample count. No synthetic verification samples are saved in
the real output directory.
