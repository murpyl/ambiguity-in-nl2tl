"""Test whether sentence and generated-formula text reveal consistently wrong translations."""

import argparse
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.model_selection import LeaveOneGroupOut
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from difficulty_retained import OUTPUT_FEATURES, load_json, load_samples, summarize, write_json

DESIGNS = {
    "sentence_only": ["sentence"],
    "formulas_only": ["translations"],
    "sentence_and_formulas": ["sentence", "translations"],
    "sentence_formulas_and_statistics": ["sentence", "translations", "statistics"],
}


def build_cases(folder):
    clear, models, n_draws, formulas, correct, dataset_sha = load_samples(folder)
    existing = load_json(folder / "difficulty" / "features.json")
    scores = load_json(folder / "difficulty" / "scores.json")
    if dataset_sha != scores["metadata"]["dataset_sha256"]:
        raise ValueError("Re-run difficulty_retained.py because dataset.json changed")
    rows = []
    for row in existing:
        if row["protocol"] != "individual_split":
            continue
        model, key = row["scope"], row["id"]
        if model not in models or key not in clear:
            raise ValueError("Cached feature IDs or models differ")
        item = clear[key]
        inputs = row["feature_indices"][model]
        targets = row["target_indices"][model]
        assert set(inputs).isdisjoint(targets)
        assert sorted(inputs + targets) == list(range(n_draws))
        assert len(inputs) == len(targets) == n_draws // 2
        wrong = len(targets) - sum(correct[model, key][index] for index in targets)
        assert wrong == row["n_wrong"]
        if row["full_cache_stable_wrong"]:
            assert not any(correct[model, key])
        definitions = " ".join(f"{symbol} means {meaning}." for symbol, meaning in item["propositions"].items())
        rows.append({
            **row, "sentence": item["nl"] + " " + definitions,
            "translations": "\n".join(formulas[model, key][index] or "[unparseable]" for index in inputs),
        })
    frame = pd.DataFrame(rows)
    assert len(frame[["scope", "id"]].drop_duplicates()) == len(clear) * len(models)
    return frame, scores["metadata"]


def fit_text(train, fields):
    transforms = []
    for field in fields:
        if field == "statistics":
            transforms.append(("statistics", StandardScaler(), OUTPUT_FEATURES))
        else:
            transforms.append((
                field,
                TfidfVectorizer(analyzer="char", ngram_range=(3, 5), min_df=2, max_features=5000,
                                lowercase=field == "sentence"),
                field,
            ))
    estimator = make_pipeline(
        ColumnTransformer(transforms),
        LogisticRegression(C=0.5, max_iter=1000, random_state=0),
    )
    rate = float(train.error_rate.mean())
    if train.n_wrong.sum() in (0, train.n_target.sum()):
        return {"constant": rate}
    # Each original statement contributes one unit of weight across its two outcomes.
    expanded = pd.concat([train, train], ignore_index=True)
    y = np.concatenate([np.zeros(len(train)), np.ones(len(train))])
    weights = np.concatenate([1 - train.error_rate, train.error_rate])
    estimator.fit(expanded, y, logisticregression__sample_weight=weights)
    return {"estimator": estimator}


def predict(fit, test):
    if "constant" in fit:
        return np.full(len(test), fit["constant"])
    return fit["estimator"].predict_proba(test)[:, 1]


def evaluate(cases, cutoff):
    records, predictors = [], {}
    for (scope, seed, direction), frame in cases.groupby(["scope", "seed", "direction"], sort=False):
        frame = frame.reset_index(drop=True)
        assert frame.id.is_unique
        values = {name: np.full(len(frame), np.nan) for name in DESIGNS}
        for train, test in LeaveOneGroupOut().split(frame, groups=frame.family_id):
            training, testing = frame.iloc[train], frame.iloc[test]
            assert set(training.pair_id).isdisjoint(testing.pair_id)
            assert set(training.family_id).isdisjoint(testing.family_id)
            for name, fields in DESIGNS.items():
                values[name][test] = predict(fit_text(training, fields), testing)
        for name, probabilities in values.items():
            assert np.isfinite(probabilities).all()
            assert ((probabilities >= 0) & (probabilities <= 1)).all()
            for index, row in frame.iterrows():
                records.append({
                    **{field: row[field] for field in [
                        "protocol", "scope", "seed", "direction", "id", "pair_id", "family_id",
                        "n_target", "n_wrong", "error_rate", "full_cache_all_wrong",
                        "full_cache_models_all_wrong", "full_cache_classes",
                        "full_cache_stable_wrong", "n_classes", "entropy",
                    ]},
                    "feature_set": name, "predicted_error_rate": float(probabilities[index]),
                    "predicted_hard": bool(probabilities[index] > cutoff),
                })
            if seed == 0 and direction == 0:
                predictors[f"{scope}:{name}"] = fit_text(frame, DESIGNS[name])
        print(f"Evaluated {scope}, split {seed}/{direction}", flush=True)
    return pd.DataFrame(records), predictors


def report(path, aggregate, subgroup, detail, cutoff):
    n_cases = len(detail)
    lines = [
        "# Sentence-and-formula prediction of translation difficulty", "",
        "This experiment tests content features on the same clear statements, split draws, and family folds as the statistical baseline.",
        "A character 3–5-gram TF-IDF representation and regularized logistic regression encode the sentence, proposition definitions, and generated formulas.",
        "This is a lexical content baseline. It has no pretrained language-model representations or semantic reasoning component.",
        "The predictor never receives gold formulas, IDs, family names, target outputs, or correctness labels as input features.",
        "",
        "Each model uses five feature draws and five target draws per statement. Five seeded splits in both directions reuse the ten saved draws.",
        "Vectorizers and scalers fit inside each training fold. All clear readings in the held-out family stay out of training.",
        f"The fixed high-difficulty cutoff is predicted error rate greater than {cutoff:.0%}. It is not tuned to the 16 cases.",
        "",
        "| Features | Error-rate MAE | High-error AUROC | Average precision | High-error recall | Easy false-positive rate |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for row in aggregate.itertuples():
        lines.append(f"| {row.feature_set} | {row.mae:.3f} | {row.auroc:.3f} | {row.average_precision:.3f} | {row.hard_recall:.1%} | {row.easy_false_positive_rate:.1%} |")
    lines += [
        "", "## Repeated single-class errors", "",
        f"There are {n_cases} target-model–statement cases whose saved outputs are parseable, semantically equivalent to each other, and all wrong.",
        "The following rates average those same cases over repeated splits. These are repeated measurements of the cached cases.",
        "",
        "| Features | Flag rate on repeated-error cases | Mean predicted error rate | Easy false-positive rate |",
        "|---|---:|---:|---:|",
    ]
    for row in subgroup.itertuples():
        lines.append(f"| {row.feature_set} | {row.flag_rate:.1%} | {row.mean_predicted_error:.1%} | {row.easy_false_positive_rate:.1%} |")
    lines += [
        "", "## Per-case comparisons", "",
        "| Model | Pair | Statistical flag rate | Sentence-and-formula flag rate | Sentence-and-formula mean predicted error |",
        "|---|---|---:|---:|---:|",
    ]
    for case in detail:
        baseline = case["results"]["output_only"]
        text = case["results"]["sentence_and_formulas"]
        lines.append(f"| {case['model']} | {case['pair_id']} | {baseline['flag_rate']:.1%} | {text['flag_rate']:.1%} | {text['mean_predicted_error']:.1%} |")
    lines += [
        "", "## Interpretation and reproduction", "",
        "Compare flag rates with false positives across all clear statements. A method can catch more wrong cases simply by flagging many inputs.",
        "The difficulty target comes from retained gold formulas, including known temporal-boundary disagreements. Independent adjudication remains necessary.",
        "The current data contain 124 clear statements in eight families. The cases are model–statement cases and may share the same statement or pair.",
        "Content models may learn recurring words or formula fragments. Family-held-out evaluation reduces this risk without eliminating it.",
        "The fixed settings were selected before running this comparison. New families and new draws are needed to assess generalization.",
        "",
        "Run from the repository root with `/opt/miniconda3/envs/ltl/bin/python difficulty_content_retained.py`.",
        "The script reads existing split metadata from difficulty/features.json, then rescoring verifies the independent target labels.",
        "Outputs include predictions.json, scores.json, consistently_wrong.json, and predictors.joblib.",
        "The saved predictors expect the sentence and proposition definitions plus five generated formulas from their named target model.",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, nargs="?", default=Path("retained_translations"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    cases, previous_metadata = build_cases(args.folder)
    cutoff = previous_metadata["hard_error_rate_strictly_greater_than"]
    print(f"Prepared {len(cases)} cases, with no overlap between feature and target draws.", flush=True)
    predictions, predictors = evaluate(cases, cutoff)
    previous = pd.DataFrame(load_json(args.folder / "difficulty" / "predictions.json"))
    previous = previous[previous.protocol == "individual_split"]
    joined = pd.concat([previous, predictions], ignore_index=True)
    scores = summarize(joined, cutoff)
    aggregate = scores.groupby("feature_set")[[
        "mae", "auroc", "average_precision", "hard_recall", "easy_false_positive_rate",
    ]].mean().reset_index()
    group_results = []
    for name, frame in joined.groupby("feature_set"):
        stable = frame[frame.full_cache_stable_wrong]
        easy = frame[frame.error_rate <= cutoff]
        group_results.append({
            "feature_set": name, "n_unique_cases": len(stable[["scope", "id"]].drop_duplicates()),
            "n_split_measurements": len(stable), "flag_rate": float(stable.predicted_hard.mean()),
            "mean_predicted_error": float(stable.predicted_error_rate.mean()),
            "easy_false_positive_rate": float(easy.predicted_hard.mean()),
        })
    subgroup = pd.DataFrame(group_results)
    details = []
    dataset = load_json(args.folder / "dataset.json")
    for (model, sample_id), frame in joined[joined.full_cache_stable_wrong].groupby(["scope", "id"]):
        sample = dataset[sample_id]
        details.append({
            "model": model, "id": sample_id, "pair_id": sample["pair_id"],
            "nl": sample["nl"], "gold_formula_for_review_only": sample["gold_formulas"][0],
            "results": {
                name: {"flag_rate": float(group.predicted_hard.mean()),
                       "mean_predicted_error": float(group.predicted_error_rate.mean())}
                for name, group in frame.groupby("feature_set")
            },
        })
    metadata = {
        **{field: previous_metadata[field] for field in [
            "dataset_sha256", "models", "draws_per_model", "n_clear", "n_families",
            "split_seeds", "split_directions", "hard_error_rate_strictly_greater_than",
        ]},
        "designs": DESIGNS,
        "method": "Fold-fitted TF-IDF character 3–5 grams and LogisticRegression(C=0.5), fractional error labels",
        "content_fields": ["Original NL with proposition definitions", "Five cleaned generated formulas"],
        "evaluation": "Independent target draws and leave-one-family-out evaluation",
        "limitations": "A lexical baseline, with no pretrained transformer or semantic correctness checker",
    }
    output = args.output or args.folder / "difficulty_content"
    output.mkdir(parents=True, exist_ok=True)
    write_json(output / "predictions.json", predictions.to_dict(orient="records"))
    write_json(output / "scores.json", {
        "metadata": metadata, "runs": scores.to_dict(orient="records"),
        "macro_mean": aggregate.to_dict(orient="records"), "stable_wrong": group_results,
    })
    write_json(output / "consistently_wrong.json", details)
    joblib.dump({"metadata": metadata, "predictors": predictors}, output / "predictors.joblib")
    report(output / "report.md", aggregate, subgroup, details, cutoff)
    print(aggregate.round(3).to_string(index=False))
    print(subgroup.round(3).to_string(index=False))
    print(f"Saved results and {len(predictors)} fitted predictors to {output}")


if __name__ == "__main__":
    main()
