# Independent dataset verifier

`dataset_verifier.py` discovers interpretations independently of the existing
annotations, groups formulas using exact Spot equivalence on infinite traces,
and asks five independent reviewers whether the selected clear text is plausible.
It preserves every source dataset file. The blind-input boundary, semantic
comparison, voting, random selection, and incomplete-processing decisions are
critical parts of this verifier.

## Setup

Use Python with the **Spot LTL bindings**, `openai`, and `python-dotenv` installed.
The unrelated PyPI package named `spot` is not the LTL library. One setup is:

```sh
conda create -n ltl -c conda-forge python=3.11 spot
conda activate ltl
python -m pip install openai python-dotenv
```

The existing local environment `/opt/miniconda3/envs/ltl/bin/python` already has
these dependencies. All commands below run from the repository root. Set
`OPENROUTER_API_KEY` in the environment or the repository's `.env` before paid
execution. Do not put credentials into command arguments or output files.
No migrations or other configuration are required.

## Paid execution

This command makes paid generation requests:

```sh
python dataset_verifier.py --execute --input-root candidate_screening --output verifier_output --seed 42 --max-tokens 32768 --retries 2
```

The verifier sends requests to these exact model IDs:

- `google/gemini-3.8-flash`
- `anthropic/claude-haiku-5.5`
- `openai/gpt-5.6-luna`
- `deepseek/deepseek-v4.1-flash`
- `qwen/qwen3.8-flash`

Each successful run uses one complete request per model in discovery and one
fresh request per model in review. Bounded retries can issue replacement
requests for transient failures or invalid batches. No stage splits the batch,
caps interpretation counts, or silently drops missing samples. If output is
truncated, increase the affected model's token allowance with
`--model-max-tokens MODEL=TOKENS`. Changing the global `--max-tokens` also changes
the settings for every model without an override.

To resume the existing run with a larger allowance only for DeepSeek and Qwen:

```sh
python dataset_verifier.py --execute --output verifier_output --seed 42 --max-tokens 32768 \
  --model-max-tokens deepseek/deepseek-v4.1-flash=65536 \
  --model-max-tokens qwen/qwen3.8-flash=65536
```

The repeatable override applies to both discovery and review for that exact
model. It changes only the total output-token allowance, including reasoning;
it leaves prompts, reasoning mode, temperature, and voting rules unchanged.
The default allowance remains 32,768 tokens for the other three models, so their
successful discovery requests retain their existing cache identities and are
reused. New discovery requests go to DeepSeek and Qwen. After all discovery
batches succeed, review runs for all five models. Repeat the same overrides when
resuming again. A larger allowance does not guarantee completion; if another
truncation occurs it remains an explicit processing error.

`config.json` records the overrides and effective settings for each model. Each
request's cache key uses only that model's effective settings. Unknown model IDs,
nonpositive limits, and duplicate overrides for a model are rejected.

## Decisions and audit

Input loading reads the current `*_eligible.jsonl` files.
`candidate_screening/trigger_scope_final` supersedes and excludes
`candidate_screening/trigger_scope`. Only `item_id`, `ambiguous_text`, and
`propositions` enter discovery. Source paths and row provenance stay local.
Review additionally receives only stable interpretation IDs and selected clear
text; formulas, model origins, discovery support, and selection provenance stay
local. Both prompts tell models to treat sample content as data.

Only valid formulas using declared atoms enter semantic grouping. Invalid
formulas stay in the audit with errors. Each equivalence group needs at least
three **distinct** originating models; multiple equivalents from one model count
once. Clear-text candidates are deduplicated by exact string with provenance
preserved. Stable ordering and a configurable seed select uniformly from the
existing candidates. Selected text is used verbatim with its associated formula;
random selection adds no vote.

Review retains a group with at least three `supported` votes from the fixed five
models. `not_supported` and `unsure` add no votes. A completed sample is retained
with at least two surviving groups and dropped with fewer than two.

A failed discovery batch prevents final decisions for the entire batch because
support and representative selection are incomplete. A failed review batch also
leaves all samples incomplete. Solver failures leave affected samples incomplete.
Technical failures never count as linguistic rejections, and thresholds never
decrease after a failure. A subsequent run can repair failed requests while
reusing successful identical requests. The CLI exits `0` after completed decisions
(including dropped samples), and `2` for technical failure or incomplete work.

Use a separate output directory, outside `candidate_screening`. It contains
sanitized inputs, exact prompts, source provenance, request settings and model
IDs, raw responses and token usage when supplied, parsed results, errors,
equivalence groups and member provenance, random-selection candidates and seed,
review votes, per-sample decisions, and a concise summary. Treat it as the audit
record. API keys and authorization headers are excluded; raw responses are
retained with credential-bearing fields or values redacted if a provider
unexpectedly includes them.
`report.json` contains the full machine-readable audit; `summary.json` contains
counts, family counts, and per-sample statuses/reasons;
`samples/<family_id>/<item_id>.json` contains individual reports grouped into
family folders, such as `samples/joint_separate/joint_separate_001.json`.
`families/<family_id>.json` contains one merged report per
family, with its `family_id`, retained/dropped/incomplete summary counts, and
the full sample reports sorted by `item_id`. The current dataset produces eight
family files: `joint_separate`, `negation_scope`, `next_later`, `or_scope`,
`order_scope`, `same_later`, `trigger_scope`, and `until_termination` (each with
the `.json` extension). The superseding `trigger_scope_final` source belongs to
the `trigger_scope` family. Family labels come from source records and are kept
only in local provenance and reports; they never enter model inputs.
`requests/` keeps request and response history in readable subfolders, for example
`discovery__google__gemini-3.8-flash__tokens-32768__fa0dee16f693`.
Names show the stage, provider, model, token allowance, and a short fingerprint
that distinguishes changes to prompts, input, or other settings. The full cache
key remains in report metadata; `request_directory` points to the readable
folder. Existing responses are reused when the exact request identity matches.
Each CLI invocation replaces its current-result snapshots while preserving that
request history, so a failed rerun cannot leave prior decisions looking current.
For this reason, the CLI accepts only an empty output directory or one bearing
its `dataset_verifier_output.json` ownership marker. It rejects other nonempty
directories before changing their files.

Resume by rerunning the same command with the same output directory and seed.
The cache identity includes stage, exact model ID, prompts, input content, and
generation settings. Changing inputs, prompts, model, or settings requests fresh
results; changing the seed recomputes representatives and reuses discovery
requests. Review requests are reused only when their exact content is unchanged.
