"""Non-thinking LoRA SFT on Tinker for Inkling-2-Mini using finetune/data/train_sft.jsonl.

Trains with TmlV0Renderer at effort=0.0 (direct JSON assistant responses, no thinking block),
tracks train and val_sft.jsonl NLL each epoch, saves sampler weights every epoch, and saves
training state for the best val-NLL epoch.

    PYTHONPATH=. /opt/miniconda3/envs/ltl/bin/python finetune/sft_tinker.py \\
        --out finetune/runs/sft_nonthink_r32_e3
"""

import argparse
import json
import math
import random
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
import tinker
from tinker_cookbook.supervised.common import compute_mean_nll, datum_from_model_input_weights

from finetune.tinker_util import build_supervised_example, get_lr_for_model, load_renderer

DEFAULT_MODEL = "thinkingmachines/Inkling-2-Mini:peft:65536:free"
DATA_DIR = Path(__file__).resolve().parent / "data"


def load_datums(path, renderer, effort):
    rows = [json.loads(l) for l in Path(path).read_text().splitlines() if l.strip()]
    datums = []
    for row in rows:
        mi, weights = build_supervised_example(renderer, row["messages"], effort=effort)
        datums.append(datum_from_model_input_weights(mi, weights))
    return datums


def eval_nll(training_client, val_datums, batch_size):
    logprobs_all, weights_all = [], []
    for i in range(0, len(val_datums), batch_size):
        batch = val_datums[i : i + batch_size]
        out = training_client.forward(batch, loss_fn="cross_entropy").result()
        for d, lo in zip(batch, out.loss_fn_outputs, strict=True):
            logprobs_all.append(lo["logprobs"])
            weights_all.append(d.loss_fn_inputs["weights"])
    return compute_mean_nll(logprobs_all, weights_all)


def lr_at(step, total_steps, peak_lr, warmup_frac=0.05, min_ratio=0.1):
    warmup = max(1, int(total_steps * warmup_frac))
    if step < warmup:
        return peak_lr * (step + 1) / warmup
    prog = (step - warmup) / max(1, total_steps - warmup)
    cosine = 0.5 * (1.0 + math.cos(math.pi * min(1.0, prog)))
    return peak_lr * (min_ratio + (1.0 - min_ratio) * cosine)


def main():
    load_dotenv()
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--train", default=str(DATA_DIR / "train_sft.jsonl"))
    ap.add_argument("--val", default=str(DATA_DIR / "val_sft.jsonl"))
    ap.add_argument("--rank", type=int, default=32)
    ap.add_argument("--lr", type=float, default=None, help="Peak LR (default: tinker_cookbook get_lr)")
    ap.add_argument("--batch-size", type=int, default=32)
    ap.add_argument("--epochs", type=int, default=3)
    ap.add_argument("--effort", type=float, default=0.0)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--run-name", default="nl2tl_sft_nonthink")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    log_path = out_dir / "train_log.jsonl"

    peak_lr = args.lr if args.lr is not None else get_lr_for_model(args.model)
    tok, rname, renderer, _ = load_renderer(args.model, mode="non-thinking")

    print(f"Building datums (renderer={rname}, effort={args.effort})...", flush=True)
    train_datums = load_datums(args.train, renderer, args.effort)
    val_datums = load_datums(args.val, renderer, args.effort)
    steps_per_epoch = math.ceil(len(train_datums) / args.batch_size)
    total_steps = steps_per_epoch * args.epochs
    print(f"train={len(train_datums)}, val={len(val_datums)}, rank={args.rank}, "
          f"peak_lr={peak_lr:.6g}, batch_size={args.batch_size}, epochs={args.epochs}, total_steps={total_steps}",
          flush=True)

    sc = tinker.ServiceClient()
    tc = sc.create_lora_training_client(base_model=args.model, rank=args.rank, seed=args.seed).result()
    console_url = tc.get_console_url() if hasattr(tc, "get_console_url") else None
    if console_url:
        print(f"Tinker console: {console_url}", flush=True)

    t0 = time.time()
    val_nll_0 = eval_nll(tc, val_datums, args.batch_size)
    print(f"[epoch 0 / step 0] val_nll={val_nll_0:.4f} ({time.time() - t0:.1f}s)", flush=True)
    with open(log_path, "w") as f:
        f.write(json.dumps({"epoch": 0, "step": 0, "val_nll": round(val_nll_0, 6)}) + "\n")

    rng = random.Random(args.seed)
    step = 0
    best = {"val_nll": float("inf"), "epoch": 0, "sampler_path": None, "state_path": None}
    checkpoints = []

    for epoch in range(1, args.epochs + 1):
        order = list(range(len(train_datums)))
        rng.shuffle(order)
        ep_losses = []
        for i in range(0, len(order), args.batch_size):
            batch = [train_datums[j] for j in order[i : i + args.batch_size]]
            lr = lr_at(step, total_steps, peak_lr)
            # Pipeline forward_backward + optim_step on the same clock cycle.
            fb_fut = tc.forward_backward(batch, loss_fn="cross_entropy")
            opt_fut = tc.optim_step(tinker.AdamParams(learning_rate=lr, beta1=0.9, beta2=0.95, eps=1e-8))
            fb_out = fb_fut.result()
            opt_fut.result()
            batch_nll = compute_mean_nll(
                [lo["logprobs"] for lo in fb_out.loss_fn_outputs],
                [d.loss_fn_inputs["weights"] for d in batch],
            )
            ep_losses.append(batch_nll)
            step += 1
            with open(log_path, "a") as f:
                f.write(json.dumps({"epoch": epoch, "step": step, "lr": round(lr, 8), "train_nll": round(batch_nll, 6)}) + "\n")
            if step % 10 == 0 or step == total_steps:
                print(f"  step {step:3d}/{total_steps} (ep {epoch}) lr={lr:.2e} train_nll={batch_nll:.4f} ({time.time() - t0:.1f}s)", flush=True)

        val_nll = eval_nll(tc, val_datums, args.batch_size)
        mean_train_nll = sum(ep_losses) / len(ep_losses)
        sampler_path = tc.save_weights_for_sampler(name=f"{args.run_name}_ep{epoch}").result().path
        rec = {
            "epoch": epoch,
            "step": step,
            "mean_train_nll": round(mean_train_nll, 6),
            "val_nll": round(val_nll, 6),
            "sampler_path": sampler_path,
        }
        if val_nll < best["val_nll"]:
            state_path = tc.save_state(name=f"{args.run_name}_best_ep{epoch}").result().path
            rec["state_path"] = state_path
            best = {"val_nll": val_nll, "epoch": epoch, "sampler_path": sampler_path, "state_path": state_path}
        checkpoints.append(rec)
        with open(log_path, "a") as f:
            f.write(json.dumps(rec) + "\n")
        print(f"[epoch {epoch} / step {step}] train_nll={mean_train_nll:.4f} val_nll={val_nll:.4f} "
              f"sampler={sampler_path} ({time.time() - t0:.1f}s)", flush=True)

    summary = {
        "model": args.model,
        "run_name": args.run_name,
        "rank": args.rank,
        "peak_lr": peak_lr,
        "batch_size": args.batch_size,
        "epochs": args.epochs,
        "effort": args.effort,
        "seed": args.seed,
        "console_url": console_url,
        "val_nll_step0": round(val_nll_0, 6),
        "checkpoints": checkpoints,
        "best": best,
        "elapsed_sec": round(time.time() - t0, 1),
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False))
    print(f"\nBest epoch: {best['epoch']} (val_nll={best['val_nll']:.4f}) -> {best['sampler_path']}")
    print(f"wrote {out_dir / 'summary.json'}")


if __name__ == "__main__":
    sys.exit(main())
