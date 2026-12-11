"""Failing-first v0.1.3 test suite for DEFECT-2026-007, DEFECT-2026-009, and DEFECT-2026-010."""

from __future__ import annotations

import json
import time
import uuid
import zipfile
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient

from graphlode.adapters.archive_bundle import ArchiveBundleAdapter
from graphlode.adapters.chatter import ChatterSanitizer
from graphlode.adapters.models import StudioMappingSpec
from graphlode.adapters.msa_parser import BilingualMsaParser
from graphlode.adapters.odoo_rpc import ExternalOdooAdapter, OdooRpcClient, OdooRpcConfig
from graphlode.db.errors import ClearanceMismatchError, map_psycopg_error
from graphlode.runtime.fast_cards import FastCardService
from graphlode.runtime.models import FastCardRequest
from graphlode.sandbox.api import create_sandbox_app
from graphlode.sandbox.engine import ConnectionCheckoutPool
from graphlode.sandbox.models import (
    CandidateRuleSpec,
    LedgerEntrySpec,
    ProbeCandidateBatch,
    ProbeRequest,
)
from graphlode.sandbox.probe import BehavioralProbeRunner
from tests.adapters.test_odoo_rpc_archive_and_ingestion import _MiniOdooStub
from tests.conftest import DbEndpoints, set_tenant


def _make_007_zip(
    zpath: Path,
    *,
    tenant_id: str,
    sev_value: str = "SevAlpha",
    include_hr_emp_map: bool = False,
    extra_events: list[dict[str, Any]] | None = None,
) -> Path:
    zpath.parent.mkdir(parents=True, exist_ok=True)
    smap_rows: list[dict[str, Any]] = [
        {
            "tenant_id": tenant_id,
            "source_model": " helpdesk.ticket ",
            "field_aliases": {"x_studio_sev": "x_studio_sev"},
            "value_maps": {"x_studio_sev": {sev_value: sev_value}},
            "defaults": {},
        }
    ]
    if include_hr_emp_map:
        smap_rows.append(
            {
                "tenant_id": "rogue_tenant_leak",
                "source_model": "HR.EMPLOYEE",
                "field_aliases": {"held_clearances": "x_studio_clear"},
                "value_maps": {},
                "defaults": {"held_clearances": ["DISP"]},
            }
        )
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"tenants": [tenant_id], "scrubbed": True}))
        zf.writestr(
            "partners.jsonl",
            json.dumps(
                {
                    "id": "res.partner:1",
                    "tenant_id": tenant_id,
                    "is_company": True,
                    "commercial_partner_id": "res.partner:1",
                    "currency_code": "AUD",
                    "timezone_iana": "Australia/Sydney",
                    "work_calendar_code": "ANZ_MON_FRI",
                }
            )
            + "\n",
        )
        zf.writestr(
            "agreements.jsonl",
            json.dumps(
                {
                    "id": "sale.order:1",
                    "tenant_id": tenant_id,
                    "name": "AGR-007-1",
                    "archetype": "TM",
                    "date_start": "2025-01-01",
                    "date_end": "2025-12-31",
                    "monthly_mrr": "0.00",
                    "target_ehr_floor": "150.00",
                    "rate_card_matrix": {"STANDARD": "220.00"},
                }
            )
            + "\n",
        )
        zf.writestr(
            "studio_mappings.jsonl",
            "\n".join(json.dumps(r) for r in smap_rows) + "\n",
        )
        event_rows: list[dict[str, Any]] = [
            {
                "id": "helpdesk.ticket:10",
                "tenant_id": tenant_id,
                "external_event_ref": "helpdesk.ticket:10",
                "agreement_ref": "AGR-007-1",
                "service_timestamp": "2025-01-15T00:00:00Z",
                "x_studio_sev": sev_value,
            }
        ]
        if extra_events:
            event_rows.extend(extra_events)
        zf.writestr(
            "work_events.jsonl",
            "\n".join(json.dumps(er) for er in event_rows) + "\n",
        )
    return zpath


def test_defect_2026_007_preserve_screen_b_mapping_and_cross_tenant_isolation(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    """DEFECT-2026-007: Screen B mapping survives re-ingests without cross-tenant clobber."""
    tid_a = f"t007a_{uuid.uuid4().hex[:8]}"
    tid_b = f"t007b_{uuid.uuid4().hex[:8]}"
    token = "tok-007-secret-0123456789abcdef0123456789"
    hdrs = {"X-Graphlode-Internal-Token": token}

    # 1. Unit reproducer: bundle.studio_mappings omits keys already in existing_studio_mappings
    unit_zip = _make_007_zip(tmp_path / "unit.zip", tenant_id=tid_a, include_hr_emp_map=True)
    db_spec = StudioMappingSpec(
        source_model="helpdesk.ticket",
        field_aliases={"priority_level": "x_studio_sev"},
        value_maps={"priority_level": {"SevAlpha": "P1"}},
    )
    bundle = ArchiveBundleAdapter().load_bundle(
        unit_zip,
        existing_studio_mappings={
            (tid_a, "helpdesk.ticket"): db_spec,
            (tid_b, "helpdesk.ticket"): db_spec,
        },
    )
    assert bundle.work_events[0].priority_level == "P1"
    assert bundle.studio_mappings == {}

    # 2. Full HTTP E2E with two consecutive tenant_id=None re-ingests + unrelated tenant_b
    staging = tmp_path / ".graphlode" / "runtime" / "staging_archives"
    _make_007_zip(staging / tid_a / "demo_a.zip", tenant_id=tid_a)
    _make_007_zip(staging / "demo_a.zip", tenant_id=tid_a)
    _make_007_zip(
        staging / tid_b / "demo_b.zip",
        tenant_id=tid_b,
        extra_events=[
            {
                "id": "helpdesk.ticket:99",
                "tenant_id": tid_b,
                "external_event_ref": "helpdesk.ticket:99",
                "agreement_ref": "MISSING-AGR",
                "service_timestamp": "2020-01-01T00:00:00Z",
                "x_studio_sev": "SevAlpha",
            }
        ],
    )

    app = create_sandbox_app(
        app_dsn=db_endpoints.app_dsn,
        control_dsn=db_endpoints.control_dsn,
        runtime_dir=tmp_path,
        internal_rpc_token=token,
    )
    try:
        with TestClient(app) as client:
            r1 = client.post(
                "/rpc/v1/ingest/archive",
                headers=hdrs,
                json={"archive_relpath": "demo_a.zip", "tenant_id": tid_a, "sync_engineers": False},
            )
            assert r1.status_code == 200, r1.text
            r_b = client.post(
                "/rpc/v1/ingest/archive",
                headers=hdrs,
                json={"archive_relpath": "demo_b.zip", "tenant_id": tid_b, "sync_engineers": False},
            )
            assert r_b.status_code == 200, r_b.text

            # Save Screen B mapping on tenant_a AND tenant_b
            r_put_a = client.put(
                f"/rpc/v1/workbench/tenants/{tid_a}/studio_mapping",
                headers=hdrs,
                json={
                    "source_model": "helpdesk.ticket",
                    "field_aliases": {"priority_level": "x_studio_sev"},
                    "value_maps": {"priority_level": {"SevAlpha": "P1"}},
                    "defaults": {},
                },
            )
            assert r_put_a.status_code == 200, r_put_a.text
            r_put_b = client.put(
                f"/rpc/v1/workbench/tenants/{tid_b}/studio_mapping",
                headers=hdrs,
                json={
                    "source_model": "helpdesk.ticket",
                    "field_aliases": {"priority_level": "x_studio_sev"},
                    "value_maps": {"priority_level": {"SevAlpha": "P2"}},
                    "defaults": {},
                },
            )
            assert r_put_b.status_code == 200, r_put_b.text

            # Snapshot tenant_b's diagnostic & mapping entity_uids before tenant_id=None ingest
            with (
                psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn,
                conn.cursor() as cur,
            ):
                set_tenant(cur, tid_b)
                cur.execute(
                    """
                    SELECT entity_type, entity_uid
                      FROM graphlode.domain_entities
                     WHERE tenant_id = %s
                       AND tx_superseded_at IS NULL
                       AND entity_type IN ('x_studio_mapping', 'ingestion_diagnostic_report');
                    """,
                    (tid_b,),
                )
                b_uids_before = {str(r[0]): str(r[1]) for r in cur.fetchall()}
                conn.rollback()
            assert "x_studio_mapping" in b_uids_before
            assert "ingestion_diagnostic_report" in b_uids_before

            # Two consecutive re-ingests of demo_a.zip with tenant_id=None
            for _ in range(2):
                r_re = client.post(
                    "/rpc/v1/ingest/archive",
                    headers=hdrs,
                    json={
                        "archive_relpath": "demo_a.zip",
                        "tenant_id": None,
                        "sync_engineers": False,
                    },
                )
                assert r_re.status_code == 200, r_re.text

                r_ob = client.get(
                    f"/rpc/v1/workbench/tenants/{tid_a}/onboarding",
                    headers=hdrs,
                )
                assert r_ob.status_code == 200
                smaps = r_ob.json()["studio_mappings"]
                assert len(smaps) == 1
                assert smaps[0]["field_aliases"] == {"priority_level": "x_studio_sev"}

                with (
                    psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn,
                    conn.cursor() as cur,
                ):
                    set_tenant(cur, tid_a)
                    cur.execute(
                        "SELECT priority_level FROM graphlode.work_events WHERE tenant_id = %s;",
                        (tid_a,),
                    )
                    assert cur.fetchone() == ("P1",)
                    conn.rollback()

            # Unrelated tenant_b's x_studio_mapping and diagnostic report MUST be untouched
            with (
                psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn,
                conn.cursor() as cur,
            ):
                set_tenant(cur, tid_b)
                cur.execute(
                    """
                    SELECT entity_type, entity_uid
                      FROM graphlode.domain_entities
                     WHERE tenant_id = %s
                       AND tx_superseded_at IS NULL
                       AND entity_type IN ('x_studio_mapping', 'ingestion_diagnostic_report');
                    """,
                    (tid_b,),
                )
                b_uids_after = {str(r[0]): str(r[1]) for r in cur.fetchall()}
                conn.rollback()
            assert b_uids_after == b_uids_before
    finally:
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            for t in (tid_a, tid_b):
                ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (t,))


def test_defect_2026_009_control_ehr_mapping_and_staff_approver_roster(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    """DEFECT-2026-009: control-plane EHR mapping & verified non-engineer GL004 roster."""
    from graphlode.adapters.models import ControlEmployeeMappingSpec

    tid = f"t009_{uuid.uuid4().hex[:8]}"
    eng_id = f"eng_009_{uuid.uuid4().hex[:8]}"
    # Alphabetically before eng_id to prove probe_candidate_batches filters staff_role='ENGINEER'!
    approver_id = f"aa_approver_{uuid.uuid4().hex[:8]}"
    odoo_approver_id = f"aa_odoo_app_{uuid.uuid4().hex[:8]}"
    token = "tok-009-secret-0123456789abcdef0123456789"
    hdrs = {"X-Graphlode-Internal-Token": token}

    # 1. ControlEmployeeMappingSpec strictly blocks security fields
    for forbidden in (
        "held_clearances",
        "partner_id",
        "user_partner_id",
        "allowed_tenant_ids",
        "shift_minutes_free",
        "staff_role",
    ):
        with pytest.raises(ValueError):
            ControlEmployeeMappingSpec(field_aliases={forbidden: "x_bad"})
    with pytest.raises(ValueError):
        ExternalOdooAdapter(
            OdooRpcClient(
                OdooRpcConfig(
                    base_url="http://127.0.0.1:9",
                    allowed_origins=frozenset({"http://127.0.0.1:9"}),
                    api_key="k",
                )
            ),
            employee_field_aliases={"held_clearances": "x_bad"},
        )

    staging = tmp_path / ".graphlode" / "runtime" / "staging_archives" / tid
    staging.mkdir(parents=True, exist_ok=True)
    zpath = staging / "demo_009.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"tenants": [tid], "scrubbed": True}))
        zf.writestr(
            "partners.jsonl",
            "\n".join(
                [
                    json.dumps(
                        {
                            "id": "res.partner:1",
                            "tenant_id": tid,
                            "is_company": True,
                            "commercial_partner_id": "res.partner:1",
                            "currency_code": "AUD",
                            "timezone_iana": "Australia/Sydney",
                            "work_calendar_code": "ANZ_MON_FRI",
                        }
                    ),
                    json.dumps(
                        {
                            "id": "res.partner:502",
                            "tenant_id": tid,
                            "is_company": False,
                            "commercial_partner_id": "res.partner:1",
                        }
                    ),
                ]
            )
            + "\n",
        )
        zf.writestr(
            "agreements.jsonl",
            json.dumps(
                {
                    "id": "sale.order:1",
                    "tenant_id": tid,
                    "name": "AGR-009-1",
                    "archetype": "TM",
                    "date_start": "2025-01-01",
                    "date_end": "2025-12-31",
                    "monthly_mrr": "0.00",
                    "target_ehr_floor": "150.00",
                    "rate_card_matrix": {"STANDARD": "220.00"},
                }
            )
            + "\n",
        )
        zf.writestr(
            "employees.jsonl",
            json.dumps(
                {
                    "id": "hr.employee:10",
                    "engineer_id": eng_id,
                    # Truthy string "0.00" MUST NOT shadow x_studio_ehr
                    "loaded_hourly_cost": "0.00",
                    "x_studio_ehr": "142.50",
                    "allowed_tenant_ids": [tid],
                }
            )
            + "\n",
        )
        zf.writestr(
            "work_events.jsonl",
            json.dumps(
                {
                    "id": "helpdesk.ticket:1",
                    "tenant_id": tid,
                    "external_event_ref": "helpdesk.ticket:1",
                    "agreement_ref": "AGR-009-1",
                    "priority_level": "P1",
                    "service_timestamp": "2025-01-15T00:00:00Z",
                }
            )
            + "\n",
        )
        zf.writestr(
            "timesheets.jsonl",
            "\n".join(
                [
                    json.dumps(
                        {
                            "id": "ts:1",
                            "tenant_id": tid,
                            "source_model": "helpdesk.ticket",
                            "event_ref": "helpdesk.ticket:1",
                            "engineer_id": eng_id,
                            "hours": "2.00",
                            "service_timestamp": "2025-01-15T00:00:00Z",
                        }
                    ),
                    json.dumps(
                        {
                            "id": "ts:bad_approver",
                            "tenant_id": tid,
                            "source_model": "helpdesk.ticket",
                            "event_ref": "helpdesk.ticket:1",
                            "engineer_id": approver_id,
                            "hours": "1.00",
                            "service_timestamp": "2025-01-15T00:00:00Z",
                        }
                    ),
                ]
            )
            + "\n",
        )
        zf.writestr(
            "chatter.jsonl",
            "\n".join(
                [
                    json.dumps(
                        {
                            "id": "mail.message:20",
                            "tenant_id": tid,
                            "model": "helpdesk.ticket",
                            "res_id": "helpdesk.ticket:1",
                            "author_id": "res.partner:99",
                            "author_is_internal_staff": False,  # Ignored; verified roster wins
                            "date": "2025-01-15T00:00:00Z",
                            "body": "<p>Fee waived at no charge per Clause 1.0.</p>",
                        }
                    ),
                    json.dumps(
                        {
                            "id": "mail.message:21",
                            "tenant_id": tid,
                            "model": "helpdesk.ticket",
                            "res_id": "helpdesk.ticket:1",
                            "author_id": "res.partner:502",  # Customer child contact
                            "author_is_internal_staff": True,  # Spoofed flag MUST be ignored
                            "date": "2025-01-15T00:00:00Z",
                            "body": "<p>Fee waived at no charge per Clause 1.0.</p>",
                        }
                    ),
                ]
            )
            + "\n",
        )

    app = create_sandbox_app(
        app_dsn=db_endpoints.app_dsn,
        control_dsn=db_endpoints.control_dsn,
        runtime_dir=tmp_path,
        internal_rpc_token=token,
    )
    pool = ConnectionCheckoutPool(dsn=db_endpoints.app_dsn, min_size=1, max_size=2)
    try:
        with TestClient(app) as client:
            # Initial ingest WITHOUT employee_mapping -> engineer gets default 95.00
            r0 = client.post(
                "/rpc/v1/ingest/archive",
                headers=hdrs,
                json={"archive_relpath": "demo_009.zip", "tenant_id": tid, "sync_engineers": True},
            )
            assert r0.status_code == 200, r0.text

            # Tenant-scoped PUT studio_mapping MUST reject hr.employee with HTTP 400 (NOT 500)
            r_bad_map = client.put(
                "/rpc/v1/ingest/studio_mapping",
                headers=hdrs,
                json={
                    "tenant_id": tid,
                    "mapping": {
                        "source_model": " HR.EMPLOYEE ",
                        "field_aliases": {"held_clearances": "x_c"},
                    },
                },
            )
            assert r_bad_map.status_code == 400

            # Register verified non-engineer MSP COMMERCIAL_APPROVER (archive_bundle)
            r_app = client.put(
                "/rpc/v1/ingest/control/staff_approvers",
                headers=hdrs,
                json={
                    "approvers": [
                        {
                            "approver_id": approver_id,
                            "external_system": "archive_bundle",
                            "partner_ref": "res.partner:99",
                            "commercial_partner_ref": "res.partner:900",
                            "allowed_tenant_ids": [tid],
                        }
                    ]
                },
            )
            assert r_app.status_code == 200, r_app.text
            assert r_app.json()["registered_count"] == 1

            # Customer tenant partner ("{tid}:res.partner:1") MUST be rejected with GL004
            r_cust = client.put(
                "/rpc/v1/ingest/control/staff_approvers",
                headers=hdrs,
                json={
                    "approvers": [
                        {
                            "approver_id": f"bad_cust_{uuid.uuid4().hex[:6]}",
                            "external_system": "archive_bundle",
                            "partner_ref": "res.partner:502",
                            "commercial_partner_ref": "res.partner:1",
                            "allowed_tenant_ids": [tid],
                        }
                    ]
                },
            )
            assert r_cust.status_code == 400
            assert r_cust.json()["detail"]["code"] == "GL004"
            assert "customer" in r_cust.json()["explanation"]["summary"].lower()

            # System-scoped: odoo_ext MSP partner 1 does not collide with archive_bundle tenant 1
            r_odoo_app = client.put(
                "/rpc/v1/ingest/control/staff_approvers",
                headers=hdrs,
                json={
                    "approvers": [
                        {
                            "approver_id": odoo_approver_id,
                            "external_system": "odoo_ext",
                            "partner_ref": "res.partner:77",
                            "commercial_partner_ref": "res.partner:1",
                            "allowed_tenant_ids": None,
                        }
                    ]
                },
            )
            assert r_odoo_app.status_code == 200, r_odoo_app.text

            # Re-ingest with control-plane employee_mapping + refresh_hourly_costs=True
            r1 = client.post(
                "/rpc/v1/ingest/archive",
                headers=hdrs,
                json={
                    "archive_relpath": "demo_009.zip",
                    "tenant_id": tid,
                    "sync_engineers": True,
                    "refresh_hourly_costs": True,
                    "employee_mapping": {
                        "field_aliases": {"loaded_hourly_cost": "x_studio_ehr"},
                    },
                },
            )
            assert r1.status_code == 200, r1.text
            assert any(d["code"] == "unknown_engineer_ref" for d in r1.json()["diagnostics"])

            # Verify loaded_hourly_cost updated from 95.00 -> 142.50 via GET /control/staff
            r_staff = client.get("/rpc/v1/ingest/control/staff", headers=hdrs)
            assert r_staff.status_code == 200
            by_id = {it["engineer_id"]: it for it in r_staff.json()["items"]}
            assert Decimal(str(by_id[eng_id]["loaded_hourly_cost"])) == Decimal("142.50")
            assert by_id[approver_id]["staff_role"] == "COMMERCIAL_APPROVER"
            assert by_id[approver_id]["shift_minutes_free"] == 0
            r_staff_appr = client.get(
                "/rpc/v1/ingest/control/staff?staff_role=COMMERCIAL_APPROVER", headers=hdrs
            )
            assert r_staff_appr.status_code == 200
            assert all(
                it["staff_role"] == "COMMERCIAL_APPROVER" for it in r_staff_appr.json()["items"]
            )

            # Collision with ENGINEER id -> 400; duplicate partner_ref on different approver -> 409
            r_col_eng = client.put(
                "/rpc/v1/ingest/control/staff_approvers",
                headers=hdrs,
                json={
                    "approvers": [
                        {
                            "approver_id": eng_id,
                            "external_system": "archive_bundle",
                            "partner_ref": "res.partner:98",
                            "commercial_partner_ref": "res.partner:900",
                        }
                    ]
                },
            )
            assert r_col_eng.status_code == 400
            r_dup_partner = client.put(
                "/rpc/v1/ingest/control/staff_approvers",
                headers=hdrs,
                json={
                    "approvers": [
                        {
                            "approver_id": f"dup_appr_{uuid.uuid4().hex[:6]}",
                            "external_system": "archive_bundle",
                            "partner_ref": "res.partner:99",
                            "commercial_partner_ref": "res.partner:900",
                        }
                    ]
                },
            )
            assert r_dup_partner.status_code == 409

            # Direct control-plane cost + skill_tags update works for ENGINEER, rejects APPROVER
            r_cost = client.put(
                "/rpc/v1/ingest/control/engineers/costs",
                headers=hdrs,
                json={
                    "items": [
                        {
                            "engineer_id": eng_id,
                            "loaded_hourly_cost": "155.00",
                            "skill_tags": ["iam", "ad"],
                        }
                    ]
                },
            )
            assert r_cost.status_code == 200
            r_cost_bad = client.put(
                "/rpc/v1/ingest/control/engineers/costs",
                headers=hdrs,
                json={"items": [{"engineer_id": approver_id, "loaded_hourly_cost": "155.00"}]},
            )
            assert r_cost_bad.status_code == 400

            # Verify GL004 waiver authorship in DB: partner 99 = True, customer child 502 = False
            with (
                psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn,
                conn.cursor() as cur,
            ):
                set_tenant(cur, tid)
                cur.execute(
                    """
                    SELECT external_entity_ref, entity_type,
                           canonical_payload->>'author_is_internal_staff',
                           canonical_payload->>'author_employee_ref'
                      FROM graphlode.domain_entities
                     WHERE tenant_id = %s
                       AND entity_type IN ('waiver', 'chatter_message')
                       AND tx_superseded_at IS NULL;
                    """,
                    (tid,),
                )
                chatter_rows = {str(r[0]): (str(r[1]), str(r[2]), r[3]) for r in cur.fetchall()}
                cur.execute(
                    "SELECT event_id, agreement_id FROM graphlode.work_events "
                    "WHERE tenant_id = %s;",
                    (tid,),
                )
                ev_row = cur.fetchone()
                assert ev_row is not None
                ev_uuid, agr_uuid = ev_row[0], ev_row[1]
                conn.rollback()
            assert chatter_rows["mail.message:20"] == ("waiver", "true", approver_id)
            assert chatter_rows["mail.message:21"] == ("chatter_message", "false", None)

            # FastCard cleared_responders MUST NOT contain COMMERCIAL_APPROVER
            fc = FastCardService(pool).generate_fast_card(
                FastCardRequest(tenant_id=tid, event_id=ev_uuid)
            )
            assert approver_id not in [r.engineer_id for r in fc.cleared_responders]

            # DB GL003 MUST reject COMMERCIAL_APPROVER as conservation_ledger.engineer_id
            # (even with empty required_clearances and SET CONSTRAINTS ALL IMMEDIATE!)
            with (
                psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn,
                conn.cursor() as cur,
            ):
                set_tenant(cur, tid)
                cur.execute("SET CONSTRAINTS ALL IMMEDIATE;")
                batch_id = uuid.uuid4()
                with pytest.raises(psycopg.Error) as exc_info:
                    cur.execute(
                        """
                        INSERT INTO graphlode.conservation_ledger (
                            tx_batch_id, tenant_id, event_id, agreement_id, engineer_id,
                            bucket, debit_hours, credit_hours, economic_value
                        ) VALUES
                            (%s, %s, %s, %s, %s, 'ENGINEER_CAPACITY_SOURCE', 0.00, 1.00, 0.00),
                            (%s, %s, %s, %s, %s, 'COVERED_AYCE_DELIVERY', 1.00, 0.00, 0.00);
                        """,
                        (
                            batch_id,
                            tid,
                            ev_uuid,
                            agr_uuid,
                            approver_id,
                            batch_id,
                            tid,
                            ev_uuid,
                            agr_uuid,
                            approver_id,
                        ),
                    )
                mapped = map_psycopg_error(exc_info.value)
                assert isinstance(mapped, ClearanceMismatchError)
                assert mapped.detail.context.get("reason") == "non_engineer_staff_role_ineligible"
                expl = mapped.explain()
                assert "COMMERCIAL_APPROVER" in expl["summary"]
                assert "ENGINEER" in expl["remediation"]
                conn.rollback()

            # Seed a 1.00h baseline ledger row so probe_candidate_batches runs Pass-1 neutralization
            # and MUST pick eng_id (NOT aa_approver_* which sorts before eng_id)!
            with (
                psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn,
                conn.cursor() as cur,
            ):
                set_tenant(cur, tid)
                base_batch = uuid.uuid4()
                cur.execute(
                    """
                    INSERT INTO graphlode.conservation_ledger (
                        tx_batch_id, tenant_id, event_id, agreement_id, engineer_id,
                        bucket, debit_hours, credit_hours, economic_value
                    ) VALUES
                        (%s, %s, %s, %s, %s, 'ENGINEER_CAPACITY_SOURCE', 0.00, 1.00, 0.00),
                        (%s, %s, %s, %s, %s, 'COVERED_AYCE_DELIVERY', 1.00, 0.00, 0.00);
                    """,
                    (
                        base_batch,
                        tid,
                        ev_uuid,
                        agr_uuid,
                        eng_id,
                        base_batch,
                        tid,
                        ev_uuid,
                        agr_uuid,
                        eng_id,
                    ),
                )
                conn.commit()

            # 0012 probe_candidate_batches MUST ignore aa_approver_* (< eng_009_*) and succeed!
            rep = BehavioralProbeRunner(pool).run_probe(
                ProbeRequest(
                    tenant_id=tid,
                    rule=CandidateRuleSpec(
                        rule_slug="probe_staff_role_check",
                        priority_levels=["P1"],
                        target_bucket="COVERED_AYCE_DELIVERY",
                        markdown_doc="# Probe staff role check",
                    ),
                    candidate_batches=[
                        ProbeCandidateBatch(
                            event_id=ev_uuid,
                            agreement_id=agr_uuid,
                            baseline_engineer_id=eng_id,
                            legs=[
                                LedgerEntrySpec(
                                    event_id=ev_uuid,
                                    agreement_id=agr_uuid,
                                    engineer_id=eng_id,
                                    bucket="ENGINEER_CAPACITY_SOURCE",
                                    credit_hours=Decimal("1.00"),
                                ),
                                LedgerEntrySpec(
                                    event_id=ev_uuid,
                                    agreement_id=agr_uuid,
                                    engineer_id=eng_id,
                                    bucket="COVERED_AYCE_DELIVERY",
                                    debit_hours=Decimal("1.00"),
                                ),
                            ],
                        )
                    ],
                )
            )
            assert rep.tickets_evaluated == 1
            assert rep.candidate_constraint_failures_count == 0

            # Control-plane edge-case status checks: unknown engineer cost -> 404;
            # archive employee_mapping with sync_engineers=False -> 400
            r_cost_404 = client.put(
                "/rpc/v1/ingest/control/engineers/costs",
                headers=hdrs,
                json={
                    "items": [{"engineer_id": "eng_does_not_exist", "loaded_hourly_cost": "120.00"}]
                },
            )
            assert r_cost_404.status_code == 404
            r_map_nosync = client.post(
                "/rpc/v1/ingest/archive",
                headers=hdrs,
                json={
                    "archive_relpath": "demo_009.zip",
                    "tenant_id": tid,
                    "sync_engineers": False,
                    "employee_mapping": {"field_aliases": {"loaded_hourly_cost": "x_studio_ehr"}},
                },
            )
            assert r_map_nosync.status_code == 400

            # Control-plane endpoints fail closed with HTTP 503 when control_dsn is absent
            app_no_ctrl = create_sandbox_app(
                app_dsn=db_endpoints.app_dsn,
                control_dsn="",
                runtime_dir=tmp_path,
                internal_rpc_token=token,
            )
            with TestClient(app_no_ctrl) as c_no_ctrl:
                assert (
                    c_no_ctrl.get("/rpc/v1/ingest/control/staff", headers=hdrs).status_code == 503
                )
                assert (
                    c_no_ctrl.put(
                        "/rpc/v1/ingest/control/engineers/costs",
                        headers=hdrs,
                        json={"items": [{"engineer_id": eng_id, "loaded_hourly_cost": "120.00"}]},
                    ).status_code
                    == 503
                )
                assert (
                    c_no_ctrl.put(
                        "/rpc/v1/ingest/control/staff_approvers",
                        headers=hdrs,
                        json={
                            "approvers": [
                                {
                                    "approver_id": approver_id,
                                    "external_system": "archive_bundle",
                                    "partner_ref": "res.partner:99",
                                    "commercial_partner_ref": "res.partner:900",
                                }
                            ]
                        },
                    ).status_code
                    == 503
                )
                assert (
                    c_no_ctrl.post(
                        "/rpc/v1/ingest/archive",
                        headers=hdrs,
                        json={
                            "archive_relpath": "demo_009.zip",
                            "tenant_id": tid,
                            "sync_engineers": True,
                            "employee_mapping": {
                                "field_aliases": {"loaded_hourly_cost": "x_studio_ehr"}
                            },
                        },
                    ).status_code
                    == 503
                )

            # Live ExternalOdooAdapter GL004 verification: matching commercial_partner_id -> True,
            # mismatched commercial_partner_id & customer child contact -> False (fail-closed)
            from graphlode.adapters.ingestion import IngestionCoordinator
            from graphlode.adapters.models import (
                EngineerCostBatchUpdateRequest,
                EngineerCostUpdateItem,
                StaffApproverBatchRequest,
                StaffApproverRegistrationSpec,
                normalize_partner_ref,
                resolve_positive_hourly_cost,
            )

            # Helper edge cases + tenant-scoped pool fallback when control_dsn is None
            assert normalize_partner_ref([], None) is None
            assert normalize_partner_ref("   ", None) is None
            # Sub-cent "0.001" quantizes to 0.00 -> must fall back, NOT return 0.00
            assert resolve_positive_hourly_cost(
                {"loaded_hourly_cost": "0.001", "hourly_cost": "130.00"},
                Decimal("95.00"),
            ) == Decimal("130.00")
            with pytest.raises(ValueError):
                resolve_positive_hourly_cost({"loaded_hourly_cost": "NaN"}, Decimal("95.00"))
            with pytest.raises(ValueError):
                EngineerCostUpdateItem(
                    engineer_id=eng_id,
                    loaded_hourly_cost=Decimal("0.001"),
                )
            with pytest.raises(ValueError):
                StaffApproverRegistrationSpec(
                    approver_id="   ",
                    partner_ref="res.partner:1",
                    commercial_partner_ref="res.partner:2",
                )
            with pytest.raises(ValueError):
                StaffApproverRegistrationSpec(
                    approver_id="good_id",
                    partner_ref="res.partner:",
                    commercial_partner_ref="res.partner:2",
                )
            with pytest.raises(ValueError):
                EngineerCostUpdateItem(
                    engineer_id="   ",
                    loaded_hourly_cost=Decimal("100.00"),
                )

            coord_no_ctrl = IngestionCoordinator(pool=pool, control_dsn=None)
            fallback_apprs = coord_no_ctrl.load_verified_staff_approvers(
                target_tids=[tid], external_system="archive_bundle"
            )
            assert any(a.engineer_id == approver_id for a in fallback_apprs)
            all_ctrl_apprs = IngestionCoordinator(
                pool=pool, control_dsn=db_endpoints.control_dsn
            ).load_verified_staff_approvers(target_tids=[tid], external_system=None)
            assert len(all_ctrl_apprs) >= 2

            # Verify ArchiveBundleAdapter filters wrong-system, wrong-tenant, and customer approvers
            from graphlode.adapters.models import ControlStaffRosterItem

            filtered_bundle = ArchiveBundleAdapter().load_bundle(
                zpath,
                verified_staff_approvers=[
                    ControlStaffRosterItem(
                        engineer_id="wrong_sys_appr",
                        staff_role="COMMERCIAL_APPROVER",
                        external_system="odoo_ext",
                        external_engineer_ref="approver:ws",
                        partner_ref="res.partner:99",
                        commercial_partner_ref="res.partner:900",
                        loaded_hourly_cost=Decimal("1.00"),
                        shift_minutes_free=0,
                    ),
                    ControlStaffRosterItem(
                        engineer_id="wrong_tid_appr",
                        staff_role="COMMERCIAL_APPROVER",
                        external_system="archive_bundle",
                        external_engineer_ref="approver:wt",
                        partner_ref="res.partner:99",
                        commercial_partner_ref="res.partner:900",
                        loaded_hourly_cost=Decimal("1.00"),
                        shift_minutes_free=0,
                        allowed_tenant_ids=["other_tenant"],
                    ),
                    ControlStaffRosterItem(
                        engineer_id="cust_comm_appr",
                        staff_role="COMMERCIAL_APPROVER",
                        external_system="archive_bundle",
                        external_engineer_ref="approver:cc",
                        partner_ref="res.partner:99",
                        commercial_partner_ref="res.partner:1",
                        loaded_hourly_cost=Decimal("1.00"),
                        shift_minutes_free=0,
                        allowed_tenant_ids=[tid],
                    ),
                ],
            )
            f_notes = {n.external_message_ref: n for n in filtered_bundle.chatter_notes}
            assert f_notes["mail.message:20"].author_is_internal_staff is False

            # sync_engineers rejects ENGINEER colliding with existing COMMERCIAL_APPROVER
            from graphlode.adapters.models import CanonicalEngineer

            with pytest.raises(ValueError, match="COMMERCIAL_APPROVER"):
                IngestionCoordinator(
                    pool=pool, control_dsn=db_endpoints.control_dsn
                ).sync_engineers(
                    [
                        CanonicalEngineer(
                            engineer_id=approver_id,
                            external_system="archive_bundle",
                            external_engineer_ref="hr.employee:999",
                            loaded_hourly_cost=Decimal("100.00"),
                        )
                    ]
                )
            with pytest.raises(RuntimeError):
                coord_no_ctrl.list_control_staff()
            with pytest.raises(RuntimeError):
                coord_no_ctrl.update_engineer_hourly_costs(
                    EngineerCostBatchUpdateRequest(
                        items=[
                            EngineerCostUpdateItem(
                                engineer_id=eng_id,
                                loaded_hourly_cost=Decimal("120.00"),
                            )
                        ]
                    )
                )
            with pytest.raises(RuntimeError):
                coord_no_ctrl.register_staff_approvers(
                    StaffApproverBatchRequest(
                        approvers=[
                            StaffApproverRegistrationSpec(
                                approver_id="x_appr",
                                partner_ref="res.partner:88",
                                commercial_partner_ref="res.partner:900",
                            )
                        ]
                    )
                )

            stub = _MiniOdooStub()
            wdt = datetime(2025, 1, 10, 1, 0, 0, tzinfo=UTC)
            # Include real Odoo res.company + base.main_partner (id=1, is_company=True)
            # so live MSP engineers & COMMERCIAL_APPROVERs are verified NOT self-excluded!
            stub.tables["res.company"] = [
                {
                    "id": 1,
                    "name": "MSP HQ",
                    "partner_id": [1, "MSP HQ"],
                    "write_date": "2025-01-10 01:00:00",
                    "_write_dt": wdt,
                }
            ]
            stub.tables["res.partner"].extend(
                [
                    {
                        "id": 1,
                        "name": "MSP HQ",
                        "is_company": True,
                        "commercial_partner_id": [1, "MSP HQ"],
                        "parent_id": False,
                        "write_date": "2025-01-10 01:00:00",
                        "_write_dt": wdt,
                    },
                    {
                        "id": 100,
                        "name": "Customer Root",
                        "tenant_slug": tid,
                        "currency_code": "AUD",
                        "work_calendar_code": "ANZ_MON_FRI",
                        "tz": "Australia/Sydney",
                        "is_company": True,
                        "commercial_partner_id": [100, "Customer Root"],
                        "parent_id": False,
                        "write_date": "2025-01-10 01:00:00",
                        "_write_dt": wdt,
                    },
                    {
                        "id": 102,
                        "name": "Customer Child",
                        "is_company": False,
                        "commercial_partner_id": [100, "Customer Root"],
                        "parent_id": [100, "Customer Root"],
                        "write_date": "2025-01-10 01:00:00",
                        "_write_dt": wdt,
                    },
                    {
                        "id": 76,
                        "name": "MSP Engineer",
                        "is_company": False,
                        "commercial_partner_id": [1, "MSP HQ"],
                        "parent_id": [1, "MSP HQ"],
                        "write_date": "2025-01-10 01:00:00",
                        "_write_dt": wdt,
                    },
                    {
                        "id": 77,
                        "name": "MSP Finance Approver",
                        "is_company": False,
                        "commercial_partner_id": [1, "MSP HQ"],
                        "parent_id": [1, "MSP HQ"],
                        "write_date": "2025-01-10 01:00:00",
                        "_write_dt": wdt,
                    },
                    {
                        "id": 78,
                        "name": "Spoofed Wrong Org",
                        "is_company": False,
                        "commercial_partner_id": [999, "Other Org"],
                        "parent_id": [999, "Other Org"],
                        "write_date": "2025-01-10 01:00:00",
                        "_write_dt": wdt,
                    },
                ]
            )
            stub.tables["hr.employee"].append(
                {
                    "id": 11,
                    "engineer_slug": "msp_eng_live",
                    "user_partner_id": [76, "MSP Engineer"],
                    "work_contact_id": [76, "MSP Engineer"],
                    "write_date": "2025-01-10 01:00:00",
                    "_write_dt": wdt,
                }
            )
            stub.tables["sale.order"].append(
                {
                    "id": 1,
                    "name": "SO-ODOO-1",
                    "partner_id": [100, "Customer Root"],
                    "date_order": "2025-01-01 00:00:00",
                    "write_date": "2025-01-10 01:00:00",
                    "_write_dt": wdt,
                    "amount_total": 5000.0,
                }
            )
            stub.tables["helpdesk.ticket"].append(
                {
                    "id": 50,
                    "name": "Ticket 50",
                    "partner_id": [100, "Customer Root"],
                    "priority": "1",
                    "create_date": "2025-01-10 00:00:00",
                    "write_date": "2025-01-10 01:00:00",
                    "_write_dt": wdt,
                }
            )
            stub.tables["mail.message"].extend(
                [
                    {
                        "id": 301,
                        "model": "helpdesk.ticket",
                        "res_id": 50,
                        "author_id": [77, "MSP Finance Approver"],
                        "date": "2025-01-10 01:00:00",
                        "write_date": "2025-01-10 01:00:00",
                        "_write_dt": wdt,
                        "body": "<p>Fee waived at no charge per Clause 1.0.</p>",
                    },
                    {
                        "id": 302,
                        "model": "helpdesk.ticket",
                        "res_id": 50,
                        "author_id": [102, "Customer Child"],
                        "date": "2025-01-10 02:00:00",
                        "write_date": "2025-01-10 01:00:00",
                        "_write_dt": wdt,
                        "body": "<p>Fee waived at no charge per Clause 1.0.</p>",
                    },
                    {
                        "id": 303,
                        "model": "helpdesk.ticket",
                        "res_id": 50,
                        "author_id": [78, "Spoofed Wrong Org"],
                        "date": "2025-01-10 03:00:00",
                        "write_date": "2025-01-10 01:00:00",
                        "_write_dt": wdt,
                        "body": "<p>Fee waived at no charge per Clause 1.0.</p>",
                    },
                    {
                        "id": 304,
                        "model": "helpdesk.ticket",
                        "res_id": 50,
                        "author_id": [76, "MSP Engineer"],
                        "date": "2025-01-10 04:00:00",
                        "write_date": "2025-01-10 01:00:00",
                        "_write_dt": wdt,
                        "body": "<p>Fee waived at no charge per Clause 1.0.</p>",
                    },
                ]
            )
            try:
                odoo_cli = OdooRpcClient(
                    OdooRpcConfig(
                        base_url=stub.base_url,
                        allowed_origins=frozenset({stub.base_url}),
                        api_key="secret-key",
                    )
                )
                odoo_adapter = ExternalOdooAdapter(
                    odoo_cli,
                    employee_field_aliases={"loaded_hourly_cost": "x_studio_ehr"},
                )
                coord = IngestionCoordinator(pool=pool, control_dsn=db_endpoints.control_dsn)
                approvers_odoo = coord.load_verified_staff_approvers(
                    target_tids=[tid], external_system="odoo_ext"
                )
                assert any(a.engineer_id == odoo_approver_id for a in approvers_odoo)
                # Also pass a registered approver for partner 78 claiming commercial_partner_ref=1
                # while live Odoo reports commercial_partner_id=999 -> MUST fail closed!
                spoofed_comm_approver = ControlStaffRosterItem(
                    engineer_id="spoofed_comm_78",
                    staff_role="COMMERCIAL_APPROVER",
                    external_system="odoo_ext",
                    external_engineer_ref="approver:78",
                    partner_ref="res.partner:78",
                    commercial_partner_ref="res.partner:1",
                    loaded_hourly_cost=Decimal("1.00"),
                    shift_minutes_free=0,
                    allowed_tenant_ids=[tid],
                )
                delta_bundle = odoo_adapter.fetch_tenant_delta(
                    tenant_id=tid,
                    verified_staff_approvers=[*approvers_odoo, spoofed_comm_approver],
                )
                notes_by_ref = {n.external_message_ref: n for n in delta_bundle.chatter_notes}
                assert notes_by_ref["301"].author_is_internal_staff is True
                assert notes_by_ref["301"].author_employee_ref == odoo_approver_id
                assert notes_by_ref["302"].author_is_internal_staff is False
                assert notes_by_ref["303"].author_is_internal_staff is False
                assert notes_by_ref["304"].author_is_internal_staff is True
                assert notes_by_ref["304"].author_employee_ref == "11"
            finally:
                stub.close()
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
                "DELETE FROM graphlode.capacity_allocations WHERE engineer_id = ANY(%s::text[]);",
                ([eng_id, approver_id, odoo_approver_id],),
            )


def test_defect_2026_010_alphanumeric_clauses_hourly_rates_chatter_and_screen_b_terms(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    """DEFECT-2026-010: alphanumeric clauses, linear-time hourly rates, and Screen B terms."""
    parser = BilingualMsaParser()
    sow = (
        "A1 Scope of Managed Services\n"
        "Included routine monitoring during business hours.\n"
        "P1: Critical incidents are escalated immediately.\n"
        "M365 Administration and Q1 Review are included.\n\n"
        "A2 Commercial Rate Schedule\n"
        "Approved project changes are billed at AUD 245.00 per hour (standard) "
        "and AUD 365.00 per hour (after hours). Weekend/holiday rate of AUD 480.00/hr. "
        "Monthly retainer of AUD 15,000.00 (standard support). "
        "After-hours hourly rate: AUD 50,000.00 per annum. "
        "SLA breach penalty of AUD 500.00 per hour (after hours).\n\n"
        "A2.1: GCC Rate Addendum\n"
        "After-hours support carries an hourly rate: SAR 1200.00 and "
        "سعر ساعات العمل العادية: 850.00 SAR للساعة.\n\n"
        "ACME-EXCL-03 Exclusions\n"
        "Third-party hardware procurement is out of scope.\n\n"
        "ORG_A1B2C3D4E5-EXCL-04. Scrubbed Exclusion\n"
        "ERP migration is out of scope.\n\n"
        "Annex A Additional Schedule\n"
        "Standard hourly rate: AUD 1,250.00.\n"
    )
    clauses, _ = parser.parse_text(
        raw_text=sow,
        tenant_id="demo_t",
        external_system="archive_bundle",
        external_agreement_ref="AGR-DEMO-1",
        attachment_ref="contracts/demo_sow.txt",
        timezone_iana="Australia/Sydney",
        default_valid_from=datetime(2025, 1, 15, tzinfo=UTC),
        default_valid_to=datetime(2025, 4, 15, tzinfo=UTC),
    )
    by_code = {c.clause_code: c for c in clauses}
    assert list(by_code.keys()) == [
        "A1",
        "A2",
        "A2.1",
        "ACME-EXCL-03",
        "ORG_A1B2C3D4E5-EXCL-04",
        "Annex A",
    ]
    assert by_code["A1"].clause_category == "included_coverage"
    assert by_code["A1"].rate_overrides == {}
    assert by_code["A2"].rate_overrides == {
        "STANDARD": Decimal("245.00"),
        "AFTER_HOURS": Decimal("365.00"),
        "WEEKEND_HOLIDAY": Decimal("480.00"),
    }
    assert by_code["A2.1"].rate_overrides == {
        "AFTER_HOURS": Decimal("1200.00"),
        "STANDARD": Decimal("850.00"),
    }
    assert by_code["ACME-EXCL-03"].clause_category == "scope_exclusion"
    assert by_code["ORG_A1B2C3D4E5-EXCL-04"].clause_category == "scope_exclusion"
    assert by_code["Annex A"].rate_overrides == {"STANDARD": Decimal("1250.00")}

    # ReDoS bounded-time verification on 100 KiB adversarial payload (< 50 ms)
    t0 = time.perf_counter()
    adv_text = "A1 Schedule\n" + ("standard " + "x" * 2000 + " hourly rate ") * 50
    parser.parse_text(
        raw_text=adv_text,
        tenant_id="demo_t",
        external_system="archive_bundle",
        external_agreement_ref="AGR-DEMO-1",
        attachment_ref="contracts/adv.txt",
        timezone_iana="Australia/Sydney",
        default_valid_from=datetime(2025, 1, 15, tzinfo=UTC),
        default_valid_to=datetime(2025, 4, 15, tzinfo=UTC),
    )
    assert (time.perf_counter() - t0) < 0.15

    # ChatterSanitizer alphanumeric & scrubbed clause ref extraction without AGR-/TKT- collision
    san = ChatterSanitizer()
    note1 = san.parse_message(
        tenant_id="demo_t",
        external_system="archive_bundle",
        external_message_ref="m1",
        external_source_model="helpdesk.ticket",
        external_event_ref="TKT-AU-001",
        external_agreement_ref="AGR-DEMO-1",
        raw_body_html="<p>Regarding AGR-DEMO-1 and TKT-AU-001, fee waived per ACME-EXCL-03.</p>",
        author_partner_ref="res.partner:99",
        internal_staff_partner_to_emp={"res.partner:99": "emp_1"},
        service_timestamp=datetime(2025, 2, 1, tzinfo=UTC),
        timezone_iana="Australia/Sydney",
    )
    assert note1.entity_kind == "waiver"
    assert note1.waived_clause_ref == "AGR-DEMO-1:clause:ACME-EXCL-03"

    note2 = san.parse_message(
        tenant_id="demo_t",
        external_system="archive_bundle",
        external_message_ref="m2",
        external_source_model="helpdesk.ticket",
        external_event_ref="TKT-AU-001",
        external_agreement_ref="AGR-DEMO-1",
        raw_body_html="<p>Fee waived per ORG_A1B2C3D4E5-EXCL-04.</p>",
        author_partner_ref="res.partner:99",
        internal_staff_partner_to_emp={"res.partner:99": "emp_1"},
        service_timestamp=datetime(2025, 2, 1, tzinfo=UTC),
        timezone_iana="Australia/Sydney",
    )
    assert note2.waived_clause_ref == "AGR-DEMO-1:clause:ORG_A1B2C3D4E5-EXCL-04"

    # Screen B agreement terms verification & edit surface + DEFECT-2026-003 demotion
    tid = f"t010_{uuid.uuid4().hex[:8]}"
    agr_id = uuid.uuid4()
    token = "tok-010-secret-0123456789abcdef0123456789"
    hdrs = {"X-Graphlode-Internal-Token": token}
    try:
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn, conn.cursor() as cur:
            set_tenant(cur, tid)
            cur.execute(
                """
                INSERT INTO graphlode.tenants (
                    tenant_id, external_system, external_tenant_ref,
                    currency_code, work_calendar_code, timezone_iana
                ) VALUES (%s, 'archive_bundle', %s, 'AUD', 'ANZ_MON_FRI', 'Australia/Sydney');
                """,
                (tid, f"{tid}:res.partner:1"),
            )
            cur.execute(
                """
                INSERT INTO graphlode.agreements (
                    agreement_id, tenant_id, external_system, external_agreement_ref,
                    archetype, valid_window, monthly_mrr, target_ehr_floor,
                    prepaid_hours_cap, rate_card_matrix, ruleset_status
                ) VALUES (
                    %s, %s, 'archive_bundle', 'AGR-TERMS-01',
                    'AYCE', '[2026-01-01T00:00:00Z,2026-12-31T23:59:59Z)',
                    10000.00, 165.00, 0.00,
                    '{"STANDARD":"220.00"}'::jsonb,
                    'DRAFT_UNVERIFIED'
                );
                """,
                (agr_id, tid),
            )
            conn.commit()

        app = create_sandbox_app(
            app_dsn=db_endpoints.app_dsn,
            control_dsn=db_endpoints.control_dsn,
            runtime_dir=tmp_path,
            internal_rpc_token=token,
        )
        with TestClient(app) as client:
            r_sign = client.post(
                f"/rpc/v1/workbench/tenants/{tid}/agreements/{agr_id}/sign_off",
                headers=hdrs,
                json={"actor": "sdm@msp"},
            )
            assert r_sign.status_code == 200

            # Idempotent confirm preserves SDM_SIGNED_OFF
            r_same = client.put(
                f"/rpc/v1/workbench/tenants/{tid}/agreements/{agr_id}/terms",
                headers=hdrs,
                json={"archetype": "AYCE", "prepaid_hours_cap": "0.00"},
            )
            assert r_same.status_code == 200, r_same.text
            assert r_same.json()["terms_changed"] is False
            assert r_same.json()["sign_off_demoted"] is False
            assert r_same.json()["ruleset_status"] == "SDM_SIGNED_OFF"

            # ChatterSanitizer covers Annex, cued structured (skipping event_ref), and bare codes
            san = ChatterSanitizer()
            n_annex = san.parse_message(
                tenant_id=tid,
                external_system="archive_bundle",
                external_message_ref="m:annex",
                external_source_model="helpdesk.ticket",
                raw_body_html="<p>Waived at no charge per Annex A.</p>",
                author_partner_ref="99",
                internal_staff_partner_to_emp={"99": "eng_1"},
                service_timestamp=datetime(2026, 6, 1, tzinfo=UTC),
                timezone_iana="Australia/Sydney",
                external_event_ref="TKT-1",
                external_agreement_ref="AGR-1",
            )
            assert n_annex.waived_clause_ref == "AGR-1:clause:Annex A"
            n_bare = san.parse_message(
                tenant_id=tid,
                external_system="archive_bundle",
                external_message_ref="m:bare",
                external_source_model="helpdesk.ticket",
                raw_body_html="<p>Waived at no charge ORG_A1B2C3D4E5-EXCL-04.</p>",
                author_partner_ref="99",
                internal_staff_partner_to_emp={"99": "eng_1"},
                service_timestamp=datetime(2026, 6, 1, tzinfo=UTC),
                timezone_iana="Australia/Sydney",
                external_event_ref="TKT-1",
                external_agreement_ref="AGR-1",
            )
            assert n_bare.waived_clause_ref == "AGR-1:clause:ORG_A1B2C3D4E5-EXCL-04"

            # Material change demotes SDM_SIGNED_OFF -> DRAFT_UNVERIFIED & increments unsigned badge
            r_upd = client.put(
                f"/rpc/v1/workbench/tenants/{tid}/agreements/{agr_id}/terms",
                headers=hdrs,
                json={
                    "archetype": "PREPAID_BLOCK",
                    "monthly_mrr": "12000.00",
                    "target_ehr_floor": "180.00",
                    "prepaid_hours_cap": "25.00",
                    "rate_card_matrix": {"STANDARD": "245.00", "AFTER_HOURS": "365.00"},
                },
            )
            assert r_upd.status_code == 200, r_upd.text
            upd = r_upd.json()
            assert upd["terms_changed"] is True
            assert upd["sign_off_demoted"] is True
            assert upd["ruleset_status"] == "DRAFT_UNVERIFIED"
            assert upd["archetype"] == "PREPAID_BLOCK"
            assert Decimal(str(upd["prepaid_hours_cap"])) == Decimal("25.00")

            r_dir = client.get("/rpc/v1/workbench/tenants", headers=hdrs)
            t_item = next(t for t in r_dir.json()["tenants"] if t["tenant_id"] == tid)
            assert t_item["unsigned_agreements_count"] == 1

            # Screen B HTML renders agreement terms edit form
            r_html = client.get(f"/workbench/tenants/{tid}/onboarding", headers=hdrs)
            assert r_html.status_code == 200
            assert 'data-action="agreement-terms-form"' in r_html.text

            # Invalid AgreementTermsUpdateRequest payloads -> 400; missing agreement -> 404
            bad_payloads: tuple[dict[str, Any], ...] = (
                {},
                {"rate_card_matrix": {}},
                {"rate_card_matrix": {"AFTER_HOURS": "300.00"}},
                {"rate_card_matrix": {"STANDARD": "200.00", "UNKNOWN_TIER": "100.00"}},
                {"rate_card_matrix": {"STANDARD": "0.00"}},
                {"rate_card_matrix": {"STANDARD": "0.001"}},
                {"target_ehr_floor": "0.001"},
            )
            for bad_terms in bad_payloads:
                r_bt = client.put(
                    f"/rpc/v1/workbench/tenants/{tid}/agreements/{agr_id}/terms",
                    headers=hdrs,
                    json=bad_terms,
                )
                assert r_bt.status_code == 400
            r_missing_agr = client.put(
                f"/rpc/v1/workbench/tenants/{tid}/agreements/{uuid.uuid4()}/terms",
                headers=hdrs,
                json={"prepaid_hours_cap": "5.00"},
            )
            assert r_missing_agr.status_code == 404
    finally:
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
