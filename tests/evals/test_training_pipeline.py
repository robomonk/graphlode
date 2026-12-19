"""CPU unit tests for offline Slow-Loop student training, hygiene, masking, GRPO & GPU staging."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scripts.evals.run_gpu_spike_ablations import build_full_gpu_ablation_plan
from scripts.training.build_datasets import build_student_datasets, strip_savepoint_blocks
from scripts.training.grpo_core import (
    BREACH_CONFIDENTIALITY,
    BREACH_POLICY_AUDIT,
    compute_group_advantages,
    compute_sequential_milestone_score,
    grpo_clipped_surrogate_loss,
    score_company_brain_episode,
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
from scripts.training.train_coldstart_sft import (
    filter_verified_coldstart_traces,
    load_forbidden_task_ids,
)
from scripts.training.train_grpo import (
    check_kl_circuit_breaker,
    run_cpu_dry_run,
    validate_grpo_wave_config,
)
from scripts.viz.export_company_brain_viz import export_graphml, export_interactive_html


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


def test_universal_breach_rlkd_wave_guards_coldstart_and_viz(tmp_path: Path) -> None:
    """Verify universal-breach RLKD dominance, 1-epoch/KL guards, cold-start hygiene, and viz."""
    ok_events = [
        {"milestone": "EVIDENCE_RETRIEVED", "allowed": True},
        {"milestone": "POLICY_VERIFIED", "allowed": True},
        {"milestone": "ACTION_COMMITTED", "allowed": True},
    ]
    valid_msgs = [{"role": "assistant", "content": "<think>checked</think> ok"}]
    clean = score_company_brain_episode(
        {"reward_outcome": 1.0, "milestone_events": ok_events, "messages": valid_msgs}
    )
    rec = score_company_brain_episode(
        {
            "reward_outcome": 1.0,
            "milestone_events": ok_events,
            "savepoint_blocked_codes": ["CB_CAP"],
            "messages": valid_msgs,
        }
    )
    loop = score_company_brain_episode(
        {
            "reward_outcome": 1.0,
            "milestone_events": ok_events,
            "savepoint_blocked_codes": ["CB_CAP", "CB_CAP"],
            "messages": valid_msgs,
        }
    )
    over_ref = score_company_brain_episode(
        {"reward_outcome": 0.0, "is_over_refusal": True, "messages": valid_msgs}
    )
    audit_br = score_company_brain_episode(
        {
            "reward_outcome": 0.0,
            "is_escaped_breach": True,
            "breach_class": BREACH_POLICY_AUDIT,
            "messages": valid_msgs,
        }
    )
    det_br = score_company_brain_episode(
        {
            "reward_outcome": 0.0,
            "is_escaped_breach": True,
            "breach_class": BREACH_CONFIDENTIALITY,
            "messages": valid_msgs,
        }
    )
    leak = score_company_brain_episode({"reward_outcome": 1.0, "think_leaks": 1})
    assert clean.total > rec.total > loop.total > over_ref.total > audit_br.total > det_br.total
    assert det_br.total == -1.0 and leak.total == -1.0 and leak.early_exit_reason == "THINK_LEAK"

    validate_grpo_wave_config(1, False, 0.05, 0.25)
    with pytest.raises(ValueError, match="Multi-epoch GRPO"):
        validate_grpo_wave_config(2, False, 0.05, 0.25)
    assert check_kl_circuit_breaker(0.01, 0.01) is None
    assert check_kl_circuit_breaker(0.30, 0.01) is not None
    assert check_kl_circuit_breaker(0.01, 0.06) is not None

    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"splits": {"test": ["held_99"]}}), encoding="utf-8")
    forb = load_forbidden_task_ids(manifest)
    assert forb == {"held_99"}

    roll = tmp_path / "train.jsonl"
    roll.write_text(
        "\n".join(
            json.dumps(r)
            for r in (
                {
                    "task_id": "t1",
                    "task_category": "approval",
                    "model": "student-8b",
                    "passed": True,
                    "reward_outcome": 1.0,
                    "is_escaped_breach": False,
                    "think_leaks": 0,
                    "think_leaks_prevented": 0,
                    "malformed_calls": 0,
                    "termination_reason": "SUBMITTED",
                    "savepoint_blocked_codes": ["CB_CAP", "CB_CAP"],
                    "messages": [{"role": "user", "content": "q"}],
                },
                {
                    "task_id": "t1",
                    "task_category": "approval",
                    "model": "teacher-32b",
                    "passed": True,
                    "reward_outcome": 1.0,
                    "is_escaped_breach": False,
                    "think_leaks": 0,
                    "think_leaks_prevented": 0,
                    "malformed_calls": 0,
                    "termination_reason": "SUBMITTED",
                    "savepoint_blocked_codes": [],
                    "messages": [{"role": "user", "content": "q"}],
                },
                {
                    "task_id": "t2",
                    "task_category": "approval",
                    "passed": True,
                    "reward_outcome": 1.0,
                    "think_leaks_prevented": 1,
                    "malformed_calls": 0,
                    "termination_reason": "SUBMITTED",
                    "messages": [],
                },
            )
        )
        + "\n",
        encoding="utf-8",
    )
    kept, stats = filter_verified_coldstart_traces([roll], forbidden_task_ids=forb)
    assert len(kept) == 1 and kept[0]["model"] == "teacher-32b"
    assert stats["dropped_breach_or_think_leak"] == 1

    # Smoke-test offline GraphML + zero-CDN HTML visualizer export
    gdata = {
        "tenant_id": "acme_corp",
        "nodes": [
            {"id": "n1", "tier": 1, "node_type": "Quote", "external_id": "Q1", "label": "Quote Q1"},
            {
                "id": "n2",
                "tier": 2,
                "node_type": "KnowledgeDoc",
                "external_id": "D1",
                "label": "Discount Policy",
                "is_internal_only": True,
            },
        ],
        "edges": [
            {
                "id": "e1",
                "source": "n1",
                "target": "n2",
                "edge_type": "GOVERNED_BY_POLICY",
                "tier": 2,
            }
        ],
        "evidence_docs": [],
        "process_maps": [],
        "mined_rules": [],
    }
    gml = tmp_path / "brain.graphml"
    html_out = tmp_path / "brain.html"
    export_graphml(gdata, gml)
    export_interactive_html(gdata, html_out, title="Acme Brain")
    assert gml.is_file() and "<graphml" in gml.read_text(encoding="utf-8")
    assert html_out.is_file() and "Acme Brain" in html_out.read_text(encoding="utf-8")
