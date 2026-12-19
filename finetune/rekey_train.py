"""Re-key fine-tuning items with three fast judges (step 3), same stages as hard_benchmark/rekey.py.

Each judge blindly discovers readings of each sentence, Spot merges them with the creator's planned readings,
a writer/reader judge pair verifies one clear sentence per surviving candidate, then all three judges vote;
a candidate stays with 2 of 3 votes and an item stays with 2 or more readings. Calls are content-addressed
under finetune/rekey/, so reruns resume; anthropic/* models go to Anthropic's OpenAI-compatible endpoint,
everything else to the Command Code Provider API.

    PYTHONPATH=. python finetune/rekey_train.py plan          # no network: counts from cached discovery
    PYTHONPATH=. python finetune/rekey_train.py run           # paid calls; needs CMD_API_KEY, ANTHROPIC_API_KEY
    PYTHONPATH=. python finetune/rekey_train.py run --limit 2 # smoke test; writes rekey/smoke_rekeyed.json
"""

import json
import os
import random
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from hard_benchmark.benchmark import SEED, equivalent
from hard_benchmark.rekey import (Offline, back_messages, discover_messages, group, ids_match,
                                  interpretations, rewrite_messages, valid, validate_messages)
from verifier_transport import BatchCache, BatchError, OpenRouterTransport, _api_error, request_directory_name

JUDGES = ("deepseek/deepseek-v4.1-flash", "anthropic/claude-haiku-5.5", "gpt-5.6-luna")  # Command Code catalog IDs; anthropic/* routes to Anthropic's endpoint
VOTES_NEEDED = 2
DISCOVER_BATCH = 10
WORKERS = 12
SETTINGS = {"temperature": 0, "max_tokens": 16000}  # no seed: Anthropic's endpoint may reject it
LONG_MAX_TOKENS = 64000  # one retry with this limit when a judge's output truncates
MODEL_MAX_TOKENS = {"deepseek/deepseek-v4.1-flash": LONG_MAX_TOKENS}  # skip wasted 16k calls; hits tokens-64000 cache

HERE = Path(__file__).resolve().parent
OUT = HERE / "rekey"


class CommandCodeTransport:
    """Command Code Provider API (OpenAI-compatible chat completions) using CMD_API_KEY."""

    BASE_URL = "https://api.commandcode.ai/provider/v1"

    def __init__(self):
        from dotenv import load_dotenv
        from openai import OpenAI

        load_dotenv()
        key = os.environ.get("CMD_API_KEY")
        if not key:
            raise BatchError("configuration", "CMD_API_KEY is not set")
        # This module owns bounded retries so SDK retries cannot multiply them.
        self.client = OpenAI(api_key=key, base_url=self.BASE_URL, max_retries=0, timeout=600)

    def complete(self, model, messages, settings):
        try:
            response = self.client.chat.completions.create(model=model, messages=messages, **settings)
            return response.model_dump(mode="json")
        except Exception as exc:
            error = _api_error(getattr(exc, "body", None), getattr(exc, "status_code", None),
                               type(exc).__name__)
            error.response_body = getattr(exc, "body", None)
            raise error from None


class RoutedTransport:
    """anthropic/* goes to Anthropic's OpenAI-compatible endpoint; all other models to Command Code."""

    def __init__(self):
        # Eager: worker threads must not race on load_dotenv() inside the transports.
        self._cmd = CommandCodeTransport()
        self._anthropic = OpenRouterTransport(anthropic=True)

    def complete(self, model, messages, settings):
        if model.startswith("anthropic/"):
            # Anthropic's endpoint rejects "temperature" for this model ("deprecated"); drop it there only.
            settings = {k: v for k, v in settings.items() if k != "temperature"}
            return self._anthropic.complete(model.split("/")[-1].replace(".", "-"), messages, settings)
        return self._cmd.complete(model, messages, settings)


class Cache:
    """Retry a truncated request once with a higher limit; finished calls keep their cache identity."""

    def __init__(self, transport):
        self.normal = BatchCache(OUT, transport, SETTINGS, model_max_tokens=MODEL_MAX_TOKENS)
        self.long = BatchCache(OUT, transport, SETTINGS, model_max_tokens={j: LONG_MAX_TOKENS for j in JUDGES})

    @staticmethod
    def directory(stage, model, messages, max_tokens):
        settings = {**SETTINGS, "max_tokens": max_tokens}
        identity = {"cache_version": 1, "stage": stage, "model": model, "messages": messages, "settings": settings}
        return OUT / "requests" / request_directory_name(identity)

    def truncated_before(self, stage, model, messages):
        attempts = self.directory(stage, model, messages, MODEL_MAX_TOKENS.get(model, SETTINGS["max_tokens"])) / "attempts.json"
        return attempts.exists() and any(a.get("category") == "output_truncated"
                                         for a in json.loads(attempts.read_text()))

    def cached(self, stage, model, messages):
        limit = LONG_MAX_TOKENS if self.truncated_before(stage, model, messages) else MODEL_MAX_TOKENS.get(model, SETTINGS["max_tokens"])
        return (self.directory(stage, model, messages, limit) / "success.json").exists()

    def request(self, stage, model, messages, check):
        if self.truncated_before(stage, model, messages):
            return self.long.request(stage, model, messages, check)
        try:
            return self.normal.request(stage, model, messages, check)
        except BatchError as error:
            if error.category != "output_truncated":
                raise
            return self.long.request(stage, model, messages, check)


def load(limit=None, dataset_path=None):
    """Dataset rows in pair_id order; key tNNN is the judge-facing id."""
    src = Path(dataset_path) if dataset_path else (HERE / "created" / "dataset.json")
    data = json.loads(src.read_text())
    rows = [data[key] for key in sorted(data)]
    if limit is not None:
        rows = rows[:limit]
    items = []
    for n, row in enumerate(rows, 1):
        items.append(dict(item_id=row["pair_id"], key=f"t{n:03}", split=row["split"], domain=row["domain"],
                          creator=row["creator"], family=row["family_id"], types=row["types"],
                          propositions=row["propositions"], nl=row["nl"], old_golds=row["gold_formulas"]))
    return items


def pair(n, attempt, g):
    """Writer rotates per item and attempt; the reader is the next judge that did not propose the candidate."""
    writer = JUDGES[(n + attempt) % 3]
    others = [JUDGES[(n + attempt + 1) % 3], JUDGES[(n + attempt + 2) % 3]]
    return writer, next((j for j in others if j not in g["origins"]), others[0])


def run(paid, limit=None, dataset_path=None, out_dir=None, rekeyed_path=None):
    global OUT
    if out_dir is not None:
        OUT = Path(out_dir)
        OUT.mkdir(parents=True, exist_ok=True)
    items, rng = load(limit, dataset_path=dataset_path), random.Random(SEED)
    cache = Cache(RoutedTransport() if paid else Offline())
    batches = [items[n:n + DISCOVER_BATCH] for n in range(0, len(items), DISCOVER_BATCH)]
    pool = ThreadPoolExecutor(WORKERS)
    try:
        _run_stages(items, rng, cache, paid, batches, pool, limit, rekeyed_path=rekeyed_path)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)  # stop queued paid calls on error or Ctrl-C


def _run_stages(items, rng, cache, paid, batches, pool, limit, rekeyed_path=None):
    def discover(judge, batch):
        def check(content):
            return {k: interpretations(r) for k, r in
                    ids_match(content["samples"], "item_id", [i["key"] for i in batch]).items()}
        messages = discover_messages(batch)
        if not paid and not cache.cached("discover", judge, messages):
            return judge, None
        return judge, cache.request("discover", judge, messages, check)
    print(f"{len(items)} items; per split {dict(Counter(i['split'] for i in items))}; "
          f"per creator {dict(Counter(i['creator'] for i in items))}; "
          f"{len(batches)} discover batches x {len(JUDGES)} judges", flush=True)
    found = {i["key"]: {} for i in items}
    jobs = [pool.submit(discover, j, b) for j in JUDGES for b in batches]
    missing = 0
    for job in jobs:
        judge, result = job.result()
        missing += result is None
        for key, readings in (result or {}).items():
            found[key][judge] = readings
    print(f"discover done: {len(jobs)} calls" + (f", {missing} not cached (plan counts omit them)" if missing else ""), flush=True)
    records = [dict(item, groups=group(item, found[item["key"]])) for item in items]
    candidates = sum(len(r["groups"]) for r in records)
    print(f"merge done: {candidates} candidates in {len(records)} items", flush=True)
    if not paid:
        first = sum(1 + len({pair(n, 0, g)[1] for g in r["groups"]}) for n, r in enumerate(records))
        lonely = sum(all(j in g["origins"] for j in JUDGES if j != pair(n, 0, g)[0])
                     for n, r in enumerate(records) for g in r["groups"])
        print(f"rewrite try 1: {first} calls ({len(records)} writer, {first - len(records)} reader); "
              f"{lonely} candidates have no reader outside their proposers; try 2 reruns only failures")
        print(f"validate: up to {len(records) * len(JUDGES)} calls, skipping items with under 2 rewritten candidates")
        print("--- rewrite example\n" + rewrite_messages(records[0], records[0]["groups"])[1]["content"])
        return

    def clarify(n, attempt, rec, todo):
        writer = pair(n, attempt, todo[0])[0]
        rewrites = cache.request("rewrite", writer, rewrite_messages(rec, todo),
                                 lambda c: ids_match(c["rewrites"], "reading_id", [g["reading_id"] for g in todo], ("clear_nl",)))
        by_reader = {}
        for g in todo:
            by_reader.setdefault(pair(n, attempt, g)[1], []).append(g)
        backs = {}
        for reader, part in by_reader.items():
            back = cache.request("back", reader, back_messages(rec, part, rewrites),
                                 lambda c, part=part: ids_match(c["translations"], "id", [g["reading_id"] for g in part], ("ltl",)))
            backs.update({g["reading_id"]: (reader, back[g["reading_id"]]["ltl"]) for g in part})
        return writer, rewrites, backs, 1 + len(by_reader)
    for attempt in range(2):
        jobs = []
        for n, rec in enumerate(records):
            todo = [g for g in rec["groups"] if "clear" not in g]
            if todo:
                jobs.append((rec, todo, pool.submit(clarify, n, attempt, rec, todo)))
        calls = 0
        for rec, todo, job in jobs:
            writer, rewrites, backs, used = job.result()
            calls += used
            for g in todo:
                reader, ltl = backs[g["reading_id"]]
                if valid(ltl, rec["propositions"]) and equivalent(ltl, g["formula"]):
                    g["clear"] = dict(nl=rewrites[g["reading_id"]]["clear_nl"], writer=writer, reader=reader)
        print(f"rewrite try {attempt + 1} done: {calls} calls", flush=True)
    dropped = sum("clear" not in g for r in records for g in r["groups"])
    print(f"dropped {dropped} of {candidates} candidates with no verified clear sentence", flush=True)

    def judge_item(judge, voted, messages):
        ids = [g["reading_id"] for g in voted]
        check = lambda content: ids_match(content["assessments"], "reading_id", ids, ("justification",),
                                          ("reasonable", "not_reasonable"))
        return cache.request("validate", judge, messages, check)
    jobs = []
    for rec in records:
        voted = [g for g in rec["groups"] if "clear" in g]
        for g in rec["groups"]:
            g["kept"] = False
        if len(voted) >= 2:
            messages = validate_messages(rec, voted, rng)
            jobs.append((rec, voted, [pool.submit(judge_item, j, voted, messages) for j in JUDGES]))
    for rec, voted, item_jobs in jobs:
        for judge, job in zip(JUDGES, item_jobs):
            votes = job.result()
            for g in voted:
                g.setdefault("votes", {})[judge] = votes[g["reading_id"]]["verdict"]
                g.setdefault("why", {})[judge] = votes[g["reading_id"]]["justification"]
        for g in voted:
            g["kept"] = sum(v == "reasonable" for v in g["votes"].values()) >= VOTES_NEEDED
    print(f"validate done: {len(jobs) * len(JUDGES)} calls", flush=True)
    for rec in records:
        kept = [g for g in rec["groups"] if g["kept"]]
        rec["clears"] = [dict(nl=g["clear"]["nl"], reading=n, gold=g["formula"]) for n, g in enumerate(kept)]
    write(records, smoke=limit is not None, rekeyed_path=rekeyed_path)


def write(records, smoke=False, rekeyed_path=None):
    out, kept_by, dropped_by = [], Counter(), Counter()
    for rec in records:
        kept = [g for g in rec["groups"] if g["kept"]]
        counts = dropped_by if len(kept) < 2 else kept_by
        counts[("split", rec["split"])] += 1
        counts[("creator", rec["creator"])] += 1
        if len(kept) < 2:
            continue
        out.append(dict(item_id=rec["item_id"], split=rec["split"], domain=rec["domain"], creator=rec["creator"],
                        family=rec["family"], types=rec["types"], propositions=rec["propositions"], nl=rec["nl"],
                        golds=[g["formula"] for g in kept], clears=rec["clears"]))
    stem = "smoke_" if smoke else ""
    if rekeyed_path is not None and not smoke:
        rekeyed = Path(rekeyed_path)
    elif smoke or OUT != HERE / "rekey":
        rekeyed = OUT / f"{stem}rekeyed.json"
    else:
        rekeyed = HERE / "rekeyed.json"
    rekeyed.write_text(json.dumps(out, indent=2, ensure_ascii=False))
    (OUT / f"{stem}records.json").write_text(json.dumps(records, indent=2, ensure_ascii=False))
    old = new_only = lost = 0
    for rec in records:
        for g in rec["groups"]:
            in_old = "old_key" in g["origins"]
            old += in_old
            new_only += g["kept"] and not in_old
            lost += in_old and not g["kept"]
    kept_split = {k[1]: v for k, v in kept_by.items() if k[0] == "split"}
    kept_creator = {k[1]: v for k, v in kept_by.items() if k[0] == "creator"}
    dropped_split = {k[1]: v for k, v in dropped_by.items() if k[0] == "split"}
    dropped_creator = {k[1]: v for k, v in dropped_by.items() if k[0] == "creator"}
    print(f"wrote {rekeyed}: kept {len(out)} items (by split {kept_split}, by creator {kept_creator}), "
          f"dropped {sum(dropped_by.values()) // 2} (by split {dropped_split}, by creator {dropped_creator}); "
          f"old readings {old}, old readings rejected {lost}, new readings added {new_only}; clear controls "
          f"{sum(len(i['clears']) for i in out)} of {sum(len(i['golds']) for i in out)} readings")


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["plan", "run"])
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--dataset", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--rekeyed", default=None)
    args = ap.parse_args()
    run(args.cmd == "run", limit=args.limit, dataset_path=args.dataset,
        out_dir=args.out, rekeyed_path=args.rekeyed)
