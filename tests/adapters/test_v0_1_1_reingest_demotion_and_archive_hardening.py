"""Failing-first v0.1.1 Phase 3 suite for DEFECT-2026-003 and Advisories #5, #6, #14.

Covers:
1. Canonical commercial & clause fingerprint demotion (`DEFECT-2026-003`) across archive `.zip`
   and External-Odoo `odoo/sync` (including attachment-only deltas when `sale.order.write_date`
   is unchanged), directory badge updates, `agreement_sign_off_demoted` diagnostics, and `GL002`
   blocking.
2. Screen B rider provenance overlay (`override_matching_clause_codes=True` `clauses_superseded`,
   additive riders, `supersede_clause_uids` tombstones) surviving unchanged upstream re-ingests
   while demoting on post-sign-off Screen B edits or upstream base-clause mutations without erasing
   existing tenant diagnostics.
3. Day-1 scrubbed `.zip` re-ingest applying DB-persisted `x_studio_mapping` rows across both
   single-tenant (`tenant_id=...`) and multi-tenant (`tenant_id=None`) archive ingest.
4. Direct raw-SQL mutation of signed-off agreement terms rejected by `GL002`
   (`signed_terms_fingerprint_drift`) across UTC and non-UTC (`Asia/Dubai`) session timezones.
5. Malformed archive JSONL/UTF-8/schema inputs returning `HTTP 400` (Advisory `#5`) and omitted
   `employees.jsonl` `allowed_tenant_ids` scoping fail-closed per archive without `"id": 1`
   collisions while unioning shared engineers across multi-archive imports (Advisory `#6`).
"""

from __future__ import annotations

import base64
import json
import uuid
import zipfile
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
from fastapi.testclient import TestClient

from graphlode.adapters.embeddings import DeterministicHashEmbeddingProvider, EmbeddingProvider
from graphlode.adapters.ingestion import IngestionCoordinator
from graphlode.adapters.odoo_rpc import OdooRpcClient, OdooRpcConfig
from graphlode.runtime.fast_cards import FastCardService
from graphlode.runtime.models import FastCardRequest
from graphlode.sandbox.api import create_sandbox_app
from graphlode.sandbox.engine import ConnectionCheckoutPool, SandboxEngine
from graphlode.sandbox.models import DryRunRequest, LedgerEntrySpec
from graphlode.sandbox.trajectory import TrajectorySink
from graphlode.workbench.models import (
    AgreementSignOffRequest,
    ContractRiderUploadRequest,
)
from graphlode.workbench.service import WorkbenchService
from tests.adapters.test_odoo_rpc_archive_and_ingestion import _MiniOdooStub
from tests.conftest import DbEndpoints, set_tenant


class _AltEmbeddingProvider(EmbeddingProvider):
    """Distinct model_id provider proving brownout recovery does NOT demote SDM_SIGNED_OFF."""

    @property
    def model_id(self) -> str:
        return "bge-m3-recovered-v1"

    @property
    def dimension(self) -> int:
        return 1024

    def embed_texts(
        self,
        texts: Sequence[str],
        *,
        timeout_sec: float | None = None,
    ) -> list[list[float]]:
        _ = timeout_sec
        base = DeterministicHashEmbeddingProvider(dimension=1024).embed_texts(texts)
        return [[v * 0.9999 for v in vec] for vec in base]


def _write_archive_zip(
    zip_path: Path,
    *,
    tenant_id: str,
    currency_code: str = "AUD",
    archetype: str = "TM",
    date_start: str = "2026-01-01",
    date_end: str = "2026-12-31",
    monthly_mrr: str = "0.00",
    target_ehr_floor: str = "165.00",
    prepaid_hours_cap: str = "0.00",
    rate_card_matrix: Mapping[str, str] | None = None,
    clauses_txt: str = (
        "Clause 1.1 Included Coverage: Standard monitoring.\n"
        "Clause 3.1 Rate Card: STANDARD 450.00 AUD, AFTER_HOURS 675.00 AUD.\n"
        "Clause 4.2 Out of Scope: Active Directory migration is out of scope.\n"
    ),
    extra_event_fields: Mapping[str, Any] | None = None,
    include_unlinked_event: bool = False,
    employees_rows: Sequence[Mapping[str, Any]] | None = None,
) -> Path:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    rc = dict(rate_card_matrix or {"STANDARD": "450.00", "AFTER_HOURS": "675.00"})
    emps = list(
        employees_rows
        if employees_rows is not None
        else [
            {
                "id": 1,
                "engineer_id": f"eng_{tenant_id}",
                "name": "ENG_01",
                "hourly_cost": "110.00",
                "held_clearances": ["DISP"],
            }
        ]
    )
    ev_row: dict[str, Any] = {
        "id": 101,
        "tenant_id": tenant_id,
        "source_model": "helpdesk.ticket",
        "agreement_ref": "MSA-2026-01",
        "priority_level": "P3",
        "service_timestamp": "2026-06-16T02:00:00Z",
        "ci_asset_refs": ["ci:ad-01"],
    }
    if extra_event_fields:
        ev_row.update(extra_event_fields)
    ev_lines = [json.dumps(ev_row, sort_keys=True)]
    if include_unlinked_event:
        ev_lines.append(
            json.dumps(
                {
                    "id": 999,
                    "tenant_id": tenant_id,
                    "source_model": "helpdesk.ticket",
                    "agreement_ref": "NONEXISTENT-AGR",
                    "priority_level": "P3",
                    "service_timestamp": "2020-01-01T00:00:00Z",
                },
                sort_keys=True,
            )
        )

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "manifest.json",
            json.dumps(
                {
                    "format_version": "1.0",
                    "exported_at": "2026-06-16T03:00:00Z",
                    "tenants": [tenant_id],
                    "contract_files": ["contracts/msa.txt"],
                },
                sort_keys=True,
            )
            + "\n",
        )
        zf.writestr(
            "employees.jsonl",
            "\n".join(json.dumps(e, sort_keys=True) for e in emps) + "\n",
        )
        zf.writestr(
            "partners.jsonl",
            json.dumps(
                {
                    "id": 10,
                    "commercial_partner_id": 10,
                    "is_company": True,
                    "tenant_id": tenant_id,
                    "name": "ORG_TEST",
                    "currency_code": currency_code,
                    "work_calendar_code": "ANZ_MON_FRI",
                    "timezone_iana": "Australia/Sydney",
                    "required_clearances": ["DISP"],
                },
                sort_keys=True,
            )
            + "\n",
        )
        zf.writestr(
            "agreements.jsonl",
            json.dumps(
                {
                    "id": 50,
                    "tenant_id": tenant_id,
                    "name": "MSA-2026-01",
                    "external_agreement_ref": "MSA-2026-01",
                    "archetype": archetype,
                    "date_start": date_start,
                    "date_end": date_end,
                    "monthly_mrr": monthly_mrr,
                    "target_ehr_floor": target_ehr_floor,
                    "prepaid_hours_cap": prepaid_hours_cap,
                    "rate_card_matrix": rc,
                    "contract_attachments": ["contracts/msa.txt"],
                },
                sort_keys=True,
            )
            + "\n",
        )
        zf.writestr("work_events.jsonl", "\n".join(ev_lines) + "\n")
        zf.writestr(
            "timesheets.jsonl",
            json.dumps(
                {
                    "id": 701,
                    "tenant_id": tenant_id,
                    "source_model": "helpdesk.ticket",
                    "event_ref": "101",
                    "employee_id": emps[0]["id"],
                    "hours": "2.00",
                    "service_timestamp": "2026-06-16T02:30:00Z",
                },
                sort_keys=True,
            )
            + "\n",
        )
        zf.writestr("contracts/msa.txt", clauses_txt)
    return zip_path


def test_defect_2026_003_archive_and_odoo_fingerprint_demotion_and_gl002_drift(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    """Verify material dimensions demote SDM_SIGNED_OFF across archive & odoo_ext + SQL drift."""
    tid_arc = f"t_p3_arc_{uuid.uuid4().hex[:8]}"
    token = "p3-secret-token-" + ("x" * 32)
    staging_dir = tmp_path / ".graphlode" / "runtime" / "staging_archives" / tid_arc
    staging_dir.mkdir(parents=True, exist_ok=True)

    pool = ConnectionCheckoutPool(dsn=db_endpoints.app_dsn, min_size=1, max_size=4)
    wb = WorkbenchService(pool, runtime_dir=tmp_path)
    sbx = SandboxEngine(pool=pool, trajectory_sink=TrajectorySink(runtime_dir=tmp_path))
    app = create_sandbox_app(
        app_dsn=db_endpoints.app_dsn,
        control_dsn=db_endpoints.control_dsn,
        runtime_dir=tmp_path,
        internal_rpc_token=token,
    )
    hdrs = {"X-Graphlode-Internal-Token": token}

    try:
        with TestClient(app) as client:
            # 1. Exact DEFECT-2026-003 reproducer: v1_TM_450.zip -> sign_off -> v2_PREPAID_9999.zip
            _write_archive_zip(staging_dir / "v1.zip", tenant_id=tid_arc)
            r1 = client.post(
                "/rpc/v1/ingest/archive",
                headers=hdrs,
                json={"archive_relpath": "v1.zip", "tenant_id": tid_arc},
            )
            assert r1.status_code == 200, r1.text
            assert r1.json()["agreements_demoted"] == 0

            state1 = wb.get_onboarding_state(tid_arc)
            agr_id = state1.agreements[0].agreement_id
            cl42_uid = next(c.entity_uid for c in state1.clauses if c.clause_code == "4.2")
            so_resp = wb.sign_off_agreement(
                tid_arc,
                agr_id,
                AgreementSignOffRequest(actor="sdm@msp.example"),
            )
            assert (
                so_resp.signed_terms_sha256 is not None and len(so_resp.signed_terms_sha256) == 64
            )

            # Idempotent re-ingest AND brownout embedding upgrade preserve SDM_SIGNED_OFF!
            r_idem = client.post(
                "/rpc/v1/ingest/archive",
                headers=hdrs,
                json={"archive_relpath": "v1.zip", "tenant_id": tid_arc},
            )
            assert r_idem.status_code == 200
            assert r_idem.json()["agreements_demoted"] == 0
            assert wb.get_onboarding_state(tid_arc).agreements[0].ruleset_status == "SDM_SIGNED_OFF"

            coord_alt = IngestionCoordinator(
                pool,
                control_dsn=db_endpoints.control_dsn,
                embedding_provider=_AltEmbeddingProvider(),
            )
            from graphlode.adapters.archive_bundle import ArchiveBundleAdapter

            alt_bundle = ArchiveBundleAdapter().load_bundle(
                staging_dir / "v1.zip",
                expected_tenant_id=tid_arc,
            )
            alt_res = coord_alt.ingest_bundle(alt_bundle, sync_engineers=False)
            assert alt_res.agreements_demoted == 0
            assert wb.get_onboarding_state(tid_arc).agreements[0].ruleset_status == "SDM_SIGNED_OFF"

            # Direct raw-SQL rate_card_matrix tamper triggers GL002 signed_terms_fingerprint_drift
            # AND compute_agreement_terms_sha256 is identical under UTC and Asia/Dubai!
            with (
                psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn,
                conn.cursor() as cur,
            ):
                set_tenant(cur, tid_arc)
                cur.execute("SET LOCAL TimeZone = 'UTC';")
                cur.execute(
                    "SELECT graphlode.compute_agreement_terms_sha256(%s, %s);",
                    (tid_arc, agr_id),
                )
                row_utc = cur.fetchone()
                assert row_utc is not None
                sha_utc = str(row_utc[0])

                cur.execute("SET LOCAL TimeZone = 'Asia/Dubai';")
                cur.execute(
                    "SELECT graphlode.compute_agreement_terms_sha256(%s, %s);",
                    (tid_arc, agr_id),
                )
                row_dxb = cur.fetchone()
                assert row_dxb is not None
                assert str(row_dxb[0]) == sha_utc == so_resp.signed_terms_sha256

                cur.execute(
                    "SELECT event_id FROM graphlode.work_events WHERE tenant_id = %s LIMIT 1;",
                    (tid_arc,),
                )
                ev_row = cur.fetchone()
                assert ev_row is not None
                ev_id = ev_row[0]

                # Tamper rate_card_matrix and verify dry_run rejects with GL002
                cur.execute(
                    """
                    UPDATE graphlode.agreements
                       SET rate_card_matrix = '{"STANDARD": "999.00"}'::jsonb
                     WHERE tenant_id = %s AND agreement_id = %s;
                    """,
                    (tid_arc, agr_id),
                )
                conn.commit()

            drift_res = sbx.dry_run(
                DryRunRequest(
                    tenant_id=tid_arc,
                    commit=False,
                    ledger_entries=[
                        LedgerEntrySpec(
                            event_id=ev_id,
                            agreement_id=agr_id,
                            engineer_id=f"eng_{tid_arc}",
                            bucket="ENGINEER_CAPACITY_SOURCE",
                            credit_hours=Decimal("1.00"),
                            debit_hours=Decimal("0.00"),
                        ),
                        LedgerEntrySpec(
                            event_id=ev_id,
                            agreement_id=agr_id,
                            engineer_id=f"eng_{tid_arc}",
                            bucket="VARIATION_DRAFT_OR_APPROVED",
                            realization_class="HARD_EXTERNAL_CASH",
                            credit_hours=Decimal("0.00"),
                            debit_hours=Decimal("1.00"),
                            provenance_entity_uid=cl42_uid,
                        ),
                    ],
                )
            )
            assert drift_res.valid is False
            assert drift_res.gl_code == "GL002"
            assert drift_res.detail is not None
            assert (
                drift_res.detail.get("context", {}).get("reason")
                == "signed_terms_fingerprint_drift"
            )

            # Restore baseline v1 & re-sign, then test every material mutation dimension!
            client.post(
                "/rpc/v1/ingest/archive",
                headers=hdrs,
                json={"archive_relpath": "v1.zip", "tenant_id": tid_arc},
            )
            wb.sign_off_agreement(tid_arc, agr_id, AgreementSignOffRequest(actor="sdm@msp.example"))

            mutations: list[tuple[str, dict[str, Any]]] = [
                (
                    "defect_003_prepaid_9999",
                    {
                        "archetype": "PREPAID_BLOCK",
                        "prepaid_hours_cap": "9999.00",
                        "rate_card_matrix": {"STANDARD": "10.00", "AFTER_HOURS": "15.00"},
                    },
                ),
                ("monthly_mrr", {"archetype": "AYCE", "monthly_mrr": "12500.00"}),
                ("target_ehr_floor", {"target_ehr_floor": "195.00"}),
                ("valid_window_end", {"date_end": "2027-06-30"}),
                ("currency_code", {"currency_code": "NZD"}),
                (
                    "added_clause",
                    {
                        "clauses_txt": (
                            "Clause 1.1 Included Coverage: Standard monitoring.\n"
                            "Clause 3.1 Rate Card: STANDARD 450.00 AUD, AFTER_HOURS 675.00 AUD.\n"
                            "Clause 4.2 Out of Scope: Active Directory migration is out of scope.\n"
                            "Clause 5.1 Out of Scope: Penetration testing is out of scope.\n"
                        )
                    },
                ),
                (
                    "modified_clause",
                    {
                        "clauses_txt": (
                            "Clause 1.1 Included Coverage: Standard monitoring.\n"
                            "Clause 3.1 Rate Card: STANDARD 450.00 AUD, AFTER_HOURS 675.00 AUD.\n"
                            "Clause 4.2 Included Coverage: AD migration is now included.\n"
                        )
                    },
                ),
                (
                    "deleted_clause",
                    {
                        "clauses_txt": (
                            "Clause 1.1 Included Coverage: Standard monitoring.\n"
                            "Clause 3.1 Rate Card: STANDARD 450.00 AUD, AFTER_HOURS 675.00 AUD.\n"
                        )
                    },
                ),
            ]

            current_kwargs: dict[str, Any] = {}
            for label, patch in mutations:
                current_kwargs = {**current_kwargs, **patch}
                zname = f"mut_{label}.zip"
                _write_archive_zip(staging_dir / zname, tenant_id=tid_arc, **current_kwargs)
                rm = client.post(
                    "/rpc/v1/ingest/archive",
                    headers=hdrs,
                    json={"archive_relpath": zname, "tenant_id": tid_arc},
                )
                assert rm.status_code == 200, (label, rm.text)
                body = rm.json()
                assert body["agreements_demoted"] == 1, f"Dimension {label} failed to demote!"
                assert any(d["code"] == "agreement_sign_off_demoted" for d in body["diagnostics"])

                st_after = wb.get_onboarding_state(tid_arc)
                ag_after = st_after.agreements[0]
                assert ag_after.ruleset_status == "DRAFT_UNVERIFIED", label
                assert ag_after.signed_off_by is None
                assert ag_after.signed_off_at is None
                assert ag_after.signed_terms_sha256 is None
                assert any(d.code == "agreement_sign_off_demoted" for d in st_after.diagnostics)

                dir_item = next(t for t in wb.list_tenants().tenants if t.tenant_id == tid_arc)
                assert dir_item.unsigned_agreements_count == 1, label

                # Variation settlement blocked by GL002
                active_cl_uid = st_after.clauses[0].entity_uid
                blocked = sbx.dry_run(
                    DryRunRequest(
                        tenant_id=tid_arc,
                        commit=False,
                        ledger_entries=[
                            LedgerEntrySpec(
                                event_id=ev_id,
                                agreement_id=agr_id,
                                engineer_id=f"eng_{tid_arc}",
                                bucket="ENGINEER_CAPACITY_SOURCE",
                                credit_hours=Decimal("1.00"),
                                debit_hours=Decimal("0.00"),
                            ),
                            LedgerEntrySpec(
                                event_id=ev_id,
                                agreement_id=agr_id,
                                engineer_id=f"eng_{tid_arc}",
                                bucket="VARIATION_DRAFT_OR_APPROVED",
                                realization_class="HARD_EXTERNAL_CASH",
                                credit_hours=Decimal("0.00"),
                                debit_hours=Decimal("1.00"),
                                provenance_entity_uid=active_cl_uid,
                            ),
                        ],
                    )
                )
                assert blocked.valid is False and blocked.gl_code == "GL002", label

                # Dismiss demotion diagnostic & re-sign before testing next dimension
                wb.sign_off_agreement(
                    tid_arc,
                    agr_id,
                    AgreementSignOffRequest(actor="sdm@msp.example"),
                )

        # 2. External-Odoo `odoo/sync`: attachment-only delta when sale.order write_date unchanged!
        tid_odoo = f"t_p3_odoo_{uuid.uuid4().hex[:8]}"
        stub = _MiniOdooStub()
        try:
            t0 = datetime(2026, 6, 1, 10, 0, 0, tzinfo=UTC)
            stub.tables["hr.employee"].append(
                {
                    "id": 92001,
                    "name": "ENG_ODOO",
                    "engineer_slug": f"eng_{tid_odoo}",
                    "hourly_cost": 115.0,
                    "held_clearances": ["DISP"],
                    "allowed_tenant_ids": [tid_odoo],
                    "_write_dt": t0,
                    "write_date": "2026-06-01 10:00:00",
                }
            )
            stub.tables["res.partner"].append(
                {
                    "id": 92200,
                    "commercial_partner_id": [92200, "ORG_ODOO"],
                    "is_company": True,
                    "name": "ORG_ODOO",
                    "tenant_slug": tid_odoo,
                    "currency_code": "AUD",
                    "work_calendar_code": "ANZ_MON_FRI",
                    "tz": "Australia/Sydney",
                    "required_clearances": ["DISP"],
                    "_write_dt": t0,
                    "write_date": "2026-06-01 10:00:00",
                }
            )
            stub.tables["sale.order"].append(
                {
                    "id": 92301,
                    "name": "SO-92301",
                    "partner_id": [92200, "ORG_ODOO"],
                    "archetype": "AYCE",
                    "date_start": "2026-01-01",
                    "date_end": "2026-12-31",
                    "amount_untaxed": 8000.0,
                    "target_ehr_floor": 165.0,
                    "prepaid_hours_cap": 0.0,
                    "rate_card_matrix": {"STANDARD": "250.00"},
                    "_write_dt": t0,
                    "write_date": "2026-06-01 10:00:00",
                }
            )
            att_v1 = b"Clause 4.2 Out of Scope: SAN firmware upgrades are excluded.\n"
            stub.tables["ir.attachment"].append(
                {
                    "id": 92401,
                    "name": "msa_so92301.txt",
                    "mimetype": "text/plain",
                    "res_model": "sale.order",
                    "res_id": 92301,
                    "file_size": len(att_v1),
                    "datas": base64.b64encode(att_v1).decode("ascii"),
                    "_write_dt": t0,
                    "write_date": "2026-06-01 10:00:00",
                }
            )

            odoo_client = OdooRpcClient(
                OdooRpcConfig(
                    base_url=stub.base_url,
                    allowed_origins=frozenset({stub.base_url}),
                    api_key="secret-key",
                    protocol="json2",
                    db_name="odoo_test",
                )
            )
            app_odoo = create_sandbox_app(
                app_dsn=db_endpoints.app_dsn,
                control_dsn=db_endpoints.control_dsn,
                runtime_dir=tmp_path,
                odoo_client=odoo_client,
                internal_rpc_token=token,
            )
            with TestClient(app_odoo) as oclient:
                s1 = oclient.post(
                    "/rpc/v1/ingest/odoo/sync",
                    headers=hdrs,
                    json={"tenant_id": tid_odoo, "sync_engineers": True},
                )
                assert s1.status_code == 200, s1.text
                o_agr_id = wb.get_onboarding_state(tid_odoo).agreements[0].agreement_id
                wb.sign_off_agreement(
                    tid_odoo,
                    o_agr_id,
                    AgreementSignOffRequest(actor="sdm@msp.example"),
                )

                # Incremental sync with NO changes -> preserves SDM_SIGNED_OFF (no clause pruning!)
                s_noop = oclient.post(
                    "/rpc/v1/ingest/odoo/sync",
                    headers=hdrs,
                    json={"tenant_id": tid_odoo, "sync_engineers": False},
                )
                assert s_noop.status_code == 200
                assert s_noop.json()["agreements_demoted"] == 0
                assert (
                    wb.get_onboarding_state(tid_odoo).agreements[0].ruleset_status
                    == "SDM_SIGNED_OFF"
                )

                # Update ONLY ir.attachment (sale.order write_date stays t0!) -> MUST poll & demote!
                att_v2 = b"Clause 4.2 Included Coverage: SAN firmware upgrades are now included.\n"
                stub.tables["ir.attachment"][0]["datas"] = base64.b64encode(att_v2).decode("ascii")
                stub.tables["ir.attachment"][0]["file_size"] = len(att_v2)
                stub.tables["ir.attachment"][0]["_write_dt"] = datetime(
                    2026, 6, 2, 11, 0, 0, tzinfo=UTC
                )
                stub.tables["ir.attachment"][0]["write_date"] = "2026-06-02 11:00:00"

                s_att_delta = oclient.post(
                    "/rpc/v1/ingest/odoo/sync",
                    headers=hdrs,
                    json={"tenant_id": tid_odoo, "sync_engineers": False},
                )
                assert s_att_delta.status_code == 200
                assert s_att_delta.json()["clauses_extracted"] == 1
                assert s_att_delta.json()["agreements_demoted"] == 1
                assert (
                    wb.get_onboarding_state(tid_odoo).agreements[0].ruleset_status
                    == "DRAFT_UNVERIFIED"
                )
        finally:
            stub.close()
    finally:
        pool.close()
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            for c_tid in (tid_arc, tid_odoo):
                ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (c_tid,))


def test_screen_b_rider_overrides_tombstones_and_studio_mapping_survive_reingest(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    """Verify Screen B riders/tombstones, Advisory #14 counts, and DB studio_mapping re-ingest."""
    tid = f"t_p3_rdr_{uuid.uuid4().hex[:8]}"
    token = "p3-rider-token-" + ("y" * 32)
    staging_root = tmp_path / ".graphlode" / "runtime" / "staging_archives"
    (staging_root / tid).mkdir(parents=True, exist_ok=True)

    pool = ConnectionCheckoutPool(dsn=db_endpoints.app_dsn, min_size=1, max_size=4)
    wb = WorkbenchService(pool, runtime_dir=tmp_path)
    app = create_sandbox_app(
        app_dsn=db_endpoints.app_dsn,
        control_dsn=db_endpoints.control_dsn,
        runtime_dir=tmp_path,
        internal_rpc_token=token,
    )
    hdrs = {"X-Graphlode-Internal-Token": token}

    try:
        with TestClient(app) as client:
            # Day-1 scrubbed zip WITHOUT studio_mappings.jsonl (unmapped x_studio_priority)
            _write_archive_zip(
                staging_root / tid / "day1.zip",
                tenant_id=tid,
                extra_event_fields={"x_studio_priority": "Critical"},
                include_unlinked_event=True,
            )
            # Also stage a root-level copy for multi-tenant tenant_id=None archive re-ingest testing
            _write_archive_zip(
                staging_root / "multi_day1.zip",
                tenant_id=tid,
                extra_event_fields={"x_studio_priority": "Critical"},
                include_unlinked_event=True,
            )

            r_init = client.post(
                "/rpc/v1/ingest/archive",
                headers=hdrs,
                json={"archive_relpath": "day1.zip", "tenant_id": tid},
            )
            assert r_init.status_code == 200

            st0 = wb.get_onboarding_state(tid)
            agr_id = st0.agreements[0].agreement_id
            cl31 = next(c for c in st0.clauses if c.clause_code == "3.1")
            assert any(d.code == "unlinked_work_event" for d in st0.diagnostics)

            # 1. Screen B: additive rider (9.1), override rider (4.2 -> clauses_superseded == 1),
            #    and tombstone (Clause 3.1 -> clauses_superseded == 1), THEN sign off!
            r_add = wb.upload_contract_rider(
                tid,
                ContractRiderUploadRequest(
                    agreement_id=agr_id,
                    rider_slug="rider_add",
                    raw_text="Clause 9.1 Out of Scope: Custom ERP scripting is excluded.\n",
                    override_matching_clause_codes=False,
                    clear_pdf_diagnostics=False,
                ),
            )
            assert r_add.clauses_extracted == 1
            assert r_add.clauses_superseded == 0
            assert r_add.sign_off_demoted is False

            r_ovr = wb.upload_contract_rider(
                tid,
                ContractRiderUploadRequest(
                    agreement_id=agr_id,
                    rider_slug="rider_ovr",
                    raw_text=(
                        "Clause 4.2 Out of Scope: Active Directory migration billed at "
                        "STANDARD 550.00 AUD.\n"
                    ),
                    override_matching_clause_codes=True,
                    clear_pdf_diagnostics=False,
                ),
            )
            assert r_ovr.clauses_extracted == 1
            assert r_ovr.clauses_superseded == 1  # Advisory #14!

            r_tomb = wb.upload_contract_rider(
                tid,
                ContractRiderUploadRequest(
                    agreement_id=agr_id,
                    rider_slug="rider_tomb",
                    raw_text="",
                    supersede_clause_uids=[cl31.entity_uid],
                    clear_pdf_diagnostics=False,
                ),
            )
            assert r_tomb.clauses_superseded == 1

            wb.sign_off_agreement(tid, agr_id, AgreementSignOffRequest(actor="sdm@msp.example"))

            # Configure Screen B x_studio_mapping in DB (zero jump-box SSH!)
            m_put = client.put(
                f"/rpc/v1/workbench/tenants/{tid}/studio_mapping",
                headers=hdrs,
                json={
                    "source_model": "helpdesk.ticket",
                    "field_aliases": {"priority_level": "x_studio_priority"},
                    "value_maps": {"priority_level": {"Critical": "P1"}},
                },
            )
            assert m_put.status_code == 200

            # 2. Re-ingest UNCHANGED day1.zip (both explicit tenant_id and tenant_id=None):
            #    - Preserves SDM_SIGNED_OFF (agreements_demoted == 0)
            #    - Preserves Clause 9.1 rider, Clause 4.2 override (550.00), & Clause 3.1 tombstone!
            #    - Applies DB-persisted x_studio_mapping -> work_event 101 becomes P1!
            for payload in (
                {"archive_relpath": "day1.zip", "tenant_id": tid, "sync_engineers": False},
                {"archive_relpath": "multi_day1.zip", "tenant_id": None, "sync_engineers": False},
            ):
                r_re = client.post("/rpc/v1/ingest/archive", headers=hdrs, json=payload)
                assert r_re.status_code == 200, r_re.text
                assert r_re.json()["agreements_demoted"] == 0

                st_re = wb.get_onboarding_state(tid)
                assert st_re.agreements[0].ruleset_status == "SDM_SIGNED_OFF"
                codes = {c.clause_code: c for c in st_re.clauses}
                assert "3.1" not in codes  # Tombstone preserved!
                assert "9.1" in codes  # Additive rider preserved!
                assert codes["4.2"].rate_overrides.get("STANDARD") == Decimal("550.00")

            with (
                psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn,
                conn.cursor() as cur,
            ):
                set_tenant(cur, tid)
                cur.execute(
                    "SELECT priority_level FROM graphlode.work_events "
                    "WHERE tenant_id = %s AND external_event_ref = '101';",
                    (tid,),
                )
                assert cur.fetchone() == ("P1",)
                conn.rollback()

            # 3. Post-sign-off Screen B tombstone on previously overridden Clause 4.2:
            #    - Demotes SDM_SIGNED_OFF -> DRAFT_UNVERIFIED (sign_off_demoted == True)
            #    - Merges agreement_sign_off_demoted WITHOUT erasing unlinked_work_event!
            #    - Subsequent unchanged upstream re-ingest keeps Clause 4.2 tombstoned!
            overridden_42_uid = next(
                c.entity_uid for c in wb.get_onboarding_state(tid).clauses if c.clause_code == "4.2"
            )
            r_post_tomb = wb.upload_contract_rider(
                tid,
                ContractRiderUploadRequest(
                    agreement_id=agr_id,
                    rider_slug="post_signoff_tomb",
                    raw_text="",
                    supersede_clause_uids=[overridden_42_uid],
                    clear_pdf_diagnostics=False,
                ),
            )
            assert r_post_tomb.clauses_superseded == 1
            assert r_post_tomb.sign_off_demoted is True

            st_dem = wb.get_onboarding_state(tid)
            assert st_dem.agreements[0].ruleset_status == "DRAFT_UNVERIFIED"
            diag_codes = {d.code for d in st_dem.diagnostics}
            assert "agreement_sign_off_demoted" in diag_codes
            assert "unlinked_work_event" in diag_codes

            wb.sign_off_agreement(tid, agr_id, AgreementSignOffRequest(actor="sdm@msp.example"))
            r_unchanged = client.post(
                "/rpc/v1/ingest/archive",
                headers=hdrs,
                json={"archive_relpath": "day1.zip", "tenant_id": tid, "sync_engineers": False},
            )
            assert r_unchanged.status_code == 200
            assert r_unchanged.json()["agreements_demoted"] == 0
            assert "4.2" not in {c.clause_code for c in wb.get_onboarding_state(tid).clauses}

            # 4. Upstream mutation to Clause 4.2 supersedes stale tombstone & demotes!
            _write_archive_zip(
                staging_root / tid / "upstream_v2.zip",
                tenant_id=tid,
                clauses_txt=(
                    "Clause 1.1 Included Coverage: Standard monitoring.\n"
                    "Clause 3.1 Rate Card: STANDARD 450.00 AUD, AFTER_HOURS 675.00 AUD.\n"
                    "Clause 4.2 Out of Scope: Upstream legal amendment v2.\n"
                ),
            )
            r_up_mut = client.post(
                "/rpc/v1/ingest/archive",
                headers=hdrs,
                json={
                    "archive_relpath": "upstream_v2.zip",
                    "tenant_id": tid,
                    "sync_engineers": False,
                },
            )
            assert r_up_mut.status_code == 200
            assert r_up_mut.json()["agreements_demoted"] == 1
            st_up = wb.get_onboarding_state(tid)
            assert st_up.agreements[0].ruleset_status == "DRAFT_UNVERIFIED"
            assert "4.2" in {c.clause_code for c in st_up.clauses}
    finally:
        pool.close()
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))


def test_advisories_5_and_6_malformed_archive_400_and_scoped_engineer_visibility(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    """Verify HTTP 400 on malformed archives (Advisory #5) & per-bundle engineer scoping (#6)."""
    tid_au = f"pov_au_{uuid.uuid4().hex[:6]}"
    tid_gcc = f"pov_gcc_{uuid.uuid4().hex[:6]}"

    token = "p3-adv56-token-" + ("z" * 32)
    staging_root = tmp_path / ".graphlode" / "runtime" / "staging_archives"
    (staging_root / tid_au).mkdir(parents=True, exist_ok=True)
    (staging_root / tid_gcc).mkdir(parents=True, exist_ok=True)

    pool = ConnectionCheckoutPool(dsn=db_endpoints.app_dsn, min_size=1, max_size=4)
    app = create_sandbox_app(
        app_dsn=db_endpoints.app_dsn,
        control_dsn=db_endpoints.control_dsn,
        runtime_dir=tmp_path,
        internal_rpc_token=token,
    )
    hdrs = {"X-Graphlode-Internal-Token": token}

    try:
        with TestClient(app) as client:
            # Advisory #5: Malformed UTF-8, broken JSONL, non-object row, and bad decimal -> 400
            bad_cases: list[tuple[str, dict[str, bytes]]] = [
                (
                    "bad_utf8.zip",
                    {
                        "manifest.json": b'{"format_version":"1.0"}',
                        "partners.jsonl": b"\xff\xfe\xfd",
                    },
                ),
                (
                    "bad_json.zip",
                    {
                        "manifest.json": b'{"format_version":"1.0"}',
                        "partners.jsonl": b"{not-valid-json\n",
                    },
                ),
                (
                    "non_dict_row.zip",
                    {
                        "manifest.json": b'{"format_version":"1.0"}',
                        "partners.jsonl": b"[1, 2, 3]\n",
                    },
                ),
                (
                    "missing_key_and_bad_decimal.zip",
                    {
                        "manifest.json": b'{"format_version":"1.0"}',
                        "employees.jsonl": b'{"id": 1, "hourly_cost": "not-a-decimal"}\n',
                    },
                ),
            ]
            for zname, files_map in bad_cases:
                zpath = staging_root / tid_au / zname
                with zipfile.ZipFile(zpath, "w") as zf:
                    for ename, ebytes in files_map.items():
                        zf.writestr(ename, ebytes)
                resp_bad = client.post(
                    "/rpc/v1/ingest/archive",
                    headers=hdrs,
                    json={"archive_relpath": zname, "tenant_id": tid_au},
                )
                assert resp_bad.status_code == 400, (zname, resp_bad.status_code, resp_bad.text)

            # Advisory #6: Both single-tenant archives have "id": 1 in employees.jsonl with
            # omitted allowed_tenant_ids, PLUS shared external_engineer_ref="SHARED-77"!
            eng_au_id = f"eng_only_{tid_au}"
            eng_gcc_id = f"eng_only_{tid_gcc}"
            eng_shared_id = f"eng_shared_{uuid.uuid4().hex[:6]}"

            _write_archive_zip(
                staging_root / tid_au / "au.zip",
                tenant_id=tid_au,
                extra_event_fields={"priority_level": "P1"},
                employees_rows=[
                    {
                        "id": 1,
                        "engineer_id": eng_au_id,
                        "name": "ENG_AU",
                        "hourly_cost": "120.00",
                        "held_clearances": ["DISP"],
                    },
                    {
                        "id": 2,
                        "engineer_id": eng_shared_id,
                        "external_engineer_ref": f"SHARED-{eng_shared_id}",
                        "name": "ENG_SHARED",
                        "hourly_cost": "140.00",
                        "held_clearances": ["DISP"],
                    },
                ],
            )
            _write_archive_zip(
                staging_root / tid_gcc / "gcc.zip",
                tenant_id=tid_gcc,
                employees_rows=[
                    {
                        "id": 1,
                        "engineer_id": eng_gcc_id,
                        "name": "ENG_GCC",
                        "hourly_cost": "125.00",
                        "held_clearances": ["DISP"],
                    },
                    {
                        "id": 2,
                        "engineer_id": eng_shared_id,
                        "external_engineer_ref": f"SHARED-{eng_shared_id}",
                        "name": "ENG_SHARED",
                        "hourly_cost": "140.00",
                        "held_clearances": ["DISP"],
                    },
                ],
            )

            r_au = client.post(
                "/rpc/v1/ingest/archive",
                headers=hdrs,
                json={"archive_relpath": "au.zip", "tenant_id": tid_au},
            )
            assert r_au.status_code == 200, r_au.text
            r_gcc = client.post(
                "/rpc/v1/ingest/archive",
                headers=hdrs,
                json={"archive_relpath": "gcc.zip", "tenant_id": tid_gcc},
            )
            assert r_gcc.status_code == 200, r_gcc.text

            # Verify RLS visibility & FastCardService responders for tid_au vs tid_gcc!
            fc_svc = FastCardService(pool)
            with (
                psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn,
                conn.cursor() as cur,
            ):
                set_tenant(cur, tid_au)
                cur.execute(
                    "SELECT engineer_id, allowed_tenant_ids FROM graphlode.capacity_allocations "
                    "WHERE engineer_id = ANY(%s::text[]) ORDER BY engineer_id;",
                    ([eng_au_id, eng_gcc_id, eng_shared_id],),
                )
                visible_au = {str(r[0]): list(r[1]) for r in cur.fetchall()}
                assert eng_au_id in visible_au and visible_au[eng_au_id] == [tid_au]
                assert eng_gcc_id not in visible_au  # Zero cross-tenant leak!
                assert eng_shared_id in visible_au and visible_au[eng_shared_id] == sorted(
                    [tid_au, tid_gcc]
                )

                cur.execute(
                    "SELECT event_id FROM graphlode.work_events WHERE tenant_id = %s LIMIT 1;",
                    (tid_au,),
                )
                ev_au_row = cur.fetchone()
                assert ev_au_row is not None
                ev_au_id = ev_au_row[0]

                set_tenant(cur, tid_gcc)
                cur.execute(
                    "SELECT engineer_id, allowed_tenant_ids FROM graphlode.capacity_allocations "
                    "WHERE engineer_id = ANY(%s::text[]) ORDER BY engineer_id;",
                    ([eng_au_id, eng_gcc_id, eng_shared_id],),
                )
                visible_gcc = {str(r[0]): list(r[1]) for r in cur.fetchall()}
                assert eng_gcc_id in visible_gcc and visible_gcc[eng_gcc_id] == [tid_gcc]
                assert eng_au_id not in visible_gcc
                conn.rollback()

            fc = fc_svc.generate_fast_card(FastCardRequest(tenant_id=tid_au, event_id=ev_au_id))
            responder_ids = {r.engineer_id for r in fc.cleared_responders}
            assert eng_au_id in responder_ids
            assert eng_gcc_id not in responder_ids
    finally:
        pool.close()
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            for c_tid in (tid_au, tid_gcc):
                ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (c_tid,))
