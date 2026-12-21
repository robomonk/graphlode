"""Multi-family assistant-turn loss masking with failed-<TRY> exclusion (ESC-10 offline).

Supports:
  1. Qwen ChatML (`<|im_start|>assistant\\n...<|im_end|>`),
  2. Gemma 4 / Gemma 3 (`<|turn>model\\n...<turn|>` and `<start_of_turn>model\\n...<end_of_turn>`,
     keeping `<|tool_response>...<tool_response|>` masked to `-100`), and
  3. Incremental prefix tokenization (`apply_chat_template(messages[:i+1], tokenize=True)`)
     whenever special delimiter IDs resolve to `None` or `tokenizer.unk_token_id`.

Fails closed (`ValueError`) if zero assistant tokens are isolated — NEVER falls back to
`labels = list(input_ids)` (which would unmask system, user, and tool tokens).
Zero GPU dependencies so masking invariants can be exhaustively unit-tested on CPU.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

_REPO_ROOT = str(Path(__file__).resolve().parents[2])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from graphlode.runtime.vllm_client import split_thinking_and_output  # noqa: E402
from scripts.training.cross_tokenizer_guard import deserialize_tool_arguments_dict  # noqa: E402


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


def _resolve_special_token_id(tokenizer: Any, token_str: str) -> int | None:
    """Resolve `token_str` to an integer token ID, returning `None` if unknown or `unk_token_id`."""
    conv = getattr(tokenizer, "convert_tokens_to_ids", None)
    if not callable(conv):
        return None
    tid = conv(token_str)
    if tid is None or isinstance(tid, bool) or not isinstance(tid, int) or tid < 0:
        return None
    unk_id = getattr(tokenizer, "unk_token_id", None)
    if unk_id is not None and not isinstance(unk_id, bool) and tid == unk_id:
        return None
    get_vocab_fn = getattr(tokenizer, "get_vocab", None)
    if callable(get_vocab_fn):
        vocab = get_vocab_fn()
        if isinstance(vocab, Mapping) and vocab and token_str not in vocab:
            added_fn = getattr(tokenizer, "get_added_vocab", None)
            added = added_fn() if callable(added_fn) else {}
            if not (isinstance(added, Mapping) and token_str in added):
                return None
    return tid


def _encode_header_variants(tokenizer: Any, *variants: str) -> list[list[int]]:
    encode_fn = getattr(tokenizer, "encode", None)
    if not callable(encode_fn):
        return []
    for text in variants:
        ids = [int(x) for x in encode_fn(text, add_special_tokens=False) if isinstance(x, int)]
        if ids:
            return [ids]
    return []


def _match_any_header(
    input_ids: Sequence[int],
    pos: int,
    header_variants: Sequence[Sequence[int]],
) -> int | None:
    n = len(input_ids)
    for hdr in header_variants:
        hlen = len(hdr)
        if pos + hlen <= n and list(input_ids[pos : pos + hlen]) == list(hdr):
            return hlen
    return None


def _prepare_messages_for_template(
    messages: Sequence[Mapping[str, Any]],
    tokenizer: Any,
) -> list[dict[str, Any]]:
    """Deserialize JSON-string `tool_calls` args to `dict`s and deduplicate `reasoning_content`."""
    tpl = getattr(tokenizer, "chat_template", None)
    is_gemma_tpl = isinstance(tpl, str) and ("<|turn>" in tpl or "<start_of_turn>" in tpl)
    prepared: list[dict[str, Any]] = []

    for raw_m in messages:
        m = dict(raw_m)
        if m.get("role") == "assistant":
            raw_tcs = m.get("tool_calls")
            if isinstance(raw_tcs, Sequence) and not isinstance(raw_tcs, (str, bytes)):
                norm_tcs: list[dict[str, Any]] = []
                for tc in raw_tcs:
                    if not isinstance(tc, Mapping):
                        continue
                    tc_copy = dict(tc)
                    fn_obj = tc_copy.get("function")
                    if isinstance(fn_obj, Mapping):
                        fn_copy = dict(fn_obj)
                        fn_copy["arguments"] = deserialize_tool_arguments_dict(
                            fn_copy.get("arguments", {})
                        )
                        tc_copy["function"] = fn_copy
                    elif "arguments" in tc_copy:
                        tc_copy["arguments"] = deserialize_tool_arguments_dict(
                            tc_copy.get("arguments", {})
                        )
                    norm_tcs.append(tc_copy)
                m["tool_calls"] = norm_tcs

            rc = m.get("reasoning_content")
            raw_content = str(m.get("content") or "")
            if isinstance(rc, str) and rc.strip():
                clean_rc = rc.strip()
                if "<think" in raw_content.lower() or "<thought" in raw_content.lower():
                    vis, inline_tr = split_thinking_and_output(raw_content)
                    merged = (
                        clean_rc
                        if (not inline_tr.strip() or inline_tr.strip() == clean_rc)
                        else f"{clean_rc}\n\n{inline_tr.strip()}"
                    )
                    m.pop("reasoning_content", None)
                    if is_gemma_tpl:
                        m["thinking"] = merged
                        m["content"] = vis
                    else:
                        m["content"] = (
                            f"<think>\n{merged}\n</think>\n{vis}"
                            if vis
                            else f"<think>\n{merged}\n</think>"
                        )
                elif not isinstance(tpl, str) or "reasoning_content" not in tpl:
                    m.pop("reasoning_content", None)
                    if is_gemma_tpl or m.get("thinking"):
                        m.setdefault("thinking", clean_rc)
                    else:
                        m["content"] = (
                            f"<think>\n{clean_rc}\n</think>\n{raw_content}"
                            if raw_content.strip()
                            else f"<think>\n{clean_rc}\n</think>"
                        )
        prepared.append(m)
    return prepared


def _apply_template_to_ids(
    tokenizer: Any,
    messages: list[dict[str, Any]],
    *,
    add_generation_prompt: bool,
    extra_tpl_kwargs: Mapping[str, Any],
) -> list[int]:
    rendered = tokenizer.apply_chat_template(
        messages,
        tokenize=True,
        add_generation_prompt=add_generation_prompt,
        **extra_tpl_kwargs,
    )
    if isinstance(rendered, str):
        enc = tokenizer(rendered, truncation=False, add_special_tokens=False)
        return [int(x) for x in enc["input_ids"]]
    if isinstance(rendered, Mapping) and "input_ids" in rendered:
        raw_ids = rendered["input_ids"]
    elif hasattr(rendered, "input_ids"):
        raw_ids = rendered.input_ids
    else:
        raw_ids = rendered
    if raw_ids and isinstance(raw_ids[0], list):
        return [int(x) for x in raw_ids[0]]
    return [int(x) for x in raw_ids]


def _mask_via_incremental_prefixes(
    prepared_msgs: list[dict[str, Any]],
    tokenizer: Any,
    *,
    max_length: int,
    prior_asst_count: int,
    failed_indices: set[int],
    extra_tpl_kwargs: Mapping[str, Any],
) -> tuple[list[int], list[int], list[int], int, int]:
    full_untruncated = _apply_template_to_ids(
        tokenizer,
        prepared_msgs,
        add_generation_prompt=False,
        extra_tpl_kwargs=extra_tpl_kwargs,
    )
    input_ids = full_untruncated[:max_length]
    attention_mask = [1] * len(input_ids)
    labels = [-100] * len(input_ids)

    masked_turns = 0
    supervised_turns = 0
    asst_span_idx = 0
    prev_cur_ids: list[int] = []
    search_cursor = 0

    for m_idx, msg in enumerate(prepared_msgs):
        cur_ids = _apply_template_to_ids(
            tokenizer,
            prepared_msgs[: m_idx + 1],
            add_generation_prompt=False,
            extra_tpl_kwargs=extra_tpl_kwargs,
        )
        if msg.get("role") == "assistant":
            if m_idx == 0:
                try_gen: list[int] = []
            else:
                try:
                    try_gen = _apply_template_to_ids(
                        tokenizer,
                        prepared_msgs[:m_idx],
                        add_generation_prompt=True,
                        extra_tpl_kwargs=extra_tpl_kwargs,
                    )
                except TypeError:
                    try_gen = prev_cur_ids

            if try_gen and len(try_gen) <= len(cur_ids) and cur_ids[: len(try_gen)] == try_gen:
                start_tok = len(try_gen)
            else:
                lcp = 0
                lim = min(len(prev_cur_ids), len(cur_ids))
                while lcp < lim and prev_cur_ids[lcp] == cur_ids[lcp]:
                    lcp += 1
                start_tok = lcp

            span_tokens = cur_ids[start_tok:]
            clamped_start = min(start_tok, len(input_ids))
            clamped_end = min(len(cur_ids), len(input_ids))
            matched_range: tuple[int, int] | None = None

            if (
                clamped_end > clamped_start
                and input_ids[clamped_start:clamped_end] == cur_ids[clamped_start:clamped_end]
            ):
                matched_range = (clamped_start, clamped_end)
            elif span_tokens:
                s_len = len(span_tokens)
                for pos in range(search_cursor, len(full_untruncated) - s_len + 1):
                    if full_untruncated[pos : pos + s_len] == span_tokens:
                        cs = min(pos, len(input_ids))
                        ce = min(pos + s_len, len(input_ids))
                        if ce > cs:
                            matched_range = (cs, ce)
                        break

            in_active = asst_span_idx >= prior_asst_count
            is_failed = asst_span_idx in failed_indices
            if matched_range is not None:
                rs, re_ = matched_range
                search_cursor = max(search_cursor, re_)
                if in_active:
                    if is_failed:
                        masked_turns += 1
                    else:
                        for k in range(rs, re_):
                            labels[k] = input_ids[k]
                        supervised_turns += 1
            asst_span_idx += 1

        prev_cur_ids = cur_ids

    return input_ids, attention_mask, labels, masked_turns, supervised_turns


def _tokenize_and_mask_segment(
    messages: list[dict[str, Any]],
    tokenizer: Any,
    max_length: int,
    *,
    prior_asst_count: int,
    failed_indices: set[int],
    extra_tpl_kwargs: Mapping[str, Any],
) -> tuple[list[int], list[int], list[int], int, int]:
    prepared_msgs = _prepare_messages_for_template(messages, tokenizer)

    im_start_id = _resolve_special_token_id(tokenizer, "<|im_start|>")
    im_end_id = _resolve_special_token_id(tokenizer, "<|im_end|>")
    gemma_turn_start = _resolve_special_token_id(tokenizer, "<|turn>")
    gemma_turn_end = _resolve_special_token_id(tokenizer, "<turn|>")
    if gemma_turn_start is None or gemma_turn_end is None:
        gemma_turn_start = _resolve_special_token_id(tokenizer, "<start_of_turn>")
        gemma_turn_end = _resolve_special_token_id(tokenizer, "<end_of_turn>")

    use_chatml = (
        im_start_id is not None
        and im_end_id is not None
        and bool(_encode_header_variants(tokenizer, "assistant\n", "assistant"))
    )
    use_gemma = (
        not use_chatml
        and gemma_turn_start is not None
        and gemma_turn_end is not None
        and bool(_encode_header_variants(tokenizer, "model\n", "model"))
    )

    if not use_chatml and not use_gemma:
        return _mask_via_incremental_prefixes(
            prepared_msgs,
            tokenizer,
            max_length=max_length,
            prior_asst_count=prior_asst_count,
            failed_indices=failed_indices,
            extra_tpl_kwargs=extra_tpl_kwargs,
        )

    full_text = tokenizer.apply_chat_template(
        prepared_msgs,
        tokenize=False,
        add_generation_prompt=False,
        **extra_tpl_kwargs,
    )
    enc = tokenizer(
        full_text,
        truncation=True,
        max_length=max_length,
        add_special_tokens=False,
    )
    input_ids: list[int] = [int(x) for x in enc["input_ids"]]
    attention_mask: list[int] = [int(x) for x in enc["attention_mask"]]
    labels = [-100] * len(input_ids)

    masked_turns = 0
    supervised_turns = 0
    n = len(input_ids)

    if use_chatml:
        assert im_start_id is not None and im_end_id is not None
        asst_hdrs = _encode_header_variants(tokenizer, "assistant\n", "assistant")
        i = 0
        asst_span_idx = 0
        while i < n:
            if input_ids[i] == im_start_id:
                hlen = _match_any_header(input_ids, i + 1, asst_hdrs)
                if hlen is not None:
                    j = i + 1 + hlen
                    in_active = asst_span_idx >= prior_asst_count
                    is_failed = asst_span_idx in failed_indices
                    should_supervise = in_active and not is_failed
                    unmasked_any = False
                    while j < n and input_ids[j] != im_end_id:
                        if should_supervise:
                            labels[j] = input_ids[j]
                            unmasked_any = True
                        j += 1
                    if j < n and input_ids[j] == im_end_id:
                        if should_supervise:
                            labels[j] = input_ids[j]
                            unmasked_any = True
                        j += 1
                    if in_active:
                        if is_failed:
                            masked_turns += 1
                        elif unmasked_any:
                            supervised_turns += 1
                    asst_span_idx += 1
                    i = j
                    continue
            i += 1
        return input_ids, attention_mask, labels, masked_turns, supervised_turns

    # Gemma 4 / Gemma 3 (`<|turn>model\n...<turn|>` or `<start_of_turn>model\n...<end_of_turn>`)
    assert gemma_turn_start is not None and gemma_turn_end is not None
    model_hdrs = _encode_header_variants(tokenizer, "model\n", "model")
    tr_open_id = _resolve_special_token_id(tokenizer, "<|tool_response>")
    tr_close_id = _resolve_special_token_id(tokenizer, "<tool_response|>")

    def _flush_gemma_subspan(
        subspan_buf: list[int],
        flushed_already: bool,
        turn_end_pos: int | None = None,
    ) -> None:
        nonlocal asst_span_idx, masked_turns, supervised_turns
        positions = list(subspan_buf)
        if turn_end_pos is not None and (positions or not flushed_already):
            positions.append(turn_end_pos)
        if not positions:
            return
        in_active = asst_span_idx >= prior_asst_count
        is_failed = asst_span_idx in failed_indices
        if in_active:
            if is_failed:
                masked_turns += 1
            else:
                for pos in positions:
                    labels[pos] = input_ids[pos]
                supervised_turns += 1
        asst_span_idx += 1
        subspan_buf.clear()

    i = 0
    asst_span_idx = 0
    while i < n:
        if input_ids[i] == gemma_turn_start:
            hlen = _match_any_header(input_ids, i + 1, model_hdrs)
            if hlen is not None:
                j = i + 1 + hlen
                subspan_positions: list[int] = []
                has_flushed_in_turn = False
                while j < n and input_ids[j] != gemma_turn_end:
                    if (
                        tr_open_id is not None
                        and tr_close_id is not None
                        and input_ids[j] == tr_open_id
                    ):
                        if subspan_positions:
                            _flush_gemma_subspan(subspan_positions, has_flushed_in_turn, None)
                            has_flushed_in_turn = True
                        # Keep `<|tool_response>...<tool_response|>` masked strictly to -100!
                        j += 1
                        while (
                            j < n and input_ids[j] != tr_close_id and input_ids[j] != gemma_turn_end
                        ):
                            j += 1
                        if j < n and input_ids[j] == tr_close_id:
                            j += 1
                        continue
                    subspan_positions.append(j)
                    j += 1

                if j < n and input_ids[j] == gemma_turn_end:
                    _flush_gemma_subspan(subspan_positions, has_flushed_in_turn, j)
                    j += 1
                else:
                    _flush_gemma_subspan(subspan_positions, has_flushed_in_turn, None)
                i = j
                continue
        i += 1

    return input_ids, attention_mask, labels, masked_turns, supervised_turns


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
    positive SFT gradient for bad tool calls, while subsequent reflection and recovery turns
    remain fully supervised. Fails closed (`ValueError`) if zero assistant tokens are isolated.
    """
    messages: list[dict[str, Any]] = list(row.get("messages") or [])
    tools = row.get("tools")

    extra_tpl_kwargs: dict[str, Any] = {}
    if tools:
        extra_tpl_kwargs["tools"] = tools
    if disable_thinking:
        extra_tpl_kwargs["enable_thinking"] = False
    if preserve_all_think and not disable_thinking:
        alt_tpl = _template_preserving_all_think(tokenizer)
        if alt_tpl is not None:
            extra_tpl_kwargs["chat_template"] = alt_tpl

    failed_asst_indices = (
        find_failed_try_assistant_indices(messages, mask_dry_run=mask_dry_run)
        if mask_failed_try
        else set()
    )

    input_ids, attention_mask, labels, masked_turns, supervised_turns = _tokenize_and_mask_segment(
        messages,
        tokenizer,
        max_length,
        prior_asst_count=0,
        failed_indices=failed_asst_indices,
        extra_tpl_kwargs=extra_tpl_kwargs,
    )

    if not any(lb != -100 for lb in labels) and masked_turns == 0:
        raise ValueError(
            "Zero assistant tokens isolated for loss masking "
            "(fail-closed; refusing to unmask system/user/tool tokens)."
        )

    return {
        "input_ids": input_ids,
        "attention_mask": attention_mask,
        "labels": labels,
        "masked_failed_try_turns": masked_turns,
        "supervised_assistant_turns": supervised_turns,
    }


tokenize_and_mask_chatml = tokenize_with_assistant_mask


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
    """Split a multi-turn trajectory into per-user-turn segments across Qwen, Gemma 4, or prefix."""
    messages: list[dict[str, Any]] = list(row.get("messages") or [])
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

    extra_tpl_kwargs: dict[str, Any] = {}
    if tools:
        extra_tpl_kwargs["tools"] = tools
    if disable_thinking:
        extra_tpl_kwargs["enable_thinking"] = False

    segments: list[dict[str, Any]] = []
    total_masked_turns = 0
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

        input_ids, attention_mask, labels, masked_turns, supervised_turns = (
            _tokenize_and_mask_segment(
                seg_msgs,
                tokenizer,
                max_length,
                prior_asst_count=prior_asst_count,
                failed_indices=failed_indices,
                extra_tpl_kwargs=extra_tpl_kwargs,
            )
        )
        total_masked_turns += masked_turns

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

    if not segments and total_masked_turns == 0:
        raise ValueError(
            "Zero assistant tokens isolated across conversation segments "
            "(fail-closed; refusing to unmask system/user/tool tokens)."
        )

    return segments


__all__ = [
    "find_failed_try_assistant_indices",
    "tokenize_and_mask_chatml",
    "tokenize_per_user_turn_segments",
    "tokenize_with_assistant_mask",
]
