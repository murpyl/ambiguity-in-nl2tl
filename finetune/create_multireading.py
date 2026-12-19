"""Generate strict-holdout multi-reading (4-8 gold) training items via RoutedTransport + Spot.

Strictly preserves the OOD compositional hold-out in finetune/create_train.py:
- NEVER uses held-out pairs (until_end+first_occurrence, followed_by+scope).
- NEVER uses any 3-type triple.
- Uses ONLY the 12 disjoint training domains from finetune/create_train.py.

Generates 60 candidate items (52 train, 8 val):
- 36 four-reading items (9 per each of the 4 held-in 2-type pairs, full 2x2 Cartesian grid).
- 24 six-to-eight-reading items (6 per group, 3 binary ambiguity axes using ONLY a held-in pair
  with one type repeated in a second clause, e.g. two until_end clauses + one scope clause).

All API calls are content-addressed under finetune/created_multi/cache/ so reruns resume cleanly.

    PYTHONPATH=. python finetune/create_multireading.py plan
    PYTHONPATH=. python finetune/create_multireading.py run
    PYTHONPATH=. python finetune/create_multireading.py run --limit 4
"""

import argparse
import json
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from itertools import combinations
from pathlib import Path

from check_candidates import atoms
from finetune.create_train import DOMAINS, SYNTAX
from finetune.rekey_train import RoutedTransport
from hard_benchmark.benchmark import aut, neg, relation
from hard_benchmark.create import DOMAINS as BENCH_DOMAINS
from hard_benchmark.rekey import valid
from ltl import parse
from verifier_transport import BatchCache, BatchError

HERE = Path(__file__).resolve().parent
OUT = HERE / "created_multi"

CREATORS = ("gpt-5.6-luna", "anthropic/claude-haiku-5.5")
ATTEMPTS = 3
WORKERS = 8
SETTINGS = {"temperature": 0.4, "max_tokens": 8000}

# Strictly held-in 2-type pairs ONLY. Zero held-out pairs, zero 3-type triples.
GROUPS_2AXIS = [
    ("until_end", "followed_by"),
    ("until_end", "scope"),
    ("followed_by", "first_occurrence"),
    ("scope", "first_occurrence"),
]
PER_2AXIS = 9
TRAIN_2AXIS = 8

GROUPS_3AXIS = [
    ("until_end", "until_end", "followed_by"),
    ("until_end", "until_end", "scope"),
    ("followed_by", "followed_by", "first_occurrence"),
    ("scope", "scope", "first_occurrence"),
]
PER_3AXIS = 6
TRAIN_3AXIS = 5

HELD_OUT_PAIRS = {
    frozenset(("until_end", "first_occurrence")),
    frozenset(("followed_by", "scope")),
}

TYPE_GUIDE = """Ambiguity types:
- until_end: "until" weak (W, end event may never happen) vs strong (U, end event must eventually happen).
- followed_by: "followed by" / "after" immediate next step (X), strict future (XF), or same-or-later step (F).
- scope: operator attachment/grouping (e.g., G(a -> b) vs G(a) -> G(b), or !(a & b) vs !a & !b, or G(a -> (b U c)) vs G(a -> b) U c).
- first_occurrence: applies every time the trigger holds (G(a -> ...)) vs only on the first occurrence ((!a) W (a & ...)).
"""

FORMULAS_SYSTEM = (
    "You design formal LTL ambiguity benchmark items. Return ONLY valid JSON with no markdown fences "
    "or commentary."
)

SENTENCE_SYSTEM = (
    "You write natural English system requirements that genuinely admit multiple LTL readings. "
    "Return ONLY valid JSON with no markdown fences or commentary."
)


def design():
    """60 strict-holdout multi-reading items (52 train, 8 val)."""
    items = []
    domains = list(DOMAINS)
    n = 0

    for g, axes in enumerate(GROUPS_2AXIS):
        unique_types = list(axes)
        assert frozenset(unique_types) not in HELD_OUT_PAIRS
        assert len(unique_types) == 2
        for k in range(PER_2AXIS):
            domain = domains[n % len(domains)]
            props = dict(list(DOMAINS[domain].items())[: 5 + (k % 2)])
            items.append(dict(
                pair_id=f"tm{n + 1:03}_2x2_{'+'.join(unique_types)}",
                axes=list(axes),
                types=unique_types,
                family_id="+".join(unique_types),
                min_readings=4,
                max_readings=6,
                creator=CREATORS[(k + g) % len(CREATORS)],
                domain=domain,
                split="train" if k < TRAIN_2AXIS else "val",
                propositions=props,
            ))
            n += 1

    for g, axes in enumerate(GROUPS_3AXIS):
        unique_types = list(dict.fromkeys(axes))
        assert frozenset(unique_types) not in HELD_OUT_PAIRS
        assert len(unique_types) == 2
        for k in range(PER_3AXIS):
            domain = domains[n % len(domains)]
            props = dict(list(DOMAINS[domain].items())[: 6 + (k % 3)])
            items.append(dict(
                pair_id=f"tm{n + 1:03}_3ax_{'+'.join(unique_types)}",
                axes=list(axes),
                types=unique_types,
                family_id="+".join(unique_types),
                min_readings=6,
                max_readings=8,
                creator=CREATORS[(k + g) % len(CREATORS)],
                domain=domain,
                split="train" if k < TRAIN_3AXIS else "val",
                propositions=props,
            ))
            n += 1

    assert not (set(DOMAINS) & set(BENCH_DOMAINS)), "domain overlap with hard_benchmark"
    return items


def check_multi(readings, props, min_r, max_r):
    """Validate a Cartesian multi-reading formula set with Spot. Nesting is allowed; equivalence is not."""
    if (not isinstance(readings, list)
            or not all(isinstance(r, dict) and isinstance(r.get("ltl"), str)
                       and isinstance(r.get("resolves"), dict) and r["resolves"]
                       for r in readings)):
        return ['"readings" must be a list of objects with "ltl" string and non-empty "resolves" object']
    formulas = [r["ltl"].strip() for r in readings]
    if not (min_r <= len(formulas) <= max_r):
        return [f"give between {min_r} and {max_r} distinct readings (got {len(formulas)})"]
    problems = [f"reading {i} does not parse or uses an atom outside {sorted(props)}"
                for i, f in enumerate(formulas, 1) if not valid(f, props)]
    if problems:
        return problems
    for i, f in enumerate(formulas, 1):
        if aut(f).is_empty():
            problems.append(f"reading {i} is unsatisfiable")
        if neg(f).is_empty():
            problems.append(f"reading {i} is a tautology (always true)")
    if problems:
        return problems
    used = set().union(*(atoms(parse(f)) for f in formulas))
    unused = set(props) - used
    if unused:
        problems.append(f"no reading uses proposition(s) {sorted(unused)}")
    for (i, f), (j, g) in combinations(enumerate(formulas, 1), 2):
        if relation(f, g) == "equivalent":
            problems.append(f"readings {i} and {j} are semantically equivalent in LTL")
    return problems


def formulas_messages(item, rejected):
    axes = item["axes"]
    if len(axes) == 2:
        axis_desc = (
            f"2 independent binary ambiguity axes: axis_1 = {axes[0]}, axis_2 = {axes[1]}.\n"
            f"Construct the FULL 2x2 Cartesian product of all 4 combinations "
            f"(4 readings; or up to {item['max_readings']} if one axis has 3 natural readings)."
        )
    else:
        axis_desc = (
            f"3 independent binary ambiguity axes using ONLY the types {item['types']}: "
            f"axis_1 = {axes[0]}, axis_2 = {axes[1]} (a SEPARATE clause in the same requirement), "
            f"axis_3 = {axes[2]}.\n"
            f"Construct the FULL Cartesian product of {item['min_readings']} to {item['max_readings']} "
            f"semantically distinct LTL formulas (typically 8 for 2x2x2, or 6-7 if one combination collapses)."
        )
    retry = ""
    if rejected:
        retry = ("\nPrevious attempt(s) were rejected by Spot for these exact reasons — fix every one:\n"
                 + json.dumps(rejected, indent=2, ensure_ascii=False) + "\n")
    user = (
        f"Design ONE multi-ambiguity item in the '{item['domain']}' domain.\n"
        f"{axis_desc}\n\n"
        f"{TYPE_GUIDE}\n"
        f"Rules:\n"
        f"- Every formula must be valid LTL over ONLY the listed propositions, satisfiable, and not a tautology.\n"
        f"- Every listed proposition must appear in at least one formula.\n"
        f"- ALL {item['min_readings']}..{item['max_readings']} formulas must be pairwise semantically NON-EQUIVALENT "
        f"(stronger/weaker nesting across the Cartesian grid IS expected and allowed).\n"
        f"- All readings must plausibly arise from ONE natural 1-2 sentence English requirement.\n"
        f"{SYNTAX}\n"
        f"Propositions: {json.dumps(item['propositions'], ensure_ascii=False)}\n"
        f"{retry}\n"
        f'Output JSON object: {{"id": "{item["pair_id"]}", "readings": [{{"ltl": "...", "resolves": {{"axis_1": "...", "axis_2": "..."}}}}, ...]}}'
    )
    return [{"role": "system", "content": FORMULAS_SYSTEM}, {"role": "user", "content": user}]


def sentence_messages(item, readings):
    user = (
        f"Write ONE natural English system requirement (1 or 2 short sentences) in the '{item['domain']}' domain "
        f"that genuinely admits ALL {len(readings)} LTL readings below.\n\n"
        f"Rules:\n"
        f"- Use the English meanings of the propositions naturally; do not use proposition letters or LTL operators.\n"
        f"- Do not mention ambiguity or alternative interpretations.\n"
        f"- Every reading's ambiguity axis must be genuinely unstated/ambiguous in the English phrasing so a careful "
        f"reader could reasonably formalize it as any of the {len(readings)} formulas.\n"
        f"{SYNTAX}\n"
        f"Propositions: {json.dumps(item['propositions'], ensure_ascii=False)}\n"
        f"Readings:\n{json.dumps(readings, indent=2, ensure_ascii=False)}\n\n"
        f'Output JSON object: {{"id": "{item["pair_id"]}", "nl": "..."}}'
    )
    return [{"role": "system", "content": SENTENCE_SYSTEM}, {"role": "user", "content": user}]


def parse_json_obj(content):
    if isinstance(content, dict):
        return content
    raise ValueError("expected JSON object")


def generate_item(cache, item):
    rejected = []
    readings = None
    for attempt in range(1, ATTEMPTS + 1):
        msgs = formulas_messages(item, rejected)
        try:
            obj = cache.request(f"formulas_a{attempt}", item["creator"], msgs, parse_json_obj)
        except BatchError as exc:
            rejected.append({"attempt": attempt, "error": str(exc)})
            continue
        cand = obj.get("readings")
        problems = check_multi(cand, item["propositions"], item["min_readings"], item["max_readings"])
        if not problems:
            readings = [dict(ltl=r["ltl"].strip(), resolves=r["resolves"]) for r in cand]
            break
        rejected.append({"attempt": attempt, "rejected_because": problems[:8]})
    if readings is None:
        return item["pair_id"], None, rejected

    def parse_sentence_obj(text):
        obj = parse_json_obj(text)
        nl_val = obj.get("nl")
        if not isinstance(nl_val, str) or not nl_val.strip():
            raise ValueError("missing or empty nl")
        return obj

    s_msgs = sentence_messages(item, readings)
    try:
        s_obj = cache.request("sentence", item["creator"], s_msgs, parse_sentence_obj)
    except BatchError as exc:
        return item["pair_id"], None, [{"stage": "sentence", "error": str(exc)}]
    nl = s_obj["nl"]

    row = dict(
        kind="ambiguous",
        pair_id=item["pair_id"],
        family_id=item["family_id"],
        propositions=item["propositions"],
        nl=nl.strip(),
        gold_formulas=[r["ltl"] for r in readings],
        creator=item["creator"],
        types=item["types"],
        axes=item["axes"],
        resolves=[r["resolves"] for r in readings],
        rejected_attempts=len(rejected),
        split=item["split"],
        domain=item["domain"],
    )
    return item["pair_id"], row, rejected


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["plan", "run"])
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args()

    items = design()
    if args.limit is not None:
        items = items[: args.limit]

    print(f"Planned {len(items)} strict-holdout multi-reading items:")
    print("  by split:", dict(Counter(i["split"] for i in items)))
    print("  by family:", dict(Counter(i["family_id"] for i in items)))
    print("  by axis_count:", dict(Counter(len(i["axes"]) for i in items)))
    print("  by creator:", dict(Counter(i["creator"] for i in items)))
    if args.cmd == "plan":
        return 0

    OUT.mkdir(parents=True, exist_ok=True)
    cache = BatchCache(OUT / "cache", RoutedTransport(), SETTINGS)
    done, dropped = {}, {}
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futs = [pool.submit(generate_item, cache, item) for item in items]
        for fut in futs:
            pid, row, rej = fut.result()
            if row is not None:
                done[pid] = row
                print(f"  OK {pid}: {len(row['gold_formulas'])} readings (retries={row['rejected_attempts']})", flush=True)
            else:
                dropped[pid] = rej
                print(f"  DROP {pid}: {rej[-1] if rej else 'unknown'}", flush=True)

    out_path = OUT / ("smoke_dataset.json" if args.limit is not None else "dataset.json")
    out_path.write_text(json.dumps(done, indent=2, ensure_ascii=False))
    print(f"\nWrote {out_path}: {len(done)}/{len(items)} succeeded, {len(dropped)} dropped")
    print("  reading counts:", dict(Counter(len(r["gold_formulas"]) for r in done.values())))
    print("  by split:", dict(Counter(r["split"] for r in done.values())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
