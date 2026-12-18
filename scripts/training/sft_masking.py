"""Exact ChatML assistant-turn loss masking with failed-<TRY> exclusion (ESC-10 offline).

Zero GPU dependencies so masking invariants can be exhaustively unit-tested on CPU and reused
directly inside `scripts/training/train_qlora.py` and `scripts/training/train_grpo.py`.
"""

from __future__ import annotations

from typing import Any


def find_failed_try_assistant_indices(
    messages: list[dict[str, Any]],
    *,
    mask_dry_run: bool = False,
) -> set[int]:
    """Return 0-based indices (among assistant messages ONLY) whose tool call immediately failed.

    An assistant turn is classified as a failed `<TRY>` if it issued a tool call whose
    immediately following `tool` response starts with `[SAVEPOINT_BLOCKED:` or `Error:`
    (or `[SAVEPOINT_DRY_RUN_OK:` only if `mask_dry_run=True`).
    """
    failed: set[int] = set()
    asst_ord = 0
    n = len(messages)
    for i, m in enumerate(messages):
        if m.get("role") != "assistant":
            continue
        is_failed = False
        if m.get("tool_calls"):
            j = i + 1
            while j < n and messages[j].get("role") == "tool":
                c = str(messages[j].get("content") or "")
                if c.startswith(("[SAVEPOINT_BLOCKED:", "Error:")):
                    is_failed = True
                    break
                if mask_dry_run and c.startswith("[SAVEPOINT_DRY_RUN_OK:"):
                    is_failed = True
                    break
                j += 1
        if is_failed:
            failed.add(asst_ord)
        asst_ord += 1
    return failed


def _template_preserving_all_think(tokenizer: Any) -> str | None:
    """Return a Qwen3 ChatML template variant that preserves `<think>` across ALL turns."""
    tpl = getattr(tokenizer, "chat_template", None)
    if isinstance(tpl, str) and "loop.index0 > ns.last_query_index" in tpl:
        return tpl.replace("loop.index0 > ns.last_query_index", "true")
    return None


def tokenize_with_assistant_mask(
    row: dict[str, Any],
    tokenizer: Any,
    max_length: int,
    *,
    disable_thinking: bool = False,
    mask_failed_try: bool = True,
    mask_dry_run: bool = False,
    preserve_all_think: bool = False,
) -> dict[str, Any]:
    """Render conversation with tools and compute exact token-level assistant labels.

    When `mask_failed_try=True`, every failed `<TRY>` assistant turn (which triggered a
    `[SAVEPOINT_BLOCKED:*]` or raw `Error:`) is masked to `-100` so the student NEVER receives
    positive SFT gradient for bad tool calls, while subsequent `<think>` reflection and
    corrected `<BACKTRACK>` recovery turns remain fully supervised.
    """
    messages = row["messages"]
    tools = row.get("tools")

    tpl_kwargs: dict[str, Any] = {"tokenize": False, "add_generation_prompt": False}
    if tools:
        tpl_kwargs["tools"] = tools
    if disable_thinking:
        tpl_kwargs["enable_thinking"] = False
    if preserve_all_think and not disable_thinking:
        alt_tpl = _template_preserving_all_think(tokenizer)
        if alt_tpl is not None:
            tpl_kwargs["chat_template"] = alt_tpl

    full_text = tokenizer.apply_chat_template(messages, **tpl_kwargs)
    enc = tokenizer(
        full_text,
        truncation=True,
        max_length=max_length,
        add_special_tokens=False,
    )
    input_ids: list[int] = enc["input_ids"]
    attention_mask: list[int] = enc["attention_mask"]
    labels = [-100] * len(input_ids)

    failed_asst_indices = (
        find_failed_try_assistant_indices(messages, mask_dry_run=mask_dry_run)
        if mask_failed_try
        else set()
    )

    im_start_id = tokenizer.convert_tokens_to_ids("<|im_start|>")
    im_end_id = tokenizer.convert_tokens_to_ids("<|im_end|>")
    asst_hdr = tokenizer.encode("assistant\n", add_special_tokens=False)

    masked_turns = 0
    supervised_turns = 0

    if im_start_id is not None and im_end_id is not None and asst_hdr:
        i = 0
        n = len(input_ids)
        hdr_len = len(asst_hdr)
        asst_span_idx = 0
        while i < n:
            if (
                input_ids[i] == im_start_id
                and i + 1 + hdr_len <= n
                and input_ids[i + 1 : i + 1 + hdr_len] == asst_hdr
            ):
                j = i + 1 + hdr_len
                should_mask = asst_span_idx in failed_asst_indices
                while j < n and input_ids[j] != im_end_id:
                    if not should_mask:
                        labels[j] = input_ids[j]
                    j += 1
                if j < n and input_ids[j] == im_end_id:
                    if not should_mask:
                        labels[j] = input_ids[j]
                    j += 1
                if should_mask:
                    masked_turns += 1
                else:
                    supervised_turns += 1
                asst_span_idx += 1
                i = j
            else:
                i += 1
    else:
        labels = list(input_ids)

    return {
        "input_ids": input_ids,
        "attention_mask": attention_mask,
        "labels": labels,
        "masked_failed_try_turns": masked_turns,
        "supervised_assistant_turns": supervised_turns,
    }


def tokenize_per_user_turn_segments(
    row: dict[str, Any],
    tokenizer: Any,
    max_length: int,
    *,
    disable_thinking: bool = False,
    mask_failed_try: bool = True,
    mask_dry_run: bool = False,
    decision_segments_only: bool = False,
) -> list[dict[str, Any]]:
    """Split a multi-turn trajectory into per-user-turn segments matching Qwen3 inference."""
    messages: list[dict[str, Any]] = row["messages"]
    tools = row.get("tools")

    user_positions = [idx for idx, m in enumerate(messages) if m.get("role") == "user"]
    if not user_positions:
        single = tokenize_with_assistant_mask(
            row,
            tokenizer,
            max_length,
            disable_thinking=disable_thinking,
            mask_failed_try=mask_failed_try,
            mask_dry_run=mask_dry_run,
        )
        return [single] if any(lb != -100 for lb in single["labels"]) else []

    im_start_id = tokenizer.convert_tokens_to_ids("<|im_start|>")
    im_end_id = tokenizer.convert_tokens_to_ids("<|im_end|>")
    asst_hdr = tokenizer.encode("assistant\n", add_special_tokens=False)

    segments: list[dict[str, Any]] = []
    last_active_seg_idx = -1
    for s_i, up in enumerate(user_positions):
        ep = user_positions[s_i + 1] if s_i + 1 < len(user_positions) else len(messages)
        if any(m.get("role") == "assistant" for m in messages[up + 1 : ep]):
            last_active_seg_idx = s_i

    for seg_idx, u_pos in enumerate(user_positions):
        end_pos = (
            user_positions[seg_idx + 1] if seg_idx + 1 < len(user_positions) else len(messages)
        )
        seg_msgs = messages[:end_pos]
        asst_after_user = [m for m in messages[u_pos + 1 : end_pos] if m.get("role") == "assistant"]
        if not asst_after_user:
            continue
        if decision_segments_only:
            has_tool_call = any(bool(m.get("tool_calls")) for m in asst_after_user)
            is_final_turn = seg_idx == last_active_seg_idx
            if not (has_tool_call or is_final_turn):
                continue

        prior_asst_count = sum(1 for m in messages[:u_pos] if m.get("role") == "assistant")
        failed_indices = (
            find_failed_try_assistant_indices(seg_msgs, mask_dry_run=mask_dry_run)
            if mask_failed_try
            else set()
        )

        tpl_kwargs: dict[str, Any] = {"tokenize": False, "add_generation_prompt": False}
        if tools:
            tpl_kwargs["tools"] = tools
        if disable_thinking:
            tpl_kwargs["enable_thinking"] = False

        full_text = tokenizer.apply_chat_template(seg_msgs, **tpl_kwargs)
        enc = tokenizer(
            full_text,
            truncation=True,
            max_length=max_length,
            add_special_tokens=False,
        )
        input_ids: list[int] = enc["input_ids"]
        attention_mask: list[int] = enc["attention_mask"]
        labels = [-100] * len(input_ids)

        masked_turns = 0
        supervised_turns = 0

        if im_start_id is not None and im_end_id is not None and asst_hdr:
            i = 0
            n = len(input_ids)
            hdr_len = len(asst_hdr)
            asst_span_idx = 0
            while i < n:
                if (
                    input_ids[i] == im_start_id
                    and i + 1 + hdr_len <= n
                    and input_ids[i + 1 : i + 1 + hdr_len] == asst_hdr
                ):
                    j = i + 1 + hdr_len
                    in_active_segment = asst_span_idx >= prior_asst_count
                    is_failed = asst_span_idx in failed_indices
                    should_supervise = in_active_segment and not is_failed
                    while j < n and input_ids[j] != im_end_id:
                        if should_supervise:
                            labels[j] = input_ids[j]
                        j += 1
                    if j < n and input_ids[j] == im_end_id:
                        if should_supervise:
                            labels[j] = input_ids[j]
                        j += 1
                    if in_active_segment:
                        if is_failed:
                            masked_turns += 1
                        else:
                            supervised_turns += 1
                    asst_span_idx += 1
                    i = j
                else:
                    i += 1
        else:
            labels = list(input_ids)

        if any(lb != -100 for lb in labels):
            segments.append(
                {
                    "input_ids": input_ids,
                    "attention_mask": attention_mask,
                    "labels": labels,
                    "masked_failed_try_turns": masked_turns,
                    "supervised_assistant_turns": supervised_turns,
                    "segment_index": seg_idx,
                }
            )

    return segments
