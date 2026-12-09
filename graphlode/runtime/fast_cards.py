"""Sub-150ms chat-free P1/P2 Fast Runbook Cards and unified zero-SSH runbook seeding."""

from __future__ import annotations

import contextlib
import json
import re
import time
from collections.abc import Callable
from decimal import Decimal
from typing import Any, Literal, cast
from uuid import UUID

import psycopg

from graphlode.adapters.embeddings import (
    DeterministicHashEmbeddingProvider,
    EmbeddingProvider,
    EmbeddingTransportError,
)
from graphlode.adapters.ingestion import IngestionCoordinator
from graphlode.db.errors import map_psycopg_error
from graphlode.runtime.models import (
    ClearedResponderSummary,
    FastCardRequest,
    FastCardResponse,
    FastCardRetrievalMode,
    MatchedRunbookSummary,
    RunbookBatchUpsertRequest,
    RunbookBatchUpsertResponse,
    TriageQueueStatus,
)
from graphlode.sandbox.engine import ConnectionCheckoutPool
from graphlode.sandbox.models import OutboxNoteInput
from graphlode.sandbox.outbox import assert_internal_chatter_safe, validate_tenant_slug

_TOKEN_RE = re.compile(r"\w+", flags=re.UNICODE)


def _tokenize(text: str) -> set[str]:
    return {tok for tok in _TOKEN_RE.findall(text.casefold()) if len(tok) >= 2}


def _parse_agtype_map(raw: Any) -> dict[str, Any]:
    text = str(raw).strip()
    if "::" in text:
        text = text.rsplit("::", 1)[0].strip()
    loaded = json.loads(text)
    return loaded if isinstance(loaded, dict) else {}


class FastCardService:
    """Zero-chat <150 ms p95 P1/P2 Fast Runbook Card generator ('Restore First, Ledger Second')."""

    def __init__(
        self,
        pool: ConnectionCheckoutPool | Callable[[], ConnectionCheckoutPool],
        *,
        embedding_provider: EmbeddingProvider | None = None,
        ingestion_coordinator: IngestionCoordinator | None = None,
        fast_card_embed_timeout_sec: float = 0.05,
    ) -> None:
        if fast_card_embed_timeout_sec <= 0.0:
            raise ValueError("fast_card_embed_timeout_sec must be > 0")
        self._pool = pool
        self._embedder: EmbeddingProvider = (
            embedding_provider or DeterministicHashEmbeddingProvider(dimension=1024)
        )
        self._coordinator = ingestion_coordinator or IngestionCoordinator(
            pool,
            embedding_provider=self._embedder,
        )
        self._fast_card_embed_timeout_sec = fast_card_embed_timeout_sec

    def _get_pool(self) -> ConnectionCheckoutPool:
        return self._pool() if callable(self._pool) else self._pool

    def upsert_runbooks(self, request: RunbookBatchUpsertRequest) -> RunbookBatchUpsertResponse:
        """Seed or update operational runbooks and (:Runbook)-[:AFFECTS_CI]->(:CIAsset) edges."""
        tid = validate_tenant_slug(request.tenant_id)
        upserted, unchanged, model_used = self._coordinator.upsert_runbook_entities(
            tid,
            [rb.model_dump(mode="python") for rb in request.runbooks],
        )
        return RunbookBatchUpsertResponse(
            tenant_id=tid,
            upserted_count=upserted,
            unchanged_count=unchanged,
            embedding_model_used=model_used,
        )

    def generate_fast_card(self, request: FastCardRequest) -> FastCardResponse:
        """Generate an immediate P1/P2 mail.mt_note runbook card and defer ledger settlement."""
        t0 = time.perf_counter()
        tid = validate_tenant_slug(request.tenant_id)
        ev_id = request.event_id
        pool = self._get_pool()

        # Phase 1: Snapshot work_event, chatter, settlement status & active runbook vector bases
        try:
            with pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SET LOCAL statement_timeout = '2s';")
                    cur.execute(
                        "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                        (tid,),
                    )
                    cur.execute(
                        """
                        SELECT we.agreement_id,
                               we.external_system,
                               we.external_source_model,
                               we.external_event_ref,
                               we.priority_level,
                               we.service_timestamp,
                               we.authoritative_sla_due_at,
                               we.escalation_tier,
                               we.ci_asset_refs,
                               t.required_clearances
                          FROM graphlode.work_events we
                          JOIN graphlode.tenants t ON t.tenant_id = we.tenant_id
                         WHERE we.tenant_id = %s AND we.event_id = %s;
                        """,
                        (tid, ev_id),
                    )
                    ev_row = cur.fetchone()
                    if ev_row is None:
                        conn.rollback()
                        raise LookupError(f"work_event {ev_id} not found for tenant {tid!r}")

                    agr_id = ev_row[0] if isinstance(ev_row[0], UUID) else UUID(str(ev_row[0]))
                    external_system = str(ev_row[1])
                    external_source_model = str(ev_row[2])
                    external_event_ref = str(ev_row[3])
                    raw_prio = str(ev_row[4])
                    if raw_prio not in ("P1", "P2"):
                        conn.rollback()
                        raise ValueError(
                            f"FastCardService requires priority_level P1 or P2, got {raw_prio!r}"
                        )
                    priority_level = cast(Literal["P1", "P2"], raw_prio)
                    service_ts = ev_row[5]
                    sla_due_at = ev_row[6]
                    escalation_tier = str(ev_row[7])
                    ci_asset_refs = [str(x) for x in (ev_row[8] or [])]
                    required_clearances = [str(x) for x in (ev_row[9] or [])]

                    cur.execute(
                        """
                        SELECT COALESCE(canonical_payload->>'sanitized_text', '')
                          FROM graphlode.domain_entities
                         WHERE tenant_id = %s
                           AND entity_type IN ('chatter_message', 'waiver', 'chatter_promise')
                           AND tx_superseded_at IS NULL
                           AND canonical_payload->>'external_event_ref' = %s
                           AND COALESCE(canonical_payload->>'external_source_model', %s) = %s
                         ORDER BY tx_recorded_at DESC, entity_uid DESC
                         LIMIT 3;
                        """,
                        (tid, external_event_ref, external_source_model, external_source_model),
                    )
                    chatter_snippets = [str(r[0]) for r in cur.fetchall() if r[0]]

                    cur.execute(
                        """
                        SELECT COALESCE(SUM((canonical_payload->>'hours')::numeric), 0.00)
                          FROM graphlode.domain_entities
                         WHERE tenant_id = %s
                           AND entity_type = 'timesheet_entry'
                           AND tx_superseded_at IS NULL
                           AND canonical_payload->>'event_id' = %s;
                        """,
                        (tid, str(ev_id)),
                    )
                    ts_row = cur.fetchone()
                    total_ts = Decimal(str(ts_row[0])) if ts_row is not None else Decimal("0.00")

                    cur.execute(
                        """
                        SELECT COALESCE(SUM(credit_hours - debit_hours), 0.00)
                          FROM graphlode.conservation_ledger
                         WHERE tenant_id = %s
                           AND event_id = %s
                           AND bucket = 'ENGINEER_CAPACITY_SOURCE';
                        """,
                        (tid, ev_id),
                    )
                    st_row = cur.fetchone()
                    total_settled = (
                        Decimal(str(st_row[0])) if st_row is not None else Decimal("0.00")
                    )
                    is_already_settled = total_ts > Decimal("0.00") and total_ts == total_settled

                    cur.execute(
                        """
                        SELECT DISTINCT COALESCE(
                            canonical_payload->>'embedding_model',
                            'blake2b-hash-v1'
                        )
                          FROM graphlode.domain_entities
                         WHERE tenant_id = %s
                           AND entity_type = 'runbook'
                           AND tx_superseded_at IS NULL
                           AND %s::timestamptz <@ valid_window
                           AND embedding IS NOT NULL;
                        """,
                        (tid, service_ts),
                    )
                    active_models = {str(r[0]) for r in cur.fetchall()}
                conn.rollback()
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise

        # Phase 2: 50 ms-capped homogeneous query embedding (ZERO open DB connections)
        query_text = "\n".join(
            [
                f"{priority_level} {escalation_tier} {external_source_model} {external_event_ref}",
                " ".join(ci_asset_refs),
                *chatter_snippets,
            ]
        ).strip()

        query_vec: list[float] | None = None
        retrieval_mode: FastCardRetrievalMode = "LEXICAL_CI_FALLBACK"
        if active_models == {self._embedder.model_id}:
            try:
                vecs = self._embedder.embed_texts(
                    [query_text],
                    timeout_sec=self._fast_card_embed_timeout_sec,
                )
                if vecs and len(vecs[0]) == 1024:
                    query_vec = vecs[0]
                    retrieval_mode = "HNSW_VECTOR"
            except EmbeddingTransportError:
                query_vec = None
                retrieval_mode = "LEXICAL_CI_FALLBACK"

        # Phase 3: Retrieval, WITH-staged AGE context, cleared responders, outbox & triage_queue
        try:
            with pool.connection() as conn:
                with conn.cursor() as cur:
                    cur.execute("SET LOCAL lock_timeout = '250ms';")
                    cur.execute("SET LOCAL statement_timeout = '2s';")
                    cur.execute(
                        "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                        (tid,),
                    )

                    cur.execute(
                        """
                        SELECT * FROM graphlode.exec_cypher(
                            'MATCH (w:WorkEvent {event_id: $ev_id}) '
                            'OPTIONAL MATCH (w)-[:AFFECTS_CI]->(ci:CIAsset) '
                            'WITH w, ci '
                            'OPTIONAL MATCH (rb:Runbook)-[:AFFECTS_CI]->(ci) '
                            'WITH w, ci, rb '
                            'OPTIONAL MATCH (a:Agreement)-[:GOVERNS]->(w) '
                            'RETURN {ci_ref: ci.ci_ref, runbook_uid: rb.entity_uid, '
                            'agreement_id: a.agreement_id}',
                            %s::ag_catalog.agtype
                        );
                        """,
                        (json.dumps({"ev_id": str(ev_id)}),),
                    )
                    affected_ci_refs = list(ci_asset_refs)
                    seen_cis = set(affected_ci_refs)
                    graph_runbook_uids: set[UUID] = set()
                    for grow in cur.fetchall():
                        gmap = _parse_agtype_map(grow[0])
                        g_ci = gmap.get("ci_ref")
                        if isinstance(g_ci, str) and g_ci and g_ci not in seen_cis:
                            seen_cis.add(g_ci)
                            affected_ci_refs.append(g_ci)
                        g_rb = gmap.get("runbook_uid")
                        if isinstance(g_rb, str) and g_rb:
                            with contextlib.suppress(ValueError):
                                graph_runbook_uids.add(UUID(g_rb))

                    event_ci_set = set(affected_ci_refs)
                    scored_runbooks: list[tuple[float, str, MatchedRunbookSummary]] = []

                    if retrieval_mode == "HNSW_VECTOR" and query_vec is not None:
                        vec_lit = "[" + ",".join(f"{v:.8f}" for v in query_vec) + "]"
                        cur.execute(
                            """
                            SELECT entity_uid,
                                   canonical_payload,
                                   (embedding <=> %s::extensions.vector(1024)) AS dist
                              FROM graphlode.domain_entities
                             WHERE tenant_id = %s
                               AND entity_type = 'runbook'
                               AND tx_superseded_at IS NULL
                               AND %s::timestamptz <@ valid_window
                               AND embedding IS NOT NULL
                             ORDER BY embedding <=> %s::extensions.vector(1024) ASC
                             LIMIT 10;
                            """,
                            (vec_lit, tid, service_ts, vec_lit),
                        )
                        for r in cur.fetchall():
                            rb_uid = r[0] if isinstance(r[0], UUID) else UUID(str(r[0]))
                            raw_pay = r[1]
                            pay = (
                                raw_pay
                                if isinstance(raw_pay, dict)
                                else json.loads(str(raw_pay))
                            )
                            dist = float(r[2])
                            rb_cis = [str(x) for x in pay.get("applicable_ci_refs", [])]
                            rb_prios = [str(x) for x in pay.get("priority_levels", [])]
                            has_ci_link = bool(event_ci_set & set(rb_cis)) or (
                                rb_uid in graph_runbook_uids
                            )
                            adj_dist = (
                                dist
                                - (0.25 if has_ci_link else 0.0)
                                - (0.15 if priority_level in rb_prios else 0.0)
                            )
                            score = round(1.0 - adj_dist, 6)
                            summary = MatchedRunbookSummary(
                                entity_uid=rb_uid,
                                external_runbook_ref=str(
                                    pay.get("external_runbook_ref", str(rb_uid))
                                ),
                                title=str(pay.get("title", "")),
                                steps_md=str(pay.get("steps_md", "")),
                                applicable_ci_refs=rb_cis,
                                score=score,
                            )
                            scored_runbooks.append((-score, str(rb_uid), summary))
                    else:
                        q_tokens = _tokenize(query_text)
                        cur.execute(
                            """
                            SELECT entity_uid, canonical_payload
                              FROM graphlode.domain_entities
                             WHERE tenant_id = %s
                               AND entity_type = 'runbook'
                               AND tx_superseded_at IS NULL
                               AND %s::timestamptz <@ valid_window
                             ORDER BY tx_recorded_at DESC, entity_uid ASC
                             LIMIT 200;
                            """,
                            (tid, service_ts),
                        )
                        for r in cur.fetchall():
                            rb_uid = r[0] if isinstance(r[0], UUID) else UUID(str(r[0]))
                            raw_pay = r[1]
                            pay = (
                                raw_pay
                                if isinstance(raw_pay, dict)
                                else json.loads(str(raw_pay))
                            )
                            rb_cis = [str(x) for x in pay.get("applicable_ci_refs", [])]
                            rb_prios = [str(x) for x in pay.get("priority_levels", [])]
                            title = str(pay.get("title", ""))
                            steps_md = str(pay.get("steps_md", ""))

                            if event_ci_set:
                                ci_ratio = len(event_ci_set & set(rb_cis)) / float(
                                    len(event_ci_set)
                                )
                                if ci_ratio == 0.0 and rb_uid in graph_runbook_uids:
                                    ci_ratio = 1.0
                            else:
                                ci_ratio = 1.0 if rb_uid in graph_runbook_uids else 0.0

                            prio_match = 1.0 if priority_level in rb_prios else 0.0
                            rb_tokens = _tokenize(f"{title}\n{steps_md}\n{' '.join(rb_cis)}")
                            union_sz = len(q_tokens | rb_tokens)
                            jaccard = (
                                len(q_tokens & rb_tokens) / float(union_sz)
                                if union_sz > 0
                                else 0.0
                            )
                            score = round((2.0 * ci_ratio) + (0.5 * prio_match) + jaccard, 6)
                            summary = MatchedRunbookSummary(
                                entity_uid=rb_uid,
                                external_runbook_ref=str(
                                    pay.get("external_runbook_ref", str(rb_uid))
                                ),
                                title=title,
                                steps_md=steps_md,
                                applicable_ci_refs=rb_cis,
                                score=score,
                            )
                            scored_runbooks.append((-score, str(rb_uid), summary))

                    scored_runbooks.sort(key=lambda item: (item[0], item[1]))
                    matched_runbooks = [item[2] for item in scored_runbooks[:3]]

                    cur.execute(
                        """
                        SELECT engineer_id, shift_minutes_free, held_clearances, skill_tags
                          FROM graphlode.capacity_allocations
                         WHERE shift_minutes_free > 0
                           AND held_clearances @> %s::text[]
                         ORDER BY shift_minutes_free DESC, engineer_id ASC
                         LIMIT 3;
                        """,
                        (required_clearances,),
                    )
                    cleared_responders = [
                        ClearedResponderSummary(
                            engineer_id=str(crow[0]),
                            shift_minutes_free=int(crow[1]),
                            held_clearances=[str(x) for x in (crow[2] or [])],
                            skill_tags=[str(x) for x in (crow[3] or [])],
                        )
                        for crow in cur.fetchall()
                    ]

                    sla_label = (
                        sla_due_at.isoformat() if sla_due_at is not None else "UNSET"
                    )
                    ci_label = ", ".join(affected_ci_refs) if affected_ci_refs else "NONE"
                    resp_label = (
                        ", ".join(
                            f"{r.engineer_id} ({r.shift_minutes_free}m free)"
                            for r in cleared_responders
                        )
                        if cleared_responders
                        else "NONE_AVAILABLE"
                    )
                    lines = [
                        f"### [FAST RUNBOOK CARD — {priority_level}] {external_event_ref}",
                        f"- **Authoritative SLA Due:** `{sla_label}`",
                        f"- **Affected CIs:** `{ci_label}`",
                        f"- **Cleared Responders:** {resp_label}",
                        f"- **Retrieval Mode:** `{retrieval_mode}`",
                    ]
                    if matched_runbooks:
                        lines.append("\n#### Recommended Runbooks")
                        for idx, rb_sum in enumerate(matched_runbooks, start=1):
                            lines.append(
                                f"{idx}. **{rb_sum.title}** (`{rb_sum.external_runbook_ref}`)\n"
                                f"{rb_sum.steps_md}"
                            )
                    else:
                        lines.append("\n_No matching active runbooks found._")
                    lines.append(
                        "\n_Restore First, Ledger Second — financial settlement deferred._"
                    )
                    note_body_md = "\n".join(lines)

                    target_sys: Literal["odoo_ext", "archive_spool"] = (
                        "odoo_ext" if external_system == "odoo_ext" else "archive_spool"
                    )
                    outbox_idem = f"fast_card:{ev_id}"
                    note_input = OutboxNoteInput(
                        event_id=ev_id,
                        agreement_id=agr_id,
                        idempotency_key=outbox_idem,
                        target_system=target_sys,
                        target_model=external_source_model,
                        target_record_ref=external_event_ref,
                        subtype_xmlid="mail.mt_note",
                        is_internal=True,
                        recipient_partner_ids=[],
                        email_to=None,
                        note_body_md=note_body_md,
                        grace_seconds=0,
                    )
                    assert_internal_chatter_safe(note_input, tenant_id=tid, tx_batch_id=None)

                    cur.execute(
                        """
                        INSERT INTO graphlode_ops.outbox_queue (
                            tenant_id, event_id, agreement_id, tx_batch_id, rule_entity_uid,
                            idempotency_key, target_system, target_model, target_record_ref,
                            subtype_xmlid, is_internal, recipient_partner_ids, email_to,
                            note_body_md, deliver_after
                        ) VALUES (
                            %s, %s, %s, NULL, NULL,
                            %s, %s, %s, %s,
                            'mail.mt_note', true, '{}'::bigint[], NULL,
                            %s, now()
                        )
                        ON CONFLICT (tenant_id, idempotency_key) DO NOTHING
                        RETURNING outbox_id;
                        """,
                        (
                            tid,
                            ev_id,
                            agr_id,
                            outbox_idem,
                            target_sys,
                            external_source_model,
                            external_event_ref,
                            note_body_md,
                        ),
                    )
                    ob_row = cur.fetchone()
                    if ob_row is None:
                        cur.execute(
                            """
                            SELECT outbox_id
                              FROM graphlode_ops.outbox_queue
                             WHERE tenant_id = %s AND idempotency_key = %s;
                            """,
                            (tid, outbox_idem),
                        )
                        ob_row = cur.fetchone()
                    assert ob_row is not None
                    outbox_id = (
                        ob_row[0] if isinstance(ob_row[0], UUID) else UUID(str(ob_row[0]))
                    )

                    init_status: TriageQueueStatus = (
                        "AUTO_COMMITTED" if is_already_settled else "OPEN"
                    )
                    triage_idem = f"p1p2_settle:{ev_id}"
                    triage_payload = {
                        "external_source_model": external_source_model,
                        "external_event_ref": external_event_ref,
                        "priority_level": priority_level,
                        "fast_card_outbox_id": str(outbox_id),
                        "retrieval_mode": retrieval_mode,
                        "matched_runbook_uids": [str(m.entity_uid) for m in matched_runbooks],
                    }
                    cur.execute(
                        """
                        INSERT INTO graphlode_ops.triage_queue (
                            tenant_id, queue_kind, status, idempotency_key,
                            event_id, agreement_id, proposed_payload, resolved_at
                        ) VALUES (
                            %s, 'P1_P2_DEFERRED_SETTLEMENT', %s, %s,
                            %s, %s, %s::jsonb,
                            CASE WHEN %s = 'AUTO_COMMITTED' THEN now() ELSE NULL END
                        )
                        ON CONFLICT (tenant_id, idempotency_key) DO UPDATE
                        SET updated_at = now(),
                            status = CASE
                                WHEN %s = 'AUTO_COMMITTED' THEN 'AUTO_COMMITTED'
                                ELSE graphlode_ops.triage_queue.status
                            END,
                            resolved_at = CASE
                                WHEN %s = 'AUTO_COMMITTED'
                                    THEN COALESCE(graphlode_ops.triage_queue.resolved_at, now())
                                ELSE graphlode_ops.triage_queue.resolved_at
                            END
                        WHERE graphlode_ops.triage_queue.status = 'OPEN'
                        RETURNING triage_id, status;
                        """,
                        (
                            tid,
                            init_status,
                            triage_idem,
                            ev_id,
                            agr_id,
                            json.dumps(triage_payload, sort_keys=True),
                            init_status,
                            init_status,
                            init_status,
                        ),
                    )
                    tq_row = cur.fetchone()
                    if tq_row is None:
                        cur.execute(
                            """
                            SELECT triage_id, status
                              FROM graphlode_ops.triage_queue
                             WHERE tenant_id = %s AND idempotency_key = %s;
                            """,
                            (tid, triage_idem),
                        )
                        tq_row = cur.fetchone()
                    assert tq_row is not None
                    triage_id = (
                        tq_row[0] if isinstance(tq_row[0], UUID) else UUID(str(tq_row[0]))
                    )
                    triage_status = cast(TriageQueueStatus, str(tq_row[1]))
                conn.commit()
        except psycopg.Error as exc:
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise

        latency_us = max(1, int((time.perf_counter() - t0) * 1_000_000))
        return FastCardResponse(
            tenant_id=tid,
            event_id=ev_id,
            agreement_id=agr_id,
            priority_level=priority_level,
            authoritative_sla_due_at=sla_due_at,
            retrieval_mode=retrieval_mode,
            matched_runbooks=matched_runbooks,
            affected_ci_refs=affected_ci_refs,
            cleared_responders=cleared_responders,
            outbox_id=outbox_id,
            triage_id=triage_id,
            triage_status=triage_status,
            note_body_md=note_body_md,
            latency_us=latency_us,
        )
