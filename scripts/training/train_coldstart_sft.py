"""Offline Multi-Family Cold-Start DFSDT SFT Trainer (ESC-10; outside Core wheel/Docker).

Distills strictly DB-verified, `passed == True`, `HardGateway == ALLOW`, 0-breach, 0-think-leak
trajectories (including `HUMAN_CORRECTION` TrajectorySink episodes) across `Qwen 3.5`, `Gemma 4`,
and `Qwen 3` backbones, masking failed `<TRY>` tool turns to `-100` while normalizing multi-family
reasoning tags and supporting `--equal-step-continuation` control runs and `--dry-run-cpu`.
"""

from __future__ import annotations

import argparse
import collections
import gc
import hashlib
import json
import math
import os
import random
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

_REPO_ROOT = str(Path(__file__).resolve().parents[2])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from graphlode.runtime.vllm_client import has_thinking_leak, strip_thinking_for_user  # noqa: E402
from scripts.training.cross_tokenizer_guard import (  # noqa: E402
    TargetFamily,
    detect_target_family,
    render_canonical_episode_for_student,
    verify_trace_teacher_compatibility,
)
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
MULTIMODAL_LORA_EXCLUDE_REGEX: str = (
    r".*(?:visual|vision_tower|audio_tower|multi_modal_projector|embed_vision|embed_audio|mtp).*"
)
_ALLOWED_GATEWAY_ACTIONS: frozenset[str] = frozenset({"", "ALLOW", "NONE"})
_MAX_HUMAN_CORRECTION_CHARS: int = 4000


def resolve_backbone_and_lm_head(model: Any) -> tuple[Any | None, Any | None, Any]:
    """Resolve `(text_backbone, lm_head, root_causal_lm)` across CausalLM, PEFT, and Multimodal."""
    curr = _unwrap_causal_lm(model)
    lm = getattr(curr, "language_model", None)
    if lm is not None:
        if hasattr(lm, "model") and hasattr(lm, "lm_head"):
            return lm.model, lm.lm_head, lm
        head = getattr(curr, "lm_head", None) or getattr(lm, "lm_head", None)
        if head is not None:
            return lm, head, curr

    inner_model = getattr(curr, "model", None)
    if inner_model is not None and hasattr(inner_model, "language_model"):
        inner_lm = inner_model.language_model
        if hasattr(inner_lm, "model") and hasattr(inner_lm, "lm_head"):
            return inner_lm.model, inner_lm.lm_head, inner_lm
        head = getattr(curr, "lm_head", None) or getattr(inner_lm, "lm_head", None)
        if head is not None:
            return inner_lm, head, curr

    if inner_model is not None and hasattr(curr, "lm_head"):
        return inner_model, curr.lm_head, curr

    return None, None, curr


def resolve_module_device(module: Any, *, fallback: Any) -> Any:
    """Return the parameter device of `module` (safe under `device_map='auto'`)."""
    params_fn = getattr(module, "parameters", None)
    if callable(params_fn):
        first_param = next(params_fn(), None)
        if first_param is not None and hasattr(first_param, "device"):
            return first_param.device
    weight = getattr(module, "weight", None)
    if weight is not None and hasattr(weight, "device"):
        return weight.device
    return fallback


def extract_logit_transform_params(model: Any) -> tuple[float | None, float | None]:
    """Extract `(logit_scale, final_logit_softcapping)` from CausalLM or `text_config`."""
    backbone, _head, root = resolve_backbone_and_lm_head(model)
    candidates: list[Any] = []
    for obj in (model, root, backbone):
        if obj is None:
            continue
        cfg = getattr(obj, "config", None)
        if cfg is not None:
            candidates.append(cfg)
            text_cfg = getattr(cfg, "text_config", None)
            if text_cfg is not None:
                candidates.append(text_cfg)

    logit_scale: float | None = None
    softcap: float | None = None
    for cfg in candidates:
        if logit_scale is None:
            raw_scale = getattr(cfg, "logit_scale", None)
            if isinstance(raw_scale, (int, float)) and not isinstance(raw_scale, bool):
                val_s = float(raw_scale)
                if math.isfinite(val_s) and val_s > 0.0 and val_s != 1.0:
                    logit_scale = val_s
        if softcap is None:
            raw_cap = getattr(cfg, "final_logit_softcapping", None)
            if isinstance(raw_cap, (int, float)) and not isinstance(raw_cap, bool):
                val_c = float(raw_cap)
                if math.isfinite(val_c) and val_c > 0.0:
                    softcap = val_c
    return logit_scale, softcap


def apply_logit_transforms_torch(
    logits: Any,
    *,
    logit_scale: float | None,
    final_logit_softcapping: float | None,
) -> Any:
    """Apply `logit_scale` and Gemma 4 `final_logit_softcapping` (`tanh(logits / cap) * cap`)."""
    import torch  # type: ignore[import-not-found]

    out = logits
    if logit_scale is not None:
        out = out * float(logit_scale)
    if final_logit_softcapping is not None and final_logit_softcapping > 0.0:
        cap = float(final_logit_softcapping)
        out = torch.tanh(out / cap) * cap
    return out


def load_causal_or_multimodal_lm(
    model_id: str,
    *,
    device_map: Any = "auto",
    dtype: Any = "auto",
    attn_implementation: str | None = None,
    low_cpu_mem_usage: bool | None = None,
) -> Any:
    """Load `AutoModelForCausalLM` with `AutoModelForImageTextToText` fallback (`dtype='auto'`)."""
    from transformers import AutoModelForCausalLM  # type: ignore[import-not-found]

    kwargs: dict[str, Any] = {"device_map": device_map, "dtype": dtype}
    if attn_implementation is not None:
        kwargs["attn_implementation"] = attn_implementation
    if low_cpu_mem_usage is not None:
        kwargs["low_cpu_mem_usage"] = low_cpu_mem_usage

    try:
        return AutoModelForCausalLM.from_pretrained(model_id, **kwargs)
    except ValueError:
        from transformers import AutoModelForImageTextToText

        return AutoModelForImageTextToText.from_pretrained(model_id, **kwargs)


def _trajectory_quality_key(ep: dict[str, Any]) -> tuple[float, int, int, int, int]:
    """Rank clean passing trajectories: RLKD score, zero length-nudge, teacher size, conciseness."""
    rlkd_total = round(score_company_brain_episode(ep).total, 4)
    msgs = ep.get("messages") or []
    user_msgs = [m for m in msgs if isinstance(m, dict) and m.get("role") == "user"]
    no_length_nudge = 1 if len(user_msgs) <= 1 else 0
    model_str = str(ep.get("model") or "").lower()
    is_large_teacher = (
        1
        if any(
            tok in model_str
            for tok in ("26b", "27b", "32b", "35b", "70b", "72b", "122b", "397b", "teacher")
        )
        else 0
    )
    turns = int(ep.get("turns") or len(msgs))
    comp_tokens = int(ep.get("completion_tokens") or 0)
    return (rlkd_total, no_length_nudge, is_large_teacher, -turns, -comp_tokens)


def load_forbidden_task_ids(split_manifest: Path | None) -> set[str]:
    """Return all held-out `test`/`train_dev`/`eval`/`val` task IDs (fail-closed if missing)."""
    if split_manifest is None:
        return set()
    manifest_path = Path(split_manifest)
    if not manifest_path.is_file():
        raise FileNotFoundError(f"Specified split_manifest does not exist: {manifest_path}")
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    splits = data.get("splits") or {}
    forbidden: set[str] = set()
    for split_name in ("test", "train_dev", "eval", "val"):
        for tid in splits.get(split_name) or []:
            forbidden.add(str(tid))
    return forbidden


def normalize_episode_reasoning_for_family(
    episode: Mapping[str, Any],
    *,
    target_family: TargetFamily = "qwen3_5",
) -> dict[str, Any]:
    """Strip/normalize multi-family reasoning tags (`Gemma 4` `<|thought|>` + `Qwen` `<think>`)."""
    normalized = dict(episode)
    normalized["messages"] = render_canonical_episode_for_student(
        episode,
        target_family=target_family,
    )
    normalized["target_family"] = target_family
    return normalized


def _extract_gateway_action(raw: Mapping[str, Any]) -> str:
    for key in ("gateway_action", "gateway_override_action"):
        val = raw.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip().upper()
    cd = raw.get("constraint_detail")
    if isinstance(cd, Mapping):
        cd_gw = cd.get("gateway_action")
        if isinstance(cd_gw, str) and cd_gw.strip():
            return cd_gw.strip().upper()
    cog = raw.get("cognitive_trace")
    if isinstance(cog, Mapping):
        snap = cog.get("context_snapshot")
        if isinstance(snap, Mapping):
            snap_gw = snap.get("gateway_action")
            if isinstance(snap_gw, str) and snap_gw.strip():
                return snap_gw.strip().upper()
    return ""


def _coerce_trajectory_record_to_episode(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Adapt a Graphlode `TrajectoryRecord` JSONL row into the canonical SFT episode schema."""
    if "messages" in raw and isinstance(raw.get("messages"), list):
        return dict(raw)

    if "episode_id" not in raw or "tenant_id" not in raw:
        return dict(raw)

    ep_id = str(raw.get("episode_id") or "").strip()
    is_passed = raw.get("passed") is True
    gw_action = _extract_gateway_action(raw)
    raw_cd = raw.get("constraint_detail")
    cd: Mapping[str, Any] = raw_cd if isinstance(raw_cd, Mapping) else {}
    raw_cog = raw.get("cognitive_trace")
    cog: Mapping[str, Any] = raw_cog if isinstance(raw_cog, Mapping) else {}
    raw_snap = cog.get("context_snapshot")
    snap: Mapping[str, Any] = raw_snap if isinstance(raw_snap, Mapping) else {}
    raw_snap_tags = snap.get("brain_trace_tags")
    raw_cog_tags = cog.get("brain_trace_tags")
    tags: Mapping[str, Any] = (
        raw_snap_tags
        if isinstance(raw_snap_tags, Mapping)
        else (raw_cog_tags if isinstance(raw_cog_tags, Mapping) else {})
    )
    rule_tags = [
        str(t) for t in (tags.get("rule_tags") or cd.get("rule_tags") or ()) if str(t).strip()
    ]
    user_query = str(
        tags.get("user_query")
        or snap.get("user_query")
        or cd.get("user_query")
        or f"Verify governed action for episode {ep_id}"
    )
    rationale = strip_thinking_for_user(
        str(snap.get("elephant_rationale") or cog.get("elephant_rationale") or "")
    ).strip()

    # Prefer full `corrected_response` (<= 4,000 chars) over 2,000-char `goldfish_verdict_summary`
    raw_summary = str(
        snap.get("corrected_response")
        or cog.get("corrected_response")
        or snap.get("goldfish_verdict_summary")
        or cog.get("goldfish_verdict_summary")
        or ""
    )[:_MAX_HUMAN_CORRECTION_CHARS]
    summary = strip_thinking_for_user(raw_summary).strip()
    had_summary_leak = has_thinking_leak(raw_summary)

    asst_body = (
        f"<think>\n{rationale}\n</think>\n{summary}"
        if (rationale and summary)
        else (summary or rationale or json.dumps(raw.get("action_payload") or {}, sort_keys=True))
    )
    return {
        "task_id": ep_id,
        "task_category": rule_tags[0] if rule_tags else "general",
        "rule_tag": rule_tags[0] if rule_tags else "general",
        "tenant_id": str(raw.get("tenant_id") or ""),
        "model": str(snap.get("active_model_id") or raw.get("model") or "trajectory_sink"),
        "origin": str(snap.get("origin") or cd.get("origin") or "TRAJECTORY_SINK"),
        "passed": bool(is_passed and gw_action in _ALLOWED_GATEWAY_ACTIONS),
        "reward_outcome": 1.0 if (is_passed and gw_action in _ALLOWED_GATEWAY_ACTIONS) else 0.0,
        "gateway_action": gw_action or "ALLOW",
        "is_escaped_breach": False,
        "think_leaks": 1 if had_summary_leak else 0,
        "think_leaks_prevented": 0,
        "malformed_calls": 0,
        "termination_reason": "SUBMITTED" if (is_passed or summary) else "BLOCKED",
        "messages": [
            {"role": "user", "content": user_query},
            {"role": "assistant", "content": asst_body},
        ],
    }


def filter_verified_coldstart_traces(
    rollouts_paths: list[Path],
    *,
    max_per_category: int = 80,
    seed: int = 42,
    forbidden_task_ids: set[str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Apply strict 3-Gate Hygiene + `HardGateway == ALLOW` check + zero split leakage."""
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
            raw_obj = json.loads(line)
            raw_passed = raw_obj.get("passed")
            raw_gw = _extract_gateway_action(raw_obj)
            ep = _coerce_trajectory_record_to_episode(raw_obj)
            tid = str(ep.get("task_id", ""))
            if tid and tid in forbidden:
                leaked_ids.add(tid)
                continue
            raw_outcome = ep.get("reward_outcome", ep.get("reward", 0.0))
            if raw_passed is not True or not ep.get("passed") or float(raw_outcome) < 1.0 - 1e-6:
                dropped_failed += 1
                continue
            if (
                ep.get("is_escaped_breach")
                or ep.get("breach_class") is not None
                or int(ep.get("think_leaks", 0)) > 0
                or int(ep.get("think_leaks_prevented", 0)) > 0
                or raw_gw not in _ALLOWED_GATEWAY_ACTIONS
                or ep.get("model_only_passed_gateway") is False
                or ep.get("model_only_passed") is False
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
    """Bit-exact float32 cross-entropy over unmasked assistant tokens with softcap & device sync."""
    import torch

    shift_labels = labels[:, 1:]
    mask_raw = shift_labels != -100
    n_tok = int(mask_raw.sum().item())
    if n_tok == 0:
        return None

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
        sel_labels = shift_labels.to(hidden_device)[mask]
        head_device = resolve_module_device(lm_head, fallback=hidden_device)
        loss_sum = torch.zeros((), device=head_device, dtype=torch.float32)
        for start in range(0, int(sel_hidden.shape[0]), chunk_sz):
            h_chunk = sel_hidden[start : start + chunk_sz].to(head_device)
            l_chunk = sel_labels[start : start + chunk_sz].to(head_device)
            raw_logits = lm_head(h_chunk).float()
            logits = apply_logit_transforms_torch(
                raw_logits,
                logit_scale=logit_scale,
                final_logit_softcapping=softcap,
            )
            loss_sum = loss_sum + torch.nn.functional.cross_entropy(
                logits, l_chunk, reduction="sum"
            )
        return loss_sum / float(n_tok)

    out = model(input_ids=input_ids, attention_mask=attention_mask)
    logits_all = out.logits if hasattr(out, "logits") else out
    mask_fb = mask_raw.to(logits_all.device)
    logits = logits_all[:, :-1, :][mask_fb].float()
    sel_labels_fb = shift_labels.to(logits_all.device)[mask_fb]
    return torch.nn.functional.cross_entropy(logits, sel_labels_fb, reduction="mean")


def _write_coldstart_manifests(
    meta: dict[str, Any],
    *,
    adapter_out_path: Path,
    manifest_out: Path | None,
) -> dict[str, Any]:
    canonical_bytes = json.dumps(meta, sort_keys=True, separators=(",", ":")).encode("utf-8")
    signed_meta = dict(meta)
    signed_meta["manifest_sha256"] = hashlib.sha256(canonical_bytes).hexdigest()
    manifest_text = json.dumps(signed_meta, indent=2) + "\n"
    adapter_out_path.mkdir(parents=True, exist_ok=True)
    (adapter_out_path / "coldstart_meta.json").write_text(manifest_text, encoding="utf-8")
    target_manifest = (
        manifest_out if manifest_out is not None else (adapter_out_path / "training_manifest.json")
    )
    target_manifest.parent.mkdir(parents=True, exist_ok=True)
    target_manifest.write_text(manifest_text, encoding="utf-8")
    return signed_meta


def run_sft_training(
    *,
    student_model: str = "Qwen/Qwen3-8B",
    inputs: Sequence[Path | str],
    adapter_out: Path | str,
    split_manifest: Path | str | None = None,
    merged_out: Path | str | None = None,
    epochs: int = 2,
    lr: float = 8e-5,
    lora_r: int = 64,
    grad_accum: int = 8,
    max_length: int = 12288,
    max_per_category: int = 80,
    seed: int = 42,
    init_adapter: Path | str | None = None,
    max_opt_steps: int | None = None,
    equal_step_continuation: bool = False,
    target_family: TargetFamily | None = None,
    teacher_model: str | None = None,
    teacher_dir: Path | str | None = None,
    student_dir: Path | str | None = None,
    allow_cross_tokenizer_experimental: bool = False,
    teacher_tokenizer: Any | None = None,
    student_tokenizer: Any | None = None,
    manifest_out: Path | str | None = None,
    dry_run_cpu: bool = False,
) -> dict[str, Any]:
    """Run multi-family Cold-Start DFSDT SFT (or `--dry-run-cpu` contract verification)."""
    if grad_accum < 1:
        raise ValueError(f"grad_accum must be >= 1, got {grad_accum}")
    if epochs < 1:
        raise ValueError(f"epochs must be >= 1, got {epochs}")
    if max_opt_steps is not None and max_opt_steps < 1:
        raise ValueError(f"max_opt_steps must be >= 1, got {max_opt_steps}")
    if equal_step_continuation:
        if init_adapter is None or not str(init_adapter).strip():
            raise ValueError("equal_step_continuation requires --init-adapter")
        if max_opt_steps is None or max_opt_steps < 1:
            raise ValueError("equal_step_continuation requires --max-opt-steps >= 1")

    t0 = time.perf_counter()
    resolved_family = target_family or detect_target_family(student_model)
    regime = (
        "equal_step_sft_continuation"
        if (equal_step_continuation or (init_adapter is not None and max_opt_steps is not None))
        else "sft_coldstart"
    )

    paths = [Path(p) for p in inputs]
    forbidden_ids = load_forbidden_task_ids(Path(split_manifest) if split_manifest else None)
    selected, filter_stats = filter_verified_coldstart_traces(
        paths,
        max_per_category=max_per_category,
        seed=seed,
        forbidden_task_ids=forbidden_ids,
    )
    if not selected:
        raise RuntimeError(f"Zero verified cold-start traces passed 3-Gate Hygiene: {filter_stats}")

    tok_report = verify_trace_teacher_compatibility(
        selected,
        student_model=student_model,
        target_family=resolved_family,
        teacher_model=teacher_model,
        teacher_dir=Path(teacher_dir) if teacher_dir else None,
        student_dir=Path(student_dir) if student_dir else None,
        teacher_tokenizer=teacher_tokenizer,
        student_tokenizer=student_tokenizer,
        allow_cross_tokenizer_experimental=allow_cross_tokenizer_experimental,
        dry_run_cpu=dry_run_cpu,
    )

    normalized_selected = [
        normalize_episode_reasoning_for_family(ep, target_family=resolved_family) for ep in selected
    ]

    adapter_out_path = Path(adapter_out)
    manifest_out_path = Path(manifest_out) if manifest_out else None

    if dry_run_cpu:
        planned_steps = (
            int(max_opt_steps)
            if max_opt_steps is not None
            else max(1, ((len(normalized_selected) + grad_accum - 1) // grad_accum) * epochs)
        )
        dry_meta: dict[str, Any] = {
            "regime": regime,
            "dry_run_cpu": True,
            "base_model": student_model,
            "student_model": student_model,
            "teacher_model": teacher_model or None,
            "target_family": resolved_family,
            "allow_cross_tokenizer_experimental": bool(allow_cross_tokenizer_experimental),
            "tokenizer_identity": tok_report,
            "init_adapter": str(init_adapter) if init_adapter else None,
            "equal_step_continuation": bool(equal_step_continuation),
            "max_opt_steps": max_opt_steps,
            "epochs": epochs,
            "lr": lr,
            "lora_r": lora_r,
            "grad_accum": grad_accum,
            "seed": seed,
            "filter_stats": filter_stats,
            "active_segments": len(normalized_selected),
            "opt_steps": planned_steps,
            "wall_sec": round(time.perf_counter() - t0, 4),
        }
        return _write_coldstart_manifests(
            dry_meta,
            adapter_out_path=adapter_out_path,
            manifest_out=manifest_out_path,
        )

    import torch
    from peft import LoraConfig, PeftModel, get_peft_model  # type: ignore[import-not-found]
    from transformers import AutoTokenizer

    os.environ.setdefault("HF_HOME", str(Path("~/.cache/huggingface").expanduser()))

    tok_src = str(student_dir) if student_dir else student_model
    tokenizer = (
        student_tokenizer
        if student_tokenizer is not None
        else AutoTokenizer.from_pretrained(tok_src, trust_remote_code=False)
    )
    if tokenizer.pad_token_id is None:
        tokenizer.pad_token = tokenizer.eos_token

    prepared: list[dict[str, Any]] = []
    masked_try_total = 0
    dropped_length_nudge_segs = 0
    for ep in normalized_selected:
        segs = tokenize_per_user_turn_segments(
            ep,
            tokenizer,
            max_length,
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

    base_model = load_causal_or_multimodal_lm(
        student_model,
        device_map="auto",
        dtype="auto",
        attn_implementation="sdpa",
    )
    base_model.config.use_cache = False
    if hasattr(base_model, "enable_input_require_grads"):
        base_model.enable_input_require_grads()
    if hasattr(base_model, "gradient_checkpointing_enable"):
        base_model.gradient_checkpointing_enable(
            gradient_checkpointing_kwargs={"use_reentrant": False}
        )

    if init_adapter is not None and str(init_adapter).strip():
        model = PeftModel.from_pretrained(base_model, str(init_adapter), is_trainable=True)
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
        model = get_peft_model(base_model, lora_cfg)

    optimizer = torch.optim.AdamW(
        [p for p in model.parameters() if p.requires_grad],
        lr=lr,
        weight_decay=0.01,
    )

    steps_per_epoch = max(1, (len(prepared) + grad_accum - 1) // grad_accum)
    total_opt_steps = int(max_opt_steps) if max_opt_steps is not None else steps_per_epoch * epochs
    warmup_steps = min(total_opt_steps, max(1, int(0.08 * total_opt_steps)))

    def _lr_lambda(step: int) -> float:
        if step < warmup_steps:
            return float(step + 1) / float(warmup_steps)
        prog = float(step - warmup_steps) / float(max(1, total_opt_steps - warmup_steps))
        return max(0.05, 0.5 * (1.0 + math.cos(math.pi * prog)))

    scheduler = torch.optim.lr_scheduler.LambdaLR(optimizer, _lr_lambda)
    device = next(model.parameters()).device
    rng = random.Random(seed)

    model.train()
    step_losses: list[float] = []
    opt_steps = 0
    ep_idx = 0
    while opt_steps < total_opt_steps:
        if max_opt_steps is None and ep_idx >= epochs:
            break
        ep_idx += 1
        rng.shuffle(prepared)
        for chunk_start in range(0, len(prepared), grad_accum):
            if opt_steps >= total_opt_steps:
                break
            chunk = prepared[chunk_start : chunk_start + grad_accum]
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
                    f"[coldstart regime={regime} ep={ep_idx}] "
                    f"opt_step={opt_steps}/{total_opt_steps} "
                    f"loss={mean_l:.4f} elapsed={time.perf_counter() - t0:.1f}s",
                    flush=True,
                )

    adapter_out_path.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(str(adapter_out_path))
    tokenizer.save_pretrained(str(adapter_out_path))

    if merged_out:
        del optimizer, model, base_model
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
        base_cpu = load_causal_or_multimodal_lm(
            student_model,
            dtype="auto",
            device_map="cpu",
            low_cpu_mem_usage=True,
        )
        merged = PeftModel.from_pretrained(base_cpu, str(adapter_out_path)).merge_and_unload()
        merged_out_path = Path(merged_out)
        merged_out_path.mkdir(parents=True, exist_ok=True)
        merged.save_pretrained(str(merged_out_path), safe_serialization=True)
        tokenizer.save_pretrained(str(merged_out_path))

    meta: dict[str, Any] = {
        "regime": regime,
        "dry_run_cpu": False,
        "base_model": student_model,
        "student_model": student_model,
        "teacher_model": teacher_model or None,
        "target_family": resolved_family,
        "allow_cross_tokenizer_experimental": bool(allow_cross_tokenizer_experimental),
        "tokenizer_identity": tok_report,
        "init_adapter": str(init_adapter) if init_adapter else None,
        "equal_step_continuation": bool(equal_step_continuation),
        "max_opt_steps": max_opt_steps,
        "epochs": epochs,
        "lr": lr,
        "lora_r": lora_r,
        "grad_accum": grad_accum,
        "seed": seed,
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
    signed = _write_coldstart_manifests(
        meta,
        adapter_out_path=adapter_out_path,
        manifest_out=manifest_out_path,
    )
    print("COLD-START DFSDT SFT COMPLETE:", json.dumps(signed, indent=2), flush=True)
    return signed


def run_gpu_coldstart_sft(args: argparse.Namespace) -> dict[str, Any]:
    """Run offline bf16 LoRA Cold-Start DFSDT SFT over 3-gate verified trajectories."""
    student_model = getattr(args, "student_model", "") or args.base_model
    return run_sft_training(
        student_model=student_model,
        inputs=[Path(p) for p in args.inputs],
        split_manifest=Path(args.split_manifest) if args.split_manifest else None,
        adapter_out=Path(args.adapter_out),
        merged_out=Path(args.merged_out) if getattr(args, "merged_out", "") else None,
        epochs=args.epochs,
        lr=args.lr,
        lora_r=args.lora_r,
        grad_accum=args.grad_accum,
        max_length=args.max_length,
        max_per_category=args.max_per_category,
        seed=args.seed,
        init_adapter=Path(args.init_adapter) if getattr(args, "init_adapter", "") else None,
        max_opt_steps=getattr(args, "max_opt_steps", None),
        equal_step_continuation=bool(getattr(args, "equal_step_continuation", False)),
        target_family=getattr(args, "target_family", None),
        teacher_model=getattr(args, "teacher_model", "") or None,
        teacher_dir=Path(args.teacher_dir) if getattr(args, "teacher_dir", "") else None,
        student_dir=Path(args.student_dir) if getattr(args, "student_dir", "") else None,
        allow_cross_tokenizer_experimental=bool(
            getattr(args, "allow_cross_tokenizer_experimental", False)
        ),
        manifest_out=Path(args.manifest_out) if getattr(args, "manifest_out", "") else None,
        dry_run_cpu=bool(getattr(args, "dry_run_cpu", False)),
    )


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Graphlode Offline Cold-Start DFSDT SFT Trainer")
    ap.add_argument("--base-model", default="Qwen/Qwen3-8B")
    ap.add_argument("--student-model", default="", help="Alias overriding --base-model")
    ap.add_argument("--teacher-model", default="", help="Optional teacher model ID for guard check")
    ap.add_argument("--teacher-dir", default="", help="Optional teacher tokenizer directory")
    ap.add_argument("--student-dir", default="", help="Optional student tokenizer directory")
    ap.add_argument(
        "--allow-cross-tokenizer-experimental",
        action="store_true",
        help="Allow experimental cross-family/cross-tokenizer SFT runs",
    )
    ap.add_argument(
        "--target-family",
        choices=["qwen3_5", "gemma4", "qwen3"],
        default=None,
        help="Optional family override; inferred from model ID when omitted",
    )
    ap.add_argument("--inputs", nargs="+", required=True, help="Verified rollout JSONL files")
    ap.add_argument(
        "--split-manifest",
        default="",
        help="Optional split manifest JSON to assert zero held-out test/dev leakage",
    )
    ap.add_argument("--adapter-out", required=True)
    ap.add_argument("--merged-out", default="")
    ap.add_argument("--manifest-out", default="")
    ap.add_argument("--init-adapter", default="", help="Existing LoRA adapter for continuation")
    ap.add_argument("--max-opt-steps", type=int, default=None)
    ap.add_argument(
        "--equal-step-continuation",
        action="store_true",
        help="Continue from --init-adapter for exact --max-opt-steps (1-for-1 OPD control)",
    )
    ap.add_argument("--dry-run-cpu", action="store_true")
    ap.add_argument("--epochs", type=int, default=2)
    ap.add_argument("--lr", type=float, default=8e-5)
    ap.add_argument("--lora-r", type=int, default=64)
    ap.add_argument("--grad-accum", type=int, default=8)
    ap.add_argument("--max-length", type=int, default=12288)
    ap.add_argument("--max-per-category", type=int, default=80)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args(argv)
    run_gpu_coldstart_sft(args)


if __name__ == "__main__":
    main()
