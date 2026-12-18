"""v0.2.1 security, RBAC, rate-limit, SOP impact-probe, dead-letter, worker & offboard tests."""

from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import httpx
import psycopg

from graphlode.sandbox.api import create_sandbox_app
from graphlode.sandbox.engine import ConnectionCheckoutPool
from graphlode.sandbox.outbox import LocalSpoolTransport
from graphlode.sandbox.worker import offboard_tenant, run_worker_cycle
from graphlode.workbench.api import create_workbench_router
from tests.conftest import (
    DbEndpoints,
    seed_agreement,
    seed_domain_entity,
    seed_engineer,
    seed_tenant,
    seed_work_event,
)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_v0_2_1_rbac_actor_enforcement_rate_limit_and_sop_impact_probe(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    """Verify named operator RBAC, server-derived actor, 429 rate-limit, and SOP impact_probe."""
    tid = f"t_v021_{uuid4().hex[:6]}"
    eng_id = f"eng_v21_{uuid4().hex[:6]}"
    rpc_token = "rpc-v021-secret-token-" + ("k" * 16)

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(
            ccur, engineer_id=eng_id, allowed_tenant_ids=[tid], loaded_hourly_cost="100.00"
        )

    with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
        with conn.cursor() as cur:
            seed_tenant(cur, tenant_id=tid, timezone_iana="UTC")
            agr_draft = seed_agreement(
                cur,
                tenant_id=tid,
                external_agreement_ref="AGR-RBAC-1",
                archetype="AYCE",
                ruleset_status="DRAFT_UNVERIFIED",
            )
            agr_live = seed_agreement(
                cur,
                tenant_id=tid,
                external_agreement_ref="AGR-SOP-LIVE",
                archetype="AYCE",
                ruleset_status="SDM_SIGNED_OFF",
            )
            clause_uid = seed_domain_entity(
                cur,
                tenant_id=tid,
                entity_type="contract_clause",
                external_entity_ref="cl-v21-var",
                canonical_payload={
                    "external_agreement_ref": "AGR-SOP-LIVE",
                    "clause_role": "BILLABLE_VARIATION",
                    "sanitized_text": "Out-of-scope variation.",
                },
            )
            ev_id = seed_work_event(
                cur,
                tenant_id=tid,
                agreement_id=agr_live,
                external_event_ref="TKT-SOP-IMP-1",
                service_timestamp="2026-06-15T10:00:00Z",
                custom_fields={"work_scope": "in_scope_routine"},
            )
            tx_b = uuid4()
            cur.execute(
                """
                INSERT INTO graphlode.conservation_ledger (
                    tx_batch_id, tenant_id, tenant_seq, event_id, agreement_id,
                    engineer_id, bucket, realization_class, debit_hours, credit_hours,
                    economic_value, provenance_entity_uid, prev_hash, row_hash
                ) VALUES
                    (%s, %s, 0, %s, %s, %s, 'ENGINEER_CAPACITY_SOURCE', NULL,
                     0.00, 2.00, 0.00, NULL, repeat('0', 64), repeat('0', 64)),
                    (%s, %s, 0, %s, %s, %s, 'VARIATION_DRAFT_OR_APPROVED', 'HARD_EXTERNAL_CASH',
                     2.00, 0.00, 440.00, %s, repeat('0', 64), repeat('0', 64));
                """,
                (
                    tx_b,
                    tid,
                    ev_id,
                    agr_live,
                    eng_id,
                    tx_b,
                    tid,
                    ev_id,
                    agr_live,
                    eng_id,
                    clause_uid,
                ),
            )
        conn.commit()

    from fastapi import FastAPI

    pool = ConnectionCheckoutPool(db_endpoints.app_dsn, min_size=1, max_size=4)
    operators = [
        {
            "username": "alice@msp.local",
            "password_sha256": _sha256("AlicePass!2026"),
            "role": "SDM_ADMIN",
        },
        {"username": "bob_auditor@msp.local", "password": "BobAudit!2026", "role": "AUDITOR"},
    ]
    wb_app = FastAPI()
    wb_app.include_router(
        create_workbench_router(
            pool=pool,
            runtime_dir=tmp_path,
            internal_rpc_token=rpc_token,
            workbench_operators=operators,
            login_rate_limit_max_attempts=3,
            login_rate_limit_window_seconds=60,
        )
    )

    try:

        async def _run() -> None:
            transport = httpx.ASGITransport(app=wb_app)

            # 1. Sliding-window rate-limiter returns 429 + Retry-After after 3 bad attempts
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as cli_rl:
                for _ in range(3):
                    r_bad = await cli_rl.post(
                        "/rpc/v1/workbench/session",
                        headers={"X-Graphlode-Request": "1"},
                        json={"username": "alice@msp.local", "password": "wrong"},
                    )
                    assert r_bad.status_code == 401
                r_429 = await cli_rl.post(
                    "/rpc/v1/workbench/session",
                    headers={"X-Graphlode-Request": "1"},
                    json={"username": "alice@msp.local", "password": "wrong"},
                )
                assert r_429.status_code == 429
                assert int(r_429.headers["retry-after"]) >= 1

            # Fresh router instance to test RBAC + actor enforcement cleanly
            wb_app2 = FastAPI()
            wb_app2.include_router(
                create_workbench_router(
                    pool=pool,
                    runtime_dir=tmp_path,
                    internal_rpc_token=rpc_token,
                    workbench_operators=operators,
                )
            )
            t2 = httpx.ASGITransport(app=wb_app2)

            # 2. AUDITOR can read Scorecard & Onboarding (SSR hides writes) -> 403 on writes
            async with httpx.AsyncClient(transport=t2, base_url="http://test") as cli_aud:
                r_aud_login = await cli_aud.post(
                    "/rpc/v1/workbench/session",
                    headers={"X-Graphlode-Request": "1"},
                    json={"username": "bob_auditor@msp.local", "password": "BobAudit!2026"},
                )
                assert r_aud_login.status_code == 200
                assert r_aud_login.json()["actor"] == "bob_auditor@msp.local"
                assert r_aud_login.json()["role"] == "AUDITOR"

                assert (
                    await cli_aud.get(f"/rpc/v1/workbench/tenants/{tid}/onboarding")
                ).status_code == 200
                r_ssr_aud = await cli_aud.get(f"/workbench/tenants/{tid}/onboarding")
                assert r_ssr_aud.status_code == 200
                assert "bob_auditor@msp.local (AUDITOR)" in r_ssr_aud.text
                assert "sign-off-agreement-btn" not in r_ssr_aud.text

                r_aud_forbid = await cli_aud.post(
                    f"/rpc/v1/workbench/tenants/{tid}/agreements/{agr_draft}/sign_off",
                    headers={"X-Graphlode-Request": "1"},
                    json={"actor": "spoofed_admin"},
                )
                assert r_aud_forbid.status_code == 403
                assert "AUDITOR" in r_aud_forbid.json()["detail"]

            # 3. SDM_ADMIN sign-off forces server-derived actor (cannot spoof actor in JSON body)
            async with httpx.AsyncClient(transport=t2, base_url="http://test") as cli_adm:
                r_adm_login = await cli_adm.post(
                    "/rpc/v1/workbench/session",
                    headers={"X-Graphlode-Request": "1"},
                    json={"username": "alice@msp.local", "password": "AlicePass!2026"},
                )
                assert r_adm_login.status_code == 200
                assert r_adm_login.json()["role"] == "SDM_ADMIN"

                r_sign = await cli_adm.post(
                    f"/rpc/v1/workbench/tenants/{tid}/agreements/{agr_draft}/sign_off",
                    headers={"X-Graphlode-Request": "1"},
                    json={"actor": "spoofed_eve@evil.example", "notes": "Verified"},
                )
                assert r_sign.status_code == 200
                assert r_sign.json()["signed_off_by"] == "alice@msp.local"

                # 4. Upsert & approve SOP predicate -> populates 50-ticket SAVEPOINT impact_probe!
                r_up = await cli_adm.post(
                    f"/rpc/v1/workbench/tenants/{tid}/sop_predicates",
                    headers={"X-Graphlode-Request": "1"},
                    json={
                        "sop_rule_code": "SOP_IMP_TEST",
                        "source_doc_sha256": _sha256("sop-impact-doc"),
                        "applies_to_buckets": ["VARIATION_DRAFT_OR_APPROVED"],
                        "condition_ast": {
                            "op": "field_eq",
                            "source": "custom_fields",
                            "key": "work_scope",
                            "value": "in_scope_routine",
                        },
                        "effect": "FORBID_BUCKET",
                        "effect_params": {},
                        "remediation_hint": "Routine scope cannot be billed.",
                    },
                )
                assert r_up.status_code == 200
                pred_id = r_up.json()["predicate"]["predicate_id"]

                r_app = await cli_adm.post(
                    f"/rpc/v1/workbench/tenants/{tid}/sop_predicates/{pred_id}/approve",
                    headers={"X-Graphlode-Request": "1"},
                    json={"actor": "spoofed_other"},
                )
                assert r_app.status_code == 200
                body = r_app.json()
                assert body["predicate"]["signed_off_by"] == "alice@msp.local"
                probe = body["impact_probe"]
                assert probe is not None
                assert probe["zero_residue_savepoint"] is True
                assert probe["tickets_evaluated"] == 1
                assert probe["tickets_matched_count"] == 1
                assert probe["tickets_would_violate_count"] == 1
                assert Decimal(probe["total_affected_hours"]) == Decimal("2.00")
                assert Decimal(probe["total_affected_value"]) == Decimal("440.00")
                assert probe["affected_events"][0]["external_event_ref"] == "TKT-SOP-IMP-1"

        asyncio.run(_run())
    finally:
        pool.close()
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))


def test_v0_2_1_dry_run_forbids_cypher_dead_letter_recovery_worker_and_offboard(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    """Verify HTTP dry_run forbids cypher_calls, dead-letter API, worker cycle, and offboard."""
    tid = f"t_v21w_{uuid4().hex[:6]}"
    rpc_token = "rpc-v021-worker-token-" + ("z" * 16)

    with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
        with conn.cursor() as cur:
            seed_tenant(cur, tenant_id=tid, timezone_iana="UTC")
            agr_id = seed_agreement(cur, tenant_id=tid, ruleset_status="SDM_SIGNED_OFF")
            ev_id = seed_work_event(cur, tenant_id=tid, agreement_id=agr_id)
            cur.execute(
                """
                INSERT INTO graphlode_ops.outbox_queue (
                    tenant_id, event_id, agreement_id, idempotency_key,
                    target_system, target_model, target_record_ref,
                    subtype_xmlid, is_internal, recipient_partner_ids,
                    note_body_md, status, attempt_count, max_attempts, last_error, deliver_after
                ) VALUES (
                    %s, %s, %s, 'dlq-test-key-1',
                    'odoo_ext', 'helpdesk.ticket', '999',
                    'mail.mt_note', true, '{}'::bigint[],
                    'Internal test note', 'DEAD_LETTER', 5, 5, 'simulated_502', %s
                )
                RETURNING outbox_id;
                """,
                (tid, ev_id, agr_id, datetime.now(UTC)),
            )
            dl_row = cur.fetchone()
            assert dl_row is not None
            dl_id = str(dl_row[0])
        conn.commit()

    app = create_sandbox_app(
        app_dsn=db_endpoints.app_dsn,
        control_dsn=db_endpoints.control_dsn,
        runtime_dir=tmp_path,
        default_grace_seconds=0,
        internal_rpc_token=rpc_token,
    )
    headers = {"X-Graphlode-Internal-Token": rpc_token}

    try:

        async def _run() -> None:
            async with app.router.lifespan_context(app):
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as cli:
                    # 1. X-Request-ID header echoed
                    r_hz = await cli.get("/healthz", headers={"X-Request-ID": "req-test-42"})
                    assert r_hz.status_code == 200
                    assert r_hz.headers["x-request-id"] == "req-test-42"

                    # 2. HTTP /rpc/v1/sandbox/dry_run forbids arbitrary cypher_calls (C-B01)
                    r_cyp = await cli.post(
                        "/rpc/v1/sandbox/dry_run",
                        headers=headers,
                        json={
                            "tenant_id": tid,
                            "commit": False,
                            "cypher_calls": [{"query": "RETURN 1", "params": {}}],
                        },
                    )
                    assert r_cyp.status_code == 200
                    assert r_cyp.json()["valid"] is False
                    assert r_cyp.json()["gl_code"] == "GL008"

                    # 3. Dead-letter list -> requeue -> worker cycle dispatches cleanly
                    r_dl = await cli.get(
                        f"/rpc/v1/sandbox/outbox/dead_letters?tenant_id={tid}",
                        headers=headers,
                    )
                    assert r_dl.status_code == 200
                    assert len(r_dl.json()["items"]) == 1
                    assert r_dl.json()["items"][0]["outbox_id"] == dl_id

                    r_req = await cli.post(
                        f"/rpc/v1/sandbox/outbox/dead_letters/{dl_id}/requeue?tenant_id={tid}",
                        headers=headers,
                    )
                    assert r_req.status_code == 200
                    assert r_req.json()["status"] == "PENDING"

                    # Run one worker daemon cycle
                    w_pool = ConnectionCheckoutPool(db_endpoints.app_dsn, min_size=1, max_size=2)
                    try:
                        totals = run_worker_cycle(
                            w_pool,
                            transport=LocalSpoolTransport(runtime_dir=tmp_path),
                            batch_limit=10,
                        )
                        assert totals["dispatched"] >= 1
                    finally:
                        w_pool.close()

                    # Health last_outbox_error is NULL now that the row is DISPATCHED!
                    r_h = await cli.get(
                        f"/rpc/v1/sandbox/health?tenant_id={tid}",
                        headers=headers,
                    )
                    assert r_h.status_code == 200
                    assert r_h.json()["status"] == "ok"
                    assert r_h.json()["dead_letter_count"] == 0
                    assert r_h.json()["last_outbox_error"] is None

                    # 4. Zero-SSH offboard endpoint removes tenant cleanly
                    r_off = await cli.post(
                        f"/rpc/v1/admin/tenants/{tid}/offboard",
                        headers=headers,
                    )
                    assert r_off.status_code == 200
                    assert r_off.json()["offboarded"] is True

        asyncio.run(_run())

        # Also verify offboard_tenant helper is idempotent on already-removed tenant
        assert offboard_tenant(
            control_dsn=db_endpoints.control_dsn, tenant_id=tid, runtime_dir=tmp_path
        )
    finally:
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
