"""Unified-lock rule promotion and [60-Second Undo Last Rule] orchestrator."""

from __future__ import annotations

import json
import time
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg import pq

from graphlode.db.errors import map_psycopg_error
from graphlode.sandbox.engine import ConnectionCheckoutPool
from graphlode.sandbox.models import (
    CandidateRuleSpec,
    ProbeRequest,
    RulePromoteRequest,
    RulePromoteResponse,
    UndoRequest,
    UndoResponse,
)
from graphlode.sandbox.outbox import build_undo_retraction_body, validate_tenant_slug
from graphlode.sandbox.probe import BehavioralProbeRunner
from graphlode.sandbox.skill_store import (
    SkillProjectionStore,
    compute_rule_revision_sha256,
    parse_rule_from_domain_payload,
)


class RuleUndoOrchestrator:
    """Coordinates gated rule promotion and whole-batch [60-Second Undo Last Rule] reversals."""

    def __init__(
        self,
        pool: ConnectionCheckoutPool | None = None,
        *,
        probe_runner: BehavioralProbeRunner | None = None,
        skill_store: SkillProjectionStore | None = None,
        max_undo_window_seconds: int | None = None,
    ) -> None:
        if max_undo_window_seconds is not None and max_undo_window_seconds < 0:
            raise ValueError("max_undo_window_seconds must be >= 0")
        self._pool = pool
        self._probe_runner = probe_runner or BehavioralProbeRunner(pool=pool)
        self._skill_store = skill_store
        self._max_undo_window_seconds = max_undo_window_seconds

    @staticmethod
    def _sync_age_lineage(
        cur: psycopg.Cursor[Any],
        *,
        entity_uid: UUID,
        entity_type: str,
        rule_slug: str,
        supersedes_uid: UUID | None,
    ) -> None:
        cur.execute(
            """
            SELECT * FROM graphlode.exec_cypher(
                'CREATE (n:DomainEntity {'
                'entity_uid: $uid, entity_type: $etype, rule_slug: $slug'
                '}) RETURN n.entity_uid',
                %s::ag_catalog.agtype
            );
            """,
            (
                json.dumps(
                    {
                        "uid": str(entity_uid),
                        "etype": entity_type,
                        "slug": rule_slug,
                    }
                ),
            ),
        )
        _ = cur.fetchall()

        if supersedes_uid is not None:
            cur.execute(
                """
                SELECT * FROM graphlode.exec_cypher(
                    'MATCH (p:DomainEntity {entity_uid: $puid}) RETURN count(p)',
                    %s::ag_catalog.agtype
                );
                """,
                (json.dumps({"puid": str(supersedes_uid)}),),
            )
            cnt_row = cur.fetchone()
            if cnt_row is None or int(str(cnt_row[0])) == 0:
                cur.execute(
                    """
                    SELECT * FROM graphlode.exec_cypher(
                        'CREATE (p:DomainEntity {'
                        'entity_uid: $puid, entity_type: $ptype, rule_slug: $slug'
                        '}) RETURN p.entity_uid',
                        %s::ag_catalog.agtype
                    );
                    """,
                    (
                        json.dumps(
                            {
                                "puid": str(supersedes_uid),
                                "ptype": "rule_revision",
                                "slug": rule_slug,
                            }
                        ),
                    ),
                )
                _ = cur.fetchall()

            cur.execute(
                """
                SELECT * FROM graphlode.exec_cypher(
                    'MATCH (c:DomainEntity {entity_uid: $cuid}), '
                    '(p:DomainEntity {entity_uid: $puid}) '
                    'CREATE (c)-[e:SUPERSEDES]->(p) RETURN c.entity_uid',
                    %s::ag_catalog.agtype
                );
                """,
                (
                    json.dumps(
                        {
                            "cuid": str(entity_uid),
                            "puid": str(supersedes_uid),
                        }
                    ),
                ),
            )
            _ = cur.fetchall()

    def _promote_on_connection(
        self,
        conn: psycopg.Connection[Any],
        *,
        tenant_id: str,
        request: RulePromoteRequest,
        revision_sha256: str,
        owns_outer_tx: bool,
    ) -> tuple[UUID, UUID | None]:
        rule = request.rule
        new_uid = uuid4()
        parent_uid: UUID | None = None

        try:
            with conn.cursor() as cur:
                if owns_outer_tx:
                    cur.execute("SET LOCAL lock_timeout = '250ms';")
                    cur.execute("SET LOCAL statement_timeout = '2s';")
                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                    (tenant_id,),
                )
                cur.execute(
                    "SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(%s, 0));",
                    (tenant_id,),
                )
                cur.execute(
                    """
                    SELECT entity_uid
                      FROM graphlode.domain_entities
                     WHERE tenant_id = %s
                       AND external_system = 'graphlode_local'
                       AND entity_type = 'rule_revision'
                       AND external_entity_ref = %s
                       AND tx_superseded_at IS NULL
                     FOR UPDATE;
                    """,
                    (tenant_id, rule.rule_slug),
                )
                prior = cur.fetchone()
                if prior is not None:
                    parent_uid = prior[0] if isinstance(prior[0], UUID) else UUID(str(prior[0]))
                    cur.execute(
                        """
                        UPDATE graphlode.domain_entities
                           SET tx_superseded_at = now()
                         WHERE tenant_id = %s
                           AND entity_uid = %s;
                        """,
                        (tenant_id, parent_uid),
                    )

                canonical_payload = {
                    "actor": request.actor,
                    "force_override_reason": request.force_override_reason,
                    "markdown_doc": rule.markdown_doc,
                    "parent_entity_uid": str(parent_uid) if parent_uid else None,
                    "revision_sha256": revision_sha256,
                    "rule_slug": rule.rule_slug,
                    "rule_spec": rule.model_dump(mode="json", exclude={"markdown_doc"}),
                }
                cur.execute(
                    """
                    INSERT INTO graphlode.domain_entities (
                        entity_uid, tenant_id, external_system, external_entity_ref,
                        entity_type, schema_version, canonical_payload, valid_window
                    ) VALUES (
                        %s, %s, 'graphlode_local', %s,
                        'rule_revision', %s, %s::jsonb, %s::tstzrange
                    );
                    """,
                    (
                        new_uid,
                        tenant_id,
                        rule.rule_slug,
                        rule.schema_version,
                        json.dumps(canonical_payload, sort_keys=True),
                        rule.valid_window,
                    ),
                )
                self._sync_age_lineage(
                    cur,
                    entity_uid=new_uid,
                    entity_type="rule_revision",
                    rule_slug=rule.rule_slug,
                    supersedes_uid=parent_uid,
                )

            if owns_outer_tx:
                conn.commit()
            return new_uid, parent_uid
        except psycopg.Error as exc:
            if owns_outer_tx and not conn.closed and not conn.broken:
                conn.rollback()
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise

    def promote_rule(
        self,
        request: RulePromoteRequest,
        *,
        conn: psycopg.Connection[Any] | None = None,
    ) -> RulePromoteResponse:
        """Run 50-ticket regression probe and promote rule_revision if clean or SDM-overridden."""
        tid = validate_tenant_slug(request.tenant_id)
        rev_sha = compute_rule_revision_sha256(request.rule)
        probe_report = self._probe_runner.run_probe(
            ProbeRequest(
                tenant_id=tid,
                rule=request.rule,
                sample_size=request.sample_size,
            ),
            conn=conn,
        )

        has_override = bool(request.force_override_reason and request.force_override_reason.strip())
        if probe_report.previously_approved_broken > 0 and not has_override:
            return RulePromoteResponse(
                promoted=False,
                rule_entity_uid=None,
                parent_entity_uid=None,
                revision_sha256=rev_sha,
                skill_md_path=None,
                probe_report=probe_report,
            )

        if conn is not None:
            owns_outer = conn.info.transaction_status == pq.TransactionStatus.IDLE
            new_uid, parent_uid = self._promote_on_connection(
                conn,
                tenant_id=tid,
                request=request,
                revision_sha256=rev_sha,
                owns_outer_tx=owns_outer,
            )
        else:
            if self._pool is None:
                raise RuntimeError("RuleUndoOrchestrator requires pool or conn")
            with self._pool.connection() as pooled_conn:
                new_uid, parent_uid = self._promote_on_connection(
                    pooled_conn,
                    tenant_id=tid,
                    request=request,
                    revision_sha256=rev_sha,
                    owns_outer_tx=True,
                )

        md_path_str: str | None = None
        if self._skill_store is not None:
            md_path = self._skill_store.project_skill_md(
                tenant_id=tid,
                entity_uid=new_uid,
                rule=request.rule,
                revision_sha256=rev_sha,
            )
            md_path_str = str(md_path)

        return RulePromoteResponse(
            promoted=True,
            rule_entity_uid=new_uid,
            parent_entity_uid=parent_uid,
            revision_sha256=rev_sha,
            skill_md_path=md_path_str,
            probe_report=probe_report,
        )

    def _undo_on_connection(
        self,
        conn: psycopg.Connection[Any],
        *,
        tenant_id: str,
        request: UndoRequest,
        owns_outer_tx: bool,
        t0: float,
    ) -> tuple[UndoResponse, str, tuple[UUID, CandidateRuleSpec, str] | None]:
        try:
            with conn.cursor() as cur:
                if owns_outer_tx:
                    cur.execute("SET LOCAL lock_timeout = '250ms';")
                    cur.execute("SET LOCAL statement_timeout = '2s';")
                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                    (tenant_id,),
                )
                cur.execute(
                    "SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(%s, 0));",
                    (tenant_id,),
                )

                # 1. Idempotency check when explicit rule_entity_uid is supplied
                if request.rule_entity_uid is not None:
                    cur.execute(
                        """
                        SELECT entity_uid, canonical_payload
                          FROM graphlode.domain_entities
                         WHERE tenant_id = %s
                           AND external_system = 'graphlode_local'
                           AND entity_type = 'rule_undo_receipt'
                           AND external_entity_ref = %s
                           AND tx_superseded_at IS NULL
                         LIMIT 1;
                        """,
                        (tenant_id, f"undo:{request.rule_entity_uid}"),
                    )
                    existing_receipt = cur.fetchone()
                    if existing_receipt is not None:
                        rec_uid = (
                            existing_receipt[0]
                            if isinstance(existing_receipt[0], UUID)
                            else UUID(str(existing_receipt[0]))
                        )
                        rec_payload: dict[str, Any] = (
                            existing_receipt[1]
                            if isinstance(existing_receipt[1], dict)
                            else json.loads(str(existing_receipt[1]))
                        )
                        cur.execute(
                            "SELECT * FROM graphlode.verify_chain_integrity(%s);",
                            (tenant_id,),
                        )
                        c_row = cur.fetchone()
                        c_valid = bool(c_row[0]) if c_row else True
                        if owns_outer_tx:
                            conn.rollback()
                        raw_restored = rec_payload.get("restored_entity_uid")
                        latency_us = max(1, int((time.perf_counter() - t0) * 1_000_000))
                        return (
                            UndoResponse(
                                already_undone=True,
                                undone_entity_uid=request.rule_entity_uid,
                                restored_entity_uid=UUID(str(raw_restored))
                                if raw_restored
                                else None,
                                rule_undo_receipt_uid=rec_uid,
                                reversed_tx_batch_ids=[
                                    UUID(str(x))
                                    for x in rec_payload.get("reversed_tx_batch_ids", [])
                                ],
                                reversal_tx_batch_ids=[
                                    UUID(str(x))
                                    for x in rec_payload.get("reversal_tx_batch_ids", [])
                                ],
                                cancelled_outbox_count=int(
                                    rec_payload.get("cancelled_outbox_count", 0)
                                ),
                                retraction_outbox_ids=[
                                    UUID(str(x))
                                    for x in rec_payload.get("retraction_outbox_ids", [])
                                ],
                                chain_valid=c_valid,
                                latency_us=latency_us,
                            ),
                            str(rec_payload.get("rule_slug", "")),
                            None,
                        )

                    cur.execute(
                        """
                        SELECT entity_uid, external_entity_ref, canonical_payload,
                               tx_superseded_at, tx_recorded_at
                          FROM graphlode.domain_entities
                         WHERE tenant_id = %s
                           AND entity_type = 'rule_revision'
                           AND entity_uid = %s
                         FOR UPDATE;
                        """,
                        (tenant_id, request.rule_entity_uid),
                    )
                    target_row = cur.fetchone()
                elif request.rule_slug is not None:
                    cur.execute(
                        """
                        SELECT entity_uid, external_entity_ref, canonical_payload,
                               tx_superseded_at, tx_recorded_at
                          FROM graphlode.domain_entities
                         WHERE tenant_id = %s
                           AND external_system = 'graphlode_local'
                           AND entity_type = 'rule_revision'
                           AND external_entity_ref = %s
                           AND tx_superseded_at IS NULL
                         ORDER BY tx_recorded_at DESC, entity_uid DESC
                         LIMIT 1
                         FOR UPDATE;
                        """,
                        (tenant_id, request.rule_slug),
                    )
                    target_row = cur.fetchone()
                else:
                    cur.execute(
                        """
                        SELECT entity_uid, external_entity_ref, canonical_payload,
                               tx_superseded_at, tx_recorded_at
                          FROM graphlode.domain_entities
                         WHERE tenant_id = %s
                           AND external_system = 'graphlode_local'
                           AND entity_type = 'rule_revision'
                           AND tx_superseded_at IS NULL
                         ORDER BY tx_recorded_at DESC, entity_uid DESC
                         LIMIT 1
                         FOR UPDATE;
                        """,
                        (tenant_id,),
                    )
                    target_row = cur.fetchone()

                if target_row is None:
                    if owns_outer_tx:
                        conn.rollback()
                    raise LookupError(f"No matching rule_revision found to undo for {tenant_id}")

                undone_uid = (
                    target_row[0] if isinstance(target_row[0], UUID) else UUID(str(target_row[0]))
                )
                rule_slug = str(target_row[1] or request.rule_slug or "unnamed_rule")
                undone_payload: dict[str, Any] = (
                    target_row[2]
                    if isinstance(target_row[2], dict)
                    else json.loads(str(target_row[2]))
                )
                was_superseded = target_row[3] is not None
                target_recorded_at = target_row[4]

                if self._max_undo_window_seconds is not None and target_recorded_at is not None:
                    cur.execute(
                        "SELECT EXTRACT(EPOCH FROM (now() - %s::timestamptz));",
                        (target_recorded_at,),
                    )
                    age_row = cur.fetchone()
                    age_sec = float(age_row[0]) if age_row is not None else 0.0
                    if age_sec > float(self._max_undo_window_seconds):
                        if owns_outer_tx:
                            conn.rollback()
                        raise ValueError(
                            f"Undo window expired for rule_revision {undone_uid} "
                            f"(age={age_sec:.1f}s > max={self._max_undo_window_seconds}s)"
                        )

                # 2. Supersede target rule_revision and clone parent if present (write-once!)
                if not was_superseded:
                    cur.execute(
                        """
                        UPDATE graphlode.domain_entities
                           SET tx_superseded_at = now()
                         WHERE tenant_id = %s
                           AND entity_uid = %s;
                        """,
                        (tenant_id, undone_uid),
                    )

                restored_uid: UUID | None = None
                restored_sha: str | None = None
                restored_projection: tuple[UUID, CandidateRuleSpec, str] | None = None

                raw_parent = undone_payload.get("parent_entity_uid")
                if raw_parent:
                    parent_uid = UUID(str(raw_parent))
                    cur.execute(
                        """
                        SELECT schema_version, canonical_payload, valid_window::text
                          FROM graphlode.domain_entities
                         WHERE tenant_id = %s
                           AND entity_uid = %s;
                        """,
                        (tenant_id, parent_uid),
                    )
                    parent_row = cur.fetchone()
                    cur.execute(
                        """
                        SELECT 1
                          FROM graphlode.domain_entities
                         WHERE tenant_id = %s
                           AND external_system = 'graphlode_local'
                           AND entity_type = 'rule_revision'
                           AND external_entity_ref = %s
                           AND tx_superseded_at IS NULL
                         LIMIT 1;
                        """,
                        (tenant_id, rule_slug),
                    )
                    slug_occupied = cur.fetchone() is not None

                    if parent_row is not None and not slug_occupied:
                        p_ver = str(parent_row[0])
                        p_payload: dict[str, Any] = (
                            parent_row[1]
                            if isinstance(parent_row[1], dict)
                            else json.loads(str(parent_row[1]))
                        )
                        p_window = str(parent_row[2])
                        restored_rule = parse_rule_from_domain_payload(
                            p_payload,
                            schema_version=p_ver,
                            fallback_slug=rule_slug,
                        )
                        restored_sha = compute_rule_revision_sha256(restored_rule)
                        restored_uid = uuid4()
                        clone_payload = dict(p_payload)
                        clone_payload["cloned_from_entity_uid"] = str(parent_uid)
                        clone_payload["revision_sha256"] = restored_sha
                        cur.execute(
                            """
                            INSERT INTO graphlode.domain_entities (
                                entity_uid, tenant_id, external_system, external_entity_ref,
                                entity_type, schema_version, canonical_payload, valid_window
                            ) VALUES (
                                %s, %s, 'graphlode_local', %s,
                                'rule_revision', %s, %s::jsonb, %s::tstzrange
                            );
                            """,
                            (
                                restored_uid,
                                tenant_id,
                                rule_slug,
                                p_ver,
                                json.dumps(clone_payload, sort_keys=True),
                                p_window,
                            ),
                        )
                        self._sync_age_lineage(
                            cur,
                            entity_uid=restored_uid,
                            entity_type="rule_revision",
                            rule_slug=rule_slug,
                            supersedes_uid=undone_uid,
                        )
                        restored_projection = (restored_uid, restored_rule, restored_sha)

                # 3. Discover un-reversed batches & mint active rule_undo_receipt
                cur.execute(
                    """
                    SELECT DISTINCT elem::uuid
                      FROM graphlode.domain_entities de,
                           pg_catalog.jsonb_array_elements_text(
                               COALESCE(de.canonical_payload->'reversed_tx_batch_ids', '[]'::jsonb)
                           ) AS elem
                     WHERE de.tenant_id = %s
                       AND de.entity_type = 'rule_undo_receipt'
                       AND de.tx_superseded_at IS NULL;
                    """,
                    (tenant_id,),
                )
                already_reversed = {
                    r[0] if isinstance(r[0], UUID) else UUID(str(r[0])) for r in cur.fetchall()
                }

                cur.execute(
                    """
                    SELECT cl.tx_batch_id
                      FROM graphlode.conservation_ledger cl
                     WHERE cl.tenant_id = %s
                       AND (
                           cl.provenance_entity_uid = %s
                           OR cl.tx_batch_id IN (
                               SELECT oq.tx_batch_id
                                 FROM graphlode_ops.outbox_queue oq
                                WHERE oq.tenant_id = %s
                                  AND oq.rule_entity_uid = %s
                                  AND oq.tx_batch_id IS NOT NULL
                           )
                       )
                     GROUP BY cl.tx_batch_id
                     ORDER BY min(cl.entry_id) ASC;
                    """,
                    (tenant_id, undone_uid, tenant_id, undone_uid),
                )
                reversed_batches: list[UUID] = []
                for row in cur.fetchall():
                    b_uid = row[0] if isinstance(row[0], UUID) else UUID(str(row[0]))
                    if b_uid not in already_reversed:
                        reversed_batches.append(b_uid)

                reversal_by_orig: dict[UUID, UUID] = {b: uuid4() for b in reversed_batches}
                reversal_batches = [reversal_by_orig[b] for b in reversed_batches]
                receipt_uid = uuid4()

                receipt_payload: dict[str, Any] = {
                    "actor": request.actor,
                    "cancelled_outbox_count": 0,
                    "reason": request.reason,
                    "restored_entity_uid": str(restored_uid) if restored_uid else None,
                    "restored_revision_sha256": restored_sha,
                    "retraction_outbox_ids": [],
                    "reversal_tx_batch_ids": [str(b) for b in reversal_batches],
                    "reversed_tx_batch_ids": [str(b) for b in reversed_batches],
                    "rule_slug": rule_slug,
                    "undone_entity_uid": str(undone_uid),
                }
                cur.execute(
                    """
                    INSERT INTO graphlode.domain_entities (
                        entity_uid, tenant_id, external_system, external_entity_ref,
                        entity_type, schema_version, canonical_payload, valid_window
                    ) VALUES (
                        %s, %s, 'graphlode_local', %s,
                        'rule_undo_receipt', '1.0.0', %s::jsonb,
                        '[-infinity,infinity)'::tstzrange
                    );
                    """,
                    (
                        receipt_uid,
                        tenant_id,
                        f"undo:{undone_uid}",
                        json.dumps(receipt_payload, sort_keys=True),
                    ),
                )
                self._sync_age_lineage(
                    cur,
                    entity_uid=receipt_uid,
                    entity_type="rule_undo_receipt",
                    rule_slug=rule_slug,
                    supersedes_uid=undone_uid,
                )

                # 4. Whole-batch double-entry mirroring (swapping debit_hours <-> credit_hours)
                for orig_batch in reversed_batches:
                    rev_batch = reversal_by_orig[orig_batch]
                    cur.execute(
                        """
                        SELECT event_id, agreement_id, engineer_id, bucket, realization_class,
                               debit_hours, credit_hours, economic_value
                          FROM graphlode.conservation_ledger
                         WHERE tenant_id = %s
                           AND tx_batch_id = %s
                         ORDER BY entry_id ASC;
                        """,
                        (tenant_id, orig_batch),
                    )
                    legs = cur.fetchall()
                    for (
                        ev_id,
                        agr_id,
                        orig_eng,
                        bucket,
                        r_class,
                        orig_debit,
                        orig_credit,
                        econ_val,
                    ) in legs:
                        eff_eng = (
                            request.acting_engineer_id
                            if request.acting_engineer_id
                            else str(orig_eng)
                        )
                        rev_prov = receipt_uid
                        rev_debit = Decimal(str(orig_credit)).quantize(
                            Decimal("0.01"), rounding=ROUND_HALF_UP
                        )
                        rev_credit = Decimal(str(orig_debit)).quantize(
                            Decimal("0.01"), rounding=ROUND_HALF_UP
                        )
                        rev_econ = Decimal(str(econ_val)).quantize(
                            Decimal("0.01"), rounding=ROUND_HALF_UP
                        )
                        cur.execute(
                            """
                            INSERT INTO graphlode.conservation_ledger (
                                tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                                engineer_id, bucket, realization_class, debit_hours, credit_hours,
                                economic_value, provenance_entity_uid, prev_hash, row_hash
                            ) VALUES (
                                %s, %s, 0, %s, %s,
                                %s, %s, %s, %s, %s,
                                %s, %s, repeat('0', 64), repeat('0', 64)
                            );
                            """,
                            (
                                rev_batch,
                                tenant_id,
                                ev_id,
                                agr_id,
                                eff_eng,
                                bucket,
                                r_class,
                                rev_debit,
                                rev_credit,
                                rev_econ,
                                rev_prov,
                            ),
                        )

                # 5. Dual-mode outbox cancellation (PENDING) and retraction (DISPATCHED)
                cur.execute(
                    """
                    UPDATE graphlode_ops.outbox_queue
                       SET status = 'CANCELLED_BY_UNDO',
                           cancelled_at = now()
                     WHERE tenant_id = %s
                       AND status = 'PENDING'
                       AND (
                           rule_entity_uid = %s
                           OR tx_batch_id = ANY(%s::uuid[])
                       );
                    """,
                    (tenant_id, undone_uid, reversed_batches),
                )
                cancelled_count = cur.rowcount

                cur.execute(
                    """
                    SELECT outbox_id, event_id, agreement_id, tx_batch_id,
                           target_system, target_model, target_record_ref, external_receipt_ref
                      FROM graphlode_ops.outbox_queue
                     WHERE tenant_id = %s
                       AND status = 'DISPATCHED'
                       AND (
                           rule_entity_uid = %s
                           OR tx_batch_id = ANY(%s::uuid[])
                       )
                     ORDER BY created_at ASC, outbox_id ASC;
                    """,
                    (tenant_id, undone_uid, reversed_batches),
                )
                dispatched_rows = cur.fetchall()
                retraction_ids: list[UUID] = []
                for (
                    old_obx,
                    ev_id,
                    agr_id,
                    old_tx_batch,
                    t_sys,
                    t_mod,
                    t_ref,
                    ext_ref,
                ) in dispatched_rows:
                    old_obx_uid = old_obx if isinstance(old_obx, UUID) else UUID(str(old_obx))
                    mapped_rev_tx: UUID | None = None
                    if old_tx_batch is not None:
                        old_tx_uid = (
                            old_tx_batch
                            if isinstance(old_tx_batch, UUID)
                            else UUID(str(old_tx_batch))
                        )
                        mapped_rev_tx = reversal_by_orig.get(old_tx_uid)

                    retract_md = build_undo_retraction_body(
                        original_outbox_id=old_obx_uid,
                        external_receipt_ref=str(ext_ref) if ext_ref else None,
                        reason=request.reason,
                    )
                    cur.execute(
                        """
                        INSERT INTO graphlode_ops.outbox_queue (
                            tenant_id, event_id, agreement_id, tx_batch_id, rule_entity_uid,
                            supersedes_outbox_id, idempotency_key, target_system, target_model,
                            target_record_ref, subtype_xmlid, is_internal,
                            recipient_partner_ids, email_to, note_body_md, deliver_after
                        ) VALUES (
                            %s, %s, %s, %s, NULL,
                            %s, %s, %s, %s,
                            %s, 'mail.mt_note', true,
                            '{}'::bigint[], NULL, %s, now()
                        )
                        ON CONFLICT (tenant_id, idempotency_key) DO NOTHING
                        RETURNING outbox_id;
                        """,
                        (
                            tenant_id,
                            ev_id,
                            agr_id,
                            mapped_rev_tx,
                            old_obx_uid,
                            f"undo:{old_obx_uid}",
                            t_sys,
                            t_mod,
                            t_ref,
                            retract_md,
                        ),
                    )
                    ins_row = cur.fetchone()
                    if ins_row is not None:
                        ret_uid = (
                            ins_row[0] if isinstance(ins_row[0], UUID) else UUID(str(ins_row[0]))
                        )
                        retraction_ids.append(ret_uid)

                cur.execute("SET CONSTRAINTS ALL IMMEDIATE;")
                cur.execute("SET CONSTRAINTS ALL DEFERRED;")

                receipt_payload["cancelled_outbox_count"] = cancelled_count
                receipt_payload["retraction_outbox_ids"] = [str(x) for x in retraction_ids]
                cur.execute(
                    """
                    UPDATE graphlode.domain_entities
                       SET canonical_payload = %s::jsonb
                     WHERE tenant_id = %s
                       AND entity_uid = %s;
                    """,
                    (json.dumps(receipt_payload, sort_keys=True), tenant_id, receipt_uid),
                )

                cur.execute(
                    "SELECT * FROM graphlode.verify_chain_integrity(%s);",
                    (tenant_id,),
                )
                chain_row = cur.fetchone()
                chain_valid = bool(chain_row[0]) if chain_row else True

            if owns_outer_tx:
                conn.commit()

            latency_us = max(1, int((time.perf_counter() - t0) * 1_000_000))
            return (
                UndoResponse(
                    already_undone=False,
                    undone_entity_uid=undone_uid,
                    restored_entity_uid=restored_uid,
                    rule_undo_receipt_uid=receipt_uid,
                    reversed_tx_batch_ids=reversed_batches,
                    reversal_tx_batch_ids=reversal_batches,
                    cancelled_outbox_count=cancelled_count,
                    retraction_outbox_ids=retraction_ids,
                    chain_valid=chain_valid,
                    latency_us=latency_us,
                ),
                rule_slug,
                restored_projection,
            )
        except psycopg.Error as exc:
            if owns_outer_tx and not conn.closed and not conn.broken:
                conn.rollback()
            mapped = map_psycopg_error(exc)
            if mapped is not None:
                raise mapped from exc
            raise

    def undo_rule(
        self,
        request: UndoRequest,
        *,
        conn: psycopg.Connection[Any] | None = None,
    ) -> UndoResponse:
        """Atomically supersede a rule, mirror affected ledger batches, and cancel/retract notes."""
        t0 = time.perf_counter()
        tid = validate_tenant_slug(request.tenant_id)

        if conn is not None:
            owns_outer = conn.info.transaction_status == pq.TransactionStatus.IDLE
            resp, rule_slug, restored_proj = self._undo_on_connection(
                conn,
                tenant_id=tid,
                request=request,
                owns_outer_tx=owns_outer,
                t0=t0,
            )
        else:
            if self._pool is None:
                raise RuntimeError("RuleUndoOrchestrator requires pool or conn")
            with self._pool.connection() as pooled_conn:
                resp, rule_slug, restored_proj = self._undo_on_connection(
                    pooled_conn,
                    tenant_id=tid,
                    request=request,
                    owns_outer_tx=True,
                    t0=t0,
                )

        if not resp.already_undone and self._skill_store is not None and rule_slug:
            if restored_proj is not None:
                r_uid, r_rule, r_sha = restored_proj
                self._skill_store.project_skill_md(
                    tenant_id=tid,
                    entity_uid=r_uid,
                    rule=r_rule,
                    revision_sha256=r_sha,
                )
            else:
                self._skill_store.remove_skill_md(tid, rule_slug)

        return resp
