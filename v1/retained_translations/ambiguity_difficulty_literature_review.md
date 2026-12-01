# Ambiguity and translation difficulty from model outputs

Reviewed November 17, 2026.

## Scope and answer

This is a targeted literature review of black-box language-model uncertainty, ambiguity detection, clarification, and semantic parsing. Primary papers and publisher proceedings were searched by title and topic, with reference tracing from the closest papers. This is a focused review rather than an exhaustive systematic survey. Publication labels below distinguish proceedings from preprints.

Output distributions can support a learned prediction of ambiguity and difficulty. They do not universally determine which meanings the input permits or which outputs are correct. The strongest relevant methods add information by generating interpretations, checking them against the input, or measuring outputs after clarification. Those operations can be performed without gold formulas at inference, but still need independent validation.

Difficulty is relative to a model, prompt, and sampling setup. For this project, define it as error probability when the intended reading is explicit. Ambiguity concerns multiple defensible readings of the original wording. A sample can have both properties. Recognizing several possible readings and being able to translate each one are also distinct capabilities.

## Most relevant literature

### 1. Hou et al., ICML 2024

**Decomposing Uncertainty for Large Language Models through Input Clarification Ensembling.** Generate clarifications, sample answers conditional on each, and use their distributions to estimate different uncertainty components. Table 2 reports AmbigQA ambiguity-detection AUROC of 71.7 for GPT-generated clarifications versus 54.9 for semantic entropy. Ground-truth clarifications reached 89.8 in that setting.

This directly precedes our proposed clear-rewrite experiment. Its interpretation depends on clarifications faithfully selecting readings and model outputs reflecting those readings. It does not establish that arbitrary output diversity identifies ambiguity.

[Proceedings and paper](https://proceedings.mlr.press/v235/hou24b.html) · [Readable full text, Table 2](https://arxiv.org/html/2311.08718v2)

### 2. Shi et al., TrustNLP 2025

**Ambiguity Detection and Uncertainty Calibration for Question Answering with Large Language Models.** A Random Forest uses repeated answers' frequency patterns. Features threshold entropy after filtering answers by occurrence frequency. The motivation matches our problem, since wrong answers can inflate ordinary entropy. The authors report accuracy up to 70.8% across their evaluated settings.

This is a direct baseline for an output-frequency classifier. Frequent alternatives can also be systematic errors, and rare alternatives can be valid. Its QA results do not establish reliable separation on difficult clear NL-to-LTL inputs.

[Publication](https://aclanthology.org/2025.trustnlp-main.4/) · [Full text, sections 4.2 and 6](https://aclanthology.org/2025.trustnlp-main.4.pdf)

### 3. Tomov et al., 2025 preprint, revised January 2026

**The Illusion of Certainty: Uncertainty Quantification for LLMs Fails under Ambiguity.** Proposition 3.3 demonstrates that the same predictive distribution can correspond to different true distributions and therefore different epistemic errors. Their evaluation also finds failures of consistency and ensemble uncertainty under ambiguity.

This supports a precise limit on universal inference from predictive distributions. It does not rule out supervised prediction within a particular dataset. Their uncertainty target and corpus-estimated ground-truth answer distributions differ from our error-on-clear-rewrites definition of difficulty.

[Full text, Proposition 3.3 and limitations](https://arxiv.org/html/2511.04418v2) · [Version history](https://arxiv.org/abs/2511.04418)

### 4. Nahum et al., September 2026 preprint

**From Answers to Interpretations: Rethinking Ambiguity-Induced Aleatoric Uncertainty Estimation in LLMs.** The paper argues that answer generation can suppress apparent ambiguity when readings collapse to the same response and inflate it when the model gives different answers to equivalent interpretations. It proposes generating and clustering clarifications directly. The abstract reports macro-averaged AUROC of 63.34 versus 60.85 for the comparison summarized there.

This is a close competing approach. An experiment should compare interpretation diversity with formula diversity. Generating and grouping interpretations can still miss valid readings or invent unsupported ones.

[Full text, sections 3–6](https://arxiv.org/html/2609.04543v1)

### 5. Tang et al., October 2026 preprint

**What Is a Clarification? Estimating Model-Dependent Input Ambiguity.** CircleClar proposes candidate answers, generates corresponding clarifications, and checks whether answering a clarification independently recovers the candidate. The paper distinguishes all interpretations permitted by an input from those accessible to a particular model. It evaluates QA and executable text-to-SQL.

This closely matches a formula–rewrite–formula experiment. Its explicit limitations matter here. Candidate generation can miss readings, and consistent recovery can reproduce a factual error. Recovery supports model accessibility, while linguistic faithfulness and correctness need additional checking.

[Full text, Algorithm 1 and section 6.1](https://arxiv.org/html/2610.20052v1)

### 6. Kuhn, Gal, and Farquhar, ICLR 2023

**Semantic Uncertainty: Linguistic Invariances for Uncertainty Estimation in Natural Language Generation.** Groups generated answers by meaning and computes uncertainty over meanings. This supplies the basis for interpreting semantic class counts and entropy rather than surface-string variation.

For LTL, Spot can check semantic equivalence exactly for successfully parsed formulas, reducing the clustering uncertainty of natural-language answers. Semantic equivalence still does not determine whether a formula faithfully represents the input.

[Paper](https://arxiv.org/abs/2302.09664)

### 7. Farquhar et al., Nature 2024

**Detecting hallucinations in large language models using semantic entropy.** Evaluates semantic entropy for detecting inconsistent incorrect generations, termed confabulations. The paper explicitly notes that semantic entropy is unsuitable for some other errors, including consistent errors learned during training.

This supports keeping our consistently wrong category. A difficult statement can produce one incorrect class and zero entropy. Low diversity needs evaluation alongside actual correctness.

[Open full text](https://pmc.ncbi.nlm.nih.gov/articles/PMC11186750/)

### 8. Manakul, Liusie, and Gales, EMNLP 2023

**SelfCheckGPT: Zero-Resource Black-Box Hallucination Detection for Generative Large Language Models.** Uses repeated generations to assess factual consistency without requiring external factual databases or model probabilities, with evaluation on generated biographical passages.

It is a baseline for using output agreement to estimate reliability. Its consistency premise also explains why valid alternative interpretations need explicit treatment when adapting this approach to ambiguous requirements.

[Paper](https://aclanthology.org/2023.emnlp-main.557/)

### 9. Saparina and Lapata, NeurIPS 2024 Datasets and Benchmarks

**AMBROSIA: A Benchmark for Parsing Ambiguous Questions into Database Queries.** Provides ambiguous questions, interpretations, and executable SQL for scope, attachment, and vagueness. Context is constructed so that the ambiguity survives access to the database. The authors find that models struggle to identify and interpret ambiguity.

This is an appropriate semantic-parsing comparison. SQL execution provides evidence on a database instance. LTL semantic equivalence can distinguish formulas across all traces under the specified semantics.

[Proceedings](https://papers.nips.cc/paper_files/paper/2024/hash/a4c942a8405cc910f0a833d28d2573cc-Abstract-Datasets_and_Benchmarks_Track.html)

### 10. Saparina and Lapata, Findings of ACL 2025

**Disambiguate First, Parse Later: Generating Interpretations for Ambiguity Resolution in Semantic Parsing.** Generates interpretations before parsing them and uses a specialized infilling model to recover missing interpretations. The motivation is models' tendency to favor particular readings of ambiguous inputs.

This supports testing coverage explicitly. Repeatedly sampling the original input may underrepresent readings that the same model can translate when given an explicit interpretation.

[Publication](https://aclanthology.org/2025.findings-acl.863/)

### 11. Cosler et al., CAV 2023

**nl2spec: Interactively Translating Unstructured Natural Language to Temporal Logics with Large Language Models.** Maps subformulas back to input fragments and lets users amend sub-translations to address ambiguity and erroneous formalizations.

This is direct temporal-logic precedent for validating a formal candidate against the requirement. It motivates showing the words and semantic distinctions behind alternative formulas rather than treating every non-equivalent formula as a supported reading.

[Paper](https://arxiv.org/abs/2303.04864)

### 12. Fushimi et al., March 2026 preprint

**Structural-Ambiguity-Aware Translation from Natural Language to Signal Temporal Logic.** Uses multiple CCG parses, template composition, and canonicalization to preserve attachment and scope alternatives. Its evidence comes from representative sentences and a constrained translation method.

This supplies an alternative source of candidate interpretations for a controlled subset. Its canonicalization should not be assumed to provide complete semantic-equivalence checking, and its case studies do not establish broad output-only ambiguity classification.

[Full text](https://arxiv.org/html/2603.28426v1)

### 13. Xu, Lin, and Ma, November 2026 preprint

**Text-to-SQL Models Make Choices Without Saying So.** SpecBridge tests matched requests with an open choice and each explicit interpretation. On 204 hand-validated tests, the authors distinguish computing the requested readings from returning both readings when the choice remains open.

This is especially close to our matched-rewrite design. It shows why a claim that clear rewrites distinguish interpretation handling from execution capability requires careful positioning. Its SQL task and user-facing reporting outcomes differ from our proposed assessment of sampled LTL distributions.

[Full text](https://arxiv.org/html/2611.04318v1)

### 14. Ziletti and D’Ambrosi, February 2026 preprint

**Disentangling Ambiguity from Instability in Large Language Models: A Clinical Text-to-SQL Case Study.** CLUES uses interpretation–output structure and a Schur-complement score to estimate conditional instability. This is a direct precedent omitted from the original review. Its generated-interpretation and known-interpretation settings should be evaluated separately when adapting it to our dataset.

[Requested version](https://arxiv.org/pdf/2602.12015v1)

### 15. Proietti et al., Findings of EMNLP 2025

**Estimating Machine Translation Difficulty.** Defines difficulty through model- and target-language-specific expected translation quality. Its DEC evaluation averages within-system Kendall rank correlations. Source-based learned estimators outperform several heuristics and judge baselines. Its estimators address natural-language translation and require validation before use for LTL.

[Paper](https://aclanthology.org/2025.findings-emnlp.1317.pdf)

## What the evidence permits

There are three different information settings.

| Available information at inference | What can be estimated | Principal limitation |
|---|---|---|
| Repeated formulas, frequencies, model identities | A supervised probability of ambiguity or difficulty from class structure and agreement | Different validities can produce identical observed distributions |
| Outputs plus the original requirement and proposition mapping | Whether multiple candidate meanings are supported by the wording | The judge may endorse spurious readings or overlook valid ones |
| Outputs plus generated clarifications and fresh translations | Whether candidate meanings survive a clarification cycle and whether error or instability persists after clarification | Consistent wrong answers can survive, and clarification may change the requirement |

The first setting can succeed empirically on held-out samples. Its generalization depends on the training distribution and cannot establish correctness merely from the frequency of a formula. The latter settings acquire extra evidence through model outputs generated for additional tasks.

For this project, ambiguity should remain an independently annotated property of the wording. Translation difficulty should use independent correctness measurements under explicit readings. Treating ambiguity as aleatoric uncertainty and all translation difficulty as epistemic uncertainty is an operational approximation. Decoding randomness, prompt effects, misunderstanding, and systematic mistakes can also contribute to errors.

## Classifier and experiments for this dataset

Use two targets so the evaluation includes ambiguous easy, ambiguous difficult, clear easy, and clear difficult cases. Predict ambiguity from the original wording and output features. Predict a target model's clear-rewrite error rate as difficulty. Estimate that target from independent draws or held-out models. Predicting the continuous error rate preserves more information than the five descriptive bands.

### Critical experiment 1 — Output-frequency baseline

Evaluate logistic regression and a small Random Forest using class count, entropy, second-class share, frequency-filtered entropy, substantial-class count, within-model entropy, model–class mutual information, and parse-failure rate. Include wording-only and constant baselines.

This tests whether frequency profiles add information beyond how the samples were written. Choose thresholds and hyperparameters inside training folds. Hold out whole pairs and families, then evaluate on a new model if practical. Report ambiguity AUROC and average precision, plus false ambiguity alarms on difficult clear inputs at the same ambiguity recall.

Success would require a gain over the strongest wording baseline and fewer false alarms on difficult clear samples at matched recall. An aggregate AUROC gain alongside more false alarms would narrow the usefulness of the feature.

### Critical experiment 2 — Candidate faithfulness and recovery

From each input's outputs, choose leading non-equivalent formulas. Generate a clear rewrite for each formula. Independently assess whether the rewrite expresses a reading permitted by the original input, then translate each approved rewrite repeatedly.

Add features for the number of faithful candidates, recovery rate of the original formula, variation within a fixed rewrite, and variation across distinct faithful rewrites. Use Spot to compare formulas and produce distinguishing traces for review. A distinguishing trace demonstrates a semantic difference, while human adjudication establishes whether the difference is supported by the wording.

Compare original-output features with clarification-only features and with cycle-based features. This directly tests the tension between Hou, Nahum, and Tang. Keep model-call or token budgets comparable and include an independent judge sensitivity check.

### Critical experiment 3 — Controlled clarification

For each reviewed pair, compare the ambiguous wording, each explicit reading, and an equally fluent paraphrase that preserves ambiguity. Keep the target formula structure and temporal conventions documented. Repeat across sampling seeds.

Measure accepted-reading recovery, errors, and semantic diversity. Clarification should select a valid reading, whereas the ambiguity-preserving paraphrase should continue to permit the alternatives. A decrease in entropy alone is insufficient because a rewrite can also cause consistent errors.

## Research direction under RESEARCH.md

**One-sentence idea.** Test whether validating and re-translating candidate interpretations distinguishes ambiguity from translation difficulty better than semantic diversity alone.

**Best-case conclusion to test.** Faithful interpretation support and recovery improve ambiguity prediction on unseen families while reducing false alarms on difficult clear inputs at a matched recall and a comparable sampling budget.

| Candidate claim | Decisive evidence | Observation that would narrow it |
|---|---|---|
| Frequency features confuse errors with alternatives | Output-only predictors evaluated on independently labeled difficult clear samples | Frequency features already separate these cases reliably across families and models |
| Interpretation checks add evidence | Faithfulness and recovery ablations against wording, filtered-frequency, and clarification-only baselines | Gains vanish under independent judges, new families, or equal call budgets |
| Clarification exposes residual translation difficulty | Independent correctness on explicit readings and ambiguity-preserving controls | Apparently stable recovery consists of reproducible mistakes or altered requirements |

The first test should target the most frequent outside-set classes and known temporal-boundary disagreements in the existing dataset. Blind adjudication may show that some apparent errors are missing gold readings or wording–formula mismatches. If that occurs, correct the reference before interpreting classifier performance.

The planned main figure should plot ambiguity recall against false ambiguity alarms on difficult clear samples for the output-only, clarification-only, and faithfulness-plus-recovery approaches. A companion paired plot should show which accepted classes survive each explicit rewrite.

## Relation to the existing findings

The saved exploratory study reports a positive paired diversity gap even when the other models translate the clear readings without error. Both accepted classes and outside-set classes contribute. That finding motivates the above tests, but its accepted readings were partly constructed using models. The saved classifier study reports an AUROC increase from 0.768 to 0.806 when adding output features to a wording baseline, with uneven family results and additional false alarms on some difficult clear cases.

Those numbers use a particular setup documented in the study. They should not be pooled with the later four-model feature pilot, which used different weighting and targets. No classifier was retrained for this literature review. [Existing exploratory study](difficulty_ambiguity_study.md)

## Novelty and limits

Generating clarifications, decomposing uncertainty, and using answer–clarification cycles all have close precedents. A contribution would need to establish stronger discrimination of ambiguity and translation failure in formal translation, supported by exact semantic checks, independently adjudicated interpretations, difficult clear controls, and generalization beyond the current families.

The reviewed 2026 arXiv results are author-reported preprint evidence. Most direct uncertainty results concern QA or SQL, so their quantitative performance does not transfer to LTL. Spot verifies relations between formulas under the chosen trace semantics. Independent validation is still needed for the relation between a sentence and a formula. Finite sampling may miss legitimate readings, and shared model biases can survive cross-model agreement or a recovery cycle.
