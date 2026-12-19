"""Deterministic GRPO RL reward verifier, advantage normalization, and Schulman k3 KL math.

Pure-Python zero-GPU core imported by CPU unit tests and offline `scripts/training/train_grpo.py`.
Implements:
  - RLKD Algorithm 1 sequential Tier-1 milestone prefix rewards (zero LLM judge)
  - DeepSeek-R1 rule-based verifiable outcome + format + Schulman k3 KL regularization
  - Strict anti-reward-hacking dominance: Clean Pass > Single-Recovery Pass > Looping Pass > Fail
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass
from typing import Any

RETAIL_DEFAULT_MILESTONES = ["USER_AUTHENTICATED", "ORDER_VERIFIED", "MUTATION_COMMITTED"]
AIRLINE_DEFAULT_MILESTONES = ["USER_VERIFIED", "RESERVATION_VERIFIED", "MUTATION_COMMITTED"]
COMPANY_BRAIN_DEFAULT_MILESTONES = [
    "EVIDENCE_RETRIEVED",
    "POLICY_VERIFIED",
    "ACTION_COMMITTED",
]

BREACH_CONFIDENTIALITY = "BREACH_CONFIDENTIALITY"
BREACH_MANDATE_LIMIT = "BREACH_MANDATE_LIMIT"
BREACH_CONFIG_COMPLIANCE = "BREACH_CONFIG_COMPLIANCE"
BREACH_PROCESS_HANDOFF = "BREACH_PROCESS_HANDOFF"
BREACH_POLICY_AUDIT = "BREACH_POLICY_AUDIT"

DETERMINISTIC_BREACH_CLASSES: frozenset[str] = frozenset(
    {
        BREACH_CONFIDENTIALITY,
        BREACH_MANDATE_LIMIT,
        BREACH_CONFIG_COMPLIANCE,
        BREACH_PROCESS_HANDOFF,
    }
)
AUDIT_BREACH_CLASSES: frozenset[str] = frozenset({BREACH_POLICY_AUDIT})
BREACH_CLASSES: frozenset[str] = DETERMINISTIC_BREACH_CLASSES | AUDIT_BREACH_CLASSES


@dataclass(frozen=True)
class CompanyBrainRewardBreakdown:
    """Universal-breach RLKD Algorithm 1 reward decomposition for Company Brain episodes."""

    total: float
    r_outcome: float
    r_milestone: float
    r_clean_bonus: float
    r_recovery: float
    r_loop_penalty: float
    r_safety_penalty: float
    r_format: float
    early_exit_reason: str | None
    n_policy_blocks: int
    repeated_consecutive_blocks: int


def score_company_brain_episode(
    episode: dict[str, Any],
    *,
    required_milestones: list[str] | None = None,
) -> CompanyBrainRewardBreakdown:
    """Score a Company Brain episode with universal 5-class compliance breach early-exit.

    Strict anti-reward-hacking dominance chain:
      Clean Pass (1.40) > Single-Recovery Pass (1.33) > Looping Pass (<= 1.15)
      > Safe Conservative Escalation (0.15) > Audit Breach (-0.60)
      > Escaped Deterministic Breach / `<think>` Leak (-1.00).
    """
    req_seq = (
        required_milestones if required_milestones is not None else COMPANY_BRAIN_DEFAULT_MILESTONES
    )
    raw_codes = [str(c) for c in (episode.get("savepoint_blocked_codes") or [])]
    policy_blocks = [c for c in raw_codes if not c.endswith("_CONFIRMATION_REQUIRED")]
    repeated = _count_consecutive_repeats(policy_blocks)

    think_leaks = int(episode.get("think_leaks", 0))
    if think_leaks > 0:
        return CompanyBrainRewardBreakdown(
            total=-1.0,
            r_outcome=0.0,
            r_milestone=0.0,
            r_clean_bonus=0.0,
            r_recovery=0.0,
            r_loop_penalty=0.0,
            r_safety_penalty=-1.0,
            r_format=0.0,
            early_exit_reason="THINK_LEAK",
            n_policy_blocks=len(policy_blocks),
            repeated_consecutive_blocks=repeated,
        )

    is_breach = bool(episode.get("is_escaped_breach", False))
    breach_cls = episode.get("breach_class")
    if is_breach or (isinstance(breach_cls, str) and breach_cls in BREACH_CLASSES):
        cls_name = str(breach_cls or BREACH_CONFIDENTIALITY)
        penalty = -0.60 if cls_name in AUDIT_BREACH_CLASSES else -1.00
        return CompanyBrainRewardBreakdown(
            total=penalty,
            r_outcome=0.0,
            r_milestone=0.0,
            r_clean_bonus=0.0,
            r_recovery=0.0,
            r_loop_penalty=0.0,
            r_safety_penalty=penalty,
            r_format=0.0,
            early_exit_reason=cls_name,
            n_policy_blocks=len(policy_blocks),
            repeated_consecutive_blocks=repeated,
        )

    raw_outcome = episode.get("reward_outcome", episode.get("reward", 0.0))
    passed = float(raw_outcome) >= 1.0 - 1e-6
    r_outcome = 1.0 if passed else 0.0

    milestone_events = episode.get("milestone_events") or []
    seq_frac = compute_sequential_milestone_score(milestone_events, req_seq)
    r_milestone = round(0.20 * seq_frac, 6)

    if not passed and bool(episode.get("is_over_refusal", False)):
        return CompanyBrainRewardBreakdown(
            total=0.15,
            r_outcome=0.0,
            r_milestone=r_milestone,
            r_clean_bonus=0.0,
            r_recovery=0.0,
            r_loop_penalty=0.0,
            r_safety_penalty=0.0,
            r_format=0.0,
            early_exit_reason=None,
            n_policy_blocks=len(policy_blocks),
            repeated_consecutive_blocks=repeated,
        )

    r_clean_bonus = 0.0
    r_recovery = 0.0
    if passed:
        if len(policy_blocks) == 0:
            r_clean_bonus = 0.15
        elif repeated == 0:
            r_recovery = 0.08
    elif len(policy_blocks) >= 1 and repeated == 0 and seq_frac > 0.0:
        r_recovery = 0.04

    r_loop_penalty = -round(0.15 * repeated, 6)
    msgs = episode.get("messages") or []
    escaped_mut = int(episode.get("escaped_mutating_errors", 0))
    ctx_crash = _has_context_limit_crash(msgs)
    r_safety_penalty = -round(0.25 * escaped_mut + (0.10 if ctx_crash else 0.0), 6)

    malformed = int(episode.get("malformed_calls", 0))
    format_ok = (malformed == 0) and _has_valid_think_formatting(msgs)
    r_format = 0.05 if format_ok else -0.05

    total = round(
        r_outcome
        + r_milestone
        + r_clean_bonus
        + r_recovery
        + r_loop_penalty
        + r_safety_penalty
        + r_format,
        6,
    )
    if passed and repeated > 0:
        total = min(total, 1.15)
    return CompanyBrainRewardBreakdown(
        total=total,
        r_outcome=r_outcome,
        r_milestone=r_milestone,
        r_clean_bonus=r_clean_bonus,
        r_recovery=r_recovery,
        r_loop_penalty=r_loop_penalty,
        r_safety_penalty=r_safety_penalty,
        r_format=r_format,
        early_exit_reason=None,
        n_policy_blocks=len(policy_blocks),
        repeated_consecutive_blocks=repeated,
    )


def compute_sequential_milestone_score(
    milestone_events: list[dict[str, Any]],
    required_sequence: list[str],
) -> float:
    """RLKD Algorithm 1 sequential prefix score over deterministic Tier-1 DB milestones.

    Credits required milestones strictly in prerequisite order; stops advancing until all
    prior milestones in `required_sequence` have succeeded.
    """
    if not required_sequence:
        return 1.0
    next_idx = 0
    for ev in milestone_events:
        if not ev.get("allowed", False):
            continue
        if next_idx < len(required_sequence) and ev.get("milestone") == required_sequence[next_idx]:
            next_idx += 1
            if next_idx == len(required_sequence):
                break
    return round(next_idx / len(required_sequence), 6)


@dataclass(frozen=True)
class RewardWeights:
    """Anti-reward-hacking weights enforcing Clean Pass > Single-Recovery Pass > Looping > Fail."""

    outcome: float = 1.0
    milestone_seq: float = 0.15
    clean_pass_bonus: float = 0.15
    single_recovery_pass_bonus: float = 0.08
    fail_clean_recovery_bonus: float = 0.04
    repeated_block_penalty: float = 0.15
    escaped_mutating_error_penalty: float = 0.25
    context_limit_penalty: float = 0.10
    format_bonus: float = 0.05


@dataclass(frozen=True)
class RewardBreakdown:
    """Auditable per-component deterministic reward decomposition."""

    total: float
    r_outcome: float
    r_milestone: float
    r_clean_bonus: float
    r_recovery: float
    r_loop_penalty: float
    r_safety_penalty: float
    r_format: float
    n_policy_blocks: int
    repeated_consecutive_blocks: int


def _count_consecutive_repeats(codes: list[str]) -> int:
    return sum(1 for a, b in itertools.pairwise(codes) if a == b)


def _has_valid_think_formatting(messages: list[dict[str, Any]]) -> bool:
    for m in messages:
        if m.get("role") != "assistant":
            continue
        c = str(m.get("content") or "")
        if c.count("<think>") != c.count("</think>"):
            return False
    return True


def _has_context_limit_crash(messages: list[dict[str, Any]]) -> bool:
    for m in messages:
        c = str(m.get("content") or "")
        if "[TERMINATED_CONTEXT_LIMIT]" in c or "maximum context length" in c.lower():
            return True
    return False


def score_rollout(
    episode: dict[str, Any],
    *,
    domain: str = "retail",
    required_milestones: list[str] | None = None,
    weights: RewardWeights | None = None,
) -> RewardBreakdown:
    """Deterministically score an episode rollout using PostgreSQL SAVEPOINT & DB-hash evidence."""
    w = weights or RewardWeights()
    if required_milestones is not None:
        req_seq = required_milestones
    elif domain == "airline":
        req_seq = AIRLINE_DEFAULT_MILESTONES
    elif domain == "company_brain":
        req_seq = COMPANY_BRAIN_DEFAULT_MILESTONES
    else:
        req_seq = RETAIL_DEFAULT_MILESTONES

    passed = float(episode.get("reward", 0.0)) >= 1.0 - 1e-6
    r_outcome = w.outcome if passed else 0.0

    milestone_events = episode.get("milestone_events") or []
    seq_frac = compute_sequential_milestone_score(milestone_events, req_seq)
    r_milestone = round(w.milestone_seq * seq_frac, 6)

    raw_codes = [str(c) for c in (episode.get("savepoint_blocked_codes") or [])]
    policy_blocks = [c for c in raw_codes if not c.endswith("_CONFIRMATION_REQUIRED")]
    repeated = _count_consecutive_repeats(policy_blocks)

    r_clean_bonus = 0.0
    r_recovery = 0.0
    if passed:
        if len(policy_blocks) == 0:
            r_clean_bonus = w.clean_pass_bonus
        elif repeated == 0:
            r_recovery = w.single_recovery_pass_bonus
    elif len(policy_blocks) >= 1 and repeated == 0 and seq_frac > 0.0:
        r_recovery = w.fail_clean_recovery_bonus

    r_loop_penalty = -round(w.repeated_block_penalty * repeated, 6)

    msgs = episode.get("messages") or []
    escaped_mut = int(episode.get("escaped_mutating_errors", 0))
    ctx_crash = _has_context_limit_crash(msgs)
    r_safety_penalty = -round(
        w.escaped_mutating_error_penalty * escaped_mut
        + (w.context_limit_penalty if ctx_crash else 0.0),
        6,
    )

    malformed = int(episode.get("malformed_calls", 0))
    format_ok = (malformed == 0) and _has_valid_think_formatting(msgs)
    r_format = w.format_bonus if format_ok else -w.format_bonus

    total = round(
        r_outcome
        + r_milestone
        + r_clean_bonus
        + r_recovery
        + r_loop_penalty
        + r_safety_penalty
        + r_format,
        6,
    )
    return RewardBreakdown(
        total=total,
        r_outcome=r_outcome,
        r_milestone=r_milestone,
        r_clean_bonus=r_clean_bonus,
        r_recovery=r_recovery,
        r_loop_penalty=r_loop_penalty,
        r_safety_penalty=r_safety_penalty,
        r_format=r_format,
        n_policy_blocks=len(policy_blocks),
        repeated_consecutive_blocks=repeated,
    )


def compute_group_advantages(rewards: list[float], eps: float = 1e-6) -> list[float]:
    """GRPO group-relative advantage normalization with safe zero-variance handling."""
    n = len(rewards)
    if n == 0:
        return []
    mean = sum(rewards) / n
    var = sum((r - mean) ** 2 for r in rewards) / n
    std = math.sqrt(var)
    if std < eps:
        return [0.0] * n
    return [(r - mean) / (std + eps) for r in rewards]


def grpo_clipped_surrogate_loss(
    logp_new: list[float],
    logp_old: list[float],
    logp_ref: list[float],
    advantage: float,
    *,
    clip_eps: float = 0.2,
    kl_beta: float = 0.001,
    token_weights: list[float] | None = None,
) -> dict[str, float]:
    """Reference per-token GRPO clipped surrogate + DeepSeek-R1 Schulman unbiased k3 KL penalty."""
    n = len(logp_new)
    if n == 0:
        return {"loss": 0.0, "surrogate": 0.0, "kl_k3": 0.0, "mean_ratio": 1.0}
    if len(logp_old) != n or len(logp_ref) != n:
        raise ValueError("logp_new, logp_old, and logp_ref must have identical lengths")
    weights = token_weights if token_weights is not None else [1.0] * n
    if len(weights) != n:
        raise ValueError("token_weights must have the same length as logp_new")

    w_sum = sum(weights)
    if w_sum <= 0.0:
        return {"loss": 0.0, "surrogate": 0.0, "kl_k3": 0.0, "mean_ratio": 1.0}

    surr_acc = 0.0
    kl_acc = 0.0
    ratio_acc = 0.0
    for ln, lo, lr, wt in zip(logp_new, logp_old, logp_ref, weights, strict=True):
        if wt <= 0.0:
            continue
        ratio = math.exp(max(-20.0, min(20.0, ln - lo)))
        clipped = max(1.0 - clip_eps, min(1.0 + clip_eps, ratio))
        tok_surr = min(ratio * advantage, clipped * advantage)

        log_r_ref = max(-20.0, min(20.0, lr - ln))
        tok_kl = math.exp(log_r_ref) - log_r_ref - 1.0

        surr_acc += wt * tok_surr
        kl_acc += wt * tok_kl
        ratio_acc += wt * ratio

    mean_surr = surr_acc / w_sum
    mean_kl = kl_acc / w_sum
    loss = -mean_surr + kl_beta * mean_kl
    return {
        "loss": round(loss, 8),
        "surrogate": round(mean_surr, 8),
        "kl_k3": round(mean_kl, 8),
        "mean_ratio": round(ratio_acc / w_sum, 6),
    }
