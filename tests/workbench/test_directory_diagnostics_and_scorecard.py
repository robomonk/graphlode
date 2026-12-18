"""Phase 1 TDD tests: 0009 tenant directory, sparse diagnostics, and ScorecardService."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import psycopg
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from graphlode.adapters.ingestion import IngestionCoordinator
from graphlode.adapters.models import (
    CanonicalAgreement,
    CanonicalIngestionBundle,
    CanonicalTenant,
    IngestionDiagnostic,
)
from graphlode.db.errors import TenantContextError
from graphlode.sandbox.engine import ConnectionCheckoutPool, SandboxEngine
from graphlode.sandbox.models import (
    CandidateRuleSpec,
    DryRunRequest,
    LedgerEntrySpec,
    OutboxNoteInput,
    RulePromoteRequest,
    UndoRequest,
)
from graphlode.sandbox.skill_store import SkillProjectionStore
from graphlode.sandbox.trajectory import TrajectorySink
from graphlode.sandbox.undo import RuleUndoOrchestrator
from graphlode.workbench import (
    DualColumnScorecardResponse,
    ScorecardQuery,
    ScorecardService,
)
from tests.conftest import (
    DbEndpoints,
    seed_agreement,
    seed_domain_entity,
    seed_engineer,
    seed_tenant,
    seed_work_event,
    set_tenant,
)


def _insert_two_leg_batch(
    cur: psycopg.Cursor[Any],
    *,
    tenant_id: str,
    event_id: uuid.UUID,
    agreement_id: uuid.UUID,
    engineer_id: str,
    sink_bucket: str,
    realization_class: str | None,
    hours: Decimal,
    economic_value: Decimal,
    provenance_entity_uid: uuid.UUID | None = None,
    recorded_at_iso: str | None = None,
) -> uuid.UUID:
    batch_id = uuid.uuid4()
    ts_expr = "%s::timestamptz" if recorded_at_iso is not None else "now()"
    params_base: list[Any] = [
        batch_id,
        tenant_id,
        event_id,
        agreement_id,
        engineer_id,
        hours,
    ]
    if recorded_at_iso is not None:
        params_base.append(recorded_at_iso)
    params_sink: list[Any] = [
        batch_id,
        tenant_id,
        event_id,
        agreement_id,
        engineer_id,
        sink_bucket,
        realization_class,
        hours,
        economic_value,
        provenance_entity_uid,
    ]
    if recorded_at_iso is not None:
        params_sink.append(recorded_at_iso)

    cur.execute(
        f"""
        INSERT INTO graphlode.conservation_ledger (
            tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
            engineer_id, bucket, realization_class, debit_hours, credit_hours,
            economic_value, provenance_entity_uid, recorded_at, prev_hash, row_hash
        ) VALUES
            (%s, %s, 0, %s, %s, %s, 'ENGINEER_CAPACITY_SOURCE', NULL,
             0.00, %s::numeric, 0.00, NULL, {ts_expr}, repeat('0', 64), repeat('0', 64)),
            (%s, %s, 0, %s, %s, %s, %s, %s,
             %s::numeric, 0.00, %s::numeric, %s, {ts_expr}, repeat('0', 64), repeat('0', 64));
        """,
        tuple(params_base + params_sink),
    )
    cur.execute("SET CONSTRAINTS ALL IMMEDIATE;")
    cur.execute("SET CONSTRAINTS ALL DEFERRED;")
    return batch_id


def test_0009_table_counts_directory_acls_guc_restore_and_rls_non_bypass(
    db_endpoints: DbEndpoints,
    migrator_conn: psycopg.Connection[Any],
) -> None:
    with migrator_conn.cursor() as mcur:
        mcur.execute(
            """
            SELECT table_name
              FROM information_schema.tables
             WHERE table_schema = 'graphlode'
               AND table_type = 'BASE TABLE'
             ORDER BY table_name;
            """
        )
        gl_tables = [r[0] for r in mcur.fetchall()]
        assert gl_tables == [
            "agreements",
            "capacity_allocations",
            "conservation_ledger",
            "domain_entities",
            "schema_migrations",
            "tenant_sop_predicates",
            "tenants",
            "work_events",
        ]

        mcur.execute(
            """
            SELECT table_name
              FROM information_schema.tables
             WHERE table_schema = 'graphlode_ops'
               AND table_type = 'BASE TABLE'
             ORDER BY table_name;
            """
        )
        ops_tables = [r[0] for r in mcur.fetchall()]
        assert ops_tables == [
            "chain_checkpoints",
            "outbox_queue",
            "schema_functions",
            "sync_cursors",
            "triage_queue",
            "wb_revoked_sessions",
            "wb_session_watermark",
        ]

    suffix = uuid.uuid4().hex[:6]
    tid_a = f"wb_dir_a_{suffix}"
    tid_b = f"wb_dir_b_{suffix}"

    with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
        try:
            with conn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid_a, currency_code="AUD")
                agr_a = seed_agreement(
                    cur,
                    tenant_id=tid_a,
                    ruleset_status="DRAFT_UNVERIFIED",
                )
                ev_a = seed_work_event(cur, tenant_id=tid_a, agreement_id=agr_a)
                cur.execute(
                    """
                    INSERT INTO graphlode_ops.triage_queue (
                        tenant_id, queue_kind, status, idempotency_key,
                        event_id, agreement_id, proposed_payload
                    ) VALUES (
                        %s, 'EGM_CHECK_REQUIRED', 'OPEN', 'k1',
                        %s, %s, '{"reason_code": "GL002"}'::jsonb
                    );
                    """,
                    (tid_a, ev_a, agr_a),
                )
                cur.execute(
                    """
                    INSERT INTO graphlode_ops.outbox_queue (
                        tenant_id, event_id, agreement_id, idempotency_key,
                        target_system, target_model, target_record_ref,
                        subtype_xmlid, is_internal, recipient_partner_ids, note_body_md
                    ) VALUES (
                        %s, %s, %s, 'obx-k1',
                        'odoo_ext', 'helpdesk.ticket', 'tkt-1',
                        'mail.mt_note', TRUE, '{}'::bigint[], 'Internal draft'
                    );
                    """,
                    (tid_a, ev_a, agr_a),
                )
                cur.execute(
                    """
                    INSERT INTO graphlode.domain_entities (
                        tenant_id, external_system, external_entity_ref, entity_type,
                        schema_version, canonical_payload, valid_window
                    ) VALUES (
                        %s, 'graphlode_local', 'latest_ingest', 'ingestion_diagnostic_report',
                        '1.0.0', %s::jsonb, '[-infinity,infinity)'::tstzrange
                    );
                    """,
                    (
                        tid_a,
                        json.dumps(
                            {
                                "diagnostics": [
                                    {"code": "unreadable_scanned_pdf", "message": "scan 1"},
                                    {"code": "unlinked_work_event", "message": "orphan 2"},
                                ]
                            }
                        ),
                    ),
                )

                seed_tenant(
                    cur,
                    tenant_id=tid_b,
                    currency_code="AED",
                    work_calendar_code="UAE_MON_FRI_FRI_PRAYER",
                    timezone_iana="Asia/Dubai",
                    external_system="archive_bundle",
                )
                seed_agreement(cur, tenant_id=tid_b, ruleset_status="SDM_SIGNED_OFF")

                # Unset tenant_id and confirm FORCE RLS blocks direct table access even if
                # graphlode_app manually sets graphlode.directory_lookup = '1'
                cur.execute("SELECT pg_catalog.set_config('graphlode.tenant_id', '', true);")
                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.directory_lookup', '1', true);"
                )
                cur.execute("SELECT count(*) FROM graphlode.tenants;")
                assert cur.fetchone() == (0,)

                # Bind a specific caller GUC and verify list_tenant_directory() restores it
                set_tenant(cur, tid_a)
                cur.execute(
                    """
                    SELECT tenant_id, external_system, currency_code,
                           unsigned_agreements_count, open_triage_count,
                           pending_outbox_count, active_diagnostics_count
                      FROM graphlode_ops.list_tenant_directory()
                     WHERE tenant_id IN (%s, %s)
                     ORDER BY tenant_id ASC;
                    """,
                    (tid_a, tid_b),
                )
                dir_rows = cur.fetchall()
                assert dir_rows == [
                    (tid_a, "odoo_ext", "AUD", 1, 1, 1, 2),
                    (tid_b, "archive_bundle", "AED", 0, 0, 0, 0),
                ]

                cur.execute("SELECT pg_catalog.current_setting('graphlode.tenant_id', true);")
                assert cur.fetchone() == (tid_a,)
        finally:
            conn.rollback()

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=False) as cconn,
        cconn.cursor() as ccur,
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            ccur.execute("SELECT * FROM graphlode_ops.list_tenant_directory();")
        cconn.rollback()


def test_sparse_diagnostics_lifecycle_merge_replace_and_age_bijection(
    db_endpoints: DbEndpoints,
) -> None:
    suffix = uuid.uuid4().hex[:6]
    tid_clean = f"wb_diag_cln_{suffix}"
    tid_arc = f"wb_diag_arc_{suffix}"
    tid_odoo = f"wb_diag_odo_{suffix}"

    pool = ConnectionCheckoutPool(db_endpoints.app_dsn, min_size=1, max_size=2)
    try:
        coord = IngestionCoordinator(pool, control_dsn=db_endpoints.control_dsn)

        # 1. Clean tenant ingestion inserts 0 ingestion_diagnostic_report rows
        coord.ingest_bundle(
            CanonicalIngestionBundle(
                external_system="archive_bundle",
                tenants=[
                    CanonicalTenant(
                        tenant_id=tid_clean,
                        external_system="archive_bundle",
                        external_tenant_ref="p1",
                        commercial_partner_id="p1",
                        currency_code="AUD",
                        work_calendar_code="ANZ_MON_FRI",
                        timezone_iana="Australia/Sydney",
                    )
                ],
                diagnostics=[],
            ),
            sync_engineers=False,
        )
        assert coord.load_active_diagnostics(tid_clean) == []
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn, conn.cursor() as cur:
            set_tenant(cur, tid_clean)
            cur.execute(
                """
                SELECT count(*) FROM graphlode.domain_entities
                 WHERE entity_type = 'ingestion_diagnostic_report';
                """
            )
            assert cur.fetchone() == (0,)
            conn.rollback()

        # 2. Archive tenant with diagnostics -> diagnostic-only update -> clean archive supersede
        coord.ingest_bundle(
            CanonicalIngestionBundle(
                external_system="archive_bundle",
                tenants=[
                    CanonicalTenant(
                        tenant_id=tid_arc,
                        external_system="archive_bundle",
                        external_tenant_ref="p2",
                        commercial_partner_id="p2",
                        currency_code="AUD",
                        work_calendar_code="ANZ_MON_FRI",
                        timezone_iana="Australia/Sydney",
                    )
                ],
            ),
            sync_engineers=False,
        )
        # Diagnostic-only bundle (no tenants/agreements/clauses/events) still persists on tid_arc
        coord.ingest_bundle(
            CanonicalIngestionBundle(
                external_system="archive_bundle",
                diagnostics=[
                    IngestionDiagnostic(
                        code="unreadable_scanned_pdf",
                        message="Appendix B scanned image",
                        tenant_id=tid_arc,
                        attachment_ref="att-pdf-1",
                    ),
                    IngestionDiagnostic(
                        code="unlinked_work_event",
                        message="Orphan ticket 99",
                        tenant_id=tid_arc,
                        external_record_ref="tkt-99",
                    ),
                ],
            ),
            sync_engineers=False,
        )
        active_arc = coord.load_active_diagnostics(tid_arc)
        assert [d.code for d in active_arc] == ["unreadable_scanned_pdf", "unlinked_work_event"]

        # persist_diagnostics=False leaves active diagnostics untouched
        coord.ingest_bundle(
            CanonicalIngestionBundle(
                external_system="archive_bundle",
                agreements=[
                    CanonicalAgreement(
                        tenant_id=tid_arc,
                        external_system="archive_bundle",
                        external_agreement_ref="SO-ARC-1",
                        archetype="AYCE",
                        valid_from=datetime(2026, 1, 1, tzinfo=UTC),
                        valid_to=None,
                        monthly_mrr=Decimal("5000.00"),
                        target_ehr_floor=Decimal("150.00"),
                        rate_card_matrix={"STANDARD": Decimal("200.00")},
                    )
                ],
                diagnostics=[],
            ),
            sync_engineers=False,
            persist_diagnostics=False,
        )
        assert len(coord.load_active_diagnostics(tid_arc)) == 2

        # Selective clear_tenant_diagnostics preserves unlinked_work_event and AGE vertex bijection
        cleared = coord.clear_tenant_diagnostics(
            tid_arc,
            attachment_ref="att-pdf-1",
            codes=["unreadable_scanned_pdf"],
        )
        assert cleared == 1
        rem_arc = coord.load_active_diagnostics(tid_arc)
        assert [d.code for d in rem_arc] == ["unlinked_work_event"]

        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn, conn.cursor() as cur:
            set_tenant(cur, tid_arc)
            cur.execute(
                """
                SELECT entity_uid, age_element_id
                  FROM graphlode.domain_entities
                 WHERE entity_type = 'ingestion_diagnostic_report';
                """
            )
            rows = cur.fetchall()
            assert len(rows) == 2
            # v0.2.1 (C-M08 / TRIZ-05): unqueried leaf `ingestion_diagnostic_report` skips AGE
            for e_uid, age_id in rows:
                assert age_id is None
                cur.execute(
                    """
                    SELECT * FROM graphlode.exec_cypher(
                        'MATCH (n:DomainEntity {entity_uid: $uid}) RETURN count(n)',
                        %s::ag_catalog.agtype
                    );
                    """,
                    (json.dumps({"uid": str(e_uid)}),),
                )
                cnt = cur.fetchone()
                assert cnt is not None and int(str(cnt[0])) == 0
            conn.rollback()

        # Zero-diagnostic archive_bundle re-sync supersedes the active diagnostic report
        coord.ingest_bundle(
            CanonicalIngestionBundle(
                external_system="archive_bundle",
                tenants=[
                    CanonicalTenant(
                        tenant_id=tid_arc,
                        external_system="archive_bundle",
                        external_tenant_ref="p2",
                        commercial_partner_id="p2",
                        currency_code="AUD",
                        work_calendar_code="ANZ_MON_FRI",
                        timezone_iana="Australia/Sydney",
                    )
                ],
                diagnostics=[],
            ),
            sync_engineers=False,
        )
        assert coord.load_active_diagnostics(tid_arc) == []

        # 3. Incremental odoo_ext delta poll merges & deduplicates instead of wiping prior warnings
        coord.ingest_bundle(
            CanonicalIngestionBundle(
                external_system="odoo_ext",
                tenants=[
                    CanonicalTenant(
                        tenant_id=tid_odoo,
                        external_system="odoo_ext",
                        external_tenant_ref="p3",
                        commercial_partner_id="p3",
                        currency_code="AUD",
                        work_calendar_code="ANZ_MON_FRI",
                        timezone_iana="Australia/Sydney",
                    )
                ],
                diagnostics=[
                    IngestionDiagnostic(
                        code="unreadable_scanned_pdf",
                        message="MSA scan",
                        tenant_id=tid_odoo,
                        attachment_ref="msa.pdf",
                    )
                ],
            ),
            sync_engineers=False,
        )
        # Subsequent empty delta poll keeps unresolved warning alive
        coord.ingest_bundle(
            CanonicalIngestionBundle(
                external_system="odoo_ext",
                agreements=[
                    CanonicalAgreement(
                        tenant_id=tid_odoo,
                        external_system="odoo_ext",
                        external_agreement_ref="SO-ODOO-1",
                        archetype="AYCE",
                        valid_from=datetime(2026, 1, 1, tzinfo=UTC),
                        valid_to=None,
                        monthly_mrr=Decimal("6000.00"),
                        target_ehr_floor=Decimal("160.00"),
                        rate_card_matrix={"STANDARD": Decimal("210.00")},
                    )
                ],
                diagnostics=[],
            ),
            sync_engineers=False,
        )
        assert [d.code for d in coord.load_active_diagnostics(tid_odoo)] == [
            "unreadable_scanned_pdf"
        ]
    finally:
        with (
            psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn,
            mconn.cursor() as mcur,
        ):
            for t in (tid_clean, tid_arc, tid_odoo):
                mcur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (t,))
        pool.close()


def test_scorecard_cuj4_undo_netting_infinity_bounds_whole_month_default_and_qbr_packs(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    suffix = uuid.uuid4().hex[:6]
    tid = f"wb_sc_{suffix}"
    eng_id = f"eng_wb_sc_{suffix}"

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(
            ccur,
            engineer_id=eng_id,
            allowed_tenant_ids=[tid],
            loaded_hourly_cost="110.00",
        )

    pool = ConnectionCheckoutPool(db_endpoints.app_dsn, min_size=1, max_size=2)
    try:
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
            with conn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid, currency_code="AUD")
                # Open-ended '[...,infinity)' agreement to verify zero psycopg.DataError
                agr_ayce = seed_agreement(
                    cur,
                    tenant_id=tid,
                    external_agreement_ref="SO-AU-AYCE",
                    archetype="AYCE",
                    valid_window="[2026-01-01T00:00:00Z,infinity)",
                    monthly_mrr="18000.00",
                    target_ehr_floor="180.00",
                    ruleset_status="SDM_SIGNED_OFF",
                )
                agr_block = seed_agreement(
                    cur,
                    tenant_id=tid,
                    external_agreement_ref="SO-AU-BLK",
                    archetype="PREPAID_BLOCK",
                    valid_window="[2026-01-01T00:00:00Z,infinity)",
                    monthly_mrr="0.00",
                    target_ehr_floor="150.00",
                    prepaid_hours_cap="50.00",
                    prepaid_reset_cadence="AGREEMENT_TERM",
                    ruleset_status="SDM_SIGNED_OFF",
                )

                clause_uid = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="contract_clause",
                    external_entity_ref="SO-AU-AYCE:clause:4.2",
                    valid_window="[-infinity,infinity)",
                )
                cur.execute(
                    """
                    UPDATE graphlode.domain_entities
                       SET canonical_payload = %s::jsonb
                     WHERE tenant_id = %s AND entity_uid = %s;
                    """,
                    (
                        json.dumps(
                            {
                                "clause_code": "4.2",
                                "clause_category": "scope_exclusion",
                                "sanitized_text": "Active Directory forest migrations excluded.",
                            }
                        ),
                        tid,
                        clause_uid,
                    ),
                )
                waiver_uid = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="waiver",
                    external_entity_ref="msg:waiver-9",
                    valid_window="[2026-06-01T00:00:00Z,2026-07-01T00:00:00Z)",
                )
                cur.execute(
                    """
                    UPDATE graphlode.domain_entities
                       SET canonical_payload = %s::jsonb
                     WHERE tenant_id = %s AND entity_uid = %s;
                    """,
                    (
                        json.dumps(
                            {
                                "author_is_internal_staff": True,
                                "sanitized_text": "AM approved goodwill waiver <script>x</script>",
                            }
                        ),
                        tid,
                        waiver_uid,
                    ),
                )

                # Historical May prepaid burndown (10h) before June QBR window
                ev_may_blk = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_block,
                    external_event_ref="TKT-MAY-BLK",
                    service_timestamp="2026-05-15T04:00:00Z",
                )
                _insert_two_leg_batch(
                    cur,
                    tenant_id=tid,
                    event_id=ev_may_blk,
                    agreement_id=agr_block,
                    engineer_id=eng_id,
                    sink_bucket="PREPAID_BLOCK_BURNDOWN",
                    realization_class=None,
                    hours=Decimal("10.00"),
                    economic_value=Decimal("0.00"),
                )

                # June prepaid burndown (5h) inside June QBR window
                ev_jun_blk = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_block,
                    external_event_ref="TKT-JUN-BLK",
                    service_timestamp="2026-06-10T04:00:00Z",
                )
                _insert_two_leg_batch(
                    cur,
                    tenant_id=tid,
                    event_id=ev_jun_blk,
                    agreement_id=agr_block,
                    engineer_id=eng_id,
                    sink_bucket="PREPAID_BLOCK_BURNDOWN",
                    realization_class=None,
                    hours=Decimal("5.00"),
                    economic_value=Decimal("0.00"),
                )

                # CUJ 4 fixtures in June [2026-06-01, 2026-07-01):
                ev_cash = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_ayce,
                    external_event_ref="TKT-JUN-CASH",
                    service_timestamp="2026-06-12T02:00:00Z",
                )
                ev_undo = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_ayce,
                    external_event_ref="TKT-JUN-UNDO",
                    service_timestamp="2026-06-20T03:00:00Z",
                )
                ev_sal = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_ayce,
                    external_event_ref="TKT-JUN-SAL",
                    service_timestamp="2026-06-15T05:00:00Z",
                )
                ev_gw = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_ayce,
                    external_event_ref="TKT-JUN-GW",
                    service_timestamp="2026-06-18T06:00:00Z",
                )
                ev_ayce = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_ayce,
                    external_event_ref="TKT-JUN-AYCE",
                    service_timestamp="2026-06-22T01:00:00Z",
                )

                _insert_two_leg_batch(
                    cur,
                    tenant_id=tid,
                    event_id=ev_sal,
                    agreement_id=agr_ayce,
                    engineer_id=eng_id,
                    sink_bucket="VARIATION_DRAFT_OR_APPROVED",
                    realization_class="INTERCEPTED_SALARIED_HOURS",
                    hours=Decimal("60.00"),
                    economic_value=Decimal("6600.00"),
                    provenance_entity_uid=clause_uid,
                )
                _insert_two_leg_batch(
                    cur,
                    tenant_id=tid,
                    event_id=ev_gw,
                    agreement_id=agr_ayce,
                    engineer_id=eng_id,
                    sink_bucket="QBR_GOODWILL_LEDGER",
                    realization_class="QBR_GOODWILL_MEMO",
                    hours=Decimal("15.00"),
                    economic_value=Decimal("3300.00"),
                    provenance_entity_uid=waiver_uid,
                )
                _insert_two_leg_batch(
                    cur,
                    tenant_id=tid,
                    event_id=ev_ayce,
                    agreement_id=agr_ayce,
                    engineer_id=eng_id,
                    sink_bucket="COVERED_AYCE_DELIVERY",
                    realization_class=None,
                    hours=Decimal("75.00"),
                    economic_value=Decimal("0.00"),
                )
            conn.commit()

        # Promote a rule R1 (citing parent clause_uid) to settle ev_cash, and R2 to settle ev_undo
        # then undo R2 (testing both rule_revision parent clause dereference AND undo netting)
        skill_store = SkillProjectionStore(tmp_path)
        traj_sink = TrajectorySink(tmp_path)
        undo_orch = RuleUndoOrchestrator(
            pool,
            skill_store=skill_store,
        )
        engine = SandboxEngine(pool, trajectory_sink=traj_sink)

        promo_r1 = undo_orch.promote_rule(
            RulePromoteRequest(
                tenant_id=tid,
                actor="sdm@msp.au",
                rule=CandidateRuleSpec(
                    rule_slug="rule_ad_forest_cash",
                    markdown_doc="# AD Forest Cash Rule",
                    escalation_tiers=["L3"],
                    target_bucket="VARIATION_DRAFT_OR_APPROVED",
                    target_realization_class="HARD_EXTERNAL_CASH",
                    provenance_entity_uid=clause_uid,
                ),
            )
        )
        assert promo_r1.promoted and promo_r1.rule_entity_uid is not None
        # Settle ev_cash citing promo_r1.rule_entity_uid directly to verify parent dereference!
        res_cash = engine.dry_run(
            DryRunRequest(
                tenant_id=tid,
                episode_id="ep-cash",
                attempt_index=0,
                commit=True,
                ledger_entries=[
                    LedgerEntrySpec(
                        event_id=ev_cash,
                        agreement_id=agr_ayce,
                        engineer_id=eng_id,
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        debit_hours=Decimal("0.00"),
                        credit_hours=Decimal("45.00"),
                        economic_value=Decimal("0.00"),
                    ),
                    LedgerEntrySpec(
                        event_id=ev_cash,
                        agreement_id=agr_ayce,
                        engineer_id=eng_id,
                        bucket="VARIATION_DRAFT_OR_APPROVED",
                        realization_class="HARD_EXTERNAL_CASH",
                        debit_hours=Decimal("45.00"),
                        credit_hours=Decimal("0.00"),
                        economic_value=Decimal("9900.00"),
                        provenance_entity_uid=promo_r1.rule_entity_uid,
                    ),
                ],
            )
        )
        assert res_cash.valid and res_cash.committed

        promo_r2 = undo_orch.promote_rule(
            RulePromoteRequest(
                tenant_id=tid,
                actor="sdm@msp.au",
                rule=CandidateRuleSpec(
                    rule_slug="rule_bad_undo_target",
                    markdown_doc="# Bad Rule To Undo",
                    escalation_tiers=["L3"],
                    target_bucket="VARIATION_DRAFT_OR_APPROVED",
                    target_realization_class="HARD_EXTERNAL_CASH",
                    provenance_entity_uid=clause_uid,
                ),
            )
        )
        assert promo_r2.promoted and promo_r2.rule_entity_uid is not None
        res_undo = engine.dry_run(
            DryRunRequest(
                tenant_id=tid,
                episode_id="ep-undo",
                attempt_index=0,
                commit=True,
                ledger_entries=[
                    LedgerEntrySpec(
                        event_id=ev_undo,
                        agreement_id=agr_ayce,
                        engineer_id=eng_id,
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        debit_hours=Decimal("0.00"),
                        credit_hours=Decimal("3.00"),
                        economic_value=Decimal("0.00"),
                    ),
                    LedgerEntrySpec(
                        event_id=ev_undo,
                        agreement_id=agr_ayce,
                        engineer_id=eng_id,
                        bucket="VARIATION_DRAFT_OR_APPROVED",
                        realization_class="HARD_EXTERNAL_CASH",
                        debit_hours=Decimal("3.00"),
                        credit_hours=Decimal("0.00"),
                        economic_value=Decimal("660.00"),
                        provenance_entity_uid=clause_uid,
                    ),
                ],
                outbox_notes=[
                    OutboxNoteInput(
                        event_id=ev_undo,
                        agreement_id=agr_ayce,
                        idempotency_key="obx-undo-1",
                        target_system="odoo_ext",
                        target_model="helpdesk.ticket",
                        target_record_ref="TKT-JUN-UNDO",
                        note_body_md="Variation draft",
                        rule_entity_uid=promo_r2.rule_entity_uid,
                    )
                ],
            )
        )
        assert res_undo.valid and res_undo.committed

        # Execute [60-Second Undo Last Rule] (recorded_at = today, well after July 1 2026!)
        undo_resp = undo_orch.undo_rule(
            UndoRequest(
                tenant_id=tid,
                rule_slug="rule_bad_undo_target",
                rule_entity_uid=promo_r2.rule_entity_uid,
                actor="sdm@msp.au",
                reason="test_cuj4_post_period_undo",
            )
        )
        assert undo_resp.chain_valid is True

        svc = ScorecardService(pool)

        # Validation & error guards
        with pytest.raises(TenantContextError):
            svc.compute_scorecard(ScorecardQuery(tenant_id="BAD-TENANT!"))
        with pytest.raises(LookupError):
            svc.compute_scorecard(ScorecardQuery(tenant_id=f"missing_{suffix}"))
        with pytest.raises(ValidationError):
            ScorecardQuery(
                tenant_id=tid,
                period_start=datetime(2026, 7, 1, tzinfo=UTC),
                period_end=datetime(2026, 6, 1, tzinfo=UTC),
            )

        # CUJ 4 exact 30-day window [2026-06-01, 2026-07-01)
        sc = svc.compute_scorecard(
            ScorecardQuery(
                tenant_id=tid,
                period_start=datetime(2026, 6, 1, tzinfo=UTC),
                period_end=datetime(2026, 7, 1, tzinfo=UTC),
                monthly_charter_fee=Decimal("5000.00"),
            )
        )
        assert sc.column_a_hard_external_cash == Decimal("9900.00")
        assert sc.column_a_hard_cash_hours == Decimal("45.00")
        assert sc.pure_cash_fee_multiple == Decimal("1.98")
        assert sc.column_b1_intercepted_salaried_value == Decimal("6600.00")
        assert sc.column_b1_intercepted_salaried_hours == Decimal("60.00")
        assert sc.column_b2_qbr_goodwill_value == Decimal("3300.00")
        assert sc.column_b2_qbr_goodwill_hours == Decimal("15.00")
        assert sc.column_b_total_non_cash_value == Decimal("9900.00")
        assert sc.auditable_3x_guarantee_value == Decimal("16500.00")
        assert sc.auditable_3x_guarantee_multiple == Decimal("3.30")
        assert sc.meets_3x_guarantee is True
        assert sc.covered_ayce_net_hours == Decimal("75.00")
        assert sc.prepaid_burndown_net_hours == Decimal("5.00")
        assert sc.chain_proof.valid is True
        assert sc.chain_proof.tail_tenant_seq > 0

        # Zero-netted ev_undo is pruned; ev_cash dereferences rule_revision -> parent Clause 4.2!
        assert [item.external_event_ref for item in sc.column_a_items] == ["TKT-JUN-CASH"]
        assert sc.column_a_items[0].provenance_entity_uid == clause_uid
        assert sc.column_a_items[0].provenance_entity_type == "contract_clause"
        assert sc.column_a_items[0].provenance_ref_label == "4.2"

        agr_by_ref = {a.external_agreement_ref: a for a in sc.agreements}
        assert agr_by_ref["SO-AU-AYCE"].valid_to is None
        assert agr_by_ref["SO-AU-AYCE"].absorbed_hours == Decimal("90.00")
        assert agr_by_ref["SO-AU-AYCE"].actual_ehr == Decimal("200.00")
        assert agr_by_ref["SO-AU-AYCE"].below_target_ehr_floor is False
        # Cumulative prepaid burndown up to period_end (10h May + 5h June = 15.00h)
        assert agr_by_ref["SO-AU-BLK"].net_prepaid_burndown_hours == Decimal("15.00")
        assert agr_by_ref["SO-AU-BLK"].actual_ehr is None

        # Omitted period snaps to whole local calendar months in Australia/Sydney (May 1..Jul 1)
        sc_default = svc.compute_scorecard(ScorecardQuery(tenant_id=tid))
        assert sc_default.window_days >= Decimal("60.00")
        assert sc_default.prorated_charter_fee > Decimal("9000.00")

        # Deterministic QBR JSON + HTML packs (manifest_sha256 excludes generated_at/latency_us)
        pack1 = svc.build_qbr_json_pack(sc)
        sc_diff_telemetry = DualColumnScorecardResponse.model_validate(
            {
                **sc.model_dump(mode="json"),
                "generated_at": "2026-12-31T23:59:59Z",
                "latency_us": sc.latency_us + 99999,
            }
        )
        pack2 = svc.build_qbr_json_pack(sc_diff_telemetry)
        assert pack1.manifest_sha256 == pack2.manifest_sha256
        html_out = svc.render_qbr_html_pack(pack1)
        assert pack1.manifest_sha256 in html_out
        assert "<script>" not in html_out
        assert "&lt;script&gt;x&lt;/script&gt;" in html_out
    finally:
        with (
            psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn,
            mconn.cursor() as mcur,
        ):
            mcur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
            mcur.execute(
                "DELETE FROM graphlode.capacity_allocations WHERE engineer_id = %s;",
                (eng_id,),
            )
        pool.close()


@settings(
    max_examples=20,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(
    cash_hours=st.lists(
        st.decimals(min_value=Decimal("0.05"), max_value=Decimal("10.00"), places=2),
        min_size=1,
        max_size=4,
    ),
    sal_hours=st.lists(
        st.decimals(min_value=Decimal("0.05"), max_value=Decimal("10.00"), places=2),
        min_size=0,
        max_size=3,
    ),
    gw_hours=st.lists(
        st.decimals(min_value=Decimal("0.05"), max_value=Decimal("10.00"), places=2),
        min_size=0,
        max_size=3,
    ),
    undo_first_cash=st.booleans(),
)
def test_hypothesis_dual_column_guarantee_and_undo_polarity_invariants(
    db_endpoints: DbEndpoints,
    cash_hours: list[Decimal],
    sal_hours: list[Decimal],
    gw_hours: list[Decimal],
    undo_first_cash: bool,
) -> None:
    suffix = uuid.uuid4().hex[:8]
    tid = f"wb_hyp_{suffix}"
    eng_id = f"eng_hyp_{suffix}"

    cash_vals = [
        (hrs * Decimal("220.00")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        for hrs in cash_hours
    ]
    sal_vals = [
        (hrs * Decimal("110.00")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        for hrs in sal_hours
    ]
    gw_vals = [
        (hrs * Decimal("220.00")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        for hrs in gw_hours
    ]

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(
            ccur,
            engineer_id=eng_id,
            allowed_tenant_ids=[tid],
            loaded_hourly_cost="110.00",
        )

    pool = ConnectionCheckoutPool(db_endpoints.app_dsn, min_size=1, max_size=1)
    try:
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
            with conn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid, currency_code="AUD")
                agr_id = seed_agreement(
                    cur,
                    tenant_id=tid,
                    ruleset_status="SDM_SIGNED_OFF",
                )
                clause_uid = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="contract_clause",
                    valid_window="[-infinity,infinity)",
                )
                waiver_uid = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="waiver",
                    valid_window="[-infinity,infinity)",
                )
                receipt_uid = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="rule_undo_receipt",
                    external_system="graphlode_local",
                    external_entity_ref="undo:1",
                    valid_window="[-infinity,infinity)",
                )

                for idx, (hrs, val) in enumerate(zip(cash_hours, cash_vals, strict=True)):
                    ev_id = seed_work_event(
                        cur,
                        tenant_id=tid,
                        agreement_id=agr_id,
                        external_event_ref=f"C-{idx}",
                        service_timestamp="2026-06-10T01:00:00Z",
                    )
                    _insert_two_leg_batch(
                        cur,
                        tenant_id=tid,
                        event_id=ev_id,
                        agreement_id=agr_id,
                        engineer_id=eng_id,
                        sink_bucket="VARIATION_DRAFT_OR_APPROVED",
                        realization_class="HARD_EXTERNAL_CASH",
                        hours=hrs,
                        economic_value=val,
                        provenance_entity_uid=clause_uid,
                    )
                    if idx == 0 and undo_first_cash:
                        # Append offsetting positive-economic_value credit-reversal leg
                        rev_batch = uuid.uuid4()
                        cur.execute(
                            """
                            INSERT INTO graphlode.conservation_ledger (
                                tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                                engineer_id, bucket, realization_class, debit_hours, credit_hours,
                                economic_value, provenance_entity_uid, prev_hash, row_hash
                            ) VALUES
                                (%s, %s, 0, %s, %s, %s, 'ENGINEER_CAPACITY_SOURCE', NULL,
                                 %s::numeric, 0.00, 0.00, %s, repeat('0', 64), repeat('0', 64)),
                                (%s, %s, 0, %s, %s, %s, 'VARIATION_DRAFT_OR_APPROVED',
                                 'HARD_EXTERNAL_CASH', 0.00, %s::numeric, %s::numeric, %s,
                                 repeat('0', 64), repeat('0', 64));
                            """,
                            (
                                rev_batch,
                                tid,
                                ev_id,
                                agr_id,
                                eng_id,
                                hrs,
                                receipt_uid,
                                rev_batch,
                                tid,
                                ev_id,
                                agr_id,
                                eng_id,
                                hrs,
                                val,
                                receipt_uid,
                            ),
                        )
                        cur.execute("SET CONSTRAINTS ALL IMMEDIATE;")
                        cur.execute("SET CONSTRAINTS ALL DEFERRED;")

                for idx, (hrs, val) in enumerate(zip(sal_hours, sal_vals, strict=True)):
                    ev_id = seed_work_event(
                        cur,
                        tenant_id=tid,
                        agreement_id=agr_id,
                        external_event_ref=f"S-{idx}",
                        service_timestamp="2026-06-11T01:00:00Z",
                    )
                    _insert_two_leg_batch(
                        cur,
                        tenant_id=tid,
                        event_id=ev_id,
                        agreement_id=agr_id,
                        engineer_id=eng_id,
                        sink_bucket="VARIATION_DRAFT_OR_APPROVED",
                        realization_class="INTERCEPTED_SALARIED_HOURS",
                        hours=hrs,
                        economic_value=val,
                        provenance_entity_uid=clause_uid,
                    )

                for idx, (hrs, val) in enumerate(zip(gw_hours, gw_vals, strict=True)):
                    ev_id = seed_work_event(
                        cur,
                        tenant_id=tid,
                        agreement_id=agr_id,
                        external_event_ref=f"G-{idx}",
                        service_timestamp="2026-06-12T01:00:00Z",
                    )
                    _insert_two_leg_batch(
                        cur,
                        tenant_id=tid,
                        event_id=ev_id,
                        agreement_id=agr_id,
                        engineer_id=eng_id,
                        sink_bucket="QBR_GOODWILL_LEDGER",
                        realization_class="QBR_GOODWILL_MEMO",
                        hours=hrs,
                        economic_value=val,
                        provenance_entity_uid=waiver_uid,
                    )
            conn.commit()

        svc = ScorecardService(pool)
        sc = svc.compute_scorecard(
            ScorecardQuery(
                tenant_id=tid,
                period_start=datetime(2026, 6, 1, tzinfo=UTC),
                period_end=datetime(2026, 7, 1, tzinfo=UTC),
                monthly_charter_fee=Decimal("0.00"),
            )
        )
        expected_a = sum(cash_vals[1:] if undo_first_cash else cash_vals, Decimal("0.00"))
        expected_b1 = sum(sal_vals, Decimal("0.00"))
        expected_b2 = sum(gw_vals, Decimal("0.00"))

        assert sc.column_a_hard_external_cash == expected_a
        assert sc.column_b1_intercepted_salaried_value == expected_b1
        assert sc.column_b2_qbr_goodwill_value == expected_b2
        assert sc.column_b_total_non_cash_value == expected_b1 + expected_b2
        assert sc.auditable_3x_guarantee_value == expected_a + expected_b1
        assert sc.pure_cash_fee_multiple is None
        assert sc.auditable_3x_guarantee_multiple is None
        assert sc.meets_3x_guarantee is None
        assert sc.chain_proof.valid is True
    finally:
        with (
            psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn,
            mconn.cursor() as mcur,
        ):
            mcur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
            mcur.execute(
                "DELETE FROM graphlode.capacity_allocations WHERE engineer_id = %s;",
                (eng_id,),
            )
        pool.close()
