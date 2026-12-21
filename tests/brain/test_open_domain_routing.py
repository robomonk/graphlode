"""Task 3 TDD tests: Whole-Company Open-Domain Process Discovery & HMAC `/route` Tokens."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st
from psycopg_pool import ConnectionPool

from graphlode.brain.api import create_brain_router
from graphlode.brain.gateway import (
    VerifiedRouteTokenClaims,
    issue_route_token,
    verify_route_token,
)
from graphlode.brain.miner import (
    cap_candidate_process_maps,
    mine_and_backtest_company_brain,
)
from graphlode.brain.models import (
    BrainEdgeIn,
    BrainEvidenceDocIn,
    BrainNodeIn,
    BrainRouteRequest,
    BrainRouteResponse,
    BrainTraceTags,
    CanonicalBrainIngestionBundle,
)
from graphlode.brain.runtime import route_from_process_map
from graphlode.brain.store import (
    list_mined_rules,
    list_process_maps,
    record_process_decision,
    record_rule_decision,
    upsert_brain_bundle,
)
from tests.conftest import DbEndpoints, seed_tenant


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def _seed_manufacturing_company_graph(pool: ConnectionPool[Any], tid: str) -> None:
    """Seed non-CRM manufacturing entities: PurchaseOrder, QualityCapa, EngineeringChangeOrder."""
    nodes: list[BrainNodeIn] = [
        BrainNodeIn(
            node_id="user:proc_lead_1",
            node_type="User",
            external_id="proc_lead_1",
            display_name="Procurement Lead",
            attributes={"role": "PROCUREMENT_LEAD", "department": "procurement"},
            source_system="erp_mfg",
        ),
        BrainNodeIn(
            node_id="user:plant_director_1",
            node_type="User",
            external_id="plant_director_1",
            display_name="Plant Director",
            attributes={"role": "PLANT_DIRECTOR", "department": "operations"},
            source_system="erp_mfg",
        ),
        BrainNodeIn(
            node_id="user:qa_sterility_queue",
            node_type="User",
            external_id="qa_sterility_queue",
            display_name="QA Sterility Queue",
            attributes={"role": "QA_STERILITY", "department": "quality"},
            source_system="erp_mfg",
        ),
        BrainNodeIn(
            node_id="user:qa_mechanical_queue",
            node_type="User",
            external_id="qa_mechanical_queue",
            display_name="QA Mechanical Queue",
            attributes={"role": "QA_MECHANICAL", "department": "quality"},
            source_system="erp_mfg",
        ),
        BrainNodeIn(
            node_id="user:ccb_regulatory_board",
            node_type="User",
            external_id="ccb_regulatory_board",
            display_name="CCB Regulatory Board",
            attributes={"role": "CCB_REGULATORY", "department": "engineering_qa"},
            source_system="erp_mfg",
        ),
        BrainNodeIn(
            node_id="user:eng_team_lead",
            node_type="User",
            external_id="eng_team_lead",
            display_name="Engineering Team Lead",
            attributes={"role": "ENG_TEAM_LEAD", "department": "engineering"},
            source_system="erp_mfg",
        ),
    ]
    edges: list[BrainEdgeIn] = []
    docs: list[BrainEvidenceDocIn] = [
        BrainEvidenceDocIn(
            evidence_id="ev:sop:po_approval",
            source_system="erp_mfg",
            doc_type="PolicyDoc",
            external_id="SOP-PROC-01",
            title="Manufacturing Purchase Approval Matrix",
            body_text="Any purchase >= $25,000 requires Plant Director approval before release.",
            is_internal_only=True,
        ),
    ]

    # 1. PurchaseOrder (>= 8 nodes across 3 distinct lifecycle statuses + APPROVED_BY tiers)
    po_specs = [
        ("PO-101", "Draft", 4200.0, "proc_lead_1", "Draft supplier requisition created"),
        ("PO-102", "Draft", 6800.0, "proc_lead_1", "Draft supplier requisition created"),
        ("PO-103", "Receiving_Inspection", 9100.0, "proc_lead_1", "Inspect incoming lot and COA"),
        ("PO-104", "Receiving_Inspection", 11500.0, "proc_lead_1", "Inspect incoming lot and COA"),
        ("PO-105", "Receiving_Inspection", 14000.0, "proc_lead_1", "Inspect incoming lot and COA"),
        (
            "PO-106",
            "Three_Way_Matched",
            32000.0,
            "plant_director_1",
            "Verify three way match packing slip and vendor invoice",
        ),
        (
            "PO-107",
            "Three_Way_Matched",
            48000.0,
            "plant_director_1",
            "Verify three way match packing slip and vendor invoice",
        ),
        (
            "PO-108",
            "Three_Way_Matched",
            65000.0,
            "plant_director_1",
            "Verify three way match packing slip and vendor invoice",
        ),
    ]
    for po_id, status, amount, approver, task_title in po_specs:
        nid = f"purchase_order:{po_id}"
        nodes.append(
            BrainNodeIn(
                node_id=nid,
                node_type="PurchaseOrder",
                external_id=po_id,
                display_name=f"Purchase Order {po_id}",
                attributes={
                    "status": status,
                    "total_amount": amount,
                    "plant": "PLANT_SYD",
                    "approved_by": approver,
                },
                source_system="erp_mfg",
            )
        )
        edges.append(
            BrainEdgeIn(
                edge_id=f"e:po_app:{po_id}",
                src_node_id=nid,
                dst_node_id=f"user:{approver}",
                edge_type="APPROVED_BY",
                attributes={"approved_amount": amount},
                source_system="erp_mfg",
            )
        )
        docs.append(
            BrainEvidenceDocIn(
                evidence_id=f"ev:task:{po_id}",
                source_system="erp_mfg",
                doc_type="TaskNote",
                external_id=f"TK-{po_id}",
                title=task_title,
                body_text=task_title,
                linked_node_id=nid,
                is_internal_only=True,
            )
        )

    # 2. QualityCapa (>= 8 nodes with qa_status + assigned_to/queue + ASSIGNED_TO edges)
    capa_specs = [
        ("CAPA-201", "Closed", "sterility", "CRITICAL", "qa_sterility_queue"),
        ("CAPA-202", "Closed", "sterility", "CRITICAL", "qa_sterility_queue"),
        ("CAPA-203", "Closed", "sterility", "MAJOR", "qa_sterility_queue"),
        ("CAPA-204", "Root_Cause_Analysis", "sterility", "CRITICAL", "qa_sterility_queue"),
        ("CAPA-205", "Closed", "dimensional", "MINOR", "qa_mechanical_queue"),
        ("CAPA-206", "Closed", "dimensional", "MINOR", "qa_mechanical_queue"),
        ("CAPA-207", "Closed", "dimensional", "MAJOR", "qa_mechanical_queue"),
        ("CAPA-208", "Effectiveness_Check", "dimensional", "MINOR", "qa_mechanical_queue"),
    ]
    for capa_id, qa_status, category, severity, queue_target in capa_specs:
        nid = f"quality_capa:{capa_id}"
        nodes.append(
            BrainNodeIn(
                node_id=nid,
                node_type="QualityCapa",
                external_id=capa_id,
                display_name=f"CAPA {capa_id} ({category})",
                attributes={
                    "qa_status": qa_status,
                    "defect_category": category,
                    "severity": severity,
                    "assigned_to": queue_target,
                    "queue": queue_target,
                },
                source_system="erp_mfg",
            )
        )
        edges.append(
            BrainEdgeIn(
                edge_id=f"e:capa_assign:{capa_id}",
                src_node_id=nid,
                dst_node_id=f"user:{queue_target}",
                edge_type="ASSIGNED_TO",
                source_system="erp_mfg",
            )
        )

    # 3. EngineeringChangeOrder (>= 6 nodes with status + APPROVED_BY edges by risk_class)
    eco_specs = [
        ("ECO-301", "Released", "CLASS_III_REGULATED", 45000.0, "ccb_regulatory_board"),
        ("ECO-302", "Released", "CLASS_III_REGULATED", 52000.0, "ccb_regulatory_board"),
        ("ECO-303", "CCB_Review", "CLASS_III_REGULATED", 38000.0, "ccb_regulatory_board"),
        ("ECO-304", "Released", "CLASS_I_DOCUMENTATION", 1500.0, "eng_team_lead"),
        ("ECO-305", "Released", "CLASS_I_DOCUMENTATION", 2200.0, "eng_team_lead"),
        ("ECO-306", "Draft", "CLASS_I_DOCUMENTATION", 900.0, "eng_team_lead"),
    ]
    for eco_id, status, risk_class, cost_impact, approver in eco_specs:
        nid = f"eco:{eco_id}"
        nodes.append(
            BrainNodeIn(
                node_id=nid,
                node_type="EngineeringChangeOrder",
                external_id=eco_id,
                display_name=f"ECO {eco_id}",
                attributes={
                    "status": status,
                    "risk_class": risk_class,
                    "cost_impact": cost_impact,
                    "required_approver": [approver],
                },
                source_system="erp_mfg",
            )
        )
        if risk_class == "CLASS_III_REGULATED":
            edges.append(
                BrainEdgeIn(
                    edge_id=f"e:eco_rev:{eco_id}",
                    src_node_id=nid,
                    dst_node_id="user:eng_team_lead",
                    edge_type="REVIEWED_BY",
                    source_system="erp_mfg",
                )
            )
        edges.append(
            BrainEdgeIn(
                edge_id=f"e:eco_app:{eco_id}",
                src_node_id=nid,
                dst_node_id=f"user:{approver}",
                edge_type="APPROVED_BY",
                attributes={"risk_class": risk_class},
                source_system="erp_mfg",
            )
        )

    # 4. ProductionBatch (>= 6 nodes with boolean flag + secondary `department` handoff routing)
    for b_idx in range(6):
        is_sterile = b_idx < 3
        nodes.append(
            BrainNodeIn(
                node_id=f"batch:BATCH-{b_idx}",
                node_type="ProductionBatch",
                external_id=f"BATCH-{b_idx}",
                display_name=f"Batch {b_idx}",
                attributes={
                    "phase": "QA_Hold" if not is_sterile else "Released",
                    "lot_sterile_verified": is_sterile,
                    "department": "sterile_fill_ops" if is_sterile else "packaging_ops",
                },
                source_system="erp_mfg",
            )
        )

    # 5. Small < 5-node entity type MUST NOT emit noisy open-domain process maps
    for idx in range(3):
        nodes.append(
            BrainNodeIn(
                node_id=f"proto:P-{idx}",
                node_type="PrototypeFixture",
                external_id=f"PF-{idx}",
                display_name=f"Fixture {idx}",
                attributes={
                    "status": "Draft" if idx == 0 else "Done",
                    "assigned_to": "eng_team_lead",
                },
                source_system="erp_mfg",
            )
        )

    upsert_brain_bundle(
        pool,
        CanonicalBrainIngestionBundle(
            tenant_id=tid,
            source_system="erp_mfg",
            nodes=nodes,
            edges=edges,
            evidence_docs=docs,
        ),
        actor="test:mfg_seed",
    )


def test_miner_discovers_manufacturing_po_capa_and_eco_process_maps_and_routes_with_token(
    db_endpoints: DbEndpoints,
) -> None:
    """Prove non-CRM manufacturing discovery, Screen D approval gate, routing & HMAC token."""
    tid = _uid("mfg_brain")
    internal_tok = "m" * 40
    pool = ConnectionPool(conninfo=db_endpoints.app_dsn, min_size=1, max_size=4, open=True)
    try:
        with psycopg.connect(db_endpoints.app_dsn) as conn, conn.cursor() as cur:
            seed_tenant(cur, tenant_id=tid)
            conn.commit()

        _seed_manufacturing_company_graph(pool, tid)
        mine_res = mine_and_backtest_company_brain(pool, tid, actor="test:miner", run_backtest=True)
        assert mine_res.processes_upserted >= 4

        procs = {p.process_id: p for p in list_process_maps(pool, tid)}
        assert "proc_stage_purchase_order" in procs
        assert "proc_handoff_quality_capa" in procs
        assert "proc_approval_engineering_change_order" in procs
        assert "proc_approval_purchase_order" in procs
        # < 5-node entity type excluded
        assert "proc_stage_prototype_fixture" not in procs
        assert "proc_handoff_prototype_fixture" not in procs
        # GL010: every auto-mined process map enters strictly as DRAFT
        assert all(p.status == "DRAFT" for p in procs.values())

        # Fail-closed: routing against DRAFT process map with include_draft=False raises ValueError
        with pytest.raises(ValueError, match=r"not active|approve on Screen D"):
            route_from_process_map(
                pool,
                BrainRouteRequest(
                    tenant_id=tid,
                    route_kind="handoff_quality_capa",
                    subject_ref="quality_capa:CAPA-999",
                    attributes={"defect_category": "sterility", "severity": "CRITICAL"},
                ),
            )
        with pytest.raises(ValueError, match="not active"):
            route_from_process_map(
                pool,
                BrainRouteRequest(
                    tenant_id=tid,
                    process_id="proc_handoff_quality_capa",
                    route_kind="handoff",
                ),
            )

        # Approve discovered manufacturing process maps on Screen D
        for pid in (
            "proc_stage_purchase_order",
            "proc_handoff_quality_capa",
            "proc_approval_engineering_change_order",
            "proc_approval_purchase_order",
            "proc_stage_production_batch",
            "proc_handoff_production_batch",
        ):
            record_process_decision(
                pool,
                tenant_id=tid,
                process_id=pid,
                actor="sdm:qa_director",
                decision="CUSTOMER_APPROVED",
            )

        # 1. Open-domain CAPA handoff routing + verifiable HMAC route_token
        capa_resp = route_from_process_map(
            pool,
            BrainRouteRequest(
                tenant_id=tid,
                route_kind="handoff_quality_capa",
                subject_ref="quality_capa:CAPA-901",
                attributes={"defect_category": "sterility", "severity": "CRITICAL"},
            ),
        )
        assert capa_resp.process_id == "proc_handoff_quality_capa"
        assert capa_resp.recommended_value == "qa_sterility_queue"
        assert capa_resp.route_token.startswith("glrt1.")
        assert capa_resp.route_token_expires_at > datetime.now(UTC)

        capa_claims = verify_route_token(
            capa_resp.route_token,
            tenant_id=tid,
            policy_fingerprint_sha256=capa_resp.trace_tags.policy_fingerprint_sha256,
        )
        assert isinstance(capa_claims, VerifiedRouteTokenClaims)
        assert capa_claims.tenant_id == tid
        assert capa_claims.route_kind == "handoff_quality_capa"
        assert capa_claims.process_id == "proc_handoff_quality_capa"
        assert capa_claims.recommended_target == "qa_sterility_queue"
        assert capa_claims.subject_ref == "quality_capa:CAPA-901"

        # Bare entity slug + natural-language query routes dimensional CAPA to mechanical queue
        capa_dim_resp = route_from_process_map(
            pool,
            BrainRouteRequest(
                tenant_id=tid,
                route_kind="quality_capa",
                query="Minor dimensional tolerance deviation on machined housing",
            ),
        )
        assert capa_dim_resp.process_id == "proc_handoff_quality_capa"
        assert capa_dim_resp.recommended_value == "qa_mechanical_queue"

        # 2. Open-domain PurchaseOrder STAGE_WORKFLOW routing (mismatch vs aligned recorded_stage)
        po_mismatch = route_from_process_map(
            pool,
            BrainRouteRequest(
                tenant_id=tid,
                route_kind="stage_purchase_order",
                subject_ref="purchase_order:PO-910",
                recorded_stage="Draft",
                task_subjects=["Verify three way match packing slip and vendor invoice"],
                margin_threshold=0.5,
            ),
        )
        assert po_mismatch.process_id == "proc_stage_purchase_order"
        assert po_mismatch.mismatch is True
        assert po_mismatch.recommended_value == "Three_Way_Matched"
        po_mismatch_claims = verify_route_token(po_mismatch.route_token, tenant_id=tid)
        assert po_mismatch_claims.recommended_target == "Three_Way_Matched"

        po_aligned = route_from_process_map(
            pool,
            BrainRouteRequest(
                tenant_id=tid,
                route_kind="stage_purchase_order",
                subject_ref="purchase_order:PO-911",
                recorded_stage="Receiving_Inspection",
                task_subjects=["Inspect incoming lot and COA"],
            ),
        )
        assert po_aligned.mismatch is False
        assert po_aligned.recommended_value is None
        # When recommended_value is None, route_token signs recorded_stage!
        po_aligned_claims = verify_route_token(po_aligned.route_token, tenant_id=tid)
        assert po_aligned_claims.recommended_target == "Receiving_Inspection"

        # 3. Open-domain EngineeringChangeOrder & PurchaseOrder APPROVAL_CHAIN routing via HTTP RPC
        app = FastAPI()
        app.include_router(create_brain_router(pool=pool, internal_rpc_token=internal_tok))
        client = TestClient(app)
        hdrs = {"X-Graphlode-Internal-Token": internal_tok}

        eco_http = client.post(
            "/rpc/v1/brain/route",
            headers=hdrs,
            json={
                "tenant_id": tid,
                "route_kind": "approval_engineering_change_order",
                "subject_ref": "eco:ECO-950",
                "attributes": {"risk_class": "CLASS_III_REGULATED", "cost_impact": 42000.0},
            },
        )
        assert eco_http.status_code == 200, eco_http.text
        eco_body = eco_http.json()
        assert eco_body["process_id"] == "proc_approval_engineering_change_order"
        assert eco_body["recommended_value"] == "ccb_regulatory_board"

        po_high_app = route_from_process_map(
            pool,
            BrainRouteRequest(
                tenant_id=tid,
                process_id="proc_approval_purchase_order",
                route_kind="approval_purchase_order",
                subject_ref="purchase_order:PO-920",
                attributes={"total_amount": 50000.0},
            ),
        )
        assert po_high_app.recommended_value == "plant_director_1"

        # Above-max amount escalates to highest historical tier; low amount selects lead tier
        po_ultra_app = route_from_process_map(
            pool,
            BrainRouteRequest(
                tenant_id=tid,
                route_kind="approval",
                node_type="PurchaseOrder",
                attributes={"total_amount": 250000.0, "external_id": "PO-999"},
            ),
        )
        assert po_ultra_app.recommended_value == "plant_director_1"
        assert verify_route_token(po_ultra_app.route_token, tenant_id=tid).subject_ref == "PO-999"

        po_low_app = route_from_process_map(
            pool,
            BrainRouteRequest(
                tenant_id=tid,
                route_kind="purchase_order",
                query="Approval required for routine replenishment order",
                attributes={"total_amount": 5000.0, "node_id": "purchase_order:PO-921"},
            ),
        )
        assert po_low_app.process_id == "proc_approval_purchase_order"
        assert po_low_app.recommended_value == "proc_lead_1"

        # Stage inference without recorded_stage (both boolean-attribute-driven & initial fallback)
        batch_inferred = route_from_process_map(
            pool,
            BrainRouteRequest(
                tenant_id=tid,
                route_kind="stage",
                node_type="ProductionBatch",
                attributes={"lot_sterile_verified": True},
            ),
        )
        assert batch_inferred.process_id == "proc_stage_production_batch"
        assert batch_inferred.recommended_value == "Released"

        po_default_stage = route_from_process_map(
            pool,
            BrainRouteRequest(
                tenant_id=tid,
                route_kind="purchase_order",
                recorded_stage=None,
                process_id="proc_stage_purchase_order",
            ),
        )
        assert po_default_stage.recommended_value == "Draft"

        # Generic process-type fallback & node_type handoff resolution
        generic_handoff = route_from_process_map(
            pool,
            BrainRouteRequest(
                tenant_id=tid,
                route_kind="handoff",
                node_type="QualityCapa",
                region="SYD",
                product_id="PROD-1",
                issue_id="ISS-1",
                attributes={"defect_category": "dimensional"},
            ),
        )
        assert generic_handoff.recommended_value == "qa_mechanical_queue"

        any_approval = route_from_process_map(
            pool,
            BrainRouteRequest(
                tenant_id=tid,
                route_kind="approval",
                query="class_iii_regulated change board review",
            ),
        )
        assert any_approval.recommended_value is not None

        with pytest.raises(ValueError, match="No active process map"):
            route_from_process_map(
                pool,
                BrainRouteRequest(tenant_id=tid, route_kind="nonexistent_department_xyz"),
            )

        # 4. Policy fingerprint rotation invalidates previously issued route_token!
        old_fp = capa_resp.trace_tags.policy_fingerprint_sha256
        approval_rules = [r for r in list_mined_rules(pool, tid) if r.status == "DRAFT"]
        assert approval_rules
        record_rule_decision(
            pool,
            tenant_id=tid,
            rule_id=approval_rules[0].rule_id,
            actor="sdm:qa_director",
            decision="CUSTOMER_APPROVED",
        )
        refreshed_capa = route_from_process_map(
            pool,
            BrainRouteRequest(
                tenant_id=tid,
                route_kind="handoff_quality_capa",
                subject_ref="quality_capa:CAPA-901",
                attributes={"defect_category": "sterility", "severity": "CRITICAL"},
            ),
        )
        new_fp = refreshed_capa.trace_tags.policy_fingerprint_sha256
        assert new_fp != old_fp
        with pytest.raises(ValueError, match="policy_fingerprint_sha256"):
            verify_route_token(
                capa_resp.route_token,
                tenant_id=tid,
                policy_fingerprint_sha256=new_fp,
            )
    finally:
        pool.close()
        with psycopg.connect(db_endpoints.control_dsn) as conn, conn.cursor() as cur:
            cur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
            conn.commit()


def test_route_token_rejects_cross_tenant_tamper_and_expiry(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Prove HMAC subkey derivation, constant-time signature check, expiry, tenant & FP checks."""
    fp = "a" * 64
    secret_a = b"unit-test-route-secret-alpha-32b!"
    secret_b = b"unit-test-route-secret-bravo-32b!"

    tok, exp_dt = issue_route_token(
        tenant_id="tenant_alpha",
        route_kind="handoff_quality_capa",
        process_id="proc_handoff_quality_capa",
        recommended_target="qa_sterility_queue",
        subject_ref="capa:CAPA-201",
        policy_fingerprint_sha256=fp,
        secret=secret_a,
        ttl_seconds=900,
    )
    assert exp_dt.tzinfo == UTC
    claims = verify_route_token(
        tok,
        tenant_id="tenant_alpha",
        policy_fingerprint_sha256=fp,
        secret=secret_a,
        now_epoch=int(exp_dt.timestamp()),  # valid at exact exp_epoch boundary
    )
    assert claims.recommended_target == "qa_sterility_queue"
    assert claims.exp_epoch == int(exp_dt.timestamp())

    # 1. Expired (now_epoch > exp_epoch)
    with pytest.raises(ValueError, match="expired"):
        verify_route_token(
            tok,
            tenant_id="tenant_alpha",
            secret=secret_a,
            now_epoch=claims.exp_epoch + 1,
        )

    # 2. Cross-tenant replay rejected
    with pytest.raises(ValueError, match="tenant_id"):
        verify_route_token(tok, tenant_id="tenant_bravo", secret=secret_a)

    # 3. Policy fingerprint mismatch rejected
    with pytest.raises(ValueError, match="policy_fingerprint_sha256"):
        verify_route_token(
            tok,
            tenant_id="tenant_alpha",
            policy_fingerprint_sha256="b" * 64,
            secret=secret_a,
        )

    # 4. Wrong secret rejected
    with pytest.raises(ValueError, match="signature"):
        verify_route_token(tok, tenant_id="tenant_alpha", secret=secret_b)

    # 5. Signature & payload tampering rejected
    prefix, payload_b64, sig_b64 = tok.split(".")
    flipped_sig = ("A" if sig_b64[0] != "A" else "B") + sig_b64[1:]
    with pytest.raises(ValueError, match="signature"):
        verify_route_token(
            f"{prefix}.{payload_b64}.{flipped_sig}",
            tenant_id="tenant_alpha",
            secret=secret_a,
        )
    flipped_payload = ("A" if payload_b64[0] != "A" else "B") + payload_b64[1:]
    with pytest.raises(ValueError, match="signature"):
        verify_route_token(
            f"{prefix}.{flipped_payload}.{sig_b64}",
            tenant_id="tenant_alpha",
            secret=secret_a,
        )

    # 6. Malformed tokens and invalid inputs rejected
    for bad_tok in ("", "not-a-token", "a.b", "a.b.c.d", "glrt9.abc.def", "glrt1.!!!.???"):
        with pytest.raises(ValueError):
            verify_route_token(bad_tok, tenant_id="tenant_alpha", secret=secret_a)
    with pytest.raises(ValueError):
        issue_route_token(
            tenant_id="tenant_alpha",
            route_kind="BAD SLUG!",
            process_id="proc_ok_1",
            recommended_target="target",
            subject_ref="ref",
            policy_fingerprint_sha256=fp,
            secret=secret_a,
        )
    with pytest.raises(ValueError):
        issue_route_token(
            tenant_id="tenant_alpha",
            route_kind="valid_slug",
            process_id="proc_ok_1",
            recommended_target="target",
            subject_ref="ref",
            policy_fingerprint_sha256="not_a_sha256",
            secret=secret_a,
        )
    with pytest.raises(ValueError):
        issue_route_token(
            tenant_id="tenant_alpha",
            route_kind="valid_slug",
            process_id="proc_ok_1",
            recommended_target="target",
            subject_ref="ref",
            policy_fingerprint_sha256=fp,
            secret=b"",
        )
    with pytest.raises(ValueError, match="exceeds"):
        issue_route_token(
            tenant_id="tenant_alpha",
            route_kind="valid_slug",
            process_id="proc_ok_1",
            recommended_target="x" * 300,
            subject_ref="ref",
            policy_fingerprint_sha256=fp,
            secret=secret_a,
        )
    with pytest.raises(ValueError, match="control"):
        issue_route_token(
            tenant_id="tenant_alpha",
            route_kind="valid_slug",
            process_id="proc_ok_1",
            recommended_target="bad\nchar",
            subject_ref="ref",
            policy_fingerprint_sha256=fp,
            secret=secret_a,
        )
    for bad_ttl in (True, 999_999):
        with pytest.raises(ValueError, match="ttl_seconds"):
            issue_route_token(
                tenant_id="tenant_alpha",
                route_kind="valid_slug",
                process_id="proc_ok_1",
                recommended_target="ok",
                subject_ref="ref",
                policy_fingerprint_sha256=fp,
                secret=secret_a,
                ttl_seconds=bad_ttl,  # type: ignore[arg-type]
            )
    with pytest.raises(ValueError, match="policy_fingerprint_sha256"):
        verify_route_token(
            tok, tenant_id="tenant_alpha", policy_fingerprint_sha256="bad", secret=secret_a
        )
    with pytest.raises(ValueError, match="now_epoch"):
        verify_route_token(tok, tenant_id="tenant_alpha", secret=secret_a, now_epoch=True)  # type: ignore[arg-type]

    # Signed malformed payloads MUST still be rejected after HMAC verification
    subkey = hmac.new(secret_a, b"graphlode-route-token-v1", hashlib.sha256).digest()
    for bad_raw in (
        b"not-json",
        b'{"only":"one"}',
        json.dumps(
            {
                "v": 2,
                "tid": "tenant_alpha",
                "rk": "stage",
                "pid": "proc_ok_1",
                "tgt": "A",
                "sub": "",
                "fp": fp,
                "exp": 9999999999,
            }
        ).encode("utf-8"),
        json.dumps(
            {
                "v": 1,
                "tid": "tenant_alpha",
                "rk": "stage",
                "pid": "proc_ok_1",
                "tgt": "A",
                "sub": "",
                "fp": fp,
                "exp": "not_int",
            }
        ).encode("utf-8"),
        json.dumps(
            {
                "v": 1,
                "tid": "tenant_alpha",
                "rk": "stage",
                "pid": "proc_ok_1",
                "tgt": 123,
                "sub": "",
                "fp": fp,
                "exp": 9999999999,
            }
        ).encode("utf-8"),
        json.dumps(
            {
                "v": 1,
                "tid": "tenant_alpha",
                "rk": "stage",
                "pid": "proc_ok_1",
                "tgt": "A",
                "sub": "",
                "fp": "not_hex",
                "exp": 9999999999,
            }
        ).encode("utf-8"),
    ):
        p_b64 = base64.urlsafe_b64encode(bad_raw).rstrip(b"=").decode("ascii")
        s_b64 = (
            base64.urlsafe_b64encode(
                hmac.new(subkey, f"glrt1.{p_b64}".encode("ascii"), hashlib.sha256).digest()
            )
            .rstrip(b"=")
            .decode("ascii")
        )
        with pytest.raises(ValueError):
            verify_route_token(f"glrt1.{p_b64}.{s_b64}", tenant_id="tenant_alpha", secret=secret_a)

    # BrainRouteRequest & BrainRouteResponse validator guards
    assert (
        BrainRouteRequest(tenant_id="tenant_alpha", route_kind="stage", process_id="   ").process_id
        is None
    )
    with pytest.raises(ValueError):
        BrainRouteRequest(tenant_id="tenant_alpha", route_kind="stage", subject_ref="bad\x00ref")
    with pytest.raises(ValueError):
        BrainRouteResponse(
            tenant_id="tenant_alpha",
            route_kind="stage",
            process_id="proc_sales_pipeline_stages",
            trace_tags=BrainTraceTags(),
            route_token=tok,
            route_token_expires_at=datetime(2026, 1, 1, 12, 0, 0),
            latency_ms=1.0,
        )

    # 7. Environment / _FILE secret resolution & ephemeral fallback when unset
    monkeypatch.delenv("GRAPHLODE_INTERNAL_RPC_TOKEN", raising=False)
    monkeypatch.delenv("GRAPHLODE_INTERNAL_RPC_TOKEN_FILE", raising=False)
    monkeypatch.delenv("GRAPHLODE_WORKBENCH_SECRET", raising=False)
    monkeypatch.delenv("GRAPHLODE_WORKBENCH_SECRET_FILE", raising=False)
    monkeypatch.delenv("GRAPHLODE_WORKBENCH_SESSION_SECRET", raising=False)
    eph_tok, _ = issue_route_token(
        tenant_id="tenant_alpha",
        route_kind="stage",
        process_id="proc_sales_pipeline_stages",
        recommended_target="Negotiation",
        subject_ref="opp:1",
        policy_fingerprint_sha256=fp,
    )
    assert verify_route_token(eph_tok, tenant_id="tenant_alpha").recommended_target == "Negotiation"

    sec_file = tmp_path / "rpc_token.secret"
    sec_file.write_text("file-backed-rpc-secret-0123456789abcdef\n", encoding="utf-8")
    monkeypatch.setenv("GRAPHLODE_INTERNAL_RPC_TOKEN_FILE", str(sec_file))
    file_tok, _ = issue_route_token(
        tenant_id="tenant_alpha",
        route_kind="stage",
        process_id="proc_sales_pipeline_stages",
        recommended_target="Discovery",
        subject_ref="opp:2",
        policy_fingerprint_sha256=fp,
    )
    assert verify_route_token(file_tok, tenant_id="tenant_alpha").recommended_target == "Discovery"
    # Ephemeral token is no longer valid under the newly configured file secret
    with pytest.raises(ValueError, match="signature"):
        verify_route_token(eph_tok, tenant_id="tenant_alpha")

    # 8. Hypothesis round-trip + tamper-rejection property test
    @settings(max_examples=30, deadline=None)
    @given(
        rk=st.from_regex(r"^[a-z][a-z0-9_]{1,24}$", fullmatch=True),
        target=st.text(
            alphabet=st.characters(
                whitelist_categories=("Lu", "Ll", "Nd"),
                whitelist_characters="_-: ",
            ),
            min_size=1,
            max_size=40,
        ).filter(lambda s: bool(s.strip())),
        mutate_idx=st.integers(min_value=6, max_value=200),
    )
    def _prop_roundtrip_and_tamper(rk: str, target: str, mutate_idx: int) -> None:
        t_str, _ = issue_route_token(
            tenant_id="tenant_alpha",
            route_kind=rk,
            process_id="proc_prop_check",
            recommended_target=target,
            subject_ref="subj:1",
            policy_fingerprint_sha256=fp,
            secret=secret_a,
        )
        verified = verify_route_token(
            t_str,
            tenant_id="tenant_alpha",
            policy_fingerprint_sha256=fp,
            secret=secret_a,
        )
        assert verified.route_kind == rk
        assert verified.recommended_target == target.strip()

        pos = mutate_idx % len(t_str)
        if t_str[pos] == ".":
            pos = (pos + 1) % len(t_str)
        replacement = "X" if t_str[pos] != "X" else "Y"
        tampered = t_str[:pos] + replacement + t_str[pos + 1 :]
        with pytest.raises(ValueError):
            verify_route_token(tampered, tenant_id="tenant_alpha", secret=secret_a)

    _prop_roundtrip_and_tamper()


def test_legacy_v21_stage_lead_case_routes_remain_backward_compatible(
    db_endpoints: DbEndpoints,
) -> None:
    """Prove legacy Opportunity/Lead/Case/Quote maps neither duplicate nor regress v2.1 /route."""
    tid = _uid("v21_compat")
    pool = ConnectionPool(conninfo=db_endpoints.app_dsn, min_size=1, max_size=4, open=True)
    try:
        with psycopg.connect(db_endpoints.app_dsn) as conn, conn.cursor() as cur:
            seed_tenant(cur, tenant_id=tid)
            conn.commit()

        nodes: list[BrainNodeIn] = [
            BrainNodeIn(
                node_id="territory:T_WEST",
                node_type="Territory",
                external_id="T_WEST",
                display_name="West Region",
                attributes={"states": ["CA", "WA"]},
                source_system="crm_v21",
            ),
            BrainNodeIn(
                node_id="user:U_ALICE",
                node_type="User",
                external_id="U_ALICE",
                display_name="Alice Rep",
                attributes={},
                source_system="crm_v21",
            ),
            BrainNodeIn(
                node_id="user:U_BOB",
                node_type="User",
                external_id="U_BOB",
                display_name="Bob Support",
                attributes={},
                source_system="crm_v21",
            ),
            BrainNodeIn(
                node_id="product:P1",
                node_type="Product",
                external_id="P1",
                display_name="Valve Controller",
                attributes={"description": "industrial valve controller"},
                source_system="crm_v21",
            ),
            BrainNodeIn(
                node_id="issue:I1",
                node_type="Issue",
                external_id="I1",
                display_name="Firmware Calibration",
                attributes={"description": "firmware calibration drift error"},
                source_system="crm_v21",
            ),
        ]
        docs: list[BrainEvidenceDocIn] = []
        # Seed >= 6 of each legacy CRM entity to verify NO duplicate open-domain maps are emitted
        for idx in range(6):
            opp_id = f"OPP-{idx}"
            stage = "Discovery" if idx < 3 else "Negotiation"
            prob = 25.0 if idx < 3 else 80.0
            nodes.append(
                BrainNodeIn(
                    node_id=f"opportunity:{opp_id}",
                    node_type="Opportunity",
                    external_id=opp_id,
                    display_name=f"Deal {opp_id}",
                    attributes={"stage_name": stage, "probability": prob, "owner_id": "U_ALICE"},
                    source_system="crm_v21",
                )
            )
            docs.append(
                BrainEvidenceDocIn(
                    evidence_id=f"ev:task:{opp_id}",
                    source_system="crm_v21",
                    doc_type="TaskNote",
                    external_id=f"TK-{opp_id}",
                    title=(
                        "Run discovery qualification call"
                        if idx < 3
                        else "Finalize contract pricing negotiation"
                    ),
                    linked_node_id=f"opportunity:{opp_id}",
                    is_internal_only=True,
                )
            )
            nodes.append(
                BrainNodeIn(
                    node_id=f"lead:L-{idx}",
                    node_type="Lead",
                    external_id=f"L-{idx}",
                    display_name=f"Lead {idx}",
                    attributes={"status": "Converted", "is_converted": True, "owner_id": "U_ALICE"},
                    source_system="crm_v21",
                )
            )
            nodes.append(
                BrainNodeIn(
                    node_id=f"case:C-{idx}",
                    node_type="Case",
                    external_id=f"C-{idx}",
                    display_name=f"Case {idx}",
                    attributes={
                        "status": "Closed",
                        "owner_id": "U_BOB",
                        "issue_id": "I1",
                        "product_id": "P1",
                    },
                    source_system="crm_v21",
                )
            )
            nodes.append(
                BrainNodeIn(
                    node_id=f"quote:Q-{idx}",
                    node_type="Quote",
                    external_id=f"Q-{idx}",
                    display_name=f"Quote {idx}",
                    attributes={
                        "status": "Accepted",
                        "opportunity_id": opp_id,
                        "total_amount": 15000.0 * (idx + 1),
                        "approved_by": "U_ALICE",
                    },
                    source_system="crm_v21",
                )
            )

        docs.append(
            BrainEvidenceDocIn(
                evidence_id="ev:pol:quote_gate",
                source_system="crm_v21",
                doc_type="PolicyDoc",
                external_id="POL-Q-01",
                title="Commercial Approval Policy",
                body_text="Deals >= $50,000 requires Finance Director approval.",
                is_internal_only=True,
            )
        )
        edges = [
            BrainEdgeIn(
                edge_id="e:ut_alice",
                src_node_id="user:U_ALICE",
                dst_node_id="territory:T_WEST",
                edge_type="IN_TERRITORY",
                source_system="crm_v21",
            ),
            BrainEdgeIn(
                edge_id="e:q_app_0",
                src_node_id="quote:Q-0",
                dst_node_id="user:U_ALICE",
                edge_type="APPROVED_BY",
                attributes={"approved_amount": 15000.0},
                source_system="crm_v21",
            ),
        ]
        upsert_brain_bundle(
            pool,
            CanonicalBrainIngestionBundle(
                tenant_id=tid,
                source_system="crm_v21",
                nodes=nodes,
                edges=edges,
                evidence_docs=docs,
            ),
            actor="test:v21_seed",
        )
        mine_and_backtest_company_brain(pool, tid, actor="test:v21_miner", run_backtest=False)

        procs = {p.process_id: p for p in list_process_maps(pool, tid)}
        assert "proc_sales_pipeline_stages" in procs
        assert "proc_sales_lead_routing" in procs
        assert "proc_service_case_routing" in procs
        assert "proc_commercial_approval_chain" in procs
        # Zero duplicate open-domain maps for legacy Opportunity/Lead/Case/Quote types
        for dup_id in (
            "proc_stage_opportunity",
            "proc_handoff_opportunity",
            "proc_stage_lead",
            "proc_handoff_lead",
            "proc_stage_case",
            "proc_handoff_case",
            "proc_stage_quote",
            "proc_approval_quote",
        ):
            assert dup_id not in procs

        for p in procs.values():
            record_process_decision(
                pool,
                tenant_id=tid,
                process_id=p.process_id,
                actor="sdm:v21",
                decision="CUSTOMER_APPROVED",
            )

        lead_res = route_from_process_map(
            pool, BrainRouteRequest(tenant_id=tid, route_kind="lead", region="CA")
        )
        assert lead_res.process_id == "proc_sales_lead_routing"
        assert lead_res.recommended_value == "U_ALICE"
        assert (
            verify_route_token(lead_res.route_token, tenant_id=tid).recommended_target == "U_ALICE"
        )

        comm_res = route_from_process_map(
            pool,
            BrainRouteRequest(
                tenant_id=tid,
                route_kind="commercial_approval",
                attributes={"total_amount": 60000.0},
            ),
        )
        assert comm_res.process_id == "proc_commercial_approval_chain"
        assert comm_res.recommended_value == "FINANCE_DIRECTOR"

        case_res = route_from_process_map(
            pool,
            BrainRouteRequest(
                tenant_id=tid,
                route_kind="case",
                query="Valve Controller firmware calibration drift error",
            ),
        )
        assert case_res.process_id == "proc_service_case_routing"
        assert case_res.recommended_value == "U_BOB"
        assert verify_route_token(case_res.route_token, tenant_id=tid).recommended_target == "U_BOB"

        stage_res = route_from_process_map(
            pool,
            BrainRouteRequest(
                tenant_id=tid,
                route_kind="stage",
                recorded_stage="Discovery",
                task_subjects=["Finalize contract pricing negotiation"],
                margin_threshold=0.5,
            ),
        )
        assert stage_res.process_id == "proc_sales_pipeline_stages"
        assert stage_res.mismatch is True
        assert stage_res.recommended_value == "Negotiation"
        assert (
            verify_route_token(stage_res.route_token, tenant_id=tid).recommended_target
            == "Negotiation"
        )
    finally:
        pool.close()
        with psycopg.connect(db_endpoints.control_dsn) as conn, conn.cursor() as cur:
            cur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
            conn.commit()


def test_miner_caps_active_process_maps_at_256_deterministically() -> None:
    """Prove <= 256 active process_maps bound preserves legacy maps & sorts by support/id."""
    candidates: list[dict[str, Any]] = [
        {"process_id": "proc_sales_pipeline_stages", "empirical_support": 2},
        {"process_id": "proc_service_case_routing", "empirical_support": 2},
    ]
    for idx in range(300):
        candidates.append(
            {
                "process_id": f"proc_stage_workflow_{idx:03d}",
                "empirical_support": (idx % 50) + 5,
            }
        )
    capped = cap_candidate_process_maps(candidates, max_active=256)
    assert len(capped) == 256
    kept_ids = {str(pm["process_id"]) for pm in capped}
    assert "proc_sales_pipeline_stages" in kept_ids
    assert "proc_service_case_routing" in kept_ids
    # Highest-support open-domain workflow (support 54) is retained; lowest-support tie tail dropped
    assert "proc_stage_workflow_049" in kept_ids
    assert capped == cap_candidate_process_maps(list(reversed(candidates)), max_active=256)

    # Slug collision keeps higher empirical_support regardless of input order
    colliding = [
        {"process_id": "proc_stage_dup", "empirical_support": 42, "plain_english": "winner"},
        {"process_id": "proc_stage_dup", "empirical_support": 9, "plain_english": "loser"},
    ]
    assert cap_candidate_process_maps(colliding)[0]["plain_english"] == "winner"
    assert cap_candidate_process_maps(list(reversed(colliding)))[0]["plain_english"] == "winner"


def test_legacy_node_type_mapping_and_zero_cross_entity_or_cross_family_fallthrough(
    db_endpoints: DbEndpoints,
) -> None:
    """Prove legacy node_type routing & zero cross-entity/cross-family fallthrough (Review #1)."""
    tid = _uid("no_fallthrough")
    pool = ConnectionPool(conninfo=db_endpoints.app_dsn, min_size=1, max_size=4, open=True)
    try:
        with psycopg.connect(db_endpoints.app_dsn) as conn, conn.cursor() as cur:
            seed_tenant(cur, tenant_id=tid)
            conn.commit()

        _seed_manufacturing_company_graph(pool, tid)

        # Also add legacy Opportunity, Lead, Territory, Case, Quote nodes in the same tenant
        legacy_nodes: list[BrainNodeIn] = [
            BrainNodeIn(
                node_id="territory:T_EAST",
                node_type="Territory",
                external_id="T_EAST",
                display_name="East",
                attributes={"states": ["NY"]},
                source_system="crm_mix",
            ),
            BrainNodeIn(
                node_id="user:U_REP1",
                node_type="User",
                external_id="U_REP1",
                display_name="Rep One",
                attributes={},
                source_system="crm_mix",
            ),
        ]
        legacy_docs: list[BrainEvidenceDocIn] = []
        for i in range(6):
            opp_id = f"OPP-M{i}"
            legacy_nodes.extend(
                [
                    BrainNodeIn(
                        node_id=f"opportunity:{opp_id}",
                        node_type="Opportunity",
                        external_id=opp_id,
                        display_name=opp_id,
                        attributes={
                            "stage_name": "Discovery" if i < 3 else "Negotiation",
                            "probability": 25.0 if i < 3 else 80.0,
                            "owner_id": "U_REP1",
                        },
                        source_system="crm_mix",
                    ),
                    BrainNodeIn(
                        node_id=f"lead:LM-{i}",
                        node_type="Lead",
                        external_id=f"LM-{i}",
                        display_name=f"Lead {i}",
                        attributes={"status": "New", "owner_id": "U_REP1"},
                        source_system="crm_mix",
                    ),
                    BrainNodeIn(
                        node_id=f"case:CM-{i}",
                        node_type="Case",
                        external_id=f"CM-{i}",
                        display_name=f"Case {i}",
                        attributes={"status": "Closed", "owner_id": "U_REP1"},
                        source_system="crm_mix",
                    ),
                    BrainNodeIn(
                        node_id=f"quote:QM-{i}",
                        node_type="Quote",
                        external_id=f"QM-{i}",
                        display_name=f"Quote {i}",
                        attributes={
                            "status": "Accepted",
                            "opportunity_id": opp_id,
                            "total_amount": 10000.0,
                            "approved_by": "U_REP1",
                        },
                        source_system="crm_mix",
                    ),
                ]
            )
            legacy_docs.append(
                BrainEvidenceDocIn(
                    evidence_id=f"ev:mix_tk:{opp_id}",
                    source_system="crm_mix",
                    doc_type="TaskNote",
                    external_id=f"MTK-{i}",
                    title="Discovery assessment" if i < 3 else "Negotiation redline",
                    linked_node_id=f"opportunity:{opp_id}",
                    is_internal_only=True,
                )
            )
        upsert_brain_bundle(
            pool,
            CanonicalBrainIngestionBundle(
                tenant_id=tid,
                source_system="crm_mix",
                nodes=legacy_nodes,
                edges=[
                    BrainEdgeIn(
                        edge_id="e:mix_ut",
                        src_node_id="user:U_REP1",
                        dst_node_id="territory:T_EAST",
                        edge_type="IN_TERRITORY",
                        source_system="crm_mix",
                    )
                ],
                evidence_docs=legacy_docs,
            ),
            actor="test:mix_seed",
        )
        mine_and_backtest_company_brain(pool, tid, actor="test:mix_mine", run_backtest=False)

        # Approve manufacturing CAPA handoff + PO stage & approval, leaving legacy CRM maps DRAFT!
        for pid in (
            "proc_handoff_quality_capa",
            "proc_stage_purchase_order",
            "proc_approval_purchase_order",
        ):
            record_process_decision(
                pool,
                tenant_id=tid,
                process_id=pid,
                actor="sdm:qa",
                decision="CUSTOMER_APPROVED",
            )

        # 1. CRITICAL: PurchaseOrder has NO approved handoff map; MUST NOT fall through to
        #    proc_approval_purchase_order (cross-family) or proc_handoff_quality_capa (cross-entity)
        with pytest.raises(ValueError, match="proc_handoff_purchase_order"):
            route_from_process_map(
                pool,
                BrainRouteRequest(
                    tenant_id=tid,
                    node_type="PurchaseOrder",
                    route_kind="handoff",
                ),
            )
        with pytest.raises(ValueError, match="proc_handoff_purchase_order"):
            route_from_process_map(
                pool,
                BrainRouteRequest(
                    tenant_id=tid,
                    route_kind="handoff",
                    attributes={"node_type": "PurchaseOrder"},
                ),
            )

        # 2. CRITICAL: Legacy Opportunity/Quote maps are still DRAFT -> node_type="Opportunity" or
        #    node_type="Quote" MUST fail closed (never cross-entity fallthrough to approved PO maps)
        with pytest.raises(ValueError, match="proc_sales_pipeline_stages"):
            route_from_process_map(
                pool,
                BrainRouteRequest(
                    tenant_id=tid,
                    node_type="Opportunity",
                    route_kind="stage",
                    recorded_stage="Discovery",
                ),
            )
        with pytest.raises(ValueError, match="proc_commercial_approval_chain"):
            route_from_process_map(
                pool,
                BrainRouteRequest(
                    tenant_id=tid,
                    node_type="Quote",
                    route_kind="approval",
                    attributes={"total_amount": 10000.0},
                ),
            )

        # Approve legacy CRM maps, then verify legacy node_type & bare legacy route_kind slugs work
        for pid in (
            "proc_sales_pipeline_stages",
            "proc_sales_lead_routing",
            "proc_service_case_routing",
            "proc_commercial_approval_chain",
        ):
            record_process_decision(
                pool,
                tenant_id=tid,
                process_id=pid,
                actor="sdm:crm",
                decision="CUSTOMER_APPROVED",
            )

        opp_nt_res = route_from_process_map(
            pool,
            BrainRouteRequest(
                tenant_id=tid,
                node_type="Opportunity",
                route_kind="stage",
                recorded_stage="Discovery",
                task_subjects=["Negotiation redline"],
                margin_threshold=0.5,
            ),
        )
        assert opp_nt_res.process_id == "proc_sales_pipeline_stages"
        assert opp_nt_res.recommended_value == "Negotiation"

        opp_bare_res = route_from_process_map(
            pool,
            BrainRouteRequest(
                tenant_id=tid,
                route_kind="opportunity",
                recorded_stage="Discovery",
                task_subjects=["Negotiation redline"],
                margin_threshold=0.5,
            ),
        )
        assert opp_bare_res.process_id == "proc_sales_pipeline_stages"

        lead_nt_res = route_from_process_map(
            pool,
            BrainRouteRequest(
                tenant_id=tid,
                node_type="Lead",
                route_kind="handoff",
                region="NY",
            ),
        )
        assert lead_nt_res.process_id == "proc_sales_lead_routing"
        assert lead_nt_res.recommended_value == "U_REP1"

        case_nt_res = route_from_process_map(
            pool,
            BrainRouteRequest(
                tenant_id=tid,
                node_type="Case",
                route_kind="handoff",
            ),
        )
        assert case_nt_res.process_id == "proc_service_case_routing"
        assert case_nt_res.recommended_value == "U_REP1"

        quote_nt_res = route_from_process_map(
            pool,
            BrainRouteRequest(
                tenant_id=tid,
                node_type="Quote",
                route_kind="approval",
                attributes={"total_amount": 10000.0},
            ),
        )
        assert quote_nt_res.process_id == "proc_commercial_approval_chain"
        assert quote_nt_res.recommended_value == "U_REP1"

        quote_bare_res = route_from_process_map(
            pool,
            BrainRouteRequest(
                tenant_id=tid,
                route_kind="quote",
                attributes={"total_amount": 10000.0},
            ),
        )
        assert quote_bare_res.process_id == "proc_commercial_approval_chain"

        # Incompatible family on legacy node_type still fails closed
        with pytest.raises(ValueError):
            route_from_process_map(
                pool,
                BrainRouteRequest(
                    tenant_id=tid,
                    node_type="Opportunity",
                    route_kind="handoff",
                ),
            )
    finally:
        pool.close()
        with psycopg.connect(db_endpoints.control_dsn) as conn, conn.cursor() as cur:
            cur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
            conn.commit()


def test_naive_bayes_metadata_invariance_and_word_boundary_query_matching(
    db_endpoints: DbEndpoints,
) -> None:
    """Prove metadata keys in req.attributes do not skew NB scores & query matches boundaries."""
    tid = _uid("nb_invar")
    pool = ConnectionPool(conninfo=db_endpoints.app_dsn, min_size=1, max_size=4, open=True)
    try:
        with psycopg.connect(db_endpoints.app_dsn) as conn, conn.cursor() as cur:
            seed_tenant(cur, tenant_id=tid)
            conn.commit()

        nodes: list[BrainNodeIn] = []
        docs: list[BrainEvidenceDocIn] = []
        # Skewed stage distribution: 25 Standard_Review records vs 1 Rare_Escalation record.
        # Unseen tokens get higher default_log_prob on Rare_Escalation due to smaller denominator!
        for i in range(26):
            is_rare = i == 0
            st = "Rare_Escalation" if is_rare else "Standard_Review"
            nid = f"insp:LOT-{i:03d}"
            nodes.append(
                BrainNodeIn(
                    node_id=nid,
                    node_type="InspectionLot",
                    external_id=f"LOT-{i:03d}",
                    display_name=f"Lot {i}",
                    attributes={
                        "status": st,
                        "priority_band": "low" if i < 13 else "critical",
                        "assigned_to": "queue_low" if i < 13 else "queue_high",
                    },
                    source_system="mes",
                )
            )
            docs.append(
                BrainEvidenceDocIn(
                    evidence_id=f"ev:lot_tk:{i:03d}",
                    source_system="mes",
                    doc_type="TaskNote",
                    external_id=f"LTK-{i:03d}",
                    title=(
                        "Executive board recall quarantine"
                        if is_rare
                        else "Routine incoming dimensional checkalpha checkbeta checkgamma"
                    ),
                    linked_node_id=nid,
                    is_internal_only=True,
                )
            )

        upsert_brain_bundle(
            pool,
            CanonicalBrainIngestionBundle(
                tenant_id=tid,
                source_system="mes",
                nodes=nodes,
                edges=[],
                evidence_docs=docs,
            ),
            actor="test:mes_seed",
        )
        mine_and_backtest_company_brain(pool, tid, actor="test:mes_mine", run_backtest=False)
        for pid in ("proc_stage_inspection_lot", "proc_handoff_inspection_lot"):
            record_process_decision(
                pool,
                tenant_id=tid,
                process_id=pid,
                actor="sdm:mes",
                decision="CUSTOMER_APPROVED",
            )

        clean_res = route_from_process_map(
            pool,
            BrainRouteRequest(
                tenant_id=tid,
                route_kind="stage_inspection_lot",
                task_subjects=["Routine incoming dimensional"],
                attributes={"priority_band": "critical"},
            ),
        )
        noisy_res = route_from_process_map(
            pool,
            BrainRouteRequest(
                tenant_id=tid,
                route_kind="stage_inspection_lot",
                node_type="InspectionLot",
                task_subjects=["Routine incoming dimensional"],
                attributes={
                    "priority_band": "critical",
                    "node_id": "insp:LOT-999",
                    "external_id": "LOT-999",
                    "node_type": "InspectionLot",
                    "status": "Standard_Review",
                    "assigned_to": "queue_high",
                    "approved_by": "qa_chief",
                    "total_amount": 99999.0,
                    "created_at": "2026-12-21T00:00:00Z",
                    "updated_at": "2026-12-21T01:00:00Z",
                    "is_urgent": True,
                    "description": "Free-text metadata description",
                },
            ),
        )
        assert clean_res.recommended_value == "Standard_Review"
        assert noisy_res.recommended_value == clean_res.recommended_value
        assert noisy_res.log_odds_margin == clean_res.log_odds_margin

        # Substring "low" inside "workflow" MUST NOT trigger `priority_band == "low"`
        wf_handoff = route_from_process_map(
            pool,
            BrainRouteRequest(
                tenant_id=tid,
                route_kind="handoff_inspection_lot",
                query=" Escalate critical workflow anomaly immediately ",
            ),
        )
        assert wf_handoff.recommended_value == "queue_high"
    finally:
        pool.close()
        with psycopg.connect(db_endpoints.control_dsn) as conn, conn.cursor() as cur:
            cur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
            conn.commit()


def test_db_enforces_256_process_maps_cap_across_repeated_mining_runs(
    db_endpoints: DbEndpoints,
) -> None:
    """Prove repeated mining runs preserve CUSTOMER_APPROVED & prune evicted DRAFTs to <= 256."""
    tid = _uid("cap256_db")
    pool = ConnectionPool(conninfo=db_endpoints.app_dsn, min_size=1, max_size=4, open=True)
    try:
        with psycopg.connect(db_endpoints.app_dsn) as conn, conn.cursor() as cur:
            seed_tenant(cur, tenant_id=tid)
            conn.commit()

        # Run 1: ingest 140 open-domain entity types (each mines STAGE + HANDOFF = 280 > 256 maps)
        batch1_nodes: list[BrainNodeIn] = []
        for t_idx in range(140):
            ntype = f"DeptAlphaEntity{t_idx:03d}"
            support = 5 if t_idx < 30 else 8
            for n_idx in range(support):
                batch1_nodes.append(
                    BrainNodeIn(
                        node_id=f"b1:{t_idx}:{n_idx}",
                        node_type=ntype,
                        external_id=f"E1-{t_idx}-{n_idx}",
                        display_name=f"{ntype} {n_idx}",
                        attributes={
                            "status": "Open" if n_idx % 2 == 0 else "Closed",
                            "assigned_to": f"q_{n_idx % 2}",
                        },
                        source_system="erp_scale",
                    )
                )
        for start in range(0, len(batch1_nodes), 900):
            upsert_brain_bundle(
                pool,
                CanonicalBrainIngestionBundle(
                    tenant_id=tid,
                    source_system="erp_scale",
                    nodes=batch1_nodes[start : start + 900],
                ),
                actor="test:scale_b1",
            )

        mine_and_backtest_company_brain(pool, tid, actor="test:mine_r1", run_backtest=False)
        procs_r1 = list_process_maps(pool, tid)
        assert len(procs_r1) == 256

        # Approve 2 maps from Run 1, AND delete nodes of one approved map so it is outside Run 2
        approved_keep_in = procs_r1[0].process_id
        approved_outside = procs_r1[1].process_id
        for pid in (approved_keep_in, approved_outside):
            record_process_decision(
                pool,
                tenant_id=tid,
                process_id=pid,
                actor="sdm:scale",
                decision="CUSTOMER_APPROVED",
            )
        outside_ntype = procs_r1[1].model_config_data["node_type"]
        with psycopg.connect(db_endpoints.app_dsn) as conn, conn.cursor() as cur:
            cur.execute("SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);", (tid,))
            cur.execute(
                "SELECT pg_catalog.set_config('graphlode.access_scopes', 'org:default', true);"
            )
            cur.execute(
                "DELETE FROM graphlode_brain.nodes WHERE tenant_id = %s AND node_type = %s;",
                (tid, outside_ntype),
            )
            conn.commit()

        # Run 2: ingest 30 higher-support entity types (support=12 -> 60 new high-support maps)
        batch2_nodes: list[BrainNodeIn] = []
        for t_idx in range(30):
            ntype = f"DeptBravoEntity{t_idx:03d}"
            for n_idx in range(12):
                batch2_nodes.append(
                    BrainNodeIn(
                        node_id=f"b2:{t_idx}:{n_idx}",
                        node_type=ntype,
                        external_id=f"E2-{t_idx}-{n_idx}",
                        display_name=f"{ntype} {n_idx}",
                        attributes={
                            "status": "Open" if n_idx % 2 == 0 else "Closed",
                            "assigned_to": f"q_{n_idx % 2}",
                        },
                        source_system="erp_scale",
                    )
                )
        upsert_brain_bundle(
            pool,
            CanonicalBrainIngestionBundle(
                tenant_id=tid,
                source_system="erp_scale",
                nodes=batch2_nodes,
            ),
            actor="test:scale_b2",
        )

        mine_and_backtest_company_brain(pool, tid, actor="test:mine_r2", run_backtest=False)
        procs_r2 = {p.process_id: p for p in list_process_maps(pool, tid)}
        assert len(procs_r2) == 256
        assert procs_r2[approved_keep_in].status == "CUSTOMER_APPROVED"
        assert procs_r2[approved_outside].status == "CUSTOMER_APPROVED"
        assert "proc_stage_dept_bravo_entity000" in procs_r2
    finally:
        pool.close()
        with psycopg.connect(db_endpoints.control_dsn) as conn, conn.cursor() as cur:
            cur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
            conn.commit()


def test_route_token_rejects_empty_recommended_target() -> None:
    """Prove empty/whitespace recommended_target is rejected on both issue & verify."""
    fp = "c" * 64
    secret = b"non-empty-target-check-secret-32b"
    for empty_target in ("", "   "):
        with pytest.raises(ValueError, match="recommended_target"):
            issue_route_token(
                tenant_id="tenant_alpha",
                route_kind="stage",
                process_id="proc_sales_pipeline_stages",
                recommended_target=empty_target,
                subject_ref="",
                policy_fingerprint_sha256=fp,
                secret=secret,
            )

    # Forged signed token carrying empty `"tgt": ""` MUST also be rejected by verify_route_token
    subkey = hmac.new(secret, b"graphlode-route-token-v1", hashlib.sha256).digest()
    raw_empty_tgt = json.dumps(
        {
            "v": 1,
            "tid": "tenant_alpha",
            "rk": "stage",
            "pid": "proc_sales_pipeline_stages",
            "tgt": "   ",
            "sub": "",
            "fp": fp,
            "exp": 9999999999,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    p_b64 = base64.urlsafe_b64encode(raw_empty_tgt).rstrip(b"=").decode("ascii")
    s_b64 = (
        base64.urlsafe_b64encode(
            hmac.new(subkey, f"glrt1.{p_b64}".encode("ascii"), hashlib.sha256).digest()
        )
        .rstrip(b"=")
        .decode("ascii")
    )
    with pytest.raises(ValueError, match="recommended_target"):
        verify_route_token(f"glrt1.{p_b64}.{s_b64}", tenant_id="tenant_alpha", secret=secret)
