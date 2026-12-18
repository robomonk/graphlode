"""AM-Distill 3-Gate Rejection Sampling & Multi-Level SOP Trace-Tag Hygiene Filter (ESC-10).

Strictly offline (excluded from the shipped Core wheel & Docker images).

Supports BOTH:
  - Production `graphlode_brain` `TrajectorySink` JSONL episodes carrying structured multi-level
    SOP trace tags (`rule_tags`, `violation_codes`, `sop_levels`, `process_id`,
    `policy_fingerprint_sha256`), AND
  - Benchmark spike episodes (`tau-bench` Retail/Airline `[SAVEPOINT_BLOCKED: POL00*]`).

Filters trajectories through three deterministic gates:
  Gate 1 (Verification): reward == 1.0 (or verified commit/approval) AND 0 escaped illegal writes.
  Gate 2 (Rule Hygiene): zero context-limit crashes, zero consecutive duplicate savepoint blocks,
                         zero identical tool-call cycles, zero unclosed <think> tags,
                         zero severe n-gram repetition loops, bounded turn/error counts.
  Gate 3 (Curation):     action-signature deduplication, difficulty scoring, per-`rule_tag` /
                         per-policy-code balance caps, and DeepSeek-R1 clean zero-error ratio.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ALL_MUTATING_TOOLS = frozenset(
    {
        # tau-bench Retail
        "cancel_pending_order",
        "modify_pending_order_address",
        "modify_pending_order_items",
        "modify_pending_order_payment",
        "modify_user_address",
        "return_delivered_order_items",
        "exchange_delivered_order_items",
        # tau-bench Airline
        "book_reservation",
        "cancel_reservation",
        "update_reservation_flights",
        "update_reservation_baggages",
        "update_reservation_passengers",
        "send_certificate",
        # Production Graphlode Company Brain & ERP writes
        "brain_verify_and_commit",
        "brain_apply_mutation",
        "odoo_write_note",
        "erp_submit_action",
    }
)

_BLOCK_CODE_RE = re.compile(
    r"\[SAVEPOINT_BLOCKED:\s*([A-Z0-9_]+)(?:\s*\|\s*rule_tag=([a-z0-9_]+))?\]"
)
_WORD_RE = re.compile(r"\w+")


@dataclass(frozen=True)
class HygieneConfig:
    """Deterministic thresholds for AM-Distill Gates 1-3."""

    max_total_blocks: int = 2
    max_consecutive_same_block: int = 1
    max_raw_read_errors: int = 1
    max_assistant_turns: int = 16
    ngram_size: int = 8
    ngram_max_repeats: int = 4
    min_clean_ratio: float = 0.35
    max_share_per_block_code: float = 0.55
    require_think_tags: bool = False


def _has_ngram_loop(text: str, n: int, max_repeats: int) -> bool:
    words = _WORD_RE.findall(text.lower())
    if len(words) < n * (max_repeats + 1):
        return False
    counts: Counter[tuple[str, ...]] = Counter()
    for i in range(len(words) - n + 1):
        gram = tuple(words[i : i + n])
        counts[gram] += 1
        if counts[gram] > max_repeats:
            return True
    return False


def _canonical_tool_sig(tc: dict[str, Any]) -> str:
    fn = tc.get("function", {})
    name = str(fn.get("name") or "")
    raw_args = fn.get("arguments") or "{}"
    if isinstance(raw_args, str):
        try:
            parsed = json.loads(raw_args)
            norm = json.dumps(parsed, sort_keys=True)
        except json.JSONDecodeError:
            norm = raw_args.strip()
    else:
        norm = json.dumps(raw_args, sort_keys=True)
    return f"{name}:{norm}"


def convert_brain_trajectories_to_training_rows(
    records: list[dict[str, Any]],
    *,
    system_prompt: str = "",
) -> list[dict[str, Any]]:
    """Group production `TrajectorySink` JSONL rows by `episode_id` into ChatML training rows.

    Preserves multi-level SOP trace tags (`rule_tags`, `violation_codes`, `sop_levels`,
    `process_id`, `policy_fingerprint_sha256`) so `hygiene_filter` and `build_datasets`
    can balance student training across every mined SOP category.
    """
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rec in records:
        ep_id = str(rec.get("episode_id") or "").strip()
        if ep_id:
            grouped[ep_id].append(rec)

    rows: list[dict[str, Any]] = []
    for ep_id, attempts in sorted(grouped.items()):
        attempts.sort(key=lambda r: int(r.get("attempt_index", 0)))
        first_cog = attempts[0].get("cognitive_trace") or {}
        first_snap = first_cog.get("context_snapshot") or {}
        first_meta = dict(
            first_cog.get("brain_trace_tags") or first_snap.get("brain_trace_tags") or {}
        )
        first_payload = (
            attempts[0].get("proposed_request") or attempts[0].get("action_payload") or {}
        )
        user_query = str(
            first_meta.get("user_query")
            or first_payload.get("query")
            or f"Evaluate action for episode {ep_id}"
        )
        messages: list[dict[str, Any]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": user_query})

        all_rule_tags: list[str] = []
        all_block_codes: list[str] = []
        all_sop_levels: list[str] = []
        process_id = first_meta.get("process_id")
        policy_fp = first_meta.get("policy_fingerprint_sha256")
        committed_any = False

        for idx, att in enumerate(attempts):
            cog = att.get("cognitive_trace") or {}
            snap = cog.get("context_snapshot") or {}
            tags = dict(cog.get("brain_trace_tags") or snap.get("brain_trace_tags") or {})
            for rt in tags.get("rule_tags") or ():
                if str(rt) not in all_rule_tags:
                    all_rule_tags.append(str(rt))
            for lv in tags.get("sop_levels") or ():
                if str(lv) not in all_sop_levels:
                    all_sop_levels.append(str(lv))

            thought = str(
                cog.get("elephant_rationale") or snap.get("elephant_rationale") or ""
            ).strip()
            call_args = att.get("proposed_request") or att.get("action_payload") or {}
            tool_name = str(tags.get("tool_name") or "brain_verify_and_commit")
            call_id = f"call_{idx}"

            asst_content = f"<think>{thought}</think>" if thought else ""
            messages.append(
                {
                    "role": "assistant",
                    "content": asst_content,
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {
                                "name": tool_name,
                                "arguments": json.dumps(call_args, sort_keys=True),
                            },
                        }
                    ],
                }
            )

            v_codes = [str(c) for c in (tags.get("violation_codes") or ())]
            verdict = str(att.get("verdict") or "")
            is_passed = (
                verdict == "PASSED" or att.get("passed") is True or att.get("committed") is True
            )
            if is_passed:
                committed_any = True
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "name": tool_name,
                        "content": json.dumps(
                            {
                                "status": "SAVEPOINT_VERIFIED_OK",
                                "policy_fingerprint_sha256": tags.get("policy_fingerprint_sha256")
                                or policy_fp,
                            },
                            sort_keys=True,
                        ),
                    }
                )
            else:
                primary_code = (
                    v_codes[0]
                    if v_codes
                    else str(att.get("gl_code") or att.get("sqlstate") or "CB_BLOCKED")
                )
                primary_tag = (
                    str((tags.get("rule_tags") or [None])[0] or "") if tags.get("rule_tags") else ""
                )
                all_block_codes.append(primary_code)
                tag_suffix = f" | rule_tag={primary_tag}" if primary_tag else ""
                hint = str(
                    att.get("remediation_hint")
                    or snap.get("remediation_hint")
                    or cog.get("error_analysis")
                    or "Revise action to satisfy policy."
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "name": tool_name,
                        "content": f"[SAVEPOINT_BLOCKED: {primary_code}{tag_suffix}] {hint}",
                    }
                )

        last_cog = attempts[-1].get("cognitive_trace") or {}
        last_snap = last_cog.get("context_snapshot") or {}
        final_summary = str(
            last_cog.get("goldfish_verdict_summary")
            or last_snap.get("goldfish_verdict_summary")
            or ("Action verified against Company Brain policies." if committed_any else "")
        )
        if committed_any and final_summary:
            messages.append({"role": "assistant", "content": final_summary})

        rows.append(
            {
                "task_id": ep_id,
                "trial": 0,
                "split": "train",
                "tenant_id": attempts[0].get("tenant_id"),
                "reward": 1.0 if committed_any else 0.0,
                "savepoint_blocked_count": len(all_block_codes),
                "savepoint_blocked_codes": all_block_codes,
                "rule_tags": all_rule_tags,
                "sop_levels": all_sop_levels,
                "process_id": process_id,
                "policy_fingerprint_sha256": policy_fp,
                "messages": messages,
            }
        )
    return rows


def inspect_trajectory(row: dict[str, Any], cfg: HygieneConfig) -> dict[str, Any]:
    """Run Gate 1 + Gate 2 structural diagnostics on a single trajectory."""
    reasons: list[str] = []
    messages = row.get("messages") or []

    # Gate 1: Deterministic pass check
    if "reward" in row:
        try:
            if float(row["reward"]) < 1.0 - 1e-6:
                reasons.append("reward_failed")
        except (TypeError, ValueError):
            reasons.append("reward_invalid")

    if not messages:
        reasons.append("empty_messages")

    block_codes: list[str] = []
    rule_tags: list[str] = [str(t) for t in (row.get("rule_tags") or ()) if str(t).strip()]
    raw_read_errors = 0
    escaped_mut_errors = 0
    assistant_turns = 0
    tool_sigs: list[str] = []
    prev_tool_sig: str | None = None
    has_dup_tool_cycle = False
    has_context_limit = False
    has_unclosed_think = False
    has_ngram_loop = False
    has_any_think = False

    tool_id_to_name: dict[str, str] = {}

    for m in messages:
        role = str(m.get("role") or "")
        content = str(m.get("content") or "")

        if (
            "[TERMINATED_CONTEXT_LIMIT]" in content
            or "maximum context length" in content.lower()
            or "badrequesterror" in content.lower()
        ):
            has_context_limit = True

        if role == "assistant":
            assistant_turns += 1
            open_cnt = content.count("<think>")
            close_cnt = content.count("</think>")
            if open_cnt != close_cnt:
                has_unclosed_think = True
            if open_cnt > 0 and close_cnt > 0:
                has_any_think = True
            if _has_ngram_loop(content, cfg.ngram_size, cfg.ngram_max_repeats):
                has_ngram_loop = True

            tcs = m.get("tool_calls") or []
            if tcs:
                cur_sig = "|".join(_canonical_tool_sig(tc) for tc in tcs)
                if prev_tool_sig is not None and cur_sig == prev_tool_sig:
                    has_dup_tool_cycle = True
                prev_tool_sig = cur_sig
                tool_sigs.append(cur_sig)
                for tc in tcs:
                    tc_id = tc.get("id")
                    fn_name = str(tc.get("function", {}).get("name") or "")
                    if tc_id:
                        tool_id_to_name[str(tc_id)] = fn_name
            else:
                prev_tool_sig = None

        elif role == "tool":
            m_blk = _BLOCK_CODE_RE.search(content)
            if m_blk:
                block_codes.append(m_blk.group(1))
                if m_blk.group(2) and m_blk.group(2) not in rule_tags:
                    rule_tags.append(m_blk.group(2))
            elif content.startswith("Error:"):
                tool_name = str(
                    m.get("name") or tool_id_to_name.get(str(m.get("tool_call_id") or ""), "")
                )
                if tool_name in ALL_MUTATING_TOOLS:
                    escaped_mut_errors += 1
                else:
                    raw_read_errors += 1

    # Gate 1 write safety
    if escaped_mut_errors > 0:
        reasons.append("escaped_mutating_tool_error")

    # Gate 2 hygiene checks
    if has_context_limit:
        reasons.append("context_limit_crash")
    if has_unclosed_think:
        reasons.append("unclosed_think_tag")
    if cfg.require_think_tags and not has_any_think:
        reasons.append("missing_think_tags")
    if has_ngram_loop:
        reasons.append("ngram_repetition_loop")
    if has_dup_tool_cycle:
        reasons.append("duplicate_tool_call_cycle")

    # Consecutive identical savepoint block detection
    max_run = 0
    cur_run = 0
    prev_code: str | None = None
    for c in block_codes:
        if c == prev_code:
            cur_run += 1
        else:
            cur_run = 1
            prev_code = c
        max_run = max(max_run, cur_run)

    if max_run > cfg.max_consecutive_same_block:
        reasons.append(f"consecutive_same_block:{max_run}")
    if len(block_codes) > cfg.max_total_blocks:
        reasons.append(f"max_total_blocks:{len(block_codes)}")
    if raw_read_errors > cfg.max_raw_read_errors:
        reasons.append(f"max_raw_read_errors:{raw_read_errors}")
    if assistant_turns > cfg.max_assistant_turns:
        reasons.append(f"max_assistant_turns:{assistant_turns}")

    action_sig = hashlib.sha256("\n".join(tool_sigs).encode("utf-8")).hexdigest()[:16]
    difficulty = len(set(tool_sigs)) + (2 if block_codes else 0) + (1 if len(tool_sigs) >= 5 else 0)
    primary_code = (
        rule_tags[0]
        if (block_codes and rule_tags)
        else (block_codes[0] if block_codes else "CLEAN")
    )

    return {
        "passed_gates_1_2": len(reasons) == 0,
        "reasons": reasons,
        "is_recovery": len(block_codes) > 0,
        "primary_code": primary_code,
        "block_codes": block_codes,
        "rule_tags": rule_tags,
        "assistant_turns": assistant_turns,
        "raw_read_errors": raw_read_errors,
        "escaped_mut_errors": escaped_mut_errors,
        "action_sig": action_sig,
        "difficulty": difficulty,
    }


def filter_trajectories(
    rows: list[dict[str, Any]],
    cfg: HygieneConfig | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Apply AM-Distill Gates 1, 2, and 3 and return (kept_rows, detailed_report)."""
    eff_cfg = cfg or HygieneConfig()
    rejection_reason_counts: Counter[str] = Counter()
    rejected_details: list[dict[str, Any]] = []
    survivors: list[tuple[dict[str, Any], dict[str, Any]]] = []
    seen_dedup_keys: set[tuple[Any, str]] = set()

    for idx, row in enumerate(rows):
        diag = inspect_trajectory(row, eff_cfg)
        if not diag["passed_gates_1_2"]:
            for r in diag["reasons"]:
                rejection_reason_counts[r.split(":")[0]] += 1
            rejected_details.append(
                {
                    "index": idx,
                    "task_id": row.get("task_id"),
                    "trial": row.get("trial"),
                    "reasons": diag["reasons"],
                }
            )
            continue

        dedup_key = (row.get("task_id"), diag["action_sig"])
        if dedup_key in seen_dedup_keys:
            rejection_reason_counts["duplicate_action_signature"] += 1
            rejected_details.append(
                {
                    "index": idx,
                    "task_id": row.get("task_id"),
                    "trial": row.get("trial"),
                    "reasons": ["duplicate_action_signature"],
                }
            )
            continue
        seen_dedup_keys.add(dedup_key)
        survivors.append((row, diag))

    clean_pool = [item for item in survivors if not item[1]["is_recovery"]]
    rec_pool = [item for item in survivors if item[1]["is_recovery"]]
    clean_pool.sort(key=lambda x: (-x[1]["difficulty"], str(x[0].get("task_id"))))
    rec_pool.sort(key=lambda x: (-x[1]["difficulty"], str(x[0].get("task_id"))))

    rec_codes = {d["primary_code"] for _, d in rec_pool}
    selected_rec: list[tuple[dict[str, Any], dict[str, Any]]] = []
    if len(rec_codes) >= 3 and rec_pool:
        per_code_cap = max(2, int(len(rec_pool) * eff_cfg.max_share_per_block_code))
        code_taken: Counter[str] = Counter()
        for row, diag in rec_pool:
            code = diag["primary_code"]
            if code_taken[code] < per_code_cap:
                selected_rec.append((row, diag))
                code_taken[code] += 1
            else:
                rejection_reason_counts["code_balance_cap"] += 1
                rejected_details.append(
                    {
                        "index": -1,
                        "task_id": row.get("task_id"),
                        "trial": row.get("trial"),
                        "reasons": [f"code_balance_cap:{code}"],
                    }
                )
    else:
        selected_rec = list(rec_pool)

    selected_clean = list(clean_pool)
    if selected_clean and selected_rec and eff_cfg.min_clean_ratio > 0.0:
        max_rec_allowed = int(
            len(selected_clean) * (1.0 - eff_cfg.min_clean_ratio) / eff_cfg.min_clean_ratio
        )
        if len(selected_rec) > max_rec_allowed:
            for row, _ in selected_rec[max_rec_allowed:]:
                rejection_reason_counts["clean_mix_ratio_cap"] += 1
                rejected_details.append(
                    {
                        "index": -1,
                        "task_id": row.get("task_id"),
                        "trial": row.get("trial"),
                        "reasons": ["clean_mix_ratio_cap"],
                    }
                )
            selected_rec = selected_rec[:max_rec_allowed]

    final_items = selected_rec + selected_clean
    final_items.sort(key=lambda x: (-x[1]["difficulty"], str(x[0].get("task_id"))))

    kept_rows = [row for row, _ in final_items]
    kept_code_dist = Counter(diag["primary_code"] for _, diag in final_items)
    n_kept = len(kept_rows)
    n_clean = sum(1 for _, d in final_items if not d["is_recovery"])
    n_rec = n_kept - n_clean

    report = {
        "input_count": len(rows),
        "kept_count": n_kept,
        "rejected_count": len(rows) - n_kept,
        "kept_clean_count": n_clean,
        "kept_recovery_count": n_rec,
        "kept_clean_ratio": round(n_clean / max(1, n_kept), 4),
        "kept_code_distribution": dict(kept_code_dist),
        "rejection_reason_counts": dict(rejection_reason_counts),
        "rejected_details": rejected_details,
    }
    return kept_rows, report


def main() -> None:
    ap = argparse.ArgumentParser(description="AM-Distill 3-Gate Trajectory Hygiene Filter")
    ap.add_argument("--input", required=True, help="Input trajectory JSONL")
    ap.add_argument("--output", required=True, help="Output filtered JSONL")
    ap.add_argument("--report", required=True, help="Output JSON hygiene audit report")
    ap.add_argument(
        "--brain-sink-format",
        action="store_true",
        help="Convert production TrajectorySink JSONL rows before applying 3-gate filtering",
    )
    ap.add_argument("--max-total-blocks", type=int, default=2)
    ap.add_argument("--max-turns", type=int, default=16)
    ap.add_argument("--min-clean-ratio", type=float, default=0.35)
    ap.add_argument("--require-think", action="store_true")
    args = ap.parse_args()

    in_path = Path(args.input)
    raw_rows = [
        json.loads(line)
        for line in in_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    rows = (
        convert_brain_trajectories_to_training_rows(raw_rows)
        if args.brain_sink_format
        else raw_rows
    )
    cfg = HygieneConfig(
        max_total_blocks=args.max_total_blocks,
        max_assistant_turns=args.max_turns,
        min_clean_ratio=args.min_clean_ratio,
        require_think_tags=args.require_think,
    )
    kept, report = filter_trajectories(rows, cfg)

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as fh:
        for r in kept:
            fh.write(json.dumps(r) + "\n")

    rep_path = Path(args.report)
    rep_path.parent.mkdir(parents=True, exist_ok=True)
    rep_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(
        f"Hygiene filter: {report['input_count']} -> {report['kept_count']} kept "
        f"(clean={report['kept_clean_count']}, recovery={report['kept_recovery_count']}, "
        f"clean_ratio={report['kept_clean_ratio']:.2%}) | "
        f"rejected={report['rejection_reason_counts']}"
    )


if __name__ == "__main__":
    main()
