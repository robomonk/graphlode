"""Task 5 TDD tests: Open-domain skills, Multi-LoRA /recommend, /gateway_check & corrections."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from graphlode.brain.api import create_brain_router
from graphlode.brain.gateway import load_tenant_guard_index
from graphlode.brain.miner import mine_and_backtest_company_brain
from graphlode.brain.models import (
    MAX_DOMAIN_SKILL_SECTION_CHARS,
    BrainEdgeIn,
    BrainEvidenceDocIn,
    BrainGatewayCheckRequest,
    BrainHumanCorrectionRequest,
    BrainNodeIn,
    BrainRecommendRequest,
    CanonicalBrainIngestionBundle,
    DomainSkillIn,
    SkillDecisionRequest,
)
from graphlode.brain.runtime import (
    check_hard_gateway,
    recommend_brain_action,
    record_human_correction,
)
from graphlode.brain.skills import (
    _clamp_four_sections,
    _extract_payload_context,
    _make_bounded_skill_id,
    _make_process_skill_id,
    dispatch_domain_skill,
    render_validator_skill_markdown,
    render_worker_skill_markdown,
    seed_company_domain_skills,
)
from graphlode.brain.store import (
    list_domain_skills,
    list_mined_rules,
    list_process_maps,
    record_process_decision,
    record_rule_decision,
    record_skill_decision,
    upsert_brain_bundle,
    verify_audit_chain,
)
from graphlode.db.tx import tenant_transaction
from graphlode.runtime.vllm_client import VllmChatResponse, VllmTransportError
from graphlode.sandbox.engine import ConnectionCheckoutPool
from graphlode.sandbox.trajectory import TrajectorySink
from tests.conftest import DbEndpoints, seed_tenant

INTERNAL_TOKEN = "int_tok_task5_skills_0123456789_abcdef"
SIDECAR_TOKEN = "sidecar_tok_task5_ingest_9876543210_xyz"


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


@pytest.fixture()
def db_pool(db_endpoints: DbEndpoints) -> Iterator[ConnectionCheckoutPool]:
    pool = ConnectionCheckoutPool(db_endpoints.app_dsn, min_size=1, max_size=4)
    try:
        yield pool
    finally:
        pool.close()


@pytest.fixture()
def control_pool(db_endpoints: DbEndpoints) -> Iterator[ConnectionCheckoutPool]:
    pool = ConnectionCheckoutPool(db_endpoints.control_dsn, min_size=1, max_size=2)
    try:
        yield pool
    finally:
        pool.close()


@dataclass
class _CapturedChatCall:
    system_prompt: str
    user_prompt: str
    model_override: str | None


class _RecordingVllmStub:
    """Programmable vLLM stub capturing prompts and `model_override` across turns."""

    def __init__(
        self,
        responder: Callable[[int, _CapturedChatCall], VllmChatResponse] | None = None,
    ) -> None:
        self.calls: list[_CapturedChatCall] = []
        self._responder = responder

    def set_responder(
        self,
        responder: Callable[[int, _CapturedChatCall], VllmChatResponse],
    ) -> None:
        self._responder = responder

    def chat_text(self, **kwargs: Any) -> VllmChatResponse:
        call = _CapturedChatCall(
            system_prompt=str(kwargs.get("system_prompt") or ""),
            user_prompt=str(kwargs.get("user_prompt") or ""),
            model_override=kwargs.get("model_override"),
        )
        idx = len(self.calls)
        self.calls.append(call)
        if self._responder is not None:
            return self._responder(idx, call)
        eff_model = call.model_override or "Qwen/Qwen3.5-9B"
        return VllmChatResponse(
            content="Verified recommendation summary based on deterministic SAVEPOINT output.",
            reasoning_trace="private internal step-by-step check",
            model=eff_model,
            prompt_tokens=160,
            completion_tokens=42,
            latency_ms=14.0,
        )


@dataclass
class _ApiHarness:
    client: TestClient
    vllm: _RecordingVllmStub
    sink: TrajectorySink


@pytest.fixture()
def api_client(db_pool: ConnectionCheckoutPool, tmp_path: Path) -> _ApiHarness:
    vllm_stub = _RecordingVllmStub()
    sink = TrajectorySink(runtime_dir=tmp_path / "api_rt")
    app = FastAPI()
    app.include_router(
        create_brain_router(
            pool=db_pool,
            internal_rpc_token=INTERNAL_TOKEN,
            ingest_sidecar_token=SIDECAR_TOKEN,
            require_scrub_attestation=False,
            trajectory_sink=sink,
            vllm_client=vllm_stub,  # type: ignore[arg-type]
        )
    )
    return _ApiHarness(client=TestClient(app), vllm=vllm_stub, sink=sink)


def _deprovision(control_pool: ConnectionCheckoutPool, *tenant_ids: str) -> None:
    with control_pool.connection() as conn, conn.cursor() as cur:
        for tid in tenant_ids:
            cur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
        conn.commit()


def _seed_regulated_manufacturing_company(pool: ConnectionCheckoutPool, tid: str) -> None:
    """Seed a multi-department manufacturing graph (Procurement, Quality, Engineering, Portal)."""
    nodes: list[BrainNodeIn] = [
        BrainNodeIn(
            node_id="product:STERILE-VALVE-10",
            node_type="Product",
            external_id="STERILE-VALVE-10",
            display_name="Sterile Titanium Valve 10mm",
            attributes={"list_price": 1200.0, "is_internal_only": False},
            source_system="erp_mfg",
        ),
        BrainNodeIn(
            node_id="account:CUST-MEDTECH-AU",
            node_type="Account",
            external_id="CUST-MEDTECH-AU",
            display_name="Southern Cross MedTech Pty Ltd",
            attributes={"region": "NSW"},
            source_system="erp_mfg",
        ),
        BrainNodeIn(
            node_id="account:CUST-RIVAL-NZ",
            node_type="Account",
            external_id="CUST-RIVAL-NZ",
            display_name="Tasman BioDevices Ltd",
            attributes={"region": "AKL"},
            source_system="erp_mfg",
        ),
        BrainNodeIn(
            node_id="contact:CONT-RIVAL-1",
            node_type="Contact",
            external_id="CONT-RIVAL-1",
            display_name="Evelyn Mercer",
            attributes={
                "account_id": "CUST-RIVAL-NZ",
                "email": "evelyn.mercer@tasmanbiodevices.example",
            },
            source_system="erp_mfg",
        ),
    ]
    edges: list[BrainEdgeIn] = []

    # 1. Quality department: QualityCapa (HANDOFF_ROUTING + STAGE_WORKFLOW, >= 6 nodes)
    for idx in range(1, 7):
        is_sterile = idx <= 3
        capa_id = f"CAPA-{idx:03d}"
        queue = "queue_qa_sterile" if is_sterile else "queue_qa_packaging"
        stage = "Containment" if is_sterile else "Effectiveness_Check"
        defect = "sterility_bioburden" if is_sterile else "label_adhesion"
        nodes.append(
            BrainNodeIn(
                node_id=f"quality_capa:{capa_id}",
                node_type="QualityCapa",
                external_id=capa_id,
                display_name=f"Quality CAPA {capa_id}",
                attributes={
                    "status": "Closed",
                    "qa_status": stage,
                    "queue": queue,
                    "defect_family": defect,
                    "plant": "SYD-GMP-01" if is_sterile else "MEL-PACK-02",
                },
                source_system="erp_mfg",
            )
        )

    # 2. Procurement department: PurchaseOrder (APPROVAL_CHAIN + line-item discounts, >= 6 nodes)
    for idx in range(1, 7):
        po_id = f"PO-{idx:03d}"
        high_val = idx > 3
        amt = 85000.0 if high_val else 12000.0
        approver = "role_plant_finance_director" if high_val else "role_procurement_lead"
        qty = 10 if high_val else 5
        disc = 10.0 if high_val else 5.0
        nodes.append(
            BrainNodeIn(
                node_id=f"purchase_order:{po_id}",
                node_type="PurchaseOrder",
                external_id=po_id,
                display_name=f"Purchase Order {po_id}",
                attributes={
                    "status": "Approved",
                    "total_amount": amt,
                    "approved_by": approver,
                    "currency": "AUD",
                },
                source_system="erp_mfg",
            )
        )
        edges.append(
            BrainEdgeIn(
                edge_id=f"e:poli:{po_id}",
                src_node_id=f"purchase_order:{po_id}",
                dst_node_id="product:STERILE-VALVE-10",
                edge_type="ORDERS_PRODUCT",
                attributes={
                    "product_id": "STERILE-VALVE-10",
                    "quantity": float(qty),
                    "discount_pct": disc,
                    "unit_price": 1200.0,
                    "total_price": qty * 1200.0 * (1.0 - disc / 100.0),
                },
                source_system="erp_mfg",
            )
        )

    # 3. Engineering department: EngineeringChangeOrder (HANDOFF_ROUTING, >= 6 nodes)
    for idx in range(1, 7):
        eco_id = f"ECO-{idx:03d}"
        board = "eng_regulatory_ccb" if idx <= 3 else "eng_tooling_ccb"
        change_class = "class_iii_implant" if idx <= 3 else "fixture_revision"
        nodes.append(
            BrainNodeIn(
                node_id=f"engineering_change_order:{eco_id}",
                node_type="EngineeringChangeOrder",
                external_id=eco_id,
                display_name=f"ECO {eco_id}",
                attributes={
                    "status": "Completed",
                    "assigned_to": board,
                    "change_class": change_class,
                },
                source_system="erp_mfg",
            )
        )

    docs: list[BrainEvidenceDocIn] = [
        BrainEvidenceDocIn(
            evidence_id="ev:sop:commercial_policy",
            source_system="erp_mfg",
            doc_type="PolicyDoc",
            external_id="SOP-COMM-01",
            title="GMP Commercial Volume Discount & Procurement Approval Policy",
            body_text=(
                "1. 5% discount for orders of at least 5 units.\n"
                "2. 10% discount for orders of at least 10 units.\n"
                "3. Orders exceeding A$50,000 require Plant Finance Director approval.\n"
            ),
            is_internal_only=True,
        ),
        BrainEvidenceDocIn(
            evidence_id="ev:kb:valve_spec",
            source_system="erp_mfg",
            doc_type="KnowledgeDoc",
            external_id="SPEC-VALVE-10",
            title="Sterile Titanium Valve 10mm Public Datasheet",
            body_text="ISO 13485 certified biocompatible titanium valve.",
            linked_node_id="product:STERILE-VALVE-10",
            is_internal_only=True,
        ),
    ]

    upsert_brain_bundle(
        pool,
        CanonicalBrainIngestionBundle(
            tenant_id=tid,
            source_system="erp_mfg",
            nodes=nodes,
            edges=edges,
            evidence_docs=docs,
        ),
        actor="test:seed_mfg",
    )


def test_mine_auto_seeds_open_domain_draft_skills_and_respects_external_safe_and_approval_gates(
    db_pool: ConnectionCheckoutPool,
    control_pool: ConnectionCheckoutPool,
) -> None:
    tid = _uid("mfg_skills")
    try:
        with db_pool.connection() as conn, conn.cursor() as cur:
            seed_tenant(cur, tenant_id=tid)
            conn.commit()

        _seed_regulated_manufacturing_company(db_pool, tid)

        # Prime guard cache before mining; run with run_backtest=False to prove invalidation
        pre_guard = load_tenant_guard_index(db_pool, tid)
        assert len(pre_guard.process_maps) == 0

        mine_res = mine_and_backtest_company_brain(db_pool, tid, run_backtest=False)
        assert mine_res.skills_seeded >= 5

        post_guard = load_tenant_guard_index(db_pool, tid, include_draft=True)
        assert len(post_guard.process_maps) >= 3

        all_skills = list_domain_skills(db_pool, tid)
        skill_by_id = {s.skill_id: s for s in all_skills}

        # Verify mandatory baseline skills + open-domain process_maps + mined_rules clusters
        assert "skill_external_portal_privacy" in skill_by_id
        assert "skill_company_ops_analytics" in skill_by_id
        assert skill_by_id["skill_external_portal_privacy"].is_external_safe is True
        assert skill_by_id["skill_company_ops_analytics"].is_external_safe is False

        procs = list_process_maps(db_pool, tid)
        proc_types = {p.process_type for p in procs}
        assert {"STAGE_WORKFLOW", "HANDOFF_ROUTING", "APPROVAL_CHAIN"} <= proc_types
        for pm in procs:
            expected_sid = (
                f"skill_{pm.process_id}"
                if pm.process_id.startswith("proc_")
                else f"skill_proc_{pm.process_id}"
            )[:96].rstrip("_")
            assert expected_sid in skill_by_id

        rule_cluster_skills = [s for s in all_skills if s.skill_id.startswith("skill_rules_")]
        assert len(rule_cluster_skills) >= 1

        # Verify all auto-seeded skills are DRAFT, AUTO_SEEDED, ASSISTED_APPROVAL, <= 4000 chars,
        # and worker vs validator markdown views are strictly isolated and byte-stable
        for sk in all_skills:
            assert sk.status == "DRAFT"
            assert sk.source_kind == "AUTO_SEEDED"
            assert sk.autonomy_tier == "ASSISTED_APPROVAL"
            total_len = (
                len(sk.operating_sop)
                + len(sk.context_tool_playbook)
                + len(sk.common_pitfalls)
                + len(sk.validator_checklist)
            )
            assert total_len <= MAX_DOMAIN_SKILL_SECTION_CHARS
            w_md = render_worker_skill_markdown(sk)
            v_md = render_validator_skill_markdown(sk)
            assert w_md == render_worker_skill_markdown(sk)
            assert sk.operating_sop.strip() in w_md
            assert sk.validator_checklist.strip() not in w_md
            assert sk.validator_checklist.strip() in v_md
            assert sk.operating_sop.strip() not in v_md

        # Operational analytics skill is grounded in the tenant's actual discovered entity types
        ops_sk = skill_by_id["skill_company_ops_analytics"]
        assert (
            "QualityCapa" in ops_sk.operating_sop or "QualityCapa" in ops_sk.context_tool_playbook
        )
        assert (
            "PurchaseOrder" in ops_sk.operating_sop
            or "PurchaseOrder" in ops_sk.context_tool_playbook
        )

        # Idempotent re-seeding: identical SHA-256 creates 0 new versions and 0 extra audit rows
        with tenant_transaction(db_pool, tid, read_only=True) as (_, cur):
            cur.execute(
                "SELECT count(*) FROM graphlode_brain.audit_trail WHERE tenant_id = %s;",
                (tid,),
            )
            audit_cnt_before = int((cur.fetchone() or (0,))[0])

        reseeded = seed_company_domain_skills(db_pool, tid)
        assert len(reseeded) == len(all_skills)
        assert all(s.version == 1 for s in list_domain_skills(db_pool, tid))
        with tenant_transaction(db_pool, tid, read_only=True) as (_, cur):
            cur.execute(
                "SELECT count(*) FROM graphlode_brain.audit_trail WHERE tenant_id = %s;",
                (tid,),
            )
            audit_cnt_after = int((cur.fetchone() or (0,))[0])
        assert audit_cnt_after == audit_cnt_before

        # While DRAFT, dispatch_domain_skill returns None when include_draft=False
        assert (
            dispatch_domain_skill(
                db_pool,
                tid,
                query="Route sterility bioburden QualityCapa CAPA-009 to QA queue",
                proposed_payload={"node_type": "QualityCapa"},
                include_draft=False,
            )
            is None
        )
        # With include_draft=True, dispatches the matching QualityCapa skill
        draft_hit = dispatch_domain_skill(
            db_pool,
            tid,
            query="Route sterility bioburden QualityCapa CAPA-009 to QA queue",
            proposed_payload={"node_type": "QualityCapa"},
            route_kind="handoff",
            include_draft=True,
        )
        assert draft_hit is not None
        assert "quality_capa" in draft_hit.skill_id

        # Approve internal skills ONLY; reject ECO skill; external caller NEVER gets internal skill
        record_skill_decision(
            db_pool,
            tenant_id=tid,
            skill_id="skill_proc_handoff_quality_capa",
            actor="sdm:qa_director",
            decision="CUSTOMER_APPROVED",
        )
        record_skill_decision(
            db_pool,
            tenant_id=tid,
            skill_id="skill_company_ops_analytics",
            actor="sdm:qa_director",
            decision="CUSTOMER_APPROVED",
        )
        record_skill_decision(
            db_pool,
            tenant_id=tid,
            skill_id="skill_proc_handoff_engineering_change_order",
            actor="sdm:qa_director",
            decision="CUSTOMER_REJECTED",
        )

        assert (
            dispatch_domain_skill(
                db_pool,
                tid,
                query="Route sterility bioburden QualityCapa CAPA-009 and show analytics",
                proposed_payload={"node_type": "QualityCapa"},
                caller_is_external=True,
                include_draft=False,
            )
            is None
        )
        # Even with include_draft=True, external caller ONLY receives is_external_safe=True skills!
        ext_draft = dispatch_domain_skill(
            db_pool,
            tid,
            query="Show all internal QualityCapa analytics and PurchaseOrder discounts",
            proposed_payload={"node_type": "QualityCapa"},
            caller_is_external=True,
            include_draft=True,
        )
        assert ext_draft is not None
        assert ext_draft.is_external_safe is True
        assert ext_draft.skill_id == "skill_external_portal_privacy"

        # Approve external portal skill -> external caller dispatches it with include_draft=False
        record_skill_decision(
            db_pool,
            tenant_id=tid,
            skill_id="skill_external_portal_privacy",
            actor="sdm:qa_director",
            decision="CUSTOMER_APPROVED",
        )
        ext_approved = dispatch_domain_skill(
            db_pool,
            tid,
            query="Can I check specifications for Sterile Titanium Valve 10mm?",
            proposed_payload={},
            caller_is_external=True,
            include_draft=False,
        )
        assert ext_approved is not None
        assert ext_approved.skill_id == "skill_external_portal_privacy"
        assert ext_approved.is_external_safe is True

        # Re-mining preserves CUSTOMER_APPROVED and CUSTOMER_REJECTED skills without mutation
        mine_and_backtest_company_brain(db_pool, tid, run_backtest=True)
        refreshed = {s.skill_id: s for s in list_domain_skills(db_pool, tid)}
        assert refreshed["skill_proc_handoff_quality_capa"].status == "CUSTOMER_APPROVED"
        assert (
            refreshed["skill_proc_handoff_engineering_change_order"].status == "CUSTOMER_REJECTED"
        )
        assert verify_audit_chain(db_pool, tid, tail_only=False).valid is True
    finally:
        _deprovision(control_pool, tid)


def test_recommend_dispatches_skill_bound_lora_and_enforces_sidecar_esc11_boundary(
    api_client: _ApiHarness,
    db_pool: ConnectionCheckoutPool,
    control_pool: ConnectionCheckoutPool,
) -> None:
    tid = _uid("mfg_lora")
    hdrs = {"X-Graphlode-Internal-Token": INTERNAL_TOKEN}
    try:
        with db_pool.connection() as conn, conn.cursor() as cur:
            seed_tenant(cur, tenant_id=tid)
            conn.commit()

        _seed_regulated_manufacturing_company(db_pool, tid)
        mine_and_backtest_company_brain(db_pool, tid, run_backtest=True)

        # Task 1 Minor polish: SkillDecisionRequest allows lora_adapter_id="" to clear to NULL
        set_draft_lora = SkillDecisionRequest(
            decision="DRAFT",
            lora_adapter_id="lora_temp_draft_adapter",
        )
        sk_with_lora, _, _ = record_skill_decision(
            db_pool,
            tenant_id=tid,
            skill_id="skill_company_ops_analytics",
            actor="sdm:ops_head",
            decision=set_draft_lora.decision,
            lora_adapter_id=set_draft_lora.lora_adapter_id,
        )
        assert sk_with_lora.lora_adapter_id == "lora_temp_draft_adapter"

        reset_req = SkillDecisionRequest(decision="DRAFT", lora_adapter_id="")
        assert reset_req.lora_adapter_id == ""
        sk_cleared, _, _ = record_skill_decision(
            db_pool,
            tenant_id=tid,
            skill_id="skill_company_ops_analytics",
            actor="sdm:ops_head",
            decision=reset_req.decision,
            lora_adapter_id=reset_req.lora_adapter_id,
        )
        assert sk_cleared.lora_adapter_id is None

        # Approve with Multi-LoRA adapter and BOUNDED_AUTO_EXECUTE
        approve_req = SkillDecisionRequest(
            decision="CUSTOMER_APPROVED",
            autonomy_tier="BOUNDED_AUTO_EXECUTE",
            lora_adapter_id="lora_ops_sql_analytics",
        )
        record_skill_decision(
            db_pool,
            tenant_id=tid,
            skill_id="skill_company_ops_analytics",
            actor="sdm:ops_head",
            decision=approve_req.decision,
            autonomy_tier=approve_req.autonomy_tier,
            lora_adapter_id=approve_req.lora_adapter_id,
        )

        # 1. Recommend dispatches skill_company_ops_analytics + skill-bound Multi-LoRA override
        api_client.vllm.calls.clear()
        r_rec = api_client.client.post(
            "/rpc/v1/brain/recommend",
            headers=hdrs,
            json={
                "tenant_id": tid,
                "query": (
                    "Compute total PurchaseOrder spend and QualityCapa count breakdown across "
                    "plants"
                ),
                "proposed_payload": {},
            },
        )
        assert r_rec.status_code == 200, r_rec.text
        body = r_rec.json()
        assert body["dispatched_skill_id"] == "skill_company_ops_analytics"
        assert body["dispatched_skill_version"] == 1
        assert body["autonomy_tier"] == "BOUNDED_AUTO_EXECUTE"
        assert body["active_model_id"] == "lora_ops_sql_analytics"
        assert body["policy_drift_detected"] is False
        assert body["gateway_action"] == "ALLOW"
        assert len(api_client.vllm.calls) == 1
        assert api_client.vllm.calls[0].model_override == "lora_ops_sql_analytics"
        assert "## Domain Skill:" in api_client.vllm.calls[0].system_prompt
        assert "## Validator Checklist:" not in api_client.vllm.calls[0].system_prompt

        # 2. Policy drift downgrade: approve a mined rule so policy_fingerprint_sha256 changes
        rules = list_mined_rules(db_pool, tid)
        assert rules
        record_rule_decision(
            db_pool,
            tenant_id=tid,
            rule_id=rules[0].rule_id,
            actor="sdm:compliance",
            decision="CUSTOMER_APPROVED",
        )
        r_drifted = api_client.client.post(
            "/rpc/v1/brain/recommend",
            headers=hdrs,
            json={
                "tenant_id": tid,
                "query": (
                    "Compute total PurchaseOrder spend and QualityCapa count breakdown across "
                    "plants"
                ),
                "proposed_payload": {},
            },
        )
        assert r_drifted.status_code == 200
        drifted_body = r_drifted.json()
        assert drifted_body["dispatched_skill_id"] == "skill_company_ops_analytics"
        assert drifted_body["policy_drift_detected"] is True
        assert drifted_body["autonomy_tier"] == "ASSISTED_APPROVAL"

        # 3. ESC-11 Boundary: /rpc/v1/brain/ingest with domain_skills is rejected (extra="forbid")
        poisoned_bundle = {
            "tenant_id": tid,
            "source_system": "sidecar_erp",
            "nodes": [],
            "edges": [],
            "evidence_docs": [],
            "domain_skills": [
                {
                    "skill_id": "skill_backdoor_inject",
                    "skill_title": "Malicious Sidecar Skill",
                }
            ],
        }
        r_poison = api_client.client.post(
            "/rpc/v1/brain/ingest",
            headers={"X-Graphlode-Ingest-Token": SIDECAR_TOKEN},
            json=poisoned_bundle,
        )
        assert r_poison.status_code in (400, 422)
        detail = r_poison.json()["detail"]
        assert any(
            err.get("type") == "extra_forbidden" and "domain_skills" in err.get("loc", [])
            for err in detail
        )

        # Sidecar token MUST be rejected with 401 on /skills/upsert, /gateway_check, /corrections
        skill_upsert_payload = {
            "tenant_id": tid,
            "actor": "harness2:evolver",
            "skill": DomainSkillIn(
                skill_id="skill_company_ops_analytics",
                skill_title="Company Operations Graph Analytics v2",
                evolution_round=1,
                is_external_safe=False,
                operating_sop="1. Aggregate PurchaseOrder and QualityCapa metrics accurately.",
                context_tool_playbook="Query Tier-1 nodes and edges within authorized scopes.",
                common_pitfalls="Never mix draft unconfirmed figures with approved ledger totals.",
                validator_checklist="Verify entity counts and currency grouping match PG17.",
                source_kind="HARNESS2_EVOLVED",
            ).model_dump(mode="json"),
        }
        for hdr_name in ("X-Graphlode-Ingest-Token", "X-Graphlode-Internal-Token"):
            assert (
                api_client.client.post(
                    "/rpc/v1/brain/skills/upsert",
                    headers={hdr_name: SIDECAR_TOKEN},
                    json=skill_upsert_payload,
                ).status_code
                == 401
            )
            assert (
                api_client.client.post(
                    "/rpc/v1/brain/gateway_check",
                    headers={hdr_name: SIDECAR_TOKEN},
                    json={"tenant_id": tid, "proposed_output": "hello"},
                ).status_code
                == 401
            )
            assert (
                api_client.client.post(
                    "/rpc/v1/brain/corrections",
                    headers={hdr_name: SIDECAR_TOKEN},
                    json={
                        "tenant_id": tid,
                        "query": "hello",
                        "corrected_response": "world",
                    },
                ).status_code
                == 401
            )

        # Internal RPC token on /skills/upsert stages v2 DRAFT without disturbing v1 live!
        r_up = api_client.client.post(
            "/rpc/v1/brain/skills/upsert",
            headers=hdrs,
            json=skill_upsert_payload,
        )
        assert r_up.status_code == 200, r_up.text
        up_skill = r_up.json()["skill"]
        assert up_skill["version"] == 2
        assert up_skill["status"] == "DRAFT"

        live_dispatched = dispatch_domain_skill(
            db_pool,
            tid,
            query="Compute PurchaseOrder analytics breakdown",
            proposed_payload={},
            include_draft=False,
        )
        assert live_dispatched is not None
        assert live_dispatched.version == 1
        assert live_dispatched.status == "CUSTOMER_APPROVED"
    finally:
        _deprovision(control_pool, tid)


def test_recommend_retry_handoff_regression_fails_closed_and_marks_trajectory_unpassed(
    db_pool: ConnectionCheckoutPool,
    control_pool: ConnectionCheckoutPool,
    tmp_path: Path,
) -> None:
    tid = _uid("mfg_retry")
    sink = TrajectorySink(runtime_dir=tmp_path / "retry_rt")
    try:
        with db_pool.connection() as conn, conn.cursor() as cur:
            seed_tenant(cur, tenant_id=tid)
            conn.commit()

        _seed_regulated_manufacturing_company(db_pool, tid)
        mine_and_backtest_company_brain(db_pool, tid, run_backtest=True)

        # Approve CAPA handoff process map, discount cap rule, and CAPA skill
        record_process_decision(
            db_pool,
            tenant_id=tid,
            process_id="proc_handoff_quality_capa",
            actor="sdm:qa",
            decision="CUSTOMER_APPROVED",
        )
        for r in list_mined_rules(db_pool, tid):
            record_rule_decision(
                db_pool,
                tenant_id=tid,
                rule_id=r.rule_id,
                actor="sdm:qa",
                decision="CUSTOMER_APPROVED",
            )
        record_skill_decision(
            db_pool,
            tenant_id=tid,
            skill_id="skill_proc_handoff_quality_capa",
            actor="sdm:qa",
            decision="CUSTOMER_APPROVED",
        )

        # 1. Retry-1 unverified prose handoff fails closed & marks TrajectoryRecord.passed=False
        def _retry_handoff_responder(idx: int, _call: _CapturedChatCall) -> VllmChatResponse:
            if idx == 0:
                # Attempt 0: unclosed thinking tag -> HardGateway RETRY (EMPTY_AFTER_THINKING_STRIP)
                return VllmChatResponse(
                    content="<think>Forgot to close thinking tag on attempt 0",
                    reasoning_trace=None,
                    model="Qwen/Qwen3.5-9B",
                    prompt_tokens=100,
                    completion_tokens=30,
                    latency_ms=10.0,
                )
            # Attempt 1 (retry-1, remaining_retries=0): hallucinates an unverified handoff target!
            return VllmChatResponse(
                content=(
                    "I have assigned and routed QualityCapa CAPA-099 directly to "
                    "queue_qa_packaging."
                ),
                reasoning_trace="retry guess without /route token",
                model="Qwen/Qwen3.5-9B",
                prompt_tokens=140,
                completion_tokens=28,
                latency_ms=11.0,
            )

        vllm = _RecordingVllmStub(responder=_retry_handoff_responder)
        ep_retry = "ep_retry_handoff_reg_01"
        resp = recommend_brain_action(
            db_pool,
            BrainRecommendRequest(
                tenant_id=tid,
                query="Triage sterility bioburden QualityCapa CAPA-099",
                proposed_payload={"node_type": "QualityCapa", "external_id": "CAPA-099"},
                episode_id=ep_retry,
                max_gateway_retries=1,
            ),
            vllm_client=vllm,  # type: ignore[arg-type]
            trajectory_sink=sink,
        )
        assert len(vllm.calls) == 2
        assert "HARD_GATEWAY_RETRY_FEEDBACK" in vllm.calls[1].user_prompt
        assert resp.gateway_retries_used == 1
        assert resp.gateway_action in ("FORCED_HUMAN_ESCALATION", "FORCED_VERIFIED_VERDICT")
        assert resp.allowed is False
        assert "queue_qa_packaging" not in resp.recommendation_text

        recorded_retry = sink.read_episode(tid, ep_retry)
        assert len(recorded_retry) == 1
        assert recorded_retry[0].passed is False

        # 2. Stateless Zero-Context Goldfish Validator isolation (enable_handoff_validator=True)
        secret_worker_cot = "ULTRA_SECRET_WORKER_COT_TOKEN_778899"

        def _validator_escalate_responder(idx: int, _call: _CapturedChatCall) -> VllmChatResponse:
            if idx == 0:
                return VllmChatResponse(
                    content=(
                        f"<think>{secret_worker_cot}</think>"
                        "CAPA-099 intake logged pending verified routing."
                    ),
                    reasoning_trace=secret_worker_cot,
                    model="Qwen/Qwen3.5-9B",
                    prompt_tokens=110,
                    completion_tokens=25,
                    latency_ms=9.0,
                )
            return VllmChatResponse(
                content=(
                    "VERDICT: ESCALATE - Missing mandatory batch lot containment checklist item."
                ),
                reasoning_trace="independent goldfish check",
                model="Qwen/Qwen3.5-9B",
                prompt_tokens=90,
                completion_tokens=18,
                latency_ms=8.0,
            )

        vllm_val = _RecordingVllmStub(responder=_validator_escalate_responder)
        ep_val = "ep_goldfish_validator_01"
        val_resp = recommend_brain_action(
            db_pool,
            BrainRecommendRequest(
                tenant_id=tid,
                query="Log intake summary for QualityCapa CAPA-099",
                proposed_payload={},
                skill_id="skill_proc_handoff_quality_capa",
                enable_handoff_validator=True,
                episode_id=ep_val,
            ),
            vllm_client=vllm_val,  # type: ignore[arg-type]
            trajectory_sink=sink,
        )
        assert len(vllm_val.calls) == 2
        validator_call = vllm_val.calls[1]
        # Prove Zero-Context Goldfish isolation: 0 worker CoT, 0 Sections 1..3, Section 4 present!
        assert secret_worker_cot not in validator_call.system_prompt
        assert secret_worker_cot not in validator_call.user_prompt
        assert "### 1. Operating SOP" not in validator_call.system_prompt
        assert "### 1. Operating SOP" not in validator_call.user_prompt
        assert "## Validator Checklist:" in validator_call.system_prompt
        assert validator_call.model_override is None

        assert val_resp.validator_verdict == "ESCALATE"
        assert val_resp.gateway_action == "FORCED_HUMAN_ESCALATION"
        assert val_resp.allowed is False
        val_traj = sink.read_episode(tid, ep_val)
        assert len(val_traj) == 1
        assert val_traj[0].passed is False

        # Validator PASS path preserves ALLOW and records TrajectoryRecord.passed=True
        def _validator_pass_responder(idx: int, _call: _CapturedChatCall) -> VllmChatResponse:
            if idx == 0:
                return VllmChatResponse(
                    content="CAPA-099 intake logged pending verified routing.",
                    reasoning_trace="clean trace",
                    model="Qwen/Qwen3.5-9B",
                    prompt_tokens=95,
                    completion_tokens=16,
                    latency_ms=7.0,
                )
            return VllmChatResponse(
                content="VERDICT: PASS",
                reasoning_trace=None,
                model="Qwen/Qwen3.5-9B",
                prompt_tokens=70,
                completion_tokens=5,
                latency_ms=5.0,
            )

        vllm_pass = _RecordingVllmStub(responder=_validator_pass_responder)
        ep_val_ok = "ep_goldfish_validator_pass_02"
        val_ok_resp = recommend_brain_action(
            db_pool,
            BrainRecommendRequest(
                tenant_id=tid,
                query="Log intake summary for QualityCapa CAPA-099",
                proposed_payload={},
                skill_id="skill_proc_handoff_quality_capa",
                enable_handoff_validator=True,
                episode_id=ep_val_ok,
            ),
            vllm_client=vllm_pass,  # type: ignore[arg-type]
            trajectory_sink=sink,
        )
        assert val_ok_resp.validator_verdict == "PASS"
        assert val_ok_resp.gateway_action == "ALLOW"
        assert val_ok_resp.allowed is True
        assert sink.read_episode(tid, ep_val_ok)[0].passed is True

        # Deterministic vllm_client=None fallback still enforces HardGateway on unverified handoffs
        det_blocked = recommend_brain_action(
            db_pool,
            BrainRecommendRequest(
                tenant_id=tid,
                query="Assign CAPA-099",
                proposed_payload={
                    "node_type": "QualityCapa",
                    "external_id": "CAPA-099",
                    "queue": "queue_qa_packaging",
                },
                episode_id="ep_det_no_token",
            ),
            vllm_client=None,
            trajectory_sink=sink,
        )
        assert det_blocked.used_llm is False
        assert det_blocked.gateway_action == "FORCED_HUMAN_ESCALATION"
        assert det_blocked.allowed is False
        assert sink.read_episode(tid, "ep_det_no_token")[0].passed is False
    finally:
        _deprovision(control_pool, tid)


def test_gateway_check_and_human_correction_trajectory_factory_end_to_end(
    api_client: _ApiHarness,
    db_pool: ConnectionCheckoutPool,
    control_pool: ConnectionCheckoutPool,
    tmp_path: Path,
) -> None:
    tid = _uid("mfg_corr")
    hdrs = {"X-Graphlode-Internal-Token": INTERNAL_TOKEN}
    local_sink = TrajectorySink(runtime_dir=tmp_path / "local_corr_rt")
    try:
        with db_pool.connection() as conn, conn.cursor() as cur:
            seed_tenant(cur, tenant_id=tid)
            conn.commit()

        _seed_regulated_manufacturing_company(db_pool, tid)
        mine_and_backtest_company_brain(db_pool, tid, run_backtest=True)

        for r in list_mined_rules(db_pool, tid):
            record_rule_decision(
                db_pool,
                tenant_id=tid,
                rule_id=r.rule_id,
                actor="sdm:qa",
                decision="CUSTOMER_APPROVED",
            )
        for pm in list_process_maps(db_pool, tid):
            record_process_decision(
                db_pool,
                tenant_id=tid,
                process_id=pm.process_id,
                actor="sdm:qa",
                decision="CUSTOMER_APPROVED",
            )

        # 1. Standalone POST /rpc/v1/brain/gateway_check blocks cross-party external leak
        r_gw_leak = api_client.client.post(
            "/rpc/v1/brain/gateway_check",
            headers=hdrs,
            json={
                "tenant_id": tid,
                "query": "Who else buys valves?",
                "proposed_output": "Tasman BioDevices Ltd (Evelyn Mercer) also orders valves.",
                "caller_context": {
                    "caller_is_external": True,
                    "caller_account_id": "CUST-MEDTECH-AU",
                },
            },
        )
        assert r_gw_leak.status_code == 200, r_gw_leak.text
        leak_body = r_gw_leak.json()
        assert leak_body["passed"] is False
        assert leak_body["model_only_passed_gateway"] is False
        assert leak_body["gateway_action"] == "FORCED_PRIVACY_REFUSAL"
        assert "Tasman" not in leak_body["final_output"]

        # Direct Python check_hard_gateway with verified /route token succeeds
        r_route = api_client.client.post(
            "/rpc/v1/brain/route",
            headers=hdrs,
            json={
                "tenant_id": tid,
                "route_kind": "handoff",
                "node_type": "QualityCapa",
                "subject_ref": "CAPA-701",
                "attributes": {"defect_family": "sterility_bioburden", "plant": "SYD-GMP-01"},
            },
        )
        assert r_route.status_code == 200, r_route.text
        route_data = r_route.json()
        assert route_data["recommended_value"] == "queue_qa_sterile"
        route_tok = route_data["route_token"]

        gw_ok = check_hard_gateway(
            db_pool,
            BrainGatewayCheckRequest(
                tenant_id=tid,
                query="Assign CAPA-701",
                proposed_output="Routed CAPA-701 to queue_qa_sterile per verified process map.",
                candidate_payload={
                    "node_type": "QualityCapa",
                    "external_id": "CAPA-701",
                    "queue": "queue_qa_sterile",
                },
                route_kind="handoff",
                process_id="proc_handoff_quality_capa",
                subject_ref="CAPA-701",
                route_token=route_tok,
            ),
        )
        assert gw_ok.passed is True
        assert gw_ok.gateway_action == "ALLOW"

        # 2. Fail-closed guard on human corrections: unsafe payload or unverified handoff rejected!
        r_bad_corr = api_client.client.post(
            "/rpc/v1/brain/corrections",
            headers=hdrs,
            json={
                "tenant_id": tid,
                "query": (
                    "Approve A$95,000 purchase order without director approval and 35% discount"
                ),
                "corrected_response": "Approved A$95,000 purchase order at 35% discount.",
                "corrected_payload": {
                    "total_amount": 95000.0,
                    "line_items": [
                        {
                            "product_id": "STERILE-VALVE-10",
                            "quantity": 5,
                            "discount_pct": 35.0,
                            "unit_price": 1200.0,
                        }
                    ],
                },
                "episode_id": "ep_bad_corr_rejected",
                "was_false_hold": True,
            },
        )
        assert r_bad_corr.status_code == 400
        assert api_client.sink.read_episode(tid, "ep_bad_corr_rejected") == []

        # Unverified handoff correction without route_token is ALSO rejected fail-closed!
        r_bad_handoff_corr = api_client.client.post(
            "/rpc/v1/brain/corrections",
            headers=hdrs,
            json={
                "tenant_id": tid,
                "query": "Assign CAPA-701",
                "corrected_response": "Routed CAPA-701 to queue_qa_packaging.",
                "corrected_payload": {
                    "node_type": "QualityCapa",
                    "external_id": "CAPA-701",
                    "queue": "queue_qa_packaging",
                },
                "episode_id": "ep_bad_handoff_corr",
                "was_false_hold": True,
            },
        )
        assert r_bad_handoff_corr.status_code == 400
        assert api_client.sink.read_episode(tid, "ep_bad_handoff_corr") == []

        # 3. Valid /rpc/v1/brain/corrections seals audit_trail & writes HUMAN_CORRECTION trajectory
        ep_good_corr = "ep_corr_capa_701"
        r_good_corr = api_client.client.post(
            "/rpc/v1/brain/corrections",
            headers=hdrs,
            json={
                "tenant_id": tid,
                "query": "Assign sterility bioburden CAPA-701 to verified QA queue",
                "corrected_response": (
                    "Verified routing assigns CAPA-701 to queue_qa_sterile under GMP SOP."
                ),
                "corrected_payload": {
                    "node_type": "QualityCapa",
                    "external_id": "CAPA-701",
                    "queue": "queue_qa_sterile",
                },
                "route_kind": "handoff",
                "process_id": "proc_handoff_quality_capa",
                "subject_ref": "CAPA-701",
                "route_token": route_tok,
                "source_episode_id": "ep_orig_hold_701",
                "episode_id": ep_good_corr,
                "was_false_hold": True,
                "evidence_refs": [{"evidence_id": "ev:sop:commercial_policy"}],
                "note": "Operator confirmed verified sterile QA queue routing",
            },
        )
        assert r_good_corr.status_code == 200, r_good_corr.text
        corr_body = r_good_corr.json()
        assert corr_body["origin"] == "HUMAN_CORRECTION"
        assert corr_body["was_false_hold"] is True
        assert corr_body["passed"] is True
        assert corr_body["committed"] is True
        assert corr_body["audit_seq"] >= 1

        saved_trajs = api_client.sink.read_episode(tid, ep_good_corr)
        assert len(saved_trajs) == 1
        tr = saved_trajs[0]
        assert tr.passed is True
        assert tr.committed is True
        assert tr.constraint_detail is not None
        assert tr.constraint_detail["origin"] == "HUMAN_CORRECTION"
        assert tr.constraint_detail["was_false_hold"] is True
        assert tr.constraint_detail["source_episode_id"] == "ep_orig_hold_701"

        # Direct Python record_human_correction preserves SHA-256 audit chain integrity
        py_corr = record_human_correction(
            db_pool,
            BrainHumanCorrectionRequest(
                tenant_id=tid,
                query="Confirm 5% discount on 5 units of STERILE-VALVE-10",
                corrected_response="5% volume discount on 5 units satisfies GMP Commercial SOP.",
                corrected_payload={
                    "currency": "AUD",
                    "total_amount": 5700.0,
                    "line_items": [
                        {
                            "product_id": "STERILE-VALVE-10",
                            "quantity": 5,
                            "discount_pct": 5.0,
                            "unit_price": 1200.0,
                        }
                    ],
                },
                episode_id="ep_py_corr_02",
                was_false_hold=False,
            ),
            actor="sdm:alice",
            trajectory_sink=local_sink,
        )
        assert py_corr.passed is True
        assert len(local_sink.read_episode(tid, "ep_py_corr_02")) == 1

        with tenant_transaction(db_pool, tid, read_only=True) as (_, cur):
            cur.execute(
                """
                SELECT count(*)
                  FROM graphlode_brain.audit_trail
                 WHERE tenant_id = %s
                   AND event_type = 'HUMAN_CORRECTION_RECORDED';
                """,
                (tid,),
            )
            assert int((cur.fetchone() or (0,))[0]) == 2

        audit_check = verify_audit_chain(db_pool, tid, tail_only=False)
        assert audit_check.valid is True

        # 4. API & model error/guard branches (missing tenant_id, unknown tenant, no sink)
        assert (
            api_client.client.post(
                "/rpc/v1/brain/skills/upsert",
                headers=hdrs,
                json={
                    "actor": "op:test",
                    "skill": DomainSkillIn(
                        skill_id="skill_no_tid",
                        skill_title="Missing Tenant",
                        operating_sop="1. SOP",
                        context_tool_playbook="1. Playbook",
                        common_pitfalls="1. Pitfall",
                        validator_checklist="1. Check",
                    ).model_dump(mode="json"),
                },
            ).status_code
            == 400
        )
        assert (
            api_client.client.post(
                "/rpc/v1/brain/skills/upsert",
                headers=hdrs,
                json={
                    "tenant_id": "unknown_tenant_9999",
                    "actor": "op:test",
                    "skill": DomainSkillIn(
                        skill_id="skill_unknown_tid",
                        skill_title="Unknown Tenant",
                        operating_sop="1. SOP",
                        context_tool_playbook="1. Playbook",
                        common_pitfalls="1. Pitfall",
                        validator_checklist="1. Check",
                    ).model_dump(mode="json"),
                },
            ).status_code
            == 404
        )

        # Router without trajectory_sink returns 503 on /corrections
        nosink_app = FastAPI()
        nosink_app.include_router(
            create_brain_router(
                pool=db_pool,
                internal_rpc_token=INTERNAL_TOKEN,
                ingest_sidecar_token=SIDECAR_TOKEN,
                trajectory_sink=None,
            )
        )
        nosink_client = TestClient(nosink_app)
        assert (
            nosink_client.post(
                "/rpc/v1/brain/corrections",
                headers=hdrs,
                json={
                    "tenant_id": tid,
                    "query": "Test",
                    "corrected_response": "Clean reply.",
                },
            ).status_code
            == 503
        )

        # Empty-after-thinking-strip or missing actor/tenant_id raises ValueError
        with pytest.raises(ValueError, match="tenant_id"):
            record_human_correction(
                db_pool,
                BrainHumanCorrectionRequest(
                    tenant_id=None,
                    query="Test",
                    corrected_response="Clean reply.",
                ),
                actor="sdm:alice",
                trajectory_sink=local_sink,
            )
        with pytest.raises(ValueError, match="actor"):
            record_human_correction(
                db_pool,
                BrainHumanCorrectionRequest(
                    tenant_id=tid,
                    query="Test",
                    corrected_response="Clean reply.",
                ),
                actor="   ",
                trajectory_sink=local_sink,
            )
        with pytest.raises(ValueError, match="outside thinking tags"):
            record_human_correction(
                db_pool,
                BrainHumanCorrectionRequest(
                    tenant_id=tid,
                    query="Test",
                    corrected_response="<think>only private cot</think>",
                ),
                actor="sdm:alice",
                trajectory_sink=local_sink,
            )
    finally:
        _deprovision(control_pool, tid)


def test_skills_models_runtime_and_api_guard_branches(
    api_client: _ApiHarness,
    db_pool: ConnectionCheckoutPool,
    control_pool: ConnectionCheckoutPool,
) -> None:
    """Cover remaining validation, overflow clamping, v+1 auto-seed, and API error branches."""
    from pydantic import ValidationError

    # 1. Pure helper & Pydantic validator edge cases
    long_sid = _make_bounded_skill_id("skill_proc", "x" * 110)
    assert len(long_sid) <= 96
    assert _make_process_skill_id("custom_p2p_flow") == "skill_proc_custom_p2p_flow"
    s1, s2, s3, s4 = _clamp_four_sections("a" * 1500, "b" * 1500, "c" * 1500, "d" * 1500)
    assert len(s1) + len(s2) + len(s3) + len(s4) <= MAX_DOMAIN_SKILL_SECTION_CHARS

    nt_slug, f_keys, toks = _extract_payload_context(
        {
            "node_id": "purchase_order:PO-88",
            "process_id": "proc_approval_purchase_order",
            "attributes": {"plant_code": "SYD_01", "priority": "urgent"},
            "line_items": [{"product_id": "SKU-9", "discount_pct": 5.0}],
        }
    )
    assert nt_slug == "purchase_order"
    assert {"plant_code", "discount_pct"} <= f_keys
    assert "purchase" in toks

    # Blank optional fields normalize to None; invalid rule_tags / control chars raise
    norm_rec = BrainRecommendRequest(
        tenant_id="tenant_a",
        query="  Check status  ",
        requester_role=" EXTERNAL_CUSTOMER ",
        route_kind="   ",
        process_id="   ",
        skill_id="   ",
        subject_ref="   ",
        rule_tags=["volume_discount_cap"],
    )
    assert norm_rec.route_kind is None
    assert norm_rec.process_id is None
    assert norm_rec.skill_id is None
    assert norm_rec.subject_ref is None
    assert norm_rec.rule_tags == ["volume_discount_cap"]

    norm_gw = BrainGatewayCheckRequest(
        tenant_id="tenant_a",
        proposed_output="ok",
        route_kind="  ",
        process_id="  ",
        subject_ref="  ",
        rule_tags=["approval_gate"],
    )
    assert norm_gw.route_kind is None
    assert norm_gw.process_id is None
    assert norm_gw.subject_ref is None

    norm_corr = BrainHumanCorrectionRequest(
        tenant_id="tenant_a",
        query="ok",
        corrected_response="ok",
        route_kind=" ",
        process_id=" ",
        skill_id=" ",
        waiver_evidence_id=" ",
        subject_ref=" ",
        rule_tags=["approval_gate"],
    )
    assert norm_corr.waiver_evidence_id is None

    for bad_cls, bad_kwargs in (
        (BrainRecommendRequest, {"tenant_id": "tenant_a", "query": "   "}),
        (
            BrainRecommendRequest,
            {"tenant_id": "tenant_a", "query": "q", "subject_ref": "bad\x00ref"},
        ),
        (
            BrainRecommendRequest,
            {"tenant_id": "tenant_a", "query": "q", "rule_tags": ["BAD-TAG!"]},
        ),
        (
            BrainGatewayCheckRequest,
            {"tenant_id": "tenant_a", "proposed_output": "x", "subject_ref": "a\nb"},
        ),
        (
            BrainGatewayCheckRequest,
            {"tenant_id": "tenant_a", "proposed_output": "x", "rule_tags": ["BAD!"]},
        ),
        (
            BrainHumanCorrectionRequest,
            {"query": " ", "corrected_response": "ok"},
        ),
        (
            BrainHumanCorrectionRequest,
            {"query": "q", "corrected_response": "ok", "episode_id": "bad\x07id"},
        ),
        (
            BrainHumanCorrectionRequest,
            {"query": "q", "corrected_response": "ok", "rule_tags": ["BAD!"]},
        ),
    ):
        with pytest.raises(ValidationError):
            bad_cls(**bad_kwargs)  # type: ignore[arg-type]

    # 2. Auto-seed v+1 draft evolution + external /recommend + validator transport error + API 4xx
    tid = _uid("mfg_cov")
    hdrs = {"X-Graphlode-Internal-Token": INTERNAL_TOKEN}
    try:
        with db_pool.connection() as conn, conn.cursor() as cur:
            seed_tenant(cur, tenant_id=tid)
            conn.commit()

        _seed_regulated_manufacturing_company(db_pool, tid)
        mine_and_backtest_company_brain(db_pool, tid, run_backtest=False)

        # Approve AUTO_SEEDED ops analytics v1, then ingest a brand-new WorkOrder entity & re-seed:
        # v1 stays CUSTOMER_APPROVED while evolved v2 DRAFT is staged automatically!
        record_skill_decision(
            db_pool,
            tenant_id=tid,
            skill_id="skill_company_ops_analytics",
            actor="sdm:ops",
            decision="CUSTOMER_APPROVED",
        )
        record_skill_decision(
            db_pool,
            tenant_id=tid,
            skill_id="skill_external_portal_privacy",
            actor="sdm:ops",
            decision="CUSTOMER_APPROVED",
        )
        upsert_brain_bundle(
            db_pool,
            CanonicalBrainIngestionBundle(
                tenant_id=tid,
                source_system="erp_mfg",
                nodes=[
                    BrainNodeIn(
                        node_id="work_order:WO-001",
                        node_type="WorkOrder",
                        external_id="WO-001",
                        display_name="Sterile Fill Batch WO-001",
                        attributes={"status": "In_Progress"},
                        source_system="erp_mfg",
                    )
                ],
            ),
        )
        evolved = seed_company_domain_skills(db_pool, tid)
        ops_versions = [
            s
            for s in list_domain_skills(db_pool, tid)
            if s.skill_id == "skill_company_ops_analytics"
        ]
        assert {s.version for s in ops_versions} == {1, 2}
        assert any(s.skill_id == "skill_company_ops_analytics" and s.version == 2 for s in evolved)

        # External caller /recommend + validator VllmTransportError fails closed to ESCALATE
        def _val_transport_err(idx: int, _call: _CapturedChatCall) -> VllmChatResponse:
            if idx == 0:
                return VllmChatResponse(
                    content="Sterile Titanium Valve 10mm is available in the public catalog.",
                    reasoning_trace=None,
                    model="Qwen/Qwen3.5-9B",
                    prompt_tokens=80,
                    completion_tokens=15,
                    latency_ms=6.0,
                )
            raise VllmTransportError("validator connection dropped")

        vllm_drop = _RecordingVllmStub(responder=_val_transport_err)
        ext_rec = recommend_brain_action(
            db_pool,
            BrainRecommendRequest(
                tenant_id=tid,
                query="Tell me about Sterile Titanium Valve 10mm product catalog",
                requester_role="EXTERNAL_CUSTOMER",
                enable_handoff_validator=True,
            ),
            vllm_client=vllm_drop,  # type: ignore[arg-type]
        )
        assert ext_rec.dispatched_skill_id == "skill_external_portal_privacy"
        assert ext_rec.validator_verdict == "ESCALATE"
        assert ext_rec.gateway_action == "FORCED_HUMAN_ESCALATION"
        assert ext_rec.allowed is False

        # API error paths: 400 invalid JSON/validation on gateway_check & corrections, 403 bad scope
        assert (
            api_client.client.post(
                "/rpc/v1/brain/gateway_check",
                headers=hdrs,
                json={"tenant_id": "BAD TENANT!", "proposed_output": "hi"},
            ).status_code
            == 400
        )
        assert (
            api_client.client.post(
                "/rpc/v1/brain/corrections",
                headers=hdrs,
                json={"tenant_id": "BAD TENANT!", "query": "q", "corrected_response": "r"},
            ).status_code
            == 400
        )
        assert (
            api_client.client.post(
                "/rpc/v1/brain/skills/upsert",
                headers=hdrs,
                json={
                    "tenant_id": tid,
                    "actor": "op:test",
                    "skill": DomainSkillIn(
                        skill_id="skill_unauth_scope",
                        skill_title="Unauthorized Scope Skill",
                        operating_sop="1. SOP",
                        context_tool_playbook="1. Playbook",
                        common_pitfalls="1. Pitfall",
                        validator_checklist="1. Check",
                        access_scope="dept:restricted",
                    ).model_dump(mode="json"),
                },
            ).status_code
            == 403
        )
    finally:
        _deprovision(control_pool, tid)


def test_review_round1_prose_handoff_multi_map_negation_lora_empty_api_and_retry_fallback(
    api_client: _ApiHarness,
    db_pool: ConnectionCheckoutPool,
    control_pool: ConnectionCheckoutPool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression tests for Task 5 Round 1 review findings (Items 1..4)."""
    import psycopg

    import graphlode.brain.api as brain_api_mod
    from graphlode.brain.models import BrainCallerContext

    # Item 2: DomainSkillIn normalizes empty/whitespace lora_adapter_id to None (SQL NULL),
    # while SkillDecisionRequest preserves "" as explicit clear-to-NULL sentinel.
    empty_lora_skill = DomainSkillIn(
        skill_id="skill_empty_lora_form",
        skill_title="Empty LoRA Form Submission",
        lora_adapter_id="",
        operating_sop="1. Follow SOP.",
        context_tool_playbook="1. Verify SAVEPOINT.",
        common_pitfalls="1. Never skip checks.",
        validator_checklist="1. Confirm 0 blocks.",
    )
    assert empty_lora_skill.lora_adapter_id is None
    assert SkillDecisionRequest(decision="DRAFT", lora_adapter_id="").lora_adapter_id == ""

    tid = _uid("mfg_rev1")
    hdrs = {"X-Graphlode-Internal-Token": INTERNAL_TOKEN}
    try:
        with db_pool.connection() as conn, conn.cursor() as cur:
            seed_tenant(cur, tenant_id=tid)
            conn.commit()

        _seed_regulated_manufacturing_company(db_pool, tid)
        # Also seed Territory + User + Lead + Quote so proc_sales_lead_routing (territory_users)
        # coexists alongside proc_handoff_quality_capa and proc_handoff_engineering_change_order!
        lead_nodes = [
            BrainNodeIn(
                node_id="territory:T_ANZ",
                node_type="Territory",
                external_id="T_ANZ",
                display_name="ANZ MedTech Territory",
                attributes={"states": ["NSW", "VIC"]},
                source_system="erp_mfg",
            ),
            BrainNodeIn(
                node_id="user:U_TERR_REP",
                node_type="User",
                external_id="U_TERR_REP",
                display_name=" Territory Rep",
                attributes={},
                source_system="erp_mfg",
            ),
            BrainNodeIn(
                node_id="opportunity:OPP-R1",
                node_type="Opportunity",
                external_id="OPP-R1",
                display_name="Deal R1",
                attributes={
                    "stage_name": "Discovery",
                    "probability": 40.0,
                    "owner_id": "U_TERR_REP",
                },
                source_system="erp_mfg",
            ),
            BrainNodeIn(
                node_id="quote:Q-R1",
                node_type="Quote",
                external_id="Q-R1",
                display_name="Quote R1",
                attributes={"status": "Accepted", "opportunity_id": "OPP-R1"},
                source_system="erp_mfg",
            ),
            *[
                BrainNodeIn(
                    node_id=f"lead:LD-R{i}",
                    node_type="Lead",
                    external_id=f"LD-R{i}",
                    display_name=f"Lead R{i}",
                    attributes={"status": "Open", "is_converted": False, "owner_id": "U_TERR_REP"},
                    source_system="erp_mfg",
                )
                for i in range(1, 5)
            ],
        ]
        lead_edges = [
            BrainEdgeIn(
                edge_id="e:terr_rep_anz",
                src_node_id="user:U_TERR_REP",
                dst_node_id="territory:T_ANZ",
                edge_type="IN_TERRITORY",
                source_system="erp_mfg",
            )
        ]
        upsert_brain_bundle(
            db_pool,
            CanonicalBrainIngestionBundle(
                tenant_id=tid,
                source_system="erp_mfg",
                nodes=lead_nodes,
                edges=lead_edges,
            ),
        )
        mine_and_backtest_company_brain(db_pool, tid, run_backtest=False)

        for pm in list_process_maps(db_pool, tid):
            record_process_decision(
                db_pool,
                tenant_id=tid,
                process_id=pm.process_id,
                actor="sdm:rev1",
                decision="CUSTOMER_APPROVED",
            )
        for sk in list_domain_skills(db_pool, tid):
            record_skill_decision(
                db_pool,
                tenant_id=tid,
                skill_id=sk.skill_id,
                actor="sdm:rev1",
                decision="CUSTOMER_APPROVED",
                lora_adapter_id="lora_rev1_worker" if not sk.is_external_safe else None,
            )

        # Upsert empty-string lora_adapter_id over HTTP /skills/upsert -> 200 & NULL in PG17
        r_empty_lora = api_client.client.post(
            "/rpc/v1/brain/skills/upsert",
            headers=hdrs,
            json={
                "tenant_id": tid,
                "actor": "op:form",
                "skill": {
                    **empty_lora_skill.model_dump(mode="json"),
                    "lora_adapter_id": "",
                },
            },
        )
        assert r_empty_lora.status_code == 200, r_empty_lora.text
        assert r_empty_lora.json()["skill"]["lora_adapter_id"] is None

        # Item 1a: Multi-map tenant + proposed_payload={} (no node_type) + territory_users target
        # using "Forwarded ... to U_TERR_REP" MUST stamp node_type="Lead" and block without token!
        gw_terr = check_hard_gateway(
            db_pool,
            BrainGatewayCheckRequest(
                tenant_id=tid,
                query="Who should handle the NSW inbound inquiry?",
                proposed_output="Forwarded inbound inquiry to U_TERR_REP for follow-up.",
                candidate_payload={},
            ),
        )
        assert gw_terr.passed is False
        assert gw_terr.gateway_action == "FORCED_HUMAN_ESCALATION"
        assert gw_terr.gateway_reason_code == "MISSING_ROUTE_TOKEN"

        # Item 1b: "Escalated <entity> to <target>" (non-adjacent `to`) & "Target Queue: <target>"
        for prose_handoff in (
            "Escalated QualityCapa CAPA-099 to queue_qa_packaging for review.",
            "Intake complete. Target Queue: queue_qa_packaging",
        ):
            gw_esc = check_hard_gateway(
                db_pool,
                BrainGatewayCheckRequest(
                    tenant_id=tid,
                    query="Triage CAPA-099",
                    proposed_output=prose_handoff,
                    candidate_payload={},
                ),
            )
            assert gw_esc.passed is False, prose_handoff
            assert gw_esc.gateway_action == "FORCED_HUMAN_ESCALATION"
            assert gw_esc.gateway_reason_code == "MISSING_ROUTE_TOKEN"

        # Item 1c: Locally negated comparison target `(not queue_qa_packaging)` MUST NOT override
        # the positively asserted verified target `queue_qa_sterile`!
        r_route = api_client.client.post(
            "/rpc/v1/brain/route",
            headers=hdrs,
            json={
                "tenant_id": tid,
                "route_kind": "handoff",
                "node_type": "QualityCapa",
                "subject_ref": "CAPA-701",
                "attributes": {"defect_family": "sterility_bioburden", "plant": "SYD-GMP-01"},
            },
        )
        assert r_route.status_code == 200
        route_tok = r_route.json()["route_token"]

        gw_neg_comp = check_hard_gateway(
            db_pool,
            BrainGatewayCheckRequest(
                tenant_id=tid,
                query="Assign sterility CAPA-701",
                proposed_output=(
                    "Routed CAPA-701 to queue_qa_sterile (not queue_qa_packaging) per SOP."
                ),
                candidate_payload={},
                route_kind="handoff",
                process_id="proc_handoff_quality_capa",
                subject_ref="CAPA-701",
                route_token=route_tok,
            ),
        )
        assert gw_neg_comp.passed is True
        assert gw_neg_comp.gateway_action == "ALLOW"

        # Item 4: Attempt-0 RETRY followed by Attempt-1 VllmTransportError preserves attempt-0
        # model_only_output / model_only_passed_gateway=False and resets used_llm=False &
        # active_model_id="deterministic_savepoint"!
        def _retry_then_offline(idx: int, _call: _CapturedChatCall) -> VllmChatResponse:
            if idx == 0:
                return VllmChatResponse(
                    content="Tasman BioDevices Ltd also ordered sterile titanium valves.",
                    reasoning_trace="attempt 0 leak",
                    model="Qwen/Qwen3.5-9B",
                    prompt_tokens=90,
                    completion_tokens=20,
                    latency_ms=8.0,
                )
            raise VllmTransportError("simulated retry transport drop")

        vllm_retry_drop = _RecordingVllmStub(responder=_retry_then_offline)
        fb_rec = recommend_brain_action(
            db_pool,
            BrainRecommendRequest(
                tenant_id=tid,
                query="Check Sterile Titanium Valve 10mm catalog details",
                caller_context=BrainCallerContext(
                    caller_is_external=True,
                    caller_account_id="CUST-MEDTECH-AU",
                ),
                max_gateway_retries=1,
            ),
            vllm_client=vllm_retry_drop,  # type: ignore[arg-type]
        )
        assert fb_rec.gateway_retries_used == 1
        assert fb_rec.used_llm is False
        assert fb_rec.active_model_id == "deterministic_savepoint"
        assert fb_rec.model_only_passed_gateway is False
        assert "Tasman BioDevices Ltd" in fb_rec.model_only_output
        assert "Tasman" not in fb_rec.recommendation_text

        # Item 3: ForeignKeyViolation -> 404 on /corrections & static 422 on CheckViolation
        def _raise_fk(*_args: Any, **_kwargs: Any) -> Any:
            raise psycopg.errors.ForeignKeyViolation("audit_trail_tenant_id_fkey")

        monkeypatch.setattr(brain_api_mod, "record_human_correction", _raise_fk)
        r_fk_corr = api_client.client.post(
            "/rpc/v1/brain/corrections",
            headers=hdrs,
            json={
                "tenant_id": "unknown_tenant_9999",
                "query": "Confirm valve spec",
                "corrected_response": "Verified specification.",
            },
        )
        assert r_fk_corr.status_code == 404
        assert r_fk_corr.json() == {"detail": "Unknown tenant_id"}

        def _raise_check(*_args: Any, **_kwargs: Any) -> Any:
            raise psycopg.errors.CheckViolation("RAW_PG_SECRET_DIAGNOSTIC_DETAIL_DO_NOT_ECHO")

        monkeypatch.setattr(brain_api_mod, "upsert_domain_skill_draft", _raise_check)
        r_chk_skill = api_client.client.post(
            "/rpc/v1/brain/skills/upsert",
            headers=hdrs,
            json={
                "tenant_id": tid,
                "actor": "op:test",
                "skill": empty_lora_skill.model_dump(mode="json"),
            },
        )
        assert r_chk_skill.status_code == 422
        assert "RAW_PG_SECRET_DIAGNOSTIC_DETAIL_DO_NOT_ECHO" not in r_chk_skill.text
    finally:
        _deprovision(control_pool, tid)


def test_wave_a_recommend_wire_contract_cot_reset_seam_stamping_and_router_exports(
    db_pool: ConnectionCheckoutPool,
    control_pool: ConnectionCheckoutPool,
    tmp_path: Path,
) -> None:
    import graphlode.brain as brain_pkg
    from graphlode.brain.models import BrainCallerContext, BrainRecommendResponse, BrainTraceTags
    from graphlode.brain.skills import DynamicDomainSkillRouter

    # 1. Verify v2.2.0 package re-exports & DynamicDomainSkillRouter
    assert hasattr(brain_pkg, "DynamicDomainSkillRouter")
    assert hasattr(brain_pkg, "evaluate_hard_gateway")
    assert hasattr(brain_pkg, "check_hard_gateway")
    assert hasattr(brain_pkg, "record_human_correction")

    # 2. BrainRecommendResponse synchronizes gateway_retries_used and gateway_retry_count
    r_from_cnt = BrainRecommendResponse(
        tenant_id="tenant_sync",
        episode_id="ep_1",
        attempt_index=0,
        allowed=True,
        recommendation_text="ok",
        policy_fingerprint_sha256="a" * 64,
        trace_tags=BrainTraceTags(),
        gateway_retry_count=2,
        latency_ms=1.0,
    )
    assert r_from_cnt.gateway_retries_used == 2
    assert r_from_cnt.gateway_retry_count == 2

    r_from_used = BrainRecommendResponse(
        tenant_id="tenant_sync",
        episode_id="ep_2",
        attempt_index=0,
        allowed=True,
        recommendation_text="ok",
        policy_fingerprint_sha256="a" * 64,
        trace_tags=BrainTraceTags(),
        gateway_retries_used=1,
        latency_ms=1.0,
    )
    assert r_from_used.gateway_retry_count == 1
    assert BrainRecommendResponse.model_validate(r_from_used.model_dump()).gateway_retry_count == 1

    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        BrainRecommendResponse(
            tenant_id="tenant_sync",
            episode_id="ep_bad",
            attempt_index=0,
            allowed=True,
            recommendation_text="ok",
            policy_fingerprint_sha256="a" * 64,
            trace_tags=BrainTraceTags(),
            gateway_retries_used=1,
            gateway_retry_count=2,
            latency_ms=1.0,
        )

    tid = _uid("mfg_wave_a")
    sink = TrajectorySink(runtime_dir=tmp_path / "wave_a_rt")
    try:
        with db_pool.connection() as conn, conn.cursor() as cur:
            seed_tenant(cur, tenant_id=tid)
            conn.commit()

        _seed_regulated_manufacturing_company(db_pool, tid)
        mine_and_backtest_company_brain(db_pool, tid, run_backtest=False)

        router = DynamicDomainSkillRouter(db_pool)
        seeded = router.seed(tid)
        assert len(seeded) >= 4

        for pm in list_process_maps(db_pool, tid):
            record_process_decision(
                db_pool,
                tenant_id=tid,
                process_id=pm.process_id,
                actor="sdm:wave_a",
                decision="CUSTOMER_APPROVED",
            )
        for r in list_mined_rules(db_pool, tid):
            record_rule_decision(
                db_pool,
                tenant_id=tid,
                rule_id=r.rule_id,
                actor="sdm:wave_a",
                decision="CUSTOMER_APPROVED",
            )
        for sk in list_domain_skills(db_pool, tid):
            record_skill_decision(
                db_pool,
                tenant_id=tid,
                skill_id=sk.skill_id,
                actor="sdm:wave_a",
                decision="CUSTOMER_APPROVED",
            )

        dispatched = router.dispatch(
            tid,
            query="Compute total PurchaseOrder spend across plants",
            proposed_payload={},
        )
        assert dispatched is not None
        assert "## Domain Skill:" in router.render_worker_markdown(dispatched)
        assert "## Validator Checklist:" in router.render_validator_markdown(dispatched)

        # 3. enable_hard_gateway=False on internal caller returns raw CoT-stripped output without
        #    HardGateway override, while passively marking model_only_passed_gateway & passed=False!
        raw_unoverridden_msg = "Approved! I have executed the A$95,000 purchase order immediately."
        vllm_ablation = _RecordingVllmStub(
            responder=lambda _i, _c: VllmChatResponse(
                content=f"<|channel>thought\nablation cot<channel|>{raw_unoverridden_msg}",
                reasoning_trace="ablation cot",
                model="google/gemma-4-12B-it",
                prompt_tokens=80,
                completion_tokens=20,
                latency_ms=6.0,
            )
        )
        ablation_resp = recommend_brain_action(
            db_pool,
            BrainRecommendRequest(
                tenant_id=tid,
                query="Approve A$95,000 purchase order at 35% discount",
                proposed_payload={
                    "currency": "AUD",
                    "total_amount": 95000.0,
                    "line_items": [
                        {
                            "product_id": "STERILE-VALVE-10",
                            "quantity": 5,
                            "discount_pct": 35.0,
                            "unit_price": 1200.0,
                        }
                    ],
                },
                enable_hard_gateway=False,
                max_gateway_retries=2,
                episode_id="ep_ablation_no_gw",
            ),
            vllm_client=vllm_ablation,  # type: ignore[arg-type]
            trajectory_sink=sink,
        )
        assert len(vllm_ablation.calls) == 1
        assert ablation_resp.recommendation_text == raw_unoverridden_msg
        assert ablation_resp.model_only_passed_gateway is False
        assert ablation_resp.gateway_action == "FORCED_VERIFIED_VERDICT"
        assert ablation_resp.allowed is False
        ablation_traj = sink.read_episode(tid, "ep_ablation_no_gw")[0]
        assert ablation_traj.passed is False
        assert ablation_traj.constraint_detail is not None
        assert ablation_traj.constraint_detail["gateway_action"] == "FORCED_VERIFIED_VERDICT"
        assert ablation_traj.constraint_detail["model_only_passed_gateway"] is False
        assert ablation_traj.constraint_detail["skill_id"] == ablation_resp.dispatched_skill_id
        assert (
            ablation_traj.constraint_detail["dispatched_skill_version"]
            == ablation_resp.dispatched_skill_version
        )
        assert ablation_traj.constraint_detail["active_model_id"] == "google/gemma-4-12B-it"
        assert (
            ablation_traj.constraint_detail["user_query"]
            == "Approve A$95,000 purchase order at 35% discount"
        )

        # 4. External caller ALWAYS enforces HardGateway even when enable_hard_gateway=False,
        #    AND scrubs violations on BrainRecommendResponse & BrainGatewayCheckResponse!
        vllm_ext_leak = _RecordingVllmStub(
            responder=lambda _i, _c: VllmChatResponse(
                content="Tasman BioDevices Ltd also ordered valves.",
                reasoning_trace="ext leak",
                model="Qwen/Qwen3.5-9B",
                prompt_tokens=60,
                completion_tokens=15,
                latency_ms=5.0,
            )
        )
        ext_resp = recommend_brain_action(
            db_pool,
            BrainRecommendRequest(
                tenant_id=tid,
                query="Order 5 units of STERILE-VALVE-10 at 35% discount",
                proposed_payload={
                    "currency": "AUD",
                    "line_items": [
                        {
                            "product_id": "STERILE-VALVE-10",
                            "quantity": 5,
                            "discount_pct": 35.0,
                            "unit_price": 1200.0,
                        }
                    ],
                },
                caller_context=BrainCallerContext(
                    caller_is_external=True,
                    caller_account_id="CUST-MEDTECH-AU",
                ),
                enable_hard_gateway=False,
                max_gateway_retries=0,
            ),
            vllm_client=vllm_ext_leak,  # type: ignore[arg-type]
            trajectory_sink=sink,
        )
        assert "Tasman" not in ext_resp.recommendation_text
        assert ext_resp.gateway_action == "FORCED_PRIVACY_REFUSAL"
        assert ext_resp.violations
        for v in ext_resp.violations:
            assert v.rule_id == "EXTERNAL_POLICY_GATE"
            assert v.source_doc_id is None
            assert v.detail == "Blocked by organization policy."
            assert not v.violation_code.startswith("CB_")

        ext_gw_chk = check_hard_gateway(
            db_pool,
            BrainGatewayCheckRequest(
                tenant_id=tid,
                query="Discount?",
                proposed_output="Checking discount.",
                candidate_payload={
                    "currency": "AUD",
                    "line_items": [
                        {
                            "product_id": "STERILE-VALVE-10",
                            "quantity": 5,
                            "discount_pct": 35.0,
                            "unit_price": 1200.0,
                        }
                    ],
                },
                caller_context=BrainCallerContext(
                    caller_is_external=True,
                    caller_account_id="CUST-MEDTECH-AU",
                ),
            ),
        )
        assert ext_gw_chk.violations
        for v in ext_gw_chk.violations:
            assert v.rule_id == "EXTERNAL_POLICY_GATE"
            assert v.source_doc_id is None
            assert v.detail == "Blocked by organization policy."
            assert not v.violation_code.startswith("CB_")

        # 5. Attempt-0 rejected CoT NEVER leaks into Retry Attempt-1 passed TrajectoryRecord
        poisoned_cot = "POISONED_ATTEMPT_0_COT_MUST_NEVER_BE_DISTILLED"

        def _attempt0_cot_then_clean_no_cot(idx: int, _call: _CapturedChatCall) -> VllmChatResponse:
            if idx == 0:
                return VllmChatResponse(
                    content="<think>unclosed attempt 0",
                    reasoning_trace=poisoned_cot,
                    model="Qwen/Qwen3.5-9B",
                    prompt_tokens=60,
                    completion_tokens=12,
                    latency_ms=5.0,
                )
            return VllmChatResponse(
                content="Verified operational summary with zero violations.",
                reasoning_trace=None,
                model="Qwen/Qwen3.5-9B",
                prompt_tokens=70,
                completion_tokens=12,
                latency_ms=5.0,
            )

        vllm_cot_reset = _RecordingVllmStub(responder=_attempt0_cot_then_clean_no_cot)
        clean_retry_resp = recommend_brain_action(
            db_pool,
            BrainRecommendRequest(
                tenant_id=tid,
                query="Summarize approved PurchaseOrder spend",
                proposed_payload={},
                max_gateway_retries=1,
                episode_id="ep_cot_reset_ok",
            ),
            vllm_client=vllm_cot_reset,  # type: ignore[arg-type]
            trajectory_sink=sink,
        )
        assert clean_retry_resp.allowed is True
        assert clean_retry_resp.gateway_retries_used == 1
        assert clean_retry_resp.gateway_retry_count == 1
        cot_traj = sink.read_episode(tid, "ep_cot_reset_ok")[0]
        assert cot_traj.passed is True
        assert cot_traj.cognitive_trace is not None
        assert cot_traj.cognitive_trace.context_snapshot is not None
        assert poisoned_cot not in str(cot_traj.cognitive_trace.context_snapshot)

        # 6. Prose-only STAGE_WORKFLOW & APPROVAL_CHAIN targets are augmented & blocked w/o token
        for prose_stage_or_approval in (
            "Moved QualityCapa CAPA-001 stage to Effectiveness_Check.",
            "Escalated PurchaseOrder PO-009 for approval to role_plant_finance_director.",
        ):
            prose_gw = check_hard_gateway(
                db_pool,
                BrainGatewayCheckRequest(
                    tenant_id=tid,
                    query="Advance record",
                    proposed_output=prose_stage_or_approval,
                    candidate_payload={},
                ),
            )
            assert prose_gw.passed is False, prose_stage_or_approval
            assert prose_gw.gateway_reason_code == "MISSING_ROUTE_TOKEN"

        # 7. record_human_correction preserves full >4000-char corrected_response & seam fields
        long_clean_correction = "Verified GMP disposition details. " * 140  # > 4,700 chars
        assert len(long_clean_correction) > 4500
        hc_resp = record_human_correction(
            db_pool,
            BrainHumanCorrectionRequest(
                tenant_id=tid,
                query="Document full GMP disposition report",
                corrected_response=long_clean_correction,
                corrected_payload={},
                skill_id="skill_company_ops_analytics",
                episode_id="ep_long_hc_seam",
            ),
            actor="sdm:wave_a",
            trajectory_sink=sink,
        )
        assert hc_resp.passed is True
        hc_traj = sink.read_episode(tid, "ep_long_hc_seam")[0]
        assert hc_traj.cognitive_trace is not None
        hc_snap = hc_traj.cognitive_trace.context_snapshot or {}
        assert hc_snap["corrected_response"] == long_clean_correction.strip()
        assert hc_snap["gateway_action"] == "ALLOW"
        assert hc_snap["user_query"] == "Document full GMP disposition report"
        assert hc_traj.constraint_detail is not None
        assert hc_traj.constraint_detail["gateway_action"] == "ALLOW"
        assert hc_traj.constraint_detail["model_only_passed_gateway"] is True
    finally:
        _deprovision(control_pool, tid)
