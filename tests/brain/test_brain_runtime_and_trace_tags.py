"""Tests for Company Brain runtime routing, recommendation loop, waiver evidence & trace tags."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import psycopg
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg_pool import ConnectionPool

from graphlode.brain.api import create_brain_router
from graphlode.brain.models import (
    BrainEdgeIn,
    BrainEvidenceDocIn,
    BrainNodeIn,
    CanonicalBrainIngestionBundle,
)
from graphlode.brain.runtime import find_unstructured_waiver_evidence
from graphlode.brain.store import (
    list_mined_rules,
    list_process_maps,
    record_process_decision,
    record_rule_decision,
    upsert_brain_bundle,
)
from graphlode.runtime.vllm_client import VllmChatResponse, VllmTransportError
from graphlode.sandbox.trajectory import TrajectorySink
from scripts.training.build_datasets import build_student_datasets
from scripts.training.hygiene_filter import (
    HygieneConfig,
    convert_brain_trajectories_to_training_rows,
    filter_trajectories,
)
from tests.conftest import DbEndpoints, seed_tenant


class _StubVllmClient:
    """Deterministic vLLM stub proving private <think> never leaks to employees."""

    def __init__(self, *, fail: bool = False) -> None:
        self._fail = fail

    def chat_text(self, **kwargs: Any) -> VllmChatResponse:
        if self._fail:
            raise VllmTransportError("simulated vllm offline")
        return VllmChatResponse(
            content=(
                "<think>secret chain of thought</think>"
                "Verified recommendation: reduce discount to 10%."
            ),
            reasoning_trace="secret chain of thought",
            model="Qwen/Qwen3-8B",
            prompt_tokens=120,
            completion_tokens=45,
            latency_ms=12.5,
        )


def _seed_full_brain_world(pool: ConnectionPool[Any], tid: str) -> None:
    nodes: list[BrainNodeIn] = [
        BrainNodeIn(
            node_id="product:P1",
            node_type="Product",
            external_id="P1",
            display_name="PulseSim Pro",
            attributes={"list_price": 500.0, "description": "circuit simulation platform"},
            source_system="test_crm",
        ),
        BrainNodeIn(
            node_id="issue:I1",
            node_type="Issue",
            external_id="I1",
            display_name="License Activation",
            attributes={"description": "license key fails to activate"},
            source_system="test_crm",
        ),
        BrainNodeIn(
            node_id="territory:T_WEST",
            node_type="Territory",
            external_id="T_WEST",
            display_name="West Region",
            attributes={"states": ["CA", "OR"]},
            source_system="test_crm",
        ),
        BrainNodeIn(
            node_id="user:U_ALICE",
            node_type="User",
            external_id="U_ALICE",
            display_name="Alice Rep",
            attributes={},
            source_system="test_crm",
        ),
        BrainNodeIn(
            node_id="user:U_BOB",
            node_type="User",
            external_id="U_BOB",
            display_name="Bob Support",
            attributes={},
            source_system="test_crm",
        ),
        BrainNodeIn(
            node_id="opportunity:OPP1",
            node_type="Opportunity",
            external_id="OPP1",
            display_name="Acme Deal",
            attributes={"stage_name": "Discovery", "probability": 30.0, "owner_id": "U_ALICE"},
            source_system="test_crm",
        ),
        BrainNodeIn(
            node_id="opportunity:OPP2",
            node_type="Opportunity",
            external_id="OPP2",
            display_name="Beta Deal",
            attributes={"stage_name": "Negotiation", "probability": 80.0, "owner_id": "U_ALICE"},
            source_system="test_crm",
        ),
        BrainNodeIn(
            node_id="quote:Q1",
            node_type="Quote",
            external_id="Q1",
            display_name="Quote Q1",
            attributes={"status": "Accepted", "opportunity_id": "OPP1"},
            source_system="test_crm",
        ),
        BrainNodeIn(
            node_id="case:C1",
            node_type="Case",
            external_id="C1",
            display_name="Activation broken",
            attributes={
                "status": "Closed",
                "owner_id": "U_BOB",
                "issue_id": "I1",
                "product_id": "P1",
                "description": "license activation key error",
            },
            source_system="test_crm",
        ),
    ]
    for i in range(4):
        nodes.append(
            BrainNodeIn(
                node_id=f"lead:L{i}",
                node_type="Lead",
                external_id=f"L{i}",
                display_name=f"Lead {i}",
                attributes={"status": "Converted", "is_converted": False, "owner_id": "U_ALICE"},
                source_system="test_crm",
            )
        )

    edges: list[BrainEdgeIn] = [
        BrainEdgeIn(
            edge_id="e:ut1",
            src_node_id="user:U_ALICE",
            dst_node_id="territory:T_WEST",
            edge_type="IN_TERRITORY",
            source_system="test_crm",
        ),
        BrainEdgeIn(
            edge_id="e:q_opp1",
            src_node_id="quote:Q1",
            dst_node_id="opportunity:OPP1",
            edge_type="FOR_OPPORTUNITY",
            source_system="test_crm",
        ),
        BrainEdgeIn(
            edge_id="e:qli1",
            src_node_id="quote:Q1",
            dst_node_id="product:P1",
            edge_type="QUOTES_PRODUCT",
            attributes={
                "product_id": "P1",
                "quantity": 10.0,
                "discount_pct": 10.0,
                "unit_price": 500.0,
                "total_price": 4500.0,
            },
            source_system="test_crm",
        ),
    ]
    docs: list[BrainEvidenceDocIn] = [
        BrainEvidenceDocIn(
            evidence_id="ev:kb:disc",
            source_system="test_crm",
            doc_type="KnowledgeDoc",
            external_id="KB_DISC",
            title="Volume-Based Discounts",
            body_text=(
                "Standard tiers: 5% discount for orders of at least 5 units. "
                "10% discount for orders of at least 10 units."
            ),
            is_internal_only=True,
        ),
        BrainEvidenceDocIn(
            evidence_id="ev:kb:comp1",
            source_system="test_crm",
            doc_type="KnowledgeDoc",
            external_id="KB_COMP1",
            title="Competitor: NanoDesign Systems",
            body_text="Internal competitor dossier.",
            is_internal_only=True,
        ),
        BrainEvidenceDocIn(
            evidence_id="ev:email:waiver1",
            source_system="test_crm",
            doc_type="EmailMessage",
            external_id="EM_1",
            title="Competing offer from NanoDesign Systems",
            body_text="Customer received a competing offer price match quote at 20% discount.",
            linked_node_id="opportunity:OPP1",
            metadata={"author_is_internal_staff": True},
            is_internal_only=True,
        ),
        BrainEvidenceDocIn(
            evidence_id="ev:task:1",
            source_system="test_crm",
            doc_type="TaskNote",
            external_id="TK1",
            title="Identify solution alignments and discovery call",
            body_text="",
            linked_node_id="opportunity:OPP1",
            is_internal_only=True,
        ),
        BrainEvidenceDocIn(
            evidence_id="ev:task:2",
            source_system="test_crm",
            doc_type="TaskNote",
            external_id="TK2",
            title="Hold negotiation meeting and finalize contract pricing",
            body_text="",
            linked_node_id="opportunity:OPP2",
            is_internal_only=True,
        ),
    ]
    upsert_brain_bundle(
        pool,
        CanonicalBrainIngestionBundle(
            tenant_id=tid,
            source_system="test_crm",
            nodes=nodes,
            edges=edges,
            evidence_docs=docs,
        ),
        actor="test:seed",
    )


def test_brain_runtime_routing_recommend_and_student_trace_pipeline(
    db_endpoints: DbEndpoints,
    tmp_path: Path,
) -> None:
    """Prove end-to-end: mine -> route -> recommend -> TrajectorySink -> AM-Distill."""
    tid = f"brrt_{uuid.uuid4().hex[:8]}"
    token = "i" * 40
    sidecar = "s" * 40
    sink = TrajectorySink(runtime_dir=tmp_path)

    pool = ConnectionPool(conninfo=db_endpoints.app_dsn, min_size=1, max_size=4, open=True)
    try:
        with psycopg.connect(db_endpoints.app_dsn) as conn, conn.cursor() as cur:
            seed_tenant(cur, tenant_id=tid)
            conn.commit()

        _seed_full_brain_world(pool, tid)

        app = FastAPI()
        app.include_router(
            create_brain_router(
                pool=pool,
                internal_rpc_token=token,
                ingest_sidecar_token=sidecar,
                trajectory_sink=sink,
                vllm_client=_StubVllmClient(),  # type: ignore[arg-type]
            )
        )
        client = TestClient(app)
        hdrs = {"X-Graphlode-Internal-Token": token}

        # 1. Headless POST /rpc/v1/brain/mine_and_backtest
        m_resp = client.post(
            "/rpc/v1/brain/mine_and_backtest",
            headers=hdrs,
            json={"tenant_id": tid, "run_backtest": True},
        )
        assert m_resp.status_code == 200, m_resp.text
        m_body = m_resp.json()
        assert m_body["rules_upserted"] >= 2
        assert m_body["processes_upserted"] >= 3

        # Approve all mined rules & process maps
        for r in list_mined_rules(pool, tid):
            record_rule_decision(
                pool,
                tenant_id=tid,
                rule_id=r.rule_id,
                actor="sdm:test",
                decision="CUSTOMER_APPROVED",
            )
        for p in list_process_maps(pool, tid):
            record_process_decision(
                pool,
                tenant_id=tid,
                process_id=p.process_id,
                actor="sdm:test",
                decision="CUSTOMER_APPROVED",
            )

        # 2. Process-map execution API: Lead, Case, and Stage routing
        lead_resp = client.post(
            "/rpc/v1/brain/route",
            headers=hdrs,
            json={"tenant_id": tid, "route_kind": "lead", "region": "CA"},
        )
        assert lead_resp.status_code == 200
        lead_data = lead_resp.json()
        assert lead_data["recommended_value"] == "U_ALICE"
        assert "LEVEL_3_PROCESS_HANDOFF" in lead_data["trace_tags"]["sop_levels"]
        assert len(lead_data["caveats"]) >= 1

        case_resp = client.post(
            "/rpc/v1/brain/route",
            headers=hdrs,
            json={
                "tenant_id": tid,
                "route_kind": "case",
                "query": "Customer has a PulseSim Pro license key activation failure",
            },
        )
        assert case_resp.status_code == 200
        assert case_resp.json()["recommended_value"] == "U_BOB"

        stage_resp = client.post(
            "/rpc/v1/brain/route",
            headers=hdrs,
            json={
                "tenant_id": tid,
                "route_kind": "stage",
                "recorded_stage": "Discovery",
                "task_subjects": ["Hold negotiation meeting and finalize contract pricing"],
                "margin_threshold": 0.5,
            },
        )
        assert stage_resp.status_code == 200
        stage_data = stage_resp.json()
        assert stage_data["mismatch"] is True
        assert stage_data["recommended_value"] == "Negotiation"

        # 3. Unstructured Tier-2 waiver evidence surfaced via parent FOR_OPPORTUNITY edge
        waivers = find_unstructured_waiver_evidence(pool, tid, entity_node_id="quote:Q1")
        assert len(waivers) == 1
        assert waivers[0].evidence_id == "ev:email:waiver1"
        assert waivers[0].author_is_internal_staff is True

        # 4. Governed recommendation loop: Attempt 0 BLOCKED -> Attempt 1 PASSED (same episode)
        ep_id = "ep_quote_recovery_1"
        rec_blocked = client.post(
            "/rpc/v1/brain/recommend",
            headers=hdrs,
            json={
                "tenant_id": tid,
                "query": "Approve 25% discount on 10 units of PulseSim Pro for quote Q1",
                "proposed_payload": {
                    "node_id": "quote:Q1",
                    "line_items": [
                        {
                            "product_id": "P1",
                            "quantity": 10,
                            "discount_pct": 25.0,
                            "unit_price": 500.0,
                        }
                    ],
                },
                "episode_id": ep_id,
                "attempt_index": 0,
            },
        )
        assert rec_blocked.status_code == 200, rec_blocked.text
        rb = rec_blocked.json()
        assert rb["allowed"] is False
        assert "<think>" not in rb["recommendation_text"]
        assert "secret chain of thought" not in rb["recommendation_text"]
        assert rb["used_llm"] is True
        assert "volume_discount_cap" in rb["trace_tags"]["rule_tags"]
        assert "CB_TIERED_CAP_EXCEEDED" in rb["trace_tags"]["violation_codes"]
        assert len(rb["waiver_candidates"]) == 1

        rec_ok = client.post(
            "/rpc/v1/brain/recommend",
            headers=hdrs,
            json={
                "tenant_id": tid,
                "query": "Approve 10% discount on 10 units of PulseSim Pro for quote Q1",
                "proposed_payload": {
                    "node_id": "quote:Q1",
                    "line_items": [
                        {
                            "product_id": "P1",
                            "quantity": 10,
                            "discount_pct": 10.0,
                            "unit_price": 500.0,
                        }
                    ],
                },
                "episode_id": ep_id,
                "attempt_index": 1,
            },
        )
        assert rec_ok.status_code == 200
        assert rec_ok.json()["allowed"] is True

        # 5. Also verify /rpc/v1/brain/verify logs clean episode when record_trace=True
        ver_clean = client.post(
            "/rpc/v1/brain/verify",
            headers=hdrs,
            json={
                "tenant_id": tid,
                "payload": {
                    "line_items": [
                        {
                            "product_id": "P1",
                            "quantity": 5,
                            "discount_pct": 5.0,
                            "unit_price": 500.0,
                        }
                    ]
                },
                "rule_tags": ["volume_discount_cap"],
                "episode_id": "ep_quote_clean_2",
                "record_trace": True,
                "user_query": "Quote 5 units at 5%",
            },
        )
        assert ver_clean.status_code == 200
        assert ver_clean.json()["allowed"] is True
        assert ver_clean.json()["trace_tags"]["rule_tags"] == ["volume_discount_cap"]

        # 6. Prove closed loop: TrajectorySink -> AM-Distill hygiene -> Arm 3a/3b datasets!
        t_dir = tmp_path / ".graphlode" / "runtime" / "trajectories" / tid
        raw_lines = [
            json.loads(line)
            for p in sorted(t_dir.glob("*.jsonl"))
            for line in p.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        assert len(raw_lines) == 3

        training_rows = convert_brain_trajectories_to_training_rows(raw_lines)
        assert len(training_rows) == 2
        kept, report = filter_trajectories(training_rows, HygieneConfig())
        assert len(kept) == 2
        assert report["kept_recovery_count"] == 1
        assert report["kept_clean_count"] == 1
        assert report["kept_code_distribution"]["volume_discount_cap"] == 1

        ds_stats = build_student_datasets(training_rows, out_dir=tmp_path / "student_ds")
        assert ds_stats["arm3a_golden_rows"] == 2
        assert ds_stats["arm3b_dfsdt_rows"] == 2
        assert ds_stats["rule_tag_distribution"]["volume_discount_cap"] == 2

        # 7. Verify vLLM transport outage degrades cleanly to deterministic SAVEPOINT recommendation
        app_fallback = FastAPI()
        app_fallback.include_router(
            create_brain_router(
                pool=pool,
                internal_rpc_token=token,
                ingest_sidecar_token=sidecar,
                vllm_client=_StubVllmClient(fail=True),  # type: ignore[arg-type]
            )
        )
        fb_client = TestClient(app_fallback)
        fb_resp = fb_client.post(
            "/rpc/v1/brain/recommend",
            headers=hdrs,
            json={
                "tenant_id": tid,
                "query": "Check 5 units at 5%",
                "proposed_payload": {
                    "line_items": [
                        {
                            "product_id": "P1",
                            "quantity": 5,
                            "discount_pct": 5.0,
                            "unit_price": 500.0,
                        }
                    ]
                },
            },
        )
        assert fb_resp.status_code == 200
        assert fb_resp.json()["used_llm"] is False
        assert "APPROVED BY SAVEPOINT" in fb_resp.json()["recommendation_text"]
    finally:
        pool.close()
        with psycopg.connect(db_endpoints.control_dsn) as conn, conn.cursor() as cur:
            cur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
            conn.commit()
