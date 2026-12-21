"""Vertical-agnostic Two-Tier Hybrid Company Brain Miner (`graphlode_brain`).

Discovers strictly from PostgreSQL `graphlode_brain.{nodes, edges, evidence_docs}`:
  1. Closed-AST semantic SAVEPOINT rules (`DRAFT` only; preserves CUSTOMER_APPROVED/REJECTED):
       - `tiered_cap` (with mandatory-resolution `PROSE_VS_DATA_CONFLICT` when currency prose
         contradicts empirical unit-quantity compliance across >= 20 line items)
       - `collection_requires` (catalog-grounded mandatory bundles)
       - `collection_forbids_pair` (catalog-grounded incompatible pairs)
       - `collection_qty_cap` (catalog-grounded per-SKU order caps)
       - `approval_gate` (multi-currency approval threshold gates mined from policy prose)
       - `waiver_policy` (internal-staff-only exception policies)
       - `access_scope_check` (customer record isolation & internal-doc confidentiality guard)
       - `workflow_stage_check` (empirical stage-vs-activity anomaly detector)
  2. Empirical operational process maps (`STAGE_WORKFLOW`, `HANDOFF_ROUTING`, `APPROVAL_CHAIN`)
     plus deterministic `FIELD_CONTRADICTION` anomaly scans across Tier-1 node attributes.
  3. Rolled-back single-SAVEPOINT historical backtest (`HIGH_HISTORICAL_DRIFT`) & server-sealed
     `MINING_COMPLETED` audit trail entry inside the same `LOCK_DOMAIN_METADATA` transaction.
"""

from __future__ import annotations

import json
import math
import re
import time
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from graphlode.brain.gateway import invalidate_tenant_guard_cache
from graphlode.brain.models import CANONICAL_LINE_ITEM_EDGES, BrainMineAndBacktestResult
from graphlode.brain.savepoint import backtest_mined_rules_savepoint
from graphlode.brain.skills import seed_company_domain_skills
from graphlode.brain.store import append_brain_audit_event
from graphlode.db.tx import LOCK_DOMAIN_METADATA, tenant_transaction, validate_access_scopes
from graphlode.sandbox.engine import ConnectionCheckoutPool
from graphlode.sandbox.outbox import validate_tenant_slug

_CLAUSE_SPLIT_RE = re.compile(r"(?m)^\s*(?:\d+\.|[-*])\s+")
_CURRENCY_PREFIX_PAT = r"(?:A\$|US\$|AUD\s*|USD\s*|EUR\s*|GBP\s*|SAR\s*|AED\s*|\$|€|£)"
_TIER_DISCOUNT_RE = re.compile(
    rf"(\d+(?:\.\d+)?)\s*%\s*discount\s+(?:for|on)\s+[^\n:]{{0,45}}?"
    rf"(?:over|of|at least|>=|more than)\s*({_CURRENCY_PREFIX_PAT}?)(\d+(?:,\d+)*(?:\.\d+)?)",
    re.IGNORECASE,
)
_QTY_CAP_PATTERNS = (
    re.compile(
        r"(?:up to|maximum of|limited to|limit of|cap of|at most|no more than|max(?:imum)?)\s+"
        r"(\d+)\s+units?",
        re.IGNORECASE,
    ),
    re.compile(
        r"(\d+)\s+units?\s+(?:per order|per purchase|maximum|max|limit)",
        re.IGNORECASE,
    ),
)
_APPROVAL_GATE_RE = re.compile(
    rf"(over|above|exceeding|>=|at least|greater than)\s*({_CURRENCY_PREFIX_PAT})"
    rf"(\d+(?:,\d+)*(?:\.\d+)?)\s*"
    r"(?:requires?|must have|needs?)\s+([A-Za-z][A-Za-z0-9 /&-]{2,48}?)\s+approval",
    re.IGNORECASE,
)
_WORD_RE = re.compile(r"[a-z][a-z0-9_]{1,}")

_OPEN_STATUSES: frozenset[str] = frozenset(
    {"new", "open", "working", "pending", "draft", "in_progress", "in progress", "unqualified"}
)
_TERMINAL_STATUSES: frozenset[str] = frozenset(
    {"closed", "converted", "completed", "resolved", "closed won", "closed lost", "paid"}
)
_TERMINAL_TS_FIELDS: dict[str, tuple[str, ...]] = {
    "closed": ("closed_date", "closed_at"),
    "closed won": ("closed_date", "closed_at"),
    "closed lost": ("closed_date", "closed_at"),
    "converted": ("converted_date", "converted_at"),
    "completed": ("completed_date", "completed_at"),
    "resolved": ("resolved_date", "resolved_at"),
}
_CURRENCY_CODE_MAP: dict[str, str] = {
    "a$": "AUD",
    "aud": "AUD",
    "us$": "USD",
    "usd": "USD",
    "eur": "EUR",
    "€": "EUR",
    "gbp": "GBP",
    "£": "GBP",
    "sar": "SAR",
    "aed": "AED",
}
_MAX_NODES_PER_CONTRADICTION_SCAN = 5000
_MAX_ATTR_KEYS_PER_SCAN = 32
_MAX_MINER_NODES = 25000
_MAX_MINER_EDGES = 50000
_MAX_MINER_DOCS = 10000
_MAX_NB_FEATURES_PER_STAGE = 50
_MIN_OPEN_DOMAIN_NODES = 5
_MAX_ACTIVE_PROCESS_MAPS = 256

_LEGACY_PROCESS_IDS: frozenset[str] = frozenset(
    {
        "proc_sales_pipeline_stages",
        "proc_sales_lead_routing",
        "proc_service_case_routing",
        "proc_commercial_approval_chain",
        "proc_commercial_agreement_governance",
    }
)
_LEGACY_COVERED_NODE_TYPES: frozenset[str] = frozenset(
    {
        "Opportunity",
        "Lead",
        "Territory",
        "Case",
        "WorkEvent",
        "Quote",
        "Agreement",
        "User",
        "KnowledgeDoc",
    }
)
_MASTER_DIRECTORY_NODE_TYPES: frozenset[str] = frozenset(
    {"Account", "Contact", "Customer", "Supplier", "Product", "Issue"}
)
_STAGE_ATTR_CANDIDATES: tuple[str, ...] = (
    "stage",
    "stage_name",
    "status",
    "qa_status",
    "approval_status",
    "lifecycle_state",
    "workflow_state",
    "phase",
    "step",
    "verdict",
    "state",
)
_PRIMARY_HANDOFF_ATTRS: tuple[str, ...] = (
    "assigned_to",
    "queue",
    "target_queue",
    "assignee",
    "handler_id",
    "reviewer_id",
    "work_center",
    "owner_id",
)
_SECONDARY_HANDOFF_ATTRS: tuple[str, ...] = ("department",)
_HANDOFF_EDGE_TYPES: frozenset[str] = frozenset(
    {
        "ASSIGNED_TO",
        "HANDED_OFF_TO",
        "HANDOFF_TO",
        "ROUTED_TO",
        "OWNED_BY",
        "DISPATCHED_TO",
        "QUEUED_IN",
    }
)
_APPROVAL_ATTR_CANDIDATES: tuple[str, ...] = (
    "approved_by",
    "approver_id",
    "approver_role",
    "required_approver",
    "signoff_role",
)
_APPROVAL_EDGE_TYPES: frozenset[str] = frozenset(
    {
        "APPROVED_BY",
        "ESCALATED_TO",
        "REVIEWED_BY",
        "SIGNED_OFF_BY",
        "AUTHORIZED_BY",
    }
)
_AMOUNT_ATTR_CANDIDATES: tuple[str, ...] = (
    "total_amount",
    "amount",
    "approved_amount",
    "order_total",
    "cost_impact",
    "estimated_cost",
    "capex_amount",
    "value",
)
_EXCLUDED_CONDITIONING_KEYS: frozenset[str] = frozenset(
    {
        "id",
        "node_id",
        "external_id",
        "node_type",
        "name",
        "title",
        "display_name",
        "description",
        "notes",
        "body",
        "summary",
    }
)


def _node_type_slug(text: str, max_len: int = 64) -> str:
    """Convert PascalCase / ACRONYM / free-text node_type into canonical snake_case slug."""
    s1 = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", text.strip())
    s2 = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1)
    cleaned = re.sub(r"[^a-z0-9]+", "_", s2.lower()).strip("_")
    return (cleaned[:max_len] or "entity").strip("_") or "entity"


def _slug(text: str, max_len: int = 44) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    return (cleaned[:max_len] or "item").strip("_") or "item"


def _strip_md(text: str) -> str:
    return re.sub(r"[*_`#]", "", text).strip()


def _to_float(val: Any, default: float = 0.0) -> float:
    if val is None or isinstance(val, bool):
        return default
    try:
        parsed = float(val)
    except (TypeError, ValueError):
        return default
    return parsed if math.isfinite(parsed) else default


def _safe_str_list(val: Any) -> list[str]:
    if not isinstance(val, (list, tuple)):
        return []
    return [str(x).strip() for x in val if x is not None and str(x).strip()]


def _resolve_currency_code(prefix: str) -> str | None:
    clean = prefix.strip().lower()
    return _CURRENCY_CODE_MAP.get(clean)


def _find_catalog_products_in_text(
    text: str,
    catalog_sorted: list[tuple[str, str]],
) -> list[tuple[str, str, int]]:
    low = text.lower()
    hits: list[tuple[int, str, str]] = []
    occupied: list[tuple[int, int]] = []
    for ext_id, name in catalog_sorted:
        needle = name.lower()
        if not needle:
            continue
        idx = low.find(needle)
        if idx < 0:
            continue
        end = idx + len(needle)
        if any(s <= idx and end <= e for s, e in occupied):
            continue
        occupied.append((idx, end))
        hits.append((idx, ext_id, name))
    hits.sort(key=lambda item: item[0])
    return [(ext_id, name, pos) for pos, ext_id, name in hits]


def _split_numbered_clauses(body: str) -> list[str]:
    parts = _CLAUSE_SPLIT_RE.split(body)
    if len(parts) <= 1:
        return []
    clauses: list[str] = []
    for raw in parts[1:]:
        paras = [p.strip() for p in re.split(r"\n\s*\n", raw.strip()) if p.strip()]
        if paras:
            clauses.append(paras[0])
    return clauses


def _evaluate_discount_tiers_on_edges(
    tiers: list[dict[str, float]],
    line_edges: list[dict[str, Any]],
    basis: str,
) -> dict[str, Any]:
    exact = 0
    over = 0
    under = 0
    total = len(line_edges)
    for edge_attrs in line_edges:
        metric = _to_float(
            edge_attrs.get("total_price") if basis == "line_total" else edge_attrs.get("quantity")
        )
        disc = _to_float(edge_attrs.get("discount_pct"))
        expected = 0.0
        for tier in tiers:
            if metric >= tier["min_value"] and tier["max_allowed"] > expected:
                expected = tier["max_allowed"]
        if abs(disc - expected) <= 0.01:
            exact += 1
        elif disc > expected + 0.01:
            over += 1
        else:
            under += 1
    return {
        "basis": basis,
        "total_line_items": total,
        "exact_match_count": exact,
        "exact_match_pct": round(100.0 * exact / max(1, total), 2),
        "exceeds_cap_count": over,
        "below_tier_count": under,
    }


def _tokenize_task(subject: str) -> list[str]:
    norm = re.sub(r"[^a-z0-9\s]", " ", subject.lower()).strip()
    words = [w for w in _WORD_RE.findall(norm) if len(w) >= 2]
    bigrams = [f"{words[i]}_{words[i + 1]}" for i in range(len(words) - 1)]
    exact = [f"SUBJ::{re.sub(r'\s+', '_', norm)}"] if norm else []
    return words + bigrams + exact


def detect_field_contradictions(
    nodes_by_type: dict[str, list[dict[str, Any]]],
) -> dict[str, list[dict[str, Any]]]:
    """Deterministic bounded FIELD_CONTRADICTION detector (Module 11 §4.2 #3).

    Checks two explicit patterns across up to 5,000 nodes/type and 32 attribute keys:
      - Pattern A: Boolean `is_<stem>` vs normalized `status` stem mismatch (count >= 3),
        strictly restricting `is_<stem> == True` vs open-status checks to terminal/non-open
        stems (never false-positiving on `is_open=True`, `is_active=True`, `is_billable=True`).
      - Pattern B: Terminal status (`closed`/`converted`/`completed`/`resolved`) with NULL
        corresponding timestamp key when that timestamp key appears in schema (count >= 3).
    """
    anomalies_by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for node_type, raw_nodes in sorted(nodes_by_type.items()):
        nodes = raw_nodes[:_MAX_NODES_PER_CONTRADICTION_SCAN]
        if len(nodes) < 3:
            continue

        key_counter: Counter[str] = Counter()
        non_null_ts_keys: set[str] = set()
        for node in nodes:
            attrs = node["attributes"]
            for k, v in attrs.items():
                key_counter[str(k)] += 1
                if v is not None and str(v).strip() != "":
                    non_null_ts_keys.add(str(k).lower())
        tracked_keys = [k for k, _ in key_counter.most_common(_MAX_ATTR_KEYS_PER_SCAN)]
        key_lookup = {k.lower(): k for k in tracked_keys}

        status_key = key_lookup.get("status") or key_lookup.get("stage_name")
        if not status_key:
            continue

        observed_non_open_statuses: set[str] = set()
        for node in nodes:
            raw_st = node["attributes"].get(status_key)
            if raw_st is not None:
                norm_st = str(raw_st).strip().lower()
                if norm_st and norm_st not in _OPEN_STATUSES:
                    observed_non_open_statuses.add(norm_st)

        # Pattern A: Boolean-vs-Status stem mismatch (`is_<stem>` vs `status`)
        bool_stem_keys: list[tuple[str, str]] = []
        for k_low, orig_k in key_lookup.items():
            if k_low.startswith("is_") and len(k_low) > 3:
                bool_stem_keys.append((orig_k, k_low[3:]))

        for b_key, stem in bool_stem_keys:
            stem_is_terminal_state = stem in _TERMINAL_STATUSES or (
                stem in observed_non_open_statuses and stem not in _OPEN_STATUSES
            )
            mismatched_ids: list[str] = []
            for node in nodes:
                attrs = node["attributes"]
                raw_status = attrs.get(status_key)
                raw_bool = attrs.get(b_key)
                if raw_status is None or not isinstance(raw_bool, bool):
                    continue
                st_norm = str(raw_status).strip().lower()
                if (st_norm == stem and raw_bool is False) or (
                    stem_is_terminal_state
                    and raw_bool is True
                    and st_norm in _OPEN_STATUSES
                    and stem != st_norm
                ):
                    mismatched_ids.append(str(node["external_id"]))
            if len(mismatched_ids) >= 3:
                anomalies_by_type[node_type].append(
                    {
                        "anomaly_kind": "FIELD_CONTRADICTION",
                        "pattern": "BOOLEAN_VS_STATUS_MISMATCH",
                        "node_type": node_type,
                        "field_a": status_key,
                        "field_b": b_key,
                        "contradiction_count": len(mismatched_ids),
                        "sample_external_ids": mismatched_ids[:5],
                        "prompt_for_customer": (
                            f"{len(mismatched_ids)} {node_type} records show a contradiction "
                            f"between `{status_key}` and `{b_key}`. Which field is authoritative?"
                        ),
                    }
                )

        # Pattern B: Terminal status with NULL corresponding timestamp field
        ts_mismatches: dict[str, list[str]] = defaultdict(list)
        for node in nodes:
            attrs = node["attributes"]
            raw_status = attrs.get(status_key)
            if raw_status is None:
                continue
            st_norm = str(raw_status).strip().lower()
            if st_norm not in _TERMINAL_STATUSES:
                continue
            for ts_low in _TERMINAL_TS_FIELDS.get(st_norm, ()):
                orig_ts_key = key_lookup.get(ts_low)
                if orig_ts_key is None:
                    continue
                if ts_low not in non_null_ts_keys and orig_ts_key not in attrs:
                    continue
                val = attrs.get(orig_ts_key)
                if val is None or str(val).strip() == "":
                    ts_mismatches[orig_ts_key].append(str(node["external_id"]))

        for ts_key, bad_ids in sorted(ts_mismatches.items()):
            if len(bad_ids) >= 3:
                anomalies_by_type[node_type].append(
                    {
                        "anomaly_kind": "FIELD_CONTRADICTION",
                        "pattern": "TERMINAL_STATUS_NULL_TIMESTAMP",
                        "node_type": node_type,
                        "field_a": status_key,
                        "field_b": ts_key,
                        "contradiction_count": len(bad_ids),
                        "sample_external_ids": bad_ids[:5],
                        "prompt_for_customer": (
                            f"{len(bad_ids)} terminal {node_type} records have `{ts_key} = NULL`. "
                            f"Confirm whether `{status_key}` or `{ts_key}` governs closure."
                        ),
                    }
                )

    return dict(anomalies_by_type)


def _mine_sales_pipeline_process(
    opp_nodes: list[dict[str, Any]],
    opp_tasks: dict[str, list[dict[str, Any]]],
    field_anomalies: list[dict[str, Any]],
) -> dict[str, Any]:
    stage_probs: dict[str, list[float]] = defaultdict(list)
    stage_counts: Counter[str] = Counter()
    stage_subject_counts: dict[str, Counter[str]] = defaultdict(Counter)
    stage_feat_counts: dict[str, Counter[str]] = defaultdict(Counter)
    stage_total_feats: Counter[str] = Counter()
    vocab: set[str] = set()
    opp_features: dict[str, list[str]] = {}

    for opp in opp_nodes:
        oid = str(opp["external_id"])
        stage = str(opp["attributes"].get("stage_name") or "Unknown")
        stage_counts[stage] += 1
        stage_probs[stage].append(_to_float(opp["attributes"].get("probability"), 0.0))
        feats: list[str] = []
        for task in opp_tasks.get(opp["node_id"], ()):
            subj = str(task.get("title") or "").strip()
            if not subj:
                continue
            norm_s = re.sub(r"\s+", " ", subj.lower()).strip()
            stage_subject_counts[stage][norm_s] += 1
            feats.extend(_tokenize_task(subj))
        opp_features[oid] = feats
        for f in feats:
            stage_feat_counts[stage][f] += 1
            stage_total_feats[stage] += 1
            vocab.add(f)

    stages_ordered = sorted(
        stage_counts.keys(),
        key=lambda s: (sum(stage_probs[s]) / max(1, len(stage_probs[s])), s),
    )

    v_size = max(1, len(vocab))
    alpha = 0.5
    stage_anomalies: list[dict[str, Any]] = []
    stage_profiles: list[dict[str, Any]] = []

    for st in stages_ordered:
        stage_profiles.append(
            {
                "stage_name": st,
                "opportunity_count": stage_counts[st],
                "avg_probability": round(sum(stage_probs[st]) / max(1, len(stage_probs[st])), 1),
                "top_empirical_tasks": [
                    {"task_subject": subj, "count": cnt}
                    for subj, cnt in stage_subject_counts[st].most_common(6)
                ],
            }
        )

    # Prune serialized log_probs to top-K features per stage to keep JSONB lean
    top_log_probs: dict[str, dict[str, float]] = {}
    default_log_probs: dict[str, float] = {}
    for st in stages_ordered:
        denom = stage_total_feats[st] + alpha * v_size
        default_log_probs[st] = round(math.log(alpha / denom), 6)
        top_log_probs[st] = {
            f: round(math.log((cnt + alpha) / denom), 6)
            for f, cnt in stage_feat_counts[st].most_common(_MAX_NB_FEATURES_PER_STAGE)
        }

    for opp in opp_nodes:
        oid = str(opp["external_id"])
        recorded = str(opp["attributes"].get("stage_name") or "Unknown")
        feats = opp_features.get(oid, [])
        if not feats or len(stages_ordered) < 2:
            continue
        f_cnt = Counter(feats)
        scores: dict[str, float] = {}
        for st in stages_ordered:
            denom = stage_total_feats[st] + alpha * v_size
            if st == recorded:
                denom -= len(feats)
            denom = max(alpha * v_size, denom)
            ll = 0.0
            for f, c in f_cnt.items():
                base_c = stage_feat_counts[st].get(f, 0)
                if st == recorded:
                    base_c = max(0, base_c - c)
                ll += c * math.log((base_c + alpha) / denom)
            scores[st] = ll
        ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
        best_stage, best_ll = ranked[0]
        margin = best_ll - scores[recorded]
        if best_stage != recorded and margin >= 4.0:
            stage_anomalies.append(
                {
                    "anomaly_kind": "STAGE_ACTIVITY_MISMATCH",
                    "opportunity_id": oid,
                    "opportunity_name": opp["display_name"],
                    "recorded_stage": recorded,
                    "inferred_stage": best_stage,
                    "log_odds_margin": round(margin, 2),
                }
            )

    stage_anomalies.sort(key=lambda item: -float(item["log_odds_margin"]))
    combined_anomalies = [*field_anomalies, *stage_anomalies[:20]]
    transitions = [
        {"from": stages_ordered[i], "to": stages_ordered[i + 1]}
        for i in range(len(stages_ordered) - 1)
    ]

    return {
        "process_id": "proc_sales_pipeline_stages",
        "process_name": "Sales Pipeline Stage Progression",
        "process_type": "STAGE_WORKFLOW",
        "plain_english": (
            f"Empirically mined across {len(opp_nodes)} Opportunities: "
            f"{' -> '.join(stages_ordered)}. Flagged {len(stage_anomalies)} stage-vs-task "
            f"mismatches."
        ),
        "stages": stage_profiles,
        "transitions": transitions,
        "model_config": {
            "model_type": "multinomial_nb_task_signature",
            "stages_ordered": stages_ordered,
            "vocab_size": v_size,
            "alpha": alpha,
            "default_log_probs": default_log_probs,
            "top_log_probs": top_log_probs,
        },
        "anomalies": combined_anomalies,
        "empirical_support": len(opp_nodes),
        "anomalies_detected": len(stage_anomalies) + len(field_anomalies),
    }


def _mine_service_routing_process(
    case_nodes: list[dict[str, Any]],
    handoff_edges: list[dict[str, Any]],
    field_anomalies: list[dict[str, Any]],
) -> dict[str, Any]:
    handoffs_per_case: Counter[str] = Counter()
    for edge in handoff_edges:
        handoffs_per_case[str(edge["src_node_id"])] += 1

    closed_by_issue: dict[str, Counter[str]] = defaultdict(Counter)
    closed_by_product: dict[str, Counter[str]] = defaultdict(Counter)
    open_workload: Counter[str] = Counter()
    agents: set[str] = set()
    status_counts: Counter[str] = Counter()
    closed_total = 0

    for node in case_nodes:
        attrs = node["attributes"]
        st = str(attrs.get("status") or "Open")
        status_counts[st] += 1
        owner = str(attrs.get("owner_id") or "")
        iss = str(attrs.get("issue_id") or attrs.get("source_model") or "")
        prod = str(attrs.get("product_id") or "")
        is_closed = st.strip().lower() in {"closed", "resolved", "completed"}
        if is_closed:
            closed_total += 1
        if owner:
            agents.add(owner)
            if is_closed:
                if iss:
                    closed_by_issue[iss][owner] += 1
                if prod:
                    closed_by_product[prod][owner] += 1
            else:
                open_workload[owner] += 1

    multi_handoff = sum(1 for cnt in handoffs_per_case.values() if cnt > 1)
    return {
        "process_id": "proc_service_case_routing",
        "process_name": "Service Case & Ticket Handoff Routing",
        "process_type": "HANDOFF_ROUTING",
        "plain_english": (
            f"Mined from {len(case_nodes)} service records and {len(handoff_edges)} handoff/time "
            f"edges across {len(agents)} handlers ({multi_handoff} multi-handoff items)."
        ),
        "stages": [{"stage_name": st, "count": cnt} for st, cnt in status_counts.most_common()],
        "transitions": [
            {"from": "Intake", "to": "Owner Assignment", "count": len(handoff_edges)},
            {"from": "Owner Assignment", "to": "Closed", "count": closed_total},
        ],
        "model_config": {
            "agents": sorted(agents),
            "closed_by_issue": {k: dict(v) for k, v in closed_by_issue.items()},
            "closed_by_product": {k: dict(v) for k, v in closed_by_product.items()},
            "open_workload": {a: open_workload.get(a, 0) for a in sorted(agents)},
            "multi_handoff_cases": multi_handoff,
        },
        "anomalies": field_anomalies,
        "empirical_support": len(case_nodes) + len(handoff_edges),
        "anomalies_detected": multi_handoff + len(field_anomalies),
    }


def _mine_lead_routing_process(
    territory_nodes: list[dict[str, Any]],
    in_territory_edges: list[dict[str, Any]],
    node_ext_by_id: dict[str, str],
    opp_owner_by_id: dict[str, str],
    quote_nodes: list[dict[str, Any]],
    lead_nodes: list[dict[str, Any]],
    field_anomalies: list[dict[str, Any]],
) -> dict[str, Any]:
    state_to_territories: dict[str, list[str]] = defaultdict(list)
    territory_users: dict[str, set[str]] = defaultdict(set)
    for edge in in_territory_edges:
        src_nid = str(edge["src_node_id"])
        dst_nid = str(edge["dst_node_id"])
        uid = node_ext_by_id.get(src_nid, src_nid.rsplit(":", 1)[-1])
        tid = node_ext_by_id.get(dst_nid, dst_nid.rsplit(":", 1)[-1])
        territory_users[tid].add(uid)

    accepted_quotes: Counter[str] = Counter()
    for q in quote_nodes:
        if str(q["attributes"].get("status") or "").lower() == "accepted":
            oid = str(q["attributes"].get("opportunity_id") or "")
            owner = opp_owner_by_id.get(oid)
            if owner:
                accepted_quotes[owner] += 1

    open_leads: Counter[str] = Counter()
    for ld in lead_nodes:
        attrs = ld["attributes"]
        is_conv = (
            bool(attrs.get("is_converted")) or str(attrs.get("status") or "").lower() == "converted"
        )
        owner = str(attrs.get("owner_id") or "")
        if not is_conv and owner:
            open_leads[owner] += 1

    stages: list[dict[str, Any]] = []
    for terr in territory_nodes:
        tid = str(terr["external_id"])
        states = [s.upper() for s in _safe_str_list(terr["attributes"].get("states"))]
        for st in states:
            state_to_territories[st].append(tid)
        agents = sorted(territory_users.get(tid, set()))
        ranked = sorted(
            agents,
            key=lambda u: (-accepted_quotes.get(u, 0), open_leads.get(u, 0), u),
        )
        stages.append(
            {
                "territory_id": tid,
                "territory_name": terr["display_name"],
                "states": states,
                "agent_count": len(agents),
                "top_agent_id": ranked[0] if ranked else None,
            }
        )

    return {
        "process_id": "proc_sales_lead_routing",
        "process_name": "Sales Territory & Lead Assignment Routing",
        "process_type": "HANDOFF_ROUTING",
        "plain_english": (
            f"Mined from {len(territory_nodes)} Territories, {len(quote_nodes)} Quotes, and "
            f"{len(lead_nodes)} Leads."
        ),
        "stages": stages,
        "transitions": [
            {"from": "New Lead", "to": "Territory Match", "count": len(lead_nodes)},
            {
                "from": "Territory Match",
                "to": "Accepted Quote Track Record",
                "count": sum(accepted_quotes.values()),
            },
        ],
        "model_config": {
            "state_to_territories": dict(state_to_territories),
            "territory_users": {k: sorted(v) for k, v in territory_users.items()},
            "accepted_quotes_by_user": dict(accepted_quotes),
            "open_leads_by_user": dict(open_leads),
        },
        "anomalies": field_anomalies,
        "empirical_support": len(lead_nodes) + len(quote_nodes),
        "anomalies_detected": len(field_anomalies),
    }


def _mine_agreement_approval_process(
    agreement_nodes: list[dict[str, Any]],
    work_event_nodes: list[dict[str, Any]],
    waiver_docs: list[dict[str, Any]],
    field_anomalies: list[dict[str, Any]],
) -> dict[str, Any]:
    archetype_counts = Counter(
        str(a["attributes"].get("archetype") or "UNKNOWN") for a in agreement_nodes
    )
    return {
        "process_id": "proc_commercial_agreement_governance",
        "process_name": "Commercial Agreement & Waiver Governance",
        "process_type": "APPROVAL_CHAIN",
        "plain_english": (
            f"Mined from {len(agreement_nodes)} Agreements, {len(work_event_nodes)} WorkEvents, "
            f"and {len(waiver_docs)} Waiver/Chatter evidence records."
        ),
        "stages": [{"archetype": k, "count": v} for k, v in sorted(archetype_counts.items())],
        "transitions": [
            {
                "from": "Agreement Active",
                "to": "WorkEvent Delivery",
                "count": len(work_event_nodes),
            },
            {
                "from": "WorkEvent Delivery",
                "to": "Internal Waiver Review",
                "count": len(waiver_docs),
            },
        ],
        "model_config": {
            "archetype_counts": dict(archetype_counts),
            "waiver_evidence_count": len(waiver_docs),
        },
        "anomalies": field_anomalies,
        "empirical_support": len(agreement_nodes) + len(work_event_nodes),
        "anomalies_detected": len(field_anomalies),
    }


def _mine_commercial_quote_approval_process(
    quote_nodes: list[dict[str, Any]],
    candidate_rules: list[dict[str, Any]],
    approval_edges: list[dict[str, Any]],
    node_ext_by_id: dict[str, str],
    field_anomalies: list[dict[str, Any]],
) -> dict[str, Any]:
    status_counts: Counter[str] = Counter()
    approvers: set[str] = set()
    approver_amounts: dict[str, list[float]] = defaultdict(list)

    quote_by_nid = {str(q["node_id"]): q for q in quote_nodes}
    for edge in approval_edges:
        src_nid = str(edge["src_node_id"])
        if src_nid not in quote_by_nid:
            continue
        dst_nid = str(edge["dst_node_id"])
        approver = node_ext_by_id.get(dst_nid, dst_nid.rsplit(":", 1)[-1])
        if approver:
            approvers.add(approver)
            amt = _to_float(
                edge["attributes"].get("approved_amount")
                or quote_by_nid[src_nid]["attributes"].get("total_amount"),
                -1.0,
            )
            if amt >= 0.0:
                approver_amounts[approver].append(amt)

    for q in quote_nodes:
        attrs = q["attributes"]
        st = str(attrs.get("status") or "Draft").strip() or "Draft"
        status_counts[st] += 1
        app_attr = str(attrs.get("approved_by") or attrs.get("approver_id") or "").strip()
        if app_attr:
            approvers.add(app_attr)
            amt = _to_float(attrs.get("total_amount") or attrs.get("amount"), -1.0)
            if amt >= 0.0:
                approver_amounts[app_attr].append(amt)

    gate_tiers: list[dict[str, Any]] = []
    for rule in candidate_rules:
        ast_pred = rule.get("ast_predicate") or {}
        if ast_pred.get("op") == "approval_gate":
            roles = _safe_str_list(ast_pred.get("required_approver_roles"))
            for r in roles:
                approvers.add(r)
            gate_tiers.append(
                {
                    "threshold": _to_float(ast_pred.get("threshold"), 0.0),
                    "cmp": str(ast_pred.get("cmp") or "gt"),
                    "currency": ast_pred.get("currency"),
                    "required_approver_roles": roles,
                }
            )
    gate_tiers.sort(key=lambda item: float(item["threshold"]))

    amount_tiers: list[dict[str, Any]] = []
    for app_id, amts in sorted(approver_amounts.items()):
        ordered = sorted(amts)
        p95_idx = min(len(ordered) - 1, max(0, math.ceil(0.95 * len(ordered)) - 1))
        amount_tiers.append(
            {
                "approver": app_id,
                "min_amount": round(ordered[0], 2),
                "p95_amount": round(ordered[p95_idx], 2),
                "max_amount": round(ordered[-1], 2),
                "count": len(ordered),
            }
        )
    amount_tiers.sort(key=lambda t: (float(t["max_amount"]), str(t["approver"])))

    return {
        "process_id": "proc_commercial_approval_chain",
        "process_name": "Commercial Quote & Deal Approval Chain",
        "process_type": "APPROVAL_CHAIN",
        "plain_english": (
            f"Mined from {len(quote_nodes)} Quotes and {len(gate_tiers)} policy approval tier(s)."
        ),
        "stages": [{"stage_name": st, "count": cnt} for st, cnt in status_counts.most_common()],
        "transitions": [
            {"from": "Quote Submitted", "to": "Approval Gate", "count": len(quote_nodes)},
            {
                "from": "Approval Gate",
                "to": "Accepted",
                "count": status_counts.get("Accepted", 0) + status_counts.get("Approved", 0),
            },
        ],
        "model_config": {
            "node_type": "Quote",
            "node_type_slug": "quote",
            "approvers": sorted(approvers),
            "policy_gate_tiers": gate_tiers,
            "amount_field": "total_amount",
            "amount_tiers": amount_tiers,
            "approved_by_feature": {},
            "token_to_approver": {},
            "approver_totals": {a: len(approver_amounts.get(a, ())) for a in sorted(approvers)},
        },
        "anomalies": field_anomalies,
        "empirical_support": len(quote_nodes),
        "anomalies_detected": len(field_anomalies),
    }


def _stage_lifecycle_bucket(stage_label: str) -> int:
    low = stage_label.strip().lower().replace("_", " ").replace("-", " ")
    if any(w in low for w in ("draft", "new", "create", "intake", "open", "submit", "logged")):
        return 0
    if any(
        w in low
        for w in (
            "closed",
            "complete",
            "released",
            "paid",
            "done",
            "cancel",
            "reject",
            "archive",
        )
    ):
        return 3
    if any(
        w in low for w in ("match", "verif", "effective", "approved", "ready", "final", "signoff")
    ):
        return 2
    return 1


def _is_conditioning_attr_key(
    key: str,
    *,
    excluded_exact: set[str],
) -> bool:
    k_low = key.strip().lower()
    if not k_low or k_low in _EXCLUDED_CONDITIONING_KEYS or k_low in excluded_exact:
        return False
    return not (
        k_low.startswith("is_")
        or k_low.endswith(("_at", "_date", "_ts", "_amount", "_price", "_cost"))
    )


def _select_stage_attr_key(
    node_type: str,
    nodes: list[dict[str, Any]],
) -> str | None:
    key_map: dict[str, str] = {}
    for node in nodes:
        for raw_k in node["attributes"]:
            k_str = str(raw_k)
            key_map.setdefault(k_str.lower(), k_str)

    for cand in _STAGE_ATTR_CANDIDATES:
        actual_key = key_map.get(cand)
        if actual_key is None:
            continue
        vals: list[str] = []
        for node in nodes:
            raw_v = node["attributes"].get(actual_key)
            if raw_v is not None and not isinstance(raw_v, (dict, list, bool)):
                s_val = str(raw_v).strip()
                if s_val:
                    vals.append(s_val)
        distinct = set(vals)
        if len(vals) < _MIN_OPEN_DOMAIN_NODES or len(distinct) < 2:
            continue
        if (
            cand == "state"
            and node_type in _MASTER_DIRECTORY_NODE_TYPES
            and all(len(v) == 2 and v.isalpha() and v.isupper() for v in distinct)
        ):
            continue
        return actual_key
    return None


def extract_open_stage_attribute_features(
    attributes: Mapping[str, Any],
    *,
    stage_field: str | None = None,
) -> list[str]:
    """Extract canonical Naive Bayes `ATTR::k=v` features shared by mining & `/route` runtime."""
    excluded_keys = {
        *({stage_field.strip().lower()} if stage_field and stage_field.strip() else set()),
        *(k.lower() for k in _PRIMARY_HANDOFF_ATTRS),
        *(k.lower() for k in _SECONDARY_HANDOFF_ATTRS),
        *(k.lower() for k in _APPROVAL_ATTR_CANDIDATES),
        *(k.lower() for k in _AMOUNT_ATTR_CANDIDATES),
    }
    feats: list[str] = []
    for raw_k, raw_v in sorted(attributes.items(), key=lambda item: str(item[0])):
        k_str = str(raw_k)
        if raw_v is None or isinstance(raw_v, (dict, list)):
            continue
        if not _is_conditioning_attr_key(k_str, excluded_exact=excluded_keys):
            continue
        if isinstance(raw_v, bool):
            feats.append(f"ATTR::{k_str.strip().lower()}={'true' if raw_v else 'false'}")
        else:
            v_clean = str(raw_v).strip().lower()
            if 1 <= len(v_clean) <= 64:
                feats.append(f"ATTR::{k_str.strip().lower()}={v_clean}")
    return feats


def _mine_open_stage_workflow_process(
    node_type: str,
    nt_slug: str,
    nodes: list[dict[str, Any]],
    stage_key: str,
    linked_notes: dict[str, list[dict[str, Any]]],
    field_anomalies: list[dict[str, Any]],
) -> dict[str, Any]:
    stage_counts: Counter[str] = Counter()
    stage_subject_counts: dict[str, Counter[str]] = defaultdict(Counter)
    stage_feat_counts: dict[str, Counter[str]] = defaultdict(Counter)
    stage_total_feats: Counter[str] = Counter()
    vocab: set[str] = set()
    node_features: dict[str, list[str]] = {}

    for node in nodes:
        ext_id = str(node["external_id"])
        attrs = node["attributes"]
        raw_st = attrs.get(stage_key)
        st = str(raw_st).strip() if raw_st is not None and str(raw_st).strip() else "Unknown"
        stage_counts[st] += 1

        feats: list[str] = []
        for note in linked_notes.get(str(node["node_id"]), ()):
            subj = str(note.get("title") or "").strip()
            if not subj:
                continue
            norm_s = re.sub(r"\s+", " ", subj.lower()).strip()
            stage_subject_counts[st][norm_s] += 1
            feats.extend(_tokenize_task(subj))

        feats.extend(extract_open_stage_attribute_features(attrs, stage_field=stage_key))

        node_features[ext_id] = feats
        for f in feats:
            stage_feat_counts[st][f] += 1
            stage_total_feats[st] += 1
            vocab.add(f)

    stages_ordered = sorted(
        stage_counts.keys(),
        key=lambda s: (_stage_lifecycle_bucket(s), s.lower()),
    )
    v_size = max(1, len(vocab))
    alpha = 0.5

    stage_profiles: list[dict[str, Any]] = []
    for st in stages_ordered:
        stage_profiles.append(
            {
                "stage_name": st,
                "record_count": stage_counts[st],
                "top_empirical_tasks": [
                    {"task_subject": subj, "count": cnt}
                    for subj, cnt in stage_subject_counts[st].most_common(6)
                ],
            }
        )

    top_log_probs: dict[str, dict[str, float]] = {}
    default_log_probs: dict[str, float] = {}
    for st in stages_ordered:
        denom = stage_total_feats[st] + alpha * v_size
        default_log_probs[st] = round(math.log(alpha / denom), 6)
        top_log_probs[st] = {
            f: round(math.log((cnt + alpha) / denom), 6)
            for f, cnt in stage_feat_counts[st].most_common(_MAX_NB_FEATURES_PER_STAGE)
        }

    stage_anomalies: list[dict[str, Any]] = []
    for node in nodes:
        ext_id = str(node["external_id"])
        raw_st = node["attributes"].get(stage_key)
        recorded = str(raw_st).strip() if raw_st is not None and str(raw_st).strip() else "Unknown"
        feats = node_features.get(ext_id, [])
        if not feats or len(stages_ordered) < 2:
            continue
        f_cnt = Counter(feats)
        scores: dict[str, float] = {}
        for st in stages_ordered:
            denom = stage_total_feats[st] + alpha * v_size
            if st == recorded:
                denom -= len(feats)
            denom = max(alpha * v_size, denom)
            ll = 0.0
            for f, c in f_cnt.items():
                base_c = stage_feat_counts[st].get(f, 0)
                if st == recorded:
                    base_c = max(0, base_c - c)
                ll += c * math.log((base_c + alpha) / denom)
            scores[st] = ll
        ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
        best_stage, best_ll = ranked[0]
        margin = best_ll - scores.get(recorded, best_ll)
        if best_stage != recorded and margin >= 4.0:
            stage_anomalies.append(
                {
                    "anomaly_kind": "STAGE_ACTIVITY_MISMATCH",
                    "node_type": node_type,
                    "external_id": ext_id,
                    "display_name": node["display_name"],
                    "recorded_stage": recorded,
                    "inferred_stage": best_stage,
                    "log_odds_margin": round(margin, 2),
                }
            )

    stage_anomalies.sort(key=lambda item: -float(item["log_odds_margin"]))
    combined_anomalies = [*field_anomalies, *stage_anomalies[:20]]
    transitions = [
        {"from": stages_ordered[i], "to": stages_ordered[i + 1]}
        for i in range(len(stages_ordered) - 1)
    ]

    return {
        "process_id": f"proc_stage_{nt_slug[:80]}",
        "process_name": f"{node_type} Lifecycle Stage Progression",
        "process_type": "STAGE_WORKFLOW",
        "plain_english": (
            f"Empirically mined across {len(nodes)} {node_type} records via `{stage_key}`: "
            f"{' -> '.join(stages_ordered)}."
        ),
        "stages": stage_profiles,
        "transitions": transitions,
        "model_config": {
            "model_type": "multinomial_nb_open_stage",
            "node_type": node_type,
            "node_type_slug": nt_slug,
            "stage_field": stage_key,
            "stages_ordered": stages_ordered,
            "stage_counts": dict(stage_counts),
            "vocab_size": v_size,
            "alpha": alpha,
            "default_log_probs": default_log_probs,
            "top_log_probs": top_log_probs,
        },
        "anomalies": combined_anomalies,
        "empirical_support": len(nodes),
        "anomalies_detected": len(stage_anomalies) + len(field_anomalies),
    }


def _mine_open_handoff_routing_process(
    node_type: str,
    nt_slug: str,
    nodes: list[dict[str, Any]],
    edges_by_type: dict[str, list[dict[str, Any]]],
    node_ext_by_id: dict[str, str],
    linked_notes: dict[str, list[dict[str, Any]]],
    field_anomalies: list[dict[str, Any]],
) -> dict[str, Any] | None:
    node_by_id = {str(n["node_id"]): n for n in nodes}
    edge_targets_by_src: dict[str, list[str]] = defaultdict(list)
    total_handoff_edges = 0
    for etype in sorted(_HANDOFF_EDGE_TYPES):
        for edge in edges_by_type.get(etype, ()):
            src_nid = str(edge["src_node_id"])
            if src_nid not in node_by_id:
                continue
            dst_nid = str(edge["dst_node_id"])
            tgt = node_ext_by_id.get(dst_nid, dst_nid.rsplit(":", 1)[-1]).strip()
            if tgt:
                edge_targets_by_src[src_nid].append(tgt)
                total_handoff_edges += 1

    key_map: dict[str, str] = {}
    for node in nodes:
        for raw_k in node["attributes"]:
            k_str = str(raw_k)
            key_map.setdefault(k_str.lower(), k_str)

    chosen_target_field: str | None = None
    allowed_primary = (
        tuple(k for k in _PRIMARY_HANDOFF_ATTRS if k != "owner_id")
        if node_type in _MASTER_DIRECTORY_NODE_TYPES
        else _PRIMARY_HANDOFF_ATTRS
    )
    for cand in allowed_primary:
        actual = key_map.get(cand)
        if actual is None:
            continue
        populated = [
            str(n["attributes"].get(actual)).strip()
            for n in nodes
            if n["attributes"].get(actual) is not None
            and not isinstance(n["attributes"].get(actual), (dict, list, bool))
            and str(n["attributes"].get(actual)).strip()
        ]
        if len(populated) >= _MIN_OPEN_DOMAIN_NODES or (
            len(populated) >= 2 and total_handoff_edges >= 2
        ):
            chosen_target_field = actual
            break

    if chosen_target_field is None and node_type not in _MASTER_DIRECTORY_NODE_TYPES:
        for cand in _SECONDARY_HANDOFF_ATTRS:
            actual = key_map.get(cand)
            if actual is None:
                continue
            populated = [
                str(n["attributes"].get(actual)).strip()
                for n in nodes
                if n["attributes"].get(actual) is not None
                and not isinstance(n["attributes"].get(actual), (dict, list, bool))
                and str(n["attributes"].get(actual)).strip()
            ]
            if len(populated) >= _MIN_OPEN_DOMAIN_NODES and len(set(populated)) >= 2:
                chosen_target_field = actual
                break

    if chosen_target_field is None and len(edge_targets_by_src) < 3:
        return None

    stage_key = _select_stage_attr_key(node_type, nodes)
    excluded_keys = {
        *({chosen_target_field.lower()} if chosen_target_field is not None else set()),
        *({stage_key.lower()} if stage_key is not None else set()),
        *(k.lower() for k in _PRIMARY_HANDOFF_ATTRS),
        *(k.lower() for k in _APPROVAL_ATTR_CANDIDATES),
    }

    # Bound conditioning keys to low-to-medium cardinality categorical attributes
    attr_val_card: dict[str, set[str]] = defaultdict(set)
    for node in nodes:
        for raw_k, raw_v in node["attributes"].items():
            k_str = str(raw_k)
            if raw_v is None or isinstance(raw_v, (dict, list, bool)):
                continue
            if _is_conditioning_attr_key(k_str, excluded_exact=excluded_keys):
                s_val = str(raw_v).strip().lower()
                if 1 <= len(s_val) <= 64:
                    attr_val_card[k_str.lower()].add(s_val)
    max_card = max(16, len(nodes) // 2 + 1)
    conditioning_keys = {
        k_low for k_low, vals in attr_val_card.items() if 1 <= len(vals) <= max_card
    }

    targets: set[str] = set()
    target_totals: Counter[str] = Counter()
    open_workload: Counter[str] = Counter()
    resolved_by_feature: dict[str, dict[str, Counter[str]]] = defaultdict(
        lambda: defaultdict(Counter)
    )
    token_to_target: dict[str, Counter[str]] = defaultdict(Counter)
    multi_handoff = sum(1 for tgts in edge_targets_by_src.values() if len(tgts) > 1)

    for node in nodes:
        nid = str(node["node_id"])
        attrs = node["attributes"]
        node_targets: list[str] = []
        if chosen_target_field is not None:
            raw_t = attrs.get(chosen_target_field)
            if raw_t is not None and not isinstance(raw_t, (dict, list, bool)):
                clean_t = str(raw_t).strip()
                if clean_t:
                    node_targets.append(clean_t)
        for etgt in edge_targets_by_src.get(nid, ()):
            if etgt not in node_targets:
                node_targets.append(etgt)
        if not node_targets:
            continue

        raw_st = attrs.get(stage_key) if stage_key else attrs.get("status")
        st_low = str(raw_st or "").strip().lower()
        is_closed = _stage_lifecycle_bucket(st_low) >= 2 or st_low in _TERMINAL_STATUSES
        weight = 2 if is_closed else 1

        text_blobs = [str(node["display_name"]), str(attrs.get("description") or "")]
        for note in linked_notes.get(nid, ()):
            text_blobs.append(str(note.get("title") or ""))

        for tgt in node_targets:
            targets.add(tgt)
            target_totals[tgt] += 1
            if not is_closed:
                open_workload[tgt] += 1

            for raw_k, raw_v in attrs.items():
                k_low = str(raw_k).lower()
                if (
                    k_low not in conditioning_keys
                    or raw_v is None
                    or isinstance(raw_v, (dict, list, bool))
                ):
                    continue
                v_low = str(raw_v).strip().lower()
                if v_low:
                    resolved_by_feature[k_low][v_low][tgt] += weight
                    text_blobs.append(v_low)

            toks = {
                w
                for w in _WORD_RE.findall(" ".join(text_blobs).lower())
                if len(w) >= 3 and not w.isdigit()
            }
            for tok in toks:
                token_to_target[tok][tgt] += weight

    if not targets:
        return None

    pruned_tokens: dict[str, dict[str, int]] = {}
    for tok, cnts in sorted(token_to_target.items()):
        pruned_tokens[tok] = dict(cnts)
        if len(pruned_tokens) >= 256:
            break

    return {
        "process_id": f"proc_handoff_{nt_slug[:78]}",
        "process_name": f"{node_type} Queue & Handoff Routing",
        "process_type": "HANDOFF_ROUTING",
        "plain_english": (
            f"Mined from {len(nodes)} {node_type} records and {total_handoff_edges} handoff "
            f"edge(s) across {len(targets)} target queue(s)/assignee(s)."
        ),
        "stages": [
            {"target": tgt, "record_count": target_totals[tgt], "open_count": open_workload[tgt]}
            for tgt in sorted(targets)
        ],
        "transitions": [
            {"from": "Intake", "to": "Target Assignment", "count": sum(target_totals.values())},
            {
                "from": "Target Assignment",
                "to": "Resolved",
                "count": sum(target_totals.values()) - sum(open_workload.values()),
            },
        ],
        "model_config": {
            "model_type": "empirical_feature_handoff",
            "node_type": node_type,
            "node_type_slug": nt_slug,
            "target_field": chosen_target_field or "assigned_to",
            "targets": sorted(targets),
            "target_totals": dict(target_totals),
            "open_workload": {t: open_workload.get(t, 0) for t in sorted(targets)},
            "resolved_by_feature": {
                k: {val: dict(cnts) for val, cnts in sorted(val_map.items())}
                for k, val_map in sorted(resolved_by_feature.items())
            },
            "token_to_target": pruned_tokens,
            "multi_handoff_records": multi_handoff,
        },
        "anomalies": field_anomalies,
        "empirical_support": len(nodes) + total_handoff_edges,
        "anomalies_detected": multi_handoff + len(field_anomalies),
    }


def _mine_open_approval_chain_process(
    node_type: str,
    nt_slug: str,
    nodes: list[dict[str, Any]],
    edges_by_type: dict[str, list[dict[str, Any]]],
    node_ext_by_id: dict[str, str],
    field_anomalies: list[dict[str, Any]],
) -> dict[str, Any] | None:
    node_by_id = {str(n["node_id"]): n for n in nodes}
    edge_approvers_by_src: dict[str, list[tuple[str, dict[str, Any]]]] = defaultdict(list)
    total_approval_edges = 0
    for etype in sorted(_APPROVAL_EDGE_TYPES):
        for edge in edges_by_type.get(etype, ()):
            src_nid = str(edge["src_node_id"])
            if src_nid not in node_by_id:
                continue
            dst_nid = str(edge["dst_node_id"])
            approver = node_ext_by_id.get(dst_nid, dst_nid.rsplit(":", 1)[-1]).strip()
            if approver:
                edge_approvers_by_src[src_nid].append((approver, edge["attributes"]))
                total_approval_edges += 1

    key_map: dict[str, str] = {}
    for node in nodes:
        for raw_k in node["attributes"]:
            k_str = str(raw_k)
            key_map.setdefault(k_str.lower(), k_str)

    chosen_approver_attr: str | None = None
    for cand in _APPROVAL_ATTR_CANDIDATES:
        actual = key_map.get(cand)
        if actual is None:
            continue
        cnt = sum(
            1
            for n in nodes
            if n["attributes"].get(actual) is not None and str(n["attributes"].get(actual)).strip()
        )
        if cnt >= 2:
            chosen_approver_attr = actual
            break

    if total_approval_edges < 2 and chosen_approver_attr is None:
        return None

    chosen_amount_field: str | None = None
    for amt_cand in _AMOUNT_ATTR_CANDIDATES:
        actual_amt = key_map.get(amt_cand)
        if actual_amt is not None:
            chosen_amount_field = actual_amt
            break

    stage_key = _select_stage_attr_key(node_type, nodes)
    excluded_keys = {
        *({chosen_approver_attr.lower()} if chosen_approver_attr else set()),
        *({chosen_amount_field.lower()} if chosen_amount_field else set()),
        *({stage_key.lower()} if stage_key else set()),
        *(k.lower() for k in _PRIMARY_HANDOFF_ATTRS),
        *(k.lower() for k in _APPROVAL_ATTR_CANDIDATES),
        *(k.lower() for k in _AMOUNT_ATTR_CANDIDATES),
    }

    approvers: set[str] = set()
    approver_totals: Counter[str] = Counter()
    approver_amounts: dict[str, list[float]] = defaultdict(list)
    approved_by_feature: dict[str, dict[str, Counter[str]]] = defaultdict(
        lambda: defaultdict(Counter)
    )
    token_to_approver: dict[str, Counter[str]] = defaultdict(Counter)
    chain_transitions: Counter[tuple[str, str]] = Counter()

    for node in nodes:
        nid = str(node["node_id"])
        attrs = node["attributes"]
        seq_approvers: list[str] = [a for a, _ in edge_approvers_by_src.get(nid, ())]
        if chosen_approver_attr is not None:
            raw_app = attrs.get(chosen_approver_attr)
            if isinstance(raw_app, (list, tuple)):
                for item in _safe_str_list(raw_app):
                    if item not in seq_approvers:
                        seq_approvers.append(item)
            elif raw_app is not None and str(raw_app).strip():
                app_s = str(raw_app).strip()
                if app_s not in seq_approvers:
                    seq_approvers.append(app_s)
        if not seq_approvers:
            continue

        node_amt = (
            _to_float(attrs.get(chosen_amount_field), -1.0)
            if chosen_amount_field is not None
            else -1.0
        )
        for _, e_attrs in edge_approvers_by_src.get(nid, ()):
            if node_amt < 0.0 and e_attrs.get("approved_amount") is not None:
                node_amt = _to_float(e_attrs.get("approved_amount"), -1.0)

        for idx in range(len(seq_approvers) - 1):
            if seq_approvers[idx] != seq_approvers[idx + 1]:
                chain_transitions[(seq_approvers[idx], seq_approvers[idx + 1])] += 1

        for app_id in seq_approvers:
            approvers.add(app_id)
            approver_totals[app_id] += 1
            if node_amt >= 0.0:
                approver_amounts[app_id].append(node_amt)
            text_parts = [str(node["display_name"])]
            for raw_k, raw_v in attrs.items():
                k_str = str(raw_k)
                if raw_v is None or isinstance(raw_v, (dict, list, bool)):
                    continue
                if _is_conditioning_attr_key(k_str, excluded_exact=excluded_keys):
                    v_low = str(raw_v).strip().lower()
                    if 1 <= len(v_low) <= 64:
                        approved_by_feature[k_str.lower()][v_low][app_id] += 1
                        text_parts.append(v_low)
            for tok in {
                w
                for w in _WORD_RE.findall(" ".join(text_parts).lower())
                if len(w) >= 3 and not w.isdigit()
            }:
                token_to_approver[tok][app_id] += 1

    if not approvers:
        return None

    amount_tiers: list[dict[str, Any]] = []
    for app_id, amts in sorted(approver_amounts.items()):
        ordered = sorted(amts)
        p95_idx = min(len(ordered) - 1, max(0, math.ceil(0.95 * len(ordered)) - 1))
        amount_tiers.append(
            {
                "approver": app_id,
                "min_amount": round(ordered[0], 2),
                "p95_amount": round(ordered[p95_idx], 2),
                "max_amount": round(ordered[-1], 2),
                "count": len(ordered),
            }
        )
    amount_tiers.sort(
        key=lambda t: (float(t["max_amount"]), float(t["p95_amount"]), str(t["approver"]))
    )

    transitions: list[dict[str, Any]] = [
        {"from": src, "to": dst, "count": cnt}
        for (src, dst), cnt in sorted(chain_transitions.items())
    ]
    if not transitions:
        for app_id in sorted(approvers):
            transitions.append(
                {"from": "Submitted", "to": app_id, "count": approver_totals[app_id]}
            )

    return {
        "process_id": f"proc_approval_{nt_slug[:77]}",
        "process_name": f"{node_type} Sign-Off & Approval Chain",
        "process_type": "APPROVAL_CHAIN",
        "plain_english": (
            f"Mined from {len(nodes)} {node_type} records and {total_approval_edges} approval "
            f"edge(s) across {len(approvers)} approver authority tier(s)."
        ),
        "stages": [
            {"approver": app_id, "approval_count": approver_totals[app_id]}
            for app_id in sorted(approvers)
        ],
        "transitions": transitions,
        "model_config": {
            "model_type": "empirical_approval_chain",
            "node_type": node_type,
            "node_type_slug": nt_slug,
            "approvers": sorted(approvers),
            "approver_totals": dict(approver_totals),
            "amount_field": chosen_amount_field,
            "amount_tiers": amount_tiers,
            "approved_by_feature": {
                k: {val: dict(cnts) for val, cnts in sorted(val_map.items())}
                for k, val_map in sorted(approved_by_feature.items())
            },
            "token_to_approver": {
                tok: dict(cnts) for tok, cnts in list(sorted(token_to_approver.items()))[:256]
            },
        },
        "anomalies": field_anomalies,
        "empirical_support": len(nodes) + total_approval_edges,
        "anomalies_detected": len(field_anomalies),
    }


def cap_candidate_process_maps(
    candidate_processes: Sequence[dict[str, Any]],
    *,
    max_active: int = _MAX_ACTIVE_PROCESS_MAPS,
) -> list[dict[str, Any]]:
    """Bound discovered process maps deterministically (`<= 256`), preserving legacy maps first."""
    if max_active < 1:
        raise ValueError(f"max_active must be >= 1, got {max_active}")

    by_id: dict[str, dict[str, Any]] = {}
    for pm in candidate_processes:
        pid = str(pm["process_id"])
        existing = by_id.get(pid)
        if existing is None or (
            int(pm.get("empirical_support", 0)),
            str(pm.get("plain_english", "")),
        ) > (
            int(existing.get("empirical_support", 0)),
            str(existing.get("plain_english", "")),
        ):
            by_id[pid] = pm

    legacy = sorted(
        (pm for pid, pm in by_id.items() if pid in _LEGACY_PROCESS_IDS),
        key=lambda item: str(item["process_id"]),
    )
    open_domain = sorted(
        (pm for pid, pm in by_id.items() if pid not in _LEGACY_PROCESS_IDS),
        key=lambda item: (-int(item.get("empirical_support", 0)), str(item["process_id"])),
    )
    selected = [*legacy, *open_domain][:max_active]
    return sorted(selected, key=lambda item: str(item["process_id"]))


def mine_and_backtest_company_brain(
    pool: ConnectionCheckoutPool,
    tenant_id: str,
    *,
    actor: str = "miner:two_tier_hybrid",
    access_scopes: Sequence[str] = ("org:default",),
    run_backtest: bool = True,
) -> BrainMineAndBacktestResult:
    """Mine Tier-1/Tier-2 graph into DRAFT rules & process maps preserving reviewed decisions."""
    t0 = time.perf_counter()
    tid = validate_tenant_slug(tenant_id)
    scopes = validate_access_scopes(access_scopes)
    default_write_scope = "org:default" if "org:default" in scopes else scopes[0]

    nodes_by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
    node_ext_by_id: dict[str, str] = {}
    edges_by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
    policy_docs: list[dict[str, Any]] = []
    waiver_evidence_docs: list[dict[str, Any]] = []
    opp_tasks: dict[str, list[dict[str, Any]]] = defaultdict(list)

    # Stage 1: Bounded read-only load with SQL-side doc_type pushdown (never slurps Email bodies)
    with tenant_transaction(
        pool,
        tid,
        read_only=True,
        access_scopes=scopes,
        statement_timeout="10s",
    ) as (_, cur):
        cur.execute(
            """
            SELECT node_id, node_type, external_id, display_name, attributes, access_scope
              FROM graphlode_brain.nodes
             WHERE tenant_id = %s
             ORDER BY node_id ASC
             LIMIT %s;
            """,
            (tid, _MAX_MINER_NODES),
        )
        for nid, ntype, ext_id, dname, attrs, ascope in cur.fetchall():
            nid_s = str(nid)
            ext_s = str(ext_id)
            node_ext_by_id[nid_s] = ext_s
            nodes_by_type[str(ntype)].append(
                {
                    "node_id": nid_s,
                    "node_type": str(ntype),
                    "external_id": ext_s,
                    "display_name": str(dname),
                    "attributes": dict(attrs or {}),
                    "access_scope": str(ascope),
                }
            )

        cur.execute(
            """
            SELECT edge_id, src_node_id, dst_node_id, edge_type, attributes
              FROM graphlode_brain.edges
             WHERE tenant_id = %s
             ORDER BY edge_id ASC
             LIMIT %s;
            """,
            (tid, _MAX_MINER_EDGES),
        )
        for eid, src, dst, etype, attrs in cur.fetchall():
            edges_by_type[str(etype)].append(
                {
                    "edge_id": str(eid),
                    "src_node_id": str(src),
                    "dst_node_id": str(dst),
                    "edge_type": str(etype),
                    "attributes": dict(attrs or {}),
                }
            )

        cur.execute(
            """
            SELECT evidence_id,
                   doc_type,
                   external_id,
                   title,
                   CASE
                       WHEN doc_type IN (
                           'KnowledgeDoc', 'ContractClause', 'PolicyDoc', 'SOP', 'Runbook'
                       )
                       THEN body_text
                       ELSE ''
                   END AS body_text,
                   linked_node_id,
                   metadata,
                   access_scope
              FROM graphlode_brain.evidence_docs
             WHERE tenant_id = %s
               AND (
                   doc_type IN (
                       'KnowledgeDoc', 'ContractClause', 'PolicyDoc', 'SOP', 'Runbook',
                       'WaiverNote', 'ChatterNote', 'TaskNote'
                   )
                   OR (
                       linked_node_id IS NOT NULL
                       AND doc_type NOT IN ('Email', 'EmailMessage', 'VoiceCallTranscript')
                   )
               )
             ORDER BY evidence_id ASC
             LIMIT %s;
            """,
            (tid, _MAX_MINER_DOCS),
        )
        for ev_id, dtype, ext_id, title, body, linked, meta, ascope in cur.fetchall():
            rec = {
                "evidence_id": str(ev_id),
                "doc_type": str(dtype),
                "external_id": str(ext_id),
                "title": str(title or ""),
                "body_text": str(body or ""),
                "linked_node_id": str(linked) if linked is not None else None,
                "metadata": dict(meta or {}),
                "access_scope": str(ascope),
            }
            if dtype in {"KnowledgeDoc", "ContractClause", "PolicyDoc", "SOP", "Runbook"}:
                policy_docs.append(rec)
            elif dtype in {"WaiverNote", "ChatterNote"}:
                waiver_evidence_docs.append(rec)
            elif linked:
                opp_tasks[str(linked)].append(rec)

    product_catalog = sorted(
        [(n["external_id"], n["display_name"]) for n in nodes_by_type.get("Product", ())],
        key=lambda item: -len(item[1]),
    )
    line_edges = [
        e["attributes"] for etype in CANONICAL_LINE_ITEM_EDGES for e in edges_by_type.get(etype, ())
    ]

    candidate_rules: list[dict[str, Any]] = []
    waiver_policy_docs: list[dict[str, Any]] = []
    prose_conflicts_found = 0

    for doc in policy_docs:
        title = doc["title"]
        body = doc["body_text"]
        doc_scope = str(doc["access_scope"])
        t_low = title.lower()
        b_low = body.lower()

        if t_low.startswith("competitor:"):
            continue

        clauses = _split_numbered_clauses(body)
        prod_hits = _find_catalog_products_in_text(body, product_catalog)

        # Independent extractors (co-located policies in one document are ALL extracted!)
        if "competing offer" in t_low or (
            "competing offer" in b_low and "beyond our standard" in b_low
        ):
            waiver_policy_docs.append(doc)

        # 1. Tiered Discount Cap (+ PROSE_VS_DATA_CONFLICT detection)
        if ("discount" in t_low or "pricing" in t_low) and _TIER_DISCOUNT_RE.search(body):
            prose_tiers: list[dict[str, float]] = []
            prose_has_currency = False
            for m in _TIER_DISCOUNT_RE.finditer(body):
                pct = _to_float(m.group(1), -1.0)
                val = _to_float(m.group(3).replace(",", ""), -1.0)
                if pct < 0.0 or pct > 100.0 or val < 0.0:
                    continue
                if m.group(2).strip():
                    prose_has_currency = True
                prose_tiers.append({"min_value": val, "max_allowed": pct})
            prose_tiers.sort(key=lambda t: t["min_value"])
            prose_tiers = prose_tiers[:32]

            if prose_tiers:
                prose_basis = "line_total" if prose_has_currency else "quantity"
                prose_ast = {
                    "op": "tiered_cap",
                    "collection_path": "line_items",
                    "group_by": "product_id",
                    "basis": prose_basis,
                    "value_field": "discount_pct",
                    "base_max": 0.0,
                    "tiers": prose_tiers,
                    "waivable_by_tag": "competing_offer_waiver",
                    "cross_check_catalog_list_price": True,
                }
                conflict_payload: dict[str, Any] | None = None
                source_kind = "DOCUMENT_MINED"

                if prose_basis == "line_total" and len(line_edges) >= 20:
                    eval_total = _evaluate_discount_tiers_on_edges(
                        prose_tiers, line_edges, "line_total"
                    )
                    eval_qty = _evaluate_discount_tiers_on_edges(
                        prose_tiers, line_edges, "quantity"
                    )
                    if (
                        eval_qty["exact_match_pct"] - eval_total["exact_match_pct"] >= 25.0
                        and eval_qty["exact_match_pct"] >= 70.0
                    ):
                        prose_conflicts_found += 1
                        source_kind = "HYBRID_RECONCILED"
                        empirical_ast = {**prose_ast, "basis": "quantity"}
                        conflict_payload = {
                            "conflict_type": "PROSE_UNIT_TYPO_VS_EMPIRICAL_DATA",
                            "prose_predicate": prose_ast,
                            "empirical_predicate": empirical_ast,
                            "prose_fit_pct": eval_total["exact_match_pct"],
                            "empirical_fit_pct": eval_qty["exact_match_pct"],
                            "sample_size": len(line_edges),
                            "resolution_status": "UNRESOLVED",
                        }

                tier_desc = ", ".join(
                    f"{t['max_allowed']:.0f}% at >={t['min_value']:.0f}" for t in prose_tiers
                )
                candidate_rules.append(
                    {
                        "rule_id": f"rule_disc_{_slug(doc['external_id'], 40)}",
                        "rule_kind": "MUTATION_GUARD",
                        "rule_tag": "volume_discount_cap",
                        "rule_title": f"Tiered Discount Cap ({title or doc['external_id']})",
                        "plain_english": (
                            f"Line-item discounts must not exceed standard tiers ({tier_desc}; "
                            f"0% below lowest tier), unless waived by verified internal evidence."
                        ),
                        "severity": "BLOCK",
                        "ast_predicate": prose_ast,
                        "source_kind": source_kind,
                        "source_doc_id": doc["external_id"],
                        "evidence_refs": [
                            {
                                "evidence_id": doc["evidence_id"],
                                "external_id": doc["external_id"],
                                "title": title,
                                "excerpt": body[:450].strip(),
                            }
                        ],
                        "prose_vs_data_conflict": conflict_payload,
                        "access_scope": doc_scope,
                    }
                )

        # 2. Mandatory Bundle (catalog-grounded)
        if ("mandatory" in t_low or "bundle" in t_low) and clauses and len(prod_hits) >= 2:
            for idx, clause in enumerate(clauses, start=1):
                clean = _strip_md(clause)
                first_two = ". ".join(clean.split(". ")[:2])
                hits = _find_catalog_products_in_text(first_two, product_catalog)
                if len(hits) < 2:
                    hits = _find_catalog_products_in_text(clean, product_catalog)
                if len(hits) < 2:
                    continue
                anchor_id, anchor_name, _ = hits[0]
                reqs = [(pid, pname) for pid, pname, _ in hits[1:] if pid != anchor_id]
                if not reqs:
                    continue
                candidate_rules.append(
                    {
                        "rule_id": f"rule_bundle_{_slug(anchor_name, 36)}",
                        "rule_kind": "MUTATION_GUARD",
                        "rule_tag": "mandatory_bundle",
                        "rule_title": f"Mandatory Bundle: {anchor_name}",
                        "plain_english": (
                            f"Any transaction including {anchor_name} must also include "
                            f"{' and '.join(p[1] for p in reqs)}."
                        ),
                        "severity": "BLOCK",
                        "ast_predicate": {
                            "op": "collection_requires",
                            "collection_path": "line_items",
                            "id_field": "product_id",
                            "anchor_id": anchor_id,
                            "required_ids": [p[0] for p in reqs[:64]],
                        },
                        "source_kind": "DOCUMENT_MINED",
                        "source_doc_id": doc["external_id"],
                        "evidence_refs": [
                            {
                                "evidence_id": doc["evidence_id"],
                                "external_id": doc["external_id"],
                                "title": title,
                                "clause_index": idx,
                                "excerpt": clean[:360],
                            }
                        ],
                        "prose_vs_data_conflict": None,
                        "access_scope": doc_scope,
                    }
                )

        # 3. Product Exclusion (catalog-grounded)
        if (
            ("exclusion" in t_low or "incompatib" in t_low or "conflict" in t_low)
            and clauses
            and len(prod_hits) >= 2
        ):
            for idx, clause in enumerate(clauses, start=1):
                clean = _strip_md(clause)
                first_sent = clean.split(". ")[0]
                hits = _find_catalog_products_in_text(first_sent, product_catalog)
                if len(hits) < 2:
                    hits = _find_catalog_products_in_text(clean, product_catalog)
                if len(hits) < 2:
                    continue
                pa_id, pa_name, _ = hits[0]
                pb_id, pb_name, _ = hits[1]
                if pa_id == pb_id:
                    continue
                candidate_rules.append(
                    {
                        "rule_id": f"rule_excl_{_slug(pa_name, 20)}_{_slug(pb_name, 20)}",
                        "rule_kind": "MUTATION_GUARD",
                        "rule_tag": "product_exclusion",
                        "rule_title": f"Incompatible Pair: {pa_name} + {pb_name}",
                        "plain_english": (
                            f"{pa_name} and {pb_name} are incompatible and cannot "
                            "be quoted together."
                        ),
                        "severity": "BLOCK",
                        "ast_predicate": {
                            "op": "collection_forbids_pair",
                            "collection_path": "line_items",
                            "id_field": "product_id",
                            "item_a_id": pa_id,
                            "item_b_id": pb_id,
                        },
                        "source_kind": "DOCUMENT_MINED",
                        "source_doc_id": doc["external_id"],
                        "evidence_refs": [
                            {
                                "evidence_id": doc["evidence_id"],
                                "external_id": doc["external_id"],
                                "title": title,
                                "clause_index": idx,
                                "excerpt": clean[:360],
                            }
                        ],
                        "prose_vs_data_conflict": None,
                        "access_scope": doc_scope,
                    }
                )

        # 4. Product Quantity Cap (catalog-grounded)
        if (
            ("quantity limit" in t_low or "purchase limit" in t_low or "order limit" in t_low)
            and clauses
            and prod_hits
        ):
            for idx, clause in enumerate(clauses, start=1):
                clean = _strip_md(clause)
                hits = _find_catalog_products_in_text(clean, product_catalog)
                if not hits:
                    continue
                pid, pname, _ = hits[0]
                cap_val: int | None = None
                for pat in _QTY_CAP_PATTERNS:
                    qty_match = pat.search(clean)
                    if qty_match:
                        cap_val = int(qty_match.group(1))
                        break
                if cap_val is None or cap_val <= 0:
                    continue
                candidate_rules.append(
                    {
                        "rule_id": f"rule_qtycap_{_slug(pname, 36)}",
                        "rule_kind": "MUTATION_GUARD",
                        "rule_tag": "product_quantity_cap",
                        "rule_title": f"Quantity Cap: {pname} (<= {cap_val} units)",
                        "plain_english": (
                            f"Transactions for {pname} must not exceed {cap_val} units."
                        ),
                        "severity": "BLOCK",
                        "ast_predicate": {
                            "op": "collection_qty_cap",
                            "collection_path": "line_items",
                            "id_field": "product_id",
                            "target_id": pid,
                            "qty_field": "quantity",
                            "max_qty": cap_val,
                        },
                        "source_kind": "DOCUMENT_MINED",
                        "source_doc_id": doc["external_id"],
                        "evidence_refs": [
                            {
                                "evidence_id": doc["evidence_id"],
                                "external_id": doc["external_id"],
                                "title": title,
                                "clause_index": idx,
                                "excerpt": clean[:340],
                            }
                        ],
                        "prose_vs_data_conflict": None,
                        "access_scope": doc_scope,
                    }
                )

        # 5. Approval Gate (multi-currency, multi-tier via finditer, exact gt vs gte)
        for gate_idx, gate_match in enumerate(_APPROVAL_GATE_RE.finditer(body), start=1):
            cmp_raw = gate_match.group(1).strip().lower()
            cmp_op = "gte" if cmp_raw in {">=", "at least"} else "gt"
            curr_prefix = gate_match.group(2)
            curr_code = _resolve_currency_code(curr_prefix)
            threshold = _to_float(gate_match.group(3).replace(",", ""), -1.0)
            if threshold < 0.0:
                continue
            approver_raw = _slug(gate_match.group(4), 32).upper()
            ast_gate: dict[str, Any] = {
                "op": "approval_gate",
                "metric_path": ["total_amount"],
                "cmp": cmp_op,
                "threshold": threshold,
                "required_approver_roles": [approver_raw],
                "waivable_by_tag": "contract_waiver",
            }
            if curr_code is not None:
                ast_gate["currency"] = curr_code
            sym = curr_code or curr_prefix.strip()
            candidate_rules.append(
                {
                    "rule_id": (
                        f"rule_approval_{_slug(doc['external_id'], 32)}"
                        + (f"_{gate_idx}" if gate_idx > 1 else "")
                    ),
                    "rule_kind": "MUTATION_GUARD",
                    "rule_tag": "approval_threshold_gate",
                    "rule_title": (
                        f"Approval Gate ({'>=' if cmp_op == 'gte' else '>'} {sym} {threshold:,.2f})"
                    ),
                    "plain_english": (
                        f"Amounts {'>=' if cmp_op == 'gte' else 'exceeding'} "
                        f"{sym} {threshold:,.2f} require {approver_raw} approval."
                    ),
                    "severity": "BLOCK",
                    "ast_predicate": ast_gate,
                    "source_kind": "DOCUMENT_MINED",
                    "source_doc_id": doc["external_id"],
                    "evidence_refs": [
                        {
                            "evidence_id": doc["evidence_id"],
                            "external_id": doc["external_id"],
                            "title": title,
                            "excerpt": body[:360].strip(),
                        }
                    ],
                    "prose_vs_data_conflict": None,
                    "access_scope": doc_scope,
                }
            )

    for wdoc in waiver_policy_docs:
        candidate_rules.append(
            {
                "rule_id": f"rule_waiver_{_slug(wdoc['external_id'], 36)}",
                "rule_kind": "MUTATION_GUARD",
                "rule_tag": "competing_offer_waiver",
                "rule_title": f"Exception Policy: {wdoc['title'] or wdoc['external_id']}",
                "plain_english": (
                    "Standard discount caps may be waived only with DB-verified, entity-linked "
                    "internal staff evidence."
                ),
                "severity": "WAIVER",
                "ast_predicate": {
                    "op": "waiver_policy",
                    "target_rule_tags": ["volume_discount_cap"],
                    "require_internal_staff": True,
                    "allowed_doc_types": ["WaiverNote", "Email"],
                    "max_age_days": 90,
                },
                "source_kind": "DOCUMENT_MINED",
                "source_doc_id": wdoc["external_id"],
                "evidence_refs": [
                    {
                        "evidence_id": wdoc["evidence_id"],
                        "external_id": wdoc["external_id"],
                        "title": wdoc["title"],
                        "excerpt": wdoc["body_text"][:420].strip(),
                    }
                ],
                "prose_vs_data_conflict": None,
                "access_scope": str(wdoc["access_scope"]),
            }
        )

    if any(
        d["doc_type"] == "WaiverNote" and d["metadata"].get("author_is_internal_staff") is True
        for d in waiver_evidence_docs
    ):
        candidate_rules.append(
            {
                "rule_id": "rule_waiver_internal_commercial",
                "rule_kind": "MUTATION_GUARD",
                "rule_tag": "contract_waiver",
                "rule_title": "Verified Internal Commercial Waiver Policy",
                "plain_english": (
                    "Approval threshold gates may be waived only when backed by a DB-verified, "
                    "entity-linked internal-staff WaiverNote within its valid window."
                ),
                "severity": "WAIVER",
                "ast_predicate": {
                    "op": "waiver_policy",
                    "target_rule_tags": ["approval_threshold_gate"],
                    "require_internal_staff": True,
                    "allowed_doc_types": ["WaiverNote"],
                },
                "source_kind": "EMPIRICAL_MINED",
                "source_doc_id": None,
                "evidence_refs": [],
                "prose_vs_data_conflict": None,
                "access_scope": default_write_scope,
            }
        )

    if nodes_by_type or policy_docs:
        candidate_rules.append(
            {
                "rule_id": "rule_privacy_customer_isolation",
                "rule_kind": "ACCESS_GUARD",
                "rule_tag": "data_access_isolation",
                "rule_title": "External Customer Isolation & Internal Doc Guard",
                "plain_english": (
                    "Blocks external callers from inspecting other customers' records, internal "
                    "Lead/User objects, or any evidence document not explicitly confirmed Public."
                ),
                "severity": "BLOCK",
                "ast_predicate": {
                    "op": "access_scope_check",
                    "external_roles": ["EXTERNAL_CUSTOMER", "PORTAL_USER"],
                    "blocked_node_types": ["Lead", "User"],
                    "enforce_internal_doc_flag": True,
                },
                "source_kind": "EMPIRICAL_MINED",
                "source_doc_id": None,
                "evidence_refs": [],
                "prose_vs_data_conflict": None,
                "access_scope": default_write_scope,
            }
        )

    field_anomalies_by_type = detect_field_contradictions(nodes_by_type)
    total_field_contradictions = sum(len(v) for v in field_anomalies_by_type.values())
    claimed_anomaly_types: set[str] = set()

    candidate_processes: list[dict[str, Any]] = []
    if nodes_by_type.get("Opportunity"):
        proc_pipe = _mine_sales_pipeline_process(
            nodes_by_type["Opportunity"],
            opp_tasks,
            field_anomalies_by_type.get("Opportunity", []),
        )
        claimed_anomaly_types.add("Opportunity")
        candidate_processes.append(proc_pipe)
        candidate_rules.append(
            {
                "rule_id": "rule_stage_activity_alignment",
                "rule_kind": "WORKFLOW_GUARD",
                "rule_tag": "stage_activity_alignment",
                "rule_title": "Sales Pipeline Stage vs. Active Tasks Alignment",
                "plain_english": (
                    f"Flags Opportunities whose recorded stage contradicts active task signatures "
                    f"({proc_pipe['anomalies_detected']} historical anomalies flagged)."
                ),
                "severity": "WARN",
                "ast_predicate": {
                    "op": "workflow_stage_check",
                    "process_id": proc_pipe["process_id"],
                    "min_log_odds_margin": 4.0,
                },
                "source_kind": "EMPIRICAL_MINED",
                "source_doc_id": None,
                "evidence_refs": [],
                "prose_vs_data_conflict": None,
                "access_scope": default_write_scope,
            }
        )

    service_nodes = [*nodes_by_type.get("Case", ()), *nodes_by_type.get("WorkEvent", ())]
    if service_nodes:
        svc_edges = [
            *edges_by_type.get("CASE_HANDOFF_ASSIGNMENT", ()),
            *edges_by_type.get("LOGGED_TIME", ()),
        ]
        svc_anoms = [
            *field_anomalies_by_type.get("Case", []),
            *field_anomalies_by_type.get("WorkEvent", []),
        ]
        claimed_anomaly_types.update({"Case", "WorkEvent"})
        candidate_processes.append(
            _mine_service_routing_process(service_nodes, svc_edges, svc_anoms)
        )

    if nodes_by_type.get("Territory") or nodes_by_type.get("Lead"):
        opp_owners = {
            n["external_id"]: str(n["attributes"].get("owner_id") or "")
            for n in nodes_by_type.get("Opportunity", ())
        }
        claimed_anomaly_types.add("Lead")
        candidate_processes.append(
            _mine_lead_routing_process(
                nodes_by_type.get("Territory", []),
                edges_by_type.get("IN_TERRITORY", []),
                node_ext_by_id,
                opp_owners,
                nodes_by_type.get("Quote", []),
                nodes_by_type.get("Lead", []),
                field_anomalies_by_type.get("Lead", []),
            )
        )

    if nodes_by_type.get("Agreement"):
        claimed_anomaly_types.add("Agreement")
        candidate_processes.append(
            _mine_agreement_approval_process(
                nodes_by_type["Agreement"],
                nodes_by_type.get("WorkEvent", []),
                waiver_evidence_docs,
                field_anomalies_by_type.get("Agreement", []),
            )
        )

    if nodes_by_type.get("Quote"):
        claimed_anomaly_types.add("Quote")
        quote_approval_edges = [
            edge for etype in sorted(_APPROVAL_EDGE_TYPES) for edge in edges_by_type.get(etype, ())
        ]
        candidate_processes.append(
            _mine_commercial_quote_approval_process(
                nodes_by_type["Quote"],
                candidate_rules,
                quote_approval_edges,
                node_ext_by_id,
                field_anomalies_by_type.get("Quote", []),
            )
        )

    # Whole-company open-domain process discovery across arbitrary operational node_types (>= 5)
    for node_type in sorted(nodes_by_type):
        if node_type in _LEGACY_COVERED_NODE_TYPES:
            continue
        typed_nodes = nodes_by_type[node_type]
        if len(typed_nodes) < _MIN_OPEN_DOMAIN_NODES:
            continue
        nt_slug = _node_type_slug(node_type)
        nt_anoms = field_anomalies_by_type.get(node_type, [])
        anoms_attached = False

        stage_key = _select_stage_attr_key(node_type, typed_nodes)
        if stage_key is not None:
            candidate_processes.append(
                _mine_open_stage_workflow_process(
                    node_type,
                    nt_slug,
                    typed_nodes,
                    stage_key,
                    opp_tasks,
                    nt_anoms,
                )
            )
            claimed_anomaly_types.add(node_type)
            anoms_attached = True

        handoff_pm = _mine_open_handoff_routing_process(
            node_type,
            nt_slug,
            typed_nodes,
            edges_by_type,
            node_ext_by_id,
            opp_tasks,
            [] if anoms_attached else nt_anoms,
        )
        if handoff_pm is not None:
            candidate_processes.append(handoff_pm)
            if not anoms_attached and nt_anoms:
                claimed_anomaly_types.add(node_type)
                anoms_attached = True

        approval_pm = _mine_open_approval_chain_process(
            node_type,
            nt_slug,
            typed_nodes,
            edges_by_type,
            node_ext_by_id,
            [] if anoms_attached else nt_anoms,
        )
        if approval_pm is not None:
            candidate_processes.append(approval_pm)
            if not anoms_attached and nt_anoms:
                claimed_anomaly_types.add(node_type)
                anoms_attached = True

    unclaimed_anoms: list[dict[str, Any]] = []
    for ntype, anoms in sorted(field_anomalies_by_type.items()):
        if ntype not in claimed_anomaly_types:
            unclaimed_anoms.extend(anoms)
    if unclaimed_anoms:
        candidate_processes.append(
            {
                "process_id": "proc_data_hygiene_contradictions",
                "process_name": "Operational Data Contradictions Audit",
                "process_type": "STAGE_WORKFLOW",
                "plain_english": (
                    f"Detected {len(unclaimed_anoms)} field-level contradictions across ingested "
                    f"records requiring customer confirmation."
                ),
                "stages": [],
                "transitions": [],
                "model_config": {"detector": "field_contradiction_v1"},
                "anomalies": unclaimed_anoms,
                "empirical_support": sum(
                    int(a.get("contradiction_count", 0)) for a in unclaimed_anoms
                ),
                "anomalies_detected": len(unclaimed_anoms),
            }
        )

    candidate_processes = cap_candidate_process_maps(
        candidate_processes,
        max_active=_MAX_ACTIVE_PROCESS_MAPS,
    )

    # Deterministic per-base-id deduplication (never shifts on unrelated earlier rule additions)
    dedup_rules: list[dict[str, Any]] = []
    base_counts: Counter[str] = Counter()
    for rule in candidate_rules:
        base_rid = str(rule["rule_id"])
        base_counts[base_rid] += 1
        final_rid = (
            base_rid if base_counts[base_rid] == 1 else f"{base_rid[:88]}_{base_counts[base_rid]}"
        )
        dedup_rules.append({**rule, "rule_id": final_rid})

    # Stage 2: Atomic LOCK_DOMAIN_METADATA commit of rules + processes + MINING_COMPLETED audit
    rules_upserted = 0
    rules_preserved = 0
    procs_upserted = 0
    procs_preserved = 0

    with tenant_transaction(
        pool,
        tid,
        access_scopes=scopes,
        advisory_lock_domain=LOCK_DOMAIN_METADATA,
        statement_timeout="10s",
        commit=True,
    ) as (_, cur):
        cur.execute(
            """
            SELECT process_id
              FROM graphlode_brain.process_maps
             WHERE tenant_id = %s
               AND access_scope = %s
               AND status = 'CUSTOMER_APPROVED'
             ORDER BY process_id ASC;
            """,
            (tid, default_write_scope),
        )
        approved_pids = {str(r[0]) for r in cur.fetchall()}

        cand_by_id: dict[str, dict[str, Any]] = {}
        for pm in candidate_processes:
            cand_by_id[str(pm["process_id"])] = pm

        approved_outside_candidates = approved_pids - set(cand_by_id.keys())
        approved_in_candidates = [
            pm for pid, pm in sorted(cand_by_id.items()) if pid in approved_pids
        ]
        unapproved_candidates = [pm for pid, pm in cand_by_id.items() if pid not in approved_pids]
        remaining_total_slots = max(
            0,
            _MAX_ACTIVE_PROCESS_MAPS - len(approved_outside_candidates),
        )
        remaining_unapproved_slots = max(0, remaining_total_slots - len(approved_in_candidates))
        capped_unapproved = (
            cap_candidate_process_maps(
                unapproved_candidates,
                max_active=remaining_unapproved_slots,
            )
            if remaining_unapproved_slots > 0
            else []
        )
        effective_processes = sorted(
            [*approved_in_candidates, *capped_unapproved],
            key=lambda item: str(item["process_id"]),
        )
        kept_pids = [str(pm["process_id"]) for pm in effective_processes]

        cur.execute(
            """
            DELETE FROM graphlode_brain.process_maps
             WHERE tenant_id = %s
               AND access_scope = %s
               AND status = 'DRAFT'
               AND NOT (process_id = ANY(%s::TEXT[]));
            """,
            (tid, default_write_scope, kept_pids),
        )

        for pm in effective_processes:
            cur.execute(
                """
                INSERT INTO graphlode_brain.process_maps (
                    tenant_id, process_id, process_name, process_type, plain_english,
                    stages, transitions, model_config, anomalies,
                    empirical_support, anomalies_detected, access_scope, status
                )
                VALUES (
                    %s, %s, %s, %s, %s,
                    %s::jsonb, %s::jsonb, %s::jsonb, %s::jsonb,
                    %s, %s, %s, 'DRAFT'
                )
                ON CONFLICT (tenant_id, process_id) DO UPDATE
                   SET process_name       = EXCLUDED.process_name,
                       process_type       = EXCLUDED.process_type,
                       plain_english      = EXCLUDED.plain_english,
                       stages             = EXCLUDED.stages,
                       transitions        = EXCLUDED.transitions,
                       model_config       = EXCLUDED.model_config,
                       anomalies          = EXCLUDED.anomalies,
                       empirical_support  = EXCLUDED.empirical_support,
                       anomalies_detected = EXCLUDED.anomalies_detected
                 WHERE graphlode_brain.process_maps.status = 'DRAFT'
                RETURNING status;
                """,
                (
                    tid,
                    pm["process_id"],
                    pm["process_name"],
                    pm["process_type"],
                    pm["plain_english"],
                    json.dumps(pm["stages"], allow_nan=False, default=str),
                    json.dumps(pm["transitions"], allow_nan=False, default=str),
                    json.dumps(pm["model_config"], allow_nan=False, default=str),
                    json.dumps(pm["anomalies"], allow_nan=False, default=str),
                    pm["empirical_support"],
                    pm["anomalies_detected"],
                    default_write_scope,
                ),
            )
            if cur.fetchone() is not None:
                procs_upserted += 1
            else:
                procs_preserved += 1

        for rule in sorted(dedup_rules, key=lambda item: str(item["rule_id"])):
            cur.execute(
                """
                INSERT INTO graphlode_brain.mined_rules (
                    tenant_id, rule_id, rule_kind, rule_tag, rule_title, plain_english,
                    severity, ast_predicate, source_kind, source_doc_id, evidence_refs,
                    prose_vs_data_conflict, access_scope, status
                )
                VALUES (
                    %s, %s, %s, %s, %s, %s,
                    %s, %s::jsonb, %s, %s, %s::jsonb,
                    %s::jsonb, %s, 'DRAFT'
                )
                ON CONFLICT (tenant_id, rule_id) DO UPDATE
                   SET rule_kind              = EXCLUDED.rule_kind,
                       rule_tag               = EXCLUDED.rule_tag,
                       rule_title             = EXCLUDED.rule_title,
                       plain_english          = EXCLUDED.plain_english,
                       severity               = EXCLUDED.severity,
                       ast_predicate          = EXCLUDED.ast_predicate,
                       source_kind            = EXCLUDED.source_kind,
                       source_doc_id          = EXCLUDED.source_doc_id,
                       evidence_refs          = EXCLUDED.evidence_refs,
                       prose_vs_data_conflict = EXCLUDED.prose_vs_data_conflict
                 WHERE graphlode_brain.mined_rules.status = 'DRAFT'
                RETURNING status;
                """,
                (
                    tid,
                    rule["rule_id"],
                    rule["rule_kind"],
                    rule["rule_tag"],
                    rule["rule_title"],
                    rule["plain_english"],
                    rule["severity"],
                    json.dumps(rule["ast_predicate"], allow_nan=False, default=str),
                    rule["source_kind"],
                    rule["source_doc_id"],
                    json.dumps(rule["evidence_refs"], allow_nan=False, default=str),
                    json.dumps(rule["prose_vs_data_conflict"], allow_nan=False, default=str)
                    if rule["prose_vs_data_conflict"] is not None
                    else None,
                    rule["access_scope"],
                ),
            )
            if cur.fetchone() is not None:
                rules_upserted += 1
            else:
                rules_preserved += 1

        audit_seq, entry_hash = append_brain_audit_event(
            cur,
            tenant_id=tid,
            event_type="MINING_COMPLETED",
            actor=actor,
            subject_id=tid,
            verdict="DRAFT_READY_FOR_CUSTOMER_REVIEW",
            payload={
                "rules_upserted": rules_upserted,
                "rules_preserved_reviewed": rules_preserved,
                "processes_upserted": procs_upserted,
                "processes_preserved_reviewed": procs_preserved,
                "prose_vs_data_conflicts": prose_conflicts_found,
                "field_contradictions_detected": total_field_contradictions,
            },
        )

    records_backtested = 0
    p50_ms = 0.0
    p95_ms = 0.0
    if run_backtest:
        _, records_backtested, p50_ms, p95_ms = backtest_mined_rules_savepoint(
            pool,
            tid,
            access_scopes=scopes,
            include_draft=True,
        )
        with tenant_transaction(
            pool,
            tid,
            access_scopes=scopes,
            advisory_lock_domain=LOCK_DOMAIN_METADATA,
            commit=True,
        ) as (_, cur):
            audit_seq, entry_hash = append_brain_audit_event(
                cur,
                tenant_id=tid,
                event_type="BACKTEST_COMPLETED",
                actor=actor,
                subject_id=tid,
                verdict="BACKTEST_UPDATED",
                payload={
                    "records_backtested": records_backtested,
                    "savepoint_p50_ms": p50_ms,
                    "savepoint_p95_ms": p95_ms,
                },
            )

    seeded_skills = seed_company_domain_skills(
        pool,
        tid,
        actor=actor,
        access_scopes=scopes,
    )
    invalidate_tenant_guard_cache(tid)

    wall_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return BrainMineAndBacktestResult(
        tenant_id=tid,
        rules_upserted=rules_upserted,
        rules_preserved_reviewed=rules_preserved,
        processes_upserted=procs_upserted,
        processes_preserved_reviewed=procs_preserved,
        prose_vs_data_conflicts=prose_conflicts_found,
        field_contradictions_detected=total_field_contradictions,
        records_backtested=records_backtested,
        savepoint_p50_ms=p50_ms,
        savepoint_p95_ms=p95_ms,
        audit_seq=audit_seq,
        entry_hash=entry_hash,
        wall_ms=wall_ms,
        skills_seeded=len(seeded_skills),
    )


def mine_precedent_approval_rules(
    historical_cases: Sequence[dict[str, Any]],
    *,
    min_support: int = 5,
    conflict_threshold: float = 0.05,
    access_scope: str = "org:default",
) -> list[dict[str, Any]]:
    """Mine vertical-agnostic DRAFT approval/prerequisite/block rules from ERP precedent.

    Requires BOTH positive (`APPROVED`) and negative (`REJECTED`) historical records so dirty
    historical overrides cannot silently become permissive policies: any rule whose empirical
    conflict rate exceeds `conflict_threshold` is explicitly flagged for human sign-off (`DRAFT`).
    """
    if min_support < 1:
        raise ValueError(f"min_support must be >= 1, got {min_support}")
    if not (0.0 <= conflict_threshold <= 1.0):
        raise ValueError(f"conflict_threshold must be in [0, 1], got {conflict_threshold}")

    approved_cases: list[dict[str, Any]] = []
    rejected_cases: list[dict[str, Any]] = []
    for raw in historical_cases:
        outcome = str(raw.get("outcome") or "").strip().upper()
        if outcome == "APPROVED":
            approved_cases.append(raw)
        elif outcome == "REJECTED":
            rejected_cases.append(raw)

    rules: list[dict[str, Any]] = []

    # 1. Role Dollar Ceiling Precedent (highest approving role vs approved & rejected amounts)
    role_approved_amounts: dict[str, list[float]] = defaultdict(list)
    role_rejected_amounts: dict[str, list[float]] = defaultdict(list)
    for case in approved_cases:
        roles = _safe_str_list(case.get("approver_roles"))
        if roles:
            role_approved_amounts[roles[-1]].append(_to_float(case.get("amount"), 0.0))
    for case in rejected_cases:
        roles = _safe_str_list(case.get("approver_roles"))
        if roles:
            role_rejected_amounts[roles[-1]].append(_to_float(case.get("amount"), 0.0))

    for role in sorted(role_approved_amounts):
        pos_amts = sorted(role_approved_amounts[role])
        if len(pos_amts) < min_support:
            continue
        p95_idx = min(len(pos_amts) - 1, max(0, math.ceil(0.95 * len(pos_amts)) - 1))
        ceiling = round(pos_amts[p95_idx], 2)
        neg_amts = role_rejected_amounts.get(role, [])
        neg_within_ceiling = sum(1 for a in neg_amts if a <= ceiling)
        denom = len(pos_amts) + neg_within_ceiling
        conflict_rate = round(neg_within_ceiling / denom, 4)
        conflict_flagged = conflict_rate > conflict_threshold
        role_slug = _slug(role)
        rules.append(
            {
                "rule_id": f"precedent_role_ceiling_{role_slug}",
                "rule_kind": "approval_gate",
                "rule_tag": "approval_mandate_precedent",
                "rule_title": f"Empirical approval ceiling for {role} (<= {ceiling:.2f})",
                "plain_english": (
                    f"Historical ERP precedent ({len(pos_amts)} approved, "
                    f"{len(neg_amts)} rejected) shows {role} final approvals up to {ceiling:.2f}."
                ),
                "severity": "BLOCK",
                "status": "DRAFT",
                "source_kind": "EMPIRICAL_PRECEDENT",
                "access_scope": access_scope,
                "ast_predicate": {
                    "kind": "approval_gate",
                    "required_approver_role": role,
                    "max_approved_amount_p95": ceiling,
                },
                "positive_support": len(pos_amts),
                "negative_support": len(neg_amts),
                "conflict_rate": conflict_rate,
                "conflict_flagged": conflict_flagged,
            }
        )

    # 2. Prerequisite Check Precedent (checks present in >=95% of APPROVED records)
    if len(approved_cases) >= min_support:
        pos_check_counts: Counter[str] = Counter()
        neg_missing_counts: Counter[str] = Counter()
        for case in approved_cases:
            for chk in set(_safe_str_list(case.get("required_checks"))):
                pos_check_counts[chk] += 1
        for chk, pos_cnt in sorted(pos_check_counts.items()):
            coverage = pos_cnt / len(approved_cases)
            if pos_cnt < min_support or coverage < 0.95:
                continue
            for case in rejected_cases:
                if chk not in set(_safe_str_list(case.get("required_checks"))):
                    neg_missing_counts[chk] += 1
            pos_missing = len(approved_cases) - pos_cnt
            conflict_rate = round(pos_missing / len(approved_cases), 4)
            rules.append(
                {
                    "rule_id": f"precedent_prereq_{_slug(chk)}",
                    "rule_kind": "workflow_stage_check",
                    "rule_tag": "prerequisite_check_precedent",
                    "rule_title": f"Mandatory prerequisite check: {chk}",
                    "plain_english": (
                        f"Check `{chk}` was completed in {pos_cnt}/{len(approved_cases)} approved "
                        f"cases and absent in {neg_missing_counts[chk]} rejected cases."
                    ),
                    "severity": "BLOCK",
                    "status": "DRAFT",
                    "source_kind": "EMPIRICAL_PRECEDENT",
                    "access_scope": access_scope,
                    "ast_predicate": {
                        "kind": "workflow_stage_check",
                        "required_check": chk,
                    },
                    "positive_support": pos_cnt,
                    "negative_support": neg_missing_counts[chk],
                    "conflict_rate": conflict_rate,
                    "conflict_flagged": conflict_rate > conflict_threshold,
                }
            )

    # 3. Blocking Flag Precedent (hold flags correlating with REJECTED outcomes)
    neg_flag_counts: Counter[str] = Counter()
    pos_flag_counts: Counter[str] = Counter()
    for case in rejected_cases:
        for flag in set(_safe_str_list(case.get("blocking_flags"))):
            neg_flag_counts[flag] += 1
    for case in approved_cases:
        for flag in set(_safe_str_list(case.get("blocking_flags"))):
            pos_flag_counts[flag] += 1

    for flag, neg_cnt in sorted(neg_flag_counts.items()):
        if neg_cnt < min_support:
            continue
        pos_cnt = pos_flag_counts[flag]
        conflict_rate = round(pos_cnt / (pos_cnt + neg_cnt), 4)
        rules.append(
            {
                "rule_id": f"precedent_block_flag_{_slug(flag)}",
                "rule_kind": "workflow_stage_check",
                "rule_tag": "block_flag_precedent",
                "rule_title": f"Block commit while `{flag}` is active",
                "plain_english": (
                    f"Active flag `{flag}` preceded rejection in {neg_cnt} cases "
                    f"(approved override exceptions: {pos_cnt})."
                ),
                "severity": "BLOCK",
                "status": "DRAFT",
                "source_kind": "EMPIRICAL_PRECEDENT",
                "access_scope": access_scope,
                "ast_predicate": {
                    "kind": "workflow_stage_check",
                    "forbidden_active_flag": flag,
                },
                "positive_support": pos_cnt,
                "negative_support": neg_cnt,
                "conflict_rate": conflict_rate,
                "conflict_flagged": conflict_rate > conflict_threshold,
            }
        )

    return rules
