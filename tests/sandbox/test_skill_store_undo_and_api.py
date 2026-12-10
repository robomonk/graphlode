"""Failing-first tests for Phase 4 .md skill store, 60s Undo, and FastAPI /rpc/v1/sandbox/*."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
import threading
import time
import uuid
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from socketserver import UnixStreamServer
from typing import Any

import httpx
import psycopg
import pytest

from graphlode.db.errors import ClearanceMismatchError, RulesetUnsignedError
from graphlode.sandbox.api import (
    check_sandbox_health,
    create_sandbox_app,
)
from graphlode.sandbox.api import (
    main as sandbox_cli_main,
)
from graphlode.sandbox.engine import ConnectionCheckoutPool, SandboxEngine
from graphlode.sandbox.models import (
    CandidateRuleSpec,
    DryRunRequest,
    LedgerEntrySpec,
    OutboxNoteInput,
    RulePromoteRequest,
    UndoRequest,
)
from graphlode.sandbox.outbox import LocalSpoolTransport, OutboxWorker
from graphlode.sandbox.probe import BehavioralProbeRunner
from graphlode.sandbox.skill_store import (
    SkillProjectionStore,
    compute_rule_revision_sha256,
)
from graphlode.sandbox.trajectory import TrajectorySink
from graphlode.sandbox.undo import RuleUndoOrchestrator
from tests.conftest import (
    DbEndpoints,
    seed_agreement,
    seed_domain_entity,
    seed_engineer,
    seed_tenant,
    seed_work_event,
    set_tenant,
)


def _seed_settled_ticket(
    cur: psycopg.Cursor[Any],
    *,
    tenant_id: str,
    agreement_id: uuid.UUID,
    engineer_id: str,
    ext_ref: str,
    priority: str = "P3",
    hours: Decimal = Decimal("1.00"),
    bucket: str = "COVERED_AYCE_DELIVERY",
    realization_class: str | None = None,
    economic_value: Decimal = Decimal("0.00"),
    provenance_uid: uuid.UUID | None = None,
) -> tuple[uuid.UUID, uuid.UUID]:
    ev_id = seed_work_event(
        cur,
        tenant_id=tenant_id,
        agreement_id=agreement_id,
        external_event_ref=ext_ref,
        priority_level=priority,
        service_timestamp="2026-06-15T02:00:00Z",
    )
    batch_id = uuid.uuid4()
    cur.execute(
        """
        INSERT INTO graphlode.conservation_ledger (
            tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
            engineer_id, bucket, realization_class, debit_hours, credit_hours,
            economic_value, provenance_entity_uid, prev_hash, row_hash
        ) VALUES
            (%s, %s, 0, %s, %s, %s, 'ENGINEER_CAPACITY_SOURCE', NULL, 0.00, %s,
             0.00, NULL, repeat('0', 64), repeat('0', 64)),
            (%s, %s, 0, %s, %s, %s, %s, %s, %s, 0.00,
             %s, %s, repeat('0', 64), repeat('0', 64));
        """,
        (
            batch_id,
            tenant_id,
            ev_id,
            agreement_id,
            engineer_id,
            hours,
            batch_id,
            tenant_id,
            ev_id,
            agreement_id,
            engineer_id,
            bucket,
            realization_class,
            hours,
            economic_value,
            provenance_uid,
        ),
    )
    return ev_id, batch_id


def test_skill_projection_store_sha256_tamper_detection_and_blank_volume_reconcile(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    tid = f"tenant_skl_{uuid.uuid4().hex[:6]}"
    eng_id = f"eng_skl_{uuid.uuid4().hex[:6]}"

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(ccur, engineer_id=eng_id, held_clearances=["DISP"])

    pool = ConnectionCheckoutPool(dsn=db_endpoints.app_dsn, min_size=1, max_size=4)
    try:
        with pool.connection() as conn:
            with conn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid, required_clearances=["DISP"])
                seed_agreement(cur, tenant_id=tid, archetype="AYCE")
            conn.commit()

        store = SkillProjectionStore(runtime_dir=tmp_path)
        probe = BehavioralProbeRunner(pool=pool)
        orchestrator = RuleUndoOrchestrator(pool=pool, probe_runner=probe, skill_store=store)

        rule_v1 = CandidateRuleSpec(
            rule_slug="after_hours_goodwill",
            priority_levels=["P3"],
            target_bucket="QBR_GOODWILL_LEDGER",
            target_realization_class="QBR_GOODWILL_MEMO",
            rate_multiplier=Decimal("1.00"),
            markdown_doc="# After Hours Goodwill\n Waives P3 after-hours labor into QBR memo.",
            rule_payload={"owner": "sdm@msp.example"},
        )
        expected_sha = compute_rule_revision_sha256(rule_v1)

        promo = orchestrator.promote_rule(RulePromoteRequest(tenant_id=tid, rule=rule_v1))
        assert promo.promoted is True
        assert promo.rule_entity_uid is not None
        assert promo.parent_entity_uid is None
        assert promo.revision_sha256 == expected_sha
        assert promo.skill_md_path is not None

        md_path = Path(promo.skill_md_path)
        assert md_path.exists()
        assert (md_path.stat().st_mode & 0o777) == 0o600
        assert (md_path.parent.stat().st_mode & 0o777) == 0o700

        projected = store.read_projected_skill(tid, "after_hours_goodwill")
        assert projected is not None
        assert projected.entity_uid == promo.rule_entity_uid
        assert projected.revision_sha256 == expected_sha
        assert "After Hours Goodwill" in projected.markdown_doc
        assert projected.rule_spec.rule_payload == {"owner": "sdm@msp.example"}

        # Tamper with on-disk .md file -> read_projected_skill detects SHA-256 mismatch
        md_path.write_text(
            md_path.read_text(encoding="utf-8").replace("QBR_GOODWILL_MEMO", "HARD_EXTERNAL_CASH"),
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="revision_sha256"):
            store.read_projected_skill(tid, "after_hours_goodwill")

        # get_active_skill lazily heals tampered file directly from domain_entities
        with pool.connection() as conn:
            healed = store.get_active_skill(conn, tid, "after_hours_goodwill")
            conn.rollback()
        assert healed is not None
        assert healed.revision_sha256 == expected_sha
        assert healed.rule_spec.target_realization_class == "QBR_GOODWILL_MEMO"

        # Add a stale orphan .md file and delete active .md file (simulating blank volume / crash)
        stale_md = md_path.parent / "obsolete_rule.md"
        stale_md.write_text("stale file", encoding="utf-8")
        md_path.unlink()
        assert not md_path.exists()

        fresh_dir = tmp_path / "post_pg_restore_blank_vol"
        fresh_store = SkillProjectionStore(runtime_dir=fresh_dir)
        with pool.connection() as conn:
            reconciled_existing = store.reconcile_tenant_skills(conn, tid)
            reconciled_blank = fresh_store.reconcile_tenant_skills(conn, tid)
            conn.rollback()

        assert not stale_md.exists()
        assert reconciled_existing == [md_path]
        assert len(reconciled_blank) == 1
        restored = fresh_store.read_projected_skill(tid, "after_hours_goodwill")
        assert restored is not None
        assert restored.revision_sha256 == expected_sha
        assert restored.entity_uid == promo.rule_entity_uid
    finally:
        pool.close()
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
        with (
            psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn,
            mconn.cursor() as mcur,
        ):
            mcur.execute(
                "DELETE FROM graphlode.capacity_allocations WHERE engineer_id = %s;",
                (eng_id,),
            )


def test_promote_rule_regression_gate_override_and_age_supersedes_lineage(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    tid = f"tenant_prm_{uuid.uuid4().hex[:6]}"
    eng_id = f"eng_prm_{uuid.uuid4().hex[:6]}"

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(
            ccur,
            engineer_id=eng_id,
            held_clearances=["DISP"],
            loaded_hourly_cost="100.00",
        )

    pool = ConnectionCheckoutPool(dsn=db_endpoints.app_dsn, min_size=1, max_size=4)
    try:
        with pool.connection() as conn:
            with conn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid, required_clearances=["DISP"])
                agr_id = seed_agreement(cur, tenant_id=tid, archetype="AYCE")
                _seed_settled_ticket(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    engineer_id=eng_id,
                    ext_ref="tkt-prm-1",
                    priority="P2",
                    hours=Decimal("2.00"),
                )
            conn.commit()

        store = SkillProjectionStore(runtime_dir=tmp_path)
        orchestrator = RuleUndoOrchestrator(
            pool=pool,
            probe_runner=BehavioralProbeRunner(pool=pool),
            skill_store=store,
        )

        # Candidate rule flips previously covered P2 ticket into HARD_EXTERNAL_CASH -> broken=1
        cash_flip_rule = CandidateRuleSpec(
            rule_slug="p2_emergency_variation",
            priority_levels=["P2"],
            target_bucket="VARIATION_DRAFT_OR_APPROVED",
            target_realization_class="HARD_EXTERNAL_CASH",
            markdown_doc="# P2 Variation v1",
        )
        blocked = orchestrator.promote_rule(RulePromoteRequest(tenant_id=tid, rule=cash_flip_rule))
        assert blocked.promoted is False
        assert blocked.rule_entity_uid is None
        assert blocked.skill_md_path is None
        assert blocked.probe_report.previously_approved_broken == 1
        assert not store.skill_path(tid, "p2_emergency_variation").exists()

        # Explicit SDM force_override_reason allows promotion and creates AGE vertex
        promoted_v1 = orchestrator.promote_rule(
            RulePromoteRequest(
                tenant_id=tid,
                rule=cash_flip_rule,
                force_override_reason="SDM approved P2 variation billing effective Q3",
            )
        )
        assert promoted_v1.promoted is True
        assert promoted_v1.rule_entity_uid is not None
        assert promoted_v1.parent_entity_uid is None
        assert store.skill_path(tid, "p2_emergency_variation").exists()

        # Promote v2 of same rule_slug (clean QBR goodwill memo -> broken=0)
        goodwill_v2 = CandidateRuleSpec(
            rule_slug="p2_emergency_variation",
            priority_levels=["P2"],
            target_bucket="QBR_GOODWILL_LEDGER",
            target_realization_class="QBR_GOODWILL_MEMO",
            markdown_doc="# P2 Goodwill v2",
        )
        promoted_v2 = orchestrator.promote_rule(RulePromoteRequest(tenant_id=tid, rule=goodwill_v2))
        assert promoted_v2.promoted is True
        assert promoted_v2.rule_entity_uid is not None
        assert promoted_v2.parent_entity_uid == promoted_v1.rule_entity_uid

        # Verify SUPERSEDES edge in ag_<tid> and tx_superseded_at on v1
        with pool.connection() as conn:
            with conn.cursor() as cur:
                set_tenant(cur, tid)
                cur.execute(
                    """
                    SELECT tx_superseded_at IS NOT NULL
                      FROM graphlode.domain_entities
                     WHERE tenant_id = %s AND entity_uid = %s;
                    """,
                    (tid, promoted_v1.rule_entity_uid),
                )
                assert cur.fetchone() == (True,)

                cur.execute(
                    """
                    SELECT * FROM graphlode.exec_cypher(
                        'MATCH (c:DomainEntity {entity_uid: $cuid})'
                        '-[:SUPERSEDES]->'
                        '(p:DomainEntity {entity_uid: $puid}) RETURN count(c)',
                        %s::ag_catalog.agtype
                    );
                    """,
                    (
                        json.dumps(
                            {
                                "cuid": str(promoted_v2.rule_entity_uid),
                                "puid": str(promoted_v1.rule_entity_uid),
                            }
                        ),
                    ),
                )
                edge_cnt = cur.fetchone()
                assert edge_cnt is not None and int(str(edge_cnt[0])) == 1
            conn.rollback()
    finally:
        pool.close()
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
        with (
            psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn,
            mconn.cursor() as mcur,
        ):
            mcur.execute(
                "DELETE FROM graphlode.capacity_allocations WHERE engineer_id = %s;",
                (eng_id,),
            )


def test_undo_rule_whole_batch_mirroring_outbox_modes_idempotency_and_latency(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    tid = f"tenant_und_{uuid.uuid4().hex[:6]}"
    eng_old = f"eng_und_old_{uuid.uuid4().hex[:6]}"
    eng_acting = f"eng_und_act_{uuid.uuid4().hex[:6]}"

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(ccur, engineer_id=eng_old, held_clearances=["DISP"])
        seed_engineer(ccur, engineer_id=eng_acting, held_clearances=["DISP"])

    pool = ConnectionCheckoutPool(dsn=db_endpoints.app_dsn, min_size=2, max_size=6)
    try:
        with pool.connection() as conn:
            with conn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid, required_clearances=["DISP"])
                agr_id = seed_agreement(
                    cur,
                    tenant_id=tid,
                    archetype="PREPAID_BLOCK",
                    prepaid_hours_cap="5.00",
                    ruleset_status="SDM_SIGNED_OFF",
                )
                ev_pending = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref="tkt-undo-pending",
                    service_timestamp="2026-06-15T02:00:00Z",
                )
                ev_dispatched = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref="tkt-undo-dispatched",
                    service_timestamp="2026-06-16T02:00:00Z",
                )
                for ts_ref, ts_ev, ts_hrs in (
                    ("ts-undo-pending", ev_pending, "7.00"),
                    ("ts-undo-dispatched", ev_dispatched, "1.50"),
                ):
                    cur.execute(
                        """
                        INSERT INTO graphlode.domain_entities (
                            tenant_id, external_system, external_entity_ref, entity_type,
                            schema_version, canonical_payload, valid_window
                        ) VALUES (
                            %s, 'odoo_ext', %s, 'timesheet_entry',
                            '1.0.0', %s::jsonb, '[2026-06-15T00:00:00Z,infinity)'::tstzrange
                        );
                        """,
                        (
                            tid,
                            ts_ref,
                            json.dumps(
                                {
                                    "event_id": str(ts_ev),
                                    "agreement_id": str(agr_id),
                                    "engineer_id": eng_old,
                                    "hours": ts_hrs,
                                }
                            ),
                        ),
                    )
                # Waiver that will later be superseded BEFORE undo_rule runs (testing GL004 safety!)
                waiver_uid = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="waiver",
                    external_entity_ref="waiver-expiring",
                    valid_window="[-infinity,infinity)",
                )
            conn.commit()

        store = SkillProjectionStore(runtime_dir=tmp_path)
        sink = TrajectorySink(runtime_dir=tmp_path)
        engine = SandboxEngine(pool=pool, trajectory_sink=sink, default_grace_seconds=60)
        spool = LocalSpoolTransport(runtime_dir=tmp_path)
        worker = OutboxWorker(app_dsn=db_endpoints.app_dsn, transport=spool)
        orchestrator = RuleUndoOrchestrator(
            pool=pool,
            probe_runner=BehavioralProbeRunner(pool=pool),
            skill_store=store,
        )

        # Promote v1 (goodwill) then v2 (variation) so v2 has parent_entity_uid = v1
        rule_v1 = CandidateRuleSpec(
            rule_slug="hybrid_split_rule",
            priority_levels=["P3"],
            target_bucket="QBR_GOODWILL_LEDGER",
            target_realization_class="QBR_GOODWILL_MEMO",
            markdown_doc="# Hybrid Split v1",
        )
        p_v1 = orchestrator.promote_rule(RulePromoteRequest(tenant_id=tid, rule=rule_v1))
        assert p_v1.promoted is True and p_v1.rule_entity_uid is not None
        v1_sha = p_v1.revision_sha256

        rule_v2 = CandidateRuleSpec(
            rule_slug="hybrid_split_rule",
            priority_levels=["P3"],
            target_bucket="VARIATION_DRAFT_OR_APPROVED",
            target_realization_class="HARD_EXTERNAL_CASH",
            markdown_doc="# Hybrid Split v2",
        )
        p_v2 = orchestrator.promote_rule(RulePromoteRequest(tenant_id=tid, rule=rule_v2))
        assert p_v2.promoted is True and p_v2.rule_entity_uid is not None
        v2_uid = p_v2.rule_entity_uid

        # Record v1's original tx_superseded_at to prove write-once preservation on Undo!
        with pool.connection() as conn:
            with conn.cursor() as cur:
                set_tenant(cur, tid)
                cur.execute(
                    "SELECT tx_superseded_at FROM graphlode.domain_entities WHERE entity_uid = %s;",
                    (p_v1.rule_entity_uid,),
                )
                v1_superseded_ts = cur.fetchone()
                assert v1_superseded_ts is not None and v1_superseded_ts[0] is not None
            conn.rollback()

        # Commit Batch 1 (multi-split: 5.00h PREPAID_BLOCK_BURNDOWN hitting full 5.00h cap +
        # 2.00h VARIATION_DRAFT_OR_APPROVED citing v2_uid, with PENDING 60s outbox note)
        b1_res = engine.dry_run(
            DryRunRequest(
                tenant_id=tid,
                commit=True,
                ledger_entries=[
                    LedgerEntrySpec(
                        event_id=ev_pending,
                        agreement_id=agr_id,
                        engineer_id=eng_old,
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        credit_hours=Decimal("7.00"),
                    ),
                    LedgerEntrySpec(
                        event_id=ev_pending,
                        agreement_id=agr_id,
                        engineer_id=eng_old,
                        bucket="PREPAID_BLOCK_BURNDOWN",
                        realization_class=None,
                        debit_hours=Decimal("5.00"),
                        economic_value=Decimal("0.00"),
                        provenance_entity_uid=waiver_uid,
                    ),
                    LedgerEntrySpec(
                        event_id=ev_pending,
                        agreement_id=agr_id,
                        engineer_id=eng_old,
                        bucket="VARIATION_DRAFT_OR_APPROVED",
                        realization_class="HARD_EXTERNAL_CASH",
                        debit_hours=Decimal("2.00"),
                        economic_value=Decimal("440.00"),
                        provenance_entity_uid=v2_uid,
                    ),
                ],
                outbox_notes=[
                    OutboxNoteInput(
                        event_id=ev_pending,
                        agreement_id=agr_id,
                        rule_entity_uid=v2_uid,
                        idempotency_key="note-pending-60s",
                        target_model="helpdesk.ticket",
                        target_record_ref="tkt-undo-pending",
                        note_body_md="Internal variation draft inside 60s window.",
                        grace_seconds=60,
                    )
                ],
            )
        )
        assert b1_res.valid is True and b1_res.committed is True

        # Commit Batch 2 with grace_seconds=0 and drain it so status becomes DISPATCHED!
        b2_res = engine.dry_run(
            DryRunRequest(
                tenant_id=tid,
                commit=True,
                ledger_entries=[
                    LedgerEntrySpec(
                        event_id=ev_dispatched,
                        agreement_id=agr_id,
                        engineer_id=eng_old,
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        credit_hours=Decimal("1.50"),
                    ),
                    LedgerEntrySpec(
                        event_id=ev_dispatched,
                        agreement_id=agr_id,
                        engineer_id=eng_old,
                        bucket="QBR_GOODWILL_LEDGER",
                        realization_class="QBR_GOODWILL_MEMO",
                        debit_hours=Decimal("1.50"),
                        economic_value=Decimal("330.00"),
                        provenance_entity_uid=v2_uid,
                    ),
                ],
                outbox_notes=[
                    OutboxNoteInput(
                        event_id=ev_dispatched,
                        agreement_id=agr_id,
                        rule_entity_uid=v2_uid,
                        idempotency_key="note-dispatched-0s",
                        target_model="helpdesk.ticket",
                        target_record_ref="tkt-undo-dispatched",
                        note_body_md="Already dispatched internal note.",
                        grace_seconds=0,
                    )
                ],
            )
        )
        assert b2_res.valid is True and b2_res.committed is True
        drain_res = worker.drain_tenant_batch(tid)
        assert drain_res.dispatched_count == 1

        # Supersede waiver_uid AND revoke eng_old's DISP clearance before Undo!
        with pool.connection() as conn:
            with conn.cursor() as cur:
                set_tenant(cur, tid)
                cur.execute(
                    "UPDATE graphlode.domain_entities SET tx_superseded_at = now() "
                    "WHERE entity_uid = %s;",
                    (waiver_uid,),
                )
            conn.commit()

        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            seed_engineer(ccur, engineer_id=eng_old, held_clearances=[])

        # Without acting_engineer_id, Undo hits GL003 ClearanceMismatchError cleanly
        with pytest.raises(ClearanceMismatchError):
            orchestrator.undo_rule(UndoRequest(tenant_id=tid))

        # With acting_engineer_id=eng_acting, Undo succeeds atomically!
        t0 = time.perf_counter()
        undo_res = orchestrator.undo_rule(
            UndoRequest(
                tenant_id=tid,
                acting_engineer_id=eng_acting,
                actor="sdm@msp.example",
                reason="sdm_60s_undo",
            )
        )
        undo_ms = (time.perf_counter() - t0) * 1000.0
        is_node1_untraced = (os.cpu_count() or 2) >= 8 and sys.gettrace() is None
        max_undo_ms = 25.0 if is_node1_untraced else 95.0
        assert undo_ms < max_undo_ms, f"undo_rule took {undo_ms:.2f}ms (budget {max_undo_ms}ms)"

        assert undo_res.already_undone is False
        assert undo_res.undone_entity_uid == v2_uid
        assert undo_res.restored_entity_uid is not None
        assert undo_res.restored_entity_uid != p_v1.rule_entity_uid
        assert set(undo_res.reversed_tx_batch_ids) == {b1_res.tx_batch_id, b2_res.tx_batch_id}
        assert len(undo_res.reversal_tx_batch_ids) == 2
        assert undo_res.cancelled_outbox_count == 1
        assert len(undo_res.retraction_outbox_ids) == 1
        assert undo_res.chain_valid is True

        # Verify v1's original tx_superseded_at remained write-once unchanged,
        # restored clone has identical revision_sha256, and .md file reflects v1!
        restored_md = store.read_projected_skill(tid, "hybrid_split_rule")
        assert restored_md is not None
        assert restored_md.entity_uid == undo_res.restored_entity_uid
        assert restored_md.revision_sha256 == v1_sha
        assert "Hybrid Split v1" in restored_md.markdown_doc

        # Verify GL006 prepaid 5.00h cap was restored to 0.00 net hours by allocating 5.00h fresh!
        b3_res = engine.dry_run(
            DryRunRequest(
                tenant_id=tid,
                commit=False,
                ledger_entries=[
                    LedgerEntrySpec(
                        event_id=ev_pending,
                        agreement_id=agr_id,
                        engineer_id=eng_acting,
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        credit_hours=Decimal("5.00"),
                    ),
                    LedgerEntrySpec(
                        event_id=ev_pending,
                        agreement_id=agr_id,
                        engineer_id=eng_acting,
                        bucket="PREPAID_BLOCK_BURNDOWN",
                        realization_class=None,
                        debit_hours=Decimal("5.00"),
                        economic_value=Decimal("0.00"),
                    ),
                ],
            )
        )
        assert b3_res.valid is True, f"Expected restored GL006 prepaid cap, got {b3_res}"

        with pool.connection() as conn:
            with conn.cursor() as cur:
                set_tenant(cur, tid)
                cur.execute(
                    "SELECT tx_superseded_at FROM graphlode.domain_entities WHERE entity_uid = %s;",
                    (p_v1.rule_entity_uid,),
                )
                assert cur.fetchone() == v1_superseded_ts

                cur.execute("SELECT * FROM graphlode.verify_chain_integrity(%s);", (tid,))
                chain_row = cur.fetchone()
                assert chain_row is not None and chain_row[0] is True

                cur.execute(
                    """
                    SELECT DISTINCT provenance_entity_uid
                      FROM graphlode.conservation_ledger
                     WHERE tenant_id = %s
                       AND tx_batch_id = ANY(%s::uuid[]);
                    """,
                    (tid, undo_res.reversal_tx_batch_ids),
                )
                assert cur.fetchall() == [(undo_res.rule_undo_receipt_uid,)]

                cur.execute(
                    """
                    SELECT note_body_md, status
                      FROM graphlode_ops.outbox_queue
                     WHERE outbox_id = %s;
                    """,
                    (undo_res.retraction_outbox_ids[0],),
                )
                ret_row = cur.fetchone()
                assert ret_row is not None
                assert "[SUPERSEDED BY SDM UNDO]" in str(ret_row[0])
                assert "spool://" in str(ret_row[0])
                assert ret_row[1] == "PENDING"
            conn.rollback()

        # Idempotent retry with explicit rule_entity_uid=v2_uid returns already_undone=True
        idem_res = orchestrator.undo_rule(
            UndoRequest(
                tenant_id=tid,
                rule_entity_uid=v2_uid,
                acting_engineer_id=eng_acting,
            )
        )
        assert idem_res.already_undone is True
        assert idem_res.rule_undo_receipt_uid == undo_res.rule_undo_receipt_uid
        assert idem_res.reversed_tx_batch_ids == undo_res.reversed_tx_batch_ids
        assert idem_res.chain_valid is True

        # Second Undo on same rule_slug (undoing the restored v1 clone, which has no parent!)
        # proves external_entity_ref='undo:<uid>' supports multiple undos of the same rule_slug
        # and removes the .md file when no parent remains!
        undo_v1_clone = orchestrator.undo_rule(
            UndoRequest(
                tenant_id=tid,
                rule_slug="hybrid_split_rule",
                acting_engineer_id=eng_acting,
            )
        )
        assert undo_v1_clone.already_undone is False
        assert undo_v1_clone.undone_entity_uid == undo_res.restored_entity_uid
        assert undo_v1_clone.restored_entity_uid is None
        assert not store.skill_path(tid, "hybrid_split_rule").exists()

        # Third Undo when zero active rules remain raises LookupError
        with pytest.raises(LookupError):
            orchestrator.undo_rule(UndoRequest(tenant_id=tid, rule_slug="hybrid_split_rule"))
    finally:
        pool.close()
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
        with (
            psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn,
            mconn.cursor() as mcur,
        ):
            mcur.execute(
                "DELETE FROM graphlode.capacity_allocations WHERE engineer_id IN (%s, %s);",
                (eng_old, eng_acting),
            )


def test_undo_rule_concurrent_advisory_lock_serialization_and_latency_benchmark(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    tid = f"tenant_ulck_{uuid.uuid4().hex[:6]}"
    eng_id = f"eng_ulck_{uuid.uuid4().hex[:6]}"

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(ccur, engineer_id=eng_id, held_clearances=["DISP"])

    pool = ConnectionCheckoutPool(dsn=db_endpoints.app_dsn, min_size=2, max_size=6)
    try:
        with pool.connection() as conn:
            with conn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid, required_clearances=["DISP"])
                agr_id = seed_agreement(cur, tenant_id=tid, archetype="AYCE")
                ev_id = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref="tkt-lock-race",
                )
            conn.commit()

        store = SkillProjectionStore(runtime_dir=tmp_path)
        engine = SandboxEngine(pool=pool, default_grace_seconds=60)
        orchestrator = RuleUndoOrchestrator(
            pool=pool,
            probe_runner=BehavioralProbeRunner(pool=pool),
            skill_store=store,
        )

        # Hold advisory lock briefly (<100ms) on another connection while undo_rule starts:
        # undo_rule must wait for lock release and serialize cleanly without races.
        promo_race = orchestrator.promote_rule(
            RulePromoteRequest(
                tenant_id=tid,
                rule=CandidateRuleSpec(
                    rule_slug="race_lock_rule",
                    target_bucket="QBR_GOODWILL_LEDGER",
                    target_realization_class="QBR_GOODWILL_MEMO",
                ),
            )
        )
        assert promo_race.promoted is True and promo_race.rule_entity_uid is not None

        lock_acquired = threading.Event()
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as lock_conn:

            def _hold_lock_briefly() -> None:
                with lock_conn.cursor() as lcur:
                    lcur.execute(
                        "SELECT pg_catalog.pg_advisory_xact_lock("
                        "pg_catalog.hashtextextended(%s, 0));",
                        (tid,),
                    )
                    lock_acquired.set()
                    time.sleep(0.06)
                lock_conn.rollback()

            holder = threading.Thread(target=_hold_lock_briefly, daemon=True)
            holder.start()
            assert lock_acquired.wait(timeout=2.0)

            race_undo = orchestrator.undo_rule(UndoRequest(tenant_id=tid))
            holder.join(timeout=2.0)
            assert race_undo.undone_entity_uid == promo_race.rule_entity_uid
            assert race_undo.chain_valid is True

        # Benchmark 20 promote + commit + undo cycles to verify <25 ms p95 on Node 1
        undo_latencies_ms: list[float] = []
        for idx in range(20):
            pr = orchestrator.promote_rule(
                RulePromoteRequest(
                    tenant_id=tid,
                    rule=CandidateRuleSpec(
                        rule_slug=f"bench_rule_{idx}",
                        target_bucket="QBR_GOODWILL_LEDGER",
                        target_realization_class="QBR_GOODWILL_MEMO",
                    ),
                )
            )
            assert pr.rule_entity_uid is not None
            dr = engine.dry_run(
                DryRunRequest(
                    tenant_id=tid,
                    commit=True,
                    ledger_entries=[
                        LedgerEntrySpec(
                            event_id=ev_id,
                            agreement_id=agr_id,
                            engineer_id=eng_id,
                            bucket="ENGINEER_CAPACITY_SOURCE",
                            credit_hours=Decimal("1.00"),
                        ),
                        LedgerEntrySpec(
                            event_id=ev_id,
                            agreement_id=agr_id,
                            engineer_id=eng_id,
                            bucket="QBR_GOODWILL_LEDGER",
                            realization_class="QBR_GOODWILL_MEMO",
                            debit_hours=Decimal("1.00"),
                            economic_value=Decimal("220.00"),
                            provenance_entity_uid=pr.rule_entity_uid,
                        ),
                    ],
                )
            )
            assert dr.valid is True
            t0 = time.perf_counter()
            ur = orchestrator.undo_rule(
                UndoRequest(tenant_id=tid, rule_entity_uid=pr.rule_entity_uid)
            )
            undo_latencies_ms.append((time.perf_counter() - t0) * 1000.0)
            assert ur.chain_valid is True

        p95_ms = sorted(undo_latencies_ms)[int(len(undo_latencies_ms) * 0.95)]
        is_node1_untraced = (os.cpu_count() or 2) >= 8 and sys.gettrace() is None
        budget_ms = 25.0 if is_node1_untraced else 95.0
        assert p95_ms < budget_ms, f"undo_rule p95={p95_ms:.2f}ms exceeded {budget_ms}ms budget"
    finally:
        pool.close()
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
        with (
            psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn,
            mconn.cursor() as mcur,
        ):
            mcur.execute(
                "DELETE FROM graphlode.capacity_allocations WHERE engineer_id = %s;",
                (eng_id,),
            )


def test_fastapi_sandbox_routes_auth_memoized_health_cli_and_5ms_asgi_p95(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    tid = f"tenant_api_{uuid.uuid4().hex[:6]}"
    eng_id = f"eng_api_{uuid.uuid4().hex[:6]}"

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(ccur, engineer_id=eng_id, held_clearances=["DISP"])

    with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as sconn:
        with sconn.cursor() as cur:
            seed_tenant(cur, tenant_id=tid, required_clearances=["DISP"])
            agr_id = seed_agreement(cur, tenant_id=tid, archetype="AYCE")
            ev_id, _ = _seed_settled_ticket(
                cur,
                tenant_id=tid,
                agreement_id=agr_id,
                engineer_id=eng_id,
                ext_ref="tkt-api-001",
            )
            agr_draft = seed_agreement(
                cur,
                tenant_id=tid,
                external_agreement_ref="agr-draft",
                ruleset_status="DRAFT_UNVERIFIED",
            )
            ev_draft = seed_work_event(
                cur,
                tenant_id=tid,
                agreement_id=agr_draft,
                external_event_ref="tkt-api-draft",
            )
            ev_no_ts = seed_work_event(
                cur,
                tenant_id=tid,
                agreement_id=agr_id,
                external_event_ref="tkt-api-nots",
            )
            for ts_ref, ts_ev, ts_ag, ts_hrs in (
                ("ts-api-001", ev_id, agr_id, "3.00"),
                ("ts-api-draft", ev_draft, agr_draft, "1.00"),
            ):
                cur.execute(
                    """
                    INSERT INTO graphlode.domain_entities (
                        tenant_id, external_system, external_entity_ref, entity_type,
                        schema_version, canonical_payload, valid_window
                    ) VALUES (
                        %s, 'odoo_ext', %s, 'timesheet_entry',
                        '1.0.0', %s::jsonb, '[2026-06-15T00:00:00Z,infinity)'::tstzrange
                    );
                    """,
                    (
                        tid,
                        ts_ref,
                        json.dumps(
                            {
                                "event_id": str(ts_ev),
                                "agreement_id": str(ts_ag),
                                "engineer_id": eng_id,
                                "hours": ts_hrs,
                            }
                        ),
                    ),
                )
        sconn.commit()

    # Seed a skill directory before app boot so lifespan startup reconciliation exercises it
    (tmp_path / ".graphlode" / "skills" / tid).mkdir(parents=True, exist_ok=True)
    (tmp_path / ".graphlode" / "skills" / tid / "stale_boot_rule.md").write_text(
        "stale", encoding="utf-8"
    )

    secret_token = "vlan-shared-rpc-token-99"
    app = create_sandbox_app(
        app_dsn=db_endpoints.app_dsn,
        runtime_dir=tmp_path,
        default_grace_seconds=0,
        pool_min_size=2,
        pool_max_size=6,
        internal_rpc_token=secret_token,
    )

    async def _exercise_asgi() -> None:
        headers = {"X-Graphlode-Internal-Token": secret_token}
        async with app.router.lifespan_context(app):
            # Lifespan startup reconciliation removed stale_boot_rule.md
            assert not (tmp_path / ".graphlode" / "skills" / tid / "stale_boot_rule.md").exists()

            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                # 1. Missing or wrong X-Graphlode-Internal-Token -> HTTP 401; OpenAPI -> HTTP 404
                r_unauth = await client.get("/rpc/v1/sandbox/health")
                assert r_unauth.status_code == 401
                for schema_path in ("/docs", "/redoc", "/openapi.json"):
                    assert (await client.get(schema_path)).status_code == 404

                # HTTP commit guards: caller domain_entities & 0-timesheet commits fail GL005
                r_untrusted_de = await client.post(
                    "/rpc/v1/sandbox/dry_run",
                    headers=headers,
                    json={
                        "tenant_id": tid,
                        "commit": True,
                        "domain_entities": [
                            {
                                "external_system": "odoo_ext",
                                "external_entity_ref": "spoof-ts",
                                "entity_type": "timesheet_entry",
                                "canonical_payload": {"event_id": str(ev_no_ts), "hours": "9.00"},
                            }
                        ],
                        "ledger_entries": [
                            {
                                "event_id": str(ev_no_ts),
                                "agreement_id": str(agr_id),
                                "engineer_id": eng_id,
                                "bucket": "ENGINEER_CAPACITY_SOURCE",
                                "credit_hours": "1.00",
                            },
                            {
                                "event_id": str(ev_no_ts),
                                "agreement_id": str(agr_id),
                                "engineer_id": eng_id,
                                "bucket": "COVERED_AYCE_DELIVERY",
                                "debit_hours": "1.00",
                            },
                        ],
                    },
                )
                assert r_untrusted_de.status_code == 200
                assert r_untrusted_de.json()["valid"] is False
                assert r_untrusted_de.json()["gl_code"] == "GL005"
                assert (
                    r_untrusted_de.json()["detail"]["context"]["reason"]
                    == "untrusted_commit_domain_entities"
                )

                r_no_ts = await client.post(
                    "/rpc/v1/sandbox/dry_run",
                    headers=headers,
                    json={
                        "tenant_id": tid,
                        "commit": True,
                        "ledger_entries": [
                            {
                                "event_id": str(ev_no_ts),
                                "agreement_id": str(agr_id),
                                "engineer_id": eng_id,
                                "bucket": "ENGINEER_CAPACITY_SOURCE",
                                "credit_hours": "1.00",
                            },
                            {
                                "event_id": str(ev_no_ts),
                                "agreement_id": str(agr_id),
                                "engineer_id": eng_id,
                                "bucket": "COVERED_AYCE_DELIVERY",
                                "debit_hours": "1.00",
                            },
                        ],
                    },
                )
                assert r_no_ts.status_code == 200
                assert r_no_ts.json()["valid"] is False
                assert r_no_ts.json()["gl_code"] == "GL005"
                assert (
                    r_no_ts.json()["detail"]["context"]["reason"] == "awaiting_recorded_timesheets"
                )

                # 2. Zero-tenant GET /rpc/v1/sandbox/health -> HTTP 200 ok
                r_boot = await client.get("/rpc/v1/sandbox/health", headers=headers)
                assert r_boot.status_code == 200
                assert r_boot.json()["status"] == "ok"
                assert r_boot.json()["db_reachable"] is True

                # 3. Invalid tenant_id on /health, /probe, /outbox/drain -> HTTP 400 GL007
                for method, path, body in (
                    ("GET", "/rpc/v1/sandbox/health?tenant_id=../BAD!", None),
                    (
                        "POST",
                        "/rpc/v1/sandbox/probe",
                        {
                            "tenant_id": "../BAD!",
                            "rule": {
                                "rule_slug": "bad_tid_rule",
                                "target_bucket": "COVERED_AYCE_DELIVERY",
                            },
                        },
                    ),
                    ("POST", "/rpc/v1/sandbox/outbox/drain", {"tenant_id": "../BAD!"}),
                ):
                    resp_400 = await client.request(method, path, json=body, headers=headers)
                    assert resp_400.status_code == 400
                    assert resp_400.json()["detail"]["code"] == "GL007"

                # 4. POST /rpc/v1/sandbox/dry_run with GL009 violation -> HTTP 200 valid=False!
                r_gl009 = await client.post(
                    "/rpc/v1/sandbox/dry_run",
                    headers=headers,
                    json={
                        "tenant_id": tid,
                        "commit": False,
                        "outbox_notes": [
                            {
                                "event_id": str(ev_id),
                                "agreement_id": str(agr_id),
                                "idempotency_key": "leak-attempt",
                                "target_model": "helpdesk.ticket",
                                "target_record_ref": "tkt-api-001",
                                "subtype_xmlid": "mail.mt_comment",
                                "is_internal": False,
                                "note_body_md": "Forbidden public chatter!",
                            }
                        ],
                    },
                )
                assert r_gl009.status_code == 200
                assert r_gl009.json()["valid"] is False
                assert r_gl009.json()["gl_code"] == "GL009"

                # 5. POST /rpc/v1/sandbox/probe -> HTTP 200
                rule_payload = {
                    "rule_slug": "api_goodwill_rule",
                    "priority_levels": ["P3"],
                    "target_bucket": "QBR_GOODWILL_LEDGER",
                    "target_realization_class": "QBR_GOODWILL_MEMO",
                    "markdown_doc": "# API Goodwill Rule",
                }
                r_probe = await client.post(
                    "/rpc/v1/sandbox/probe",
                    headers=headers,
                    json={"tenant_id": tid, "rule": rule_payload, "sample_size": 10},
                )
                assert r_probe.status_code == 200
                assert r_probe.json()["tickets_evaluated"] == 1

                # 6. POST /rpc/v1/sandbox/rules/promote -> HTTP 200 promoted=True
                r_prom = await client.post(
                    "/rpc/v1/sandbox/rules/promote",
                    headers=headers,
                    json={"tenant_id": tid, "rule": rule_payload},
                )
                assert r_prom.status_code == 200
                prom_json = r_prom.json()
                assert prom_json["promoted"] is True
                rule_uid = prom_json["rule_entity_uid"]

                # 7. Commit a ledger + outbox batch citing rule_uid, drain outbox, inspect health
                r_commit = await client.post(
                    "/rpc/v1/sandbox/dry_run",
                    headers=headers,
                    json={
                        "tenant_id": tid,
                        "commit": True,
                        "ledger_entries": [
                            {
                                "event_id": str(ev_id),
                                "agreement_id": str(agr_id),
                                "engineer_id": eng_id,
                                "bucket": "ENGINEER_CAPACITY_SOURCE",
                                "credit_hours": "1.00",
                            },
                            {
                                "event_id": str(ev_id),
                                "agreement_id": str(agr_id),
                                "engineer_id": eng_id,
                                "bucket": "QBR_GOODWILL_LEDGER",
                                "realization_class": "QBR_GOODWILL_MEMO",
                                "debit_hours": "1.00",
                                "economic_value": "220.00",
                                "provenance_entity_uid": rule_uid,
                            },
                        ],
                        "outbox_notes": [
                            {
                                "event_id": str(ev_id),
                                "agreement_id": str(agr_id),
                                "rule_entity_uid": rule_uid,
                                "idempotency_key": "api-note-1",
                                "target_model": "helpdesk.ticket",
                                "target_record_ref": "tkt-api-001",
                                "note_body_md": "Internal API note",
                                "grace_seconds": 0,
                            }
                        ],
                    },
                )
                assert r_commit.status_code == 200 and r_commit.json()["committed"] is True

                # Tenant health (first call populates 60s memo cache; second call hits cache;
                # force_verify_chain=true bypasses cache)
                r_h1 = await client.get(f"/rpc/v1/sandbox/health?tenant_id={tid}", headers=headers)
                assert r_h1.status_code == 200
                assert r_h1.json()["pending_outbox_count"] == 1
                assert r_h1.json()["active_rules_count"] == 1
                assert r_h1.json()["chain_valid"] is True

                r_h2 = await client.get(f"/rpc/v1/sandbox/health?tenant_id={tid}", headers=headers)
                assert r_h2.status_code == 200 and r_h2.json()["chain_valid"] is True

                r_h3 = await client.get(
                    f"/rpc/v1/sandbox/health?tenant_id={tid}&force_verify_chain=true",
                    headers=headers,
                )
                assert r_h3.status_code == 200 and r_h3.json()["chain_valid"] is True

                r_drain = await client.post(
                    "/rpc/v1/sandbox/outbox/drain",
                    headers=headers,
                    json={"tenant_id": tid, "limit": 10},
                )
                assert r_drain.status_code == 200
                assert r_drain.json()["dispatched_count"] == 1

                # 8. POST /rpc/v1/sandbox/undo -> HTTP 200, then HTTP 404 when none left
                r_undo = await client.post(
                    "/rpc/v1/sandbox/undo",
                    headers=headers,
                    json={"tenant_id": tid},
                )
                assert r_undo.status_code == 200
                assert r_undo.json()["undone_entity_uid"] == rule_uid
                assert r_undo.json()["chain_valid"] is True

                r_undo_404 = await client.post(
                    "/rpc/v1/sandbox/undo",
                    headers=headers,
                    json={"tenant_id": tid, "rule_slug": "nonexistent_slug"},
                )
                assert r_undo_404.status_code == 404

                # 9. Test GL002 HTTP 400 mapping on /undo when agreement ruleset reverted to DRAFT
                r_prom2 = await client.post(
                    "/rpc/v1/sandbox/rules/promote",
                    headers=headers,
                    json={
                        "tenant_id": tid,
                        "force_override_reason": "SDM test override",
                        "rule": {
                            "rule_slug": "draft_revert_rule",
                            "target_bucket": "VARIATION_DRAFT_OR_APPROVED",
                            "target_realization_class": "HARD_EXTERNAL_CASH",
                        },
                    },
                )
                uid2 = r_prom2.json()["rule_entity_uid"]
                with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as aconn:
                    with aconn.cursor() as acur:
                        set_tenant(acur, tid)
                        acur.execute(
                            "UPDATE graphlode.agreements "
                            "SET ruleset_status = 'SDM_SIGNED_OFF', "
                            "    signed_off_by = 'sdm', signed_off_at = now() "
                            "WHERE agreement_id = %s;",
                            (agr_draft,),
                        )
                    aconn.commit()

                await client.post(
                    "/rpc/v1/sandbox/dry_run",
                    headers=headers,
                    json={
                        "tenant_id": tid,
                        "commit": True,
                        "ledger_entries": [
                            {
                                "event_id": str(ev_draft),
                                "agreement_id": str(agr_draft),
                                "engineer_id": eng_id,
                                "bucket": "ENGINEER_CAPACITY_SOURCE",
                                "credit_hours": "1.00",
                            },
                            {
                                "event_id": str(ev_draft),
                                "agreement_id": str(agr_draft),
                                "engineer_id": eng_id,
                                "bucket": "VARIATION_DRAFT_OR_APPROVED",
                                "realization_class": "HARD_EXTERNAL_CASH",
                                "debit_hours": "1.00",
                                "economic_value": "220.00",
                                "provenance_entity_uid": uid2,
                            },
                        ],
                    },
                )
                with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as aconn:
                    with aconn.cursor() as acur:
                        set_tenant(acur, tid)
                        acur.execute(
                            "UPDATE graphlode.agreements "
                            "SET ruleset_status = 'DRAFT_UNVERIFIED', "
                            "    signed_off_by = NULL, signed_off_at = NULL "
                            "WHERE agreement_id = %s;",
                            (agr_draft,),
                        )
                    aconn.commit()

                r_gl002 = await client.post(
                    "/rpc/v1/sandbox/undo",
                    headers=headers,
                    json={"tenant_id": tid, "rule_entity_uid": uid2},
                )
                assert r_gl002.status_code == 400
                assert r_gl002.json()["detail"]["code"] == RulesetUnsignedError.CODE

                # 10. Benchmark 40 in-process ASGI POST /rpc/v1/sandbox/dry_run calls (<5 ms p95!)
                bench_payload = {
                    "tenant_id": tid,
                    "commit": False,
                    "ledger_entries": [
                        {
                            "event_id": str(ev_id),
                            "agreement_id": str(agr_id),
                            "engineer_id": eng_id,
                            "bucket": "ENGINEER_CAPACITY_SOURCE",
                            "credit_hours": "1.00",
                        },
                        {
                            "event_id": str(ev_id),
                            "agreement_id": str(agr_id),
                            "engineer_id": eng_id,
                            "bucket": "COVERED_AYCE_DELIVERY",
                            "debit_hours": "1.00",
                            "economic_value": "0.00",
                        },
                    ],
                }
                # Warm up ASGI + pool + prepared statement
                for _ in range(5):
                    w = await client.post(
                        "/rpc/v1/sandbox/dry_run", headers=headers, json=bench_payload
                    )
                    assert w.status_code == 200 and w.json()["valid"] is True

                asgi_ms: list[float] = []
                for idx in range(40):
                    bench_payload["attempt_index"] = idx
                    t0 = time.perf_counter()
                    rb = await client.post(
                        "/rpc/v1/sandbox/dry_run", headers=headers, json=bench_payload
                    )
                    asgi_ms.append((time.perf_counter() - t0) * 1000.0)
                    assert rb.status_code == 200 and rb.json()["valid"] is True

                p95_asgi = sorted(asgi_ms)[int(len(asgi_ms) * 0.95)]
                is_node1_untraced = (os.cpu_count() or 2) >= 8 and sys.gettrace() is None
                asgi_budget = 5.0 if is_node1_untraced else 25.0
                assert p95_asgi < asgi_budget, (
                    f"ASGI dry_run p95={p95_asgi:.2f}ms exceeded {asgi_budget}ms budget"
                )

    try:
        asyncio.run(_exercise_asgi())

        # 11. Verify --check-health CLI helper over both TCP URL and AF_UNIX UDS socket!
        class _HealthHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                body = json.dumps({"status": "ok", "db_reachable": True}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:
                return

        tcp_srv = HTTPServer(("127.0.0.1", 0), _HealthHandler)
        tcp_port = tcp_srv.server_address[1]
        tcp_thread = threading.Thread(target=tcp_srv.serve_forever, daemon=True)
        tcp_thread.start()
        try:
            url = f"http://127.0.0.1:{tcp_port}/rpc/v1/sandbox/health"
            assert check_sandbox_health(url=url) is True
            assert sandbox_cli_main(["--check-health", "--url", url]) == 0
        finally:
            tcp_srv.shutdown()
            tcp_srv.server_close()

        # Short path in /tmp so AF_UNIX sun_path (<108 bytes) never overflows
        uds_sock = Path(f"/tmp/gl_hlth_{uuid.uuid4().hex[:8]}.sock")
        uds_srv = UnixStreamServer(str(uds_sock), _HealthHandler)
        uds_thread = threading.Thread(target=uds_srv.serve_forever, daemon=True)
        uds_thread.start()
        try:
            assert check_sandbox_health(uds_path=str(uds_sock)) is True
            assert sandbox_cli_main(["--check-health", "--uds", str(uds_sock)]) == 0
        finally:
            uds_srv.shutdown()
            uds_srv.server_close()
            uds_sock.unlink(missing_ok=True)

        # Unreachable socket returns False / exit code 1
        assert check_sandbox_health(uds_path=f"/tmp/missing_{uuid.uuid4().hex[:8]}.sock") is False
        assert (
            sandbox_cli_main(
                ["--check-health", "--uds", f"/tmp/missing_{uuid.uuid4().hex[:8]}.sock"]
            )
            == 1
        )
        _ = socket.AF_UNIX
    finally:
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
        with (
            psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn,
            mconn.cursor() as mcur,
        ):
            mcur.execute(
                "DELETE FROM graphlode.capacity_allocations WHERE engineer_id = %s;",
                (eng_id,),
            )


def test_phase4_edge_cases_and_cli_branches(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import graphlode.sandbox as sandbox_pkg
    from graphlode.sandbox.skill_store import parse_rule_from_domain_payload

    assert sandbox_pkg.create_sandbox_app is create_sandbox_app
    with pytest.raises(AttributeError):
        _ = sandbox_pkg.nonexistent_attr_xyz

    store = SkillProjectionStore(runtime_dir=tmp_path)
    assert store.runtime_dir == tmp_path

    # 1. SkillProjectionStore validation & corrupt markdown branches
    with pytest.raises(ValueError, match="Invalid rule_slug"):
        store.skill_path("tenant_edge_01", "../BadSlug")

    rule_flat = parse_rule_from_domain_payload(
        {
            "target_bucket": "COVERED_AYCE_DELIVERY",
            "markdown_doc": "# Flat Payload",
        },
        fallback_slug="flat_rule_01",
    )
    assert rule_flat.rule_slug == "flat_rule_01"

    with pytest.raises(ValueError, match="revision_sha256"):
        store.project_skill_md(
            tenant_id="tenant_edge_01",
            entity_uid=uuid.uuid4(),
            rule=rule_flat,
            revision_sha256="0" * 64,
        )

    assert store.remove_skill_md("tenant_edge_01", "flat_rule_01") is False
    assert store.read_projected_skill("tenant_edge_01", "flat_rule_01") is None

    p_md = store.project_skill_md(
        tenant_id="tenant_edge_01",
        entity_uid=uuid.uuid4(),
        rule=rule_flat,
    )
    for corrupt_body in (
        "no frontmatter at all",
        "---\nrule_slug: flat_rule_01\nno closing delimiter",
        "---\nbad_line_without_colon\n---\n\nbody",
        "---\nrule_slug: flat_rule_01\n---\n\nbody without json markers",
    ):
        p_md.write_text(corrupt_body, encoding="utf-8")
        with pytest.raises(ValueError):
            store.read_projected_skill("tenant_edge_01", "flat_rule_01")

    # 2. RuleUndoOrchestrator without pool raises RuntimeError when conn is omitted,
    # and works on explicit caller-supplied conn (including parent seeded without AGE vertex)
    orc_nopool = RuleUndoOrchestrator(pool=None, skill_store=store)
    with pytest.raises(RuntimeError, match="requires pool or conn"):
        orc_nopool.undo_rule(UndoRequest(tenant_id="tenant_edge_01"))

    tid = f"tenant_edg_{uuid.uuid4().hex[:6]}"
    with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
        try:
            with conn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid)
                seed_agreement(cur, tenant_id=tid)
                # Missing active skill returns None
                assert store.get_active_skill(conn, tid, "nonexistent_rule") is None
                # Seed a rule_revision directly in SQL (no AGE vertex yet!)
                cur.execute(
                    """
                    INSERT INTO graphlode.domain_entities (
                        tenant_id, external_system, external_entity_ref, entity_type,
                        schema_version, canonical_payload, valid_window
                    ) VALUES (
                        %s, 'graphlode_local', 'sql_seeded_rule', 'rule_revision',
                        '1.0.0', %s::jsonb, '[-infinity,infinity)'::tstzrange
                    );
                    """,
                    (
                        tid,
                        json.dumps(
                            {
                                "rule_slug": "sql_seeded_rule",
                                "target_bucket": "QBR_GOODWILL_LEDGER",
                                "target_realization_class": "QBR_GOODWILL_MEMO",
                            }
                        ),
                    ),
                )
            conn.commit()

            # Promote v2 on explicit conn -> exercises _sync_age_lineage missing-parent-vertex path!
            pr2 = orc_nopool.promote_rule(
                RulePromoteRequest(
                    tenant_id=tid,
                    rule=CandidateRuleSpec(
                        rule_slug="sql_seeded_rule",
                        target_bucket="QBR_GOODWILL_LEDGER",
                        target_realization_class="QBR_GOODWILL_MEMO",
                        markdown_doc="# v2",
                    ),
                ),
                conn=conn,
            )
            assert pr2.promoted is True and pr2.parent_entity_uid is not None

            ur2 = orc_nopool.undo_rule(
                UndoRequest(tenant_id=tid, rule_entity_uid=pr2.rule_entity_uid),
                conn=conn,
            )
            assert ur2.chain_valid is True

            with pytest.raises(LookupError):
                orc_nopool.undo_rule(
                    UndoRequest(tenant_id=tid, rule_entity_uid=uuid.uuid4()),
                    conn=conn,
                )
        finally:
            conn.rollback()
            with (
                psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
                cconn.cursor() as ccur,
            ):
                ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))

    # 3. API CLI main() server branches (monkeypatching uvicorn.run) & missing DSN guard
    monkeypatch.delenv("GRAPHLODE_APP_DSN", raising=False)
    with pytest.raises(ValueError, match="GRAPHLODE_APP_DSN"):
        create_sandbox_app(app_dsn="")

    uvicorn_calls: list[dict[str, Any]] = []

    def _fake_uvicorn_run(app_obj: Any, **kwargs: Any) -> None:
        uvicorn_calls.append({"app": app_obj, **kwargs})

    import uvicorn

    monkeypatch.setattr(uvicorn, "run", _fake_uvicorn_run)
    monkeypatch.setenv("GRAPHLODE_APP_DSN", db_endpoints.app_dsn)
    monkeypatch.setenv("GRAPHLODE_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("GRAPHLODE_INTERNAL_RPC_TOKEN", "cli-valid-token-" + ("k" * 32))

    sock_target = tmp_path / "cli_test.sock"
    assert sandbox_cli_main(["--uds", str(sock_target)]) == 0
    assert uvicorn_calls[-1]["uds"] == str(sock_target)

    assert sandbox_cli_main(["--host", "127.0.0.1", "--port", "8123"]) == 0
    assert uvicorn_calls[-1]["host"] == "127.0.0.1"
    assert uvicorn_calls[-1]["port"] == 8123

    # Non-200 HTTP health response returns False
    class _FailHealthHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(503)
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            return

    bad_srv = HTTPServer(("127.0.0.1", 0), _FailHealthHandler)
    bad_port = bad_srv.server_address[1]
    t_bad = threading.Thread(target=bad_srv.serve_forever, daemon=True)
    t_bad.start()
    try:
        assert (
            check_sandbox_health(
                url=f"http://127.0.0.1:{bad_port}/rpc/v1/sandbox/health",
                internal_rpc_token="tok",
            )
            is False
        )
    finally:
        bad_srv.shutdown()
        bad_srv.server_close()
