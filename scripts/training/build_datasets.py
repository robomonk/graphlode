"""Build disjoint Arm 3a (Golden-Path SFT) vs Arm 3b (DFSDT Savepoint Distillation) datasets.

Strictly offline (ESC-10; excluded from the shipped Core wheel & Docker images).
Supports BOTH:
  - Production `graphlode_brain` `TrajectorySink` `.jsonl` files (automatically grouped by
    `episode_id` and tagged with multi-level SOP `rule_tags`, `violation_codes`, `sop_levels`,
    and `policy_fingerprint_sha256`), AND
  - Benchmark spike rollouts (`split == "train"` strictly enforced; zero test-set leakage).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from scripts.training.hygiene_filter import (
    HygieneConfig,
    convert_brain_trajectories_to_training_rows,
    filter_trajectories,
)


def strip_savepoint_blocks(
    messages: list[dict[str, Any]],
    *,
    replacement_system_prompt: str | None = None,
) -> list[dict[str, Any]]:
    """Remove blocked attempt + `[SAVEPOINT_*]` tool response pairs to build Golden-Path SFT."""
    out: list[dict[str, Any]] = []
    i = 0
    while i < len(messages):
        m = messages[i]
        if i == 0 and m.get("role") == "system" and replacement_system_prompt is not None:
            out.append({"role": "system", "content": replacement_system_prompt})
            i += 1
            continue
        if (
            m.get("role") == "assistant"
            and m.get("tool_calls")
            and i + 1 < len(messages)
            and messages[i + 1].get("role") == "tool"
            and isinstance(messages[i + 1].get("content"), str)
            and (
                messages[i + 1]["content"].startswith("[SAVEPOINT_BLOCKED:")
                or messages[i + 1]["content"].startswith("[SAVEPOINT_DRY_RUN_OK:")
            )
        ):
            i += 2
            continue
        out.append(m)
        i += 1
    return out


def clean_message(m: dict[str, Any]) -> dict[str, Any]:
    """Normalize ChatML message for HuggingFace `tokenizer.apply_chat_template(tools=...)`."""
    role = str(m["role"])
    if role == "assistant":
        tcs = m.get("tool_calls")
        if tcs:
            norm_tcs = []
            for tc in tcs:
                fn = tc["function"]
                args = fn.get("arguments", "{}")
                if isinstance(args, str):
                    try:
                        args_obj: Any = json.loads(args)
                    except json.JSONDecodeError:
                        args_obj = {}
                else:
                    args_obj = args
                norm_tcs.append(
                    {
                        "id": tc.get("id", "call_0"),
                        "type": "function",
                        "function": {"name": fn["name"], "arguments": args_obj},
                    }
                )
            return {"role": "assistant", "content": m.get("content") or "", "tool_calls": norm_tcs}
        return {"role": "assistant", "content": m.get("content") or ""}
    if role == "tool":
        return {"role": "tool", "name": m.get("name", ""), "content": str(m.get("content") or "")}
    return {"role": role, "content": str(m.get("content") or "")}


def build_student_datasets(
    rows: list[dict[str, Any]],
    *,
    out_dir: Path,
    apply_hygiene: bool = True,
    hygiene_cfg: HygieneConfig | None = None,
    tools_info: list[dict[str, Any]] | None = None,
    replacement_system_prompt: str | None = None,
) -> dict[str, Any]:
    """Build strictly-train Golden-Path (Arm 3a) and DFSDT Recovery (Arm 3b) JSONL datasets."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for rec in rows:
        split = rec.get("split", "train")
        if split != "train":
            raise RuntimeError(f"LEAKAGE GUARD TRIGGERED: found non-train record split={split!r}")

    hygiene_report: dict[str, Any] | None = None
    curated = rows
    if apply_hygiene:
        curated, hygiene_report = filter_trajectories(rows, hygiene_cfg)

    golden_rows: list[dict[str, Any]] = []
    dfsdt_rows: list[dict[str, Any]] = []
    passed_with_recovery = 0
    tag_counts: dict[str, int] = {}

    for rec in curated:
        if float(rec.get("reward", 0.0)) < 1.0 - 1e-6:
            continue
        raw_msgs = rec["messages"]
        has_sp_blocks = int(rec.get("savepoint_blocked_count", 0)) > 0
        if has_sp_blocks:
            passed_with_recovery += 1
        rule_tags = [str(t) for t in (rec.get("rule_tags") or ())]
        for rt in rule_tags:
            tag_counts[rt] = tag_counts.get(rt, 0) + 1

        g_msgs = [
            clean_message(m)
            for m in strip_savepoint_blocks(
                raw_msgs, replacement_system_prompt=replacement_system_prompt
            )
        ]
        d_msgs = [clean_message(m) for m in raw_msgs]
        base_meta: dict[str, Any] = {
            "task_id": rec.get("task_id"),
            "trial": rec.get("trial", 0),
            "rule_tags": rule_tags,
            "sop_levels": list(rec.get("sop_levels") or ()),
            "process_id": rec.get("process_id"),
            "policy_fingerprint_sha256": rec.get("policy_fingerprint_sha256"),
        }
        if tools_info is not None:
            base_meta["tools"] = tools_info

        golden_rows.append({**base_meta, "messages": g_msgs})
        dfsdt_rows.append({**base_meta, "has_recovery": has_sp_blocks, "messages": d_msgs})

    (out_dir / "arm3a_golden.jsonl").write_text(
        "\n".join(json.dumps(r) for r in golden_rows) + ("\n" if golden_rows else ""),
        encoding="utf-8",
    )
    (out_dir / "arm3b_dfsdt.jsonl").write_text(
        "\n".join(json.dumps(r) for r in dfsdt_rows) + ("\n" if dfsdt_rows else ""),
        encoding="utf-8",
    )
    stats: dict[str, Any] = {
        "input_episodes": len(rows),
        "curated_episodes": len(curated),
        "passed_with_savepoint_recovery": passed_with_recovery,
        "arm3a_golden_rows": len(golden_rows),
        "arm3b_dfsdt_rows": len(dfsdt_rows),
        "rule_tag_distribution": tag_counts,
        "hygiene_report": hygiene_report,
    }
    (out_dir / "stats.json").write_text(json.dumps(stats, indent=2) + "\n", encoding="utf-8")
    return stats


def main() -> None:
    ap = argparse.ArgumentParser(description="Build Arm 3a Golden vs Arm 3b DFSDT student datasets")
    ap.add_argument("--input", nargs="+", required=True, help="One or more TRAIN jsonl files")
    ap.add_argument("--out-dir", default="artifacts/train_datasets")
    ap.add_argument(
        "--brain-sink-format",
        action="store_true",
        help="Input files are production TrajectorySink JSONL files",
    )
    ap.add_argument(
        "--skill-file", default="", help="Optional company_brain_skill.md system prompt"
    )
    ap.add_argument("--no-hygiene", action="store_true", help="Skip AM-Distill 3-gate filtering")
    args = ap.parse_args()

    raw_rows: list[dict[str, Any]] = []
    for p_str in args.input:
        for line in Path(p_str).read_text(encoding="utf-8").splitlines():
            if line.strip():
                raw_rows.append(json.loads(line))

    skill_prompt = (
        Path(args.skill_file).read_text(encoding="utf-8")
        if args.skill_file and Path(args.skill_file).is_file()
        else ""
    )
    rows = (
        convert_brain_trajectories_to_training_rows(raw_rows, system_prompt=skill_prompt)
        if args.brain_sink_format
        else raw_rows
    )
    stats = build_student_datasets(
        rows,
        out_dir=Path(args.out_dir),
        apply_hygiene=not args.no_hygiene,
    )
    print("Built strictly-train student datasets:", json.dumps(stats, indent=2))


if __name__ == "__main__":
    main()
