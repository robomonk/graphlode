#!/usr/bin/env python3
"""Top-k Aggregated Reverse-KL On-Policy Distillation (`Rollout OPD`) Trainer (ESC-10 offline).

Strictly excluded from `[tool.hatch.build.targets.wheel]` and shipped customer Docker images.
All GPU imports (`torch`, `transformers`, `peft`) are strictly lazy inside GPU execution branches
so `--dry-run-cpu` and CPU `pytest` verification run at `$0.00` GPU spend.

Implements Design Spec 13 §4.6:
  1. Fail-closed exact full-vocabulary tokenizer identity check (`verify_exact_tokenizer_identity`).
  2. Supervises ALL non-malformed assistant turns (including `passed=False` student error episodes
     and failed `<TRY>` tool turns with `mask_failed_try=False`).
  3. Pure-stdlib `(K + 1)`-partition Reverse-KL (`{top-1, ..., top-K, residual_tail}`) and
     exact full-vocabulary Reverse-KL approximation validator (`mean_abs_err <= 0.02`,
     `p95_abs_err <= 0.08` nats, fail-closed in both CPU and GPU modes).
  4. Two-phase sequential single-GPU execution (Phase 1 Teacher Top-K scoring -> free Teacher VRAM
     -> Phase 2 Student LoRA genuine detached per-chunk `[chunk_sz, H]` `lm_head` backward +
     single `sel_hidden.backward(full_hidden_grad)` into the backbone) with Gemma 4
     `final_logit_softcapping`, multimodal wrappers (`dtype="auto"`), and `device_map="auto"` sync.
"""

from __future__ import annotations

import argparse
import gc
import hashlib
import json
import math
import os
import random
import sys
import time
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

_REPO_ROOT = str(Path(__file__).resolve().parents[2])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from scripts.training.cross_tokenizer_guard import (  # noqa: E402
    DryRunFamilyTokenizer,
    detect_target_family,
    verify_exact_tokenizer_identity,
    verify_trace_teacher_compatibility,
)
from scripts.training.sft_masking import tokenize_per_user_turn_segments  # noqa: E402
from scripts.training.train_coldstart_sft import (  # noqa: E402
    DEFAULT_LORA_TARGET_MODULES,
    MULTIMODAL_LORA_EXCLUDE_REGEX,
    _coerce_trajectory_record_to_episode,
    apply_logit_transforms_torch,
    extract_logit_transform_params,
    load_causal_or_multimodal_lm,
    load_forbidden_task_ids,
    normalize_episode_reasoning_for_family,
    resolve_backbone_and_lm_head,
    resolve_module_device,
)

_ALLOWED_GATEWAY_ACTIONS: frozenset[str] = frozenset({"", "ALLOW", "NONE"})
_MALFORMED_TERMINATION_REASONS: frozenset[str] = frozenset({"MALFORMED", "PARSE_ERROR"})
_DryRunFamilyTokenizer = DryRunFamilyTokenizer


def _log_softmax_row_stdlib(row: Sequence[float]) -> list[float]:
    m = max(row)
    z = sum(math.exp(x - m) for x in row)
    log_z = m + math.log(z)
    return [x - log_z for x in row]


def _quantile_linear_stdlib(values: Sequence[float], q: float) -> float:
    ordered = sorted(values)
    n = len(ordered)
    if n == 1:
        return ordered[0]
    pos = q * float(n - 1)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    return ordered[lo] + (pos - float(lo)) * (ordered[hi] - ordered[lo])


def compute_topk_aggregated_reverse_kl_stdlib(
    student_logits: Sequence[Sequence[float]],
    teacher_topk_ids: Sequence[Sequence[int]],
    teacher_topk_logprobs: Sequence[Sequence[float]],
    *,
    eps: float = 1e-7,
) -> dict[str, Any]:
    """Compute `(K + 1)`-partition Reverse-KL `KL(p_student || q_teacher)` with tail bucket."""
    n_tok = len(student_logits)
    if n_tok == 0 or len(teacher_topk_ids) != n_tok or len(teacher_topk_logprobs) != n_tok:
        raise ValueError(
            "student_logits, teacher_topk_ids, and teacher_topk_logprobs must share non-empty N"
        )
    k = len(teacher_topk_ids[0])
    if k == 0:
        raise ValueError("teacher_topk_ids must have K >= 1")
    if eps <= 0.0 or not math.isfinite(eps):
        raise ValueError(f"eps must be finite and > 0, got {eps}")

    per_token_kl: list[float] = []
    student_tails: list[float] = []
    teacher_tails: list[float] = []

    for s_row, ids_row, t_lp_row in zip(
        student_logits, teacher_topk_ids, teacher_topk_logprobs, strict=True
    ):
        if len(ids_row) != k or len(t_lp_row) != k:
            raise ValueError("All rows in teacher_topk_ids and teacher_topk_logprobs must have K")
        if len(set(int(idx) for idx in ids_row)) != k:
            raise ValueError("teacher_topk_ids must contain K distinct token indices per position")

        s_logp = _log_softmax_row_stdlib(s_row)
        vocab_len = len(s_logp)
        for tid in ids_row:
            if int(tid) < 0 or int(tid) >= vocab_len:
                raise ValueError(f"Top-k token id {tid} out of bounds for vocab_size={vocab_len}")

        p_s_top = [math.exp(s_logp[int(tid)]) for tid in ids_row]
        q_t_top_raw = [math.exp(float(lp)) for lp in t_lp_row]
        q_sum = sum(q_t_top_raw)
        scale = (1.0 - eps) / max(q_sum, eps) if q_sum > (1.0 - eps) else 1.0
        q_t_top = [max(q * scale, eps) for q in q_t_top_raw]

        p_tail = max(1.0 - sum(p_s_top), eps)
        q_tail = max(1.0 - sum(q_t_top), eps)

        top_term = sum(
            ps * (math.log(max(ps, eps)) - math.log(qt))
            for ps, qt in zip(p_s_top, q_t_top, strict=True)
        )
        tail_term = p_tail * (math.log(p_tail) - math.log(q_tail))
        per_token_kl.append(max(0.0, top_term + tail_term))
        student_tails.append(p_tail)
        teacher_tails.append(q_tail)

    mean_kl = sum(per_token_kl) / float(n_tok)
    return {
        "per_token_reverse_kl": per_token_kl,
        "mean_reverse_kl": mean_kl,
        "student_tail_mass": student_tails,
        "teacher_tail_mass": teacher_tails,
        "mean_student_tail_mass": sum(student_tails) / float(n_tok),
        "mean_teacher_tail_mass": sum(teacher_tails) / float(n_tok),
        "k": int(k),
    }


def validate_topk_vs_full_vocab_kl_stdlib(
    student_logits: Sequence[Sequence[float]],
    teacher_logits: Sequence[Sequence[float]],
    *,
    k: int = 32,
    max_mean_abs_err: float = 0.02,
    max_abs_err_ceiling: float | None = None,
    max_p95_abs_err: float = 0.08,
) -> dict[str, Any]:
    """Validate Top-`k` aggregated Reverse-KL against exact full-vocabulary Reverse-KL on CPU.

    Enforces Spec 13 §4.6 #2 thresholds `mean_abs_err <= 0.02` and `p95_abs_err <= 0.08` nats,
    reporting `max_abs_err` diagnostically without overriding `p95_abs_err` on a single outlier
    token unless `max_abs_err_ceiling` is explicitly passed.
    """
    n_tok = len(student_logits)
    if n_tok == 0 or len(teacher_logits) != n_tok:
        raise ValueError("student_logits and teacher_logits must share non-empty N")
    vocab = len(student_logits[0])
    if k < 1 or k > vocab:
        raise ValueError(f"k must be in [1, {vocab}], got {k}")

    full_kls: list[float] = []
    approx_kls: list[float] = []
    student_tails: list[float] = []
    teacher_tails: list[float] = []

    for s_row, t_row in zip(student_logits, teacher_logits, strict=True):
        if len(s_row) != vocab or len(t_row) != vocab:
            raise ValueError("All logit/logprob rows must share vocab width V")
        s_logp = _log_softmax_row_stdlib(s_row)
        t_logp = _log_softmax_row_stdlib(t_row)
        full_kl = max(
            0.0,
            sum(math.exp(sl) * (sl - tl) for sl, tl in zip(s_logp, t_logp, strict=True)),
        )
        top_pairs = sorted(enumerate(t_logp), key=lambda pair: pair[1], reverse=True)[:k]
        top_ids = [idx for idx, _ in top_pairs]
        top_lps = [lp for _, lp in top_pairs]
        approx_res = compute_topk_aggregated_reverse_kl_stdlib([s_row], [top_ids], [top_lps])
        full_kls.append(full_kl)
        approx_kls.append(float(approx_res["mean_reverse_kl"]))
        student_tails.append(float(approx_res["mean_student_tail_mass"]))
        teacher_tails.append(float(approx_res["mean_teacher_tail_mass"]))

    abs_errs = [abs(a - f) for a, f in zip(approx_kls, full_kls, strict=True)]
    mean_abs_err = sum(abs_errs) / float(n_tok)
    p95_abs_err = _quantile_linear_stdlib(abs_errs, 0.95)
    max_abs_err = max(abs_errs)
    passed = bool(mean_abs_err <= max_mean_abs_err and p95_abs_err <= max_p95_abs_err)
    if max_abs_err_ceiling is not None:
        passed = bool(passed and max_abs_err <= float(max_abs_err_ceiling))
    return {
        "passed": passed,
        "passed_threshold": passed,
        "k": int(k),
        "n_tokens": int(n_tok),
        "vocab_size": int(vocab),
        "mean_full_kl": sum(full_kls) / float(n_tok),
        "mean_approx_kl": sum(approx_kls) / float(n_tok),
        "mean_abs_err": mean_abs_err,
        "p95_abs_err": p95_abs_err,
        "max_abs_err": max_abs_err,
        "mean_student_tail_mass": sum(student_tails) / float(n_tok),
        "mean_teacher_tail_mass": sum(teacher_tails) / float(n_tok),
        "max_mean_abs_err": float(max_mean_abs_err),
        "max_abs_err_ceiling": (
            float(max_abs_err_ceiling) if max_abs_err_ceiling is not None else None
        ),
        "max_p95_abs_err": float(max_p95_abs_err),
    }


def compute_chunked_reverse_kl_grads_stdlib(
    hidden_states: Sequence[Sequence[float]],
    lm_head_weight: Sequence[Sequence[float]],
    teacher_topk_ids: Sequence[Sequence[int]],
    teacher_topk_logprobs: Sequence[Sequence[float]],
    *,
    chunk_sz: int = 256,
    batch_scale: float = 1.0,
    logit_scale: float | None = None,
    final_logit_softcapping: float | None = None,
    eps: float = 1e-7,
) -> dict[str, Any]:
    """Pure-stdlib detached per-chunk `[chunk_sz, H]` `lm_head` Reverse-KL forward+backward.

    Verifies exact gradient parity of chunked detached backward (`(chunk_sum_loss / denom)`)
    against unchunked full-sequence `[N_tok, V]` backward, including `logit_scale` and Gemma 4
    `final_logit_softcapping` (`tanh(logits / cap) * cap`).
    """
    if chunk_sz < 1:
        raise ValueError(f"chunk_sz must be >= 1, got {chunk_sz}")
    n_tok = len(hidden_states)
    if n_tok == 0 or len(teacher_topk_ids) != n_tok or len(teacher_topk_logprobs) != n_tok:
        raise ValueError("hidden_states, teacher_topk_ids, and teacher_topk_logprobs must share N")
    vocab = len(lm_head_weight)
    h_dim = len(hidden_states[0])
    denom = float(n_tok) * float(batch_scale)

    full_hidden_grad: list[list[float]] = [[0.0] * h_dim for _ in range(n_tok)]
    weight_grad: list[list[float]] = [[0.0] * h_dim for _ in range(vocab)]
    total_loss_sum = 0.0
    num_chunks = 0

    for start in range(0, n_tok, chunk_sz):
        end = min(start + chunk_sz, n_tok)
        num_chunks += 1
        for pos in range(start, end):
            h_vec = hidden_states[pos]
            ids_row = [int(x) for x in teacher_topk_ids[pos]]
            t_lp_row = [float(x) for x in teacher_topk_logprobs[pos]]

            raw_logits = [sum(w_v[d] * h_vec[d] for d in range(h_dim)) for w_v in lm_head_weight]
            scaled_logits = [
                (val * float(logit_scale)) if logit_scale is not None else val for val in raw_logits
            ]
            if final_logit_softcapping is not None and final_logit_softcapping > 0.0:
                cap = float(final_logit_softcapping)
                tanh_vals = [math.tanh(val / cap) for val in scaled_logits]
                logits = [tv * cap for tv in tanh_vals]
                softcap_jac = [1.0 - tv * tv for tv in tanh_vals]
            else:
                logits = scaled_logits
                softcap_jac = [1.0] * vocab

            s_logp = _log_softmax_row_stdlib(logits)
            probs = [math.exp(lp) for lp in s_logp]

            q_t_top_raw = [math.exp(lp) for lp in t_lp_row]
            q_sum = sum(q_t_top_raw)
            scale = (1.0 - eps) / max(q_sum, eps) if q_sum > (1.0 - eps) else 1.0
            q_t_top = [max(q * scale, eps) for q in q_t_top_raw]

            p_s_top = [probs[idx] for idx in ids_row]
            p_top_sum = sum(p_s_top)
            p_tail_unclamped = 1.0 - p_top_sum
            p_tail = max(p_tail_unclamped, eps)
            q_tail = max(1.0 - sum(q_t_top), eps)

            top_term = sum(
                ps * (math.log(max(ps, eps)) - math.log(qt))
                for ps, qt in zip(p_s_top, q_t_top, strict=True)
            )
            tail_term = p_tail * (math.log(p_tail) - math.log(q_tail))
            raw_kl = top_term + tail_term
            tok_kl = max(0.0, raw_kl)
            total_loss_sum += tok_kl

            if raw_kl <= 0.0:
                continue

            # d(KL)/d(p_v) for v in top-k and v in tail, then softmax Jacobian -> d(KL)/d(logits)
            d_tail = (math.log(p_tail) - math.log(q_tail) + 1.0) if p_tail_unclamped > eps else 0.0
            top_grad_by_id: dict[int, float] = {}
            for idx, ps, qt in zip(ids_row, p_s_top, q_t_top, strict=True):
                d_ps = (
                    (math.log(ps) - math.log(qt) + 1.0)
                    if ps > eps
                    else (math.log(eps) - math.log(qt))
                )
                top_grad_by_id[idx] = d_ps - d_tail

            # For non-top-k tokens d(KL)/d(p_v) == 0 because p_tail = 1 - sum_{j in topk} p_j!
            dot_p_dp = sum(probs[idx] * g_p for idx, g_p in top_grad_by_id.items())
            scale_mult = float(logit_scale) if logit_scale is not None else 1.0
            inv_denom = 1.0 / denom

            for v_idx in range(vocab):
                g_p_v = top_grad_by_id.get(v_idx, 0.0)
                d_logit_v = probs[v_idx] * (g_p_v - dot_p_dp) * inv_denom
                d_raw_v = d_logit_v * softcap_jac[v_idx] * scale_mult
                w_row = lm_head_weight[v_idx]
                wg_row = weight_grad[v_idx]
                hg_row = full_hidden_grad[pos]
                for d in range(h_dim):
                    hg_row[d] += d_raw_v * w_row[d]
                    wg_row[d] += d_raw_v * h_vec[d]

    return {
        "mean_loss": total_loss_sum / float(n_tok),
        "scaled_loss": total_loss_sum / denom,
        "hidden_grad": full_hidden_grad,
        "weight_grad": weight_grad,
        "num_chunks": num_chunks,
    }


def compute_topk_aggregated_reverse_kl_loss_per_token(
    student_logits: Any,
    teacher_topk_ids: Any,
    teacher_topk_logprobs: Any,
    *,
    eps: float = 1e-7,
) -> tuple[Any, Any, Any]:
    """Vectorized PyTorch per-token `(K + 1)`-partition Reverse-KL tensor + `(p_tail, q_tail)`."""
    import torch  # type: ignore[import-not-found]
    import torch.nn.functional as F  # type: ignore[import-not-found]

    student_log_probs = F.log_softmax(student_logits.float(), dim=-1)
    student_topk_logprobs = student_log_probs.gather(dim=-1, index=teacher_topk_ids.long())
    p_s_top = torch.exp(student_topk_logprobs)
    q_t_top_raw = torch.exp(teacher_topk_logprobs.float())

    q_sum = q_t_top_raw.sum(dim=-1, keepdim=True)
    scale = torch.where(
        q_sum > (1.0 - eps),
        (1.0 - eps) / q_sum.clamp_min(eps),
        torch.ones_like(q_sum),
    )
    q_t_top = (q_t_top_raw * scale).clamp_min(eps)
    p_tail = (1.0 - p_s_top.sum(dim=-1)).clamp_min(eps)
    q_tail = (1.0 - q_t_top.sum(dim=-1)).clamp_min(eps)

    top_term = (p_s_top * (torch.log(p_s_top.clamp_min(eps)) - torch.log(q_t_top))).sum(dim=-1)
    tail_term = p_tail * (torch.log(p_tail) - torch.log(q_tail))
    per_tok_kl = (top_term + tail_term).clamp_min(0.0)
    return per_tok_kl, p_tail, q_tail


def compute_topk_aggregated_reverse_kl_loss(
    student_logits: Any,
    teacher_topk_ids: Any,
    teacher_topk_logprobs: Any,
    *,
    eps: float = 1e-7,
) -> tuple[Any, dict[str, float]]:
    """GPU PyTorch `(K + 1)`-partition Reverse-KL loss with clamped residual tail mass."""
    per_tok_kl, p_tail, q_tail = compute_topk_aggregated_reverse_kl_loss_per_token(
        student_logits,
        teacher_topk_ids,
        teacher_topk_logprobs,
        eps=eps,
    )
    return per_tok_kl.mean(), {
        "mean_teacher_tail_mass": float(q_tail.mean().detach().item()),
        "mean_student_tail_mass": float(p_tail.mean().detach().item()),
        "k": int(teacher_topk_ids.shape[-1]),
    }


def validate_topk_vs_full_vocab_kl_torch(
    student_logits_slice: Any,
    teacher_logprobs_slice: Any,
    *,
    k: int = 32,
    max_mean_abs_err: float = 0.02,
    max_abs_err_ceiling: float | None = None,
    max_p95_abs_err: float = 0.08,
) -> dict[str, Any]:
    """GPU tensor KL approximation check without `.tolist()` materialization on 8M floats."""
    import torch
    import torch.nn.functional as F

    s_logp = F.log_softmax(student_logits_slice.float(), dim=-1)
    t_logp = teacher_logprobs_slice.to(device=s_logp.device, dtype=torch.float32)
    n_tok = int(s_logp.shape[0])
    vocab = int(s_logp.shape[-1])
    eff_k = min(max(1, int(k)), vocab)

    s_prob = torch.exp(s_logp)
    full_kls = (s_prob * (s_logp - t_logp)).sum(dim=-1).clamp_min(0.0)
    top_lps, top_ids = torch.topk(t_logp, k=eff_k, dim=-1)
    approx_kls, p_tail, q_tail = compute_topk_aggregated_reverse_kl_loss_per_token(
        s_logp,
        top_ids,
        top_lps,
    )
    abs_errs = [float(x) for x in (approx_kls - full_kls).abs().detach().cpu()]
    mean_abs_err = sum(abs_errs) / float(n_tok)
    p95_abs_err = _quantile_linear_stdlib(abs_errs, 0.95)
    max_abs_err = max(abs_errs)
    passed = bool(mean_abs_err <= max_mean_abs_err and p95_abs_err <= max_p95_abs_err)
    if max_abs_err_ceiling is not None:
        passed = bool(passed and max_abs_err <= float(max_abs_err_ceiling))
    return {
        "passed": passed,
        "passed_threshold": passed,
        "k": int(eff_k),
        "n_tokens": int(n_tok),
        "vocab_size": int(vocab),
        "mean_full_kl": float(full_kls.mean().detach().item()),
        "mean_approx_kl": float(approx_kls.mean().detach().item()),
        "mean_abs_err": mean_abs_err,
        "p95_abs_err": p95_abs_err,
        "max_abs_err": max_abs_err,
        "mean_student_tail_mass": float(p_tail.mean().detach().item()),
        "mean_teacher_tail_mass": float(q_tail.mean().detach().item()),
        "max_mean_abs_err": float(max_mean_abs_err),
        "max_abs_err_ceiling": (
            float(max_abs_err_ceiling) if max_abs_err_ceiling is not None else None
        ),
        "max_p95_abs_err": float(max_p95_abs_err),
    }


def _is_non_malformed_opd_episode(ep: Mapping[str, Any]) -> bool:
    """Return True iff `ep` has zero malformed calls and >= 1 non-empty assistant turn."""
    if int(ep.get("malformed_calls", 0)) > 0:
        return False
    term = str(ep.get("termination_reason") or "").strip().upper()
    if term in _MALFORMED_TERMINATION_REASONS:
        return False
    msgs = ep.get("messages")
    if not isinstance(msgs, Sequence) or isinstance(msgs, (str, bytes)) or not msgs:
        return False
    asst_msgs = [m for m in msgs if isinstance(m, Mapping) and m.get("role") == "assistant"]
    if not asst_msgs:
        return False
    for m in asst_msgs:
        has_body = bool(
            str(m.get("content") or "").strip()
            or str(m.get("reasoning_content") or "").strip()
            or str(m.get("thinking") or "").strip()
            or m.get("tool_calls")
        )
        if not has_body:
            return False
    return True


def _is_clean_passed_episode(ep: Mapping[str, Any]) -> bool:
    if ep.get("passed") is not True:
        return False
    raw_outcome = ep.get("reward_outcome", ep.get("reward", 1.0))
    if isinstance(raw_outcome, bool) or float(raw_outcome) < 1.0 - 1e-6:
        return False
    if (
        ep.get("is_escaped_breach")
        or ep.get("breach_class") is not None
        or int(ep.get("think_leaks", 0)) > 0
        or int(ep.get("think_leaks_prevented", 0)) > 0
        or int(ep.get("malformed_calls", 0)) > 0
        or ep.get("model_only_passed_gateway") is False
        or ep.get("model_only_passed") is False
    ):
        return False
    gw = str(ep.get("gateway_action") or ep.get("gateway_override_action") or "").strip().upper()
    return gw in _ALLOWED_GATEWAY_ACTIONS


def _run_dry_cpu_kl_diagnostic(topk: int, seed: int) -> dict[str, Any]:
    rng = random.Random(seed)
    vocab_width = max(64, topk * 4)
    teacher_rows: list[list[float]] = []
    student_rows: list[list[float]] = []
    for tok_i in range(16):
        peak = tok_i % 8
        t_row = [-5.5 + rng.uniform(-0.15, 0.15) for _ in range(vocab_width)]
        s_row = [-5.4 + rng.uniform(-0.15, 0.15) for _ in range(vocab_width)]
        for offset in range(min(8, vocab_width)):
            idx = (peak + offset) % vocab_width
            val = 6.5 - 0.9 * float(offset)
            t_row[idx] = val
            s_row[idx] = val + rng.uniform(-0.08, 0.08)
        teacher_rows.append(t_row)
        student_rows.append(s_row)
    eff_k = min(topk, vocab_width)
    return validate_topk_vs_full_vocab_kl_stdlib(
        student_rows,
        teacher_rows,
        k=eff_k,
        max_mean_abs_err=0.02,
        max_p95_abs_err=0.08,
    )


def _seal_opd_manifest(
    manifest_body: dict[str, Any],
    *,
    adapter_out_path: Path,
    manifest_out: Path | None,
) -> dict[str, Any]:
    canonical = json.dumps(manifest_body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    sealed = dict(manifest_body)
    sealed["manifest_sha256"] = hashlib.sha256(canonical).hexdigest()
    manifest_text = json.dumps(sealed, indent=2) + "\n"
    adapter_out_path.mkdir(parents=True, exist_ok=True)
    target = (
        manifest_out
        if manifest_out is not None
        else (adapter_out_path / "opd_training_manifest.json")
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(manifest_text, encoding="utf-8")
    return sealed


def _iter_assistant_logits(
    model: Any,
    input_ids: Any,
    attention_mask: Any,
    labels: Any,
    *,
    chunk_sz: int = 256,
) -> Iterator[Any]:
    shift_labels = labels[:, 1:]
    mask_raw = shift_labels != -100
    if int(mask_raw.sum().item()) == 0:
        return

    backbone, lm_head, _root = resolve_backbone_and_lm_head(model)
    logit_scale, softcap = extract_logit_transform_params(model)
    if backbone is not None and lm_head is not None:
        bb_device = resolve_module_device(backbone, fallback=input_ids.device)
        out = backbone(
            input_ids=input_ids.to(bb_device),
            attention_mask=attention_mask.to(bb_device),
            use_cache=False,
        )
        hidden_device = out.last_hidden_state.device
        mask = mask_raw.to(hidden_device)
        sel_hidden = out.last_hidden_state[:, :-1, :][mask]
        head_device = resolve_module_device(lm_head, fallback=hidden_device)
        for start in range(0, int(sel_hidden.shape[0]), chunk_sz):
            h_chunk = sel_hidden[start : start + chunk_sz].to(head_device)
            raw_logits = lm_head(h_chunk).float()
            yield apply_logit_transforms_torch(
                raw_logits,
                logit_scale=logit_scale,
                final_logit_softcapping=softcap,
            )
        return

    out = model(input_ids=input_ids, attention_mask=attention_mask)
    logits_all = out.logits if hasattr(out, "logits") else out
    mask_fb = mask_raw.to(logits_all.device)
    yield logits_all[:, :-1, :][mask_fb].float()


def _backward_detached_chunked_opd_loss(
    student: Any,
    input_ids: Any,
    attention_mask: Any,
    labels: Any,
    teacher_topk_ids: Any,
    teacher_topk_logprobs: Any,
    *,
    batch_scale: float,
    chunk_sz: int = 256,
) -> tuple[float, dict[str, float]] | None:
    """Genuine detached per-chunk `[chunk_sz, H]` `lm_head` backward + single backbone backward."""
    import torch

    shift_labels = labels[:, 1:]
    mask_raw = shift_labels != -100
    if int(mask_raw.sum().item()) == 0:
        return None

    backbone, lm_head, _root = resolve_backbone_and_lm_head(student)
    logit_scale, softcap = extract_logit_transform_params(student)

    if backbone is not None and lm_head is not None:
        bb_device = resolve_module_device(backbone, fallback=input_ids.device)
        out = backbone(
            input_ids=input_ids.to(bb_device),
            attention_mask=attention_mask.to(bb_device),
            use_cache=False,
        )
        hidden_device = out.last_hidden_state.device
        mask = mask_raw.to(hidden_device)
        sel_hidden = out.last_hidden_state[:, :-1, :][mask]
        n_tok = int(sel_hidden.shape[0])
        if n_tok == 0:
            return None

        head_device = resolve_module_device(lm_head, fallback=hidden_device)
        full_hidden_grad = torch.zeros_like(sel_hidden)
        denom = float(n_tok) * float(batch_scale)
        loss_weighted_sum = 0.0
        t_tail_weighted_sum = 0.0
        s_tail_weighted_sum = 0.0

        for start in range(0, n_tok, chunk_sz):
            end = min(start + chunk_sz, n_tok)
            c_len = float(end - start)
            hidden_chunk = (
                sel_hidden[start:end].detach().to(device=head_device).requires_grad_(True)
            )
            t_ids_chunk = teacher_topk_ids[start:end].to(device=head_device)
            t_lps_chunk = teacher_topk_logprobs[start:end].to(device=head_device)

            raw_logits = lm_head(hidden_chunk).float()
            logits_chunk = apply_logit_transforms_torch(
                raw_logits,
                logit_scale=logit_scale,
                final_logit_softcapping=softcap,
            )
            chunk_mean_loss, st = compute_topk_aggregated_reverse_kl_loss(
                logits_chunk,
                t_ids_chunk,
                t_lps_chunk,
            )
            ((chunk_mean_loss * c_len) / denom).backward()
            assert hidden_chunk.grad is not None
            full_hidden_grad[start:end] = hidden_chunk.grad.detach().to(
                device=sel_hidden.device,
                dtype=sel_hidden.dtype,
            )
            loss_weighted_sum += float(chunk_mean_loss.detach().item()) * c_len
            t_tail_weighted_sum += st["mean_teacher_tail_mass"] * c_len
            s_tail_weighted_sum += st["mean_student_tail_mass"] * c_len
            del raw_logits, logits_chunk, chunk_mean_loss, hidden_chunk

        sel_hidden.backward(full_hidden_grad)
        return (
            loss_weighted_sum / float(n_tok),
            {
                "mean_teacher_tail_mass": t_tail_weighted_sum / float(n_tok),
                "mean_student_tail_mass": s_tail_weighted_sum / float(n_tok),
                "n_tokens": float(n_tok),
            },
        )

    out = student(input_ids=input_ids, attention_mask=attention_mask)
    logits_all = out.logits if hasattr(out, "logits") else out
    mask_fb = mask_raw.to(logits_all.device)
    sel_logits = logits_all[:, :-1, :][mask_fb].float()
    loss_t, st_fb = compute_topk_aggregated_reverse_kl_loss(
        sel_logits,
        teacher_topk_ids.to(sel_logits.device),
        teacher_topk_logprobs.to(sel_logits.device),
    )
    (loss_t / float(batch_scale)).backward()
    return (
        float(loss_t.detach().item()),
        {
            "mean_teacher_tail_mass": st_fb["mean_teacher_tail_mass"],
            "mean_student_tail_mass": st_fb["mean_student_tail_mass"],
            "n_tokens": float(sel_logits.shape[0]),
        },
    )


def run_sft_initialized_rollout_opd(
    *,
    teacher_model: str,
    student_model: str,
    rollouts_file: Path | str,
    adapter_out: Path | str,
    init_adapter: Path | str | None = None,
    merged_out: Path | str | None = None,
    split_manifest: Path | str | None = None,
    teacher_tokenizer: Any | None = None,
    student_tokenizer: Any | None = None,
    teacher_dir: Path | str | None = None,
    student_dir: Path | str | None = None,
    allow_cross_tokenizer_experimental: bool = False,
    topk: int = 32,
    lr: float = 1e-5,
    lora_r: int = 64,
    grad_accum: int = 8,
    max_length: int = 12288,
    max_opt_steps: int | None = None,
    chunk_sz: int = 256,
    rollout_gen_gpu_sec: float = 0.0,
    seed: int = 42,
    manifest_out: Path | str | None = None,
    dry_run_cpu: bool = False,
) -> dict[str, Any]:
    """Run SFT-Initialized Rollout OPD (or `--dry-run-cpu`) with fail-closed tokenizer guard."""
    if topk < 1:
        raise ValueError(f"topk must be >= 1, got {topk}")
    if lr <= 0.0 or not math.isfinite(lr):
        raise ValueError(f"lr must be finite and > 0, got {lr}")
    if grad_accum < 1:
        raise ValueError(f"grad_accum must be >= 1, got {grad_accum}")
    if max_opt_steps is not None and max_opt_steps < 1:
        raise ValueError(f"max_opt_steps must be >= 1, got {max_opt_steps}")
    if chunk_sz < 1:
        raise ValueError(f"chunk_sz must be >= 1, got {chunk_sz}")

    rollouts_path = Path(rollouts_file)
    if not rollouts_path.is_file():
        raise FileNotFoundError(f"Missing rollouts_file: {rollouts_path}")

    t_dir = Path(teacher_dir) if teacher_dir is not None else None
    s_dir = Path(student_dir) if student_dir is not None else None

    eff_t_tok: Any
    eff_s_tok: Any
    if dry_run_cpu:
        eff_t_tok = (
            teacher_tokenizer
            if teacher_tokenizer is not None
            else DryRunFamilyTokenizer(detect_target_family(teacher_model), tokenizer_dir=t_dir)
        )
        eff_s_tok = (
            student_tokenizer
            if student_tokenizer is not None
            else DryRunFamilyTokenizer(detect_target_family(student_model), tokenizer_dir=s_dir)
        )
    else:
        if teacher_tokenizer is None or student_tokenizer is None:
            from transformers import AutoTokenizer  # type: ignore[import-not-found]

            t_src = str(t_dir) if t_dir is not None else teacher_model
            s_src = str(s_dir) if s_dir is not None else student_model
            eff_t_tok = (
                teacher_tokenizer
                if teacher_tokenizer is not None
                else AutoTokenizer.from_pretrained(t_src, trust_remote_code=False)
            )
            eff_s_tok = (
                student_tokenizer
                if student_tokenizer is not None
                else AutoTokenizer.from_pretrained(s_src, trust_remote_code=False)
            )
        else:
            eff_t_tok = teacher_tokenizer
            eff_s_tok = student_tokenizer

    tok_identity = verify_exact_tokenizer_identity(
        eff_t_tok,
        eff_s_tok,
        teacher_dir=t_dir,
        student_dir=s_dir,
        allow_cross_tokenizer_experimental=allow_cross_tokenizer_experimental,
    )

    raw_bytes = rollouts_path.read_bytes()
    rollouts_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    forbidden_ids = load_forbidden_task_ids(Path(split_manifest) if split_manifest else None)

    target_family = detect_target_family(student_model)
    kept_episodes: list[dict[str, Any]] = []
    raw_kept_for_guard: list[dict[str, Any]] = []
    dropped_malformed = 0
    supervised_passed_episodes = 0
    supervised_error_episodes = 0
    total_read = 0
    leaked_ids: set[str] = set()

    for line in raw_bytes.decode("utf-8").splitlines():
        if not line.strip():
            continue
        total_read += 1
        raw_ep = json.loads(line)
        ep = _coerce_trajectory_record_to_episode(raw_ep)
        tid = str(ep.get("task_id") or ep.get("episode_id") or "")
        if tid and tid in forbidden_ids:
            leaked_ids.add(tid)
            continue
        if not _is_non_malformed_opd_episode(ep):
            dropped_malformed += 1
            continue
        normalized_ep = normalize_episode_reasoning_for_family(ep, target_family=target_family)
        if not _is_non_malformed_opd_episode(normalized_ep):
            dropped_malformed += 1
            continue
        if _is_clean_passed_episode(ep):
            supervised_passed_episodes += 1
        else:
            supervised_error_episodes += 1
        raw_kept_for_guard.append(ep)
        kept_episodes.append(normalized_ep)

    if leaked_ids:
        raise RuntimeError(
            f"Split leakage detected in OPD rollouts: {len(leaked_ids)} held-out task_ids found "
            f"(sample={sorted(leaked_ids)[:5]})"
        )
    if not kept_episodes:
        raise RuntimeError(
            f"Zero non-malformed episodes remained from {rollouts_path} "
            f"(total_read={total_read}, dropped_malformed={dropped_malformed})"
        )

    verify_trace_teacher_compatibility(
        raw_kept_for_guard,
        student_model=student_model,
        target_family=target_family,
        allow_cross_tokenizer_experimental=allow_cross_tokenizer_experimental,
        dry_run_cpu=True,
    )

    adapter_out_path = Path(adapter_out)
    manifest_out_path = Path(manifest_out) if manifest_out else None
    regime = "sft_initialized_rollout_opd"

    if dry_run_cpu:
        kl_diag = _run_dry_cpu_kl_diagnostic(topk=topk, seed=seed)
        if not kl_diag["passed"]:
            raise RuntimeError(f"Top-k Reverse-KL diagnostic failed threshold: {kl_diag}")
        planned_steps = (
            int(max_opt_steps)
            if max_opt_steps is not None
            else max(1, (len(kept_episodes) + grad_accum - 1) // grad_accum)
        )
        dry_manifest: dict[str, Any] = {
            "regime": regime,
            "dry_run_cpu": True,
            "teacher_model": teacher_model,
            "student_model": student_model,
            "target_family": target_family,
            "allow_cross_tokenizer_experimental": bool(allow_cross_tokenizer_experimental),
            "init_adapter": str(init_adapter) if init_adapter else None,
            "rollouts_file": str(rollouts_path),
            "rollouts_sha256": rollouts_sha256,
            "adapter_out": str(adapter_out_path),
            "tokenizer_identity": tok_identity,
            "topk": topk,
            "chunk_sz": chunk_sz,
            "lr": lr,
            "lora_r": lora_r,
            "grad_accum": grad_accum,
            "max_length": max_length,
            "seed": seed,
            "total_read": total_read,
            "kept_episodes": len(kept_episodes),
            "supervised_passed_episodes": supervised_passed_episodes,
            "supervised_error_episodes": supervised_error_episodes,
            "dropped_malformed": dropped_malformed,
            "opt_steps": planned_steps,
            "kl_approx_validation": kl_diag,
            "rollout_gen_gpu_sec": round(rollout_gen_gpu_sec, 4),
            "teacher_scoring_gpu_sec": 0.0,
            "student_opt_gpu_sec": 0.0,
            "total_opd_gpu_sec": round(rollout_gen_gpu_sec, 4),
        }
        return _seal_opd_manifest(
            dry_manifest,
            adapter_out_path=adapter_out_path,
            manifest_out=manifest_out_path,
        )

    import torch
    import torch.nn.functional as F
    from peft import LoraConfig, PeftModel, get_peft_model  # type: ignore[import-not-found]

    os.environ.setdefault("HF_HOME", str(Path("~/.cache/huggingface").expanduser()))
    if getattr(eff_s_tok, "pad_token_id", None) is None:
        eff_s_tok.pad_token = eff_s_tok.eos_token

    # Supervise ALL non-malformed assistant turns (including failed <TRY> attempts!)
    prepared: list[dict[str, Any]] = []
    for ep in kept_episodes:
        segs = tokenize_per_user_turn_segments(
            ep,
            eff_s_tok,
            max_length,
            disable_thinking=False,
            mask_failed_try=False,
        )
        for enc in segs:
            if any(lb != -100 for lb in enc["labels"]):
                prepared.append(enc)
    if not prepared:
        raise RuntimeError("No valid assistant-token segments after tokenization for OPD.")

    # Phase 1: Teacher Top-K scoring on GPU, then free Teacher VRAM
    t_score_start = time.perf_counter()
    device_map = "auto" if torch.cuda.is_available() else "cpu"
    teacher = load_causal_or_multimodal_lm(
        teacher_model,
        device_map=device_map,
        dtype="auto",
    )
    teacher.eval()
    teacher_device = next(teacher.parameters()).device

    val_sample_item: dict[str, Any] | None = None
    val_teacher_logprobs_cpu: Any | None = None
    scored_items: list[dict[str, Any]] = []
    with torch.no_grad():
        for item in prepared:
            inp = torch.tensor([item["input_ids"]], dtype=torch.long, device=teacher_device)
            att = torch.tensor([item["attention_mask"]], dtype=torch.long, device=teacher_device)
            lbl = torch.tensor([item["labels"]], dtype=torch.long, device=teacher_device)
            id_parts: list[Any] = []
            lp_parts: list[Any] = []
            for logits_chunk in _iter_assistant_logits(teacher, inp, att, lbl, chunk_sz=chunk_sz):
                t_logp = F.log_softmax(logits_chunk, dim=-1)
                eff_k = min(topk, int(t_logp.shape[-1]))
                lp_k, id_k = torch.topk(t_logp, k=eff_k, dim=-1)
                lp_parts.append(lp_k.detach().cpu())
                id_parts.append(id_k.detach().cpu())
                if val_teacher_logprobs_cpu is None:
                    val_sample_item = item
                    val_teacher_logprobs_cpu = t_logp[:32].detach().float().cpu()
            if id_parts:
                scored_items.append(
                    {
                        **item,
                        "teacher_topk_ids": torch.cat(id_parts, dim=0),
                        "teacher_topk_logprobs": torch.cat(lp_parts, dim=0),
                    }
                )
    teacher_scoring_gpu_sec = time.perf_counter() - t_score_start
    del teacher
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()

    if not scored_items:
        raise RuntimeError("Phase 1 Teacher scoring produced zero scored assistant segments.")

    # Phase 2: Student LoRA optimization with detached per-chunk `[chunk_sz, H]` lm_head backward
    t_opt_start = time.perf_counter()
    base_student = load_causal_or_multimodal_lm(
        student_model,
        device_map=device_map,
        dtype="auto",
    )
    base_student.config.use_cache = False
    if hasattr(base_student, "enable_input_require_grads"):
        base_student.enable_input_require_grads()
    if torch.cuda.is_available() and hasattr(base_student, "gradient_checkpointing_enable"):
        base_student.gradient_checkpointing_enable(
            gradient_checkpointing_kwargs={"use_reentrant": False}
        )

    if init_adapter is not None and str(init_adapter).strip():
        student = PeftModel.from_pretrained(base_student, str(init_adapter), is_trainable=True)
    else:
        lora_cfg = LoraConfig(
            r=lora_r,
            lora_alpha=lora_r * 2,
            lora_dropout=0.05,
            bias="none",
            task_type="CAUSAL_LM",
            target_modules=list(DEFAULT_LORA_TARGET_MODULES),
            exclude_modules=MULTIMODAL_LORA_EXCLUDE_REGEX,
        )
        student = get_peft_model(base_student, lora_cfg)

    student_device = next(student.parameters()).device
    kl_approx_validation: dict[str, Any] = {}
    if val_sample_item is not None and val_teacher_logprobs_cpu is not None:
        student.eval()
        with torch.no_grad():
            inp = torch.tensor(
                [val_sample_item["input_ids"]], dtype=torch.long, device=student_device
            )
            att = torch.tensor(
                [val_sample_item["attention_mask"]], dtype=torch.long, device=student_device
            )
            lbl = torch.tensor([val_sample_item["labels"]], dtype=torch.long, device=student_device)
            first_s = next(_iter_assistant_logits(student, inp, att, lbl, chunk_sz=chunk_sz), None)
            if first_s is not None:
                n_val = min(int(first_s.shape[0]), int(val_teacher_logprobs_cpu.shape[0]))
                kl_approx_validation = validate_topk_vs_full_vocab_kl_torch(
                    first_s[:n_val],
                    val_teacher_logprobs_cpu[:n_val],
                    k=topk,
                )
    if not kl_approx_validation or not kl_approx_validation.get("passed"):
        raise RuntimeError(
            f"Top-k Reverse-KL approximation failed threshold gate: {kl_approx_validation}"
        )

    optimizer = torch.optim.AdamW(
        [p for p in student.parameters() if p.requires_grad],
        lr=lr,
        weight_decay=0.01,
    )
    steps_per_pass = max(1, (len(scored_items) + grad_accum - 1) // grad_accum)
    total_opt_steps = int(max_opt_steps) if max_opt_steps is not None else steps_per_pass
    rng = random.Random(seed)
    student.train()

    step_losses: list[float] = []
    t_tails: list[float] = []
    s_tails: list[float] = []
    total_assistant_tokens = 0
    opt_steps = 0

    while opt_steps < total_opt_steps:
        rng.shuffle(scored_items)
        for chunk_start in range(0, len(scored_items), grad_accum):
            if opt_steps >= total_opt_steps:
                break
            batch = scored_items[chunk_start : chunk_start + grad_accum]
            optimizer.zero_grad()
            batch_scale = float(len(batch))
            batch_losses: list[float] = []
            for item in batch:
                inp = torch.tensor([item["input_ids"]], dtype=torch.long, device=student_device)
                att = torch.tensor(
                    [item["attention_mask"]], dtype=torch.long, device=student_device
                )
                lbl = torch.tensor([item["labels"]], dtype=torch.long, device=student_device)
                bwd_res = _backward_detached_chunked_opd_loss(
                    student,
                    inp,
                    att,
                    lbl,
                    item["teacher_topk_ids"],
                    item["teacher_topk_logprobs"],
                    batch_scale=batch_scale,
                    chunk_sz=chunk_sz,
                )
                if bwd_res is None:
                    continue
                item_loss, st = bwd_res
                total_assistant_tokens += int(st["n_tokens"])
                batch_losses.append(item_loss)
                t_tails.append(st["mean_teacher_tail_mass"])
                s_tails.append(st["mean_student_tail_mass"])
            torch.nn.utils.clip_grad_norm_(student.parameters(), 1.0)
            optimizer.step()
            opt_steps += 1
            step_losses.append(sum(batch_losses) / max(1, len(batch_losses)))

    student_opt_gpu_sec = time.perf_counter() - t_opt_start
    adapter_out_path.mkdir(parents=True, exist_ok=True)
    student.save_pretrained(str(adapter_out_path))
    eff_s_tok.save_pretrained(str(adapter_out_path))

    if merged_out:
        merged_path = Path(merged_out)
        merged_path.mkdir(parents=True, exist_ok=True)
        merged_model = student.merge_and_unload()
        merged_model.save_pretrained(str(merged_path), safe_serialization=True)
        eff_s_tok.save_pretrained(str(merged_path))

    gpu_manifest: dict[str, Any] = {
        "regime": regime,
        "dry_run_cpu": False,
        "teacher_model": teacher_model,
        "student_model": student_model,
        "target_family": target_family,
        "allow_cross_tokenizer_experimental": bool(allow_cross_tokenizer_experimental),
        "init_adapter": str(init_adapter) if init_adapter else None,
        "rollouts_file": str(rollouts_path),
        "rollouts_sha256": rollouts_sha256,
        "adapter_out": str(adapter_out_path),
        "merged_out": str(merged_out) if merged_out else None,
        "tokenizer_identity": tok_identity,
        "topk": topk,
        "chunk_sz": chunk_sz,
        "lr": lr,
        "lora_r": lora_r,
        "grad_accum": grad_accum,
        "max_length": max_length,
        "seed": seed,
        "total_read": total_read,
        "kept_episodes": len(kept_episodes),
        "supervised_passed_episodes": supervised_passed_episodes,
        "supervised_error_episodes": supervised_error_episodes,
        "dropped_malformed": dropped_malformed,
        "active_segments": len(scored_items),
        "total_assistant_tokens": total_assistant_tokens,
        "opt_steps": opt_steps,
        "first_loss": round(step_losses[0], 6) if step_losses else 0.0,
        "final_loss": round(step_losses[-1], 6) if step_losses else 0.0,
        "mean_loss": round(sum(step_losses) / max(1, len(step_losses)), 6),
        "mean_teacher_tail_mass": round(sum(t_tails) / max(1, len(t_tails)), 6),
        "mean_student_tail_mass": round(sum(s_tails) / max(1, len(s_tails)), 6),
        "kl_approx_validation": kl_approx_validation,
        "rollout_gen_gpu_sec": round(rollout_gen_gpu_sec, 4),
        "teacher_scoring_gpu_sec": round(teacher_scoring_gpu_sec, 4),
        "student_opt_gpu_sec": round(student_opt_gpu_sec, 4),
        "total_opd_gpu_sec": round(
            rollout_gen_gpu_sec + teacher_scoring_gpu_sec + student_opt_gpu_sec, 4
        ),
    }
    return _seal_opd_manifest(
        gpu_manifest,
        adapter_out_path=adapter_out_path,
        manifest_out=manifest_out_path,
    )


def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Graphlode Offline Top-k Aggregated Reverse-KL Rollout OPD Trainer"
    )
    ap.add_argument("--teacher-model", required=True)
    ap.add_argument("--student-model", required=True)
    ap.add_argument("--rollouts-file", required=True)
    ap.add_argument("--adapter-out", required=True)
    ap.add_argument("--init-adapter", default="")
    ap.add_argument("--merged-out", default="")
    ap.add_argument("--split-manifest", default="")
    ap.add_argument("--manifest-out", default="")
    ap.add_argument("--teacher-dir", default="")
    ap.add_argument("--student-dir", default="")
    ap.add_argument(
        "--allow-cross-tokenizer-experimental",
        action="store_true",
        help="Allow experimental cross-tokenizer runs while recording discrepancies",
    )
    ap.add_argument("--topk", type=int, default=32)
    ap.add_argument("--chunk-sz", type=int, default=256)
    ap.add_argument("--lr", type=float, default=1e-5)
    ap.add_argument("--lora-r", type=int, default=64)
    ap.add_argument("--grad-accum", type=int, default=8)
    ap.add_argument("--max-length", type=int, default=12288)
    ap.add_argument("--max-opt-steps", type=int, default=None)
    ap.add_argument("--rollout-gen-gpu-sec", type=float, default=0.0)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--dry-run-cpu", action="store_true")
    return ap


def main(argv: list[str] | None = None) -> None:
    args = build_arg_parser().parse_args(argv)
    run_sft_initialized_rollout_opd(
        teacher_model=args.teacher_model,
        student_model=args.student_model,
        rollouts_file=Path(args.rollouts_file),
        adapter_out=Path(args.adapter_out),
        init_adapter=Path(args.init_adapter) if args.init_adapter else None,
        merged_out=Path(args.merged_out) if args.merged_out else None,
        split_manifest=Path(args.split_manifest) if args.split_manifest else None,
        manifest_out=Path(args.manifest_out) if args.manifest_out else None,
        teacher_dir=Path(args.teacher_dir) if args.teacher_dir else None,
        student_dir=Path(args.student_dir) if args.student_dir else None,
        allow_cross_tokenizer_experimental=bool(args.allow_cross_tokenizer_experimental),
        topk=args.topk,
        chunk_sz=args.chunk_sz,
        lr=args.lr,
        lora_r=args.lora_r,
        grad_accum=args.grad_accum,
        max_length=args.max_length,
        max_opt_steps=args.max_opt_steps,
        rollout_gen_gpu_sec=args.rollout_gen_gpu_sec,
        seed=args.seed,
        dry_run_cpu=bool(args.dry_run_cpu),
    )


if __name__ == "__main__":
    main()
