"""Failing-first Hypothesis property, concurrency, latency, and trajectory tests for Phase 2."""

from __future__ import annotations

import os
import stat
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from graphlode.db import TenantContextError
from graphlode.sandbox.engine import ConnectionCheckoutPool, SandboxEngine
from graphlode.sandbox.models import (
    CognitiveTraceEnvelope,
    CypherCallSpec,
    DomainEntitySpec,
    DryRunRequest,
    LedgerEntrySpec,
    OutboxNoteInput,
)
from graphlode.sandbox.trajectory import TrajectorySink, purge_tenant_runtime_artifacts
from tests.conftest import (
    DbEndpoints,
    seed_agreement,
    seed_domain_entity,
    seed_engineer,
    seed_tenant,
    seed_work_event,
    set_tenant,
)


def test_sandbox_engine_preserves_caller_intrans_conn_and_handles_gl001_to_gl009(
    db_endpoints: DbEndpoints,
    app_conn: psycopg.Connection[Any],
    tmp_path: Path,
) -> None:
    eng_id = f"eng_p2_{uuid.uuid4().hex[:6]}"
    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(ccur, engineer_id=eng_id, held_clearances=["DISP"])

    try:
        tid = "tenant_p2_intrans"
        with app_conn.cursor() as cur:
            seed_tenant(
                cur,
                tenant_id=tid,
                currency_code="AUD",
                required_clearances=["DISP"],
            )
            agr_id = seed_agreement(
                cur,
                tenant_id=tid,
                archetype="PREPAID_BLOCK",
                prepaid_hours_cap="3.00",
                ruleset_status="SDM_SIGNED_OFF",
            )
            evt_id = seed_work_event(cur, tenant_id=tid, agreement_id=agr_id)
            clause_uid = seed_domain_entity(cur, tenant_id=tid, entity_type="contract_clause")

        # app_conn is currently INTRANS with uncommitted tenant/agreement/work_event rows!
        sink = TrajectorySink(runtime_dir=tmp_path)
        engine = SandboxEngine(pool=None, trajectory_sink=sink)

        # 1. Pre-flight GL009 rejection before touching SQL
        res_gl009 = engine.dry_run(
            DryRunRequest(
                tenant_id=tid,
                episode_id="ep_intrans_1",
                attempt_index=0,
                commit=False,
                outbox_notes=[
                    OutboxNoteInput(
                        event_id=evt_id,
                        agreement_id=agr_id,
                        idempotency_key="leak-attempt",
                        target_model="helpdesk.ticket",
                        target_record_ref="12",
                        subtype_xmlid="mail.mt_comment",
                        note_body_md="Should fail GL009",
                    )
                ],
                cognitive_trace=CognitiveTraceEnvelope(
                    syntax_grounding="Check mail.mt_note",
                    error_analysis="Invalid subtype_xmlid",
                    backtrack_decision="Switch to mail.mt_note",
                ),
            ),
            conn=app_conn,
        )
        assert res_gl009.valid is False
        assert res_gl009.committed is False
        assert res_gl009.gl_code == "GL009"

        # 2. GL006 rejection inside SAVEPOINT on caller INTRANS app_conn preserves seeded tenant!
        res_gl006 = engine.dry_run(
            DryRunRequest(
                tenant_id=tid,
                episode_id="ep_intrans_1",
                attempt_index=1,
                commit=False,
                ledger_entries=[
                    LedgerEntrySpec(
                        event_id=evt_id,
                        agreement_id=agr_id,
                        engineer_id=eng_id,
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        credit_hours=Decimal("4.50"),
                    ),
                    LedgerEntrySpec(
                        event_id=evt_id,
                        agreement_id=agr_id,
                        engineer_id=eng_id,
                        bucket="PREPAID_BLOCK_BURNDOWN",
                        debit_hours=Decimal("4.50"),
                    ),
                ],
            ),
            conn=app_conn,
        )
        assert res_gl006.valid is False
        assert res_gl006.gl_code == "GL006"
        assert res_gl006.explanation is not None

        # Verify caller's uncommitted tenant row in app_conn was NOT wiped by conn.rollback()!
        with app_conn.cursor() as cur:
            set_tenant(cur, tid)
            cur.execute("SELECT count(*) FROM graphlode.tenants WHERE tenant_id = %s;", (tid,))
            assert cur.fetchone() == (1,)
            cur.execute("SELECT count(*) FROM graphlode.conservation_ledger;")
            assert cur.fetchone() == (0,)

        # 3. Valid multi-action dry_run (entities + cypher + ledger + outbox) with commit=False
        res_valid_dry = engine.dry_run(
            DryRunRequest(
                tenant_id=tid,
                episode_id="ep_intrans_1",
                attempt_index=2,
                commit=False,
                domain_entities=[
                    DomainEntitySpec(
                        entity_type="contract_clause",
                        external_entity_ref="cl-speculative",
                        canonical_payload={"scope": "vpn"},
                    )
                ],
                cypher_calls=[
                    CypherCallSpec(
                        query="CREATE (w:WorkEvent {ref: $ref}) RETURN w.ref",
                        params={"ref": "evt-spec"},
                    )
                ],
                ledger_entries=[
                    LedgerEntrySpec(
                        event_id=evt_id,
                        agreement_id=agr_id,
                        engineer_id=eng_id,
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        credit_hours=Decimal("2.00"),
                    ),
                    LedgerEntrySpec(
                        event_id=evt_id,
                        agreement_id=agr_id,
                        engineer_id=eng_id,
                        bucket="VARIATION_DRAFT_OR_APPROVED",
                        realization_class="HARD_EXTERNAL_CASH",
                        debit_hours=Decimal("2.00"),
                        economic_value=Decimal("440.00"),
                        provenance_entity_uid=clause_uid,
                    ),
                ],
                outbox_notes=[
                    OutboxNoteInput(
                        event_id=evt_id,
                        agreement_id=agr_id,
                        idempotency_key="dry-note-1",
                        target_model="helpdesk.ticket",
                        target_record_ref="12",
                        note_body_md="Dry-run internal summary",
                    )
                ],
                cognitive_trace=CognitiveTraceEnvelope(verify_verdict="SUCCESS"),
            ),
            conn=app_conn,
        )
        assert res_valid_dry.valid is True
        assert res_valid_dry.committed is False

        # Zero rows left after commit=False dry-run
        with app_conn.cursor() as cur:
            set_tenant(cur, tid)
            cur.execute("SELECT count(*) FROM graphlode.conservation_ledger;")
            assert cur.fetchone() == (0,)
            cur.execute("SELECT count(*) FROM graphlode_ops.outbox_queue;")
            assert cur.fetchone() == (0,)

        # Verify all 3 attempts were logged losslessly to TrajectorySink
        episode_records = sink.read_episode(tid, "ep_intrans_1")
        assert [r.attempt_index for r in episode_records] == [0, 1, 2]
        assert episode_records[0].gl_code == "GL009"
        assert episode_records[0].cognitive_trace is not None
        assert episode_records[0].cognitive_trace.backtrack_decision == "Switch to mail.mt_note"
        assert episode_records[1].gl_code == "GL006"
        assert len(episode_records[1].action_payload["ledger_entries"]) == 2
        assert episode_records[2].passed is True
        assert len(episode_records[2].action_payload["cypher_calls"]) == 1

        # 4. Non-GL SQL error (e.g. bad Cypher syntax) & multi-action failure on INTRANS conn
        res_cypher_err = engine.dry_run(
            DryRunRequest(
                tenant_id=tid,
                episode_id="ep_intrans_2",
                attempt_index=0,
                commit=False,
                cypher_calls=[CypherCallSpec(query="THIS IS NOT VALID CYPHER")],
            ),
            conn=app_conn,
        )
        assert res_cypher_err.valid is False
        assert res_cypher_err.gl_code is not None

        # 5. Pool & sink guard rails
        assert sink.runtime_dir == tmp_path
        assert sink.read_episode("tenant_nonexistent", "ep_none") == []
        with pytest.raises(ValueError, match="max_bytes_per_file"):
            TrajectorySink(runtime_dir=tmp_path, max_bytes_per_file=10)
        with pytest.raises(ValueError, match="max_rotated_files_per_tenant"):
            TrajectorySink(runtime_dir=tmp_path, max_rotated_files_per_tenant=0)
        with pytest.raises(ValueError, match="Invalid pool bounds"):
            ConnectionCheckoutPool(dsn=db_endpoints.app_dsn, min_size=3, max_size=2)
        with pytest.raises(RuntimeError, match="requires either"):
            engine.dry_run(DryRunRequest(tenant_id=tid))
    finally:
        app_conn.rollback()
        with (
            psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn,
            mconn.cursor() as mcur,
        ):
            mcur.execute(
                "DELETE FROM graphlode.capacity_allocations WHERE engineer_id = %s;",
                (eng_id,),
            )


def test_pool_owned_dry_run_commit_concurrency_and_hypothesis_zero_gap_residue(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    tid_a = f"tenant_p2a_{uuid.uuid4().hex[:6]}"
    tid_b = f"tenant_p2b_{uuid.uuid4().hex[:6]}"
    eng_id = f"eng_pool_{uuid.uuid4().hex[:6]}"

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(ccur, engineer_id=eng_id, held_clearances=["DISP"])

    pool = ConnectionCheckoutPool(dsn=db_endpoints.app_dsn, min_size=2, max_size=4)
    try:
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as sconn:
            with sconn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid_a, required_clearances=["DISP"])
                agr_a = seed_agreement(cur, tenant_id=tid_a, ruleset_status="SDM_SIGNED_OFF")
                evt_a = seed_work_event(cur, tenant_id=tid_a, agreement_id=agr_a)

                seed_tenant(cur, tenant_id=tid_b, required_clearances=["DISP"])
                agr_b = seed_agreement(cur, tenant_id=tid_b, ruleset_status="SDM_SIGNED_OFF")
                evt_b = seed_work_event(cur, tenant_id=tid_b, agreement_id=agr_b)
            sconn.commit()

        sink = TrajectorySink(runtime_dir=tmp_path)
        engine = SandboxEngine(pool=pool, trajectory_sink=sink)

        # Hypothesis 100-example multi-branch speculative rollbacks leave zero rows & zero seq gaps
        @settings(max_examples=100, suppress_health_check=[HealthCheck.function_scoped_fixture])
        @given(
            src_hrs=st.decimals(min_value=Decimal("0.25"), max_value=Decimal("8.00"), places=2),
            delta=st.decimals(min_value=Decimal("-2.00"), max_value=Decimal("2.00"), places=2),
        )
        def _run_fuzz(src_hrs: Decimal, delta: Decimal) -> None:
            sink_hrs = max(Decimal("0.25"), src_hrs + delta)
            res = engine.dry_run(
                DryRunRequest(
                    tenant_id=tid_a,
                    commit=False,
                    ledger_entries=[
                        LedgerEntrySpec(
                            event_id=evt_a,
                            agreement_id=agr_a,
                            engineer_id=eng_id,
                            bucket="ENGINEER_CAPACITY_SOURCE",
                            credit_hours=src_hrs,
                        ),
                        LedgerEntrySpec(
                            event_id=evt_a,
                            agreement_id=agr_a,
                            engineer_id=eng_id,
                            bucket="COVERED_AYCE_DELIVERY",
                            debit_hours=sink_hrs,
                        ),
                    ],
                )
            )
            if src_hrs == sink_hrs:
                assert res.valid is True
            else:
                assert res.valid is False
                assert res.gl_code == "GL001"

        _run_fuzz()

        # Now commit=True on both tenants concurrently via ConnectionCheckoutPool -> tenant_seq 1, 2
        def _commit_for(tid: str, agr: uuid.UUID, evt: uuid.UUID) -> None:
            res = engine.dry_run(
                DryRunRequest(
                    tenant_id=tid,
                    commit=True,
                    cypher_calls=[
                        CypherCallSpec(
                            query="CREATE (e:WorkEvent {tid: $tid}) RETURN e.tid",
                            params={"tid": tid},
                        )
                    ],
                    ledger_entries=[
                        LedgerEntrySpec(
                            event_id=evt,
                            agreement_id=agr,
                            engineer_id=eng_id,
                            bucket="ENGINEER_CAPACITY_SOURCE",
                            credit_hours=Decimal("1.50"),
                        ),
                        LedgerEntrySpec(
                            event_id=evt,
                            agreement_id=agr,
                            engineer_id=eng_id,
                            bucket="COVERED_AYCE_DELIVERY",
                            debit_hours=Decimal("1.50"),
                        ),
                    ],
                    outbox_notes=[
                        OutboxNoteInput(
                            event_id=evt,
                            agreement_id=agr,
                            idempotency_key=f"commit-{tid}",
                            target_model="helpdesk.ticket",
                            target_record_ref="88",
                            note_body_md="Committed note",
                        )
                    ],
                )
            )
            assert res.valid is True
            assert res.committed is True
            assert len(res.queued_outbox_ids) == 1

        with ThreadPoolExecutor(max_workers=2) as ex:
            f1 = ex.submit(_commit_for, tid_a, agr_a, evt_a)
            f2 = ex.submit(_commit_for, tid_b, agr_b, evt_b)
            f1.result()
            f2.result()

        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as vconn, vconn.cursor() as vc:
            for tid in (tid_a, tid_b):
                set_tenant(vc, tid)
                vc.execute(
                    "SELECT array_agg(tenant_seq ORDER BY tenant_seq) "
                    "FROM graphlode.conservation_ledger;"
                )
                assert vc.fetchone() == ([1, 2],)
                vc.execute("SELECT * FROM graphlode.verify_chain_integrity(%s);", (tid,))
                assert vc.fetchone() == (True, 2, None, None, None)
    finally:
        pool.close()
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            for tid in (tid_a, tid_b):
                ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
        with (
            psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn,
            mconn.cursor() as mcur,
        ):
            mcur.execute(
                "DELETE FROM graphlode.capacity_allocations WHERE engineer_id = %s;",
                (eng_id,),
            )


def test_pinned_connection_dry_run_p95_latency_and_trajectory_rotation_and_purge(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    tid = f"tenant_bench_{uuid.uuid4().hex[:6]}"
    tid_other = f"tenant_keep_{uuid.uuid4().hex[:6]}"
    eng_id = f"eng_b2_{uuid.uuid4().hex[:6]}"

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(ccur, engineer_id=eng_id, held_clearances=["DISP"])

    try:
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as sconn:
            with sconn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid, required_clearances=["DISP"])
                agr_id = seed_agreement(cur, tenant_id=tid, ruleset_status="SDM_SIGNED_OFF")
                evt_id = seed_work_event(cur, tenant_id=tid, agreement_id=agr_id)
            sconn.commit()

        with psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn:
            mconn.execute("VACUUM ANALYZE;")

        # 1. Pinned-connection SAVEPOINT dry-run latency benchmark (without disk I/O in inner loop)
        engine_fast = SandboxEngine(pool=None, trajectory_sink=None)
        req_template = DryRunRequest(
            tenant_id=tid,
            commit=False,
            ledger_entries=[
                LedgerEntrySpec(
                    event_id=evt_id,
                    agreement_id=agr_id,
                    engineer_id=eng_id,
                    bucket="ENGINEER_CAPACITY_SOURCE",
                    credit_hours=Decimal("1.00"),
                ),
                LedgerEntrySpec(
                    event_id=evt_id,
                    agreement_id=agr_id,
                    engineer_id=eng_id,
                    bucket="COVERED_AYCE_DELIVERY",
                    debit_hours=Decimal("1.00"),
                ),
            ],
        )

        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as pinned_conn:
            with pinned_conn.cursor() as pcur:
                set_tenant(pcur, tid)
                pcur.execute("SELECT 1;")  # open outer session tx on pinned connection

            for _ in range(8):
                assert engine_fast.dry_run(req_template, conn=pinned_conn).valid is True

            samples_ms: list[float] = []
            for _ in range(50):
                t0 = time.perf_counter()
                res = engine_fast.dry_run(req_template, conn=pinned_conn)
                samples_ms.append((time.perf_counter() - t0) * 1000.0)
                assert res.valid is True
            pinned_conn.rollback()

        p95_ms = sorted(samples_ms)[int(len(samples_ms) * 0.95)]
        is_node1_untraced = (os.cpu_count() or 2) >= 8 and sys.gettrace() is None
        budget_ms = 1.0 if is_node1_untraced else 10.0
        assert p95_ms < budget_ms, f"SandboxEngine.dry_run p95={p95_ms:.3f}ms >= {budget_ms}ms"

        # 2. TrajectorySink rotation cap (max_bytes_per_file=900, max_rotated_files_per_tenant=3)
        rot_sink = TrajectorySink(
            runtime_dir=tmp_path,
            max_bytes_per_file=900,
            max_rotated_files_per_tenant=3,
        )
        with pytest.raises(TenantContextError):
            rot_sink.read_episode("../escape", "ep_1")

        engine_rot = SandboxEngine(pool=None, trajectory_sink=rot_sink)

        def _append_worker(idx: int) -> None:
            with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as wconn:
                engine_rot.dry_run(
                    DryRunRequest(
                        tenant_id=tid,
                        episode_id="ep_rot",
                        attempt_index=idx,
                        commit=False,
                        ledger_entries=req_template.ledger_entries,
                    ),
                    conn=wconn,
                )

        threads = [threading.Thread(target=_append_worker, args=(i,)) for i in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        t_dir = tmp_path / ".graphlode" / "runtime" / "trajectories" / tid
        files = sorted(t_dir.glob("*.jsonl"))
        assert 1 <= len(files) <= 3
        for fpath in files:
            assert stat.S_IMODE(fpath.stat().st_mode) == 0o600

        # Seed sibling tenant files + spool + skills + staging_archives, then verify purge
        for slug in (tid, tid_other):
            (tmp_path / ".graphlode" / "runtime" / "outbox_spool" / slug).mkdir(
                parents=True, exist_ok=True
            )
            (tmp_path / ".graphlode" / "skills" / slug).mkdir(parents=True, exist_ok=True)
            (tmp_path / ".graphlode" / "runtime" / "trajectories" / slug).mkdir(
                parents=True, exist_ok=True
            )
            stage_dir = tmp_path / ".graphlode" / "runtime" / "staging_archives" / slug
            stage_dir.mkdir(parents=True, exist_ok=True)
            (stage_dir / "pov.zip").write_bytes(b"PK\x05\x06" + (b"\x00" * 18))

        purge_tenant_runtime_artifacts(tmp_path, tid)
        assert not (tmp_path / ".graphlode" / "runtime" / "trajectories" / tid).exists()
        assert not (tmp_path / ".graphlode" / "runtime" / "outbox_spool" / tid).exists()
        assert not (tmp_path / ".graphlode" / "skills" / tid).exists()
        assert not (tmp_path / ".graphlode" / "runtime" / "staging_archives" / tid).exists()
        assert (tmp_path / ".graphlode" / "skills" / tid_other).exists()
        assert (
            tmp_path / ".graphlode" / "runtime" / "staging_archives" / tid_other / "pov.zip"
        ).exists()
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
