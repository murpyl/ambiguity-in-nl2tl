"""Non-thinking GRPO on Tinker with exact local Spot rewards, initialized from an SFT checkpoint.

Samples G completions per prompt from train_rl.jsonl, scores each locally with Spot
(translate equivalence, enumerate exact+F1, traces accuracy), computes group-centered
advantages, and updates LoRA weights on-policy via Tinker's importance_sampling loss.
Evaluates greedily on val_rl.jsonl every --eval-every steps and saves checkpoints.

    PYTHONPATH=. /opt/miniconda3/envs/ltl/bin/python finetune/grpo_tinker.py \\
        --init-state tinker://.../weights/nl2tl_sft_nonthink_best_ep3 \\
        --out finetune/runs/grpo_nonthink_sft3
"""

import argparse
import asyncio
import json
import random
import sys
import time
from collections import Counter
from pathlib import Path

from dotenv import load_dotenv
import tinker
import torch

from finetune.eval_tinker import (
    DEFAULT_MODEL,
    build_prompt,
    extract_json,
    print_summary,
    score_predictions,
)
from finetune.tinker_util import decode_response_text, load_renderer
from hard_benchmark.benchmark import classify

DATA_DIR = Path(__file__).resolve().parent / "data"


def reward_example(row, obj, enum_beta=1.0):
    """Exact local Spot reward in [0.0, 1.0]."""
    if not isinstance(obj, dict):
        return 0.0
    task = row["task"]
    if task == "translate":
        formula = obj.get("formula", "")
        if not isinstance(formula, str) or not formula.strip():
            return 0.0
        c = classify(formula, row["golds"], row["propositions"])
        if c is not None and c >= 0:
            return 1.0
        return 0.1 if c == -1 else 0.0
    if task == "enumerate":
        raw_fs = obj.get("formulas")
        if not isinstance(raw_fs, list) or not raw_fs:
            return 0.0
        bad_entries = sum(1 for f in raw_fs if not isinstance(f, str))
        fs = [f for f in raw_fs if isinstance(f, str)]
        if not fs:
            return 0.0
        found = [classify(f, row["golds"], row["propositions"]) for f in fs]
        hit = {c for c in found if c is not None and c >= 0}
        extra = sum(1 for c in found if c is None or c < 0) + bad_entries
        dups = sum(1 for c in found if c is not None and c >= 0) - len(hit)
        recall = len(hit) / len(row["golds"])
        precision = len(hit) / (len(hit) + extra + dups) if (len(hit) + extra + dups) else 0.0
        b2 = enum_beta * enum_beta
        f_beta = ((1.0 + b2) * recall * precision / (b2 * precision + recall)) if (b2 * precision + recall) > 0 else 0.0
        exact = 1.0 if (len(hit) == len(row["golds"]) and extra == 0 and dups == 0) else 0.0
        return 0.5 * exact + 0.5 * f_beta
    if task == "traces":
        ans = str(obj.get("answer", "")).strip().lower()
        return 1.0 if ans == row["label"] else 0.0
    raise ValueError(f"unknown task: {task}")


def decode_and_parse(renderer, tok, prefill_toks, seq_tokens):
    text, status_str = decode_response_text(renderer, tok, prefill_toks, seq_tokens)
    return text, status_str, extract_json(text)


def make_rl_datum(prompt_toks, seq_tokens, seq_logprobs, advantage):
    p_len = len(prompt_toks)
    a_len = len(seq_tokens)
    all_toks = list(prompt_toks) + list(seq_tokens)
    input_toks = all_toks[:-1]
    target_toks = all_toks[1:]
    logprobs = ([0.0] * p_len + list(seq_logprobs))[1:]
    advantages = ([0.0] * p_len + [float(advantage)] * a_len)[1:]
    return tinker.Datum(
        model_input=tinker.ModelInput.from_ints(input_toks),
        loss_fn_inputs={
            "target_tokens": tinker.TensorData.from_torch(torch.tensor(target_toks, dtype=torch.int64)),
            "logprobs": tinker.TensorData.from_torch(torch.tensor(logprobs, dtype=torch.float32)),
            "advantages": tinker.TensorData.from_torch(torch.tensor(advantages, dtype=torch.float32)),
        },
    )


async def sample_group(client, sem, mi, num_samples, params):
    for attempt in range(1, 5):
        try:
            async with sem:
                return await client.sample_async(prompt=mi, num_samples=num_samples, sampling_params=params)
        except Exception:
            if attempt == 4:
                raise
            await asyncio.sleep(min(2 ** attempt, 16))


async def eval_val(client, renderer, tok, mode, effort, prefill_toks, val_rows, stop_seqs, max_tokens, concurrency):
    params = tinker.SamplingParams(max_tokens=max_tokens, temperature=0.0, stop=stop_seqs)
    sem = asyncio.Semaphore(concurrency)

    async def one(row):
        mi = build_prompt(renderer, row["prompt"], mode, effort, prefill_toks)
        res = await sample_group(client, sem, mi, 1, params)
        seq = res.sequences[0]
        text, parse_status, obj = decode_and_parse(renderer, tok, prefill_toks, seq.tokens)
        return row["id"], {
            "id": row["id"],
            "task": row["task"],
            "kind": row["kind"],
            "item_id": row["item_id"],
            "stop_reason": str(seq.stop_reason),
            "parse_status": parse_status,
            "prompt_tokens": len(mi.to_ints()),
            "output_tokens": len(seq.tokens),
            "text": text,
            "parsed": obj,
        }

    pairs = await asyncio.gather(*(one(r) for r in val_rows))
    preds = dict(pairs)
    report = score_predictions(val_rows, preds)
    return preds, report


async def run_grpo(args):
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    log_path = out_dir / "train_log.jsonl"

    train_rows = [json.loads(l) for l in Path(args.train).read_text().splitlines() if l.strip()]
    val_rows = [json.loads(l) for l in Path(args.val).read_text().splitlines() if l.strip()]

    tok, rname, renderer, prefill_toks = load_renderer(args.model, mode=args.mode, effort=args.effort)
    stop_seqs = renderer.get_stop_sequences()

    sc = tinker.ServiceClient()
    if args.init_state:
        tc = await sc.create_training_client_from_state_async(path=args.init_state)
    else:
        tc = await sc.create_lora_training_client_async(base_model=args.model, rank=args.rank, seed=args.seed)

    console_url = tc.get_console_url() if hasattr(tc, "get_console_url") else None
    print(f"GRPO mode={args.mode} effort={args.effort} init_state={args.init_state} steps={args.steps} "
          f"batch={args.batch_size} G={args.group_size} lr={args.lr:.2e} temp={args.temperature} "
          f"max_tokens={args.max_tokens}", flush=True)
    if console_url:
        print(f"Tinker console: {console_url}", flush=True)

    rng = random.Random(args.seed)
    pool = list(train_rows)
    rng.shuffle(pool)
    cursor = 0

    train_params = tinker.SamplingParams(
        max_tokens=args.max_tokens,
        temperature=args.temperature,
        stop=stop_seqs,
    )
    sem = asyncio.Semaphore(args.concurrency)
    t0 = time.time()
    best = {"macro_3task": -1.0, "step": 0, "sampler_path": None, "state_path": None}
    eval_history = []

    for step in range(1, args.steps + 1):
        step_t0 = time.time()
        # Sample batch of prompts without replacement across epochs.
        batch_rows = []
        while len(batch_rows) < args.batch_size:
            if cursor >= len(pool):
                rng.shuffle(pool)
                cursor = 0
            batch_rows.append(pool[cursor])
            cursor += 1

        # On-policy sampling client for current weights.
        sampler_client = await tc.save_weights_and_get_sampling_client_async()

        prompts_mi = [build_prompt(renderer, r["prompt"], args.mode, args.effort, prefill_toks) for r in batch_rows]
        responses = await asyncio.gather(
            *(sample_group(sampler_client, sem, mi, args.group_size, train_params) for mi in prompts_mi)
        )

        datums = []
        all_rewards = []
        task_rewards = {"translate": [], "enumerate": [], "traces": []}
        active_groups = 0
        out_lens = []

        for row, mi, res in zip(batch_rows, prompts_mi, responses, strict=True):
            p_toks = mi.to_ints()
            g_rewards = []
            for seq in res.sequences:
                _, _, obj = decode_and_parse(renderer, tok, prefill_toks, seq.tokens)
                r = reward_example(row, obj, enum_beta=args.enum_beta)
                g_rewards.append(r)
                out_lens.append(len(seq.tokens))
            all_rewards.extend(g_rewards)
            task_rewards[row["task"]].extend(g_rewards)
            mean_r = sum(g_rewards) / len(g_rewards)
            if max(g_rewards) - min(g_rewards) < 1e-8:
                continue
            active_groups += 1
            for seq, r in zip(res.sequences, g_rewards, strict=True):
                if not seq.tokens or not seq.logprobs:
                    continue
                datums.append(make_rl_datum(p_toks, seq.tokens, seq.logprobs, r - mean_r))

        lr = args.lr * max(0.1, 1.0 - (step - 1) / max(1, args.steps))
        if datums:
            fb_fut = await tc.forward_backward_async(datums, loss_fn="importance_sampling")
            opt_fut = await tc.optim_step_async(tinker.AdamParams(learning_rate=lr, beta1=0.9, beta2=0.95, eps=1e-8))
            await fb_fut
            await opt_fut

        mean_all = sum(all_rewards) / len(all_rewards)
        per_t = {k: round(sum(v) / len(v), 3) if v else None for k, v in task_rewards.items()}
        rec = {
            "step": step,
            "lr": round(lr, 8),
            "mean_reward": round(mean_all, 4),
            "task_rewards": per_t,
            "active_groups": active_groups,
            "total_groups": len(batch_rows),
            "n_datums": len(datums),
            "mean_out_tokens": round(sum(out_lens) / len(out_lens), 1) if out_lens else 0.0,
            "step_sec": round(time.time() - step_t0, 1),
        }
        with open(log_path, "a") as f:
            f.write(json.dumps(rec) + "\n")
        print(f"step {step:3d}/{args.steps} | r={mean_all:.3f} (t={per_t['translate']} e={per_t['enumerate']} q={per_t['traces']}) "
              f"| active={active_groups}/{len(batch_rows)} datums={len(datums)} | tok={rec['mean_out_tokens']:.1f} | {rec['step_sec']:.1f}s",
              flush=True)

        if step % args.eval_every == 0 or step == args.steps:
            eval_client = await tc.save_weights_and_get_sampling_client_async()
            preds, report = await eval_val(
                eval_client, renderer, tok, args.mode, args.effort, prefill_toks, val_rows, stop_seqs,
                args.eval_max_tokens, args.concurrency
            )
            sampler_path = (await (await tc.save_weights_for_sampler_async(name=f"{args.run_name}_step{step}"))).path
            eval_dir = out_dir / f"val_step{step}"
            eval_dir.mkdir(exist_ok=True)
            with open(eval_dir / "predictions.jsonl", "w") as f:
                for p in preds.values():
                    f.write(json.dumps(p, ensure_ascii=False) + "\n")
            meta = {
                "model": args.model,
                "model_path": sampler_path,
                "data": str(args.val),
                "mode": args.mode,
                "effort": args.effort,
                "max_tokens": args.eval_max_tokens,
                "temperature": 0.0,
            }
            (eval_dir / "metrics.json").write_text(json.dumps({"meta": meta, "metrics": report}, indent=2, ensure_ascii=False))
            print_summary(meta, report)

            macro = report.get("macro_3task", 0.0)
            ev_rec = {"step": step, "sampler_path": sampler_path, "macro_3task": macro, "metrics": report}
            if macro > best["macro_3task"]:
                state_path = None
                if not args.no_save_state:
                    state_path = (await (await tc.save_state_async(name=f"{args.run_name}_best_step{step}"))).path
                ev_rec["state_path"] = state_path
                best = {"macro_3task": macro, "step": step, "sampler_path": sampler_path, "state_path": state_path}
            eval_history.append(ev_rec)
            with open(log_path, "a") as f:
                f.write(json.dumps({"eval_step": step, "macro_3task": macro, "sampler_path": sampler_path}) + "\n")

    summary = {
        "model": args.model,
        "mode": args.mode,
        "effort": args.effort,
        "init_state": args.init_state,
        "run_name": args.run_name,
        "steps": args.steps,
        "batch_size": args.batch_size,
        "group_size": args.group_size,
        "lr": args.lr,
        "enum_beta": args.enum_beta,
        "temperature": args.temperature,
        "max_tokens": args.max_tokens,
        "seed": args.seed,
        "console_url": console_url,
        "best": best,
        "eval_history": [
            {"step": e["step"], "macro_3task": e["macro_3task"], "sampler_path": e["sampler_path"],
             "translate": e["metrics"]["translate"]["overall"]["percent"],
             "enumerate_exact": e["metrics"]["enumerate"]["overall"]["exact_set"]["percent"],
             "enumerate_ambig": e["metrics"]["enumerate"]["by_kind"]["ambiguous"]["exact_set"]["percent"],
             "enumerate_clear": e["metrics"]["enumerate"]["by_kind"]["clear"]["exact_set"]["percent"],
             "traces_bal": e["metrics"]["traces"]["balanced_accuracy"]}
            for e in eval_history
        ],
        "elapsed_sec": round(time.time() - t0, 1),
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    print(f"\nBest GRPO checkpoint: step {best['step']} (macro_3task={best['macro_3task']}%) -> {best['sampler_path']}")
    print(f"wrote {out_dir / 'summary.json'}")


def main():
    load_dotenv()
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--mode", choices=("non-thinking", "thinking"), default="non-thinking")
    ap.add_argument("--effort", type=float, default=None, help="Default 0.0 (non-thinking) / 0.3 (thinking)")
    ap.add_argument("--init-state", default=None, help="Tinker state path (tinker://.../weights/...) to initialize from")
    ap.add_argument("--rank", type=int, default=32)
    ap.add_argument("--train", default=str(DATA_DIR / "train_rl.jsonl"))
    ap.add_argument("--val", default=str(DATA_DIR / "val_rl.jsonl"))
    ap.add_argument("--steps", type=int, default=40)
    ap.add_argument("--batch-size", type=int, default=32)
    ap.add_argument("--group-size", type=int, default=8)
    ap.add_argument("--lr", type=float, default=5e-5)
    ap.add_argument("--enum-beta", type=float, default=1.0, help="F_beta for enumerate reward (1.0=F1, 2.0=F2 recall-weighted)")
    ap.add_argument("--temperature", type=float, default=1.0)
    ap.add_argument("--max-tokens", type=int, default=None, help="Default 256 (non-thinking) / 8192 (thinking)")
    ap.add_argument("--eval-max-tokens", type=int, default=None, help="Default 1024 (non-thinking) / 16384 (thinking)")
    ap.add_argument("--eval-every", type=int, default=10)
    ap.add_argument("--no-save-state", action="store_true", help="Skip saving full optimizer state checkpoints (saves storage for large MoE models)")
    ap.add_argument("--concurrency", type=int, default=16)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--run-name", default="nl2tl_grpo_nonthink")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    if args.effort is None:
        args.effort = 0.0 if args.mode == "non-thinking" else 0.3
    if args.max_tokens is None:
        args.max_tokens = 256 if args.mode == "non-thinking" else 8192
    if args.eval_max_tokens is None:
        args.eval_max_tokens = 1024 if args.mode == "non-thinking" else 16384
    asyncio.run(run_grpo(args))


if __name__ == "__main__":
    sys.exit(main())
