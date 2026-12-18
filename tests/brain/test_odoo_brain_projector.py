"""Wave 2 tests: Zero-I/O Odoo 19 -> `graphlode_brain` projector, mining & re-ingest safety."""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from graphlode.adapters.models import (
    CanonicalAgreement,
    CanonicalChatterNote,
    CanonicalContractClause,
    CanonicalEngineer,
    CanonicalIngestionBundle,
    CanonicalTenant,
    CanonicalTimesheetEntry,
    CanonicalWorkEvent,
)
from graphlode.brain.connectors.odoo_projector import (
    ingest_odoo_bundle_into_brain,
    project_canonical_bundle_to_brain,
    project_odoo_bundle_to_brain,
)
from graphlode.brain.miner import mine_and_backtest_company_brain
from graphlode.brain.models import BrainVerifyRequest, ScrubAttestation
from graphlode.brain.savepoint import verify_payload_savepoint
from graphlode.brain.store import (
    list_mined_rules,
    list_process_maps,
    record_doc_classification,
    record_rule_decision,
    verify_audit_chain,
)
from tests.conftest import DbEndpoints, seed_tenant


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def _build_odoo_bundle(
    tid: str, *, external_tenant_ref: str = "res.partner:42"
) -> CanonicalIngestionBundle:
    now = datetime.now(UTC)
    return CanonicalIngestionBundle(
        external_system="archive_bundle",
        engineers=[
            CanonicalEngineer(
                engineer_id="eng_sara",
                external_system="archive_bundle",
                external_engineer_ref="hr.employee:101",
                skill_tags=["network", "cloud"],
                held_clearances=["ISO27001"],
                shift_minutes_free=360,
                loaded_hourly_cost=Decimal("125.00"),
                allowed_tenant_ids=[tid],
            ),
            CanonicalEngineer(
                engineer_id="eng_other_tenant",
                external_system="archive_bundle",
                external_engineer_ref="hr.employee:999",
                loaded_hourly_cost=Decimal("90.00"),
                allowed_tenant_ids=["other_tenant_xyz"],
            ),
        ],
        tenants=[
            CanonicalTenant(
                tenant_id=tid,
                external_system="archive_bundle",
                external_tenant_ref=external_tenant_ref,
                commercial_partner_id="42",
                currency_code="AUD",
                work_calendar_code="ANZ_MON_FRI",
                timezone_iana="Australia/Sydney",
            )
        ],
        agreements=[
            CanonicalAgreement(
                tenant_id=tid,
                external_system="archive_bundle",
                external_agreement_ref="sale.order:SO-1001",
                archetype="AYCE",
                valid_from=now - timedelta(days=90),
                valid_to=now + timedelta(days=275),
                monthly_mrr=Decimal("12500.00"),
                target_ehr_floor=Decimal("160.00"),
                prepaid_hours_cap=Decimal("20.00"),
                rate_card_matrix={"L2": Decimal("195.00")},
            )
        ],
        work_events=[
            CanonicalWorkEvent(
                tenant_id=tid,
                external_system="archive_bundle",
                external_source_model="helpdesk.ticket",
                external_event_ref="TKT-501",
                external_agreement_ref="sale.order:SO-1001",
                priority_level="P2",
                service_timestamp=now - timedelta(days=3),
                authoritative_sla_due_at=now - timedelta(days=2),
                escalation_tier="L2",
                # Malicious custom field attempting to spoof account_id MUST NOT overwrite tid!
                custom_fields={
                    "account_id": "SPOOFED_ACCOUNT",
                    "work_scope": "out_of_scope_project",
                    "total_amount": 8500,
                },
            )
        ],
        timesheets=[
            CanonicalTimesheetEntry(
                tenant_id=tid,
                external_system="archive_bundle",
                external_timesheet_ref="TS-9001",
                external_source_model="helpdesk.ticket",
                external_event_ref="TKT-501",
                engineer_id="eng_sara",
                hours=Decimal("4.50"),
                service_timestamp=now - timedelta(days=2),
            ),
            CanonicalTimesheetEntry(
                tenant_id=tid,
                external_system="archive_bundle",
                external_timesheet_ref="TS-9002",
                external_source_model="project.task",
                external_event_ref="TASK-777",
                engineer_id="eng_contractor",
                hours=Decimal("2.00"),
                service_timestamp=now - timedelta(days=1),
            ),
        ],
        clauses=[
            CanonicalContractClause(
                tenant_id=tid,
                external_system="archive_bundle",
                external_clause_ref="CL-MSA-09",
                external_agreement_ref="sale.order:SO-1001",
                clause_code="MSA-9.2",
                clause_category="rate_card",
                language="en",
                valid_from=now - timedelta(days=90),
                sanitized_text=(
                    "Out-of-scope variations over $5,000 requires Service Delivery Director "
                    "approval prior to billing."
                ),
            )
        ],
        chatter_notes=[
            CanonicalChatterNote(
                tenant_id=tid,
                external_system="archive_bundle",
                external_message_ref="MSG-WAIV-1",
                external_source_model="helpdesk.ticket",
                external_event_ref="TKT-501",
                external_agreement_ref="sale.order:SO-1001",
                waived_clause_ref="CL-MSA-09",
                author_is_internal_staff=True,
                author_employee_ref="hr.employee:sdd_01",
                entity_kind="waiver",
                valid_from=now - timedelta(days=2),
                valid_to=now + timedelta(days=30),
                sanitized_text="Approved one-time goodwill waiver for TKT-501.",
                content_sha256=hashlib.sha256(b"waiver1").hexdigest(),
            ),
            CanonicalChatterNote(
                tenant_id=tid,
                external_system="archive_bundle",
                external_message_ref="MSG-PROM-3",
                external_source_model="helpdesk.ticket",
                external_event_ref="TKT-501",
                author_is_internal_staff=True,
                author_employee_ref="hr.employee:sdd_01",
                entity_kind="chatter_promise",
                valid_from=now - timedelta(days=1),
                sanitized_text="Internal commercial promise waiving TKT-501 fee.",
                content_sha256=hashlib.sha256(b"promise3").hexdigest(),
            ),
            CanonicalChatterNote(
                tenant_id=tid,
                external_system="archive_bundle",
                external_message_ref="MSG-EXT-2",
                external_source_model="helpdesk.ticket",
                external_event_ref="TKT-501",
                author_is_internal_staff=False,
                entity_kind="chatter_message",
                valid_from=now - timedelta(days=1),
                sanitized_text="Customer note requesting immediate fix.",
                content_sha256=hashlib.sha256(b"note2").hexdigest(),
            ),
        ],
    )


def test_project_odoo_bundle_zero_io_and_byte_chunking() -> None:
    tid = _uid("odoo_proj")
    bundle = _build_odoo_bundle(tid)

    assert project_canonical_bundle_to_brain is project_odoo_bundle_to_brain
    batches = project_odoo_bundle_to_brain(bundle)
    assert len(batches) == 1
    b = batches[0]
    assert b.tenant_id == tid
    nodes_by_id = {n.node_id: n for n in b.nodes}
    assert f"account:{tid}" in nodes_by_id
    assert "user:eng_sara" in nodes_by_id
    assert "user:eng_other_tenant" not in nodes_by_id
    # custom_fields["account_id"] = "SPOOFED_ACCOUNT" MUST NOT overwrite canonical tid!
    assert nodes_by_id["work_event:TKT-501"].attributes["account_id"] == tid
    # Canonical WORK_EVENT_FOR_AGREEMENT edge emitted (Spec 11 §2.3)
    assert any(e.edge_type == "WORK_EVENT_FOR_AGREEMENT" for e in b.edges)

    # Both waiver AND chatter_promise map to WaiverNote, fail-closed is_internal_only=True
    docs_by_id = {d.evidence_id: d for d in b.evidence_docs}
    assert len(docs_by_id) == 4
    assert all(d.is_internal_only is True for d in docs_by_id.values())
    assert docs_by_id["ev:chatter:MSG-WAIV-1"].doc_type == "WaiverNote"
    assert docs_by_id["ev:chatter:MSG-PROM-3"].doc_type == "WaiverNote"

    with pytest.raises(ValueError, match="Expected exactly 1 tenant_id"):
        project_odoo_bundle_to_brain(CanonicalIngestionBundle())

    # Byte-budget chunking: 45 docs * 120 KiB (~5.4 MiB > 4 MiB budget) splits into >=2 doc batches!
    now = datetime.now(UTC)
    heavy_bundle = CanonicalIngestionBundle(
        external_system="archive_bundle",
        clauses=[
            CanonicalContractClause(
                tenant_id=tid,
                external_system="archive_bundle",
                external_clause_ref=f"CL-HEAVY-{i:03d}",
                external_agreement_ref="SO-HEAVY",
                clause_code=f"C-{i}",
                clause_category="general",
                language="en",
                valid_from=now,
                sanitized_text="B" * 120000,
            )
            for i in range(45)
        ],
    )
    chunked = project_odoo_bundle_to_brain(heavy_bundle, tenant_id=tid)
    doc_batches = [x for x in chunked if x.evidence_docs]
    assert len(doc_batches) >= 2
    assert sum(len(x.evidence_docs) for x in doc_batches) == 45


def test_odoo_projector_end_to_end_incremental_stub_safety_and_reingest(
    db_endpoints: DbEndpoints,
) -> None:
    tid = _uid("odoo_e2e")
    pool = ConnectionPool(conninfo=db_endpoints.app_dsn, min_size=1, max_size=4, open=True)
    try:
        with psycopg.connect(db_endpoints.app_dsn) as conn, conn.cursor() as cur:
            seed_tenant(cur, tenant_id=tid)
            conn.commit()

        bundle = _build_odoo_bundle(tid)
        att = ScrubAttestation(
            scrubber_version="2.0.0",
            scrubbed_at=datetime.now(UTC),
            pii_fields_redacted=4,
            attestation_sha256="b" * 64,
        )
        ing = ingest_odoo_bundle_into_brain(pool, bundle, scrub_attestation=att)
        assert ing.nodes_upserted == 6
        assert ing.edges_upserted == 4
        assert ing.docs_upserted == 4

        # Incremental timesheet-only delta referencing eng_sara & TKT-501 MUST NOT wipe rich attrs!
        delta = CanonicalIngestionBundle(
            external_system="archive_bundle",
            timesheets=[
                CanonicalTimesheetEntry(
                    tenant_id=tid,
                    external_system="archive_bundle",
                    external_timesheet_ref="TS-DELTA-1",
                    external_source_model="helpdesk.ticket",
                    external_event_ref="TKT-501",
                    engineer_id="eng_sara",
                    hours=Decimal("1.50"),
                    service_timestamp=datetime.now(UTC),
                )
            ],
        )
        ingest_odoo_bundle_into_brain(pool, delta, tenant_id=tid, scrub_attestation=att)
        with psycopg.connect(db_endpoints.app_dsn) as conn, conn.cursor() as cur:
            cur.execute("SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);", (tid,))
            cur.execute(
                "SELECT pg_catalog.set_config('graphlode.access_scopes', 'org:default', true);"
            )
            cur.execute(
                """
                SELECT attributes
                  FROM graphlode_brain.nodes
                 WHERE tenant_id = %s AND node_id = 'user:eng_sara';
                """,
                (tid,),
            )
            eng_row = cur.fetchone()
            assert eng_row is not None and eng_row[0]["skill_tags"] == ["network", "cloud"]
            assert "_stub" not in eng_row[0]

        mine_res = mine_and_backtest_company_brain(pool, tid, run_backtest=True)
        assert mine_res.rules_upserted >= 3
        assert mine_res.processes_upserted >= 2
        assert mine_res.records_backtested == 2

        procs = {p.process_id: p for p in list_process_maps(pool, tid)}
        assert "proc_commercial_agreement_governance" in procs
        assert "proc_service_case_routing" in procs

        rules = {r.rule_id: r for r in list_mined_rules(pool, tid)}
        approval_rid = next(rid for rid in rules if rid.startswith("rule_approval_"))
        assert "rule_waiver_internal_commercial" in rules

        record_rule_decision(
            pool,
            tenant_id=tid,
            rule_id=approval_rid,
            actor="sdm:bob",
            decision="CUSTOMER_APPROVED",
        )
        record_rule_decision(
            pool,
            tenant_id=tid,
            rule_id="rule_waiver_internal_commercial",
            actor="sdm:bob",
            decision="CUSTOMER_APPROVED",
        )
        record_doc_classification(
            pool,
            tenant_id=tid,
            evidence_id="ev:clause:CL-MSA-09",
            actor="sdm:bob",
            is_internal_only=False,
        )

        # Entity-linked waiver on work_event:TKT-501 passes; unrelated work_event:TASK-777 blocked!
        assert (
            verify_payload_savepoint(
                pool,
                BrainVerifyRequest(
                    tenant_id=tid,
                    payload={
                        "node_id": "work_event:TKT-501",
                        "total_amount": 8500,
                        "approver_roles": ["ENGINEER"],
                    },
                ),
            ).allowed
            is False
        )
        assert (
            verify_payload_savepoint(
                pool,
                BrainVerifyRequest(
                    tenant_id=tid,
                    payload={
                        "node_id": "work_event:TASK-777",
                        "total_amount": 8500,
                        "approver_roles": ["ENGINEER"],
                    },
                    waiver_evidence_id="ev:chatter:MSG-WAIV-1",
                ),
            ).allowed
            is False
        )
        assert (
            verify_payload_savepoint(
                pool,
                BrainVerifyRequest(
                    tenant_id=tid,
                    payload={
                        "node_id": "work_event:TKT-501",
                        "total_amount": 8500,
                        "approver_roles": ["ENGINEER"],
                    },
                    waiver_evidence_id="ev:chatter:MSG-WAIV-1",
                ),
            ).allowed
            is True
        )

        # Identical re-ingest preserves CUSTOMER_CONFIRMED & CUSTOMER_APPROVED!
        ingest_odoo_bundle_into_brain(pool, bundle, scrub_attestation=att)
        remine = mine_and_backtest_company_brain(pool, tid, run_backtest=False)
        assert remine.rules_preserved_reviewed == 2

        with psycopg.connect(db_endpoints.app_dsn) as conn, conn.cursor() as cur:
            cur.execute("SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);", (tid,))
            cur.execute(
                "SELECT pg_catalog.set_config('graphlode.access_scopes', 'org:default', true);"
            )
            cur.execute(
                """
                SELECT is_internal_only, classification_status
                  FROM graphlode_brain.evidence_docs
                 WHERE tenant_id = %s AND evidence_id = 'ev:clause:CL-MSA-09';
                """,
                (tid,),
            )
            assert cur.fetchone() == (False, "CUSTOMER_CONFIRMED")

        assert verify_audit_chain(pool, tid, tail_only=False).valid is True
    finally:
        pool.close()
        with psycopg.connect(db_endpoints.control_dsn) as conn, conn.cursor() as cur:
            cur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
            conn.commit()


def test_ingestion_coordinator_auto_projects_into_brain(
    db_endpoints: DbEndpoints,
) -> None:
    """IngestionCoordinator.ingest_bundle() auto-projects into graphlode_brain by default."""
    from graphlode.adapters.ingestion import IngestionCoordinator
    from graphlode.brain.store import get_brain_kpis
    from graphlode.sandbox.engine import ConnectionCheckoutPool

    tid_on = _uid("coord_on")
    tid_off = _uid("coord_off")
    pool = ConnectionCheckoutPool(dsn=db_endpoints.app_dsn, min_size=1, max_size=4)
    try:
        coord = IngestionCoordinator(pool, control_dsn=db_endpoints.control_dsn)

        # Default (project_to_brain=True) automatically populates graphlode_brain
        b_on = _build_odoo_bundle(tid_on, external_tenant_ref=f"{tid_on}:res.partner:421")
        coord.ingest_bundle(b_on)
        kpis_on = get_brain_kpis(pool, tid_on)
        assert kpis_on.nodes_count >= 4
        assert kpis_on.edges_count >= 3
        assert kpis_on.evidence_docs_count >= 4

        # Opt-out (project_to_brain=False) keeps graphlode_brain empty
        b_off = _build_odoo_bundle(tid_off, external_tenant_ref=f"{tid_off}:res.partner:422")
        coord.ingest_bundle(b_off, project_to_brain=False)
        kpis_off = get_brain_kpis(pool, tid_off)
        assert kpis_off.nodes_count == 0
        assert kpis_off.evidence_docs_count == 0
    finally:
        pool.close()
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as conn,
            conn.cursor() as cur,
        ):
            cur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid_on,))
            cur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid_off,))
