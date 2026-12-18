"""PostgreSQL 17 persistence, fail-closed retrieval, and sign-off store for `graphlode_brain`."""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from typing import Any

import psycopg

from graphlode.brain.models import (
    BrainApprovalStatus,
    BrainAuditVerifyResult,
    BrainConflictResolution,
    BrainEvidenceHit,
    BrainIngestResponse,
    BrainProcessMapRecord,
    BrainRetrieveRequest,
    BrainRetrieveResponse,
    BrainRuleRecord,
    CanonicalBrainIngestionBundle,
    compute_canonical_payload_sha256,
    validate_rule_or_process_id,
)
from graphlode.db.tx import tenant_transaction, validate_access_scopes
from graphlode.runtime.egm_loop import escape_untrusted_evidence
from graphlode.sandbox.engine import ConnectionCheckoutPool
from graphlode.sandbox.outbox import validate_tenant_slug

_GENESIS_HEX = "0" * 64


def append_brain_audit_event(
    cur: psycopg.Cursor[Any],
    *,
    tenant_id: str,
    event_type: str,
    actor: str,
    subject_id: str,
    verdict: str,
    payload: dict[str, Any],
) -> tuple[int, str]:
    """Append a server-sealed hash-chained row into `graphlode_brain.audit_trail`."""
    tid = validate_tenant_slug(tenant_id)
    payload_sha = compute_canonical_payload_sha256(payload)
    cur.execute(
        """
        INSERT INTO graphlode_brain.audit_trail (
            tenant_id, tenant_seq, event_type, actor, subject_id, verdict,
            payload, payload_sha256, prev_hash, entry_hash, access_scope
        )
        VALUES (%s, 1, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, 'org:default')
        RETURNING tenant_seq, entry_hash;
        """,
        (
            tid,
            event_type.strip()[:64],
            actor.strip()[:128],
            subject_id.strip()[:256],
            verdict.strip()[:64],
            json.dumps(payload, sort_keys=True, default=str),
            payload_sha,
            _GENESIS_HEX,
            _GENESIS_HEX,
        ),
    )
    row = cur.fetchone()
    assert row is not None
    return int(row[0]), str(row[1])


def upsert_brain_bundle(
    pool: ConnectionCheckoutPool,
    bundle: CanonicalBrainIngestionBundle,
    *,
    actor: str = "ingest:brain_api",
    access_scopes: Sequence[str] | None = None,
) -> BrainIngestResponse:
    """Idempotently upsert Tier-1 nodes/edges and Tier-2 evidence_docs preserving reviews."""
    tid = validate_tenant_slug(bundle.tenant_id)
    derived_scopes: set[str] = {"org:default"}
    for n in bundle.nodes:
        derived_scopes.add(n.access_scope)
    for e in bundle.edges:
        derived_scopes.add(e.access_scope)
    for d in bundle.evidence_docs:
        derived_scopes.add(d.access_scope)

    effective_scopes = (
        validate_access_scopes(access_scopes)
        if access_scopes is not None
        else validate_access_scopes(sorted(derived_scopes))
    )

    with tenant_transaction(pool, tid, access_scopes=effective_scopes, commit=True) as (_, cur):
        for n in bundle.nodes:
            cur.execute(
                """
                INSERT INTO graphlode_brain.nodes (
                    tenant_id, node_id, node_type, external_id, display_name,
                    attributes, source_system, access_scope, ingested_at
                )
                VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s, now())
                ON CONFLICT (tenant_id, node_id) DO UPDATE
                   SET node_type     = EXCLUDED.node_type,
                       external_id   = EXCLUDED.external_id,
                       display_name  = EXCLUDED.display_name,
                       attributes    = EXCLUDED.attributes,
                       source_system = EXCLUDED.source_system,
                       access_scope  = EXCLUDED.access_scope,
                       ingested_at   = now();
                """,
                (
                    tid,
                    n.node_id,
                    n.node_type,
                    n.external_id,
                    n.display_name,
                    json.dumps(n.attributes, default=str),
                    n.source_system,
                    n.access_scope,
                ),
            )

        for e in bundle.edges:
            cur.execute(
                """
                INSERT INTO graphlode_brain.edges (
                    tenant_id, edge_id, src_node_id, dst_node_id, edge_type,
                    attributes, event_ts, source_system, access_scope
                )
                VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s)
                ON CONFLICT (tenant_id, edge_id) DO UPDATE
                   SET src_node_id   = EXCLUDED.src_node_id,
                       dst_node_id   = EXCLUDED.dst_node_id,
                       edge_type     = EXCLUDED.edge_type,
                       attributes    = EXCLUDED.attributes,
                       event_ts      = EXCLUDED.event_ts,
                       source_system = EXCLUDED.source_system,
                       access_scope  = EXCLUDED.access_scope;
                """,
                (
                    tid,
                    e.edge_id,
                    e.src_node_id,
                    e.dst_node_id,
                    e.edge_type,
                    json.dumps(e.attributes, default=str),
                    e.event_ts,
                    e.source_system,
                    e.access_scope,
                ),
            )

        for d in bundle.evidence_docs:
            # Fail-closed invariant: NEVER overwrite CUSTOMER_CONFIRMED classification on re-ingest
            cur.execute(
                """
                INSERT INTO graphlode_brain.evidence_docs (
                    tenant_id, evidence_id, source_system, doc_type, external_id,
                    title, body_text, linked_node_id, author, doc_ts,
                    is_internal_only, classification_status, metadata, access_scope, updated_at
                )
                VALUES (
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, %s, %s,
                    %s, 'AUTO_INFERRED', %s::jsonb, %s, now()
                )
                ON CONFLICT (tenant_id, evidence_id) DO UPDATE
                   SET source_system = EXCLUDED.source_system,
                       doc_type      = EXCLUDED.doc_type,
                       external_id   = EXCLUDED.external_id,
                       title         = EXCLUDED.title,
                       body_text     = EXCLUDED.body_text,
                       linked_node_id = EXCLUDED.linked_node_id,
                       author        = EXCLUDED.author,
                       doc_ts        = EXCLUDED.doc_ts,
                       is_internal_only = CASE
                           WHEN graphlode_brain.evidence_docs.classification_status
                                = 'CUSTOMER_CONFIRMED'
                           THEN graphlode_brain.evidence_docs.is_internal_only
                           ELSE EXCLUDED.is_internal_only
                       END,
                       metadata      = EXCLUDED.metadata,
                       access_scope  = EXCLUDED.access_scope,
                       updated_at    = now();
                """,
                (
                    tid,
                    d.evidence_id,
                    d.source_system,
                    d.doc_type,
                    d.external_id,
                    d.title,
                    d.body_text,
                    d.linked_node_id,
                    d.author,
                    d.doc_ts,
                    d.is_internal_only,
                    json.dumps(d.metadata, default=str),
                    d.access_scope,
                ),
            )

        audit_payload: dict[str, Any] = {
            "source_system": bundle.source_system,
            "nodes_upserted": len(bundle.nodes),
            "edges_upserted": len(bundle.edges),
            "docs_upserted": len(bundle.evidence_docs),
            "scrub_attested": bundle.scrub_attestation is not None,
        }
        if bundle.scrub_attestation is not None:
            audit_payload["scrubber_version"] = bundle.scrub_attestation.scrubber_version
            audit_payload["attestation_sha256"] = bundle.scrub_attestation.attestation_sha256

        audit_seq, entry_hash = append_brain_audit_event(
            cur,
            tenant_id=tid,
            event_type="BRAIN_INGEST_COMPLETED",
            actor=actor,
            subject_id=f"{tid}:{bundle.source_system}",
            verdict="INGESTED",
            payload=audit_payload,
        )

    return BrainIngestResponse(
        tenant_id=tid,
        nodes_upserted=len(bundle.nodes),
        edges_upserted=len(bundle.edges),
        docs_upserted=len(bundle.evidence_docs),
        audit_seq=audit_seq,
        entry_hash=entry_hash,
    )


def retrieve_evidence_docs(
    pool: ConnectionCheckoutPool,
    req: BrainRetrieveRequest,
) -> BrainRetrieveResponse:
    """Fail-closed GIN full-text search over Tier-2 evidence_docs with prompt-injection escaping."""
    t0 = time.perf_counter()
    tid = validate_tenant_slug(req.tenant_id)
    is_internal_caller = req.requester_role == "INTERNAL_STAFF"

    hits: list[BrainEvidenceHit] = []
    with tenant_transaction(pool, tid, read_only=True, access_scopes=req.access_scopes) as (
        _,
        cur,
    ):
        cur.execute(
            """
            SELECT ed.evidence_id,
                   ed.doc_type,
                   ed.external_id,
                   ed.title,
                   ed.body_text,
                   ed.linked_node_id,
                   ed.is_internal_only,
                   ed.classification_status,
                   pg_catalog.ts_rank_cd(
                       ed.search_tsv,
                       pg_catalog.websearch_to_tsquery('english', %s)
                   )::DOUBLE PRECISION AS rank_score,
                   ed.metadata
              FROM graphlode_brain.evidence_docs ed
             WHERE ed.tenant_id = %s
               AND ed.search_tsv @@ pg_catalog.websearch_to_tsquery('english', %s)
               AND (%s::BOOLEAN IS TRUE
                    OR (ed.is_internal_only = FALSE
                        AND ed.classification_status = 'CUSTOMER_CONFIRMED'))
               AND (%s::TEXT[] IS NULL OR ed.doc_type = ANY(%s::TEXT[]))
             ORDER BY rank_score DESC, ed.evidence_id ASC
             LIMIT %s;
            """,
            (
                req.query,
                tid,
                req.query,
                is_internal_caller,
                req.doc_types,
                req.doc_types,
                req.limit,
            ),
        )
        for row in cur.fetchall():
            raw_title = str(row[3] or "")
            raw_body = str(row[4] or "")
            hits.append(
                BrainEvidenceHit(
                    evidence_id=str(row[0]),
                    doc_type=str(row[1]),
                    external_id=str(row[2]),
                    title=escape_untrusted_evidence(raw_title, max_chars=256),
                    excerpt=escape_untrusted_evidence(raw_body, max_chars=1200),
                    linked_node_id=str(row[5]) if row[5] is not None else None,
                    is_internal_only=bool(row[6]),
                    classification_status=row[7],
                    rank=round(float(row[8] or 0.0), 6),
                    metadata=dict(row[9] or {}),
                )
            )

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    return BrainRetrieveResponse(
        tenant_id=tid,
        requester_role=req.requester_role,
        hits=hits,
        latency_ms=elapsed_ms,
    )


def verify_audit_chain(
    pool: ConnectionCheckoutPool,
    tenant_id: str,
    *,
    tail_only: bool = False,
) -> BrainAuditVerifyResult:
    """Verify per-tenant SHA-256 audit chain integrity via SQL single-source verifier."""
    tid = validate_tenant_slug(tenant_id)
    fn_name = (
        "graphlode_brain.verify_brain_audit_chain_tail"
        if tail_only
        else "graphlode_brain.verify_brain_audit_chain"
    )
    with tenant_transaction(
        pool,
        tid,
        read_only=tail_only,
        commit=not tail_only,
        access_scopes=("org:default",),
    ) as (_, cur):
        cur.execute(
            f"SELECT valid, checked_rows, first_broken_seq, expected_hash, actual_hash "
            f"FROM {fn_name}(%s);",
            (tid,),
        )
        row = cur.fetchone()
    assert row is not None
    return BrainAuditVerifyResult(
        valid=bool(row[0]),
        checked_rows=int(row[1] or 0),
        first_broken_seq=int(row[2]) if row[2] is not None else None,
        expected_hash=str(row[3]) if row[3] is not None else None,
        actual_hash=str(row[4]) if row[4] is not None else None,
    )


def list_mined_rules(
    pool: ConnectionCheckoutPool,
    tenant_id: str,
    *,
    access_scopes: Sequence[str] = ("org:default",),
) -> list[BrainRuleRecord]:
    """List mined rules visible in the authorized tenant + access scopes."""
    tid = validate_tenant_slug(tenant_id)
    out: list[BrainRuleRecord] = []
    with tenant_transaction(pool, tid, read_only=True, access_scopes=access_scopes) as (_, cur):
        cur.execute(
            """
            SELECT tenant_id, rule_id, rule_kind, rule_tag, rule_title, plain_english,
                   severity, ast_predicate, source_kind, source_doc_id, evidence_refs,
                   prose_vs_data_conflict, backtest_summary, access_scope, status,
                   approved_by, approved_at
              FROM graphlode_brain.mined_rules
             WHERE tenant_id = %s
             ORDER BY CASE status
                          WHEN 'DRAFT' THEN 0
                          WHEN 'CUSTOMER_APPROVED' THEN 1
                          ELSE 2
                      END,
                      rule_kind ASC,
                      rule_id ASC;
            """,
            (tid,),
        )
        for row in cur.fetchall():
            out.append(
                BrainRuleRecord(
                    tenant_id=str(row[0]),
                    rule_id=str(row[1]),
                    rule_kind=row[2],
                    rule_tag=str(row[3]),
                    rule_title=str(row[4]),
                    plain_english=str(row[5]),
                    severity=row[6],
                    ast_predicate=dict(row[7] or {}),
                    source_kind=row[8],
                    source_doc_id=str(row[9]) if row[9] is not None else None,
                    evidence_refs=list(row[10] or []),
                    prose_vs_data_conflict=dict(row[11]) if row[11] is not None else None,
                    backtest_summary=dict(row[12] or {}),
                    access_scope=str(row[13]),
                    status=row[14],
                    approved_by=str(row[15]) if row[15] is not None else None,
                    approved_at=row[16],
                )
            )
    return out


def list_process_maps(
    pool: ConnectionCheckoutPool,
    tenant_id: str,
    *,
    access_scopes: Sequence[str] = ("org:default",),
) -> list[BrainProcessMapRecord]:
    """List mined operational process maps visible in the authorized tenant + access scopes."""
    tid = validate_tenant_slug(tenant_id)
    out: list[BrainProcessMapRecord] = []
    with tenant_transaction(pool, tid, read_only=True, access_scopes=access_scopes) as (_, cur):
        cur.execute(
            """
            SELECT tenant_id, process_id, process_name, process_type, plain_english,
                   stages, transitions, model_config, anomalies, empirical_support,
                   anomalies_detected, access_scope, status, approved_by, approved_at
              FROM graphlode_brain.process_maps
             WHERE tenant_id = %s
             ORDER BY process_id ASC;
            """,
            (tid,),
        )
        for row in cur.fetchall():
            out.append(
                BrainProcessMapRecord(
                    tenant_id=str(row[0]),
                    process_id=str(row[1]),
                    process_name=str(row[2]),
                    process_type=row[3],
                    plain_english=str(row[4]),
                    stages=list(row[5] or []),
                    transitions=list(row[6] or []),
                    model_config_data=dict(row[7] or {}),
                    anomalies=list(row[8] or []),
                    empirical_support=int(row[9] or 0),
                    anomalies_detected=int(row[10] or 0),
                    access_scope=str(row[11]),
                    status=row[12],
                    approved_by=str(row[13]) if row[13] is not None else None,
                    approved_at=row[14],
                )
            )
    return out


def record_rule_decision(
    pool: ConnectionCheckoutPool,
    *,
    tenant_id: str,
    rule_id: str,
    actor: str,
    decision: BrainApprovalStatus,
    conflict_resolution: BrainConflictResolution | None = None,
    custom_ast_predicate: dict[str, Any] | None = None,
    note: str = "",
    access_scopes: Sequence[str] = ("org:default",),
) -> tuple[BrainRuleRecord, int, str]:
    """Record an audited sign-off decision on a mined rule (enforcing GL010 & conflicts)."""
    tid = validate_tenant_slug(tenant_id)
    rid = validate_rule_or_process_id(rule_id)
    clean_actor = actor.strip()
    if not clean_actor:
        raise ValueError("actor must be non-empty")

    with tenant_transaction(pool, tid, access_scopes=access_scopes, commit=True) as (_, cur):
        cur.execute(
            """
            SELECT ast_predicate, prose_vs_data_conflict, status
              FROM graphlode_brain.mined_rules
             WHERE tenant_id = %s AND rule_id = %s
             FOR UPDATE;
            """,
            (tid, rid),
        )
        row = cur.fetchone()
        if row is None:
            raise LookupError(f"Mined rule {rid!r} not found for tenant {tid!r}")

        new_ast: dict[str, Any] = dict(row[0] or {})
        conflict: dict[str, Any] | None = dict(row[1]) if row[1] is not None else None

        if conflict is not None and conflict_resolution is not None:
            if conflict_resolution == "ENFORCE_PROSE":
                prose_pred = conflict.get("prose_predicate")
                if not isinstance(prose_pred, dict):
                    raise ValueError("Conflict metadata missing prose_predicate")
                new_ast = dict(prose_pred)
            elif conflict_resolution == "ADOPT_EMPIRICAL":
                emp_pred = conflict.get("empirical_predicate")
                if not isinstance(emp_pred, dict):
                    raise ValueError("Conflict metadata missing empirical_predicate")
                new_ast = dict(emp_pred)
            elif conflict_resolution == "CUSTOM_OVERRIDE":
                if not isinstance(custom_ast_predicate, dict):
                    raise ValueError(
                        "custom_ast_predicate is required when conflict_resolution=CUSTOM_OVERRIDE"
                    )
                new_ast = dict(custom_ast_predicate)
            conflict = {
                **conflict,
                "resolution_status": conflict_resolution,
                "resolved_by": clean_actor,
                "resolution_note": note.strip()[:512],
            }
        elif custom_ast_predicate is not None:
            new_ast = dict(custom_ast_predicate)

        approved_by = clean_actor if decision == "CUSTOMER_APPROVED" else None
        cur.execute(
            """
            UPDATE graphlode_brain.mined_rules
               SET ast_predicate          = %s::jsonb,
                   prose_vs_data_conflict = %s::jsonb,
                   status                 = %s,
                   approved_by            = %s,
                   approved_at            = CASE
                       WHEN %s = 'CUSTOMER_APPROVED' THEN now()
                       ELSE NULL
                   END
             WHERE tenant_id = %s AND rule_id = %s
            RETURNING tenant_id, rule_id, rule_kind, rule_tag, rule_title, plain_english,
                      severity, ast_predicate, source_kind, source_doc_id, evidence_refs,
                      prose_vs_data_conflict, backtest_summary, access_scope, status,
                      approved_by, approved_at;
            """,
            (
                json.dumps(new_ast, default=str),
                json.dumps(conflict, default=str) if conflict is not None else None,
                decision,
                approved_by,
                decision,
                tid,
                rid,
            ),
        )
        updated = cur.fetchone()
        assert updated is not None

        audit_seq, entry_hash = append_brain_audit_event(
            cur,
            tenant_id=tid,
            event_type="RULE_SIGN_OFF_DECISION",
            actor=clean_actor,
            subject_id=rid,
            verdict=decision,
            payload={
                "rule_id": rid,
                "decision": decision,
                "conflict_resolution": conflict_resolution,
                "note": note.strip()[:512],
            },
        )

    rec = BrainRuleRecord(
        tenant_id=str(updated[0]),
        rule_id=str(updated[1]),
        rule_kind=updated[2],
        rule_tag=str(updated[3]),
        rule_title=str(updated[4]),
        plain_english=str(updated[5]),
        severity=updated[6],
        ast_predicate=dict(updated[7] or {}),
        source_kind=updated[8],
        source_doc_id=str(updated[9]) if updated[9] is not None else None,
        evidence_refs=list(updated[10] or []),
        prose_vs_data_conflict=dict(updated[11]) if updated[11] is not None else None,
        backtest_summary=dict(updated[12] or {}),
        access_scope=str(updated[13]),
        status=updated[14],
        approved_by=str(updated[15]) if updated[15] is not None else None,
        approved_at=updated[16],
    )
    return rec, audit_seq, entry_hash


def record_process_decision(
    pool: ConnectionCheckoutPool,
    *,
    tenant_id: str,
    process_id: str,
    actor: str,
    decision: BrainApprovalStatus,
    contradiction_resolutions: dict[str, str] | None = None,
    note: str = "",
    access_scopes: Sequence[str] = ("org:default",),
) -> tuple[BrainProcessMapRecord, int, str]:
    """Record an audited human sign-off decision on a mined process map."""
    tid = validate_tenant_slug(tenant_id)
    pid = validate_rule_or_process_id(process_id)
    clean_actor = actor.strip()
    if not clean_actor:
        raise ValueError("actor must be non-empty")

    with tenant_transaction(pool, tid, access_scopes=access_scopes, commit=True) as (_, cur):
        cur.execute(
            """
            SELECT anomalies
              FROM graphlode_brain.process_maps
             WHERE tenant_id = %s AND process_id = %s
             FOR UPDATE;
            """,
            (tid, pid),
        )
        row = cur.fetchone()
        if row is None:
            raise LookupError(f"Process map {pid!r} not found for tenant {tid!r}")

        anomalies: list[dict[str, Any]] = [dict(a) for a in (row[0] or []) if isinstance(a, dict)]
        if contradiction_resolutions:
            updated_anomalies: list[dict[str, Any]] = []
            for anomaly in anomalies:
                key = (
                    f"{anomaly.get('node_type', '')}:"
                    f"{anomaly.get('field_a', '')}:{anomaly.get('field_b', '')}"
                )
                if key in contradiction_resolutions:
                    anomaly["customer_resolution"] = contradiction_resolutions[key]
                    anomaly["resolved_by"] = clean_actor
                updated_anomalies.append(anomaly)
            anomalies = updated_anomalies

        approved_by = clean_actor if decision == "CUSTOMER_APPROVED" else None
        cur.execute(
            """
            UPDATE graphlode_brain.process_maps
               SET anomalies   = %s::jsonb,
                   status      = %s,
                   approved_by = %s,
                   approved_at = CASE WHEN %s = 'CUSTOMER_APPROVED' THEN now() ELSE NULL END
             WHERE tenant_id = %s AND process_id = %s
            RETURNING tenant_id, process_id, process_name, process_type, plain_english,
                      stages, transitions, model_config, anomalies, empirical_support,
                      anomalies_detected, access_scope, status, approved_by, approved_at;
            """,
            (
                json.dumps(anomalies, default=str),
                decision,
                approved_by,
                decision,
                tid,
                pid,
            ),
        )
        updated = cur.fetchone()
        assert updated is not None

        audit_seq, entry_hash = append_brain_audit_event(
            cur,
            tenant_id=tid,
            event_type="PROCESS_SIGN_OFF_DECISION",
            actor=clean_actor,
            subject_id=pid,
            verdict=decision,
            payload={
                "process_id": pid,
                "decision": decision,
                "contradiction_resolutions": contradiction_resolutions or {},
                "note": note.strip()[:512],
            },
        )

    rec = BrainProcessMapRecord(
        tenant_id=str(updated[0]),
        process_id=str(updated[1]),
        process_name=str(updated[2]),
        process_type=updated[3],
        plain_english=str(updated[4]),
        stages=list(updated[5] or []),
        transitions=list(updated[6] or []),
        model_config_data=dict(updated[7] or {}),
        anomalies=list(updated[8] or []),
        empirical_support=int(updated[9] or 0),
        anomalies_detected=int(updated[10] or 0),
        access_scope=str(updated[11]),
        status=updated[12],
        approved_by=str(updated[13]) if updated[13] is not None else None,
        approved_at=updated[14],
    )
    return rec, audit_seq, entry_hash


def record_doc_classification(
    pool: ConnectionCheckoutPool,
    *,
    tenant_id: str,
    evidence_id: str,
    actor: str,
    is_internal_only: bool,
    note: str = "",
    access_scopes: Sequence[str] = ("org:default",),
) -> tuple[bool, int, str]:
    """Confirm Public vs. Internal-Only confidentiality on an evidence_docs row."""
    tid = validate_tenant_slug(tenant_id)
    ev_id = evidence_id.strip()
    clean_actor = actor.strip()
    if not ev_id or not clean_actor:
        raise ValueError("evidence_id and actor must be non-empty")

    with tenant_transaction(pool, tid, access_scopes=access_scopes, commit=True) as (_, cur):
        cur.execute(
            """
            UPDATE graphlode_brain.evidence_docs
               SET is_internal_only      = %s,
                   classification_status = 'CUSTOMER_CONFIRMED',
                   updated_at            = now()
             WHERE tenant_id = %s AND evidence_id = %s
            RETURNING is_internal_only;
            """,
            (is_internal_only, tid, ev_id),
        )
        row = cur.fetchone()
        if row is None:
            raise LookupError(f"Evidence document {ev_id!r} not found for tenant {tid!r}")

        audit_seq, entry_hash = append_brain_audit_event(
            cur,
            tenant_id=tid,
            event_type="DOC_CLASSIFICATION_CONFIRMED",
            actor=clean_actor,
            subject_id=ev_id,
            verdict="INTERNAL_ONLY" if is_internal_only else "PUBLIC_CONFIRMED",
            payload={
                "evidence_id": ev_id,
                "is_internal_only": is_internal_only,
                "note": note.strip()[:512],
            },
        )
    return bool(row[0]), audit_seq, entry_hash


def export_approved_skill_markdown(
    pool: ConnectionCheckoutPool,
    tenant_id: str,
    *,
    access_scopes: Sequence[str] = ("org:default",),
) -> str:
    """Export deterministic executable SKILL.md strictly from CUSTOMER_APPROVED artifacts."""
    tid = validate_tenant_slug(tenant_id)
    rules = [
        r
        for r in list_mined_rules(pool, tid, access_scopes=access_scopes)
        if r.status == "CUSTOMER_APPROVED"
    ]
    procs = [
        p
        for p in list_process_maps(pool, tid, access_scopes=access_scopes)
        if p.status == "CUSTOMER_APPROVED"
    ]

    lines: list[str] = [
        "---",
        f"tenant_id: {tid}",
        "artifact: graphlode_company_brain_skill",
        f"approved_rules_count: {len(rules)}",
        f"approved_processes_count: {len(procs)}",
        "---",
        "",
        f"# Executable Company Brain Skill — `{tid}`",
        "",
        "## Approved SAVEPOINT Policy Rules",
        "",
    ]
    if not rules:
        lines.append("_No customer-approved rules active in the current access scopes._")
        lines.append("")
    else:
        for r in rules:
            lines.append(f"### `{r.rule_id}` ({r.rule_kind} / {r.severity} / `{r.rule_tag}`)")
            lines.append(r.plain_english or r.rule_title)
            lines.append("")
            lines.append("```json")
            lines.append(json.dumps(r.ast_predicate, indent=2, sort_keys=True))
            lines.append("```")
            lines.append("")

    lines.append("## Approved Operational Process Maps")
    lines.append("")
    if not procs:
        lines.append("_No customer-approved process maps active in the current access scopes._")
        lines.append("")
    else:
        for p in procs:
            lines.append(f"### `{p.process_id}` — {p.process_name} ({p.process_type})")
            lines.append(p.plain_english)
            lines.append("")
            if p.transitions:
                seq = ", ".join(
                    f"{t.get('from', '?')} -> {t.get('to', '?')}" for t in p.transitions[:20]
                )
                lines.append(f"- **Observed Transitions:** {seq}")
                lines.append("")

    return "\n".join(lines).rstrip() + "\n"
