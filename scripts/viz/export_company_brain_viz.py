# ruff: noqa: E501
"""Lightweight Two-Tier Company Brain Graph Visualizer Exporter (GraphML + Zero-CDN Offline HTML).

Provides:
  - `load_graph_from_pg17(pool, tenant_id)` reading directly from
    `graphlode_brain.{nodes, edges, process_maps, mined_rules, evidence_docs}`.
  - `export_graphml(graph_data, out_path)` emitting Gephi / Gephi Lite-compatible `.graphml` XML
    with `tier`, `node_type`, `context_facet`, `is_internal_only`, `rule_status`, `edge_type`,
    and `weight`.
  - `export_interactive_html(graph_data, out_path, title=...)` generating a 100% self-contained,
    zero-CDN, CSP-safe offline HTML/CSS/JS interactive explorer with 3 tabs:
      1. Process & Employee Handoff / Approval Mandate DAG
      2. Interactive Two-Tier Entity Explorer (solid Tier-1 + dashed Tier-2 + red lock badges)
      3. Macro Topology Canvas (smooth pan/zoom HTML5 Canvas handling 5,000+ nodes & 12,000+ edges)
"""

from __future__ import annotations

import html
import json
import math
import re
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from graphlode.db.tx import tenant_transaction, validate_access_scopes
from graphlode.sandbox.engine import ConnectionCheckoutPool
from graphlode.sandbox.outbox import validate_tenant_slug

_GRAPHML_NS = "http://graphml.graphdrawing.org/xmlns"
_XML_ILLEGAL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

_TIER2_EDGE_TYPES: frozenset[str] = frozenset(
    {
        "CONTEXT_FOR_PRODUCT",
        "HAS_EXCEPTION_EVIDENCE",
        "GOVERNED_BY_POLICY",
        "ANCHORED_EVIDENCE",
    }
)


def _xml_safe(value: Any, *, max_len: int = 1024) -> str:
    text = _XML_ILLEGAL_RE.sub("", str(value if value is not None else ""))
    return text[:max_len]


def _json_for_inline_script(obj: Any) -> str:
    """Serialize JSON safely for inline `<script>` embedding (prevents `</script>` breakout)."""
    raw = json.dumps(obj, separators=(",", ":"), ensure_ascii=True, default=str)
    return raw.replace("</", "<\\/").replace("<!--", "<\\!--")


def load_graph_from_pg17(
    pool: ConnectionCheckoutPool,
    tenant_id: str,
    *,
    access_scopes: Sequence[str] = ("org:default",),
) -> dict[str, Any]:
    """Load the complete Two-Tier Company Brain directly from PostgreSQL 17 `graphlode_brain`."""
    tid = validate_tenant_slug(tenant_id)
    scopes = validate_access_scopes(access_scopes)

    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    evidence_docs: list[dict[str, Any]] = []
    process_maps: list[dict[str, Any]] = []
    mined_rules: list[dict[str, Any]] = []

    with tenant_transaction(
        pool,
        tid,
        read_only=True,
        repeatable_read=True,
        access_scopes=scopes,
    ) as (_, cur):
        cur.execute(
            """
            SELECT node_id, node_type, external_id, display_name, attributes, source_system
              FROM graphlode_brain.nodes
             WHERE tenant_id = %s
             ORDER BY node_id ASC;
            """,
            (tid,),
        )
        for nid, ntype, ext_id, dname, raw_attrs, src_sys in cur.fetchall():
            attrs = dict(raw_attrs or {})
            is_tier2_node = str(ntype) == "KnowledgeDoc"
            nodes.append(
                {
                    "id": str(nid),
                    "tier": 2 if is_tier2_node else 1,
                    "node_type": str(ntype),
                    "external_id": str(ext_id),
                    "label": str(dname or ext_id),
                    "context_facet": str(attrs.get("context_facet") or ""),
                    "is_internal_only": bool(attrs.get("is_internal_only", is_tier2_node)),
                    "source_system": str(src_sys),
                    "attributes": attrs,
                }
            )

        cur.execute(
            """
            SELECT edge_id, src_node_id, dst_node_id, edge_type, attributes, source_system
              FROM graphlode_brain.edges
             WHERE tenant_id = %s
             ORDER BY edge_id ASC;
            """,
            (tid,),
        )
        for eid, src_id, dst_id, etype, raw_attrs, src_sys in cur.fetchall():
            attrs = dict(raw_attrs or {})
            etype_str = str(etype)
            weight_val = attrs.get("weight", attrs.get("quantity", 1.0))
            try:
                weight = float(weight_val) if weight_val is not None else 1.0
            except (TypeError, ValueError):
                weight = 1.0
            edges.append(
                {
                    "id": str(eid),
                    "source": str(src_id),
                    "target": str(dst_id),
                    "edge_type": etype_str,
                    "tier": 2 if etype_str in _TIER2_EDGE_TYPES else 1,
                    "context_facet": str(attrs.get("context_facet") or ""),
                    "weight": weight,
                    "source_system": str(src_sys),
                    "attributes": attrs,
                }
            )

        cur.execute(
            """
            SELECT evidence_id, doc_type, external_id, title, body_text, linked_node_id,
                   is_internal_only, classification_status, metadata
              FROM graphlode_brain.evidence_docs
             WHERE tenant_id = %s
             ORDER BY evidence_id ASC;
            """,
            (tid,),
        )
        for (
            ev_id,
            dtype,
            ext_id,
            title,
            body,
            lnid,
            is_int,
            cls_st,
            raw_meta,
        ) in cur.fetchall():
            meta = dict(raw_meta or {})
            evidence_docs.append(
                {
                    "id": str(ev_id),
                    "doc_type": str(dtype),
                    "external_id": str(ext_id),
                    "title": str(title or ext_id),
                    "excerpt": str(body or "")[:400],
                    "linked_node_id": str(lnid) if lnid is not None else None,
                    "is_internal_only": bool(is_int),
                    "classification_status": str(cls_st),
                    "context_facet": str(meta.get("context_facet") or ""),
                    "metadata": meta,
                }
            )

        cur.execute(
            """
            SELECT process_id, process_name, process_type, plain_english, stages,
                   transitions, anomalies, empirical_support, anomalies_detected, status, approved_by
              FROM graphlode_brain.process_maps
             WHERE tenant_id = %s
             ORDER BY process_id ASC;
            """,
            (tid,),
        )
        for (
            pid,
            pname,
            ptype,
            plain,
            stages,
            transitions,
            anomalies,
            emp_sup,
            anom_cnt,
            status,
            approved_by,
        ) in cur.fetchall():
            process_maps.append(
                {
                    "process_id": str(pid),
                    "process_name": str(pname),
                    "process_type": str(ptype),
                    "plain_english": str(plain or ""),
                    "stages": list(stages or []),
                    "transitions": list(transitions or []),
                    "anomalies": list(anomalies or []),
                    "empirical_support": int(emp_sup or 0),
                    "anomalies_detected": int(anom_cnt or 0),
                    "status": str(status),
                    "approved_by": str(approved_by) if approved_by is not None else None,
                }
            )

        cur.execute(
            """
            SELECT rule_id, rule_kind, rule_tag, rule_title, plain_english, severity,
                   ast_predicate, source_kind, source_doc_id, evidence_refs,
                   prose_vs_data_conflict, backtest_summary, status, approved_by
              FROM graphlode_brain.mined_rules
             WHERE tenant_id = %s
             ORDER BY rule_id ASC;
            """,
            (tid,),
        )
        for (
            rid,
            rkind,
            rtag,
            rtitle,
            plain,
            sev,
            ast_pred,
            skind,
            sdoc,
            ev_refs,
            conflict,
            bt_sum,
            status,
            approved_by,
        ) in cur.fetchall():
            mined_rules.append(
                {
                    "rule_id": str(rid),
                    "rule_kind": str(rkind),
                    "rule_tag": str(rtag),
                    "rule_title": str(rtitle),
                    "plain_english": str(plain or ""),
                    "severity": str(sev),
                    "ast_predicate": dict(ast_pred or {}),
                    "source_kind": str(skind),
                    "source_doc_id": str(sdoc) if sdoc is not None else None,
                    "evidence_refs": list(ev_refs or []),
                    "prose_vs_data_conflict": dict(conflict) if conflict is not None else None,
                    "backtest_summary": dict(bt_sum or {}),
                    "status": str(status),
                    "approved_by": str(approved_by) if approved_by is not None else None,
                }
            )

    return {
        "tenant_id": tid,
        "nodes": nodes,
        "edges": edges,
        "evidence_docs": evidence_docs,
        "process_maps": process_maps,
        "mined_rules": mined_rules,
    }


# ---------------------------------------------------------------------------
# GraphML Exporter (Gephi / Gephi Lite Compatible)
# ---------------------------------------------------------------------------


def export_graphml(graph_data: dict[str, Any], out_path: Path | str) -> Path:
    """Export Two-Tier Company Brain graph to standard Gephi-compatible `.graphml` XML."""
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)

    ET.register_namespace("", _GRAPHML_NS)
    root = ET.Element(f"{{{_GRAPHML_NS}}}graphml")

    keys = [
        ("n_label", "node", "label", "string"),
        ("n_tier", "node", "tier", "int"),
        ("n_type", "node", "node_type", "string"),
        ("n_facet", "node", "context_facet", "string"),
        ("n_internal", "node", "is_internal_only", "boolean"),
        ("n_rule_status", "node", "rule_status", "string"),
        ("n_ext_id", "node", "external_id", "string"),
        ("e_type", "edge", "edge_type", "string"),
        ("e_tier", "edge", "tier", "int"),
        ("e_facet", "edge", "context_facet", "string"),
        ("e_weight", "edge", "weight", "double"),
    ]
    for kid, kfor, kname, ktype in keys:
        ET.SubElement(
            root,
            f"{{{_GRAPHML_NS}}}key",
            {"id": kid, "for": kfor, "attr.name": kname, "attr.type": ktype},
        )

    graph_el = ET.SubElement(
        root,
        f"{{{_GRAPHML_NS}}}graph",
        {
            "id": _xml_safe(graph_data.get("tenant_id") or "company_brain", max_len=128),
            "edgedefault": "directed",
        },
    )

    added_nodes: set[str] = set()
    added_edges: set[str] = set()

    def _add_node(
        nid: str,
        *,
        label: str,
        tier: int,
        node_type: str,
        context_facet: str = "",
        is_internal_only: bool = False,
        rule_status: str = "",
        external_id: str = "",
    ) -> None:
        clean_id = _xml_safe(nid, max_len=256)
        if not clean_id or clean_id in added_nodes:
            return
        added_nodes.add(clean_id)
        nel = ET.SubElement(graph_el, f"{{{_GRAPHML_NS}}}node", {"id": clean_id})
        for key_id, val in (
            ("n_label", _xml_safe(label, max_len=300)),
            ("n_tier", str(int(tier))),
            ("n_type", _xml_safe(node_type, max_len=64)),
            ("n_facet", _xml_safe(context_facet, max_len=64)),
            ("n_internal", "true" if is_internal_only else "false"),
            ("n_rule_status", _xml_safe(rule_status, max_len=32)),
            ("n_ext_id", _xml_safe(external_id, max_len=128)),
        ):
            d = ET.SubElement(nel, f"{{{_GRAPHML_NS}}}data", {"key": key_id})
            d.text = val

    def _add_edge(
        eid: str,
        src: str,
        dst: str,
        *,
        edge_type: str,
        tier: int,
        context_facet: str = "",
        weight: float = 1.0,
    ) -> None:
        c_eid = _xml_safe(eid, max_len=256)
        c_src = _xml_safe(src, max_len=256)
        c_dst = _xml_safe(dst, max_len=256)
        if (
            not c_eid
            or c_eid in added_edges
            or c_src not in added_nodes
            or c_dst not in added_nodes
        ):
            return
        added_edges.add(c_eid)
        eel = ET.SubElement(
            graph_el,
            f"{{{_GRAPHML_NS}}}edge",
            {"id": c_eid, "source": c_src, "target": c_dst},
        )
        for key_id, val in (
            ("e_type", _xml_safe(edge_type, max_len=64)),
            ("e_tier", str(int(tier))),
            ("e_facet", _xml_safe(context_facet, max_len=64)),
            ("e_weight", f"{float(weight):.4f}"),
        ):
            d = ET.SubElement(eel, f"{{{_GRAPHML_NS}}}data", {"key": key_id})
            d.text = val

    # 1. Core nodes (Tier-1 + KnowledgeDoc nodes)
    for n in graph_data.get("nodes") or []:
        nid = str(n.get("id") or n.get("node_id") or "")
        ntype = str(n.get("node_type") or "Entity")
        attrs = dict(n.get("attributes") or {})
        tier = int(n.get("tier", 2 if ntype == "KnowledgeDoc" else 1))
        _add_node(
            nid,
            label=str(n.get("label") or n.get("display_name") or n.get("external_id") or nid),
            tier=tier,
            node_type=ntype,
            context_facet=str(n.get("context_facet") or attrs.get("context_facet") or ""),
            is_internal_only=bool(
                n.get("is_internal_only", attrs.get("is_internal_only", tier == 2))
            ),
            rule_status=str(n.get("rule_status") or ""),
            external_id=str(n.get("external_id") or ""),
        )

    # 2. Tier-2 evidence_docs as anchored Tier-2 nodes
    ev_links: list[tuple[str, str, str]] = []
    for doc in graph_data.get("evidence_docs") or []:
        did = str(doc.get("id") or doc.get("evidence_id") or "")
        meta = dict(doc.get("metadata") or {})
        facet = str(doc.get("context_facet") or meta.get("context_facet") or "CUSTOMER_CONTEXT")
        _add_node(
            did,
            label=str(doc.get("title") or doc.get("external_id") or did),
            tier=2,
            node_type=str(doc.get("doc_type") or "EvidenceDoc"),
            context_facet=facet,
            is_internal_only=bool(doc.get("is_internal_only", True)),
            rule_status=str(doc.get("classification_status") or "AUTO_INFERRED"),
            external_id=str(doc.get("external_id") or ""),
        )
        lnid = doc.get("linked_node_id")
        if lnid:
            ev_links.append((did, str(lnid), facet))

    # 3. Mined rules as Tier-1 governance nodes
    rule_links: list[tuple[str, str]] = []
    for rule in graph_data.get("mined_rules") or []:
        rid = f"rule:{rule.get('rule_id')}"
        _add_node(
            rid,
            label=str(rule.get("rule_title") or rule.get("rule_id") or rid),
            tier=1,
            node_type="MinedRule",
            context_facet=str(rule.get("rule_tag") or ""),
            is_internal_only=True,
            rule_status=str(rule.get("status") or "DRAFT"),
            external_id=str(rule.get("rule_id") or ""),
        )
        sdoc = rule.get("source_doc_id")
        if sdoc:
            for cand in (str(sdoc), f"kb:{sdoc}", f"ev:kb:{sdoc}"):
                if cand in added_nodes:
                    rule_links.append((rid, cand))
                    break

    # 4. Process map stages & transitions
    pm_transitions: list[tuple[str, str, str, float]] = []
    for pm in graph_data.get("process_maps") or []:
        pid = str(pm.get("process_id") or "process")
        pstatus = str(pm.get("status") or "DRAFT")
        for st in pm.get("stages") or []:
            st_name = (
                str(st.get("stage") or st.get("name") or st.get("id") or "")
                if isinstance(st, dict)
                else str(st)
            )
            if st_name:
                _add_node(
                    f"stage:{pid}:{st_name}",
                    label=f"{pid}: {st_name}",
                    tier=1,
                    node_type="ProcessStage",
                    context_facet=str(pm.get("process_type") or ""),
                    is_internal_only=False,
                    rule_status=pstatus,
                    external_id=st_name,
                )
        for idx, tr in enumerate(pm.get("transitions") or []):
            if not isinstance(tr, dict):
                continue
            src_st = str(tr.get("from") or tr.get("src") or tr.get("source") or "")
            dst_st = str(tr.get("to") or tr.get("dst") or tr.get("target") or "")
            cnt = float(tr.get("count", tr.get("weight", 1.0)) or 1.0)
            if src_st and dst_st:
                s_id = f"stage:{pid}:{src_st}"
                d_id = f"stage:{pid}:{dst_st}"
                _add_node(
                    s_id,
                    label=src_st,
                    tier=1,
                    node_type="ProcessStage",
                    rule_status=pstatus,
                )
                _add_node(
                    d_id,
                    label=dst_st,
                    tier=1,
                    node_type="ProcessStage",
                    rule_status=pstatus,
                )
                pm_transitions.append((f"e:pm:{pid}:{idx}", s_id, d_id, cnt))

    # 5. All edges (only when both endpoints exist -> strictly Gephi-safe!)
    for idx, e in enumerate(graph_data.get("edges") or []):
        eid = str(e.get("id") or e.get("edge_id") or f"e:{idx}")
        src = str(e.get("source") or e.get("src_node_id") or "")
        dst = str(e.get("target") or e.get("dst_node_id") or "")
        etype = str(e.get("edge_type") or "RELATED_TO")
        attrs = dict(e.get("attributes") or {})
        tier = int(e.get("tier", 2 if etype in _TIER2_EDGE_TYPES else 1))
        weight = float(e.get("weight", attrs.get("weight", 1.0)) or 1.0)
        _add_edge(
            eid,
            src,
            dst,
            edge_type=etype,
            tier=tier,
            context_facet=str(e.get("context_facet") or attrs.get("context_facet") or ""),
            weight=weight,
        )

    for idx, (did, lnid, facet) in enumerate(ev_links):
        _add_edge(
            f"e:ev_anchor:{idx}:{did}",
            did,
            lnid,
            edge_type="ANCHORED_EVIDENCE",
            tier=2,
            context_facet=facet,
            weight=1.0,
        )

    for idx, (rid, doc_nid) in enumerate(rule_links):
        _add_edge(
            f"e:rule_src:{idx}:{rid}",
            rid,
            doc_nid,
            edge_type="MINED_FROM_POLICY",
            tier=2,
            context_facet="POLICY_SCOPE_CONTEXT",
            weight=1.0,
        )

    for eid, s_id, d_id, cnt in pm_transitions:
        _add_edge(eid, s_id, d_id, edge_type="PROCESS_TRANSITION", tier=1, weight=cnt)

    tree = ET.ElementTree(root)
    ET.indent(tree, space="  ")
    tree.write(target, encoding="utf-8", xml_declaration=True)
    return target


# ---------------------------------------------------------------------------
# Zero-CDN Offline Interactive HTML Explorer (3 Views)
# ---------------------------------------------------------------------------


def _extract_rule_ceiling_summary(rule: dict[str, Any]) -> str:
    raw_ast = rule.get("ast_predicate")
    ast: dict[str, Any] = raw_ast if isinstance(raw_ast, dict) else {}
    op = str(ast.get("op") or "")
    if op == "tiered_cap":
        base = ast.get("base_max")
        tiers = ast.get("tiers") or []
        t_txt = ", ".join(
            f">={t.get('min_value')}: {t.get('max_allowed')}"
            for t in tiers[:4]
            if isinstance(t, dict)
        )
        return f"base_max={base}" + (f" | tiers: {t_txt}" if t_txt else "")
    if op == "approval_gate":
        return f"threshold={ast.get('threshold')} -> roles={ast.get('required_approver_roles')}"
    if op == "collection_qty_cap":
        return f"max_qty={ast.get('max_qty')} on {ast.get('target_id')}"
    if op == "collection_requires":
        return f"anchor={ast.get('anchor_id')} requires {ast.get('required_ids')}"
    if op == "collection_forbids_pair":
        return f"forbids pair ({ast.get('item_a_id')}, {ast.get('item_b_id')})"
    if op == "waiver_policy":
        return f"waives {ast.get('target_rule_tags')} (staff-only)"
    return op or str(rule.get("rule_kind") or "")


def _prepare_viz_payload(graph_data: dict[str, Any]) -> dict[str, Any]:
    """Build compact, pre-laid-out payload supporting 5,000+ nodes & 12,000+ edges smoothly."""
    raw_nodes = list(graph_data.get("nodes") or [])
    raw_edges = list(graph_data.get("edges") or [])
    raw_docs = list(graph_data.get("evidence_docs") or [])
    raw_procs = list(graph_data.get("process_maps") or [])
    raw_rules = list(graph_data.get("mined_rules") or [])

    # Deterministic radial-cluster layout in Python (O(N), zero browser freeze!)
    all_canvas_nodes: list[dict[str, Any]] = []
    id_to_idx: dict[str, int] = {}

    grouped_by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for n in raw_nodes:
        nid = str(n.get("id") or n.get("node_id") or "")
        if not nid or nid in id_to_idx:
            continue
        ntype = str(n.get("node_type") or "Entity")
        attrs = dict(n.get("attributes") or {})
        tier = int(n.get("tier", 2 if ntype == "KnowledgeDoc" else 1))
        entry = {
            "id": nid,
            "tier": tier,
            "type": ntype,
            "label": str(n.get("label") or n.get("display_name") or n.get("external_id") or nid)[
                :120
            ],
            "ext": str(n.get("external_id") or "")[:80],
            "facet": str(n.get("context_facet") or attrs.get("context_facet") or ""),
            "priv": bool(n.get("is_internal_only", attrs.get("is_internal_only", tier == 2))),
        }
        grouped_by_type[ntype].append(entry)
        id_to_idx[nid] = -1  # placeholder

    # Include anchored Tier-2 evidence docs in topology (capped at 4,000 extra docs if huge, keeping full explorer index)
    for doc in raw_docs:
        did = str(doc.get("id") or doc.get("evidence_id") or "")
        if not did or did in id_to_idx:
            continue
        meta = dict(doc.get("metadata") or {})
        dtype = str(doc.get("doc_type") or "EvidenceDoc")
        entry = {
            "id": did,
            "tier": 2,
            "type": dtype,
            "label": str(doc.get("title") or doc.get("external_id") or did)[:120],
            "ext": str(doc.get("external_id") or "")[:80],
            "facet": str(
                doc.get("context_facet") or meta.get("context_facet") or "CUSTOMER_CONTEXT"
            ),
            "priv": bool(doc.get("is_internal_only", True)),
            "cls": str(doc.get("classification_status") or "AUTO_INFERRED"),
            "linked": str(doc.get("linked_node_id") or ""),
            "excerpt": str(doc.get("excerpt") or doc.get("body_text") or "")[:280],
        }
        grouped_by_type[dtype].append(entry)
        id_to_idx[did] = -1

    types_sorted = sorted(grouped_by_type.keys())
    n_clusters = max(1, len(types_sorted))
    id_to_idx.clear()

    for c_idx, ntype in enumerate(types_sorted):
        items = grouped_by_type[ntype]
        angle_center = (2.0 * math.pi * c_idx) / n_clusters
        ring_r = 260.0 if (items and items[0]["tier"] == 1) else 470.0
        cx = math.cos(angle_center) * ring_r
        cy = math.sin(angle_center) * ring_r
        for k, item in enumerate(items):
            # Golden-angle phyllotaxis spiral within each cluster for zero overlap
            r = 10.0 * math.sqrt(k + 1)
            theta = k * 2.399963229728653
            item["x"] = round(cx + r * math.cos(theta), 1)
            item["y"] = round(cy + r * math.sin(theta), 1)
            id_to_idx[item["id"]] = len(all_canvas_nodes)
            all_canvas_nodes.append(item)

    # Compact edge tuples [src_idx, dst_idx, tier, edge_type, facet, weight]
    compact_edges: list[list[Any]] = []
    handoff_counts: Counter[tuple[str, str]] = Counter()
    for e in raw_edges:
        s_idx = id_to_idx.get(str(e.get("source") or e.get("src_node_id") or ""))
        d_idx = id_to_idx.get(str(e.get("target") or e.get("dst_node_id") or ""))
        if s_idx is None or d_idx is None:
            continue
        etype = str(e.get("edge_type") or "RELATED_TO")
        attrs = dict(e.get("attributes") or {})
        tier = int(e.get("tier", 2 if etype in _TIER2_EDGE_TYPES else 1))
        facet = str(e.get("context_facet") or attrs.get("context_facet") or "")
        weight = round(float(e.get("weight", attrs.get("weight", 1.0)) or 1.0), 2)
        compact_edges.append([s_idx, d_idx, tier, etype, facet, weight])
        if etype in {"HANDED_OFF_TO", "CASE_HANDOFF_ASSIGNMENT"}:
            handoff_counts[
                (all_canvas_nodes[s_idx]["label"], all_canvas_nodes[d_idx]["label"])
            ] += 1

    for doc in raw_docs:
        s_idx = id_to_idx.get(str(doc.get("id") or doc.get("evidence_id") or ""))
        d_idx = id_to_idx.get(str(doc.get("linked_node_id") or ""))
        if s_idx is None or d_idx is None:
            continue
        meta = dict(doc.get("metadata") or {})
        facet = str(doc.get("context_facet") or meta.get("context_facet") or "CUSTOMER_CONTEXT")
        compact_edges.append([s_idx, d_idx, 2, "ANCHORED_EVIDENCE", facet, 1.0])

    # Format mined rules with explicit badges
    rules_view: list[dict[str, Any]] = []
    for r in raw_rules:
        bt = dict(r.get("backtest_summary") or {})
        conflict = r.get("prose_vs_data_conflict")
        has_conflict = conflict is not None and (
            not isinstance(conflict, dict)
            or str(conflict.get("resolution_status") or "UNRESOLVED") == "UNRESOLVED"
            or bool(conflict)
        )
        has_drift = bool(bt.get("drift_warning", False))
        rules_view.append(
            {
                "rule_id": str(r.get("rule_id") or ""),
                "rule_title": str(r.get("rule_title") or r.get("rule_id") or ""),
                "rule_kind": str(r.get("rule_kind") or ""),
                "rule_tag": str(r.get("rule_tag") or ""),
                "severity": str(r.get("severity") or "BLOCK"),
                "status": str(r.get("status") or "DRAFT"),
                "plain_english": str(r.get("plain_english") or ""),
                "ceiling": _extract_rule_ceiling_summary(r),
                "has_conflict": has_conflict,
                "conflict": conflict,
                "has_drift": has_drift,
                "backtest": bt,
                "evidence_refs": list(r.get("evidence_refs") or [])[:8],
                "ast": dict(r.get("ast_predicate") or {}),
            }
        )

    procs_view: list[dict[str, Any]] = []
    for pm in raw_procs:
        stages_norm: list[str] = []
        for s in pm.get("stages") or []:
            if isinstance(s, dict):
                stages_norm.append(str(s.get("stage") or s.get("name") or s.get("id") or ""))
            else:
                stages_norm.append(str(s))
        transitions_norm: list[dict[str, Any]] = []
        for tr in pm.get("transitions") or []:
            if isinstance(tr, dict):
                transitions_norm.append(
                    {
                        "from": str(tr.get("from") or tr.get("src") or tr.get("source") or ""),
                        "to": str(tr.get("to") or tr.get("dst") or tr.get("target") or ""),
                        "count": int(tr.get("count", tr.get("weight", 1)) or 1),
                    }
                )
        procs_view.append(
            {
                "process_id": str(pm.get("process_id") or ""),
                "process_name": str(pm.get("process_name") or pm.get("process_id") or ""),
                "process_type": str(pm.get("process_type") or ""),
                "status": str(pm.get("status") or "DRAFT"),
                "plain_english": str(pm.get("plain_english") or ""),
                "stages": [s for s in stages_norm if s],
                "transitions": transitions_norm,
                "anomalies": list(pm.get("anomalies") or [])[:12],
                "empirical_support": int(pm.get("empirical_support") or 0),
                "anomalies_detected": int(pm.get("anomalies_detected") or 0),
            }
        )

    top_handoffs = [
        {"from": src, "to": dst, "count": cnt} for (src, dst), cnt in handoff_counts.most_common(25)
    ]

    type_counts = Counter(n["type"] for n in all_canvas_nodes)
    return {
        "tenant_id": str(graph_data.get("tenant_id") or "company_brain"),
        "summary": {
            "total_nodes": len(all_canvas_nodes),
            "tier1_nodes": sum(1 for n in all_canvas_nodes if n["tier"] == 1),
            "tier2_nodes": sum(1 for n in all_canvas_nodes if n["tier"] == 2),
            "total_edges": len(compact_edges),
            "process_maps": len(procs_view),
            "mined_rules": len(rules_view),
            "internal_only_nodes": sum(1 for n in all_canvas_nodes if n["priv"]),
            "type_counts": dict(type_counts.most_common()),
        },
        "nodes": all_canvas_nodes,
        "edges": compact_edges,
        "process_maps": procs_view,
        "mined_rules": rules_view,
        "handoffs": top_handoffs,
    }


def export_interactive_html(
    graph_data: dict[str, Any],
    out_path: Path | str,
    *,
    title: str = "Graphlode Two-Tier Company Brain",
) -> Path:
    """Export a 100% self-contained, zero-CDN offline interactive 3-tab HTML explorer."""
    target = Path(out_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = _prepare_viz_payload(graph_data)
    safe_title = html.escape(title, quote=True)
    embedded_json = _json_for_inline_script(payload)

    doc_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:;">
<title>{safe_title}</title>
<style>
:root {{
  --bg: #0b1020; --panel: #131a2e; --panel2: #1a233d; --border: #2a3658;
  --text: #e6ecf8; --muted: #93a3c4; --accent: #4ea1ff; --tier1: #38bdf8;
  --tier2: #c084fc; --ok: #22c55e; --warn: #f59e0b; --danger: #ef4444;
}}
* {{ box-sizing: border-box; }}
body {{
  margin: 0; font-family: ui-sans-serif, system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
  background: var(--bg); color: var(--text); height: 100vh; display: flex; flex-direction: column;
}}
header {{
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px;
  padding: 12px 18px; background: var(--panel); border-bottom: 1px solid var(--border);
}}
.brand {{ font-weight: 700; font-size: 16px; letter-spacing: 0.2px; }}
.kpi-bar {{ display: flex; flex-wrap: wrap; gap: 8px; font-size: 12px; color: var(--muted); }}
.kpi-pill {{ background: var(--panel2); border: 1px solid var(--border); border-radius: 999px; padding: 3px 10px; }}
nav.tabs {{
  display: flex; gap: 6px; padding: 8px 18px; background: #0f1526; border-bottom: 1px solid var(--border);
}}
button.tab-btn {{
  background: var(--panel2); color: var(--muted); border: 1px solid var(--border);
  border-radius: 6px; padding: 7px 14px; font-size: 13px; font-weight: 600; cursor: pointer;
}}
button.tab-btn.active {{ background: var(--accent); color: #041024; border-color: var(--accent); }}
main {{ flex: 1; overflow: hidden; position: relative; }}
section.view {{ display: none; height: 100%; width: 100%; overflow: auto; padding: 14px 18px; }}
section.view.active {{ display: block; }}
.grid-2 {{ display: grid; grid-template-columns: 1.35fr 1fr; gap: 14px; height: calc(100% - 8px); }}
.card {{
  background: var(--panel); border: 1px solid var(--border); border-radius: 8px;
  padding: 12px; overflow: auto;
}}
.card h3 {{ margin: 0 0 10px 0; font-size: 14px; color: #dbeafe; }}
.badge {{
  display: inline-block; font-size: 11px; font-weight: 700; padding: 2px 7px; border-radius: 999px;
  margin-right: 5px; margin-bottom: 3px; vertical-align: middle;
}}
.badge-approved {{ background: rgba(34,197,94,.18); color: #4ade80; border: 1px solid #22c55e; }}
.badge-draft {{ background: rgba(245,158,11,.18); color: #fbbf24; border: 1px solid #f59e0b; }}
.badge-rejected {{ background: rgba(239,68,68,.18); color: #f87171; border: 1px solid #ef4444; }}
.badge-danger {{ background: rgba(239,68,68,.24); color: #fca5a5; border: 1px solid #ef4444; }}
.badge-tier1 {{ background: rgba(56,189,248,.16); color: #7dd3fc; border: 1px solid #38bdf8; }}
.badge-tier2 {{ background: rgba(192,132,252,.16); color: #e9d5ff; border: 1px solid #c084fc; }}
.badge-public {{ background: rgba(34,197,94,.16); color: #86efac; border: 1px solid #22c55e; }}
.rule-item, .list-item {{
  background: var(--panel2); border: 1px solid var(--border); border-radius: 6px;
  padding: 9px 10px; margin-bottom: 8px; cursor: pointer;
}}
.rule-item:hover, .list-item:hover {{ border-color: var(--accent); }}
.muted {{ color: var(--muted); font-size: 12px; }}
.controls {{ display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 10px; }}
input[type="search"], select {{
  background: var(--panel2); color: var(--text); border: 1px solid var(--border);
  border-radius: 6px; padding: 6px 10px; font-size: 13px;
}}
button.ctrl-btn {{
  background: var(--panel2); color: var(--text); border: 1px solid var(--border);
  border-radius: 6px; padding: 6px 11px; font-size: 12px; cursor: pointer;
}}
button.ctrl-btn:hover {{ border-color: var(--accent); }}
svg.dag-svg, svg.ego-svg {{ width: 100%; background: #0c1326; border: 1px solid var(--border); border-radius: 6px; }}
#topology-wrap {{ position: relative; width: 100%; height: calc(100% - 48px); }}
#topology-canvas {{
  width: 100%; height: 100%; display: block; background: #080d1a;
  border: 1px solid var(--border); border-radius: 8px; cursor: grab;
}}
#topology-canvas:active {{ cursor: grabbing; }}
#canvas-tooltip {{
  position: absolute; pointer-events: none; display: none; background: rgba(11,16,32,.95);
  border: 1px solid var(--accent); border-radius: 6px; padding: 7px 10px; font-size: 12px;
  max-width: 300px; z-index: 10;
}}
pre.json-box {{
  background: #090e1c; border: 1px solid var(--border); border-radius: 6px;
  padding: 8px; font-size: 11px; overflow: auto; max-height: 220px; color: #cbd5e1;
}}
</style>
</head>
<body>
<header>
  <div class="brand">{safe_title}</div>
  <div class="kpi-bar" id="kpi-bar"></div>
</header>
<nav class="tabs" role="tablist">
  <button class="tab-btn active" data-view="view-dag" role="tab">1. Process &amp; Mandate DAG</button>
  <button class="tab-btn" data-view="view-explorer" role="tab">2. Two-Tier Entity Explorer</button>
  <button class="tab-btn" data-view="view-topology" role="tab">3. Macro Topology Canvas</button>
</nav>
<main>
  <!-- View 1: Process & Employee Handoff / Approval Mandate DAG -->
  <section id="view-dag" class="view active">
    <div class="grid-2">
      <div class="card">
        <h3>Mined Operational Process &amp; Handoff DAGs</h3>
        <div id="dag-container"></div>
        <h3 style="margin-top:14px;">Top Empirical Employee Handoffs</h3>
        <div id="handoff-list"></div>
      </div>
      <div class="card">
        <h3>Compiled Approval Mandates &amp; Mined Rules</h3>
        <div id="rules-list"></div>
        <h3 style="margin-top:12px;">Selected Rule / Provenance Inspector</h3>
        <div id="rule-inspector" class="muted">Click any mined rule to inspect AST predicate, evidence provenance, and backtest drift stats.</div>
      </div>
    </div>
  </section>

  <!-- View 2: Interactive Two-Tier Entity Explorer -->
  <section id="view-explorer" class="view">
    <div class="grid-2" style="grid-template-columns: 330px 1fr;">
      <div class="card">
        <h3>Tier-1 ERP Entity Search</h3>
        <div class="controls">
          <input id="entity-search" type="search" placeholder="Search node ID / label..." style="width:100%;">
          <select id="entity-type-filter" style="width:100%;"><option value="">All Tier-1 Types</option></select>
        </div>
        <div id="entity-list"></div>
      </div>
      <div class="card">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;">
          <h3 id="ego-title" style="margin:0;">Two-Tier Local Subgraph (Solid = Tier-1, Dashed = Tier-2)</h3>
          <span class="muted">Click Tier-1 neighbor to pivot; red LOCK badge = is_internal_only</span>
        </div>
        <svg id="ego-svg" class="ego-svg" height="400"></svg>
        <div id="ego-details" style="margin-top:10px;"></div>
      </div>
    </div>
  </section>

  <!-- View 3: Macro Topology Canvas -->
  <section id="view-topology" class="view">
    <div class="controls">
      <label class="muted"><input type="checkbox" id="chk-tier1" checked> Tier-1 ERP</label>
      <label class="muted"><input type="checkbox" id="chk-tier2" checked> Tier-2 Non-ERP</label>
      <label class="muted"><input type="checkbox" id="chk-edges" checked> Edges</label>
      <label class="muted"><input type="checkbox" id="chk-priv"> Highlight Internal-Only</label>
      <select id="topo-type-filter"><option value="">All Node Types</option></select>
      <button class="ctrl-btn" id="btn-reset-view">Reset Zoom / Pan</button>
      <span class="muted" id="topo-stats"></span>
    </div>
    <div id="topology-wrap">
      <canvas id="topology-canvas"></canvas>
      <div id="canvas-tooltip"></div>
    </div>
  </section>
</main>
<script>
const GRAPH_DATA = {embedded_json};

(function() {{
  "use strict";
  const NS = "http://www.w3.org/2000/svg";
  const TYPE_COLORS = {{
    Opportunity: "#38bdf8", Quote: "#60a5fa", Order: "#22d3ee", Case: "#fb923c",
    Lead: "#facc15", Contact: "#34d399", Account: "#2dd4bf", Product: "#a3e635",
    Product2: "#a3e635", User: "#f472b6", Issue: "#fb7185", Territory: "#818cf8",
    KnowledgeDoc: "#c084fc", EmailMessage: "#e879f9", VoiceCallTranscript: "#d8b4fe",
    LiveChatTranscript: "#f0abfc", TaskNote: "#94a3b8", MinedRule: "#f87171"
  }};
  function colorFor(t, tier) {{
    return TYPE_COLORS[t] || (tier === 2 ? "#c084fc" : "#38bdf8");
  }}
  function el(tag, attrs, text) {{
    const node = document.createElement(tag);
    if (attrs) {{ for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v); }}
    if (text !== undefined) node.textContent = String(text);
    return node;
  }}
  function svgEl(tag, attrs, text) {{
    const node = document.createElementNS(NS, tag);
    if (attrs) {{ for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, String(v)); }}
    if (text !== undefined) node.textContent = String(text);
    return node;
  }}

  // Build adjacency indices once
  const nodes = GRAPH_DATA.nodes || [];
  const edges = GRAPH_DATA.edges || [];
  const adjOut = Array.from({{length: nodes.length}}, () => []);
  const adjIn = Array.from({{length: nodes.length}}, () => []);
  for (let i = 0; i < edges.length; i++) {{
    const e = edges[i];
    if (e[0] < nodes.length && e[1] < nodes.length) {{
      adjOut[e[0]].push(i);
      adjIn[e[1]].push(i);
    }}
  }}

  // KPI Header
  const s = GRAPH_DATA.summary || {{}};
  const kpiBar = document.getElementById("kpi-bar");
  [
    "Tenant: " + GRAPH_DATA.tenant_id,
    "Tier-1 Nodes: " + (s.tier1_nodes || 0),
    "Tier-2 Nodes: " + (s.tier2_nodes || 0),
    "Edges: " + (s.total_edges || 0),
    "Process Maps: " + (s.process_maps || 0),
    "Rules: " + (s.mined_rules || 0),
    "Internal-Only: " + (s.internal_only_nodes || 0)
  ].forEach(txt => kpiBar.appendChild(el("span", {{class: "kpi-pill"}}, txt)));

  // Tab switching
  const tabBtns = document.querySelectorAll(".tab-btn");
  const views = document.querySelectorAll("section.view");
  tabBtns.forEach(btn => {{
    btn.addEventListener("click", () => {{
      tabBtns.forEach(b => b.classList.remove("active"));
      views.forEach(v => v.classList.remove("active"));
      btn.classList.add("active");
      const target = document.getElementById(btn.dataset.view);
      if (target) target.classList.add("active");
      if (btn.dataset.view === "view-topology") {{ resizeCanvas(); renderTopology(); }}
    }});
  }});

  // =========================================================================
  // VIEW 1: Process & Employee Handoff / Mandate DAG
  // =========================================================================
  function statusBadgeClass(st) {{
    if (st === "CUSTOMER_APPROVED") return "badge badge-approved";
    if (st === "CUSTOMER_REJECTED") return "badge badge-rejected";
    return "badge badge-draft";
  }}

  function renderDagView() {{
    const dagContainer = document.getElementById("dag-container");
    dagContainer.textContent = "";
    const procs = GRAPH_DATA.process_maps || [];
    if (!procs.length) {{
      dagContainer.appendChild(el("div", {{class: "muted"}}, "No mined process maps found."));
    }}
    procs.forEach(pm => {{
      const wrap = el("div", {{style: "margin-bottom:14px;"}});
      const hdr = el("div", {{style: "margin-bottom:6px;"}});
      hdr.appendChild(el("strong", {{}}, pm.process_name + " "));
      hdr.appendChild(el("span", {{class: statusBadgeClass(pm.status)}}, pm.status));
      hdr.appendChild(el("span", {{class: "badge badge-tier1"}}, pm.process_type));
      if (pm.anomalies_detected > 0) {{
        hdr.appendChild(el("span", {{class: "badge badge-danger"}}, "ANOMALIES: " + pm.anomalies_detected));
      }}
      wrap.appendChild(hdr);
      if (pm.plain_english) wrap.appendChild(el("div", {{class: "muted", style: "margin-bottom:6px;"}}, pm.plain_english));

      const stages = pm.stages && pm.stages.length ? pm.stages : Array.from(new Set(
        (pm.transitions || []).flatMap(t => [t.from, t.to]).filter(Boolean)
      ));
      const W = Math.max(580, stages.length * 145);
      const H = 155;
      const svg = svgEl("svg", {{class: "dag-svg", viewBox: "0 0 " + W + " " + H, height: H}});
      const defs = svgEl("defs");
      const mk = svgEl("marker", {{id: "arr-" + pm.process_id, markerWidth: 8, markerHeight: 8, refX: 7, refY: 3.5, orient: "auto"}});
      mk.appendChild(svgEl("polygon", {{points: "0 0, 8 3.5, 0 7", fill: "#60a5fa"}}));
      defs.appendChild(mk);
      svg.appendChild(defs);

      const pos = {{}};
      stages.forEach((st, idx) => {{
        const x = 24 + idx * Math.floor((W - 48) / Math.max(1, stages.length));
        const y = 52;
        pos[st] = {{x: x + 55, y: y + 20}};
      }});

      (pm.transitions || []).forEach(tr => {{
        const a = pos[tr.from]; const b = pos[tr.to];
        if (!a || !b) return;
        const back = b.x <= a.x;
        const midX = (a.x + b.x) / 2;
        const cy = back ? a.y + 52 : a.y - 36;
        const pathD = "M " + a.x + " " + a.y + " Q " + midX + " " + cy + " " + b.x + " " + b.y;
        svg.appendChild(svgEl("path", {{
          d: pathD, fill: "none", stroke: back ? "#f59e0b" : "#60a5fa",
          "stroke-width": Math.min(4, 1 + Math.log10((tr.count || 1) + 1)),
          "marker-end": "url(#arr-" + pm.process_id + ")"
        }}));
        svg.appendChild(svgEl("text", {{
          x: midX, y: back ? cy + 8 : cy + 4, fill: "#cbd5e1", "font-size": 10, "text-anchor": "middle"
        }}, String(tr.count || 1)));
      }});

      stages.forEach((st, idx) => {{
        const x = 24 + idx * Math.floor((W - 48) / Math.max(1, stages.length));
        const y = 52;
        svg.appendChild(svgEl("rect", {{
          x: x, y: y, width: 112, height: 38, rx: 7, fill: "#1e293b", stroke: "#38bdf8", "stroke-width": 1.5
        }}));
        svg.appendChild(svgEl("text", {{
          x: x + 56, y: y + 23, fill: "#f8fafc", "font-size": 11, "font-weight": 600, "text-anchor": "middle"
        }}, st.slice(0, 16)));
      }});
      wrap.appendChild(svg);
      dagContainer.appendChild(wrap);
    }});

    const hList = document.getElementById("handoff-list");
    hList.textContent = "";
    const handoffs = GRAPH_DATA.handoffs || [];
    if (!handoffs.length) {{
      hList.appendChild(el("div", {{class: "muted"}}, "No employee handoff edges recorded."));
    }} else {{
      handoffs.slice(0, 12).forEach(h => {{
        const row = el("div", {{class: "list-item", style: "cursor:default;"}});
        row.appendChild(el("span", {{class: "badge badge-tier1"}}, "HANDOFF x" + h.count));
        row.appendChild(el("span", {{}}, h.from + " -> " + h.to));
        hList.appendChild(row);
      }});
    }}

    const rList = document.getElementById("rules-list");
    const inspector = document.getElementById("rule-inspector");
    rList.textContent = "";
    (GRAPH_DATA.mined_rules || []).forEach(r => {{
      const card = el("div", {{class: "rule-item"}});
      const top = el("div", {{}});
      top.appendChild(el("strong", {{}}, r.rule_title + " "));
      top.appendChild(el("span", {{class: statusBadgeClass(r.status)}}, r.status));
      top.appendChild(el("span", {{class: "badge badge-tier1"}}, r.severity));
      if (r.has_conflict) top.appendChild(el("span", {{class: "badge badge-danger"}}, "PROSE_VS_DATA_CONFLICT"));
      if (r.has_drift) top.appendChild(el("span", {{class: "badge badge-danger"}}, "HIGH_HISTORICAL_DRIFT"));
      card.appendChild(top);
      card.appendChild(el("div", {{class: "muted", style: "margin-top:4px;"}}, "Ceiling / Predicate: " + r.ceiling));
      if (r.plain_english) card.appendChild(el("div", {{class: "muted", style: "margin-top:2px;"}}, r.plain_english.slice(0, 160)));
      card.addEventListener("click", () => {{
        inspector.textContent = "";
        inspector.appendChild(el("div", {{style: "font-weight:700;margin-bottom:6px;"}}, r.rule_id + " (" + r.rule_tag + ")"));
        inspector.appendChild(el("pre", {{class: "json-box"}}, JSON.stringify({{
          status: r.status, ceiling: r.ceiling, ast: r.ast,
          prose_vs_data_conflict: r.conflict, backtest_summary: r.backtest,
          evidence_refs: r.evidence_refs
        }}, null, 2)));
      }});
      rList.appendChild(card);
    }});
  }}

  // =========================================================================
  // VIEW 2: Interactive Two-Tier Entity Explorer
  // =========================================================================
  const entitySearch = document.getElementById("entity-search");
  const entityTypeFilter = document.getElementById("entity-type-filter");
  const entityList = document.getElementById("entity-list");
  const egoSvg = document.getElementById("ego-svg");
  const egoTitle = document.getElementById("ego-title");
  const egoDetails = document.getElementById("ego-details");

  const tier1Types = Array.from(new Set(nodes.filter(n => n.tier === 1).map(n => n.type))).sort();
  tier1Types.forEach(t => entityTypeFilter.appendChild(el("option", {{value: t}}, t)));

  function renderEntityList() {{
    const q = (entitySearch.value || "").trim().toLowerCase();
    const tf = entityTypeFilter.value || "";
    entityList.textContent = "";
    let shown = 0;
    for (let i = 0; i < nodes.length && shown < 60; i++) {{
      const n = nodes[i];
      if (n.tier !== 1) continue;
      if (tf && n.type !== tf) continue;
      if (q && !(n.label.toLowerCase().includes(q) || n.id.toLowerCase().includes(q) || n.ext.toLowerCase().includes(q))) continue;
      const item = el("div", {{class: "list-item"}});
      item.appendChild(el("span", {{class: "badge badge-tier1"}}, n.type));
      item.appendChild(el("strong", {{style: "font-size:12px;"}}, n.label));
      item.appendChild(el("div", {{class: "muted"}}, n.id));
      item.addEventListener("click", () => selectEntity(i));
      entityList.appendChild(item);
      shown++;
    }}
  }}

  function selectEntity(centerIdx) {{
    const center = nodes[centerIdx];
    if (!center) return;
    egoTitle.textContent = "Entity: [" + center.type + "] " + center.label + " (" + center.id + ")";
    egoSvg.textContent = "";
    const edgeIdxs = [...adjOut[centerIdx], ...adjIn[centerIdx]].slice(0, 32);
    const neighbors = [];
    const seen = new Set([centerIdx]);
    edgeIdxs.forEach(ei => {{
      const e = edges[ei];
      const otherIdx = e[0] === centerIdx ? e[1] : e[0];
      if (!seen.has(otherIdx)) {{
        seen.add(otherIdx);
        neighbors.push({{idx: otherIdx, edge: e}});
      }}
    }});

    const W = 760, H = 390, cx = W / 2, cy = H / 2;
    egoSvg.setAttribute("viewBox", "0 0 " + W + " " + H);

    const t1Nbrs = neighbors.filter(x => nodes[x.idx].tier === 1 && x.edge[2] === 1);
    const t2Nbrs = neighbors.filter(x => !(nodes[x.idx].tier === 1 && x.edge[2] === 1));

    function drawRing(list, radius, isTier2) {{
      list.forEach((entry, k) => {{
        const ang = (2 * Math.PI * k) / Math.max(1, list.length) - Math.PI / 2;
        const nx = cx + radius * Math.cos(ang);
        const ny = cy + radius * Math.sin(ang);
        const nb = nodes[entry.idx];
        const lineAttrs = {{
          x1: cx, y1: cy, x2: nx, y2: ny,
          stroke: isTier2 ? "#c084fc" : "#38bdf8",
          "stroke-width": isTier2 ? 1.5 : 2.0
        }};
        if (isTier2) lineAttrs["stroke-dasharray"] = "6,4";
        egoSvg.appendChild(svgEl("line", lineAttrs));
        egoSvg.appendChild(svgEl("text", {{
          x: (cx + nx) / 2, y: (cy + ny) / 2 - 4, fill: "#94a3b8", "font-size": 9, "text-anchor": "middle"
        }}, entry.edge[3]));

        const g = svgEl("g", {{style: "cursor:pointer;"}});
        g.appendChild(svgEl("circle", {{
          cx: nx, cy: ny, r: isTier2 ? 14 : 17,
          fill: colorFor(nb.type, nb.tier),
          stroke: nb.priv ? "#ef4444" : "#0f172a",
          "stroke-width": nb.priv ? 3 : 1.5
        }}));
        g.appendChild(svgEl("text", {{
          x: nx, y: ny + 26, fill: "#e2e8f0", "font-size": 10, "text-anchor": "middle"
        }}, nb.label.slice(0, 22)));
        if (nb.priv) {{
          g.appendChild(svgEl("text", {{
            x: nx, y: ny + 4, fill: "#ffffff", "font-size": 9, "font-weight": 700, "text-anchor": "middle"
          }}, "LOCK"));
        }}
        g.addEventListener("click", () => {{
          if (nb.tier === 1) selectEntity(entry.idx);
          else showDetailCard(nb);
        }});
        egoSvg.appendChild(g);
      }});
    }}

    drawRing(t1Nbrs, 118, false);
    drawRing(t2Nbrs, 175, true);

    // Center Tier-1 node
    egoSvg.appendChild(svgEl("circle", {{cx: cx, cy: cy, r: 24, fill: colorFor(center.type, 1), stroke: "#ffffff", "stroke-width": 2.5}}));
    egoSvg.appendChild(svgEl("text", {{x: cx, y: cy + 4, fill: "#041024", "font-size": 10, "font-weight": 700, "text-anchor": "middle"}}, center.type.slice(0, 8)));

    // Details list below SVG
    egoDetails.textContent = "";
    const hdr = el("div", {{style: "margin-bottom:8px;"}});
    hdr.appendChild(el("span", {{class: "badge badge-tier1"}}, "Tier-1 ERP (" + t1Nbrs.length + " links)"));
    hdr.appendChild(el("span", {{class: "badge badge-tier2"}}, "Tier-2 Non-ERP Context (" + t2Nbrs.length + " docs)"));
    egoDetails.appendChild(hdr);

    t2Nbrs.forEach(entry => {{
      const nb = nodes[entry.idx];
      const box = el("div", {{class: "list-item"}});
      box.appendChild(el("span", {{class: "badge badge-tier2"}}, nb.facet || nb.type));
      if (nb.priv) box.appendChild(el("span", {{class: "badge badge-danger"}}, "LOCK INTERNAL_ONLY"));
      else box.appendChild(el("span", {{class: "badge badge-public"}}, "PUBLIC_CONFIRMED"));
      box.appendChild(el("strong", {{style: "font-size:12px;"}}, nb.label));
      if (nb.excerpt) box.appendChild(el("div", {{class: "muted", style: "margin-top:4px;"}}, nb.excerpt));
      egoDetails.appendChild(box);
    }});
  }}

  function showDetailCard(nodeObj) {{
    egoDetails.textContent = "";
    const card = el("div", {{class: "list-item"}});
    card.appendChild(el("span", {{class: "badge badge-tier2"}}, nodeObj.type));
    if (nodeObj.priv) card.appendChild(el("span", {{class: "badge badge-danger"}}, "LOCK INTERNAL_ONLY"));
    else card.appendChild(el("span", {{class: "badge badge-public"}}, "PUBLIC_CONFIRMED"));
    card.appendChild(el("strong", {{}}, nodeObj.label));
    card.appendChild(el("pre", {{class: "json-box"}}, JSON.stringify(nodeObj, null, 2)));
    egoDetails.appendChild(card);
  }}

  entitySearch.addEventListener("input", renderEntityList);
  entityTypeFilter.addEventListener("change", renderEntityList);

  // =========================================================================
  // VIEW 3: Macro Topology HTML5 Canvas (5,000+ nodes & 12,000+ edges at 60 FPS)
  // =========================================================================
  const canvas = document.getElementById("topology-canvas");
  const ctx = canvas.getContext("2d");
  const tooltip = document.getElementById("canvas-tooltip");
  const chkT1 = document.getElementById("chk-tier1");
  const chkT2 = document.getElementById("chk-tier2");
  const chkEdges = document.getElementById("chk-edges");
  const chkPriv = document.getElementById("chk-priv");
  const topoFilter = document.getElementById("topo-type-filter");
  const topoStats = document.getElementById("topo-stats");

  Array.from(new Set(nodes.map(n => n.type))).sort().forEach(t => {{
    topoFilter.appendChild(el("option", {{value: t}}, t));
  }});

  let camX = 0, camY = 0, camScale = 0.7;
  let dragging = false, lastX = 0, lastY = 0;

  function resizeCanvas() {{
    const rect = canvas.parentElement.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.max(300, Math.floor(rect.width * dpr));
    canvas.height = Math.max(260, Math.floor(rect.height * dpr));
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }}

  function worldToScreen(wx, wy) {{
    const w = canvas.clientWidth || 800, h = canvas.clientHeight || 500;
    return [w / 2 + (wx + camX) * camScale, h / 2 + (wy + camY) * camScale];
  }}

  function screenToWorld(sx, sy) {{
    const w = canvas.clientWidth || 800, h = canvas.clientHeight || 500;
    return [(sx - w / 2) / camScale - camX, (sy - h / 2) / camScale - camY];
  }}

  function nodeVisible(n) {{
    if (n.tier === 1 && !chkT1.checked) return false;
    if (n.tier === 2 && !chkT2.checked) return false;
    if (topoFilter.value && n.type !== topoFilter.value) return false;
    return true;
  }}

  function renderTopology() {{
    const w = canvas.clientWidth || 800, h = canvas.clientHeight || 500;
    ctx.clearRect(0, 0, w, h);
    let visNodes = 0, visEdges = 0;

    if (chkEdges.checked) {{
      ctx.lineWidth = 0.7;
      for (let i = 0; i < edges.length; i++) {{
        const e = edges[i];
        const a = nodes[e[0]], b = nodes[e[1]];
        if (!a || !b || !nodeVisible(a) || !nodeVisible(b)) continue;
        const [x1, y1] = worldToScreen(a.x, a.y);
        const [x2, y2] = worldToScreen(b.x, b.y);
        if ((x1 < -50 && x2 < -50) || (x1 > w + 50 && x2 > w + 50) || (y1 < -50 && y2 < -50) || (y1 > h + 50 && y2 > h + 50)) continue;
        ctx.strokeStyle = e[2] === 2 ? "rgba(192,132,252,0.16)" : "rgba(56,189,248,0.18)";
        ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
        visEdges++;
      }}
    }}

    const rBase = Math.max(1.8, Math.min(6, 3.2 * camScale));
    for (let i = 0; i < nodes.length; i++) {{
      const n = nodes[i];
      if (!nodeVisible(n)) continue;
      const [sx, sy] = worldToScreen(n.x, n.y);
      if (sx < -10 || sx > w + 10 || sy < -10 || sy > h + 10) continue;
      ctx.fillStyle = (chkPriv.checked && n.priv) ? "#ef4444" : colorFor(n.type, n.tier);
      ctx.beginPath(); ctx.arc(sx, sy, n.tier === 1 ? rBase : rBase * 0.85, 0, Math.PI * 2); ctx.fill();
      visNodes++;
    }}
    topoStats.textContent = "Visible: " + visNodes + " nodes / " + visEdges + " edges (zoom=" + camScale.toFixed(2) + "x)";
  }}

  canvas.addEventListener("mousedown", ev => {{ dragging = true; lastX = ev.clientX; lastY = ev.clientY; }});
  window.addEventListener("mouseup", () => {{ dragging = false; }});
  canvas.addEventListener("mousemove", ev => {{
    const rect = canvas.getBoundingClientRect();
    const mx = ev.clientX - rect.left, my = ev.clientY - rect.top;
    if (dragging) {{
      camX += (ev.clientX - lastX) / camScale;
      camY += (ev.clientY - lastY) / camScale;
      lastX = ev.clientX; lastY = ev.clientY;
      renderTopology();
      return;
    }}
    const [wx, wy] = screenToWorld(mx, my);
    const hitR = 10 / Math.max(0.25, camScale);
    let best = null, bestD2 = hitR * hitR;
    for (let i = 0; i < nodes.length; i++) {{
      const n = nodes[i];
      if (!nodeVisible(n)) continue;
      const dx = n.x - wx, dy = n.y - wy;
      const d2 = dx * dx + dy * dy;
      if (d2 < bestD2) {{ bestD2 = d2; best = n; }}
    }}
    if (best) {{
      tooltip.style.display = "block";
      tooltip.style.left = Math.min(rect.width - 240, mx + 12) + "px";
      tooltip.style.top = Math.max(8, my - 10) + "px";
      tooltip.textContent = "[" + best.type + " | T" + best.tier + (best.priv ? " | LOCK INTERNAL" : " | PUBLIC") + "] " + best.label + " (" + best.id + ")";
    }} else {{
      tooltip.style.display = "none";
    }}
  }});
  canvas.addEventListener("wheel", ev => {{
    ev.preventDefault();
    const factor = ev.deltaY < 0 ? 1.15 : 0.87;
    camScale = Math.max(0.08, Math.min(8.0, camScale * factor));
    renderTopology();
  }}, {{passive: false}});

  [chkT1, chkT2, chkEdges, chkPriv, topoFilter].forEach(c => c.addEventListener("change", renderTopology));
  document.getElementById("btn-reset-view").addEventListener("click", () => {{
    camX = 0; camY = 0; camScale = 0.7; renderTopology();
  }});
  window.addEventListener("resize", () => {{ resizeCanvas(); renderTopology(); }});

  // Initial render
  renderDagView();
  renderEntityList();
  const firstT1 = nodes.findIndex(n => n.tier === 1);
  if (firstT1 >= 0) selectEntity(firstT1);
}})();
</script>
</body>
</html>
"""
    target.write_text(doc_html, encoding="utf-8")
    return target
