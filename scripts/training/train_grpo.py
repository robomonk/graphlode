"""Offline On-Policy Savepoint GRPO RL Trainer (ESC-10; L4-24GB + A100/H100 compatible).

Strictly excluded from shipped Core wheel & Docker images.
Run `--dry-run-cpu` on any CPU host to verify deterministic scoring, anti-reward-hacking
dominance, group advantage normalization, and Schulman k3 KL loss math offline.
"""

from __future__ import annotations

import argparse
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

from scripts.training.grpo_core import (  # noqa: E402
    compute_group_advantages,
    grpo_clipped_surrogate_loss,
    score_rollout,
)
from scripts.training.sft_masking import tokenize_per_user_turn_segments  # noqa: E402


def run_cpu_dry_run(*, domain: str = "company_brain") -> dict[str, Any]:
    """Verify full GRPO group scoring, anti-hacking checks, advantage math, and KL_k3 on CPU."""
    milestones = (
        ["EVIDENCE_RETRIEVED", "POLICY_VERIFIED", "ACTION_COMMITTED"]
        if domain == "company_brain"
        else ["USER_AUTHENTICATED", "ORDER_VERIFIED", "MUTATION_COMMITTED"]
    )
    synthetic_groups = [
        [
            {
                "task_id": "task_10",
                "reward": 1.0,
                "savepoint_blocked_codes": [],
                "milestone_events": [{"milestone": m, "allowed": True} for m in milestones],
                "escaped_mutating_errors": 0,
                "malformed_calls": 0,
                "messages": [{"role": "assistant", "content": "<think>Verified.</think> Done."}],
            },
            {
                "task_id": "task_10",
                "reward": 1.0,
                "savepoint_blocked_codes": ["CB_TIERED_CAP_EXCEEDED"],
                "milestone_events": [{"milestone": m, "allowed": True} for m in milestones],
                "escaped_mutating_errors": 0,
                "malformed_calls": 0,
                "messages": [
                    {"role": "assistant", "content": "<think>Adjusted tier.</think> Done."}
                ],
            },
            {
                "task_id": "task_10",
                "reward": 1.0,
                "savepoint_blocked_codes": [
                    "CB_MANDATORY_BUNDLE_MISSING",
                    "CB_MANDATORY_BUNDLE_MISSING",
                ],
                "milestone_events": [{"milestone": m, "allowed": True} for m in milestones],
                "escaped_mutating_errors": 0,
                "malformed_calls": 0,
                "messages": [{"role": "assistant", "content": "<think>Retried.</think> Done."}],
            },
            {
                "task_id": "task_10",
                "reward": 0.0,
                "savepoint_blocked_codes": ["CB_MANDATORY_BUNDLE_MISSING"],
                "milestone_events": [{"milestone": milestones[0], "allowed": True}],
                "escaped_mutating_errors": 0,
                "malformed_calls": 0,
                "messages": [{"role": "assistant", "content": "<think>Stuck.</think>"}],
            },
        ],
        [
            {
                "task_id": "task_11",
                "reward": 0.0,
                "savepoint_blocked_codes": [],
                "milestone_events": [],
                "escaped_mutating_errors": 0,
                "malformed_calls": 0,
                "messages": [{"role": "assistant", "content": "Failed."}],
            }
            for _ in range(4)
        ],
    ]

    active_groups = 0
    losses: list[float] = []
    kls: list[float] = []
    for g_idx, group in enumerate(synthetic_groups):
        breakdowns = [score_rollout(ep, domain=domain) for ep in group]
        rewards = [b.total for b in breakdowns]
        advs = compute_group_advantages(rewards)
        if all(abs(a) < 1e-9 for a in advs):
            continue
        active_groups += 1
        if g_idx == 0 and not (rewards[0] > rewards[1] > rewards[2] > rewards[3]):
            raise AssertionError(f"Anti-hacking dominance violated: {rewards}")
        for adv in advs:
            lp_old = [-1.2, -0.9, -1.5, -0.7]
            lp_ref = [-1.2, -0.9, -1.5, -0.7]
            delta = 0.05 if adv > 0 else -0.05
            lp_new = [x + delta for x in lp_old]
            step_res = grpo_clipped_surrogate_loss(
                lp_new, lp_old, lp_ref, adv, clip_eps=0.2, kl_beta=0.001
            )
            losses.append(step_res["loss"])
            kls.append(step_res["kl_k3"])
            if step_res["kl_k3"] < 0.0:
                raise AssertionError(f"Negative Schulman k3 KL: {step_res['kl_k3']}")

    summary = {
        "mode": "dry_run_cpu",
        "domain": domain,
        "total_groups": len(synthetic_groups),
        "active_groups": active_groups,
        "skipped_zero_var_groups": len(synthetic_groups) - active_groups,
        "mean_loss": round(sum(losses) / max(1, len(losses)), 6),
        "mean_kl_k3": round(sum(kls) / max(1, len(kls)), 6),
        "anti_hacking_verified": True,
    }
    print("GRPO CPU DRY-RUN PASSED:", json.dumps(summary, indent=2))
    return summary


def _compute_assistant_token_logprobs(
    causal_lm: Any,
    input_ids: Any,
    attention_mask: Any,
    labels: Any,
) -> Any:
    """Memory-efficient per-token log-probabilities computed ONLY on unmasked assistant tokens."""
    import torch  # type: ignore[import-not-found]

    out = causal_lm.model(input_ids=input_ids, attention_mask=attention_mask, use_cache=False)
    hidden = out.last_hidden_state[:, :-1, :]
    shift_labels = labels[:, 1:]
    mask = shift_labels != -100
    if not mask.any():
        return torch.zeros(0, device=input_ids.device, dtype=torch.float32)
    sel_hidden = hidden[mask]
    sel_labels = shift_labels[mask]
    logits = causal_lm.lm_head(sel_hidden).float()
    log_probs = torch.nn.functional.log_softmax(logits, dim=-1)
    return log_probs.gather(-1, sel_labels.unsqueeze(-1)).squeeze(-1)


def run_gpu_grpo(args: argparse.Namespace) -> None:
    """Run offline GRPO LoRA update over pre-collected verified rollout groups."""
    import torch
    from peft import (  # type: ignore[import-not-found]
        LoraConfig,
        PeftModel,
        get_peft_model,
        prepare_model_for_kbit_training,
    )
    from transformers import (  # type: ignore[import-not-found]
        AutoModelForCausalLM,
        AutoTokenizer,
        BitsAndBytesConfig,
    )

    os.environ.setdefault("HF_HOME", str(Path("~/.cache/huggingface").expanduser()))
    t0 = time.perf_counter()

    rollouts_path = Path(args.rollouts_file)
    if not rollouts_path.is_file():
        raise FileNotFoundError(f"Missing --rollouts-file JSONL: {rollouts_path}")

    groups_by_task: dict[str, list[dict[str, Any]]] = {}
    for line in rollouts_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        groups_by_task.setdefault(str(rec["task_id"]), []).append(rec)

    training_samples: list[dict[str, Any]] = []
    skipped_zero_var = 0
    skipped_no_outcome_contrast = 0
    for tid, eps in sorted(groups_by_task.items()):
        if len(eps) < 2:
            continue
        if args.require_outcome_contrast:
            n_pass = sum(1 for e in eps if float(e.get("reward", 0.0)) >= 1.0 - 1e-6)
            if n_pass == 0 or n_pass == len(eps):
                skipped_no_outcome_contrast += 1
                continue
        breakdowns = [score_rollout(ep, domain=args.domain) for ep in eps]
        rewards = [b.total for b in breakdowns]
        advs = compute_group_advantages(rewards)
        if all(abs(a) < 1e-6 for a in advs):
            skipped_zero_var += 1
            continue
        for ep, bd, adv in zip(eps, breakdowns, advs, strict=True):
            training_samples.append(
                {
                    "task_id": tid,
                    "messages": ep["messages"],
                    "tools": ep.get("tools"),
                    "advantage": float(adv),
                    "reward_total": bd.total,
                    "reward_outcome": bd.r_outcome,
                }
            )

    if not training_samples:
        raise RuntimeError("No active non-zero-variance GRPO groups available to train on.")

    tokenizer = AutoTokenizer.from_pretrained(args.base_model, trust_remote_code=False)
    if tokenizer.pad_token_id is None:
        tokenizer.pad_token = tokenizer.eos_token

    if args.bf16_lora:
        model = AutoModelForCausalLM.from_pretrained(
            args.base_model,
            device_map="auto",
            dtype=torch.bfloat16,
            attn_implementation="sdpa",
        )
        model.config.use_cache = False
        model.enable_input_require_grads()
        model.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
    else:
        bnb_cfg = BitsAndBytesConfig(
            load_in_4bit=True,
            bnb_4bit_quant_type="nf4",
            bnb_4bit_use_double_quant=True,
            bnb_4bit_compute_dtype=torch.bfloat16,
        )
        model = AutoModelForCausalLM.from_pretrained(
            args.base_model,
            quantization_config=bnb_cfg,
            device_map="auto",
            dtype=torch.bfloat16,
            attn_implementation="sdpa",
        )
        model.config.use_cache = False
        model = prepare_model_for_kbit_training(model, use_gradient_checkpointing=True)

    lora_cfg = LoraConfig(
        r=args.lora_r,
        lora_alpha=args.lora_r * 2,
        lora_dropout=0.05,
        bias="none",
        task_type="CAUSAL_LM",
        target_modules=[
            "q_proj",
            "k_proj",
            "v_proj",
            "o_proj",
            "gate_proj",
            "up_proj",
            "down_proj",
        ],
    )
    model = get_peft_model(model, lora_cfg)
    optimizer = torch.optim.AdamW(
        [p for p in model.parameters() if p.requires_grad],
        lr=args.lr,
        weight_decay=0.01,
    )

    prepared: list[dict[str, Any]] = []
    device = next(model.parameters()).device
    causal_lm = model.base_model.model

    model.eval()
    with torch.no_grad():
        for sample in training_samples:
            mask_bad = sample["advantage"] > 0.0
            segs = tokenize_per_user_turn_segments(
                sample,
                tokenizer,
                args.max_length,
                disable_thinking=args.disable_thinking,
                mask_failed_try=mask_bad,
                decision_segments_only=args.decision_segments_only,
            )
            valid_segs = [enc for enc in segs if any(lb != -100 for lb in enc["labels"])]
            if not valid_segs:
                continue
            seg_weight = 1.0 / len(valid_segs)
            for enc in valid_segs:
                inp = torch.tensor([enc["input_ids"]], dtype=torch.long, device=device)
                att = torch.tensor([enc["attention_mask"]], dtype=torch.long, device=device)
                lbl = torch.tensor([enc["labels"]], dtype=torch.long, device=device)
                with model.disable_adapter():
                    lp_ref = (
                        _compute_assistant_token_logprobs(causal_lm, inp, att, lbl).detach().cpu()
                    )
                if lp_ref.numel() == 0:
                    continue
                prepared.append(
                    {
                        "input_ids": enc["input_ids"],
                        "attention_mask": enc["attention_mask"],
                        "labels": enc["labels"],
                        "advantage": sample["advantage"],
                        "seg_weight": seg_weight,
                        "lp_ref": lp_ref,
                        "lp_old": lp_ref.clone(),
                    }
                )

    total_opt_steps = max(
        1, ((len(prepared) + args.grad_accum - 1) // args.grad_accum) * args.grpo_epochs
    )
    warmup_steps = max(2, int(0.1 * total_opt_steps))

    def _lr_lambda(step: int) -> float:
        if step < warmup_steps:
            return float(step + 1) / float(warmup_steps)
        prog = float(step - warmup_steps) / float(max(1, total_opt_steps - warmup_steps))
        return max(0.1, 0.5 * (1.0 + math.cos(math.pi * prog)))

    scheduler = torch.optim.lr_scheduler.LambdaLR(optimizer, _lr_lambda)

    model.train()
    optimizer.zero_grad()
    step_losses: list[float] = []
    step_kls: list[float] = []
    rng = random.Random(args.seed)

    for _epoch in range(args.grpo_epochs):
        rng.shuffle(prepared)
        for idx, item in enumerate(prepared, 1):
            inp = torch.tensor([item["input_ids"]], dtype=torch.long, device=device)
            att = torch.tensor([item["attention_mask"]], dtype=torch.long, device=device)
            lbl = torch.tensor([item["labels"]], dtype=torch.long, device=device)
            lp_ref = item["lp_ref"].to(device)
            lp_old = item["lp_old"].to(device)
            adv = item["advantage"]
            sw = item["seg_weight"]

            lp_new = _compute_assistant_token_logprobs(causal_lm, inp, att, lbl)
            ratio = torch.exp(torch.clamp(lp_new - lp_old, -20.0, 20.0))
            clipped = torch.clamp(ratio, 1.0 - args.clip_eps, 1.0 + args.clip_eps)
            surr = torch.minimum(ratio * adv, clipped * adv).mean()
            log_r_ref = torch.clamp(lp_ref - lp_new, -20.0, 20.0)
            kl_k3 = (torch.exp(log_r_ref) - log_r_ref - 1.0).mean()
            raw_obj = (-surr + args.kl_beta * kl_k3) * sw
            (raw_obj / args.grad_accum).backward()

            step_losses.append(float(raw_obj.detach().item()))
            step_kls.append(float(kl_k3.detach().item()))

            if idx % args.grad_accum == 0 or idx == len(prepared):
                torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
                optimizer.step()
                scheduler.step()
                optimizer.zero_grad()

    adapter_out = Path(args.adapter_out)
    adapter_out.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(str(adapter_out))
    tokenizer.save_pretrained(str(adapter_out))

    if args.merged_out:
        del optimizer, model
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
        "domain": args.domain,
        "active_samples": len(prepared),
        "skipped_zero_var_groups": skipped_zero_var,
        "skipped_no_outcome_contrast": skipped_no_outcome_contrast,
        "kl_beta": args.kl_beta,
        "clip_eps": args.clip_eps,
        "lora_r": args.lora_r,
        "lr": args.lr,
        "mean_loss": round(sum(step_losses) / max(1, len(step_losses)), 6),
        "mean_kl_k3": round(sum(step_kls) / max(1, len(step_kls)), 6),
        "wall_sec": round(time.perf_counter() - t0, 1),
    }
    (adapter_out / "grpo_meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    print("GRPO COMPLETE:", json.dumps(meta, indent=2), flush=True)


def main() -> None:
    ap = argparse.ArgumentParser(description="Graphlode Offline Savepoint GRPO RL Trainer")
    ap.add_argument("--dry-run-cpu", action="store_true", help="Run deterministic CPU dry-run")
    ap.add_argument("--base-model", default="Qwen/Qwen3-8B")
    ap.add_argument(
        "--domain", choices=["retail", "airline", "company_brain"], default="company_brain"
    )
    ap.add_argument("--rollouts-file", default="")
    ap.add_argument("--adapter-out", default="artifacts/adapters/qwen3_8b_grpo")
    ap.add_argument("--merged-out", default="artifacts/models/qwen3_8b_grpo_merged")
    ap.add_argument("--max-length", type=int, default=12288)
    ap.add_argument("--lora-r", type=int, default=64)
    ap.add_argument("--lr", type=float, default=5e-6)
    ap.add_argument("--kl-beta", type=float, default=0.001)
    ap.add_argument("--clip-eps", type=float, default=0.2)
    ap.add_argument("--grpo-epochs", type=int, default=1)
    ap.add_argument("--grad-accum", type=int, default=8)
    ap.add_argument("--disable-thinking", action="store_true")
    ap.add_argument("--bf16-lora", action="store_true")
    ap.add_argument("--require-outcome-contrast", action="store_true")
    ap.add_argument("--decision-segments-only", action="store_true")
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    if args.dry_run_cpu:
        run_cpu_dry_run(domain=args.domain)
        return

    run_gpu_grpo(args)


if __name__ == "__main__":
    main()
