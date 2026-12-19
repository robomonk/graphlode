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
    score_company_brain_episode,
    score_rollout,
)
from scripts.training.sft_masking import tokenize_per_user_turn_segments  # noqa: E402


def validate_grpo_wave_config(
    grpo_epochs: int,
    unsafe_allow_multi_epoch: bool = False,
    max_mean_kl: float = 0.05,
    max_step_kl: float = 0.25,
) -> None:
    """Enforce strictly 1-epoch on-policy GRPO discipline and finite positive KL ceilings."""
    if grpo_epochs < 1:
        raise ValueError(f"grpo_epochs must be >= 1, got {grpo_epochs}")
    if grpo_epochs != 1 and not unsafe_allow_multi_epoch:
        raise ValueError(
            f"Multi-epoch GRPO (grpo_epochs={grpo_epochs}) risks off-policy collapse; "
            "set --unsafe-allow-multi-epoch explicitly to override."
        )
    if not math.isfinite(max_mean_kl) or max_mean_kl <= 0.0:
        raise ValueError(f"max_mean_kl must be finite and > 0, got {max_mean_kl}")
    if not math.isfinite(max_step_kl) or max_step_kl <= 0.0:
        raise ValueError(f"max_step_kl must be finite and > 0, got {max_step_kl}")


def check_kl_circuit_breaker(
    step_kl: float,
    running_mean_kl: float,
    max_step_kl: float = 0.25,
    max_mean_kl: float = 0.05,
) -> str | None:
    """Return a trip reason if per-step or running-mean Schulman k3 KL breaches ceilings."""
    if not math.isfinite(step_kl):
        return f"non_finite_step_kl:{step_kl}"
    if not math.isfinite(running_mean_kl):
        return f"non_finite_running_mean_kl:{running_mean_kl}"
    if step_kl > max_step_kl:
        return f"step_kl_exceeded:{step_kl:.6f}>{max_step_kl:.6f}"
    if running_mean_kl > max_mean_kl:
        return f"running_mean_kl_exceeded:{running_mean_kl:.6f}>{max_mean_kl:.6f}"
    return None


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


def _unwrap_causal_lm(model: Any) -> Any:
    if hasattr(model, "base_model") and hasattr(model.base_model, "model"):
        return model.base_model.model
    return model


def _compute_assistant_token_logprobs(
    model_or_causal_lm: Any,
    input_ids: Any,
    attention_mask: Any,
    labels: Any,
    *,
    chunk_sz: int = 1024,
) -> Any:
    """Bit-exact float32 assistant-token log-probs with chunked lm_head (>10x lower VRAM)."""
    import torch  # type: ignore[import-not-found]

    shift_labels = labels[:, 1:]
    mask = shift_labels != -100
    if not mask.any():
        return torch.zeros(0, device=input_ids.device, dtype=torch.float32)

    causal_lm = _unwrap_causal_lm(model_or_causal_lm)
    sel_labels = shift_labels[mask]
    if hasattr(causal_lm, "model") and hasattr(causal_lm, "lm_head"):
        out = causal_lm.model(input_ids=input_ids, attention_mask=attention_mask, use_cache=False)
        sel_hidden = out.last_hidden_state[:, :-1, :][mask]
        parts = []
        for start in range(0, sel_hidden.shape[0], chunk_sz):
            h_chunk = sel_hidden[start : start + chunk_sz]
            l_chunk = sel_labels[start : start + chunk_sz]
            logits_chunk = causal_lm.lm_head(h_chunk).float()
            lp_chunk = torch.nn.functional.log_softmax(logits_chunk, dim=-1)
            parts.append(lp_chunk.gather(-1, l_chunk.unsqueeze(-1)).squeeze(-1))
        return torch.cat(parts, dim=0)

    out = model_or_causal_lm(input_ids=input_ids, attention_mask=attention_mask)
    logits_all = out.logits if hasattr(out, "logits") else out
    logits = logits_all[:, :-1, :][mask].float()
    log_probs = torch.nn.functional.log_softmax(logits, dim=-1)
    return log_probs.gather(-1, sel_labels.unsqueeze(-1)).squeeze(-1)


def compute_wave_logprobs_pair(
    peft_model: Any,
    input_ids: Any,
    attention_mask: Any,
    labels: Any,
) -> tuple[Any, Any]:
    """Compute exact `(lp_old, lp_ref)` separating Wave k-1 policy (`lp_old`) from frozen `pi_ref`.

    - `lp_ref`: computed with `peft_model.disable_adapter()` -> frozen `--base-model` (`pi_0` or
      merged Cold-Start SFT checkpoint `pi_cs` for DeepSeek-R1 Stage-3 post-SFT RLKD).
    - `lp_old`: computed with active LoRA enabled -> exact policy that generated the rollouts.
    """
    import torch

    was_training = bool(getattr(peft_model, "training", False))
    peft_model.eval()
    try:
        with torch.no_grad():
            with peft_model.disable_adapter():
                lp_ref = (
                    _compute_assistant_token_logprobs(peft_model, input_ids, attention_mask, labels)
                    .detach()
                    .cpu()
                )
            lp_old = (
                _compute_assistant_token_logprobs(peft_model, input_ids, attention_mask, labels)
                .detach()
                .cpu()
            )
    finally:
        if was_training:
            peft_model.train()
    return lp_old, lp_ref


def run_gpu_grpo(args: argparse.Namespace) -> None:
    """Run offline 1-epoch on-policy GRPO LoRA update with KL circuit breaker & chunked lm_head."""
    validate_grpo_wave_config(
        grpo_epochs=args.grpo_epochs,
        unsafe_allow_multi_epoch=getattr(args, "unsafe_allow_multi_epoch", False),
        max_mean_kl=getattr(args, "max_mean_kl", 0.05),
        max_step_kl=getattr(args, "max_step_kl", 0.25),
    )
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
        if args.domain == "company_brain":
            breakdowns: list[Any] = [score_company_brain_episode(ep) for ep in eps]
        else:
            breakdowns = [score_rollout(ep, domain=args.domain) for ep in eps]
        if args.require_outcome_contrast:
            n_pass = sum(1 for bd in breakdowns if bd.r_outcome >= 1.0 - 1e-6)
            if n_pass == 0 or n_pass == len(eps):
                skipped_no_outcome_contrast += 1
                continue
        rewards = [bd.total for bd in breakdowns]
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
        base_model = AutoModelForCausalLM.from_pretrained(
            args.base_model,
            device_map="auto",
            dtype=torch.bfloat16,
            attn_implementation="sdpa",
        )
        base_model.config.use_cache = False
        base_model.enable_input_require_grads()
        base_model.gradient_checkpointing_enable(
            gradient_checkpointing_kwargs={"use_reentrant": False}
        )
    else:
        bnb_cfg = BitsAndBytesConfig(
            load_in_4bit=True,
            bnb_4bit_quant_type="nf4",
            bnb_4bit_use_double_quant=True,
            bnb_4bit_compute_dtype=torch.bfloat16,
        )
        base_model = AutoModelForCausalLM.from_pretrained(
            args.base_model,
            quantization_config=bnb_cfg,
            device_map="auto",
            dtype=torch.bfloat16,
            attn_implementation="sdpa",
        )
        base_model.config.use_cache = False
        base_model = prepare_model_for_kbit_training(base_model, use_gradient_checkpointing=True)

    init_adapter = getattr(args, "init_adapter", "")
    if init_adapter:
        model = PeftModel.from_pretrained(base_model, init_adapter, is_trainable=True)
    else:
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
        model = get_peft_model(base_model, lora_cfg)
    optimizer = torch.optim.AdamW(
        [p for p in model.parameters() if p.requires_grad],
        lr=args.lr,
        weight_decay=0.01,
    )

    prepared: list[dict[str, Any]] = []
    init_lp_diffs: list[float] = []
    device = next(model.parameters()).device

    model.eval()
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
            lp_old, lp_ref = compute_wave_logprobs_pair(model, inp, att, lbl)
            if lp_ref.numel() == 0:
                continue
            init_lp_diffs.append(float((lp_old - lp_ref).abs().mean().item()))
            prepared.append(
                {
                    "input_ids": enc["input_ids"],
                    "attention_mask": enc["attention_mask"],
                    "labels": enc["labels"],
                    "advantage": sample["advantage"],
                    "seg_weight": seg_weight,
                    "lp_ref": lp_ref,
                    "lp_old": lp_old,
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
    max_step_kl = getattr(args, "max_step_kl", 0.25)
    max_mean_kl = getattr(args, "max_mean_kl", 0.05)

    model.train()
    optimizer.zero_grad()
    step_losses: list[float] = []
    step_kls: list[float] = []
    opt_step_kls: list[float] = []
    opt_steps_completed = 0
    kl_trip_reason: str | None = None
    rng = random.Random(args.seed)

    for _epoch in range(args.grpo_epochs):
        rng.shuffle(prepared)
        for chunk_start in range(0, len(prepared), args.grad_accum):
            chunk = prepared[chunk_start : chunk_start + args.grad_accum]
            optimizer.zero_grad()
            chunk_kls: list[float] = []
            chunk_losses: list[float] = []
            chunk_scale = float(len(chunk))

            for item in chunk:
                inp = torch.tensor([item["input_ids"]], dtype=torch.long, device=device)
                att = torch.tensor([item["attention_mask"]], dtype=torch.long, device=device)
                lbl = torch.tensor([item["labels"]], dtype=torch.long, device=device)
                lp_ref = item["lp_ref"].to(device)
                lp_old = item["lp_old"].to(device)
                adv = item["advantage"]
                sw = item["seg_weight"]

                lp_new = _compute_assistant_token_logprobs(model, inp, att, lbl)
                ratio = torch.exp(torch.clamp(lp_new - lp_old, -20.0, 20.0))
                clipped = torch.clamp(ratio, 1.0 - args.clip_eps, 1.0 + args.clip_eps)
                surr = torch.minimum(ratio * adv, clipped * adv).mean()
                log_r_ref = torch.clamp(lp_ref - lp_new, -20.0, 20.0)
                kl_k3 = (torch.exp(log_r_ref) - log_r_ref - 1.0).mean()
                raw_obj = (-surr + args.kl_beta * kl_k3) * sw

                kl_val = float(kl_k3.detach().item())
                loss_val = float(raw_obj.detach().item())
                if math.isfinite(kl_val):
                    step_kls.append(kl_val)
                micro_trip = check_kl_circuit_breaker(
                    step_kl=kl_val,
                    running_mean_kl=0.0,
                    max_step_kl=max_step_kl,
                    max_mean_kl=max_mean_kl,
                )
                if micro_trip is not None or not math.isfinite(loss_val):
                    kl_trip_reason = micro_trip or f"non_finite_loss:{loss_val}"
                    optimizer.zero_grad()
                    break

                (raw_obj / chunk_scale).backward()
                chunk_kls.append(kl_val)
                chunk_losses.append(loss_val)

            if kl_trip_reason is not None:
                break

            opt_step_kl = sum(chunk_kls) / max(1, len(chunk_kls))
            step_losses.extend(chunk_losses)
            opt_step_kls.append(opt_step_kl)
            running_mean_kl = sum(opt_step_kls) / len(opt_step_kls)

            kl_trip_reason = check_kl_circuit_breaker(
                step_kl=opt_step_kl,
                running_mean_kl=running_mean_kl,
                max_step_kl=max_step_kl,
                max_mean_kl=max_mean_kl,
            )
            if kl_trip_reason is not None:
                optimizer.zero_grad()
                break

            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            optimizer.step()
            scheduler.step()
            optimizer.zero_grad()
            opt_steps_completed += 1
            if (
                opt_steps_completed == 1
                or opt_steps_completed % 10 == 0
                or opt_steps_completed == total_opt_steps
            ):
                mean_l = sum(chunk_losses) / max(1, len(chunk_losses))
                print(
                    f"[grpo] opt_step={opt_steps_completed}/{total_opt_steps} "
                    f"step_kl={opt_step_kl:.5f} mean_kl={running_mean_kl:.5f} "
                    f"loss={mean_l:.5f} elapsed={time.perf_counter() - t0:.1f}s",
                    flush=True,
                )
        if kl_trip_reason is not None:
            break

    adapter_out = Path(args.adapter_out)
    adapter_out.mkdir(parents=True, exist_ok=True)
    saved_adapter = False
    saved_merged = False
    if kl_trip_reason is None:
        model.save_pretrained(str(adapter_out))
        tokenizer.save_pretrained(str(adapter_out))
        saved_adapter = True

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
            saved_merged = True

    meta = {
        "base_model": args.base_model,
        "init_adapter": init_adapter or None,
        "domain": args.domain,
        "active_samples": len(prepared),
        "skipped_zero_var_groups": skipped_zero_var,
        "skipped_no_outcome_contrast": skipped_no_outcome_contrast,
        "kl_beta": args.kl_beta,
        "clip_eps": args.clip_eps,
        "lora_r": args.lora_r,
        "lr": args.lr,
        "opt_steps_completed": opt_steps_completed,
        "mean_loss": round(sum(step_losses) / max(1, len(step_losses)), 6),
        "mean_kl_k3": round(sum(step_kls) / max(1, len(step_kls)), 6),
        "max_observed_step_kl": round(max(step_kls) if step_kls else 0.0, 6),
        "init_lp_old_vs_ref_l1": round(sum(init_lp_diffs) / max(1, len(init_lp_diffs)), 6),
        "kl_circuit_breaker_tripped": kl_trip_reason is not None,
        "kl_trip_reason": kl_trip_reason,
        "saved_adapter": saved_adapter,
        "saved_merged": saved_merged,
        "wall_sec": round(time.perf_counter() - t0, 1),
    }
    (adapter_out / "grpo_meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    print("GRPO COMPLETE:", json.dumps(meta, indent=2), flush=True)
    if kl_trip_reason is not None:
        raise RuntimeError(f"GRPO KL circuit breaker tripped: {kl_trip_reason}")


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
    ap.add_argument("--unsafe-allow-multi-epoch", action="store_true")
    ap.add_argument("--init-adapter", default="")
    ap.add_argument("--max-mean-kl", type=float, default=0.05)
    ap.add_argument("--max-step-kl", type=float, default=0.25)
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
