"""v0.2.0 API, Screen B SSR/CSRF/XSS, /rpc/v1/context/retrieve, EGM & archive ingestion tests."""

from __future__ import annotations

import asyncio
import hashlib
import json
import zipfile
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest

from graphlode.adapters.archive_bundle import ArchiveBundleAdapter
from graphlode.adapters.ingestion import IngestionCoordinator
from graphlode.adapters.models import (
    CanonicalContractClause,
)
from graphlode.db.errors import (
    ConstraintDetail,
    EntitlementMismatchError,
    SopPolicyViolationError,
    WaiverExpiredError,
)
from graphlode.runtime.egm_loop import EgmRuntimeEngine
from graphlode.sandbox.api import create_sandbox_app
from graphlode.sandbox.engine import ConnectionCheckoutPool, SandboxEngine
from graphlode.sandbox.trajectory import TrajectorySink
from graphlode.workbench.models import (
    AgreementTermsUpdateRequest,
    SopPredicateUpsertRequest,
    validate_sop_condition_ast_py,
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
from tests.workbench.test_workbench_api_ui_security_and_e2e import (
    EXPECTED_WB_CSP,
    _StrictDomSecurityAuditor,
)


def _sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_v0_2_0_onboarding_sop_predicates_agreement_terms_ssr_and_context_retrieve(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    """Verify SOP predicates, agreement terms PUT, Screen B SSR/XSS/CSRF, and context/retrieve."""
    tid = f"t_wb_v020_{uuid4().hex[:6]}"
    tid_other = f"t_wb_oth_{uuid4().hex[:6]}"
    eng_id = f"eng_wb20_{uuid4().hex[:6]}"
    token = "v020-workbench-secret-token"

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(
            ccur,
            engineer_id=eng_id,
            loaded_hourly_cost="95.00",
            skill_tags=["network", "engagement:salaried"],
        )

    with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
        with conn.cursor() as cur:
            seed_tenant(cur, tenant_id=tid, timezone_iana="UTC")
            agr_id = seed_agreement(
                cur,
                tenant_id=tid,
                external_agreement_ref="agr-wb-1",
                archetype="PREPAID_BLOCK",
                prepaid_hours_cap="10.00",
                ruleset_status="SDM_SIGNED_OFF",
            )
            agr_other = seed_agreement(
                cur,
                tenant_id=tid,
                external_agreement_ref="agr-wb-2",
                archetype="AYCE",
                ruleset_status="SDM_SIGNED_OFF",
            )
            cl_id = seed_domain_entity(
                cur,
                tenant_id=tid,
                entity_type="contract_clause",
                external_entity_ref="cl-wb-var",
                canonical_payload={
                    "external_agreement_ref": "agr-wb-1",
                    "clause_role": "BILLABLE_VARIATION",
                    "sanitized_text": "Out-of-scope project migrations billed at scheduled rate.",
                },
            )
            ev_id = seed_work_event(
                cur,
                tenant_id=tid,
                agreement_id=agr_id,
                external_event_ref="tkt-wb-01",
                service_timestamp="2026-06-15T10:00:00Z",
                custom_fields={"work_scope": "in_scope_routine"},
            )
            seed_tenant(cur, tenant_id=tid_other, timezone_iana="UTC")
        conn.commit()

    app = create_sandbox_app(
        app_dsn=db_endpoints.app_dsn,
        control_dsn=db_endpoints.control_dsn,
        runtime_dir=tmp_path,
        internal_rpc_token=token,
    )

    auth_headers = {
        "X-Graphlode-Internal-Token": token,
        "X-Graphlode-Request": "1",
    }

    async def _run() -> None:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver"
            ) as client:
                # 1. Fail-closed auth checks (401 without token)
                r_no_auth = await client.get(f"/rpc/v1/onboarding/sop_predicates?tenant_id={tid}")
                assert r_no_auth.status_code == 401
                r_ctx_no_auth = await client.get(f"/rpc/v1/context/retrieve?tenant_id={tid}")
                assert r_ctx_no_auth.status_code == 401

                # 2. Cookie session CSRF check: mutating SOP requires X-Graphlode-Request: 1
                r_login = await client.post(
                    "/rpc/v1/workbench/session",
                    json={"token": token},
                    headers={"X-Graphlode-Request": "1"},
                )
                assert r_login.status_code == 200
                r_csrf_fail = await client.post(
                    "/rpc/v1/onboarding/sop_predicates",
                    json={
                        "tenant_id": tid,
                        "sop_rule_code": "SOP_CSRF_BLOCK",
                        "source_doc_sha256": _sha256_hex("csrf"),
                        "applies_to_buckets": ["VARIATION_DRAFT_OR_APPROVED"],
                        "condition_ast": {
                            "op": "field_eq",
                            "source": "custom_fields",
                            "key": "work_scope",
                            "value": "in_scope_routine",
                        },
                        "effect": "FORBID_BUCKET",
                        "remediation_hint": "Blocked without CSRF header.",
                    },
                )
                assert r_csrf_fail.status_code == 403

                # 3. Upsert DRAFT SOP predicate (with hostile XSS hint to verify SSR escaping)
                xss_hint = 'Routine scope <script>alert("xss")</script> book COVERED_AYCE_DELIVERY.'
                r_upsert = await client.post(
                    "/rpc/v1/onboarding/sop_predicates",
                    headers=auth_headers,
                    json={
                        "tenant_id": tid,
                        "sop_rule_code": "SOP_ROUTINE_BLOCK",
                        "source_doc_sha256": _sha256_hex("sop-doc-v1"),
                        "applies_to_buckets": ["VARIATION_DRAFT_OR_APPROVED"],
                        "condition_ast": {
                            "op": "field_eq",
                            "source": "custom_fields",
                            "key": "work_scope",
                            "value": "in_scope_routine",
                        },
                        "effect": "FORBID_BUCKET",
                        "effect_params": {},
                        "remediation_hint": xss_hint,
                    },
                )
                assert r_upsert.status_code == 200, r_upsert.text
                p_data = r_upsert.json()
                pred_id = p_data["predicate"]["predicate_id"]
                assert p_data["predicate"]["status"] == "DRAFT"

                # Upsert a second agreement-scoped predicate on agr_other to verify scoping
                r_upsert_oth = await client.post(
                    "/rpc/v1/onboarding/sop_predicates",
                    headers=auth_headers,
                    json={
                        "tenant_id": tid,
                        "agreement_id": str(agr_other),
                        "sop_rule_code": "SOP_OTHER_AGR_ONLY",
                        "source_doc_sha256": _sha256_hex("sop-other"),
                        "applies_to_buckets": ["VARIATION_DRAFT_OR_APPROVED"],
                        "condition_ast": {
                            "op": "field_truthy",
                            "source": "custom_fields",
                            "key": "hold",
                        },
                        "effect": "FORBID_BUCKET",
                        "remediation_hint": "Only for agr_other.",
                    },
                )
                assert r_upsert_oth.status_code == 200
                pred_other_id = r_upsert_oth.json()["predicate"]["predicate_id"]

                # Upsert a hostile/unknown AST operator -> fail closed 400/422!
                r_bad_ast = await client.post(
                    "/rpc/v1/onboarding/sop_predicates",
                    headers=auth_headers,
                    json={
                        "tenant_id": tid,
                        "sop_rule_code": "SOP_HOSTILE_OP",
                        "source_doc_sha256": _sha256_hex("bad"),
                        "applies_to_buckets": ["VARIATION_DRAFT_OR_APPROVED"],
                        "condition_ast": {"op": "raw_sql", "sql": "SELECT 1"},
                        "effect": "FORBID_BUCKET",
                        "remediation_hint": "Should never persist.",
                    },
                )
                assert r_bad_ast.status_code in (400, 422)

                # 4. While DRAFT, /rpc/v1/context/retrieve MUST NOT expose SOP_ROUTINE_BLOCK
                r_ctx_draft = await client.post(
                    "/rpc/v1/context/retrieve",
                    headers=auth_headers,
                    json={"tenant_id": tid, "event_id": str(ev_id), "agreement_id": str(agr_id)},
                )
                assert r_ctx_draft.status_code == 200, r_ctx_draft.text
                assert r_ctx_draft.json()["sop_predicates"] == []

                # 5. Approve BOTH predicates via /rpc/v1/onboarding/sop_predicates/{id}/approve
                r_app1 = await client.post(
                    f"/rpc/v1/onboarding/sop_predicates/{pred_id}/approve",
                    headers=auth_headers,
                    json={
                        "tenant_id": tid,
                        "actor": "sdm_alice",
                        "notes": "Verified against SOP v1",
                    },
                )
                assert r_app1.status_code == 200, r_app1.text
                assert r_app1.json()["predicate"]["status"] == "SDM_SIGNED_OFF"
                assert r_app1.json()["predicate"]["signed_off_by"] == "sdm_alice"
                assert r_app1.json()["audit_entity_uid"] is not None

                r_app2 = await client.post(
                    f"/rpc/v1/onboarding/sop_predicates/{pred_other_id}/approve",
                    headers=auth_headers,
                    json={"tenant_id": tid, "actor": "sdm_alice"},
                )
                assert r_app2.status_code == 200

                # 6. GET /rpc/v1/onboarding/sop_predicates lists approved predicates
                r_list = await client.get(
                    f"/rpc/v1/onboarding/sop_predicates?tenant_id={tid}&status=SDM_SIGNED_OFF",
                    headers=auth_headers,
                )
                assert r_list.status_code == 200
                assert len(r_list.json()["predicates"]) == 2

                # 7. /rpc/v1/context/retrieve returns tenant-wide + agr_id active predicates
                #    (excluding SOP_OTHER_AGR_ONLY!) matching SQL GL010 100%!
                r_ctx_post = await client.post(
                    "/rpc/v1/context/retrieve",
                    headers=auth_headers,
                    json={"tenant_id": tid, "event_id": str(ev_id), "agreement_id": str(agr_id)},
                )
                assert r_ctx_post.status_code == 200
                ctx_body = r_ctx_post.json()
                codes_post = [p["sop_rule_code"] for p in ctx_body["sop_predicates"]]
                assert codes_post == ["SOP_ROUTINE_BLOCK"]
                assert ctx_body["work_event"]["custom_fields"]["work_scope"] == "in_scope_routine"

                r_ctx_get = await client.get(
                    f"/rpc/v1/context/retrieve?tenant_id={tid}&agreement_id={agr_id}&event_id={ev_id}",
                    headers=auth_headers,
                )
                assert r_ctx_get.status_code == 200
                assert [p["sop_rule_code"] for p in r_ctx_get.json()["sop_predicates"]] == [
                    "SOP_ROUTINE_BLOCK"
                ]

                # Verify SQL GL010 dry-run fires the exact same predicate!
                r_dry = await client.post(
                    "/rpc/v1/sandbox/dry_run",
                    headers=auth_headers,
                    json={
                        "tenant_id": tid,
                        "episode_id": "ep-parity",
                        "attempt_index": 0,
                        "commit": False,
                        "ledger_entries": [
                            {
                                "event_id": str(ev_id),
                                "agreement_id": str(agr_id),
                                "engineer_id": eng_id,
                                "bucket": "ENGINEER_CAPACITY_SOURCE",
                                "realization_class": None,
                                "debit_hours": "0.00",
                                "credit_hours": "1.00",
                                "economic_value": "0.00",
                                "provenance_entity_uid": None,
                            },
                            {
                                "event_id": str(ev_id),
                                "agreement_id": str(agr_id),
                                "engineer_id": eng_id,
                                "bucket": "VARIATION_DRAFT_OR_APPROVED",
                                "realization_class": "INTERCEPTED_SALARIED_HOURS",
                                "debit_hours": "1.00",
                                "credit_hours": "0.00",
                                "provenance_entity_uid": str(cl_id),
                            },
                        ],
                    },
                )
                assert r_dry.status_code == 200
                assert not r_dry.json()["valid"]

                # 8. Update agreement v0.2.0 commercial terms via onboarding terms PUT
                r_terms = await client.put(
                    f"/rpc/v1/onboarding/agreements/{agr_id}/terms",
                    headers=auth_headers,
                    json={
                        "tenant_id": tid,
                        "archetype": "AYCE",
                        "rate_schedule": [
                            {
                                "effective_from": "2026-06-01T00:00:00Z",
                                "effective_to": None,
                                "rate_card_matrix": {"STANDARD": 260.0, "AFTER_HOURS": 390.0},
                                "salaried_hourly_rate": 105.0,
                            }
                        ],
                        "realization_routing": {
                            "engagement:salaried": "INTERCEPTED_SALARIED_HOURS",
                            "engagement:subcontractor": "HARD_EXTERNAL_CASH",
                        },
                        "prepaid_reset_cadence": "AGREEMENT_TERM",
                        "b1_value_covered_delivery": True,
                        "b1_covered_salaried_rate": "112.50",
                    },
                )
                assert r_terms.status_code == 200, r_terms.text
                t_json = r_terms.json()
                assert t_json["b1_value_covered_delivery"] is True
                assert Decimal(str(t_json["b1_covered_salaried_rate"])) == Decimal("112.50")
                assert t_json["prepaid_reset_cadence"] == "AGREEMENT_TERM"
                assert t_json["sign_off_demoted"] is True
                assert t_json["ruleset_status"] == "DRAFT_UNVERIFIED"

                # Re-sign agr_id so dry_run reaches GL010 cleanly!
                r_sign = await client.post(
                    f"/rpc/v1/workbench/tenants/{tid}/agreements/{agr_id}/sign_off",
                    headers=auth_headers,
                    json={"actor": "sdm_alice", "notes": "Signed v0.2.0 terms"},
                )
                assert r_sign.status_code == 200

                r_dry_gl10 = await client.post(
                    "/rpc/v1/sandbox/dry_run",
                    headers=auth_headers,
                    json={
                        "tenant_id": tid,
                        "episode_id": "ep-parity-gl10",
                        "attempt_index": 0,
                        "commit": False,
                        "ledger_entries": [
                            {
                                "event_id": str(ev_id),
                                "agreement_id": str(agr_id),
                                "engineer_id": eng_id,
                                "bucket": "ENGINEER_CAPACITY_SOURCE",
                                "realization_class": None,
                                "debit_hours": "0.00",
                                "credit_hours": "1.00",
                                "economic_value": "0.00",
                                "provenance_entity_uid": None,
                            },
                            {
                                "event_id": str(ev_id),
                                "agreement_id": str(agr_id),
                                "engineer_id": eng_id,
                                "bucket": "VARIATION_DRAFT_OR_APPROVED",
                                "realization_class": "INTERCEPTED_SALARIED_HOURS",
                                "debit_hours": "1.00",
                                "credit_hours": "0.00",
                                "provenance_entity_uid": str(cl_id),
                            },
                        ],
                    },
                )
                assert r_dry_gl10.status_code == 200
                d10 = r_dry_gl10.json()
                assert not d10["valid"]
                assert d10["gl_code"] == "GL010"
                assert d10["detail"]["context"]["sop_rule_code"] == "SOP_ROUTINE_BLOCK"

                # 9. Screen B SSR HTML: verify CSP, zero inline scripts, XSS escaped, v0.2.0 UI
                r_ssr = await client.get(f"/workbench/tenants/{tid}/onboarding")
                assert r_ssr.status_code == 200
                assert r_ssr.headers.get("content-security-policy") == EXPECTED_WB_CSP
                html_body = r_ssr.text
                assert "SOP_ROUTINE_BLOCK" in html_body
                assert "<script>alert" not in html_body
                assert (
                    "&lt;script&gt;alert(&#34;xss&#34;)&lt;/script&gt;" in html_body
                    or "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;" in html_body
                )
                auditor = _StrictDomSecurityAuditor(allow_workbench_script=True)
                auditor.feed(html_body)

                # 10. Revoke SOP_ROUTINE_BLOCK -> removed from context/retrieve; approve fails
                r_rev = await client.post(
                    f"/rpc/v1/onboarding/sop_predicates/{pred_id}/revoke",
                    headers=auth_headers,
                    json={"tenant_id": tid, "actor": "sdm_alice", "reason": "Retired SOP"},
                )
                assert r_rev.status_code == 200
                assert r_rev.json()["predicate"]["status"] == "REVOKED"

                r_ctx_rev = await client.get(
                    f"/rpc/v1/context/retrieve?tenant_id={tid}&agreement_id={agr_id}",
                    headers=auth_headers,
                )
                assert r_ctx_rev.status_code == 200
                assert r_ctx_rev.json()["sop_predicates"] == []

                r_reapp = await client.post(
                    f"/rpc/v1/onboarding/sop_predicates/{pred_id}/approve",
                    headers=auth_headers,
                    json={"tenant_id": tid, "actor": "sdm_alice"},
                )
                assert r_reapp.status_code == 400

                # Cross-tenant mismatch on workbench path rejected!
                r_xt = await client.post(
                    f"/rpc/v1/workbench/tenants/{tid_other}/sop_predicates",
                    headers=auth_headers,
                    json={
                        "tenant_id": tid,
                        "sop_rule_code": "SOP_XT",
                        "source_doc_sha256": _sha256_hex("xt"),
                        "applies_to_buckets": ["VARIATION_DRAFT_OR_APPROVED"],
                        "condition_ast": {
                            "op": "field_truthy",
                            "source": "custom_fields",
                            "key": "x",
                        },
                        "effect": "FORBID_BUCKET",
                        "remediation_hint": "Should fail.",
                    },
                )
                assert r_xt.status_code == 400

    asyncio.run(_run())


def test_v0_2_0_archive_ingestion_and_egm_step_a_snapshot_grounding(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    """ArchiveBundleAdapter + IngestionCoordinator persist v0.2.0 fields; EGM loads Step A."""
    tid = f"t_ing_v020_{uuid4().hex[:6]}"
    eng_id = f"eng_ing20_{uuid4().hex[:6]}"

    # Build synthetic offline archive ZIP with v0.2.0 agreement terms, custom_fields & shift spans
    stage_dir = tmp_path / tid
    stage_dir.mkdir(parents=True, exist_ok=True)
    zip_path = stage_dir / "pov_v020.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr(
            "manifest.json",
            json.dumps({"schema_version": "1.0", "scrubbed": True, "tenants": [tid]}),
        )
        zf.writestr(
            "studio_mappings.jsonl",
            json.dumps(
                {
                    "tenant_id": tid,
                    "source_model": "helpdesk.ticket",
                    "field_aliases": {"change_approval_ref": "x_studio_change_ref"},
                    "value_maps": {},
                    "defaults": {},
                }
            )
            + "\n",
        )
        zf.writestr(
            "employees.jsonl",
            json.dumps(
                {
                    "engineer_id": eng_id,
                    "external_engineer_ref": "emp:99",
                    "held_clearances": [],
                    "skill_tags": ["network", "engagement:salaried"],
                    "shift_minutes_free": 480,
                    "loaded_hourly_cost": "98.00",
                }
            )
            + "\n",
        )
        zf.writestr(
            "partners.jsonl",
            json.dumps(
                {
                    "id": 99,
                    "commercial_partner_id": 99,
                    "tenant_id": tid,
                    "external_tenant_ref": "partner:99",
                    "is_company": True,
                    "currency_code": "AUD",
                    "work_calendar_code": "ANZ_MON_FRI",
                    "timezone_iana": "UTC",
                }
            )
            + "\n",
        )
        zf.writestr(
            "agreements.jsonl",
            json.dumps(
                {
                    "tenant_id": tid,
                    "external_agreement_ref": "SO-V020-1",
                    "archetype": "PREPAID_BLOCK",
                    "valid_from": "2026-01-01T00:00:00Z",
                    "valid_to": "2027-01-01T00:00:00Z",
                    "monthly_mrr": "5000.00",
                    "target_ehr_floor": "165.00",
                    "prepaid_hours_cap": "12.00",
                    "prepaid_reset_cadence": "MONTHLY",
                    "b1_value_covered_delivery": True,
                    "b1_covered_salaried_rate": "108.00",
                    "rate_card_matrix": {"STANDARD": "200.00", "AFTER_HOURS": "300.00"},
                    "rate_schedule": [
                        {
                            "effective_from": "2026-06-01T00:00:00Z",
                            "effective_to": None,
                            "rate_card_matrix": {"STANDARD": 240.0, "AFTER_HOURS": 360.0},
                            "salaried_hourly_rate": 108.0,
                        }
                    ],
                    "realization_routing": {
                        "engagement:salaried": "INTERCEPTED_SALARIED_HOURS",
                        "engagement:subcontractor": "HARD_EXTERNAL_CASH",
                    },
                }
            )
            + "\n",
        )
        zf.writestr(
            "work_events.jsonl",
            json.dumps(
                {
                    "tenant_id": tid,
                    "external_event_ref": "TKT-V020-1",
                    "external_agreement_ref": "SO-V020-1",
                    "external_source_model": "helpdesk.ticket",
                    "priority_level": "P2",
                    "service_timestamp": "2026-06-15T10:00:00Z",
                    "shift_start_ts": "2026-06-15T10:00:00Z",
                    "shift_end_ts": "2026-06-15T12:00:00Z",
                    "custom_fields": {"work_scope": "in_scope_routine"},
                    "x_studio_change_ref": "CHG-42",
                }
            )
            + "\n",
        )
        zf.writestr(
            "timesheets.jsonl",
            json.dumps(
                {
                    "tenant_id": tid,
                    "id": "ts-v020-1",
                    "external_event_ref": "TKT-V020-1",
                    "external_source_model": "helpdesk.ticket",
                    "employee_id": "emp:99",
                    "hours": "2.00",
                    "service_timestamp": "2026-06-15T10:00:00Z",
                }
            )
            + "\n",
        )

    adapter = ArchiveBundleAdapter()
    bundle = adapter.load_bundle(
        zip_path,
        staging_root=tmp_path,
        expected_tenant_id=tid,
    )
    # Attach a clause with explicit clause_role to test clause_role persistence
    bundle = bundle.model_copy(
        update={
            "clauses": [
                CanonicalContractClause(
                    tenant_id=tid,
                    external_system="archive_bundle",
                    external_clause_ref="clause-billable-1",
                    external_agreement_ref="SO-V020-1",
                    clause_code="4.2",
                    clause_category="scope_exclusion",
                    clause_role="BILLABLE_VARIATION",
                    language="en",
                    sanitized_text="Emergency migrations billed at scheduled rate.",
                    valid_from=datetime(2026, 1, 1, tzinfo=UTC),
                    valid_to=datetime(2027, 1, 1, tzinfo=UTC),
                )
            ]
        }
    )
    assert len(bundle.agreements) == 1
    assert bundle.agreements[0].b1_value_covered_delivery is True
    assert bundle.agreements[0].b1_covered_salaried_rate == Decimal("108.00")
    assert len(bundle.agreements[0].rate_schedule) == 1
    assert (
        bundle.agreements[0].realization_routing["engagement:salaried"]
        == "INTERCEPTED_SALARIED_HOURS"
    )
    assert bundle.clauses[0].clause_role == "BILLABLE_VARIATION"
    assert bundle.work_events[0].custom_fields["work_scope"] == "in_scope_routine"
    assert bundle.work_events[0].custom_fields["change_approval_ref"] == "CHG-42"
    assert bundle.work_events[0].shift_start_ts is not None
    assert bundle.work_events[0].shift_end_ts is not None

    pool = ConnectionCheckoutPool(dsn=db_endpoints.app_dsn, min_size=1, max_size=4)
    try:
        coord = IngestionCoordinator(
            pool,
            control_dsn=db_endpoints.control_dsn,
        )
        coord.ingest_bundle(bundle)

        # Verify persisted DB rows, approve a SOP predicate, then check EGM Step A snapshot
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
            with conn.cursor() as cur:
                set_tenant(cur, tid)
                cur.execute(
                    """
                    SELECT agreement_id, rate_schedule, realization_routing,
                           prepaid_reset_cadence, b1_value_covered_delivery,
                           b1_covered_salaried_rate
                      FROM graphlode.agreements
                     WHERE tenant_id = %s;
                    """,
                    (tid,),
                )
                arow = cur.fetchone()
                assert arow is not None
                assert arow[0] is not None
                assert len(arow[1]) == 1
                assert arow[2]["engagement:salaried"] == "INTERCEPTED_SALARIED_HOURS"
                assert arow[3] == "MONTHLY"
                assert arow[4] is True
                assert Decimal(str(arow[5])) == Decimal("108.00")

                cur.execute(
                    """
                    SELECT clause_role
                      FROM graphlode.domain_entities
                     WHERE tenant_id = %s AND entity_type = 'contract_clause';
                    """,
                    (tid,),
                )
                assert cur.fetchone() == ("BILLABLE_VARIATION",)

                cur.execute(
                    """
                    SELECT event_id, custom_fields, shift_start_ts, shift_end_ts
                      FROM graphlode.work_events
                     WHERE tenant_id = %s;
                    """,
                    (tid,),
                )
                erow = cur.fetchone()
                assert erow is not None
                ev_id = erow[0] if isinstance(erow[0], UUID) else UUID(str(erow[0]))
                assert erow[1]["work_scope"] == "in_scope_routine"
                assert erow[1]["change_approval_ref"] == "CHG-42"
                assert erow[2] is not None and erow[3] is not None

                # Insert DRAFT SOP predicate then promote to SDM_SIGNED_OFF (C-B16 lifecycle law)
                cur.execute(
                    """
                    INSERT INTO graphlode.tenant_sop_predicates (
                        tenant_id, agreement_id, sop_rule_code, status,
                        source_doc_sha256, applies_to_buckets,
                        condition_ast, effect, effect_params, remediation_hint
                    ) VALUES (
                        %s, NULL, 'SOP_EGM_GROUND', 'DRAFT',
                        %s, ARRAY['VARIATION_DRAFT_OR_APPROVED'],
                        '{"op":"field_eq","source":"custom_fields","key":"work_scope","value":"in_scope_routine"}'::jsonb,
                        'FORBID_BUCKET', '{}'::jsonb, 'Book covered delivery.'
                    )
                    RETURNING predicate_id;
                    """,
                    (tid, _sha256_hex("egm-sop")),
                )
                pred_row = cur.fetchone()
                assert pred_row is not None
                cur.execute(
                    """
                    UPDATE graphlode.tenant_sop_predicates
                       SET status = 'SDM_SIGNED_OFF',
                           signed_doc_sha256 = source_doc_sha256,
                           signed_off_by = 'sdm@msp.example',
                           signed_off_at = now()
                     WHERE tenant_id = %s AND predicate_id = %s;
                    """,
                    (tid, pred_row[0]),
                )
            conn.commit()

        egm = EgmRuntimeEngine(
            pool,
            sandbox_engine=SandboxEngine(pool),
            trajectory_sink=TrajectorySink(runtime_dir=tmp_path),
        )
        status_kind, _, snap, _ = egm._load_step_a_snapshot(
            tid,
            ev_id,
            defer_settlement=False,
        )
        assert status_kind == "READY"
        assert snap is not None
        assert snap.custom_fields["work_scope"] == "in_scope_routine"
        assert snap.b1_value_covered_delivery is True
        assert snap.prepaid_reset_cadence == "MONTHLY"
        assert len(snap.rate_schedule) == 1
        assert snap.realization_routing["engagement:salaried"] == "INTERCEPTED_SALARIED_HOURS"
        assert [p["sop_rule_code"] for p in snap.sop_predicates] == ["SOP_EGM_GROUND"]
        assert snap.clauses[0].payload.get("clause_role") == "BILLABLE_VARIATION"
    finally:
        pool.close()
        with (
            psycopg.connect(db_endpoints.control_dsn, autocommit=True) as conn,
            conn.cursor() as cur,
        ):
            cur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))


def test_v0_2_0_validation_errors_workbench_sop_routes_and_context_edges(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    """Exercise Pydantic validators, DB error explain(), workbench SOP routes, and context edges."""
    # 1. Pure unit coverage of validate_sop_condition_ast_py edge cases
    assert (
        validate_sop_condition_ast_py(
            {"op": "not", "args": [{"op": "field_eq", "key": "a", "value": "1"}]}
        )
        == 2
    )
    assert (
        validate_sop_condition_ast_py(
            {
                "op": "within_maintenance_window_hours",
                "window_hours": 4,
                "key": "mw",
                "direction": "around",
            }
        )
        == 1
    )
    assert validate_sop_condition_ast_py({"op": "within_maintenance_window_hours", "value": 2}) == 1
    assert (
        validate_sop_condition_ast_py({"op": "engineer_has_tag", "value": "engagement:salaried"})
        == 1
    )

    bad_ast_cases: list[Any] = [
        "not-a-dict",
        {"op": "and", "args": []},
        {"op": "not", "args": []},
        {"op": "field_eq", "source": "custom_fields", "key": "k"},
        {"op": "field_eq", "source": "custom_fields", "key": "k", "value": {"nested": 1}},
        {"op": "field_in", "source": "custom_fields", "key": "k", "values": [{"nested": 1}]},
        {"op": "num_gt", "source": "custom_fields", "key": "k", "value": True},
        {"op": "within_maintenance_window_hours", "hours": True},
        {"op": "within_maintenance_window_hours", "hours": 4, "key": "bad key!"},
    ]
    for bad in bad_ast_cases:
        with pytest.raises(ValueError):
            validate_sop_condition_ast_py(bad)

    # 2. SopPredicateUpsertRequest validators (dedup, empty hint, all effect_params errors)
    doc_sha = _sha256_hex("unit-sop")
    ok_req = SopPredicateUpsertRequest(
        sop_rule_code="SOP_UNIT_1",
        source_doc_sha256=doc_sha,
        applies_to_buckets=["VARIATION_DRAFT_OR_APPROVED", "VARIATION_DRAFT_OR_APPROVED"],
        condition_ast={"op": "field_truthy", "key": "hold"},
        effect="CAP_DEBIT_HOURS",
        effect_params={"max_hours": "2.50"},
        remediation_hint="  Cap hours  ",
    )
    assert ok_req.applies_to_buckets == ["VARIATION_DRAFT_OR_APPROVED"]
    assert ok_req.remediation_hint == "Cap hours"

    bad_sop_cases: list[dict[str, Any]] = [
        {"remediation_hint": "   "},
        {"effect": "REQUIRE_BUCKET", "effect_params": {"required_bucket": "INVALID"}},
        {
            "effect": "REQUIRE_REALIZATION_CLASS",
            "effect_params": {"required_realization_class": "INVALID"},
        },
        {"effect": "CAP_DEBIT_HOURS", "effect_params": {"max_debit_hours": True}},
        {"effect": "CAP_DEBIT_HOURS", "effect_params": {"max_debit_hours": "-5"}},
    ]
    for bad_kwargs in bad_sop_cases:
        payload: dict[str, Any] = {
            "sop_rule_code": "SOP_BAD_REQ",
            "source_doc_sha256": doc_sha,
            "applies_to_buckets": ["VARIATION_DRAFT_OR_APPROVED"],
            "condition_ast": {"op": "field_truthy", "key": "hold"},
            "effect": "FORBID_BUCKET",
            "effect_params": {},
            "remediation_hint": "Hint",
            **bad_kwargs,
        }
        with pytest.raises(ValueError):
            SopPredicateUpsertRequest.model_validate(payload)

    # 3. AgreementTermsUpdateRequest v0.2.0 validators
    assert AgreementTermsUpdateRequest(
        rate_schedule=[
            {
                "effective_from": "2026-01-01T00:00:00Z",
                "effective_to": "2026-06-01T00:00:00Z",
                "rate_card_matrix": {"STANDARD": 200.0},
                "rate": 200.0,
                "salaried_hourly_rate": 95.0,
            }
        ],
        realization_routing={"engagement:salaried": "INTERCEPTED_SALARIED_HOURS"},
        b1_covered_salaried_rate=Decimal("100.00"),
    ).b1_covered_salaried_rate == Decimal("100.00")
    for bad_terms in [
        {"rate_schedule": [{} for _ in range(65)]},
        {"rate_schedule": ["not-dict"]},
        {"rate_schedule": [{"effective_from": "not-iso"}]},
        {"rate_schedule": [{"effective_from": "2026-01-01T00:00:00"}]},
        {"rate_schedule": [{"effective_to": "not-iso"}]},
        {"rate_schedule": [{"effective_to": "2026-01-01T00:00:00"}]},
        {
            "rate_schedule": [
                {
                    "effective_from": "2026-06-01T00:00:00Z",
                    "effective_to": "2026-01-01T00:00:00Z",
                }
            ]
        },
        {"rate_schedule": [{"rate_card_matrix": {}}]},
        {"rate_schedule": [{"rate_card_matrix": {"BOGUS": 100}}]},
        {"rate_schedule": [{"rate_card_matrix": {"STANDARD": 0}}]},
        {"rate_schedule": [{"rate": 0}]},
        {"realization_routing": {f"tag{i}": "ANY" for i in range(33)}},
        {"realization_routing": {"bad tag!": "ANY"}},
        {"realization_routing": {"engagement:salaried": "BOGUS"}},
    ]:
        with pytest.raises(ValueError):
            AgreementTermsUpdateRequest.model_validate(bad_terms)

    # 4. DB Error explain() branches for GL004 / GL005 / GL010
    assert (
        "waiver"
        in WaiverExpiredError(
            ConstraintDetail(
                code="GL004",
                error="ActiveWaiverSupersedesBilling",
                context={"reason": "active_waiver_supersedes_billing", "waiver_entity_uid": "u1"},
            )
        )
        .explain()["summary"]
        .lower()
    )
    for gl5_reason in (
        "engagement_realization_mismatch",
        "clause_role_mismatch",
        "prepaid_pool_not_exhausted",
        "covered_delivery_salaried_opt_in_required",
    ):
        expl = EntitlementMismatchError(
            ConstraintDetail(
                code="GL005", error="EntitlementMismatchError", context={"reason": gl5_reason}
            )
        ).explain()
        assert expl["summary"] and expl["remediation"]
    assert (
        SopPolicyViolationError(
            ConstraintDetail(code="GL010", error="SopPolicyViolationError", context={})
        ).explain()["remediation"]
        != ""
    )
    assert (
        "SOP_X"
        in SopPolicyViolationError(
            ConstraintDetail(
                code="GL010",
                error="SopPolicyViolationError",
                context={
                    "sop_rule_code": "SOP_X",
                    "effect": "FORBID_BUCKET",
                    "remediation_hint": "Fix it",
                },
            )
        ).explain()["summary"]
    )

    # 5. Live workbench SOP routes (/rpc/v1/workbench/tenants/{tid}/sop_predicates*),
    #    update-demotion, idempotent approve/revoke, 404s, clear_b1_covered_salaried_rate,
    #    and /rpc/v1/context/retrieve waivers + error paths!
    tid = f"t_wb_cov_{uuid4().hex[:6]}"
    token = "v020-cov-secret"
    with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
        with conn.cursor() as cur:
            seed_tenant(cur, tenant_id=tid, timezone_iana="UTC")
            agr_id = seed_agreement(
                cur,
                tenant_id=tid,
                external_agreement_ref="agr-cov-1",
                b1_value_covered_delivery=True,
                b1_covered_salaried_rate="105.00",
            )
            ev_id = seed_work_event(
                cur,
                tenant_id=tid,
                agreement_id=agr_id,
                external_event_ref="tkt-cov-1",
                service_timestamp="2026-06-15T10:00:00Z",
            )
            seed_domain_entity(
                cur,
                tenant_id=tid,
                entity_type="waiver",
                external_entity_ref="wav-cov-1",
                canonical_payload={
                    "event_id": str(ev_id),
                    "external_agreement_ref": "agr-cov-1",
                    "author_is_internal_staff": True,
                    "sanitized_text": "Internal goodwill waiver granted.",
                },
            )
        conn.commit()

    app = create_sandbox_app(
        app_dsn=db_endpoints.app_dsn,
        control_dsn=db_endpoints.control_dsn,
        runtime_dir=tmp_path,
        internal_rpc_token=token,
    )
    hdrs = {"X-Graphlode-Internal-Token": token, "X-Graphlode-Request": "1"}

    async def _run_cov() -> None:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as cli:
                # Missing / mismatched tenant_id & bad status filter on onboarding routes
                assert (
                    await cli.get("/rpc/v1/onboarding/sop_predicates", headers=hdrs)
                ).status_code == 400
                assert (
                    await cli.get(
                        f"/rpc/v1/onboarding/sop_predicates?tenant_id={tid}&status=BAD",
                        headers=hdrs,
                    )
                ).status_code == 400
                assert (
                    await cli.post(
                        f"/rpc/v1/onboarding/sop_predicates?tenant_id={tid}",
                        headers=hdrs,
                        json={"tenant_id": "other_tid"},
                    )
                ).status_code == 400

                # Create, approve, re-approve, update-demote, revoke, re-revoke
                # via /rpc/v1/workbench/tenants/{tid}/sop_predicates*
                r_c = await cli.post(
                    f"/rpc/v1/workbench/tenants/{tid}/sop_predicates",
                    headers=hdrs,
                    json={
                        "sop_rule_code": "SOP_WB_LIFE",
                        "source_doc_sha256": doc_sha,
                        "applies_to_buckets": ["VARIATION_DRAFT_OR_APPROVED"],
                        "condition_ast": {"op": "field_truthy", "key": "hold"},
                        "effect": "FORBID_BUCKET",
                        "remediation_hint": "Hold active.",
                    },
                )
                assert r_c.status_code == 200
                pid = r_c.json()["predicate"]["predicate_id"]

                r_g = await cli.get(
                    f"/rpc/v1/workbench/tenants/{tid}/sop_predicates?agreement_id={agr_id}",
                    headers=hdrs,
                )
                assert r_g.status_code == 200

                r_a1 = await cli.post(
                    f"/rpc/v1/workbench/tenants/{tid}/sop_predicates/{pid}/approve",
                    headers=hdrs,
                    json={"actor": "sdm_bob"},
                )
                assert r_a1.status_code == 200 and not r_a1.json()["already_in_target_status"]
                r_a2 = await cli.post(
                    f"/rpc/v1/workbench/tenants/{tid}/sop_predicates/{pid}/approve",
                    headers=hdrs,
                    json={"actor": "sdm_bob"},
                )
                assert r_a2.status_code == 200 and r_a2.json()["already_in_target_status"]

                # Re-upsert same rule with updated source_doc_sha256 -> demoted_to_draft=True!
                r_upd = await cli.post(
                    f"/rpc/v1/workbench/tenants/{tid}/sop_predicates",
                    headers=hdrs,
                    json={
                        "sop_rule_code": "SOP_WB_LIFE",
                        "source_doc_sha256": _sha256_hex("unit-sop-v2"),
                        "applies_to_buckets": ["VARIATION_DRAFT_OR_APPROVED"],
                        "condition_ast": {"op": "field_truthy", "key": "hold"},
                        "effect": "FORBID_BUCKET",
                        "remediation_hint": "Updated hold hint.",
                    },
                )
                assert r_upd.status_code == 200 and r_upd.json()["demoted_to_draft"] is True

                # Revoke + idempotent re-revoke
                r_v1 = await cli.post(
                    f"/rpc/v1/workbench/tenants/{tid}/sop_predicates/{pid}/revoke",
                    headers=hdrs,
                    json={"actor": "sdm_bob", "reason": "obsolete"},
                )
                assert r_v1.status_code == 200 and not r_v1.json()["already_in_target_status"]
                r_v2 = await cli.post(
                    f"/rpc/v1/workbench/tenants/{tid}/sop_predicates/{pid}/revoke",
                    headers=hdrs,
                    json={"actor": "sdm_bob"},
                )
                assert r_v2.status_code == 200 and r_v2.json()["already_in_target_status"]

                # Missing predicate_id -> 404 on approve & revoke
                missing_pid = str(uuid4())
                assert (
                    await cli.post(
                        f"/rpc/v1/workbench/tenants/{tid}/sop_predicates/{missing_pid}/approve",
                        headers=hdrs,
                        json={"actor": "sdm_bob"},
                    )
                ).status_code == 404
                assert (
                    await cli.post(
                        f"/rpc/v1/workbench/tenants/{tid}/sop_predicates/{missing_pid}/revoke",
                        headers=hdrs,
                        json={"actor": "sdm_bob"},
                    )
                ).status_code == 404

                # Clear b1_covered_salaried_rate via terms PUT
                r_clr = await cli.put(
                    f"/rpc/v1/workbench/tenants/{tid}/agreements/{agr_id}/terms",
                    headers=hdrs,
                    json={"clear_b1_covered_salaried_rate": True},
                )
                assert r_clr.status_code == 200
                assert r_clr.json()["b1_covered_salaried_rate"] is None

                # /rpc/v1/context/retrieve waiver inclusion + 404/400 error branches
                r_ctx_w = await cli.post(
                    "/rpc/v1/context/retrieve",
                    headers=hdrs,
                    json={"tenant_id": tid, "event_id": str(ev_id)},
                )
                assert r_ctx_w.status_code == 200
                assert len(r_ctx_w.json()["waivers"]) == 1

                # M-1: Malformed rate_schedule numbers/booleans return 400/422, NEVER 500
                for bad_sched in (
                    [{"rate": "not_a_number"}],
                    [{"rate": True}],
                    [{"rate_card_matrix": {"STANDARD": "bad_dec"}}],
                    [{"rate_card_matrix": {"STANDARD": False}}],
                ):
                    r_bad_rs = await cli.put(
                        f"/rpc/v1/workbench/tenants/{tid}/agreements/{agr_id}/terms",
                        headers=hdrs,
                        json={"rate_schedule": bad_sched},
                    )
                    assert r_bad_rs.status_code in (400, 422), r_bad_rs.text

                # M-2: Python & SQL AST parity on bogus source keys, empty tag/direction/bucket
                for bad_ast in (
                    {"op": "field_eq", "source": "work_event", "key": "bogus_col", "value": "x"},
                    {"op": "field_eq", "source": "agreement", "key": "nonexistent", "value": "x"},
                    {"op": "engineer_has_tag", "tag": "", "value": "engagement:salaried"},
                    {"op": "within_maintenance_window_hours", "hours": 4, "direction": ""},
                ):
                    with pytest.raises(ValueError):
                        validate_sop_condition_ast_py(bad_ast)
                    r_bad_sop = await cli.post(
                        f"/rpc/v1/workbench/tenants/{tid}/sop_predicates",
                        headers=hdrs,
                        json={
                            "sop_rule_code": "SOP_M2_BAD",
                            "source_doc_sha256": doc_sha,
                            "applies_to_buckets": ["VARIATION_DRAFT_OR_APPROVED"],
                            "condition_ast": bad_ast,
                            "effect": "FORBID_BUCKET",
                            "remediation_hint": "Bad AST.",
                        },
                    )
                    assert r_bad_sop.status_code in (400, 422), r_bad_sop.text

                # L-3: Updating ONLY remediation_hint on an approved SOP predicate demotes to DRAFT
                r_l3_c = await cli.post(
                    f"/rpc/v1/workbench/tenants/{tid}/sop_predicates",
                    headers=hdrs,
                    json={
                        "sop_rule_code": "SOP_L3_HINT",
                        "source_doc_sha256": doc_sha,
                        "applies_to_buckets": ["VARIATION_DRAFT_OR_APPROVED"],
                        "condition_ast": {"op": "field_truthy", "key": "l3_flag"},
                        "effect": "FORBID_BUCKET",
                        "remediation_hint": "Initial hint.",
                    },
                )
                assert r_l3_c.status_code == 200
                l3_pid = r_l3_c.json()["predicate"]["predicate_id"]
                assert (
                    await cli.post(
                        f"/rpc/v1/workbench/tenants/{tid}/sop_predicates/{l3_pid}/approve",
                        headers=hdrs,
                        json={"actor": "sdm_bob"},
                    )
                ).status_code == 200
                r_l3_u = await cli.post(
                    f"/rpc/v1/workbench/tenants/{tid}/sop_predicates",
                    headers=hdrs,
                    json={
                        "sop_rule_code": "SOP_L3_HINT",
                        "source_doc_sha256": doc_sha,
                        "applies_to_buckets": ["VARIATION_DRAFT_OR_APPROVED"],
                        "condition_ast": {"op": "field_truthy", "key": "l3_flag"},
                        "effect": "FORBID_BUCKET",
                        "remediation_hint": "Changed hint triggers demotion.",
                    },
                )
                assert r_l3_u.status_code == 200
                assert r_l3_u.json()["demoted_to_draft"] is True
                assert r_l3_u.json()["predicate"]["status"] == "DRAFT"

                assert (
                    await cli.post(
                        "/rpc/v1/context/retrieve",
                        headers=hdrs,
                        json={"tenant_id": "nonexistent_tid_xyz"},
                    )
                ).status_code == 404
                assert (
                    await cli.post(
                        "/rpc/v1/context/retrieve",
                        headers=hdrs,
                        json={"tenant_id": tid, "event_id": str(uuid4())},
                    )
                ).status_code == 404
                assert (
                    await cli.get(
                        "/rpc/v1/context/retrieve?tenant_id=../bad",
                        headers=hdrs,
                    )
                ).status_code == 400

    asyncio.run(_run_cov())
