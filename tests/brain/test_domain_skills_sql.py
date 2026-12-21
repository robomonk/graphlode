"""Task 1 TDD tests: versioned 0016 `domain_skills`, GL010 triggers, FORCE RLS & offboarding."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from pydantic import ValidationError

from graphlode.brain.models import (
    BrainAutonomyTier,
    BrainSkillDecisionResponse,
    BrainSkillSourceKind,
    BrainSkillStatus,
    BrainSkillUpsertResponse,
    DomainSkillIn,
    DomainSkillRecord,
    SkillDecisionRequest,
    SkillUpsertRequest,
    compute_skill_content_sha256,
)
from graphlode.brain.store import (
    export_approved_skill_markdown,
    get_brain_workbench_snapshot,
    list_domain_skills,
    record_skill_decision,
    upsert_domain_skill_draft,
    verify_audit_chain,
)
from graphlode.db import (
    SopPolicyViolationError,
    TenantContextError,
    map_psycopg_error,
    tenant_transaction,
)
from graphlode.sandbox.engine import ConnectionCheckoutPool
from tests.conftest import DbEndpoints, seed_tenant, set_tenant


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _set_brain_ctx(
    cur: psycopg.Cursor[Any],
    tenant_id: str,
    scopes: str = "org:default",
) -> None:
    set_tenant(cur, tenant_id)
    cur.execute("SELECT pg_catalog.set_config('graphlode.access_scopes', %s, true);", (scopes,))


@pytest.fixture()
def db_pool(db_endpoints: DbEndpoints) -> Iterator[ConnectionCheckoutPool]:
    pool = ConnectionCheckoutPool(db_endpoints.app_dsn, min_size=1, max_size=3)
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


def _deprovision(control_pool: ConnectionCheckoutPool, *tenant_ids: str) -> None:
    with control_pool.connection() as conn, conn.cursor() as cur:
        for tid in tenant_ids:
            cur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
        conn.commit()


def _sample_skill_in(
    *,
    skill_id: str = "skill_proc_p2p_match",
    skill_title: str = "3-Way P2P Match Playbook",
    operating_sop: str = "1. Verify PO, GRN, and SupplierInvoice tolerances before commit.",
    context_tool_playbook: str = "Call /verify SAVEPOINT and /route for queue handoff.",
    common_pitfalls: str = "Never bypass 3-way quantity mismatch without internal waiver.",
    validator_checklist: str = "Confirm route_token matches recommended_target and 0 blocks.",
    is_external_safe: bool = False,
    autonomy_tier: BrainAutonomyTier = "ASSISTED_APPROVAL",
    lora_adapter_id: str | None = "lora_p2p_approvals:v1",
    evolution_round: int = 0,
    source_kind: BrainSkillSourceKind = "AUTO_SEEDED",
    access_scope: str = "org:default",
    trigger_config: dict[str, Any] | None = None,
) -> DomainSkillIn:
    return DomainSkillIn(
        skill_id=skill_id,
        skill_title=skill_title,
        domain_summary="SAP/ERP Purchase-to-Pay 3-way match verification playbook.",
        evolution_round=evolution_round,
        is_external_safe=is_external_safe,
        autonomy_tier=autonomy_tier,
        lora_adapter_id=lora_adapter_id,
        operating_sop=operating_sop,
        context_tool_playbook=context_tool_playbook,
        common_pitfalls=common_pitfalls,
        validator_checklist=validator_checklist,
        trigger_config=trigger_config or {"node_types": ["PurchaseOrder", "SupplierInvoice"]},
        evidence_refs=[{"evidence_id": "ev:sop:p2p_01", "quote": "3-way match required"}],
        probe_summary={"dev_pass2": 0.94, "escaped_breaches": 0},
        source_kind=source_kind,
        access_scope=access_scope,
    )


def test_direct_approved_insert_and_in_place_approved_mutation_raise_gl010(
    db_pool: ConnectionCheckoutPool,
    control_pool: ConnectionCheckoutPool,
) -> None:
    tid = _uid("sk_gl010")
    try:
        with db_pool.connection() as conn, conn.cursor() as cur:
            seed_tenant(cur, tenant_id=tid)
            _set_brain_ctx(cur, tid)

            # 1. Direct INSERT with status='CUSTOMER_APPROVED' or 'SUPERSEDED' raises GL010
            for forbidden_status in ("CUSTOMER_APPROVED", "SUPERSEDED"):
                cur.execute("SAVEPOINT sp_direct_ins;")
                with pytest.raises(psycopg.Error) as exc_info:
                    cur.execute(
                        """
                        INSERT INTO graphlode_brain.domain_skills (
                            tenant_id, skill_id, version, skill_title,
                            content_sha256, policy_fingerprint_sha256,
                            operating_sop, context_tool_playbook,
                            common_pitfalls, validator_checklist,
                            status, approved_by
                        )
                        VALUES (
                            %s, 'skill_direct_bad', 1, 'Bad Direct Approve',
                            repeat('a', 64), repeat('b', 64),
                            'sop', 'ctx', 'pit', 'val',
                            %s, 'sdm:alice'
                        );
                        """,
                        (tid, forbidden_status),
                    )
                assert exc_info.value.sqlstate == "GL010"
                mapped = map_psycopg_error(exc_info.value)
                assert isinstance(mapped, SopPolicyViolationError)
                assert "direct_approval_insert_forbidden" in str(exc_info.value)
                cur.execute("ROLLBACK TO SAVEPOINT sp_direct_ins;")

            # 2. Combined 4-section length > 4000 fails PostgreSQL CHECK constraint
            cur.execute("SAVEPOINT sp_len_chk;")
            with pytest.raises(psycopg.errors.CheckViolation):
                cur.execute(
                    """
                    INSERT INTO graphlode_brain.domain_skills (
                        tenant_id, skill_id, version, skill_title,
                        content_sha256, policy_fingerprint_sha256,
                        operating_sop, context_tool_playbook,
                        common_pitfalls, validator_checklist
                    )
                    VALUES (
                        %s, 'skill_too_long', 1, 'Over Budget Skill',
                        repeat('a', 64), repeat('b', 64),
                        repeat('x', 1001), repeat('y', 1000),
                        repeat('z', 1000), repeat('w', 1000)
                    );
                    """,
                    (tid,),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_len_chk;")

            # 3. Invalid lora_adapter_id fails CHECK, while colon-versioned adapter:v2 succeeds
            cur.execute("SAVEPOINT sp_bad_lora;")
            with pytest.raises(psycopg.errors.CheckViolation):
                cur.execute(
                    """
                    INSERT INTO graphlode_brain.domain_skills (
                        tenant_id, skill_id, version, skill_title,
                        content_sha256, policy_fingerprint_sha256,
                        lora_adapter_id,
                        operating_sop, context_tool_playbook,
                        common_pitfalls, validator_checklist
                    )
                    VALUES (
                        %s, 'skill_bad_lora', 1, 'Bad LoRA',
                        repeat('a', 64), repeat('b', 64),
                        'bad adapter space!',
                        'sop', 'ctx', 'pit', 'val'
                    );
                    """,
                    (tid,),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_bad_lora;")

            # Insert clean v1 DRAFT with colon-versioned lora_adapter_id
            cur.execute(
                """
                INSERT INTO graphlode_brain.domain_skills (
                    tenant_id, skill_id, version, skill_title,
                    content_sha256, policy_fingerprint_sha256,
                    lora_adapter_id,
                    operating_sop, context_tool_playbook,
                    common_pitfalls, validator_checklist, status
                )
                VALUES (
                    %s, 'skill_lifecycle', 1, 'Lifecycle Skill',
                    repeat('c', 64), repeat('d', 64),
                    'qwen35_p2p_opd:v1',
                    'sop v1', 'ctx v1', 'pit v1', 'val v1', 'DRAFT'
                );
                """,
                (tid,),
            )

            # 4. Partial unique index idx_brain_skills_one_draft blocks second concurrent DRAFT
            cur.execute("SAVEPOINT sp_dup_draft;")
            with pytest.raises(psycopg.errors.UniqueViolation):
                cur.execute(
                    """
                    INSERT INTO graphlode_brain.domain_skills (
                        tenant_id, skill_id, version, skill_title,
                        parent_sha256, content_sha256, policy_fingerprint_sha256,
                        operating_sop, context_tool_playbook,
                        common_pitfalls, validator_checklist, status
                    )
                    VALUES (
                        %s, 'skill_lifecycle', 2, 'Duplicate Draft',
                        repeat('c', 64), repeat('e', 64), repeat('d', 64),
                        'sop v2', 'ctx v2', 'pit v2', 'val v2', 'DRAFT'
                    );
                    """,
                    (tid,),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_dup_draft;")

            # 5. DRAFT -> SUPERSEDED directly raises GL010
            cur.execute("SAVEPOINT sp_draft_sup;")
            with pytest.raises(psycopg.Error) as exc_sup:
                cur.execute(
                    """
                    UPDATE graphlode_brain.domain_skills
                       SET status = 'SUPERSEDED'
                     WHERE tenant_id = %s AND skill_id = 'skill_lifecycle' AND version = 1;
                    """,
                    (tid,),
                )
            assert exc_sup.value.sqlstate == "GL010"
            cur.execute("ROLLBACK TO SAVEPOINT sp_draft_sup;")

            # 6. DRAFT -> CUSTOMER_APPROVED without approved_by raises GL010 (missing_approved_by)
            cur.execute("SAVEPOINT sp_no_approver;")
            with pytest.raises(psycopg.Error) as exc_app:
                cur.execute(
                    """
                    UPDATE graphlode_brain.domain_skills
                       SET status = 'CUSTOMER_APPROVED', approved_by = '   '
                     WHERE tenant_id = %s AND skill_id = 'skill_lifecycle' AND version = 1;
                    """,
                    (tid,),
                )
            assert exc_app.value.sqlstate == "GL010"
            assert "missing_approved_by" in str(exc_app.value)
            cur.execute("ROLLBACK TO SAVEPOINT sp_no_approver;")

            # 7. CUSTOMER_REJECTED -> CUSTOMER_APPROVED directly raises GL010
            cur.execute(
                """
                UPDATE graphlode_brain.domain_skills
                   SET status = 'CUSTOMER_REJECTED'
                 WHERE tenant_id = %s AND skill_id = 'skill_lifecycle' AND version = 1;
                """,
                (tid,),
            )
            cur.execute("SAVEPOINT sp_rej_to_app;")
            with pytest.raises(psycopg.Error) as exc_rej:
                cur.execute(
                    """
                    UPDATE graphlode_brain.domain_skills
                       SET status = 'CUSTOMER_APPROVED', approved_by = 'sdm:alice'
                     WHERE tenant_id = %s AND skill_id = 'skill_lifecycle' AND version = 1;
                    """,
                    (tid,),
                )
            assert exc_rej.value.sqlstate == "GL010"
            assert "non_draft_skill_requires_draft_reset" in str(exc_rej.value)
            cur.execute("ROLLBACK TO SAVEPOINT sp_rej_to_app;")

            # Reset to DRAFT, then approve cleanly
            cur.execute(
                """
                UPDATE graphlode_brain.domain_skills
                   SET status = 'DRAFT'
                 WHERE tenant_id = %s AND skill_id = 'skill_lifecycle' AND version = 1;
                """,
                (tid,),
            )
            cur.execute(
                """
                UPDATE graphlode_brain.domain_skills
                   SET status = 'CUSTOMER_APPROVED', approved_by = 'sdm:alice'
                 WHERE tenant_id = %s AND skill_id = 'skill_lifecycle' AND version = 1;
                """,
                (tid,),
            )

            # 8. In-place UPDATE of any of the 20 material columns on APPROVED raises GL010
            for col_sql in (
                "skill_title = 'Tampered Skill Title'",
                "domain_summary = 'Tampered summary'",
                "evolution_round = 99",
                "operating_sop = 'tampered sop'",
                "lora_adapter_id = 'tampered_lora:v9'",
                "autonomy_tier = 'BOUNDED_AUTO_EXECUTE'",
                "is_external_safe = TRUE",
                'evidence_refs = \'[{"evidence_id":"ev:tampered"}]\'::jsonb',
                "probe_summary = '{\"tampered\":true}'::jsonb",
                "source_kind = 'OPERATOR_AUTHORED'",
            ):
                cur.execute("SAVEPOINT sp_mut_approved;")
                with pytest.raises(psycopg.Error) as exc_mut:
                    cur.execute(
                        f"""
                        UPDATE graphlode_brain.domain_skills
                           SET {col_sql}
                         WHERE tenant_id = %s AND skill_id = 'skill_lifecycle' AND version = 1;
                        """,
                        (tid,),
                    )
                assert exc_mut.value.sqlstate == "GL010"
                assert "immutable_approved_skill_version" in str(exc_mut.value)
                cur.execute("ROLLBACK TO SAVEPOINT sp_mut_approved;")

            conn.commit()
    finally:
        _deprovision(control_pool, tid)


def test_approve_v2_supersedes_v1_without_downtime_and_reject_v2_keeps_v1(
    db_pool: ConnectionCheckoutPool,
    control_pool: ConnectionCheckoutPool,
) -> None:
    tid = _uid("sk_ver")
    try:
        with db_pool.connection() as conn, conn.cursor() as cur:
            seed_tenant(cur, tenant_id=tid)
            conn.commit()

        # 1. Stage v1 DRAFT (auto-computing policy_fingerprint_sha256)
        sk_v1_in = _sample_skill_in(
            operating_sop="v1 SOP: enforce 3-way PO/GRN/Invoice match.",
            lora_adapter_id="lora_p2p:v1",
            evolution_round=0,
        )
        v1_draft = upsert_domain_skill_draft(
            db_pool,
            tenant_id=tid,
            skill=sk_v1_in,
            actor="miner:seed",
        )
        assert v1_draft.version == 1
        assert v1_draft.status == "DRAFT"
        assert v1_draft.parent_sha256 == "0" * 64
        assert v1_draft.content_sha256 == compute_skill_content_sha256(sk_v1_in)
        assert v1_draft.policy_drift_detected is False

        # Re-upserting while v1 is still DRAFT updates v1 in place without creating v2
        sk_v1b_in = _sample_skill_in(
            operating_sop="v1.1 SOP: enforce 3-way PO/GRN/Invoice match strictly.",
            lora_adapter_id="lora_p2p:v1",
            evolution_round=0,
        )
        v1_draft_updated = upsert_domain_skill_draft(
            db_pool,
            tenant_id=tid,
            skill=sk_v1b_in,
            actor="miner:seed",
            policy_fingerprint_sha256=v1_draft.policy_fingerprint_sha256,
        )
        assert v1_draft_updated.version == 1
        assert v1_draft_updated.operating_sop == sk_v1b_in.operating_sop

        # Unapproved DRAFT is NOT exported in executable skill markdown
        md_before = export_approved_skill_markdown(db_pool, tid)
        assert "skill_proc_p2p_match" not in md_before

        # 2. Approve v1 on Screen D
        v1_approved, seq1, hash1 = record_skill_decision(
            db_pool,
            tenant_id=tid,
            skill_id="skill_proc_p2p_match",
            actor="sdm:alice",
            decision="CUSTOMER_APPROVED",
            autonomy_tier="ASSISTED_APPROVAL",
            lora_adapter_id="lora_p2p:v1",
            note="Initial v1 sign-off",
        )
        assert v1_approved.version == 1
        assert v1_approved.status == "CUSTOMER_APPROVED"
        assert v1_approved.approved_by == "sdm:alice"
        assert v1_approved.approved_at is not None
        assert seq1 >= 1
        assert len(hash1) == 64

        # 3. Stage v2 DRAFT while v1 remains live CUSTOMER_APPROVED (zero downtime!)
        sk_v2_in = _sample_skill_in(
            operating_sop="v2 SOP: verify PO/GRN/Invoice match + check supplier hold.",
            lora_adapter_id="lora_p2p:v2",
            evolution_round=1,
            source_kind="HARNESS2_EVOLVED",
        )
        v2_draft = upsert_domain_skill_draft(
            db_pool,
            tenant_id=tid,
            skill=sk_v2_in,
            actor="evolver:harness2",
            policy_fingerprint_sha256=v1_approved.policy_fingerprint_sha256,
        )
        assert v2_draft.version == 2
        assert v2_draft.status == "DRAFT"
        assert v2_draft.parent_sha256 == v1_approved.content_sha256

        # Live CUSTOMER_APPROVED queries & skill.md export still return v1 uninterrupted!
        active_skills = list_domain_skills(db_pool, tid, include_superseded=False)
        assert [(s.version, s.status) for s in active_skills] == [
            (1, "CUSTOMER_APPROVED"),
            (2, "DRAFT"),
        ]
        md_during_v2_draft = export_approved_skill_markdown(db_pool, tid)
        assert "v1.1 SOP" in md_during_v2_draft
        assert "v2 SOP" not in md_during_v2_draft

        # 4. Approving v2 atomically marks v1 SUPERSEDED and promotes v2 to CUSTOMER_APPROVED
        v2_approved, seq2, _ = record_skill_decision(
            db_pool,
            tenant_id=tid,
            skill_id="skill_proc_p2p_match",
            actor="sdm:bob",
            decision="CUSTOMER_APPROVED",
            autonomy_tier="BOUNDED_AUTO_EXECUTE",
            lora_adapter_id="lora_p2p_opd:v2",
            note="Promote Harness2 v2",
        )
        assert seq2 > seq1
        assert v2_approved.version == 2
        assert v2_approved.status == "CUSTOMER_APPROVED"
        assert v2_approved.autonomy_tier == "BOUNDED_AUTO_EXECUTE"
        assert v2_approved.lora_adapter_id == "lora_p2p_opd:v2"

        non_sup = list_domain_skills(db_pool, tid, include_superseded=False)
        assert [(s.version, s.status) for s in non_sup] == [(2, "CUSTOMER_APPROVED")]

        all_vers = list_domain_skills(db_pool, tid, include_superseded=True)
        by_ver = {s.version: s for s in all_vers}
        assert by_ver[1].status == "SUPERSEDED"
        assert by_ver[1].approved_by == "sdm:alice"
        assert by_ver[2].status == "CUSTOMER_APPROVED"
        assert by_ver[2].approved_by == "sdm:bob"

        # 5. Attempting in-place lora_adapter_id mutation on approved v2 via store raises GL010
        with pytest.raises(SopPolicyViolationError) as exc_mut_v2:
            record_skill_decision(
                db_pool,
                tenant_id=tid,
                skill_id="skill_proc_p2p_match",
                version=2,
                actor="sdm:bob",
                decision="CUSTOMER_APPROVED",
                lora_adapter_id="illegal_in_place:v9",
            )
        assert exc_mut_v2.value.detail.code == "GL010"
        assert exc_mut_v2.value.detail.context.get("reason") == "immutable_approved_skill_version"

        # 6. Stage v3 DRAFT and REJECT it -> v2 remains CUSTOMER_APPROVED uninterrupted!
        sk_v3_in = _sample_skill_in(
            operating_sop="v3 SOP: overly aggressive hold candidate.",
            lora_adapter_id="lora_p2p:v3",
            evolution_round=2,
            source_kind="HARNESS2_EVOLVED",
        )
        v3_draft = upsert_domain_skill_draft(
            db_pool,
            tenant_id=tid,
            skill=sk_v3_in,
            actor="evolver:harness2",
            policy_fingerprint_sha256=v2_approved.policy_fingerprint_sha256,
        )
        assert v3_draft.version == 3
        assert v3_draft.parent_sha256 == v2_approved.content_sha256

        v3_rejected, _, _ = record_skill_decision(
            db_pool,
            tenant_id=tid,
            skill_id="skill_proc_p2p_match",
            actor="sdm:bob",
            decision="CUSTOMER_REJECTED",
            note="Rejected due to false-hold rate",
        )
        assert v3_rejected.version == 3
        assert v3_rejected.status == "CUSTOMER_REJECTED"

        after_reject = {
            s.version: s for s in list_domain_skills(db_pool, tid, include_superseded=True)
        }
        assert after_reject[1].status == "SUPERSEDED"
        assert after_reject[2].status == "CUSTOMER_APPROVED"
        assert after_reject[3].status == "CUSTOMER_REJECTED"

        # 7. Policy drift detection & Workbench snapshot + SKILL.md export
        with tenant_transaction(db_pool, tid, commit=True) as (_, cur):
            cur.execute(
                """
                INSERT INTO graphlode_brain.mined_rules (
                    tenant_id, rule_id, rule_kind, rule_tag, rule_title, severity,
                    ast_predicate, source_kind, status
                )
                VALUES (
                    %s, 'rule_new_qty_cap', 'MUTATION_GUARD', 'qty_cap',
                    'Max Qty 50', 'BLOCK',
                    %s::jsonb, 'DOCUMENT_MINED', 'DRAFT'
                );
                """,
                (
                    tid,
                    json.dumps(
                        {
                            "op": "collection_qty_cap",
                            "collection_path": "line_items",
                            "id_field": "product_id",
                            "target_id": "SKU-1",
                            "qty_field": "quantity",
                            "max_qty": 50,
                        }
                    ),
                ),
            )
            cur.execute(
                """
                UPDATE graphlode_brain.mined_rules
                   SET status = 'CUSTOMER_APPROVED', approved_by = 'sdm:bob'
                 WHERE tenant_id = %s AND rule_id = 'rule_new_qty_cap';
                """,
                (tid,),
            )

        wb = get_brain_workbench_snapshot(db_pool, tid)
        assert wb.kpis.approved_skills_count == 1
        assert wb.kpis.draft_skills_count == 0
        wb_v2 = next(s for s in wb.domain_skills if s.version == 2)
        assert wb_v2.status == "CUSTOMER_APPROVED"
        assert wb_v2.policy_drift_detected is True

        final_md = export_approved_skill_markdown(db_pool, tid)
        assert "skill_proc_p2p_match" in final_md
        assert "v2 SOP" in final_md
        assert "v3 SOP" not in final_md
        assert "v1.1 SOP" not in final_md

        audit_res = verify_audit_chain(db_pool, tid, tail_only=False)
        assert audit_res.valid is True
        assert audit_res.checked_rows >= 5
    finally:
        _deprovision(control_pool, tid)


def test_domain_skills_force_rls_tenant_and_access_scope_isolation_and_offboard_purge(
    db_pool: ConnectionCheckoutPool,
    control_pool: ConnectionCheckoutPool,
    db_endpoints: DbEndpoints,
) -> None:
    t_a = _uid("sk_rls_a")
    t_b = _uid("sk_rls_b")
    try:
        with db_pool.connection() as conn, conn.cursor() as cur:
            seed_tenant(cur, tenant_id=t_a)
            seed_tenant(cur, tenant_id=t_b)
            conn.commit()

        # Seed org:default and dept:qa skills on tenant A
        upsert_domain_skill_draft(
            db_pool,
            tenant_id=t_a,
            skill=_sample_skill_in(skill_id="skill_org_default", access_scope="org:default"),
            actor="miner:seed",
            access_scopes=("org:default", "dept:qa"),
        )
        qa_draft = upsert_domain_skill_draft(
            db_pool,
            tenant_id=t_a,
            skill=_sample_skill_in(skill_id="skill_dept_qa", access_scope="dept:qa"),
            actor="miner:seed",
            access_scopes=("dept:qa",),
        )
        assert qa_draft.access_scope == "dept:qa"

        # Approve dept:qa skill under narrowed ("dept:qa",) scope (without org:default)
        qa_app, qa_seq, _ = record_skill_decision(
            db_pool,
            tenant_id=t_a,
            skill_id="skill_dept_qa",
            actor="sdm:qa_lead",
            decision="CUSTOMER_APPROVED",
            access_scopes=("dept:qa",),
        )
        assert qa_app.status == "CUSTOMER_APPROVED"
        assert qa_seq == 0  # audit_trail SELECT requires org:default, but chain remains sealed!
        assert verify_audit_chain(db_pool, t_a, tail_only=False).valid is True

        # Unauthorized access_scope in upsert_domain_skill_draft raises PermissionError
        with pytest.raises(PermissionError, match="outside authorized scopes"):
            upsert_domain_skill_draft(
                db_pool,
                tenant_id=t_a,
                skill=_sample_skill_in(skill_id="skill_dept_hr", access_scope="dept:hr"),
                actor="miner:seed",
                access_scopes=("dept:qa",),
            )

        # Scope isolation inside tenant A
        assert [
            s.skill_id for s in list_domain_skills(db_pool, t_a, access_scopes=("dept:qa",))
        ] == ["skill_dept_qa"]
        assert list_domain_skills(db_pool, t_a, access_scopes=("dept:sales",)) == []
        assert [
            s.skill_id
            for s in list_domain_skills(db_pool, t_a, access_scopes=("org:default", "dept:qa"))
        ] == ["skill_dept_qa", "skill_org_default"]

        # Cross-tenant isolation: tenant B sees 0 skills across all scopes
        assert list_domain_skills(db_pool, t_b, access_scopes=("org:default", "dept:qa")) == []

        # Unset access_scopes GUC fails closed (0 rows on SELECT, RLS violation on INSERT);
        # mismatched tenant_id GUC raises GL007
        with db_pool.connection() as conn, conn.cursor() as cur:
            set_tenant(cur, t_a)
            cur.execute("SELECT count(*) FROM graphlode_brain.domain_skills;")
            assert cur.fetchone() == (0,)

            cur.execute("SAVEPOINT sp_no_scope_ins;")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                cur.execute(
                    """
                    INSERT INTO graphlode_brain.domain_skills (
                        tenant_id, skill_id, version, skill_title,
                        content_sha256, policy_fingerprint_sha256,
                        operating_sop, context_tool_playbook,
                        common_pitfalls, validator_checklist
                    )
                    VALUES (
                        %s, 'skill_no_scope', 1, 'No Scope',
                        repeat('a', 64), repeat('b', 64),
                        's', 'c', 'p', 'v'
                    );
                    """,
                    (t_a,),
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_no_scope_ins;")

            _set_brain_ctx(cur, t_a, "org:default")
            cur.execute("SAVEPOINT sp_wrong_tid;")
            with pytest.raises(psycopg.Error) as tid_exc:
                cur.execute(
                    """
                    INSERT INTO graphlode_brain.domain_skills (
                        tenant_id, skill_id, version, skill_title,
                        content_sha256, policy_fingerprint_sha256,
                        operating_sop, context_tool_playbook,
                        common_pitfalls, validator_checklist
                    )
                    VALUES (
                        %s, 'skill_wrong_tid', 1, 'Wrong Tid',
                        repeat('a', 64), repeat('b', 64),
                        's', 'c', 'p', 'v'
                    );
                    """,
                    (t_b,),
                )
            assert isinstance(map_psycopg_error(tid_exc.value), TenantContextError)
            cur.execute("ROLLBACK TO SAVEPOINT sp_wrong_tid;")
            conn.rollback()

        # Role isolation: graphlode_control and graphlode_graph_writer have ZERO privileges
        with control_pool.connection() as conn, conn.cursor() as cur:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                cur.execute("SELECT 1 FROM graphlode_brain.domain_skills LIMIT 1;")
            conn.rollback()

        with psycopg.connect(db_endpoints.migrator_dsn) as conn, conn.cursor() as cur:
            cur.execute("SET LOCAL ROLE graphlode_graph_writer;")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                cur.execute("SELECT 1 FROM graphlode_brain.domain_skills LIMIT 1;")
            conn.rollback()

        # Offboard tenant A via graphlode_control -> purges 100% of domain_skills across ALL scopes
        _deprovision(control_pool, t_a)
        with psycopg.connect(db_endpoints.migrator_dsn) as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM graphlode_brain.domain_skills WHERE tenant_id = %s;",
                (t_a,),
            )
            assert cur.fetchone() == (0,)
    finally:
        _deprovision(control_pool, t_a, t_b)


def test_domain_skill_pydantic_models_and_store_error_guards(
    db_pool: ConnectionCheckoutPool,
    control_pool: ConnectionCheckoutPool,
) -> None:
    # 1. Pydantic validation on DomainSkillIn, SkillUpsertRequest, SkillDecisionRequest
    sk = _sample_skill_in(lora_adapter_id="gemma4_12b/capa-lora:v3")
    req_up = SkillUpsertRequest(tenant_id="tenant_mfg_01", skill=sk, actor="op:alice")
    assert req_up.tenant_id == "tenant_mfg_01"
    req_dec = SkillDecisionRequest(
        decision="CUSTOMER_APPROVED",
        version=2,
        autonomy_tier="BOUNDED_AUTO_EXECUTE",
        lora_adapter_id="gemma4_12b/capa-lora:v3",
        note="Certified 0 escapes",
    )
    assert req_dec.version == 2

    with pytest.raises(ValidationError):
        _sample_skill_in(
            operating_sop="a" * 1001,
            context_tool_playbook="b" * 1000,
            common_pitfalls="c" * 1000,
            validator_checklist="d" * 1000,
        )
    with pytest.raises(ValidationError):
        _sample_skill_in(lora_adapter_id="bad space!")
    with pytest.raises(ValidationError):
        _sample_skill_in(skill_id="BAD-UPPER")
    with pytest.raises(ValidationError):
        SkillDecisionRequest(decision="CUSTOMER_APPROVED", lora_adapter_id="bad space!")

    # 2. Render worker & validator markdown + Response contracts
    rec = DomainSkillRecord(
        tenant_id="tenant_mfg_01",
        skill_id=sk.skill_id,
        version=1,
        skill_title=sk.skill_title,
        domain_summary=sk.domain_summary,
        evolution_round=0,
        parent_sha256="0" * 64,
        content_sha256=compute_skill_content_sha256(sk),
        policy_fingerprint_sha256="a" * 64,
        is_external_safe=False,
        autonomy_tier="ASSISTED_APPROVAL",
        lora_adapter_id=sk.lora_adapter_id,
        operating_sop=sk.operating_sop,
        context_tool_playbook=sk.context_tool_playbook,
        common_pitfalls=sk.common_pitfalls,
        validator_checklist=sk.validator_checklist,
        status="CUSTOMER_APPROVED",
    )
    worker_md = rec.render_worker_markdown()
    val_md = rec.render_validator_markdown()
    assert sk.operating_sop in worker_md
    assert sk.validator_checklist not in worker_md
    assert sk.validator_checklist in val_md
    assert BrainSkillUpsertResponse(skill=rec).skill.skill_id == sk.skill_id
    assert BrainSkillDecisionResponse(skill=rec, audit_seq=1, entry_hash="b" * 64).audit_seq == 1

    # 3. Store error guards (empty actor, invalid policy sha, missing skill_id/version)
    tid = _uid("sk_err")
    try:
        with db_pool.connection() as conn, conn.cursor() as cur:
            seed_tenant(cur, tenant_id=tid)
            conn.commit()

        with pytest.raises(ValueError, match="actor"):
            upsert_domain_skill_draft(db_pool, tenant_id=tid, skill=sk, actor="   ")
        with pytest.raises(ValueError, match="policy_fingerprint_sha256"):
            upsert_domain_skill_draft(
                db_pool,
                tenant_id=tid,
                skill=sk,
                actor="op:alice",
                policy_fingerprint_sha256="not-a-sha",
            )
        with pytest.raises(ValueError, match="actor"):
            record_skill_decision(
                db_pool,
                tenant_id=tid,
                skill_id=sk.skill_id,
                actor=" ",
                decision="DRAFT",
            )
        with pytest.raises(LookupError):
            record_skill_decision(
                db_pool,
                tenant_id=tid,
                skill_id="skill_missing_xyz",
                actor="sdm:alice",
                decision="DRAFT",
            )
        upsert_domain_skill_draft(db_pool, tenant_id=tid, skill=sk, actor="op:alice")
        with pytest.raises(LookupError):
            record_skill_decision(
                db_pool,
                tenant_id=tid,
                skill_id=sk.skill_id,
                version=99,
                actor="sdm:alice",
                decision="DRAFT",
            )
        status_check: BrainSkillStatus = "SUPERSEDED"
        assert status_check == "SUPERSEDED"
    finally:
        _deprovision(control_pool, tid)


def test_domain_skills_forbid_superseded_or_approved_draft_reset_and_verify_parent_sha256(
    db_pool: ConnectionCheckoutPool,
    control_pool: ConnectionCheckoutPool,
) -> None:
    tid = _uid("sk_imm_sha")
    try:
        with db_pool.connection() as conn, conn.cursor() as cur:
            seed_tenant(cur, tenant_id=tid)
            _set_brain_ctx(cur, tid)

            # 1. Forged non-genesis parent_sha256 on initial v1 INSERT raises GL010
            cur.execute("SAVEPOINT sp_bad_v1_parent;")
            with pytest.raises(psycopg.Error) as exc_v1_p:
                cur.execute(
                    """
                    INSERT INTO graphlode_brain.domain_skills (
                        tenant_id, skill_id, version, skill_title,
                        parent_sha256, content_sha256, policy_fingerprint_sha256,
                        operating_sop, context_tool_playbook,
                        common_pitfalls, validator_checklist, status
                    )
                    VALUES (
                        %s, 'skill_parent_guard', 1, 'Parent Guard v1',
                        repeat('f', 64), repeat('1', 64), repeat('2', 64),
                        'sop 1', 'ctx 1', 'pit 1', 'val 1', 'DRAFT'
                    );
                    """,
                    (tid,),
                )
            assert exc_v1_p.value.sqlstate == "GL010"
            cur.execute("ROLLBACK TO SAVEPOINT sp_bad_v1_parent;")
            conn.commit()

        # 2. upsert_domain_skill_draft ignores caller-forged parent_sha256 on v1 and v2!
        forged_v1 = _sample_skill_in(
            skill_id="skill_forged_lineage",
            operating_sop="v1 verified sop",
        ).model_copy(update={"parent_sha256": "f" * 64})
        v1_rec = upsert_domain_skill_draft(
            db_pool,
            tenant_id=tid,
            skill=forged_v1,
            actor="op:alice",
        )
        assert v1_rec.version == 1
        assert v1_rec.parent_sha256 == "0" * 64

        v1_app, _, _ = record_skill_decision(
            db_pool,
            tenant_id=tid,
            skill_id="skill_forged_lineage",
            actor="sdm:alice",
            decision="CUSTOMER_APPROVED",
        )

        # 3. CUSTOMER_APPROVED -> DRAFT raises GL010
        with pytest.raises(SopPolicyViolationError) as exc_app_draft:
            record_skill_decision(
                db_pool,
                tenant_id=tid,
                skill_id="skill_forged_lineage",
                version=1,
                actor="sdm:alice",
                decision="DRAFT",
            )
        assert exc_app_draft.value.detail.code == "GL010"

        # 4. Raw SQL v2 INSERT with wrong parent_sha256 while v1 is APPROVED -> GL010
        with tenant_transaction(db_pool, tid, commit=False) as (_, cur):
            for bad_parent in ("0" * 64, "e" * 64):
                cur.execute("SAVEPOINT sp_bad_v2_parent;")
                with pytest.raises(psycopg.Error) as exc_v2_p:
                    cur.execute(
                        """
                        INSERT INTO graphlode_brain.domain_skills (
                            tenant_id, skill_id, version, skill_title,
                            parent_sha256, content_sha256, policy_fingerprint_sha256,
                            operating_sop, context_tool_playbook,
                            common_pitfalls, validator_checklist, status
                        )
                        VALUES (
                            %s, 'skill_forged_lineage', 2, 'Forged v2',
                            %s, repeat('3', 64), repeat('2', 64),
                            'sop 2', 'ctx 2', 'pit 2', 'val 2', 'DRAFT'
                        );
                        """,
                        (tid, bad_parent),
                    )
                assert exc_v2_p.value.sqlstate == "GL010"
                cur.execute("ROLLBACK TO SAVEPOINT sp_bad_v2_parent;")

        # 5. Store upsert_domain_skill_draft ignores forged parent_sha256 & binds v1.content_sha256
        forged_v2 = _sample_skill_in(
            skill_id="skill_forged_lineage",
            operating_sop="v2 verified sop",
        ).model_copy(update={"parent_sha256": "9" * 64})
        v2_rec = upsert_domain_skill_draft(
            db_pool,
            tenant_id=tid,
            skill=forged_v2,
            actor="op:alice",
        )
        assert v2_rec.version == 2
        assert v2_rec.parent_sha256 == v1_app.content_sha256

        # Promote v2 -> CUSTOMER_APPROVED (v1 -> SUPERSEDED), preserving v2.parent_sha256
        v2_app, _, _ = record_skill_decision(
            db_pool,
            tenant_id=tid,
            skill_id="skill_forged_lineage",
            version=2,
            actor="sdm:alice",
            decision="CUSTOMER_APPROVED",
        )
        assert v2_app.parent_sha256 == v1_app.content_sha256

        # 6. SUPERSEDED -> * (DRAFT, CUSTOMER_REJECTED, SUPERSEDED, CUSTOMER_APPROVED) raise GL010
        with tenant_transaction(db_pool, tid, commit=False) as (_, cur):
            for target_status in ("DRAFT", "CUSTOMER_REJECTED", "SUPERSEDED", "CUSTOMER_APPROVED"):
                cur.execute("SAVEPOINT sp_sup_transition;")
                with pytest.raises(psycopg.Error) as exc_sup_tr:
                    cur.execute(
                        """
                        UPDATE graphlode_brain.domain_skills
                           SET status = %s
                         WHERE tenant_id = %s
                           AND skill_id = 'skill_forged_lineage'
                           AND version = 1;
                        """,
                        (target_status, tid),
                    )
                assert exc_sup_tr.value.sqlstate == "GL010"
                cur.execute("ROLLBACK TO SAVEPOINT sp_sup_transition;")

        # 7. Deactivate APPROVED v2 -> CUSTOMER_REJECTED succeeds; 2-step -> DRAFT raises GL010
        v2_deactivated, _, _ = record_skill_decision(
            db_pool,
            tenant_id=tid,
            skill_id="skill_forged_lineage",
            version=2,
            actor="sdm:alice",
            decision="CUSTOMER_REJECTED",
        )
        assert v2_deactivated.status == "CUSTOMER_REJECTED"

        with pytest.raises(SopPolicyViolationError) as exc_two_step:
            record_skill_decision(
                db_pool,
                tenant_id=tid,
                skill_id="skill_forged_lineage",
                version=2,
                actor="sdm:alice",
                decision="DRAFT",
            )
        assert exc_two_step.value.detail.code == "GL010"

        # 8. Staging v3 with no active APPROVED version binds parent_sha256 to v2.content_sha256
        v3_rec = upsert_domain_skill_draft(
            db_pool,
            tenant_id=tid,
            skill=_sample_skill_in(
                skill_id="skill_forged_lineage",
                operating_sop="v3 fresh sop after deactivation",
            ).model_copy(update={"parent_sha256": "a" * 64}),
            actor="op:alice",
        )
        assert v3_rec.version == 3
        assert v3_rec.parent_sha256 == v2_app.content_sha256
    finally:
        _deprovision(control_pool, tid)
