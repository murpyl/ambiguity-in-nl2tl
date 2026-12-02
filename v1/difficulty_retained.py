"""Predict clear-statement error rates from cached outputs with family-held-out evaluation."""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import spot
from scipy.stats import spearmanr
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, mean_absolute_error, roc_auc_score
from sklearn.model_selection import LeaveOneGroupOut
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from classifier import item_features
from ltl_eval import clean, cluster, parse

OUTPUT_FEATURES = [
    "n_classes", "n_big", "entropy", "top2_share", "majority_share",
    "shared_mass", "model_mi", "within_model_classes", "unparsed_frac",
]
FEATURE_SETS = {
    "constant": [],
    "input_size": ["nl_words", "n_props"],
    "output_only": OUTPUT_FEATURES,
}


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def output_features(by_model):
    features = item_features(by_model)
    labels, _ = cluster([formula for formulas in by_model.values() for formula in formulas])
    counts = Counter(label for label in labels if label is not None)
    if features is None:
        features = dict.fromkeys(OUTPUT_FEATURES, 0.0)
        features["unparsed_frac"] = 1.0
    features["majority_share"] = max(counts.values()) / sum(counts.values()) if counts else 0.0
    return features


def load_samples(folder):
    dataset_path = folder / "dataset.json"
    dataset = load_json(dataset_path)
    config = load_json(folder / "config.json")
    models, n_draws = config["models"], config["samples"]
    if n_draws < 4 or n_draws % 2:
        raise ValueError("An even draw count of at least four is required")
    clear = {key: item for key, item in dataset.items() if item["kind"] == "clear"}
    formulas, correct = {}, {}
    for model in models:
        cache = load_json(folder / f"raw_samples_{model.replace('/', '_')}.json")
        if cache.keys() != dataset.keys():
            raise ValueError(f"{model}: dataset IDs differ")
        for key, item in clear.items():
            entry = cache[key]
            if any(entry[field] != item[field] for field in
                   ("nl", "kind", "pair_id", "family_id", "gold_formulas", "propositions")):
                raise ValueError(f"{model}: metadata differs for {key}")
            if len(entry["samples"]) != n_draws or entry["model"] != model:
                raise ValueError(f"{model}: incomplete samples for {key}")
            gold_text, = item["gold_formulas"]
            gold = parse(gold_text)
            if gold is None:
                raise ValueError(f"Invalid gold for {key}")
            formulas[model, key] = [clean(sample) for sample in entry["samples"]]
            predictions = [parse(formula) for formula in formulas[model, key]]
            correct[model, key] = [
                prediction is not None and spot.are_equivalent(prediction, gold)
                for prediction in predictions
            ]
    return clear, models, n_draws, formulas, correct, hashlib.sha256(dataset_path.read_bytes()).hexdigest()


def make_rows(clear, models, n_draws, formulas, correct, seeds):
    rows = []
    all_indices = list(range(n_draws))
    for seed in seeds:
        rng = np.random.default_rng(seed)
        split = {
            (model, key): rng.permutation(n_draws).tolist()
            for key in clear for model in models
        }
        for direction in (0, 1):
            for key, item in clear.items():
                feature_indices, target_indices = {}, {}
                for model in models:
                    left, right = np.array_split(split[model, key], 2)
                    feature_indices[model] = (left if direction == 0 else right).tolist()
                    target_indices[model] = (right if direction == 0 else left).tolist()
                    assert set(feature_indices[model]).isdisjoint(target_indices[model])
                    assert sorted(feature_indices[model] + target_indices[model]) == all_indices
                for scope in ["panel", *models]:
                    used = models if scope == "panel" else [scope]
                    rows.append(case_row(
                        "panel_split" if scope == "panel" else "individual_split",
                        scope, seed, direction, key, item, used, used,
                        feature_indices, target_indices, formulas, correct,
                    ))
    for held in models:
        for key, item in clear.items():
            used = [model for model in models if model != held]
            rows.append(case_row(
                "held_out_model", held, None, None, key, item, used, [held],
                {model: all_indices for model in used}, {held: all_indices}, formulas, correct,
            ))
    full_classes = {}
    for row in rows:
        key, scope = row["id"], row["scope"]
        if (scope, key) not in full_classes:
            targets = models if scope == "panel" else [scope]
            labels, _ = cluster([formula for model in targets for formula in formulas[model, key]])
            full_classes[scope, key] = (
                len({label for label in labels if label is not None}),
                sum(label is None for label in labels),
            )
        n_classes, n_unparsed = full_classes[scope, key]
        row["full_cache_classes"] = n_classes
        row["full_cache_stable_wrong"] = row["full_cache_all_wrong"] and n_classes == 1 and n_unparsed == 0
    return rows


def case_row(protocol, scope, seed, direction, key, item, feature_models, target_models,
             feature_indices, target_indices, formulas, correct):
    if protocol == "held_out_model":
        assert set(feature_models).isdisjoint(target_models)
    by_model = {model: [formulas[model, key][i] for i in feature_indices[model]]
                for model in feature_models}
    targets = [correct[model, key][i] for model in target_models for i in target_indices[model]]
    target_correct = int(sum(targets))
    full = [value for model in target_models for value in correct[model, key]]
    row = {
        "protocol": protocol, "scope": scope, "seed": seed, "direction": direction,
        "id": key, "pair_id": item["pair_id"], "family_id": item["family_id"],
        "feature_indices": {model: feature_indices[model] for model in feature_models},
        "target_indices": {model: target_indices[model] for model in target_models},
        "n_target": len(targets), "n_wrong": len(targets) - target_correct,
        "error_rate": 1 - target_correct / len(targets),
        "full_cache_all_wrong": not any(full),
        "full_cache_models_all_wrong": sum(not any(correct[model, key]) for model in target_models),
        "nl_words": len(item["nl"].split()), "n_props": len(item["propositions"]),
        **output_features(by_model),
    }
    assert np.isfinite([row[field] for field in OUTPUT_FEATURES]).all()
    return row


def fit_rate(frame, columns):
    rate = frame.error_rate.mean()
    if not columns or frame.n_wrong.sum() in (0, frame.n_target.sum()):
        return {"constant": float(rate)}
    estimator = make_pipeline(
        StandardScaler(), LogisticRegression(C=0.5, max_iter=1000, random_state=0),
    )
    # Each statement contributes one unit of weight, split between correct and wrong outcomes.
    expanded = pd.concat([frame[columns], frame[columns]], ignore_index=True)
    outcomes = np.concatenate([np.zeros(len(frame)), np.ones(len(frame))])
    weights = np.concatenate([1 - frame.error_rate, frame.error_rate])
    estimator.fit(expanded, outcomes, logisticregression__sample_weight=weights)
    return {"estimator": estimator, "columns": columns}


def predict_rate(fitted, frame):
    if "constant" in fitted:
        return np.full(len(frame), fitted["constant"])
    return fitted["estimator"].predict_proba(frame[fitted["columns"]])[:, 1]


def evaluate(cases, cutoff):
    records, trained = [], {}
    group_fields = ["protocol", "scope", "seed", "direction"]
    for group_key, frame in cases.groupby(group_fields, dropna=False, sort=False):
        frame = frame.reset_index(drop=True)
        if frame.id.duplicated().any():
            raise ValueError("Repeated statement within an evaluation run")
        folds = LeaveOneGroupOut().split(frame, groups=frame.family_id)
        predictions = {name: np.full(len(frame), np.nan) for name in FEATURE_SETS}
        for train, test in folds:
            train_frame, test_frame = frame.iloc[train], frame.iloc[test]
            assert set(train_frame.pair_id).isdisjoint(test_frame.pair_id)
            assert set(train_frame.family_id).isdisjoint(test_frame.family_id)
            for name, columns in FEATURE_SETS.items():
                predictions[name][test] = predict_rate(fit_rate(train_frame, columns), test_frame)
        for name, values in predictions.items():
            assert np.isfinite(values).all() and ((values >= 0) & (values <= 1)).all()
            for index, row in frame.iterrows():
                records.append({
                    **{field: row[field] for field in group_fields + [
                        "id", "pair_id", "family_id", "n_target", "n_wrong", "error_rate",
                        "full_cache_all_wrong", "full_cache_models_all_wrong", "n_classes", "entropy",
                        "full_cache_classes", "full_cache_stable_wrong",
                    ]},
                    "feature_set": name, "predicted_error_rate": float(values[index]),
                    "predicted_hard": bool(values[index] > cutoff),
                })
        protocol, scope, seed, direction = group_key
        if protocol == "held_out_model" or (seed == 0 and direction == 0):
            trained[f"{protocol}:{scope}"] = fit_rate(frame, OUTPUT_FEATURES)
    return pd.DataFrame(records), trained


def summarize(predictions, cutoff):
    rows = []
    for keys, frame in predictions.groupby(
        ["protocol", "scope", "seed", "direction", "feature_set"], dropna=False, sort=False,
    ):
        truth, score = frame.error_rate, frame.predicted_error_rate
        hard = truth > cutoff
        consistent = frame.full_cache_all_wrong
        stable_wrong = frame.full_cache_stable_wrong
        unstable = frame.full_cache_models_all_wrong == 0
        valid_spearman = truth.nunique() > 1 and score.nunique() > 1
        rows.append({
            **dict(zip(["protocol", "scope", "seed", "direction", "feature_set"], keys)),
            "n_statements": len(frame), "n_hard": int(hard.sum()),
            "mae": mean_absolute_error(truth, score),
            "draw_brier": float(np.mean(truth * (1 - score) ** 2 + (1 - truth) * score ** 2)),
            "spearman": float(spearmanr(truth, score).statistic) if valid_spearman else None,
            "auroc": roc_auc_score(hard, score) if hard.nunique() == 2 else None,
            "average_precision": average_precision_score(hard, score) if hard.any() else None,
            "hard_recall": float(frame.loc[hard, "predicted_hard"].mean()) if hard.any() else None,
            "easy_false_positive_rate": float(frame.loc[~hard, "predicted_hard"].mean()) if (~hard).any() else None,
            "n_full_cache_all_wrong": int(consistent.sum()),
            "all_wrong_recall": float(frame.loc[consistent, "predicted_hard"].mean()) if consistent.any() else None,
            "all_wrong_predicted_error": float(score[consistent].mean()) if consistent.any() else None,
            "n_stable_wrong": int(stable_wrong.sum()),
            "stable_wrong_recall": float(frame.loc[stable_wrong, "predicted_hard"].mean()) if stable_wrong.any() else None,
            "stable_wrong_predicted_error": float(score[stable_wrong].mean()) if stable_wrong.any() else None,
            "mae_no_model_all_wrong": mean_absolute_error(truth[unstable], score[unstable]) if unstable.any() else None,
        })
    return pd.DataFrame(rows)


def write_json(path, value):
    # Pandas converts undefined per-subset statistics to NaN. JSON represents them as null.
    text = pd.Series([value], dtype=object).to_json(orient="values", force_ascii=False)
    path.write_text(json.dumps(json.loads(text)[0], indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def write_report(path, aggregate, predictions, cutoff):
    lines = [
        "# Predicting clear-statement translation difficulty",
        "",
        "Features use sampled formulas and model identities. The target is the error rate on separate draws or an excluded model.",
        "All evaluations hold out entire families and keep paired rewrites together. Regularization and feature sets are fixed.",
        "",
        "Panel split uses half the draws from each model as features and the other half as targets.",
        "Individual split does the same separately for each model.",
        "Held-out-model evaluation uses the other models' full draws as features and the target model's draws as labels.",
        "Five seeded splits in both directions reuse the same cache and measure split sensitivity.",
        "",
        f"High error means target error rate greater than {cutoff:.0%}. A prediction flags high error when its estimated error rate exceeds the same cutoff.",
        "The cutoff is fixed and uncalibrated. Probability outputs estimate error rate, rather than probability of high-error membership.",
        "",
        "| Protocol | Features | MAE | AUROC | AP | High-error recall | Easy false-positive rate |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for row in aggregate.itertuples():
        lines.append(
            f"| {row.protocol} | {row.feature_set} | {row.mae:.3f} | {row.auroc:.3f} | "
            f"{row.average_precision:.3f} | {row.hard_recall:.1%} | {row.easy_false_positive_rate:.1%} |"
        )
    lines += [
        "",
        "MAE and ranking metrics above average evaluation runs equally within protocol.",
        "Constant baselines estimate each training fold's mean error. Their scores vary across folds, which can produce AUROC below 0.5.",
        "",
        "## Consistently wrong cases",
        "",
        "| Protocol | Subset | Unique target-model–statement cases | Flag rate | Mean predicted error |",
        "|---|---|---:|---:|---:|",
    ]
    for protocol, frame in predictions[predictions.feature_set == "output_only"].groupby("protocol"):
        for field, label in [
            ("full_cache_all_wrong", "All cached target draws wrong"),
            ("full_cache_stable_wrong", "All cached target draws wrong and one parsed class"),
        ]:
            subset = frame[frame[field]]
            if not subset.empty:
                count = len(subset[["scope", "id"]].drop_duplicates())
                lines.append(
                    f"| {protocol} | {label} | {count} | {subset.predicted_hard.mean():.1%} | "
                    f"{subset.predicted_error_rate.mean():.1%} |"
                )
    lines += [
        "",
        "These subgroup rates weight cases and splits equally, while the aggregate table weights model-level runs equally.",
        "Consistent wrongness is descriptive over the full saved cache. For split protocols this includes feature draws.",
        "The panel contains only one all-draws-wrong statement, so that subgroup cannot support broad conclusions.",
        "A single-model predictor based on distribution shape can miss a repeated wrong meaning whose features resemble repeated correct outputs.",
        "Cross-model features provide more evidence but can still miss shared errors.",
        "",
        "## Scope and reproduction",
        "",
        "This is an exploratory evaluation on 124 clear statements in eight families. Difficulty labels inherit the retained gold formulas and their known temporal-boundary concerns.",
        "Results measure prediction of cached outcomes and require validation on new models, new draws, and independently adjudicated inputs.",
        "This experiment measures difficulty prediction. An ambiguity classifier and clarification interventions require separate evaluation.",
        "",
        "Run from the repository root with `/opt/miniconda3/envs/ltl/bin/python difficulty_retained.py`.",
        "features.json stores input features, draw indices, and targets. predictions.json stores family-held-out predictions.",
        "scores.json stores per-run metrics and metadata. predictors.joblib stores 11 output-only fits on all clear statements for later inference.",
        "The saved split predictors expect five draws per feature model, and excluded-model predictors expect ten draws from each other model.",
        "A saved predictor contains either estimator and columns, or a constant value. Gold-dependent fields in features.json are evaluation targets and never enter the predictor columns.",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", nargs="?", type=Path, default=Path("retained_translations"))
    parser.add_argument("--output", type=Path)
    parser.add_argument("--seeds", type=int, default=5)
    parser.add_argument("--hard-cutoff", type=float, default=0.1)
    args = parser.parse_args()
    if args.seeds < 1 or not 0 <= args.hard_cutoff < 1:
        parser.error("Use at least one seed and a hard cutoff in [0, 1)")
    clear, models, n_draws, formulas, correct, dataset_sha = load_samples(args.folder)
    cases = pd.DataFrame(make_rows(
        clear, models, n_draws, formulas, correct, range(args.seeds),
    ))
    print(f"Prepared {len(clear)} clear statements, {len(models)} models, {len(cases)} evaluation cases.", flush=True)
    predictions, trained = evaluate(cases, args.hard_cutoff)
    scores = summarize(predictions, args.hard_cutoff)
    aggregate = scores.groupby(["protocol", "feature_set"])[[
        "mae", "draw_brier", "auroc", "average_precision", "hard_recall", "easy_false_positive_rate",
    ]].mean().reset_index()
    output = args.output or args.folder / "difficulty"
    output.mkdir(parents=True, exist_ok=True)
    metadata = {
        "dataset_sha256": dataset_sha, "models": models, "draws_per_model": n_draws,
        "n_clear": len(clear), "n_families": len({item["family_id"] for item in clear.values()}),
        "split_seeds": list(range(args.seeds)), "split_directions": 2,
        "hard_error_rate_strictly_greater_than": args.hard_cutoff,
        "feature_sets": FEATURE_SETS,
        "estimator": "StandardScaler and binomial LogisticRegression(C=0.5), equal statement weights",
        "validation": "Leave one family out separately for each protocol, model scope, seed and direction",
        "interpretation": "Repeated splits reuse cached draws. They measure split sensitivity, not independent replication.",
        "aggregation": "Macro means average models and repeated split runs within each protocol. Panel and individual predictions are separate.",
        "full_cache_all_wrong": "All saved draws for the target model(s) are wrong. Descriptive subgroup, using feature draws too for split protocols.",
        "full_cache_stable_wrong": "All target-model cached draws are wrong, parseable, and in one semantic class.",
        "predictors": "Split models use half the configured draws per feature model. Held-out-model predictors use all configured draws from the other models.",
        "high_error_class": "Uses an independent target draw set. Probability outputs estimate error rate, not probability of high-error membership.",
    }
    write_json(output / "features.json", cases.to_dict(orient="records"))
    write_json(output / "predictions.json", predictions.to_dict(orient="records"))
    write_json(output / "scores.json", {"metadata": metadata, "runs": scores.to_dict(orient="records"),
                                      "macro_mean": aggregate.to_dict(orient="records")})
    joblib.dump({"metadata": metadata, "predictors": trained}, output / "predictors.joblib")
    write_report(output / "report.md", aggregate, predictions, args.hard_cutoff)
    print(aggregate.round(3).to_string(index=False))
    print(f"Saved JSON results and {len(trained)} fitted output-only predictors to {output}")


if __name__ == "__main__":
    main()
