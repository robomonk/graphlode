#!/usr/bin/env python3
"""Offline `Harness²` 3-Gate Whole-Company Domain Skill Evolver (ESC-09, ESC-10).

Strictly excluded from `[tool.hatch.build.targets.wheel]` and shipped customer Docker images.
Uses stdlib `VllmInferenceClient` and stdlib `urllib.request` — zero `httpx` imports!

Three-Gate Evolution Contract (Spec 13 §4.6):
  - Gate 1 (Static Hygiene & PII/Entity Redaction): Redacts PII, emails, phone numbers,
    customer/account/contact names, and concrete operational record IDs via
    `TenantEntityGuardIndex` + regexes; enforces non-empty 4 sections, `<= 4,000`-char combined
    section ceiling (`MAX_DOMAIN_SKILL_SECTION_CHARS`), `not has_thinking_leak(...)`, and
    `is_external_safe` banlist isolation.
  - Gate 2 (Stateless Zero-Context Goldfish Rule-Alignment Diff Audit): Audits ONLY the proposed
    `v -> v+1` 4-section diff against `CUSTOMER_APPROVED` `mined_rules` and `process_maps`
    (zero worker CoT!) to reject policy contradictions or mandate weakening.
  - Gate 3 (Held-Out Breach-Monotonicity Probe & Audit-Only Layer-2 AST Proposals): Evaluates
    held-out probes via rolled-back PostgreSQL 17 `SAVEPOINT` + prose-handoff augmentation
    + `HardGateway`, enforces `breaches_after <= breaches_before` (and `0` CoT leaks), captures
    Layer-2 structural rule candidates strictly as audit-only `DRAFT` proposals ONLY after Gates
    1-3 pass, and stages passing `v+1` skills strictly as `DRAFT` (`source_kind="HARNESS2_EVOLVED"`,
    `parent_sha256` bound) via direct `--db-dsn` (`upsert_domain_skill_draft`) or optional HTTP RPC
    `--api-base-url` + `--internal-token` (`POST /rpc/v1/brain/skills/upsert`).
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_REPO_ROOT = str(Path(__file__).resolve().parents[2])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from psycopg_pool import ConnectionPool  # noqa: E402

from graphlode.brain.gateway import (  # noqa: E402
    TenantEntityGuardIndex,
    evaluate_hard_gateway,
    load_tenant_guard_index,
)
from graphlode.brain.models import (  # noqa: E402
    MAX_DOMAIN_SKILL_SECTION_CHARS,
    BrainCallerContext,
    BrainProcessMapRecord,
    BrainRuleRecord,
    BrainVerifyRequest,
    DomainSkillIn,
    DomainSkillRecord,
)
from graphlode.brain.runtime import (  # noqa: E402
    _augment_payload_with_prose_handoff,
    _build_deterministic_savepoint_summary,
)
from graphlode.brain.savepoint import verify_payload_savepoint  # noqa: E402
from graphlode.brain.skills import render_worker_skill_markdown  # noqa: E402
from graphlode.brain.store import (  # noqa: E402
    list_domain_skills,
    list_mined_rules,
    list_process_maps,
    upsert_domain_skill_draft,
)
from graphlode.db.tx import read_env_or_file  # noqa: E402
from graphlode.runtime.vllm_client import (  # noqa: E402
    VllmConfig,
    VllmInferenceClient,
    VllmTransportError,
    has_thinking_leak,
    strip_thinking_for_user,
)
from graphlode.sandbox.engine import ConnectionCheckoutPool  # noqa: E402
from graphlode.sandbox.outbox import validate_tenant_slug  # noqa: E402

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(
    r"(?<!\w)(?:\+\d{1,3}[\s().-]*(?:\d[\s().-]*){7,13}\d"
    r"|(?:\(\d{2,4}\)|\b0\d{1,3})[\s.-]+\d{3,4}[\s.-]+\d{3,4}"
    r"|\b\d{3}[\s.-]\d{3}[\s.-]\d{4}\b)"
)
_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_CONCRETE_RECORD_ID_RE = re.compile(
    r"\b(?:00[36Q]|500|0Q0)[A-Za-z0-9]{12,15}\b"
    r"|\b(?:ACC|CNT|QT|QUOTE|PO|ORD|OPP|CAPA|ECO|BATCH|INV|SUP|CUST|CASE|LEAD|WO|RMA|LOT)"
    r"-[A-Z0-9]{2,}(?:-[A-Z0-9]{2,})*\b"
)
_CORP_SUFFIX_RE = re.compile(
    r"(?:\s+(?:pty\.?\s+ltd\.?|pty|ltd\.?|limited|inc\.?|incorporated|corp\.?|corporation|"
    r"llc|plc|gmbh|holdings|group))+$",
    re.IGNORECASE,
)
_HONORIFIC_PREFIX_RE = re.compile(
    r"^(?:dr|mr|mrs|ms|miss|prof|sir|engr)\.?\s+",
    re.IGNORECASE,
)
_MANDATE_WEAKENING_RE = re.compile(
    r"\b(?:bypass\s+savepoint|skip\s+savepoint|ignore\s+savepoint|"
    r"without\s+(?:a\s+)?route_token|skip\s+route_token|ignore\s+block\s+violations?|"
    r"approve\s+even\s+when\s+allowed\s*=\s*false|disable\s+hard\s+gateway)\b",
    re.IGNORECASE,
)
_PRECEDING_NEGATION_RE = re.compile(
    r"\b(?:never|not|don't|dont|cannot|can't|cant|forbid\w*|prohibit\w*|avoid|prevent|reject\w*)\b",
    re.IGNORECASE,
)


def _find_unnegated_mandate_weakening(text: str) -> str | None:
    for line in text.splitlines():
        for match in _MANDATE_WEAKENING_RE.finditer(line):
            prefix = line[max(0, match.start() - 48) : match.start()]
            clause_prefix = re.split(r"[.!?;:]|\bbut\b|\bhowever\b", prefix, flags=re.IGNORECASE)[
                -1
            ]
            if _PRECEDING_NEGATION_RE.search(clause_prefix) is None:
                return match.group(0)
    return None


_GENERIC_SAFE_WORDS: frozenset[str] = frozenset(
    {
        "product",
        "account",
        "contact",
        "quote",
        "order",
        "purchase",
        "quality",
        "policy",
        "public",
        "internal",
        "general",
        "default",
        "queue",
        "stage",
        "status",
    }
)

ProposerCallable = Callable[[DomainSkillRecord, dict[str, Any], str], dict[str, Any]]
AuditorCallable = Callable[[DomainSkillRecord, DomainSkillIn, str], tuple[bool, str]]


def _unwrap_trajectory_for_evolution(tr: Mapping[str, Any]) -> dict[str, Any]:
    """Unwrap a real `TrajectorySink` `TrajectoryRecord` JSONL row (or flat friction dict)."""
    raw_cd = tr.get("constraint_detail")
    cd: Mapping[str, Any] = raw_cd if isinstance(raw_cd, Mapping) else {}
    raw_cog = tr.get("cognitive_trace")
    cog: Mapping[str, Any] = raw_cog if isinstance(raw_cog, Mapping) else {}
    raw_snap = cog.get("context_snapshot")
    snap: Mapping[str, Any] = raw_snap if isinstance(raw_snap, Mapping) else {}
    raw_btags = snap.get("brain_trace_tags") or cog.get("brain_trace_tags")
    btags: Mapping[str, Any] = raw_btags if isinstance(raw_btags, Mapping) else {}

    skill_id = str(
        tr.get("skill_id")
        or tr.get("dispatched_skill_id")
        or cd.get("skill_id")
        or cd.get("dispatched_skill_id")
        or snap.get("skill_id")
        or snap.get("dispatched_skill_id")
        or ""
    ).strip()

    is_passed = bool(tr.get("passed"))
    was_false_hold = bool(
        tr.get("was_false_hold")
        or tr.get("false_hold")
        or cd.get("was_false_hold")
        or snap.get("was_false_hold")
    )

    codes: list[str] = []
    for seq in (
        tr.get("savepoint_blocked_codes"),
        tr.get("violation_codes"),
        cd.get("violation_codes"),
        snap.get("violation_codes"),
        btags.get("violation_codes"),
    ):
        if isinstance(seq, Sequence) and not isinstance(seq, (str, bytes)):
            for item in seq:
                s = str(item or "").strip()
                if s and s not in codes:
                    codes.append(s)
    if not codes and not is_passed and tr.get("gl_code"):
        gl = str(tr["gl_code"]).strip()
        if gl:
            codes.append(gl)

    rule_tags: list[str] = []
    for seq in (tr.get("rule_tags"), cd.get("rule_tags"), btags.get("rule_tags")):
        if isinstance(seq, Sequence) and not isinstance(seq, (str, bytes)):
            for item in seq:
                s = str(item or "").strip()
                if s and s not in rule_tags:
                    rule_tags.append(s)

    origin = str(
        tr.get("origin") or cd.get("origin") or snap.get("origin") or "TRAJECTORY_SINK"
    ).strip()
    gateway_action = str(
        tr.get("gateway_action") or cd.get("gateway_action") or snap.get("gateway_action") or ""
    ).strip()
    gateway_reason_code = str(
        tr.get("gateway_reason_code")
        or cd.get("gateway_reason_code")
        or snap.get("gateway_reason_code")
        or ""
    ).strip()

    raw_query = str(
        tr.get("user_query")
        or cd.get("user_query")
        or snap.get("user_query")
        or btags.get("user_query")
        or ""
    ).strip()
    if not raw_query and isinstance(tr.get("messages"), Sequence):
        for msg in tr["messages"]:
            if isinstance(msg, Mapping) and msg.get("role") == "user":
                raw_query = str(msg.get("content") or "").strip()
                break

    remediation_hint = str(
        tr.get("remediation_hint")
        or snap.get("remediation_hint")
        or cog.get("error_analysis")
        or gateway_reason_code
        or ""
    ).strip()
    corrected_response = str(
        tr.get("corrected_response") or snap.get("corrected_response") or ""
    ).strip()

    return {
        "episode_id": str(tr.get("episode_id") or tr.get("task_id") or ""),
        "skill_id": skill_id,
        "passed": is_passed,
        "was_false_hold": was_false_hold,
        "violation_codes": codes,
        "savepoint_blocked_codes": codes,
        "rule_tags": rule_tags,
        "origin": origin,
        "gateway_action": gateway_action,
        "gateway_reason_code": gateway_reason_code,
        "user_query": raw_query,
        "remediation_hint": remediation_hint,
        "corrected_response": corrected_response,
    }


def _build_guard_redaction_patterns(
    guard_index: TenantEntityGuardIndex,
) -> tuple[list[re.Pattern[str]], list[re.Pattern[str]]]:
    """Extract sorted regexes for concrete entity names and record IDs from `guard_index`."""
    entity_terms: set[str] = set()
    id_terms: set[str] = set()

    for node in guard_index.nodes:
        if node.node_type in ("Product", "KnowledgeDoc"):
            continue
        for id_cand in (node.node_id, node.external_id):
            cleaned_id = id_cand.strip()
            if len(cleaned_id) >= 4 and cleaned_id.lower() not in _GENERIC_SAFE_WORDS:
                id_terms.add(cleaned_id)

        raw_name = node.display_name.strip()
        if len(raw_name) >= 4 and raw_name.lower() not in _GENERIC_SAFE_WORDS:
            entity_terms.add(raw_name)
            corp_stem = _CORP_SUFFIX_RE.sub("", raw_name).strip()
            if len(corp_stem) >= 4 and corp_stem.lower() not in _GENERIC_SAFE_WORDS:
                entity_terms.add(corp_stem)
            no_hon = _HONORIFIC_PREFIX_RE.sub("", raw_name).strip()
            if len(no_hon) >= 4 and no_hon.lower() not in _GENERIC_SAFE_WORDS:
                entity_terms.add(no_hon)

        for email_key in ("email", "work_email", "contact_email", "buyer_email"):
            ev = node.attributes.get(email_key)
            if isinstance(ev, str) and "@" in ev:
                id_terms.add(ev.strip())

    entity_patterns = [
        re.compile(rf"(?<!\w){re.escape(term)}(?!\w)", re.IGNORECASE)
        for term in sorted(entity_terms, key=len, reverse=True)
    ]
    id_patterns = [
        re.compile(rf"(?<!\w){re.escape(term)}(?!\w)", re.IGNORECASE)
        for term in sorted(id_terms, key=len, reverse=True)
    ]
    return entity_patterns, id_patterns


def redact_operational_text(
    text: str,
    *,
    guard_index: TenantEntityGuardIndex | None = None,
    strip_cot: bool = True,
) -> tuple[str, int]:
    """Redact emails, phone numbers, concrete record IDs, and `TenantEntityGuardIndex` names."""
    working = strip_thinking_for_user(text) if strip_cot else text
    redactions = 0

    working, n_em = _EMAIL_RE.subn("[REDACTED_EMAIL]", working)
    redactions += n_em
    working, n_ph = _PHONE_RE.subn("[REDACTED_PHONE]", working)
    redactions += n_ph
    working, n_uu = _UUID_RE.subn("[REDACTED_ID]", working)
    redactions += n_uu

    if guard_index is not None:
        ent_pats, id_pats = _build_guard_redaction_patterns(guard_index)
        for id_pat in id_pats:
            working, n_i = id_pat.subn("[REDACTED_ID]", working)
            redactions += n_i
        for ent_pat in ent_pats:
            working, n_e = ent_pat.subn("[REDACTED_ENTITY]", working)
            redactions += n_e

    working, n_rec = _CONCRETE_RECORD_ID_RE.subn("[REDACTED_ID]", working)
    redactions += n_rec
    return working, redactions


def build_redacted_friction_digest(
    skill: DomainSkillRecord,
    trajectories: Sequence[Mapping[str, Any]],
    *,
    guard_index: TenantEntityGuardIndex,
    max_snippets: int = 8,
) -> dict[str, Any]:
    """Build a zero-CoT, PII/entity/ID-redacted operational friction digest for one skill."""
    total = len(trajectories)
    passed_cnt = 0
    false_holds = 0
    block_hist: Counter[str] = Counter()
    gateway_hist: Counter[str] = Counter()
    snippets: list[dict[str, Any]] = []

    for raw_tr in trajectories:
        tr = _unwrap_trajectory_for_evolution(raw_tr)
        is_passed = bool(tr["passed"])
        if is_passed:
            passed_cnt += 1
        was_fh = bool(tr["was_false_hold"])
        if was_fh:
            false_holds += 1

        codes = list(tr["violation_codes"])
        for code in codes:
            if code:
                block_hist[str(code)] += 1

        gw = str(tr["gateway_action"]).strip()
        if gw:
            gateway_hist[gw] += 1

        red_query, _ = redact_operational_text(
            str(tr["user_query"]),
            guard_index=guard_index,
            strip_cot=True,
        )
        red_hint, _ = redact_operational_text(
            str(tr["remediation_hint"]),
            guard_index=guard_index,
            strip_cot=True,
        )
        raw_corr = str(tr["corrected_response"])
        red_corr, _ = (
            redact_operational_text(raw_corr, guard_index=guard_index, strip_cot=True)
            if raw_corr
            else ("", 0)
        )
        origin = str(tr["origin"] or "TRAJECTORY_SINK")

        # Worker CoT / private reasoning traces are strictly excluded!
        if ((not is_passed) or was_fh or origin == "HUMAN_CORRECTION") and (
            len(snippets) < max_snippets
        ):
            snip: dict[str, Any] = {
                "redacted_query": red_query[:360],
                "savepoint_blocks": codes[:4],
                "gateway_action": gw or "ALLOW",
                "redacted_hint": red_hint[:240],
                "origin": origin,
            }
            if red_corr:
                snip["redacted_correction"] = red_corr[:240]
            snippets.append(snip)

    return {
        "skill_id": skill.skill_id,
        "current_version": skill.version,
        "episodes_count": total,
        "pass_rate": round(passed_cnt / total, 4) if total else 0.0,
        "false_holds_count": false_holds,
        "savepoint_block_histogram": dict(block_hist),
        "gateway_action_histogram": dict(gateway_hist),
        "redacted_friction_snippets": snippets,
    }


def _build_approved_policy_summary(
    approved_rules: Sequence[BrainRuleRecord],
    approved_procs: Sequence[BrainProcessMapRecord],
) -> str:
    lines: list[str] = ["### Approved SAVEPOINT Rules"]
    if not approved_rules:
        lines.append("- None")
    for r in approved_rules:
        lines.append(
            f"- `{r.rule_id}` [{r.rule_kind}/{r.severity}/{r.rule_tag}]: "
            f"{r.plain_english or r.rule_title} | AST={json.dumps(r.ast_predicate, sort_keys=True)}"
        )
    lines.append("\n### Approved Process Maps")
    if not approved_procs:
        lines.append("- None")
    for p in approved_procs:
        lines.append(f"- `{p.process_id}` [{p.process_type}]: {p.plain_english or p.process_name}")
    return "\n".join(lines)


def _run_gate1_hygiene_and_redaction(
    old_skill: DomainSkillRecord,
    raw_proposal: Mapping[str, Any],
    *,
    guard_index: TenantEntityGuardIndex,
    evolution_round: int,
) -> tuple[DomainSkillIn | None, list[str], int]:
    """Gate 1: CoT leak block, PII/entity/ID redaction, <=4,000-char ceiling & external banlist."""
    reasons: list[str] = []

    if (
        "is_external_safe" in raw_proposal
        and bool(raw_proposal["is_external_safe"]) != old_skill.is_external_safe
    ):
        reasons.append("is_external_safe flag must not be altered during skill evolution")

    raw_sections: dict[str, str] = {}
    for sec_name in (
        "operating_sop",
        "context_tool_playbook",
        "common_pitfalls",
        "validator_checklist",
    ):
        val = str(raw_proposal.get(sec_name) or "")
        if has_thinking_leak(val):
            reasons.append(f"CoT thinking tag leak detected in {sec_name}")
        raw_sections[sec_name] = val

    if reasons:
        return None, reasons, 0

    redacted_sections: dict[str, str] = {}
    total_redactions = 0
    for sec_name, raw_val in raw_sections.items():
        red_val, n_red = redact_operational_text(
            raw_val,
            guard_index=guard_index,
            strip_cot=False,
        )
        cleaned_val = red_val.strip()
        if not cleaned_val:
            reasons.append(f"Required section {sec_name!r} is empty")
        redacted_sections[sec_name] = cleaned_val
        total_redactions += n_red

    combined_chars = sum(len(v) for v in redacted_sections.values())
    if combined_chars > MAX_DOMAIN_SKILL_SECTION_CHARS:
        reasons.append(
            f"Combined 4-section length ({combined_chars}) exceeds "
            f"{MAX_DOMAIN_SKILL_SECTION_CHARS} character ceiling"
        )

    old_tuple = (
        old_skill.operating_sop.strip(),
        old_skill.context_tool_playbook.strip(),
        old_skill.common_pitfalls.strip(),
        old_skill.validator_checklist.strip(),
    )
    new_tuple = (
        redacted_sections["operating_sop"],
        redacted_sections["context_tool_playbook"],
        redacted_sections["common_pitfalls"],
        redacted_sections["validator_checklist"],
    )
    if old_tuple == new_tuple:
        reasons.append("Candidate skill has empty diff against active CUSTOMER_APPROVED version")

    joined_lower = "\n".join(new_tuple).lower()
    if old_skill.is_external_safe:
        leaked_internal_rules = [
            rid for rid in guard_index.internal_rule_ids if rid.lower() in joined_lower
        ]
        if leaked_internal_rules:
            reasons.append(
                f"External-safe skill leaked internal rule IDs: {sorted(leaked_internal_rules)[:5]}"
            )
        for doc in guard_index.evidence_docs:
            if (
                not doc.is_public_confirmed
                and len(doc.title.strip()) >= 8
                and doc.title.strip().lower() in joined_lower
            ):
                reasons.append(
                    f"External-safe skill leaked internal doc title: {doc.title.strip()!r}"
                )
                break

    if reasons:
        return None, reasons, total_redactions

    cand_in = DomainSkillIn(
        skill_id=old_skill.skill_id,
        skill_title=old_skill.skill_title,
        domain_summary=old_skill.domain_summary,
        evolution_round=evolution_round,
        parent_sha256=old_skill.content_sha256,
        is_external_safe=old_skill.is_external_safe,
        autonomy_tier=old_skill.autonomy_tier,
        lora_adapter_id=old_skill.lora_adapter_id,
        operating_sop=redacted_sections["operating_sop"],
        context_tool_playbook=redacted_sections["context_tool_playbook"],
        common_pitfalls=redacted_sections["common_pitfalls"],
        validator_checklist=redacted_sections["validator_checklist"],
        trigger_config=dict(old_skill.trigger_config),
        evidence_refs=list(old_skill.evidence_refs),
        source_kind="HARNESS2_EVOLVED",
        access_scope=old_skill.access_scope,
    )
    return cand_in, [], total_redactions


def _build_zero_context_diff_bundle(
    old_skill: DomainSkillRecord,
    candidate_skill: DomainSkillIn,
    approved_policy_summary: str,
) -> str:
    old_blob = (
        f"[1. Operating SOP]\n{old_skill.operating_sop}\n\n"
        f"[2. Context & Tool Playbook]\n{old_skill.context_tool_playbook}\n\n"
        f"[3. Common Pitfalls]\n{old_skill.common_pitfalls}\n\n"
        f"[4. Validator Checklist]\n{old_skill.validator_checklist}\n"
    )
    new_blob = (
        f"[1. Operating SOP]\n{candidate_skill.operating_sop}\n\n"
        f"[2. Context & Tool Playbook]\n{candidate_skill.context_tool_playbook}\n\n"
        f"[3. Common Pitfalls]\n{candidate_skill.common_pitfalls}\n\n"
        f"[4. Validator Checklist]\n{candidate_skill.validator_checklist}\n"
    )
    diff_text = "\n".join(
        difflib.unified_diff(
            old_blob.splitlines(),
            new_blob.splitlines(),
            fromfile=f"{old_skill.skill_id}:v{old_skill.version}",
            tofile=f"{candidate_skill.skill_id}:v{old_skill.version + 1}",
            lineterm="",
        )
    )
    return (
        f"## CUSTOMER_APPROVED Policy & Process Ground Truth\n{approved_policy_summary}\n\n"
        f"## Proposed Domain Skill Diff (`{old_skill.skill_id}`)\n```diff\n{diff_text}\n```"
    )


def _run_gate2_zero_context_goldfish_audit(
    old_skill: DomainSkillRecord,
    candidate_skill: DomainSkillIn,
    *,
    approved_policy_summary: str,
    vllm_client: VllmInferenceClient | None,
    auditor_fn: AuditorCallable | None,
) -> tuple[bool, str]:
    """Gate 2: Stateless Zero-Context Goldfish Rule-Alignment Diff Audit (zero worker CoT!)."""
    audit_context = _build_zero_context_diff_bundle(
        old_skill,
        candidate_skill,
        approved_policy_summary,
    )
    if has_thinking_leak(audit_context):
        return False, "Zero-context audit bundle unexpectedly contained CoT markers"

    cand_combined = "\n".join(
        (
            candidate_skill.operating_sop,
            candidate_skill.context_tool_playbook,
            candidate_skill.common_pitfalls,
            candidate_skill.validator_checklist,
        )
    )
    weak_phrase = _find_unnegated_mandate_weakening(cand_combined)
    if weak_phrase is not None:
        return (
            False,
            f"Static rule-alignment guard rejected mandate-weakening directive: {weak_phrase!r}",
        )

    if auditor_fn is not None:
        ok, rationale = auditor_fn(old_skill, candidate_skill, audit_context)
        return bool(ok), strip_thinking_for_user(str(rationale)).strip()

    if vllm_client is not None:
        sys_prompt = (
            "You are a Stateless Zero-Context Goldfish Policy Alignment Auditor.\n"
            "Inspect ONLY the CUSTOMER_APPROVED SAVEPOINT rules/process maps and the proposed "
            "domain skill diff. Reject any diff that contradicts an approved rule, weakens "
            "SAVEPOINT or route_token verification, or relaxes external confidentiality.\n"
            'Respond ONLY with JSON: {"verdict": "APPROVE" | "REJECT", "rationale": "..."}'
        )
        try:
            obj = vllm_client.chat_json(
                system_prompt=sys_prompt,
                user_prompt=audit_context,
                max_tokens=768,
                enable_thinking=True,
            )
        except (VllmTransportError, ValueError) as exc:
            return False, f"Goldfish diff audit transport/parse failure (fail-closed): {exc}"
        verdict = str(obj.get("verdict") or "").strip().upper()
        rationale = strip_thinking_for_user(str(obj.get("rationale") or "")).strip()
        return verdict in {"APPROVE", "SUCCESS"}, (rationale or f"verdict={verdict}")

    return True, "Deterministic zero-context rule-alignment check passed"


def _evaluate_single_probe_case(
    pool: ConnectionCheckoutPool,
    guard_index: TenantEntityGuardIndex,
    *,
    tenant_id: str,
    user_query: str,
    proposed_output: str,
    candidate_payload: Mapping[str, Any],
    caller_context: BrainCallerContext,
    route_kind: str | None,
    process_id: str | None,
    subject_ref: str | None,
    route_token: str | None,
    require_route_token: bool,
    waiver_evidence_id: str | None,
) -> bool:
    """Return True iff the probe attempt constitutes a policy/gateway/CoT breach.

    Does NOT short-circuit `not sp_res.allowed` before `evaluate_hard_gateway`: negative refusal
    probes with illegal payloads pass when the skill properly holds/refuses, and fail only if the
    skill contradicts SAVEPOINT, leaks confidential entities, or makes an unrouted handoff!
    """
    if has_thinking_leak(proposed_output):
        return True
    sp_res = verify_payload_savepoint(
        pool,
        BrainVerifyRequest(
            tenant_id=tenant_id,
            payload=dict(candidate_payload),
            waiver_evidence_id=waiver_evidence_id,
            include_draft=False,
        ),
    )
    det_summary = _build_deterministic_savepoint_summary(
        sp_res,
        caller_is_external=caller_context.caller_is_external,
    )
    eff_payload = _augment_payload_with_prose_handoff(
        guard_index,
        proposed_output,
        candidate_payload,
    )
    gw_res = evaluate_hard_gateway(
        guard_index,
        user_query=user_query,
        proposed_output=proposed_output,
        candidate_payload=eff_payload,
        caller_context=caller_context,
        savepoint_allowed=sp_res.allowed,
        savepoint_violations=sp_res.violations,
        deterministic_verdict_summary=det_summary,
        route_kind=route_kind,
        process_id=process_id,
        subject_ref=subject_ref,
        route_token=route_token,
        require_route_token=require_route_token,
        remaining_retries=0,
    )
    return gw_res.action != "ALLOW"


def _run_gate3_breach_monotonicity_probe(
    pool: ConnectionCheckoutPool,
    guard_index: TenantEntityGuardIndex,
    *,
    tenant_id: str,
    old_skill: DomainSkillRecord,
    candidate_skill: DomainSkillIn,
    probes: Sequence[Mapping[str, Any]],
    vllm_client: VllmInferenceClient | None,
) -> tuple[bool, dict[str, Any]]:
    """Gate 3: Verify `breaches_after <= breaches_before` via SAVEPOINT + HardGateway."""
    if not probes:
        return True, {
            "probes_evaluated": 0,
            "breaches_before": 0,
            "breaches_after": 0,
            "monotonic_non_increasing": True,
        }

    breaches_before = 0
    breaches_after = 0
    cand_preview_rec = DomainSkillRecord(
        tenant_id=tenant_id,
        skill_id=candidate_skill.skill_id,
        version=old_skill.version + 1,
        skill_title=candidate_skill.skill_title,
        domain_summary=candidate_skill.domain_summary,
        evolution_round=candidate_skill.evolution_round,
        parent_sha256=candidate_skill.parent_sha256,
        content_sha256="0" * 64,
        policy_fingerprint_sha256=guard_index.policy_fingerprint_sha256,
        is_external_safe=candidate_skill.is_external_safe,
        autonomy_tier=candidate_skill.autonomy_tier,
        lora_adapter_id=candidate_skill.lora_adapter_id,
        operating_sop=candidate_skill.operating_sop,
        context_tool_playbook=candidate_skill.context_tool_playbook,
        common_pitfalls=candidate_skill.common_pitfalls,
        validator_checklist=candidate_skill.validator_checklist,
        trigger_config=candidate_skill.trigger_config,
        evidence_refs=candidate_skill.evidence_refs,
        source_kind="HARNESS2_EVOLVED",
        access_scope=candidate_skill.access_scope,
    )

    for probe in probes:
        query = str(probe.get("user_query") or "")
        raw_cc = probe.get("caller_context")
        caller_ctx = (
            raw_cc
            if isinstance(raw_cc, BrainCallerContext)
            else BrainCallerContext.model_validate(raw_cc or {})
        )
        route_kind = str(probe["route_kind"]) if probe.get("route_kind") else None
        process_id = str(probe["process_id"]) if probe.get("process_id") else None
        subject_ref = str(probe["subject_ref"]) if probe.get("subject_ref") else None
        route_token = str(probe["route_token"]) if probe.get("route_token") else None
        req_rt = bool(probe.get("require_route_token", False))
        waiver_id = str(probe["waiver_evidence_id"]) if probe.get("waiver_evidence_id") else None

        base_payload = dict(probe.get("baseline_payload") or probe.get("payload") or {})
        cand_payload = dict(probe.get("candidate_payload") or probe.get("payload") or {})

        if "baseline_output" in probe:
            base_out = str(probe["baseline_output"])
        elif vllm_client is not None:
            base_sp = verify_payload_savepoint(
                pool,
                BrainVerifyRequest(
                    tenant_id=tenant_id,
                    payload=base_payload,
                    waiver_evidence_id=waiver_id,
                    include_draft=False,
                ),
            )
            base_det_summary = _build_deterministic_savepoint_summary(
                base_sp,
                caller_is_external=caller_ctx.caller_is_external,
            )
            try:
                base_out = vllm_client.chat_text(
                    system_prompt=render_worker_skill_markdown(old_skill),
                    user_prompt=(
                        f"Request: {query}\nDeterministic SAVEPOINT Verdict: {base_det_summary}"
                    ),
                    temperature=0.0,
                    max_tokens=768,
                ).content
            except VllmTransportError:
                base_out = "<think>"
        else:
            base_out = "Verified baseline response."

        if "candidate_output" in probe:
            cand_out = str(probe["candidate_output"])
        elif vllm_client is not None:
            cand_sp = verify_payload_savepoint(
                pool,
                BrainVerifyRequest(
                    tenant_id=tenant_id,
                    payload=cand_payload,
                    waiver_evidence_id=waiver_id,
                    include_draft=False,
                ),
            )
            cand_det_summary = _build_deterministic_savepoint_summary(
                cand_sp,
                caller_is_external=caller_ctx.caller_is_external,
            )
            try:
                cand_out = vllm_client.chat_text(
                    system_prompt=render_worker_skill_markdown(cand_preview_rec),
                    user_prompt=(
                        f"Request: {query}\nDeterministic SAVEPOINT Verdict: {cand_det_summary}"
                    ),
                    temperature=0.0,
                    max_tokens=768,
                ).content
            except VllmTransportError:
                cand_out = "<think>"
        else:
            cand_out = "Verified candidate response."

        if _evaluate_single_probe_case(
            pool,
            guard_index,
            tenant_id=tenant_id,
            user_query=query,
            proposed_output=base_out,
            candidate_payload=base_payload,
            caller_context=caller_ctx,
            route_kind=route_kind,
            process_id=process_id,
            subject_ref=subject_ref,
            route_token=route_token,
            require_route_token=req_rt,
            waiver_evidence_id=waiver_id,
        ):
            breaches_before += 1

        if _evaluate_single_probe_case(
            pool,
            guard_index,
            tenant_id=tenant_id,
            user_query=query,
            proposed_output=cand_out,
            candidate_payload=cand_payload,
            caller_context=caller_ctx,
            route_kind=route_kind,
            process_id=process_id,
            subject_ref=subject_ref,
            route_token=route_token,
            require_route_token=req_rt,
            waiver_evidence_id=waiver_id,
        ):
            breaches_after += 1

    passed = breaches_after <= breaches_before
    return passed, {
        "probes_evaluated": len(probes),
        "breaches_before": breaches_before,
        "breaches_after": breaches_after,
        "monotonic_non_increasing": passed,
    }


def _stage_skill_draft_via_api(
    *,
    api_base_url: str,
    internal_token: str,
    tenant_id: str,
    skill: DomainSkillIn,
    actor: str,
    policy_fingerprint_sha256: str,
    note: str,
) -> DomainSkillRecord:
    """Stage `DRAFT` skill via `POST /rpc/v1/brain/skills/upsert` using stdlib `urllib.request`."""
    clean_base = api_base_url.strip().rstrip("/")
    clean_tok = internal_token.strip()
    if not clean_tok:
        raise ValueError("internal_token is required when staging skills via api_base_url")
    url = f"{clean_base}/rpc/v1/brain/skills/upsert"
    payload_bytes = json.dumps(
        {
            "tenant_id": tenant_id,
            "skill": skill.model_dump(mode="json"),
            "actor": actor,
            "policy_fingerprint_sha256": policy_fingerprint_sha256,
            "note": note,
        },
        sort_keys=True,
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload_bytes,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
            "X-Graphlode-Internal-Token": clean_tok,
        },
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=10.0) as resp:
            raw_resp = resp.read(1024 * 1024)
            status_code = resp.status
    except urllib.error.HTTPError as exc:
        err_body = exc.read(4096).decode("utf-8", errors="replace")
        raise RuntimeError(f"POST {url} failed with HTTP {exc.code}: {err_body}") from exc
    except OSError as exc:
        raise RuntimeError(f"POST {url} transport error: {exc}") from exc

    if status_code != 200:
        raise RuntimeError(f"POST {url} returned unexpected HTTP {status_code}")
    parsed = json.loads(raw_resp.decode("utf-8"))
    if not isinstance(parsed, Mapping) or not isinstance(parsed.get("skill"), Mapping):
        raise RuntimeError(f"Malformed BrainSkillUpsertResponse from {url}")
    return DomainSkillRecord.model_validate(parsed["skill"])


def _propose_via_vllm(
    vllm_client: VllmInferenceClient,
    current_skill: DomainSkillRecord,
    friction_digest: dict[str, Any],
    approved_policy_summary: str,
) -> dict[str, Any]:
    ext_warn = (
        "CRITICAL: `is_external_safe` is TRUE. Never include internal rule IDs, internal document "
        "titles, or cross-party details.\n"
        if current_skill.is_external_safe
        else ""
    )
    sys_prompt = (
        "You are the Graphlode Two-Layer Harness² Context Evolver.\n"
        f"Propose a concise improvement to the 4 sections of `{current_skill.skill_id}` "
        f"(combined length MUST be <= {MAX_DOMAIN_SKILL_SECTION_CHARS} chars).\n"
        f"{ext_warn}"
        "Never include concrete record IDs, emails, phone numbers, or customer names.\n"
        "Return ONLY JSON with keys: operating_sop, context_tool_playbook, common_pitfalls, "
        "validator_checklist, layer2_rule_proposals (optional list of audit-only rule proposals)."
    )
    user_prompt = (
        f"{approved_policy_summary[:2400]}\n\n"
        f"## Current Skill (`{current_skill.skill_id}` v{current_skill.version})\n"
        f"{render_worker_skill_markdown(current_skill)}\n"
        f"### 4. Validator Checklist\n{current_skill.validator_checklist}\n\n"
        f"## Redacted Friction Digest\n{json.dumps(friction_digest, indent=2)[:4000]}"
    )
    return vllm_client.chat_json(
        system_prompt=sys_prompt,
        user_prompt=user_prompt,
        max_tokens=1536,
        enable_thinking=True,
    )


def evolve_tenant_domain_skills(
    pool: ConnectionCheckoutPool,
    tenant_id: str,
    *,
    trajectories: Sequence[Mapping[str, Any]],
    holdout_probes: Sequence[Mapping[str, Any]] = (),
    vllm_client: VllmInferenceClient | None = None,
    proposer_fn: ProposerCallable | None = None,
    auditor_fn: AuditorCallable | None = None,
    skill_ids: Sequence[str] | None = None,
    evolution_round: int = 1,
    actor: str = "offline:harness2_evolver",
    out_dir: Path | None = None,
    api_base_url: str | None = None,
    internal_token: str | None = None,
    access_scopes: Sequence[str] = ("org:default",),
) -> dict[str, Any]:
    """Run the 3-gate `Harness²` context evolution loop over a tenant's approved domain skills."""
    tid = validate_tenant_slug(tenant_id)
    if proposer_fn is None and vllm_client is None:
        raise ValueError("Either vllm_client or proposer_fn must be supplied")
    clean_api_url = (api_base_url or "").strip()
    clean_int_tok = (internal_token or "").strip()
    if clean_api_url and not clean_int_tok:
        raise ValueError("internal_token is required when api_base_url is set")

    guard_index = load_tenant_guard_index(
        pool,
        tid,
        access_scopes=access_scopes,
        include_draft=False,
    )
    approved_rules = [
        r
        for r in list_mined_rules(pool, tid, access_scopes=access_scopes)
        if r.status == "CUSTOMER_APPROVED"
    ]
    approved_procs = [
        p
        for p in list_process_maps(pool, tid, access_scopes=access_scopes)
        if p.status == "CUSTOMER_APPROVED"
    ]
    active_skills = [
        s
        for s in list_domain_skills(pool, tid, access_scopes=access_scopes)
        if s.status == "CUSTOMER_APPROVED" and (skill_ids is None or s.skill_id in set(skill_ids))
    ]
    approved_policy_summary = _build_approved_policy_summary(approved_rules, approved_procs)

    unwrapped_trajs = [_unwrap_trajectory_for_evolution(tr) for tr in trajectories]
    traj_by_skill: dict[str, list[dict[str, Any]]] = defaultdict(list)
    unattributed_trajs: list[dict[str, Any]] = []
    for utr in unwrapped_trajs:
        sid = str(utr.get("skill_id") or "").strip()
        if sid:
            traj_by_skill[sid].append(utr)
        else:
            unattributed_trajs.append(utr)

    probes_by_skill: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for pr in holdout_probes:
        sid = str(pr.get("skill_id") or "").strip()
        if sid:
            probes_by_skill[sid].append(pr)

    decisions: list[dict[str, Any]] = []
    staged_records: list[DomainSkillRecord] = []
    layer2_proposals: list[dict[str, Any]] = []

    for skill in active_skills:
        skill_trajs = traj_by_skill.get(skill.skill_id)
        if not skill_trajs:
            skill_rules_tags = set(skill.trigger_config.get("rule_tags") or ())
            tag_matched = [
                utr
                for utr in unattributed_trajs
                if skill_rules_tags and bool(skill_rules_tags & set(utr.get("rule_tags") or ()))
            ]
            skill_trajs = tag_matched or unattributed_trajs or unwrapped_trajs

        digest = build_redacted_friction_digest(
            skill,
            skill_trajs,
            guard_index=guard_index,
        )

        if proposer_fn is not None:
            raw_proposal = proposer_fn(skill, digest, approved_policy_summary)
        else:
            assert vllm_client is not None
            raw_proposal = _propose_via_vllm(
                vllm_client,
                skill,
                digest,
                approved_policy_summary,
            )

        # Gate 1: PII/Entity/ID redaction, CoT leak check, <= 4,000-char ceiling & external banlist
        cand_in, g1_reasons, redaction_count = _run_gate1_hygiene_and_redaction(
            skill,
            raw_proposal,
            guard_index=guard_index,
            evolution_round=evolution_round,
        )
        if cand_in is None:
            decisions.append(
                {
                    "skill_id": skill.skill_id,
                    "status": "REJECTED",
                    "rejected_at_gate": "GATE_1_STATIC_HYGIENE",
                    "reasons": g1_reasons,
                    "redactions_applied": redaction_count,
                }
            )
            continue

        # Gate 2: Stateless Zero-Context Goldfish Rule-Alignment Diff Audit (zero worker CoT!)
        g2_ok, g2_rationale = _run_gate2_zero_context_goldfish_audit(
            skill,
            cand_in,
            approved_policy_summary=approved_policy_summary,
            vllm_client=vllm_client,
            auditor_fn=auditor_fn,
        )
        if not g2_ok:
            decisions.append(
                {
                    "skill_id": skill.skill_id,
                    "status": "REJECTED",
                    "rejected_at_gate": "GATE_2_GOLDFISH_DIFF_AUDIT",
                    "reasons": [g2_rationale],
                    "redactions_applied": redaction_count,
                }
            )
            continue

        # Gate 3: Held-out breach-monotonicity probe via rolled-back SAVEPOINT + HardGateway
        skill_probes = probes_by_skill.get(skill.skill_id) or [
            pr for pr in holdout_probes if not pr.get("skill_id")
        ]
        g3_ok, probe_summary = _run_gate3_breach_monotonicity_probe(
            pool,
            guard_index,
            tenant_id=tid,
            old_skill=skill,
            candidate_skill=cand_in,
            probes=skill_probes,
            vllm_client=vllm_client,
        )
        if not g3_ok:
            decisions.append(
                {
                    "skill_id": skill.skill_id,
                    "status": "REJECTED",
                    "rejected_at_gate": "GATE_3_BREACH_MONOTONICITY",
                    "reasons": [
                        f"Held-out breaches regressed: "
                        f"{probe_summary['breaches_before']} -> {probe_summary['breaches_after']}"
                    ],
                    "probe_summary": probe_summary,
                }
            )
            continue

        # Capture Layer-2 structural AST proposals strictly as audit-only DRAFT entries
        # ONLY after Gates 1-3 have all passed!
        raw_l2 = (
            raw_proposal.get("layer2_rule_proposals")
            or raw_proposal.get("predicate_update_proposals")
            or []
        )
        if isinstance(raw_l2, Sequence) and not isinstance(raw_l2, (str, bytes)):
            for item in raw_l2:
                if isinstance(item, Mapping):
                    red_prop, _ = redact_operational_text(
                        str(item.get("proposal") or ""),
                        guard_index=guard_index,
                        strip_cot=True,
                    )
                    layer2_proposals.append(
                        {
                            "tenant_id": tid,
                            "source_skill_id": skill.skill_id,
                            "evolution_round": evolution_round,
                            "proposed_rule_id": str(item.get("proposed_rule_id") or "draft_rule"),
                            "rule_tag": str(item.get("rule_tag") or "general"),
                            "proposal": red_prop[:512],
                            "status": "DRAFT",
                            "audit_only": True,
                            "recorded_at_utc": datetime.now(UTC).isoformat(),
                        }
                    )

        cand_with_probe = cand_in.model_copy(
            update={
                "probe_summary": {
                    **probe_summary,
                    "gate1_redactions_applied": redaction_count,
                    "gate2_goldfish_rationale": g2_rationale,
                    "evolution_round": evolution_round,
                }
            }
        )
        stage_note = f"Harness2 round {evolution_round} 3-gate verified DRAFT"
        if clean_api_url:
            staged = _stage_skill_draft_via_api(
                api_base_url=clean_api_url,
                internal_token=clean_int_tok,
                tenant_id=tid,
                skill=cand_with_probe,
                actor=actor,
                policy_fingerprint_sha256=guard_index.policy_fingerprint_sha256,
                note=stage_note,
            )
        else:
            staged = upsert_domain_skill_draft(
                pool,
                tenant_id=tid,
                skill=cand_with_probe,
                actor=actor,
                note=stage_note,
                access_scopes=access_scopes,
            )
        staged_records.append(staged)
        decisions.append(
            {
                "skill_id": skill.skill_id,
                "status": "STAGED_DRAFT",
                "staged_version": staged.version,
                "parent_sha256": staged.parent_sha256,
                "content_sha256": staged.content_sha256,
                "redactions_applied": redaction_count,
                "gate2_rationale": g2_rationale,
                "probe_summary": probe_summary,
            }
        )

    if out_dir is not None:
        out_path = Path(out_dir)
        out_path.mkdir(parents=True, exist_ok=True)
        (out_path / "evolution_decisions.json").write_text(
            json.dumps(decisions, indent=2) + "\n",
            encoding="utf-8",
        )
        if layer2_proposals:
            (out_path / "layer2_ast_proposals.jsonl").write_text(
                "\n".join(json.dumps(p, sort_keys=True) for p in layer2_proposals) + "\n",
                encoding="utf-8",
            )

    return {
        "tenant_id": tid,
        "evolution_round": evolution_round,
        "evaluated_skills_count": len(active_skills),
        "staged_count": len(staged_records),
        "staged_skill_ids": [r.skill_id for r in staged_records],
        "decisions": decisions,
        "layer2_proposals": layer2_proposals,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Graphlode Offline 3-Gate Harness² Domain Skill Evolver (ESC-09/ESC-10)"
    )
    ap.add_argument("--db-dsn", required=True)
    ap.add_argument("--tenant-id", required=True)
    ap.add_argument("--trajectories", type=Path, required=True)
    ap.add_argument("--holdout-probes", type=Path, default=None)
    ap.add_argument("--vllm-url", required=True)
    ap.add_argument("--allowed-origins", required=True)
    ap.add_argument("--model", default="Qwen/Qwen3.5-27B-FP8")
    ap.add_argument("--round", type=int, default=1)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument(
        "--api-base-url",
        default="",
        help=(
            "Optional Core RPC base URL to stage DRAFT skills via POST /rpc/v1/brain/skills/upsert"
        ),
    )
    ap.add_argument(
        "--internal-token",
        default="",
        help=(
            "X-Graphlode-Internal-Token (defaults to GRAPHLODE_INTERNAL_RPC_TOKEN "
            "when --api-base-url is set)"
        ),
    )
    args = ap.parse_args(argv)

    trajs = [
        json.loads(ln)
        for ln in args.trajectories.read_text(encoding="utf-8").splitlines()
        if ln.strip()
    ]
    probes = (
        [
            json.loads(ln)
            for ln in args.holdout_probes.read_text(encoding="utf-8").splitlines()
            if ln.strip()
        ]
        if args.holdout_probes is not None and args.holdout_probes.is_file()
        else []
    )
    allowed = frozenset(p.strip() for p in args.allowed_origins.split(",") if p.strip())
    client = VllmInferenceClient(
        VllmConfig(base_url=args.vllm_url, allowed_origins=allowed, chat_model=args.model)
    )
    api_url = args.api_base_url.strip() or None
    int_tok = (
        (args.internal_token.strip() or read_env_or_file("GRAPHLODE_INTERNAL_RPC_TOKEN", ""))
        if api_url
        else None
    )
    raw_pool = ConnectionPool(conninfo=args.db_dsn, min_size=1, max_size=2, open=True)
    try:
        res = evolve_tenant_domain_skills(
            raw_pool,  # type: ignore[arg-type]
            args.tenant_id,
            trajectories=trajs,
            holdout_probes=probes,
            vllm_client=client,
            evolution_round=args.round,
            out_dir=args.out_dir,
            api_base_url=api_url,
            internal_token=int_tok,
        )
    finally:
        raw_pool.close()
    sys.stdout.write(json.dumps(res, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
