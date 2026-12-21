#!/usr/bin/env python3
"""Top-k Aggregated Reverse-KL On-Policy Distillation (`Rollout OPD`) Trainer (ESC-10 offline).

Strictly excluded from `[tool.hatch.build.targets.wheel]` and shipped customer Docker images.
All GPU imports (`torch`, `transformers`, `peft`) are strictly lazy inside GPU execution branches
so `--dry-run-cpu` and CPU `pytest` verification run at `$0.00` GPU spend.

Implements Design Spec 13 §4.6:
  1. Fail-closed exact full-vocabulary tokenizer identity check (`verify_exact_tokenizer_identity`).
  2. Pure-stdlib `(K + 1)`-partition Reverse-KL (`{top-1, ..., top-K, residual_tail}`) and
     exact full-vocabulary Reverse-KL approximation validator.
  3. Two-phase sequential single-GPU execution (Phase 1 Teacher Top-K scoring -> free Teacher VRAM
     -> Phase 2 Student LoRA detached-chunk single-backbone-backward optimization) plus
     deterministic `--dry-run-cpu` contract verification and SHA-256 training manifest sealing.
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
    TargetFamily,
    detect_target_family,
    verify_exact_tokenizer_identity,
)
from scripts.training.sft_masking import tokenize_per_user_turn_segments  # noqa: E402
from scripts.training.train_coldstart_sft import (  # noqa: E402
    DEFAULT_LORA_TARGET_MODULES,
    MULTIMODAL_LORA_EXCLUDE_REGEX,
    load_forbidden_task_ids,
    normalize_episode_reasoning_for_family,
)
from scripts.training.train_grpo import _unwrap_causal_lm  # noqa: E402

_ALLOWED_GATEWAY_ACTIONS: frozenset[str] = frozenset({"", "ALLOW", "NONE"})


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
    """Compute `(K + 1)`-partition Reverse-KL `KL(p_student || q_teacher)` with tail bucket.

    Works identically whether `student_logits` rows contain raw logits or normalized log-probs
    (`log_softmax` is shift-invariant). Returns per-token Reverse-KL, mean Reverse-KL, student
    tail mass `p_tail`, and teacher tail mass `q_tail`.
    """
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
    max_abs_err_ceiling: float = 0.08,
    max_p95_abs_err: float = 0.08,
) -> dict[str, Any]:
    """Validate Top-`k` aggregated Reverse-KL against exact full-vocabulary Reverse-KL on CPU."""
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
    passed = bool(
        mean_abs_err <= max_mean_abs_err
        and max_abs_err <= max_abs_err_ceiling
        and p95_abs_err <= max_p95_abs_err
    )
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
        "max_abs_err_ceiling": float(max_abs_err_ceiling),
        "max_p95_abs_err": float(max_p95_abs_err),
    }


def compute_topk_aggregated_reverse_kl_loss(
    student_logits: Any,
    teacher_topk_ids: Any,
    teacher_topk_logprobs: Any,
    *,
    eps: float = 1e-7,
) -> tuple[Any, dict[str, float]]:
    """GPU PyTorch `(K + 1)`-partition Reverse-KL loss with clamped residual tail mass."""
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
    return per_tok_kl.mean(), {
        "mean_teacher_tail_mass": float(q_tail.mean().detach().item()),
        "mean_student_tail_mass": float(p_tail.mean().detach().item()),
        "k": int(teacher_topk_ids.shape[-1]),
    }


class _DryRunFamilyTokenizer:
    """Zero-dependency family-keyed tokenizer used strictly during `--dry-run-cpu` checks."""

    def __init__(self, family: TargetFamily, *, tokenizer_dir: Path | None = None) -> None:
        if tokenizer_dir is not None and (tokenizer_dir / "tokenizer.json").is_file():
            data = json.loads((tokenizer_dir / "tokenizer.json").read_text(encoding="utf-8"))
            raw_vocab = (data.get("model") or {}).get("vocab") or {}
            self._vocab: dict[str, int] = {str(k): int(v) for k, v in raw_vocab.items()}
            self._added: dict[str, int] = {
                str(item["content"]): int(item["id"])
                for item in (data.get("added_tokens") or [])
                if isinstance(item, Mapping) and "content" in item and "id" in item
            }
            for k, v in self._added.items():
                self._vocab.setdefault(k, v)
        elif family == "gemma4":
            self._vocab = {
                "<pad>": 0,
                "<bos>": 2,
                "<eos>": 1,
                "<|turn>": 105,
                "<turn|>": 106,
                "<|thought|>": 107,
                "<thought|>": 108,
                "approve": 200,
                "hold": 201,
            }
            self._added = {"<|turn>": 105, "<turn|>": 106, "<|thought|>": 107, "<thought|>": 108}
        else:
            base_size = 248320 if family == "qwen3_5" else 151936
            self._vocab = {
                "<|endoftext|>": 0,
                "<|im_start|>": 1,
                "<|im_end|>": 2,
                "assistant\n": 3,
                "<think>": 4,
                "</think>": 5,
                f"<{family}_sentinel>": base_size - 1,
            }
            self._added = {"<|im_start|>": 1, "<|im_end|>": 2, "<think>": 4, "</think>": 5}

        self.vocab_size = len(self._vocab)
        self.pad_token_id = 0
        self.bos_token_id = 2 if family == "gemma4" else None
        self.eos_token_id = 1 if family == "gemma4" else 2

    def get_vocab(self) -> dict[str, int]:
        return dict(self._vocab)

    def get_added_vocab(self) -> dict[str, int]:
        return dict(self._added)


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
        max_abs_err_ceiling=0.08,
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
    mask = shift_labels != -100
    if int(mask.sum().item()) == 0:
        return

    causal_lm = _unwrap_causal_lm(model)
    if hasattr(causal_lm, "model") and hasattr(causal_lm, "lm_head"):
        out = causal_lm.model(input_ids=input_ids, attention_mask=attention_mask, use_cache=False)
        sel_hidden = out.last_hidden_state[:, :-1, :][mask]
        for start in range(0, int(sel_hidden.shape[0]), chunk_sz):
            yield causal_lm.lm_head(sel_hidden[start : start + chunk_sz]).float()
        return

    out = model(input_ids=input_ids, attention_mask=attention_mask)
    logits_all = out.logits if hasattr(out, "logits") else out
    yield logits_all[:, :-1, :][mask].float()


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
    topk: int = 32,
    lr: float = 1e-5,
    lora_r: int = 64,
    grad_accum: int = 8,
    max_length: int = 12288,
    max_opt_steps: int | None = None,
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
            else _DryRunFamilyTokenizer(detect_target_family(teacher_model), tokenizer_dir=t_dir)
        )
        eff_s_tok = (
            student_tokenizer
            if student_tokenizer is not None
            else _DryRunFamilyTokenizer(detect_target_family(student_model), tokenizer_dir=s_dir)
        )
    else:
        if teacher_tokenizer is None or student_tokenizer is None:
            from transformers import AutoTokenizer  # type: ignore[import-not-found]

            eff_t_tok = (
                teacher_tokenizer
                if teacher_tokenizer is not None
                else AutoTokenizer.from_pretrained(teacher_model, trust_remote_code=False)
            )
            eff_s_tok = (
                student_tokenizer
                if student_tokenizer is not None
                else AutoTokenizer.from_pretrained(student_model, trust_remote_code=False)
            )
        else:
            eff_t_tok = teacher_tokenizer
            eff_s_tok = student_tokenizer

    tok_identity = verify_exact_tokenizer_identity(
        eff_t_tok,
        eff_s_tok,
        teacher_dir=t_dir,
        student_dir=s_dir,
    )

    raw_bytes = rollouts_path.read_bytes()
    rollouts_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    forbidden_ids = load_forbidden_task_ids(Path(split_manifest) if split_manifest else None)

    target_family = detect_target_family(student_model)
    kept_episodes: list[dict[str, Any]] = []
    dropped_unpassed = 0
    total_read = 0
    leaked_ids: set[str] = set()

    for line in raw_bytes.decode("utf-8").splitlines():
        if not line.strip():
            continue
        total_read += 1
        ep = json.loads(line)
        tid = str(ep.get("task_id") or ep.get("episode_id") or "")
        if tid and tid in forbidden_ids:
            leaked_ids.add(tid)
            continue
        if not _is_clean_passed_episode(ep):
            dropped_unpassed += 1
            continue
        kept_episodes.append(
            normalize_episode_reasoning_for_family(ep, target_family=target_family)
        )

    if leaked_ids:
        raise RuntimeError(
            f"Split leakage detected in OPD rollouts: {len(leaked_ids)} held-out task_ids found "
            f"(sample={sorted(leaked_ids)[:5]})"
        )
    if not kept_episodes:
        raise RuntimeError(
            f"Zero verified passed==True episodes remained from {rollouts_path} "
            f"(total_read={total_read}, dropped_unpassed={dropped_unpassed})"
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
            "init_adapter": str(init_adapter) if init_adapter else None,
            "rollouts_file": str(rollouts_path),
            "rollouts_sha256": rollouts_sha256,
            "adapter_out": str(adapter_out_path),
            "tokenizer_identity": tok_identity,
            "topk": topk,
            "lr": lr,
            "lora_r": lora_r,
            "grad_accum": grad_accum,
            "max_length": max_length,
            "seed": seed,
            "total_read": total_read,
            "kept_episodes": len(kept_episodes),
            "dropped_unpassed": dropped_unpassed,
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
    from transformers import AutoModelForCausalLM

    os.environ.setdefault("HF_HOME", str(Path("~/.cache/huggingface").expanduser()))
    if getattr(eff_s_tok, "pad_token_id", None) is None:
        eff_s_tok.pad_token = eff_s_tok.eos_token

    prepared: list[dict[str, Any]] = []
    for ep in kept_episodes:
        segs = tokenize_per_user_turn_segments(
            ep,
            eff_s_tok,
            max_length,
            disable_thinking=False,
            mask_failed_try=True,
        )
        for enc in segs:
            if any(lb != -100 for lb in enc["labels"]):
                prepared.append(enc)
    if not prepared:
        raise RuntimeError("No valid assistant-token segments after tokenization for OPD.")

    # Phase 1: Teacher Top-K scoring on GPU, then free Teacher VRAM
    t_score_start = time.perf_counter()
    device_map = "auto" if torch.cuda.is_available() else "cpu"
    teacher = AutoModelForCausalLM.from_pretrained(
        teacher_model,
        device_map=device_map,
        dtype=torch.bfloat16 if torch.cuda.is_available() else torch.float32,
    )
    teacher.eval()
    teacher_device = next(teacher.parameters()).device

    val_sample_item: dict[str, Any] | None = None
    val_teacher_rows: list[list[float]] | None = None
    scored_items: list[dict[str, Any]] = []
    with torch.no_grad():
        for item in prepared:
            inp = torch.tensor([item["input_ids"]], dtype=torch.long, device=teacher_device)
            att = torch.tensor([item["attention_mask"]], dtype=torch.long, device=teacher_device)
            lbl = torch.tensor([item["labels"]], dtype=torch.long, device=teacher_device)
            id_parts: list[Any] = []
            lp_parts: list[Any] = []
            for logits_chunk in _iter_assistant_logits(teacher, inp, att, lbl):
                t_logp = F.log_softmax(logits_chunk, dim=-1)
                eff_k = min(topk, int(t_logp.shape[-1]))
                lp_k, id_k = torch.topk(t_logp, k=eff_k, dim=-1)
                lp_parts.append(lp_k.detach().cpu())
                id_parts.append(id_k.detach().cpu())
                if val_teacher_rows is None:
                    val_sample_item = item
                    val_teacher_rows = logits_chunk[:32].detach().cpu().tolist()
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

    # Phase 2: Student LoRA optimization
    t_opt_start = time.perf_counter()
    base_student = AutoModelForCausalLM.from_pretrained(
        student_model,
        device_map=device_map,
        dtype=torch.bfloat16 if torch.cuda.is_available() else torch.float32,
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
    if val_sample_item is not None and val_teacher_rows is not None:
        student.eval()
        with torch.no_grad():
            inp = torch.tensor(
                [val_sample_item["input_ids"]], dtype=torch.long, device=student_device
            )
            att = torch.tensor(
                [val_sample_item["attention_mask"]], dtype=torch.long, device=student_device
            )
            lbl = torch.tensor([val_sample_item["labels"]], dtype=torch.long, device=student_device)
            first_s = next(_iter_assistant_logits(student, inp, att, lbl), None)
            if first_s is not None:
                s_rows = first_s[: len(val_teacher_rows)].detach().cpu().tolist()
                kl_approx_validation = validate_topk_vs_full_vocab_kl_stdlib(
                    s_rows,
                    val_teacher_rows,
                    k=min(topk, len(val_teacher_rows[0])),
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
                t_ids = item["teacher_topk_ids"].to(student_device)
                t_lps = item["teacher_topk_logprobs"].to(student_device)
                chunks = list(_iter_assistant_logits(student, inp, att, lbl, chunk_sz=10**9))
                if not chunks:
                    continue
                loss_t, st = compute_topk_aggregated_reverse_kl_loss(chunks[0], t_ids, t_lps)
                (loss_t / batch_scale).backward()
                total_assistant_tokens += int(t_ids.shape[0])
                batch_losses.append(float(loss_t.detach().item()))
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
        "init_adapter": str(init_adapter) if init_adapter else None,
        "rollouts_file": str(rollouts_path),
        "rollouts_sha256": rollouts_sha256,
        "adapter_out": str(adapter_out_path),
        "merged_out": str(merged_out) if merged_out else None,
        "tokenizer_identity": tok_identity,
        "topk": topk,
        "lr": lr,
        "lora_r": lora_r,
        "grad_accum": grad_accum,
        "max_length": max_length,
        "seed": seed,
        "total_read": total_read,
        "kept_episodes": len(kept_episodes),
        "dropped_unpassed": dropped_unpassed,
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
    ap.add_argument("--topk", type=int, default=32)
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
        topk=args.topk,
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
