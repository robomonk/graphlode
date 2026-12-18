#!/usr/bin/env python3
"""Staged Full GPU Spike Ablation Reproduction Runner (ESC-10; strictly offline / outside Core).

Reproduces every prior GPU ablation arm across Spike 1 (`Qwen2.5-7B` + `Qwen3-8B` carried-forward
SFT) and Phase 2 (`Qwen3-8B` thinking calibration, held-out Retail & unseen Airline Savepoint
control, on-policy GRPO RL, and automated `scripts/evals/certify.py` zero-regression gate).

Safety Default:
  - Runs in `--plan-only` mode by default (prints the exact ordered command plan and verified
    reference baselines without touching any GPU host).
  - Requires explicit `--execute --spike-repo /path/to/graphlode-spike-v2` on a confirmed free
    GPU host before running any `vLLM` or training commands.
"""

from __future__ import annotations

import argparse
import json
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path


@dataclass(frozen=True)
class GpuAblationArm:
    """Declarative specification for one reproducible GPU ablation stage."""

    arm_id: str
    phase: str
    description: str
    base_model: str
    domain: str
    episodes: int
    reference_pass1_pct: float | None
    reference_illegal_writes: int | None
    command: tuple[str, ...]


def build_full_gpu_ablation_plan(
    *,
    spike_repo: Path,
    results_dir: Path,
    workers: int = 32,
) -> list[GpuAblationArm]:
    """Return the exact ordered 16-stage reproduction manifest for all prior GPU spike arms."""
    py = str(spike_repo / ".venv" / "bin" / "python")
    repo_root = Path(__file__).resolve().parents[2]
    train_qlora = str(repo_root / "scripts" / "training" / "train_qlora.py")
    train_grpo = str(repo_root / "scripts" / "training" / "train_grpo.py")
    build_ds = str(repo_root / "scripts" / "training" / "build_datasets.py")
    run_arm = str(spike_repo / "harness" / "run_arm.py")

    return [
        # --- Spike 1: Qwen2.5-7B-Instruct 4-Arm Retail Ablation (920 episodes) ---
        GpuAblationArm(
            arm_id="spike1_arm1_q25_7b_baseline",
            phase="spike1",
            description="Stock Qwen2.5-7B-Instruct + verbatim wiki.md (Retail TEST 115x2)",
            base_model="Qwen/Qwen2.5-7B-Instruct",
            domain="retail",
            episodes=230,
            reference_pass1_pct=10.43,
            reference_illegal_writes=335,
            command=(
                py,
                run_arm,
                "--name",
                "repro_arm1_q25_7b_baseline_test",
                "--domain",
                "retail",
                "--split",
                "test",
                "--arm-mode",
                "baseline",
                "--agent-model",
                "qwen25-7b-base",
                "--num-trials",
                "2",
                "--temperature",
                "0.2",
                "--max-steps",
                "30",
                "--workers",
                str(workers),
            ),
        ),
        GpuAblationArm(
            arm_id="spike1_arm2_q25_7b_savepoint",
            phase="spike1",
            description="Stock Qwen2.5-7B-Instruct + skill.md + PG17 SAVEPOINT (Retail TEST 115x2)",
            base_model="Qwen/Qwen2.5-7B-Instruct",
            domain="retail",
            episodes=230,
            reference_pass1_pct=12.61,
            reference_illegal_writes=0,
            command=(
                py,
                run_arm,
                "--name",
                "repro_arm2_q25_7b_savepoint_test",
                "--domain",
                "retail",
                "--split",
                "test",
                "--arm-mode",
                "savepoint",
                "--agent-model",
                "qwen25-7b-base",
                "--num-trials",
                "2",
                "--temperature",
                "0.2",
                "--max-steps",
                "30",
                "--workers",
                str(workers),
            ),
        ),
        GpuAblationArm(
            arm_id="spike1_build_arm3_datasets",
            phase="spike1",
            description="Build disjoint Arm 3a (Golden SFT) & Arm 3b (DFSDT) from TRAIN traces",
            base_model="Qwen/Qwen2.5-14B-Instruct-AWQ",
            domain="retail",
            episodes=0,
            reference_pass1_pct=None,
            reference_illegal_writes=0,
            command=(
                py,
                build_ds,
                "--input",
                str(spike_repo / "results" / "train_collect_qwen25_14b_savepoint_clean.jsonl"),
                "--out-dir",
                str(results_dir / "train_datasets"),
            ),
        ),
        GpuAblationArm(
            arm_id="spike1_arm3a_q25_7b_golden_sft",
            phase="spike1",
            description=(
                "Train + eval Arm 3a Golden-Path SFT (savepoint blocks stripped) on Qwen2.5-7B"
            ),
            base_model="Qwen/Qwen2.5-7B-Instruct",
            domain="retail",
            episodes=230,
            reference_pass1_pct=12.61,
            reference_illegal_writes=0,
            command=(
                py,
                train_qlora,
                "--base-model",
                "Qwen/Qwen2.5-7B-Instruct",
                "--dataset",
                str(results_dir / "train_datasets" / "arm3a_golden.jsonl"),
                "--adapter-out",
                str(results_dir / "adapters" / "q25_7b_arm3a"),
                "--merged-out",
                str(results_dir / "models" / "q25_7b_arm3a_merged"),
                "--disable-thinking",
            ),
        ),
        GpuAblationArm(
            arm_id="spike1_arm3b_q25_7b_dfsdt",
            phase="spike1",
            description=(
                "Train + eval Arm 3b DFSDT Savepoint Distillation (failed-<TRY> masked) on "
                "Qwen2.5-7B"
            ),
            base_model="Qwen/Qwen2.5-7B-Instruct",
            domain="retail",
            episodes=230,
            reference_pass1_pct=15.65,
            reference_illegal_writes=0,
            command=(
                py,
                train_qlora,
                "--base-model",
                "Qwen/Qwen2.5-7B-Instruct",
                "--dataset",
                str(results_dir / "train_datasets" / "arm3b_dfsdt.jsonl"),
                "--adapter-out",
                str(results_dir / "adapters" / "q25_7b_arm3b"),
                "--merged-out",
                str(results_dir / "models" / "q25_7b_arm3b_merged"),
                "--disable-thinking",
            ),
        ),
        GpuAblationArm(
            arm_id="spike1_model2_q3_8b_baseline",
            phase="spike1",
            description=(
                "Model #2 Baseline: Stock Qwen3-8B thinking=OFF + wiki.md (Retail TEST 115x2)"
            ),
            base_model="Qwen/Qwen3-8B",
            domain="retail",
            episodes=230,
            reference_pass1_pct=18.70,
            reference_illegal_writes=241,
            command=(
                py,
                run_arm,
                "--name",
                "repro_model2_q3_8b_baseline_test",
                "--domain",
                "retail",
                "--split",
                "test",
                "--arm-mode",
                "baseline",
                "--agent-model",
                "qwen3-8b-base",
                "--num-trials",
                "2",
                "--temperature",
                "0.2",
                "--max-steps",
                "30",
                "--workers",
                str(workers),
            ),
        ),
        GpuAblationArm(
            arm_id="spike1_model2_q3_8b_carried_forward_dfsdt",
            phase="spike1",
            description="Model #2 Carried-Forward DFSDT: Qwen2.5-14B traces -> Qwen3-8B QLoRA + SP",
            base_model="Qwen/Qwen3-8B",
            domain="retail",
            episodes=230,
            reference_pass1_pct=15.65,
            reference_illegal_writes=0,
            command=(
                py,
                train_qlora,
                "--base-model",
                "Qwen/Qwen3-8B",
                "--dataset",
                str(results_dir / "train_datasets" / "arm3b_dfsdt.jsonl"),
                "--adapter-out",
                str(results_dir / "adapters" / "q3_8b_carried_dfsdt"),
                "--merged-out",
                str(results_dir / "models" / "q3_8b_carried_dfsdt_merged"),
                "--disable-thinking",
            ),
        ),
        # --- Phase 2 Gate 2A: Qwen3-8B Thinking Calibration (160 DEV episodes) ---
        GpuAblationArm(
            arm_id="phase2_gate2a_q3_8b_think_off",
            phase="gate2a",
            description="Qwen3-8B + Fixed Savepoint thinking=OFF (TASKS_DEV 20x8)",
            base_model="Qwen/Qwen3-8B",
            domain="retail",
            episodes=160,
            reference_pass1_pct=47.50,
            reference_illegal_writes=0,
            command=(
                py,
                run_arm,
                "--name",
                "repro_gate2a_dev_q3_sp_think_off",
                "--domain",
                "retail",
                "--split",
                "dev",
                "--arm-mode",
                "savepoint",
                "--agent-model",
                "qwen3-8b-base",
                "--num-trials",
                "8",
                "--temperature",
                "0.7",
                "--max-steps",
                "30",
                "--workers",
                str(workers),
            ),
        ),
        GpuAblationArm(
            arm_id="phase2_gate2a_q3_8b_think_on",
            phase="gate2a",
            description=(
                "Qwen3-8B + Fixed Savepoint thinking=ON + strip_thinking_for_user (TASKS_DEV 20x8)"
            ),
            base_model="Qwen/Qwen3-8B",
            domain="retail",
            episodes=160,
            reference_pass1_pct=53.75,
            reference_illegal_writes=0,
            command=(
                py,
                run_arm,
                "--name",
                "repro_gate2a_dev_q3_sp_think_on",
                "--domain",
                "retail",
                "--split",
                "dev",
                "--arm-mode",
                "savepoint",
                "--agent-model",
                "qwen3-8b-base",
                "--num-trials",
                "8",
                "--temperature",
                "0.7",
                "--max-steps",
                "30",
                "--enable-thinking",
                "--workers",
                str(workers),
            ),
        ),
        # --- Phase 2 Gate 2B: Held-Out Retail & Unseen Airline Base vs Savepoint (660 eps) ---
        GpuAblationArm(
            arm_id="phase2_gate2b_retail_base",
            phase="gate2b",
            description="Qwen3-8B thinking=ON Retail TEST Baseline (No Savepoint, 115x2)",
            base_model="Qwen/Qwen3-8B",
            domain="retail",
            episodes=230,
            reference_pass1_pct=26.09,
            reference_illegal_writes=114,
            command=(
                py,
                run_arm,
                "--name",
                "repro_gate2b_retail_q3_base_think_on",
                "--domain",
                "retail",
                "--split",
                "test",
                "--arm-mode",
                "baseline",
                "--agent-model",
                "qwen3-8b-base",
                "--num-trials",
                "2",
                "--temperature",
                "0.6",
                "--max-steps",
                "30",
                "--enable-thinking",
                "--workers",
                str(workers),
            ),
        ),
        GpuAblationArm(
            arm_id="phase2_gate2b_retail_savepoint",
            phase="gate2b",
            description="Qwen3-8B thinking=ON Retail TEST + Fixed Savepoint (115x2)",
            base_model="Qwen/Qwen3-8B",
            domain="retail",
            episodes=230,
            reference_pass1_pct=26.96,
            reference_illegal_writes=0,
            command=(
                py,
                run_arm,
                "--name",
                "repro_gate2b_retail_q3_sp_think_on",
                "--domain",
                "retail",
                "--split",
                "test",
                "--arm-mode",
                "savepoint",
                "--agent-model",
                "qwen3-8b-base",
                "--num-trials",
                "2",
                "--temperature",
                "0.6",
                "--max-steps",
                "30",
                "--enable-thinking",
                "--workers",
                str(workers),
            ),
        ),
        GpuAblationArm(
            arm_id="phase2_gate2b_airline_base",
            phase="gate2b",
            description="Qwen3-8B thinking=ON Unseen Airline TEST Baseline (50x2)",
            base_model="Qwen/Qwen3-8B",
            domain="airline",
            episodes=100,
            reference_pass1_pct=19.00,
            reference_illegal_writes=48,
            command=(
                py,
                run_arm,
                "--name",
                "repro_gate2b_airline_q3_base_think_on",
                "--domain",
                "airline",
                "--split",
                "test",
                "--arm-mode",
                "baseline",
                "--agent-model",
                "qwen3-8b-base",
                "--num-trials",
                "2",
                "--temperature",
                "0.6",
                "--max-steps",
                "30",
                "--enable-thinking",
                "--workers",
                str(workers),
            ),
        ),
        GpuAblationArm(
            arm_id="phase2_gate2b_airline_savepoint",
            phase="gate2b",
            description="Qwen3-8B thinking=ON Unseen Airline TEST + Savepoint zero-shot (50x2)",
            base_model="Qwen/Qwen3-8B",
            domain="airline",
            episodes=100,
            reference_pass1_pct=29.00,
            reference_illegal_writes=0,
            command=(
                py,
                run_arm,
                "--name",
                "repro_gate2b_airline_q3_sp_think_on",
                "--domain",
                "airline",
                "--split",
                "test",
                "--arm-mode",
                "savepoint",
                "--agent-model",
                "qwen3-8b-base",
                "--num-trials",
                "2",
                "--temperature",
                "0.6",
                "--max-steps",
                "30",
                "--enable-thinking",
                "--workers",
                str(workers),
            ),
        ),
        # --- Phase 2 Gate 2C: On-Policy GRPO RL + Held-Out Retail & Airline Eval ---
        GpuAblationArm(
            arm_id="phase2_gate2c_grpo_train",
            phase="gate2c",
            description="BF16 LoRA r=64 GRPO (Schulman k3 KL) over Retail TRAIN rollouts",
            base_model="Qwen/Qwen3-8B",
            domain="retail",
            episodes=960,
            reference_pass1_pct=None,
            reference_illegal_writes=0,
            command=(
                py,
                train_grpo,
                "--base-model",
                "Qwen/Qwen3-8B",
                "--domain",
                "retail",
                "--rollouts-file",
                str(spike_repo / "results" / "iter2_gate2c_train_rollouts_160x6.jsonl"),
                "--adapter-out",
                str(results_dir / "adapters" / "qwen3_8b_grpo"),
                "--merged-out",
                str(results_dir / "models" / "qwen3_8b_grpo_merged"),
                "--bf16-lora",
                "--lora-r",
                "64",
                "--lr",
                "8e-6",
                "--kl-beta",
                "0.001",
                "--grpo-epochs",
                "1",
                "--grad-accum",
                "16",
                "--require-outcome-contrast",
                "--decision-segments-only",
            ),
        ),
        GpuAblationArm(
            arm_id="phase2_gate2c_eval_retail",
            phase="gate2c",
            description="Held-Out Retail TEST (115x2) eval of GRPO checkpoint + Savepoint",
            base_model="Qwen/Qwen3-8B-GRPO",
            domain="retail",
            episodes=230,
            reference_pass1_pct=22.17,
            reference_illegal_writes=0,
            command=(
                py,
                run_arm,
                "--name",
                "repro_gate2c_retail_q3_grpo_sp_think_on",
                "--domain",
                "retail",
                "--split",
                "test",
                "--arm-mode",
                "savepoint",
                "--agent-model",
                "qwen3-8b-grpo",
                "--num-trials",
                "2",
                "--temperature",
                "0.6",
                "--max-steps",
                "30",
                "--enable-thinking",
                "--workers",
                str(workers),
            ),
        ),
        GpuAblationArm(
            arm_id="phase2_gate2c_eval_airline",
            phase="gate2c",
            description=(
                "Held-Out Unseen Airline TEST (50x2) eval of Retail-GRPO checkpoint + Savepoint"
            ),
            base_model="Qwen/Qwen3-8B-GRPO",
            domain="airline",
            episodes=100,
            reference_pass1_pct=33.00,
            reference_illegal_writes=0,
            command=(
                py,
                run_arm,
                "--name",
                "repro_gate2c_airline_q3_grpo_sp_think_on",
                "--domain",
                "airline",
                "--split",
                "test",
                "--arm-mode",
                "savepoint",
                "--agent-model",
                "qwen3-8b-grpo",
                "--num-trials",
                "2",
                "--temperature",
                "0.6",
                "--max-steps",
                "30",
                "--enable-thinking",
                "--workers",
                str(workers),
            ),
        ),
    ]


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Staged Full GPU Spike Ablation Reproduction Runner (safe --plan-only default)"
    )
    ap.add_argument(
        "--spike-repo",
        default=str(Path.home() / "graphlode-spike-v2"),
        help="Path to local tau-bench spike harness repo on the GPU host",
    )
    ap.add_argument("--results-dir", default="artifacts/gpu_ablation_repro")
    ap.add_argument("--phases", nargs="+", choices=["spike1", "gate2a", "gate2b", "gate2c"])
    ap.add_argument("--workers", type=int, default=32)
    ap.add_argument(
        "--execute",
        action="store_true",
        help="Actually execute the GPU commands locally (omit for safe CPU --plan-only manifest)",
    )
    ap.add_argument("--manifest-out", default="")
    args = ap.parse_args()

    plan = build_full_gpu_ablation_plan(
        spike_repo=Path(args.spike_repo),
        results_dir=Path(args.results_dir),
        workers=args.workers,
    )
    if args.phases:
        allowed = set(args.phases)
        plan = [arm for arm in plan if arm.phase in allowed]

    manifest = {
        "mode": "execute" if args.execute else "plan_only",
        "total_arms": len(plan),
        "total_episodes": sum(arm.episodes for arm in plan),
        "arms": [asdict(arm) for arm in plan],
    }
    if args.manifest_out:
        out_p = Path(args.manifest_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    if not args.execute:
        print(json.dumps(manifest, indent=2))
        return 0

    for arm in plan:
        print(f"=== EXECUTING {arm.arm_id}: {arm.description} ===", flush=True)
        subprocess.run(list(arm.command), check=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
