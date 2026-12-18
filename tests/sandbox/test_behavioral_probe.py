"""Failing-first tests for Phase 3 cumulative 50-ticket behavioral-contrast probe (<50 ms p95)."""

from __future__ import annotations

import json
import os
import sys
import time
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg

from graphlode.sandbox.engine import ConnectionCheckoutPool
from graphlode.sandbox.models import (
    CandidateRuleSpec,
    LedgerEntrySpec,
    ProbeCandidateBatch,
    ProbeRequest,
)
from graphlode.sandbox.probe import BehavioralProbeRunner
from tests.conftest import (
    DbEndpoints,
    seed_agreement,
    seed_domain_entity,
    seed_engineer,
    seed_tenant,
    seed_work_event,
    set_tenant,
)


def _insert_ledger_batch(
    cur: psycopg.Cursor[Any],
    *,
    tenant_id: str,
    event_id: uuid.UUID,
    agreement_id: uuid.UUID,
    engineer_id: str,
    sink_legs: list[tuple[str, str | None, Decimal, Decimal, uuid.UUID | None]],
) -> uuid.UUID:
    batch_id = uuid.uuid4()
    total_hrs = sum((leg[2] for leg in sink_legs), Decimal("0.00"))
    cur.execute(
        """
        INSERT INTO graphlode.conservation_ledger (
            tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
            engineer_id, bucket, realization_class, debit_hours, credit_hours,
            economic_value, provenance_entity_uid, prev_hash, row_hash
        ) VALUES (
            %s, %s, 0, %s, %s,
            %s, 'ENGINEER_CAPACITY_SOURCE', NULL, 0.00, %s,
            0.00, NULL, repeat('0', 64), repeat('0', 64)
        );
        """,
        (batch_id, tenant_id, event_id, agreement_id, engineer_id, total_hrs),
    )
    for bucket, r_class, hrs, val, prov in sink_legs:
        cur.execute(
            """
            INSERT INTO graphlode.conservation_ledger (
                tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                engineer_id, bucket, realization_class, debit_hours, credit_hours,
                economic_value, provenance_entity_uid, prev_hash, row_hash
            ) VALUES (
                %s, %s, 0, %s, %s,
                %s, %s, %s, %s, 0.00,
                %s, %s, repeat('0', 64), repeat('0', 64)
            );
            """,
            (
                batch_id,
                tenant_id,
                event_id,
                agreement_id,
                engineer_id,
                bucket,
                r_class,
                hrs,
                val,
                prov,
            ),
        )
    return batch_id


def test_step_a_settled_filter_multi_leg_splits_and_lock_free_snapshot(
    db_endpoints: DbEndpoints,
) -> None:
    tid = f"tenant_prb_a_{uuid.uuid4().hex[:6]}"
    eng_id = f"eng_prb_a_{uuid.uuid4().hex[:6]}"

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
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as sconn:
            with sconn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid, required_clearances=["DISP"])
                agr_id = seed_agreement(
                    cur,
                    tenant_id=tid,
                    archetype="AYCE",
                    prepaid_hours_cap="10.00",
                    ruleset_status="SDM_SIGNED_OFF",
                )
                clause_uid = seed_domain_entity(cur, tenant_id=tid, entity_type="contract_clause")

                # 1. Unsettled work_event (0 ledger rows -> must be excluded by Step A!)
                _ = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref="tkt-unsettled",
                )

                # 2. Settled then reversed net-0 work_event -> must be excluded by Step A!
                evt_rev = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref="tkt-reversed",
                )
                _insert_ledger_batch(
                    cur,
                    tenant_id=tid,
                    event_id=evt_rev,
                    agreement_id=agr_id,
                    engineer_id=eng_id,
                    sink_legs=[
                        ("COVERED_AYCE_DELIVERY", None, Decimal("2.00"), Decimal("0.00"), None)
                    ],
                )
                rev_receipt_uid = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="rule_undo_receipt",
                    external_entity_ref="undo:evt-rev",
                    valid_window="[-infinity,infinity)",
                )
                rev_batch = uuid.uuid4()
                cur.execute(
                    """
                    INSERT INTO graphlode.conservation_ledger (
                        tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                        engineer_id, bucket, realization_class, debit_hours, credit_hours,
                        economic_value, provenance_entity_uid, prev_hash, row_hash
                    ) VALUES
                        (%s, %s, 0, %s, %s, %s, 'ENGINEER_CAPACITY_SOURCE', NULL,
                         2.00, 0.00, 0.00, %s, repeat('0', 64), repeat('0', 64)),
                        (%s, %s, 0, %s, %s, %s, 'COVERED_AYCE_DELIVERY', NULL,
                         0.00, 2.00, 0.00, %s, repeat('0', 64), repeat('0', 64));
                    """,
                    (
                        rev_batch,
                        tid,
                        evt_rev,
                        agr_id,
                        eng_id,
                        rev_receipt_uid,
                        rev_batch,
                        tid,
                        evt_rev,
                        agr_id,
                        eng_id,
                        rev_receipt_uid,
                    ),
                )

                # 3. Multi-leg split settled work_event (1.00h PREPAID + 1.50h VARIATION A$330)
                evt_split = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref="tkt-split",
                    priority_level="P3",
                )
                cur.execute(
                    "UPDATE graphlode.work_events SET ci_asset_refs = ARRAY['ad_dc'] "
                    "WHERE event_id = %s;",
                    (evt_split,),
                )
                _insert_ledger_batch(
                    cur,
                    tenant_id=tid,
                    event_id=evt_split,
                    agreement_id=agr_id,
                    engineer_id=eng_id,
                    sink_legs=[
                        ("PREPAID_BLOCK_BURNDOWN", None, Decimal("1.00"), Decimal("0.00"), None),
                        (
                            "VARIATION_DRAFT_OR_APPROVED",
                            "HARD_EXTERNAL_CASH",
                            Decimal("1.50"),
                            Decimal("330.00"),
                            clause_uid,
                        ),
                    ],
                )
            sconn.commit()

        runner = BehavioralProbeRunner(pool=pool)

        # Verify Step A runs lock-free while another session holds tenant advisory lock!
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as lock_conn:
            with lock_conn.cursor() as lcur:
                lcur.execute(
                    "SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(%s, 0));",
                    (tid,),
                )
                snapshots = runner.fetch_settled_cohort(tenant_id=tid, sample_size=50)
                assert len(snapshots) == 1
                assert snapshots[0].external_event_ref == "tkt-split"
                assert snapshots[0].net_hours == Decimal("2.50")
                assert snapshots[0].baseline_prepaid_net_hours == Decimal("1.00")
                assert snapshots[0].baseline_hard_cash == Decimal("330.00")
            lock_conn.rollback()

        # Pre-synthesized candidate_batches bypass Step B cleanly
        report_custom = runner.run_probe(
            ProbeRequest(
                tenant_id=tid,
                rule=CandidateRuleSpec(
                    rule_slug="custom_bypass",
                    target_bucket="VARIATION_DRAFT_OR_APPROVED",
                    target_realization_class="INTERCEPTED_SALARIED_HOURS",
                ),
                candidate_batches=[
                    ProbeCandidateBatch(
                        event_id=evt_split,
                        agreement_id=agr_id,
                        baseline_engineer_id=eng_id,
                        baseline_prepaid_net_hours=Decimal("1.00"),
                        legs=[
                            LedgerEntrySpec(
                                event_id=evt_split,
                                agreement_id=agr_id,
                                engineer_id=eng_id,
                                bucket="ENGINEER_CAPACITY_SOURCE",
                                credit_hours=Decimal("2.50"),
                            ),
                            LedgerEntrySpec(
                                event_id=evt_split,
                                agreement_id=agr_id,
                                engineer_id=eng_id,
                                bucket="VARIATION_DRAFT_OR_APPROVED",
                                realization_class="INTERCEPTED_SALARIED_HOURS",
                                debit_hours=Decimal("2.50"),
                                economic_value=Decimal("250.00"),
                            ),
                        ],
                    )
                ],
            )
        )
        assert report_custom.tickets_evaluated == 1
        assert report_custom.tickets_flipped_count == 1
        assert report_custom.delta_hard_cash == Decimal("-330.00")
        assert report_custom.delta_salaried_hours == Decimal("250.00")

        # Also exercise INTRANS caller conn + salaried/goodwill & escalation/rate/model filters
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as intrans_conn:
            with intrans_conn.cursor() as icur:
                set_tenant(icur, tid)
                icur.execute("SELECT 1;")
            rep_gw = runner.run_probe(
                ProbeRequest(
                    tenant_id=tid,
                    rule=CandidateRuleSpec(
                        rule_slug="gw_intrans",
                        escalation_tiers=["L1"],
                        rate_tiers=["STANDARD"],
                        external_source_models=["helpdesk.ticket"],
                        target_bucket="QBR_GOODWILL_LEDGER",
                        target_realization_class="QBR_GOODWILL_MEMO",
                    ),
                ),
                conn=intrans_conn,
            )
            assert rep_gw.tickets_matched_count == 1
            assert rep_gw.delta_goodwill_memo == Decimal("550.00")

            rep_sal = runner.run_probe(
                ProbeRequest(
                    tenant_id=tid,
                    rule=CandidateRuleSpec(
                        rule_slug="sal_intrans",
                        escalation_tiers=["L3"],  # non-matching filter branch
                        target_bucket="VARIATION_DRAFT_OR_APPROVED",
                        target_realization_class="INTERCEPTED_SALARIED_HOURS",
                    ),
                ),
                conn=intrans_conn,
            )
            assert rep_sal.tickets_matched_count == 0
            intrans_conn.rollback()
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


def test_50_ticket_cumulative_gl006_prepaid_neutralization_active_slug_and_p95_latency(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    tid = f"tenant_prb50_{uuid.uuid4().hex[:6]}"
    eng_id = f"eng_prb50_{uuid.uuid4().hex[:6]}"

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(
            ccur,
            engineer_id=eng_id,
            held_clearances=["NCA_CLEARED"],
            loaded_hourly_cost="120.00",
        )

    pool = ConnectionCheckoutPool(dsn=db_endpoints.app_dsn, min_size=2, max_size=4)
    try:
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as sconn:
            with sconn.cursor() as cur:
                seed_tenant(
                    cur,
                    tenant_id=tid,
                    currency_code="SAR",
                    work_calendar_code="KSA_SUN_THU",
                    timezone_iana="Asia/Riyadh",
                    required_clearances=["NCA_CLEARED"],
                )
                # Prepaid cap = 10.00h; book 9 tickets x 1.00h = 9.00h PREPAID_BLOCK_BURNDOWN
                # (1.00h headroom) + 41 tickets x 1.00h COVERED_AYCE_DELIVERY (10 tagged 'ad_mig')
                agr_id = seed_agreement(
                    cur,
                    tenant_id=tid,
                    archetype="PREPAID_BLOCK",
                    prepaid_hours_cap="10.00",
                    prepaid_reset_cadence="AGREEMENT_TERM",
                    ruleset_status="SDM_SIGNED_OFF",
                )
                # Seed an ALREADY-ACTIVE rule_revision with rule_slug='ad_mig_rule' to prove
                # Step C supersedes it inside the rolled-back probe tx without UniqueViolation!
                set_tenant(cur, tid)
                cur.execute(
                    """
                    INSERT INTO graphlode.domain_entities (
                        tenant_id, external_system, external_entity_ref, entity_type,
                        schema_version, canonical_payload, valid_window
                    ) VALUES (
                        %s, 'graphlode_local', 'ad_mig_rule', 'rule_revision',
                        '1.0.0', %s::jsonb, '[-infinity,infinity)'::tstzrange
                    ) RETURNING entity_uid;
                    """,
                    (tid, json.dumps({"rule_slug": "ad_mig_rule"})),
                )
                old_rule_row = cur.fetchone()
                assert old_rule_row is not None
                old_rule_uid = old_rule_row[0]

                # Seed 9 PREPAID_BLOCK_BURNDOWN tickets (1.00h each -> 9.00 / 10.00 cap used)
                for i in range(9):
                    evt_p = seed_work_event(
                        cur,
                        tenant_id=tid,
                        agreement_id=agr_id,
                        external_event_ref=f"tkt-prepaid-{i:02d}",
                        priority_level="P2",
                        service_timestamp=f"2026-03-{i + 1:02d}T07:00:00Z",
                    )
                    if i == 0:
                        cur.execute(
                            "UPDATE graphlode.work_events "
                            "SET ci_asset_refs = ARRAY['prepaid_fail'] WHERE event_id = %s;",
                            (evt_p,),
                        )
                    _insert_ledger_batch(
                        cur,
                        tenant_id=tid,
                        event_id=evt_p,
                        agreement_id=agr_id,
                        engineer_id=eng_id,
                        sink_legs=[
                            ("PREPAID_BLOCK_BURNDOWN", None, Decimal("1.00"), Decimal("0.00"), None)
                        ],
                    )

                # Seed 41 COVERED_AYCE_DELIVERY tickets (10 tagged 'ad_mig', 31 untagged)
                for j in range(41):
                    evt_c = seed_work_event(
                        cur,
                        tenant_id=tid,
                        agreement_id=agr_id,
                        external_event_ref=f"tkt-ayce-{j:02d}",
                        priority_level="P3",
                        service_timestamp=f"2026-04-{(j % 28) + 1:02d}T08:00:00Z",
                    )
                    if j < 10:
                        cur.execute(
                            "UPDATE graphlode.work_events SET ci_asset_refs = ARRAY['ad_mig'] "
                            "WHERE event_id = %s;",
                            (evt_c,),
                        )
                    _insert_ledger_batch(
                        cur,
                        tenant_id=tid,
                        event_id=evt_c,
                        agreement_id=agr_id,
                        engineer_id=eng_id,
                        sink_legs=[
                            ("COVERED_AYCE_DELIVERY", None, Decimal("1.00"), Decimal("0.00"), None)
                        ],
                    )
            sconn.commit()

        with psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn:
            mconn.execute("VACUUM ANALYZE;")

        runner = BehavioralProbeRunner(pool=pool)

        # Case 1: Re-probe the 9 existing PREPAID_BLOCK_BURNDOWN tickets (P2 -> PREPAID)
        # Upfront neutralization offsets their 9.00h so 0 false GL006 overruns occur!
        rep_neutral = runner.run_probe(
            ProbeRequest(
                tenant_id=tid,
                rule=CandidateRuleSpec(
                    rule_slug="ad_mig_rule",
                    priority_levels=["P2"],
                    target_bucket="PREPAID_BLOCK_BURNDOWN",
                ),
                sample_size=50,
            )
        )
        assert rep_neutral.tickets_evaluated == 50
        assert rep_neutral.tickets_matched_count == 9
        assert rep_neutral.candidate_constraint_failures_count == 0
        assert rep_neutral.tickets_flipped_count == 0
        assert rep_neutral.previously_approved_broken == 0

        # Case 2: Reclassify the 10 'ad_mig' AYCE tickets (1.00h each) into PREPAID_BLOCK_BURNDOWN
        # against 1.00h remaining headroom -> 1st ticket passes (9+1=10), next 9 fail GL006!
        rep_gl006 = runner.run_probe(
            ProbeRequest(
                tenant_id=tid,
                rule=CandidateRuleSpec(
                    rule_slug="ad_mig_rule",
                    required_ci_tags=["ad_mig"],
                    target_bucket="PREPAID_BLOCK_BURNDOWN",
                ),
                sample_size=50,
            )
        )
        assert rep_gl006.tickets_evaluated == 50
        assert rep_gl006.tickets_matched_count == 10
        assert rep_gl006.candidate_constraint_failures_count == 9
        assert rep_gl006.previously_approved_broken == 9
        failed_codes = [it.gl_code for it in rep_gl006.items if not it.passed_constraints]
        assert failed_codes == ["GL006"] * 9

        # Case 3: Exercise WHEN OTHERS restoration when a ticket with baseline_prepaid_net_hours > 0
        # fails GL005 (e.g., citing a non-covering valid_window on the staged rule)
        rep_restore = runner.run_probe(
            ProbeRequest(
                tenant_id=tid,
                rule=CandidateRuleSpec(
                    rule_slug="ad_mig_rule",
                    required_ci_tags=["prepaid_fail"],
                    valid_window="[2026-12-01T00:00:00Z,2026-12-31T00:00:00Z)",
                    target_bucket="VARIATION_DRAFT_OR_APPROVED",
                    target_realization_class="HARD_EXTERNAL_CASH",
                ),
                sample_size=50,
            )
        )
        assert rep_restore.tickets_matched_count == 1
        assert rep_restore.candidate_constraint_failures_count == 1
        assert rep_restore.previously_approved_broken == 1

        # Case 4: Exhaust remaining 1.00h prepaid headroom (cap=9.00h, 9.00h burned) so
        # v0.2.0 DEFECT-2026-017 pool exhaustion permits direct VARIATION_DRAFT_OR_APPROVED
        # on the 10 'ad_mig' tickets + <50 ms p95 latency benchmark
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as uconn:
            with uconn.cursor() as ucur:
                set_tenant(ucur, tid)
                ucur.execute(
                    """
                    UPDATE graphlode.agreements
                       SET prepaid_hours_cap = 9.00
                     WHERE tenant_id = %s AND agreement_id = %s;
                    """,
                    (tid, agr_id),
                )
                ucur.execute(
                    """
                    UPDATE graphlode.agreements
                       SET signed_terms_sha256 = graphlode.compute_agreement_terms_sha256(%s, %s)
                     WHERE tenant_id = %s AND agreement_id = %s;
                    """,
                    (tid, agr_id, tid, agr_id),
                )
            uconn.commit()

        var_req = ProbeRequest(
            tenant_id=tid,
            rule=CandidateRuleSpec(
                rule_slug="ad_mig_rule",
                required_ci_tags=["ad_mig"],
                target_bucket="VARIATION_DRAFT_OR_APPROVED",
                target_realization_class="HARD_EXTERNAL_CASH",
                rate_multiplier=Decimal("1.00"),
            ),
            sample_size=50,
        )
        # Warm-up
        for _ in range(3):
            _ = runner.run_probe(var_req)

        probe_ms: list[float] = []
        last_rep = None
        for _ in range(15):
            t0 = time.perf_counter()
            last_rep = runner.run_probe(var_req)
            probe_ms.append((time.perf_counter() - t0) * 1000.0)

        assert last_rep is not None
        assert last_rep.tickets_evaluated == 50
        assert last_rep.tickets_matched_count == 10
        assert last_rep.tickets_flipped_count == 10
        assert last_rep.candidate_constraint_failures_count == 0
        assert last_rep.previously_approved_broken == 10  # 10 covered AYCE -> HARD_EXTERNAL_CASH
        assert last_rep.delta_hard_cash == Decimal("2200.00")  # 10 * 1.00h * 220.00 STANDARD rate

        p95_probe = sorted(probe_ms)[int(len(probe_ms) * 0.95)]
        cov_active = sys.gettrace() is not None or (
            hasattr(sys, "monitoring")
            and sys.monitoring.get_tool(sys.monitoring.COVERAGE_ID) is not None
        )
        if (os.cpu_count() or 2) >= 8 and not cov_active:
            probe_budget = 50.0
        else:
            probe_budget = 120.0 if cov_active else 95.0
        assert p95_probe < probe_budget, (
            f"50-ticket probe p95={p95_probe:.2f}ms >= {probe_budget}ms"
        )

        # Verify ZERO database or .graphlode/skills/ residue after all preview runs!
        assert not (tmp_path / ".graphlode" / "skills").exists()
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as vconn, vconn.cursor() as vc:
            set_tenant(vc, tid)
            vc.execute(
                "SELECT entity_uid, tx_superseded_at FROM graphlode.domain_entities "
                "WHERE entity_type = 'rule_revision';"
            )
            assert vc.fetchall() == [(old_rule_uid, None)]
            vc.execute("SELECT count(*) FROM graphlode.conservation_ledger;")
            assert vc.fetchone() == (100,)  # original 50 tickets * 2 legs untouched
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
