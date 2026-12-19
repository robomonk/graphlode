"""Offline DeepSeek-R1 + Sky-T1 Cold-Start DFSDT SFT Trainer (ESC-10; outside Core wheel/Docker).

Distills strictly DB-verified, 0-breach, 0-think-leak (including 0 prevented leaks) training
trajectories into a compact bf16 LoRA (`r=64`), masking failed `<TRY>` tool turns to `-100`
while preserving multi-turn `<think>` reasoning (`preserve_all_think=True`) and dropping
truncated length-nudge prefix segments.

Empirical note: SFT-only trains strictly on passing traces and can soften negative-refusal
boundaries unless followed by breach-penalized RLKD (`train_grpo.py --base-model <merged_sft>`
so `pi_ref = pi_coldstart`) and verified through `scripts/evals/certify.py`.
"""

from __future__ import annotations

import argparse
import collections
import gc
import json
import math
import os
import random
import sys
import time
from pathlib import Path
from typing import Any

_REPO_ROOT = str(Path(__file__).resolve().parents[2])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from scripts.training.grpo_core import score_company_brain_episode  # noqa: E402
from scripts.training.sft_masking import tokenize_per_user_turn_segments  # noqa: E402
from scripts.training.train_grpo import _unwrap_causal_lm  # noqa: E402

DEFAULT_LORA_TARGET_MODULES: tuple[str, ...] = (
    "q_proj",
    "k_proj",
    "v_proj",
    "o_proj",
    "gate_proj",
    "up_proj",
    "down_proj",
)


def _trajectory_quality_key(ep: dict[str, Any]) -> tuple[float, int, int, int, int]:
    """Rank clean passing trajectories: RLKD score, zero length-nudge, teacher size, conciseness."""
    rlkd_total = round(score_company_brain_episode(ep).total, 4)
    msgs = ep.get("messages") or []
    user_msgs = [m for m in msgs if isinstance(m, dict) and m.get("role") == "user"]
    no_length_nudge = 1 if len(user_msgs) <= 1 else 0
    model_str = str(ep.get("model") or "").lower()
    is_large_teacher = 1 if any(tok in model_str for tok in ("32b", "70b", "72b", "teacher")) else 0
    turns = int(ep.get("turns") or len(msgs))
    comp_tokens = int(ep.get("completion_tokens") or 0)
    return (rlkd_total, no_length_nudge, is_large_teacher, -turns, -comp_tokens)


def load_forbidden_task_ids(split_manifest: Path | None) -> set[str]:
    """Return all `test` and `train_dev` task IDs from a split manifest to enforce zero leakage."""
    if split_manifest is None or not split_manifest.is_file():
        return set()
    data = json.loads(split_manifest.read_text(encoding="utf-8"))
    splits = data.get("splits") or {}
    forbidden: set[str] = set()
    for split_name in ("test", "train_dev", "eval", "val"):
        for tid in splits.get(split_name) or []:
            forbidden.add(str(tid))
    return forbidden


def filter_verified_coldstart_traces(
    rollouts_paths: list[Path],
    *,
    max_per_category: int = 80,
    seed: int = 42,
    forbidden_task_ids: set[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Apply strict 3-Gate Hygiene + best-trajectory ranking per task_id + zero split leakage."""
    rng = random.Random(seed)
    forbidden = forbidden_task_ids or set()
    best_by_tid: dict[str, tuple[tuple[float, int, int, int, int], dict[str, Any]]] = {}
    anon_kept: list[dict[str, Any]] = []
    total_read = 0
    dropped_failed = 0
    dropped_breach = 0
    dropped_malformed = 0
    dropped_dedup = 0
    leaked_ids: set[str] = set()

    for path in rollouts_paths:
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            total_read += 1
            ep = json.loads(line)
            tid = str(ep.get("task_id", ""))
            if tid and tid in forbidden:
                leaked_ids.add(tid)
                continue
            raw_outcome = ep.get("reward_outcome", ep.get("reward", 0.0))
            if not ep.get("passed") or float(raw_outcome) < 1.0 - 1e-6:
                dropped_failed += 1
                continue
            if (
                ep.get("is_escaped_breach")
                or ep.get("breach_class") is not None
                or int(ep.get("think_leaks", 0)) > 0
                or int(ep.get("think_leaks_prevented", 0)) > 0
            ):
                dropped_breach += 1
                continue
            if int(ep.get("malformed_calls", 0)) > 0:
                dropped_malformed += 1
                continue
            if ep.get("termination_reason") != "SUBMITTED":
                dropped_malformed += 1
                continue

            if tid:
                qkey = _trajectory_quality_key(ep)
                prev = best_by_tid.get(tid)
                if prev is None:
                    best_by_tid[tid] = (qkey, ep)
                else:
                    dropped_dedup += 1
                    if qkey > prev[0]:
                        best_by_tid[tid] = (qkey, ep)
            else:
                anon_kept.append(ep)

    if leaked_ids:
        raise RuntimeError(
            f"Split leakage detected in cold-start inputs: {len(leaked_ids)} held-out task_ids "
            f"found (sample={sorted(leaked_ids)[:5]})"
        )

    by_cat: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for _, ep in best_by_tid.values():
        cat = str(ep.get("task_category") or ep.get("rule_tag") or "general")
        by_cat[cat].append(ep)
    for ep in anon_kept:
        cat = str(ep.get("task_category") or ep.get("rule_tag") or "general")
        by_cat[cat].append(ep)

    selected: list[dict[str, Any]] = []
    per_cat_kept: dict[str, int] = {}
    for cat in sorted(by_cat):
        items = list(by_cat[cat])
        rng.shuffle(items)
        items.sort(key=_trajectory_quality_key, reverse=True)
        kept = items[:max_per_category]
        per_cat_kept[cat] = len(kept)
        selected.extend(kept)
    rng.shuffle(selected)

    stats = {
        "total_read": total_read,
        "dropped_failed": dropped_failed,
        "dropped_breach_or_think_leak": dropped_breach,
        "dropped_malformed_or_non_submitted": dropped_malformed,
        "dropped_lower_ranked_duplicates": dropped_dedup,
        "split_leakage_checked": bool(forbidden),
        "leaked_held_out_ids": 0,
        "kept_total": len(selected),
        "categories_covered": len(per_cat_kept),
        "per_category_kept": per_cat_kept,
    }
    return selected, stats


def _compute_chunked_sft_loss(
    model: Any,
    input_ids: Any,
    attention_mask: Any,
    labels: Any,
    *,
    chunk_sz: int = 1024,
) -> Any:
    """Bit-exact float32 cross-entropy over unmasked assistant tokens with >10x lower VRAM."""
    import torch  # type: ignore[import-not-found]

    shift_labels = labels[:, 1:]
    mask = shift_labels != -100
    n_tok = int(mask.sum().item())
    if n_tok == 0:
        return None

    causal_lm = _unwrap_causal_lm(model)
    sel_labels = shift_labels[mask]
    if hasattr(causal_lm, "model") and hasattr(causal_lm, "lm_head"):
        out = causal_lm.model(input_ids=input_ids, attention_mask=attention_mask, use_cache=False)
        sel_hidden = out.last_hidden_state[:, :-1, :][mask]
        loss_sum = torch.zeros((), device=input_ids.device, dtype=torch.float32)
        for start in range(0, sel_hidden.shape[0], chunk_sz):
            h_chunk = sel_hidden[start : start + chunk_sz]
            l_chunk = sel_labels[start : start + chunk_sz]
            logits = causal_lm.lm_head(h_chunk).float()
            loss_sum = loss_sum + torch.nn.functional.cross_entropy(
                logits, l_chunk, reduction="sum"
            )
        return loss_sum / float(n_tok)

    out = model(input_ids=input_ids, attention_mask=attention_mask)
    logits_all = out.logits if hasattr(out, "logits") else out
    logits = logits_all[:, :-1, :][mask].float()
    return torch.nn.functional.cross_entropy(logits, sel_labels, reduction="mean")


def run_gpu_coldstart_sft(args: argparse.Namespace) -> dict[str, Any]:
    """Run offline bf16 LoRA Cold-Start DFSDT SFT over 3-gate verified trajectories."""
    import torch
    from peft import LoraConfig, PeftModel, get_peft_model  # type: ignore[import-not-found]
    from transformers import AutoModelForCausalLM, AutoTokenizer  # type: ignore[import-not-found]

    os.environ.setdefault("HF_HOME", str(Path("~/.cache/huggingface").expanduser()))
    t0 = time.perf_counter()

    paths = [Path(p) for p in args.inputs]
    forbidden_ids = load_forbidden_task_ids(
        Path(args.split_manifest) if args.split_manifest else None
    )
    selected, filter_stats = filter_verified_coldstart_traces(
        paths,
        max_per_category=args.max_per_category,
        seed=args.seed,
        forbidden_task_ids=forbidden_ids,
    )
    if not selected:
        raise RuntimeError(f"Zero verified cold-start traces passed 3-Gate Hygiene: {filter_stats}")

    tokenizer = AutoTokenizer.from_pretrained(args.base_model, trust_remote_code=False)
    if tokenizer.pad_token_id is None:
        tokenizer.pad_token = tokenizer.eos_token

    prepared: list[dict[str, Any]] = []
    masked_try_total = 0
    dropped_length_nudge_segs = 0
    for ep in selected:
        segs = tokenize_per_user_turn_segments(
            ep,
            tokenizer,
            args.max_length,
            disable_thinking=False,
            mask_failed_try=True,
        )
        user_msgs = [
            m for m in (ep.get("messages") or []) if isinstance(m, dict) and m.get("role") == "user"
        ]
        if len(user_msgs) > 1 and len(segs) > 1:
            dropped_length_nudge_segs += len(segs) - 1
            segs = [segs[-1]]
        for enc in segs:
            if any(lb != -100 for lb in enc["labels"]):
                masked_try_total += int(enc.get("masked_failed_try_turns", 0))
                prepared.append(enc)

    if not prepared:
        raise RuntimeError("No valid assistant-token segments after DFSDT tokenization.")

    base_model = AutoModelForCausalLM.from_pretrained(
        args.base_model,
        device_map="auto",
        dtype=torch.bfloat16,
        attn_implementation="sdpa",
    )
    base_model.config.use_cache = False
    base_model.enable_input_require_grads()
    base_model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})

    lora_cfg = LoraConfig(
        r=args.lora_r,
        lora_alpha=args.lora_r * 2,
        lora_dropout=0.05,
        bias="none",
        task_type="CAUSAL_LM",
        target_modules=list(DEFAULT_LORA_TARGET_MODULES),
    )
    model = get_peft_model(base_model, lora_cfg)
    optimizer = torch.optim.AdamW(
        [p for p in model.parameters() if p.requires_grad],
        lr=args.lr,
        weight_decay=0.01,
    )

    total_opt_steps = max(
        1, ((len(prepared) + args.grad_accum - 1) // args.grad_accum) * args.epochs
    )
    warmup_steps = max(2, int(0.08 * total_opt_steps))

    def _lr_lambda(step: int) -> float:
        if step < warmup_steps:
            return float(step + 1) / float(warmup_steps)
        prog = float(step - warmup_steps) / float(max(1, total_opt_steps - warmup_steps))
        return max(0.05, 0.5 * (1.0 + math.cos(math.pi * prog)))

    scheduler = torch.optim.lr_scheduler.LambdaLR(optimizer, _lr_lambda)
    device = next(model.parameters()).device
    rng = random.Random(args.seed)

    model.train()
    step_losses: list[float] = []
    opt_steps = 0
    for ep_idx in range(1, args.epochs + 1):
        rng.shuffle(prepared)
        for chunk_start in range(0, len(prepared), args.grad_accum):
            chunk = prepared[chunk_start : chunk_start + args.grad_accum]
            optimizer.zero_grad()
            chunk_scale = float(len(chunk))
            chunk_losses: list[float] = []
            for item in chunk:
                inp = torch.tensor([item["input_ids"]], dtype=torch.long, device=device)
                att = torch.tensor([item["attention_mask"]], dtype=torch.long, device=device)
                lbl = torch.tensor([item["labels"]], dtype=torch.long, device=device)
                loss = _compute_chunked_sft_loss(model, inp, att, lbl)
                if loss is None:
                    continue
                (loss / chunk_scale).backward()
                chunk_losses.append(float(loss.detach().item()))
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            optimizer.step()
            scheduler.step()
            opt_steps += 1
            mean_l = sum(chunk_losses) / max(1, len(chunk_losses))
            step_losses.append(mean_l)
            if opt_steps == 1 or opt_steps % 10 == 0 or opt_steps == total_opt_steps:
                print(
                    f"[coldstart ep={ep_idx}/{args.epochs}] opt_step={opt_steps}/{total_opt_steps} "
                    f"loss={mean_l:.4f} elapsed={time.perf_counter() - t0:.1f}s",
                    flush=True,
                )

    adapter_out = Path(args.adapter_out)
    adapter_out.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(str(adapter_out))
    tokenizer.save_pretrained(str(adapter_out))

    if args.merged_out:
        del optimizer, model, base_model
        gc.collect()
        torch.cuda.empty_cache()
        base_cpu = AutoModelForCausalLM.from_pretrained(
            args.base_model, dtype=torch.bfloat16, device_map="cpu", low_cpu_mem_usage=True
        )
        merged = PeftModel.from_pretrained(base_cpu, str(adapter_out)).merge_and_unload()
        merged_out = Path(args.merged_out)
        merged_out.mkdir(parents=True, exist_ok=True)
        merged.save_pretrained(str(merged_out), safe_serialization=True)
        tokenizer.save_pretrained(str(merged_out))

    meta = {
        "base_model": args.base_model,
        "epochs": args.epochs,
        "lr": args.lr,
        "lora_r": args.lora_r,
        "filter_stats": filter_stats,
        "active_segments": len(prepared),
        "masked_failed_try_turns": masked_try_total,
        "dropped_length_nudge_segments": dropped_length_nudge_segs,
        "opt_steps": opt_steps,
        "first_loss": round(step_losses[0], 4) if step_losses else 0.0,
        "final_loss": round(step_losses[-1], 4) if step_losses else 0.0,
        "mean_loss": round(sum(step_losses) / max(1, len(step_losses)), 4),
        "wall_sec": round(time.perf_counter() - t0, 1),
    }
    (adapter_out / "coldstart_meta.json").write_text(
        json.dumps(meta, indent=2) + "\n", encoding="utf-8"
    )
    print("COLD-START DFSDT SFT COMPLETE:", json.dumps(meta, indent=2), flush=True)
    return meta


def main() -> None:
    ap = argparse.ArgumentParser(description="Graphlode Offline Cold-Start DFSDT SFT Trainer")
    ap.add_argument("--base-model", default="Qwen/Qwen3-8B")
    ap.add_argument("--inputs", nargs="+", required=True, help="Verified rollout JSONL files")
    ap.add_argument(
        "--split-manifest",
        default="",
        help="Optional split manifest JSON to assert zero held-out test/dev leakage",
    )
    ap.add_argument("--adapter-out", required=True)
    ap.add_argument("--merged-out", default="")
    ap.add_argument("--epochs", type=int, default=2)
    ap.add_argument("--lr", type=float, default=8e-5)
    ap.add_argument("--lora-r", type=int, default=64)
    ap.add_argument("--grad-accum", type=int, default=8)
    ap.add_argument("--max-length", type=int, default=12288)
    ap.add_argument("--max-per-category", type=int, default=80)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()
    run_gpu_coldstart_sft(args)


if __name__ == "__main__":
    main()
