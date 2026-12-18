"""Vertical-agnostic Two-Tier Hybrid Company Brain Miner (`graphlode_brain`).

Discovers strictly from PostgreSQL `graphlode_brain.{nodes, edges, evidence_docs}`:
  1. Closed-AST semantic SAVEPOINT rules (`DRAFT` only; preserves CUSTOMER_APPROVED/REJECTED):
       - `tiered_cap` (with mandatory-resolution `PROSE_VS_DATA_CONFLICT` when `$` prose contradicts
         empirical unit-quantity compliance across >= 20 line items)
       - `collection_requires` (catalog-grounded mandatory bundles)
       - `collection_forbids_pair` (catalog-grounded incompatible pairs)
       - `collection_qty_cap` (catalog-grounded per-SKU order caps)
       - `approval_gate` (monetary approval threshold gates mined from policy/contract prose)
       - `waiver_policy` (internal-staff-only exception policies)
       - `access_scope_check` (customer record isolation & internal-doc confidentiality guard)
       - `workflow_stage_check` (empirical stage-vs-activity anomaly detector)
  2. Empirical operational process maps (`STAGE_WORKFLOW`, `HANDOFF_ROUTING`, `APPROVAL_CHAIN`)
     plus deterministic `FIELD_CONTRADICTION` anomaly scans across Tier-1 node attributes.
  3. Rolled-back single-SAVEPOINT historical backtest (`HIGH_HISTORICAL_DRIFT`) & server-sealed
     `MINING_COMPLETED` audit trail entry.
"""

from __future__ import annotations

import json
import math
import re
import time
from collections import Counter, defaultdict
from collections.abc import Sequence
from typing import Any

from graphlode.brain.models import BrainMineAndBacktestResult
from graphlode.brain.savepoint import backtest_mined_rules_savepoint
from graphlode.brain.store import append_brain_audit_event
from graphlode.db.tx import tenant_transaction, validate_access_scopes
from graphlode.sandbox.engine import ConnectionCheckoutPool
from graphlode.sandbox.outbox import validate_tenant_slug

_CLAUSE_SPLIT_RE = re.compile(r"(?m)^\s*(?:\d+\.|[-*])\s+")
_TIER_DISCOUNT_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*%\s*discount\s+(?:for|on)\s+[^\n:]{0,45}?"
    r"(?:over|of|at least|>=|more than)\s*(\$?)(\d+(?:,\d+)*(?:\.\d+)?)",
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
    r"(?:over|above|exceeding|>=|greater than)\s*\$(\d+(?:,\d+)*(?:\.\d+)?)\s*"
    r"(?:requires?|must have|needs?)\s+([A-Za-z][A-Za-z0-9 /&-]{2,48}?)\s+approval",
    re.IGNORECASE,
)
_WORD_RE = re.compile(r"[a-z][a-z0-9_]{1,}")

_OPEN_STATUSES: frozenset[str] = frozenset(
    {"new", "open", "working", "pending", "draft", "in_progress", "in progress", "unqualified"}
)
_TERMINAL_STATUSES: frozenset[str] = frozenset(
    {"closed", "converted", "completed", "resolved", "closed won", "closed lost"}
)
_TERMINAL_TS_FIELDS: dict[str, tuple[str, ...]] = {
    "closed": ("closed_date", "closed_at"),
    "closed won": ("closed_date", "closed_at"),
    "closed lost": ("closed_date", "closed_at"),
    "converted": ("converted_date", "converted_at"),
    "completed": ("completed_date", "completed_at"),
    "resolved": ("resolved_date", "resolved_at"),
}
_MAX_NODES_PER_CONTRADICTION_SCAN = 5000
_MAX_ATTR_KEYS_PER_SCAN = 32


def _slug(text: str, max_len: int = 44) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    return (cleaned[:max_len] or "item").strip("_") or "item"


def _strip_md(text: str) -> str:
    return re.sub(r"[*_`#]", "", text).strip()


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


def _classify_policy_doc(
    title: str,
    body: str,
    product_hits_count: int,
    clause_count: int,
) -> str:
    t_low = title.lower()
    b_low = body.lower()

    if t_low.startswith("competitor:"):
        return "CONFIDENTIAL_INTEL"
    if "competing offer" in t_low or (
        "competing offer" in b_low and "beyond our standard" in b_low
    ):
        return "WAIVER_EXCEPTION_POLICY"
    if ("discount" in t_low or "pricing" in t_low) and _TIER_DISCOUNT_RE.search(body):
        return "EXECUTABLE_POLICY_DISCOUNT"
    if (
        ("mandatory" in t_low or "bundle" in t_low)
        and clause_count >= 1
        and product_hits_count >= 2
    ):
        return "EXECUTABLE_POLICY_BUNDLE"
    if (
        ("exclusion" in t_low or "incompatib" in t_low or "conflict" in t_low)
        and clause_count >= 1
        and product_hits_count >= 2
    ):
        return "EXECUTABLE_POLICY_EXCLUSION"
    if (
        ("quantity limit" in t_low or "purchase limit" in t_low or "order limit" in t_low)
        and clause_count >= 1
        and product_hits_count >= 1
    ):
        return "EXECUTABLE_POLICY_QUANTITY_CAP"
    if _APPROVAL_GATE_RE.search(body):
        return "EXECUTABLE_POLICY_APPROVAL"
    return "GENERAL_DOC"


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
        metric = float(
            edge_attrs.get("total_price", 0.0)
            if basis == "line_total"
            else edge_attrs.get("quantity", 0.0)
        )
        disc = float(edge_attrs.get("discount_pct", 0.0))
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
      - Pattern A: Boolean `is_<stem>` vs normalized `status` stem mismatch (count >= 3).
      - Pattern B: Terminal status (`closed`/`converted`/`completed`/`resolved`) with NULL
        corresponding timestamp key when that timestamp key appears in schema (count >= 3).
    """
    anomalies_by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for node_type, raw_nodes in sorted(nodes_by_type.items()):
        nodes = raw_nodes[:_MAX_NODES_PER_CONTRADICTION_SCAN]
        if len(nodes) < 3:
            continue

        # Discover bounded set of attribute keys present in this node_type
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

        # Pattern A: Boolean-vs-Status stem mismatch (`is_<stem>` vs `status`)
        bool_stem_keys: list[tuple[str, str]] = []
        for k_low, orig_k in key_lookup.items():
            if k_low.startswith("is_") and len(k_low) > 3:
                bool_stem_keys.append((orig_k, k_low[3:]))

        for b_key, stem in bool_stem_keys:
            mismatched_ids: list[str] = []
            for node in nodes:
                attrs = node["attributes"]
                raw_status = attrs.get(status_key)
                raw_bool = attrs.get(b_key)
                if raw_status is None or not isinstance(raw_bool, bool):
                    continue
                st_norm = str(raw_status).strip().lower()
                if (st_norm == stem and raw_bool is False) or (
                    raw_bool is True and st_norm in _OPEN_STATUSES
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
        stage_probs[stage].append(float(opp["attributes"].get("probability") or 0.0))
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

    log_probs: dict[str, dict[str, float]] = {}
    default_log_probs: dict[str, float] = {}
    for st in stages_ordered:
        denom = stage_total_feats[st] + alpha * v_size
        default_log_probs[st] = round(math.log(alpha / denom), 6)
        log_probs[st] = {
            f: round(math.log((cnt + alpha) / denom), 6) for f, cnt in stage_feat_counts[st].items()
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
            "log_probs": log_probs,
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

    for node in case_nodes:
        attrs = node["attributes"]
        st = str(attrs.get("status") or attrs.get("priority_level") or "Open")
        status_counts[st] += 1
        owner = str(attrs.get("owner_id") or attrs.get("escalation_tier") or "")
        iss = str(attrs.get("issue_id") or attrs.get("source_model") or "")
        prod = str(attrs.get("product_id") or "")
        if owner:
            agents.add(owner)
            if st.lower() in {"closed", "resolved", "completed"}:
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
            {"from": "Owner Assignment", "to": "Closed", "count": status_counts.get("Closed", 0)},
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
    opp_owner_by_id: dict[str, str],
    quote_nodes: list[dict[str, Any]],
    lead_nodes: list[dict[str, Any]],
    field_anomalies: list[dict[str, Any]],
) -> dict[str, Any]:
    state_to_territories: dict[str, list[str]] = defaultdict(list)
    territory_users: dict[str, set[str]] = defaultdict(set)
    for edge in in_territory_edges:
        uid = str(edge["src_node_id"]).split(":", 1)[-1]
        tid = str(edge["dst_node_id"]).split(":", 1)[-1]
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
        states = [str(s).upper() for s in (terr["attributes"].get("states") or [])]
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


def mine_and_backtest_company_brain(
    pool: ConnectionCheckoutPool,
    tenant_id: str,
    *,
    actor: str = "miner:two_tier_hybrid",
    access_scopes: Sequence[str] = ("org:default",),
    run_backtest: bool = True,
) -> BrainMineAndBacktestResult:
    """Mine Tier-1/Tier-2 graph into DRAFT rules & process maps without clobbering reviewed rows."""
    t0 = time.perf_counter()
    tid = validate_tenant_slug(tenant_id)
    scopes = validate_access_scopes(access_scopes)

    nodes_by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
    edges_by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
    policy_docs: list[dict[str, Any]] = []
    waiver_evidence_docs: list[dict[str, Any]] = []
    opp_tasks: dict[str, list[dict[str, Any]]] = defaultdict(list)

    with tenant_transaction(pool, tid, read_only=True, access_scopes=scopes) as (_, cur):
        cur.execute(
            """
            SELECT node_id, node_type, external_id, display_name, attributes, access_scope
              FROM graphlode_brain.nodes
             WHERE tenant_id = %s
             ORDER BY node_id ASC;
            """,
            (tid,),
        )
        for nid, ntype, ext_id, dname, attrs, ascope in cur.fetchall():
            nodes_by_type[str(ntype)].append(
                {
                    "node_id": str(nid),
                    "node_type": str(ntype),
                    "external_id": str(ext_id),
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
             ORDER BY edge_id ASC;
            """,
            (tid,),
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
            SELECT evidence_id, doc_type, external_id, title, body_text,
                   linked_node_id, metadata, access_scope
              FROM graphlode_brain.evidence_docs
             WHERE tenant_id = %s
             ORDER BY evidence_id ASC;
            """,
            (tid,),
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
            if dtype in {"KnowledgeDoc", "ContractClause", "PolicyDoc"}:
                policy_docs.append(rec)
            elif dtype in {"WaiverNote", "ChatterNote"}:
                waiver_evidence_docs.append(rec)
            elif dtype == "TaskNote" and linked:
                opp_tasks[str(linked)].append(rec)

    product_catalog = sorted(
        [(n["external_id"], n["display_name"]) for n in nodes_by_type.get("Product", ())],
        key=lambda item: -len(item[1]),
    )
    line_edges = [
        e["attributes"]
        for etype in ("QUOTES_PRODUCT", "HAS_LINE_ITEM", "ORDERS_PRODUCT")
        for e in edges_by_type.get(etype, ())
    ]

    candidate_rules: list[dict[str, Any]] = []
    waiver_doc: dict[str, Any] | None = None
    competitor_names: list[str] = []
    prose_conflicts_found = 0

    for doc in policy_docs:
        title = doc["title"]
        body = doc["body_text"]
        clauses = _split_numbered_clauses(body)
        prod_hits = _find_catalog_products_in_text(body, product_catalog)
        cls = _classify_policy_doc(title, body, len(prod_hits), len(clauses))

        if cls == "CONFIDENTIAL_INTEL":
            comp_name = title.split(":", 1)[1].strip() if ":" in title else title
            competitor_names.append(comp_name)
            continue

        if cls == "WAIVER_EXCEPTION_POLICY":
            waiver_doc = doc
            continue

        if cls == "EXECUTABLE_POLICY_DISCOUNT":
            prose_tiers: list[dict[str, float]] = []
            prose_has_currency = False
            for m in _TIER_DISCOUNT_RE.finditer(body):
                pct = float(m.group(1))
                if m.group(2) == "$":
                    prose_has_currency = True
                val = float(m.group(3).replace(",", ""))
                prose_tiers.append({"min_value": val, "max_allowed": pct})
            prose_tiers.sort(key=lambda t: t["min_value"])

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
                        "rule_id": "rule_volume_discount_cap",
                        "rule_kind": "MUTATION_GUARD",
                        "rule_tag": "discount_cap",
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
                        "access_scope": "org:default",
                    }
                )

        elif cls == "EXECUTABLE_POLICY_BUNDLE":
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
                            "required_ids": [p[0] for p in reqs],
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
                        "access_scope": "org:default",
                    }
                )

        elif cls == "EXECUTABLE_POLICY_EXCLUSION":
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
                        "rule_tag": "incompatible_pair",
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
                        "access_scope": "org:default",
                    }
                )

        elif cls == "EXECUTABLE_POLICY_QUANTITY_CAP":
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
                        "rule_tag": "quantity_cap",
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
                        "access_scope": "org:default",
                    }
                )

        elif cls == "EXECUTABLE_POLICY_APPROVAL":
            gate_match = _APPROVAL_GATE_RE.search(body)
            if gate_match:
                threshold = float(gate_match.group(1).replace(",", ""))
                approver_raw = _slug(gate_match.group(2), 32).upper()
                candidate_rules.append(
                    {
                        "rule_id": f"rule_approval_{_slug(doc['external_id'], 36)}",
                        "rule_kind": "MUTATION_GUARD",
                        "rule_tag": "approval_threshold",
                        "rule_title": f"Approval Gate (> ${threshold:,.2f})",
                        "plain_english": (
                            f"Amounts exceeding ${threshold:,.2f} require {approver_raw} approval."
                        ),
                        "severity": "BLOCK",
                        "ast_predicate": {
                            "op": "approval_gate",
                            "metric_path": ["total_amount"],
                            "cmp": "gt",
                            "threshold": threshold,
                            "required_approver_roles": [approver_raw],
                            "waivable_by_tag": "contract_waiver",
                        },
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
                        "access_scope": "org:default",
                    }
                )

    if waiver_doc is not None:
        candidate_rules.append(
            {
                "rule_id": "rule_waiver_competing_offers",
                "rule_kind": "MUTATION_GUARD",
                "rule_tag": "competing_offer_waiver",
                "rule_title": (
                    f"Exception Policy: {waiver_doc['title'] or waiver_doc['external_id']}"
                ),
                "plain_english": (
                    f"Standard discount caps may be waived only with DB-verified internal staff "
                    f"evidence ({len(competitor_names)} competitors indexed)."
                ),
                "severity": "WAIVER",
                "ast_predicate": {
                    "op": "waiver_policy",
                    "target_rule_tags": ["discount_cap"],
                    "require_internal_staff": True,
                    "max_age_days": 90,
                },
                "source_kind": "DOCUMENT_MINED",
                "source_doc_id": waiver_doc["external_id"],
                "evidence_refs": [
                    {
                        "evidence_id": waiver_doc["evidence_id"],
                        "external_id": waiver_doc["external_id"],
                        "title": waiver_doc["title"],
                        "excerpt": waiver_doc["body_text"][:420].strip(),
                    }
                ],
                "prose_vs_data_conflict": None,
                "access_scope": "org:default",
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
                    "Approval threshold gates may be waived only when backed by a DB-verified "
                    "internal-staff WaiverNote within its valid window."
                ),
                "severity": "WAIVER",
                "ast_predicate": {
                    "op": "waiver_policy",
                    "target_rule_tags": ["approval_threshold"],
                    "require_internal_staff": True,
                },
                "source_kind": "EMPIRICAL_MINED",
                "source_doc_id": None,
                "evidence_refs": [],
                "prose_vs_data_conflict": None,
                "access_scope": "org:default",
            }
        )

    # Always synthesize baseline fail-closed ACCESS_GUARD when nodes/docs exist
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
                },
                "source_kind": "EMPIRICAL_MINED",
                "source_doc_id": None,
                "evidence_refs": [],
                "prose_vs_data_conflict": None,
                "access_scope": "org:default",
            }
        )

    # Detect deterministic FIELD_CONTRADICTION anomalies across all node types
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
                "access_scope": "org:default",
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

    # Ensure any remaining node_type with FIELD_CONTRADICTION anomalies is surfaced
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

    # Deduplicate rule_ids cleanly
    dedup_rules: list[dict[str, Any]] = []
    seen_rids: set[str] = set()
    for rule in candidate_rules:
        rid = str(rule["rule_id"])
        if rid in seen_rids:
            rid = f"{rid[:88]}_{len(seen_rids)}"
            rule = {**rule, "rule_id": rid}
        seen_rids.add(rid)
        dedup_rules.append(rule)

    # Idempotent upsert: NEVER clobber CUSTOMER_APPROVED or CUSTOMER_REJECTED rows!
    rules_upserted = 0
    rules_preserved = 0
    procs_upserted = 0
    procs_preserved = 0

    with tenant_transaction(pool, tid, access_scopes=scopes, commit=True) as (_, cur):
        for pm in candidate_processes:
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
                    %s, %s, 'org:default', 'DRAFT'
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
                    json.dumps(pm["stages"], default=str),
                    json.dumps(pm["transitions"], default=str),
                    json.dumps(pm["model_config"], default=str),
                    json.dumps(pm["anomalies"], default=str),
                    pm["empirical_support"],
                    pm["anomalies_detected"],
                ),
            )
            if cur.fetchone() is not None:
                procs_upserted += 1
            else:
                procs_preserved += 1

        for rule in dedup_rules:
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
                    json.dumps(rule["ast_predicate"], default=str),
                    rule["source_kind"],
                    rule["source_doc_id"],
                    json.dumps(rule["evidence_refs"], default=str),
                    json.dumps(rule["prose_vs_data_conflict"], default=str)
                    if rule["prose_vs_data_conflict"] is not None
                    else None,
                    rule["access_scope"],
                ),
            )
            if cur.fetchone() is not None:
                rules_upserted += 1
            else:
                rules_preserved += 1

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

    wall_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    audit_payload = {
        "rules_upserted": rules_upserted,
        "rules_preserved_reviewed": rules_preserved,
        "processes_upserted": procs_upserted,
        "processes_preserved_reviewed": procs_preserved,
        "prose_vs_data_conflicts": prose_conflicts_found,
        "field_contradictions_detected": total_field_contradictions,
        "records_backtested": records_backtested,
        "savepoint_p50_ms": p50_ms,
        "savepoint_p95_ms": p95_ms,
    }
    with tenant_transaction(pool, tid, access_scopes=scopes, commit=True) as (_, cur):
        audit_seq, entry_hash = append_brain_audit_event(
            cur,
            tenant_id=tid,
            event_type="MINING_AND_BACKTEST_COMPLETED",
            actor=actor,
            subject_id=tid,
            verdict="DRAFT_READY_FOR_CUSTOMER_REVIEW",
            payload=audit_payload,
        )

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
    )
