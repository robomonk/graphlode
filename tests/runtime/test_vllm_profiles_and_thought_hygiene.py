"""Tests for multi-family vLLM profiles, Gemma 4 thought hygiene, and Multi-LoRA overrides."""

from __future__ import annotations

import http.server
import json
import re
import threading
from dataclasses import FrozenInstanceError
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from graphlode.runtime.vllm_client import (
    VllmConfig,
    VllmInferenceClient,
    VllmModelProfile,
    has_thinking_leak,
    resolve_vllm_model_profile,
    split_thinking_and_output,
    strip_thinking_for_user,
)

_VALID_MODEL_OVERRIDE_RE = re.compile(r"^[a-zA-Z0-9_./:-]{1,128}\Z")


def test_gemma4_asymmetric_and_orphan_thought_delimiters_fail_closed() -> None:
    # 1. Gemma 4 asymmetric <|thought|>...<thought|> and explicit <|thought|>...<|/thought|>
    out_asym, trace_asym = split_thinking_and_output(
        "<|thought|>secret plan<thought|>Approved PO #12"
    )
    assert out_asym == "Approved PO #12"
    assert trace_asym == "secret plan"
    assert strip_thinking_for_user("<|thought|>secret plan<thought|>Approved PO #12") == (
        "Approved PO #12"
    )
    assert not has_thinking_leak(out_asym)

    out_pipe_slash, trace_pipe_slash = split_thinking_and_output(
        "<|thought|>verify 3-way match<|/thought|>Invoice #884 cleared"
    )
    assert out_pipe_slash == "Invoice #884 cleared"
    assert trace_pipe_slash == "verify 3-way match"

    # Symmetric <|thought|>...<|thought|> fallback
    out_sym, trace_sym = split_thinking_and_output(
        "<|thought|>symmetric fallback plan<|thought|>Approved ECO #7"
    )
    assert out_sym == "Approved ECO #7"
    assert trace_sym == "symmetric fallback plan"

    # Standard <thought>...</thought> and case-insensitive variants
    out_std, trace_std = split_thinking_and_output(
        "<THOUGHT>internal margin is 44%</THOUGHT>\nQuote ready."
    )
    assert out_std == "Quote ready."
    assert trace_std == "internal margin is 44%"

    out_ci, trace_ci = split_thinking_and_output(
        "<|THOUGHT|>check supplier tier<THOUGHT|>Tier-1 confirmed"
    )
    assert out_ci == "Tier-1 confirmed"
    assert trace_ci == "check supplier tier"

    # 2. Unclosed opening tags fail closed to EOF and record trailing content in trace
    for opener in ("<|thought|>", "<thought>", "<think>", "<|THOUGHT|>", "<THOUGHT>", "<THINK>"):
        unclosed_out, unclosed_trace = split_thinking_and_output(
            f"Safe prefix {opener}truncated secret"
        )
        assert unclosed_out == "Safe prefix"
        assert unclosed_trace == "truncated secret"
        assert not has_thinking_leak(unclosed_out)

    # Truncated partial opening tag fragments without closing '>'
    for partial_open in ("<|thought", "<|thought|", "<thought", "<think"):
        part_out, part_trace = split_thinking_and_output(
            f"Safe prefix {partial_open} truncated secret"
        )
        assert part_out == "Safe prefix"
        assert "truncated secret" in part_trace
        assert not has_thinking_leak(part_out)

    # 3. Orphan closing tags strip everything prior to the final orphan closer fail-closed
    for closer in ("<thought|>", "<|/thought|>", "</thought>", "</think>", "<THOUGHT|>"):
        orphan_out, orphan_trace = split_thinking_and_output(
            f"orphan secret {closer}Final safe answer"
        )
        assert orphan_out == "Final safe answer"
        assert orphan_trace == "orphan secret"
        assert not has_thinking_leak(orphan_out)

    multi_orphan_out, multi_orphan_trace = split_thinking_and_output(
        "first leaked chain <thought|> second leaked chain <|/thought|>Final safe answer"
    )
    assert multi_orphan_out == "Final safe answer"
    assert "first leaked chain" in multi_orphan_trace
    assert "second leaked chain" in multi_orphan_trace

    # Orphan closer followed by unclosed opener must preserve middle safe text only
    sandwich_out, sandwich_trace = split_thinking_and_output(
        "leaked prefix <thought|>Safe middle answer <|thought|>leaked trailing CoT"
    )
    assert sandwich_out == "Safe middle answer"
    assert "leaked prefix" in sandwich_trace
    assert "leaked trailing CoT" in sandwich_trace

    # 4. Multiple reasoning blocks in one response across tag styles
    multi_out, multi_trace = split_thinking_and_output(
        "<|thought|>step 1<thought|>First. "
        "<thought>step 2</thought>Second. "
        "<|thought|>step 3<|/thought|>Third. "
        "<think>step 4</think>Fourth.",
        reasoning_content="step 0 from parser",
    )
    assert multi_out == "First. Second. Third. Fourth."
    assert multi_trace == "step 0 from parser\n\nstep 1\n\nstep 2\n\nstep 3\n\nstep 4"
    assert not has_thinking_leak(multi_out)

    # 5. Cross-delimiter mentions & nested/spliced adversarial inputs fail closed
    cross_mention_out, _ = split_thinking_and_output(
        "<|thought|>Never expose <think> tags to external buyers.<thought|>Approved PO #12"
    )
    assert cross_mention_out == "Approved PO #12"

    cross_unclosed_out, cross_unclosed_trace = split_thinking_and_output(
        "<|thought|>Qwen uses </think> and internal cost is $910"
    )
    assert cross_unclosed_out == ""
    assert "$910" in cross_unclosed_trace

    nested_gemma_out, nested_gemma_trace = split_thinking_and_output(
        "<|thought|>outer <|thought|>inner<thought|> LEAKED_OUTER_PLAN"
    )
    assert nested_gemma_out == ""
    assert "LEAKED_OUTER_PLAN" in nested_gemma_trace

    spliced_out, spliced_trace = split_thinking_and_output(
        "<|tho<think>inner</think>ught|>LEAKED_SPLICED_SECRET"
    )
    assert spliced_out == ""
    assert "LEAKED_SPLICED_SECRET" in spliced_trace
    assert not has_thinking_leak(spliced_out)

    # 6. has_thinking_leak detection across all delimiters
    for leaky in (
        "prefix <think> secret",
        "prefix </think> suffix",
        "prefix <thought> secret",
        "prefix </thought> suffix",
        "prefix <|thought|> secret",
        "prefix <thought|> suffix",
        "prefix <|/thought|> suffix",
        "prefix <|THOUGHT|> secret",
        "prefix <THOUGHT|> suffix",
        "prefix <|/THOUGHT|> suffix",
        "prefix <think attr='1'>",
        "prefix <thought attr='1'>",
        "truncated <|thought",
        "truncated <thought|",
    ):
        assert has_thinking_leak(leaky) is True, f"Failed to flag {leaky!r}"

    for clean_sample in (
        "",
        "Approved PO #12",
        "Order total < $500 and lead time > 3 days",
        "We think this thoughtful CAPA response is complete.",
    ):
        assert has_thinking_leak(clean_sample) is False, f"False leak on {clean_sample!r}"


def test_malformed_angle_crossing_and_punctuation_truncated_delimiters_fail_closed() -> None:
    # 1. Malformed/truncated closing tags missing '>' before a subsequent '<' opener
    c1_out, c1_trace = split_thinking_and_output("prefix </think foo <think>SECRET_PLAN_LEAKED")
    assert c1_out == ""
    assert "prefix" in c1_trace
    assert "SECRET_PLAN_LEAKED" in c1_trace
    assert not has_thinking_leak(c1_out)

    c2_out, c2_trace = split_thinking_and_output(
        "<think>secret 1</think foo <think>SECRET_2_LEAKED"
    )
    assert c2_out == ""
    assert "secret 1" in c2_trace
    assert "SECRET_2_LEAKED" in c2_trace
    assert not has_thinking_leak(c2_out)

    c3_out, c3_trace = split_thinking_and_output("<|/thought foo <|thought|>SECRET_3_LEAKED")
    assert c3_out == ""
    assert "SECRET_3_LEAKED" in c3_trace
    assert not has_thinking_leak(c3_out)

    # 2. Mid-string asymmetric '<thought|' missing closing '>'
    c4_out, c4_trace = split_thinking_and_output("leaked_secret <thought| Final answer")
    assert c4_out == "Final answer"
    assert c4_trace == "leaked_secret"
    assert not has_thinking_leak(c4_out)

    c5_out, c5_trace = split_thinking_and_output("leaked_secret <thought|<|thought|>more_secret")
    assert c5_out == ""
    assert "leaked_secret" in c5_trace
    assert "more_secret" in c5_trace
    assert not has_thinking_leak(c5_out)

    # 3. Punctuation-truncated openers lacking '>'
    for raw_input, secret_token in (
        ("Safe prefix <think: secret", "secret"),
        ("Safe prefix <|thought/secret", "secret"),
        ('Safe prefix <thought"attr secret', "secret"),
    ):
        assert has_thinking_leak(raw_input) is True, f"Expected leak detection on {raw_input!r}"
        p_out, p_trace = split_thinking_and_output(raw_input)
        assert p_out == "Safe prefix"
        assert secret_token in p_trace
        assert not has_thinking_leak(p_out)


def test_gemma4_channel_thought_and_start_of_thought_delimiters_fail_closed() -> None:
    # 1. Gemma 4 native HF template <|channel>thought\n...<channel|>
    ch_out, ch_trace = split_thinking_and_output(
        "<|channel>thought\nsecret plan<channel|>Final answer"
    )
    assert ch_out == "Final answer"
    assert ch_trace == "secret plan"
    assert (
        strip_thinking_for_user("<|channel>thought\nsecret plan<channel|>Final answer")
        == "Final answer"
    )
    assert not has_thinking_leak(ch_out)

    # Unclosed <|channel>thought variants strip fail-closed
    unch_out, unch_trace = split_thinking_and_output(
        "Safe prefix <|channel>thought\ntruncated secret"
    )
    assert unch_out == "Safe prefix"
    assert unch_trace == "truncated secret"

    unch_bare_out, unch_bare_trace = split_thinking_and_output("Safe prefix <|channel>thought")
    assert unch_bare_out == "Safe prefix"
    assert unch_bare_trace == ""

    # Orphan <channel|> closer strips prefix fail-closed
    orph_ch_out, orph_ch_trace = split_thinking_and_output("orphan secret <channel|>Final answer")
    assert orph_ch_out == "Final answer"
    assert orph_ch_trace == "orphan secret"

    # 2. <start_of_thought>...<end_of_thought> / </end_of_thought> / </start_of_thought>
    for closer in ("<end_of_thought>", "</end_of_thought>", "</start_of_thought>"):
        sot_out, sot_trace = split_thinking_and_output(
            f"<start_of_thought>secret{closer}Final answer"
        )
        assert sot_out == "Final answer"
        assert sot_trace == "secret"
        assert not has_thinking_leak(sot_out)

    unsot_out, unsot_trace = split_thinking_and_output("Safe prefix <start_of_thought>secret")
    assert unsot_out == "Safe prefix"
    assert unsot_trace == "secret"

    unsot_part_out, unsot_part_trace = split_thinking_and_output(
        "Safe prefix <start_of_thought secret"
    )
    assert unsot_part_out == "Safe prefix"
    assert "secret" in unsot_part_trace

    for orphan_sot_closer in ("<end_of_thought>", "</end_of_thought>", "</start_of_thought>"):
        osot_out, osot_trace = split_thinking_and_output(f"secret{orphan_sot_closer}Final")
        assert osot_out == "Final"
        assert osot_trace == "secret"

    # 3. has_thinking_leak returns True across all new delimiters
    for tok in (
        "<|channel>thought",
        "<channel|>",
        "<start_of_thought>",
        "<end_of_thought>",
        "</start_of_thought>",
        "</end_of_thought>",
    ):
        assert has_thinking_leak(tok) is True, f"Expected leak True on {tok!r}"
        assert has_thinking_leak(f"prefix {tok} suffix") is True


@settings(max_examples=120)
@given(
    fragments=st.lists(
        st.one_of(
            st.text(max_size=24),
            st.sampled_from(
                [
                    "<think>",
                    "</think>",
                    "<thought>",
                    "</thought>",
                    "<|thought|>",
                    "<thought|>",
                    "<|/thought|>",
                    "<|channel>thought",
                    "<|channel>thought\n",
                    "<channel|>",
                    "<|/channel|>",
                    "<start_of_thought>",
                    "<end_of_thought>",
                    "</end_of_thought>",
                    "</start_of_thought>",
                    "<THINK>",
                    "</THOUGHT>",
                    "<|THOUGHT|>",
                    "<THOUGHT|>",
                    "<|/THOUGHT|>",
                    "<think ",
                    "<thought ",
                    "<|thought",
                    "<thought|",
                    "<start_of_thought ",
                    "<channel|",
                    "</think foo ",
                    "<|/thought foo ",
                    "<think:",
                    "<|thought/",
                    '<thought"attr',
                ]
            ),
        ),
        max_size=12,
    ),
    reasoning_content=st.one_of(st.none(), st.text(max_size=32)),
)
def test_hypothesis_split_thinking_never_leaks_any_delimiter(
    fragments: list[str],
    reasoning_content: str | None,
) -> None:
    raw = "".join(fragments)
    clean, _trace = split_thinking_and_output(raw, reasoning_content=reasoning_content)
    assert not has_thinking_leak(clean)
    assert strip_thinking_for_user(raw, reasoning_content=reasoning_content) == clean
    assert strip_thinking_for_user(clean) == clean


@settings(max_examples=60)
@given(
    safe_text=st.from_regex(r"[A-Za-z0-9 ,.:;#-]{1,40}", fullmatch=True),
    secret_id=st.from_regex(r"SECRET_[A-Z0-9]{6,12}", fullmatch=True),
    opener=st.sampled_from(
        [
            "<think>",
            "<thought>",
            "<|thought|>",
            "<|channel>thought\n",
            "<start_of_thought>",
            "<THINK>",
            "<THOUGHT>",
            "<|THOUGHT|>",
        ]
    ),
    closer=st.sampled_from(
        [
            "</think>",
            "</thought>",
            "<thought|>",
            "<|/thought|>",
            "<channel|>",
            "<end_of_thought>",
            "</start_of_thought>",
            "<THOUGHT|>",
            "<|/THOUGHT|>",
        ]
    ),
)
def test_hypothesis_unclosed_opener_and_orphan_closer_fail_closed(
    safe_text: str,
    secret_id: str,
    opener: str,
    closer: str,
) -> None:
    unclosed_clean, unclosed_trace = split_thinking_and_output(f"{safe_text} {opener} {secret_id}")
    assert secret_id not in unclosed_clean
    assert secret_id in unclosed_trace
    assert unclosed_clean == safe_text.strip()

    orphan_clean, orphan_trace = split_thinking_and_output(f"{secret_id} {closer} {safe_text}")
    assert secret_id not in orphan_clean
    assert secret_id in orphan_trace
    assert orphan_clean == safe_text.strip()


def test_resolve_vllm_model_profile_qwen35_gemma4_qwen3() -> None:
    # 1. Qwen 3.5 variants
    q35_9b = resolve_vllm_model_profile("Qwen/Qwen3.5-9B")
    assert isinstance(q35_9b, VllmModelProfile)
    assert q35_9b.family == "qwen3_5"
    assert q35_9b.model_id == "Qwen/Qwen3.5-9B"
    assert q35_9b.tool_call_parser == "qwen3_coder"
    assert q35_9b.reasoning_parser == "qwen3"
    assert q35_9b.recommended_dtype == "bfloat16"
    assert "--language-model-only" in q35_9b.extra_cli_flags
    assert "--enable-prefix-caching" in q35_9b.extra_cli_flags

    q35_27b_fp8 = resolve_vllm_model_profile("Qwen/Qwen3.5-27B-FP8")
    assert q35_27b_fp8.family == "qwen3_5"
    assert q35_27b_fp8.tool_call_parser == "qwen3_coder"
    assert q35_27b_fp8.reasoning_parser == "qwen3"
    assert q35_27b_fp8.recommended_dtype == "fp8"

    for q35_id in (
        "Qwen/Qwen3.5-35B-A3B",
        "Qwen/Qwen3.5-122B-A10B",
        "Qwen/Qwen3.5-397B-A17B",
    ):
        prof = resolve_vllm_model_profile(q35_id)
        assert prof.family == "qwen3_5"
        assert prof.tool_call_parser == "qwen3_coder"
        assert prof.reasoning_parser == "qwen3"
        assert prof.recommended_dtype == "bfloat16"

    # 2. Gemma 4 variants
    for gemma_id in (
        "google/gemma-4-26B-A4B-it",
        "google/gemma-4-12B-it",
        "google/gemma-4-31b-it",
    ):
        g_prof = resolve_vllm_model_profile(gemma_id)
        assert g_prof.family == "gemma4"
        assert g_prof.model_id == gemma_id
        assert g_prof.tool_call_parser == "gemma4"
        assert g_prof.reasoning_parser == "gemma4"
        assert g_prof.recommended_dtype == "bfloat16"
        assert "--language-model-only" in g_prof.extra_cli_flags
        assert "--enable-prefix-caching" in g_prof.extra_cli_flags

    g_fp8 = resolve_vllm_model_profile("/models/gemma4-26B-A4B-FP8")
    assert g_fp8.family == "gemma4"
    assert g_fp8.recommended_dtype == "fp8"

    # 3. Qwen 3 variants (must not collide with Qwen 3.5 or Qwen 2.5)
    q3_8b = resolve_vllm_model_profile("Qwen/Qwen3-8B")
    assert q3_8b.family == "qwen3"
    assert q3_8b.tool_call_parser == "hermes"
    assert q3_8b.reasoning_parser == "qwen3"
    assert q3_8b.recommended_dtype == "bfloat16"
    assert q3_8b.extra_cli_flags == ("--enable-prefix-caching",)

    q3_32b_fp8 = resolve_vllm_model_profile("Qwen/Qwen3-32B-FP8")
    assert q3_32b_fp8.family == "qwen3"
    assert q3_32b_fp8.tool_call_parser == "hermes"
    assert q3_32b_fp8.reasoning_parser == "qwen3"
    assert q3_32b_fp8.recommended_dtype == "fp8"

    # 4. Generic fallback & immutability / validation
    for unknown_id, exp_dtype in (
        ("meta-llama/Llama-3.3-70B-Instruct", "bfloat16"),
        ("zai-org/GLM-4.7-Flash-FP8", "fp8"),
        ("Qwen/Qwen2.5-32B-Instruct", "bfloat16"),
        ("google/gemma-2-27b-it", "bfloat16"),
    ):
        gen_prof = resolve_vllm_model_profile(unknown_id)
        assert gen_prof.family == "generic"
        assert gen_prof.model_id == unknown_id
        assert gen_prof.recommended_dtype == exp_dtype

    with pytest.raises(FrozenInstanceError):
        q35_9b.family = "generic"  # type: ignore[misc]

    for empty_id in ("", "   "):
        with pytest.raises(ValueError):
            resolve_vllm_model_profile(empty_id)


def test_vllm_chat_text_and_json_honor_validated_lora_model_override() -> None:
    observed_requests: list[dict[str, Any]] = []
    queued_contents: list[tuple[str | None, str]] = [
        (
            "Qwen/Qwen3.5-9B",
            "<|thought|>default backbone reasoning<thought|>Default model response",
        ),
        (
            None,
            "<|thought|>sql lora reasoning<thought|>SELECT count(*) FROM po;",
        ),
        (
            "lora:process_approvals/v2.1-fp8",
            (
                "<|thought|>json lora check<thought|>\n"
                '{"verdict": "APPROVED", '
                '"note": "\\u003c|thought|\\u003ehidden\\u003cthought|\\u003eClean note"}'
            ),
        ),
        (
            "Qwen/Qwen3.5-9B",
            '{"verdict": "DEFAULT_JSON"}',
        ),
    ]

    class _RecordingHandler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            req_body = json.loads(self.rfile.read(length).decode("utf-8"))
            observed_requests.append(req_body)
            resp_model, content = queued_contents.pop(0)
            envelope: dict[str, Any] = {
                "choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 8},
            }
            if resp_model is not None:
                envelope["model"] = resp_model
            raw = json.dumps(envelope).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, format: str, *args: Any) -> None:
            _ = (format, args)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _RecordingHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        origin = f"http://127.0.0.1:{port}"
        client = VllmInferenceClient(
            VllmConfig(
                base_url=origin,
                allowed_origins=frozenset({origin}),
                chat_model="Qwen/Qwen3.5-9B",
            )
        )

        # 1. Default model_override=None uses config.chat_model
        r_default = client.chat_text(system_prompt="sys", user_prompt="q1")
        assert observed_requests[-1]["model"] == "Qwen/Qwen3.5-9B"
        assert r_default.model == "Qwen/Qwen3.5-9B"
        assert r_default.content == "Default model response"
        assert r_default.reasoning_trace == "default backbone reasoning"

        # 2. Valid LoRA model_override overrides payload["model"] and fallback response.model
        r_lora = client.chat_text(
            system_prompt="sys",
            user_prompt="q2",
            model_override="lora_ops_sql_analytics",
        )
        assert observed_requests[-1]["model"] == "lora_ops_sql_analytics"
        assert r_lora.model == "lora_ops_sql_analytics"
        assert r_lora.content == "SELECT count(*) FROM po;"
        assert r_lora.reasoning_trace == "sql lora reasoning"

        # 3. Valid colon/slash/dot/hyphen model_override on chat_json + Gemma 4 JSON leaf strip
        j_lora = client.chat_json(
            system_prompt="sys",
            user_prompt="q3",
            model_override="lora:process_approvals/v2.1-fp8",
        )
        assert observed_requests[-1]["model"] == "lora:process_approvals/v2.1-fp8"
        assert j_lora == {"verdict": "APPROVED", "note": "Clean note"}
        assert client.last_reasoning_trace == "json lora check"

        # 4. Default model_override=None on chat_json uses config.chat_model
        j_default = client.chat_json(system_prompt="sys", user_prompt="q4")
        assert observed_requests[-1]["model"] == "Qwen/Qwen3.5-9B"
        assert j_default == {"verdict": "DEFAULT_JSON"}

        # 5. Invalid model_override values fail closed with ValueError before any HTTP POST
        req_count_before = len(observed_requests)
        for bad_override in (
            "",
            "   ",
            " lora_ops_sql_analytics",
            "lora_ops_sql_analytics ",
            "lora ops",
            "lora_ops\n",
            "lora\r\nops",
            "lora\tadapter",
            "lora\x00ops",
            "lora\x1fops",
            "lora$inject",
            "lora;drop",
            "a" * 129,
        ):
            with pytest.raises(ValueError):
                client.chat_text(
                    system_prompt="sys",
                    user_prompt="bad",
                    model_override=bad_override,
                )
            with pytest.raises(ValueError):
                client.chat_json(
                    system_prompt="sys",
                    user_prompt="bad",
                    model_override=bad_override,
                )
        assert len(observed_requests) == req_count_before
        assert client.last_reasoning_trace is None
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)


@settings(max_examples=80)
@given(candidate=st.text(max_size=140))
def test_hypothesis_model_override_validation_matches_0016_sql_regex(candidate: str) -> None:
    origin = "http://127.0.0.1:18080"
    client = VllmInferenceClient(
        VllmConfig(
            base_url=origin,
            allowed_origins=frozenset({origin}),
            chat_model="Qwen/Qwen3.5-9B",
        )
    )
    if not _VALID_MODEL_OVERRIDE_RE.fullmatch(candidate):
        with pytest.raises(ValueError):
            client.chat_text(system_prompt="s", user_prompt="u", model_override=candidate)
