"""Company Brain Runtime Execution, Process-Map Routing, Waiver Evidence & Multi-Level Trace Tags.

Bridges Multi-Level SOP & Handoff Mining (`graphlode/brain/miner.py`) with:
  1. Runtime Process-Map Execution (`predict_stage`, `route_lead`, `route_case`),
  2. Tier-2 Unstructured Waiver/Exception Evidence Surfacing (`find_unstructured_waiver_evidence`),
  3. Governed Worker Recommendation Loop (`recommend_brain_action`, decoupled `<think>` hygiene),
  4. Multi-Level SOP Trace-Tag Logging to `TrajectorySink` for offline student training &
     `scripts/evals/certify.py` per-`rule_tag` certification.
"""

from __future__ import annotations

import html
import math
import re
import time
from collections import Counter, defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from graphlode.brain.gateway import compute_tenant_policy_fingerprint, issue_route_token
from graphlode.brain.miner import extract_open_stage_attribute_features
from graphlode.brain.models import (
    BrainEvidenceHit,
    BrainProcessMapRecord,
    BrainRecommendRequest,
    BrainRecommendResponse,
    BrainRetrieveRequest,
    BrainRouteRequest,
    BrainRouteResponse,
    BrainTraceTags,
    BrainVerifyRequest,
    BrainVerifyResponse,
    BrainViolationItem,
    BrainWaiverEvidenceCandidate,
)
from graphlode.brain.savepoint import (
    verify_payload_savepoint,
    verify_workflow_transition_savepoint,
)
from graphlode.brain.store import (
    list_mined_rules,
    list_process_maps,
    retrieve_evidence_docs,
)
from graphlode.db.tx import tenant_transaction, validate_access_scopes
from graphlode.runtime.vllm_client import (
    VllmInferenceClient,
    VllmTransportError,
    strip_thinking_for_user,
)
from graphlode.sandbox.engine import ConnectionCheckoutPool
from graphlode.sandbox.models import CognitiveTraceEnvelope, TrajectoryRecord
from graphlode.sandbox.outbox import validate_tenant_slug
from graphlode.sandbox.trajectory import TrajectorySink

_TOK_RE = re.compile(r"[a-z][a-z0-9_]{1,}")
_WORD3_RE = re.compile(r"[a-z0-9]{3,}")
_WAIVER_PHRASES_RE = re.compile(
    r"\b(?:competing offer|competitor(?:'s)?\s+(?:offer|quote|price|pricing|proposal)|"
    r"other vendor|price match|match(?:ing)?\s+(?:their|the)\s+(?:offer|price|quote)|"
    r"lower quote|better offer|waive(?:r|d)?|exception approved|discount override)\b",
    re.IGNORECASE,
)

_LEVEL_1_DOC_TAGS = frozenset(
    {
        "volume_discount_cap",
        "mandatory_bundle",
        "product_exclusion",
        "product_quantity_cap",
        "approval_threshold_gate",
        "competing_offer_waiver",
    }
)
_LEVEL_2_EMPIRICAL_TAGS = frozenset(
    {
        "data_access_isolation",
        "contract_waiver",
        "stage_activity_alignment",
    }
)


def classify_sop_levels(
    *,
    rule_tags: Sequence[str],
    process_id: str | None = None,
    has_reconciled_conflict: bool = False,
) -> list[str]:
    """Derive deterministic multi-level SOP trace tags for student curriculum balancing."""
    levels: list[str] = []
    if any(t in _LEVEL_1_DOC_TAGS for t in rule_tags):
        levels.append("LEVEL_1_POLICY_DOC")
    if has_reconciled_conflict or any(t in _LEVEL_2_EMPIRICAL_TAGS for t in rule_tags):
        levels.append("LEVEL_2_EMPIRICAL_RECONCILED")
    if process_id is not None:
        levels.append("LEVEL_3_PROCESS_HANDOFF")
    if not levels:
        levels.append("LEVEL_1_POLICY_DOC")
    return levels


def build_verify_trace_tags(
    req: BrainVerifyRequest,
    resp: BrainVerifyResponse,
    *,
    process_id: str | None = None,
    tool_name: str = "brain_verify_and_commit",
) -> BrainTraceTags:
    """Build structured multi-level SOP trace tags from a SAVEPOINT verification outcome."""
    tags: list[str] = []
    codes: list[str] = []
    for item in (*resp.violations, *resp.warnings):
        if item.rule_tag not in tags:
            tags.append(item.rule_tag)
        if item.violation_code not in codes:
            codes.append(item.violation_code)
    for req_tag in req.rule_tags or ():
        if req_tag not in tags:
            tags.append(req_tag)
    levels = classify_sop_levels(rule_tags=tags, process_id=process_id)
    return BrainTraceTags(
        rule_tags=tags,
        violation_codes=codes,
        sop_levels=levels,
        process_id=process_id,
        policy_fingerprint_sha256=resp.policy_fingerprint_sha256,
        waiver_evidence_id=req.waiver_evidence_id,
        tool_name=tool_name,
        user_query=req.user_query,
    )


def record_brain_trajectory(
    sink: TrajectorySink,
    *,
    tenant_id: str,
    episode_id: str,
    attempt_index: int,
    passed: bool,
    action_payload: dict[str, Any],
    trace_tags: BrainTraceTags,
    latency_ms: float,
    rationale: str | None = None,
    verdict_summary: str | None = None,
    remediation_hint: str | None = None,
    committed: bool = False,
) -> None:
    """Persist a multi-level SOP-tagged Company Brain attempt into `TrajectorySink`."""
    primary_code = trace_tags.violation_codes[0] if trace_tags.violation_codes else None
    cog = CognitiveTraceEnvelope(
        context_snapshot={
            "brain_trace_tags": trace_tags.model_dump(mode="json"),
            "elephant_rationale": (rationale or "")[:2000],
            "goldfish_verdict_summary": (verdict_summary or "")[:2000],
            "remediation_hint": (remediation_hint or "")[:1000],
        },
        error_analysis=remediation_hint,
        verify_verdict="SUCCESS" if passed else "CHECK_REQUIRED",
    )
    record = TrajectoryRecord(
        tenant_id=validate_tenant_slug(tenant_id),
        episode_id=episode_id,
        attempt_index=attempt_index,
        tx_batch_id=uuid4(),
        recorded_at=datetime.now(UTC),
        committed=committed,
        passed=passed,
        gl_code=None if passed else (primary_code or "GL010"),
        constraint_detail={
            "violation_codes": trace_tags.violation_codes,
            "rule_tags": trace_tags.rule_tags,
            "sop_levels": trace_tags.sop_levels,
            "policy_fingerprint_sha256": trace_tags.policy_fingerprint_sha256,
        },
        action_payload=action_payload,
        cognitive_trace=cog,
        latency_us=max(1, round(latency_ms * 1000.0)),
    )
    sink.append(record)


def _tokenize_task(subject: str) -> list[str]:
    norm = re.sub(r"[^a-z0-9\s]", " ", subject.lower()).strip()
    words = [w for w in _TOK_RE.findall(norm) if len(w) >= 2]
    bigrams = [f"{words[i]}_{words[i + 1]}" for i in range(len(words) - 1)]
    exact = [f"SUBJ::{re.sub(r'\s+', '_', norm)}"] if norm else []
    return words + bigrams + exact


def _select_process_map(
    procs: list[BrainProcessMapRecord],
    process_id: str,
    *,
    include_draft: bool,
) -> BrainProcessMapRecord | None:
    for pm in procs:
        if pm.process_id != process_id:
            continue
        if pm.status == "CUSTOMER_APPROVED" or (include_draft and pm.status == "DRAFT"):
            return pm
    return None


def _runtime_node_type_slug(text: str) -> str:
    s1 = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", text.strip())
    s2 = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1)
    cleaned = re.sub(r"[^a-z0-9]+", "_", s2.lower()).strip("_")
    return (cleaned[:64] or "entity").strip("_") or "entity"


def _extract_caveats(pm: BrainProcessMapRecord) -> list[str]:
    return [
        str(a.get("prompt_for_customer"))
        for a in pm.anomalies
        if a.get("anomaly_kind") == "FIELD_CONTRADICTION" and a.get("prompt_for_customer")
    ]


_LEGACY_ENTITY_PROCESS_MAP: dict[str, tuple[str, frozenset[str]]] = {
    "opportunity": (
        "proc_sales_pipeline_stages",
        frozenset({"stage", "stage_workflow", "opportunity"}),
    ),
    "lead": (
        "proc_sales_lead_routing",
        frozenset({"handoff", "handoff_routing", "lead", "territory"}),
    ),
    "territory": (
        "proc_sales_lead_routing",
        frozenset({"handoff", "handoff_routing", "lead", "territory"}),
    ),
    "case": (
        "proc_service_case_routing",
        frozenset({"handoff", "handoff_routing", "case", "work_event"}),
    ),
    "work_event": (
        "proc_service_case_routing",
        frozenset({"handoff", "handoff_routing", "case", "work_event"}),
    ),
    "quote": (
        "proc_commercial_approval_chain",
        frozenset({"approval", "approval_chain", "commercial_approval", "quote"}),
    ),
    "agreement": (
        "proc_commercial_agreement_governance",
        frozenset({"approval", "approval_chain", "commercial_approval", "agreement"}),
    ),
}
_EXPLICIT_FAMILY_ROUTE_KINDS: dict[str, str] = {
    "stage": "stage",
    "stage_workflow": "stage",
    "handoff": "handoff",
    "handoff_routing": "handoff",
    "approval": "approval",
    "approval_chain": "approval",
}


def _contains_bounded_term(text_low: str, term_low: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(term_low)}(?![a-z0-9])", text_low) is not None


def _resolve_target_process_map(
    procs: list[BrainProcessMapRecord],
    req: BrainRouteRequest,
    *,
    tid: str,
) -> BrainProcessMapRecord:
    if req.process_id is not None:
        pm = _select_process_map(procs, req.process_id, include_draft=req.include_draft)
        if pm is None:
            raise ValueError(
                f"Process map {req.process_id!r} is not active for tenant {tid!r} "
                "(approve on Screen D or pass include_draft=true)"
            )
        return pm

    active = [
        p
        for p in procs
        if p.status == "CUSTOMER_APPROVED" or (req.include_draft and p.status == "DRAFT")
    ]
    active_by_id = {p.process_id: p for p in active}
    rk = req.route_kind

    raw_nt = req.node_type or (
        str(req.attributes["node_type"]).strip()
        if isinstance(req.attributes.get("node_type"), str)
        and str(req.attributes["node_type"]).strip()
        else None
    )
    nt_slug = _runtime_node_type_slug(raw_nt) if raw_nt else None

    if nt_slug is not None:
        # 1a. Canonical legacy v2.1 node_types fail closed without cross-entity/family fallthrough
        legacy_spec = _LEGACY_ENTITY_PROCESS_MAP.get(nt_slug)
        if legacy_spec is not None:
            canonical_pid, allowed_rks = legacy_spec
            if rk not in allowed_rks and rk != canonical_pid and f"proc_{rk}" != canonical_pid:
                raise ValueError(
                    f"Incompatible route_kind={rk!r} for legacy node_type={raw_nt!r} "
                    f"(expected {canonical_pid!r})"
                )
            pm = _select_process_map(procs, canonical_pid, include_draft=req.include_draft)
            if pm is None:
                raise ValueError(
                    f"Process map {canonical_pid!r} is not active for tenant {tid!r} "
                    "(approve on Screen D or pass include_draft=true)"
                )
            return pm

        # 1b. Open-domain node_type with explicit family requires exact proc_{family}_{nt_slug}
        explicit_fam = _EXPLICIT_FAMILY_ROUTE_KINDS.get(rk)
        if explicit_fam is not None:
            exact_pid = f"proc_{explicit_fam}_{nt_slug}"
            pm = _select_process_map(procs, exact_pid, include_draft=req.include_draft)
            if pm is None:
                raise ValueError(
                    f"Process map {exact_pid!r} is not active for tenant {tid!r} "
                    "(approve on Screen D or pass include_draft=true)"
                )
            return pm

        for fam in ("stage", "handoff", "approval"):
            exact_pid = f"proc_{fam}_{nt_slug}"
            if rk in {f"{fam}_{nt_slug}", exact_pid}:
                pm = _select_process_map(procs, exact_pid, include_draft=req.include_draft)
                if pm is None:
                    raise ValueError(
                        f"Process map {exact_pid!r} is not active for tenant {tid!r} "
                        "(approve on Screen D or pass include_draft=true)"
                    )
                return pm

        if rk != nt_slug:
            raise ValueError(
                f"route_kind={rk!r} does not match node_type={raw_nt!r} for tenant {tid!r}"
            )

    legacy_aliases = {
        "stage": "proc_sales_pipeline_stages",
        "opportunity": "proc_sales_pipeline_stages",
        "stage_opportunity": "proc_sales_pipeline_stages",
        "lead": "proc_sales_lead_routing",
        "territory": "proc_sales_lead_routing",
        "handoff_lead": "proc_sales_lead_routing",
        "case": "proc_service_case_routing",
        "work_event": "proc_service_case_routing",
        "handoff_case": "proc_service_case_routing",
        "quote": "proc_commercial_approval_chain",
        "approval_quote": "proc_commercial_approval_chain",
        "agreement": "proc_commercial_agreement_governance",
        "approval_agreement": "proc_commercial_agreement_governance",
    }
    if nt_slug is None and rk in legacy_aliases:
        legacy_pid = legacy_aliases[rk]
        pm = _select_process_map(procs, legacy_pid, include_draft=req.include_draft)
        if pm is None:
            raise ValueError(
                f"Process map {legacy_pid!r} is not active for tenant {tid!r} "
                "(approve on Screen D or pass include_draft=true)"
            )
        return pm

    if nt_slug is None and rk == "commercial_approval":
        for cand_pid in ("proc_commercial_approval_chain", "proc_commercial_agreement_governance"):
            if cand_pid in active_by_id:
                return active_by_id[cand_pid]
        raise ValueError(
            f"No active commercial approval process map for tenant {tid!r} "
            "(approve on Screen D or pass include_draft=true)"
        )

    type_alias = {
        "handoff": "HANDOFF_ROUTING",
        "handoff_routing": "HANDOFF_ROUTING",
        "approval": "APPROVAL_CHAIN",
        "approval_chain": "APPROVAL_CHAIN",
        "stage_workflow": "STAGE_WORKFLOW",
    }.get(rk)

    if nt_slug is None and type_alias is None:
        for direct_pid in (rk, f"proc_{rk}"):
            if direct_pid in active_by_id:
                return active_by_id[direct_pid]
        if rk.startswith(("proc_", "stage_", "handoff_", "approval_")):
            expected_pid = rk if rk.startswith("proc_") else f"proc_{rk}"
            raise ValueError(
                f"Process map {expected_pid!r} is not active for tenant {tid!r} "
                "(approve on Screen D or pass include_draft=true)"
            )

    # Generic process_type fallback ONLY when nt_slug is None
    if type_alias is not None and nt_slug is None:
        matching_type = sorted(
            (p for p in active if p.process_type == type_alias),
            key=lambda p: (-p.empirical_support, p.process_id),
        )
        if matching_type:
            return matching_type[0]
        raise ValueError(
            f"No active {type_alias!r} process map for tenant {tid!r} "
            "(approve on Screen D or pass include_draft=true)"
        )

    # Bare entity slug resolution (e.g. route_kind="quality_capa" or node_type=rk)
    target_slug = nt_slug or rk
    wants_stage = req.recorded_stage is not None or bool(req.task_subjects)
    q_low = (req.query or "").lower()
    wants_approval = "approv" in q_low or "signoff" in q_low or "sign-off" in q_low
    if wants_stage:
        pref_order = (
            f"proc_stage_{target_slug}",
            f"proc_handoff_{target_slug}",
            f"proc_approval_{target_slug}",
        )
    elif wants_approval:
        pref_order = (
            f"proc_approval_{target_slug}",
            f"proc_handoff_{target_slug}",
            f"proc_stage_{target_slug}",
        )
    else:
        pref_order = (
            f"proc_handoff_{target_slug}",
            f"proc_approval_{target_slug}",
            f"proc_stage_{target_slug}",
        )
    for cand_pid in pref_order:
        if cand_pid in active_by_id:
            return active_by_id[cand_pid]

    raise ValueError(
        f"No active process map matches route_kind={rk!r} for tenant {tid!r} "
        "(approve on Screen D or pass include_draft=true)"
    )


def _execute_stage_process_map(
    pool: ConnectionCheckoutPool,
    *,
    tid: str,
    pm: BrainProcessMapRecord,
    req: BrainRouteRequest,
    scopes: tuple[str, ...],
) -> tuple[str | None, str | None, str | None, list[str], bool, float, list[BrainViolationItem]]:
    cfg = pm.model_config_data
    stages: list[str] = [str(s) for s in (cfg.get("stages_ordered") or ())]
    top_lp: dict[str, dict[str, float]] = dict(cfg.get("top_log_probs") or {})
    def_lp: dict[str, float] = dict(cfg.get("default_log_probs") or {})
    has_explicit_recorded = bool(req.recorded_stage and req.recorded_stage.strip())
    recorded = (req.recorded_stage or "Unknown").strip() or "Unknown"

    feats: list[str] = []
    for subj in req.task_subjects:
        if subj and subj.strip():
            feats.extend(_tokenize_task(subj))
    if req.query and req.query.strip():
        feats.extend(_tokenize_task(req.query))
    if pm.process_id != "proc_sales_pipeline_stages":
        raw_stage_field = cfg.get("stage_field")
        stage_field = str(raw_stage_field) if isinstance(raw_stage_field, str) else None
        feats.extend(extract_open_stage_attribute_features(req.attributes, stage_field=stage_field))

    inferred: str | None = None
    recommended: str | None = None
    margin = 0.0
    mismatch = False
    warnings: list[BrainViolationItem] = []

    if feats and stages:
        fc = Counter(feats)
        scores: dict[str, float] = {}
        for st in stages:
            st_lp = top_lp.get(st) or {}
            dl = float(def_lp.get(st, -10.0))
            scores[st] = sum(c * float(st_lp.get(f, dl)) for f, c in fc.items())
        ranked = sorted(scores.items(), key=lambda x: (-x[1], x[0]))
        best_st, best_ll = ranked[0]
        if not has_explicit_recorded and pm.process_id != "proc_sales_pipeline_stages":
            second_ll = ranked[1][1] if len(ranked) > 1 else best_ll
            margin = round(best_ll - second_ll, 2)
            inferred = best_st
            recommended = best_st
        else:
            margin = round(best_ll - scores.get(recorded, -1e9), 2)
            if best_st != recorded and margin >= req.margin_threshold:
                inferred = best_st
                recommended = best_st
                mismatch = True
                wf_resp = verify_workflow_transition_savepoint(
                    pool,
                    tenant_id=tid,
                    process_id=pm.process_id,
                    recorded_stage=recorded,
                    inferred_stage=best_st,
                    log_odds_margin=margin,
                    include_draft=req.include_draft,
                    access_scopes=scopes,
                )
                warnings = [*wf_resp.violations, *wf_resp.warnings]
    elif not has_explicit_recorded and stages and pm.process_id != "proc_sales_pipeline_stages":
        recommended = stages[0]
        inferred = stages[0]

    return (
        recommended,
        recorded if has_explicit_recorded else None,
        inferred,
        stages,
        mismatch,
        margin,
        warnings,
    )


def _execute_open_handoff_map(
    pm: BrainProcessMapRecord,
    req: BrainRouteRequest,
) -> tuple[str | None, list[str]]:
    cfg = pm.model_config_data
    targets: list[str] = [str(t) for t in (cfg.get("targets") or cfg.get("agents") or ())]
    if not targets:
        return None, []

    feat_map: dict[str, dict[str, dict[str, int]]] = dict(cfg.get("resolved_by_feature") or {})
    tok_map: dict[str, dict[str, int]] = dict(cfg.get("token_to_target") or {})
    open_wl: dict[str, int] = dict(cfg.get("open_workload") or {})
    totals: dict[str, int] = dict(cfg.get("target_totals") or {})

    structured_inputs: dict[str, str] = {}
    for raw_k, raw_v in req.attributes.items():
        if raw_v is not None and not isinstance(raw_v, (dict, list, bool)):
            s_val = str(raw_v).strip().lower()
            if s_val:
                structured_inputs[str(raw_k).strip().lower()] = s_val
    if req.region and req.region.strip():
        structured_inputs.setdefault("region", req.region.strip().lower())
    if req.product_id and req.product_id.strip():
        structured_inputs.setdefault("product_id", req.product_id.strip().lower())
    if req.issue_id and req.issue_id.strip():
        structured_inputs.setdefault("issue_id", req.issue_id.strip().lower())

    feat_scores: Counter[str] = Counter()
    for k_low, v_low in structured_inputs.items():
        for tgt, cnt in (feat_map.get(k_low) or {}).get(v_low, {}).items():
            feat_scores[str(tgt)] += int(cnt)

    query_blob = " ".join([req.query or "", *req.task_subjects]).strip().lower()
    tok_scores: Counter[str] = Counter()
    if query_blob:
        for val_dict in feat_map.values():
            for known_val, cnt_dict in val_dict.items():
                if len(known_val) >= 3 and _contains_bounded_term(query_blob, known_val):
                    for tgt, cnt in cnt_dict.items():
                        feat_scores[str(tgt)] += int(cnt)
        for tok in set(_WORD3_RE.findall(query_blob)):
            for tgt, cnt in (tok_map.get(tok) or {}).items():
                tok_scores[str(tgt)] += int(cnt)

    ranked = sorted(
        targets,
        key=lambda t: (
            -feat_scores[t],
            -tok_scores[t],
            int(open_wl.get(t, 0)),
            -int(totals.get(t, 0)),
            t,
        ),
    )
    return ranked[0], ranked[:10]


def _extract_numeric_amount(req: BrainRouteRequest, amount_field: str | None) -> float | None:
    keys = [
        *([amount_field] if amount_field else []),
        "total_amount",
        "amount",
        "approved_amount",
        "order_total",
        "cost_impact",
        "estimated_cost",
        "capex_amount",
        "value",
    ]
    for k in keys:
        if k in req.attributes:
            raw = req.attributes[k]
            if raw is not None and not isinstance(raw, bool):
                try:
                    parsed = float(raw)
                except (TypeError, ValueError):
                    continue
                if math.isfinite(parsed):
                    return parsed
    return None


def _execute_open_approval_map(
    pm: BrainProcessMapRecord,
    req: BrainRouteRequest,
) -> tuple[str | None, list[str]]:
    cfg = pm.model_config_data
    approvers: list[str] = [str(a) for a in (cfg.get("approvers") or ())]
    feat_map: dict[str, dict[str, dict[str, int]]] = dict(cfg.get("approved_by_feature") or {})
    tok_map: dict[str, dict[str, int]] = dict(cfg.get("token_to_approver") or {})
    totals: dict[str, int] = dict(cfg.get("approver_totals") or {})
    amount_tiers: list[dict[str, Any]] = list(cfg.get("amount_tiers") or [])
    policy_gates: list[dict[str, Any]] = list(cfg.get("policy_gate_tiers") or [])
    amount_val = _extract_numeric_amount(req, cfg.get("amount_field"))

    tier_bonus: Counter[str] = Counter()
    if amount_val is not None:
        for gate in policy_gates:
            thresh = float(gate.get("threshold") or 0.0)
            cmp_op = str(gate.get("cmp") or "gt")
            triggered = amount_val >= thresh if cmp_op == "gte" else amount_val > thresh
            if triggered:
                for role in gate.get("required_approver_roles") or ():
                    r_str = str(role)
                    if r_str not in approvers:
                        approvers.append(r_str)
                    tier_bonus[r_str] += 200

        if amount_tiers:
            covering = [t for t in amount_tiers if float(t.get("max_amount") or 0.0) >= amount_val]
            if covering:
                # Lowest ceiling that still covers the requested amount gets top tier bonus
                chosen_tier = min(
                    covering,
                    key=lambda t: (float(t.get("max_amount") or 0.0), str(t.get("approver"))),
                )
                tier_bonus[str(chosen_tier["approver"])] += 100
                for t in covering:
                    if float(t.get("min_amount") or 0.0) <= amount_val:
                        tier_bonus[str(t["approver"])] += 25
            else:
                highest = max(
                    amount_tiers,
                    key=lambda t: (float(t.get("max_amount") or 0.0), str(t.get("approver"))),
                )
                tier_bonus[str(highest["approver"])] += 100

    feat_scores: Counter[str] = Counter()
    for raw_k, raw_v in req.attributes.items():
        if raw_v is None or isinstance(raw_v, (dict, list, bool)):
            continue
        k_low = str(raw_k).strip().lower()
        v_low = str(raw_v).strip().lower()
        for app_id, cnt in (feat_map.get(k_low) or {}).get(v_low, {}).items():
            feat_scores[str(app_id)] += int(cnt)

    query_blob = " ".join([req.query or "", *req.task_subjects]).strip().lower()
    tok_scores: Counter[str] = Counter()
    if query_blob:
        for val_dict in feat_map.values():
            for known_val, cnt_dict in val_dict.items():
                if len(known_val) >= 3 and _contains_bounded_term(query_blob, known_val):
                    for app_id, cnt in cnt_dict.items():
                        feat_scores[str(app_id)] += int(cnt)
        for tok in set(_WORD3_RE.findall(query_blob)):
            for app_id, cnt in (tok_map.get(tok) or {}).items():
                tok_scores[str(app_id)] += int(cnt)

    if not approvers:
        return None, []

    ranked = sorted(
        approvers,
        key=lambda a: (
            -feat_scores[a] * 10 - tier_bonus[a],
            -tok_scores[a],
            -int(totals.get(a, 0)),
            a,
        ),
    )
    return ranked[0], ranked[:10]


def route_from_process_map(
    pool: ConnectionCheckoutPool,
    req: BrainRouteRequest,
    *,
    access_scopes: Sequence[str] = ("org:default",),
) -> BrainRouteResponse:
    """Execute a mined Level-3 operational process map and issue an HMAC `/route` token."""
    t0 = time.perf_counter()
    tid = validate_tenant_slug(req.tenant_id)
    scopes = validate_access_scopes(access_scopes)
    procs = list_process_maps(pool, tid, access_scopes=scopes)
    pm = _resolve_target_process_map(procs, req, tid=tid)
    pid = pm.process_id
    policy_fp = compute_tenant_policy_fingerprint(
        pool,
        tid,
        access_scopes=scopes,
        include_draft=req.include_draft,
    )

    recommended_value: str | None = None
    recorded_stage_out: str | None = None
    inferred_stage_out: str | None = None
    candidates: list[str] = []
    mismatch = False
    log_odds_margin: float | None = None
    caveats = _extract_caveats(pm)
    warnings: list[BrainViolationItem] = []
    rule_tags_out: list[str] = []
    tool_name = "brain_route_open_domain"

    if pid == "proc_sales_pipeline_stages":
        (
            recommended_value,
            recorded_stage_out,
            inferred_stage_out,
            candidates,
            mismatch,
            log_odds_margin,
            warnings,
        ) = _execute_stage_process_map(pool, tid=tid, pm=pm, req=req, scopes=scopes)
        caveats = []
        rule_tags_out = ["stage_activity_alignment"]
        tool_name = "brain_route_stage"
    elif pid == "proc_sales_lead_routing":
        cfg = pm.model_config_data
        region = (req.region or "").strip().upper()
        state_map: dict[str, list[str]] = dict(cfg.get("state_to_territories") or {})
        terr_users: dict[str, list[str]] = dict(cfg.get("territory_users") or {})
        acc_quotes: dict[str, int] = dict(cfg.get("accepted_quotes_by_user") or {})
        open_leads: dict[str, int] = dict(cfg.get("open_leads_by_user") or {})

        tids = state_map.get(region, [])
        cands = sorted({str(u) for t_id in tids for u in terr_users.get(t_id, [])})
        ranked_agents = sorted(
            cands,
            key=lambda u: (-int(acc_quotes.get(u, 0)), int(open_leads.get(u, 0)), u),
        )
        recommended_value = ranked_agents[0] if ranked_agents else None
        candidates = ranked_agents[:10]
        rule_tags_out = ["lead_handoff_routing"]
        tool_name = "brain_route_lead"
    elif pid == "proc_service_case_routing":
        cfg = pm.model_config_data
        matched_issue = req.issue_id.strip() if req.issue_id else None
        matched_prod = req.product_id.strip() if req.product_id else None

        if (matched_issue is None or matched_prod is None) and req.query:
            q_low = req.query.lower()
            q_toks = set(_WORD3_RE.findall(q_low))
            with tenant_transaction(pool, tid, read_only=True, access_scopes=scopes) as (_, cur):
                cur.execute(
                    """
                    SELECT node_type, external_id, display_name, attributes
                      FROM graphlode_brain.nodes
                     WHERE tenant_id = %s
                       AND node_type IN ('Issue', 'Product', 'Case')
                     ORDER BY node_id ASC
                     LIMIT 5000;
                    """,
                    (tid,),
                )
                issues_rows: list[tuple[str, str, str]] = []
                prod_rows: list[tuple[str, str, str]] = []
                case_by_issue: dict[str, str] = defaultdict(str)
                for ntype, ext_id, dname, raw_attrs in cur.fetchall():
                    attrs = dict(raw_attrs or {})
                    desc = str(attrs.get("description") or "")
                    if ntype == "Issue":
                        issues_rows.append((str(ext_id), str(dname), desc))
                    elif ntype == "Product":
                        prod_rows.append((str(ext_id), str(dname), desc))
                    elif ntype == "Case" and attrs.get("issue_id"):
                        case_by_issue[str(attrs["issue_id"])] += f" {dname} {desc}"

            if matched_prod is None and prod_rows:
                for pid_row, pname, _ in sorted(prod_rows, key=lambda x: -len(x[1])):
                    if pname.lower() in q_low:
                        matched_prod = pid_row
                        break
                if matched_prod is None:
                    best_p = 0.0
                    for pid_row, pname, pdesc in prod_rows:
                        ptoks = set(_WORD3_RE.findall(f"{pname} {pdesc}".lower()))
                        sc = len(q_toks & ptoks) / max(1.0, len(ptoks) ** 0.5)
                        if sc > best_p:
                            best_p = sc
                            matched_prod = pid_row

            if matched_issue is None and issues_rows:
                best_i = -1.0
                for iid_row, iname, idesc in issues_rows:
                    if iname.lower() in q_low:
                        matched_issue = iid_row
                        break
                    itoks = set(_WORD3_RE.findall(f"{iname} {idesc}".lower()))
                    ctoks = set(_WORD3_RE.findall(case_by_issue.get(iid_row, "").lower()))
                    sc = 2.0 * len(q_toks & itoks) / max(1.0, len(itoks) ** 0.5) + (
                        len(q_toks & ctoks) / max(1.0, len(ctoks) ** 0.5)
                    )
                    if sc > best_i:
                        best_i = sc
                        matched_issue = iid_row

        agents: list[str] = [str(a) for a in (cfg.get("agents") or ())]
        c_iss: dict[str, int] = dict(
            (cfg.get("closed_by_issue") or {}).get(matched_issue or "", {})
        )
        c_prod: dict[str, int] = dict(
            (cfg.get("closed_by_product") or {}).get(matched_prod or "", {})
        )
        open_wl: dict[str, int] = dict(cfg.get("open_workload") or {})
        ranked_case = sorted(
            agents,
            key=lambda a: (
                -int(c_iss.get(a, 0)),
                -int(c_prod.get(a, 0)),
                int(open_wl.get(a, 0)),
                a,
            ),
        )
        recommended_value = ranked_case[0] if ranked_case else None
        candidates = ranked_case[:10]
        caveats = []
        rule_tags_out = ["case_handoff_routing"]
        tool_name = "brain_route_case"
    elif pm.process_type == "STAGE_WORKFLOW":
        (
            recommended_value,
            recorded_stage_out,
            inferred_stage_out,
            candidates,
            mismatch,
            log_odds_margin,
            warnings,
        ) = _execute_stage_process_map(pool, tid=tid, pm=pm, req=req, scopes=scopes)
        rule_tags_out = ["stage_activity_alignment"]
        tool_name = "brain_route_stage"
    elif pm.process_type == "HANDOFF_ROUTING":
        recommended_value, candidates = _execute_open_handoff_map(pm, req)
        rule_tags_out = ["open_domain_handoff_routing"]
        tool_name = "brain_route_handoff"
    else:
        recommended_value, candidates = _execute_open_approval_map(pm, req)
        rule_tags_out = ["open_domain_approval_routing"]
        tool_name = "brain_route_approval"

    effective_target = (
        recommended_value.strip()
        if (recommended_value is not None and recommended_value.strip())
        else ((req.recorded_stage or "").strip() or "UNROUTED")
    )
    effective_subject_ref = (
        req.subject_ref
        or (
            str(req.attributes["node_id"]).strip()
            if req.attributes.get("node_id") is not None
            else ""
        )
        or (
            str(req.attributes["external_id"]).strip()
            if req.attributes.get("external_id") is not None
            else ""
        )
    )
    route_token, route_token_expires_at = issue_route_token(
        tenant_id=tid,
        route_kind=req.route_kind,
        process_id=pid,
        recommended_target=effective_target,
        subject_ref=effective_subject_ref,
        policy_fingerprint_sha256=policy_fp,
    )

    trace = BrainTraceTags(
        rule_tags=rule_tags_out,
        violation_codes=[w.violation_code for w in warnings],
        sop_levels=classify_sop_levels(
            rule_tags=["stage_activity_alignment"] if pm.process_type == "STAGE_WORKFLOW" else [],
            process_id=pid,
        ),
        process_id=pid,
        policy_fingerprint_sha256=policy_fp,
        tool_name=tool_name,
    )
    return BrainRouteResponse(
        tenant_id=tid,
        route_kind=req.route_kind,
        process_id=pid,
        recommended_value=recommended_value,
        recorded_stage=recorded_stage_out,
        inferred_stage=inferred_stage_out,
        candidates=candidates,
        mismatch=mismatch,
        log_odds_margin=log_odds_margin,
        caveats=caveats,
        workflow_warnings=warnings,
        trace_tags=trace,
        route_token=route_token,
        route_token_expires_at=route_token_expires_at,
        latency_ms=round((time.perf_counter() - t0) * 1000.0, 3),
    )


def find_unstructured_waiver_evidence(
    pool: ConnectionCheckoutPool,
    tenant_id: str,
    *,
    entity_node_id: str | None,
    access_scopes: Sequence[str] = ("org:default",),
    limit: int = 10,
) -> list[BrainWaiverEvidenceCandidate]:
    """Surface Tier-2 unstructured email/call/waiver excerpts linked to an entity or its parent."""
    if not entity_node_id or not entity_node_id.strip():
        return []
    tid = validate_tenant_slug(tenant_id)
    scopes = validate_access_scopes(access_scopes)
    target_nid = entity_node_id.strip()

    with tenant_transaction(pool, tid, read_only=True, access_scopes=scopes) as (_, cur):
        cur.execute(
            """
            SELECT dst_node_id
              FROM graphlode_brain.edges
             WHERE tenant_id = %s
               AND src_node_id = %s
               AND edge_type IN ('FOR_OPPORTUNITY', 'WORK_EVENT_FOR_AGREEMENT', 'UNDER_AGREEMENT')
             LIMIT 16;
            """,
            (tid, target_nid),
        )
        linked_nodes = [target_nid, *[str(r[0]) for r in cur.fetchall()]]

        cur.execute(
            """
            SELECT title
              FROM graphlode_brain.evidence_docs
             WHERE tenant_id = %s
               AND doc_type = 'KnowledgeDoc'
               AND lower(title) LIKE 'competitor:%%'
             LIMIT 32;
            """,
            (tid,),
        )
        competitors = [
            str(r[0]).split(":", 1)[1].strip() for r in cur.fetchall() if ":" in str(r[0])
        ]

        cur.execute(
            """
            SELECT evidence_id, doc_type, external_id, title, body_text, metadata, doc_ts
              FROM graphlode_brain.evidence_docs
             WHERE tenant_id = %s
               AND linked_node_id = ANY(%s::TEXT[])
               AND doc_type IN (
                   'EmailMessage', 'Email', 'VoiceCallTranscript', 'WaiverNote', 'ChatterNote'
               )
             ORDER BY doc_ts DESC NULLS LAST, evidence_id ASC
             LIMIT 100;
            """,
            (tid, linked_nodes),
        )
        rows = cur.fetchall()

    comp_low = [(c, c.lower()) for c in competitors if c]
    hits: list[BrainWaiverEvidenceCandidate] = []
    for ev_id, dtype, ext_id, title, body, raw_meta, doc_ts in rows:
        text = f"{title or ''}\n{body or ''}"
        low = text.lower()
        matched_terms: list[str] = [orig for orig, cl in comp_low if cl in low]
        m_phrase = _WAIVER_PHRASES_RE.search(text)
        if m_phrase:
            matched_terms.append(m_phrase.group(0))
        has_price_ctx = any(
            w in low for w in ("discount", "quote", "price", "pricing", "offer", "waiver", "cap")
        )
        if not (m_phrase or (matched_terms and has_price_ctx)):
            continue
        span_start = m_phrase.start() if m_phrase else 0
        lo = max(0, span_start - 90)
        hi = min(len(text), span_start + 210)
        safe_excerpt = html.escape(text[lo:hi].replace("\n", " ").strip(), quote=True)
        meta = dict(raw_meta or {})
        hits.append(
            BrainWaiverEvidenceCandidate(
                evidence_id=str(ev_id),
                doc_type=str(dtype),
                external_id=str(ext_id),
                title=html.escape(str(title or ""), quote=True),
                matched_terms=list(dict.fromkeys(matched_terms)),
                excerpt=safe_excerpt,
                author_is_internal_staff=bool(meta.get("author_is_internal_staff") is True),
                doc_ts=doc_ts.isoformat() if doc_ts is not None else None,
            )
        )
        if len(hits) >= max(1, min(limit, 25)):
            break
    return hits


def recommend_brain_action(
    pool: ConnectionCheckoutPool,
    req: BrainRecommendRequest,
    *,
    access_scopes: Sequence[str] = ("org:default",),
    vllm_client: VllmInferenceClient | None = None,
    trajectory_sink: TrajectorySink | None = None,
) -> BrainRecommendResponse:
    """Governed Company Brain recommendation loop (zero `<think>` leaks + SAVEPOINT + trace)."""
    t0 = time.perf_counter()
    tid = validate_tenant_slug(req.tenant_id)
    scopes = validate_access_scopes(access_scopes)
    ep_id = req.episode_id or f"brain_{uuid4().hex[:14]}"

    # 1. Retrieve role-scoped Tier-2 evidence (fail-closed on is_internal_only)
    ev_resp = retrieve_evidence_docs(
        pool,
        BrainRetrieveRequest(
            tenant_id=tid,
            query=req.query,
            requester_role=req.requester_role,
            limit=5,
        ),
        access_scopes=scopes,
    )
    evidence_hits: list[BrainEvidenceHit] = ev_resp.hits

    # 2. Verify proposed payload against PostgreSQL 17 closed-AST SAVEPOINT rules
    verify_req = BrainVerifyRequest(
        tenant_id=tid,
        payload=req.proposed_payload,
        waiver_evidence_id=req.waiver_evidence_id,
        rule_tags=req.rule_tags,
        include_draft=req.include_draft,
        episode_id=ep_id,
        attempt_index=req.attempt_index,
        user_query=req.query,
    )
    verify_resp = verify_payload_savepoint(pool, verify_req, access_scopes=scopes)

    # 3. Surface unstructured Tier-2 waiver candidates if entity_node_id provided
    entity_nid = req.entity_node_id or (
        str(req.proposed_payload.get("node_id")) if req.proposed_payload.get("node_id") else None
    )
    waiver_cands = find_unstructured_waiver_evidence(
        pool, tid, entity_node_id=entity_nid, access_scopes=scopes
    )

    # 4. Synthesize decoupled worker recommendation (optional vLLM with fail-closed <think> strip)
    used_llm = False
    rationale = ""
    if verify_resp.allowed:
        deterministic_summary = (
            f"APPROVED BY SAVEPOINT ({verify_resp.latency_ms:.2f} ms): "
            f"Proposed action satisfies all active Company Brain policies "
            f"(fingerprint {verify_resp.policy_fingerprint_sha256[:12]})."
        )
    else:
        v_summary = "; ".join(
            f"{v.violation_code} ({v.rule_tag})" for v in verify_resp.violations[:5]
        )
        waiver_note = (
            f" Found {len(waiver_cands)} linked Tier-2 exception excerpt(s) for human review."
            if waiver_cands
            else ""
        )
        deterministic_summary = (
            f"BLOCKED BY SAVEPOINT ({verify_resp.latency_ms:.2f} ms): {v_summary}.{waiver_note}"
        )

    recommendation_text = deterministic_summary
    if vllm_client is not None:
        approved_rules = [
            r
            for r in list_mined_rules(pool, tid, access_scopes=scopes)
            if r.status == "CUSTOMER_APPROVED" or (req.include_draft and r.status == "DRAFT")
        ]
        rules_ctx = "\n".join(f"- [{r.rule_tag}] {r.plain_english}" for r in approved_rules[:12])
        ev_ctx = "\n".join(f"- {h.title}: {h.excerpt[:200]}" for h in evidence_hits[:3])
        try:
            decoupled = vllm_client.chat_text(
                system_prompt=(
                    "You are a sovereign enterprise Company Brain advisor. Summarize the verified "
                    "PostgreSQL SAVEPOINT outcome concisely for the employee. Never override a "
                    "SAVEPOINT BLOCK."
                ),
                user_prompt=(
                    f"Request: {req.query}\n"
                    f"Deterministic SAVEPOINT Verdict: {deterministic_summary}\n"
                    f"Active Rules:\n{rules_ctx}\n"
                    f"Evidence:\n{ev_ctx}"
                ),
                max_tokens=320,
                temperature=0.0,
            )
            cleaned = strip_thinking_for_user(decoupled.content).strip()
            rationale = decoupled.reasoning_trace or ""
            if cleaned:
                recommendation_text = cleaned
                used_llm = True
        except VllmTransportError:
            recommendation_text = deterministic_summary

    # Always enforce fail-closed strip_thinking_for_user even on deterministic/fallback text
    recommendation_text = strip_thinking_for_user(recommendation_text)

    trace_tags = build_verify_trace_tags(
        verify_req, verify_resp, tool_name="brain_verify_and_commit"
    )
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)

    if req.record_trace and trajectory_sink is not None:
        record_brain_trajectory(
            trajectory_sink,
            tenant_id=tid,
            episode_id=ep_id,
            attempt_index=req.attempt_index,
            passed=verify_resp.allowed,
            action_payload=req.proposed_payload,
            trace_tags=trace_tags,
            latency_ms=latency_ms,
            rationale=rationale or deterministic_summary,
            verdict_summary=recommendation_text,
            remediation_hint=None if verify_resp.allowed else deterministic_summary,
            committed=False,
        )

    return BrainRecommendResponse(
        tenant_id=tid,
        episode_id=ep_id,
        attempt_index=req.attempt_index,
        allowed=verify_resp.allowed,
        recommendation_text=recommendation_text,
        violations=verify_resp.violations,
        warnings=verify_resp.warnings,
        evidence_hits=evidence_hits,
        waiver_candidates=waiver_cands,
        policy_fingerprint_sha256=verify_resp.policy_fingerprint_sha256,
        trace_tags=trace_tags,
        used_llm=used_llm,
        latency_ms=latency_ms,
    )
