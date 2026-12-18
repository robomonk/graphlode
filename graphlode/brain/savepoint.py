"""Pinned-connection SAVEPOINT verification & historical backtesting for `graphlode_brain`."""

from __future__ import annotations

import json
import math
import time
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import psycopg

from graphlode.brain.models import (
    CANONICAL_LINE_ITEM_EDGES,
    CANONICAL_PARENT_LINK_EDGES,
    BrainAccessCheckRequest,
    BrainAccessCheckResponse,
    BrainBacktestSummary,
    BrainVerifyRequest,
    BrainVerifyResponse,
    BrainViolationItem,
    compute_policy_fingerprint,
)
from graphlode.db.tx import LOCK_DOMAIN_METADATA, tenant_transaction, validate_access_scopes
from graphlode.sandbox.engine import ConnectionCheckoutPool
from graphlode.sandbox.outbox import validate_tenant_slug


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return round(ordered[idx], 3)


def _safe_rollback_savepoint(
    conn: psycopg.Connection[Any],
    cur: psycopg.Cursor[Any],
    sp_name: str,
) -> None:
    if conn.closed or conn.broken:
        return
    try:
        cur.execute(f"ROLLBACK TO SAVEPOINT {sp_name};")
        cur.execute(f"RELEASE SAVEPOINT {sp_name};")
    except psycopg.Error:
        return


def _fetch_policy_fingerprint(
    cur: psycopg.Cursor[Any],
    tenant_id: str,
    *,
    rule_kind: str,
    include_draft: bool,
    rule_tags: list[str] | None = None,
) -> str:
    # Always include active WAIVER rules even when rule_tags filter is passed, matching SQL behavior
    cur.execute(
        """
        SELECT rule_id, rule_kind, rule_tag, severity, ast_predicate
          FROM graphlode_brain.mined_rules
         WHERE tenant_id = %s
           AND rule_kind = %s
           AND (status = 'CUSTOMER_APPROVED' OR (%s::BOOLEAN AND status = 'DRAFT'))
           AND (%s::TEXT[] IS NULL OR severity = 'WAIVER' OR rule_tag = ANY(%s::TEXT[]))
         ORDER BY rule_id ASC;
        """,
        (tenant_id, rule_kind, include_draft, rule_tags, rule_tags),
    )
    rows = [(str(r[0]), str(r[1]), str(r[2]), str(r[3]), r[4]) for r in cur.fetchall()]
    return compute_policy_fingerprint(rows)


def verify_payload_savepoint(
    pool: ConnectionCheckoutPool,
    req: BrainVerifyRequest,
    *,
    access_scopes: Sequence[str] = ("org:default",),
) -> BrainVerifyResponse:
    """Execute `sp_verify_payload` inside a REPEATABLE READ, READ ONLY SAVEPOINT (zero residue)."""
    t0 = time.perf_counter()
    tid = validate_tenant_slug(req.tenant_id)
    scopes = validate_access_scopes(access_scopes)
    payload_json = json.dumps(req.payload, allow_nan=False, default=str)

    violations: list[BrainViolationItem] = []
    warnings: list[BrainViolationItem] = []
    with tenant_transaction(
        pool, tid, read_only=True, repeatable_read=True, access_scopes=scopes
    ) as (conn, cur):
        cur.execute("SAVEPOINT sp_brain_verify;")
        try:
            fingerprint = _fetch_policy_fingerprint(
                cur,
                tid,
                rule_kind="MUTATION_GUARD",
                include_draft=req.include_draft,
                rule_tags=req.rule_tags,
            )
            cur.execute(
                """
                SELECT rule_id, rule_kind, rule_tag, source_doc_id,
                       severity, violation_code, detail
                  FROM graphlode_brain.sp_verify_payload(
                      %s, %s::jsonb, %s, %s, %s::TEXT[]
                  );
                """,
                (
                    tid,
                    payload_json,
                    req.include_draft,
                    req.waiver_evidence_id,
                    req.rule_tags,
                ),
            )
            for row in cur.fetchall():
                item = BrainViolationItem(
                    rule_id=str(row[0]),
                    rule_kind=str(row[1]),
                    rule_tag=str(row[2]),
                    source_doc_id=str(row[3]) if row[3] is not None else None,
                    severity=str(row[4]),
                    violation_code=str(row[5]),
                    detail=dict(row[6] or {}),
                )
                if item.severity == "WARN":
                    warnings.append(item)
                else:
                    violations.append(item)
        finally:
            _safe_rollback_savepoint(conn, cur, "sp_brain_verify")

    latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    return BrainVerifyResponse(
        allowed=len(violations) == 0,
        violations=violations,
        warnings=warnings,
        policy_fingerprint_sha256=fingerprint,
        latency_ms=latency_ms,
    )


def verify_data_access_savepoint(
    pool: ConnectionCheckoutPool,
    req: BrainAccessCheckRequest,
    *,
    access_scopes: Sequence[str] = ("org:default",),
) -> BrainAccessCheckResponse:
    """Execute `sp_verify_data_access` inside a REPEATABLE READ, READ ONLY SAVEPOINT."""
    t0 = time.perf_counter()
    tid = validate_tenant_slug(req.tenant_id)
    scopes = validate_access_scopes(access_scopes)

    violations: list[BrainViolationItem] = []
    with tenant_transaction(
        pool, tid, read_only=True, repeatable_read=True, access_scopes=scopes
    ) as (conn, cur):
        cur.execute("SAVEPOINT sp_brain_access;")
        try:
            fingerprint = _fetch_policy_fingerprint(
                cur,
                tid,
                rule_kind="ACCESS_GUARD",
                include_draft=req.include_draft,
            )
            cur.execute(
                """
                SELECT rule_id, rule_tag, violation_code, detail
                  FROM graphlode_brain.sp_verify_data_access(
                      %s, %s, %s, %s, %s, %s
                  );
                """,
                (
                    tid,
                    req.requester_role,
                    req.requester_contact,
                    req.target_kind,
                    req.target_id,
                    req.include_draft,
                ),
            )
            for row in cur.fetchall():
                violations.append(
                    BrainViolationItem(
                        rule_id=str(row[0]),
                        rule_kind="ACCESS_GUARD",
                        rule_tag=str(row[1]),
                        source_doc_id=None,
                        severity="BLOCK",
                        violation_code=str(row[2]),
                        detail=dict(row[3] or {}),
                    )
                )
        finally:
            _safe_rollback_savepoint(conn, cur, "sp_brain_access")

    latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    return BrainAccessCheckResponse(
        allowed=len(violations) == 0,
        violations=violations,
        policy_fingerprint_sha256=fingerprint,
        latency_ms=latency_ms,
    )


def verify_workflow_transition_savepoint(
    pool: ConnectionCheckoutPool,
    *,
    tenant_id: str,
    process_id: str,
    recorded_stage: str,
    inferred_stage: str,
    log_odds_margin: float,
    include_draft: bool = False,
    access_scopes: Sequence[str] = ("org:default",),
) -> BrainVerifyResponse:
    """Execute `sp_verify_workflow_transition` inside a REPEATABLE READ, READ ONLY SAVEPOINT."""
    if not math.isfinite(log_odds_margin):
        raise ValueError("log_odds_margin must be finite")
    t0 = time.perf_counter()
    tid = validate_tenant_slug(tenant_id)
    scopes = validate_access_scopes(access_scopes)

    violations: list[BrainViolationItem] = []
    warnings: list[BrainViolationItem] = []
    with tenant_transaction(
        pool, tid, read_only=True, repeatable_read=True, access_scopes=scopes
    ) as (conn, cur):
        cur.execute("SAVEPOINT sp_brain_workflow;")
        try:
            fingerprint = _fetch_policy_fingerprint(
                cur,
                tid,
                rule_kind="WORKFLOW_GUARD",
                include_draft=include_draft,
            )
            cur.execute(
                """
                SELECT rule_id, rule_tag, severity, violation_code, detail
                  FROM graphlode_brain.sp_verify_workflow_transition(
                      %s, %s, %s, %s, %s::NUMERIC, %s
                  );
                """,
                (
                    tid,
                    process_id,
                    recorded_stage,
                    inferred_stage,
                    log_odds_margin,
                    include_draft,
                ),
            )
            for row in cur.fetchall():
                item = BrainViolationItem(
                    rule_id=str(row[0]),
                    rule_kind="WORKFLOW_GUARD",
                    rule_tag=str(row[1]),
                    source_doc_id=None,
                    severity=str(row[2]),
                    violation_code=str(row[3]),
                    detail=dict(row[4] or {}),
                )
                if item.severity == "WARN":
                    warnings.append(item)
                else:
                    violations.append(item)
        finally:
            _safe_rollback_savepoint(conn, cur, "sp_brain_workflow")

    latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    return BrainVerifyResponse(
        allowed=len(violations) == 0,
        violations=violations,
        warnings=warnings,
        policy_fingerprint_sha256=fingerprint,
        latency_ms=latency_ms,
    )


def _is_waiver_candidate_active(
    doc_ts: datetime | None,
    meta: dict[str, Any],
    now_utc: datetime,
) -> bool:
    if doc_ts is not None and doc_ts.astimezone(UTC) > now_utc:
        return False
    raw_exp = meta.get("expires_at")
    if raw_exp is not None:
        try:
            exp_dt = datetime.fromisoformat(str(raw_exp).replace("Z", "+00:00"))
            if exp_dt.tzinfo is None:
                return False
            if exp_dt.astimezone(UTC) < now_utc:
                return False
        except ValueError:
            return False
    return True


def backtest_mined_rules_savepoint(
    pool: ConnectionCheckoutPool,
    tenant_id: str,
    *,
    access_scopes: Sequence[str] = ("org:default",),
    include_draft: bool = True,
    max_records: int = 500,
) -> tuple[dict[str, BrainBacktestSummary], int, float, float]:
    """Run single-SAVEPOINT historical regression backtest over Quote/Order/WorkEvent nodes.

    Computes hybrid `HIGH_HISTORICAL_DRIFT` (`approved_or_accepted_flagged >= 25` OR
    `records_probed >= 10 AND approved_or_accepted_flagged / records_probed >= 0.15`),
    persists `backtest_summary` under `LOCK_DOMAIN_METADATA` (preserving CUSTOMER_APPROVED),
    and returns `(summaries_by_rule_id, records_probed, p50_ms, p95_ms)`.
    """
    tid = validate_tenant_slug(tenant_id)
    scopes = validate_access_scopes(access_scopes)
    now_utc = datetime.now(UTC)

    per_rule_flagged: dict[str, int] = defaultdict(int)
    per_rule_approved_flagged: dict[str, int] = defaultdict(int)
    per_rule_waiver_linked: dict[str, int] = defaultdict(int)
    per_rule_samples: dict[str, list[dict[str, Any]]] = defaultdict(list)
    latencies_ms: list[float] = []
    mutation_rule_ids: list[str] = []
    records_probed = 0

    with tenant_transaction(
        pool,
        tid,
        read_only=True,
        repeatable_read=True,
        access_scopes=scopes,
        statement_timeout="10s",
    ) as (conn, cur):
        cur.execute("SAVEPOINT sp_brain_backtest;")
        try:
            cur.execute(
                """
                SELECT rule_id
                  FROM graphlode_brain.mined_rules
                 WHERE tenant_id = %s
                   AND rule_kind = 'MUTATION_GUARD'
                   AND severity IN ('BLOCK', 'WARN')
                   AND (status = 'CUSTOMER_APPROVED' OR (%s::BOOLEAN AND status = 'DRAFT'))
                 ORDER BY rule_id ASC;
                """,
                (tid, include_draft),
            )
            mutation_rule_ids = [str(r[0]) for r in cur.fetchall()]

            cur.execute(
                """
                SELECT node_id, node_type, external_id, display_name, attributes
                  FROM graphlode_brain.nodes
                 WHERE tenant_id = %s
                   AND node_type IN ('Quote', 'Order', 'WorkEvent')
                 ORDER BY node_id ASC
                 LIMIT %s;
                """,
                (tid, max_records),
            )
            tx_nodes = cur.fetchall()

            node_ids = [str(r[0]) for r in tx_nodes]
            node_id_set = set(node_ids)
            lines_by_node: dict[str, list[dict[str, Any]]] = defaultdict(list)
            waiver_by_node: dict[str, str] = {}

            if node_ids:
                cur.execute(
                    """
                    SELECT e.src_node_id, e.dst_node_id, e.attributes,
                           dst.external_id, dst.display_name
                      FROM graphlode_brain.edges e
                      JOIN graphlode_brain.nodes dst
                        ON dst.tenant_id = e.tenant_id AND dst.node_id = e.dst_node_id
                     WHERE e.tenant_id = %s
                       AND e.src_node_id = ANY(%s::TEXT[])
                       AND e.edge_type = ANY(%s::TEXT[])
                     ORDER BY e.src_node_id ASC, e.edge_id ASC;
                    """,
                    (tid, node_ids, list(CANONICAL_LINE_ITEM_EDGES)),
                )
                for src_id, _dst_id, edge_attrs, dst_ext, dst_name in cur.fetchall():
                    ea = dict(edge_attrs or {})
                    line_item: dict[str, Any] = {
                        "product_id": str(ea.get("product_id") or dst_ext),
                        "product_name": str(ea.get("product_name") or dst_name),
                    }
                    for fld in ("quantity", "discount_pct", "unit_price", "total_price"):
                        if fld in ea and ea[fld] is not None:
                            line_item[fld] = ea[fld]
                    lines_by_node[str(src_id)].append(line_item)

                # Index active internal-staff WaiverNote/Email docs (direct or parent edge)
                parent_map: dict[str, list[str]] = defaultdict(list)
                cur.execute(
                    """
                    SELECT src_node_id, dst_node_id
                      FROM graphlode_brain.edges
                     WHERE tenant_id = %s
                       AND src_node_id = ANY(%s::TEXT[])
                       AND edge_type = ANY(%s::TEXT[]);
                    """,
                    (tid, node_ids, list(CANONICAL_PARENT_LINK_EDGES)),
                )
                for src_nid, dst_nid in cur.fetchall():
                    parent_map[str(dst_nid)].append(str(src_nid))

                lookup_node_ids = sorted(node_id_set | set(parent_map.keys()))
                cur.execute(
                    """
                    SELECT linked_node_id, evidence_id, doc_type, doc_ts, metadata
                      FROM graphlode_brain.evidence_docs
                     WHERE tenant_id = %s
                       AND linked_node_id = ANY(%s::TEXT[])
                       AND doc_type IN ('WaiverNote', 'Email', 'EmailMessage')
                       AND (metadata->'author_is_internal_staff') = 'true'::jsonb
                     ORDER BY CASE doc_type WHEN 'WaiverNote' THEN 0 ELSE 1 END,
                              doc_ts DESC NULLS LAST,
                              evidence_id ASC;
                    """,
                    (tid, lookup_node_ids),
                )
                for linked_nid, ev_id, _dtype, ev_ts, ev_meta in cur.fetchall():
                    if not linked_nid:
                        continue
                    if not _is_waiver_candidate_active(ev_ts, dict(ev_meta or {}), now_utc):
                        continue
                    lnid = str(linked_nid)
                    if lnid in node_id_set and lnid not in waiver_by_node:
                        waiver_by_node[lnid] = str(ev_id)
                    for child_nid in parent_map.get(lnid, ()):
                        if child_nid not in waiver_by_node:
                            waiver_by_node[child_nid] = str(ev_id)

            for node_id, node_type, ext_id, disp_name, raw_attrs in tx_nodes:
                nid = str(node_id)
                attrs = dict(raw_attrs or {})
                status_low = str(attrs.get("status") or "").strip().lower()
                is_approved_hist = status_low in {
                    "approved",
                    "accepted",
                    "closed won",
                    "completed",
                    "confirmed",
                }
                payload: dict[str, Any] = {
                    **attrs,
                    "node_id": nid,
                    "node_type": str(node_type),
                    "external_id": str(ext_id),
                }
                if nid in lines_by_node:
                    payload["line_items"] = lines_by_node[nid]

                payload_json = json.dumps(payload, allow_nan=False, default=str)
                waiver_id = waiver_by_node.get(nid)
                t_probe = time.perf_counter()
                cur.execute(
                    """
                    SELECT rule_id, violation_code, detail
                      FROM graphlode_brain.sp_verify_payload(
                          %s, %s::jsonb, %s, %s, NULL
                      );
                    """,
                    (tid, payload_json, include_draft, waiver_id),
                )
                v_rows = cur.fetchall()
                latencies_ms.append((time.perf_counter() - t_probe) * 1000.0)
                records_probed += 1

                waived_rids = {str(r[0]) for r in v_rows}
                # Count every rule saved by the linked waiver even if non-waivable rules also fired
                if waiver_id is not None:
                    cur.execute(
                        """
                        SELECT DISTINCT rule_id
                          FROM graphlode_brain.sp_verify_payload(
                              %s, %s::jsonb, %s, NULL, NULL
                          );
                        """,
                        (tid, payload_json, include_draft),
                    )
                    unwaived_rids = {str(r[0]) for r in cur.fetchall()}
                    for saved_rid in unwaived_rids - waived_rids:
                        per_rule_waiver_linked[saved_rid] += 1

                seen_in_record: set[str] = set()
                for rid_raw, v_code, v_detail in v_rows:
                    rid = str(rid_raw)
                    if rid in seen_in_record:
                        continue
                    seen_in_record.add(rid)
                    per_rule_flagged[rid] += 1
                    if is_approved_hist:
                        per_rule_approved_flagged[rid] += 1
                    if len(per_rule_samples[rid]) < 8:
                        per_rule_samples[rid].append(
                            {
                                "node_id": nid,
                                "external_id": str(ext_id),
                                "display_name": str(disp_name),
                                "historical_status": str(attrs.get("status") or ""),
                                "violation_code": str(v_code),
                                "detail": dict(v_detail or {}),
                            }
                        )
        finally:
            _safe_rollback_savepoint(conn, cur, "sp_brain_backtest")

    p50_ms = _percentile(latencies_ms, 50.0)
    p95_ms = _percentile(latencies_ms, 95.0)
    summaries: dict[str, BrainBacktestSummary] = {}

    for rid in mutation_rule_ids:
        flagged = per_rule_flagged.get(rid, 0)
        app_flagged = per_rule_approved_flagged.get(rid, 0)
        rate_pct = round(100.0 * flagged / max(1, records_probed), 2) if records_probed else 0.0
        drift = app_flagged >= 25 or (
            records_probed >= 10 and (app_flagged / records_probed) >= 0.15
        )
        summaries[rid] = BrainBacktestSummary(
            records_probed=records_probed,
            violations_flagged=flagged,
            violation_rate_pct=rate_pct,
            approved_or_accepted_flagged=app_flagged,
            waiver_linked_count=per_rule_waiver_linked.get(rid, 0),
            drift_warning=drift,
            savepoint_p50_ms=p50_ms,
            savepoint_p95_ms=p95_ms,
            sample_violations=per_rule_samples.get(rid, []),
        )

    # Stage 2: Persist backtest_summary under LOCK_DOMAIN_METADATA (preserves CUSTOMER_APPROVED!)
    if summaries:
        with tenant_transaction(
            pool,
            tid,
            access_scopes=scopes,
            advisory_lock_domain=LOCK_DOMAIN_METADATA,
            commit=True,
        ) as (_, cur):
            cur.executemany(
                """
                UPDATE graphlode_brain.mined_rules
                   SET backtest_summary = %s::jsonb
                 WHERE tenant_id = %s AND rule_id = %s;
                """,
                [
                    (json.dumps(summ.model_dump(mode="json"), allow_nan=False), tid, rid)
                    for rid, summ in sorted(summaries.items())
                ],
            )

    return summaries, records_probed, p50_ms, p95_ms
