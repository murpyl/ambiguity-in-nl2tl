"""Create fine-tuning items for ambiguous NL-to-LTL, formulas first (step 1; step 2 is replied to manually). No network.

Modeled on hard_benchmark/create.py, but produces train/val splits over 12 new domains and two prompt shapes:
single ambiguity types (where nested readings are allowed, since e.g. (p U q) vs (p W q) are the natural
readings of until_end) and held-in 2-type pairs (where readings must be incomparable). 2-type pairs
until_end+first_occurrence and followed_by+scope, plus all 3-type triples, are held out for OOD evaluation.

    PYTHONPATH=. python finetune/create_train.py plan     # design table and counts
    PYTHONPATH=. python finetune/create_train.py step     # read created/replies, write the next created/prompts
Repeat: run each created/prompts/<creator>/<file> with that creator's subagent, save the reply verbatim as
created/replies/<creator>/<file>, run step again; when nothing is pending, step writes dataset.json.
"""

import json
import sys
from collections import Counter
from itertools import combinations
from pathlib import Path

from check_candidates import atoms
from hard_benchmark.benchmark import aut, neg, relation
from hard_benchmark.create import DOMAINS as BENCH_DOMAINS, TYPES
from hard_benchmark.rekey import SYNTAX, valid
from ltl import parse

CREATORS = ("kimi", "glm53")
ATTEMPTS = 3
BATCH = 10
CREATED = Path(__file__).resolve().parent / "created"

# All domain names are disjoint from hard_benchmark/create.py's DOMAINS (checked in plan()).
DOMAINS = {
    "traffic": {"g": "the light is green", "r": "the light is red", "y": "the light is yellow",
                "c": "a car is waiting", "p": "a pedestrian is waiting", "e": "an emergency vehicle approaches",
                "w": "the walk signal is on", "s": "the speed camera triggers"},
    "payment": {"a": "a payment is authorized", "c": "the card is charged", "f": "fraud is suspected",
                "r": "a refund is issued", "d": "the payment is declined", "v": "the card is verified",
                "t": "a timeout occurs", "s": "a receipt is sent"},
    "hvac": {"h": "the heater is on", "c": "the cooler is on", "t": "the temperature is high",
             "l": "the temperature is low", "f": "the fan is running", "o": "the room is occupied",
             "w": "a window is open", "m": "maintenance mode is on"},
    "warehouse": {"r": "a robot is retrieving", "s": "a shelf is empty", "o": "an order is pending",
                  "p": "a package is packed", "l": "a lift is moving", "a": "an aisle is blocked",
                  "c": "a conveyor is running", "d": "a delivery is loaded"},
    "drone": {"f": "the drone is flying", "b": "the battery is low", "g": "GPS signal is lost",
              "l": "the drone has landed", "o": "an obstacle is detected", "r": "the drone returns home",
              "w": "the wind is strong", "c": "the camera is recording"},
    "printer": {"p": "a job is printing", "j": "the paper is jammed", "t": "the toner is low",
                "q": "the queue is empty", "o": "the printer is offline", "d": "a duplex print is running",
                "c": "a job is cancelled", "w": "the printer is warming up"},
    "booking": {"r": "a room is reserved", "c": "a booking is cancelled", "p": "the stay is paid",
                "o": "a guest is checked in", "l": "the hotel is full", "n": "a no-show is recorded",
                "u": "a room is upgraded", "w": "a guest is waitlisted"},
    "battery": {"c": "the battery is charging", "d": "the battery is discharging", "l": "the charge is low",
                "f": "the battery is full", "o": "the battery overheats", "s": "the system is on standby",
                "p": "power is supplied", "e": "a cell error is detected"},
    "irrigation": {"w": "the water valve is open", "r": "it is raining", "s": "the soil is dry",
                   "p": "the pump is running", "t": "a timer is active", "f": "a frost warning is on",
                   "l": "a leak is detected", "m": "moisture is measured"},
    "laundry": {"w": "the washer is running", "d": "the dryer is running", "l": "the load is done",
                "o": "the door is open", "s": "a spin cycle is active", "t": "detergent is added",
                "r": "a rinse cycle is active", "c": "the machine is clean"},
    "parking": {"s": "a spot is free", "c": "a car enters", "e": "a car exits", "g": "the gate is open",
                "p": "payment is made", "f": "the garage is full", "t": "a ticket is issued",
                "r": "a reserved spot is used"},
    "pipeline": {"f": "oil is flowing", "p": "the pressure is high", "v": "a valve is open",
                 "l": "a leak is detected", "s": "the line is shut down", "m": "maintenance is underway",
                 "r": "a repair is scheduled", "t": "the temperature is high"},
}

# 4 single-type groups then 4 held-in pairs; until_end+first_occurrence, followed_by+scope and every
# 3-type triple are held out for OOD evaluation.
GROUPS = [("until_end",), ("followed_by",), ("scope",), ("first_occurrence",),
          ("until_end", "followed_by"), ("until_end", "scope"),
          ("followed_by", "first_occurrence"), ("scope", "first_occurrence")]
PER_GROUP = 30
TRAIN_PER_GROUP = 25

FORMULAS_SINGLE_PROMPT = '''You design items for a benchmark of ambiguous English temporal requirements. Answer only from this message: do not
use any tools and do not read or search any files. Each item below gives a fixed list of propositions and one
ambiguity type; items are independent. For each item, pick 2 or 3 LTL formulas that are different reasonable
readings of ONE natural English requirement, which you will write in a later step. The readings must differ only in how they resolve the given ambiguity type.

Spot checks your formulas and rejects the set unless:
- every atom is a listed proposition letter, and every listed proposition is used in at least one reading;
- each reading is satisfiable and not always true;
- no two readings are equivalent. One reading may be stricter than another: (p U q) implies (p W q), and
  X F q implies F q, and nested pairs like these are often exactly the natural readings of the type. Only
  readings that say the same thing in different syntax are rejected as equivalent.

Example for until_end with a = the alarm is on, r = the operator resets the system, m = the system is in manual
mode, and the sketch "In manual mode the alarm stays on until the operator resets the system":
  G(m -> (a U r))   the reset must eventually happen
  G(m -> (a W r))   the reset may never happen; the alarm may stay on forever
Do not reuse this example.
''' + SYNTAX + '''
Output: one JSON object per item, each on a single line, in item order, and nothing else. "sketch" is a draft of
the sentence; "resolves" says how the reading resolves the type. An item with rejected_attempts lists your earlier
formula sets and why they were rejected; give a set that fixes those reasons.
{"id":"...","sketch":"...","readings":[{"ltl":"...","resolves":{"<type>":"..."}}]}

Items:
'''

FORMULAS_PAIR_PROMPT = '''You design items for a benchmark of ambiguous English temporal requirements. Answer only from this message: do not
use any tools and do not read or search any files. Each item below gives a fixed list of propositions and 2
ambiguity types; items are independent. For each item, pick 2 or 3 LTL formulas that are different reasonable
readings of ONE natural English requirement, which you will write in a later step. The readings must differ only in how they resolve the given ambiguity types, and every
given type must separate at least one pair of readings.

Spot checks your formulas and rejects the set unless:
- every atom is a listed proposition letter, and every listed proposition is used in at least one reading;
- each reading is satisfiable and not always true;
- for every pair of readings, each allows a trace that the other forbids. A reading that is just a stricter or
  looser version of another is rejected: (p U q) implies (p W q), and X F q implies F q. So resolve at least two
  choices in opposite directions, e.g. one reading is stricter on the first type and looser on the second.

Example for until_end + followed_by with r = a request is made, g = a grant is issued, b = the line is busy,
d = the transfer is done, and the sketch "Every request is followed by a grant, and from the request the line is
busy until the transfer is done":
  G(r -> (X F g && (b W d)))   grant strictly later; done need not happen
  G(r -> (F g && (b U d)))     grant may be at the request's step; done must happen
Do not reuse this example.
''' + SYNTAX + '''
Output: one JSON object per item, each on a single line, in item order, and nothing else. "sketch" is a draft of
the sentence; "resolves" says how the reading resolves each type. An item with rejected_attempts lists your earlier
formula sets and why they were rejected; give a set that fixes those reasons.
{"id":"...","sketch":"...","readings":[{"ltl":"...","resolves":{"<type>":"..."}}]}

Items:
'''

SENTENCE_PROMPT = '''You write English requirements for a benchmark of ambiguous temporal requirements. Answer only from this message:
do not use any tools and do not read or search any files. Each item below gives propositions with their English
meanings and 2-3 LTL formulas; items are independent. For each item write ONE requirement, as an engineer would in a specification, that a careful reader could reasonably
read as each of the formulas.
- Use the propositions' English meanings, never their letters or LTL symbols.
- State every constraint the formulas share, and nothing they do not contain.
- Leave open exactly what the formulas disagree on: do not add words that settle it (such as "at the same step or
  later", "strictly after", "if ever", "eventually", "only the first" or "every"), do not list alternatives, and
  do not mention that the sentence is ambiguous.
- Keep it natural and as short as the content allows; two sentences are allowed if one would be unreadable.
''' + SYNTAX + '''
Output: one JSON object per item, each on a single line, in item order, and nothing else: {"id":"...","nl":"..."}

Items:
'''


def design():
    """8 type groups x 30 items; within a group the first 25 are train, the last 5 val."""
    items, n = [], 0
    for g, combo in enumerate(GROUPS):
        base = 3 if len(combo) == 1 else 5
        for k in range(PER_GROUP):
            domain = list(DOMAINS)[n % len(DOMAINS)]
            # (k + g) keeps creators alternating inside a group while giving each creator
            # exactly 100 train + 20 val; a plain global n % 2 would split 104/16 vs 96/24.
            items.append(dict(pair_id=f"tr{n + 1:03}_{'+'.join(combo)}", types=list(combo),
                              creator=CREATORS[(k + g) % len(CREATORS)], domain=domain,
                              split="train" if k < TRAIN_PER_GROUP else "val",
                              propositions=dict(list(DOMAINS[domain].items())[:base + k % 3])))
            n += 1
    return items


def check(readings, props, types):
    """Reasons a set of planned readings is rejected (shape, then Spot); empty when the set is usable."""
    if not isinstance(readings, list) or not all(isinstance(r, dict) and isinstance(r.get("ltl"), str)
                                                 and isinstance(r.get("resolves"), dict) and r["resolves"] for r in readings):
        return ['"readings" must be a list of objects with "ltl" text and a non-empty "resolves" object']
    formulas = [r["ltl"] for r in readings]
    if not 2 <= len(formulas) <= 3:
        return ["give 2 or 3 readings"]
    problems = [f"reading {n} does not parse or uses an atom outside the list"
                for n, f in enumerate(formulas, 1) if not valid(f, props)]
    if problems:
        return problems
    for n, f in enumerate(formulas, 1):
        if aut(f).is_empty():
            problems.append(f"reading {n} is unsatisfiable")
        if neg(f).is_empty():
            problems.append(f"reading {n} is always true")
    unused = set(props) - set().union(*(atoms(parse(f)) for f in formulas))
    if unused:
        problems.append(f"no reading uses {sorted(unused)}")
    # Single-type items may nest (stronger/weaker readings are the natural resolutions); only equivalence is
    # rejected. Multi-type items must be incomparable, as in hard_benchmark/create.py.
    for (i, f), (j, g) in combinations(enumerate(formulas, 1), 2):
        rel = relation(f, g)
        if rel == "equivalent":
            problems.append(f"readings {i} and {j} are equivalent")
        elif len(types) >= 2 and rel != "incomparable":
            strict, loose = (i, j) if rel == "stronger" else (j, i)
            problems.append(f"reading {strict} implies reading {loose}; each must allow a trace the other forbids")
    return problems


def replies(creator):
    """Every JSON line with an id in created/replies/<creator>/, keyed by stage (file name before "_") then id."""
    found = {}
    for path in sorted((CREATED / "replies" / creator).glob("*.txt")):
        for line in path.read_text().splitlines():
            line = line.strip().strip(",")
            if line.startswith("{"):
                try:
                    obj = json.loads(line)
                    found.setdefault(path.stem.split("_")[0], {})[obj["id"]] = obj
                except (json.JSONDecodeError, KeyError, TypeError):
                    pass
    return found


def state(item, got):
    """("formulas", attempt, rejected) or ("sentence", readings) when a prompt is pending; ("done", row); ("dropped",)."""
    rejected, pid = [], item["pair_id"]
    for attempt in range(1, ATTEMPTS + 1):
        reply = got.get(f"formulas{attempt}", {}).get(pid)
        if reply is None:
            return "formulas", attempt, rejected
        readings = reply.get("readings")
        problems = check(readings, item["propositions"], item["types"])
        if not problems:
            nl = got.get("sentence", {}).get(pid, {}).get("nl")
            if not isinstance(nl, str) or not nl.strip():
                return "sentence", [dict(ltl=r["ltl"], resolves=r.get("resolves")) for r in readings]
            return "done", dict(kind="ambiguous", pair_id=pid, family_id="+".join(item["types"]),
                                propositions=item["propositions"], nl=nl.strip(),
                                gold_formulas=[r["ltl"] for r in readings], creator=item["creator"],
                                types=item["types"], resolves=[r.get("resolves") for r in readings],
                                rejected_attempts=len(rejected), split=item["split"], domain=item["domain"])
        rejected.append(dict(readings=readings, rejected_because=problems))
    return ("dropped",)


def formula_entry(item, rejected=()):
    entry = dict(id=item["pair_id"], propositions=item["propositions"],
                 ambiguity_types={t: TYPES[t] for t in item["types"]})
    if rejected:
        entry["rejected_attempts"] = list(rejected)
    return json.dumps(entry, ensure_ascii=False)


def plan(items):
    print("| # | ambiguity types | items | propositions | train/val | creators |\n| --- | --- | --- | --- | --- | --- |")
    for n, combo in enumerate(GROUPS, 1):
        rows = [i for i in items if i["types"] == list(combo)]
        splits = Counter(i["split"] for i in rows)
        print(f"| {n} | {' + '.join(combo)} | {len(rows)} | {', '.join(str(len(i['propositions'])) for i in rows)} | "
              f"{splits['train']}/{splits['val']} | {', '.join(i['creator'] for i in rows)} |")
    n = len(items)
    print(f"\n{n} items; per split {dict(Counter(i['split'] for i in items))}; "
          f"per type {dict(Counter(t for i in items for t in i['types']))}; "
          f"per creator {dict(Counter(i['creator'] for i in items))}")
    per_cs = Counter((i["creator"], i["split"]) for i in items)
    print(f"per creator/split {dict(per_cs)}; per domain {dict(Counter(i['domain'] for i in items))}")
    overlap = set(DOMAINS) & set(BENCH_DOMAINS)
    print(f"domain overlap with hard_benchmark/create.py: {sorted(overlap) if overlap else 'none'}")
    bad = [(d, p) for d, props in DOMAINS.items() for p in props if len(p) != 1 or not p.islower()]
    print(f"proposition keys that are not single lowercase letters: {bad if bad else 'none'}")
    runs = sum(-(-c // BATCH) for c in Counter(i["creator"] for i in items).values())
    print(f"creator subagent runs ({BATCH} items each): {2 * runs} if every formula set passes Spot first time "
          f"({runs} formulas + {runs} sentence), at most {(ATTEMPTS + 1) * runs}")
    print("--- formulas prompt entry, first single item\n" + formula_entry(items[0]))
    print("--- formulas prompt entry, first pair item\n" + formula_entry(items[PER_GROUP * 4]))


def step(items):
    done, dropped, pending = {}, [], {}
    got = {c: replies(c) for c in CREATORS}
    for item in items:
        kind, *rest = state(item, got[item["creator"]])
        if kind == "done":
            done[item["pair_id"]] = rest[0]
        elif kind == "dropped":
            dropped.append(item["pair_id"])
        elif kind == "formulas":
            single = len(item["types"]) == 1
            stage = f"formulas{rest[0]}_{'single' if single else 'pair'}"  # stem.split('_')[0] stays formulas{rest[0]}
            pending.setdefault((item["creator"], stage,
                                FORMULAS_SINGLE_PROMPT if single else FORMULAS_PAIR_PROMPT), []).append(
                (item["pair_id"], formula_entry(item, rest[1])))
        else:
            entry = dict(id=item["pair_id"], propositions=item["propositions"], readings=rest[0])
            pending.setdefault((item["creator"], "sentence", SENTENCE_PROMPT), []).append(
                (item["pair_id"], json.dumps(entry, ensure_ascii=False)))
    for old in (CREATED / "prompts").glob("*/*.txt"):
        old.unlink()
    files = 0
    for (creator, stage, prompt), entries in pending.items():
        (CREATED / "prompts" / creator).mkdir(parents=True, exist_ok=True)
        for n in range(0, len(entries), BATCH):
            part = entries[n:n + BATCH]
            name = f"{stage}_{part[0][0].split('_')[0]}.txt"  # replies() reads the stage from the file name
            while (CREATED / "replies" / creator / name).exists():  # a retry must not overwrite an earlier reply
                name = name[:-4] + "_again.txt"
            (CREATED / "prompts" / creator / name).write_text(prompt + "\n" + "\n".join(e for _, e in part) + "\n")
            files += 1
    print(f"{len(done)} of {len(items)} items done, {len(dropped)} dropped {dropped}, "
          f"{sum(len(e) for e in pending.values())} pending in {files} prompt files under {CREATED / 'prompts'}")
    if files:
        print("run each prompt with its creator's subagent, save the replies under created/replies, then run step again")
    else:
        (CREATED / "dataset.json").write_text(json.dumps(done, indent=2, ensure_ascii=False))
        print(f"wrote {CREATED / 'dataset.json'}; per creator {dict(Counter(r['creator'] for r in done.values()))}")


if __name__ == "__main__":
    (step if sys.argv[1] == "step" else plan)(design())
