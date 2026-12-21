"""PostgreSQL 17 persistence, fail-closed retrieval, and sign-off store for `graphlode_brain`."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import psycopg

if TYPE_CHECKING:
    from graphlode.sandbox.skill_store import SkillProjectionStore

from graphlode.brain.gateway import invalidate_tenant_guard_cache
from graphlode.brain.models import (
    BrainApprovalStatus,
    BrainAuditVerifyResult,
    BrainAutonomyTier,
    BrainConflictResolution,
    BrainEvidenceDocSummary,
    BrainEvidenceHit,
    BrainIngestResponse,
    BrainKpiSnapshot,
    BrainProcessMapRecord,
    BrainRetrieveRequest,
    BrainRetrieveResponse,
    BrainRuleRecord,
    BrainWorkbenchStateResponse,
    CanonicalBrainIngestionBundle,
    DomainSkillIn,
    DomainSkillRecord,
    compute_canonical_payload_sha256,
    compute_policy_fingerprint,
    compute_skill_content_sha256,
    is_valid_sha256_hex,
    validate_evidence_id,
    validate_lora_adapter_id,
    validate_rule_or_process_id,
)
from graphlode.db.tx import LOCK_DOMAIN_METADATA, tenant_transaction, validate_access_scopes
from graphlode.runtime.egm_loop import escape_untrusted_evidence
from graphlode.sandbox.engine import ConnectionCheckoutPool
from graphlode.sandbox.outbox import validate_tenant_slug

_GENESIS_HEX = "0" * 64
_MICRO_BATCH_SIZE = 100
_CTRL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _sanitize_markdown_text(text: str, *, max_chars: int = 2000) -> str:
    """Neutralize control bytes, YAML frontmatter delimiters, and fenced code markers."""
    cleaned = _CTRL_CHARS_RE.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
    cleaned = cleaned.replace("```", "'''")
    lines = [
        ("\\---" if line.strip() == "---" else line) for line in cleaned[:max_chars].splitlines()
    ]
    return "\n".join(lines).strip()


def _sanitize_metadata_for_internal(meta: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in meta.items():
        ek = escape_untrusted_evidence(str(k), max_chars=64)
        if isinstance(v, str):
            out[ek] = escape_untrusted_evidence(v, max_chars=512)
        elif isinstance(v, (bool, int, float)) or v is None:
            out[ek] = v
        elif isinstance(v, list):
            out[ek] = [escape_untrusted_evidence(str(x), max_chars=256) for x in v[:32]]
        elif isinstance(v, dict):
            out[ek] = {
                escape_untrusted_evidence(str(sk), max_chars=64): escape_untrusted_evidence(
                    str(sv), max_chars=256
                )
                for sk, sv in list(v.items())[:32]
            }
    return out


def _row_to_rule_record(row: tuple[Any, ...]) -> BrainRuleRecord:
    return BrainRuleRecord(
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


def _row_to_process_record(row: tuple[Any, ...]) -> BrainProcessMapRecord:
    return BrainProcessMapRecord(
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


_DOMAIN_SKILL_COLS = """
    tenant_id, skill_id, version, skill_title, domain_summary,
    evolution_round, parent_sha256, content_sha256, policy_fingerprint_sha256,
    is_external_safe, autonomy_tier, lora_adapter_id,
    operating_sop, context_tool_playbook, common_pitfalls, validator_checklist,
    trigger_config, evidence_refs, probe_summary, source_kind,
    access_scope, status, approved_by, approved_at, created_at, updated_at
"""


def _row_to_domain_skill_record(
    row: tuple[Any, ...],
    *,
    current_policy_fp: str | None = None,
) -> DomainSkillRecord:
    row_fp = str(row[8]).strip()
    probe = dict(row[18] or {})
    drift = bool(probe.get("policy_drift_detected")) or (
        current_policy_fp is not None and row_fp != current_policy_fp
    )
    return DomainSkillRecord(
        tenant_id=str(row[0]),
        skill_id=str(row[1]),
        version=int(row[2]),
        skill_title=str(row[3]),
        domain_summary=str(row[4] or ""),
        evolution_round=int(row[5] or 0),
        parent_sha256=str(row[6]).strip(),
        content_sha256=str(row[7]).strip(),
        policy_fingerprint_sha256=row_fp,
        policy_drift_detected=drift,
        is_external_safe=bool(row[9]),
        autonomy_tier=row[10],
        lora_adapter_id=str(row[11]) if row[11] is not None else None,
        operating_sop=str(row[12]),
        context_tool_playbook=str(row[13]),
        common_pitfalls=str(row[14]),
        validator_checklist=str(row[15]),
        trigger_config=dict(row[16] or {}),
        evidence_refs=list(row[17] or []),
        probe_summary=probe,
        source_kind=row[19],
        access_scope=str(row[20]),
        status=row[21],
        approved_by=str(row[22]) if row[22] is not None else None,
        approved_at=row[23],
        created_at=row[24],
        updated_at=row[25],
    )


def _fetch_tenant_policy_fingerprint_cur(cur: psycopg.Cursor[Any], tid: str) -> str:
    cur.execute(
        """
        SELECT rule_id, rule_kind, rule_tag, severity, ast_predicate
          FROM graphlode_brain.mined_rules
         WHERE tenant_id = %s
           AND status = 'CUSTOMER_APPROVED'
         ORDER BY rule_id ASC;
        """,
        (tid,),
    )
    rule_rows = [(str(r[0]), str(r[1]), str(r[2]), str(r[3]), r[4]) for r in cur.fetchall()]
    cur.execute(
        """
        SELECT process_id, process_type, stages, transitions, model_config
          FROM graphlode_brain.process_maps
         WHERE tenant_id = %s
           AND status = 'CUSTOMER_APPROVED'
         ORDER BY process_id ASC;
        """,
        (tid,),
    )
    proc_rows = [
        (
            str(r[0]),
            str(r[1]),
            list(r[2] or []),
            list(r[3] or []),
            dict(r[4] or {}),
        )
        for r in cur.fetchall()
    ]
    return compute_policy_fingerprint(rule_rows, proc_rows)


def _append_brain_audit_event_for_scopes(
    cur: psycopg.Cursor[Any],
    *,
    tenant_id: str,
    event_type: str,
    actor: str,
    subject_id: str,
    verdict: str,
    payload: dict[str, Any],
    effective_scopes: Sequence[str],
) -> tuple[int, str]:
    """Seal an `audit_trail` entry even when caller lacks `org:default` SELECT scope."""
    if "org:default" in effective_scopes:
        return append_brain_audit_event(
            cur,
            tenant_id=tenant_id,
            event_type=event_type,
            actor=actor,
            subject_id=subject_id,
            verdict=verdict,
            payload=payload,
        )
    tid = validate_tenant_slug(tenant_id)
    ev_type = event_type.strip()[:64]
    clean_actor = actor.strip()[:128]
    clean_subj = subject_id.strip()[:256]
    clean_verdict = verdict.strip()[:64]
    if not ev_type or not clean_actor or not clean_subj or not clean_verdict:
        raise ValueError("event_type, actor, subject_id, and verdict must be non-empty")
    payload_json = json.dumps(payload, sort_keys=True, allow_nan=False, default=str)
    payload_sha = compute_canonical_payload_sha256(payload)
    cur.execute(
        """
        INSERT INTO graphlode_brain.audit_trail (
            tenant_id, tenant_seq, event_type, actor, subject_id, verdict,
            payload, payload_sha256, prev_hash, entry_hash, access_scope
        )
        VALUES (%s, 1, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, 'org:default');
        """,
        (
            tid,
            ev_type,
            clean_actor,
            clean_subj,
            clean_verdict,
            payload_json,
            payload_sha,
            _GENESIS_HEX,
            _GENESIS_HEX,
        ),
    )
    invalidate_tenant_guard_cache(tid)
    return 0, _GENESIS_HEX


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
    ev_type = event_type.strip()[:64]
    clean_actor = actor.strip()[:128]
    clean_subj = subject_id.strip()[:256]
    clean_verdict = verdict.strip()[:64]
    if not ev_type or not clean_actor or not clean_subj or not clean_verdict:
        raise ValueError("event_type, actor, subject_id, and verdict must be non-empty")

    payload_json = json.dumps(payload, sort_keys=True, allow_nan=False, default=str)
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
            ev_type,
            clean_actor,
            clean_subj,
            clean_verdict,
            payload_json,
            payload_sha,
            _GENESIS_HEX,
            _GENESIS_HEX,
        ),
    )
    row = cur.fetchone()
    assert row is not None
    invalidate_tenant_guard_cache(tid)
    return int(row[0]), str(row[1])


def upsert_brain_bundle(
    pool: ConnectionCheckoutPool,
    bundle: CanonicalBrainIngestionBundle,
    *,
    actor: str = "ingest:brain_api",
    access_scopes: Sequence[str] = ("org:default",),
) -> BrainIngestResponse:
    """PK-sorted, micro-batched (<=100), LOCK_DOMAIN_METADATA-serialized upsert.

    Server-authorized `access_scopes` are strictly enforced: any bundle item targeting an
    unauthorized `access_scope` raises `PermissionError` before touching PostgreSQL.
    Stub nodes (`_stub: true`) merge attributes non-destructively; `evidence_docs` never
    clobber `CUSTOMER_CONFIRMED` confidentiality on idempotent re-ingest (while content edits
    on public docs are automatically demoted back to internal-only by DB trigger).
    """
    tid = validate_tenant_slug(bundle.tenant_id)
    effective_scopes = validate_access_scopes(access_scopes)
    scope_set = set(effective_scopes)

    for n in bundle.nodes:
        if n.access_scope not in scope_set:
            raise PermissionError(
                f"Node {n.node_id!r} access_scope {n.access_scope!r} is outside authorized scopes"
            )
    for e in bundle.edges:
        if e.access_scope not in scope_set:
            raise PermissionError(
                f"Edge {e.edge_id!r} access_scope {e.access_scope!r} is outside authorized scopes"
            )
    for d in bundle.evidence_docs:
        if d.access_scope not in scope_set:
            raise PermissionError(
                f"Evidence doc {d.evidence_id!r} access_scope {d.access_scope!r} "
                "is outside authorized scopes"
            )

    sorted_nodes = sorted(bundle.nodes, key=lambda item: item.node_id)
    sorted_edges = sorted(bundle.edges, key=lambda item: item.edge_id)
    sorted_docs = sorted(bundle.evidence_docs, key=lambda item: item.evidence_id)

    node_rows: list[tuple[Any, ...]] = []
    for n in sorted_nodes:
        is_stub = bool(n.attributes.get("_stub"))
        clean_attrs = {k: v for k, v in n.attributes.items() if k != "_stub"}
        node_rows.append(
            (
                tid,
                n.node_id,
                n.node_type,
                n.external_id,
                n.display_name,
                json.dumps(clean_attrs, allow_nan=False, default=str),
                n.source_system,
                n.access_scope,
                is_stub,
                is_stub,
            )
        )
    edge_rows = [
        (
            tid,
            e.edge_id,
            e.src_node_id,
            e.dst_node_id,
            e.edge_type,
            json.dumps(e.attributes, allow_nan=False, default=str),
            e.event_ts,
            e.source_system,
            e.access_scope,
        )
        for e in sorted_edges
    ]
    doc_rows = [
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
            True,  # Always insert fail-closed is_internal_only=TRUE (trigger enforces GL010)
            json.dumps(d.metadata, allow_nan=False, default=str),
            d.access_scope,
        )
        for d in sorted_docs
    ]

    with tenant_transaction(
        pool,
        tid,
        access_scopes=effective_scopes,
        advisory_lock_domain=LOCK_DOMAIN_METADATA,
        statement_timeout="10s",
        commit=True,
    ) as (_, cur):
        for i in range(0, len(node_rows), _MICRO_BATCH_SIZE):
            cur.executemany(
                """
                INSERT INTO graphlode_brain.nodes (
                    tenant_id, node_id, node_type, external_id, display_name,
                    attributes, source_system, access_scope, ingested_at
                )
                VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s, now())
                ON CONFLICT (tenant_id, node_id) DO UPDATE
                   SET node_type     = EXCLUDED.node_type,
                       external_id   = EXCLUDED.external_id,
                       display_name  = CASE
                           WHEN %s::BOOLEAN
                                AND pg_catalog.length(graphlode_brain.nodes.display_name) > 0
                           THEN graphlode_brain.nodes.display_name
                           ELSE EXCLUDED.display_name
                       END,
                       attributes    = CASE
                           WHEN %s::BOOLEAN
                           THEN EXCLUDED.attributes || graphlode_brain.nodes.attributes
                           ELSE EXCLUDED.attributes
                       END,
                       source_system = EXCLUDED.source_system,
                       access_scope  = EXCLUDED.access_scope,
                       ingested_at   = now();
                """,
                node_rows[i : i + _MICRO_BATCH_SIZE],
            )

        for i in range(0, len(edge_rows), _MICRO_BATCH_SIZE):
            cur.executemany(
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
                edge_rows[i : i + _MICRO_BATCH_SIZE],
            )

        for i in range(0, len(doc_rows), _MICRO_BATCH_SIZE):
            cur.executemany(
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
                       linked_node_id = COALESCE(
                           EXCLUDED.linked_node_id,
                           graphlode_brain.evidence_docs.linked_node_id
                       ),
                       author        = EXCLUDED.author,
                       doc_ts        = EXCLUDED.doc_ts,
                       is_internal_only = CASE
                           WHEN graphlode_brain.evidence_docs.classification_status
                                = 'CUSTOMER_CONFIRMED'
                           THEN graphlode_brain.evidence_docs.is_internal_only
                           ELSE TRUE
                       END,
                       metadata      = EXCLUDED.metadata,
                       access_scope  = EXCLUDED.access_scope,
                       updated_at    = now();
                """,
                doc_rows[i : i + _MICRO_BATCH_SIZE],
            )

        audit_payload: dict[str, Any] = {
            "source_system": bundle.source_system,
            "nodes_upserted": len(node_rows),
            "edges_upserted": len(edge_rows),
            "docs_upserted": len(doc_rows),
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

    invalidate_tenant_guard_cache(tid)
    return BrainIngestResponse(
        tenant_id=tid,
        nodes_upserted=len(node_rows),
        edges_upserted=len(edge_rows),
        docs_upserted=len(doc_rows),
        audit_seq=audit_seq,
        entry_hash=entry_hash,
    )


def retrieve_evidence_docs(
    pool: ConnectionCheckoutPool,
    req: BrainRetrieveRequest,
    *,
    access_scopes: Sequence[str] = ("org:default",),
) -> BrainRetrieveResponse:
    """Fail-closed GIN full-text search over Tier-2 evidence_docs with prompt-injection escaping."""
    t0 = time.perf_counter()
    tid = validate_tenant_slug(req.tenant_id)
    scopes = validate_access_scopes(access_scopes)
    is_internal_caller = req.requester_role == "INTERNAL_STAFF"

    hits: list[BrainEvidenceHit] = []
    with tenant_transaction(pool, tid, read_only=True, access_scopes=scopes) as (_, cur):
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
            safe_meta = (
                _sanitize_metadata_for_internal(dict(row[9] or {})) if is_internal_caller else {}
            )
            hits.append(
                BrainEvidenceHit(
                    evidence_id=str(row[0]),
                    doc_type=str(row[1]),
                    external_id=str(row[2]),
                    title=escape_untrusted_evidence(raw_title, max_chars=256),
                    excerpt=escape_untrusted_evidence(raw_body, max_chars=1200),
                    linked_node_id=str(row[5]) if (is_internal_caller and row[5]) else None,
                    is_internal_only=bool(row[6]),
                    classification_status=row[7],
                    rank=round(float(row[8] or 0.0), 6),
                    metadata=safe_meta,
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
        return [_row_to_rule_record(r) for r in cur.fetchall()]


def list_process_maps(
    pool: ConnectionCheckoutPool,
    tenant_id: str,
    *,
    access_scopes: Sequence[str] = ("org:default",),
) -> list[BrainProcessMapRecord]:
    """List mined operational process maps visible in the authorized tenant + access scopes."""
    tid = validate_tenant_slug(tenant_id)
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
        return [_row_to_process_record(r) for r in cur.fetchall()]


def _fetch_evidence_docs_cur(
    cur: psycopg.Cursor[Any],
    tid: str,
    *,
    capped_limit: int,
) -> list[BrainEvidenceDocSummary]:
    cur.execute(
        """
        SELECT evidence_id, source_system, doc_type, external_id, title,
               linked_node_id, is_internal_only, classification_status, access_scope
          FROM graphlode_brain.evidence_docs
         WHERE tenant_id = %s
         ORDER BY CASE WHEN doc_type IN ('PolicyDoc', 'KnowledgeDoc') THEN 0 ELSE 1 END,
                  CASE classification_status WHEN 'AUTO_INFERRED' THEN 0 ELSE 1 END,
                  doc_type ASC,
                  evidence_id ASC
         LIMIT %s;
        """,
        (tid, capped_limit),
    )
    return [
        BrainEvidenceDocSummary(
            evidence_id=str(r[0]),
            source_system=str(r[1]),
            doc_type=str(r[2]),
            external_id=str(r[3]),
            title=str(r[4] or ""),
            linked_node_id=str(r[5]) if r[5] is not None else None,
            is_internal_only=bool(r[6]),
            classification_status=r[7],
            access_scope=str(r[8]),
        )
        for r in cur.fetchall()
    ]


def _fetch_brain_kpis_cur(
    cur: psycopg.Cursor[Any],
    tid: str,
    *,
    include_audit_tail: bool,
) -> BrainKpiSnapshot:
    cur.execute(
        "SELECT count(*) FROM graphlode_brain.nodes WHERE tenant_id = %s;",
        (tid,),
    )
    nodes_cnt = int((cur.fetchone() or (0,))[0])
    cur.execute(
        "SELECT count(*) FROM graphlode_brain.edges WHERE tenant_id = %s;",
        (tid,),
    )
    edges_cnt = int((cur.fetchone() or (0,))[0])
    cur.execute(
        """
        SELECT count(*),
               count(*) FILTER (
                   WHERE is_internal_only = FALSE
                     AND classification_status = 'CUSTOMER_CONFIRMED'
               )
          FROM graphlode_brain.evidence_docs
         WHERE tenant_id = %s;
        """,
        (tid,),
    )
    doc_row = cur.fetchone() or (0, 0)
    cur.execute(
        """
        SELECT count(*) FILTER (WHERE status = 'DRAFT'),
               count(*) FILTER (WHERE status = 'CUSTOMER_APPROVED'),
               count(*) FILTER (WHERE status = 'CUSTOMER_REJECTED'),
               count(*) FILTER (
                   WHERE prose_vs_data_conflict IS NOT NULL
                     AND COALESCE(prose_vs_data_conflict->>'resolution_status', 'UNRESOLVED')
                         = 'UNRESOLVED'
               ),
               max((backtest_summary->>'savepoint_p50_ms')::DOUBLE PRECISION)
                   FILTER (WHERE backtest_summary ? 'savepoint_p50_ms'),
               max((backtest_summary->>'savepoint_p95_ms')::DOUBLE PRECISION)
                   FILTER (WHERE backtest_summary ? 'savepoint_p95_ms')
          FROM graphlode_brain.mined_rules
         WHERE tenant_id = %s;
        """,
        (tid,),
    )
    r_row = cur.fetchone() or (0, 0, 0, 0, None, None)
    cur.execute(
        """
        SELECT count(*) FILTER (WHERE status = 'DRAFT'),
               count(*) FILTER (WHERE status = 'CUSTOMER_APPROVED')
          FROM graphlode_brain.process_maps
         WHERE tenant_id = %s;
        """,
        (tid,),
    )
    p_row = cur.fetchone() or (0, 0)
    cur.execute(
        """
        SELECT count(*) FILTER (WHERE status = 'DRAFT'),
               count(*) FILTER (WHERE status = 'CUSTOMER_APPROVED')
          FROM graphlode_brain.domain_skills
         WHERE tenant_id = %s;
        """,
        (tid,),
    )
    s_row = cur.fetchone() or (0, 0)
    if include_audit_tail:
        cur.execute(
            "SELECT valid, checked_rows FROM graphlode_brain.verify_brain_audit_chain_tail(%s);",
            (tid,),
        )
        a_row = cur.fetchone() or (True, 0)
    else:
        a_row = (True, 0)

    return BrainKpiSnapshot(
        tenant_id=tid,
        nodes_count=nodes_cnt,
        edges_count=edges_cnt,
        evidence_docs_count=int(doc_row[0] or 0),
        public_confirmed_docs_count=int(doc_row[1] or 0),
        draft_rules_count=int(r_row[0] or 0),
        approved_rules_count=int(r_row[1] or 0),
        rejected_rules_count=int(r_row[2] or 0),
        unresolved_conflicts_count=int(r_row[3] or 0),
        draft_processes_count=int(p_row[0] or 0),
        approved_processes_count=int(p_row[1] or 0),
        draft_skills_count=int(s_row[0] or 0),
        approved_skills_count=int(s_row[1] or 0),
        savepoint_p50_ms=round(float(r_row[4]), 3) if r_row[4] is not None else None,
        savepoint_p95_ms=round(float(r_row[5]), 3) if r_row[5] is not None else None,
        audit_chain_valid=bool(a_row[0]),
        audit_tail_checked_rows=int(a_row[1] or 0),
    )


def list_evidence_docs(
    pool: ConnectionCheckoutPool,
    tenant_id: str,
    *,
    access_scopes: Sequence[str] = ("org:default",),
    limit: int = 200,
) -> list[BrainEvidenceDocSummary]:
    """List Tier-2 evidence documents for Screen D confidentiality confirmation."""
    tid = validate_tenant_slug(tenant_id)
    capped_limit = max(1, min(limit, 500))
    with tenant_transaction(pool, tid, read_only=True, access_scopes=access_scopes) as (_, cur):
        return _fetch_evidence_docs_cur(cur, tid, capped_limit=capped_limit)


def get_brain_kpis(
    pool: ConnectionCheckoutPool,
    tenant_id: str,
    *,
    access_scopes: Sequence[str] = ("org:default",),
) -> BrainKpiSnapshot:
    """Fetch Screen D KPI summary + O(delta) audit chain tail status in a single read-only tx."""
    tid = validate_tenant_slug(tenant_id)
    scopes = validate_access_scopes(access_scopes)
    with tenant_transaction(
        pool,
        tid,
        read_only=True,
        repeatable_read=True,
        access_scopes=scopes,
    ) as (_, cur):
        return _fetch_brain_kpis_cur(cur, tid, include_audit_tail=("org:default" in scopes))


def get_brain_workbench_snapshot(
    pool: ConnectionCheckoutPool,
    tenant_id: str,
    *,
    access_scopes: Sequence[str] = ("org:default",),
    docs_limit: int = 200,
) -> BrainWorkbenchStateResponse:
    """Fetch Screen D KPIs, rules, process maps & docs in one REPEATABLE READ snapshot."""
    tid = validate_tenant_slug(tenant_id)
    scopes = validate_access_scopes(access_scopes)
    capped_limit = max(1, min(docs_limit, 500))
    with tenant_transaction(
        pool,
        tid,
        read_only=True,
        repeatable_read=True,
        access_scopes=scopes,
    ) as (_, cur):
        cur.execute("SELECT 1 FROM graphlode.tenants WHERE tenant_id = %s;", (tid,))
        if cur.fetchone() is None:
            raise LookupError(f"Tenant {tid!r} not found")
        kpis = _fetch_brain_kpis_cur(cur, tid, include_audit_tail=("org:default" in scopes))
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
        rules = [_row_to_rule_record(r) for r in cur.fetchall()]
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
        procs = [_row_to_process_record(r) for r in cur.fetchall()]
        docs = _fetch_evidence_docs_cur(cur, tid, capped_limit=capped_limit)
        current_fp = _fetch_tenant_policy_fingerprint_cur(cur, tid)
        cur.execute(
            f"""
            SELECT {_DOMAIN_SKILL_COLS}
              FROM graphlode_brain.domain_skills
             WHERE tenant_id = %s
               AND status <> 'SUPERSEDED'
             ORDER BY skill_id ASC,
                      CASE status
                          WHEN 'CUSTOMER_APPROVED' THEN 0
                          WHEN 'DRAFT' THEN 1
                          ELSE 2
                      END,
                      version DESC;
            """,
            (tid,),
        )
        skills = [
            _row_to_domain_skill_record(r, current_policy_fp=current_fp) for r in cur.fetchall()
        ]
        cur.execute(
            f"""
            SELECT {_DOMAIN_SKILL_COLS}
              FROM graphlode_brain.domain_skills
             WHERE tenant_id = %s
               AND status = 'SUPERSEDED'
             ORDER BY skill_id ASC, version DESC
             LIMIT 256;
            """,
            (tid,),
        )
        superseded_skills = [
            _row_to_domain_skill_record(r, current_policy_fp=current_fp) for r in cur.fetchall()
        ]

    return BrainWorkbenchStateResponse(
        tenant_id=tid,
        kpis=kpis,
        policy_fingerprint_sha256=current_fp,
        rules=rules,
        processes=procs,
        evidence_docs=docs,
        domain_skills=skills,
        superseded_domain_skills=superseded_skills,
    )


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
    """Record an audited sign-off decision on a mined rule (LOCK_DOMAIN_METADATA + GL010)."""
    tid = validate_tenant_slug(tenant_id)
    rid = validate_rule_or_process_id(rule_id)
    clean_actor = actor.strip()
    if not clean_actor:
        raise ValueError("actor must be non-empty")

    with tenant_transaction(
        pool,
        tid,
        access_scopes=access_scopes,
        advisory_lock_domain=LOCK_DOMAIN_METADATA,
        commit=True,
    ) as (_, cur):
        cur.execute(
            """
            SELECT ast_predicate, prose_vs_data_conflict, status, backtest_summary
              FROM graphlode_brain.mined_rules
             WHERE tenant_id = %s AND rule_id = %s
             FOR UPDATE;
            """,
            (tid, rid),
        )
        row = cur.fetchone()
        if row is None:
            raise LookupError(f"Mined rule {rid!r} not found for tenant {tid!r}")

        orig_ast: dict[str, Any] = dict(row[0] or {})
        new_ast: dict[str, Any] = dict(orig_ast)
        conflict: dict[str, Any] | None = dict(row[1]) if row[1] is not None else None
        backtest_summary: dict[str, Any] = dict(row[3] or {})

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

        # Invalidate stale backtest_summary whenever AST predicate mutates
        if new_ast != orig_ast:
            backtest_summary = {}

        approved_by = clean_actor if decision == "CUSTOMER_APPROVED" else None
        cur.execute(
            """
            UPDATE graphlode_brain.mined_rules
               SET ast_predicate          = %s::jsonb,
                   prose_vs_data_conflict = %s::jsonb,
                   backtest_summary       = %s::jsonb,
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
                json.dumps(new_ast, allow_nan=False, default=str),
                json.dumps(conflict, allow_nan=False, default=str)
                if conflict is not None
                else None,
                json.dumps(backtest_summary, allow_nan=False, default=str),
                decision,
                approved_by,
                decision,
                tid,
                rid,
            ),
        )
        updated = cur.fetchone()
        assert updated is not None
        actual_status = str(updated[14])

        # Audit verdict reflects ACTUAL post-trigger DB status (never hides auto-demotion!)
        audit_seq, entry_hash = append_brain_audit_event(
            cur,
            tenant_id=tid,
            event_type="RULE_SIGN_OFF_DECISION",
            actor=clean_actor,
            subject_id=rid,
            verdict=actual_status,
            payload={
                "rule_id": rid,
                "requested_decision": decision,
                "actual_status": actual_status,
                "auto_demoted": actual_status != decision,
                "ast_sha256": compute_canonical_payload_sha256(new_ast),
                "conflict_resolution": conflict_resolution,
                "note": note.strip()[:512],
            },
        )

    invalidate_tenant_guard_cache(tid)
    return _row_to_rule_record(updated), audit_seq, entry_hash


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
    """Record an audited sign-off decision on a mined process map (LOCK_DOMAIN_METADATA)."""
    tid = validate_tenant_slug(tenant_id)
    pid = validate_rule_or_process_id(process_id)
    clean_actor = actor.strip()
    if not clean_actor:
        raise ValueError("actor must be non-empty")

    with tenant_transaction(
        pool,
        tid,
        access_scopes=access_scopes,
        advisory_lock_domain=LOCK_DOMAIN_METADATA,
        commit=True,
    ) as (_, cur):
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
                if anomaly.get("anomaly_kind") == "FIELD_CONTRADICTION":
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
                json.dumps(anomalies, allow_nan=False, default=str),
                decision,
                approved_by,
                decision,
                tid,
                pid,
            ),
        )
        updated = cur.fetchone()
        assert updated is not None
        actual_status = str(updated[12])

        audit_seq, entry_hash = append_brain_audit_event(
            cur,
            tenant_id=tid,
            event_type="PROCESS_SIGN_OFF_DECISION",
            actor=clean_actor,
            subject_id=pid,
            verdict=actual_status,
            payload={
                "process_id": pid,
                "requested_decision": decision,
                "actual_status": actual_status,
                "contradiction_resolutions": contradiction_resolutions or {},
                "note": note.strip()[:512],
            },
        )

    invalidate_tenant_guard_cache(tid)
    return _row_to_process_record(updated), audit_seq, entry_hash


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
    ev_id = validate_evidence_id(evidence_id)
    clean_actor = actor.strip()
    if not clean_actor:
        raise ValueError("actor must be non-empty")

    with tenant_transaction(
        pool,
        tid,
        access_scopes=access_scopes,
        advisory_lock_domain=LOCK_DOMAIN_METADATA,
        commit=True,
    ) as (_, cur):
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
    invalidate_tenant_guard_cache(tid)
    return bool(row[0]), audit_seq, entry_hash


def upsert_domain_skill_draft(
    pool: ConnectionCheckoutPool,
    *,
    tenant_id: str,
    skill: DomainSkillIn,
    actor: str,
    policy_fingerprint_sha256: str | None = None,
    note: str = "",
    access_scopes: Sequence[str] = ("org:default",),
) -> DomainSkillRecord:
    """Stage or update a `DRAFT` domain skill version without disturbing active versions."""
    tid = validate_tenant_slug(tenant_id)
    effective_scopes = validate_access_scopes(access_scopes)
    if skill.access_scope not in set(effective_scopes):
        raise PermissionError(
            f"Domain skill {skill.skill_id!r} access_scope {skill.access_scope!r} "
            "is outside authorized scopes"
        )
    clean_actor = actor.strip()
    if not clean_actor:
        raise ValueError("actor must be non-empty")

    explicit_fp: str | None = None
    if policy_fingerprint_sha256 is not None and policy_fingerprint_sha256.strip():
        candidate_fp = policy_fingerprint_sha256.strip()
        if not is_valid_sha256_hex(candidate_fp):
            raise ValueError(f"Invalid policy_fingerprint_sha256: {policy_fingerprint_sha256!r}")
        explicit_fp = candidate_fp

    content_sha = compute_skill_content_sha256(skill)

    with tenant_transaction(
        pool,
        tid,
        access_scopes=effective_scopes,
        advisory_lock_domain=LOCK_DOMAIN_METADATA,
        commit=True,
    ) as (_, cur):
        current_fp = _fetch_tenant_policy_fingerprint_cur(cur, tid)
        effective_fp = explicit_fp if explicit_fp is not None else current_fp

        cur.execute(
            """
            SELECT version, status, content_sha256
              FROM graphlode_brain.domain_skills
             WHERE tenant_id = %s AND skill_id = %s
             ORDER BY version DESC
             FOR UPDATE;
            """,
            (tid, skill.skill_id),
        )
        existing = cur.fetchall()
        approved_sha: str | None = None
        draft_version: int | None = None
        max_version = 0
        for row in existing:
            ver = int(row[0])
            st = str(row[1])
            max_version = max(max_version, ver)
            if st == "CUSTOMER_APPROVED":
                approved_sha = str(row[2]).strip()
            elif st == "DRAFT":
                draft_version = ver

        target_version = draft_version if draft_version is not None else (max_version + 1)
        if approved_sha is not None:
            parent_sha = approved_sha
        else:
            prior_sha = next(
                (str(r[2]).strip() for r in existing if int(r[0]) < target_version),
                None,
            )
            parent_sha = prior_sha if prior_sha is not None else _GENESIS_HEX

        if draft_version is not None:
            target_version = draft_version
            cur.execute(
                f"""
                UPDATE graphlode_brain.domain_skills
                   SET skill_title               = %s,
                       domain_summary            = %s,
                       evolution_round           = %s,
                       parent_sha256             = %s,
                       content_sha256            = %s,
                       policy_fingerprint_sha256 = %s,
                       is_external_safe          = %s,
                       autonomy_tier             = %s,
                       lora_adapter_id           = %s,
                       operating_sop             = %s,
                       context_tool_playbook     = %s,
                       common_pitfalls           = %s,
                       validator_checklist       = %s,
                       trigger_config            = %s::jsonb,
                       evidence_refs             = %s::jsonb,
                       probe_summary             = %s::jsonb,
                       source_kind               = %s,
                       access_scope              = %s
                 WHERE tenant_id = %s AND skill_id = %s AND version = %s AND status = 'DRAFT'
                RETURNING {_DOMAIN_SKILL_COLS};
                """,
                (
                    skill.skill_title,
                    skill.domain_summary,
                    skill.evolution_round,
                    parent_sha,
                    content_sha,
                    effective_fp,
                    skill.is_external_safe,
                    skill.autonomy_tier,
                    skill.lora_adapter_id,
                    skill.operating_sop,
                    skill.context_tool_playbook,
                    skill.common_pitfalls,
                    skill.validator_checklist,
                    json.dumps(skill.trigger_config, allow_nan=False, default=str),
                    json.dumps(skill.evidence_refs, allow_nan=False, default=str),
                    json.dumps(skill.probe_summary, allow_nan=False, default=str),
                    skill.source_kind,
                    skill.access_scope,
                    tid,
                    skill.skill_id,
                    target_version,
                ),
            )
        else:
            target_version = max_version + 1
            cur.execute(
                f"""
                INSERT INTO graphlode_brain.domain_skills (
                    tenant_id, skill_id, version, skill_title, domain_summary,
                    evolution_round, parent_sha256, content_sha256, policy_fingerprint_sha256,
                    is_external_safe, autonomy_tier, lora_adapter_id,
                    operating_sop, context_tool_playbook, common_pitfalls, validator_checklist,
                    trigger_config, evidence_refs, probe_summary, source_kind,
                    access_scope, status
                )
                VALUES (
                    %s, %s, %s, %s, %s,
                    %s, %s, %s, %s,
                    %s, %s, %s,
                    %s, %s, %s, %s,
                    %s::jsonb, %s::jsonb, %s::jsonb, %s,
                    %s, 'DRAFT'
                )
                RETURNING {_DOMAIN_SKILL_COLS};
                """,
                (
                    tid,
                    skill.skill_id,
                    target_version,
                    skill.skill_title,
                    skill.domain_summary,
                    skill.evolution_round,
                    parent_sha,
                    content_sha,
                    effective_fp,
                    skill.is_external_safe,
                    skill.autonomy_tier,
                    skill.lora_adapter_id,
                    skill.operating_sop,
                    skill.context_tool_playbook,
                    skill.common_pitfalls,
                    skill.validator_checklist,
                    json.dumps(skill.trigger_config, allow_nan=False, default=str),
                    json.dumps(skill.evidence_refs, allow_nan=False, default=str),
                    json.dumps(skill.probe_summary, allow_nan=False, default=str),
                    skill.source_kind,
                    skill.access_scope,
                ),
            )

        saved = cur.fetchone()
        assert saved is not None

        _append_brain_audit_event_for_scopes(
            cur,
            tenant_id=tid,
            event_type="SKILL_DRAFT_STAGED",
            actor=clean_actor,
            subject_id=f"{skill.skill_id}:v{target_version}",
            verdict="DRAFT",
            payload={
                "skill_id": skill.skill_id,
                "version": target_version,
                "content_sha256": content_sha,
                "parent_sha256": parent_sha,
                "policy_fingerprint_sha256": effective_fp,
                "source_kind": skill.source_kind,
                "evolution_round": skill.evolution_round,
                "is_external_safe": skill.is_external_safe,
                "note": note.strip()[:512],
            },
            effective_scopes=effective_scopes,
        )

    invalidate_tenant_guard_cache(tid)
    return _row_to_domain_skill_record(saved, current_policy_fp=current_fp)


def list_domain_skills(
    pool: ConnectionCheckoutPool,
    tenant_id: str,
    *,
    include_superseded: bool = False,
    access_scopes: Sequence[str] = ("org:default",),
) -> list[DomainSkillRecord]:
    """List domain skills visible in the authorized tenant + access scopes."""
    tid = validate_tenant_slug(tenant_id)
    scopes = validate_access_scopes(access_scopes)
    with tenant_transaction(
        pool, tid, read_only=True, repeatable_read=True, access_scopes=scopes
    ) as (_, cur):
        current_fp = _fetch_tenant_policy_fingerprint_cur(cur, tid)
        cur.execute(
            f"""
            SELECT {_DOMAIN_SKILL_COLS}
              FROM graphlode_brain.domain_skills
             WHERE tenant_id = %s
               AND (%s::BOOLEAN IS TRUE OR status <> 'SUPERSEDED')
             ORDER BY skill_id ASC,
                      CASE status
                          WHEN 'CUSTOMER_APPROVED' THEN 0
                          WHEN 'DRAFT' THEN 1
                          WHEN 'CUSTOMER_REJECTED' THEN 2
                          ELSE 3
                      END,
                      version DESC;
            """,
            (tid, include_superseded),
        )
        return [
            _row_to_domain_skill_record(r, current_policy_fp=current_fp) for r in cur.fetchall()
        ]


def record_skill_decision(
    pool: ConnectionCheckoutPool,
    *,
    tenant_id: str,
    skill_id: str,
    version: int | None = None,
    actor: str,
    decision: Literal["DRAFT", "CUSTOMER_APPROVED", "CUSTOMER_REJECTED"],
    autonomy_tier: BrainAutonomyTier | None = None,
    lora_adapter_id: str | None = None,
    note: str = "",
    access_scopes: Sequence[str] = ("org:default",),
) -> tuple[DomainSkillRecord, int, str]:
    """Record an audited Screen D sign-off decision on a domain skill (0ms supersession)."""
    tid = validate_tenant_slug(tenant_id)
    sid = validate_rule_or_process_id(skill_id)
    effective_scopes = validate_access_scopes(access_scopes)
    clean_actor = actor.strip()
    if not clean_actor:
        raise ValueError("actor must be non-empty")

    validated_lora: str | None = None
    if lora_adapter_id is not None:
        validated_lora = (
            None if lora_adapter_id == "" else validate_lora_adapter_id(lora_adapter_id)
        )

    with tenant_transaction(
        pool,
        tid,
        access_scopes=effective_scopes,
        advisory_lock_domain=LOCK_DOMAIN_METADATA,
        commit=True,
    ) as (_, cur):
        current_fp = _fetch_tenant_policy_fingerprint_cur(cur, tid)
        cur.execute(
            """
            SELECT version, status, autonomy_tier, lora_adapter_id
              FROM graphlode_brain.domain_skills
             WHERE tenant_id = %s AND skill_id = %s
             ORDER BY version DESC
             FOR UPDATE;
            """,
            (tid, sid),
        )
        rows = cur.fetchall()
        if not rows:
            raise LookupError(f"Domain skill {sid!r} not found for tenant {tid!r}")

        target_row: tuple[Any, ...] | None = None
        if version is not None:
            for r in rows:
                if int(r[0]) == version:
                    target_row = r
                    break
            if target_row is None:
                raise LookupError(
                    f"Domain skill {sid!r} version {version} not found for tenant {tid!r}"
                )
        else:
            for r in rows:
                if str(r[1]) == "DRAFT":
                    target_row = r
                    break
            if target_row is None:
                target_row = rows[0]

        target_ver = int(target_row[0])
        old_status = str(target_row[1])
        new_autonomy_tier = autonomy_tier if autonomy_tier is not None else str(target_row[2])
        new_lora = (
            validated_lora
            if lora_adapter_id is not None
            else (str(target_row[3]) if target_row[3] is not None else None)
        )

        superseded_versions: list[int] = []
        if decision == "CUSTOMER_APPROVED" and old_status == "DRAFT":
            cur.execute(
                """
                UPDATE graphlode_brain.domain_skills
                   SET status = 'SUPERSEDED'
                 WHERE tenant_id = %s
                   AND skill_id = %s
                   AND status = 'CUSTOMER_APPROVED'
                   AND version <> %s
                RETURNING version;
                """,
                (tid, sid, target_ver),
            )
            superseded_versions = [int(r[0]) for r in cur.fetchall()]

        approved_by = clean_actor if decision == "CUSTOMER_APPROVED" else None
        cur.execute(
            f"""
            UPDATE graphlode_brain.domain_skills
               SET autonomy_tier   = %s,
                   lora_adapter_id = %s,
                   status          = %s,
                   approved_by     = %s,
                   approved_at     = CASE
                       WHEN %s = 'CUSTOMER_APPROVED' THEN now()
                       ELSE NULL
                   END
             WHERE tenant_id = %s AND skill_id = %s AND version = %s
            RETURNING {_DOMAIN_SKILL_COLS};
            """,
            (
                new_autonomy_tier,
                new_lora,
                decision,
                approved_by,
                decision,
                tid,
                sid,
                target_ver,
            ),
        )
        updated = cur.fetchone()
        assert updated is not None
        record = _row_to_domain_skill_record(updated, current_policy_fp=current_fp)

        audit_seq, entry_hash = _append_brain_audit_event_for_scopes(
            cur,
            tenant_id=tid,
            event_type="SKILL_SIGN_OFF_DECISION",
            actor=clean_actor,
            subject_id=f"{sid}:v{target_ver}",
            verdict=record.status,
            payload={
                "skill_id": sid,
                "version": target_ver,
                "previous_status": old_status,
                "requested_decision": decision,
                "actual_status": record.status,
                "superseded_versions": superseded_versions,
                "content_sha256": record.content_sha256,
                "parent_sha256": record.parent_sha256,
                "autonomy_tier": record.autonomy_tier,
                "lora_adapter_id": record.lora_adapter_id,
                "note": note.strip()[:512],
            },
            effective_scopes=effective_scopes,
        )

    invalidate_tenant_guard_cache(tid)
    return record, audit_seq, entry_hash


def _render_approved_skill_markdown(
    tid: str,
    rules: Sequence[BrainRuleRecord],
    procs: Sequence[BrainProcessMapRecord],
    skills: Sequence[DomainSkillRecord] = (),
) -> str:
    def _single_line(text: str, *, max_chars: int = 256) -> str:
        collapsed = " ".join(_sanitize_markdown_text(text, max_chars=max_chars).splitlines())
        return collapsed.strip()

    lines: list[str] = [
        "---",
        f"tenant_id: {tid}",
        "artifact: graphlode_company_brain_skill",
        f"approved_rules_count: {len(rules)}",
        f"approved_processes_count: {len(procs)}",
        f"approved_domain_skills_count: {len(skills)}",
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
            lines.append(_sanitize_markdown_text(r.plain_english or r.rule_title))
            lines.append("")
            lines.append("```json")
            ast_json = json.dumps(r.ast_predicate, indent=2, sort_keys=True, allow_nan=False)
            lines.append(ast_json.replace("```", "` ` `"))
            lines.append("```")
            lines.append("")

    lines.append("## Approved Operational Process Maps")
    lines.append("")
    if not procs:
        lines.append("_No customer-approved process maps active in the current access scopes._")
        lines.append("")
    else:
        for p in procs:
            safe_name = _single_line(p.process_name, max_chars=256)
            lines.append(f"### `{p.process_id}` — {safe_name} ({p.process_type})")
            lines.append(_sanitize_markdown_text(p.plain_english))
            lines.append("")
            if p.transitions:
                seq = ", ".join(
                    f"{_single_line(str(t.get('from', '?')), max_chars=64)} -> "
                    f"{_single_line(str(t.get('to', '?')), max_chars=64)}"
                    for t in p.transitions[:20]
                )
                lines.append(f"- **Observed Transitions:** {seq}")
                lines.append("")

    lines.append("## Approved Whole-Company Domain Skills")
    lines.append("")
    if not skills:
        lines.append("_No customer-approved domain skills active in the current access scopes._")
        lines.append("")
    else:
        for s in skills:
            safe_title = _single_line(s.skill_title, max_chars=256)
            ext_flag = "true" if s.is_external_safe else "false"
            lora_label = (
                _single_line(s.lora_adapter_id, max_chars=128) if s.lora_adapter_id else "none"
            )
            lines.append(
                f"### `{s.skill_id}` (v{s.version}) — {safe_title} "
                f"({s.autonomy_tier}, external_safe={ext_flag})"
            )
            lines.append(
                f"- **Status:** `{s.status}` · **Autonomy Tier:** `{s.autonomy_tier}` · "
                f"**LoRA Adapter:** `{lora_label}` · **External Safe:** `{ext_flag}` · "
                f"**Content SHA-256:** `{s.content_sha256}`"
            )
            lines.append("")
            if s.domain_summary:
                lines.append(_sanitize_markdown_text(s.domain_summary, max_chars=1024))
                lines.append("")
            lines.append("#### 1. Operating SOP")
            lines.append(_sanitize_markdown_text(s.operating_sop, max_chars=4000))
            lines.append("")
            lines.append("#### 2. Context & Tool Playbook")
            lines.append(_sanitize_markdown_text(s.context_tool_playbook, max_chars=4000))
            lines.append("")
            lines.append("#### 3. Common Pitfalls")
            lines.append(_sanitize_markdown_text(s.common_pitfalls, max_chars=4000))
            lines.append("")
            lines.append("#### 4. Validator Checklist")
            lines.append(_sanitize_markdown_text(s.validator_checklist, max_chars=4000))
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _fetch_approved_skill_artifacts(
    cur: psycopg.Cursor[Any],
    tid: str,
) -> tuple[list[BrainRuleRecord], list[BrainProcessMapRecord], list[DomainSkillRecord]]:
    cur.execute(
        """
        SELECT tenant_id, rule_id, rule_kind, rule_tag, rule_title, plain_english,
               severity, ast_predicate, source_kind, source_doc_id, evidence_refs,
               prose_vs_data_conflict, backtest_summary, access_scope, status,
               approved_by, approved_at
          FROM graphlode_brain.mined_rules
         WHERE tenant_id = %s AND status = 'CUSTOMER_APPROVED'
         ORDER BY rule_kind ASC, rule_id ASC;
        """,
        (tid,),
    )
    rules = [_row_to_rule_record(r) for r in cur.fetchall()]
    cur.execute(
        """
        SELECT tenant_id, process_id, process_name, process_type, plain_english,
               stages, transitions, model_config, anomalies, empirical_support,
               anomalies_detected, access_scope, status, approved_by, approved_at
          FROM graphlode_brain.process_maps
         WHERE tenant_id = %s AND status = 'CUSTOMER_APPROVED'
         ORDER BY process_id ASC;
        """,
        (tid,),
    )
    procs = [_row_to_process_record(r) for r in cur.fetchall()]
    current_fp = compute_policy_fingerprint(
        [(r.rule_id, r.rule_kind, r.rule_tag, r.severity, r.ast_predicate) for r in rules],
        [
            (p.process_id, p.process_type, p.stages, p.transitions, p.model_config_data)
            for p in procs
        ],
    )
    cur.execute(
        f"""
        SELECT {_DOMAIN_SKILL_COLS}
          FROM graphlode_brain.domain_skills
         WHERE tenant_id = %s AND status = 'CUSTOMER_APPROVED'
         ORDER BY skill_id ASC;
        """,
        (tid,),
    )
    skills = [_row_to_domain_skill_record(r, current_policy_fp=current_fp) for r in cur.fetchall()]
    return rules, procs, skills


def export_approved_skill_markdown(
    pool: ConnectionCheckoutPool,
    tenant_id: str,
    *,
    access_scopes: Sequence[str] = ("org:default",),
) -> str:
    """Export deterministic executable SKILL.md strictly from CUSTOMER_APPROVED artifacts.

    Runs inside a single REPEATABLE READ, READ ONLY snapshot to prevent torn reads and
    neutralizes control bytes / Markdown fence / YAML delimiter injection.
    """
    tid = validate_tenant_slug(tenant_id)
    with tenant_transaction(
        pool, tid, read_only=True, repeatable_read=True, access_scopes=access_scopes
    ) as (_, cur):
        rules, procs, skills = _fetch_approved_skill_artifacts(cur, tid)
    return _render_approved_skill_markdown(tid, rules, procs, skills)


def project_brain_skill_md(
    pool: ConnectionCheckoutPool,
    tenant_id: str,
    *,
    skill_store: SkillProjectionStore,
    access_scopes: Sequence[str] = ("org:default",),
) -> tuple[str, Path] | None:
    """Serialize under LOCK_DOMAIN_METADATA & project `brain/company_brain_skill.md` atomically."""
    tid = validate_tenant_slug(tenant_id)
    with tenant_transaction(
        pool,
        tid,
        advisory_lock_domain=LOCK_DOMAIN_METADATA,
        access_scopes=access_scopes,
        commit=False,
    ) as (_, cur):
        cur.execute("SELECT 1 FROM graphlode.tenants WHERE tenant_id = %s;", (tid,))
        if cur.fetchone() is None:
            return None
        rules, procs, skills = _fetch_approved_skill_artifacts(cur, tid)
        markdown = _render_approved_skill_markdown(tid, rules, procs, skills)
        target = skill_store.project_brain_markdown(tid, markdown)
    return markdown, target
