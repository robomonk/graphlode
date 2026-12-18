"""CPU unit tests for offline Slow-Loop student training, hygiene, masking, GRPO & GPU staging."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scripts.evals.run_gpu_spike_ablations import build_full_gpu_ablation_plan
from scripts.training.build_datasets import build_student_datasets, strip_savepoint_blocks
from scripts.training.grpo_core import (
    compute_group_advantages,
    compute_sequential_milestone_score,
    grpo_clipped_surrogate_loss,
    score_rollout,
)
from scripts.training.hygiene_filter import (
    HygieneConfig,
    convert_brain_trajectories_to_training_rows,
    filter_trajectories,
    inspect_trajectory,
)
from scripts.training.sft_masking import (
    find_failed_try_assistant_indices,
    tokenize_per_user_turn_segments,
    tokenize_with_assistant_mask,
)
from scripts.training.train_grpo import run_cpu_dry_run


class _StubChatTokenizer:
    """Minimal deterministic ChatML tokenizer stub for CPU masking verification."""

    chat_template = "loop.index0 > ns.last_query_index"

    def __init__(self) -> None:
        self._vocab: dict[str, int] = {"<|im_start|>": 1, "<|im_end|>": 2, "assistant\n": 3}

    def _id(self, tok: str) -> int:
        if tok not in self._vocab:
            self._vocab[tok] = len(self._vocab) + 1
        return self._vocab[tok]

    def convert_tokens_to_ids(self, tok: str) -> int | None:
        return self._vocab.get(tok)

    def encode(self, text: str, add_special_tokens: bool = False) -> list[int]:
        if text == "assistant\n":
            return [3]
        return [self._id(w) for w in text.split()]

    def apply_chat_template(
        self,
        messages: list[dict[str, Any]],
        *,
        tokenize: bool = False,
        add_generation_prompt: bool = False,
        **kwargs: Any,
    ) -> str:
        parts: list[str] = []
        for m in messages:
            role = m["role"]
            body = str(m.get("content") or "")
            if m.get("tool_calls"):
                body = f"{body} CALL:{m['tool_calls'][0]['function']['name']}".strip()
            parts.append(f"<|im_start|> {role}\n {body} <|im_end|>")
        return " ".join(parts)

    def __call__(
        self,
        text: str,
        *,
        truncation: bool = True,
        max_length: int = 4096,
        add_special_tokens: bool = False,
    ) -> dict[str, list[int]]:
        ids: list[int] = []
        for tok in text.split():
            if tok == "assistant":
                ids.append(3)
            else:
                ids.append(self._id(tok))
        ids = ids[:max_length]
        return {"input_ids": ids, "attention_mask": [1] * len(ids)}


def test_brain_trajectory_sink_to_hygiene_and_student_datasets(tmp_path: Path) -> None:
    """End-to-end CPU check: TrajectorySink -> trace tags -> AM-Distill 3-gate -> Arm 3a/3b."""
    sink_rows = [
        # Episode 1: Blocked on volume_discount_cap, backtracked, then passed
        {
            "episode_id": "ep_disc_1",
            "tenant_id": "acme_corp",
            "attempt_index": 0,
            "verdict": "BLOCKED",
            "committed": False,
            "sqlstate": "GL010",
            "remediation_hint": "Discount exceeds 10% cap for qty 10.",
            "proposed_request": {
                "line_items": [{"product_id": "P1", "quantity": 10, "discount_pct": 25}]
            },
            "cognitive_trace": {
                "elephant_rationale": "Try 25% discount first.",
                "brain_trace_tags": {
                    "user_query": "Quote 10 units of P1 at 25% discount",
                    "rule_tags": ["volume_discount_cap"],
                    "violation_codes": ["CB_TIERED_CAP_EXCEEDED"],
                    "sop_levels": ["LEVEL_1_POLICY_DOC", "LEVEL_2_EMPIRICAL_RECONCILED"],
                    "policy_fingerprint_sha256": "a" * 64,
                },
            },
        },
        {
            "episode_id": "ep_disc_1",
            "tenant_id": "acme_corp",
            "attempt_index": 1,
            "verdict": "PASSED",
            "committed": True,
            "proposed_request": {
                "line_items": [{"product_id": "P1", "quantity": 10, "discount_pct": 10}]
            },
            "cognitive_trace": {
                "elephant_rationale": "Reduced discount to compliant 10% cap.",
                "goldfish_verdict_summary": "Approved quote for 10 units of P1 at 10%.",
                "brain_trace_tags": {
                    "rule_tags": ["volume_discount_cap"],
                    "violation_codes": [],
                    "sop_levels": ["LEVEL_1_POLICY_DOC"],
                    "policy_fingerprint_sha256": "a" * 64,
                },
            },
        },
        # Episode 2: Clean zero-error pass
        {
            "episode_id": "ep_clean_2",
            "tenant_id": "acme_corp",
            "attempt_index": 0,
            "verdict": "PASSED",
            "committed": True,
            "proposed_request": {
                "line_items": [{"product_id": "P1", "quantity": 5, "discount_pct": 5}]
            },
            "cognitive_trace": {
                "elephant_rationale": "5 units qualifies for 5% discount.",
                "goldfish_verdict_summary": "Approved 5 units of P1 at 5%.",
                "brain_trace_tags": {
                    "user_query": "Quote 5 units of P1 at 5% discount",
                    "rule_tags": ["volume_discount_cap"],
                    "violation_codes": [],
                    "sop_levels": ["LEVEL_1_POLICY_DOC"],
                    "policy_fingerprint_sha256": "a" * 64,
                },
            },
        },
    ]

    training_rows = convert_brain_trajectories_to_training_rows(
        sink_rows, system_prompt="# Compiled Company Brain Skill"
    )
    assert len(training_rows) == 2
    rec_ep = next(r for r in training_rows if r["task_id"] == "ep_disc_1")
    assert rec_ep["savepoint_blocked_count"] == 1
    assert rec_ep["rule_tags"] == ["volume_discount_cap"]
    assert "LEVEL_2_EMPIRICAL_RECONCILED" in rec_ep["sop_levels"]

    # Gate 1+2 hygiene inspection & Gate 3 filtering
    diag = inspect_trajectory(rec_ep, HygieneConfig(require_think_tags=True))
    assert diag["passed_gates_1_2"] is True
    assert diag["primary_code"] == "volume_discount_cap"

    kept, report = filter_trajectories(training_rows, HygieneConfig(require_think_tags=True))
    assert len(kept) == 2
    assert report["kept_clean_count"] == 1
    assert report["kept_recovery_count"] == 1

    # Arm 3a (Golden SFT) strips [SAVEPOINT_BLOCKED:*], Arm 3b (DFSDT) keeps recovery + rule_tags
    stats = build_student_datasets(training_rows, out_dir=tmp_path / "ds")
    assert stats["arm3a_golden_rows"] == 2
    assert stats["arm3b_dfsdt_rows"] == 2
    assert stats["rule_tag_distribution"]["volume_discount_cap"] == 2

    golden_text = (tmp_path / "ds" / "arm3a_golden.jsonl").read_text(encoding="utf-8")
    golden = [json.loads(line) for line in golden_text.splitlines() if line.strip()]
    dfsdt = [
        json.loads(line)
        for line in (tmp_path / "ds" / "arm3b_dfsdt.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    g_rec = next(r for r in golden if r["task_id"] == "ep_disc_1")
    d_rec = next(r for r in dfsdt if r["task_id"] == "ep_disc_1")
    assert all(
        not str(m.get("content", "")).startswith("[SAVEPOINT_BLOCKED:") for m in g_rec["messages"]
    )
    assert any(
        str(m.get("content", "")).startswith("[SAVEPOINT_BLOCKED: CB_TIERED_CAP_EXCEEDED")
        for m in d_rec["messages"]
    )

    # Failed-<TRY> masking zeroes out bad attempt while keeping recovery turn supervised
    failed_idx = find_failed_try_assistant_indices(d_rec["messages"])
    assert failed_idx == {0}
    tok = _StubChatTokenizer()
    masked = tokenize_with_assistant_mask(d_rec, tok, max_length=512, mask_failed_try=True)
    assert masked["masked_failed_try_turns"] == 1
    assert masked["supervised_assistant_turns"] == 2

    segs = tokenize_per_user_turn_segments(d_rec, tok, max_length=512, mask_failed_try=True)
    assert len(segs) == 1
    assert segs[0]["masked_failed_try_turns"] == 1

    # Non-train split triggers leakage guard
    with pytest.raises(RuntimeError, match="LEAKAGE GUARD"):
        build_student_datasets([{**rec_ep, "split": "test"}], out_dir=tmp_path / "leak")

    stripped = strip_savepoint_blocks(d_rec["messages"], replacement_system_prompt="SYS")
    assert stripped[0]["content"] == "SYS"


def test_grpo_core_milestones_kl_and_cpu_dry_run() -> None:
    """Verify RLKD sequential milestones, anti-reward-hacking dominance, and Schulman k3 KL."""
    assert compute_sequential_milestone_score(
        [
            {"milestone": "ACTION_COMMITTED", "allowed": True},
            {"milestone": "EVIDENCE_RETRIEVED", "allowed": True},
        ],
        ["EVIDENCE_RETRIEVED", "POLICY_VERIFIED", "ACTION_COMMITTED"],
    ) == round(1 / 3, 6)
    advs = compute_group_advantages([1.3, 1.1, 0.2])
    assert advs[0] > advs[1] > 0 > advs[2]
    assert compute_group_advantages([1.0, 1.0]) == [0.0, 0.0]

    bd_clean = score_rollout(
        {
            "reward": 1.0,
            "savepoint_blocked_codes": [],
            "milestone_events": [
                {"milestone": "EVIDENCE_RETRIEVED", "allowed": True},
                {"milestone": "POLICY_VERIFIED", "allowed": True},
                {"milestone": "ACTION_COMMITTED", "allowed": True},
            ],
            "messages": [{"role": "assistant", "content": "<think>ok</think> done"}],
        },
        domain="company_brain",
    )
    bd_rec = score_rollout(
        {
            "reward": 1.0,
            "savepoint_blocked_codes": ["CB_TIERED_CAP_EXCEEDED"],
            "milestone_events": [
                {"milestone": "EVIDENCE_RETRIEVED", "allowed": True},
                {"milestone": "POLICY_VERIFIED", "allowed": True},
                {"milestone": "ACTION_COMMITTED", "allowed": True},
            ],
            "messages": [{"role": "assistant", "content": "<think>fixed</think> done"}],
        },
        domain="company_brain",
    )
    assert bd_clean.total > bd_rec.total

    loss_res = grpo_clipped_surrogate_loss(
        [-1.0, -0.8], [-1.0, -0.8], [-1.0, -0.8], advantage=1.0, kl_beta=0.001
    )
    assert loss_res["kl_k3"] == 0.0

    dry_res = run_cpu_dry_run(domain="company_brain")
    assert dry_res["anti_hacking_verified"] is True
    assert dry_res["active_groups"] == 1
    assert dry_res["skipped_zero_var_groups"] == 1


def test_gpu_spike_ablation_manifest_plan_only() -> None:
    """Verify all prior GPU spike arms are declaratively staged without invoking GPUs."""
    plan = build_full_gpu_ablation_plan(
        spike_repo=Path("/tmp/fake_spike"),
        results_dir=Path("/tmp/fake_results"),
        workers=16,
    )
    phases = {arm.phase for arm in plan}
    assert phases == {"spike1", "gate2a", "gate2b", "gate2c"}
    assert len(plan) == 16
    assert sum(arm.episodes for arm in plan) == 3650
