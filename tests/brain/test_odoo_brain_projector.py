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


def _build_odoo_bundle(tid: str) -> CanonicalIngestionBundle:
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
                external_tenant_ref="res.partner:42",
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
                custom_fields={"work_scope": "out_of_scope_project", "total_amount": 8500},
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
            # Unlisted engineer & unlisted work event -> projector auto-stubs FK targets cleanly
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


def test_project_odoo_bundle_zero_io_and_tenant_resolution() -> None:
    tid = _uid("odoo_proj")
    bundle = _build_odoo_bundle(tid)

    batches = project_odoo_bundle_to_brain(bundle)
    assert len(batches) == 1
    b = batches[0]
    assert b.tenant_id == tid
    node_ids = {n.node_id for n in b.nodes}
    assert f"account:{tid}" in node_ids
    assert "user:eng_sara" in node_ids
    assert "user:eng_other_tenant" not in node_ids
    assert "user:eng_contractor" in node_ids
    assert "agreement:sale.order:SO-1001" in node_ids
    assert "work_event:TKT-501" in node_ids
    assert "work_event:TASK-777" in node_ids

    # All projected evidence docs default fail-closed is_internal_only=True
    assert len(b.evidence_docs) == 3
    assert all(d.is_internal_only is True for d in b.evidence_docs)
    waiver_doc = next(d for d in b.evidence_docs if d.evidence_id == "ev:chatter:MSG-WAIV-1")
    assert waiver_doc.doc_type == "WaiverNote"
    assert waiver_doc.metadata["author_is_internal_staff"] is True
    assert "expires_at" in waiver_doc.metadata

    # Empty bundle without explicit tenant_id raises ValueError
    with pytest.raises(ValueError, match="Expected exactly 1 tenant_id"):
        project_odoo_bundle_to_brain(CanonicalIngestionBundle())

    # Explicit tenant_id with no CanonicalTenant creates stub Account node & truncates long body
    now = datetime.now(UTC)
    long_bundle = CanonicalIngestionBundle(
        external_system="archive_bundle",
        clauses=[
            CanonicalContractClause(
                tenant_id=tid,
                external_system="archive_bundle",
                external_clause_ref=f"CL-{i:04d}",
                external_agreement_ref="SO-NONE",
                clause_code=f"C-{i}",
                clause_category="general",
                language="en",
                valid_from=now,
                sanitized_text="A" * (140000 if i == 0 else 20),
            )
            for i in range(505)  # > MAX_BRAIN_DOCS_PER_BATCH (500) -> tests chunking!
        ],
    )
    chunked = project_odoo_bundle_to_brain(long_bundle, tenant_id=tid)
    assert len(chunked) == 3  # 1 node batch + 2 doc batches
    assert len(chunked[0].nodes) == 1
    assert len(chunked[1].evidence_docs) == 500
    assert len(chunked[2].evidence_docs) == 5
    assert len(chunked[1].evidence_docs[0].body_text.encode("utf-8")) <= 131072


def test_odoo_projector_end_to_end_mine_waiver_and_reingest_preservation(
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
        assert ing.docs_upserted == 3

        mine_res = mine_and_backtest_company_brain(pool, tid, run_backtest=True)
        assert mine_res.rules_upserted >= 3
        assert mine_res.processes_upserted >= 2
        assert mine_res.records_backtested == 2  # 2 WorkEvents

        procs = {p.process_id: p for p in list_process_maps(pool, tid)}
        assert "proc_commercial_agreement_governance" in procs
        assert "proc_service_case_routing" in procs

        rules = {r.rule_id: r for r in list_mined_rules(pool, tid)}
        approval_rid = next(rid for rid in rules if rid.startswith("rule_approval_"))
        assert "rule_waiver_internal_commercial" in rules

        # Approve approval_gate and contract_waiver rules + confirm one doc Public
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

        # Verify SAVEPOINT enforces $5,000 approval gate & accepts internal Odoo WaiverNote
        blocked = verify_payload_savepoint(
            pool,
            BrainVerifyRequest(
                tenant_id=tid,
                payload={"total_amount": 8500, "approver_roles": ["ENGINEER"]},
            ),
        )
        assert blocked.allowed is False
        assert blocked.violations[0].violation_code == "CB_APPROVAL_REQUIRED"

        waived = verify_payload_savepoint(
            pool,
            BrainVerifyRequest(
                tenant_id=tid,
                payload={"total_amount": 8500, "approver_roles": ["ENGINEER"]},
                waiver_evidence_id="ev:chatter:MSG-WAIV-1",
            ),
        )
        assert waived.allowed is True

        # Re-ingest identical Odoo bundle & re-mine -> MUST NOT clobber CUSTOMER_CONFIRMED
        # doc classification OR CUSTOMER_APPROVED rule status!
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
