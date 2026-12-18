"""Failing-first Phase 4 tests for /rpc/v1/ingest/* HTTP codes and 300-ticket parity."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import uuid
import zipfile
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import psycopg

from graphlode.adapters import (
    ArchiveBundleAdapter,
    ExternalOdooAdapter,
    ExternalOdooRpcTransport,
    IngestionCoordinator,
    OdooRpcClient,
    OdooRpcConfig,
    OdooSyncRequest,
    StudioMappingUpsertRequest,
    create_ingest_router,
)
from graphlode.db.errors import (
    BlockHoursExhaustedError,
    ClearanceMismatchError,
    CypherInjectionError,
    EntitlementMismatchError,
    LedgerImbalanceError,
    PublicChatterLeakError,
    RulesetUnsignedError,
    SopPolicyViolationError,
    TenantContextError,
    WaiverExpiredError,
)
from graphlode.sandbox.api import create_sandbox_app
from graphlode.sandbox.engine import ConnectionCheckoutPool, SandboxEngine
from graphlode.sandbox.outbox import LocalSpoolTransport, OutboxWorker
from graphlode.sandbox.trajectory import TrajectorySink
from tests.conftest import DbEndpoints, set_tenant
from tests.simulation.world_gen import OdooDualProtocolStubServer, generate_synthetic_world

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRUB_SCRIPT = REPO_ROOT / "scripts" / "graphlode_scrub.py"


def test_ingest_fastapi_router_http_status_codes_auth_containment_and_optional_control_dsn(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    assert callable(create_ingest_router)
    tid = f"tenant_ing_api_{uuid.uuid4().hex[:6]}"
    staging_root = tmp_path / ".graphlode" / "runtime" / "staging_archives"
    t_stage = staging_root / tid
    t_stage.mkdir(parents=True)

    valid_zip = t_stage / "bundle.zip"
    with zipfile.ZipFile(valid_zip, "w") as zf:
        zf.writestr(
            "manifest.json",
            json.dumps({"format_version": "1.0", "tenants": [tid], "contract_files": []}),
        )
        zf.writestr(
            "partners.jsonl",
            json.dumps(
                {
                    "id": 1,
                    "commercial_partner_id": 1,
                    "is_company": True,
                    "tenant_id": tid,
                    "currency_code": "AUD",
                    "work_calendar_code": "ANZ_MON_FRI",
                    "timezone_iana": "Australia/Sydney",
                }
            )
            + "\n",
        )

    outside_zip = tmp_path / "outside.zip"
    outside_zip.write_bytes(valid_zip.read_bytes())
    sym_zip = t_stage / "sym.zip"
    sym_zip.symlink_to(outside_zip)

    # Boot standalone create_sandbox_app WITHOUT control_dsn or odoo_client (archive-pov mode)
    token = "ingest-test-token-42"
    app_no_odoo = create_sandbox_app(
        app_dsn=db_endpoints.app_dsn,
        control_dsn=None,
        runtime_dir=tmp_path,
        internal_rpc_token=token,
    )

    async def _run_api_checks() -> None:
        hdrs = {"X-Graphlode-Internal-Token": token}
        async with app_no_odoo.router.lifespan_context(app_no_odoo):
            transport = httpx.ASGITransport(app=app_no_odoo)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                # 1. Missing token -> 401
                r_401 = await client.get(f"/rpc/v1/ingest/cursors?tenant_id={tid}")
                assert r_401.status_code == 401

                # 2. GL007 invalid tenant_id -> 400 (NOT 422!)
                for method, path, body in [
                    ("GET", "/rpc/v1/ingest/cursors?tenant_id=../BAD", None),
                    (
                        "POST",
                        "/rpc/v1/ingest/archive",
                        {"archive_relpath": "bundle.zip", "tenant_id": "../BAD"},
                    ),
                    (
                        "PUT",
                        "/rpc/v1/ingest/studio_mapping",
                        {
                            "tenant_id": "../BAD",
                            "mapping": {"source_model": "helpdesk.ticket"},
                        },
                    ),
                ]:
                    r_gl007 = await client.request(method, path, headers=hdrs, json=body)
                    assert r_gl007.status_code == 400
                    assert r_gl007.json()["detail"]["code"] == TenantContextError.CODE

                # 3. Path escape & symlink on /archive -> 400
                r_esc = await client.post(
                    "/rpc/v1/ingest/archive",
                    headers=hdrs,
                    json={"archive_relpath": "../../outside.zip", "tenant_id": tid},
                )
                assert r_esc.status_code == 400

                r_sym = await client.post(
                    "/rpc/v1/ingest/archive",
                    headers=hdrs,
                    json={"archive_relpath": "sym.zip", "tenant_id": tid},
                )
                assert r_sym.status_code == 400

                # 4. /odoo/sync when odoo_client is None -> 503
                r_503 = await client.post(
                    "/rpc/v1/ingest/odoo/sync",
                    headers=hdrs,
                    json={"tenant_id": tid, "sync_engineers": False},
                )
                assert r_503.status_code == 503

                # 5. Valid staged archive ingest + unlink_after_ingest + studio_mapping + cursors
                r_ok = await client.post(
                    "/rpc/v1/ingest/archive",
                    headers=hdrs,
                    json={
                        "archive_relpath": "bundle.zip",
                        "tenant_id": tid,
                        "sync_engineers": False,
                        "unlink_after_ingest": True,
                    },
                )
                assert r_ok.status_code == 200
                assert r_ok.json()["tenants_synced"] == 1
                assert not valid_zip.exists()

                r_map = await client.put(
                    "/rpc/v1/ingest/studio_mapping",
                    headers=hdrs,
                    json={
                        "tenant_id": tid,
                        "mapping": {
                            "source_model": "helpdesk.ticket",
                            "field_aliases": {"priority_level": "x_sev"},
                        },
                    },
                )
                assert r_map.status_code == 200
                assert r_map.json()["unchanged"] is False

                r_cur = await client.get(
                    f"/rpc/v1/ingest/cursors?tenant_id={tid}",
                    headers=hdrs,
                )
                assert r_cur.status_code == 200
                assert r_cur.json()["cursors"] == []

        # Also verify 409 (AgreementWindowConflictError), 502 (OdooPayloadTooLargeError),
        # 503 (sync_engineers=True without control_dsn), and 200 (/odoo/sync) with stub server
        mini_stub = OdooDualProtocolStubServer(
            {
                "hr.employee": [],
                "res.partner": [],
                "sale.order": [],
                "ir.attachment": [],
                "helpdesk.ticket": [],
                "project.task": [],
                "account.analytic.line": [],
                "mail.message": [],
            },
            api_key="stub-k",
        )
        try:
            ok_client = OdooRpcClient(
                OdooRpcConfig(
                    base_url=mini_stub.base_url,
                    allowed_origins=frozenset({mini_stub.base_url}),
                    api_key="stub-k",
                )
            )
            bad_client = OdooRpcClient(
                OdooRpcConfig(
                    base_url=mini_stub.base_url,
                    allowed_origins=frozenset({mini_stub.base_url}),
                    api_key="wrong-key",
                )
            )
            app_with_odoo = create_sandbox_app(
                app_dsn=db_endpoints.app_dsn,
                control_dsn=None,
                odoo_client=ok_client,
                runtime_dir=tmp_path,
                internal_rpc_token=token,
            )
            app_bad_odoo = create_sandbox_app(
                app_dsn=db_endpoints.app_dsn,
                control_dsn=db_endpoints.control_dsn,
                odoo_client=bad_client,
                runtime_dir=tmp_path,
                internal_rpc_token=token,
            )

            async with app_with_odoo.router.lifespan_context(app_with_odoo):
                c1 = httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app_with_odoo),
                    base_url="http://test",
                )
                async with c1:
                    # sync_engineers=True when control_dsn=None -> 503
                    r_503_ctrl = await c1.post(
                        "/rpc/v1/ingest/odoo/sync",
                        headers=hdrs,
                        json={"tenant_id": tid, "sync_engineers": True},
                    )
                    assert r_503_ctrl.status_code == 503

                    # sync_engineers=False with live odoo_client -> 200
                    r_200_sync = await c1.post(
                        "/rpc/v1/ingest/odoo/sync",
                        headers=hdrs,
                        json={"tenant_id": tid, "sync_engineers": False},
                    )
                    assert r_200_sync.status_code == 200

                    # Seed 2 disjoint historical agreements and ingest an overlapping archive -> 409
                    with (
                        psycopg.connect(db_endpoints.app_dsn, autocommit=False) as sconn,
                        sconn.cursor() as scur,
                    ):
                        set_tenant(scur, tid)
                        scur.execute(
                            """
                            INSERT INTO graphlode.agreements (
                                tenant_id, external_system, external_agreement_ref, archetype,
                                valid_window, monthly_mrr, target_ehr_floor, rate_card_matrix
                            ) VALUES
                                (%s, 'archive_bundle', 'AGR-409', 'AYCE',
                                 '[2024-01-01T00:00:00Z,2024-05-01T00:00:00Z)'::tstzrange,
                                 1000, 150, '{"STANDARD":200}'::jsonb),
                                (%s, 'archive_bundle', 'AGR-409', 'AYCE',
                                 '[2024-07-01T00:00:00Z,2024-11-01T00:00:00Z)'::tstzrange,
                                 1000, 150, '{"STANDARD":200}'::jsonb);
                            """,
                            (tid, tid),
                        )
                        sconn.commit()

                    conflict_zip = t_stage / "conflict.zip"
                    with zipfile.ZipFile(conflict_zip, "w") as zf:
                        zf.writestr(
                            "manifest.json",
                            json.dumps(
                                {"format_version": "1.0", "tenants": [tid], "contract_files": []}
                            ),
                        )
                        zf.writestr(
                            "agreements.jsonl",
                            json.dumps(
                                {
                                    "id": 999,
                                    "tenant_id": tid,
                                    "name": "AGR-409",
                                    "archetype": "AYCE",
                                    "valid_from": "2024-03-01T00:00:00Z",
                                    "valid_to": "2024-09-01T00:00:00Z",
                                    "monthly_mrr": "1000.00",
                                    "target_ehr_floor": "150.00",
                                    "rate_card_matrix": {"STANDARD": "200.00"},
                                }
                            )
                            + "\n",
                        )
                    r_409 = await c1.post(
                        "/rpc/v1/ingest/archive",
                        headers=hdrs,
                        json={
                            "archive_relpath": "conflict.zip",
                            "tenant_id": tid,
                            "sync_engineers": False,
                        },
                    )
                    assert r_409.status_code == 409

            async with app_bad_odoo.router.lifespan_context(app_bad_odoo):
                c2 = httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app_bad_odoo),
                    base_url="http://test",
                )
                async with c2:
                    # Upstream Odoo 401/fault -> 502 Bad Gateway
                    r_502 = await c2.post(
                        "/rpc/v1/ingest/odoo/sync",
                        headers=hdrs,
                        json={"tenant_id": tid, "sync_engineers": False},
                    )
                    assert r_502.status_code == 502
        finally:
            mini_stub.close()

    try:
        asyncio.run(_run_api_checks())
    finally:
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))


def test_planted_oracle_10_tenant_300_ticket_dual_pipeline_parity_zero_pii_and_dfsdt_traces(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    # Sanity-assert exact GL001-GL010 error classes imported and aligned
    expected_gl_codes = {
        LedgerImbalanceError.CODE,
        RulesetUnsignedError.CODE,
        ClearanceMismatchError.CODE,
        WaiverExpiredError.CODE,
        EntitlementMismatchError.CODE,
        BlockHoursExhaustedError.CODE,
        TenantContextError.CODE,
        CypherInjectionError.CODE,
        PublicChatterLeakError.CODE,
        SopPolicyViolationError.CODE,
    }
    assert expected_gl_codes == {f"GL{i:03d}" for i in range(1, 11)}

    world = generate_synthetic_world(seed=20261208)
    assert len(world.tenant_base_slugs) == 10
    assert len(world.oracle_expectations) == 300
    assert len(world.planted_pii_needles) >= 60

    stub = OdooDualProtocolStubServer(world.raw_odoo_state, api_key="oracle-secret")
    pool = ConnectionCheckoutPool(dsn=db_endpoints.app_dsn, min_size=2, max_size=4)
    created_tenants: list[str] = []

    try:
        coordinator = IngestionCoordinator(
            pool=pool,
            control_dsn=db_endpoints.control_dsn,
            micro_batch_size=50,
        )

        # ------------------------------------------------------------------
        # PIPELINE A (rpc_* over Odoo 19 /json/2 + Odoo 16-18 /jsonrpc)
        # ------------------------------------------------------------------
        json2_client = OdooRpcClient(
            OdooRpcConfig(
                base_url=stub.base_url,
                allowed_origins=frozenset({stub.base_url}),
                api_key="oracle-secret",
                protocol="json2",
                db_name="sim_odoo",
            )
        )
        jsonrpc_client = OdooRpcClient(
            OdooRpcConfig(
                base_url=stub.base_url,
                allowed_origins=frozenset({stub.base_url}),
                api_key="oracle-secret",
                protocol="jsonrpc",
                db_name="sim_odoo",
                uid=2,
            )
        )
        rpc_adapter_j2 = ExternalOdooAdapter(json2_client, slug_prefix="rpc_")
        rpc_adapter_rpc = ExternalOdooAdapter(jsonrpc_client, slug_prefix="rpc_")

        # Pre-seed tenant rows & x_studio_mapping rows for the 4 Studio-customized tenants,
        # and sync first 5 tenants over /json/2 and next 5 tenants over /jsonrpc!
        for idx, base_slug in enumerate(world.tenant_base_slugs):
            rpc_tid = f"rpc_{base_slug}"
            created_tenants.append(rpc_tid)
            adapter_to_use = rpc_adapter_j2 if idx < 5 else rpc_adapter_rpc
            if base_slug in world.studio_mappings_by_base_slug:
                # First bootstrap tenant row so x_studio_mapping FK succeeds
                init_delta = adapter_to_use.fetch_tenant_delta(rpc_tid, page_size=100)
                coordinator.ingest_bundle(
                    init_delta.model_copy(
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
                    coordinator.upsert_studio_mapping(
                        StudioMappingUpsertRequest(tenant_id=rpc_tid, mapping=m_spec)
                    )
            coordinator.sync_from_external_odoo(
                adapter_to_use,
                OdooSyncRequest(
                    tenant_id=rpc_tid,
                    sync_engineers=(idx == 0),
                    page_size=50,
                ),
            )

        # ------------------------------------------------------------------
        # PIPELINE B (export -> python3 -I graphlode_scrub.py -> arc_* archive)
        # ------------------------------------------------------------------
        raw_export_dir = tmp_path / "raw_world_export"
        raw_exporter = ExternalOdooAdapter(json2_client, slug_prefix="")
        raw_exporter.export_raw_directory(raw_export_dir)

        # Include studio_mappings.jsonl in raw_export_dir for the 4 Studio tenants
        studio_lines: list[str] = []
        for base_slug, specs in sorted(world.studio_mappings_by_base_slug.items()):
            for sp in specs:
                studio_lines.append(
                    json.dumps(
                        {
                            "tenant_id": base_slug,
                            "source_model": sp.source_model,
                            "field_aliases": sp.field_aliases,
                            "value_maps": sp.value_maps,
                            "defaults": sp.defaults,
                        },
                        sort_keys=True,
                    )
                )
        (raw_export_dir / "studio_mappings.jsonl").write_text(
            "\n".join(studio_lines) + "\n",
            encoding="utf-8",
        )

        staging_root = tmp_path / ".graphlode" / "runtime" / "staging_archives"
        staging_root.mkdir(parents=True, exist_ok=True)
        scrubbed_zip = staging_root / "scrubbed_world.zip"

        scrub_proc = subprocess.run(
            [
                sys.executable,
                "-I",
                str(SCRUB_SCRIPT),
                "--input-dir",
                str(raw_export_dir),
                "--output-zip",
                str(scrubbed_zip),
                "--allow-pdf-text-convert",
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        assert scrub_proc.returncode == 0, scrub_proc.stderr
        assert scrubbed_zip.exists()

        # Verify 0 raw PII leaks anywhere inside scrubbed_world.zip (and 0 binary .pdf entries!)
        with zipfile.ZipFile(scrubbed_zip, "r") as zf:
            for zname in zf.namelist():
                assert not zname.lower().endswith(".pdf"), (
                    f"Binary PDF {zname} left in scrubbed zip"
                )
                content_txt = zf.read(zname).decode("utf-8")
                for needle in world.planted_pii_needles:
                    assert needle not in content_txt, f"PII leak {needle!r} in {zname}"

        arc_adapter = ArchiveBundleAdapter(slug_prefix="arc_")
        arc_bundle = arc_adapter.load_bundle(scrubbed_zip, staging_root=staging_root)
        for base_slug in world.tenant_base_slugs:
            created_tenants.append(f"arc_{base_slug}")
        arc_ing_res = coordinator.ingest_bundle(arc_bundle, sync_engineers=True)
        assert arc_ing_res.tenants_synced == 10
        assert arc_ing_res.work_events_upserted == 300

        # ------------------------------------------------------------------
        # REPLAY ALL 300 ORACLE EPISODES ACROSS BOTH PIPELINES & COMPARE
        # ------------------------------------------------------------------
        traj_sink = TrajectorySink(runtime_dir=tmp_path)
        sandbox = SandboxEngine(
            pool=pool,
            trajectory_sink=traj_sink,
            default_grace_seconds=0,
        )

        def _signoff(prefix: str, base_slug: str, agr_ref: str | None = None) -> None:
            tid = f"{prefix}{base_slug}"
            with pool.connection() as conn:
                with conn.cursor() as cur:
                    set_tenant(cur, tid)
                    if agr_ref is not None:
                        cur.execute(
                            """
                            UPDATE graphlode.agreements
                               SET ruleset_status = 'SDM_SIGNED_OFF',
                                   signed_off_by = 'sdm@oracle.test',
                                   signed_off_at = now()
                             WHERE tenant_id = %s AND external_agreement_ref = %s;
                            """,
                            (tid, agr_ref),
                        )
                    else:
                        cur.execute(
                            """
                            UPDATE graphlode.agreements
                               SET ruleset_status = 'SDM_SIGNED_OFF',
                                   signed_off_by = 'sdm@oracle.test',
                                   signed_off_at = now()
                             WHERE tenant_id = %s;
                            """,
                            (tid,),
                        )
                conn.commit()

        for prefix in ("rpc_", "arc_"):
            for b_slug, a_ref in world.signoff_agreements:
                _signoff(prefix, b_slug, a_ref)

        def _replay_pipeline(prefix: str) -> dict[str, Any]:
            with pool.connection() as conn:
                episodes = world.build_episodes_for_prefix(conn, prefix)

            seen_gl_rejections: set[str] = set()
            for exp, attempts in episodes:
                tid = f"{prefix}{exp.tenant_base_slug}"
                if exp.requires_sdm_signoff_first:
                    _signoff(prefix, exp.tenant_base_slug)

                # Verify PostgreSQL classify_rate_tier matches OracleExpectation.expected_rate_tier
                with pool.connection() as conn:
                    with conn.cursor() as cur:
                        set_tenant(cur, tid)
                        cur.execute(
                            """
                            SELECT graphlode.classify_rate_tier(%s, service_timestamp)
                              FROM graphlode.work_events
                             WHERE tenant_id = %s AND external_event_ref = %s;
                            """,
                            (tid, tid, exp.external_event_ref),
                        )
                        rt_row = cur.fetchone()
                        assert rt_row is not None and rt_row[0] == exp.expected_rate_tier
                    conn.rollback()

                for idx, req in enumerate(attempts):
                    resp = sandbox.dry_run(req)
                    if idx == 0 and exp.attempt_1_error_code is not None:
                        assert resp.valid is False
                        assert resp.committed is False
                        assert resp.gl_code == exp.attempt_1_error_code
                        assert resp.gl_code is not None
                        seen_gl_rejections.add(resp.gl_code)
                    else:
                        assert resp.valid is True, f"Unexpected failure on {tid} {exp}: {resp}"
                        assert resp.committed is exp.final_committed

            # Drain outbox via ExternalOdooRpcTransport (rpc_) vs LocalSpoolTransport (arc_)
            transport: Any = (
                ExternalOdooRpcTransport(json2_client)
                if prefix == "rpc_"
                else LocalSpoolTransport(runtime_dir=tmp_path)
            )
            worker = OutboxWorker(app_dsn=db_endpoints.app_dsn, transport=transport)

            summary_by_base: dict[str, dict[str, Any]] = {}
            for base_slug in world.tenant_base_slugs:
                tid = f"{prefix}{base_slug}"
                drain = worker.drain_tenant_batch(tid, limit=50)
                assert drain.dispatched_count == 1 and drain.dead_lettered_count == 0

                with pool.connection() as conn:
                    with conn.cursor() as cur:
                        set_tenant(cur, tid)
                        cur.execute(
                            "SELECT archetype, ruleset_status FROM graphlode.agreements "
                            "ORDER BY external_agreement_ref ASC;"
                        )
                        agrs = cur.fetchall()

                        cur.execute(
                            """
                            SELECT canonical_payload->>'clause_code',
                                   canonical_payload->>'clause_category',
                                   canonical_payload->>'language',
                                   valid_window::text
                              FROM graphlode.domain_entities
                             WHERE entity_type = 'contract_clause'
                               AND tx_superseded_at IS NULL
                             ORDER BY canonical_payload->>'clause_code' ASC;
                            """
                        )
                        clauses = cur.fetchall()

                        cur.execute(
                            """
                            SELECT entity_type, valid_window::text
                              FROM graphlode.domain_entities
                             WHERE entity_type IN ('waiver', 'chatter_promise')
                               AND tx_superseded_at IS NULL
                             ORDER BY entity_type ASC, valid_window ASC;
                            """
                        )
                        waivers = cur.fetchall()

                        cur.execute(
                            """
                            SELECT bucket, SUM(debit_hours - credit_hours)
                              FROM graphlode.conservation_ledger
                             WHERE bucket <> 'ENGINEER_CAPACITY_SOURCE'
                             GROUP BY bucket
                             ORDER BY bucket ASC;
                            """
                        )
                        bucket_totals = {str(r[0]): Decimal(str(r[1])) for r in cur.fetchall()}

                        cur.execute(
                            """
                            SELECT realization_class,
                                   SUM(
                                       CASE WHEN debit_hours > 0
                                            THEN economic_value
                                            ELSE -economic_value
                                       END
                                   )
                              FROM graphlode.conservation_ledger
                             WHERE realization_class IS NOT NULL
                             GROUP BY realization_class
                             ORDER BY realization_class ASC;
                            """
                        )
                        real_totals = {str(r[0]): Decimal(str(r[1])) for r in cur.fetchall()}

                        cur.execute("SELECT * FROM graphlode.verify_chain_integrity(%s);", (tid,))
                        chain_res = cur.fetchone()
                        assert chain_res is not None and chain_res[0] is True
                    conn.rollback()

                # Collect deterministic TrajectoryRecord fields (excluding UUIDs/timestamps)
                traj_canonical: list[tuple[str, int, bool, bool, str | None, int]] = []
                for exp in [
                    e for e in world.oracle_expectations if e.tenant_base_slug == base_slug
                ]:
                    ep_id = f"ep_sim_{exp.event_index:03d}"
                    recs = traj_sink.read_episode(tid, ep_id)
                    for r in recs:
                        traj_canonical.append(
                            (
                                r.episode_id,
                                r.attempt_index,
                                r.committed,
                                r.passed,
                                r.gl_code,
                                len(r.action_payload.get("ledger_entries", [])),
                            )
                        )

                summary_by_base[base_slug] = {
                    "agreements": agrs,
                    "clauses": clauses,
                    "waivers": waivers,
                    "bucket_totals": bucket_totals,
                    "realization_totals": real_totals,
                    "chain_valid": True,
                    "chain_rows": int(chain_res[1]),
                    "trajectories": traj_canonical,
                }

            return {
                "seen_gl_rejections": seen_gl_rejections,
                "tenants": summary_by_base,
            }

        rpc_summary = _replay_pipeline("rpc_")
        arc_summary = _replay_pipeline("arc_")

        assert rpc_summary["seen_gl_rejections"] == {
            "GL001",
            "GL002",
            "GL003",
            "GL004",
            "GL005",
            "GL006",
            "GL009",
        }
        assert len(stub.posted_internal_notes) == 10

        # Canonical semantic, financial, chain-integrity, and DFSDT trajectory equivalence!
        for base_slug in world.tenant_base_slugs:
            assert rpc_summary["tenants"][base_slug] == arc_summary["tenants"][base_slug], (
                f"Parity mismatch on {base_slug}"
            )
    finally:
        stub.close()
        pool.close()
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            for tid in created_tenants:
                ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
        with (
            psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn,
            mconn.cursor() as mcur,
        ):
            mcur.execute(
                "DELETE FROM graphlode.capacity_allocations "
                "WHERE engineer_id LIKE 'rpc_eng_sim_%' OR engineer_id LIKE 'arc_eng_sim_%';"
            )
