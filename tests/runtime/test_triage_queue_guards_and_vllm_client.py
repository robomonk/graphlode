"""Failing-first Phase 1 tests for 0008_triage_queue, provenance guards, rule guards, and vLLM."""

from __future__ import annotations

import http.server
import json
import math
import os
import shutil
import socket
import socketserver
import ssl
import tempfile
import threading
import time
import warnings
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from pydantic import ValidationError

from graphlode.adapters.embeddings import (
    DeterministicHashEmbeddingProvider,
    EmbeddingProvider,
    EmbeddingTransportError,
)
from graphlode.adapters.ingestion import IngestionCoordinator
from graphlode.adapters.models import (
    CanonicalAgreement,
    CanonicalContractClause,
    CanonicalIngestionBundle,
    CanonicalTenant,
    CanonicalWorkEvent,
)
from graphlode.db.errors import (
    EntitlementMismatchError,
    TenantContextError,
    WaiverExpiredError,
    map_psycopg_error,
)
from graphlode.runtime import (
    ElephantProposal,
    GoldfishVerdict,
    ProposedSinkLegSpec,
    RunbookUpsertSpec,
    VllmConfig,
    VllmEmbeddingProvider,
    VllmInferenceClient,
    VllmOriginSecurityError,
    VllmTransportError,
)
from graphlode.sandbox import (
    BehavioralProbeRunner,
    CandidateRuleSpec,
    ConnectionCheckoutPool,
    DeclarativeRuleGuards,
    ProbeRequest,
    SandboxEngine,
    matches_candidate_rule,
    parse_declarative_rule_guards,
)
from graphlode.sandbox.models import DryRunRequest, LedgerEntrySpec
from tests.conftest import (
    DbEndpoints,
    seed_agreement,
    seed_domain_entity,
    seed_engineer,
    seed_tenant,
    seed_work_event,
    set_tenant,
)


class _ToggleBgeEmbedder:
    """Stub 1024-dim semantic embedder supporting deterministic vectors and on-demand brownout."""

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls = 0

    @property
    def dimension(self) -> int:
        return 1024

    @property
    def model_id(self) -> str:
        return "bge-m3"

    def embed_texts(
        self,
        texts: Sequence[str],
        *,
        timeout_sec: float | None = None,
    ) -> list[list[float]]:
        _ = timeout_sec
        self.calls += 1
        if self.fail:
            raise EmbeddingTransportError("Simulated Node 2 vLLM brownout")
        out: list[list[float]] = []
        for idx, txt in enumerate(texts):
            v0 = 0.8 + (0.01 * ((len(txt) + idx) % 10))
            v1 = math.sqrt(max(0.0, 1.0 - (v0 * v0)))
            out.append([round(v0, 8), round(v1, 8)] + [0.0] * 1022)
        return out


def test_0008_triage_queue_six_table_invariant_rls_gl007_acls_fk_preservation_and_deprovision(
    db_endpoints: DbEndpoints,
    migrator_conn: psycopg.Connection[Any],
) -> None:
    with migrator_conn.cursor() as mcur:
        mcur.execute(
            """
            SELECT tablename
              FROM pg_catalog.pg_tables
             WHERE schemaname = 'graphlode'
             ORDER BY tablename;
            """
        )
        assert [r[0] for r in mcur.fetchall()] == [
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
            SELECT c.relrowsecurity, c.relforcerowsecurity
              FROM pg_catalog.pg_class c
              JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = 'graphlode_ops'
               AND c.relname = 'triage_queue';
            """
        )
        assert mcur.fetchone() == (True, True)

    tid_a = "tenant_tq_alpha"
    tid_b = "tenant_tq_bravo"

    pool = ConnectionCheckoutPool(db_endpoints.app_dsn, min_size=1, max_size=2)
    try:
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as aconn:
            with aconn.cursor() as cur:
                # Unset GUC -> 0 rows visible; INSERT fails with GL007
                cur.execute("SELECT count(*) FROM graphlode_ops.triage_queue;")
                assert cur.fetchone() == (0,)

                cur.execute("SAVEPOINT sp_unset_tq;")
                with pytest.raises(psycopg.Error) as exc_unset:
                    cur.execute(
                        """
                        INSERT INTO graphlode_ops.triage_queue (
                            tenant_id, queue_kind, idempotency_key, rule_slug, proposed_payload
                        ) VALUES (
                            'tenant_tq_alpha', 'HARNESS2_RULE_PROPOSAL', 'h2:r1', 'rule_one',
                            '{}'::jsonb
                        );
                        """
                    )
                assert isinstance(map_psycopg_error(exc_unset.value), TenantContextError)
                cur.execute("ROLLBACK TO SAVEPOINT sp_unset_tq; RELEASE SAVEPOINT sp_unset_tq;")

                seed_tenant(cur, tenant_id=tid_a)
                agr_a1 = seed_agreement(
                    cur,
                    tenant_id=tid_a,
                    external_agreement_ref="AGR-TQ-1",
                    valid_window="[2026-01-01T00:00:00Z,2026-07-01T00:00:00Z)",
                )
                evt_a = seed_work_event(
                    cur,
                    tenant_id=tid_a,
                    agreement_id=agr_a1,
                    external_event_ref="TKT-TQ-1",
                    service_timestamp="2026-06-15T10:00:00Z",
                )

                # Valid event-scoped & rule-scoped inserts
                cur.execute(
                    """
                    INSERT INTO graphlode_ops.triage_queue (
                        tenant_id, queue_kind, idempotency_key, event_id, agreement_id,
                        proposed_payload
                    ) VALUES (
                        %s, 'EGM_CHECK_REQUIRED', 'egm:1', %s, %s, '{"reason":"critic"}'::jsonb
                    );
                    """,
                    (tid_a, evt_a, agr_a1),
                )
                cur.execute(
                    """
                    INSERT INTO graphlode_ops.triage_queue (
                        tenant_id, queue_kind, idempotency_key, rule_slug, proposed_payload
                    ) VALUES (
                        %s, 'HARNESS2_RULE_PROPOSAL', 'h2:r1', 'rule_one', '{"rule":{}}'::jsonb
                    );
                    """,
                    (tid_a,),
                )

                # Tightened CHECK: HARNESS2 cannot set event_id; EGM cannot set rule_slug
                cur.execute("SAVEPOINT sp_bad_chk1;")
                with pytest.raises(psycopg.errors.CheckViolation):
                    cur.execute(
                        """
                        INSERT INTO graphlode_ops.triage_queue (
                            tenant_id, queue_kind, idempotency_key, event_id, rule_slug,
                            proposed_payload
                        ) VALUES (
                            %s, 'HARNESS2_RULE_PROPOSAL', 'h2:bad', %s, 'rule_bad', '{}'::jsonb
                        );
                        """,
                        (tid_a, evt_a),
                    )
                cur.execute("ROLLBACK TO SAVEPOINT sp_bad_chk1; RELEASE SAVEPOINT sp_bad_chk1;")

                cur.execute("SAVEPOINT sp_bad_chk2;")
                with pytest.raises(psycopg.errors.CheckViolation):
                    cur.execute(
                        """
                        INSERT INTO graphlode_ops.triage_queue (
                            tenant_id, queue_kind, idempotency_key, event_id, agreement_id,
                            rule_slug, proposed_payload
                        ) VALUES (
                            %s, 'EGM_CHECK_REQUIRED', 'egm:bad', %s, %s, 'rule_bad', '{}'::jsonb
                        );
                        """,
                        (tid_a, evt_a, agr_a1),
                    )
                cur.execute("ROLLBACK TO SAVEPOINT sp_bad_chk2; RELEASE SAVEPOINT sp_bad_chk2;")

                # DELETE denied for graphlode_app
                cur.execute("SAVEPOINT sp_no_del;")
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    cur.execute(
                        "DELETE FROM graphlode_ops.triage_queue WHERE tenant_id = %s;",
                        (tid_a,),
                    )
                cur.execute("ROLLBACK TO SAVEPOINT sp_no_del; RELEASE SAVEPOINT sp_no_del;")

                # Cross-tenant RLS isolation
                seed_tenant(cur, tenant_id=tid_b)
                cur.execute("SELECT count(*) FROM graphlode_ops.triage_queue;")
                assert cur.fetchone() == (0,)
            aconn.commit()

        # graphlode_control has zero direct table access on graphlode_ops.triage_queue
        with psycopg.connect(db_endpoints.control_dsn, autocommit=False) as cconn:
            with cconn.cursor() as ccur, pytest.raises(psycopg.errors.InsufficientPrivilege):
                ccur.execute("SELECT count(*) FROM graphlode_ops.triage_queue;")
            cconn.rollback()

        # Re-ingesting work_event TKT-TQ-1 pointing to a new agreement AGR-TQ-2 MUST preserve
        # work_events.agreement_id == agr_a1 when referenced ONLY by graphlode_ops.triage_queue!
        coord = IngestionCoordinator(pool, control_dsn=db_endpoints.control_dsn)
        reingest_bundle = CanonicalIngestionBundle(
            external_system="odoo_ext",
            tenants=[
                CanonicalTenant(
                    tenant_id=tid_a,
                    external_system="odoo_ext",
                    external_tenant_ref=f"partner:{tid_a}",
                    commercial_partner_id="100",
                    currency_code="AUD",
                    work_calendar_code="ANZ_MON_FRI",
                    timezone_iana="Australia/Sydney",
                )
            ],
            agreements=[
                CanonicalAgreement(
                    tenant_id=tid_a,
                    external_system="odoo_ext",
                    external_agreement_ref="AGR-TQ-2",
                    archetype="AYCE",
                    valid_from=datetime(2026, 6, 1, tzinfo=UTC),
                    valid_to=datetime(2027, 1, 1, tzinfo=UTC),
                    monthly_mrr=Decimal("5000.00"),
                    target_ehr_floor=Decimal("150.00"),
                    rate_card_matrix={"STANDARD": Decimal("200.00")},
                )
            ],
            work_events=[
                CanonicalWorkEvent(
                    tenant_id=tid_a,
                    external_system="odoo_ext",
                    external_source_model="helpdesk.ticket",
                    external_event_ref="TKT-TQ-1",
                    external_agreement_ref="AGR-TQ-2",
                    priority_level="P3",
                    service_timestamp=datetime(2026, 6, 15, 10, 0, tzinfo=UTC),
                    escalation_tier="L2",
                )
            ],
        )
        res = coord.ingest_bundle(reingest_bundle, sync_engineers=False)
        assert res.work_events_upserted == 1

        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as aconn:
            with aconn.cursor() as cur:
                set_tenant(cur, tid_a)
                cur.execute(
                    """
                    SELECT agreement_id, escalation_tier
                      FROM graphlode.work_events
                     WHERE tenant_id = %s AND event_id = %s;
                    """,
                    (tid_a, evt_a),
                )
                assert cur.fetchone() == (agr_a1, "L2")
            aconn.rollback()
    finally:
        pool.close()
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            for t in (tid_a, tid_b):
                ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (t,))

    with migrator_conn.cursor() as mcur:
        mcur.execute(
            "SELECT count(*) FROM graphlode_ops.triage_queue WHERE tenant_id IN (%s, %s);",
            (tid_a, tid_b),
        )
        assert mcur.fetchone() == (0,)


def test_fn_verify_conservation_batch_gl004_internal_author_and_gl005_provenance_allowlist(
    db_endpoints: DbEndpoints,
) -> None:
    tid = "tenant_prov_guard"
    eng_id = "eng_prov_guard_1"
    pool = ConnectionCheckoutPool(db_endpoints.app_dsn, min_size=1, max_size=2)
    sbx = SandboxEngine(pool=pool)

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(ccur, engineer_id=eng_id)

    try:
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as aconn:
            with aconn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid)
                agr_id = seed_agreement(
                    cur,
                    tenant_id=tid,
                    ruleset_status="SDM_SIGNED_OFF",
                    valid_window="[2026-01-01T00:00:00Z,2027-01-01T00:00:00Z)",
                )
                evt_id = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    service_timestamp="2026-06-15T09:00:00Z",
                )
                # 1. Legacy waiver fixture omitting author_is_internal_staff -> MUST PASS
                legacy_waiver_uid = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="waiver",
                    external_entity_ref="wv-legacy",
                    valid_window="[2026-06-01T00:00:00Z,2026-07-01T00:00:00Z)",
                )
                # 2. Internal-staff waiver -> MUST PASS
                cur.execute(
                    """
                    INSERT INTO graphlode.domain_entities (
                        tenant_id, external_system, external_entity_ref, entity_type,
                        schema_version, canonical_payload, valid_window
                    ) VALUES (
                        %s, 'odoo_ext', 'wv-internal', 'waiver',
                        '1.0.0', '{"author_is_internal_staff": true}'::jsonb,
                        '[2026-06-01T00:00:00Z,2026-07-01T00:00:00Z)'::tstzrange
                    ) RETURNING entity_uid;
                    """,
                    (tid,),
                )
                row_int = cur.fetchone()
                assert row_int is not None
                internal_waiver_uid = row_int[0]

                # 3. Spoofed external-author waiver -> MUST FAIL GL004
                cur.execute(
                    """
                    INSERT INTO graphlode.domain_entities (
                        tenant_id, external_system, external_entity_ref, entity_type,
                        schema_version, canonical_payload, valid_window
                    ) VALUES (
                        %s, 'odoo_ext', 'wv-spoof', 'waiver',
                        '1.0.0', '{"author_is_internal_staff": false}'::jsonb,
                        '[2026-06-01T00:00:00Z,2026-07-01T00:00:00Z)'::tstzrange
                    ) RETURNING entity_uid;
                    """,
                    (tid,),
                )
                row_spoof = cur.fetchone()
                assert row_spoof is not None
                spoof_waiver_uid = row_spoof[0]

                # 4. Ineligible entity_types -> MUST FAIL GL005
                ineligible_uids: dict[str, Any] = {}
                for etype in ("chatter_message", "timesheet_entry", "runbook", "x_studio_mapping"):
                    ineligible_uids[etype] = seed_domain_entity(
                        cur,
                        tenant_id=tid,
                        entity_type=etype,
                        external_entity_ref=f"bad-{etype}",
                        valid_window="[2026-01-01T00:00:00Z,2027-01-01T00:00:00Z)",
                    )

                # 5. Eligible forward entity_types pass; rule_undo_receipt valid on reversals only
                eligible_uids: dict[str, Any] = {}
                for etype in ("contract_clause", "rule_revision"):
                    eligible_uids[etype] = seed_domain_entity(
                        cur,
                        tenant_id=tid,
                        entity_type=etype,
                        external_entity_ref=f"ok-{etype}",
                        valid_window="[2026-01-01T00:00:00Z,2027-01-01T00:00:00Z)",
                    )
                undo_receipt_uid = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="rule_undo_receipt",
                    external_entity_ref="ok-rule_undo_receipt",
                    valid_window="[-infinity,infinity)",
                )
            aconn.commit()

        def _make_req(prov_uid: Any, *, commit: bool = False) -> DryRunRequest:
            return DryRunRequest(
                tenant_id=tid,
                commit=commit,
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
                        bucket="QBR_GOODWILL_LEDGER",
                        realization_class="QBR_GOODWILL_MEMO",
                        debit_hours=Decimal("2.00"),
                        economic_value=Decimal("660.00"),
                        provenance_entity_uid=prov_uid,
                    ),
                ],
            )

        assert sbx.dry_run(_make_req(legacy_waiver_uid)).valid is True
        assert sbx.dry_run(_make_req(internal_waiver_uid)).valid is True
        for ok_uid in eligible_uids.values():
            assert sbx.dry_run(_make_req(ok_uid)).valid is True

        # rule_undo_receipt rejected on forward debit, accepted on credit reversal
        r_rec_fwd = sbx.dry_run(_make_req(undo_receipt_uid))
        assert r_rec_fwd.valid is False
        assert r_rec_fwd.gl_code == EntitlementMismatchError.CODE
        assert r_rec_fwd.detail is not None
        assert r_rec_fwd.detail["context"]["reason"] == "ineligible_provenance_entity_type"

        assert sbx.dry_run(_make_req(internal_waiver_uid, commit=True)).valid is True
        r_rec_rev = sbx.dry_run(
            DryRunRequest(
                tenant_id=tid,
                commit=False,
                ledger_entries=[
                    LedgerEntrySpec(
                        event_id=evt_id,
                        agreement_id=agr_id,
                        engineer_id=eng_id,
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        debit_hours=Decimal("2.00"),
                        provenance_entity_uid=undo_receipt_uid,
                    ),
                    LedgerEntrySpec(
                        event_id=evt_id,
                        agreement_id=agr_id,
                        engineer_id=eng_id,
                        bucket="QBR_GOODWILL_LEDGER",
                        realization_class="QBR_GOODWILL_MEMO",
                        credit_hours=Decimal("2.00"),
                        economic_value=Decimal("660.00"),
                        provenance_entity_uid=undo_receipt_uid,
                    ),
                ],
            )
        )
        assert r_rec_rev.valid is True

        r_spoof = sbx.dry_run(_make_req(spoof_waiver_uid))
        assert r_spoof.valid is False
        assert r_spoof.gl_code == WaiverExpiredError.CODE

        for etype, bad_uid in ineligible_uids.items():
            r_bad = sbx.dry_run(_make_req(bad_uid))
            assert r_bad.valid is False, f"Expected {etype} to fail GL005"
            assert r_bad.gl_code == EntitlementMismatchError.CODE
            assert r_bad.detail is not None
            assert r_bad.detail["context"]["reason"] == "ineligible_provenance_entity_type"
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


def test_declarative_rule_guards_eager_zero_cohort_validation_and_archetype_matching(
    db_endpoints: DbEndpoints,
) -> None:
    # Metadata owner/notes permitted; unknown keys or max < min forbidden
    guards = parse_declarative_rule_guards(
        {
            "min_hours": "2.00",
            "max_hours": "8.00",
            "excluded_ci_tags": ["ci:sandbox"],
            "agreement_archetypes": ["AYCE"],
            "owner": "sdm@msp.example",
            "notes": "Approved Week-1",
        }
    )
    assert isinstance(guards, DeclarativeRuleGuards)
    assert guards.min_hours == Decimal("2.00")
    assert guards.owner == "sdm@msp.example"

    with pytest.raises(ValidationError):
        parse_declarative_rule_guards({"eval_code": "__import__('os')"})

    with pytest.raises(ValidationError):
        parse_declarative_rule_guards({"min_hours": "5.00", "max_hours": "2.00"})

    tid = "tenant_probe_guards"
    eng_id = "eng_probe_guards_1"
    pool = ConnectionCheckoutPool(db_endpoints.app_dsn, min_size=1, max_size=2)
    probe = BehavioralProbeRunner(pool=pool)

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(ccur, engineer_id=eng_id)

    try:
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as aconn:
            with aconn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid)
                clause_uid = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="contract_clause",
                    external_entity_ref="cl-probe-1",
                    valid_window="[2026-01-01T00:00:00Z,2027-01-01T00:00:00Z)",
                )
            aconn.commit()

        # Eager validation MUST fire even on 0-ticket tenant cohort!
        bad_rule = CandidateRuleSpec(
            rule_slug="bad_zero_cohort_rule",
            target_bucket="VARIATION_DRAFT_OR_APPROVED",
            target_realization_class="HARD_EXTERNAL_CASH",
            provenance_entity_uid=clause_uid,
            rule_payload={"unknown_exec": "1"},
        )
        with pytest.raises(ValidationError):
            probe.run_probe(ProbeRequest(tenant_id=tid, rule=bad_rule))

        # Now seed two settled tickets: one AYCE 3.00h matching, one TM 3.00h excluded by archetype,
        # and one AYCE 3.00h excluded by ci:sandbox tag
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as aconn:
            with aconn.cursor() as cur:
                set_tenant(cur, tid)
                agr_ayce = seed_agreement(
                    cur,
                    tenant_id=tid,
                    external_agreement_ref="AGR-AYCE",
                    archetype="AYCE",
                    ruleset_status="SDM_SIGNED_OFF",
                )
                agr_tm = seed_agreement(
                    cur,
                    tenant_id=tid,
                    external_agreement_ref="AGR-TM",
                    archetype="TM",
                    ruleset_status="SDM_SIGNED_OFF",
                )
                ev_match = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_ayce,
                    external_event_ref="TKT-MATCH",
                    priority_level="P3",
                )
                ev_tm = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_tm,
                    external_event_ref="TKT-TM",
                    priority_level="P3",
                )
                ev_excl_ci = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_ayce,
                    external_event_ref="TKT-SANDBOX",
                    priority_level="P3",
                )
                for ev_id, cis in (
                    (ev_match, ["ci:ad-prod"]),
                    (ev_tm, ["ci:ad-prod"]),
                    (ev_excl_ci, ["ci:ad-prod", "ci:sandbox"]),
                ):
                    cur.execute(
                        """
                        UPDATE graphlode.work_events
                           SET escalation_tier = 'L3',
                               ci_asset_refs = %s::text[]
                         WHERE tenant_id = %s AND event_id = %s;
                        """,
                        (cis, tid, ev_id),
                    )
                for ev_id, a_id in ((ev_match, agr_ayce), (ev_tm, agr_tm), (ev_excl_ci, agr_ayce)):
                    b_id = uuid4()
                    cur.execute(
                        """
                        INSERT INTO graphlode.conservation_ledger (
                            tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                            engineer_id, bucket, realization_class, debit_hours, credit_hours,
                            economic_value, provenance_entity_uid, prev_hash, row_hash
                        ) VALUES
                            (%s, %s, 0, %s, %s, %s, 'ENGINEER_CAPACITY_SOURCE', NULL,
                             0.00, 3.00, 0.00, NULL, repeat('0', 64), repeat('0', 64)),
                            (%s, %s, 0, %s, %s, %s, 'COVERED_AYCE_DELIVERY', NULL,
                             3.00, 0.00, 0.00, NULL, repeat('0', 64), repeat('0', 64));
                        """,
                        (b_id, tid, ev_id, a_id, eng_id, b_id, tid, ev_id, a_id, eng_id),
                    )
            aconn.commit()

        good_rule = CandidateRuleSpec(
            rule_slug="ayce_l3_only_rule",
            priority_levels=["P3"],
            escalation_tiers=["L3"],
            target_bucket="VARIATION_DRAFT_OR_APPROVED",
            target_realization_class="HARD_EXTERNAL_CASH",
            provenance_entity_uid=clause_uid,
            rule_payload={
                "min_hours": "2.00",
                "max_hours": "4.00",
                "excluded_ci_tags": ["ci:sandbox"],
                "agreement_archetypes": ["AYCE"],
                "owner": "sdm@msp.example",
            },
        )
        rep = probe.run_probe(ProbeRequest(tenant_id=tid, rule=good_rule))
        assert rep.tickets_evaluated == 3
        assert rep.tickets_matched_count == 1
        assert rep.candidate_constraint_failures_count == 0
        assert rep.previously_approved_broken == 1
        by_ref = {it.external_event_ref: it.matched_rule for it in rep.items}
        assert by_ref == {"TKT-MATCH": True, "TKT-TM": False, "TKT-SANDBOX": False}

        assert (
            matches_candidate_rule(
                priority_level="P3",
                escalation_tier="L3",
                rate_tier="STANDARD",
                ci_asset_refs=["ci:ad-prod"],
                external_source_model="helpdesk.ticket",
                net_hours=Decimal("1.50"),
                agreement_archetype="AYCE",
                rule=good_rule,
            )
            is False
        )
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


def test_embedding_transport_error_fallback_non_downgrade_reembedding_and_runbook_upsert(
    db_endpoints: DbEndpoints,
) -> None:
    hash_emb: EmbeddingProvider = DeterministicHashEmbeddingProvider(dimension=1024)
    assert hash_emb.model_id == "blake2b-hash-v1"
    assert len(hash_emb.embed_texts(["firewall failover"], timeout_sec=0.05)[0]) == 1024

    tid = "tenant_reembed_safe"
    toggle_emb = _ToggleBgeEmbedder(fail=True)
    pool = ConnectionCheckoutPool(db_endpoints.app_dsn, min_size=1, max_size=2)
    coord = IngestionCoordinator(pool, embedding_provider=toggle_emb)

    bundle = CanonicalIngestionBundle(
        external_system="odoo_ext",
        tenants=[
            CanonicalTenant(
                tenant_id=tid,
                external_system="odoo_ext",
                external_tenant_ref=f"partner:{tid}",
                commercial_partner_id="200",
                currency_code="AUD",
                work_calendar_code="ANZ_MON_FRI",
                timezone_iana="Australia/Sydney",
            )
        ],
        agreements=[
            CanonicalAgreement(
                tenant_id=tid,
                external_system="odoo_ext",
                external_agreement_ref="AGR-EMB-1",
                archetype="AYCE",
                valid_from=datetime(2026, 1, 1, tzinfo=UTC),
                monthly_mrr=Decimal("4000.00"),
                target_ehr_floor=Decimal("140.00"),
                rate_card_matrix={"STANDARD": Decimal("180.00")},
            )
        ],
        clauses=[
            CanonicalContractClause(
                tenant_id=tid,
                external_system="odoo_ext",
                external_clause_ref="AGR-EMB-1:clause:4.2",
                external_agreement_ref="AGR-EMB-1",
                clause_code="4.2",
                clause_category="scope_exclusion",
                language="en",
                valid_from=datetime(2026, 1, 1, tzinfo=UTC),
                sanitized_text="Active Directory forest migration is excluded from AYCE.",
            )
        ],
    )

    try:
        # 1. Brownout during initial ingest -> falls back to blake2b-hash-v1 and stamps basis
        res1 = coord.ingest_bundle(bundle, sync_engineers=False)
        assert res1.clauses_extracted == 1

        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as aconn:
            with aconn.cursor() as cur:
                set_tenant(cur, tid)
                cur.execute(
                    """
                    SELECT entity_uid, canonical_payload->>'embedding_model', embedding::text
                      FROM graphlode.domain_entities
                     WHERE tenant_id = %s AND entity_type = 'contract_clause'
                       AND tx_superseded_at IS NULL;
                    """,
                    (tid,),
                )
                row1 = cur.fetchone()
                assert row1 is not None
                uid_1, model_1, vec_1 = row1
                assert model_1 == "blake2b-hash-v1"
            aconn.rollback()

        # 2. Node 2 recovers (fail=False) -> re-ingesting unchanged clause upgrades vector in place
        # to 'bge-m3' with ZERO supersession and ZERO :SUPERSEDES edges!
        toggle_emb.fail = False
        coord.ingest_bundle(bundle, sync_engineers=False)

        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as aconn:
            with aconn.cursor() as cur:
                set_tenant(cur, tid)
                cur.execute(
                    """
                    SELECT entity_uid, canonical_payload->>'embedding_model', embedding::text
                      FROM graphlode.domain_entities
                     WHERE tenant_id = %s AND entity_type = 'contract_clause'
                       AND tx_superseded_at IS NULL;
                    """,
                    (tid,),
                )
                row2 = cur.fetchone()
                assert row2 is not None
                uid_2, model_2, vec_2 = row2
                assert uid_2 == uid_1
                assert model_2 == "bge-m3"
                assert vec_2 != vec_1

                cur.execute(
                    """
                    SELECT count(*)
                      FROM graphlode.domain_entities
                     WHERE tenant_id = %s AND entity_type = 'contract_clause';
                    """,
                    (tid,),
                )
                assert cur.fetchone() == (1,)
            aconn.rollback()

        # 3. Node 2 browns out again (fail=True) -> MUST NOT downgrade existing 'bge-m3' vector!
        toggle_emb.fail = True
        coord.ingest_bundle(bundle, sync_engineers=False)

        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as aconn:
            with aconn.cursor() as cur:
                set_tenant(cur, tid)
                cur.execute(
                    """
                    SELECT entity_uid, canonical_payload->>'embedding_model', embedding::text
                      FROM graphlode.domain_entities
                     WHERE tenant_id = %s AND entity_type = 'contract_clause'
                       AND tx_superseded_at IS NULL;
                    """,
                    (tid,),
                )
                row3 = cur.fetchone()
                assert row3 == (uid_1, "bge-m3", vec_2)
            aconn.rollback()

        # 4. Unified runbook upsert + superseded [:AFFECTS_CI] edge pruning
        toggle_emb.fail = False
        rb_v1 = RunbookUpsertSpec(
            external_runbook_ref="rb-fw-01",
            title="Core Firewall Failover",
            steps_md="1. Check HA state.",
            applicable_ci_refs=["ci:fw-old", "ci:fw-shared"],
            valid_from=datetime(2026, 1, 1, tzinfo=UTC),
        )
        up1, unch1, mod_used1 = coord.upsert_runbook_entities(
            tid, [rb_v1.model_dump(mode="python")]
        )
        assert (up1, unch1, mod_used1) == (1, 0, "bge-m3")

        # Unchanged re-upsert -> unchanged_count == 1
        up2, unch2, _ = coord.upsert_runbook_entities(tid, [rb_v1.model_dump(mode="python")])
        assert (up2, unch2) == (0, 1)

        # Updated CI refs -> supersedes old runbook and prunes stale ci:fw-old [:AFFECTS_CI] edge
        rb_v2 = rb_v1.model_copy(
            update={
                "steps_md": "1. Check HA state.\n2. Flip VIP.",
                "applicable_ci_refs": ["ci:fw-new"],
            }
        )
        up3, unch3, _ = coord.upsert_runbook_entities(tid, [rb_v2.model_dump(mode="python")])
        assert (up3, unch3) == (1, 0)

        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as aconn:
            with aconn.cursor() as cur:
                set_tenant(cur, tid)
                cur.execute(
                    """
                    SELECT * FROM graphlode.exec_cypher(
                        'MATCH (rb:Runbook)-[:AFFECTS_CI]->(ci:CIAsset) '
                        'RETURN {uid: rb.entity_uid, ci: ci.ci_ref}',
                        '{}'::ag_catalog.agtype
                    );
                    """
                )
                ci_edges = [json.loads(str(r[0]).split("::", 1)[0]) for r in cur.fetchall()]
                assert [e["ci"] for e in ci_edges] == ["ci:fw-new"]

                cur.execute(
                    """
                    SELECT * FROM graphlode.exec_cypher(
                        'MATCH (c:Runbook)-[e:SUPERSEDES]->(p:Runbook) RETURN count(e)',
                        '{}'::ag_catalog.agtype
                    );
                    """
                )
                sup_row = cur.fetchone()
                assert sup_row is not None
                assert int(str(sup_row[0]).split("::", 1)[0]) == 1
            aconn.rollback()
    finally:
        pool.close()
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))


def test_vllm_clients_ssrf_ipv6_uds_sun_path_tls_teardown_and_nonblocking_50ms_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. VllmConfig.from_env checks
    for k in (
        "GRAPHLODE_VLLM_BASE_URL",
        "GRAPHLODE_VLLM_UDS",
        "GRAPHLODE_VLLM_ALLOWED_ORIGINS",
        "GRAPHLODE_VLLM_API_KEY",
    ):
        monkeypatch.delenv(k, raising=False)
    assert VllmConfig.from_env() is None

    monkeypatch.setenv("GRAPHLODE_VLLM_BASE_URL", "http://127.0.0.1:18080")
    monkeypatch.setenv("GRAPHLODE_VLLM_ALLOWED_ORIGINS", "http://127.0.0.1:18080")
    cfg_env = VllmConfig.from_env(runtime_dir=Path("/tmp"))
    assert cfg_env is not None
    assert cfg_env.base_url == "http://127.0.0.1:18080"

    # 2. Origin, userinfo, sub-path, DNS-rebinding & IPv6 metadata blocks
    for bad_url in (
        "ftp://vllm.internal:8000",
        "https://user:pw@vllm.internal:8000",
        "https://vllm.internal:8000/v1",
        "https://vllm.internal:8000?x=1",
    ):
        with pytest.raises(VllmOriginSecurityError):
            VllmInferenceClient(
                VllmConfig(
                    base_url=bad_url, allowed_origins=frozenset({"https://vllm.internal:8000"})
                )
            )

    with pytest.raises(VllmOriginSecurityError):
        VllmInferenceClient(
            VllmConfig(
                base_url="https://evil.internal:8000",
                allowed_origins=frozenset({"https://vllm.internal:8000"}),
            )
        )

    for blocked_ip in (
        "127.0.0.1",
        "::ffff:127.0.0.1",
        "169.254.169.254",
        "::ffff:169.254.169.254",
        "64:ff9b::a9fe:a9fe",
        "100.100.100.200",
        "fe80::1",
        "fd00:ec2::254",
    ):
        fake_res = lambda host, port, *_a, _ip=blocked_ip: [  # noqa: E731
            (
                socket.AF_INET6 if ":" in _ip else socket.AF_INET,
                socket.SOCK_STREAM,
                6,
                "",
                (_ip, port),
            )
        ]
        cli_blocked = VllmEmbeddingProvider(
            VllmConfig(
                base_url="https://vllm.vlan.internal:8000",
                allowed_origins=frozenset({"https://vllm.vlan.internal:8000"}),
            ),
            addrinfo_resolver=fake_res,
        )
        with pytest.raises(VllmOriginSecurityError):
            cli_blocked.embed_texts(["probe"])

    # Cleartext http:// on non-loopback origin is rejected by default
    with pytest.raises(VllmOriginSecurityError):
        VllmEmbeddingProvider(
            VllmConfig(
                base_url="http://vllm.vlan.internal:8000",
                allowed_origins=frozenset({"http://vllm.vlan.internal:8000"}),
            )
        )

    # 3. In-process HTTP stub testing chat_json, embed_texts, 302 block, overflow, NaN, bad dim
    state: dict[str, Any] = {"mode": "ok"}

    class _VllmHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            _ = (fmt, args)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            mode = state["mode"]
            if mode == "redirect":
                self.send_response(302)
                self.send_header("Location", "http://169.254.169.254/latest/meta-data")
                self.end_headers()
                return
            if mode == "http500":
                self.send_response(500)
                self.end_headers()
                self.wfile.write(b"gpu error")
                return
            if mode == "overflow":
                payload = b"x" * 65536
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            if self.path == "/v1/chat/completions":
                content = json.dumps(
                    {"verdict": "SUCCESS", "cited_entity_uids": [], "rationale": "ok"}
                )
                resp_bytes = json.dumps(
                    {"choices": [{"message": {"content": f"```json\n{content}\n```"}}]}
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp_bytes)))
                self.end_headers()
                self.wfile.write(resp_bytes)
                return
            if self.path == "/v1/embeddings":
                inputs = body["input"]
                if mode == "bad_dim":
                    data = [{"index": 0, "embedding": [1.0, 2.0]}]
                elif mode == "nan":
                    raw = '{"data":[{"index":0,"embedding":[NaN' + (",0.0" * 1023) + "]}]}"
                    raw_b = raw.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw_b)))
                    self.end_headers()
                    self.wfile.write(raw_b)
                    return
                else:
                    # Return reversed index order + 1 zero-norm vector to test sorting & L2 norm
                    data = []
                    for i in reversed(range(len(inputs))):
                        vec = [0.0] * 1024 if i == 1 else ([3.0, 4.0] + [0.0] * 1022)
                        data.append({"index": i, "embedding": vec})
                resp_bytes = json.dumps({"data": data}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp_bytes)))
                self.end_headers()
                self.wfile.write(resp_bytes)

    tcp_srv = socketserver.TCPServer(("127.0.0.1", 0), _VllmHandler)
    port = tcp_srv.server_address[1]
    t_tcp = threading.Thread(target=tcp_srv.serve_forever, daemon=True)
    t_tcp.start()

    try:
        origin = f"http://127.0.0.1:{port}"
        cfg_tcp = VllmConfig(
            base_url=origin,
            allowed_origins=frozenset({origin}),
            api_key="tok_secret",
            max_response_bytes=32768,
        )
        chat_cli = VllmInferenceClient(cfg_tcp)
        emb_cli = VllmEmbeddingProvider(cfg_tcp)

        parsed_chat = chat_cli.chat_json(system_prompt="sys", user_prompt="usr")
        assert parsed_chat["verdict"] == "SUCCESS"

        vecs = emb_cli.embed_texts(["first", "zero"])
        assert len(vecs) == 2
        assert pytest.approx(vecs[0][0], rel=1e-6) == 0.6
        assert pytest.approx(vecs[0][1], rel=1e-6) == 0.8
        assert vecs[1][0] == 1.0 and vecs[1][1] == 0.0

        state["mode"] = "redirect"
        with pytest.raises(VllmOriginSecurityError):
            chat_cli.chat_json(system_prompt="s", user_prompt="u")

        state["mode"] = "http500"
        with pytest.raises(VllmTransportError):
            emb_cli.embed_texts(["a"])

        state["mode"] = "overflow"
        with pytest.raises(VllmTransportError):
            chat_cli.chat_json(system_prompt="s", user_prompt="u")

        state["mode"] = "bad_dim"
        with pytest.raises(VllmTransportError):
            emb_cli.embed_texts(["a"])

        state["mode"] = "nan"
        with pytest.raises(VllmTransportError):
            emb_cli.embed_texts(["a"])

        # 4. Clean socket close on TLS handshake failure against plain-HTTP socket
        bad_tls_cfg = VllmConfig(
            base_url=f"https://127.0.0.1:{port}",
            allowed_origins=frozenset({f"https://127.0.0.1:{port}"}),
            chat_timeout_sec=1.0,
        )
        tls_ctx = ssl.create_default_context()
        tls_cli = VllmInferenceClient(bad_tls_cfg, ssl_context=tls_ctx)
        with warnings.catch_warnings():
            warnings.simplefilter("error", ResourceWarning)
            with pytest.raises(VllmTransportError):
                tls_cli.chat_json(system_prompt="s", user_prompt="u")
    finally:
        tcp_srv.shutdown()
        tcp_srv.server_close()

    # 5. SafeUnixHTTPConnection UDS (<108-byte /tmp/gl_vllm_* root, symlink & sandbox.sock block)
    state["mode"] = "ok"
    uds_root = Path(tempfile.mkdtemp(prefix="gl_vllm_", dir="/tmp"))
    try:
        sock_path = uds_root / "vllm.sock"
        uds_srv = socketserver.UnixStreamServer(str(sock_path), _VllmHandler)
        t_uds = threading.Thread(target=uds_srv.serve_forever, daemon=True)
        t_uds.start()
        try:
            uds_cfg = VllmConfig(uds_path=sock_path, allowed_uds_root=uds_root)
            uds_emb = VllmEmbeddingProvider(uds_cfg)
            assert len(uds_emb.embed_texts(["uds-ok"])[0]) == 1024

            # Denylisted sandbox.sock
            with pytest.raises(VllmOriginSecurityError):
                VllmInferenceClient(
                    VllmConfig(uds_path=uds_root / "sandbox.sock", allowed_uds_root=uds_root)
                ).chat_json(system_prompt="s", user_prompt="u")

            # Symlinked leaf socket blocked via lstat
            sym_sock = uds_root / "sym.sock"
            os.symlink(sock_path, sym_sock)
            with pytest.raises(VllmOriginSecurityError):
                VllmEmbeddingProvider(
                    VllmConfig(uds_path=sym_sock, allowed_uds_root=uds_root)
                ).embed_texts(["x"])

            # Out-of-root UDS blocked
            with pytest.raises(VllmOriginSecurityError):
                VllmEmbeddingProvider(
                    VllmConfig(uds_path=Path("/tmp/outside.sock"), allowed_uds_root=uds_root)
                ).embed_texts(["x"])

            # >= 108-byte sun_path blocked
            long_sock = uds_root / ("a" * 110 + ".sock")
            with pytest.raises(VllmOriginSecurityError):
                VllmEmbeddingProvider(
                    VllmConfig(uds_path=long_sock, allowed_uds_root=uds_root)
                ).embed_texts(["x"])
        finally:
            uds_srv.shutdown()
            uds_srv.server_close()
    finally:
        shutil.rmtree(uds_root, ignore_errors=True)

    # 6. Non-blocking 50 ms deadline when OS DNS hangs (must NOT stall on thread .join())
    release_dns = threading.Event()

    def _slow_dns(host: str, port: int, *_a: Any) -> list[Any]:
        _ = (host, port)
        release_dns.wait(timeout=1.5)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.10.0.5", 8000))]

    slow_emb = VllmEmbeddingProvider(
        VllmConfig(
            base_url="https://vllm.vlan.internal:8000",
            allowed_origins=frozenset({"https://vllm.vlan.internal:8000"}),
        ),
        addrinfo_resolver=_slow_dns,
    )
    t0 = time.monotonic()
    try:
        with pytest.raises(VllmTransportError):
            slow_emb.embed_texts(["urgent p1"], timeout_sec=0.04)
        elapsed_ms = (time.monotonic() - t0) * 1000.0
        assert elapsed_ms < 140.0, f"Expected non-blocking 40ms timeout, took {elapsed_ms:.1f}ms"
    finally:
        release_dns.set()


def test_runtime_pydantic_models_utc_normalization_and_validation() -> None:
    tz_plus4 = timezone(timedelta(hours=4))
    rb = RunbookUpsertSpec(
        external_runbook_ref="rb-1",
        title="Failover",
        steps_md="Step 1",
        valid_from=datetime(2026, 6, 1, 12, 0, tzinfo=tz_plus4),
        valid_to=datetime(2026, 7, 1, 12, 0, tzinfo=tz_plus4),
    )
    assert rb.valid_from.tzinfo == UTC
    assert rb.valid_from.hour == 8

    with pytest.raises(ValidationError):
        RunbookUpsertSpec(
            external_runbook_ref="rb-bad",
            title="Bad Window",
            steps_md="Step 1",
            valid_from=datetime(2026, 7, 1, tzinfo=UTC),
            valid_to=datetime(2026, 6, 1, tzinfo=UTC),
        )

    prop = ElephantProposal(
        sink_legs=[
            ProposedSinkLegSpec(
                bucket="COVERED_AYCE_DELIVERY",
                hours=Decimal("2.50"),
            )
        ],
        note_body_md="Internal draft note",
        syntax_grounding="Grounded AYCE",
    )
    assert prop.sink_legs[0].hours == Decimal("2.50")

    verdict = GoldfishVerdict(verdict="CHECK_REQUIRED", rationale="Mismatch")
    assert verdict.verdict == "CHECK_REQUIRED"

    # Naive datetime rejected by UtcDatetime validator
    with pytest.raises(ValidationError):
        RunbookUpsertSpec(
            external_runbook_ref="rb-naive",
            title="Naive",
            steps_md="Step 1",
            valid_from=datetime(2026, 6, 1, 12, 0),
        )


def test_vllm_uds_lexical_lstat_and_malformed_payload_error_branches() -> None:
    import graphlode.runtime as rt_mod

    with pytest.raises(AttributeError):
        _ = rt_mod.nonexistent_runtime_attr

    with pytest.raises(ValueError):
        VllmInferenceClient(
            VllmConfig(
                base_url="http://127.0.0.1:8000",
                allowed_origins=frozenset({"http://127.0.0.1:8000"}),
                max_response_bytes=16,
            )
        )

    # Empty VllmConfig (neither uds_path nor base_url)
    with pytest.raises(VllmOriginSecurityError):
        VllmInferenceClient(VllmConfig())

    # Relative, traversal, root-itself, symlinked root, regular-file leaf, missing socket
    uds_root = Path(tempfile.mkdtemp(prefix="gl_v2_", dir="/tmp"))
    sym_root = Path(f"{uds_root}_sym")
    try:
        os.symlink(uds_root, sym_root)
        reg_file = uds_root / "regular.sock"
        reg_file.write_text("not-a-socket", encoding="utf-8")

        for bad_cfg in (
            VllmConfig(uds_path=Path("relative.sock"), allowed_uds_root=uds_root),
            VllmConfig(uds_path=Path("/tmp/../etc/passwd"), allowed_uds_root=uds_root),
            VllmConfig(uds_path=uds_root, allowed_uds_root=uds_root),
            VllmConfig(uds_path=sym_root / "v.sock", allowed_uds_root=sym_root),
        ):
            with pytest.raises(VllmOriginSecurityError):
                VllmInferenceClient(bad_cfg)

        # Missing UDS file & non-socket regular file fail during lstat connect
        for bad_leaf in (uds_root / "missing.sock", reg_file):
            cli_u = VllmEmbeddingProvider(VllmConfig(uds_path=bad_leaf, allowed_uds_root=uds_root))
            with pytest.raises(VllmOriginSecurityError):
                cli_u.embed_texts(["probe"])
    finally:
        sym_root.unlink(missing_ok=True)
        shutil.rmtree(uds_root, ignore_errors=True)

    # Empty DNS, OSError DNS (short & normal timeout), timeout_sec <= 0, embed_texts([])
    def empty_dns(*_a: Any) -> list[Any]:
        return []

    def err_dns(*_a: Any) -> list[Any]:
        raise OSError("nxdomain")

    base_cfg = VllmConfig(
        base_url="https://vllm.vlan.internal:8000",
        allowed_origins=frozenset({"https://vllm.vlan.internal:8000"}),
    )
    assert VllmEmbeddingProvider(base_cfg, addrinfo_resolver=empty_dns).embed_texts([]) == []
    with pytest.raises(VllmOriginSecurityError):
        VllmEmbeddingProvider(base_cfg, addrinfo_resolver=empty_dns).embed_texts(["x"])
    with pytest.raises(VllmTransportError):
        VllmEmbeddingProvider(base_cfg, addrinfo_resolver=err_dns).embed_texts(
            ["x"], timeout_sec=0.05
        )
    with pytest.raises(VllmTransportError):
        VllmEmbeddingProvider(base_cfg, addrinfo_resolver=err_dns).embed_texts(
            ["x"], timeout_sec=1.0
        )
    with pytest.raises(VllmTransportError):
        VllmEmbeddingProvider(base_cfg).embed_texts(["x"], timeout_sec=0.0)

    # Malformed response shapes on chat_json & embed_texts
    bad_mode: dict[str, str] = {"m": "non_dict_top"}

    class _BadShapeHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            _ = (fmt, args)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            m = bad_mode["m"]
            payload_map: dict[str, Any] = {
                "non_dict_top": [1, 2, 3],
                "no_choices": {"choices": []},
                "no_msg": {"choices": [{"message": {"content": 123}}]},
                "bad_inner_json": {"choices": [{"message": {"content": "not-json"}}]},
                "non_dict_inner": {"choices": [{"message": {"content": "[1,2]"}}]},
                "bad_emb_item": {"data": ["bad"]},
                "bool_idx": {"data": [{"index": True, "embedding": [1.0] + [0.0] * 1023}]},
                "gap_idx": {"data": [{"index": 5, "embedding": [1.0] + [0.0] * 1023}]},
                "bool_val": {"data": [{"index": 0, "embedding": [True] + [0.0] * 1023}]},
            }
            raw_b = json.dumps(payload_map[m]).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw_b)))
            self.end_headers()
            self.wfile.write(raw_b)

    srv = socketserver.TCPServer(("127.0.0.1", 0), _BadShapeHandler)
    p = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        orig = f"http://127.0.0.1:{p}"
        cfg = VllmConfig(base_url=orig, allowed_origins=frozenset({orig}))
        c_chat = VllmInferenceClient(cfg)
        c_emb = VllmEmbeddingProvider(cfg)
        for m_name in ("non_dict_top", "no_choices", "no_msg", "bad_inner_json", "non_dict_inner"):
            bad_mode["m"] = m_name
            with pytest.raises(VllmTransportError):
                c_chat.chat_json(system_prompt="s", user_prompt="u")
        for m_name in ("bad_emb_item", "bool_idx", "gap_idx", "bool_val"):
            bad_mode["m"] = m_name
            with pytest.raises(VllmTransportError):
                c_emb.embed_texts(["x"])
    finally:
        srv.shutdown()
        srv.server_close()
