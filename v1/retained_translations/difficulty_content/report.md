# Sentence-and-formula prediction of translation difficulty

This experiment tests content features on the same clear statements, split draws, and family folds as the statistical baseline.
A character 3–5-gram TF-IDF representation and regularized logistic regression encode the sentence, proposition definitions, and generated formulas.
This is a lexical content baseline. It has no pretrained language-model representations or semantic reasoning component.
The predictor never receives gold formulas, IDs, family names, target outputs, or correctness labels as input features.

Each model uses five feature draws and five target draws per statement. Five seeded splits in both directions reuse the ten saved draws.
Vectorizers and scalers fit inside each training fold. All clear readings in the held-out family stay out of training.
The fixed high-difficulty cutoff is predicted error rate greater than 10%. It is not tuned to the 16 cases.

| Features | Error-rate MAE | High-error AUROC | Average precision | High-error recall | Easy false-positive rate |
|---|---:|---:|---:|---:|---:|
| constant | 0.177 | 0.223 | 0.110 | 32.0% | 57.9% |
| formulas_only | 0.178 | 0.288 | 0.115 | 29.7% | 52.1% |
| input_size | 0.164 | 0.519 | 0.203 | 36.6% | 28.0% |
| output_only | 0.126 | 0.648 | 0.533 | 54.1% | 2.9% |
| sentence_and_formulas | 0.176 | 0.300 | 0.140 | 26.4% | 49.8% |
| sentence_formulas_and_statistics | 0.127 | 0.656 | 0.537 | 54.1% | 5.8% |
| sentence_only | 0.178 | 0.278 | 0.154 | 32.1% | 58.6% |

## Repeated single-class errors

There are 16 target-model–statement cases whose saved outputs are parseable, semantically equivalent to each other, and all wrong.
The following rates average those same cases over repeated splits. These are repeated measurements of the cached cases.

| Features | Flag rate on repeated-error cases | Mean predicted error rate | Easy false-positive rate |
|---|---:|---:|---:|
| constant | 48.1% | 8.8% | 56.5% |
| formulas_only | 30.0% | 8.0% | 50.9% |
| input_size | 37.5% | 8.6% | 27.5% |
| output_only | 0.0% | 4.3% | 2.8% |
| sentence_and_formulas | 23.1% | 7.6% | 48.6% |
| sentence_formulas_and_statistics | 0.0% | 4.0% | 5.7% |
| sentence_only | 43.8% | 8.5% | 57.2% |

## Per-case comparisons

| Model | Pair | Statistical flag rate | Sentence-and-formula flag rate | Sentence-and-formula mean predicted error |
|---|---|---:|---:|---:|
| anthropic/claude-haiku-5.5 | joint_separate_004 | 0.0% | 10.0% | 9.5% |
| anthropic/claude-haiku-5.5 | joint_separate_011 | 0.0% | 0.0% | 7.8% |
| anthropic/claude-haiku-5.5 | same_later_012 | 0.0% | 20.0% | 9.8% |
| anthropic/claude-haiku-5.5 | until_termination_008 | 0.0% | 0.0% | 7.2% |
| google/gemini-3.8-flash | joint_separate_004 | 0.0% | 0.0% | 2.5% |
| google/gemini-3.8-flash | joint_separate_011 | 0.0% | 0.0% | 2.6% |
| google/gemini-3.8-flash | same_later_012 | 0.0% | 0.0% | 4.4% |
| google/gemini-3.8-flash | until_termination_004 | 0.0% | 0.0% | 4.4% |
| openai/gpt-5.6-luna | same_later_001 | 0.0% | 80.0% | 10.5% |
| openai/gpt-5.6-luna | same_later_011 | 0.0% | 10.0% | 9.6% |
| openai/gpt-5.6-luna | same_later_012 | 0.0% | 80.0% | 10.1% |
| openai/gpt-5.6-luna | until_termination_003 | 0.0% | 60.0% | 10.3% |
| qwen/qwen3.8-flash | joint_separate_004 | 0.0% | 0.0% | 5.9% |
| qwen/qwen3.8-flash | joint_separate_005 | 0.0% | 0.0% | 5.8% |
| qwen/qwen3.8-flash | same_later_012 | 0.0% | 10.0% | 9.5% |
| qwen/qwen3.8-flash | until_termination_003 | 0.0% | 100.0% | 12.1% |

## Interpretation and reproduction

Compare flag rates with false positives across all clear statements. A method can catch more wrong cases simply by flagging many inputs.
The difficulty target comes from retained gold formulas, including known temporal-boundary disagreements. Independent adjudication remains necessary.
The current data contain 124 clear statements in eight families. The cases are model–statement cases and may share the same statement or pair.
Content models may learn recurring words or formula fragments. Family-held-out evaluation reduces this risk without eliminating it.
The fixed settings were selected before running this comparison. New families and new draws are needed to assess generalization.

Run from the repository root with `/opt/miniconda3/envs/ltl/bin/python difficulty_content_retained.py`.
The script reads existing split metadata from difficulty/features.json, then rescoring verifies the independent target labels.
Outputs include predictions.json, scores.json, consistently_wrong.json, and predictors.joblib.
The saved predictors expect the sentence and proposition definitions plus five generated formulas from their named target model.
