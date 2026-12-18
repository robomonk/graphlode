"""Comprehensive v0.2.0 tests for DEFECT-2026-016, DEFECT-2026-017, and Gate 12 (G12 / GL010)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import statistics
import sys
import uuid
from decimal import Decimal
from typing import Any

import psycopg
import pytest

from graphlode.db.errors import (
    RulesetUnsignedError,
    SopPolicyViolationError,
    TenantContextError,
    map_psycopg_error,
)
from graphlode.sandbox.engine import ConnectionCheckoutPool, SandboxEngine
from graphlode.sandbox.models import DryRunRequest, LedgerEntrySpec
from graphlode.workbench.models import ScorecardQuery, validate_sop_condition_ast_py
from graphlode.workbench.scorecard import ScorecardService
from tests.conftest import (
    DbEndpoints,
    seed_agreement,
    seed_domain_entity,
    seed_engineer,
    seed_tenant,
    seed_work_event,
    set_tenant,
)


def _sha256_hex(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


def _commit_batch(
    engine: SandboxEngine,
    *,
    tenant_id: str,
    event_id: uuid.UUID,
    agreement_id: uuid.UUID,
    engineer_id: str,
    sink_legs: list[tuple[str, str | None, Decimal, uuid.UUID | None]],
    episode_id: str = "ep-v020",
    commit: bool = True,
    conn: psycopg.Connection[Any] | None = None,
) -> Any:
    total_hours = sum((h for _, _, h, _ in sink_legs), Decimal("0.00"))
    entries = [
        LedgerEntrySpec(
            event_id=event_id,
            agreement_id=agreement_id,
            engineer_id=engineer_id,
            bucket="ENGINEER_CAPACITY_SOURCE",
            realization_class=None,
            debit_hours=Decimal("0.00"),
            credit_hours=total_hours,
            economic_value=Decimal("0.00"),
            provenance_entity_uid=None,
        )
    ]
    for bucket, rc, hrs, prov_uid in sink_legs:
        entries.append(
            LedgerEntrySpec(
                event_id=event_id,
                agreement_id=agreement_id,
                engineer_id=engineer_id,
                bucket=bucket,  # type: ignore[arg-type]
                realization_class=rc,  # type: ignore[arg-type]
                debit_hours=hrs,
                credit_hours=Decimal("0.00"),
                economic_value=None,
                provenance_entity_uid=prov_uid,
            )
        )
    req = DryRunRequest(
        tenant_id=tenant_id,
        episode_id=episode_id,
        attempt_index=0,
        commit=commit,
        ledger_entries=entries,
    )
    return engine.dry_run(req, conn=conn)


def _insert_sop_predicate(
    cur: psycopg.Cursor[Any],
    *,
    tenant_id: str,
    sop_rule_code: str,
    applies_to_buckets: list[str],
    condition_ast: dict[str, Any],
    effect: str,
    effect_params: dict[str, Any] | None = None,
    remediation_hint: str = "Follow tenant SOP.",
    status: str = "DRAFT",
    source_doc_sha256: str | None = None,
    agreement_id: uuid.UUID | None = None,
) -> uuid.UUID:
    doc_hash = source_doc_sha256 or _sha256_hex(f"{tenant_id}:{sop_rule_code}")
    cur.execute(
        """
        INSERT INTO graphlode.tenant_sop_predicates (
            tenant_id, agreement_id, sop_rule_code, status,
            source_doc_sha256, signed_off_by, applies_to_buckets,
            condition_ast, effect, effect_params, remediation_hint
        )
        VALUES (
            %s, %s, %s, 'DRAFT',
            %s, NULL, %s::text[],
            %s::jsonb, %s, %s::jsonb, %s
        )
        RETURNING predicate_id;
        """,
        (
            tenant_id,
            agreement_id,
            sop_rule_code,
            doc_hash,
            applies_to_buckets,
            json.dumps(condition_ast),
            effect,
            json.dumps(effect_params or {}),
            remediation_hint,
        ),
    )
    row = cur.fetchone()
    assert row is not None
    pred_id = row[0] if isinstance(row[0], uuid.UUID) else uuid.UUID(str(row[0]))
    if status == "SDM_SIGNED_OFF":
        cur.execute(
            """
            UPDATE graphlode.tenant_sop_predicates
               SET status = 'SDM_SIGNED_OFF',
                   signed_off_by = 'sdm@msp.example'
             WHERE tenant_id = %s AND predicate_id = %s;
            """,
            (tenant_id, pred_id),
        )
    elif status == "REVOKED":
        cur.execute(
            """
            UPDATE graphlode.tenant_sop_predicates
               SET status = 'REVOKED'
             WHERE tenant_id = %s AND predicate_id = %s;
            """,
            (tenant_id, pred_id),
        )
    return pred_id


# =============================================================================
# 1. DEFECT-2026-016: Temporal Rate Schedules, Boundary Splitting, Routing, Roles
# =============================================================================


def test_defect_016_rate_schedule_step_and_clause_override(
    db_endpoints: DbEndpoints,
) -> None:
    """Mid-period rate_schedule steps, scalar rate, salaried_rate, and clause rate_schedule work."""
    tid = f"t_d16_sched_{uuid.uuid4().hex[:6]}"
    eng_id = f"eng_d16_{uuid.uuid4().hex[:6]}"

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(
            ccur,
            engineer_id=eng_id,
            loaded_hourly_cost="90.00",
            skill_tags=["network"],
        )

    pool = ConnectionCheckoutPool(dsn=db_endpoints.app_dsn, min_size=1, max_size=4)
    engine = SandboxEngine(pool)
    try:
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
            with conn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid, timezone_iana="UTC")
                agr_id = seed_agreement(
                    cur,
                    tenant_id=tid,
                    archetype="AYCE",
                    rate_card_matrix={"STANDARD": 180.0, "AFTER_HOURS": 270.0},
                    rate_schedule=[
                        {
                            "effective_from": "2026-01-01T00:00:00Z",
                            "effective_to": "2026-06-01T00:00:00Z",
                            "rate_card_matrix": {"STANDARD": 200.0, "AFTER_HOURS": 300.0},
                            "salaried_hourly_rate": 95.0,
                        },
                        {
                            "effective_from": "2026-06-01T00:00:00Z",
                            "effective_to": None,
                            "rate_card_matrix": {"STANDARD": 250.0, "AFTER_HOURS": 375.0},
                            "salaried_rate": 110.0,
                        },
                    ],
                )
                clause_base = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="contract_clause",
                    external_entity_ref="cl-var-base",
                    canonical_payload={
                        "external_agreement_ref": "agr-001",
                        "clause_role": "BILLABLE_VARIATION",
                    },
                )
                clause_override = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="contract_clause",
                    external_entity_ref="cl-var-override",
                    canonical_payload={
                        "external_agreement_ref": "agr-001",
                        "clause_role": "BILLABLE_VARIATION",
                        "rate_schedule": [
                            {
                                "effective_from": "2026-06-01T00:00:00Z",
                                "effective_to": None,
                                "rate": 280.0,
                            }
                        ],
                    },
                )
                ev_pre = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref="tkt-pre-june",
                    service_timestamp="2026-05-20T10:00:00Z",
                )
                ev_post = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref="tkt-post-june",
                    service_timestamp="2026-06-15T10:00:00Z",
                )
                ev_sal = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref="tkt-sal-june",
                    service_timestamp="2026-06-15T11:00:00Z",
                )
                ev_cl_ov = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref="tkt-clause-sched",
                    service_timestamp="2026-06-15T12:00:00Z",
                )
            conn.commit()

        # Pre-step: 2.00h * 200.00 = 400.00
        r_pre = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_pre,
            agreement_id=agr_id,
            engineer_id=eng_id,
            sink_legs=[
                ("VARIATION_DRAFT_OR_APPROVED", "HARD_EXTERNAL_CASH", Decimal("2.00"), clause_base)
            ],
        )
        assert r_pre.valid and r_pre.committed

        # Post-step: 2.00h * 250.00 = 500.00
        r_post = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_post,
            agreement_id=agr_id,
            engineer_id=eng_id,
            sink_legs=[
                ("VARIATION_DRAFT_OR_APPROVED", "HARD_EXTERNAL_CASH", Decimal("2.00"), clause_base)
            ],
        )
        assert r_post.valid and r_post.committed

        # Post-step salaried_rate alias: 2.00h * 110.00 = 220.00
        r_sal = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_sal,
            agreement_id=agr_id,
            engineer_id=eng_id,
            sink_legs=[
                (
                    "VARIATION_DRAFT_OR_APPROVED",
                    "INTERCEPTED_SALARIED_HOURS",
                    Decimal("2.00"),
                    clause_base,
                )
            ],
        )
        assert r_sal.valid and r_sal.committed

        # Clause-level scalar rate_schedule override: 2.00h * 280.00 = 560.00
        r_cl = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_cl_ov,
            agreement_id=agr_id,
            engineer_id=eng_id,
            sink_legs=[
                (
                    "VARIATION_DRAFT_OR_APPROVED",
                    "HARD_EXTERNAL_CASH",
                    Decimal("2.00"),
                    clause_override,
                )
            ],
        )
        assert r_cl.valid and r_cl.committed

        with (
            psycopg.connect(db_endpoints.app_dsn, autocommit=False) as vconn,
            vconn.cursor() as vcur,
        ):
            set_tenant(vcur, tid)
            vcur.execute(
                """
                SELECT we.external_event_ref, l.economic_value
                  FROM graphlode.conservation_ledger l
                  JOIN graphlode.work_events we ON we.event_id = l.event_id
                 WHERE l.tenant_id = %s
                   AND l.bucket = 'VARIATION_DRAFT_OR_APPROVED'
                 ORDER BY l.tenant_seq ASC;
                """,
                (tid,),
            )
            vals = {r[0]: Decimal(str(r[1])) for r in vcur.fetchall()}
            assert vals == {
                "tkt-pre-june": Decimal("400.00"),
                "tkt-post-june": Decimal("500.00"),
                "tkt-sal-june": Decimal("220.00"),
                "tkt-clause-sched": Decimal("560.00"),
            }
            vcur.execute("SELECT * FROM graphlode.verify_chain_integrity(%s);", (tid,))
            chain = vcur.fetchone()
            assert chain is not None and chain[0] is True and chain[2] is None
    finally:
        pool.close()


def test_defect_016_boundary_shift_splitting_and_overlapping_agreement(
    db_endpoints: DbEndpoints,
) -> None:
    """Shifts straddling rate_schedule or superseding signed agreement boundaries prorate."""
    tid = f"t_d16_split_{uuid.uuid4().hex[:6]}"
    eng_id = f"eng_d16s_{uuid.uuid4().hex[:6]}"

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(ccur, engineer_id=eng_id, loaded_hourly_cost="90.00")

    pool = ConnectionCheckoutPool(dsn=db_endpoints.app_dsn, min_size=1, max_size=4)
    engine = SandboxEngine(pool)
    try:
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
            with conn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid, timezone_iana="UTC")
                # Agreement 1: rate schedule stepping at 2026-06-01T12:00:00Z (Monday UTC)
                agr_sched = seed_agreement(
                    cur,
                    tenant_id=tid,
                    external_agreement_ref="agr-sched",
                    archetype="AYCE",
                    valid_window="[2026-01-01T00:00:00Z,2027-01-01T00:00:00Z)",
                    rate_card_matrix={"STANDARD": 200.0, "AFTER_HOURS": 300.0},
                    rate_schedule=[
                        {
                            "effective_from": "2026-01-01T00:00:00Z",
                            "effective_to": "2026-06-01T12:00:00Z",
                            "rate_card_matrix": {"STANDARD": 200.0, "AFTER_HOURS": 300.0},
                            "salaried_hourly_rate": 80.0,
                        },
                        {
                            "effective_from": "2026-06-01T12:00:00Z",
                            "effective_to": None,
                            "rate_card_matrix": {"STANDARD": 250.0, "AFTER_HOURS": 375.0},
                            "salaried_hourly_rate": 100.0,
                        },
                    ],
                )
                # Overlapping superseding signed TM agreement starting 2026-07-01T12:00:00Z
                agr_tm_old = seed_agreement(
                    cur,
                    tenant_id=tid,
                    external_agreement_ref="agr-tm-v1",
                    archetype="TM",
                    valid_window="[2026-01-01T00:00:00Z,2026-08-01T00:00:00Z)",
                    rate_card_matrix={"STANDARD": 180.0, "AFTER_HOURS": 270.0},
                )
                _agr_tm_new = seed_agreement(
                    cur,
                    tenant_id=tid,
                    external_agreement_ref="agr-tm-v2",
                    archetype="TM",
                    valid_window="[2026-07-01T12:00:00Z,2027-01-01T00:00:00Z)",
                    rate_card_matrix={"STANDARD": 240.0, "AFTER_HOURS": 360.0},
                    supersedes_agreement_id=agr_tm_old,
                )
                # Unrelated concurrent signed TM agreement MUST NOT hijack agr_tm_old pricing (H3)
                _agr_tm_unrelated = seed_agreement(
                    cur,
                    tenant_id=tid,
                    external_agreement_ref="agr-tm-unrelated",
                    archetype="TM",
                    valid_window="[2026-07-01T11:30:00Z,2027-01-01T00:00:00Z)",
                    rate_card_matrix={"STANDARD": 999.0, "AFTER_HOURS": 999.0},
                )
                cl_sched = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="contract_clause",
                    external_entity_ref="cl-sched",
                    canonical_payload={
                        "external_agreement_ref": "agr-sched",
                        "clause_role": "BILLABLE_VARIATION",
                    },
                )
                cl_tm = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="contract_clause",
                    external_entity_ref="cl-tm",
                    canonical_payload={
                        "external_agreement_ref": "agr-tm-v1",
                        "clause_role": "BILLABLE_VARIATION",
                    },
                )
                # 1. Explicit shift_start..shift_end straddling 12:00Z: 2h*200 + 2h*250 = 900.00
                ev_explicit = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_sched,
                    external_event_ref="tkt-split-explicit",
                    service_timestamp="2026-06-01T10:00:00Z",
                    shift_start_ts="2026-06-01T10:00:00Z",
                    shift_end_ts="2026-06-01T14:00:00Z",
                )
                # 2. Implicit span (service_ts + 4h) straddling 12:00Z salaried: 2*80+2*100=360
                ev_implicit_sal = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_sched,
                    external_event_ref="tkt-split-salaried",
                    service_timestamp="2026-06-01T10:00:00Z",
                )
                # 3. Shift straddling superseding signed agreement boundary 2026-07-01T12:00:00Z:
                #    1.00h @ 180 + 3.00h @ 240 = 900.00
                ev_overlap = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_tm_old,
                    external_event_ref="tkt-split-overlap",
                    service_timestamp="2026-07-01T11:00:00Z",
                    shift_start_ts="2026-07-01T11:00:00Z",
                    shift_end_ts="2026-07-01T15:00:00Z",
                )
            conn.commit()

        assert _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_explicit,
            agreement_id=agr_sched,
            engineer_id=eng_id,
            sink_legs=[
                ("VARIATION_DRAFT_OR_APPROVED", "HARD_EXTERNAL_CASH", Decimal("4.00"), cl_sched)
            ],
        ).committed
        assert _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_implicit_sal,
            agreement_id=agr_sched,
            engineer_id=eng_id,
            sink_legs=[
                (
                    "VARIATION_DRAFT_OR_APPROVED",
                    "INTERCEPTED_SALARIED_HOURS",
                    Decimal("4.00"),
                    cl_sched,
                )
            ],
        ).committed
        assert _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_overlap,
            agreement_id=agr_tm_old,
            engineer_id=eng_id,
            sink_legs=[
                ("VARIATION_DRAFT_OR_APPROVED", "HARD_EXTERNAL_CASH", Decimal("4.00"), cl_tm)
            ],
        ).committed

        with (
            psycopg.connect(db_endpoints.app_dsn, autocommit=False) as vconn,
            vconn.cursor() as vcur,
        ):
            set_tenant(vcur, tid)
            vcur.execute(
                """
                SELECT we.external_event_ref, l.economic_value
                  FROM graphlode.conservation_ledger l
                  JOIN graphlode.work_events we ON we.event_id = l.event_id
                 WHERE l.tenant_id = %s
                   AND l.bucket = 'VARIATION_DRAFT_OR_APPROVED';
                """,
                (tid,),
            )
            vals = {r[0]: Decimal(str(r[1])) for r in vcur.fetchall()}
            assert vals == {
                "tkt-split-explicit": Decimal("900.00"),
                "tkt-split-salaried": Decimal("360.00"),
                "tkt-split-overlap": Decimal("900.00"),
            }
    finally:
        pool.close()


def test_defect_016_engagement_realization_routing_and_clause_roles(
    db_endpoints: DbEndpoints,
) -> None:
    """GL005 enforces engagement:* realization routing and clause_role (direct + parent)."""
    tid = f"t_d16_route_{uuid.uuid4().hex[:6]}"
    eng_sal = f"eng_sal_{uuid.uuid4().hex[:6]}"
    eng_sub = f"eng_sub_{uuid.uuid4().hex[:6]}"
    eng_any = f"eng_any_{uuid.uuid4().hex[:6]}"

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(
            ccur,
            engineer_id=eng_sal,
            loaded_hourly_cost="90.00",
            skill_tags=["network", "engagement:salaried"],
        )
        seed_engineer(
            ccur,
            engineer_id=eng_sub,
            loaded_hourly_cost="140.00",
            skill_tags=["cloud", "engagement:subcontractor"],
        )
        seed_engineer(
            ccur,
            engineer_id=eng_any,
            loaded_hourly_cost="110.00",
            skill_tags=["engagement:hybrid"],
        )

    pool = ConnectionCheckoutPool(dsn=db_endpoints.app_dsn, min_size=1, max_size=4)
    engine = SandboxEngine(pool)
    try:
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
            with conn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid, timezone_iana="UTC")
                # TM agreement with default routing
                agr_tm = seed_agreement(
                    cur,
                    tenant_id=tid,
                    external_agreement_ref="agr-tm-default",
                    archetype="TM",
                    rate_card_matrix={"STANDARD": 200.0, "AFTER_HOURS": 300.0},
                )
                # AYCE agreement with explicit realization_routing including ANY escape hatch
                agr_ayce = seed_agreement(
                    cur,
                    tenant_id=tid,
                    external_agreement_ref="agr-ayce-route",
                    archetype="AYCE",
                    realization_routing={
                        "engagement:salaried": "INTERCEPTED_SALARIED_HOURS",
                        "engagement:hybrid": "ANY",
                    },
                )
                cl_tm_billable = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="contract_clause",
                    external_entity_ref="cl-tm-bill",
                    canonical_payload={
                        "external_agreement_ref": "agr-tm-default",
                        "clause_role": "BILLABLE_VARIATION",
                    },
                )
                cl_ayce_covered = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="contract_clause",
                    external_entity_ref="cl-ayce-cov",
                    canonical_payload={
                        "external_agreement_ref": "agr-ayce-route",
                        "clause_role": "COVERED_SCOPE",
                    },
                )
                cl_ayce_billable = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="contract_clause",
                    external_entity_ref="cl-ayce-bill",
                    canonical_payload={
                        "external_agreement_ref": "agr-ayce-route",
                        "clause_role": "BILLABLE_VARIATION",
                    },
                )
                rr_bad_parent = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="rule_revision",
                    external_entity_ref="rr-bad-parent",
                    canonical_payload={
                        "rule_slug": "rr_bad_parent",
                        "rule_spec": {"provenance_entity_uid": str(cl_ayce_covered)},
                    },
                )
                ev_tm = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_tm,
                    external_event_ref="tkt-tm-1",
                    service_timestamp="2026-06-15T10:00:00Z",
                )
                ev_ayce = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_ayce,
                    external_event_ref="tkt-ayce-1",
                    service_timestamp="2026-06-15T10:00:00Z",
                )
            conn.commit()

        # 1. Salaried engineer booking HARD_EXTERNAL_CASH on TM -> GL005 routing mismatch
        res_sal_bad = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_tm,
            agreement_id=agr_tm,
            engineer_id=eng_sal,
            sink_legs=[
                (
                    "VARIATION_DRAFT_OR_APPROVED",
                    "HARD_EXTERNAL_CASH",
                    Decimal("2.00"),
                    cl_tm_billable,
                )
            ],
            commit=False,
        )
        assert not res_sal_bad.valid
        assert res_sal_bad.gl_code == "GL005"
        assert res_sal_bad.detail is not None
        assert res_sal_bad.detail["context"]["reason"] == "engagement_realization_mismatch"
        assert (
            res_sal_bad.detail["context"]["expected_realization_class"]
            == "INTERCEPTED_SALARIED_HOURS"
        )
        assert res_sal_bad.detail["context"]["expected_rate_basis"] == "loaded_hourly_cost"

        # Salaried engineer booking INTERCEPTED_SALARIED_HOURS on TM -> valid!
        res_sal_ok = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_tm,
            agreement_id=agr_tm,
            engineer_id=eng_sal,
            sink_legs=[
                (
                    "VARIATION_DRAFT_OR_APPROVED",
                    "INTERCEPTED_SALARIED_HOURS",
                    Decimal("2.00"),
                    cl_tm_billable,
                )
            ],
            commit=False,
        )
        assert res_sal_ok.valid

        # 2. Subcontractor booking INTERCEPTED_SALARIED_HOURS on TM -> GL005 mismatch
        res_sub_bad = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_tm,
            agreement_id=agr_tm,
            engineer_id=eng_sub,
            sink_legs=[
                (
                    "VARIATION_DRAFT_OR_APPROVED",
                    "INTERCEPTED_SALARIED_HOURS",
                    Decimal("2.00"),
                    cl_tm_billable,
                )
            ],
            commit=False,
        )
        assert not res_sub_bad.valid
        assert res_sub_bad.gl_code == "GL005"
        assert res_sub_bad.detail is not None
        assert res_sub_bad.detail["context"]["expected_realization_class"] == "HARD_EXTERNAL_CASH"

        # 3. Hybrid engineer with explicit 'ANY' routing -> allows HARD_EXTERNAL_CASH
        res_any_ok = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_ayce,
            agreement_id=agr_ayce,
            engineer_id=eng_any,
            sink_legs=[
                (
                    "VARIATION_DRAFT_OR_APPROVED",
                    "HARD_EXTERNAL_CASH",
                    Decimal("2.00"),
                    cl_ayce_billable,
                )
            ],
            commit=False,
        )
        assert res_any_ok.valid

        # 4. Direct clause with clause_role='COVERED_SCOPE' on VARIATION -> GL005 mismatch
        res_role_direct = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_ayce,
            agreement_id=agr_ayce,
            engineer_id=eng_any,
            sink_legs=[
                (
                    "VARIATION_DRAFT_OR_APPROVED",
                    "HARD_EXTERNAL_CASH",
                    Decimal("2.00"),
                    cl_ayce_covered,
                )
            ],
            commit=False,
        )
        assert not res_role_direct.valid
        assert res_role_direct.gl_code == "GL005"
        assert res_role_direct.detail is not None
        assert res_role_direct.detail["context"]["reason"] == "clause_role_mismatch"
        assert (
            str(cl_ayce_billable)
            in res_role_direct.detail["context"]["billable_variation_clause_uids"]
        )

        # 5. rule_revision citing parent COVERED_SCOPE clause -> GL005 clause_role_mismatch
        res_role_parent = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_ayce,
            agreement_id=agr_ayce,
            engineer_id=eng_any,
            sink_legs=[
                (
                    "VARIATION_DRAFT_OR_APPROVED",
                    "HARD_EXTERNAL_CASH",
                    Decimal("2.00"),
                    rr_bad_parent,
                )
            ],
            commit=False,
        )
        assert not res_role_parent.valid
        assert res_role_parent.gl_code == "GL005"
        assert res_role_parent.detail is not None
        assert res_role_parent.detail["context"]["reason"] == "clause_role_mismatch"
    finally:
        pool.close()


def test_defect_016_gl002_fingerprint_drift_on_v020_columns(
    db_endpoints: DbEndpoints,
) -> None:
    """Mutating v0.2.0 agreement terms on a signed agreement triggers GL002 fingerprint drift."""
    tid = f"t_d16_gl2_{uuid.uuid4().hex[:6]}"
    eng_id = f"eng_d16g_{uuid.uuid4().hex[:6]}"

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(ccur, engineer_id=eng_id)

    with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
        with conn.cursor() as cur:
            seed_tenant(cur, tenant_id=tid)
            agr_id = seed_agreement(cur, tenant_id=tid, archetype="AYCE")
            # Seal fingerprint explicitly via compute_agreement_terms_sha256
            cur.execute(
                """
                UPDATE graphlode.agreements
                   SET signed_terms_sha256 = graphlode.compute_agreement_terms_sha256(%s, %s)
                 WHERE agreement_id = %s;
                """,
                (tid, agr_id, agr_id),
            )
            ev_id = seed_work_event(cur, tenant_id=tid, agreement_id=agr_id)
            cl_id = seed_domain_entity(
                cur,
                tenant_id=tid,
                entity_type="contract_clause",
                external_entity_ref="cl-gl2-v020",
                canonical_payload={"external_agreement_ref": "agr-001"},
            )
            # Mutate rate_schedule without re-signing -> fingerprint drifts!
            sched_patch = json.dumps([{"effective_from": "2026-06-01T00:00:00Z", "rate": 299.0}])
            cur.execute(
                """
                UPDATE graphlode.agreements
                   SET rate_schedule = %s::jsonb
                 WHERE agreement_id = %s;
                """,
                (sched_patch, agr_id),
            )
            batch_id = uuid.uuid4()
            cur.execute(
                """
                INSERT INTO graphlode.conservation_ledger (
                    tx_batch_id, tenant_id, event_id, agreement_id, engineer_id,
                    bucket, realization_class, debit_hours, credit_hours, economic_value,
                    provenance_entity_uid
                ) VALUES
                    (%s, %s, %s, %s, %s, 'ENGINEER_CAPACITY_SOURCE', NULL, 0.00, 1.00, 0.00, NULL),
                    (%s, %s, %s, %s, %s, 'VARIATION_DRAFT_OR_APPROVED', 'HARD_EXTERNAL_CASH',
                     1.00, 0.00, 299.00, %s);
                """,
                (
                    batch_id,
                    tid,
                    ev_id,
                    agr_id,
                    eng_id,
                    batch_id,
                    tid,
                    ev_id,
                    agr_id,
                    eng_id,
                    cl_id,
                ),
            )
            with pytest.raises(psycopg.Error) as exc_info:
                cur.execute("SET CONSTRAINTS ALL IMMEDIATE;")
            translated = map_psycopg_error(exc_info.value)
            assert isinstance(translated, RulesetUnsignedError)
            assert translated.detail.code == "GL002"
            assert translated.detail.context.get("reason") == "signed_terms_fingerprint_drift"
        conn.rollback()


# =============================================================================
# 2. DEFECT-2026-017: Active Waiver Precedence, Prepaid Exhaustion, Opt-In B1
# =============================================================================


def test_defect_017_active_internal_waiver_precedence_gl004(
    db_endpoints: DbEndpoints,
) -> None:
    """Active internal waiver blocks VARIATION (GL004); expired/spoofed/superseded do not."""
    tid = f"t_d17_wav_{uuid.uuid4().hex[:6]}"
    eng_id = f"eng_d17w_{uuid.uuid4().hex[:6]}"

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(ccur, engineer_id=eng_id, loaded_hourly_cost="95.00")

    pool = ConnectionCheckoutPool(dsn=db_endpoints.app_dsn, min_size=1, max_size=4)
    engine = SandboxEngine(pool)
    try:
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
            with conn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid, timezone_iana="UTC")
                agr_id = seed_agreement(cur, tenant_id=tid, archetype="AYCE")
                cl_bill = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="contract_clause",
                    external_entity_ref="cl-bill-w",
                    canonical_payload={
                        "external_agreement_ref": "agr-001",
                        "clause_role": "BILLABLE_VARIATION",
                    },
                )
                ev_active = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref="tkt-waived",
                    service_timestamp="2026-06-15T10:00:00Z",
                )
                ev_spoofed = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref="tkt-spoofed",
                    service_timestamp="2026-06-15T10:00:00Z",
                )
                ev_expired = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref="tkt-expired",
                    service_timestamp="2026-06-15T10:00:00Z",
                )
                ev_superseded = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref="tkt-superseded",
                    service_timestamp="2026-06-15T10:00:00Z",
                )

                # Active verified internal waiver governing ev_active
                waiver_active = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="waiver",
                    external_entity_ref="waiver-active-1",
                    valid_window="[2026-06-01T00:00:00Z,2026-07-01T00:00:00Z)",
                    canonical_payload={
                        "event_id": str(ev_active),
                        "author_is_internal_staff": True,
                        "author_email": "sdm@msp.example",
                        "author_role": "SDM",
                        "waiver_granted": True,
                    },
                )
                # Spoofed client waiver on ev_spoofed (author_is_internal_staff=False)
                _waiver_spoof = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="waiver",
                    external_entity_ref="waiver-spoof",
                    valid_window="[2026-06-01T00:00:00Z,2026-07-01T00:00:00Z)",
                    canonical_payload={
                        "event_id": str(ev_spoofed),
                        "author_is_internal_staff": False,
                        "waiver_granted": True,
                    },
                )
                # Expired internal waiver on ev_expired
                _waiver_exp = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="waiver",
                    external_entity_ref="waiver-expired",
                    valid_window="[2026-05-01T00:00:00Z,2026-06-01T00:00:00Z)",
                    canonical_payload={
                        "event_id": str(ev_expired),
                        "author_is_internal_staff": True,
                        "waiver_granted": True,
                    },
                )
                # Explicitly superseded waiver on ev_superseded
                _waiver_sup = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="waiver",
                    external_entity_ref="waiver-sup",
                    valid_window="[2026-06-01T00:00:00Z,2026-07-01T00:00:00Z)",
                    canonical_payload={
                        "event_id": str(ev_superseded),
                        "author_is_internal_staff": True,
                        "waiver_granted": True,
                        "superseded": True,
                    },
                )
            conn.commit()

        # Active waiver blocks HARD_EXTERNAL_CASH with GL004 ActiveWaiverSupersedesBilling
        r_cash = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_active,
            agreement_id=agr_id,
            engineer_id=eng_id,
            sink_legs=[
                ("VARIATION_DRAFT_OR_APPROVED", "HARD_EXTERNAL_CASH", Decimal("2.00"), cl_bill)
            ],
            commit=False,
        )
        assert not r_cash.valid
        assert r_cash.gl_code == "GL004"
        assert r_cash.detail is not None
        assert r_cash.detail["context"]["reason"] == "active_waiver_supersedes_billing"
        assert r_cash.detail["context"]["waiver_entity_uid"] == str(waiver_active)

        # Active waiver also blocks INTERCEPTED_SALARIED_HOURS on VARIATION
        r_sal = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_active,
            agreement_id=agr_id,
            engineer_id=eng_id,
            sink_legs=[
                (
                    "VARIATION_DRAFT_OR_APPROVED",
                    "INTERCEPTED_SALARIED_HOURS",
                    Decimal("2.00"),
                    cl_bill,
                )
            ],
            commit=False,
        )
        assert not r_sal.valid
        assert r_sal.gl_code == "GL004"

        # Booking QBR_GOODWILL_LEDGER citing waiver_active succeeds!
        r_gw = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_active,
            agreement_id=agr_id,
            engineer_id=eng_id,
            sink_legs=[
                ("QBR_GOODWILL_LEDGER", "QBR_GOODWILL_MEMO", Decimal("2.00"), waiver_active)
            ],
            commit=True,
        )
        assert r_gw.valid and r_gw.committed

        # Spoofed, expired, and superseded waivers do NOT block VARIATION!
        for ev_ok in (ev_spoofed, ev_expired, ev_superseded):
            r_ok = _commit_batch(
                engine,
                tenant_id=tid,
                event_id=ev_ok,
                agreement_id=agr_id,
                engineer_id=eng_id,
                sink_legs=[
                    ("VARIATION_DRAFT_OR_APPROVED", "HARD_EXTERNAL_CASH", Decimal("1.00"), cl_bill)
                ],
                commit=False,
            )
            assert r_ok.valid
    finally:
        pool.close()


def test_defect_017_chronological_monthly_prepaid_pool_exhaustion_and_reset(
    db_endpoints: DbEndpoints,
) -> None:
    """PREPAID_BLOCK enforces chronological monthly pool drawdown and AGREEMENT_TERM cadence."""
    tid = f"t_d17_pool_{uuid.uuid4().hex[:6]}"
    eng_id = f"eng_d17p_{uuid.uuid4().hex[:6]}"

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(ccur, engineer_id=eng_id)

    pool = ConnectionCheckoutPool(dsn=db_endpoints.app_dsn, min_size=1, max_size=4)
    engine = SandboxEngine(pool)
    try:
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
            with conn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid, timezone_iana="UTC")
                agr_monthly = seed_agreement(
                    cur,
                    tenant_id=tid,
                    external_agreement_ref="agr-pb-monthly",
                    archetype="PREPAID_BLOCK",
                    prepaid_hours_cap="10.00",
                    prepaid_reset_cadence="MONTHLY",
                )
                agr_term = seed_agreement(
                    cur,
                    tenant_id=tid,
                    external_agreement_ref="agr-pb-term",
                    archetype="PREPAID_BLOCK",
                    prepaid_hours_cap="10.00",
                    prepaid_reset_cadence="AGREEMENT_TERM",
                )
                cl_m = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="contract_clause",
                    external_entity_ref="cl-m",
                    canonical_payload={
                        "external_agreement_ref": "agr-pb-monthly",
                        "clause_role": "BILLABLE_VARIATION",
                    },
                )
                cl_t = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="contract_clause",
                    external_entity_ref="cl-t",
                    canonical_payload={
                        "external_agreement_ref": "agr-pb-term",
                        "clause_role": "BILLABLE_VARIATION",
                    },
                )
                ev_jun1 = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_monthly,
                    external_event_ref="jun-1",
                    service_timestamp="2026-06-05T10:00:00Z",
                )
                ev_jun2 = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_monthly,
                    external_event_ref="jun-2",
                    service_timestamp="2026-06-10T10:00:00Z",
                )
                ev_jun3 = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_monthly,
                    external_event_ref="jun-3",
                    service_timestamp="2026-06-12T10:00:00Z",
                )
                ev_jul1 = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_monthly,
                    external_event_ref="jul-1",
                    service_timestamp="2026-07-02T10:00:00Z",
                )
                ev_term_jun = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_term,
                    external_event_ref="term-jun",
                    service_timestamp="2026-06-05T10:00:00Z",
                )
                ev_term_jul = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_term,
                    external_event_ref="term-jul",
                    service_timestamp="2026-07-05T10:00:00Z",
                )
            conn.commit()

        # Book 6.00h burndown on June 5 -> 4.00h remaining in June
        assert _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_jun1,
            agreement_id=agr_monthly,
            engineer_id=eng_id,
            sink_legs=[("PREPAID_BLOCK_BURNDOWN", None, Decimal("6.00"), None)],
        ).committed

        # Direct 6.00h variation on June 10 -> GL005 prepaid_pool_not_exhausted (4.00h left)
        r_block = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_jun2,
            agreement_id=agr_monthly,
            engineer_id=eng_id,
            sink_legs=[
                ("VARIATION_DRAFT_OR_APPROVED", "HARD_EXTERNAL_CASH", Decimal("6.00"), cl_m)
            ],
            commit=False,
        )
        assert not r_block.valid
        assert r_block.gl_code == "GL005"
        assert r_block.detail is not None
        assert r_block.detail["context"]["reason"] == "prepaid_pool_not_exhausted"
        assert Decimal(str(r_block.detail["context"]["remaining_pool_hours"])) == Decimal("4.00")

        # Split June 10 (4.00h burndown + 2.00h variation) -> succeeds!
        r_split = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_jun2,
            agreement_id=agr_monthly,
            engineer_id=eng_id,
            sink_legs=[
                ("PREPAID_BLOCK_BURNDOWN", None, Decimal("4.00"), None),
                ("VARIATION_DRAFT_OR_APPROVED", "HARD_EXTERNAL_CASH", Decimal("2.00"), cl_m),
            ],
            commit=True,
        )
        assert r_split.valid and r_split.committed

        # June 12 direct variation (pool now 0.00 in June) -> succeeds!
        assert _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_jun3,
            agreement_id=agr_monthly,
            engineer_id=eng_id,
            sink_legs=[
                ("VARIATION_DRAFT_OR_APPROVED", "HARD_EXTERNAL_CASH", Decimal("2.00"), cl_m)
            ],
            commit=True,
        ).committed

        # July 2 resets pool to 10.00h -> direct variation blocked with remaining=10.00
        r_jul_var = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_jul1,
            agreement_id=agr_monthly,
            engineer_id=eng_id,
            sink_legs=[
                ("VARIATION_DRAFT_OR_APPROVED", "HARD_EXTERNAL_CASH", Decimal("3.00"), cl_m)
            ],
            commit=False,
        )
        assert not r_jul_var.valid
        assert r_jul_var.gl_code == "GL005"
        assert r_jul_var.detail is not None
        assert Decimal(str(r_jul_var.detail["context"]["remaining_pool_hours"])) == Decimal("10.00")

        # July 2 can burn up to 10.00h again (monthly GL006 reset), but 10.50h fails GL006!
        assert _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_jul1,
            agreement_id=agr_monthly,
            engineer_id=eng_id,
            sink_legs=[("PREPAID_BLOCK_BURNDOWN", None, Decimal("10.00"), None)],
            commit=False,
        ).valid
        r_jul_over = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_jul1,
            agreement_id=agr_monthly,
            engineer_id=eng_id,
            sink_legs=[("PREPAID_BLOCK_BURNDOWN", None, Decimal("10.50"), None)],
            commit=False,
        )
        assert not r_jul_over.valid
        assert r_jul_over.gl_code == "GL006"

        # AGREEMENT_TERM cadence: 10.00h burned in June means July variation is immediately allowed!
        assert _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_term_jun,
            agreement_id=agr_term,
            engineer_id=eng_id,
            sink_legs=[("PREPAID_BLOCK_BURNDOWN", None, Decimal("10.00"), None)],
            commit=True,
        ).committed
        assert _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_term_jul,
            agreement_id=agr_term,
            engineer_id=eng_id,
            sink_legs=[
                ("VARIATION_DRAFT_OR_APPROVED", "HARD_EXTERNAL_CASH", Decimal("2.00"), cl_t)
            ],
            commit=False,
        ).valid
    finally:
        pool.close()


def test_defect_017_b1_value_covered_delivery_opt_in_and_scorecard(
    db_endpoints: DbEndpoints,
) -> None:
    """Default b1_value_covered_delivery=FALSE keeps 0.00; TRUE rolls into B1 (B2 excluded)."""
    tid = f"t_d17_b1_{uuid.uuid4().hex[:6]}"
    eng_id = f"eng_d17b_{uuid.uuid4().hex[:6]}"

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(ccur, engineer_id=eng_id, loaded_hourly_cost="92.50")

    pool = ConnectionCheckoutPool(dsn=db_endpoints.app_dsn, min_size=1, max_size=4)
    engine = SandboxEngine(pool)
    try:
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
            with conn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid, timezone_iana="UTC")
                agr_default = seed_agreement(
                    cur,
                    tenant_id=tid,
                    external_agreement_ref="agr-b1-off",
                    archetype="AYCE",
                    b1_value_covered_delivery=False,
                )
                agr_opt_in = seed_agreement(
                    cur,
                    tenant_id=tid,
                    external_agreement_ref="agr-b1-on",
                    archetype="AYCE",
                    b1_value_covered_delivery=True,
                    b1_covered_salaried_rate="115.00",
                )
                agr_opt_in_fallback = seed_agreement(
                    cur,
                    tenant_id=tid,
                    external_agreement_ref="agr-b1-fb",
                    archetype="PREPAID_BLOCK",
                    prepaid_hours_cap="20.00",
                    b1_value_covered_delivery=True,
                    b1_covered_salaried_rate=None,
                )
                ev_off = seed_work_event(
                    cur, tenant_id=tid, agreement_id=agr_default, external_event_ref="ev-off"
                )
                ev_on = seed_work_event(
                    cur, tenant_id=tid, agreement_id=agr_opt_in, external_event_ref="ev-on"
                )
                ev_fb = seed_work_event(
                    cur, tenant_id=tid, agreement_id=agr_opt_in_fallback, external_event_ref="ev-fb"
                )
                ev_gw = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_opt_in,
                    external_event_ref="ev-gw",
                    service_timestamp="2026-06-15T10:00:00Z",
                )
                wav = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="waiver",
                    external_entity_ref="wav-b1",
                    canonical_payload={
                        "event_id": str(ev_gw),
                        "author_is_internal_staff": True,
                        "waiver_granted": True,
                    },
                )
            conn.commit()

        # Default FALSE rejects INTERCEPTED_SALARIED_HOURS on COVERED_AYCE_DELIVERY
        r_deny = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_off,
            agreement_id=agr_default,
            engineer_id=eng_id,
            sink_legs=[
                ("COVERED_AYCE_DELIVERY", "INTERCEPTED_SALARIED_HOURS", Decimal("2.00"), None)
            ],
            commit=False,
        )
        assert not r_deny.valid
        assert r_deny.gl_code == "GL005"
        assert r_deny.detail is not None
        assert r_deny.detail["context"]["reason"] == "covered_delivery_salaried_opt_in_required"

        # Default FALSE with NULL realization_class commits at 0.00
        assert _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_off,
            agreement_id=agr_default,
            engineer_id=eng_id,
            sink_legs=[("COVERED_AYCE_DELIVERY", None, Decimal("2.00"), None)],
            commit=True,
        ).committed

        # Opt-in TRUE with explicit b1_covered_salaried_rate=115.00: 2.00h -> 230.00
        assert _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_on,
            agreement_id=agr_opt_in,
            engineer_id=eng_id,
            sink_legs=[
                ("COVERED_AYCE_DELIVERY", "INTERCEPTED_SALARIED_HOURS", Decimal("2.00"), None)
            ],
            commit=True,
        ).committed

        # Opt-in TRUE with NULL rate falls back to loaded_hourly_cost=92.50: 2.00h -> 185.00
        assert _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_fb,
            agreement_id=agr_opt_in_fallback,
            engineer_id=eng_id,
            sink_legs=[
                ("PREPAID_BLOCK_BURNDOWN", "INTERCEPTED_SALARIED_HOURS", Decimal("2.00"), None)
            ],
            commit=True,
        ).committed

        # Goodwill B2 memo: 2.00h * 220.00 = 440.00 (MUST stay excluded from 3x guarantee!)
        assert _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_gw,
            agreement_id=agr_opt_in,
            engineer_id=eng_id,
            sink_legs=[("QBR_GOODWILL_LEDGER", "QBR_GOODWILL_MEMO", Decimal("2.00"), wav)],
            commit=True,
        ).committed

        # ESC-02 Option A: Opt-in covered/prepaid salaried hours are reported in the dedicated
        # covered_delivery_salaried_memo_* fields and NEVER inflated into B1 or the 3x guarantee!
        svc = ScorecardService(pool)
        report = svc.compute_scorecard(ScorecardQuery(tenant_id=tid))
        assert report.column_a_hard_external_cash == Decimal("0.00")
        assert report.column_b1_intercepted_salaried_value == Decimal("0.00")
        assert report.column_b2_qbr_goodwill_value == Decimal("440.00")
        assert report.auditable_3x_guarantee_value == Decimal("0.00")
        assert report.covered_delivery_salaried_memo_value == Decimal("415.00")  # 230.00 + 185.00
        assert report.covered_delivery_salaried_memo_hours == Decimal("4.00")
        assert len(report.column_b1_items) == 0
        assert len(report.covered_delivery_salaried_items) == 2
        assert {i.bucket for i in report.covered_delivery_salaried_items} == {
            "COVERED_AYCE_DELIVERY",
            "PREPAID_BLOCK_BURNDOWN",
        }

        with (
            psycopg.connect(db_endpoints.app_dsn, autocommit=False) as vconn,
            vconn.cursor() as vcur,
        ):
            set_tenant(vcur, tid)
            vcur.execute("SELECT * FROM graphlode.verify_chain_integrity(%s);", (tid,))
            chain = vcur.fetchone()
            assert chain is not None and chain[0] is True and chain[2] is None
    finally:
        pool.close()


# =============================================================================
# 3. Gate 12 (G12): Declarative SOP-SAVEPOINT Engine (Migration 0013 / GL010)
# =============================================================================


def test_g12_zero_dynamic_execute_in_sop_plpgsql_functions(
    migrator_conn: psycopg.Connection[Any],
) -> None:
    """Prove ZERO dynamic EXECUTE statements exist in Migration 0013 SOP AST/trigger functions."""
    fn_names = (
        "validate_sop_condition_ast",
        "eval_sop_condition_ast",
        "resolve_sop_ast_field",
        "trg_sop_predicate_lifecycle",
        "fn_verify_conservation_batch",
    )
    with migrator_conn.cursor() as cur:
        cur.execute(
            """
            SELECT p.proname, p.prosrc
              FROM pg_catalog.pg_proc p
              JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace
             WHERE n.nspname = 'graphlode'
               AND p.proname = ANY(%s);
            """,
            (list(fn_names),),
        )
        rows = cur.fetchall()
    assert len(rows) >= len(fn_names)
    for proname, prosrc in rows:
        # Strip SQL line comments before scanning for dynamic EXECUTE statements
        cleaned = re.sub(r"--[^\n]*", "", str(prosrc))
        assert not re.search(r"\bexecute\b", cleaned, flags=re.IGNORECASE), (
            f"Dynamic EXECUTE detected in graphlode.{proname}!"
        )


def test_g12_force_rls_and_least_privilege_on_tenant_sop_predicates(
    db_endpoints: DbEndpoints,
) -> None:
    """FORCE RLS isolates tenant_sop_predicates across tenants and blocks graphlode_app DELETE."""
    tid_a = f"t_g12_a_{uuid.uuid4().hex[:6]}"
    tid_b = f"t_g12_b_{uuid.uuid4().hex[:6]}"

    with (
        psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn,
        mconn.cursor() as mcur,
    ):
        mcur.execute(
            """
            SELECT relrowsecurity, relforcerowsecurity
              FROM pg_catalog.pg_class c
              JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = 'graphlode'
               AND c.relname = 'tenant_sop_predicates';
            """
        )
        assert mcur.fetchone() == (True, True)
        mcur.execute(
            "SELECT pg_catalog.has_table_privilege("
            "'graphlode_app', 'graphlode.tenant_sop_predicates', 'DELETE');"
        )
        assert mcur.fetchone() == (False,)

    with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
        with conn.cursor() as cur:
            seed_tenant(cur, tenant_id=tid_a)
            agr_a = seed_agreement(cur, tenant_id=tid_a, external_agreement_ref="agr-a")
            pred_a = _insert_sop_predicate(
                cur,
                tenant_id=tid_a,
                agreement_id=agr_a,
                sop_rule_code="SOP_A_ONLY",
                applies_to_buckets=["VARIATION_DRAFT_OR_APPROVED"],
                condition_ast={
                    "op": "field_eq",
                    "source": "custom_fields",
                    "key": "k",
                    "value": "v",
                },
                effect="FORBID_BUCKET",
                status="SDM_SIGNED_OFF",
            )
            seed_tenant(cur, tenant_id=tid_b)
        conn.commit()

    # Tenant B cannot see or mutate Tenant A's predicates or link to Tenant A's agreement_id
    with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
        with conn.cursor() as cur:
            set_tenant(cur, tid_b)
            cur.execute("SELECT COUNT(*) FROM graphlode.tenant_sop_predicates;")
            row = cur.fetchone()
            assert row is not None and row[0] == 0

            cur.execute(
                "UPDATE graphlode.tenant_sop_predicates SET status = 'REVOKED' "
                "WHERE predicate_id = %s;",
                (pred_a,),
            )
            assert cur.rowcount == 0

            # Cross-tenant FK attachment must fail
            with pytest.raises(psycopg.Error):
                cur.execute("SAVEPOINT sp_fk;")
                _insert_sop_predicate(
                    cur,
                    tenant_id=tid_b,
                    agreement_id=agr_a,
                    sop_rule_code="SOP_CROSS_FK",
                    applies_to_buckets=["VARIATION_DRAFT_OR_APPROVED"],
                    condition_ast={"op": "field_truthy", "source": "custom_fields", "key": "hold"},
                    effect="FORBID_BUCKET",
                )
            cur.execute("ROLLBACK TO SAVEPOINT sp_fk;")

            # Unset tenant_id returns 0 rows and raises GL007 on INSERT
            cur.execute("SELECT set_config('graphlode.tenant_id', '', true);")
            cur.execute("SELECT COUNT(*) FROM graphlode.tenant_sop_predicates;")
            zrow = cur.fetchone()
            assert zrow is not None and zrow[0] == 0

            with pytest.raises(psycopg.Error) as exc_info:
                cur.execute("SAVEPOINT sp_notid;")
                _insert_sop_predicate(
                    cur,
                    tenant_id=tid_b,
                    sop_rule_code="SOP_NO_TID",
                    applies_to_buckets=["VARIATION_DRAFT_OR_APPROVED"],
                    condition_ast={"op": "field_truthy", "source": "custom_fields", "key": "hold"},
                    effect="FORBID_BUCKET",
                )
            assert isinstance(map_psycopg_error(exc_info.value), TenantContextError)
            cur.execute("ROLLBACK TO SAVEPOINT sp_notid;")
        conn.rollback()

    # Deprovisioning Tenant A removes its SOP predicates cleanly
    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid_a,))

    with (
        psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn,
        mconn.cursor() as mcur,
    ):
        mcur.execute("SELECT set_config('graphlode.tenant_id', %s, true);", (tid_a,))
        mcur.execute(
            "SELECT COUNT(*) FROM graphlode.tenant_sop_predicates WHERE tenant_id = %s;",
            (tid_a,),
        )
        assert mcur.fetchone() == (0,)


def test_g12_lifecycle_all_ast_operators_and_all_five_effects(
    db_endpoints: DbEndpoints,
) -> None:
    """Exercise DRAFT->SDM_SIGNED_OFF->demote->REVOKED, all AST operators, and all 5 effects."""
    tid = f"t_g12_ops_{uuid.uuid4().hex[:6]}"
    eng_sal = f"eng_g12s_{uuid.uuid4().hex[:6]}"
    eng_plain = f"eng_g12p_{uuid.uuid4().hex[:6]}"

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(
            ccur,
            engineer_id=eng_sal,
            loaded_hourly_cost="95.00",
            skill_tags=["network", "engagement:salaried"],
        )
        seed_engineer(
            ccur,
            engineer_id=eng_plain,
            loaded_hourly_cost="100.00",
            skill_tags=["network"],
        )

    pool = ConnectionCheckoutPool(dsn=db_endpoints.app_dsn, min_size=1, max_size=4)
    engine = SandboxEngine(pool)
    try:
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
            with conn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid, timezone_iana="UTC")
                agr_id = seed_agreement(cur, tenant_id=tid, archetype="AYCE")
                cl_bill = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="contract_clause",
                    external_entity_ref="cl-g12",
                    canonical_payload={
                        "external_agreement_ref": "agr-001",
                        "clause_role": "BILLABLE_VARIATION",
                    },
                )
                # 1. Routine in-scope ticket (custom_fields.work_scope == 'in_scope_routine')
                ev_routine = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref="ev-routine",
                    custom_fields={"work_scope": "in_scope_routine"},
                )
                # 2. High-hour ticket missing CAB ref (num_gt + field_missing + REQUIRE_WAIVER)
                ev_no_cab = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref="ev-no-cab",
                    priority_level="P2",
                    custom_fields={"work_scope": "project_change", "change_approval_ref": ""},
                )
                # 3. Evidence hold ticket (field_truthy + or + not + field_ne + field_in)
                ev_hold = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref="ev-hold",
                    priority_level="P1",
                    custom_fields={"evidence_hold": True, "vendor_tier": "L3"},
                )
                # 4. Maintenance window ticket (within 6 hours after MSP maintenance_window_ts)
                ev_maint = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref="ev-maint",
                    service_timestamp="2026-06-15T14:00:00Z",
                    custom_fields={"maintenance_window_ts": "2026-06-15T11:00:00Z"},
                )
                # 5. CAP_DEBIT_HOURS ticket (tests num_gte + num_lt + num_lte)
                ev_cap = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref="ev-cap",
                    custom_fields={"cap_flag": "yes", "risk_score": 3},
                )

                # Start SOP_ROUTINE in DRAFT -> MUST NOT FIRE yet
                pred_routine = _insert_sop_predicate(
                    cur,
                    tenant_id=tid,
                    sop_rule_code="SOP_ROUTINE_SCOPE",
                    applies_to_buckets=["VARIATION_DRAFT_OR_APPROVED"],
                    condition_ast={
                        "op": "field_eq",
                        "source": "custom_fields",
                        "key": "work_scope",
                        "value": "in_scope_routine",
                    },
                    effect="FORBID_BUCKET",
                    remediation_hint="Book COVERED_AYCE_DELIVERY for routine scope.",
                    status="DRAFT",
                )
            conn.commit()

        # While DRAFT, VARIATION dry-run passes!
        assert _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_routine,
            agreement_id=agr_id,
            engineer_id=eng_plain,
            sink_legs=[
                ("VARIATION_DRAFT_OR_APPROVED", "HARD_EXTERNAL_CASH", Decimal("1.00"), cl_bill)
            ],
            commit=False,
        ).valid

        # Approve SOP_ROUTINE -> GL010 now fires!
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
            with conn.cursor() as cur:
                set_tenant(cur, tid)
                cur.execute(
                    """
                    UPDATE graphlode.tenant_sop_predicates
                       SET status = 'SDM_SIGNED_OFF', signed_off_by = 'sdm@msp.example'
                     WHERE predicate_id = %s;
                    """,
                    (pred_routine,),
                )
            conn.commit()

        r_forbid = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_routine,
            agreement_id=agr_id,
            engineer_id=eng_plain,
            sink_legs=[
                ("VARIATION_DRAFT_OR_APPROVED", "HARD_EXTERNAL_CASH", Decimal("1.00"), cl_bill)
            ],
            commit=False,
        )
        assert not r_forbid.valid
        assert r_forbid.gl_code == "GL010"
        assert r_forbid.detail is not None
        assert r_forbid.detail["context"]["sop_rule_code"] == "SOP_ROUTINE_SCOPE"
        assert r_forbid.detail["context"]["effect"] == "FORBID_BUCKET"
        assert "COVERED_AYCE_DELIVERY" in r_forbid.detail["context"]["remediation_hint"]

        # Mutate source_doc_sha256 on signed-off predicate -> auto-demotes to DRAFT & disarms GL010!
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
            with conn.cursor() as cur:
                set_tenant(cur, tid)
                cur.execute(
                    """
                    UPDATE graphlode.tenant_sop_predicates
                       SET source_doc_sha256 = %s
                     WHERE predicate_id = %s
                     RETURNING status, signed_doc_sha256, signed_off_by;
                    """,
                    (_sha256_hex("amended-doc-v2"), pred_routine),
                )
                assert cur.fetchone() == ("DRAFT", None, None)
            conn.commit()

        assert _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_routine,
            agreement_id=agr_id,
            engineer_id=eng_plain,
            sink_legs=[
                ("VARIATION_DRAFT_OR_APPROVED", "HARD_EXTERNAL_CASH", Decimal("1.00"), cl_bill)
            ],
            commit=False,
        ).valid

        # Now seed the remaining 4 effects + all AST operators in SDM_SIGNED_OFF state
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
            with conn.cursor() as cur:
                set_tenant(cur, tid)
                # Effect 2: REQUIRE_WAIVER_ENTITY (and + num_gt + field_missing + urgency_tier)
                _insert_sop_predicate(
                    cur,
                    tenant_id=tid,
                    sop_rule_code="SOP_CAB_WAIVER_GT4H",
                    applies_to_buckets=["VARIATION_DRAFT_OR_APPROVED"],
                    condition_ast={
                        "op": "and",
                        "args": [
                            {
                                "op": "num_gt",
                                "source": "work_event",
                                "key": "net_hours",
                                "value": 4.0,
                            },
                            {
                                "op": "field_missing_or_empty",
                                "source": "custom_fields",
                                "key": "change_approval_ref",
                            },
                            {
                                "op": "field_eq",
                                "source": "work_event",
                                "key": "urgency_tier",
                                "value": "P2",
                            },
                        ],
                    },
                    effect="REQUIRE_WAIVER_ENTITY",
                    remediation_hint="Variations > 4h without CAB ref require an approved waiver.",
                    status="SDM_SIGNED_OFF",
                )
                # Effect 3: REQUIRE_BUCKET (or + not + field_truthy + field_ne + field_in)
                _insert_sop_predicate(
                    cur,
                    tenant_id=tid,
                    sop_rule_code="SOP_HOLD_REQUIRE_COVERED",
                    applies_to_buckets=["VARIATION_DRAFT_OR_APPROVED"],
                    condition_ast={
                        "op": "and",
                        "args": [
                            {
                                "op": "or",
                                "args": [
                                    {
                                        "op": "field_truthy",
                                        "source": "custom_fields",
                                        "key": "evidence_hold",
                                    },
                                    {
                                        "op": "field_eq",
                                        "source": "custom_fields",
                                        "key": "hold_code",
                                        "value": "X",
                                    },
                                ],
                            },
                            {
                                "op": "not",
                                "arg": {
                                    "op": "field_ne",
                                    "source": "agreement",
                                    "key": "commercial_archetype",
                                    "value": "AYCE",
                                },
                            },
                            {
                                "op": "field_in",
                                "source": "custom_fields",
                                "key": "vendor_tier",
                                "values": ["L2", "L3"],
                            },
                        ],
                    },
                    effect="REQUIRE_BUCKET",
                    effect_params={"required_bucket": "COVERED_AYCE_DELIVERY"},
                    remediation_hint="Hold tickets must book COVERED_AYCE_DELIVERY.",
                    status="SDM_SIGNED_OFF",
                )
                # Effect 4: REQUIRE_REALIZATION_CLASS (engineer_has_tag)
                _insert_sop_predicate(
                    cur,
                    tenant_id=tid,
                    sop_rule_code="SOP_SALARIED_CLASS",
                    applies_to_buckets=["VARIATION_DRAFT_OR_APPROVED"],
                    condition_ast={"op": "engineer_has_tag", "tag": "engagement:salaried"},
                    effect="REQUIRE_REALIZATION_CLASS",
                    effect_params={"required_realization_class": "INTERCEPTED_SALARIED_HOURS"},
                    remediation_hint="Salaried engineers must book INTERCEPTED_SALARIED_HOURS.",
                    status="SDM_SIGNED_OFF",
                )
                # Effect 5: CAP_DEBIT_HOURS (num_gte + num_lt + num_lte)
                _insert_sop_predicate(
                    cur,
                    tenant_id=tid,
                    sop_rule_code="SOP_CAP_2H",
                    applies_to_buckets=["VARIATION_DRAFT_OR_APPROVED"],
                    condition_ast={
                        "op": "and",
                        "args": [
                            {
                                "op": "field_eq",
                                "source": "custom_fields",
                                "key": "cap_flag",
                                "value": "yes",
                            },
                            {
                                "op": "num_gte",
                                "source": "custom_fields",
                                "key": "risk_score",
                                "value": 2,
                            },
                            {
                                "op": "num_lte",
                                "source": "custom_fields",
                                "key": "risk_score",
                                "value": 5,
                            },
                            {
                                "op": "num_lt",
                                "source": "custom_fields",
                                "key": "risk_score",
                                "value": 4,
                            },
                        ],
                    },
                    effect="CAP_DEBIT_HOURS",
                    effect_params={"max_debit_hours": 2.0},
                    remediation_hint="Cap capped-flag variation debits at 2.00 hours.",
                    status="SDM_SIGNED_OFF",
                )
                # Maintenance window check (within_maintenance_window_hours after & around)
                _insert_sop_predicate(
                    cur,
                    tenant_id=tid,
                    sop_rule_code="SOP_MAINT_WINDOW_6H",
                    applies_to_buckets=["VARIATION_DRAFT_OR_APPROVED"],
                    condition_ast={
                        "op": "within_maintenance_window_hours",
                        "key": "maintenance_window_ts",
                        "hours": 6,
                        "direction": "after",
                    },
                    effect="FORBID_BUCKET",
                    remediation_hint=(
                        "Outage within 6h after MSP maintenance window is non-billable."
                    ),
                    status="SDM_SIGNED_OFF",
                )
            conn.commit()

        # Verify REQUIRE_WAIVER_ENTITY fires at 5.00h, passes at 3.00h
        r_cab = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_no_cab,
            agreement_id=agr_id,
            engineer_id=eng_plain,
            sink_legs=[
                ("VARIATION_DRAFT_OR_APPROVED", "HARD_EXTERNAL_CASH", Decimal("5.00"), cl_bill)
            ],
            commit=False,
        )
        assert not r_cab.valid and r_cab.gl_code == "GL010"
        assert (
            r_cab.detail is not None
            and r_cab.detail["context"]["sop_rule_code"] == "SOP_CAB_WAIVER_GT4H"
        )
        assert _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_no_cab,
            agreement_id=agr_id,
            engineer_id=eng_plain,
            sink_legs=[
                ("VARIATION_DRAFT_OR_APPROVED", "HARD_EXTERNAL_CASH", Decimal("3.00"), cl_bill)
            ],
            commit=False,
        ).valid

        # Verify REQUIRE_BUCKET fires on ev_hold
        r_hold = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_hold,
            agreement_id=agr_id,
            engineer_id=eng_plain,
            sink_legs=[
                ("VARIATION_DRAFT_OR_APPROVED", "HARD_EXTERNAL_CASH", Decimal("1.00"), cl_bill)
            ],
            commit=False,
        )
        assert not r_hold.valid and r_hold.gl_code == "GL010"
        assert r_hold.detail is not None and r_hold.detail["context"]["effect"] == "REQUIRE_BUCKET"

        # Verify REQUIRE_REALIZATION_CLASS fires on HARD_EXTERNAL_CASH, passes on SALARIED
        r_rc = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_routine,
            agreement_id=agr_id,
            engineer_id=eng_sal,
            sink_legs=[
                ("VARIATION_DRAFT_OR_APPROVED", "HARD_EXTERNAL_CASH", Decimal("1.00"), cl_bill)
            ],
            commit=False,
        )
        assert not r_rc.valid and r_rc.gl_code == "GL010"
        assert (
            r_rc.detail is not None
            and r_rc.detail["context"]["sop_rule_code"] == "SOP_SALARIED_CLASS"
        )
        assert _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_routine,
            agreement_id=agr_id,
            engineer_id=eng_sal,
            sink_legs=[
                (
                    "VARIATION_DRAFT_OR_APPROVED",
                    "INTERCEPTED_SALARIED_HOURS",
                    Decimal("1.00"),
                    cl_bill,
                )
            ],
            commit=False,
        ).valid

        # Verify CAP_DEBIT_HOURS fires at 3.00h, passes at 2.00h
        r_cap = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_cap,
            agreement_id=agr_id,
            engineer_id=eng_plain,
            sink_legs=[
                ("VARIATION_DRAFT_OR_APPROVED", "HARD_EXTERNAL_CASH", Decimal("3.00"), cl_bill)
            ],
            commit=False,
        )
        assert not r_cap.valid and r_cap.gl_code == "GL010"
        assert r_cap.detail is not None and r_cap.detail["context"]["effect"] == "CAP_DEBIT_HOURS"
        assert _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_cap,
            agreement_id=agr_id,
            engineer_id=eng_plain,
            sink_legs=[
                ("VARIATION_DRAFT_OR_APPROVED", "HARD_EXTERNAL_CASH", Decimal("2.00"), cl_bill)
            ],
            commit=False,
        ).valid

        # Verify within_maintenance_window_hours fires at +3h inside 6h window
        r_maint = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_maint,
            agreement_id=agr_id,
            engineer_id=eng_plain,
            sink_legs=[
                ("VARIATION_DRAFT_OR_APPROVED", "HARD_EXTERNAL_CASH", Decimal("1.00"), cl_bill)
            ],
            commit=False,
        )
        assert not r_maint.valid and r_maint.gl_code == "GL010"
        assert (
            r_maint.detail is not None
            and r_maint.detail["context"]["sop_rule_code"] == "SOP_MAINT_WINDOW_6H"
        )
    finally:
        pool.close()


def test_g12_hostile_ast_and_custom_fields_redteam_resistance(
    db_endpoints: DbEndpoints,
) -> None:
    """Hostile ASTs fail closed (GL010) in SQL & Python; SQLi custom_fields stay inert data."""
    tid = f"t_g12_red_{uuid.uuid4().hex[:6]}"
    eng_id = f"eng_g12r_{uuid.uuid4().hex[:6]}"

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(ccur, engineer_id=eng_id)

    # Build a depth-18 nested NOT bomb and a 130-node AST bomb
    deep_ast: dict[str, Any] = {"op": "field_truthy", "source": "custom_fields", "key": "x"}
    for _ in range(18):
        deep_ast = {"op": "not", "arg": deep_ast}

    wide_ast: dict[str, Any] = {
        "op": "or",
        "args": [
            {
                "op": "and",
                "args": [
                    {"op": "field_eq", "source": "custom_fields", "key": f"k{i}_{j}", "value": "1"}
                    for j in range(25)
                ],
            }
            for i in range(6)
        ],
    }

    hostile_asts: list[dict[str, Any]] = [
        {"op": "sql_eval", "expr": "1=1; DROP TABLE graphlode.tenants;--"},
        {"op": "field_eq", "source": "pg_shadow", "key": "passwd", "value": "x"},
        {"op": "field_eq", "source": "work_event", "key": "pg_sleep(5)", "value": "1"},
        {"op": "num_gt", "source": "custom_fields", "key": "hrs", "value": "not-a-number"},
        {"op": "field_in", "source": "custom_fields", "key": "x", "values": []},
        {"op": "within_maintenance_window_hours", "key": "m", "hours": -1, "direction": "after"},
        {"op": "within_maintenance_window_hours", "key": "m", "hours": 4, "direction": "sideways"},
        {"op": "engineer_has_tag", "tag": ""},
        deep_ast,
        wide_ast,
    ]

    # Python validator must reject every single hostile AST fail-closed
    for bad in hostile_asts:
        with pytest.raises(ValueError):
            validate_sop_condition_ast_py(bad)

    pool = ConnectionCheckoutPool(dsn=db_endpoints.app_dsn, min_size=1, max_size=4)
    engine = SandboxEngine(pool)
    try:
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
            with conn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid)
                agr_id = seed_agreement(cur, tenant_id=tid, archetype="AYCE")
                cl_bill = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="contract_clause",
                    external_entity_ref="cl-red",
                    canonical_payload={"external_agreement_ref": "agr-001"},
                )

                # SQL validator must reject every single hostile AST with GL010!
                for idx, bad in enumerate(hostile_asts):
                    cur.execute("SAVEPOINT sp_bad_ast;")
                    with pytest.raises(psycopg.Error) as exc_info:
                        _insert_sop_predicate(
                            cur,
                            tenant_id=tid,
                            sop_rule_code=f"BAD_AST_{idx}",
                            applies_to_buckets=["VARIATION_DRAFT_OR_APPROVED"],
                            condition_ast=bad,
                            effect="FORBID_BUCKET",
                        )
                    err = map_psycopg_error(exc_info.value)
                    assert isinstance(err, SopPolicyViolationError), f"Expected GL010 for {bad}"
                    cur.execute("ROLLBACK TO SAVEPOINT sp_bad_ast;")

                # Invalid effect_params must also fail closed with GL010
                for bad_eff, bad_params in [
                    ("REQUIRE_BUCKET", {"required_bucket": "DROP TABLE"}),
                    ("REQUIRE_REALIZATION_CLASS", {"required_realization_class": "FAKE"}),
                    ("CAP_DEBIT_HOURS", {"max_debit_hours": "NaN"}),
                ]:
                    cur.execute("SAVEPOINT sp_bad_eff;")
                    with pytest.raises(psycopg.Error) as exc_info:
                        _insert_sop_predicate(
                            cur,
                            tenant_id=tid,
                            sop_rule_code=f"BAD_EFF_{bad_eff}",
                            applies_to_buckets=["VARIATION_DRAFT_OR_APPROVED"],
                            condition_ast={
                                "op": "field_truthy",
                                "source": "custom_fields",
                                "key": "x",
                            },
                            effect=bad_eff,
                            effect_params=bad_params,
                        )
                    assert isinstance(map_psycopg_error(exc_info.value), SopPolicyViolationError)
                    cur.execute("ROLLBACK TO SAVEPOINT sp_bad_eff;")

                # SQLi strings in custom_fields AND AST values are treated as inert literals!
                sqli_val = "'; DROP TABLE graphlode.tenants; SELECT pg_sleep(5); --"
                ev_sqli = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_id,
                    external_event_ref="ev-sqli",
                    custom_fields={
                        "work_scope": sqli_val,
                        "bad_num": "1; DROP TABLE graphlode.ledger;--",
                        "maintenance_window_ts": (
                            "not-a-timestamp'; DROP TABLE graphlode.tenants;--"
                        ),
                    },
                )
                _insert_sop_predicate(
                    cur,
                    tenant_id=tid,
                    sop_rule_code="SOP_SQLI_LITERAL",
                    applies_to_buckets=["VARIATION_DRAFT_OR_APPROVED"],
                    condition_ast={
                        "op": "field_eq",
                        "source": "custom_fields",
                        "key": "work_scope",
                        "value": sqli_val,
                    },
                    effect="FORBID_BUCKET",
                    remediation_hint="Matched exact literal string safely.",
                    status="SDM_SIGNED_OFF",
                )
            conn.commit()

        r_sqli = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_sqli,
            agreement_id=agr_id,
            engineer_id=eng_id,
            sink_legs=[
                ("VARIATION_DRAFT_OR_APPROVED", "HARD_EXTERNAL_CASH", Decimal("1.00"), cl_bill)
            ],
            commit=False,
        )
        assert not r_sqli.valid and r_sqli.gl_code == "GL010"
        assert (
            r_sqli.detail is not None
            and r_sqli.detail["context"]["sop_rule_code"] == "SOP_SQLI_LITERAL"
        )

        # Confirm tenants table is completely intact!
        with (
            psycopg.connect(db_endpoints.app_dsn, autocommit=False) as vconn,
            vconn.cursor() as vcur,
        ):
            set_tenant(vcur, tid)
            vcur.execute("SELECT COUNT(*) FROM graphlode.tenants WHERE tenant_id = %s;", (tid,))
            assert vcur.fetchone() == (1,)
    finally:
        pool.close()


def test_g12_sub_millisecond_gl010_savepoint_rollback_and_zero_predicate_compat(
    db_endpoints: DbEndpoints,
) -> None:
    """GL010 SAVEPOINT rollback runs < 1 ms with zero residue; 0-predicate tenants unchanged."""
    tid_sop = f"t_g12_perf_{uuid.uuid4().hex[:6]}"
    tid_zero = f"t_g12_zero_{uuid.uuid4().hex[:6]}"
    eng_id = f"eng_g12pf_{uuid.uuid4().hex[:6]}"

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(ccur, engineer_id=eng_id)

    pool = ConnectionCheckoutPool(dsn=db_endpoints.app_dsn, min_size=1, max_size=4)
    engine = SandboxEngine(pool)
    try:
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
            with conn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid_sop)
                agr_sop = seed_agreement(cur, tenant_id=tid_sop, archetype="AYCE")
                cl_sop = seed_domain_entity(
                    cur,
                    tenant_id=tid_sop,
                    entity_type="contract_clause",
                    external_entity_ref="cl-perf",
                    canonical_payload={"external_agreement_ref": "agr-001"},
                )
                ev_sop = seed_work_event(
                    cur,
                    tenant_id=tid_sop,
                    agreement_id=agr_sop,
                    external_event_ref="ev-perf",
                    custom_fields={"work_scope": "in_scope_routine"},
                )
                _insert_sop_predicate(
                    cur,
                    tenant_id=tid_sop,
                    sop_rule_code="SOP_PERF_BLOCK",
                    applies_to_buckets=["VARIATION_DRAFT_OR_APPROVED"],
                    condition_ast={
                        "op": "field_eq",
                        "source": "custom_fields",
                        "key": "work_scope",
                        "value": "in_scope_routine",
                    },
                    effect="FORBID_BUCKET",
                    remediation_hint="Fast < 1 ms rollback.",
                    status="SDM_SIGNED_OFF",
                )

                # Second tenant with ZERO SOP predicates (backward compatibility)
                seed_tenant(cur, tenant_id=tid_zero)
                agr_zero = seed_agreement(cur, tenant_id=tid_zero, archetype="AYCE")
                cl_zero = seed_domain_entity(
                    cur,
                    tenant_id=tid_zero,
                    entity_type="contract_clause",
                    external_entity_ref="cl-zero",
                    canonical_payload={"external_agreement_ref": "agr-001"},
                )
                ev_zero = seed_work_event(
                    cur,
                    tenant_id=tid_zero,
                    agreement_id=agr_zero,
                    external_event_ref="ev-zero",
                    custom_fields={"work_scope": "in_scope_routine"},
                )
            conn.commit()

        with psycopg.connect(db_endpoints.migrator_dsn, autocommit=True) as mconn:
            mconn.execute("VACUUM ANALYZE;")

        # Benchmark on a single pinned psycopg3 connection (matching SAVEPOINT contract)
        engine_fast = SandboxEngine(pool=None, trajectory_sink=None)
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as pinned_conn:
            with pinned_conn.cursor() as pcur:
                set_tenant(pcur, tid_sop)
                pcur.execute("SELECT 1;")

            # Warm up prepared plans
            for _ in range(8):
                r_w = _commit_batch(
                    engine_fast,
                    tenant_id=tid_sop,
                    event_id=ev_sop,
                    agreement_id=agr_sop,
                    engineer_id=eng_id,
                    sink_legs=[
                        (
                            "VARIATION_DRAFT_OR_APPROVED",
                            "HARD_EXTERNAL_CASH",
                            Decimal("1.00"),
                            cl_sop,
                        )
                    ],
                    commit=False,
                    conn=pinned_conn,
                )
                assert not r_w.valid and r_w.gl_code == "GL010"

            latencies_us: list[int] = []
            for idx in range(50):
                res = _commit_batch(
                    engine_fast,
                    tenant_id=tid_sop,
                    event_id=ev_sop,
                    agreement_id=agr_sop,
                    engineer_id=eng_id,
                    sink_legs=[
                        (
                            "VARIATION_DRAFT_OR_APPROVED",
                            "HARD_EXTERNAL_CASH",
                            Decimal("1.00"),
                            cl_sop,
                        )
                    ],
                    episode_id=f"ep-perf-{idx}",
                    commit=False,
                    conn=pinned_conn,
                )
                assert not res.valid and not res.committed and res.gl_code == "GL010"
                latencies_us.append(res.latency_us)
            pinned_conn.rollback()

        median_us = statistics.median(latencies_us)
        is_node1_untraced = (os.cpu_count() or 2) >= 8 and sys.gettrace() is None
        budget_us = 1000.0 if is_node1_untraced else 10000.0
        assert median_us < budget_us, (
            f"GL010 SAVEPOINT rollback median {median_us:.1f}us >= {budget_us}us"
        )

        # Zero ledger rows & zero tenant_seq gaps left behind!
        with (
            psycopg.connect(db_endpoints.app_dsn, autocommit=False) as vconn,
            vconn.cursor() as vcur,
        ):
            set_tenant(vcur, tid_sop)
            vcur.execute(
                "SELECT COUNT(*) FROM graphlode.conservation_ledger WHERE tenant_id = %s;",
                (tid_sop,),
            )
            assert vcur.fetchone() == (0,)

        # Zero-predicate tenant succeeds cleanly on identical event
        r_zero = _commit_batch(
            engine,
            tenant_id=tid_zero,
            event_id=ev_zero,
            agreement_id=agr_zero,
            engineer_id=eng_id,
            sink_legs=[
                ("VARIATION_DRAFT_OR_APPROVED", "HARD_EXTERNAL_CASH", Decimal("1.00"), cl_zero)
            ],
            commit=True,
        )
        assert r_zero.valid and r_zero.committed
    finally:
        pool.close()


def test_v0_2_0_goldfish_security_remediations_h1_to_h7_and_m1_to_m4(
    db_endpoints: DbEndpoints,
) -> None:
    """Regression suite proving all Round-1 SQL Goldfish findings (H1-H7, M1-M4) stay closed."""
    tid = f"t_gf_fix_{uuid.uuid4().hex[:6]}"
    eng_id = f"eng_gff_{uuid.uuid4().hex[:6]}"

    with (
        psycopg.connect(db_endpoints.control_dsn, autocommit=True) as cconn,
        cconn.cursor() as ccur,
    ):
        seed_engineer(
            ccur,
            engineer_id=eng_id,
            loaded_hourly_cost="90.00",
            skill_tags=["network", "engagement:salaried"],
        )

    pool = ConnectionCheckoutPool(dsn=db_endpoints.app_dsn, min_size=1, max_size=4)
    engine = SandboxEngine(pool)
    try:
        with psycopg.connect(db_endpoints.app_dsn, autocommit=False) as conn:
            with conn.cursor() as cur:
                seed_tenant(cur, tenant_id=tid, timezone_iana="UTC")

                # H1 + M2: Clause rate_schedule precedence & GL002 fingerprint coverage
                agr_h1 = seed_agreement(
                    cur,
                    tenant_id=tid,
                    external_agreement_ref="agr-h1-m2",
                    archetype="AYCE",
                    rate_card_matrix={"STANDARD": 200.0},
                    rate_schedule=[
                        {
                            "effective_from": "2026-06-01T00:00:00Z",
                            "effective_to": None,
                            "rate": 250.0,
                        }
                    ],
                )
                cl_h1 = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="contract_clause",
                    external_entity_ref="cl-h1-m2",
                    canonical_payload={
                        "external_agreement_ref": "agr-h1-m2",
                        "clause_role": "BILLABLE_VARIATION",
                        "rate_schedule": [
                            {
                                "effective_from": "2026-02-01T00:00:00Z",
                                "effective_to": None,
                                "rate": 310.0,
                            }
                        ],
                    },
                )
                # Seal fingerprint AFTER seeding clause
                cur.execute(
                    """
                    UPDATE graphlode.agreements
                       SET signed_terms_sha256 = graphlode.compute_agreement_terms_sha256(%s, %s)
                     WHERE agreement_id = %s;
                    """,
                    (tid, agr_h1, agr_h1),
                )
                ev_h1 = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_h1,
                    external_event_ref="tkt-h1-m2",
                    service_timestamp="2026-06-15T10:00:00Z",
                )

                # H4: Opt-in B1 covered delivery Undo after b1_value_covered_delivery toggled FALSE
                agr_h4 = seed_agreement(
                    cur,
                    tenant_id=tid,
                    external_agreement_ref="agr-h4-undo",
                    archetype="AYCE",
                    b1_value_covered_delivery=True,
                    b1_covered_salaried_rate="100.00",
                )
                ev_h4 = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_h4,
                    external_event_ref="tkt-h4-undo",
                    service_timestamp="2026-06-15T10:00:00Z",
                )

                # H5: Out-of-order late June ticket when later June ticket exhausted June pool
                agr_h5 = seed_agreement(
                    cur,
                    tenant_id=tid,
                    external_agreement_ref="agr-h5-ooo",
                    archetype="PREPAID_BLOCK",
                    prepaid_hours_cap="4.00",
                    prepaid_reset_cadence="MONTHLY",
                )
                cl_h5 = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="contract_clause",
                    external_entity_ref="cl-h5-var",
                    canonical_payload={
                        "external_agreement_ref": "agr-h5-ooo",
                        "clause_role": "BILLABLE_VARIATION",
                    },
                )
                ev_h5_late = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_h5,
                    external_event_ref="tkt-h5-jun20",
                    service_timestamp="2026-06-20T10:00:00Z",
                )
                ev_h5_early = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_h5,
                    external_event_ref="tkt-h5-jun05",
                    service_timestamp="2026-06-05T10:00:00Z",
                )

                # H7 + M1: Ingested agreement-level waiver & cross-event / superseded waivers
                agr_h7 = seed_agreement(
                    cur,
                    tenant_id=tid,
                    external_agreement_ref="agr-h7-wav",
                    archetype="AYCE",
                )
                cl_h7 = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="contract_clause",
                    external_entity_ref="cl-h7-bill",
                    canonical_payload={
                        "external_agreement_ref": "agr-h7-wav",
                        "clause_role": "BILLABLE_VARIATION",
                    },
                )
                ev_h7 = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_h7,
                    external_event_ref="tkt-h7-agrwav",
                    service_timestamp="2026-06-15T10:00:00Z",
                )
                _wav_agr_ingested = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="waiver",
                    external_entity_ref="wav-agr-level-ingested",
                    valid_window="[2026-06-01T00:00:00Z,2026-07-01T00:00:00Z)",
                    canonical_payload={
                        "external_agreement_ref": "agr-h7-wav",
                        "author_is_internal_staff": True,
                        "waiver_granted": True,
                    },
                )

                # Separate agreement for M1, H6/M3, and M4 tests (no agreement-level waiver)
                agr_m1 = seed_agreement(
                    cur,
                    tenant_id=tid,
                    external_agreement_ref="agr-m1-misc",
                    archetype="AYCE",
                )
                cl_m1 = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="contract_clause",
                    external_entity_ref="cl-m1-bill",
                    canonical_payload={
                        "external_agreement_ref": "agr-m1-misc",
                        "clause_role": "BILLABLE_VARIATION",
                    },
                )
                ev_m1_a = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_m1,
                    external_event_ref="tkt-m1-a",
                    service_timestamp="2026-06-15T10:00:00Z",
                    custom_fields={"needs_waiver": True},
                )
                ev_m1_b = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_m1,
                    external_event_ref="tkt-m1-b",
                    service_timestamp="2026-06-15T11:00:00Z",
                )
                wav_for_b = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="waiver",
                    external_entity_ref="wav-only-for-b",
                    valid_window="[2026-06-01T00:00:00Z,2026-07-01T00:00:00Z)",
                    canonical_payload={
                        "event_id": str(ev_m1_b),
                        "author_is_internal_staff": True,
                        "waiver_granted": True,
                    },
                )
                wav_superseded = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="waiver",
                    external_entity_ref="wav-superseded-a",
                    valid_window="[2026-06-01T00:00:00Z,2026-07-01T00:00:00Z)",
                    canonical_payload={
                        "event_id": str(ev_m1_a),
                        "author_is_internal_staff": True,
                        "waiver_granted": True,
                        "superseded": True,
                    },
                )
                # M4: rule_revision with non-UUID provenance_entity_uid must not crash with 22P02
                rr_non_uuid = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="rule_revision",
                    external_entity_ref="rr-non-uuid-prov",
                    canonical_payload={
                        "rule_slug": "rr_non_uuid_prov",
                        "rule_spec": {"provenance_entity_uid": "not-a-uuid-string"},
                    },
                )
                # H6 + M3: Hostile infinity & out-of-range timestamps + start/end window precedence
                ev_h6_inf = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_m1,
                    external_event_ref="tkt-h6-inf",
                    service_timestamp="2026-06-15T10:00:00Z",
                    custom_fields={"maintenance_window_ts": "infinity"},
                )
                ev_h6_max = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_m1,
                    external_event_ref="tkt-h6-max",
                    service_timestamp="2026-06-15T10:00:00Z",
                    custom_fields={"maintenance_window_ts": "294276-12-31T23:59:59Z"},
                )
                ev_m3_span = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_m1,
                    external_event_ref="tkt-m3-span",
                    service_timestamp="2026-06-15T05:00:00Z",
                    custom_fields={
                        "maintenance_window_start_ts": "2026-06-15T00:00:00Z",
                        "maintenance_window_end_ts": "2026-06-15T04:00:00Z",
                    },
                )
                # SOP predicates for H6/M3 & M1
                _insert_sop_predicate(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_m1,
                    sop_rule_code="SOP_H6_M3_MAINT",
                    applies_to_buckets=["VARIATION_DRAFT_OR_APPROVED"],
                    condition_ast={
                        "op": "within_maintenance_window_hours",
                        "hours": 2,
                        "direction": "after",
                    },
                    effect="FORBID_BUCKET",
                    remediation_hint="Within 2h after maintenance_window_end_ts.",
                    status="SDM_SIGNED_OFF",
                )
                _insert_sop_predicate(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_m1,
                    sop_rule_code="SOP_M1_REQ_WAIVER",
                    applies_to_buckets=["QBR_GOODWILL_LEDGER"],
                    condition_ast={
                        "op": "field_truthy",
                        "source": "custom_fields",
                        "key": "needs_waiver",
                    },
                    effect="REQUIRE_WAIVER_ENTITY",
                    remediation_hint="Active same-event waiver required.",
                    status="SDM_SIGNED_OFF",
                )

                # H3 superseding agreement fingerprint drift
                agr_sup_v1 = seed_agreement(
                    cur,
                    tenant_id=tid,
                    external_agreement_ref="agr-sup-v1",
                    archetype="TM",
                    valid_window="[2026-01-01T00:00:00Z,2026-08-01T00:00:00Z)",
                    rate_card_matrix={"STANDARD": 180.0},
                )
                agr_sup_v2 = seed_agreement(
                    cur,
                    tenant_id=tid,
                    external_agreement_ref="agr-sup-v2",
                    archetype="TM",
                    valid_window="[2026-07-01T12:00:00Z,2027-01-01T00:00:00Z)",
                    rate_card_matrix={"STANDARD": 240.0},
                    supersedes_agreement_id=agr_sup_v1,
                )
                cl_sup = seed_domain_entity(
                    cur,
                    tenant_id=tid,
                    entity_type="contract_clause",
                    external_entity_ref="cl-sup",
                    canonical_payload={
                        "external_agreement_ref": "agr-sup-v1",
                        "clause_role": "BILLABLE_VARIATION",
                    },
                )
                ev_sup = seed_work_event(
                    cur,
                    tenant_id=tid,
                    agreement_id=agr_sup_v1,
                    external_event_ref="tkt-sup-drift",
                    service_timestamp="2026-07-01T11:00:00Z",
                    shift_start_ts="2026-07-01T11:00:00Z",
                    shift_end_ts="2026-07-01T15:00:00Z",
                )
                cur.execute(
                    """
                    UPDATE graphlode.agreements
                       SET signed_terms_sha256 =
                           graphlode.compute_agreement_terms_sha256(%s, agreement_id)
                     WHERE agreement_id IN (%s, %s);
                    """,
                    (tid, agr_sup_v1, agr_sup_v2),
                )
            conn.commit()

        # Verify M2: Clause rate_schedule (310, eff 2026-02) beats agreement (250, eff 2026-06)
        r_m2 = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_h1,
            agreement_id=agr_h1,
            engineer_id=eng_id,
            sink_legs=[
                ("VARIATION_DRAFT_OR_APPROVED", "HARD_EXTERNAL_CASH", Decimal("2.00"), cl_h1)
            ],
            commit=True,
        )
        assert r_m2.valid and r_m2.committed
        with (
            psycopg.connect(db_endpoints.app_dsn, autocommit=False) as vconn,
            vconn.cursor() as vcur,
        ):
            set_tenant(vcur, tid)
            vcur.execute(
                """
                SELECT economic_value
                  FROM graphlode.conservation_ledger
                 WHERE event_id = %s AND bucket = 'VARIATION_DRAFT_OR_APPROVED';
                """,
                (ev_h1,),
            )
            row_m2 = vcur.fetchone()
            assert row_m2 is not None and Decimal(str(row_m2[0])) == Decimal("620.00")

            # Verify H1: Mutating clause rate_schedule without re-signing triggers GL002 drift!
            vcur.execute(
                """
                UPDATE graphlode.domain_entities
                   SET canonical_payload = jsonb_set(
                       canonical_payload,
                       '{rate_schedule,0,rate}',
                       '999'::jsonb
                   )
                 WHERE entity_uid = %s;
                """,
                (cl_h1,),
            )
            vconn.commit()

        r_h1_drift = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_h1,
            agreement_id=agr_h1,
            engineer_id=eng_id,
            sink_legs=[
                ("VARIATION_DRAFT_OR_APPROVED", "HARD_EXTERNAL_CASH", Decimal("1.00"), cl_h1)
            ],
            commit=False,
        )
        assert not r_h1_drift.valid and r_h1_drift.gl_code == "GL002"

        # Verify H2: SQL trigger lifecycle invariants (actor, REVOKED->SIGNED, hint demotion)
        with (
            psycopg.connect(db_endpoints.app_dsn, autocommit=False) as h2conn,
            h2conn.cursor() as h2cur,
        ):
            set_tenant(h2cur, tid)
            # 1) SDM_SIGNED_OFF with NULL signed_off_by -> GL010
            h2cur.execute("SAVEPOINT sp_h2_null;")
            with pytest.raises(psycopg.Error) as e_null:
                h2cur.execute(
                    """
                    INSERT INTO graphlode.tenant_sop_predicates (
                        tenant_id, sop_rule_code, status, source_doc_sha256,
                        signed_off_by, applies_to_buckets, condition_ast,
                        effect, remediation_hint
                    ) VALUES (
                        %s, 'SOP_H2_NULL_ACTOR', 'SDM_SIGNED_OFF', %s,
                        NULL, ARRAY['VARIATION_DRAFT_OR_APPROVED']::text[],
                        '{"op":"field_truthy","key":"x"}'::jsonb, 'FORBID_BUCKET', 'hint'
                    );
                    """,
                    (tid, _sha256_hex("h2-null")),
                )
            assert isinstance(map_psycopg_error(e_null.value), SopPolicyViolationError)
            h2cur.execute("ROLLBACK TO SAVEPOINT sp_h2_null; RELEASE SAVEPOINT sp_h2_null;")

            # 2) Editing remediation_hint on SDM_SIGNED_OFF auto-demotes to DRAFT
            pid_h2 = _insert_sop_predicate(
                h2cur,
                tenant_id=tid,
                sop_rule_code="SOP_H2_HINT",
                applies_to_buckets=["VARIATION_DRAFT_OR_APPROVED"],
                condition_ast={"op": "field_truthy", "key": "x"},
                effect="FORBID_BUCKET",
                remediation_hint="Original hint.",
                status="SDM_SIGNED_OFF",
            )
            h2cur.execute(
                """
                UPDATE graphlode.tenant_sop_predicates
                   SET remediation_hint = 'Tampered hint.'
                 WHERE predicate_id = %s
                RETURNING status, signed_off_by, signed_doc_sha256;
                """,
                (pid_h2,),
            )
            assert h2cur.fetchone() == ("DRAFT", None, None)

            # 3) REVOKED -> SDM_SIGNED_OFF direct transition rejected (GL010)
            h2cur.execute(
                """
                UPDATE graphlode.tenant_sop_predicates
                   SET status = 'REVOKED'
                 WHERE predicate_id = %s;
                """,
                (pid_h2,),
            )
            h2cur.execute("SAVEPOINT sp_h2_rev;")
            with pytest.raises(psycopg.Error) as e_rev:
                h2cur.execute(
                    """
                    UPDATE graphlode.tenant_sop_predicates
                       SET status = 'SDM_SIGNED_OFF', signed_off_by = 'sdm@msp.example'
                     WHERE predicate_id = %s;
                    """,
                    (pid_h2,),
                )
            assert isinstance(map_psycopg_error(e_rev.value), SopPolicyViolationError)
            h2cur.execute("ROLLBACK TO SAVEPOINT sp_h2_rev; RELEASE SAVEPOINT sp_h2_rev;")
            h2conn.rollback()

        # Verify H3: Mutating superseding a2 without re-signing triggers GL002 drift
        with (
            psycopg.connect(db_endpoints.app_dsn, autocommit=False) as h3conn,
            h3conn.cursor() as h3cur,
        ):
            set_tenant(h3cur, tid)
            h3cur.execute(
                """
                UPDATE graphlode.agreements
                   SET rate_card_matrix = '{"STANDARD": 500.0}'::jsonb
                 WHERE agreement_id = %s;
                """,
                (agr_sup_v2,),
            )
            h3conn.commit()
        r_h3_drift = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_sup,
            agreement_id=agr_sup_v1,
            engineer_id=eng_id,
            sink_legs=[
                (
                    "VARIATION_DRAFT_OR_APPROVED",
                    "INTERCEPTED_SALARIED_HOURS",
                    Decimal("4.00"),
                    cl_sup,
                )
            ],
            commit=False,
        )
        assert not r_h3_drift.valid and r_h3_drift.gl_code == "GL002"
        assert r_h3_drift.detail is not None
        assert r_h3_drift.detail["context"]["reason"] == "signed_terms_fingerprint_drift"
        assert r_h3_drift.detail["context"]["agreement_id"] == str(agr_sup_v2)

        # Verify H4: Undo reversal of COVERED_AYCE_DELIVERY (INTERCEPTED_SALARIED_HOURS) succeeds
        # AFTER b1_value_covered_delivery is toggled FALSE!
        r_h4_fwd = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_h4,
            agreement_id=agr_h4,
            engineer_id=eng_id,
            sink_legs=[
                ("COVERED_AYCE_DELIVERY", "INTERCEPTED_SALARIED_HOURS", Decimal("2.00"), None)
            ],
            commit=True,
        )
        assert r_h4_fwd.valid and r_h4_fwd.committed
        with (
            psycopg.connect(db_endpoints.app_dsn, autocommit=False) as h4conn,
            h4conn.cursor() as h4cur,
        ):
            set_tenant(h4cur, tid)
            h4cur.execute(
                """
                UPDATE graphlode.agreements
                   SET b1_value_covered_delivery = FALSE,
                       signed_terms_sha256 = NULL
                 WHERE agreement_id = %s;
                """,
                (agr_h4,),
            )
            # Swapped-polarity double-entry Undo reversal (citing rule_undo_receipt) must succeed!
            undo_receipt = seed_domain_entity(
                h4cur,
                tenant_id=tid,
                entity_type="rule_undo_receipt",
                external_entity_ref="undo-h4-1",
                canonical_payload={"reversed_tx_batch_id": str(r_h4_fwd.tx_batch_id)},
            )
            rev_batch = uuid.uuid4()
            h4cur.execute(
                """
                INSERT INTO graphlode.conservation_ledger (
                    tx_batch_id, tenant_id, event_id, agreement_id, engineer_id,
                    bucket, realization_class, debit_hours, credit_hours, economic_value,
                    provenance_entity_uid
                ) VALUES
                    (%s, %s, %s, %s, %s, 'ENGINEER_CAPACITY_SOURCE', NULL, 2.00, 0.00, 0.00, %s),
                    (%s, %s, %s, %s, %s, 'COVERED_AYCE_DELIVERY', 'INTERCEPTED_SALARIED_HOURS',
                     0.00, 2.00, 200.00, %s);
                """,
                (
                    rev_batch,
                    tid,
                    ev_h4,
                    agr_h4,
                    eng_id,
                    undo_receipt,
                    rev_batch,
                    tid,
                    ev_h4,
                    agr_h4,
                    eng_id,
                    undo_receipt,
                ),
            )
            h4cur.execute("SET CONSTRAINTS ALL IMMEDIATE;")
            h4conn.commit()

        # Verify H5 (amended in v0.2.1 per C-M03(a)): chronological 5b4 scoping ensures
        # future-dated ev_h5_late prepaid consumption does NOT bypass GL005 on earlier ev_h5_early.
        r_h5_late = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_h5_late,
            agreement_id=agr_h5,
            engineer_id=eng_id,
            sink_legs=[("PREPAID_BLOCK_BURNDOWN", None, Decimal("4.00"), None)],
            commit=True,
        )
        assert r_h5_late.valid and r_h5_late.committed
        r_h5_early = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_h5_early,
            agreement_id=agr_h5,
            engineer_id=eng_id,
            sink_legs=[
                (
                    "VARIATION_DRAFT_OR_APPROVED",
                    "INTERCEPTED_SALARIED_HOURS",
                    Decimal("1.00"),
                    cl_h5,
                )
            ],
            commit=False,
        )
        assert not r_h5_early.valid and r_h5_early.gl_code == "GL005"

        # Verify H7: Ingested agreement-level waiver (no event_id/ext_ref) blocks VARIATION
        r_h7 = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_h7,
            agreement_id=agr_h7,
            engineer_id=eng_id,
            sink_legs=[
                (
                    "VARIATION_DRAFT_OR_APPROVED",
                    "INTERCEPTED_SALARIED_HOURS",
                    Decimal("1.00"),
                    cl_h7,
                )
            ],
            commit=False,
        )
        assert not r_h7.valid and r_h7.gl_code == "GL004"
        assert r_h7.detail is not None
        assert r_h7.detail["context"]["reason"] == "active_waiver_supersedes_billing"

        # Verify M1: Cross-event waiver and superseded waiver rejected in GL004 4a / GL010!
        r_m1_cross = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_m1_a,
            agreement_id=agr_m1,
            engineer_id=eng_id,
            sink_legs=[("QBR_GOODWILL_LEDGER", "QBR_GOODWILL_MEMO", Decimal("1.00"), wav_for_b)],
            commit=False,
        )
        assert not r_m1_cross.valid and r_m1_cross.gl_code == "GL004"

        r_m1_sup = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_m1_a,
            agreement_id=agr_m1,
            engineer_id=eng_id,
            sink_legs=[
                ("QBR_GOODWILL_LEDGER", "QBR_GOODWILL_MEMO", Decimal("1.00"), wav_superseded)
            ],
            commit=False,
        )
        assert not r_m1_sup.valid and r_m1_sup.gl_code == "GL004"

        # Verify H6 + M3: Hostile infinity/overflow timestamps do not crash; window matches!
        r_h6_inf = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_h6_inf,
            agreement_id=agr_m1,
            engineer_id=eng_id,
            sink_legs=[
                (
                    "VARIATION_DRAFT_OR_APPROVED",
                    "INTERCEPTED_SALARIED_HOURS",
                    Decimal("1.00"),
                    cl_m1,
                )
            ],
            commit=False,
        )
        assert r_h6_inf.valid

        r_h6_max = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_h6_max,
            agreement_id=agr_m1,
            engineer_id=eng_id,
            sink_legs=[
                (
                    "VARIATION_DRAFT_OR_APPROVED",
                    "INTERCEPTED_SALARIED_HOURS",
                    Decimal("1.00"),
                    cl_m1,
                )
            ],
            commit=False,
        )
        assert r_h6_max.valid

        # ev_m3_span is at 05:00Z, 1h after maintenance_window_end_ts (04:00Z) -> GL010 blocks!
        r_m3_span = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_m3_span,
            agreement_id=agr_m1,
            engineer_id=eng_id,
            sink_legs=[
                (
                    "VARIATION_DRAFT_OR_APPROVED",
                    "INTERCEPTED_SALARIED_HOURS",
                    Decimal("1.00"),
                    cl_m1,
                )
            ],
            commit=False,
        )
        assert not r_m3_span.valid and r_m3_span.gl_code == "GL010"

        # Verify M4: rule_revision with non-UUID provenance_entity_uid settles cleanly (no 22P02)
        r_m4 = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_h6_inf,
            agreement_id=agr_m1,
            engineer_id=eng_id,
            sink_legs=[
                (
                    "VARIATION_DRAFT_OR_APPROVED",
                    "INTERCEPTED_SALARIED_HOURS",
                    Decimal("1.00"),
                    rr_non_uuid,
                )
            ],
            commit=False,
        )
        assert r_m4.valid

        # Round-2 SQL Goldfish regression checks (Findings 1, 2, 3 & Nit 4)
        with (
            psycopg.connect(db_endpoints.app_dsn, autocommit=False) as r2conn,
            r2conn.cursor() as r2cur,
        ):
            set_tenant(r2cur, tid)
            # F1: a1.signed_terms_sha256 IS NULL + drifted superseding a2 (and shift_end <= service)
            agr_f1_a1 = seed_agreement(
                r2cur,
                tenant_id=tid,
                external_agreement_ref="agr-r2-f1-v1",
                archetype="TM",
                valid_window="[2026-01-01T00:00:00Z,2026-08-01T00:00:00Z)",
                rate_card_matrix={"STANDARD": 180.0},
            )
            agr_f1_a2 = seed_agreement(
                r2cur,
                tenant_id=tid,
                external_agreement_ref="agr-r2-f1-v2",
                archetype="TM",
                valid_window="[2026-07-01T12:00:00Z,2027-01-01T00:00:00Z)",
                rate_card_matrix={"STANDARD": 240.0},
                supersedes_agreement_id=agr_f1_a1,
            )
            # Seal ONLY a2 (leave a1.signed_terms_sha256 = NULL), then tamper a2!
            r2cur.execute(
                """
                UPDATE graphlode.agreements
                   SET signed_terms_sha256 = graphlode.compute_agreement_terms_sha256(%s, %s)
                 WHERE agreement_id = %s;
                """,
                (tid, agr_f1_a2, agr_f1_a2),
            )
            r2cur.execute(
                """
                UPDATE graphlode.agreements
                   SET rate_card_matrix = '{"STANDARD": 777.0}'::jsonb
                 WHERE agreement_id = %s;
                """,
                (agr_f1_a2,),
            )
            cl_f1 = seed_domain_entity(
                r2cur,
                tenant_id=tid,
                entity_type="contract_clause",
                external_entity_ref="cl-r2-f1",
                canonical_payload={
                    "external_agreement_ref": "agr-r2-f1-v1",
                    "clause_role": "BILLABLE_VARIATION",
                },
            )
            ev_f1 = seed_work_event(
                r2cur,
                tenant_id=tid,
                agreement_id=agr_f1_a1,
                external_event_ref="tkt-r2-f1",
                service_timestamp="2026-07-01T11:00:00Z",
                shift_start_ts=None,
                shift_end_ts="2026-07-01T10:30:00Z",
            )

            # F2: Pre-boundary a1 segment keeps clause rate_schedule even with NULL rate_overrides
            agr_f2_a1 = seed_agreement(
                r2cur,
                tenant_id=tid,
                external_agreement_ref="agr-r2-f2-v1",
                archetype="TM",
                valid_window="[2026-01-01T00:00:00Z,2026-08-01T00:00:00Z)",
                rate_card_matrix={"STANDARD": 180.0},
            )
            _agr_f2_a2 = seed_agreement(
                r2cur,
                tenant_id=tid,
                external_agreement_ref="agr-r2-f2-v2",
                archetype="TM",
                valid_window="[2026-07-01T12:00:00Z,2027-01-01T00:00:00Z)",
                rate_card_matrix={"STANDARD": 240.0},
                supersedes_agreement_id=agr_f2_a1,
            )
            cl_f2 = seed_domain_entity(
                r2cur,
                tenant_id=tid,
                entity_type="contract_clause",
                external_entity_ref="cl-r2-f2-sched",
                canonical_payload={
                    "external_agreement_ref": "agr-r2-f2-v1",
                    "clause_role": "BILLABLE_VARIATION",
                    "rate_schedule": [
                        {
                            "effective_from": "2026-01-01T00:00:00Z",
                            "effective_to": None,
                            "rate": 300.0,
                        }
                    ],
                },
            )
            ev_f2 = seed_work_event(
                r2cur,
                tenant_id=tid,
                agreement_id=agr_f2_a1,
                external_event_ref="tkt-r2-f2",
                service_timestamp="2026-07-01T11:00:00Z",
                shift_start_ts="2026-07-01T11:00:00Z",
                shift_end_ts="2026-07-01T15:00:00Z",
            )

            # F3: Cross-model waiver (project.task:42 cited on helpdesk.ticket:42) rejected!
            ev_f3 = seed_work_event(
                r2cur,
                tenant_id=tid,
                agreement_id=agr_m1,
                external_source_model="helpdesk.ticket",
                external_event_ref="42",
                service_timestamp="2026-06-15T10:00:00Z",
                custom_fields={"needs_waiver": True},
            )
            wav_f3_task = seed_domain_entity(
                r2cur,
                tenant_id=tid,
                entity_type="waiver",
                external_entity_ref="wav-r2-f3-task42",
                valid_window="[2026-06-01T00:00:00Z,2026-07-01T00:00:00Z)",
                canonical_payload={
                    "external_source_model": "project.task",
                    "external_event_ref": "42",
                    "author_is_internal_staff": True,
                    "waiver_granted": True,
                },
            )

            # Nit 4: Renaming sop_rule_code on SDM_SIGNED_OFF predicate auto-demotes to DRAFT
            pid_n4 = _insert_sop_predicate(
                r2cur,
                tenant_id=tid,
                sop_rule_code="SOP_R2_NIT4_ORIG",
                applies_to_buckets=["VARIATION_DRAFT_OR_APPROVED"],
                condition_ast={"op": "field_truthy", "key": "nit4_flag"},
                effect="FORBID_BUCKET",
                remediation_hint="Original code.",
                status="SDM_SIGNED_OFF",
            )
            r2cur.execute(
                """
                UPDATE graphlode.tenant_sop_predicates
                   SET sop_rule_code = 'SOP_R2_NIT4_RENAMED'
                 WHERE predicate_id = %s
                RETURNING status, signed_off_by, signed_doc_sha256;
                """,
                (pid_n4,),
            )
            assert r2cur.fetchone() == ("DRAFT", None, None)
            r2conn.commit()

        # F1 assertion: GL002 catches drifted a2 even when a1.signed_terms_sha256 IS NULL!
        r_f1 = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_f1,
            agreement_id=agr_f1_a1,
            engineer_id=eng_id,
            sink_legs=[
                (
                    "VARIATION_DRAFT_OR_APPROVED",
                    "INTERCEPTED_SALARIED_HOURS",
                    Decimal("4.00"),
                    cl_f1,
                )
            ],
            commit=False,
        )
        assert not r_f1.valid and r_f1.gl_code == "GL002"
        assert r_f1.detail is not None and r_f1.detail["context"]["agreement_id"] == str(agr_f1_a2)

        # F2 assertion: 1h * 300.00 (a1 clause rate_schedule) + 3h * 240.00 (a2 rate_card) = 1020.00
        with (
            psycopg.connect(db_endpoints.app_dsn, autocommit=False) as f2c,
            f2c.cursor() as f2cur,
        ):
            set_tenant(f2cur, tid)
            f2cur.execute(
                """
                SELECT graphlode.compute_expected_ledger_economic_value(
                    %s, %s, %s, %s,
                    'VARIATION_DRAFT_OR_APPROVED', 'HARD_EXTERNAL_CASH',
                    4.00, 0.00, %s
                );
                """,
                (tid, ev_f2, agr_f2_a1, eng_id, cl_f2),
            )
            f2_row = f2cur.fetchone()
            assert f2_row is not None and Decimal(str(f2_row[0])) == Decimal("1020.00")
            f2c.rollback()

        # F3 assertion: cross-model waiver project.task:42 rejected on helpdesk.ticket:42 (GL004)
        r_f3 = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_f3,
            agreement_id=agr_m1,
            engineer_id=eng_id,
            sink_legs=[("QBR_GOODWILL_LEDGER", "QBR_GOODWILL_MEMO", Decimal("1.00"), wav_f3_task)],
            commit=False,
        )
        assert not r_f3.valid and r_f3.gl_code == "GL004"

        # R3-Item9 assertion: applies_to_agreement=True waiver retaining originating event ref
        # blocks VARIATION (4b) on a 2nd ticket AND settles QBR_GOODWILL_LEDGER (4a + GL010)!
        with (
            psycopg.connect(db_endpoints.app_dsn, autocommit=False) as r3c,
            r3c.cursor() as r3cur,
        ):
            set_tenant(r3cur, tid)
            agr_r3 = seed_agreement(
                r3cur,
                tenant_id=tid,
                external_agreement_ref="agr-r3-ata",
                archetype="AYCE",
            )
            cl_r3 = seed_domain_entity(
                r3cur,
                tenant_id=tid,
                entity_type="contract_clause",
                external_entity_ref="cl-r3-ata",
                canonical_payload={
                    "external_agreement_ref": "agr-r3-ata",
                    "clause_role": "BILLABLE_VARIATION",
                },
            )
            ev_r3_second = seed_work_event(
                r3cur,
                tenant_id=tid,
                agreement_id=agr_r3,
                external_source_model="helpdesk.ticket",
                external_event_ref="tkt-r3-second",
                service_timestamp="2026-06-15T10:00:00Z",
                custom_fields={"needs_waiver": True},
            )
            wav_r3_ata = seed_domain_entity(
                r3cur,
                tenant_id=tid,
                entity_type="waiver",
                external_entity_ref="wav-r3-applies-all",
                valid_window="[2026-06-01T00:00:00Z,2026-07-01T00:00:00Z)",
                canonical_payload={
                    "external_source_model": "helpdesk.ticket",
                    "external_event_ref": "tkt-r3-origin",
                    "external_agreement_ref": "agr-r3-ata",
                    "applies_to_agreement": True,
                    "author_is_internal_staff": True,
                    "waiver_granted": True,
                },
            )
            _insert_sop_predicate(
                r3cur,
                tenant_id=tid,
                agreement_id=agr_r3,
                sop_rule_code="SOP_R3_REQ_WAIVER",
                applies_to_buckets=["QBR_GOODWILL_LEDGER"],
                condition_ast={
                    "op": "field_truthy",
                    "source": "custom_fields",
                    "key": "needs_waiver",
                },
                effect="REQUIRE_WAIVER_ENTITY",
                remediation_hint="Agreement-level waiver must satisfy REQUIRE_WAIVER_ENTITY.",
                status="SDM_SIGNED_OFF",
            )
            r3c.commit()

        r_r3_var = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_r3_second,
            agreement_id=agr_r3,
            engineer_id=eng_id,
            sink_legs=[
                (
                    "VARIATION_DRAFT_OR_APPROVED",
                    "INTERCEPTED_SALARIED_HOURS",
                    Decimal("1.00"),
                    cl_r3,
                )
            ],
            commit=False,
        )
        assert not r_r3_var.valid and r_r3_var.gl_code == "GL004"

        r_r3_gw = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_r3_second,
            agreement_id=agr_r3,
            engineer_id=eng_id,
            sink_legs=[("QBR_GOODWILL_LEDGER", "QBR_GOODWILL_MEMO", Decimal("1.00"), wav_r3_ata)],
            commit=True,
        )
        assert r_r3_gw.valid and r_r3_gw.committed

        # R4 unified waiver scoping checks:
        # 1) Unscoped waiver (no event_id, no external_event_ref, no external_agreement_ref)
        #    MUST NOT satisfy GL010 REQUIRE_WAIVER_ENTITY!
        # 2) Waiver tied to ev_a + external_event_ref='909' MUST NOT block distinct ev_b
        #    from another external_system sharing external_event_ref='909' in GL004 4b!
        with (
            psycopg.connect(db_endpoints.app_dsn, autocommit=False) as r4c,
            r4c.cursor() as r4cur,
        ):
            set_tenant(r4cur, tid)
            wav_unscoped = seed_domain_entity(
                r4cur,
                tenant_id=tid,
                entity_type="waiver",
                external_entity_ref="wav-r4-unscoped",
                valid_window="[2026-06-01T00:00:00Z,2026-07-01T00:00:00Z)",
                canonical_payload={"author_is_internal_staff": True, "waiver_granted": True},
            )
            ev_r4_a = seed_work_event(
                r4cur,
                tenant_id=tid,
                agreement_id=agr_m1,
                external_system="odoo_ext",
                external_source_model="helpdesk.ticket",
                external_event_ref="909",
                service_timestamp="2026-06-15T10:00:00Z",
            )
            ev_r4_b = seed_work_event(
                r4cur,
                tenant_id=tid,
                agreement_id=agr_m1,
                external_system="archive_bundle",
                external_source_model="helpdesk.ticket",
                external_event_ref="909",
                service_timestamp="2026-06-15T10:00:00Z",
            )
            _wav_r4_a = seed_domain_entity(
                r4cur,
                tenant_id=tid,
                entity_type="waiver",
                external_entity_ref="wav-r4-ev-a",
                valid_window="[2026-06-01T00:00:00Z,2026-07-01T00:00:00Z)",
                canonical_payload={
                    "event_id": str(ev_r4_a),
                    "external_event_ref": "909",
                    "external_source_model": "helpdesk.ticket",
                    "author_is_internal_staff": True,
                    "waiver_granted": True,
                },
            )
            r4c.commit()

        r_r4_unscoped = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_m1_a,
            agreement_id=agr_m1,
            engineer_id=eng_id,
            sink_legs=[("QBR_GOODWILL_LEDGER", "QBR_GOODWILL_MEMO", Decimal("1.00"), wav_unscoped)],
            commit=False,
        )
        assert not r_r4_unscoped.valid and r_r4_unscoped.gl_code == "GL010"

        r_r4_b_var = _commit_batch(
            engine,
            tenant_id=tid,
            event_id=ev_r4_b,
            agreement_id=agr_m1,
            engineer_id=eng_id,
            sink_legs=[
                (
                    "VARIATION_DRAFT_OR_APPROVED",
                    "INTERCEPTED_SALARIED_HOURS",
                    Decimal("1.00"),
                    cl_m1,
                )
            ],
            commit=False,
        )
        assert r_r4_b_var.valid
    finally:
        pool.close()
