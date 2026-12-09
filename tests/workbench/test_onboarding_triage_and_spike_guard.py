"""Phase 2 TDD tests: WorkbenchService onboarding, clause override, batch triage & spike guard."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg
import pytest
from pydantic import ValidationError

from graphlode.adapters.ingestion import IngestionCoordinator
from graphlode.adapters.models import (
    CanonicalAgreement,
    CanonicalContractClause,
    CanonicalIngestionBundle,
    CanonicalTenant,
    IngestionDiagnostic,
    StudioMappingSpec,
)
from graphlode.db.errors import TenantContextError
from graphlode.runtime.api import list_triage_queue, resolve_triage_item
from graphlode.runtime.harness2 import Harness2Compiler
from graphlode.runtime.models import Harness2CompileRequest, RunbookUpsertSpec
from graphlode.sandbox.engine import ConnectionCheckoutPool, SandboxEngine
from graphlode.sandbox.models import (
    CandidateRuleSpec,
    DryRunRequest,
    LedgerEntrySpec,
    OutboxNoteInput,
)
from graphlode.sandbox.outbox import LocalSpoolTransport
from graphlode.sandbox.skill_store import SkillProjectionStore
from graphlode.sandbox.trajectory import TrajectorySink
from graphlode.workbench import (
    AgreementSignOffRequest,
    BatchTriageResolveRequest,
    ContractRiderUploadRequest,
    DiagnosticDismissRequest,
    WorkbenchService,
    WorkbenchUndoRequest,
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


def test_public_triage_exports_tenant_guards_rider_clause_override_and_gl002_sign_off(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    assert callable(list_triage_queue)
    assert callable(resolve_triage_item)

    suffix = uuid.uuid4().hex[:6]
    tid_rpc = f"rpc_wb_p2_{suffix}"
    tid_arc = f"arc_wb_p2_{suffix}"
    eng_id = f"eng_wb_p2_{suffix}"

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(
            ccur,
            engineer_id=eng_id,
            held_clearances=["NV1"],
            allowed_tenant_ids=[tid_rpc, tid_arc],
            loaded_hourly_cost="120.00",
        )

    pool = ConnectionCheckoutPool(db_endpoints.app_dsn, min_size=1, max_size=2)
    try:
        coord = IngestionCoordinator(pool, control_dsn=db_endpoints.control_dsn)
        coord.ingest_bundle(
            CanonicalIngestionBundle(
                external_system="archive_bundle",
                tenants=[
                    CanonicalTenant(
                        tenant_id=tid_arc,
                        external_system="archive_bundle",
                        external_tenant_ref="partner:ae-101",
                        commercial_partner_id="partner:ae-101",
                        currency_code="AED",
                        work_calendar_code="UAE_MON_FRI_FRI_PRAYER",
                        timezone_iana="Asia/Dubai",
                        required_clearances=["NV1"],
                    )
                ],
                agreements=[
                    CanonicalAgreement(
                        tenant_id=tid_arc,
                        external_system="archive_bundle",
                        external_agreement_ref="SO-AE-101",
                        archetype="AYCE",
                        valid_from=datetime(2026, 1, 1, tzinfo=UTC),
                        valid_to=None,
                        monthly_mrr=Decimal("18000.00"),
                        target_ehr_floor=Decimal("220.00"),
                        rate_card_matrix={"STANDARD": Decimal("250.00")},
                    )
                ],
                clauses=[
                    CanonicalContractClause(
                        tenant_id=tid_arc,
                        external_system="archive_bundle",
                        external_agreement_ref="SO-AE-101",
                        external_clause_ref="SO-AE-101:clause:1.4",
                        clause_code="1.4",
                        clause_category="scope_exclusion",
                        language="en",
                        sanitized_text="Misparsed OCR base clause 1.4",
                        valid_from=datetime(2026, 1, 1, tzinfo=UTC),
                        valid_to=None,
                    ),
                    CanonicalContractClause(
                        tenant_id=tid_arc,
                        external_system="archive_bundle",
                        external_agreement_ref="SO-AE-101",
                        external_clause_ref="SO-AE-101:clause:2.1",
                        clause_code="2.1",
                        clause_category="scope_exclusion",
                        language="en",
                        sanitized_text="Old base clause 2.1 before override",
                        valid_from=datetime(2026, 1, 1, tzinfo=UTC),
                        valid_to=None,
                    ),
                ],
                diagnostics=[
                    IngestionDiagnostic(
                        code="unreadable_scanned_pdf",
                        message="Appendix B scanned without OCR",
                        tenant_id=tid_arc,
                        attachment_ref="appendix_b.pdf",
                    ),
                    IngestionDiagnostic(
                        code="unlinked_work_event",
                        message="Unlinked ticket T-88",
                        tenant_id=tid_arc,
                        external_record_ref="T-88",
                    ),
                ],
            ),
            sync_engineers=False,
        )

        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
            with conn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid_rpc, currency_code="AUD")
                seed_agreement(cur, tenant_id=tid_rpc, ruleset_status="SDM_SIGNED_OFF")
            conn.commit()

        wb = WorkbenchService(
            pool,
            runtime_dir=tmp_path,
            outbox_transport=LocalSpoolTransport(tmp_path),
        )

        # 1. Directory discovers both rpc_* and arc_* with badge counts
        directory = wb.list_tenants()
        by_tid = {t.tenant_id: t for t in directory.tenants}
        assert tid_rpc in by_tid and tid_arc in by_tid
        assert by_tid[tid_arc].unsigned_agreements_count == 1
        assert by_tid[tid_arc].active_diagnostics_count == 2

        # 2. Uniform GL007 (400) & LookupError (404) guards across tenant-scoped methods
        missing_tid = f"missing_wb_{suffix}"
        with pytest.raises(TenantContextError):
            wb.get_onboarding_state("INVALID-SLUG!")
        with pytest.raises(LookupError):
            wb.get_onboarding_state(missing_tid)
        with pytest.raises(LookupError):
            wb.upsert_studio_mapping(
                missing_tid,
                StudioMappingSpec(source_model="helpdesk.ticket"),
            )
        with pytest.raises(LookupError):
            wb.upload_runbooks(
                missing_tid,
                [
                    RunbookUpsertSpec(
                        external_runbook_ref="rb-1",
                        title="RB 1",
                        steps_md="1. Check logs",
                        valid_from=datetime(2026, 1, 1, tzinfo=UTC),
                    )
                ],
            )
        with pytest.raises(LookupError):
            wb.sign_off_agreement(
                missing_tid,
                uuid.uuid4(),
                AgreementSignOffRequest(actor="sdm@mssp.ae"),
            )

        # Reject > 512 KiB UTF-8 rider text
        with pytest.raises(ValidationError):
            ContractRiderUploadRequest(
                agreement_id=uuid.uuid4(),
                raw_text="x" * 524289,
            )

        # 3. Inspect initial Screen B onboarding state
        state0 = wb.get_onboarding_state(tid_arc)
        assert state0.required_clearances == ["NV1"]
        assert len(state0.agreements) == 1
        agr_id = state0.agreements[0].agreement_id
        assert state0.agreements[0].ruleset_status == "DRAFT_UNVERIFIED"
        clauses_by_code = {c.clause_code: c for c in state0.clauses}
        assert {"1.4", "2.1"} <= set(clauses_by_code)
        clause_1_4_uid = clauses_by_code["1.4"].entity_uid

        # Studio mapping + runbook upload
        map_resp = wb.upsert_studio_mapping(
            tid_arc,
            StudioMappingSpec(
                source_model="helpdesk.ticket",
                field_aliases={"priority_level": "x_sev_code"},
            ),
        )
        assert map_resp.unchanged is False
        rb_resp = wb.upload_runbooks(
            tid_arc,
            [
                RunbookUpsertSpec(
                    external_runbook_ref="rb-vpn-01",
                    title="VPN Tunnel Recovery",
                    steps_md="1. Restart IPsec daemon",
                    applicable_ci_refs=["ci:vpn-core"],
                    valid_from=datetime(2026, 1, 1, tzinfo=UTC),
                )
            ],
        )
        assert rb_resp.upserted_count == 1

        # 4. Additive bilingual rider + supersede Clause 1.4 + selective PDF diagnostic clear
        bilingual_rider = (
            "Clause 9.1 - Scope Exclusion / استثناء النطاق\n"
            " bespoke ERP migrations are excluded from AYCE fixed monthly scope.\n"
        )
        rider_resp = wb.upload_contract_rider(
            tid_arc,
            ContractRiderUploadRequest(
                agreement_id=agr_id,
                rider_slug="appendix_b",
                raw_text=bilingual_rider,
                override_matching_clause_codes=False,
                supersede_clause_uids=[clause_1_4_uid],
                clear_pdf_diagnostics=True,
                attachment_ref="appendix_b.pdf",
            ),
        )
        assert rider_resp.clauses_extracted >= 1
        assert rider_resp.clauses_superseded == 1
        assert rider_resp.diagnostics_cleared == 1

        # Base-MSA clause override (override_matching_clause_codes=True) supersedes Clause 2.1
        override_resp = wb.upload_contract_rider(
            tid_arc,
            ContractRiderUploadRequest(
                agreement_id=agr_id,
                rider_slug="base_fix",
                raw_text=(
                    "Clause 2.1 - Included Coverage\n"
                    "Standard firewall policy updates are included in AYCE scope.\n"
                ),
                override_matching_clause_codes=True,
                clear_pdf_diagnostics=False,
            ),
        )
        assert override_resp.clauses_extracted >= 1
        assert override_resp.diagnostics_cleared == 0

        state1 = wb.get_onboarding_state(tid_arc)
        active_codes = {c.clause_code: c for c in state1.clauses}
        assert "1.4" not in active_codes
        assert active_codes["2.1"].clause_category == "included_coverage"
        assert len(state1.studio_mappings) == 1
        assert len(state1.runbooks) == 1
        # Non-PDF unlinked_work_event diagnostic survived rider upload!
        assert [d.code for d in state1.diagnostics] == ["unlinked_work_event"]

        # Dismiss remaining diagnostic
        dis_resp = wb.dismiss_diagnostics(
            tid_arc,
            DiagnosticDismissRequest(codes=["unlinked_work_event"]),
        )
        assert dis_resp.diagnostics_cleared == 1
        assert dis_resp.remaining_count == 0

        # 5. Before sign-off, GL002 blocks VARIATION_DRAFT_OR_APPROVED
        with (
            psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn,
            conn.cursor() as cur,
        ):
            set_tenant(cur, tid_arc)
            ev_var = seed_work_event(
                cur,
                tenant_id=tid_arc,
                agreement_id=agr_id,
                external_event_ref="TKT-AE-VAR",
                external_system="archive_bundle",
            )
            conn.commit()

        clause_9_1_uid = next(
            c.entity_uid for c in state1.clauses if c.clause_category == "scope_exclusion"
        )
        sbx = SandboxEngine(pool)
        pre_res = sbx.dry_run(
            DryRunRequest(
                tenant_id=tid_arc,
                commit=True,
                ledger_entries=[
                    LedgerEntrySpec(
                        event_id=ev_var,
                        agreement_id=agr_id,
                        engineer_id=eng_id,
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        credit_hours=Decimal("2.00"),
                    ),
                    LedgerEntrySpec(
                        event_id=ev_var,
                        agreement_id=agr_id,
                        engineer_id=eng_id,
                        bucket="VARIATION_DRAFT_OR_APPROVED",
                        realization_class="HARD_EXTERNAL_CASH",
                        debit_hours=Decimal("2.00"),
                        economic_value=Decimal("500.00"),
                        provenance_entity_uid=clause_9_1_uid,
                    ),
                ],
            )
        )
        assert pre_res.valid is False and pre_res.gl_code == "GL002"

        # Unknown agreement_id raises LookupError (404)
        with pytest.raises(LookupError):
            wb.sign_off_agreement(
                tid_arc,
                uuid.uuid4(),
                AgreementSignOffRequest(actor="sdm@mssp.ae"),
            )

        # Sign off agreement -> idempotent on 2nd call -> unlocks GL002!
        sign1 = wb.sign_off_agreement(
            tid_arc,
            agr_id,
            AgreementSignOffRequest(actor="sdm@mssp.ae", notes="Verified bilingual rider"),
        )
        assert sign1.ruleset_status == "SDM_SIGNED_OFF"
        assert sign1.already_signed_off is False
        sign2 = wb.sign_off_agreement(
            tid_arc,
            agr_id,
            AgreementSignOffRequest(actor="sdm2@mssp.ae"),
        )
        assert sign2.already_signed_off is True
        assert sign2.signed_off_by == "sdm@mssp.ae"

        post_res = sbx.dry_run(
            DryRunRequest(
                tenant_id=tid_arc,
                commit=True,
                ledger_entries=[
                    LedgerEntrySpec(
                        event_id=ev_var,
                        agreement_id=agr_id,
                        engineer_id=eng_id,
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        credit_hours=Decimal("2.00"),
                    ),
                    LedgerEntrySpec(
                        event_id=ev_var,
                        agreement_id=agr_id,
                        engineer_id=eng_id,
                        bucket="VARIATION_DRAFT_OR_APPROVED",
                        realization_class="HARD_EXTERNAL_CASH",
                        debit_hours=Decimal("2.00"),
                        economic_value=Decimal("500.00"),
                        provenance_entity_uid=clause_9_1_uid,
                    ),
                ],
            )
        )
        assert post_res.valid is True and post_res.committed is True
    finally:
        with (
            psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn,
            mconn.cursor() as mcur,
        ):
            for t in (tid_rpc, tid_arc):
                mcur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (t,))
            mcur.execute(
                "DELETE FROM graphlode.capacity_allocations WHERE engineer_id = %s;",
                (eng_id,),
            )
        pool.close()


def test_mode_aware_spike_guard_pool1_batch_triage_idempotent_undo_and_outbox_drain(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    suffix = uuid.uuid4().hex[:6]
    tid_live = f"wb_live_sp_{suffix}"
    tid_quiet = f"wb_quiet_sp_{suffix}"
    tid_arc_sp = f"wb_arc_sp_{suffix}"
    eng_id = f"eng_wb_sp_{suffix}"

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(
            ccur,
            engineer_id=eng_id,
            allowed_tenant_ids=[tid_live, tid_quiet, tid_arc_sp],
        )

    # Use max_size=1 specifically to prove zero nested connection deadlocks!
    pool = ConnectionCheckoutPool(db_endpoints.app_dsn, min_size=1, max_size=1)
    try:
        syd_tz = ZoneInfo("Australia/Sydney")
        today_syd = datetime.now(syd_tz).date()

        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
            with conn.cursor() as cur:
                # 1. Low-volume zero-variance tenant (1 ticket/day x 10 days, 2 today -> False)
                seed_tenant(cur, tenant_id=tid_quiet, timezone_iana="Australia/Sydney")
                agr_q = seed_agreement(cur, tenant_id=tid_quiet)
                for d_back in range(1, 11):
                    d_dt = datetime.combine(
                        today_syd - timedelta(days=d_back),
                        datetime.min.time(),
                        tzinfo=syd_tz,
                    ) + timedelta(hours=10)
                    seed_work_event(
                        cur,
                        tenant_id=tid_quiet,
                        agreement_id=agr_q,
                        external_event_ref=f"Q-{d_back}",
                        service_timestamp=d_dt.astimezone(UTC).isoformat(),
                    )
                for k in range(2):
                    d_dt = datetime.combine(
                        today_syd,
                        datetime.min.time(),
                        tzinfo=syd_tz,
                    ) + timedelta(hours=9, minutes=k)
                    seed_work_event(
                        cur,
                        tenant_id=tid_quiet,
                        agreement_id=agr_q,
                        external_event_ref=f"Q-TODAY-{k}",
                        service_timestamp=d_dt.astimezone(UTC).isoformat(),
                    )

                # 2. Retrospective archive_bundle tenant with historical June 2026 surge -> True!
                seed_tenant(
                    cur,
                    tenant_id=tid_arc_sp,
                    timezone_iana="Australia/Sydney",
                    external_system="archive_bundle",
                )
                agr_a = seed_agreement(
                    cur,
                    tenant_id=tid_arc_sp,
                    external_system="archive_bundle",
                )
                arc_anchor = date(2026, 6, 20)
                for d_back in range(1, 11):
                    for k in range(3):
                        d_dt = datetime.combine(
                            arc_anchor - timedelta(days=d_back),
                            datetime.min.time(),
                            tzinfo=syd_tz,
                        ) + timedelta(hours=10, minutes=k)
                        seed_work_event(
                            cur,
                            tenant_id=tid_arc_sp,
                            agreement_id=agr_a,
                            external_event_ref=f"A-{d_back}-{k}",
                            service_timestamp=d_dt.astimezone(UTC).isoformat(),
                            external_system="archive_bundle",
                        )
                for k in range(12):
                    d_dt = datetime.combine(
                        arc_anchor,
                        datetime.min.time(),
                        tzinfo=syd_tz,
                    ) + timedelta(hours=11, minutes=k)
                    seed_work_event(
                        cur,
                        tenant_id=tid_arc_sp,
                        agreement_id=agr_a,
                        external_event_ref=f"A-SURGE-{k}",
                        service_timestamp=d_dt.astimezone(UTC).isoformat(),
                        external_system="archive_bundle",
                    )

                # 3. Live odoo_ext tenant: yesterday 15 tickets, today 0 -> False (wall-clock!)
                seed_tenant(
                    cur,
                    tenant_id=tid_live,
                    timezone_iana="Australia/Sydney",
                    external_system="odoo_ext",
                )
                agr_live = seed_agreement(
                    cur,
                    tenant_id=tid_live,
                    ruleset_status="SDM_SIGNED_OFF",
                )
                agr_unsigned = seed_agreement(
                    cur,
                    tenant_id=tid_live,
                    external_agreement_ref="SO-UNSIGNED",
                    ruleset_status="DRAFT_UNVERIFIED",
                )
                clause_uid = seed_domain_entity(
                    cur,
                    tenant_id=tid_live,
                    entity_type="contract_clause",
                    valid_window="[-infinity,infinity)",
                )
                for d_back in range(2, 12):
                    d_dt = datetime.combine(
                        today_syd - timedelta(days=d_back),
                        datetime.min.time(),
                        tzinfo=syd_tz,
                    ) + timedelta(hours=10)
                    seed_work_event(
                        cur,
                        tenant_id=tid_live,
                        agreement_id=agr_live,
                        external_event_ref=f"L-{d_back}",
                        service_timestamp=d_dt.astimezone(UTC).isoformat(),
                    )
                for k in range(15):
                    d_dt = datetime.combine(
                        today_syd - timedelta(days=1),
                        datetime.min.time(),
                        tzinfo=syd_tz,
                    ) + timedelta(hours=10, minutes=k)
                    seed_work_event(
                        cur,
                        tenant_id=tid_live,
                        agreement_id=agr_live,
                        external_event_ref=f"L-YEST-{k}",
                        service_timestamp=d_dt.astimezone(UTC).isoformat(),
                    )

                ev_unsigned = seed_work_event(
                    cur,
                    tenant_id=tid_live,
                    agreement_id=agr_unsigned,
                    external_event_ref="L-UNSIG-1",
                    service_timestamp="2026-06-15T02:00:00Z",
                )
                ev_rule_target = seed_work_event(
                    cur,
                    tenant_id=tid_live,
                    agreement_id=agr_live,
                    external_event_ref="L-RULE-TARGET",
                    service_timestamp="2026-06-16T02:00:00Z",
                )

                # Stage 1 batchless EGM_CHECK_REQUIRED (409) and 1 timesheet-backed GL002 fail (400)
                ts_uid = seed_domain_entity(
                    cur,
                    tenant_id=tid_live,
                    entity_type="timesheet_entry",
                    external_entity_ref="ts-unsig-1",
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
                                "event_id": str(ev_unsigned),
                                "engineer_id": eng_id,
                                "hours": "1.00",
                            }
                        ),
                        tid_live,
                        ts_uid,
                    ),
                )
                cur.execute(
                    """
                    INSERT INTO graphlode_ops.triage_queue (
                        tenant_id, queue_kind, status, idempotency_key,
                        event_id, agreement_id, proposed_payload
                    ) VALUES (
                        %s, 'EGM_CHECK_REQUIRED', 'OPEN', 'egm-batchless-409',
                        %s, %s, '{}'::jsonb
                    )
                    RETURNING triage_id;
                    """,
                    (tid_live, ev_unsigned, agr_unsigned),
                )
                triage_409_row = cur.fetchone()
                assert triage_409_row is not None
                triage_409_id = (
                    triage_409_row[0]
                    if isinstance(triage_409_row[0], uuid.UUID)
                    else uuid.UUID(str(triage_409_row[0]))
                )

                bad_dry = DryRunRequest(
                    tenant_id=tid_live,
                    commit=True,
                    ledger_entries=[
                        LedgerEntrySpec(
                            event_id=ev_unsigned,
                            agreement_id=agr_unsigned,
                            engineer_id=eng_id,
                            bucket="ENGINEER_CAPACITY_SOURCE",
                            credit_hours=Decimal("1.00"),
                        ),
                        LedgerEntrySpec(
                            event_id=ev_unsigned,
                            agreement_id=agr_unsigned,
                            engineer_id=eng_id,
                            bucket="VARIATION_DRAFT_OR_APPROVED",
                            realization_class="HARD_EXTERNAL_CASH",
                            debit_hours=Decimal("1.00"),
                            economic_value=Decimal("220.00"),
                            provenance_entity_uid=clause_uid,
                        ),
                    ],
                )
                cur.execute(
                    """
                    INSERT INTO graphlode_ops.triage_queue (
                        tenant_id, queue_kind, status, idempotency_key,
                        event_id, agreement_id, proposed_payload
                    ) VALUES (
                        %s, 'EGM_CHECK_REQUIRED', 'OPEN', 'egm-bad-1',
                        %s, %s, %s::jsonb
                    )
                    RETURNING triage_id;
                    """,
                    (
                        tid_live,
                        ev_unsigned,
                        agr_unsigned,
                        json.dumps({"candidate_dry_run_request": bad_dry.model_dump(mode="json")}),
                    ),
                )
                triage_bad_row = cur.fetchone()
                assert triage_bad_row is not None
                triage_bad_id = (
                    triage_bad_row[0]
                    if isinstance(triage_bad_row[0], uuid.UUID)
                    else uuid.UUID(str(triage_bad_row[0]))
                )
            conn.commit()

        traj_sink = TrajectorySink(tmp_path)
        skill_store = SkillProjectionStore(tmp_path)
        spool = LocalSpoolTransport(tmp_path)
        wb = WorkbenchService(
            pool,
            runtime_dir=tmp_path,
            trajectory_sink=traj_sink,
            skill_store=skill_store,
            default_grace_seconds=60,
            outbox_transport=spool,
        )

        # Verify spike statuses across all 3 tenants
        st_quiet = wb.get_triage_workbench_state(tid_quiet)
        assert st_quiet.spike_status.sla_review_paused_spike is False

        st_arc = wb.get_triage_workbench_state(tid_arc_sp)
        assert st_arc.spike_status.anchor_local_date == "2026-06-20"
        assert st_arc.spike_status.sla_review_paused_spike is True

        st_live = wb.get_triage_workbench_state(tid_live)
        assert st_live.spike_status.anchor_local_date == today_syd.isoformat()
        assert st_live.spike_status.today_ticket_count == 0
        assert st_live.spike_status.sla_review_paused_spike is False

        # Stage a valid HARNESS2_RULE_PROPOSAL (v1) via Harness2Compiler
        h2 = Harness2Compiler(pool)
        h2_v1 = h2.compile_proposal(
            Harness2CompileRequest(
                tenant_id=tid_live,
                rule=CandidateRuleSpec(
                    rule_slug="rule_double_click_guard",
                    escalation_tiers=["L3"],
                    target_bucket="VARIATION_DRAFT_OR_APPROVED",
                    target_realization_class="HARD_EXTERNAL_CASH",
                    provenance_entity_uid=clause_uid,
                    markdown_doc="# Rule v1",
                ),
            )
        )
        assert h2_v1.staged and h2_v1.triage_id is not None

        # Batch resolve under pool_max_size=1: missing (404), batchless (409), GL002 (400), ok (200)
        batch_res = wb.batch_resolve_triage(
            tid_live,
            BatchTriageResolveRequest(
                triage_ids=[uuid.uuid4(), triage_409_id, triage_bad_id, h2_v1.triage_id],
                action="APPROVE",
                actor="sdm@msp.au",
            ),
        )
        assert batch_res.requested_count == 4
        assert batch_res.succeeded_count == 1
        assert batch_res.failed_count == 3
        assert [r.http_status for r in batch_res.results] == [404, 409, 400, 200]
        v1_uid = batch_res.results[3].resolved_rule_entity_uid
        assert v1_uid is not None

        # Promote v2 of the same rule_slug so v1 becomes parent, then settle ev_rule_target under v2
        h2_v2 = h2.compile_proposal(
            Harness2CompileRequest(
                tenant_id=tid_live,
                rule=CandidateRuleSpec(
                    rule_slug="rule_double_click_guard",
                    escalation_tiers=["L2", "L3"],
                    target_bucket="VARIATION_DRAFT_OR_APPROVED",
                    target_realization_class="HARD_EXTERNAL_CASH",
                    provenance_entity_uid=clause_uid,
                    markdown_doc="# Rule v2",
                ),
            )
        )
        assert h2_v2.staged and h2_v2.triage_id is not None
        res_v2 = wb.batch_resolve_triage(
            tid_live,
            BatchTriageResolveRequest(
                triage_ids=[h2_v2.triage_id],
                action="APPROVE",
                actor="sdm@msp.au",
            ),
        )
        v2_uid = res_v2.results[0].resolved_rule_entity_uid
        assert v2_uid is not None and v2_uid != v1_uid

        # Commit a settlement referencing clause_uid in ledger and v2_uid in outbox_queue (60s hold)
        sbx = SandboxEngine(pool, trajectory_sink=traj_sink, default_grace_seconds=60)
        commit_v2 = sbx.dry_run(
            DryRunRequest(
                tenant_id=tid_live,
                commit=True,
                ledger_entries=[
                    LedgerEntrySpec(
                        event_id=ev_rule_target,
                        agreement_id=agr_live,
                        engineer_id=eng_id,
                        bucket="ENGINEER_CAPACITY_SOURCE",
                        credit_hours=Decimal("2.00"),
                    ),
                    LedgerEntrySpec(
                        event_id=ev_rule_target,
                        agreement_id=agr_live,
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
                        event_id=ev_rule_target,
                        agreement_id=agr_live,
                        rule_entity_uid=v2_uid,
                        idempotency_key="obx-v2-1",
                        target_system="archive_spool",
                        target_model="helpdesk.ticket",
                        target_record_ref="L-RULE-TARGET",
                        note_body_md="Draft variation under v2",
                        grace_seconds=60,
                    )
                ],
            )
        )
        assert commit_v2.valid and commit_v2.committed

        # Inspect UndoableRuleSummary: active_batch_count == 1 (via outbox_queue join!) & countdown
        st_before_undo = wb.get_triage_workbench_state(tid_live)
        assert len(st_before_undo.undoable_rules) >= 1
        top_rule = next(
            r for r in st_before_undo.undoable_rules if r.rule_entity_uid == v2_uid
        )
        assert top_rule.active_batch_count == 1
        assert top_rule.pending_outbox_count == 1
        assert top_rule.min_seconds_until_dispatch is not None
        assert top_rule.min_seconds_until_dispatch >= 0

        # Double-click undo pinned to rule_entity_uid=v2_uid: 2nd click returns already_undone=True
        # without rolling back restored parent v1!
        u1 = wb.undo_promoted_rule(
            tid_live,
            "rule_double_click_guard",
            WorkbenchUndoRequest(actor="sdm@msp.au", rule_entity_uid=v2_uid),
        )
        assert u1.already_undone is False
        assert u1.restored_entity_uid is not None and u1.restored_entity_uid != v2_uid
        assert u1.cancelled_outbox_count == 1

        u2 = wb.undo_promoted_rule(
            tid_live,
            "rule_double_click_guard",
            WorkbenchUndoRequest(actor="sdm@msp.au", rule_entity_uid=v2_uid),
        )
        assert u2.already_undone is True
        # Confirm restored parent v1 revision is STILL active after double-click!
        st_after_undo = wb.get_triage_workbench_state(tid_live)
        assert any(
            r.rule_entity_uid == u1.restored_entity_uid for r in st_after_undo.undoable_rules
        )

        # Stage an immediate (grace_seconds=0) archive_spool note and drain via WorkbenchService
        sbx.dry_run(
            DryRunRequest(
                tenant_id=tid_live,
                commit=True,
                outbox_notes=[
                    OutboxNoteInput(
                        event_id=ev_rule_target,
                        agreement_id=agr_live,
                        idempotency_key="obx-drain-now",
                        target_system="archive_spool",
                        target_model="helpdesk.ticket",
                        target_record_ref="L-RULE-TARGET",
                        note_body_md="Immediate internal note",
                        grace_seconds=0,
                    )
                ],
            )
        )
        drain_resp = wb.drain_outbox(tid_live, limit=10)
        assert drain_resp.dispatched_count == 1
    finally:
        with (
            psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn,
            mconn.cursor() as mcur,
        ):
            for t in (tid_live, tid_quiet, tid_arc_sp):
                mcur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (t,))
            mcur.execute(
                "DELETE FROM graphlode.capacity_allocations WHERE engineer_id = %s;",
                (eng_id,),
            )
        pool.close()
