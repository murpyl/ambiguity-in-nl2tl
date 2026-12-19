"""Build train/val fine-tuning data from finetune/rekeyed.json (step 4). Local Spot only, no network.

Enriches each kept item with Spot (pairwise relations + contrast traces), expands it into balanced
single-question examples — translate on the verified clear rewrites, enumerate on the ambiguous statement
plus one clear control, and at most one yes/no/depends trace — and writes RL (full metadata) and SFT
(messages) JSONL under finetune/data/. Item-level splits from dataset.json are preserved exactly.
Anti-leakage and quality checks abort with nonzero exit on any overlap with hard_benchmark/ or invalid
gold/target.

    PYTHONPATH=. python finetune/build_splits.py
"""

import json
import random
import sys
from collections import Counter
from pathlib import Path

from hard_benchmark.benchmark import HERE as BENCH_DIR, RULES, SEED, relation, traces_for
from hard_benchmark.create import DOMAINS as BENCH_DOMAINS
from hard_benchmark.rekey import valid

HERE = Path(__file__).resolve().parent
OUT = HERE / "data"
EXPECTED_KEYS = {"translate": {"formula"}, "enumerate": {"formulas"}, "traces": {"answer"}}

RULES_SINGLE = (RULES.replace("- Each item is independent of the others.\n", "")
                    .replace("that item's listed", "the listed"))

TASKS = {
    "translate": ("Translate the English requirement below into one LTL formula. If it admits more than one "
                  "reading, choose the single reading you consider most faithful.",
                  '{"formula": "..."}'),
    "enumerate": ("The English requirement below may admit more than one reasonable reading. List every "
                  "reasonable reading as a separate LTL formula, giving each distinct meaning exactly once. If "
                  "the statement has only one reasonable reading, list one formula.",
                  '{"formulas": ["...", "..."]}'),
    "traces": ("Given the English requirement and trace below, decide whether the trace satisfies the "
               "requirement. A trace lists, for each step, the propositions that are true; all others are "
               "false. The bracketed steps after 'then repeat forever' repeat in a loop forever. Answer yes, "
               "no, or depends if the answer changes with how the requirement is reasonably read.",
               '{"answer": "yes" | "no" | "depends"}'),
}
PREFIX = {"translate": "t", "enumerate": "e", "traces": "q"}


def prompt(task, item, nl, trace=None):
    instruction, shape = TASKS[task]
    text = (f"{instruction}\n\n{RULES_SINGLE}\nOutput: one JSON object and nothing else. Shape: {shape}\n\n"
            "Propositions: " + "; ".join(f"{k} = {v}" for k, v in item["propositions"].items())
            + f"\nStatement: {nl}")
    if trace is not None:
        text += f"\nTrace: {trace}"
    return text


def examples_for(item):
    """All single-question examples for one item; each example's split is the item's."""
    out = []
    for c in item["clears"]:
        out.append(dict(task="translate", kind="clear", nl=c["nl"], golds=[c["gold"]],
                        target=json.dumps({"formula": c["gold"]}, ensure_ascii=False)))
    out.append(dict(task="enumerate", kind="ambiguous", nl=item["nl"], golds=item["golds"],
                    target=json.dumps({"formulas": item["golds"]}, ensure_ascii=False)))
    rng = random.Random(f"{SEED}:{item['item_id']}")
    c = rng.choice(item["clears"])
    out.append(dict(task="enumerate", kind="clear", nl=c["nl"], golds=[c["gold"]],
                    target=json.dumps({"formulas": [c["gold"]]}, ensure_ascii=False)))
    trng = random.Random(f"{SEED}:trace:{item['item_id']}")
    for label in ("yes", "no", "depends"):
        pool = [t for t in item["traces"] if t["label"] == label]
        if pool:
            t = trng.choice(pool)
            out.append(dict(task="traces", kind=label, nl=item["nl"], trace=t["trace"], label=label,
                            target=json.dumps({"answer": label}, ensure_ascii=False)))
    return out


def normalized(text):
    return " ".join(text.lower().split())


def check(items, examples):
    """Anti-leakage and quality checks; every failure aborts."""
    bench = json.loads((BENCH_DIR / "items.json").read_text())
    overlap = {i["item_id"] for i in items} & {b["item_id"] for b in bench}
    assert not overlap, f"item_id overlap with hard_benchmark/items.json: {sorted(overlap)}"
    overlap = {i["domain"] for i in items} & set(BENCH_DOMAINS)
    assert not overlap, f"domain overlap with hard_benchmark/create.py: {sorted(overlap)}"
    mine_nl = {normalized(i["nl"]) for i in items} | {normalized(c["nl"]) for i in items for c in i["clears"]}
    bench_nl = {normalized(b["nl"]) for b in bench} | {normalized(c["nl"]) for b in bench for c in b["clears"]}
    overlap = mine_nl & bench_nl
    assert not overlap, f"normalized statement overlap with hard_benchmark: {sorted(overlap)}"
    by_split = Counter(i["split"] for i in items)
    assert not ({i["item_id"] for i in items if i["split"] == "train"}
                & {i["item_id"] for i in items if i["split"] == "val"}), "item_id shared by train and val"
    props = {i["item_id"]: i["propositions"] for i in items}
    bad_golds = [(e["id"], g) for e in examples for g in e.get("golds", ())
                 if not valid(g, props[e["item_id"]])]
    assert not bad_golds, f"golds failing valid(): {bad_golds}"
    bad_targets = []
    for e in examples:
        try:
            keys = set(json.loads(e["target"]))
        except (json.JSONDecodeError, TypeError):
            keys = None
        if keys != EXPECTED_KEYS[e["task"]]:
            bad_targets.append((e["id"], e["task"], e["target"][:120]))
    assert not bad_targets, f"targets failing shape: {bad_targets}"
    return by_split


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="in_path", default=str(HERE / "rekeyed.json"))
    ap.add_argument("--out", dest="out_dir", default=None)
    args = ap.parse_args()
    if args.out_dir is None:
        if Path(args.in_path).resolve() != (HERE / "rekeyed.json").resolve():
            raise ValueError("Pass --out explicitly when using a custom --in to avoid overwriting finetune/data/")
        out_dir = OUT
    else:
        out_dir = Path(args.out_dir)

    items = json.loads(Path(args.in_path).read_text())
    for n, item in enumerate(items, 1):
        g = item["golds"]
        item["relations"] = {f"{i}-{j}": relation(g[i], g[j]) for i in range(len(g)) for j in range(i + 1, len(g))}
        item["traces"] = traces_for(item)
    out_dir.mkdir(exist_ok=True)
    (out_dir / "items.json").write_text(json.dumps(items, indent=2, ensure_ascii=False))

    counters = Counter()
    examples = []
    for item in items:
        for e in examples_for(item):
            counters[e["task"]] += 1
            examples.append(dict(id=f"{PREFIX[e['task']]}{counters[e['task']]:04}", item_id=item["item_id"],
                                 split=item["split"], domain=item["domain"], types=item["types"],
                                 propositions=item["propositions"], **e,
                                 prompt=prompt(e["task"], item, e["nl"], e.get("trace"))))
    by_split = check(items, examples)

    rng = random.Random(SEED)
    for split in ("train", "val"):
        rows = [e for e in examples if e["split"] == split]
        rng.shuffle(rows)
        with open(out_dir / f"{split}_rl.jsonl", "w") as f:
            for e in rows:
                f.write(json.dumps(e, ensure_ascii=False) + "\n")
        with open(out_dir / f"{split}_sft.jsonl", "w") as f:
            for e in rows:
                meta = {k: e[k] for k in ("id", "item_id", "task", "kind", "domain", "types")}
                f.write(json.dumps({"messages": [{"role": "user", "content": e["prompt"]},
                                                 {"role": "assistant", "content": e["target"]}],
                                    "meta": meta}, ensure_ascii=False) + "\n")
    print(f"{len(items)} items {dict(by_split)} -> {len(examples)} examples")
    for split in ("train", "val"):
        rows = [e for e in examples if e["split"] == split]
        per_task = Counter(e["task"] for e in rows)
        per_kind = Counter((e["task"], e["kind"]) for e in rows)
        print(f"{split}: {len(rows)} examples; per task {dict(per_task)}")
        for (task, kind), n in sorted(per_kind.items()):
            print(f"  {task}/{kind}: {n}")
    print(f"wrote {out_dir}/items.json, train_rl.jsonl, val_rl.jsonl, train_sft.jsonl, val_sft.jsonl")


if __name__ == "__main__":
    sys.exit(main())
