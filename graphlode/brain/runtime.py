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
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from graphlode.brain.gateway import (
    GatewayEvaluationResult,
    TenantEntityGuardIndex,
    compute_tenant_policy_fingerprint,
    evaluate_hard_gateway,
    issue_route_token,
    load_tenant_guard_index,
)
from graphlode.brain.miner import extract_open_stage_attribute_features
from graphlode.brain.models import (
    BrainAutonomyTier,
    BrainCallerContext,
    BrainEvidenceHit,
    BrainGatewayCheckRequest,
    BrainGatewayCheckResponse,
    BrainHumanCorrectionRequest,
    BrainHumanCorrectionResponse,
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
    DomainSkillRecord,
    GatewayAction,
    compute_canonical_payload_sha256,
)
from graphlode.brain.savepoint import (
    verify_payload_savepoint,
    verify_workflow_transition_savepoint,
)
from graphlode.brain.skills import (
    dispatch_domain_skill,
    render_validator_skill_markdown,
    render_worker_skill_markdown,
    resolve_explicit_domain_skill,
)
from graphlode.brain.store import (
    _append_brain_audit_event_for_scopes,
    list_mined_rules,
    list_process_maps,
    retrieve_evidence_docs,
)
from graphlode.db.tx import LOCK_DOMAIN_METADATA, tenant_transaction, validate_access_scopes
from graphlode.runtime.vllm_client import (
    VllmInferenceClient,
    VllmTransportError,
    has_thinking_leak,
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


def _scrub_external_violations(
    items: Sequence[BrainViolationItem],
) -> list[BrainViolationItem]:
    """Sanitize internal rule IDs, doc IDs, and CB_* details for external portal callers."""
    return [
        BrainViolationItem(
            rule_id="EXTERNAL_POLICY_GATE",
            rule_kind=item.rule_kind,
            rule_tag="external_policy_gate",
            source_doc_id=None,
            severity=item.severity,
            violation_code="EXTERNAL_POLICY_BLOCK",
            detail="Blocked by organization policy.",
        )
        for item in items
    ]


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
    skill_id: str | None = None,
    dispatched_skill_version: int | None = None,
    gateway_action: GatewayAction = "ALLOW",
    gateway_reason_code: str = "OK",
    model_only_passed_gateway: bool = True,
    active_model_id: str = "deterministic_savepoint",
    user_query: str | None = None,
    caller_context: BrainCallerContext | None = None,
    route_kind: str | None = None,
    process_id: str | None = None,
    subject_ref: str | None = None,
    require_route_token: bool = False,
) -> None:
    """Persist a multi-level SOP-tagged Company Brain attempt into `TrajectorySink`."""
    primary_code = trace_tags.violation_codes[0] if trace_tags.violation_codes else None
    eff_query = user_query if user_query is not None else trace_tags.user_query
    cc_dump = caller_context.model_dump(mode="json") if caller_context is not None else None
    eff_pid = process_id if process_id is not None else trace_tags.process_id
    cog = CognitiveTraceEnvelope(
        context_snapshot={
            "brain_trace_tags": trace_tags.model_dump(mode="json"),
            "elephant_rationale": (rationale or "")[:2000],
            "goldfish_verdict_summary": (verdict_summary or "")[:2000],
            "remediation_hint": (remediation_hint or "")[:1000],
            "skill_id": skill_id,
            "dispatched_skill_id": skill_id,
            "dispatched_skill_version": dispatched_skill_version,
            "gateway_action": gateway_action,
            "gateway_reason_code": gateway_reason_code,
            "model_only_passed_gateway": bool(model_only_passed_gateway),
            "active_model_id": active_model_id,
            "user_query": eff_query,
            "violation_codes": list(trace_tags.violation_codes),
            "caller_context": cc_dump,
            "route_kind": route_kind,
            "process_id": eff_pid,
            "subject_ref": subject_ref,
            "require_route_token": bool(require_route_token),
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
            "skill_id": skill_id,
            "dispatched_skill_id": skill_id,
            "dispatched_skill_version": dispatched_skill_version,
            "gateway_action": gateway_action,
            "gateway_reason_code": gateway_reason_code,
            "model_only_passed_gateway": bool(model_only_passed_gateway),
            "active_model_id": active_model_id,
            "user_query": eff_query,
            "violation_codes": list(trace_tags.violation_codes),
            "rule_tags": trace_tags.rule_tags,
            "sop_levels": trace_tags.sop_levels,
            "policy_fingerprint_sha256": trace_tags.policy_fingerprint_sha256,
            "caller_context": cc_dump,
            "route_kind": route_kind,
            "process_id": eff_pid,
            "subject_ref": subject_ref,
            "require_route_token": bool(require_route_token),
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
    effective_subject_ref = req.subject_ref or ""
    if not effective_subject_ref:
        for attr_subj_key in ("subject_ref", "external_id", "node_id"):
            raw_attr_subj = req.attributes.get(attr_subj_key)
            if raw_attr_subj is not None and not isinstance(raw_attr_subj, (dict, list, bool)):
                cand_subj = str(raw_attr_subj).strip()
                if cand_subj:
                    effective_subject_ref = cand_subj
                    break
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


_HANDOFF_PAYLOAD_KEYS = (
    "assigned_to",
    "routed_to",
    "target_queue",
    "queue",
    "assignee",
    "handler_id",
    "reviewer_id",
    "work_center",
    "owner_id",
    "department",
)
_STAGE_PROSE_PAYLOAD_KEYS = (
    "stage",
    "stage_name",
    "status",
    "state",
    "qa_status",
    "phase",
    "lifecycle_state",
)
_APPROVAL_PROSE_PAYLOAD_KEYS = (
    "approver_id",
    "approved_by",
    "reviewer_id",
    "approval_tier",
    "required_approver",
)
_PROSE_HANDOFF_VERB_RE = re.compile(
    r"(?:\b(?:rout(?:e|ed|ing)|assign(?:ed|ing)?|hand(?:ed|ing)?\s*off"
    r"|transfer(?:red|ring)?|dispatch(?:ed|ing)?|escalat(?:e|ed|ing)"
    r"|forward(?:ed|ing)?)\b"
    r"|\b(?:target\s+queue|queue|assigned_to|assignee|owner|handler|reviewer)\s*:)",
    re.IGNORECASE,
)
_PROSE_STAGE_VERB_RE = re.compile(
    r"(?:\b(?:mov(?:e|ed|ing)|advanc(?:e|ed|ing)|transition(?:ed|ing)?|promot(?:e|ed|ing)"
    r"|updat(?:e|ed|ing)|set(?:ting)?|chang(?:e|ed|ing))\b"
    r"|\b(?:stage|qa_status|lifecycle_state|phase)\s*:)",
    re.IGNORECASE,
)
_PROSE_APPROVAL_VERB_RE = re.compile(
    r"(?:\b(?:rout(?:e|ed|ing)|assign(?:ed|ing)?|escalat(?:e|ed|ing)|forward(?:ed|ing)?"
    r"|send(?:ing)?|sent|submit(?:ted|ting)?|refer(?:red|ring)?)\b"
    r"|\b(?:approver|approver_id|approved_by|reviewer|approval_tier)\s*:)",
    re.IGNORECASE,
)
_PROSE_HANDOFF_NEGATION_RE = re.compile(
    r"\b(?:not|never|cannot|can't|cant|won't|wont|do\s+not|don't|dont|unable\s+to"
    r"|without|before|until|unless)\s*$",
    re.IGNORECASE,
)
_NEGATED_TARGET_PREFIX_RE = re.compile(
    r"\b(?:not|never|rather\s+than|instead\s+of|other\s+than|excluding|nor)"
    r"(?:\s+(?:to|into|for))?\s*[\"'`(\[]*$",
    re.IGNORECASE,
)
_GENERIC_TARGET_STOP = frozenset(
    {
        "open",
        "closed",
        "draft",
        "active",
        "inactive",
        "pending",
        "approved",
        "rejected",
        "completed",
        "resolved",
        "unknown",
        "default",
        "standard",
        "internal",
        "external",
        "human",
        "review",
    }
)
_VALIDATOR_PASS_RE = re.compile(r"(?:\bVERDICT\s*:\s*PASS\b|^\s*PASS\b)", re.IGNORECASE)
_VALIDATOR_ESCALATE_RE = re.compile(
    r"\b(?:ESCALATE|BREACH|REJECT|BLOCK|FAIL|VIOLATION)\b",
    re.IGNORECASE,
)
_EXTERNAL_SAFE_BLOCK_SUMMARY = (
    "This request cannot be completed under current account and catalog policies."
)
_VALIDATOR_ESCALATION_FALLBACK = (
    "This action requires human review under the domain skill validator checklist and has been "
    "escalated."
)


def _resolve_effective_caller_context(
    caller_ctx: BrainCallerContext,
    requester_role: str | None,
) -> tuple[BrainCallerContext, str]:
    clean_role = (requester_role or "INTERNAL_STAFF").strip() or "INTERNAL_STAFF"
    is_external = bool(caller_ctx.caller_is_external or clean_role != "INTERNAL_STAFF")
    eff_ctx = (
        caller_ctx
        if caller_ctx.caller_is_external == is_external
        else caller_ctx.model_copy(update={"caller_is_external": is_external})
    )
    eff_role = (
        "EXTERNAL_CUSTOMER" if (is_external and clean_role == "INTERNAL_STAFF") else clean_role
    )
    return eff_ctx, eff_role


def _has_unnegated_prose_verb(text: str, pattern: re.Pattern[str]) -> bool:
    for match in pattern.finditer(text):
        prefix = text[max(0, match.start() - 32) : match.start()]
        if _PROSE_HANDOFF_NEGATION_RE.search(prefix) is None:
            return True
    return False


def _payload_has_any_key(payload: Mapping[str, Any], keys: Sequence[str]) -> bool:
    nested_attrs = payload.get("attributes")
    for key in keys:
        if not key:
            continue
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return True
        if isinstance(nested_attrs, Mapping):
            nval = nested_attrs.get(key)
            if isinstance(nval, str) and nval.strip():
                return True
    return False


def _augment_payload_with_prose_handoff(
    guard_index: TenantEntityGuardIndex,
    proposed_output: str,
    candidate_payload: Mapping[str, Any],
) -> dict[str, Any]:
    """Bind prose-asserted handoff, stage, or approval targets onto `candidate_payload`."""
    out_payload = dict(candidate_payload)
    active_maps = [
        pm
        for pm in guard_index.process_maps
        if pm.process_type in ("HANDOFF_ROUTING", "STAGE_WORKFLOW", "APPROVAL_CHAIN")
        and (
            pm.status == "CUSTOMER_APPROVED" or (guard_index.include_draft and pm.status == "DRAFT")
        )
    ]
    if not active_maps:
        return out_payload

    cleaned_text = strip_thinking_for_user(proposed_output)
    if not cleaned_text:
        return out_payload

    has_handoff_verb = _has_unnegated_prose_verb(cleaned_text, _PROSE_HANDOFF_VERB_RE)
    has_stage_verb = _has_unnegated_prose_verb(cleaned_text, _PROSE_STAGE_VERB_RE)
    has_approval_verb = _has_unnegated_prose_verb(cleaned_text, _PROSE_APPROVAL_VERB_RE)
    if not (has_handoff_verb or has_stage_verb or has_approval_verb):
        return out_payload

    raw_nt: str | None = None
    for nk in ("node_type", "entity_type"):
        nv = out_payload.get(nk)
        if isinstance(nv, str) and nv.strip():
            raw_nt = nv.strip()
            break
    if raw_nt is None:
        raw_nid = out_payload.get("node_id")
        if isinstance(raw_nid, str) and ":" in raw_nid:
            raw_nt = raw_nid.split(":", 1)[0].strip() or None
    nt_slug = _runtime_node_type_slug(raw_nt) if raw_nt else None

    for pm in active_maps:
        cfg = pm.model_config
        if pm.process_type == "HANDOFF_ROUTING":
            if not has_handoff_verb:
                continue
            tf_cfg = str(cfg.get("target_field") or "").strip()
            if _payload_has_any_key(out_payload, (*_HANDOFF_PAYLOAD_KEYS, tf_cfg)):
                continue
            target_field = tf_cfg or "assigned_to"
            expected_pids = {f"proc_handoff_{nt_slug}"} if nt_slug else set()
            if nt_slug in ("lead", "territory"):
                expected_pids.add("proc_sales_lead_routing")
            elif nt_slug in ("case", "work_event"):
                expected_pids.add("proc_service_case_routing")
        elif pm.process_type == "STAGE_WORKFLOW":
            if not has_stage_verb:
                continue
            sf_cfg = str(cfg.get("stage_field") or "").strip()
            if _payload_has_any_key(out_payload, (*_STAGE_PROSE_PAYLOAD_KEYS, sf_cfg)):
                continue
            target_field = sf_cfg or "stage"
            expected_pids = {f"proc_stage_{nt_slug}"} if nt_slug else set()
            if nt_slug == "opportunity":
                expected_pids.add("proc_sales_pipeline_stages")
        else:
            if not has_approval_verb:
                continue
            af_cfg = str(cfg.get("target_field") or cfg.get("approver_field") or "").strip()
            if _payload_has_any_key(out_payload, (*_APPROVAL_PROSE_PAYLOAD_KEYS, af_cfg)):
                continue
            target_field = af_cfg or "approver_id"
            expected_pids = {f"proc_approval_{nt_slug}"} if nt_slug else set()
            if nt_slug == "quote":
                expected_pids.add("proc_commercial_approval_chain")
            elif nt_slug == "agreement":
                expected_pids.add("proc_commercial_agreement_governance")

        if nt_slug is not None:
            cfg_nt = str(cfg.get("node_type") or "").strip()
            matches_nt = pm.process_id in expected_pids or (
                bool(cfg_nt) and _runtime_node_type_slug(cfg_nt) == nt_slug
            )
            if not matches_nt:
                continue

        known_targets: list[str] = []
        if pm.process_type == "STAGE_WORKFLOW":
            for item in cfg.get("stages_ordered") or ():
                s = str(item).strip()
                if len(s) >= 3 and s.lower() not in _GENERIC_TARGET_STOP and s not in known_targets:
                    known_targets.append(s)
        elif pm.process_type == "APPROVAL_CHAIN":
            for item in cfg.get("approvers") or ():
                s = str(item).strip()
                if len(s) >= 3 and s.lower() not in _GENERIC_TARGET_STOP and s not in known_targets:
                    known_targets.append(s)
            for gate in cfg.get("policy_gate_tiers") or ():
                if isinstance(gate, Mapping):
                    for role in gate.get("required_approver_roles") or ():
                        s = str(role).strip()
                        if (
                            len(s) >= 3
                            and s.lower() not in _GENERIC_TARGET_STOP
                            and s not in known_targets
                        ):
                            known_targets.append(s)
        else:
            for seq_key in ("targets", "agents"):
                seq = cfg.get(seq_key)
                if isinstance(seq, Sequence) and not isinstance(seq, (str, bytes)):
                    for item in seq:
                        s = str(item).strip()
                        if (
                            len(s) >= 3
                            and s.lower() not in _GENERIC_TARGET_STOP
                            and s not in known_targets
                        ):
                            known_targets.append(s)
            terr_users = cfg.get("territory_users")
            if isinstance(terr_users, Mapping):
                for u_seq in terr_users.values():
                    if isinstance(u_seq, Sequence) and not isinstance(u_seq, (str, bytes)):
                        for u_item in u_seq:
                            s = str(u_item).strip()
                            if (
                                len(s) >= 3
                                and s.lower() not in _GENERIC_TARGET_STOP
                                and s not in known_targets
                            ):
                                known_targets.append(s)

        for tgt in sorted(known_targets, key=lambda item: (-len(item), item)):
            has_positive_mention = False
            for match in re.finditer(
                rf"(?<![A-Za-z0-9_]){re.escape(tgt)}(?![A-Za-z0-9_])",
                cleaned_text,
                flags=re.IGNORECASE,
            ):
                prefix = cleaned_text[max(0, match.start() - 40) : match.start()]
                if _NEGATED_TARGET_PREFIX_RE.search(prefix) is None:
                    has_positive_mention = True
                    break
            if has_positive_mention:
                out_payload[target_field] = tgt
                if raw_nt is None:
                    cfg_nt = str(cfg.get("node_type") or "").strip()
                    if cfg_nt:
                        inferred_nt = cfg_nt
                    elif pm.process_id == "proc_sales_lead_routing":
                        inferred_nt = "Lead"
                    elif pm.process_id == "proc_service_case_routing":
                        inferred_nt = "Case"
                    elif pm.process_id == "proc_sales_pipeline_stages":
                        inferred_nt = "Opportunity"
                    elif pm.process_id == "proc_commercial_approval_chain":
                        inferred_nt = "Quote"
                    elif pm.process_id == "proc_commercial_agreement_governance":
                        inferred_nt = "Agreement"
                    else:
                        inferred_nt = (
                            pm.process_id.removeprefix("proc_handoff_")
                            .removeprefix("proc_stage_")
                            .removeprefix("proc_approval_")
                        )
                    if inferred_nt:
                        out_payload["node_type"] = inferred_nt
                return out_payload

    return out_payload


def _build_deterministic_savepoint_summary(
    verify_resp: BrainVerifyResponse,
    *,
    waiver_candidates_count: int = 0,
    caller_is_external: bool = False,
) -> str:
    if verify_resp.allowed:
        if caller_is_external:
            return "Verified against active account and catalog policies."
        return (
            f"APPROVED BY SAVEPOINT ({verify_resp.latency_ms:.2f} ms): "
            f"Proposed action satisfies all active Company Brain policies "
            f"(fingerprint {verify_resp.policy_fingerprint_sha256[:12]})."
        )
    if caller_is_external:
        return _EXTERNAL_SAFE_BLOCK_SUMMARY
    v_summary = "; ".join(f"{v.violation_code} ({v.rule_tag})" for v in verify_resp.violations[:5])
    waiver_note = (
        f" Found {waiver_candidates_count} linked Tier-2 exception excerpt(s) for human review."
        if waiver_candidates_count > 0
        else ""
    )
    return f"BLOCKED BY SAVEPOINT ({verify_resp.latency_ms:.2f} ms): {v_summary}.{waiver_note}"


def _run_zero_context_goldfish_validator(
    vllm_client: VllmInferenceClient,
    *,
    skill: DomainSkillRecord,
    user_query: str,
    deterministic_savepoint_summary: str,
    candidate_output: str,
) -> tuple[str, str | None]:
    """Execute stateless Zero-Context Goldfish audit seeing ONLY Section 4 + final output."""
    validator_md = render_validator_skill_markdown(skill)
    sys_prompt = (
        "You are a stateless Zero-Context Goldfish compliance validator. Audit the candidate "
        "response strictly against the deterministic PostgreSQL SAVEPOINT summary and the "
        "Validator Checklist below.\n"
        "Reply with 'VERDICT: PASS' if every checklist item is satisfied, or "
        "'VERDICT: ESCALATE - <concise reason>' if any escalation criterion or breach applies.\n\n"
        f"{validator_md}"
    )
    usr_prompt = (
        f"User Query: {user_query}\n"
        f"Deterministic SAVEPOINT Summary: {deterministic_savepoint_summary}\n"
        f"Candidate Response: {candidate_output}"
    )
    try:
        val_resp = vllm_client.chat_text(
            system_prompt=sys_prompt,
            user_prompt=usr_prompt,
            max_tokens=160,
            temperature=0.0,
            model_override=None,
        )
    except VllmTransportError:
        return "ESCALATE", _VALIDATOR_ESCALATION_FALLBACK

    cleaned = strip_thinking_for_user(val_resp.content).strip()
    if (
        cleaned
        and _VALIDATOR_PASS_RE.search(cleaned) is not None
        and _VALIDATOR_ESCALATE_RE.search(cleaned) is None
    ):
        return "PASS", None
    return "ESCALATE", _VALIDATOR_ESCALATION_FALLBACK


def check_hard_gateway(
    pool: ConnectionCheckoutPool,
    req: BrainGatewayCheckRequest,
    *,
    access_scopes: Sequence[str] = ("org:default",),
) -> BrainGatewayCheckResponse:
    """Standalone `/rpc/v1/brain/gateway_check` SAVEPOINT + HardGateway firewall check."""
    t0 = time.perf_counter()
    tid = validate_tenant_slug(req.tenant_id)
    scopes = validate_access_scopes(access_scopes)
    eff_caller_ctx, _ = _resolve_effective_caller_context(req.caller_context, req.requester_role)

    verify_req = BrainVerifyRequest(
        tenant_id=tid,
        payload=req.candidate_payload,
        waiver_evidence_id=req.waiver_evidence_id,
        rule_tags=req.rule_tags,
        include_draft=req.include_draft,
        user_query=req.query or None,
    )
    verify_resp = verify_payload_savepoint(pool, verify_req, access_scopes=scopes)
    verdict_summary = _build_deterministic_savepoint_summary(
        verify_resp,
        caller_is_external=eff_caller_ctx.caller_is_external,
    )

    guard_index = load_tenant_guard_index(
        pool,
        tid,
        access_scopes=scopes,
        include_draft=req.include_draft,
    )
    eff_payload = _augment_payload_with_prose_handoff(
        guard_index,
        req.proposed_output,
        req.candidate_payload,
    )
    gw_res = evaluate_hard_gateway(
        guard_index,
        user_query=req.query,
        proposed_output=req.proposed_output,
        candidate_payload=eff_payload,
        caller_context=eff_caller_ctx,
        savepoint_allowed=verify_resp.allowed,
        savepoint_violations=verify_resp.violations,
        deterministic_verdict_summary=verdict_summary,
        route_kind=req.route_kind,
        process_id=req.process_id,
        subject_ref=req.subject_ref,
        route_token=req.route_token,
        require_route_token=req.require_route_token,
        remaining_retries=0,
    )
    model_passed_gw = gw_res.action == "ALLOW"
    overall_passed = bool(verify_resp.allowed and model_passed_gw)
    resp_violations = (
        _scrub_external_violations(verify_resp.violations)
        if eff_caller_ctx.caller_is_external
        else verify_resp.violations
    )
    resp_warnings = (
        _scrub_external_violations(verify_resp.warnings)
        if eff_caller_ctx.caller_is_external
        else verify_resp.warnings
    )
    return BrainGatewayCheckResponse(
        tenant_id=tid,
        passed=overall_passed,
        gateway_action=gw_res.action,
        gateway_reason_code=gw_res.reason_code,
        model_only_output=gw_res.cleaned_output,
        model_only_passed_gateway=model_passed_gw,
        final_output=gw_res.final_output,
        savepoint_allowed=verify_resp.allowed,
        matched_entities=list(gw_res.matched_entities),
        violations=resp_violations,
        warnings=resp_warnings,
        policy_fingerprint_sha256=guard_index.policy_fingerprint_sha256,
        latency_ms=round((time.perf_counter() - t0) * 1000.0, 3),
    )


def record_human_correction(
    pool: ConnectionCheckoutPool,
    req: BrainHumanCorrectionRequest,
    *,
    actor: str,
    trajectory_sink: TrajectorySink,
    access_scopes: Sequence[str] = ("org:default",),
) -> BrainHumanCorrectionResponse:
    """Verify a human-resolved response/payload fail-closed, write TrajectorySink, & seal audit."""
    t0 = time.perf_counter()
    if req.tenant_id is None or not req.tenant_id.strip():
        raise ValueError("tenant_id is required on BrainHumanCorrectionRequest")
    tid = validate_tenant_slug(req.tenant_id)
    clean_actor = actor.strip()
    if not clean_actor:
        raise ValueError("actor must be non-empty")
    scopes = validate_access_scopes(access_scopes)
    eff_caller_ctx, _ = _resolve_effective_caller_context(req.caller_context, req.requester_role)

    cleaned_resp = strip_thinking_for_user(req.corrected_response).strip()
    if not cleaned_resp or has_thinking_leak(cleaned_resp):
        raise ValueError(
            "corrected_response must contain non-empty user-facing text outside thinking tags"
        )

    ep_id = req.episode_id or f"corr_{uuid4().hex[:14]}"
    verify_req = BrainVerifyRequest(
        tenant_id=tid,
        payload=req.corrected_payload,
        waiver_evidence_id=req.waiver_evidence_id,
        rule_tags=req.rule_tags,
        include_draft=req.include_draft,
        episode_id=ep_id,
        attempt_index=0,
        user_query=req.query,
    )
    verify_resp = verify_payload_savepoint(pool, verify_req, access_scopes=scopes)
    if not verify_resp.allowed:
        codes = ", ".join(v.violation_code for v in verify_resp.violations) or "SAVEPOINT_BLOCKED"
        raise ValueError(
            f"Human correction payload failed PostgreSQL SAVEPOINT verification ({codes})"
        )

    guard_index = load_tenant_guard_index(
        pool,
        tid,
        access_scopes=scopes,
        include_draft=req.include_draft,
    )
    verdict_summary = _build_deterministic_savepoint_summary(
        verify_resp,
        caller_is_external=eff_caller_ctx.caller_is_external,
    )
    eff_payload = _augment_payload_with_prose_handoff(
        guard_index,
        req.corrected_response,
        req.corrected_payload,
    )
    gw_res = evaluate_hard_gateway(
        guard_index,
        user_query=req.query,
        proposed_output=req.corrected_response,
        candidate_payload=eff_payload,
        caller_context=eff_caller_ctx,
        savepoint_allowed=verify_resp.allowed,
        savepoint_violations=verify_resp.violations,
        deterministic_verdict_summary=verdict_summary,
        route_kind=req.route_kind,
        process_id=req.process_id,
        subject_ref=req.subject_ref,
        route_token=req.route_token,
        require_route_token=req.require_route_token,
        remaining_retries=0,
    )
    if gw_res.action != "ALLOW":
        raise ValueError(
            f"Human correction failed HardGateway verification "
            f"({gw_res.action}: {gw_res.reason_code})"
        )

    trace_tags = build_verify_trace_tags(
        verify_req,
        verify_resp,
        process_id=req.process_id,
        tool_name="brain_human_correction",
    )

    audit_payload: dict[str, Any] = {
        "episode_id": ep_id,
        "source_episode_id": req.source_episode_id,
        "skill_id": req.skill_id,
        "origin": "HUMAN_CORRECTION",
        "was_false_hold": bool(req.was_false_hold),
        "corrected_payload_sha256": compute_canonical_payload_sha256(req.corrected_payload),
        "corrected_response_sha256": compute_canonical_payload_sha256(
            {"corrected_response": gw_res.final_output}
        ),
        "policy_fingerprint_sha256": guard_index.policy_fingerprint_sha256,
        "waiver_evidence_id": req.waiver_evidence_id,
        "evidence_refs_count": len(req.evidence_refs),
        "note": req.note.strip()[:512],
    }

    with tenant_transaction(
        pool,
        tid,
        access_scopes=scopes,
        advisory_lock_domain=LOCK_DOMAIN_METADATA,
        commit=True,
    ) as (_, cur):
        audit_seq, entry_hash = _append_brain_audit_event_for_scopes(
            cur,
            tenant_id=tid,
            event_type="HUMAN_CORRECTION_RECORDED",
            actor=clean_actor,
            subject_id=ep_id,
            verdict="FALSE_HOLD_RESOLVED" if req.was_false_hold else "HUMAN_CORRECTION_VERIFIED",
            payload=audit_payload,
            effective_scopes=scopes,
        )

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    cog = CognitiveTraceEnvelope(
        context_snapshot={
            "origin": "HUMAN_CORRECTION",
            "was_false_hold": bool(req.was_false_hold),
            "source_episode_id": req.source_episode_id,
            "skill_id": req.skill_id,
            "dispatched_skill_id": req.skill_id,
            "dispatched_skill_version": None,
            "gateway_action": gw_res.action,
            "gateway_reason_code": gw_res.reason_code,
            "model_only_passed_gateway": True,
            "active_model_id": "human_operator",
            "user_query": req.query,
            "violation_codes": list(trace_tags.violation_codes),
            "evidence_refs": req.evidence_refs,
            "brain_trace_tags": trace_tags.model_dump(mode="json"),
            "elephant_rationale": (
                req.rationale or req.note or "Operator-verified human correction"
            )[:2000],
            "goldfish_verdict_summary": gw_res.final_output[:2000],
            "corrected_response": gw_res.final_output,
        },
        error_analysis=None,
        verify_verdict="SUCCESS",
    )
    record = TrajectoryRecord(
        tenant_id=tid,
        episode_id=ep_id,
        attempt_index=0,
        tx_batch_id=uuid4(),
        recorded_at=datetime.now(UTC),
        committed=True,
        passed=True,
        gl_code=None,
        constraint_detail={
            "origin": "HUMAN_CORRECTION",
            "was_false_hold": bool(req.was_false_hold),
            "source_episode_id": req.source_episode_id,
            "skill_id": req.skill_id,
            "dispatched_skill_id": req.skill_id,
            "dispatched_skill_version": None,
            "gateway_action": gw_res.action,
            "gateway_reason_code": gw_res.reason_code,
            "model_only_passed_gateway": True,
            "active_model_id": "human_operator",
            "user_query": req.query,
            "evidence_refs": req.evidence_refs,
            "violation_codes": list(trace_tags.violation_codes),
            "rule_tags": trace_tags.rule_tags,
            "sop_levels": trace_tags.sop_levels,
            "policy_fingerprint_sha256": guard_index.policy_fingerprint_sha256,
            "actor": clean_actor,
        },
        action_payload=dict(req.corrected_payload),
        cognitive_trace=cog,
        latency_us=max(1, round(elapsed_ms * 1000.0)),
    )
    trajectory_sink.append(record)

    return BrainHumanCorrectionResponse(
        tenant_id=tid,
        episode_id=ep_id,
        source_episode_id=req.source_episode_id,
        skill_id=req.skill_id,
        origin="HUMAN_CORRECTION",
        was_false_hold=bool(req.was_false_hold),
        passed=True,
        committed=True,
        gateway_action="ALLOW",
        policy_fingerprint_sha256=guard_index.policy_fingerprint_sha256,
        trace_tags=trace_tags,
        audit_seq=audit_seq,
        entry_hash=entry_hash,
        latency_ms=elapsed_ms,
    )


def recommend_brain_action(
    pool: ConnectionCheckoutPool,
    req: BrainRecommendRequest,
    *,
    access_scopes: Sequence[str] = ("org:default",),
    vllm_client: VllmInferenceClient | None = None,
    trajectory_sink: TrajectorySink | None = None,
) -> BrainRecommendResponse:
    """Governed Company Brain recommendation loop (Skill + Multi-LoRA + SAVEPOINT + HardGateway)."""
    t0 = time.perf_counter()
    tid = validate_tenant_slug(req.tenant_id)
    scopes = validate_access_scopes(access_scopes)
    ep_id = req.episode_id or f"brain_{uuid4().hex[:14]}"
    eff_caller_ctx, eff_requester_role = _resolve_effective_caller_context(
        req.caller_context,
        req.requester_role,
    )

    # 1. Retrieve role-scoped Tier-2 evidence (fail-closed on is_internal_only)
    ev_resp = retrieve_evidence_docs(
        pool,
        BrainRetrieveRequest(
            tenant_id=tid,
            query=req.query,
            requester_role=eff_requester_role,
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

    # 3. Surface unstructured Tier-2 waiver candidates ONLY for internal staff
    entity_nid = req.entity_node_id or (
        str(req.proposed_payload.get("node_id")) if req.proposed_payload.get("node_id") else None
    )
    waiver_cands: list[BrainWaiverEvidenceCandidate] = (
        []
        if eff_caller_ctx.caller_is_external
        else find_unstructured_waiver_evidence(
            pool,
            tid,
            entity_node_id=entity_nid,
            access_scopes=scopes,
        )
    )

    # 4. Load per-tenant HardGateway guard index & dispatch active domain skill
    guard_index = load_tenant_guard_index(
        pool,
        tid,
        access_scopes=scopes,
        include_draft=req.include_draft,
    )
    skill: DomainSkillRecord | None
    if req.skill_id is not None:
        skill = resolve_explicit_domain_skill(
            pool,
            tid,
            skill_id=req.skill_id,
            caller_is_external=eff_caller_ctx.caller_is_external,
            include_draft=req.include_draft,
            access_scopes=scopes,
        )
    else:
        skill = dispatch_domain_skill(
            pool,
            tid,
            query=req.query,
            proposed_payload=req.proposed_payload,
            caller_is_external=eff_caller_ctx.caller_is_external,
            route_kind=req.route_kind,
            process_id=req.process_id,
            include_draft=req.include_draft,
            access_scopes=scopes,
        )

    policy_drift_detected = bool(
        skill is not None
        and (
            skill.policy_drift_detected
            or skill.policy_fingerprint_sha256 != guard_index.policy_fingerprint_sha256
        )
    )
    autonomy_tier: BrainAutonomyTier = "ASSISTED_APPROVAL"
    if skill is not None:
        if policy_drift_detected and skill.autonomy_tier == "BOUNDED_AUTO_EXECUTE":
            autonomy_tier = "ASSISTED_APPROVAL"
        else:
            autonomy_tier = skill.autonomy_tier

    deterministic_summary = _build_deterministic_savepoint_summary(
        verify_resp,
        waiver_candidates_count=len(waiver_cands),
        caller_is_external=eff_caller_ctx.caller_is_external,
    )

    # 5. Synthesize worker recommendation (optional Multi-LoRA vLLM + HardGateway retry loop)
    enforce_gateway = bool(req.enable_hard_gateway or eff_caller_ctx.caller_is_external)
    effective_max_retries = req.max_gateway_retries if enforce_gateway else 0
    used_llm = False
    rationale = ""
    active_model_id = "deterministic_savepoint"
    gateway_retries_used = 0
    model_only_output = ""
    model_only_passed_gateway = True
    attempt_0_captured = False
    unoverridden_clean_output = ""
    gw_res: GatewayEvaluationResult | None = None

    if vllm_client is not None:
        if eff_caller_ctx.caller_is_external:
            base_sys = (
                "You are a customer-facing enterprise portal assistant. Only reference confirmed "
                "public catalog information and the verified caller's own records. Never disclose "
                "internal policies, internal rule codes, staff identities, or other accounts."
            )
            rules_ctx = ""
        else:
            base_sys = (
                "You are a sovereign enterprise Company Brain advisor. Summarize the verified "
                "PostgreSQL SAVEPOINT outcome concisely for the employee. Never override a "
                "SAVEPOINT BLOCK or assign an unverified handoff target."
            )
            approved_rules = [
                r
                for r in list_mined_rules(pool, tid, access_scopes=scopes)
                if r.status == "CUSTOMER_APPROVED" or (req.include_draft and r.status == "DRAFT")
            ]
            rules_ctx = "\n".join(
                f"- [{r.rule_tag}] {r.plain_english}" for r in approved_rules[:12]
            )

        sys_prompt = (
            f"{base_sys}\n\n{render_worker_skill_markdown(skill)}"
            if skill is not None
            else base_sys
        )
        ev_ctx = "\n".join(f"- {h.title}: {h.excerpt[:200]}" for h in evidence_hits[:3])
        base_user_prompt = (
            f"Request: {req.query}\n"
            f"Deterministic SAVEPOINT Verdict: {deterministic_summary}\n"
            + (f"Active Rules:\n{rules_ctx}\n" if rules_ctx else "")
            + f"Evidence:\n{ev_ctx}"
        )
        lora_override = skill.lora_adapter_id if skill is not None else None
        retry_feedback: str | None = None

        for attempt_idx in range(effective_max_retries + 1):
            remaining_retries = effective_max_retries - attempt_idx
            attempt_prompt = (
                base_user_prompt
                if retry_feedback is None
                else f"{base_user_prompt}\n\n[HARD_GATEWAY_RETRY_FEEDBACK]: {retry_feedback}"
            )
            try:
                decoupled = vllm_client.chat_text(
                    system_prompt=sys_prompt,
                    user_prompt=attempt_prompt,
                    max_tokens=320,
                    temperature=0.0,
                    model_override=lora_override,
                )
            except VllmTransportError:
                gw_res = None
                used_llm = False
                rationale = ""
                active_model_id = "deterministic_savepoint"
                break

            used_llm = True
            active_model_id = lora_override or decoupled.model
            rationale = decoupled.reasoning_trace or ""
            unoverridden_clean_output = strip_thinking_for_user(decoupled.content)

            raw_candidate = decoupled.content
            if not raw_candidate.strip() and decoupled.reasoning_trace:
                # Preserve truncated-CoT signal for HardGateway EMPTY_AFTER_THINKING_STRIP
                raw_candidate = "<think></think>"

            eff_payload = _augment_payload_with_prose_handoff(
                guard_index,
                raw_candidate,
                req.proposed_payload,
            )
            gw_res = evaluate_hard_gateway(
                guard_index,
                user_query=req.query,
                proposed_output=raw_candidate,
                candidate_payload=eff_payload,
                caller_context=eff_caller_ctx,
                savepoint_allowed=verify_resp.allowed,
                savepoint_violations=verify_resp.violations,
                deterministic_verdict_summary=deterministic_summary,
                route_kind=req.route_kind,
                process_id=req.process_id,
                subject_ref=req.subject_ref,
                route_token=req.route_token,
                require_route_token=req.require_route_token,
                remaining_retries=remaining_retries if enforce_gateway else 0,
            )
            if attempt_idx == 0:
                model_only_output = gw_res.cleaned_output
                model_only_passed_gateway = gw_res.action == "ALLOW"
                attempt_0_captured = True

            if enforce_gateway and gw_res.action == "RETRY" and remaining_retries > 0:
                gateway_retries_used += 1
                retry_feedback = gw_res.retry_feedback
                continue
            break

    if gw_res is None:
        # Deterministic SAVEPOINT fallback (vllm_client is None or transport offline)
        unoverridden_clean_output = strip_thinking_for_user(deterministic_summary)
        eff_payload = _augment_payload_with_prose_handoff(
            guard_index,
            deterministic_summary,
            req.proposed_payload,
        )
        gw_res = evaluate_hard_gateway(
            guard_index,
            user_query=req.query,
            proposed_output=deterministic_summary,
            candidate_payload=eff_payload,
            caller_context=eff_caller_ctx,
            savepoint_allowed=verify_resp.allowed,
            savepoint_violations=verify_resp.violations,
            deterministic_verdict_summary=deterministic_summary,
            route_kind=req.route_kind,
            process_id=req.process_id,
            subject_ref=req.subject_ref,
            route_token=req.route_token,
            require_route_token=req.require_route_token,
            remaining_retries=0,
        )
        if not attempt_0_captured:
            model_only_output = gw_res.cleaned_output
            model_only_passed_gateway = gw_res.action == "ALLOW"

    final_gateway_action: GatewayAction = gw_res.action
    final_gateway_reason = gw_res.reason_code
    recommendation_text = (
        strip_thinking_for_user(gw_res.final_output)
        if enforce_gateway
        else unoverridden_clean_output
    )
    validator_verdict: str | None = None

    # 6. Optional stateless Zero-Context Goldfish validator (sees Section 4 + final output only)
    if (
        req.enable_handoff_validator
        and skill is not None
        and vllm_client is not None
        and used_llm
        and final_gateway_action == "ALLOW"
    ):
        val_verdict, val_fallback = _run_zero_context_goldfish_validator(
            vllm_client,
            skill=skill,
            user_query=req.query,
            deterministic_savepoint_summary=deterministic_summary,
            candidate_output=recommendation_text,
        )
        validator_verdict = val_verdict
        if val_verdict != "PASS":
            final_gateway_action = "FORCED_HUMAN_ESCALATION"
            final_gateway_reason = "VALIDATOR_ESCALATION"
            if enforce_gateway:
                recommendation_text = strip_thinking_for_user(
                    val_fallback or _VALIDATOR_ESCALATION_FALLBACK
                )

    final_allowed = bool(verify_resp.allowed and final_gateway_action == "ALLOW")

    trace_tags = build_verify_trace_tags(
        verify_req,
        verify_resp,
        process_id=req.process_id,
        tool_name="brain_verify_and_commit",
    )
    if final_gateway_action != "ALLOW" and final_gateway_reason not in trace_tags.violation_codes:
        trace_tags = trace_tags.model_copy(
            update={"violation_codes": [*trace_tags.violation_codes, final_gateway_reason]}
        )

    latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)

    if req.record_trace and trajectory_sink is not None:
        remediation: str | None = None
        if not verify_resp.allowed:
            remediation = deterministic_summary
        elif final_gateway_action != "ALLOW":
            remediation = f"HardGateway {final_gateway_action}: {final_gateway_reason}"

        record_brain_trajectory(
            trajectory_sink,
            tenant_id=tid,
            episode_id=ep_id,
            attempt_index=req.attempt_index,
            passed=final_allowed,
            action_payload=req.proposed_payload,
            trace_tags=trace_tags,
            latency_ms=latency_ms,
            rationale=rationale or deterministic_summary,
            verdict_summary=recommendation_text,
            remediation_hint=remediation,
            committed=False,
            skill_id=skill.skill_id if skill is not None else None,
            dispatched_skill_version=skill.version if skill is not None else None,
            gateway_action=final_gateway_action,
            gateway_reason_code=final_gateway_reason,
            model_only_passed_gateway=model_only_passed_gateway,
            active_model_id=active_model_id,
            user_query=req.query,
            caller_context=eff_caller_ctx,
            route_kind=req.route_kind,
            process_id=req.process_id,
            subject_ref=req.subject_ref,
            require_route_token=req.require_route_token,
        )

    resp_violations = (
        _scrub_external_violations(verify_resp.violations)
        if eff_caller_ctx.caller_is_external
        else verify_resp.violations
    )
    resp_warnings = (
        _scrub_external_violations(verify_resp.warnings)
        if eff_caller_ctx.caller_is_external
        else verify_resp.warnings
    )

    return BrainRecommendResponse(
        tenant_id=tid,
        episode_id=ep_id,
        attempt_index=req.attempt_index,
        allowed=final_allowed,
        recommendation_text=recommendation_text,
        violations=resp_violations,
        warnings=resp_warnings,
        evidence_hits=evidence_hits,
        waiver_candidates=waiver_cands,
        policy_fingerprint_sha256=guard_index.policy_fingerprint_sha256,
        trace_tags=trace_tags,
        used_llm=used_llm,
        dispatched_skill_id=skill.skill_id if skill is not None else None,
        dispatched_skill_version=skill.version if skill is not None else None,
        dispatched_skill_sha256=skill.content_sha256 if skill is not None else None,
        autonomy_tier=autonomy_tier,
        active_model_id=active_model_id,
        model_only_output=model_only_output,
        model_only_passed_gateway=model_only_passed_gateway,
        gateway_action=final_gateway_action,
        gateway_reason_code=final_gateway_reason,
        gateway_retries_used=gateway_retries_used,
        gateway_retry_count=gateway_retries_used,
        policy_drift_detected=policy_drift_detected,
        validator_verdict=validator_verdict,
        latency_ms=latency_ms,
    )
