"""Failing-first Phase 4 tests for /rpc/v1/runtime/* routes, CAS resolve, and E2E world sweep."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg

from graphlode.adapters import (
    ArchiveBundleAdapter,
    ExternalOdooAdapter,
    IngestionCoordinator,
    OdooRpcClient,
    OdooRpcConfig,
    OdooSyncRequest,
    StudioMappingUpsertRequest,
)
from graphlode.db.errors import PublicChatterLeakError, TenantContextError
from graphlode.runtime import create_runtime_router
from graphlode.sandbox import ConnectionCheckoutPool, TrajectorySink
from graphlode.sandbox.api import create_sandbox_app
from tests.conftest import (
    DbEndpoints,
    seed_agreement,
    seed_domain_entity,
    seed_engineer,
    seed_tenant,
    seed_work_event,
    set_tenant,
)
from tests.simulation.world_gen import OdooDualProtocolStubServer, generate_synthetic_world

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRUB_SCRIPT = REPO_ROOT / "scripts" / "graphlode_scrub.py"


def _seed_ts(
    cur: psycopg.Cursor[Any],
    *,
    tenant_id: str,
    event_id: UUID,
    engineer_id: str,
    hours: str,
    ext_ref: str,
) -> None:
    uid = seed_domain_entity(
        cur,
        tenant_id=tenant_id,
        entity_type="timesheet_entry",
        external_entity_ref=ext_ref,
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
                    "event_id": str(event_id),
                    "engineer_id": engineer_id,
                    "hours": hours,
                }
            ),
            tenant_id,
            uid,
        ),
    )


def test_runtime_fastapi_routes_auth_status_codes_single_pool_cas_resolve_and_60s_undo(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    assert callable(create_runtime_router)
    tid = "tenant_rt_api_cas"
    eng_id = "eng_rt_api_1"
    token = "runtime-rpc-secret-99"

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(ccur, engineer_id=eng_id, held_clearances=["NV1"])

    with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as aconn:
        with aconn.cursor() as cur:
            seed_tenant(cur, tenant_id=tid, required_clearances=["NV1"])
            agr_id = seed_agreement(
                cur,
                tenant_id=tid,
                external_agreement_ref="AGR-RT-API",
                archetype="AYCE",
                ruleset_status="SDM_SIGNED_OFF",
            )
            excl_uid = seed_domain_entity(
                cur,
                tenant_id=tid,
                entity_type="contract_clause",
                external_entity_ref="AGR-RT-API:clause:excl",
                valid_window="[2026-01-01T00:00:00Z,2027-01-01T00:00:00Z)",
            )
            sla_uid = seed_domain_entity(
                cur,
                tenant_id=tid,
                entity_type="contract_clause",
                external_entity_ref="AGR-RT-API:clause:sla",
                valid_window="[2026-01-01T00:00:00Z,2027-01-01T00:00:00Z)",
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
                            "external_agreement_ref": "AGR-RT-API",
                            "clause_code": "6.1",
                            "clause_category": "scope_exclusion",
                            "sanitized_text": "Cloud tenant M&A split is out-of-scope.",
                            "rate_overrides": {},
                        }
                    ),
                    tid,
                    excl_uid,
                ),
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
                            "external_agreement_ref": "AGR-RT-API",
                            "clause_code": "2.1",
                            "clause_category": "sla_response",
                            "sanitized_text": "15m response target.",
                            "rate_overrides": {},
                        }
                    ),
                    tid,
                    sla_uid,
                ),
            )

            ev_p1 = seed_work_event(
                cur,
                tenant_id=tid,
                agreement_id=agr_id,
                external_event_ref="TKT-RT-P1",
                priority_level="P1",
            )
            ev_p3_rule = seed_work_event(
                cur,
                tenant_id=tid,
                agreement_id=agr_id,
                external_event_ref="TKT-RT-RULE",
                priority_level="P3",
            )
            cur.execute(
                """
                UPDATE graphlode.work_events
                   SET ci_asset_refs = ARRAY['ci:mna-split']::text[]
                 WHERE tenant_id = %s AND event_id = %s;
                """,
                (tid, ev_p3_rule),
            )
            _seed_ts(
                cur,
                tenant_id=tid,
                event_id=ev_p3_rule,
                engineer_id=eng_id,
                hours="3.00",
                ext_ref="ts-rt-rule-3h",
            )

            # Batchless EGM_CHECK_REQUIRED row (negative_unsettled_timesheet_delta) +
            # Candidate-backed EGM_CHECK_REQUIRED row
            ev_batchless = seed_work_event(
                cur,
                tenant_id=tid,
                agreement_id=agr_id,
                external_event_ref="TKT-RT-BATCHLESS",
                priority_level="P4",
            )
            _seed_ts(
                cur,
                tenant_id=tid,
                event_id=ev_batchless,
                engineer_id=eng_id,
                hours="2.00",
                ext_ref="ts-rt-bl-2h",
            )
            cur.execute(
                """
                INSERT INTO graphlode_ops.triage_queue (
                    tenant_id, queue_kind, status, idempotency_key,
                    event_id, agreement_id, proposed_payload
                ) VALUES (
                    %s, 'EGM_CHECK_REQUIRED', 'OPEN', 'egm_check:batchless',
                    %s, %s, '{"reason":"manual","candidate_dry_run_request":null}'::jsonb
                ) RETURNING triage_id;
                """,
                (tid, ev_batchless, agr_id),
            )
            r_bl = cur.fetchone()
            assert r_bl is not None
            tq_batchless = r_bl[0]
        aconn.commit()

    # Use pool_min_size=1, pool_max_size=1 to mathematically prove zero 2-connection self-deadlock!
    app = create_sandbox_app(
        app_dsn=db_endpoints.app_dsn,
        control_dsn=db_endpoints.control_dsn,
        runtime_dir=tmp_path,
        pool_min_size=1,
        pool_max_size=1,
        internal_rpc_token=token,
    )

    async def _exercise_routes() -> None:
        hdrs = {"X-Graphlode-Internal-Token": token}
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                # 1. Missing/wrong token -> 401 across runtime routes
                for m, p in [
                    ("GET", f"/rpc/v1/runtime/triage_queue?tenant_id={tid}"),
                    ("POST", "/rpc/v1/runtime/triage_batch"),
                ]:
                    r401 = await client.request(m, p)
                    assert r401.status_code == 401

                # 2. GL007 invalid tenant_id -> 400 across runtime endpoints
                for m, p, payload in [
                    ("GET", "/rpc/v1/runtime/triage_queue?tenant_id=../BAD", None),
                    (
                        "POST",
                        "/rpc/v1/runtime/runbooks",
                        {
                            "tenant_id": "../BAD",
                            "runbooks": [
                                {
                                    "external_runbook_ref": "rb1",
                                    "title": "t",
                                    "steps_md": "s",
                                    "valid_from": "2026-01-01T00:00:00Z",
                                }
                            ],
                        },
                    ),
                    (
                        "POST",
                        "/rpc/v1/runtime/fast_card",
                        {"tenant_id": "../BAD", "event_id": str(ev_p1)},
                    ),
                    (
                        "POST",
                        "/rpc/v1/runtime/triage_event",
                        {"tenant_id": "../BAD", "event_id": str(ev_p1)},
                    ),
                    ("POST", "/rpc/v1/runtime/triage_batch", {"tenant_id": "../BAD"}),
                    (
                        "POST",
                        f"/rpc/v1/runtime/triage_queue/{uuid4()}/resolve",
                        {"tenant_id": "../BAD", "action": "REJECT"},
                    ),
                ]:
                    r_bad_tid = await client.request(m, p, headers=hdrs, json=payload)
                    assert r_bad_tid.status_code == 400
                    assert r_bad_tid.json()["detail"]["code"] == TenantContextError.CODE

                # 3. 404 on unknown event_id / triage_id & 400 on P3 passed to /fast_card
                assert (
                    await client.post(
                        "/rpc/v1/runtime/fast_card",
                        headers=hdrs,
                        json={"tenant_id": tid, "event_id": str(uuid4())},
                    )
                ).status_code == 404
                assert (
                    await client.post(
                        "/rpc/v1/runtime/triage_event",
                        headers=hdrs,
                        json={"tenant_id": tid, "event_id": str(uuid4())},
                    )
                ).status_code == 404
                assert (
                    await client.post(
                        f"/rpc/v1/runtime/triage_queue/{uuid4()}/resolve",
                        headers=hdrs,
                        json={"tenant_id": tid, "action": "REJECT"},
                    )
                ).status_code == 404
                assert (
                    await client.post(
                        "/rpc/v1/runtime/fast_card",
                        headers=hdrs,
                        json={"tenant_id": tid, "event_id": str(ev_p3_rule)},
                    )
                ).status_code == 400

                # 4. Invalid DeclarativeRuleGuards -> 400 on /sandbox/probe and /harness2/compile
                bad_rule_json = {
                    "rule_slug": "bad_guard_api",
                    "target_bucket": "COVERED_AYCE_DELIVERY",
                    "rule_payload": {"eval_expr": "1+1"},
                }
                assert (
                    await client.post(
                        "/rpc/v1/sandbox/probe",
                        headers=hdrs,
                        json={"tenant_id": tid, "rule": bad_rule_json},
                    )
                ).status_code == 400
                assert (
                    await client.post(
                        "/rpc/v1/runtime/harness2/compile",
                        headers=hdrs,
                        json={"tenant_id": tid, "rule": bad_rule_json},
                    )
                ).status_code == 400

                # 5. Seed runbooks -> emit P1 fast card -> 409 on APPROVE while AWAITING_TIMESHEETS
                r_rb = await client.post(
                    "/rpc/v1/runtime/runbooks",
                    headers=hdrs,
                    json={
                        "tenant_id": tid,
                        "runbooks": [
                            {
                                "external_runbook_ref": "rb-api-p1",
                                "title": "Core Switch Failover",
                                "steps_md": "1. Failover switch.",
                                "applicable_ci_refs": ["ci:sw-01"],
                                "valid_from": datetime(2026, 1, 1, tzinfo=UTC).isoformat(),
                            }
                        ],
                    },
                )
                assert r_rb.status_code == 200
                assert r_rb.json()["upserted_count"] == 1

                r_fc = await client.post(
                    "/rpc/v1/runtime/fast_card",
                    headers=hdrs,
                    json={"tenant_id": tid, "event_id": str(ev_p1)},
                )
                assert r_fc.status_code == 200
                p1_tq_id = r_fc.json()["triage_id"]

                # Approving P1_P2_DEFERRED_SETTLEMENT before timesheets exist -> 409 Conflict!
                r_p1_409 = await client.post(
                    f"/rpc/v1/runtime/triage_queue/{p1_tq_id}/resolve",
                    headers=hdrs,
                    json={"tenant_id": tid, "action": "APPROVE"},
                )
                assert r_p1_409.status_code == 409

                # Engineer logs 1.50h -> APPROVE succeeds -> idempotent 200 -> REJECT 409!
                with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as sconn:
                    with sconn.cursor() as scur:
                        set_tenant(scur, tid)
                        _seed_ts(
                            scur,
                            tenant_id=tid,
                            event_id=ev_p1,
                            engineer_id=eng_id,
                            hours="1.50",
                            ext_ref="ts-rt-p1-1h5",
                        )
                    sconn.commit()

                r_p1_ok = await client.post(
                    f"/rpc/v1/runtime/triage_queue/{p1_tq_id}/resolve",
                    headers=hdrs,
                    json={"tenant_id": tid, "action": "APPROVE", "actor": "sdm_jane"},
                )
                assert r_p1_ok.status_code == 200
                assert r_p1_ok.json()["status"] in ("APPROVED", "AUTO_COMMITTED")
                assert r_p1_ok.json()["resolved_tx_batch_id"] is not None

                r_p1_idem = await client.post(
                    f"/rpc/v1/runtime/triage_queue/{p1_tq_id}/resolve",
                    headers=hdrs,
                    json={"tenant_id": tid, "action": "APPROVE"},
                )
                assert r_p1_idem.status_code == 200
                assert r_p1_idem.json()["already_resolved"] is True

                r_p1_conflict = await client.post(
                    f"/rpc/v1/runtime/triage_queue/{p1_tq_id}/resolve",
                    headers=hdrs,
                    json={"tenant_id": tid, "action": "REJECT"},
                )
                assert r_p1_conflict.status_code == 409

                # 6. Batchless EGM_CHECK_REQUIRED:
                # - without settlement_request -> 409
                # - with GL009 leaking settlement_request -> 400 (GL009)
                # - with hour-mismatch settlement_request -> 409
                # - with valid 2.00h settlement_request -> 200 APPROVED!
                assert (
                    await client.post(
                        f"/rpc/v1/runtime/triage_queue/{tq_batchless}/resolve",
                        headers=hdrs,
                        json={"tenant_id": tid, "action": "APPROVE"},
                    )
                ).status_code == 409

                r_leak = await client.post(
                    f"/rpc/v1/runtime/triage_queue/{tq_batchless}/resolve",
                    headers=hdrs,
                    json={
                        "tenant_id": tid,
                        "action": "APPROVE",
                        "settlement_request": {
                            "tenant_id": tid,
                            "ledger_entries": [
                                {
                                    "event_id": str(ev_batchless),
                                    "agreement_id": str(agr_id),
                                    "engineer_id": eng_id,
                                    "bucket": "ENGINEER_CAPACITY_SOURCE",
                                    "credit_hours": "2.00",
                                },
                                {
                                    "event_id": str(ev_batchless),
                                    "agreement_id": str(agr_id),
                                    "engineer_id": eng_id,
                                    "bucket": "COVERED_AYCE_DELIVERY",
                                    "debit_hours": "2.00",
                                },
                            ],
                            "outbox_notes": [
                                {
                                    "event_id": str(ev_batchless),
                                    "agreement_id": str(agr_id),
                                    "idempotency_key": "bad-public-leak",
                                    "target_system": "archive_spool",
                                    "target_model": "helpdesk.ticket",
                                    "target_record_ref": "TKT-RT-BATCHLESS",
                                    "subtype_xmlid": "mail.mt_comment",
                                    "is_internal": False,
                                    "note_body_md": "Public leak!",
                                }
                            ],
                        },
                    },
                )
                assert r_leak.status_code == 400
                assert r_leak.json()["detail"]["code"] == PublicChatterLeakError.CODE

                r_drift = await client.post(
                    f"/rpc/v1/runtime/triage_queue/{tq_batchless}/resolve",
                    headers=hdrs,
                    json={
                        "tenant_id": tid,
                        "action": "APPROVE",
                        "settlement_request": {
                            "tenant_id": tid,
                            "ledger_entries": [
                                {
                                    "event_id": str(ev_batchless),
                                    "agreement_id": str(agr_id),
                                    "engineer_id": eng_id,
                                    "bucket": "ENGINEER_CAPACITY_SOURCE",
                                    "credit_hours": "5.00",
                                },
                                {
                                    "event_id": str(ev_batchless),
                                    "agreement_id": str(agr_id),
                                    "engineer_id": eng_id,
                                    "bucket": "COVERED_AYCE_DELIVERY",
                                    "debit_hours": "5.00",
                                },
                            ],
                        },
                    },
                )
                assert r_drift.status_code == 409

                r_bl_ok = await client.post(
                    f"/rpc/v1/runtime/triage_queue/{tq_batchless}/resolve",
                    headers=hdrs,
                    json={
                        "tenant_id": tid,
                        "action": "APPROVE",
                        "settlement_request": {
                            "tenant_id": tid,
                            "ledger_entries": [
                                {
                                    "event_id": str(ev_batchless),
                                    "agreement_id": str(agr_id),
                                    "engineer_id": eng_id,
                                    "bucket": "ENGINEER_CAPACITY_SOURCE",
                                    "credit_hours": "2.00",
                                },
                                {
                                    "event_id": str(ev_batchless),
                                    "agreement_id": str(agr_id),
                                    "engineer_id": eng_id,
                                    "bucket": "COVERED_AYCE_DELIVERY",
                                    "debit_hours": "2.00",
                                },
                            ],
                            "outbox_notes": [
                                {
                                    "event_id": str(ev_batchless),
                                    "agreement_id": str(agr_id),
                                    "idempotency_key": "ok-bl-note",
                                    "target_system": "archive_spool",
                                    "target_model": "helpdesk.ticket",
                                    "target_record_ref": "TKT-RT-BATCHLESS",
                                    "note_body_md": "SDM resolved internal note",
                                }
                            ],
                        },
                    },
                )
                assert r_bl_ok.status_code == 200
                assert r_bl_ok.json()["status"] == "APPROVED"
                assert len(r_bl_ok.json()["outbox_ids"]) == 1

                # 7. Harness2 compile -> APPROVE (on pool_max_size=1, zero self-deadlock!) ->
                # triage_event stamps rule_entity_uid -> POST /rpc/v1/sandbox/undo reverses all!
                r_h2 = await client.post(
                    "/rpc/v1/runtime/harness2/compile",
                    headers=hdrs,
                    json={
                        "tenant_id": tid,
                        "rule": {
                            "rule_slug": "mna_split_variation_api",
                            "priority_levels": ["P3"],
                            "required_ci_tags": ["ci:mna-split"],
                            "target_bucket": "VARIATION_DRAFT_OR_APPROVED",
                            "target_realization_class": "HARD_EXTERNAL_CASH",
                            "provenance_entity_uid": str(excl_uid),
                            "markdown_doc": "Bill M&A split tickets >= 2h.",
                            "rule_payload": {
                                "min_hours": "2.00",
                                "agreement_archetypes": ["AYCE"],
                            },
                        },
                    },
                )
                assert r_h2.status_code == 200
                assert r_h2.json()["staged"] is True
                h2_tq_id = r_h2.json()["triage_id"]

                # List OPEN triage_queue rows (with queue_kind filter) -> sees h2_tq_id
                r_list = await client.get(
                    f"/rpc/v1/runtime/triage_queue?tenant_id={tid}"
                    "&status=OPEN&queue_kind=HARNESS2_RULE_PROPOSAL",
                    headers=hdrs,
                )
                assert r_list.status_code == 200
                assert [it["triage_id"] for it in r_list.json()["items"]] == [h2_tq_id]

                # Compile disposable proposal & test REJECT -> idempotent REJECT -> 409 APPROVE
                r_h2_rej_compile = await client.post(
                    "/rpc/v1/runtime/harness2/compile",
                    headers=hdrs,
                    json={
                        "tenant_id": tid,
                        "rule": {
                            "rule_slug": "disposable_reject_rule",
                            "required_ci_tags": ["ci:never"],
                            "target_bucket": "COVERED_AYCE_DELIVERY",
                        },
                    },
                )
                assert r_h2_rej_compile.status_code == 200
                rej_tq_id = r_h2_rej_compile.json()["triage_id"]

                r_rej_1 = await client.post(
                    f"/rpc/v1/runtime/triage_queue/{rej_tq_id}/resolve",
                    headers=hdrs,
                    json={"tenant_id": tid, "action": "REJECT", "notes": "Not needed"},
                )
                assert r_rej_1.status_code == 200 and r_rej_1.json()["status"] == "REJECTED"

                r_rej_2 = await client.post(
                    f"/rpc/v1/runtime/triage_queue/{rej_tq_id}/resolve",
                    headers=hdrs,
                    json={"tenant_id": tid, "action": "REJECT"},
                )
                assert r_rej_2.status_code == 200 and r_rej_2.json()["already_resolved"] is True

                assert (
                    await client.post(
                        f"/rpc/v1/runtime/triage_queue/{rej_tq_id}/resolve",
                        headers=hdrs,
                        json={"tenant_id": tid, "action": "APPROVE"},
                    )
                ).status_code == 409

                # Exercise 400 guards on settlement_request (tenant, empty legs, event, GL001)
                with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as econn:
                    with econn.cursor() as ecur:
                        set_tenant(ecur, tid)
                        ev_extra = seed_work_event(
                            ecur,
                            tenant_id=tid,
                            agreement_id=agr_id,
                            external_event_ref="TKT-RT-EXTRA",
                            priority_level="P4",
                        )
                        _seed_ts(
                            ecur,
                            tenant_id=tid,
                            event_id=ev_extra,
                            engineer_id=eng_id,
                            hours="1.00",
                            ext_ref="ts-rt-extra-1h",
                        )
                        ecur.execute(
                            """
                            INSERT INTO graphlode_ops.triage_queue (
                                tenant_id, queue_kind, status, idempotency_key,
                                event_id, agreement_id, proposed_payload
                            ) VALUES (
                                %s, 'EGM_CHECK_REQUIRED', 'OPEN', 'egm:extra',
                                %s, %s,
                                '{"reason":"manual","candidate_dry_run_request":null}'::jsonb
                            ) RETURNING triage_id;
                            """,
                            (tid, ev_extra, agr_id),
                        )
                        extra_row = ecur.fetchone()
                        assert extra_row is not None
                        tq_extra = extra_row[0]
                    econn.commit()

                for bad_sr in (
                    {"tenant_id": "other_tenant_slug", "ledger_entries": []},
                    {"tenant_id": tid, "ledger_entries": []},
                    {
                        "tenant_id": tid,
                        "ledger_entries": [
                            {
                                "event_id": str(uuid4()),
                                "agreement_id": str(agr_id),
                                "engineer_id": eng_id,
                                "bucket": "ENGINEER_CAPACITY_SOURCE",
                                "credit_hours": "1.00",
                            }
                        ],
                    },
                    {
                        "tenant_id": tid,
                        "ledger_entries": [
                            {
                                "event_id": str(ev_extra),
                                "agreement_id": str(agr_id),
                                "engineer_id": eng_id,
                                "bucket": "ENGINEER_CAPACITY_SOURCE",
                                "credit_hours": "1.00",
                            },
                            {
                                "event_id": str(ev_extra),
                                "agreement_id": str(agr_id),
                                "engineer_id": eng_id,
                                "bucket": "COVERED_AYCE_DELIVERY",
                                "debit_hours": "0.50",
                            },
                        ],
                    },
                ):
                    r_bad_sr = await client.post(
                        f"/rpc/v1/runtime/triage_queue/{tq_extra}/resolve",
                        headers=hdrs,
                        json={"tenant_id": tid, "action": "APPROVE", "settlement_request": bad_sr},
                    )
                    assert r_bad_sr.status_code == 400

                r_h2_app = await client.post(
                    f"/rpc/v1/runtime/triage_queue/{h2_tq_id}/resolve",
                    headers=hdrs,
                    json={"tenant_id": tid, "action": "APPROVE", "actor": "sdm_lead"},
                )
                assert r_h2_app.status_code == 200
                promoted_rule_uid = r_h2_app.json()["resolved_rule_entity_uid"]
                assert promoted_rule_uid is not None
                skill_file = tmp_path / ".graphlode" / "skills" / tid / "mna_split_variation_api.md"
                assert skill_file.exists()

                # Triage ev_p3_rule -> matches promoted rule & stamps rule_entity_uid!
                r_te = await client.post(
                    "/rpc/v1/runtime/triage_event",
                    headers=hdrs,
                    json={"tenant_id": tid, "event_id": str(ev_p3_rule)},
                )
                assert r_te.status_code == 200
                assert r_te.json()["outcome"] == "COMMITTED"
                rule_batch_id = r_te.json()["tx_batch_id"]
                ep_id = r_te.json()["episode_id"]

                # Verify shared TrajectorySink persisted episode with CognitiveTraceEnvelope
                shared_sink = TrajectorySink(tmp_path)
                ep_recs = shared_sink.read_episode(tid, ep_id)
                assert len(ep_recs) == 2
                assert ep_recs[-1].committed is True
                assert ep_recs[-1].cognitive_trace is not None
                assert ep_recs[-1].cognitive_trace.verify_verdict == "SUCCESS"

                # Reverse via Module 02 POST /rpc/v1/sandbox/undo!
                r_undo = await client.post(
                    "/rpc/v1/sandbox/undo",
                    headers=hdrs,
                    json={"tenant_id": tid, "rule_slug": "mna_split_variation_api"},
                )
                assert r_undo.status_code == 200
                assert r_undo.json()["reversed_tx_batch_ids"] == [rule_batch_id]
                assert r_undo.json()["chain_valid"] is True

    try:
        asyncio.run(_exercise_routes())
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


def test_e2e_runtime_triage_sweep_over_world_gen_anz_rpc_and_gcc_archive_cohorts(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    world = generate_synthetic_world(seed=20261209)
    stub = OdooDualProtocolStubServer(world.raw_odoo_state, api_key="e2e-rt-key")
    pool = ConnectionCheckoutPool(db_endpoints.app_dsn, min_size=2, max_size=4)
    created_tenants: list[str] = []

    try:
        coord = IngestionCoordinator(
            pool=pool,
            control_dsn=db_endpoints.control_dsn,
            micro_batch_size=50,
        )
        j2_cli = OdooRpcClient(
            OdooRpcConfig(
                base_url=stub.base_url,
                allowed_origins=frozenset({stub.base_url}),
                api_key="e2e-rt-key",
                protocol="json2",
                db_name="sim_odoo",
            )
        )
        rpc_adapter = ExternalOdooAdapter(j2_cli, slug_prefix="rpc_")

        # Select 2 ANZ tenants over live RPC (rpc_*) and 2 GCC tenants over scrubbed archive (arc_*)
        anz_bases = list(world.tenant_base_slugs[:2])
        gcc_bases = list(world.tenant_base_slugs[5:7])

        for idx, base_slug in enumerate(anz_bases):
            rpc_tid = f"rpc_{base_slug}"
            created_tenants.append(rpc_tid)
            if base_slug in world.studio_mappings_by_base_slug:
                init_d = rpc_adapter.fetch_tenant_delta(rpc_tid, page_size=100)
                coord.ingest_bundle(
                    init_d.model_copy(
                        update={
                            "agreements": [],
                            "work_events": [],
                            "timesheets": [],
                            "clauses": [],
                            "chatter_notes": [],
                            "cursors": [],
                        }
                    ),
                    sync_engineers=False,
                )
                for m_spec in world.studio_mappings_by_base_slug[base_slug]:
                    coord.upsert_studio_mapping(
                        StudioMappingUpsertRequest(tenant_id=rpc_tid, mapping=m_spec)
                    )
            coord.sync_from_external_odoo(
                rpc_adapter,
                OdooSyncRequest(tenant_id=rpc_tid, sync_engineers=(idx == 0), page_size=100),
            )

        raw_dir = tmp_path / "raw_e2e_export"
        ExternalOdooAdapter(j2_cli, slug_prefix="").export_raw_directory(raw_dir)
        studio_lines = [
            json.dumps(
                {
                    "tenant_id": b_slug,
                    "source_model": sp.source_model,
                    "field_aliases": sp.field_aliases,
                    "value_maps": sp.value_maps,
                    "defaults": sp.defaults,
                }
            )
            for b_slug, specs in sorted(world.studio_mappings_by_base_slug.items())
            for sp in specs
        ]
        if studio_lines:
            (raw_dir / "studio_mappings.jsonl").write_text(
                "\n".join(studio_lines) + "\n", encoding="utf-8"
            )

        staging_root = tmp_path / ".graphlode" / "runtime" / "staging_archives"
        staging_root.mkdir(parents=True, exist_ok=True)
        scrub_zip = staging_root / "scrubbed_gcc.zip"
        subprocess.run(
            [
                sys.executable,
                "-I",
                str(SCRUB_SCRIPT),
                "--input-dir",
                str(raw_dir),
                "--output-zip",
                str(scrub_zip),
                "--allow-pdf-text-convert",
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        arc_bundle = ArchiveBundleAdapter(slug_prefix="arc_").load_bundle(
            scrub_zip,
            staging_root=staging_root,
        )
        gcc_tids = {f"arc_{b}" for b in gcc_bases}
        filtered_arc = arc_bundle.model_copy(
            update={
                "tenants": [t for t in arc_bundle.tenants if t.tenant_id in gcc_tids],
                "agreements": [a for a in arc_bundle.agreements if a.tenant_id in gcc_tids],
                "work_events": [w for w in arc_bundle.work_events if w.tenant_id in gcc_tids],
                "timesheets": [ts for ts in arc_bundle.timesheets if ts.tenant_id in gcc_tids],
                "clauses": [c for c in arc_bundle.clauses if c.tenant_id in gcc_tids],
                "chatter_notes": [n for n in arc_bundle.chatter_notes if n.tenant_id in gcc_tids],
                "studio_mappings": {
                    k: v for k, v in arc_bundle.studio_mappings.items() if k[0] in gcc_tids
                },
            }
        )
        created_tenants.extend(sorted(gcc_tids))
        coord.ingest_bundle(filtered_arc, sync_engineers=True)

        # Sign off agreements flagged in world.signoff_agreements
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as aconn:
            with aconn.cursor() as cur:
                for base_slug, agr_ref in world.signoff_agreements:
                    for pref in ("rpc_", "arc_"):
                        cand_tid = f"{pref}{base_slug}"
                        if cand_tid in created_tenants:
                            set_tenant(cur, cand_tid)
                            cur.execute(
                                """
                                UPDATE graphlode.agreements
                                   SET ruleset_status = 'SDM_SIGNED_OFF',
                                       signed_off_by = 'sdm@sim',
                                       signed_off_at = now()
                                 WHERE tenant_id = %s AND external_agreement_ref = %s;
                                """,
                                (cand_tid, agr_ref),
                            )
            aconn.commit()

        app = create_sandbox_app(
            app_dsn=db_endpoints.app_dsn,
            control_dsn=db_endpoints.control_dsn,
            runtime_dir=tmp_path,
            internal_rpc_token="e2e-tok",
        )
        oracle_by_key = {
            (exp.tenant_base_slug, exp.external_event_ref): exp for exp in world.oracle_expectations
        }

        async def _run_sweep() -> None:
            hdrs = {"X-Graphlode-Internal-Token": "e2e-tok"}
            async with app.router.lifespan_context(app):
                client = httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://test",
                )
                async with client:
                    unsigned_false_positives = 0
                    false_positive_commits = 0
                    total_evaluated = 0
                    total_committed = 0

                    for full_tid in created_tenants:
                        base_slug = full_tid.split("_", 1)[1]
                        # 1. Seed runbooks
                        r_rb = await client.post(
                            "/rpc/v1/runtime/runbooks",
                            headers=hdrs,
                            json={
                                "tenant_id": full_tid,
                                "runbooks": [
                                    {
                                        "external_runbook_ref": "rb-core-ha",
                                        "title": "Core Infrastructure HA Recovery",
                                        "steps_md": "1. Verify cluster quorum.\n2. Failover node.",
                                        "applicable_ci_refs": ["ci:fw-core", "ci:ad-dc01"],
                                        "valid_from": "2025-01-01T00:00:00Z",
                                    }
                                ],
                            },
                        )
                        assert r_rb.status_code == 200

                        # 2. Emit Fast Runbook Card on first P1/P2 event
                        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as qconn:
                            with qconn.cursor() as qcur:
                                set_tenant(qcur, full_tid)
                                qcur.execute(
                                    """
                                    SELECT event_id
                                      FROM graphlode.work_events
                                     WHERE tenant_id = %s
                                       AND priority_level IN ('P1', 'P2')
                                     ORDER BY service_timestamp ASC
                                     LIMIT 1;
                                    """,
                                    (full_tid,),
                                )
                                p1_row = qcur.fetchone()
                                qcur.execute(
                                    """
                                    SELECT entity_uid
                                      FROM graphlode.domain_entities
                                     WHERE tenant_id = %s
                                       AND entity_type = 'contract_clause'
                                       AND tx_superseded_at IS NULL
                                       AND canonical_payload->>'clause_category'
                                           IN ('scope_exclusion', 'rate_card')
                                     LIMIT 1;
                                    """,
                                    (full_tid,),
                                )
                                cl_row = qcur.fetchone()
                            qconn.rollback()

                        if p1_row is not None:
                            r_fc = await client.post(
                                "/rpc/v1/runtime/fast_card",
                                headers=hdrs,
                                json={"tenant_id": full_tid, "event_id": str(p1_row[0])},
                            )
                            assert r_fc.status_code == 200

                        # 3. Run triage_batch across all 30 tenant tickets
                        r_tb = await client.post(
                            "/rpc/v1/runtime/triage_batch",
                            headers=hdrs,
                            json={
                                "tenant_id": full_tid,
                                "limit": 50,
                                "include_deferred_p1_p2": True,
                            },
                        )
                        assert r_tb.status_code == 200
                        tb_data = r_tb.json()
                        total_evaluated += tb_data["evaluated_count"]
                        total_committed += tb_data["committed_count"]

                        # Check <5% false-positive gate: zero unsigned/ungrounded variation commits!
                        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as vconn:
                            with vconn.cursor() as vcur:
                                set_tenant(vcur, full_tid)
                                vcur.execute(
                                    """
                                    SELECT we.external_event_ref,
                                           COALESCE(
                                               SUM(cl.economic_value) FILTER (
                                                   WHERE cl.realization_class = 'HARD_EXTERNAL_CASH'
                                               ),
                                               0.00
                                           )
                                      FROM graphlode.work_events we
                                      JOIN graphlode.conservation_ledger cl
                                        ON cl.tenant_id = we.tenant_id
                                       AND cl.event_id = we.event_id
                                     WHERE we.tenant_id = %s
                                     GROUP BY we.external_event_ref;
                                    """,
                                    (full_tid,),
                                )
                                for ev_ref, actual_cash in vcur.fetchall():
                                    exp = oracle_by_key.get((base_slug, str(ev_ref)))
                                    if exp is not None and not exp.final_committed:
                                        # Oracle says batch MUST NOT commit (e.g. unsigned GL002)
                                        unsigned_false_positives += 1
                                        false_positive_commits += 1
                                    elif (
                                        exp is not None
                                        and Decimal(str(actual_cash)) > Decimal("0.00")
                                        and "VARIATION_DRAFT_OR_APPROVED"
                                        not in exp.final_bucket_hours
                                    ):
                                        false_positive_commits += 1
                            vconn.rollback()

                        # 4. Compile a scoped 2-layer Harness2 proposal
                        if cl_row is not None:
                            r_h2 = await client.post(
                                "/rpc/v1/runtime/harness2/compile",
                                headers=hdrs,
                                json={
                                    "tenant_id": full_tid,
                                    "rule": {
                                        "rule_slug": "scoped_cutover_variation",
                                        "required_ci_tags": ["ci:custom-cutover-99"],
                                        "target_bucket": "VARIATION_DRAFT_OR_APPROVED",
                                        "target_realization_class": "HARD_EXTERNAL_CASH",
                                        "provenance_entity_uid": str(cl_row[0]),
                                        "rule_payload": {"min_hours": "4.00"},
                                    },
                                },
                            )
                            assert r_h2.status_code == 200
                            assert r_h2.json()["staged"] is True

                        # 5. Verify hash chain integrity == True via /rpc/v1/sandbox/health
                        r_hlth = await client.get(
                            f"/rpc/v1/sandbox/health?tenant_id={full_tid}&force_verify_chain=true",
                            headers=hdrs,
                        )
                        assert r_hlth.status_code == 200
                        assert r_hlth.json()["chain_valid"] is True

                    assert total_evaluated > 0
                    assert total_committed > 0
                    assert unsigned_false_positives == 0
                    fp_rate = false_positive_commits / float(max(1, total_evaluated))
                    assert fp_rate < 0.05, f"False-positive rate {fp_rate:.2%} breached <5% gate!"

        asyncio.run(_run_sweep())
    finally:
        stub.close()
        pool.close()
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            for t in created_tenants:
                ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (t,))
        with (
            psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn,
            mconn.cursor() as mcur,
        ):
            mcur.execute(
                "DELETE FROM graphlode.capacity_allocations "
                "WHERE engineer_id LIKE 'rpc_eng_sim_%' OR engineer_id LIKE 'arc_eng_sim_%';"
            )


def test_defect_2026_011_triage_queue_stage_defer_and_resolve_e2e(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    """DEFECT-2026-011: black-box P3/P4 staging RPC, defer_settlement=True, and resolve E2E."""
    import uuid as _uuid

    from fastapi.testclient import TestClient

    from graphlode.sandbox.api import create_sandbox_app

    token = "stage-v013-secret-token-0123456789abcdef"
    hdrs = {"X-Graphlode-Internal-Token": token}
    tid = f"t_stage_{_uuid.uuid4().hex[:8]}"
    other_tid = f"t_other_{_uuid.uuid4().hex[:8]}"
    eng_id = f"eng_stage_{_uuid.uuid4().hex[:8]}"
    ev_p3 = _uuid.uuid4()
    ev_p4 = _uuid.uuid4()
    ev_no_ts = _uuid.uuid4()
    ev_other = _uuid.uuid4()
    agr_id = _uuid.uuid4()
    other_agr_id = _uuid.uuid4()
    clause_uid = _uuid.uuid4()

    try:
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            ccur.execute(
                """
                INSERT INTO graphlode.capacity_allocations (
                    engineer_id, external_system, external_engineer_ref,
                    held_clearances, skill_tags, shift_minutes_free, loaded_hourly_cost
                ) VALUES (%s, 'archive_bundle', %s, ARRAY['DISP'], ARRAY['ad'], 480, 120.00);
                """,
                (eng_id, eng_id),
            )

        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn, conn.cursor() as cur:
            for cur_tid, cur_agr in ((tid, agr_id), (other_tid, other_agr_id)):
                set_tenant(cur, cur_tid)
                cur.execute(
                    """
                    INSERT INTO graphlode.tenants (
                        tenant_id, external_system, external_tenant_ref,
                        currency_code, work_calendar_code, timezone_iana, required_clearances
                    ) VALUES (
                        %s, 'archive_bundle', %s, 'AUD',
                        'ANZ_MON_FRI', 'Australia/Sydney', ARRAY['DISP']
                    );
                    """,
                    (cur_tid, f"{cur_tid}:res.partner:1"),
                )
                cur.execute(
                    """
                    INSERT INTO graphlode.agreements (
                        agreement_id, tenant_id, external_system, external_agreement_ref,
                        archetype, valid_window, monthly_mrr, target_ehr_floor,
                        prepaid_hours_cap, rate_card_matrix, ruleset_status,
                        signed_off_by, signed_off_at
                    ) VALUES (
                        %s, %s, 'archive_bundle', 'AGR-STAGE-01',
                        'TM', '[2026-01-01T00:00:00Z,2026-12-31T23:59:59Z)',
                        0.00, 150.00, 0.00,
                        '{"STANDARD":"245.00","AFTER_HOURS":"365.00"}'::jsonb,
                        'SDM_SIGNED_OFF', 'sdm@msp', now()
                    );
                    """,
                    (cur_agr, cur_tid),
                )

            set_tenant(cur, other_tid)
            cur.execute(
                """
                INSERT INTO graphlode.work_events (
                    event_id, tenant_id, agreement_id, external_system,
                    external_source_model, external_event_ref, priority_level,
                    service_timestamp, escalation_tier
                ) VALUES (
                    %s, %s, %s, 'archive_bundle', 'helpdesk.ticket', 'TKT-OTHER-1',
                    'P3', '2026-06-16T02:00:00Z', 'L2'
                );
                """,
                (ev_other, other_tid, other_agr_id),
            )

            set_tenant(cur, tid)
            cur.execute(
                """
                INSERT INTO graphlode.domain_entities (
                    entity_uid, tenant_id, external_system, external_entity_ref,
                    entity_type, schema_version, canonical_payload, valid_window
                ) VALUES (
                    %s, %s, 'archive_bundle', 'AGR-STAGE-01:clause:A2',
                    'contract_clause', '1.0.0',
                    jsonb_build_object(
                        'external_agreement_ref', 'AGR-STAGE-01',
                        'clause_code', 'A2',
                        'clause_category', 'scope_exclusion',
                        'language', 'en',
                        'sanitized_text',
                        'Approved project changes billed at AUD 245.00 per hour (standard).',
                        'rate_overrides', '{"STANDARD":"245.00"}'::jsonb
                    ),
                    '[2026-01-01T00:00:00Z,2026-12-31T23:59:59Z)'
                );
                """,
                (clause_uid, tid),
            )
            cur.execute(
                """
                UPDATE graphlode.agreements
                   SET signed_terms_sha256 = graphlode.compute_agreement_terms_sha256(%s, %s)
                 WHERE tenant_id = %s AND agreement_id = %s;
                """,
                (tid, agr_id, tid, agr_id),
            )
            for ev_id, ref, prio in (
                (ev_p3, "TKT-STAGE-P3", "P3"),
                (ev_p4, "TKT-STAGE-P4", "P4"),
                (ev_no_ts, "TKT-STAGE-NOTS", "P3"),
            ):
                cur.execute(
                    """
                    INSERT INTO graphlode.work_events (
                        event_id, tenant_id, agreement_id, external_system,
                        external_source_model, external_event_ref, priority_level,
                        service_timestamp, escalation_tier
                    ) VALUES (
                        %s, %s, %s, 'archive_bundle', 'helpdesk.ticket', %s,
                        %s, '2026-06-16T02:00:00Z', 'L2'
                    );
                    """,
                    (ev_id, tid, agr_id, ref, prio),
                )
            for idx, ev_id in enumerate((ev_p3, ev_p4), start=1):
                cur.execute(
                    """
                    INSERT INTO graphlode.domain_entities (
                        tenant_id, external_system, external_entity_ref,
                        entity_type, schema_version, canonical_payload, valid_window
                    ) VALUES (
                        %s, 'archive_bundle', %s,
                        'timesheet_entry', '1.0.0',
                        jsonb_build_object(
                            'event_id', %s::text,
                            'engineer_id', %s::text,
                            'hours', '2.00'
                        ),
                        '[2026-06-16T02:00:00Z,infinity)'
                    );
                    """,
                    (tid, f"TS-STAGE-{idx}", str(ev_id), eng_id),
                )
            conn.commit()

        app = create_sandbox_app(
            app_dsn=db_endpoints.app_dsn,
            control_dsn=db_endpoints.control_dsn,
            runtime_dir=tmp_path,
            internal_rpc_token=token,
        )
        with TestClient(app) as client:
            # 1. Fail-closed auth & caller proposed_payload rejection (extra="forbid")
            r_unauth = client.post(
                "/rpc/v1/runtime/triage_queue/stage",
                json={"tenant_id": tid, "event_ids": [str(ev_p3)], "reason": "harness"},
            )
            assert r_unauth.status_code == 401

            r_forbid = client.post(
                "/rpc/v1/runtime/triage_queue/stage",
                headers=hdrs,
                json={
                    "tenant_id": tid,
                    "event_ids": [str(ev_p3)],
                    "reason": "harness",
                    "proposed_payload": {"injected": True},
                },
            )
            assert r_forbid.status_code == 422

            # Blank or ASCII-control-char reason rejected by validator (422)
            for bad_reason in ("   ", "bad\nreason"):
                r_br = client.post(
                    "/rpc/v1/runtime/triage_queue/stage",
                    headers=hdrs,
                    json={"tenant_id": tid, "event_ids": [str(ev_p3)], "reason": bad_reason},
                )
                assert r_br.status_code == 422

            # 2. Cross-tenant UUID fails atomically with 404 and zero partial inserts
            r_xten = client.post(
                "/rpc/v1/runtime/triage_queue/stage",
                headers=hdrs,
                json={"tenant_id": tid, "event_ids": [str(ev_p3), str(ev_other)], "reason": "x"},
            )
            assert r_xten.status_code == 404
            r_q0 = client.get(
                f"/rpc/v1/runtime/triage_queue?tenant_id={tid}&status=OPEN",
                headers=hdrs,
            )
            assert r_q0.status_code == 200 and r_q0.json()["items"] == []

            # 3. Stage P3 (UNSETTLED) + ev_no_ts (AWAITING_TIMESHEETS)
            r_stage = client.post(
                "/rpc/v1/runtime/triage_queue/stage",
                headers=hdrs,
                json={
                    "tenant_id": tid,
                    "event_ids": [str(ev_p3), str(ev_no_ts)],
                    "reason": "blackbox_harness_stage",
                },
            )
            assert r_stage.status_code == 200, r_stage.text
            st_data = r_stage.json()
            assert len(st_data["items"]) == 2
            p3_item, nots_item = st_data["items"]
            assert p3_item["event_id"] == str(ev_p3)
            assert p3_item["status"] == "OPEN"
            assert p3_item["created"] is True
            triage_id_p3 = p3_item["triage_id"]
            assert triage_id_p3 is not None
            assert nots_item["event_id"] == str(ev_no_ts)
            assert nots_item["triage_id"] is None
            assert nots_item["status"] == "AWAITING_TIMESHEETS"
            assert nots_item["created"] is False

            # 4. Simulate candidate_dry_run_request on OPEN row; re-stage MUST NOT clobber
            with (
                psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn,
                conn.cursor() as cur,
            ):
                set_tenant(cur, tid)
                cur.execute(
                    """
                    UPDATE graphlode_ops.triage_queue
                       SET proposed_payload = jsonb_set(
                           proposed_payload,
                           '{candidate_dry_run_request}',
                           '{"sentinel":"keep_me"}'::jsonb
                       )
                     WHERE tenant_id = %s AND triage_id = %s;
                    """,
                    (tid, triage_id_p3),
                )
                conn.commit()

            r_stage2 = client.post(
                "/rpc/v1/runtime/triage_queue/stage",
                headers=hdrs,
                json={"tenant_id": tid, "event_ids": [str(ev_p3)], "reason": "second_call"},
            )
            assert r_stage2.status_code == 200
            assert r_stage2.json()["items"][0]["triage_id"] == triage_id_p3
            assert r_stage2.json()["items"][0]["created"] is False

            # Option 2: triage_event(defer_settlement=True) on P3 (non-clobber) & P4 (new)
            r_def_p3 = client.post(
                "/rpc/v1/runtime/triage_event",
                headers=hdrs,
                json={"tenant_id": tid, "event_id": str(ev_p3), "defer_settlement": True},
            )
            assert r_def_p3.status_code == 200, r_def_p3.text
            assert r_def_p3.json()["outcome"] == "ESCALATED_CHECK_REQUIRED"
            assert r_def_p3.json()["triage_id"] == triage_id_p3

            r_def_p4 = client.post(
                "/rpc/v1/runtime/triage_event",
                headers=hdrs,
                json={"tenant_id": tid, "event_id": str(ev_p4), "defer_settlement": True},
            )
            assert r_def_p4.status_code == 200, r_def_p4.text
            assert r_def_p4.json()["outcome"] == "ESCALATED_CHECK_REQUIRED"
            assert r_def_p4.json()["triage_id"] is not None

            # Confirm candidate_dry_run_request was NEVER clobbered and ledger still has 0 rows
            r_q1 = client.get(
                f"/rpc/v1/runtime/triage_queue?tenant_id={tid}&status=OPEN",
                headers=hdrs,
            )
            p3_qrow = next(it for it in r_q1.json()["items"] if it["triage_id"] == triage_id_p3)
            assert p3_qrow["proposed_payload"]["candidate_dry_run_request"] == {
                "sentinel": "keep_me"
            }

            # 5. Dry-run (commit=False) then settle via /triage_queue/{id}/resolve -> QBR pack
            settlement_payload = {
                "tenant_id": tid,
                "commit": False,
                "ledger_entries": [
                    {
                        "event_id": str(ev_p3),
                        "agreement_id": str(agr_id),
                        "engineer_id": eng_id,
                        "bucket": "ENGINEER_CAPACITY_SOURCE",
                        "credit_hours": "2.00",
                        "debit_hours": "0.00",
                        "economic_value": "0.00",
                    },
                    {
                        "event_id": str(ev_p3),
                        "agreement_id": str(agr_id),
                        "engineer_id": eng_id,
                        "bucket": "VARIATION_DRAFT_OR_APPROVED",
                        "realization_class": "HARD_EXTERNAL_CASH",
                        "debit_hours": "2.00",
                        "credit_hours": "0.00",
                        "economic_value": "490.00",
                        "provenance_entity_uid": str(clause_uid),
                    },
                ],
            }
            r_dry = client.post("/rpc/v1/sandbox/dry_run", headers=hdrs, json=settlement_payload)
            assert r_dry.status_code == 200 and r_dry.json()["valid"] is True

            r_res = client.post(
                f"/rpc/v1/runtime/triage_queue/{triage_id_p3}/resolve",
                headers=hdrs,
                json={
                    "tenant_id": tid,
                    "action": "APPROVE",
                    "actor": "blackbox_harness",
                    "notes": "Verified via dry_run",
                    "settlement_request": settlement_payload,
                },
            )
            assert r_res.status_code == 200, r_res.text
            assert r_res.json()["status"] == "APPROVED"
            assert r_res.json()["resolved_tx_batch_id"] is not None

            # Verify QBR pack reports exact server-computed 490.00 and valid hash chain
            r_qbr = client.get(
                f"/rpc/v1/workbench/tenants/{tid}/qbr_pack.json"
                "?period_start=2026-06-01T00:00:00Z&period_end=2026-07-01T00:00:00Z",
                headers=hdrs,
            )
            assert r_qbr.status_code == 200, r_qbr.text
            sc = r_qbr.json()["scorecard"]
            assert Decimal(str(sc["column_a_hard_external_cash"])) == Decimal("490.00")
            assert sc["chain_proof"]["valid"] is True
            assert sc["chain_proof"]["checked_rows"] == 2

            # Post-settlement re-stage & defer_settlement=True both report ALREADY_SETTLED cleanly
            r_st_done = client.post(
                "/rpc/v1/runtime/triage_queue/stage",
                headers=hdrs,
                json={"tenant_id": tid, "event_ids": [str(ev_p3)], "reason": "post_settle"},
            )
            assert r_st_done.status_code == 200
            assert r_st_done.json()["items"][0]["status"] == "ALREADY_SETTLED"
            assert r_st_done.json()["items"][0]["triage_id"] is None
            r_def_done = client.post(
                "/rpc/v1/runtime/triage_event",
                headers=hdrs,
                json={"tenant_id": tid, "event_id": str(ev_p3), "defer_settlement": True},
            )
            assert r_def_done.status_code == 200
            assert r_def_done.json()["outcome"] == "ALREADY_SETTLED"

            # Verify NEGATIVE_DRIFT under defer_settlement=True escalates without clobbering
            with (
                psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn,
                conn.cursor() as cur,
            ):
                set_tenant(cur, tid)
                cur.execute(
                    """
                    UPDATE graphlode.domain_entities
                       SET tx_superseded_at = now()
                     WHERE tenant_id = %s
                       AND entity_type = 'timesheet_entry'
                       AND canonical_payload->>'event_id' = %s;
                    """,
                    (tid, str(ev_p3)),
                )
                cur.execute(
                    """
                    INSERT INTO graphlode.domain_entities (
                        tenant_id, external_system, external_entity_ref,
                        entity_type, schema_version, canonical_payload, valid_window
                    ) VALUES (
                        %s, 'archive_bundle', 'TS-STAGE-NEG',
                        'timesheet_entry', '1.0.0',
                        jsonb_build_object(
                            'event_id', %s::text,
                            'engineer_id', %s::text,
                            'hours', '1.00'
                        ),
                        '[2026-06-16T02:00:00Z,infinity)'
                    );
                    """,
                    (tid, str(ev_p3), eng_id),
                )
                conn.commit()
            r_def_neg = client.post(
                "/rpc/v1/runtime/triage_event",
                headers=hdrs,
                json={"tenant_id": tid, "event_id": str(ev_p3), "defer_settlement": True},
            )
            assert r_def_neg.status_code == 200, r_def_neg.text
            assert r_def_neg.json()["outcome"] == "ESCALATED_CHECK_REQUIRED"
            assert r_def_neg.json()["triage_id"] is not None
    finally:
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            for t in (tid, other_tid):
                ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (t,))
        with (
            psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn,
            mconn.cursor() as mcur,
        ):
            mcur.execute(
                "DELETE FROM graphlode.capacity_allocations WHERE engineer_id = %s;",
                (eng_id,),
            )
