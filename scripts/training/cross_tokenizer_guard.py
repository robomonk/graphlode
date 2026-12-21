"""Exact tokenizer identity guard and multi-family trajectory canonicalizer (ESC-10 offline).

Strictly excluded from `[tool.hatch.build.targets.wheel]` and customer Docker images.
Zero GPU (`torch`, `transformers`, `peft`) or `httpx` imports at module load time.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

from graphlode.runtime.vllm_client import split_thinking_and_output

TargetFamily = Literal["qwen3_5", "gemma4", "qwen3"]
VALID_TARGET_FAMILIES: frozenset[str] = frozenset({"qwen3_5", "gemma4", "qwen3"})

_CHANNEL_OR_ALT_THOUGHT_RE = re.compile(
    r"<\|channel>\s*thought\s*(.*?)<channel\|>"
    r"|<start_of_thought>\s*(.*?)\s*</end_of_thought>",
    re.DOTALL | re.IGNORECASE,
)

_TOOL_CALL_BLOCK_RE = re.compile(
    r"<\|tool_call>\s*(.*?)\s*<tool_call\|>"
    r"|<\|tool_call\|>\s*(.*?)\s*<\|/tool_call\|>"
    r"|<\|tool_call\|>\s*(.*?)\s*<\|tool_call\|>"
    r"|<tool_call>\s*(.*?)\s*</tool_call>"
    r"|(<function=[^>\s]+>.*?</function>)",
    re.DOTALL | re.IGNORECASE,
)
_XML_FUNCTION_RE = re.compile(
    r"<function=([^>\s]+)>\s*(.*?)\s*</function>",
    re.DOTALL | re.IGNORECASE,
)
_XML_PARAM_RE = re.compile(
    r"<parameter=([^>\s]+)>\s*(.*?)\s*</parameter>",
    re.DOTALL | re.IGNORECASE,
)
_GEMMA_CALL_RE = re.compile(r"^call:([A-Za-z0-9_.:-]+)\s*(\{.*\})\s*$", re.DOTALL)
_JSON_NUM_RE = re.compile(r"-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?")

_CONTROL_TOKEN_RE = re.compile(
    r"<\|im_start\|>|<\|im_end\|>"
    r"|<start_of_turn>|<end_of_turn>"
    r"|<\|turn>|<turn\|>"
    r"|<\|channel>|<channel\|>"
    r"|<\|tool_call\|>|<\|/tool_call\|>|<\|tool_call>|<tool_call\|>"
    r"|<\|tool_response>|<tool_response\|>"
    r"|<\|\"\|>",
    re.IGNORECASE,
)
_ASSISTANT_STRAY_TAG_RE = re.compile(
    r"</?tool_call>|</?think>|</?thought>|<\|/?thought\|?>|<thought\|>"
    r"|<start_of_thought>|</end_of_thought>|</?tool_response>",
    re.IGNORECASE,
)
_TOOL_RESPONSE_WRAP_RE = re.compile(
    r"<\|tool_response>\s*(.*?)\s*<tool_response\|>"
    r"|<tool_response>\s*(.*?)\s*</tool_response>",
    re.DOTALL | re.IGNORECASE,
)


class CrossTokenizerMismatchError(ValueError):
    """Raised fail-closed when teacher and student tokenizers lack exact vocabulary identity."""


def detect_target_family(model_name: str) -> TargetFamily:
    """Infer canonical student family (`qwen3_5`, `gemma4`, `qwen3`) from model ID or path."""
    low = model_name.strip().lower()
    if "gemma" in low:
        return "gemma4"
    if "qwen3.5" in low or "qwen3_5" in low or "qwen-3.5" in low:
        return "qwen3_5"
    return "qwen3"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _extract_vocab_mapping(tokenizer: Any, *, label: str) -> dict[str, int]:
    get_vocab_fn = getattr(tokenizer, "get_vocab", None)
    if not callable(get_vocab_fn):
        raise CrossTokenizerMismatchError(f"{label} tokenizer does not expose callable get_vocab()")
    raw_vocab = get_vocab_fn()
    if not isinstance(raw_vocab, Mapping) or not raw_vocab:
        raise CrossTokenizerMismatchError(
            f"{label} tokenizer get_vocab() must return a non-empty token->id mapping"
        )
    out: dict[str, int] = {}
    for tok, idx in raw_vocab.items():
        if not isinstance(tok, str) or isinstance(idx, bool) or not isinstance(idx, int):
            raise CrossTokenizerMismatchError(
                f"{label} tokenizer contains invalid vocab entry {tok!r}: {idx!r}"
            )
        out[tok] = idx
    return out


def _extract_added_vocab(tokenizer: Any) -> dict[str, int]:
    fn = getattr(tokenizer, "get_added_vocab", None)
    if not callable(fn):
        return {}
    raw = fn()
    if not isinstance(raw, Mapping):
        return {}
    return {str(k): int(v) for k, v in raw.items() if not isinstance(v, bool)}


def verify_exact_tokenizer_identity(
    teacher_tokenizer: Any,
    student_tokenizer: Any,
    *,
    teacher_dir: Path | None = None,
    student_dir: Path | None = None,
    allow_cross_tokenizer_experimental: bool = False,
) -> dict[str, Any]:
    """Verify exact full-vocabulary `token -> id` bijection for same-family Rollout OPD.

    Checks:
      1. Full `get_vocab()` `token -> id` bijection and exact equality.
      2. Declared `vocab_size` parity across teacher and student.
      3. Special token IDs (`bos_token_id`, `eos_token_id`, `pad_token_id`).
      4. Added tokens (`get_added_vocab()`) exact parity.
      5. Optional `tokenizer.json` and `tokenizer_config.json` SHA-256 parity when
         `teacher_dir` and `student_dir` are supplied.
    """
    vocab_a = _extract_vocab_mapping(teacher_tokenizer, label="teacher")
    vocab_b = _extract_vocab_mapping(student_tokenizer, label="student")

    discrepancies: list[str] = []

    bijection_a = len(set(vocab_a.values())) == len(vocab_a)
    bijection_b = len(set(vocab_b.values())) == len(vocab_b)
    if not bijection_a:
        discrepancies.append("teacher get_vocab() is not a strict token->id bijection")
    if not bijection_b:
        discrepancies.append("student get_vocab() is not a strict token->id bijection")

    all_tokens = set(vocab_a) | set(vocab_b)
    mismatched_tokens = [tok for tok in all_tokens if vocab_a.get(tok) != vocab_b.get(tok)]
    if len(vocab_a) != len(vocab_b) or mismatched_tokens:
        sample = sorted(mismatched_tokens)[:5]
        discrepancies.append(
            f"vocab token->id mismatch (teacher_len={len(vocab_a)}, student_len={len(vocab_b)}, "
            f"mismatched={len(mismatched_tokens)}, sample={sample})"
        )

    t_vocab_size = int(getattr(teacher_tokenizer, "vocab_size", len(vocab_a)))
    s_vocab_size = int(getattr(student_tokenizer, "vocab_size", len(vocab_b)))
    if t_vocab_size != s_vocab_size:
        discrepancies.append(
            f"vocab_size mismatch: teacher={t_vocab_size} vs student={s_vocab_size}"
        )

    special_tokens_report: dict[str, dict[str, int | None]] = {}
    for attr in ("bos_token_id", "eos_token_id", "pad_token_id"):
        t_val = getattr(teacher_tokenizer, attr, None)
        s_val = getattr(student_tokenizer, attr, None)
        special_tokens_report[attr] = {"teacher": t_val, "student": s_val}
        if t_val != s_val:
            discrepancies.append(f"{attr} mismatch: teacher={t_val!r} vs student={s_val!r}")

    added_a = _extract_added_vocab(teacher_tokenizer)
    added_b = _extract_added_vocab(student_tokenizer)
    if added_a != added_b:
        diff_added = sorted(
            tok for tok in (set(added_a) | set(added_b)) if added_a.get(tok) != added_b.get(tok)
        )[:5]
        discrepancies.append(
            f"added tokens mismatch (teacher={len(added_a)}, student={len(added_b)}, "
            f"sample={diff_added})"
        )

    teacher_tok_sha: str | None = None
    student_tok_sha: str | None = None
    teacher_cfg_sha: str | None = None
    student_cfg_sha: str | None = None

    if teacher_dir is not None:
        t_path = Path(teacher_dir)
        if (t_path / "tokenizer.json").is_file():
            teacher_tok_sha = _sha256_file(t_path / "tokenizer.json")
        if (t_path / "tokenizer_config.json").is_file():
            teacher_cfg_sha = _sha256_file(t_path / "tokenizer_config.json")

    if student_dir is not None:
        s_path = Path(student_dir)
        if (s_path / "tokenizer.json").is_file():
            student_tok_sha = _sha256_file(s_path / "tokenizer.json")
        if (s_path / "tokenizer_config.json").is_file():
            student_cfg_sha = _sha256_file(s_path / "tokenizer_config.json")

    if teacher_dir is not None and student_dir is not None:
        if (teacher_tok_sha is not None or student_tok_sha is not None) and (
            teacher_tok_sha != student_tok_sha
        ):
            discrepancies.append(
                f"tokenizer.json SHA-256 mismatch: teacher={teacher_tok_sha} vs "
                f"student={student_tok_sha}"
            )
        if (teacher_cfg_sha is not None or student_cfg_sha is not None) and (
            teacher_cfg_sha != student_cfg_sha
        ):
            discrepancies.append(
                f"tokenizer_config.json SHA-256 mismatch: teacher={teacher_cfg_sha} vs "
                f"student={student_cfg_sha}"
            )

    exact_match = len(discrepancies) == 0
    if not exact_match and not allow_cross_tokenizer_experimental:
        raise CrossTokenizerMismatchError(
            "Cross-tokenizer or mismatched vocabulary rejected fail-closed: "
            + "; ".join(discrepancies)
        )

    return {
        "exact_vocab_match": exact_match,
        "opd_eligible": exact_match,
        "teacher_vocab_size": t_vocab_size,
        "student_vocab_size": s_vocab_size,
        "mismatched_tokens_count": len(mismatched_tokens),
        "added_tokens_count": len(added_a),
        "special_tokens": special_tokens_report,
        "teacher_tokenizer_sha256": teacher_tok_sha,
        "student_tokenizer_sha256": student_tok_sha,
        "teacher_tokenizer_config_sha256": teacher_cfg_sha,
        "student_tokenizer_config_sha256": student_cfg_sha,
        "discrepancies": discrepancies,
    }


def _coerce_scalar_value(raw: str) -> Any:
    val = raw.strip()
    if val in {"true", "false", "null"}:
        return json.loads(val)
    if val and val[0] in "{[":
        try:
            return json.loads(val)
        except json.JSONDecodeError:
            return val
    if _JSON_NUM_RE.fullmatch(val):
        try:
            return json.loads(val)
        except json.JSONDecodeError:
            return val
    return val


def _canonical_json_args(raw_args: Any) -> str:
    if isinstance(raw_args, str):
        stripped = raw_args.strip()
        if not stripped:
            return "{}"
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            return json.dumps({"raw": stripped}, sort_keys=True, ensure_ascii=False)
        return json.dumps(parsed, sort_keys=True, ensure_ascii=False)
    if raw_args is None:
        return "{}"
    return json.dumps(raw_args, sort_keys=True, ensure_ascii=False, default=str)


def _normalize_tool_call_entry(
    raw_tc: Mapping[str, Any],
    *,
    default_id: str,
) -> dict[str, Any] | None:
    fn_block = raw_tc.get("function")
    if isinstance(fn_block, Mapping):
        fn_name = str(fn_block.get("name") or "").strip()
        raw_args = fn_block.get("arguments", {})
    else:
        fn_name = str(raw_tc.get("name") or "").strip()
        raw_args = raw_tc.get("arguments", {})
    if not fn_name:
        return None
    tc_id = str(raw_tc.get("id") or default_id).strip() or default_id
    return {
        "id": tc_id,
        "type": "function",
        "function": {
            "name": fn_name,
            "arguments": _canonical_json_args(raw_args),
        },
    }


def _parse_tool_call_payload(blob: str, *, default_id: str) -> dict[str, Any] | None:
    stripped = blob.strip()
    if not stripped:
        return None

    xml_match = _XML_FUNCTION_RE.search(stripped)
    if xml_match is not None:
        fn_name = xml_match.group(1).strip()
        body = xml_match.group(2)
        args: dict[str, Any] = {}
        for pm in _XML_PARAM_RE.finditer(body):
            args[pm.group(1).strip()] = _coerce_scalar_value(pm.group(2))
        return {
            "id": default_id,
            "type": "function",
            "function": {
                "name": fn_name,
                "arguments": _canonical_json_args(args),
            },
        }

    gemma_match = _GEMMA_CALL_RE.match(stripped)
    if gemma_match is not None:
        fn_name = gemma_match.group(1).strip()
        raw_obj = gemma_match.group(2).replace('<|"|>', '"')
        try:
            parsed_gemma = json.loads(raw_obj)
        except json.JSONDecodeError:
            parsed_gemma = {"raw": gemma_match.group(2)}
        return {
            "id": default_id,
            "type": "function",
            "function": {
                "name": fn_name,
                "arguments": _canonical_json_args(parsed_gemma),
            },
        }

    if stripped.startswith("{"):
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            return None
        if isinstance(parsed, Mapping):
            return _normalize_tool_call_entry(parsed, default_id=default_id)
    return None


def _strip_control_tokens(text: str, *, assistant: bool = False) -> str:
    cleaned = _CONTROL_TOKEN_RE.sub("", text)
    if assistant:
        cleaned = _ASSISTANT_STRAY_TAG_RE.sub("", cleaned)
    return cleaned.strip()


def render_canonical_episode_for_student(
    episode: Mapping[str, Any],
    *,
    target_family: TargetFamily,
) -> list[dict[str, Any]]:
    """Normalize a verified multi-family episode into clean messages for `target_family`."""
    if target_family not in VALID_TARGET_FAMILIES:
        raise ValueError(
            f"Unsupported target_family={target_family!r}; "
            f"expected one of {sorted(VALID_TARGET_FAMILIES)}"
        )

    raw_messages = episode.get("messages") or []
    canonical: list[dict[str, Any]] = []

    for msg_idx, raw_msg in enumerate(raw_messages):
        if not isinstance(raw_msg, Mapping):
            continue
        role = str(raw_msg.get("role") or "").strip()
        raw_content = str(raw_msg.get("content") or "")

        if role == "tool":
            unwrapped = _TOOL_RESPONSE_WRAP_RE.sub(
                lambda m: (m.group(1) if m.group(1) is not None else m.group(2) or "").strip(),
                raw_content,
            )
            out_tool: dict[str, Any] = {
                "role": "tool",
                "content": _strip_control_tokens(unwrapped, assistant=False),
            }
            if raw_msg.get("tool_call_id") is not None:
                out_tool["tool_call_id"] = str(raw_msg["tool_call_id"])
            if raw_msg.get("name") is not None:
                out_tool["name"] = str(raw_msg["name"])
            canonical.append(out_tool)
            continue

        if role != "assistant":
            out_other: dict[str, Any] = {
                "role": role,
                "content": _strip_control_tokens(raw_content, assistant=False),
            }
            if raw_msg.get("name") is not None:
                out_other["name"] = str(raw_msg["name"])
            canonical.append(out_other)
            continue

        # 1. Extract alternate channel thoughts + core vllm_client multi-family thoughts
        alt_thoughts: list[str] = []
        for alt_m in _CHANNEL_OR_ALT_THOUGHT_RE.finditer(raw_content):
            body = next((g for g in alt_m.groups() if g is not None), "")
            cleaned_alt = _strip_control_tokens(body, assistant=True)
            if cleaned_alt:
                alt_thoughts.append(cleaned_alt)
        pre_cleaned = _CHANNEL_OR_ALT_THOUGHT_RE.sub("", raw_content)
        extra_rc_parts: list[str] = list(alt_thoughts)
        for field_name in ("reasoning_content", "thinking", "reasoning"):
            extra = raw_msg.get(field_name)
            if isinstance(extra, str):
                cleaned_extra = _strip_control_tokens(extra, assistant=True)
                if cleaned_extra and cleaned_extra not in extra_rc_parts:
                    extra_rc_parts.append(cleaned_extra)

        non_thought, extracted_trace = split_thinking_and_output(
            pre_cleaned,
            reasoning_content="\n\n".join(extra_rc_parts) if extra_rc_parts else None,
        )
        reasoning = _strip_control_tokens(extracted_trace, assistant=True)

        # 2. Extract native tool_calls first, then fallback markup outside thoughts
        normalized_calls: list[dict[str, Any]] = []
        seen_signatures: set[tuple[str, str]] = set()
        raw_native = raw_msg.get("tool_calls")
        if isinstance(raw_native, Sequence) and not isinstance(raw_native, (str, bytes)):
            for k, tc in enumerate(raw_native):
                if isinstance(tc, Mapping):
                    norm = _normalize_tool_call_entry(tc, default_id=f"call_{msg_idx}_{k}")
                    if norm is not None:
                        sig = (norm["function"]["name"], norm["function"]["arguments"])
                        seen_signatures.add(sig)
                        normalized_calls.append(norm)

        visible_chunks: list[str] = []
        last_end = 0
        for match in _TOOL_CALL_BLOCK_RE.finditer(non_thought):
            visible_chunks.append(non_thought[last_end : match.start()])
            blob = next((g for g in match.groups() if g is not None), "")
            parsed = _parse_tool_call_payload(
                blob,
                default_id=f"call_{msg_idx}_{len(normalized_calls)}",
            )
            if parsed is not None:
                sig = (parsed["function"]["name"], parsed["function"]["arguments"])
                if sig not in seen_signatures:
                    seen_signatures.add(sig)
                    normalized_calls.append(parsed)
            last_end = match.end()
        visible_chunks.append(non_thought[last_end:])
        visible_content = _strip_control_tokens("".join(visible_chunks), assistant=True)

        out_asst: dict[str, Any] = {"role": "assistant"}
        if target_family in {"qwen3_5", "qwen3"}:
            if reasoning:
                out_asst["reasoning_content"] = reasoning
                out_asst["content"] = (
                    f"<think>\n{reasoning}\n</think>\n{visible_content}"
                    if visible_content
                    else f"<think>\n{reasoning}\n</think>"
                )
            else:
                out_asst["content"] = visible_content
        else:
            out_asst["content"] = visible_content
            if reasoning:
                out_asst["thinking"] = reasoning
                out_asst["reasoning_content"] = reasoning

        if normalized_calls:
            out_asst["tool_calls"] = normalized_calls
        canonical.append(out_asst)

    return canonical


__all__ = [
    " VALID_TARGET_FAMILIES".strip(),
    "CrossTokenizerMismatchError",
    "TargetFamily",
    "detect_target_family",
    "render_canonical_episode_for_student",
    "verify_exact_tokenizer_identity",
]
