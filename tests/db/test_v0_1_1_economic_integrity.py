"""Phase 1 failing-first economic integrity, multiset undo, timesheet cap, and outbox tests."""

from __future__ import annotations

import json
import time
import uuid
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

import psycopg
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from graphlode.adapters.odoo_rpc import (
    ExternalOdooRpcTransport,
    OdooRpcClient,
    OdooRpcConfig,
)
from graphlode.db.errors import (
    _ERROR_BY_CODE,
    ConstraintDetail,
    EntitlementMismatchError,
    RulesetUnsignedError,
)
from graphlode.sandbox.engine import ConnectionCheckoutPool, SandboxEngine
from graphlode.sandbox.models import (
    CandidateRuleSpec,
    DomainEntitySpec,
    DryRunRequest,
    LedgerBucket,
    LedgerEntrySpec,
    OutboxClaimedItem,
    OutboxNoteInput,
    ProbeCandidateBatch,
    ProbeRequest,
    RulePromoteRequest,
    UndoRequest,
)
from graphlode.sandbox.outbox import (
    CompositeOutboxTransport,
    LocalSpoolTransport,
    OutboxService,
    OutboxWorker,
    PermanentOutboxDeliveryError,
)
from graphlode.sandbox.probe import BehavioralProbeRunner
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

_TWO_DEC = Decimal("0.01")


def _cleanup_tenant(control_dsn: str, tenant_id: str) -> None:
    with psycopg.connect(control_dsn, autocommit=True) as cconn, cconn.cursor() as ccur:
        ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tenant_id,))


def _seed_timesheet(
    cur: psycopg.Cursor[Any],
    *,
    tenant_id: str,
    event_id: uuid.UUID,
    engineer_id: str,
    hours: str,
    ext_ref: str,
) -> uuid.UUID:
    cur.execute(
        """
        INSERT INTO graphlode.domain_entities (
            tenant_id, external_system, external_entity_ref, entity_type,
            schema_version, canonical_payload, valid_window
        ) VALUES (
            %s, 'odoo_ext', %s, 'timesheet_entry',
            '1.0.0', %s::jsonb, '[-infinity,infinity)'::tstzrange
        )
        RETURNING entity_uid;
        """,
        (
            tenant_id,
            ext_ref,
            json.dumps(
                {
                    "event_id": str(event_id),
                    "engineer_id": engineer_id,
                    "hours": hours,
                },
                sort_keys=True,
            ),
        ),
    )
    row = cur.fetchone()
    assert row is not None
    val = row[0]
    return val if isinstance(val, uuid.UUID) else uuid.UUID(str(val))


def test_schema_invariants_and_gl_error_explanations(db_endpoints: DbEndpoints) -> None:
    """Verify 6+1 core tables, 3 ops tables, FORCE RLS, GL001..GL009 closed set, and 0010 col."""
    assert set(_ERROR_BY_CODE) == {f"GL00{i}" for i in range(1, 10)}

    with (
        psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn,
        mconn.cursor() as cur,
    ):
        cur.execute(
            """
            SELECT tablename
              FROM pg_catalog.pg_tables
             WHERE schemaname = 'graphlode'
             ORDER BY tablename;
            """
        )
        core_tables = [str(r[0]) for r in cur.fetchall()]
        assert core_tables == [
            "agreements",
            "capacity_allocations",
            "conservation_ledger",
            "domain_entities",
            "schema_migrations",
            "tenants",
            "work_events",
        ]

        cur.execute(
            """
            SELECT tablename
              FROM pg_catalog.pg_tables
             WHERE schemaname = 'graphlode_ops'
             ORDER BY tablename;
            """
        )
        ops_tables = [str(r[0]) for r in cur.fetchall()]
        assert ops_tables == ["outbox_queue", "sync_cursors", "triage_queue"]

        cur.execute(
            """
            SELECT column_name
              FROM information_schema.columns
             WHERE table_schema = 'graphlode'
               AND table_name = 'agreements'
               AND column_name = 'signed_terms_sha256';
            """
        )
        assert cur.fetchone() is not None

        cur.execute(
            """
            SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity
              FROM pg_catalog.pg_class c
              JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
             WHERE (n.nspname = 'graphlode' AND c.relname IN (
                       'tenants', 'agreements', 'work_events',
                       'capacity_allocations', 'domain_entities', 'conservation_ledger'
                   ))
                OR (n.nspname = 'graphlode_ops' AND c.relname IN (
                       'outbox_queue', 'sync_cursors', 'triage_queue'
                   ));
            """
        )
        rls_rows = cur.fetchall()
        assert len(rls_rows) == 9
        for relname, relrls, relforce in rls_rows:
            assert relrls is True, f"RLS disabled on {relname}"
            assert relforce is True, f"FORCE RLS disabled on {relname}"

    drift_err = RulesetUnsignedError(
        ConstraintDetail(
            code="GL002",
            error="RulesetUnsignedError",
            context={"reason": "signed_terms_fingerprint_drift"},
        )
    )
    assert (
        "signed_terms_sha256" in drift_err.explain()["summary"]
        or "fingerprint" in drift_err.explain()["summary"].lower()
    )

    for reason in (
        "economic_value_rate_mismatch",
        "invalid_reversal_economic_value",
        "ineligible_provenance_entity_type",
        "event_timesheet_hours_exceeded",
        "awaiting_recorded_timesheets",
        "clause_agreement_mismatch",
        "untrusted_commit_domain_entities",
        "outbox_idempotency_key_conflict",
    ):
        gl5 = EntitlementMismatchError(
            ConstraintDetail(
                code="GL005",
                error="EntitlementMismatchError",
                context={"reason": reason},
            )
        )
        explained = gl5.explain()
        assert explained["code"] == "GL005"
        assert explained["summary"] != EntitlementMismatchError.SUMMARY_TEMPLATE


def test_defect_2026_001_fabrication_reclassification_and_commit_guards(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    """Verify fabricated rates, delivery values, reclassification, and commit smuggling fail."""
    tid = "t_v011_fab"
    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(
            ccur,
            engineer_id="eng_v011_au",
            held_clearances=[],
            allowed_tenant_ids=[tid],
            loaded_hourly_cost="115.00",
        )

    pool = ConnectionCheckoutPool(db_endpoints.app_dsn, min_size=1, max_size=2)
    sink = TrajectorySink(tmp_path)
    engine = SandboxEngine(
        pool,
        trajectory_sink=sink,
        require_timesheets_on_commit=True,
        forbid_commit_domain_entities=True,
    )

    try:
        with pool.connection() as conn:
            with conn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid, currency_code="AUD")
                cur.execute(
                    """
                    INSERT INTO graphlode.agreements (
                        tenant_id, external_system, external_agreement_ref, archetype,
                        valid_window, monthly_mrr, target_ehr_floor, prepaid_hours_cap,
                        rate_card_matrix, ruleset_status, signed_off_by, signed_off_at
                    ) VALUES (
                        %s, 'odoo_ext', 'AGR-TM-01', 'TM',
                        '[2026-01-01T00:00:00Z,2027-01-01T00:00:00Z)'::tstzrange,
                        0.00, 165.00, 0.00,
                        '{"STANDARD": "450.00", "AFTER_HOURS": "675.00"}'::jsonb,
                        'SDM_SIGNED_OFF', 'sdm@msp.example', now()
                    )
                    RETURNING agreement_id;
                    """,
                    (tid,),
                )
                row_a1 = cur.fetchone()
                assert row_a1 is not None
                agr_id = uuid.UUID(str(row_a1[0]))

                agr_other = seed_agreement(
                    cur,
                    tenant_id=tid,
                    external_agreement_ref="AGR-OTHER-02",
                    archetype="AYCE",
                )

                cur.execute(
                    """
                    INSERT INTO graphlode.domain_entities (
                        tenant_id, external_system, external_entity_ref, entity_type,
                        schema_version, canonical_payload, valid_window
                    ) VALUES (
                        %s, 'odoo_ext', 'AGR-TM-01:clause-3.1', 'contract_clause',
                        '1.0.0', %s::jsonb, '[2026-01-01T00:00:00Z,2027-01-01T00:00:00Z)'::tstzrange
                    )
                    RETURNING entity_uid;
                    """,
                    (
                        tid,
                        json.dumps(
                            {
                                "external_agreement_ref": "AGR-TM-01",
                                "clause_code": "3.1",
                                "clause_category": "rate_card",
                                "sanitized_text": "Standard T&M rate card",
                            }
                        ),
                    ),
                )
                c_row = cur.fetchone()
                assert c_row is not None
                clause_uid = uuid.UUID(str(c_row[0]))

                cur.execute(
                    """
                    INSERT INTO graphlode.domain_entities (
                        tenant_id, external_system, external_entity_ref, entity_type,
                        schema_version, canonical_payload, valid_window
                    ) VALUES (
                        %s, 'odoo_ext', 'AGR-OTHER-02:clause-9.9', 'contract_clause',
                        '1.0.0', %s::jsonb, '[2026-01-01T00:00:00Z,2027-01-01T00:00:00Z)'::tstzrange
                    )
                    RETURNING entity_uid;
                    """,
                    (
                        tid,
                        json.dumps(
                            {
                                "external_agreement_ref": "AGR-OTHER-02",
                                "clause_code": "9.9",
                                "clause_category": "rate_card",
                                "sanitized_text": "Other agreement clause",
                            }
                        ),
                    ),
                )
                co_row = cur.fetchone()
                assert co_row is not None
                other_clause_uid = uuid.UUID(str(co_row[0]))

                receipt_uid = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="rule_undo_receipt",
                    external_entity_ref="undo:test-01",
                    valid_window="[-infinity,infinity)",
                )

                ev_tkt101 = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref="TKT-101",
                    service_timestamp="2026-06-15T01:00:00Z",  # Mon 11:00 AEST -> STANDARD
                )
                _seed_timesheet(
                    cur,
                    tenant_id=tid,
                    event_id=ev_tkt101,
                    engineer_id="eng_v011_au",
                    hours="1.00",
                    ext_ref="ts-101",
                )
                ev_no_ts = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref="TKT-102-NOTS",
                    service_timestamp="2026-06-15T01:00:00Z",
                )
                ev_ayce = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_other,
                    external_event_ref="TKT-AYCE-1",
                    service_timestamp="2026-06-15T01:00:00Z",
                )
                _seed_timesheet(
                    cur,
                    tenant_id=tid,
                    event_id=ev_ayce,
                    engineer_id="eng_v011_au",
                    hours="2.00",
                    ext_ref="ts-ayce-1",
                )
            conn.commit()

        # 1. DEFECT-2026-001 fabricated $1,000,000.00 rejected with GL005
        fab_res = engine.dry_run(
            DryRunRequest(
                tenant_id=tid,
                commit=True,
                ledger_entries=[
                    LedgerEntrySpec(
                        event_id=ev_tkt101,
                        agreement_id=agr_id,
                        engineer_id="eng_v011_au",
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        credit_hours=Decimal("1.00"),
                    ),
                    LedgerEntrySpec(
                        event_id=ev_tkt101,
                        agreement_id=agr_id,
                        engineer_id="eng_v011_au",
                        bucket="VARIATION_DRAFT_OR_APPROVED",
                        realization_class="HARD_EXTERNAL_CASH",
                        debit_hours=Decimal("1.00"),
                        economic_value=Decimal("1000000.00"),
                        provenance_entity_uid=clause_uid,
                    ),
                ],
            )
        )
        assert not fab_res.valid
        assert not fab_res.committed
        assert fab_res.gl_code == "GL005"
        assert fab_res.detail is not None
        assert fab_res.detail["context"]["reason"] == "economic_value_rate_mismatch"

        # 2. Non-zero economic_value on COVERED_AYCE_DELIVERY rejected with GL005
        ayce_bad = engine.dry_run(
            DryRunRequest(
                tenant_id=tid,
                commit=False,
                ledger_entries=[
                    LedgerEntrySpec(
                        event_id=ev_ayce,
                        agreement_id=agr_other,
                        engineer_id="eng_v011_au",
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        credit_hours=Decimal("1.00"),
                    ),
                    LedgerEntrySpec(
                        event_id=ev_ayce,
                        agreement_id=agr_other,
                        engineer_id="eng_v011_au",
                        bucket="COVERED_AYCE_DELIVERY",
                        debit_hours=Decimal("1.00"),
                        economic_value=Decimal("50.00"),
                    ),
                ],
            )
        )
        assert not ayce_bad.valid
        assert ayce_bad.gl_code == "GL005"
        assert ayce_bad.detail is not None
        assert ayce_bad.detail["context"]["reason"] == "economic_value_rate_mismatch"

        # 3. Citing rule_undo_receipt on forward debit rejected with GL005
        rec_fwd = engine.dry_run(
            DryRunRequest(
                tenant_id=tid,
                commit=False,
                ledger_entries=[
                    LedgerEntrySpec(
                        event_id=ev_tkt101,
                        agreement_id=agr_id,
                        engineer_id="eng_v011_au",
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        credit_hours=Decimal("1.00"),
                    ),
                    LedgerEntrySpec(
                        event_id=ev_tkt101,
                        agreement_id=agr_id,
                        engineer_id="eng_v011_au",
                        bucket="VARIATION_DRAFT_OR_APPROVED",
                        realization_class="HARD_EXTERNAL_CASH",
                        debit_hours=Decimal("1.00"),
                        economic_value=Decimal("450.00"),
                        provenance_entity_uid=receipt_uid,
                    ),
                ],
            )
        )
        assert not rec_fwd.valid
        assert rec_fwd.gl_code == "GL005"
        assert rec_fwd.detail is not None
        assert rec_fwd.detail["context"]["reason"] == "ineligible_provenance_entity_type"

        # 4. Cross-agreement contract_clause citation rejected with GL005
        cross_cl = engine.dry_run(
            DryRunRequest(
                tenant_id=tid,
                commit=False,
                ledger_entries=[
                    LedgerEntrySpec(
                        event_id=ev_tkt101,
                        agreement_id=agr_id,
                        engineer_id="eng_v011_au",
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        credit_hours=Decimal("1.00"),
                    ),
                    LedgerEntrySpec(
                        event_id=ev_tkt101,
                        agreement_id=agr_id,
                        engineer_id="eng_v011_au",
                        bucket="VARIATION_DRAFT_OR_APPROVED",
                        realization_class="HARD_EXTERNAL_CASH",
                        debit_hours=Decimal("1.00"),
                        economic_value=Decimal("450.00"),
                        provenance_entity_uid=other_clause_uid,
                    ),
                ],
            )
        )
        assert not cross_cl.valid
        assert cross_cl.gl_code == "GL005"
        assert cross_cl.detail is not None
        assert cross_cl.detail["context"]["reason"] == "clause_agreement_mismatch"

        # 5. Untrusted domain_entities on commit=True rejected with GL005 & zero SAVEPOINT leak
        with pool.connection() as pinned_conn:
            set_tenant(pinned_conn.cursor(), tid)
            smuggle_res = engine.dry_run(
                DryRunRequest(
                    tenant_id=tid,
                    commit=True,
                    domain_entities=[
                        DomainEntitySpec(
                            entity_type="timesheet_entry",
                            canonical_payload={
                                "event_id": str(ev_no_ts),
                                "engineer_id": "eng_v011_au",
                                "hours": "999.00",
                            },
                        )
                    ],
                    ledger_entries=[
                        LedgerEntrySpec(
                            event_id=ev_no_ts,
                            agreement_id=agr_id,
                            engineer_id="eng_v011_au",
                            bucket="ENGINEER_CAPACITY_SOURCE",
                            credit_hours=Decimal("1.00"),
                        ),
                        LedgerEntrySpec(
                            event_id=ev_no_ts,
                            agreement_id=agr_id,
                            engineer_id="eng_v011_au",
                            bucket="VARIATION_DRAFT_OR_APPROVED",
                            realization_class="HARD_EXTERNAL_CASH",
                            debit_hours=Decimal("1.00"),
                            economic_value=None,
                            provenance_entity_uid=clause_uid,
                        ),
                    ],
                ),
                conn=pinned_conn,
            )
            assert not smuggle_res.valid
            assert not smuggle_res.committed
            assert smuggle_res.gl_code == "GL005"
            assert smuggle_res.detail is not None
            assert smuggle_res.detail["context"]["reason"] == "untrusted_commit_domain_entities"
            # Pinned connection must remain usable with zero SAVEPOINT residue
            with pinned_conn.cursor() as chk_cur:
                chk_cur.execute("SELECT count(*) FROM graphlode.conservation_ledger;")
                assert chk_cur.fetchone() == (0,)

        # 6. Zero-timesheet commit rejected with awaiting_recorded_timesheets (GL001 takes priority)
        gl1_first = engine.dry_run(
            DryRunRequest(
                tenant_id=tid,
                commit=True,
                ledger_entries=[
                    LedgerEntrySpec(
                        event_id=ev_no_ts,
                        agreement_id=agr_id,
                        engineer_id="eng_v011_au",
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        credit_hours=Decimal("2.00"),
                    ),
                    LedgerEntrySpec(
                        event_id=ev_no_ts,
                        agreement_id=agr_id,
                        engineer_id="eng_v011_au",
                        bucket="VARIATION_DRAFT_OR_APPROVED",
                        realization_class="HARD_EXTERNAL_CASH",
                        debit_hours=Decimal("1.00"),
                        economic_value=None,
                        provenance_entity_uid=clause_uid,
                    ),
                ],
            )
        )
        assert gl1_first.gl_code == "GL001"

        no_ts_res = engine.dry_run(
            DryRunRequest(
                tenant_id=tid,
                commit=True,
                ledger_entries=[
                    LedgerEntrySpec(
                        event_id=ev_no_ts,
                        agreement_id=agr_id,
                        engineer_id="eng_v011_au",
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        credit_hours=Decimal("1.00"),
                    ),
                    LedgerEntrySpec(
                        event_id=ev_no_ts,
                        agreement_id=agr_id,
                        engineer_id="eng_v011_au",
                        bucket="VARIATION_DRAFT_OR_APPROVED",
                        realization_class="HARD_EXTERNAL_CASH",
                        debit_hours=Decimal("1.00"),
                        economic_value=None,
                        provenance_entity_uid=clause_uid,
                    ),
                ],
            )
        )
        assert not no_ts_res.valid
        assert no_ts_res.gl_code == "GL005"
        assert no_ts_res.detail is not None
        assert no_ts_res.detail["context"]["reason"] == "awaiting_recorded_timesheets"

        # 7. Valid commit with economic_value=None resolves server-authoritative 450.00
        ok_res = engine.dry_run(
            DryRunRequest(
                tenant_id=tid,
                commit=True,
                ledger_entries=[
                    LedgerEntrySpec(
                        event_id=ev_tkt101,
                        agreement_id=agr_id,
                        engineer_id="eng_v011_au",
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        credit_hours=Decimal("1.00"),
                    ),
                    LedgerEntrySpec(
                        event_id=ev_tkt101,
                        agreement_id=agr_id,
                        engineer_id="eng_v011_au",
                        bucket="VARIATION_DRAFT_OR_APPROVED",
                        realization_class="HARD_EXTERNAL_CASH",
                        debit_hours=Decimal("1.00"),
                        economic_value=None,
                        provenance_entity_uid=clause_uid,
                    ),
                ],
            )
        )
        assert ok_res.valid and ok_res.committed

        # Settle ev_ayce 1.00h into COVERED_AYCE_DELIVERY, then attempt sink-to-sink credit move
        ayce_ok = engine.dry_run(
            DryRunRequest(
                tenant_id=tid,
                commit=True,
                ledger_entries=[
                    LedgerEntrySpec(
                        event_id=ev_ayce,
                        agreement_id=agr_other,
                        engineer_id="eng_v011_au",
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        credit_hours=Decimal("1.00"),
                    ),
                    LedgerEntrySpec(
                        event_id=ev_ayce,
                        agreement_id=agr_other,
                        engineer_id="eng_v011_au",
                        bucket="COVERED_AYCE_DELIVERY",
                        debit_hours=Decimal("1.00"),
                    ),
                ],
            )
        )
        assert ayce_ok.valid and ayce_ok.committed

        # Sink-to-sink credit move in single batch (even citing active rule_undo_receipt!) -> GL005
        reclass = engine.dry_run(
            DryRunRequest(
                tenant_id=tid,
                commit=True,
                ledger_entries=[
                    LedgerEntrySpec(
                        event_id=ev_ayce,
                        agreement_id=agr_other,
                        engineer_id="eng_v011_au",
                        bucket="COVERED_AYCE_DELIVERY",
                        credit_hours=Decimal("1.00"),
                        provenance_entity_uid=receipt_uid,
                    ),
                    LedgerEntrySpec(
                        event_id=ev_tkt101,
                        agreement_id=agr_id,
                        engineer_id="eng_v011_au",
                        bucket="VARIATION_DRAFT_OR_APPROVED",
                        realization_class="HARD_EXTERNAL_CASH",
                        debit_hours=Decimal("1.00"),
                        economic_value=None,
                        provenance_entity_uid=clause_uid,
                    ),
                ],
            )
        )
        assert not reclass.valid
        assert reclass.gl_code == "GL005"
        assert reclass.detail is not None
        assert reclass.detail["context"]["reason"] == "invalid_reversal_economic_value"

        # 8. Replaying second 1.00h settlement on 1.00h timesheet fails timesheet ceiling
        dup_res = engine.dry_run(
            DryRunRequest(
                tenant_id=tid,
                commit=True,
                ledger_entries=[
                    LedgerEntrySpec(
                        event_id=ev_tkt101,
                        agreement_id=agr_id,
                        engineer_id="eng_v011_au",
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        credit_hours=Decimal("1.00"),
                    ),
                    LedgerEntrySpec(
                        event_id=ev_tkt101,
                        agreement_id=agr_id,
                        engineer_id="eng_v011_au",
                        bucket="VARIATION_DRAFT_OR_APPROVED",
                        realization_class="HARD_EXTERNAL_CASH",
                        debit_hours=Decimal("1.00"),
                        economic_value=Decimal("450.00"),
                        provenance_entity_uid=clause_uid,
                    ),
                ],
            )
        )
        assert not dup_res.valid
        assert dup_res.gl_code == "GL005"
        assert dup_res.detail is not None
        assert dup_res.detail["context"]["reason"] == "event_timesheet_hours_exceeded"
    finally:
        pool.close()
        _cleanup_tenant(db_endpoints.control_dsn, tid)


def test_hypothesis_sql_python_rate_rounding_and_reversal_multiset_parity(
    db_endpoints: DbEndpoints,
) -> None:
    """Property test ROUND_HALF_UP SQL/Python parity across rate tiers, overrides, and multisets."""
    tid = "t_v011_hyp"
    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(
            ccur,
            engineer_id="eng_hyp_a",
            held_clearances=[],
            allowed_tenant_ids=[tid],
            loaded_hourly_cost="113.75",
        )
        seed_engineer(
            ccur,
            engineer_id="eng_hyp_b",
            held_clearances=[],
            allowed_tenant_ids=[tid],
            loaded_hourly_cost="147.25",
        )

    pool = ConnectionCheckoutPool(db_endpoints.app_dsn, min_size=1, max_size=2)
    engine = SandboxEngine(pool)

    # Timestamps in Asia/Dubai (UAE_MON_FRI_FRI_PRAYER):
    # STANDARD: Mon 2026-06-15 10:00 GST -> 06:00Z
    # AFTER_HOURS: Mon 2026-06-15 20:00 GST -> 16:00Z
    # WEEKEND_HOLIDAY: Sat 2026-06-13 10:00 GST -> 06:00Z
    # FRIDAY_PRAYER_WINDOW: Fri 2026-06-12 13:30 GST -> 09:30Z
    ts_by_tier = {
        "STANDARD": "2026-06-15T06:00:00Z",
        "AFTER_HOURS": "2026-06-15T16:00:00Z",
        "WEEKEND_HOLIDAY": "2026-06-13T06:00:00Z",
        "FRIDAY_PRAYER_WINDOW": "2026-06-12T09:30:00Z",
    }
    base_matrix = {
        "STANDARD": Decimal("210.50"),
        "AFTER_HOURS": Decimal("315.75"),
        "WEEKEND_HOLIDAY": Decimal("421.00"),
        "FRIDAY_PRAYER_WINDOW": Decimal("368.25"),
    }
    override_matrix = {
        "STANDARD": Decimal("255.25"),
        "AFTER_HOURS": Decimal("382.50"),
    }

    try:
        ev_by_tier: dict[str, uuid.UUID] = {}
        with pool.connection() as conn:
            with conn.cursor() as cur:
                seed_tenant(
                    cur,
                    tenant_id=tid,
                    currency_code="AED",
                    work_calendar_code="UAE_MON_FRI_FRI_PRAYER",
                    timezone_iana="Asia/Dubai",
                )
                cur.execute(
                    """
                    INSERT INTO graphlode.agreements (
                        tenant_id, external_system, external_agreement_ref, archetype,
                        valid_window, monthly_mrr, target_ehr_floor, prepaid_hours_cap,
                        rate_card_matrix, ruleset_status, signed_off_by, signed_off_at
                    ) VALUES (
                        %s, 'odoo_ext', 'AGR-HYP-UAE', 'TM',
                        '[2026-01-01T00:00:00Z,2027-01-01T00:00:00Z)'::tstzrange,
                        0.00, 150.00, 50.00,
                        %s::jsonb, 'SDM_SIGNED_OFF', 'sdm@msp.example', now()
                    )
                    RETURNING agreement_id;
                    """,
                    (tid, json.dumps({k: str(v) for k, v in base_matrix.items()})),
                )
                arow = cur.fetchone()
                assert arow is not None
                agr_id = uuid.UUID(str(arow[0]))

                cur.execute(
                    """
                    INSERT INTO graphlode.domain_entities (
                        tenant_id, external_system, external_entity_ref, entity_type,
                        schema_version, canonical_payload, valid_window
                    ) VALUES
                        (
                            %s, 'odoo_ext', 'AGR-HYP-UAE:cl-base', 'contract_clause', '1.0.0',
                            %s::jsonb, '[2026-01-01T00:00:00Z,2027-01-01T00:00:00Z)'::tstzrange
                        ),
                        (
                            %s, 'odoo_ext', 'AGR-HYP-UAE:cl-ov', 'contract_clause', '1.0.0',
                            %s::jsonb, '[2026-01-01T00:00:00Z,2027-01-01T00:00:00Z)'::tstzrange
                        )
                    RETURNING entity_uid;
                    """,
                    (
                        tid,
                        json.dumps(
                            {
                                "external_agreement_ref": "AGR-HYP-UAE",
                                "clause_code": "3.1",
                                "clause_category": "rate_card",
                            }
                        ),
                        tid,
                        json.dumps(
                            {
                                "external_agreement_ref": "AGR-HYP-UAE",
                                "clause_code": "3.2",
                                "clause_category": "rate_card",
                                "rate_overrides": {k: str(v) for k, v in override_matrix.items()},
                            }
                        ),
                    ),
                )
                c_rows = cur.fetchall()
                cl_base_uid = uuid.UUID(str(c_rows[0][0]))
                cl_ov_uid = uuid.UUID(str(c_rows[1][0]))

                for tier_name, svc_ts in ts_by_tier.items():
                    ev_by_tier[tier_name] = seed_work_event(
                        cur,
                        tenant_id=tid,
                        agreement_id=agr_id,
                        external_event_ref=f"EV-{tier_name}",
                        service_timestamp=svc_ts,
                    )
            conn.commit()

        with pool.connection() as pinned_conn:
            with pinned_conn.cursor() as cur:
                set_tenant(cur, tid)

            @settings(
                max_examples=40,
                deadline=None,
                suppress_health_check=[HealthCheck.function_scoped_fixture],
            )
            @given(
                hours_cents=st.integers(min_value=1, max_value=5000),
                tier=st.sampled_from(list(ts_by_tier)),
                use_override=st.booleans(),
                mult_cents=st.integers(min_value=0, max_value=300),
                r_class=st.sampled_from(
                    [
                        "HARD_EXTERNAL_CASH",
                        "QBR_GOODWILL_MEMO",
                        "INTERCEPTED_SALARIED_HOURS",
                    ]
                ),
                eng_choice=st.sampled_from(["eng_hyp_a", "eng_hyp_b"]),
            )
            def _check_parity(
                hours_cents: int,
                tier: str,
                use_override: bool,
                mult_cents: int,
                r_class: str,
                eng_choice: str,
            ) -> None:
                hrs = (Decimal(hours_cents) / Decimal(100)).quantize(_TWO_DEC)
                mult = (Decimal(mult_cents) / Decimal(100)).quantize(_TWO_DEC)
                parent_cl = cl_ov_uid if use_override else cl_base_uid
                ev_id = ev_by_tier[tier]
                bucket: LedgerBucket = (
                    "QBR_GOODWILL_LEDGER"
                    if r_class == "QBR_GOODWILL_MEMO"
                    else "VARIATION_DRAFT_OR_APPROVED"
                )

                if r_class in ("HARD_EXTERNAL_CASH", "QBR_GOODWILL_MEMO"):
                    if use_override:
                        unit_rate = override_matrix.get(tier, override_matrix["STANDARD"])
                    else:
                        unit_rate = base_matrix[tier]
                else:
                    unit_rate = (
                        Decimal("113.75") if eng_choice == "eng_hyp_a" else Decimal("147.25")
                    )

                expected = (hrs * unit_rate * mult).quantize(_TWO_DEC, rounding=ROUND_HALF_UP)

                rule_uid = uuid.uuid4()
                rule_ent = DomainEntitySpec(
                    entity_uid=rule_uid,
                    entity_type="rule_revision",
                    external_entity_ref=f"hyp_rule_{rule_uid.hex[:8]}",
                    canonical_payload={
                        "rule_spec": {
                            "rule_slug": f"hyp_rule_{rule_uid.hex[:8]}",
                            "target_bucket": bucket,
                            "target_realization_class": r_class,
                            "rate_multiplier": str(mult),
                            "provenance_entity_uid": str(parent_cl),
                        }
                    },
                )

                ok = engine.dry_run(
                    DryRunRequest(
                        tenant_id=tid,
                        commit=False,
                        domain_entities=[rule_ent],
                        ledger_entries=[
                            LedgerEntrySpec(
                                event_id=ev_id,
                                agreement_id=agr_id,
                                engineer_id=eng_choice,
                                bucket="ENGINEER_CAPACITY_SOURCE",
                                credit_hours=hrs,
                            ),
                            LedgerEntrySpec(
                                event_id=ev_id,
                                agreement_id=agr_id,
                                engineer_id=eng_choice,
                                bucket=bucket,
                                realization_class=r_class,  # type: ignore[arg-type]
                                debit_hours=hrs,
                                economic_value=expected,
                                provenance_entity_uid=rule_uid,
                            ),
                        ],
                    ),
                    conn=pinned_conn,
                )
                assert ok.valid, f"Expected valid for {expected}, got {ok.detail}"

                # None economic_value auto-resolves identically
                auto_ok = engine.dry_run(
                    DryRunRequest(
                        tenant_id=tid,
                        commit=False,
                        domain_entities=[rule_ent],
                        ledger_entries=[
                            LedgerEntrySpec(
                                event_id=ev_id,
                                agreement_id=agr_id,
                                engineer_id=eng_choice,
                                bucket="ENGINEER_CAPACITY_SOURCE",
                                credit_hours=hrs,
                            ),
                            LedgerEntrySpec(
                                event_id=ev_id,
                                agreement_id=agr_id,
                                engineer_id=eng_choice,
                                bucket=bucket,
                                realization_class=r_class,  # type: ignore[arg-type]
                                debit_hours=hrs,
                                economic_value=None,
                                provenance_entity_uid=rule_uid,
                            ),
                        ],
                    ),
                    conn=pinned_conn,
                )
                assert auto_ok.valid

                # +0.01 perturbation must fail GL005
                bad = engine.dry_run(
                    DryRunRequest(
                        tenant_id=tid,
                        commit=False,
                        domain_entities=[rule_ent],
                        ledger_entries=[
                            LedgerEntrySpec(
                                event_id=ev_id,
                                agreement_id=agr_id,
                                engineer_id=eng_choice,
                                bucket="ENGINEER_CAPACITY_SOURCE",
                                credit_hours=hrs,
                            ),
                            LedgerEntrySpec(
                                event_id=ev_id,
                                agreement_id=agr_id,
                                engineer_id=eng_choice,
                                bucket=bucket,
                                realization_class=r_class,  # type: ignore[arg-type]
                                debit_hours=hrs,
                                economic_value=expected + Decimal("0.01"),
                                provenance_entity_uid=rule_uid,
                            ),
                        ],
                    ),
                    conn=pinned_conn,
                )
                assert not bad.valid
                assert bad.gl_code == "GL005"

            _check_parity()

            # 2-leg pipelined dry_run(commit=False) with economic_value=None stays fast
            ev_std = ev_by_tier["STANDARD"]
            samples_us: list[int] = []
            for _ in range(25):
                r_fast = engine.dry_run(
                    DryRunRequest(
                        tenant_id=tid,
                        commit=False,
                        ledger_entries=[
                            LedgerEntrySpec(
                                event_id=ev_std,
                                agreement_id=agr_id,
                                engineer_id="eng_hyp_a",
                                bucket="ENGINEER_CAPACITY_SOURCE",
                                credit_hours=Decimal("1.00"),
                            ),
                            LedgerEntrySpec(
                                event_id=ev_std,
                                agreement_id=agr_id,
                                engineer_id="eng_hyp_a",
                                bucket="VARIATION_DRAFT_OR_APPROVED",
                                realization_class="HARD_EXTERNAL_CASH",
                                debit_hours=Decimal("1.00"),
                                economic_value=None,
                                provenance_entity_uid=cl_base_uid,
                            ),
                        ],
                    ),
                    conn=pinned_conn,
                )
                assert r_fast.valid
                samples_us.append(r_fast.latency_us)
            samples_us.sort()
            assert samples_us[len(samples_us) // 2] < 5_000

        # Monetized multiset undo parity test:
        # Settle two batches on same event (1.00h @ STANDARD 210.50 and 1.00h @ override 255.25),
        # then prove reversing 1.00h @ 210.50 TWICE is blocked by multiset parity!
        ev_multi = ev_by_tier["STANDARD"]
        b1 = engine.dry_run(
            DryRunRequest(
                tenant_id=tid,
                commit=True,
                ledger_entries=[
                    LedgerEntrySpec(
                        event_id=ev_multi,
                        agreement_id=agr_id,
                        engineer_id="eng_hyp_a",
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        credit_hours=Decimal("1.00"),
                    ),
                    LedgerEntrySpec(
                        event_id=ev_multi,
                        agreement_id=agr_id,
                        engineer_id="eng_hyp_a",
                        bucket="VARIATION_DRAFT_OR_APPROVED",
                        realization_class="HARD_EXTERNAL_CASH",
                        debit_hours=Decimal("1.00"),
                        economic_value=None,
                        provenance_entity_uid=cl_base_uid,
                    ),
                ],
            )
        )
        b2 = engine.dry_run(
            DryRunRequest(
                tenant_id=tid,
                commit=True,
                ledger_entries=[
                    LedgerEntrySpec(
                        event_id=ev_multi,
                        agreement_id=agr_id,
                        engineer_id="eng_hyp_a",
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        credit_hours=Decimal("1.00"),
                    ),
                    LedgerEntrySpec(
                        event_id=ev_multi,
                        agreement_id=agr_id,
                        engineer_id="eng_hyp_a",
                        bucket="VARIATION_DRAFT_OR_APPROVED",
                        realization_class="HARD_EXTERNAL_CASH",
                        debit_hours=Decimal("1.00"),
                        economic_value=None,
                        provenance_entity_uid=cl_ov_uid,
                    ),
                ],
            )
        )
        assert b1.valid and b2.valid

        with pool.connection() as conn:
            with conn.cursor() as cur:
                set_tenant(cur, tid)
                rec_uid = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="rule_undo_receipt",
                    external_entity_ref="undo:multiset-1",
                    valid_window="[-infinity,infinity)",
                )
            conn.commit()

        # Reversal without rule_undo_receipt fails GL005
        no_rec_rev = engine.dry_run(
            DryRunRequest(
                tenant_id=tid,
                commit=False,
                ledger_entries=[
                    LedgerEntrySpec(
                        event_id=ev_multi,
                        agreement_id=agr_id,
                        engineer_id="eng_hyp_a",
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        debit_hours=Decimal("1.00"),
                    ),
                    LedgerEntrySpec(
                        event_id=ev_multi,
                        agreement_id=agr_id,
                        engineer_id="eng_hyp_a",
                        bucket="VARIATION_DRAFT_OR_APPROVED",
                        realization_class="HARD_EXTERNAL_CASH",
                        credit_hours=Decimal("1.00"),
                        economic_value=Decimal("210.50"),
                        provenance_entity_uid=cl_base_uid,
                    ),
                ],
            )
        )
        assert not no_rec_rev.valid
        assert no_rec_rev.gl_code == "GL005"

        # First reversal of (1.00h, 210.50) citing receipt_uid on BOTH legs succeeds
        rev1 = engine.dry_run(
            DryRunRequest(
                tenant_id=tid,
                commit=True,
                ledger_entries=[
                    LedgerEntrySpec(
                        event_id=ev_multi,
                        agreement_id=agr_id,
                        engineer_id="eng_hyp_a",
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        debit_hours=Decimal("1.00"),
                        provenance_entity_uid=rec_uid,
                    ),
                    LedgerEntrySpec(
                        event_id=ev_multi,
                        agreement_id=agr_id,
                        engineer_id="eng_hyp_a",
                        bucket="VARIATION_DRAFT_OR_APPROVED",
                        realization_class="HARD_EXTERNAL_CASH",
                        credit_hours=Decimal("1.00"),
                        economic_value=Decimal("210.50"),
                        provenance_entity_uid=rec_uid,
                    ),
                ],
            )
        )
        assert rev1.valid and rev1.committed

        # Second reversal attempting to reuse 210.50 instead of remaining 255.25 fails GL005!
        rev2_bad = engine.dry_run(
            DryRunRequest(
                tenant_id=tid,
                commit=True,
                ledger_entries=[
                    LedgerEntrySpec(
                        event_id=ev_multi,
                        agreement_id=agr_id,
                        engineer_id="eng_hyp_a",
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        debit_hours=Decimal("1.00"),
                        provenance_entity_uid=rec_uid,
                    ),
                    LedgerEntrySpec(
                        event_id=ev_multi,
                        agreement_id=agr_id,
                        engineer_id="eng_hyp_a",
                        bucket="VARIATION_DRAFT_OR_APPROVED",
                        realization_class="HARD_EXTERNAL_CASH",
                        credit_hours=Decimal("1.00"),
                        economic_value=Decimal("210.50"),
                        provenance_entity_uid=rec_uid,
                    ),
                ],
            )
        )
        assert not rev2_bad.valid
        assert rev2_bad.gl_code == "GL005"
        assert rev2_bad.detail is not None
        assert rev2_bad.detail["context"]["reason"] == "invalid_reversal_economic_value"

        # Exact remaining (1.00h, None -> resolves to 255.25!) reversal succeeds
        rev2_ok = engine.dry_run(
            DryRunRequest(
                tenant_id=tid,
                commit=True,
                ledger_entries=[
                    LedgerEntrySpec(
                        event_id=ev_multi,
                        agreement_id=agr_id,
                        engineer_id="eng_hyp_a",
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        debit_hours=Decimal("1.00"),
                        provenance_entity_uid=rec_uid,
                    ),
                    LedgerEntrySpec(
                        event_id=ev_multi,
                        agreement_id=agr_id,
                        engineer_id="eng_hyp_a",
                        bucket="VARIATION_DRAFT_OR_APPROVED",
                        realization_class="HARD_EXTERNAL_CASH",
                        credit_hours=Decimal("1.00"),
                        economic_value=None,
                        provenance_entity_uid=rec_uid,
                    ),
                ],
            )
        )
        assert rev2_ok.valid and rev2_ok.committed
    finally:
        pool.close()
        _cleanup_tenant(db_endpoints.control_dsn, tid)


def test_50_ticket_probe_multi_engineer_already_reversed_and_prepaid_restoration(
    db_endpoints: DbEndpoints,
) -> None:
    """Verify 50-ticket probe handles multi-engineer slices, prior undo reversals, & GL006 <50ms."""
    tid = "t_v011_probe"
    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(
            ccur,
            engineer_id="eng_pr_1",
            held_clearances=[],
            allowed_tenant_ids=[tid],
            loaded_hourly_cost="100.00",
        )
        seed_engineer(
            ccur,
            engineer_id="eng_pr_2",
            held_clearances=[],
            allowed_tenant_ids=[tid],
            loaded_hourly_cost="160.00",
        )

    pool = ConnectionCheckoutPool(db_endpoints.app_dsn, min_size=1, max_size=2)
    engine = SandboxEngine(pool)
    probe = BehavioralProbeRunner(pool)

    try:
        with pool.connection() as conn:
            with conn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid, currency_code="AUD")
                agr_id = seed_agreement(
                    cur,
                    tenant_id=tid,
                    external_agreement_ref="AGR-PROBE-01",
                    archetype="PREPAID_BLOCK",
                    prepaid_hours_cap="50.00",
                    ruleset_status="SDM_SIGNED_OFF",
                )
                cur.execute(
                    """
                    INSERT INTO graphlode.domain_entities (
                        tenant_id, external_system, external_entity_ref, entity_type,
                        schema_version, canonical_payload, valid_window
                    ) VALUES (
                        %s, 'odoo_ext', 'AGR-PROBE-01:cl-4.2', 'contract_clause',
                        '1.0.0', %s::jsonb, '[2026-01-01T00:00:00Z,2027-01-01T00:00:00Z)'::tstzrange
                    )
                    RETURNING entity_uid;
                    """,
                    (
                        tid,
                        json.dumps(
                            {
                                "external_agreement_ref": "AGR-PROBE-01",
                                "clause_code": "4.2",
                                "clause_category": "rate_card",
                                "rate_overrides": {"STANDARD": "300.00"},
                            }
                        ),
                    ),
                )
                crow = cur.fetchone()
                assert crow is not None
                clause_uid = uuid.UUID(str(crow[0]))
                rec_uid = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="rule_undo_receipt",
                    external_entity_ref="undo:probe-hist",
                    valid_window="[-infinity,infinity)",
                )

                ev_ids: list[uuid.UUID] = []
                for idx in range(50):
                    ev = seed_work_event(
                        cur,
                        tenant_id=tid,
                        agreement_id=agr_id,
                        external_event_ref=f"PR-{idx:03d}",
                        service_timestamp=f"2026-06-15T01:{idx % 60:02d}:00Z",
                    )
                    ev_ids.append(ev)
                    if idx == 0:
                        # Multi-engineer ticket: 1.00h eng_pr_1 ($100) + 1.00h eng_pr_2 ($160)
                        _seed_timesheet(
                            cur,
                            tenant_id=tid,
                            event_id=ev,
                            engineer_id="eng_pr_1",
                            hours="1.00",
                            ext_ref="ts-pr-0a",
                        )
                        _seed_timesheet(
                            cur,
                            tenant_id=tid,
                            event_id=ev,
                            engineer_id="eng_pr_2",
                            hours="1.00",
                            ext_ref="ts-pr-0b",
                        )
                    else:
                        _seed_timesheet(
                            cur,
                            tenant_id=tid,
                            event_id=ev,
                            engineer_id="eng_pr_1",
                            hours="1.00",
                            ext_ref=f"ts-pr-{idx}",
                        )
            conn.commit()

        # Settle ticket 0 with both engineers in COVERED_AYCE_DELIVERY
        r0 = engine.dry_run(
            DryRunRequest(
                tenant_id=tid,
                commit=True,
                ledger_entries=[
                    LedgerEntrySpec(
                        event_id=ev_ids[0],
                        agreement_id=agr_id,
                        engineer_id="eng_pr_1",
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        credit_hours=Decimal("1.00"),
                    ),
                    LedgerEntrySpec(
                        event_id=ev_ids[0],
                        agreement_id=agr_id,
                        engineer_id="eng_pr_2",
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        credit_hours=Decimal("1.00"),
                    ),
                    LedgerEntrySpec(
                        event_id=ev_ids[0],
                        agreement_id=agr_id,
                        engineer_id="eng_pr_1",
                        bucket="COVERED_AYCE_DELIVERY",
                        debit_hours=Decimal("1.00"),
                    ),
                    LedgerEntrySpec(
                        event_id=ev_ids[0],
                        agreement_id=agr_id,
                        engineer_id="eng_pr_2",
                        bucket="COVERED_AYCE_DELIVERY",
                        debit_hours=Decimal("1.00"),
                    ),
                ],
            )
        )
        assert r0.valid

        # Ticket 1: settled as variation, reversed via receipt, then re-settled as PREPAID_BLOCK
        r1a = engine.dry_run(
            DryRunRequest(
                tenant_id=tid,
                commit=True,
                ledger_entries=[
                    LedgerEntrySpec(
                        event_id=ev_ids[1],
                        agreement_id=agr_id,
                        engineer_id="eng_pr_1",
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        credit_hours=Decimal("1.00"),
                    ),
                    LedgerEntrySpec(
                        event_id=ev_ids[1],
                        agreement_id=agr_id,
                        engineer_id="eng_pr_1",
                        bucket="VARIATION_DRAFT_OR_APPROVED",
                        realization_class="HARD_EXTERNAL_CASH",
                        debit_hours=Decimal("1.00"),
                        economic_value=None,
                        provenance_entity_uid=clause_uid,
                    ),
                ],
            )
        )
        assert r1a.valid
        r1_rev = engine.dry_run(
            DryRunRequest(
                tenant_id=tid,
                commit=True,
                ledger_entries=[
                    LedgerEntrySpec(
                        event_id=ev_ids[1],
                        agreement_id=agr_id,
                        engineer_id="eng_pr_1",
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        debit_hours=Decimal("1.00"),
                        provenance_entity_uid=rec_uid,
                    ),
                    LedgerEntrySpec(
                        event_id=ev_ids[1],
                        agreement_id=agr_id,
                        engineer_id="eng_pr_1",
                        bucket="VARIATION_DRAFT_OR_APPROVED",
                        realization_class="HARD_EXTERNAL_CASH",
                        credit_hours=Decimal("1.00"),
                        economic_value=Decimal("300.00"),
                        provenance_entity_uid=rec_uid,
                    ),
                ],
            )
        )
        assert r1_rev.valid

        for idx in range(1, 50):
            rb = engine.dry_run(
                DryRunRequest(
                    tenant_id=tid,
                    commit=True,
                    ledger_entries=[
                        LedgerEntrySpec(
                            event_id=ev_ids[idx],
                            agreement_id=agr_id,
                            engineer_id="eng_pr_1",
                            bucket="ENGINEER_CAPACITY_SOURCE",
                            credit_hours=Decimal("1.00"),
                        ),
                        LedgerEntrySpec(
                            event_id=ev_ids[idx],
                            agreement_id=agr_id,
                            engineer_id="eng_pr_1",
                            bucket="PREPAID_BLOCK_BURNDOWN",
                            debit_hours=Decimal("1.00"),
                        ),
                    ],
                )
            )
            assert rb.valid

        with psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn:
            mconn.execute("VACUUM ANALYZE;")

        # Probe INTERCEPTED_SALARIED_HOURS with rate_multiplier=1.50 across all 50 settled tickets
        sal_rule = CandidateRuleSpec(
            rule_slug="salaried_intercept_v011",
            target_bucket="VARIATION_DRAFT_OR_APPROVED",
            target_realization_class="INTERCEPTED_SALARIED_HOURS",
            rate_multiplier=Decimal("1.50"),
            provenance_entity_uid=clause_uid,
        )
        report = probe.run_probe(ProbeRequest(tenant_id=tid, rule=sal_rule, sample_size=50))
        assert report.tickets_evaluated == 50
        assert report.candidate_constraint_failures_count == 0
        # Ticket 0: (1.00*100*1.50) + (1.00*160*1.50) = 150 + 240 = 390.00
        # Tickets 1..49 (49 tickets): 49 * (1.00*100*1.50) = 49 * 150 = 7350.00
        # Total = 7740.00
        assert report.delta_salaried_hours == Decimal("7740.00")

        # Also verify <50ms Node-1 (<95ms 2-vCPU CI) p95 on selective 10-ticket rule over 50 tickets
        with pool.connection() as conn:
            with conn.cursor() as cur:
                set_tenant(cur, tid)
                cur.execute(
                    "UPDATE graphlode.work_events SET priority_level = 'P2' "
                    "WHERE tenant_id = %s AND event_id = ANY(%s::uuid[]);",
                    (tid, ev_ids[:10]),
                )
            conn.commit()
        p2_sal_rule = CandidateRuleSpec(
            rule_slug="salaried_p2_v011",
            priority_levels=["P2"],
            target_bucket="VARIATION_DRAFT_OR_APPROVED",
            target_realization_class="INTERCEPTED_SALARIED_HOURS",
            rate_multiplier=Decimal("1.50"),
            provenance_entity_uid=clause_uid,
        )
        for _ in range(2):
            _ = probe.run_probe(ProbeRequest(tenant_id=tid, rule=p2_sal_rule, sample_size=50))
        t_start = time.perf_counter()
        rep_p2 = probe.run_probe(ProbeRequest(tenant_id=tid, rule=p2_sal_rule, sample_size=50))
        elapsed_ms = (time.perf_counter() - t_start) * 1000.0
        assert rep_p2.tickets_evaluated == 50
        assert rep_p2.tickets_matched_count == 10
        assert rep_p2.candidate_constraint_failures_count == 0
        import os
        import sys

        probe_budget = 50.0 if (os.cpu_count() or 2) >= 8 and sys.gettrace() is None else 95.0
        assert elapsed_ms < probe_budget, f"elapsed_ms={elapsed_ms:.2f}ms >= {probe_budget}ms"

        # Custom ProbeCandidateBatch with economic_value=None works cleanly
        custom_rep = probe.run_probe(
            ProbeRequest(
                tenant_id=tid,
                rule=CandidateRuleSpec(
                    rule_slug="cash_override_v011",
                    target_bucket="VARIATION_DRAFT_OR_APPROVED",
                    target_realization_class="HARD_EXTERNAL_CASH",
                    provenance_entity_uid=clause_uid,
                ),
                sample_size=2,
                candidate_batches=[
                    ProbeCandidateBatch(
                        event_id=ev_ids[49],
                        agreement_id=agr_id,
                        baseline_engineer_id="eng_pr_1",
                        baseline_prepaid_net_hours=Decimal("1.00"),
                        legs=[
                            LedgerEntrySpec(
                                event_id=ev_ids[49],
                                agreement_id=agr_id,
                                engineer_id="eng_pr_1",
                                bucket="ENGINEER_CAPACITY_SOURCE",
                                credit_hours=Decimal("1.00"),
                            ),
                            LedgerEntrySpec(
                                event_id=ev_ids[49],
                                agreement_id=agr_id,
                                engineer_id="eng_pr_1",
                                bucket="VARIATION_DRAFT_OR_APPROVED",
                                realization_class="HARD_EXTERNAL_CASH",
                                debit_hours=Decimal("1.00"),
                                economic_value=None,
                                provenance_entity_uid=clause_uid,
                            ),
                        ],
                    )
                ],
            )
        )
        assert custom_rep.candidate_constraint_failures_count == 0
        assert custom_rep.delta_hard_cash == Decimal("300.00")
    finally:
        pool.close()
        _cleanup_tenant(db_endpoints.control_dsn, tid)


def test_outbox_composite_transport_idempotency_and_undo_window(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    """Verify Advisories #7, #9, #10: CompositeOutboxTransport and outbox idempotency."""
    tid = "t_v011_obx"
    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(
            ccur,
            engineer_id="eng_obx_1",
            held_clearances=[],
            allowed_tenant_ids=[tid],
            loaded_hourly_cost="100.00",
        )

    pool = ConnectionCheckoutPool(db_endpoints.app_dsn, min_size=1, max_size=2)
    outbox_svc = OutboxService(db_endpoints.app_dsn, default_grace_seconds=0)
    odoo_client = OdooRpcClient(
        OdooRpcConfig(
            base_url="http://127.0.0.1:8069",
            allowed_origins=frozenset({"http://127.0.0.1:8069"}),
            api_key="dummy-key",
        )
    )
    composite = CompositeOutboxTransport(
        odoo_transport=ExternalOdooRpcTransport(odoo_client),
        spool_transport=LocalSpoolTransport(tmp_path),
    )
    worker = OutboxWorker(db_endpoints.app_dsn, composite)

    try:
        with pool.connection() as conn:
            with conn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid, currency_code="AUD")
                agr_id = seed_agreement(
                    cur,
                    tenant_id=tid,
                    external_agreement_ref="AGR-OBX-1",
                    ruleset_status="SDM_SIGNED_OFF",
                )
                ev1 = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref="TKT-ARCH-1",
                )
                ev2 = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref="TKT-ARCH-2",
                )
            conn.commit()

        # Advisory #10: Same-target duplicate idempotency_key returns existing ID; conflict -> GL005
        note_spool = OutboxNoteInput(
            event_id=ev1,
            agreement_id=agr_id,
            idempotency_key="idem-obx-1",
            target_system="archive_spool",
            target_model="helpdesk.ticket",
            target_record_ref="TKT-ARCH-1",
            note_body_md="Internal spool note",
            grace_seconds=0,
        )
        obx_id_1 = outbox_svc.enqueue_note(tenant_id=tid, tx_batch_id=None, note=note_spool)
        obx_id_dup = outbox_svc.enqueue_note(tenant_id=tid, tx_batch_id=None, note=note_spool)
        assert obx_id_1 == obx_id_dup

        with pytest.raises(EntitlementMismatchError) as exc_info:
            outbox_svc.enqueue_note(
                tenant_id=tid,
                tx_batch_id=None,
                note=note_spool.model_copy(update={"event_id": ev2}),
            )
        assert exc_info.value.detail.code == "GL005"
        assert exc_info.value.detail.context["reason"] == "outbox_idempotency_key_conflict"

        # Advisory #9: non-integer odoo_ext target_record_ref dead-letters on attempt 1!
        bad_odoo_note = OutboxNoteInput(
            event_id=ev2,
            agreement_id=agr_id,
            idempotency_key="idem-obx-bad-ref",
            target_system="odoo_ext",
            target_model="helpdesk.ticket",
            target_record_ref="TKT-NON-INT",
            note_body_md="Bad integer ref for odoo_ext",
            grace_seconds=0,
        )
        bad_obx_id = outbox_svc.enqueue_note(tenant_id=tid, tx_batch_id=None, note=bad_odoo_note)

        drain_res = worker.drain_tenant_batch(tid, limit=10)
        assert drain_res.claimed_count == 2
        assert drain_res.dispatched_count == 1
        assert drain_res.dead_lettered_count == 1

        with pool.connection() as conn, conn.cursor() as cur:
            set_tenant(cur, tid)
            cur.execute(
                "SELECT status, attempt_count FROM graphlode_ops.outbox_queue "
                "WHERE outbox_id = %s;",
                (bad_obx_id,),
            )
            st_row = cur.fetchone()
            assert st_row == ("DEAD_LETTER", 1)

        # Direct transport unit check
        no_odoo_comp = CompositeOutboxTransport(
            odoo_transport=None,
            spool_transport=LocalSpoolTransport(tmp_path),
        )
        claimed_sample = worker._claim_due_items(tid, 1)
        assert claimed_sample == []
        with pytest.raises(PermanentOutboxDeliveryError):
            no_odoo_comp.deliver(
                OutboxClaimedItem(
                    outbox_id=uuid.uuid4(),
                    tenant_id=tid,
                    event_id=ev2,
                    agreement_id=agr_id,
                    tx_batch_id=None,
                    rule_entity_uid=None,
                    idempotency_key="k",
                    target_system="odoo_ext",
                    target_model="helpdesk.ticket",
                    target_record_ref="12",
                    subtype_xmlid="mail.mt_note",
                    is_internal=True,
                    recipient_partner_ids=[],
                    email_to=None,
                    note_body_md="x",
                    attempt_count=1,
                    max_attempts=5,
                )
            )

        # Advisory #7: RuleUndoOrchestrator enforces max_undo_window_seconds
        undo_orch_strict = RuleUndoOrchestrator(pool, max_undo_window_seconds=60)
        prom = undo_orch_strict.promote_rule(
            RulePromoteRequest(
                tenant_id=tid,
                rule=CandidateRuleSpec(
                    rule_slug="ayce_window_test",
                    target_bucket="COVERED_AYCE_DELIVERY",
                ),
            )
        )
        assert prom.promoted and prom.rule_entity_uid is not None

        # Backdate tx_recorded_at by 120s via migrator connection to simulate expired undo window
        with psycopg.connect(db_endpoints.migrator_dsn, autocommit=False) as mconn:
            with mconn.cursor() as mcur:
                set_tenant(mcur, tid)
                mcur.execute(
                    """
                    UPDATE graphlode.domain_entities
                       SET tx_recorded_at = now() - interval '120 seconds'
                     WHERE tenant_id = %s AND entity_uid = %s;
                    """,
                    (tid, prom.rule_entity_uid),
                )
            mconn.commit()

        with pytest.raises(ValueError, match="Undo window expired"):
            undo_orch_strict.undo_rule(
                UndoRequest(tenant_id=tid, rule_entity_uid=prom.rule_entity_uid)
            )

        # Unbounded orchestrator still permits post-window retraction
        undo_orch_unbounded = RuleUndoOrchestrator(pool, max_undo_window_seconds=None)
        u_ok = undo_orch_unbounded.undo_rule(
            UndoRequest(tenant_id=tid, rule_entity_uid=prom.rule_entity_uid)
        )
        assert not u_ok.already_undone
    finally:
        pool.close()
        _cleanup_tenant(db_endpoints.control_dsn, tid)
