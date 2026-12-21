"""Open-Domain Whole-Company Skills auto-seeding, zero-enum dispatch, and worker/validator views.

Implements Design Spec 13 §4.4:
  1. `seed_company_domain_skills`: Dynamically seeds `DRAFT` domain skills (`<= 4,000` combined
     section chars, `<= 256` active skills per tenant) across discovered `process_maps`
     (`STAGE_WORKFLOW`, `HANDOFF_ROUTING`, `APPROVAL_CHAIN`), `mined_rules` clusters,
     `skill_external_portal_privacy` (`is_external_safe=True`), and
     `skill_company_ops_analytics` (`is_external_safe=False`). Idempotent when content SHA-256
     matches; never mutates or auto-approves `CUSTOMER_APPROVED` or `CUSTOMER_REJECTED` rows.
  2. `dispatch_domain_skill`: Deterministic zero-enum scoring over active (`CUSTOMER_APPROVED`,
     plus `DRAFT` only when `include_draft=True`) skills with fail-closed `is_external_safe`
     enforcement whenever `caller_is_external=True`.
  3. `render_worker_skill_markdown` (Sections 1..3 only, byte-stable for vLLM prefix caching) and
     `render_validator_skill_markdown` (Section 4 only, isolated for Zero-Context Goldfish).
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from typing import Any, Final

from graphlode.brain.models import (
    MAX_ACTIVE_DOMAIN_SKILLS,
    MAX_DOMAIN_SKILL_SECTION_CHARS,
    BrainProcessMapRecord,
    BrainRuleRecord,
    DomainSkillIn,
    DomainSkillRecord,
    compute_skill_content_sha256,
    validate_rule_or_process_id,
)
from graphlode.brain.store import (
    list_domain_skills,
    list_mined_rules,
    list_process_maps,
    upsert_domain_skill_draft,
)
from graphlode.db.tx import tenant_transaction, validate_access_scopes
from graphlode.runtime.vllm_client import strip_thinking_for_user
from graphlode.sandbox.engine import ConnectionCheckoutPool
from graphlode.sandbox.outbox import validate_tenant_slug

_CTRL_OR_UNSAFE_RE: Final[re.Pattern[str]] = re.compile(r"[\x00-\x1f\x7f<>`]+")
_INJECTION_MARKER_RE: Final[re.Pattern[str]] = re.compile(
    r"(?:\[\s*(?:SYSTEM|INST|/INST|SYS|DEVELOPER|HIDDEN)[^\]]*\]"
    r"|<\|(?:im_start|im_end|system|endoftext|thought)\|>)",
    re.IGNORECASE,
)
_SLUG_CLEAN_RE: Final[re.Pattern[str]] = re.compile(r"[^a-z0-9]+")
_TOKEN_RE: Final[re.Pattern[str]] = re.compile(r"[a-z0-9_]{3,}")

_STOPWORDS: Final[frozenset[str]] = frozenset(
    {
        "about",
        "across",
        "after",
        "all",
        "also",
        "and",
        "any",
        "are",
        "before",
        "between",
        "can",
        "check",
        "for",
        "from",
        "has",
        "have",
        "how",
        "into",
        "its",
        "list",
        "new",
        "not",
        "only",
        "our",
        "per",
        "please",
        "show",
        "that",
        "the",
        "their",
        "this",
        "under",
        "use",
        "using",
        "what",
        "when",
        "where",
        "which",
        "who",
        "with",
        "your",
    }
)

_ANALYTICS_KEYWORDS: Final[tuple[str, ...]] = (
    "aggregate",
    "analytics",
    "average",
    "backlog",
    "breakdown",
    "compare",
    "count",
    "counts",
    "cycle",
    "distribution",
    "kpi",
    "metrics",
    "ratio",
    "report",
    "spend",
    "statistics",
    "sum",
    "summary",
    "throughput",
    "total",
    "totals",
    "trend",
    "trends",
    "volume",
)

_EXTERNAL_PORTAL_KEYWORDS: Final[tuple[str, ...]] = (
    "account",
    "catalog",
    "customer",
    "datasheet",
    "delivery",
    "handbook",
    "order",
    "portal",
    "product",
    "public",
    "shipment",
    "specification",
    "specifications",
    "status",
    "supplier",
    "warranty",
)

_LEGACY_PROCESS_HINTS: Final[dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]]] = {
    "proc_sales_pipeline_stages": (
        "Opportunity",
        ("stage", "opportunity", "stage_opportunity"),
        ("stage", "stage_name"),
    ),
    "proc_sales_lead_routing": (
        "Lead",
        ("lead", "handoff", "territory", "handoff_lead"),
        ("owner_id", "assigned_to", "region"),
    ),
    "proc_service_case_routing": (
        "Case",
        ("case", "handoff", "work_event", "handoff_case"),
        ("owner_id", "assigned_to", "issue_id", "product_id"),
    ),
    "proc_commercial_approval_chain": (
        "Quote",
        ("approval", "quote", "commercial_approval", "approval_quote"),
        ("approved_by", "approver_id", "total_amount", "amount"),
    ),
    "proc_commercial_agreement_governance": (
        "Agreement",
        ("approval", "agreement", "commercial_approval", "approval_agreement"),
        ("approved_by", "archetype"),
    ),
}

_MIN_DISPATCH_SCORE: Final[float] = 6.0


def render_worker_skill_markdown(skill: DomainSkillRecord) -> str:
    """Render Sections 1..3 only (`operating_sop`, `context_tool_playbook`, `common_pitfalls`)."""
    return skill.render_worker_markdown()


def render_validator_skill_markdown(skill: DomainSkillRecord) -> str:
    """Render Section 4 (`validator_checklist`) only for stateless Zero-Context Goldfish review."""
    return skill.render_validator_markdown()


def _node_type_slug(text: str) -> str:
    s1 = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", text.strip())
    s2 = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1)
    cleaned = _SLUG_CLEAN_RE.sub("_", s2.lower()).strip("_")
    return (cleaned[:64] or "entity").strip("_") or "entity"


def _sanitize_skill_fragment(raw: Any, *, max_chars: int = 160) -> str:
    """Sanitize untrusted ERP/graph labels before embedding into auto-seeded skill prose."""
    if raw is None:
        return ""
    stripped_cot = strip_thinking_for_user(str(raw))
    no_inj = _INJECTION_MARKER_RE.sub(" ", stripped_cot)
    cleaned = _CTRL_OR_UNSAFE_RE.sub(" ", no_inj)
    collapsed = re.sub(r"\s+", " ", cleaned).strip()
    return collapsed[:max_chars]


def _make_bounded_skill_id(prefix: str, suffix: str) -> str:
    slug_suffix = _SLUG_CLEAN_RE.sub("_", suffix.strip().lower()).strip("_") or "default"
    candidate = f"{prefix}_{slug_suffix}"
    if len(candidate) > 96:
        digest = hashlib.sha256(candidate.encode("utf-8")).hexdigest()[:8]
        head = candidate[:87].rstrip("_")
        candidate = f"{head}_{digest}"
    return validate_rule_or_process_id(candidate)


def _make_process_skill_id(process_id: str) -> str:
    clean_pid = process_id.strip().lower()
    if clean_pid.startswith("proc_"):
        return _make_bounded_skill_id("skill", clean_pid)
    return _make_bounded_skill_id("skill_proc", clean_pid)


def _clamp_four_sections(
    operating_sop: str,
    context_tool_playbook: str,
    common_pitfalls: str,
    validator_checklist: str,
    *,
    budget: int = MAX_DOMAIN_SKILL_SECTION_CHARS - 120,
) -> tuple[str, str, str, str]:
    """Ensure combined 4-section length never exceeds `MAX_DOMAIN_SKILL_SECTION_CHARS`."""
    sections = [
        operating_sop.strip() or "Follow verified operating SOP.",
        context_tool_playbook.strip() or "Invoke deterministic SAVEPOINT verification.",
        common_pitfalls.strip() or "Never bypass policy holds or unverified handoffs.",
        validator_checklist.strip() or "Confirm zero policy blocks and verified routing.",
    ]
    total = sum(len(s) for s in sections)
    if total <= budget:
        return sections[0], sections[1], sections[2], sections[3]

    per_cap = max(120, budget // 4)
    clamped = [s[:per_cap].rstrip() for s in sections]
    return clamped[0], clamped[1], clamped[2], clamped[3]


def _tokenize_meaningful(text: str) -> set[str]:
    low = _node_type_slug(text) if any(ch.isupper() for ch in text) else text.lower()
    merged = f"{text.lower()} {low}"
    out: set[str] = set()
    for tok in _TOKEN_RE.findall(merged):
        if tok not in _STOPWORDS and not tok.isdigit():
            out.add(tok)
        if "_" in tok:
            for sub in tok.split("_"):
                if len(sub) >= 3 and sub not in _STOPWORDS and not sub.isdigit():
                    out.add(sub)
    return out


def _build_external_portal_privacy_skill(
    *,
    public_node_types: Sequence[str],
    access_scope: str,
) -> DomainSkillIn:
    safe_pub_types = [
        _sanitize_skill_fragment(nt, max_chars=48)
        for nt in public_node_types
        if _sanitize_skill_fragment(nt, max_chars=48)
    ]
    pub_summary = ", ".join(safe_pub_types[:8]) if safe_pub_types else "Product, KnowledgeDoc"
    sop, playbook, pitfalls, checklist = _clamp_four_sections(
        operating_sop=(
            "1. Assist external customers and suppliers strictly with confirmed public catalog "
            f"entries ({pub_summary}) and records verified within the caller's own 1-hop account "
            "or contact scope.\n"
            "2. Refuse any request seeking other customers, suppliers, internal staff rosters, "
            "unconfirmed documents, or internal pricing governance."
        ),
        context_tool_playbook=(
            "1. Scope all evidence lookups to external-safe confirmed public documents.\n"
            "2. Bind caller_context (caller_is_external=true and verified caller account/contact) "
            "before returning order, case, or specification details."
        ),
        common_pitfalls=(
            "- Never confirm or deny the existence of third-party accounts, contacts, or orders.\n"
            "- Never echo internal rule IDs, system error codes, or internal staff emails.\n"
            "- Never execute or promise unverified workflow state mutations from external portals."
        ),
        validator_checklist=(
            "- Confirm response cites only confirmed public catalog data or caller-owned records.\n"
            "- Confirm zero third-party names, emails, phone numbers, or internal policy codes.\n"
            "- Escalate if the caller requests cross-account disclosures or policy exceptions."
        ),
    )
    return DomainSkillIn(
        skill_id="skill_external_portal_privacy",
        skill_title="External Portal Confidentiality & Catalog Concierge",
        domain_summary=(
            "Customer and supplier portal skill enforcing 1-hop caller ownership isolation and "
            "confirmed public catalog boundaries."
        ),
        evolution_round=0,
        is_external_safe=True,
        autonomy_tier="ASSISTED_APPROVAL",
        operating_sop=sop,
        context_tool_playbook=playbook,
        common_pitfalls=pitfalls,
        validator_checklist=checklist,
        trigger_config={
            "caller_scope": "external",
            "node_types": safe_pub_types[:16],
            "keywords": list(_EXTERNAL_PORTAL_KEYWORDS),
        },
        source_kind="AUTO_SEEDED",
        access_scope=access_scope,
    )


def _build_company_ops_analytics_skill(
    *,
    node_type_counts: Mapping[str, int],
    edge_type_counts: Mapping[str, int],
    access_scope: str,
) -> DomainSkillIn:
    sorted_nodes = sorted(node_type_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:16]
    sorted_edges = sorted(edge_type_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:14]
    clean_nt_names = [
        _sanitize_skill_fragment(nt, max_chars=48)
        for nt, _ in sorted_nodes
        if _sanitize_skill_fragment(nt, max_chars=48)
    ]
    nt_inventory = (
        ", ".join(
            f"{_sanitize_skill_fragment(nt, max_chars=40)} ({cnt})" for nt, cnt in sorted_nodes
        )
        if sorted_nodes
        else "No Tier-1 nodes ingested yet"
    )
    et_inventory = (
        ", ".join(
            f"{_sanitize_skill_fragment(et, max_chars=40)} ({cnt})" for et, cnt in sorted_edges
        )
        if sorted_edges
        else "No Tier-1 edges ingested yet"
    )
    kw_set = set(_ANALYTICS_KEYWORDS)
    for nt in clean_nt_names:
        kw_set.update(_tokenize_meaningful(nt))

    sop, playbook, pitfalls, checklist = _clamp_four_sections(
        operating_sop=(
            "1. Ground operational analytics, KPI summaries, spend totals, and cycle-time "
            "breakdowns strictly in the tenant's PostgreSQL 17 Tier-1 Hybrid Graph.\n"
            f"2. Discovered Tier-1 entity inventory: {nt_inventory}.\n"
            "3. Separate confirmed/approved operational totals from draft or rejected items."
        ),
        context_tool_playbook=(
            f"1. Join entities across verified Tier-1 relationships ({et_inventory}).\n"
            "2. Cross-check numeric aggregations, currency codes, and status filters before "
            "reporting cross-department metrics or recommending capacity/spend actions.\n"
            "3. Verify any proposed follow-up mutation via SAVEPOINT /verify."
        ),
        common_pitfalls=(
            "- Never aggregate across mixed currencies without grouping by currency code.\n"
            "- Never extrapolate unverified counts when Tier-1 records are filtered by scope.\n"
            "- Never expose internal operational analytics to external portal callers."
        ),
        validator_checklist=(
            "- Confirm all cited entity types, counts, and status filters match Tier-1 records.\n"
            "- Confirm currency units and plant/department groupings are explicitly stated.\n"
            "- Escalate if source fields carry unresolved FIELD_CONTRADICTION warnings."
        ),
    )
    return DomainSkillIn(
        skill_id="skill_company_ops_analytics",
        skill_title="Whole-Company Operational Graph & KPI Analytics",
        domain_summary=(
            "Internal cross-department operational analytics playbook grounded in discovered "
            f"Tier-1 entity types ({', '.join(clean_nt_names[:8]) or 'graph inventory'})."
        ),
        evolution_round=0,
        is_external_safe=False,
        autonomy_tier="ASSISTED_APPROVAL",
        operating_sop=sop,
        context_tool_playbook=playbook,
        common_pitfalls=pitfalls,
        validator_checklist=checklist,
        trigger_config={
            "caller_scope": "internal",
            "intent": "analytics",
            "known_node_types": clean_nt_names,
            "keywords": sorted(kw_set)[:48],
        },
        source_kind="AUTO_SEEDED",
        access_scope=access_scope,
    )


def _infer_process_triggers(
    pm: BrainProcessMapRecord,
) -> tuple[list[str], list[str], list[str]]:
    """Return `(node_types, route_kinds, payload_fields)` for a discovered `process_map`."""
    cfg = pm.model_config_data
    legacy = _LEGACY_PROCESS_HINTS.get(pm.process_id)
    node_types: list[str] = []
    route_kinds: list[str] = []
    payload_fields: list[str] = []

    raw_cfg_nt = _sanitize_skill_fragment(cfg.get("node_type"), max_chars=64)
    if raw_cfg_nt:
        node_types.append(raw_cfg_nt)
        nt_slug = _node_type_slug(raw_cfg_nt)
        if nt_slug not in node_types:
            node_types.append(nt_slug)

    if legacy is not None:
        leg_nt, leg_rks, leg_fields = legacy
        if leg_nt not in node_types:
            node_types.append(leg_nt)
        nt_slug = _node_type_slug(leg_nt)
        if nt_slug not in node_types:
            node_types.append(nt_slug)
        route_kinds.extend(rk for rk in leg_rks if rk not in route_kinds)
        payload_fields.extend(f for f in leg_fields if f not in payload_fields)
    else:
        for prefix, rk_fam in (
            ("proc_stage_", "stage"),
            ("proc_handoff_", "handoff"),
            ("proc_approval_", "approval"),
        ):
            if pm.process_id.startswith(prefix):
                ent_slug = pm.process_id[len(prefix) :]
                if ent_slug and ent_slug not in node_types:
                    node_types.append(ent_slug)
                for rk_cand in (rk_fam, ent_slug, f"{rk_fam}_{ent_slug}", pm.process_id):
                    if rk_cand and rk_cand not in route_kinds:
                        route_kinds.append(rk_cand)
                break

    if pm.process_type == "STAGE_WORKFLOW":
        if "stage" not in route_kinds:
            route_kinds.append("stage")
        sf = _sanitize_skill_fragment(cfg.get("stage_field"), max_chars=48)
        for f in (sf, "stage", "stage_name", "status"):
            if f and f not in payload_fields:
                payload_fields.append(f)
    elif pm.process_type == "HANDOFF_ROUTING":
        if "handoff" not in route_kinds:
            route_kinds.append("handoff")
        tf = _sanitize_skill_fragment(cfg.get("target_field"), max_chars=48)
        for f in (tf, "assigned_to", "queue", "target_queue", "owner_id", "reviewer_id"):
            if f and f not in payload_fields:
                payload_fields.append(f)
        for fk in cfg.get("resolved_by_feature") or {}:
            cfk = _sanitize_skill_fragment(fk, max_chars=48)
            if cfk and cfk not in payload_fields and len(payload_fields) < 12:
                payload_fields.append(cfk)
    elif pm.process_type == "APPROVAL_CHAIN":
        if "approval" not in route_kinds:
            route_kinds.append("approval")
        af = _sanitize_skill_fragment(cfg.get("amount_field"), max_chars=48)
        for f in (af, "approved_by", "approver_id", "required_approver", "total_amount", "amount"):
            if f and f not in payload_fields:
                payload_fields.append(f)

    return node_types[:8], route_kinds[:10], payload_fields[:12]


def _build_process_map_skill(
    pm: BrainProcessMapRecord,
    *,
    access_scope: str,
) -> DomainSkillIn:
    skill_id = _make_process_skill_id(pm.process_id)
    clean_title = _sanitize_skill_fragment(pm.process_name, max_chars=160) or pm.process_id
    clean_desc = _sanitize_skill_fragment(pm.plain_english, max_chars=260)
    node_types, route_kinds, payload_fields = _infer_process_triggers(pm)
    cfg = pm.model_config_data

    raw_targets: list[str] = []
    for key in ("stages_ordered", "targets", "agents", "approvers"):
        vals = cfg.get(key)
        if isinstance(vals, Sequence) and not isinstance(vals, (str, bytes)):
            for item in vals[:10]:
                ci = _sanitize_skill_fragment(item, max_chars=48)
                if ci and ci not in raw_targets:
                    raw_targets.append(ci)
    if not raw_targets:
        for st_item in pm.stages[:8]:
            lbl = _sanitize_skill_fragment(
                st_item.get("stage_name")
                or st_item.get("target")
                or st_item.get("approver")
                or st_item.get("territory_id"),
                max_chars=48,
            )
            if lbl and lbl not in raw_targets:
                raw_targets.append(lbl)

    targets_preview = ", ".join(raw_targets[:8]) if raw_targets else "empirically mined targets"
    caveats = [
        _sanitize_skill_fragment(a.get("prompt_for_customer"), max_chars=140)
        for a in pm.anomalies
        if a.get("anomaly_kind") == "FIELD_CONTRADICTION" and a.get("prompt_for_customer")
    ]
    caveat_line = (
        f"\n- Active schema caveat: {caveats[0]}"
        if caveats
        else "\n- Verify record status and conditioning fields before routing."
    )

    kw_set = _tokenize_meaningful(f"{clean_title} {pm.process_id} {' '.join(node_types)}")
    for f in payload_fields:
        kw_set.update(_tokenize_meaningful(f))

    sop, playbook, pitfalls, checklist = _clamp_four_sections(
        operating_sop=(
            f"1. Govern `{pm.process_id}` ({pm.process_type}) across "
            f"{', '.join(node_types[:4]) or 'target workflow records'} "
            f"(empirical support: {pm.empirical_support}).\n"
            f"2. Observed targets/stages: {targets_preview}.\n"
            "3. Obtain a cryptographic `route_token` from `/rpc/v1/brain/route` before proposing "
            "or committing any governed queue, assignee, approver, or lifecycle transition."
        ),
        context_tool_playbook=(
            f"1. Pass conditioning attributes ({', '.join(payload_fields[:8]) or 'entity fields'}) "
            f'and `process_id="{pm.process_id}"` to `/rpc/v1/brain/route`.\n'
            "2. Attach the returned `route_token` and align the proposed target with "
            "`recommended_value`, then verify payload compliance via `/rpc/v1/brain/verify`."
        ),
        common_pitfalls=(
            "- Never guess or hardcode a queue, handler, approver, or stage target in prose or "
            "payload without a matching `/route` token.\n"
            "- Never override a SAVEPOINT policy hold during handoff retries."
            f"{caveat_line}"
        ),
        validator_checklist=(
            f"- Confirm `route_token` is valid for `{pm.process_id}` and target matches "
            "`recommended_value`.\n"
            "- Confirm SAVEPOINT `/verify` reports zero `BLOCK` violations.\n"
            "- Escalate to human review if empirical routing confidence or waiver authority lacks "
            "verification."
        ),
    )
    return DomainSkillIn(
        skill_id=skill_id,
        skill_title=f"{clean_title} Playbook"[:256],
        domain_summary=(
            clean_desc or f"Operational {pm.process_type} playbook for {pm.process_id}."
        )[:1024],
        evolution_round=0,
        is_external_safe=False,
        autonomy_tier="ASSISTED_APPROVAL",
        operating_sop=sop,
        context_tool_playbook=playbook,
        common_pitfalls=pitfalls,
        validator_checklist=checklist,
        trigger_config={
            "caller_scope": "internal",
            "process_type": pm.process_type,
            "process_ids": [pm.process_id],
            "linked_process_ids": [pm.process_id],
            "route_kinds": route_kinds,
            "node_types": node_types,
            "payload_fields": payload_fields,
            "trigger_hints": payload_fields,
            "keywords": sorted(kw_set)[:48],
        },
        probe_summary={
            "empirical_support": pm.empirical_support,
            "anomalies_detected": pm.anomalies_detected,
        },
        source_kind="AUTO_SEEDED",
        access_scope=access_scope,
    )


def _extract_ast_fields(ast_node: Mapping[str, Any], out: list[str]) -> None:
    for key in ("collection_path", "group_by", "value_field", "id_field", "qty_field"):
        val = ast_node.get(key)
        if isinstance(val, str):
            cv = _sanitize_skill_fragment(val, max_chars=48)
            if cv and cv not in out:
                out.append(cv)
    for list_key in ("metric_path", "path"):
        seq = ast_node.get(list_key)
        if isinstance(seq, Sequence) and not isinstance(seq, (str, bytes)):
            for seg in seq:
                if isinstance(seg, str):
                    cs = _sanitize_skill_fragment(seg, max_chars=48)
                    if cs and cs not in out:
                        out.append(cs)
    children = ast_node.get("children")
    if isinstance(children, Sequence) and not isinstance(children, (str, bytes)):
        for child in children:
            if isinstance(child, Mapping):
                _extract_ast_fields(child, out)


def _build_rule_cluster_skill(
    rule_tag: str,
    rules: Sequence[BrainRuleRecord],
    *,
    has_waiver_policy: bool,
    access_scope: str,
) -> DomainSkillIn:
    skill_id = _make_bounded_skill_id("skill_rules", rule_tag)
    human_tag = _sanitize_skill_fragment(rule_tag.replace("_", " ").title(), max_chars=120)
    rule_ids = [r.rule_id for r in rules[:12]]
    payload_fields: list[str] = []
    evidence_refs: list[dict[str, Any]] = []
    seen_ev: set[str] = set()
    conflict_count = 0
    summaries: list[str] = []

    for r in rules[:8]:
        _extract_ast_fields(r.ast_predicate, payload_fields)
        if r.prose_vs_data_conflict is not None:
            res_st = str(r.prose_vs_data_conflict.get("resolution_status") or "UNRESOLVED")
            if res_st == "UNRESOLVED":
                conflict_count += 1
        pe = _sanitize_skill_fragment(r.plain_english or r.rule_title, max_chars=160)
        if pe:
            summaries.append(f"[{r.severity}] {pe}")
        if r.source_doc_id and r.source_doc_id not in seen_ev and len(evidence_refs) < 12:
            seen_ev.add(r.source_doc_id)
            evidence_refs.append({"evidence_id": r.source_doc_id, "rule_id": r.rule_id})
        for ref in r.evidence_refs[:4]:
            ev_id = str(ref.get("evidence_id") or "").strip()
            if ev_id and ev_id not in seen_ev and len(evidence_refs) < 12:
                seen_ev.add(ev_id)
                evidence_refs.append({"evidence_id": ev_id, "rule_id": r.rule_id})

    rules_bullet = "\n".join(f"- {s}" for s in summaries[:5]) or f"- Enforce `{rule_tag}` policy."
    waiver_line = (
        "2. If a policy hold has a documented exception, surface internal-staff Tier-2 waiver "
        "evidence (`waiver_evidence_id`) rather than forcing an unverified override."
        if has_waiver_policy
        else "2. Do not bypass `BLOCK` holds without an approved Screen D waiver policy and "
        "verified internal-staff waiver evidence."
    )
    conflict_pitfall = (
        f"\n- {conflict_count} rule(s) carry an unresolved PROSE_VS_DATA_CONFLICT; require human "
        "Screen D sign-off before treating thresholds as auto-executable."
        if conflict_count > 0
        else ""
    )

    kw_set = _tokenize_meaningful(f"{rule_tag} {' '.join(r.rule_title for r in rules[:6])}")
    for f in payload_fields:
        kw_set.update(_tokenize_meaningful(f))

    sop, playbook, pitfalls, checklist = _clamp_four_sections(
        operating_sop=(
            f"1. Enforce `{rule_tag}` closed-AST SAVEPOINT controls ({len(rules)} rule(s)):\n"
            f"{rules_bullet}\n"
            f"{waiver_line}"
        ),
        context_tool_playbook=(
            "1. Populate structured payload fields "
            f"({', '.join(payload_fields[:8]) or 'proposed_payload'}) and execute "
            "`/rpc/v1/brain/verify` inside a rolled-back PostgreSQL 17 SAVEPOINT.\n"
            "2. Report exact violation codes and remediation thresholds when SAVEPOINT blocks."
        ),
        common_pitfalls=(
            "- Never claim a transaction is approved, compliant, or executed when SAVEPOINT "
            "returns `allowed=false`.\n"
            "- Never split line items to evade cumulative quantity or discount caps."
            f"{conflict_pitfall}"
        ),
        validator_checklist=(
            f"- Confirm `/verify` passes all active `{rule_tag}` rules with zero `BLOCK` "
            "contradictions.\n"
            "- Confirm any `waiver_evidence_id` is backed by verified internal staff authority.\n"
            "- Escalate whenever a SAVEPOINT `BLOCK` remains unresolved."
        ),
    )
    return DomainSkillIn(
        skill_id=skill_id,
        skill_title=f"{human_tag} Policy Guard Playbook"[:256],
        domain_summary=(
            f"Closed-AST SAVEPOINT verification playbook for `{rule_tag}` "
            f"({', '.join(rule_ids[:4])})."
        )[:1024],
        evolution_round=0,
        is_external_safe=False,
        autonomy_tier="ASSISTED_APPROVAL",
        operating_sop=sop,
        context_tool_playbook=playbook,
        common_pitfalls=pitfalls,
        validator_checklist=checklist,
        trigger_config={
            "caller_scope": "internal",
            "rule_tags": [rule_tag],
            "linked_rule_ids": rule_ids,
            "payload_fields": payload_fields[:12],
            "trigger_hints": payload_fields[:12],
            "keywords": sorted(kw_set)[:48],
        },
        evidence_refs=evidence_refs,
        probe_summary={
            "rule_count": len(rules),
            "unresolved_conflicts": conflict_count,
        },
        source_kind="AUTO_SEEDED",
        access_scope=access_scope,
    )


def seed_company_domain_skills(
    pool: ConnectionCheckoutPool,
    tenant_id: str,
    *,
    actor: str = "system_miner",
    access_scopes: Sequence[str] = ("org:default",),
) -> list[DomainSkillRecord]:
    """Auto-seed open-domain `DRAFT` skills across discovered processes, rules, portal & analytics.

    Idempotent when candidate `content_sha256` matches an existing `DRAFT` or `CUSTOMER_APPROVED`
    version; never mutates or auto-approves `CUSTOMER_APPROVED` or `CUSTOMER_REJECTED` versions,
    and strictly enforces the `<= 256` active skills per-tenant bound.
    """
    tid = validate_tenant_slug(tenant_id)
    scopes = validate_access_scopes(access_scopes)
    scope_set = set(scopes)
    default_scope = "org:default" if "org:default" in scope_set else scopes[0]

    with tenant_transaction(pool, tid, read_only=True, access_scopes=scopes) as (_, cur):
        cur.execute(
            """
            SELECT node_type, count(*)
              FROM graphlode_brain.nodes
             WHERE tenant_id = %s
             GROUP BY node_type
             ORDER BY count(*) DESC, node_type ASC
             LIMIT 64;
            """,
            (tid,),
        )
        node_type_counts = {str(r[0]): int(r[1]) for r in cur.fetchall() if r[0]}

        cur.execute(
            """
            SELECT edge_type, count(*)
              FROM graphlode_brain.edges
             WHERE tenant_id = %s
             GROUP BY edge_type
             ORDER BY count(*) DESC, edge_type ASC
             LIMIT 64;
            """,
            (tid,),
        )
        edge_type_counts = {str(r[0]): int(r[1]) for r in cur.fetchall() if r[0]}

    procs = list_process_maps(pool, tid, access_scopes=scopes)
    rules = list_mined_rules(pool, tid, access_scopes=scopes)
    existing_skills = list_domain_skills(
        pool,
        tid,
        include_superseded=False,
        access_scopes=scopes,
    )

    public_node_types: set[str] = {"Product", "KnowledgeDoc"}
    waiver_target_tags: set[str] = set()
    rules_by_tag: dict[str, list[BrainRuleRecord]] = defaultdict(list)

    for rule in rules:
        if rule.status == "CUSTOMER_REJECTED":
            continue
        if rule.rule_kind == "ACCESS_GUARD":
            raw_pub = rule.ast_predicate.get("public_node_types")
            if isinstance(raw_pub, Sequence) and not isinstance(raw_pub, (str, bytes)):
                for pt in raw_pub:
                    if isinstance(pt, str) and pt.strip():
                        public_node_types.add(pt.strip())
            continue
        if rule.severity == "WAIVER" or rule.ast_predicate.get("op") == "waiver_policy":
            t_tags = rule.ast_predicate.get("target_rule_tags")
            if isinstance(t_tags, Sequence) and not isinstance(t_tags, (str, bytes)):
                for tt in t_tags:
                    if isinstance(tt, str) and tt.strip():
                        waiver_target_tags.add(tt.strip())
        if rule.rule_kind in ("MUTATION_GUARD", "WORKFLOW_GUARD"):
            rules_by_tag[rule.rule_tag].append(rule)

    candidates: list[DomainSkillIn] = [
        _build_external_portal_privacy_skill(
            public_node_types=sorted(public_node_types),
            access_scope=default_scope,
        ),
        _build_company_ops_analytics_skill(
            node_type_counts=node_type_counts,
            edge_type_counts=edge_type_counts,
            access_scope=default_scope,
        ),
    ]

    eligible_procs = sorted(
        (p for p in procs if p.status != "CUSTOMER_REJECTED"),
        key=lambda p: (-p.empirical_support, p.process_id),
    )
    for pm in eligible_procs:
        pm_scope = pm.access_scope if pm.access_scope in scope_set else default_scope
        candidates.append(_build_process_map_skill(pm, access_scope=pm_scope))

    sorted_rule_clusters = sorted(
        rules_by_tag.items(),
        key=lambda item: (-len(item[1]), item[0]),
    )
    for r_tag, cluster_rules in sorted_rule_clusters:
        cluster_scopes = {r.access_scope for r in cluster_rules if r.access_scope in scope_set}
        r_scope = (
            "org:default"
            if "org:default" in cluster_scopes
            else (sorted(cluster_scopes)[0] if cluster_scopes else default_scope)
        )
        candidates.append(
            _build_rule_cluster_skill(
                r_tag,
                cluster_rules,
                has_waiver_policy=(r_tag in waiver_target_tags),
                access_scope=r_scope,
            )
        )

    # Deduplicate candidates by skill_id preserving priority order
    dedup_candidates: list[DomainSkillIn] = []
    seen_sids: set[str] = set()
    for cand in candidates:
        if cand.skill_id not in seen_sids:
            seen_sids.add(cand.skill_id)
            dedup_candidates.append(cand)

    existing_by_sid: dict[str, list[DomainSkillRecord]] = defaultdict(list)
    active_existing_sids: set[str] = set()
    for sk in existing_skills:
        existing_by_sid[sk.skill_id].append(sk)
        if sk.status in ("CUSTOMER_APPROVED", "DRAFT"):
            active_existing_sids.add(sk.skill_id)

    seeded_records: list[DomainSkillRecord] = []
    active_count = len(active_existing_sids)

    for cand in dedup_candidates:
        prior_versions = existing_by_sid.get(cand.skill_id, [])
        approved_rec = next((r for r in prior_versions if r.status == "CUSTOMER_APPROVED"), None)
        draft_rec = next((r for r in prior_versions if r.status == "DRAFT"), None)
        rejected_rec = next((r for r in prior_versions if r.status == "CUSTOMER_REJECTED"), None)

        # Never resurrect a CUSTOMER_REJECTED skill when no active/draft version exists
        if rejected_rec is not None and approved_rec is None and draft_rec is None:
            continue

        cand_sha = compute_skill_content_sha256(cand)

        if draft_rec is not None:
            # Preserve operator-authored or Harness²-evolved drafts untouched
            if draft_rec.source_kind != "AUTO_SEEDED":
                continue
            # Idempotent re-mine: identical SHA-256 skips DB write & duplicate audit event
            if draft_rec.content_sha256 == cand_sha:
                seeded_records.append(draft_rec)
                continue
            updated_draft = upsert_domain_skill_draft(
                pool,
                tenant_id=tid,
                skill=cand,
                actor=actor,
                note="Auto-seeded draft updated after graph re-mining",
                access_scopes=scopes,
            )
            seeded_records.append(updated_draft)
            continue

        if approved_rec is not None:
            # Never clobber operator/Harness² playbooks or re-stage identical approved content
            if approved_rec.source_kind != "AUTO_SEEDED" or approved_rec.content_sha256 == cand_sha:
                continue
            staged_next = upsert_domain_skill_draft(
                pool,
                tenant_id=tid,
                skill=cand,
                actor=actor,
                note="Auto-seeded v+1 draft staged after mined graph evolution",
                access_scopes=scopes,
            )
            seeded_records.append(staged_next)
            continue

        # Brand-new skill_id: enforce <= 256 active skills per-tenant bound
        if active_count >= MAX_ACTIVE_DOMAIN_SKILLS:
            continue

        created_draft = upsert_domain_skill_draft(
            pool,
            tenant_id=tid,
            skill=cand,
            actor=actor,
            note="Auto-seeded initial draft from Two-Tier Hybrid Graph discovery",
            access_scopes=scopes,
        )
        active_count += 1
        seeded_records.append(created_draft)

    return sorted(seeded_records, key=lambda item: item.skill_id)


def _select_eligible_skills(
    skills: Sequence[DomainSkillRecord],
    *,
    caller_is_external: bool,
    include_draft: bool,
) -> list[DomainSkillRecord]:
    """Select at most 1 eligible version per `skill_id`, enforcing external safety fail-closed."""
    grouped: dict[str, list[DomainSkillRecord]] = defaultdict(list)
    for sk in skills:
        if sk.status in ("CUSTOMER_REJECTED", "SUPERSEDED"):
            continue
        if caller_is_external and not sk.is_external_safe:
            continue
        grouped[sk.skill_id].append(sk)

    eligible: list[DomainSkillRecord] = []
    for _sid, versions in sorted(grouped.items()):
        approved = next((v for v in versions if v.status == "CUSTOMER_APPROVED"), None)
        draft = next((v for v in versions if v.status == "DRAFT"), None)
        chosen = (draft if draft is not None else approved) if include_draft else approved
        if chosen is not None:
            eligible.append(chosen)
    return eligible


def resolve_explicit_domain_skill(
    pool: ConnectionCheckoutPool,
    tenant_id: str,
    *,
    skill_id: str,
    caller_is_external: bool = False,
    include_draft: bool = False,
    access_scopes: Sequence[str] = ("org:default",),
) -> DomainSkillRecord | None:
    """Resolve an explicitly requested `skill_id` iff active/eligible and external-safe."""
    tid = validate_tenant_slug(tenant_id)
    sid = validate_rule_or_process_id(skill_id)
    scopes = validate_access_scopes(access_scopes)
    all_skills = list_domain_skills(
        pool,
        tid,
        include_superseded=False,
        access_scopes=scopes,
    )
    eligible = _select_eligible_skills(
        all_skills,
        caller_is_external=caller_is_external,
        include_draft=include_draft,
    )
    return next((sk for sk in eligible if sk.skill_id == sid), None)


def _extract_payload_context(
    proposed_payload: Mapping[str, Any],
) -> tuple[str | None, set[str], set[str]]:
    """Extract `(node_type_slug, present_field_keys, payload_tokens)` from `proposed_payload`."""
    raw_nt: str | None = None
    for nt_key in ("node_type", "entity_type"):
        val = proposed_payload.get(nt_key)
        if isinstance(val, str) and val.strip():
            raw_nt = val.strip()
            break
    if raw_nt is None:
        raw_nid = proposed_payload.get("node_id")
        if isinstance(raw_nid, str) and ":" in raw_nid:
            prefix = raw_nid.split(":", 1)[0].strip()
            if prefix:
                raw_nt = prefix

    nt_slug = _node_type_slug(raw_nt) if raw_nt else None
    field_keys: set[str] = set()
    tokens: set[str] = set()

    for k, v in proposed_payload.items():
        k_str = str(k).strip().lower()
        if k_str:
            field_keys.add(k_str)
            tokens.update(_tokenize_meaningful(k_str))
        if k_str == "attributes" and isinstance(v, Mapping):
            for ak, av in v.items():
                ak_str = str(ak).strip().lower()
                if ak_str:
                    field_keys.add(ak_str)
                    tokens.update(_tokenize_meaningful(ak_str))
                if isinstance(av, str) and len(av) <= 96:
                    tokens.update(_tokenize_meaningful(av))
        elif k_str == "line_items" and isinstance(v, Sequence) and not isinstance(v, (str, bytes)):
            for item in v[:8]:
                if isinstance(item, Mapping):
                    for ik in item:
                        ik_str = str(ik).strip().lower()
                        if ik_str:
                            field_keys.add(ik_str)
                            tokens.update(_tokenize_meaningful(ik_str))
        elif isinstance(v, str) and len(v) <= 96:
            tokens.update(_tokenize_meaningful(v))

    if nt_slug:
        tokens.update(_tokenize_meaningful(nt_slug))
    return nt_slug, field_keys, tokens


def _cfg_str_set(cfg: Mapping[str, Any], *keys: str, slugify: bool = False) -> set[str]:
    out: set[str] = set()
    for key in keys:
        raw = cfg.get(key)
        if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
            for item in raw:
                if isinstance(item, str) and item.strip():
                    s = item.strip()
                    out.add(_node_type_slug(s) if slugify else s.lower())
    return out


def dispatch_domain_skill(
    pool: ConnectionCheckoutPool,
    tenant_id: str,
    *,
    query: str,
    proposed_payload: Mapping[str, Any],
    caller_is_external: bool = False,
    route_kind: str | None = None,
    process_id: str | None = None,
    include_draft: bool = False,
    access_scopes: Sequence[str] = ("org:default",),
) -> DomainSkillRecord | None:
    """Deterministically dispatch the highest-scoring eligible `DomainSkillRecord` (zero-enum)."""
    tid = validate_tenant_slug(tenant_id)
    scopes = validate_access_scopes(access_scopes)
    all_skills = list_domain_skills(
        pool,
        tid,
        include_superseded=False,
        access_scopes=scopes,
    )
    eligible = _select_eligible_skills(
        all_skills,
        caller_is_external=caller_is_external,
        include_draft=include_draft,
    )
    if not eligible:
        return None

    eff_pid = (
        process_id.strip().lower()
        if (process_id and process_id.strip())
        else (
            str(proposed_payload["process_id"]).strip().lower()
            if isinstance(proposed_payload.get("process_id"), str)
            and str(proposed_payload["process_id"]).strip()
            else None
        )
    )
    eff_rk = route_kind.strip().lower() if (route_kind and route_kind.strip()) else None
    payload_nt_slug, payload_fields, payload_tokens = _extract_payload_context(proposed_payload)
    query_tokens = _tokenize_meaningful(query)
    request_tokens = query_tokens | payload_tokens
    query_slug_blob = _node_type_slug(query)

    # Precompute per-skill vocabulary & IDF across eligible candidates
    skill_vocabs: dict[str, set[str]] = {}
    doc_freq: Counter[str] = Counter()
    for sk in eligible:
        cfg = sk.trigger_config
        vocab = set(_tokenize_meaningful(f"{sk.skill_title} {sk.domain_summary}"))
        for kw in _cfg_str_set(
            cfg,
            "keywords",
            "node_types",
            "known_node_types",
            "rule_tags",
            "route_kinds",
            "trigger_hints",
            "payload_fields",
        ):
            vocab.update(_tokenize_meaningful(kw))
        skill_vocabs[sk.skill_id] = vocab
        for tok in vocab:
            doc_freq[tok] += 1

    n_docs = float(len(eligible))
    has_analytics_intent = bool(query_tokens & set(_ANALYTICS_KEYWORDS)) and not bool(
        proposed_payload
    )

    best_skill: DomainSkillRecord | None = None
    best_key: tuple[float, str] | None = None

    for sk in eligible:
        cfg = sk.trigger_config
        score = 0.0

        caller_scope = str(cfg.get("caller_scope") or "any").strip().lower()
        if caller_is_external and caller_scope == "external":
            score += 45.0
        elif (not caller_is_external) and caller_scope == "external":
            score -= 20.0

        linked_pids = _cfg_str_set(cfg, "process_ids", "linked_process_ids")
        if eff_pid is not None and eff_pid in linked_pids:
            score += 100.0

        cfg_rks = _cfg_str_set(cfg, "route_kinds")
        if eff_rk is not None and eff_rk in cfg_rks:
            score += 22.0 if eff_rk in ("stage", "handoff", "approval") else 48.0

        cfg_node_types = _cfg_str_set(cfg, "node_types", slugify=True)
        if payload_nt_slug is not None and payload_nt_slug in cfg_node_types:
            score += 60.0
        elif cfg_node_types:
            for nt_s in cfg_node_types:
                if len(nt_s) >= 3 and re.search(
                    rf"(?<![a-z0-9]){re.escape(nt_s)}(?![a-z0-9])",
                    query_slug_blob,
                ):
                    score += 36.0
                    break

        if str(cfg.get("intent") or "").lower() == "analytics":
            analytics_hits = len(query_tokens & set(_ANALYTICS_KEYWORDS))
            if analytics_hits > 0:
                score += min(50.0, 22.0 * analytics_hits)
                if has_analytics_intent:
                    score += 20.0
            known_nts = _cfg_str_set(cfg, "known_node_types", slugify=True)
            for knt in known_nts:
                if len(knt) >= 3 and re.search(
                    rf"(?<![a-z0-9]){re.escape(knt)}(?![a-z0-9])",
                    query_slug_blob,
                ):
                    score += 10.0 if analytics_hits > 0 else 2.0

        hint_fields = _cfg_str_set(cfg, "payload_fields", "trigger_hints")
        matched_fields = payload_fields & hint_fields
        if matched_fields:
            score += min(54.0, 18.0 * len(matched_fields))

        cfg_rule_tags = _cfg_str_set(cfg, "rule_tags", "linked_rule_ids")
        for rt in cfg_rule_tags:
            if rt in query_slug_blob or rt in request_tokens:
                score += 35.0
                break

        vocab = skill_vocabs[sk.skill_id]
        for tok in request_tokens & vocab:
            idf = math.log((n_docs + 1.0) / (float(doc_freq[tok]) + 0.5)) + 1.0
            score += 3.5 * idf

        if score >= _MIN_DISPATCH_SCORE:
            cand_key = (-round(score, 6), sk.skill_id)
            if best_key is None or cand_key < best_key:
                best_key = cand_key
                best_skill = sk

    return best_skill


class DynamicDomainSkillRouter:
    """Thin façade delegating open-domain whole-company skill seeding, dispatch & rendering."""

    def __init__(self, pool: ConnectionCheckoutPool | None = None) -> None:
        self._pool = pool

    def _resolve_pool(self, pool: ConnectionCheckoutPool | None) -> ConnectionCheckoutPool:
        eff = pool if pool is not None else self._pool
        if eff is None:
            raise ValueError("ConnectionCheckoutPool must be provided at init or call time")
        return eff

    def seed(
        self,
        tenant_id: str,
        *,
        pool: ConnectionCheckoutPool | None = None,
        actor: str = "system_miner",
        access_scopes: Sequence[str] = ("org:default",),
    ) -> list[DomainSkillRecord]:
        return seed_company_domain_skills(
            self._resolve_pool(pool),
            tenant_id,
            actor=actor,
            access_scopes=access_scopes,
        )

    def seed_company_domain_skills(
        self,
        tenant_id: str,
        *,
        pool: ConnectionCheckoutPool | None = None,
        actor: str = "system_miner",
        access_scopes: Sequence[str] = ("org:default",),
    ) -> list[DomainSkillRecord]:
        return self.seed(
            tenant_id,
            pool=pool,
            actor=actor,
            access_scopes=access_scopes,
        )

    def dispatch(
        self,
        tenant_id: str,
        *,
        query: str,
        proposed_payload: Mapping[str, Any] | None = None,
        caller_is_external: bool = False,
        route_kind: str | None = None,
        process_id: str | None = None,
        skill_id: str | None = None,
        include_draft: bool = False,
        access_scopes: Sequence[str] = ("org:default",),
        pool: ConnectionCheckoutPool | None = None,
    ) -> DomainSkillRecord | None:
        resolved_pool = self._resolve_pool(pool)
        if skill_id is not None:
            return resolve_explicit_domain_skill(
                resolved_pool,
                tenant_id,
                skill_id=skill_id,
                caller_is_external=caller_is_external,
                include_draft=include_draft,
                access_scopes=access_scopes,
            )
        return dispatch_domain_skill(
            resolved_pool,
            tenant_id,
            query=query,
            proposed_payload=proposed_payload or {},
            caller_is_external=caller_is_external,
            route_kind=route_kind,
            process_id=process_id,
            include_draft=include_draft,
            access_scopes=access_scopes,
        )

    def dispatch_domain_skill(
        self,
        tenant_id: str,
        *,
        query: str,
        proposed_payload: Mapping[str, Any] | None = None,
        caller_is_external: bool = False,
        route_kind: str | None = None,
        process_id: str | None = None,
        skill_id: str | None = None,
        include_draft: bool = False,
        access_scopes: Sequence[str] = ("org:default",),
        pool: ConnectionCheckoutPool | None = None,
    ) -> DomainSkillRecord | None:
        return self.dispatch(
            tenant_id,
            query=query,
            proposed_payload=proposed_payload,
            caller_is_external=caller_is_external,
            route_kind=route_kind,
            process_id=process_id,
            skill_id=skill_id,
            include_draft=include_draft,
            access_scopes=access_scopes,
            pool=pool,
        )

    @staticmethod
    def render_worker_markdown(skill: DomainSkillRecord) -> str:
        return render_worker_skill_markdown(skill)

    @staticmethod
    def render_worker_skill_markdown(skill: DomainSkillRecord) -> str:
        return render_worker_skill_markdown(skill)

    @staticmethod
    def render_validator_markdown(skill: DomainSkillRecord) -> str:
        return render_validator_skill_markdown(skill)

    @staticmethod
    def render_validator_skill_markdown(skill: DomainSkillRecord) -> str:
        return render_validator_skill_markdown(skill)


__all__ = [
    "MAX_ACTIVE_DOMAIN_SKILLS",
    "DynamicDomainSkillRouter",
    "dispatch_domain_skill",
    "render_validator_skill_markdown",
    "render_worker_skill_markdown",
    "resolve_explicit_domain_skill",
    "seed_company_domain_skills",
]
