"""Composable FastAPI /rpc/v1/runtime/* router and compare-and-swap triage-queue resolver."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, cast
from uuid import UUID, uuid4

import psycopg
from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from psycopg import pq
from pydantic import ValidationError

from graphlode.adapters.embeddings import EmbeddingProvider
from graphlode.db.errors import GraphlodeConstraintError, map_psycopg_error
from graphlode.runtime.egm_loop import (
    CriticBackend,
    DeterministicGoldfishCritic,
    DeterministicRulePlanner,
    EgmRuntimeEngine,
    PlannerBackend,
    VllmElephantPlanner,
    VllmGoldfishCritic,
    compute_unsettled_by_engineer,
)
from graphlode.runtime.fast_cards import FastCardService
from graphlode.runtime.harness2 import Harness2Compiler
from graphlode.runtime.models import (
    ContextAgreementSummary,
    ContextClauseSummary,
    ContextRetrieveRequest,
    ContextRetrieveResponse,
    ContextSopPredicateSummary,
    ContextWaiverSummary,
    ContextWorkEventSummary,
    FastCardRequest,
    FastCardResponse,
    Harness2CompileRequest,
    Harness2CompileResponse,
    RunbookBatchUpsertRequest,
    RunbookBatchUpsertResponse,
    SinkBucket,
    TriageBatchRequest,
    TriageBatchResponse,
    TriageEventRequest,
    TriageEventResponse,
    TriageQueueItem,
    TriageQueueKind,
    TriageQueueListResponse,
    TriageQueueStageRequest,
    TriageQueueStageResponse,
    TriageQueueStatus,
    TriageResolveRequest,
    TriageResolveResponse,
)
from graphlode.runtime.vllm_client import VllmInferenceClient, VllmOriginSecurityError
from graphlode.sandbox.api import build_internal_token_guard, constraint_error_json
from graphlode.sandbox.engine import ConnectionCheckoutPool, SandboxEngine
from graphlode.sandbox.models import CandidateRuleSpec, DryRunRequest, RulePromoteRequest
from graphlode.sandbox.outbox import assert_internal_chatter_safe, validate_tenant_slug
from graphlode.sandbox.probe import BehavioralProbeRunner
from graphlode.sandbox.skill_store import SkillProjectionStore
from graphlode.sandbox.trajectory import TrajectorySink
from graphlode.sandbox.undo import RuleUndoOrchestrator

_TWO_DEC = Decimal("0.01")


def _list_triage_queue(
    pool: ConnectionCheckoutPool,
    *,
    tenant_id: str,
    status: TriageQueueStatus | None,
    queue_kind: TriageQueueKind | None,
    limit: int,
) -> TriageQueueListResponse:
    tid = validate_tenant_slug(tenant_id)
    clauses = ["tenant_id = %s"]
    params: list[Any] = [tid]
    if status is not None:
        clauses.append("status = %s")
        params.append(status)
    if queue_kind is not None:
        clauses.append("queue_kind = %s")
        params.append(queue_kind)
    params.append(limit)
    where_sql = " AND ".join(clauses)

    try:
        with pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SET LOCAL statement_timeout = '2s';")
                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                    (tid,),
                )
                cur.execute(
                    f"""
                    SELECT triage_id, tenant_id, queue_kind, status, idempotency_key,
                           event_id, agreement_id, rule_slug, episode_id, proposed_payload,
                           resolution_actor, resolution_notes, resolved_tx_batch_id,
                           resolved_rule_entity_uid, created_at, updated_at, resolved_at
                      FROM graphlode_ops.triage_queue
                     WHERE {where_sql}
                     ORDER BY created_at ASC, triage_id ASC
                     LIMIT %s;
                    """,
                    tuple(params),
                )
                rows = cur.fetchall()
            conn.rollback()
    except psycopg.Error as exc:
        mapped = map_psycopg_error(exc)
        if mapped is not None:
            raise mapped from exc
        raise

    items: list[TriageQueueItem] = []
    for r in rows:
        raw_pay = r[9]
        pay = raw_pay if isinstance(raw_pay, dict) else json.loads(str(raw_pay))
        items.append(
            TriageQueueItem(
                triage_id=r[0] if isinstance(r[0], UUID) else UUID(str(r[0])),
                tenant_id=str(r[1]),
                queue_kind=cast(TriageQueueKind, str(r[2])),
                status=cast(TriageQueueStatus, str(r[3])),
                idempotency_key=str(r[4]),
                event_id=(
                    (r[5] if isinstance(r[5], UUID) else UUID(str(r[5])))
                    if r[5] is not None
                    else None
                ),
                agreement_id=(
                    (r[6] if isinstance(r[6], UUID) else UUID(str(r[6])))
                    if r[6] is not None
                    else None
                ),
                rule_slug=str(r[7]) if r[7] is not None else None,
                episode_id=str(r[8]) if r[8] is not None else None,
                proposed_payload=pay,
                resolution_actor=str(r[10]) if r[10] is not None else None,
                resolution_notes=str(r[11]) if r[11] is not None else None,
                resolved_tx_batch_id=(
                    (r[12] if isinstance(r[12], UUID) else UUID(str(r[12])))
                    if r[12] is not None
                    else None
                ),
                resolved_rule_entity_uid=(
                    (r[13] if isinstance(r[13], UUID) else UUID(str(r[13])))
                    if r[13] is not None
                    else None
                ),
                created_at=r[14],
                updated_at=r[15],
                resolved_at=r[16],
            )
        )
    return TriageQueueListResponse(tenant_id=tid, items=items)


def _commit_explicit_settlement(
    *,
    pool: ConnectionCheckoutPool,
    sandbox_engine: SandboxEngine,
    triage_id: UUID,
    tenant_id: str,
    queue_kind: TriageQueueKind,
    event_id: UUID,
    agreement_id: UUID,
    actor: str,
    notes: str,
    candidate_request: DryRunRequest,
    t0: float,
) -> TriageResolveResponse | JSONResponse:
    req_tid = validate_tenant_slug(candidate_request.tenant_id)
    if req_tid != tenant_id:
        return JSONResponse(
            status_code=400,
            content={"detail": "settlement_request.tenant_id does not match request.tenant_id"},
        )
    if not candidate_request.ledger_entries:
        return JSONResponse(
            status_code=400,
            content={"detail": "settlement_request.ledger_entries must be non-empty"},
        )

    source_total = Decimal("0.00")
    for leg in candidate_request.ledger_entries:
        if leg.event_id != event_id or leg.agreement_id != agreement_id:
            return JSONResponse(
                status_code=400,
                content={
                    "detail": (
                        "All settlement_request.ledger_entries must target the triage row's "
                        "(event_id, agreement_id)"
                    )
                },
            )
        if leg.bucket == "ENGINEER_CAPACITY_SOURCE":
            source_total += (leg.credit_hours - leg.debit_hours).quantize(_TWO_DEC)

    batch_id = uuid4()
    for note in candidate_request.outbox_notes:
        if note.event_id != event_id or note.agreement_id != agreement_id:
            return JSONResponse(
                status_code=400,
                content={
                    "detail": (
                        "All settlement_request.outbox_notes must target the triage row's "
                        "(event_id, agreement_id)"
                    )
                },
            )
        assert_internal_chatter_safe(note, tenant_id=tenant_id, tx_batch_id=batch_id)

    commit_req = candidate_request.model_copy(
        update={
            "tenant_id": tenant_id,
            "tx_batch_id": batch_id,
            "commit": True,
        }
    )

    try:
        with pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '250ms';")
                cur.execute("SET LOCAL statement_timeout = '2s';")
                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                    (tenant_id,),
                )
                cur.execute(
                    "SELECT pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtextextended(%s, 0));",
                    (tenant_id,),
                )
                assert conn.info.transaction_status == pq.TransactionStatus.INTRANS

                cur.execute(
                    """
                    SELECT status, resolved_tx_batch_id, resolved_rule_entity_uid
                      FROM graphlode_ops.triage_queue
                     WHERE tenant_id = %s AND triage_id = %s
                     FOR UPDATE;
                    """,
                    (tenant_id, triage_id),
                )
                locked_row = cur.fetchone()
                if locked_row is None:
                    conn.rollback()
                    raise LookupError(f"triage_id {triage_id} not found")

                cur_status = cast(TriageQueueStatus, str(locked_row[0]))
                if cur_status != "OPEN":
                    conn.rollback()
                    if cur_status in ("APPROVED", "AUTO_COMMITTED"):
                        ex_tx = (
                            (
                                locked_row[1]
                                if isinstance(locked_row[1], UUID)
                                else UUID(str(locked_row[1]))
                            )
                            if locked_row[1] is not None
                            else None
                        )
                        return TriageResolveResponse(
                            triage_id=triage_id,
                            tenant_id=tenant_id,
                            queue_kind=queue_kind,
                            status=cur_status,
                            already_resolved=True,
                            resolved_tx_batch_id=ex_tx,
                            latency_us=max(1, int((time.perf_counter() - t0) * 1_000_000)),
                        )
                    return JSONResponse(
                        status_code=409,
                        content={"detail": f"Triage row already in status {cur_status!r}"},
                    )

                st_code, cur_unsettled, _ = compute_unsettled_by_engineer(cur, tenant_id, event_id)
                expected_total = sum(cur_unsettled.values(), Decimal("0.00")).quantize(_TWO_DEC)
                if st_code != "UNSETTLED" or source_total != expected_total:
                    conn.rollback()
                    return JSONResponse(
                        status_code=409,
                        content={
                            "detail": (
                                f"Unsettled hours drift (state={st_code}, "
                                f"expected={expected_total}, supplied={source_total})"
                            )
                        },
                    )

                dry_resp = sandbox_engine.dry_run(commit_req, conn=conn)
                if not dry_resp.valid or not dry_resp.committed:
                    conn.rollback()
                    return JSONResponse(
                        status_code=400,
                        content={
                            "detail": dry_resp.detail or {"code": dry_resp.gl_code},
                            "explanation": dry_resp.explanation,
                        },
                    )

                cur.execute(
                    """
                    UPDATE graphlode_ops.triage_queue
                       SET status = 'APPROVED',
                           resolution_actor = %s,
                           resolution_notes = %s,
                           resolved_tx_batch_id = %s,
                           updated_at = now(),
                           resolved_at = now()
                     WHERE tenant_id = %s AND triage_id = %s;
                    """,
                    (actor, notes, dry_resp.tx_batch_id, tenant_id, triage_id),
                )
                cur.execute(
                    """
                    UPDATE graphlode_ops.triage_queue
                       SET status = 'SUPERSEDED',
                           resolved_tx_batch_id = COALESCE(resolved_tx_batch_id, %s),
                           updated_at = now(),
                           resolved_at = COALESCE(resolved_at, now())
                     WHERE tenant_id = %s
                       AND event_id = %s
                       AND triage_id <> %s
                       AND status = 'OPEN'
                       AND queue_kind IN ('P1_P2_DEFERRED_SETTLEMENT', 'EGM_CHECK_REQUIRED');
                    """,
                    (dry_resp.tx_batch_id, tenant_id, event_id, triage_id),
                )
            conn.commit()
    except psycopg.Error as exc:
        mapped = map_psycopg_error(exc)
        if mapped is not None:
            raise mapped from exc
        raise

    return TriageResolveResponse(
        triage_id=triage_id,
        tenant_id=tenant_id,
        queue_kind=queue_kind,
        status="APPROVED",
        already_resolved=False,
        resolved_tx_batch_id=dry_resp.tx_batch_id,
        outbox_ids=dry_resp.queued_outbox_ids,
        latency_us=max(1, int((time.perf_counter() - t0) * 1_000_000)),
    )


def _resolve_triage_item(
    *,
    pool: ConnectionCheckoutPool,
    sandbox_engine: SandboxEngine,
    orchestrator: RuleUndoOrchestrator,
    egm_engine: EgmRuntimeEngine,
    triage_id: UUID,
    request: TriageResolveRequest,
) -> TriageResolveResponse | JSONResponse:
    t0 = time.perf_counter()
    tid = validate_tenant_slug(request.tenant_id)

    # 1. Read current triage_queue row & release connection immediately
    try:
        with pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SET LOCAL statement_timeout = '2s';")
                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                    (tid,),
                )
                cur.execute(
                    """
                    SELECT queue_kind, status, event_id, agreement_id, rule_slug,
                           proposed_payload, resolved_tx_batch_id, resolved_rule_entity_uid
                      FROM graphlode_ops.triage_queue
                     WHERE tenant_id = %s AND triage_id = %s;
                    """,
                    (tid, triage_id),
                )
                row = cur.fetchone()
            conn.rollback()
    except psycopg.Error as exc:
        mapped = map_psycopg_error(exc)
        if mapped is not None:
            raise mapped from exc
        raise

    if row is None:
        raise LookupError(f"triage_id {triage_id} not found for tenant {tid!r}")

    q_kind = cast(TriageQueueKind, str(row[0]))
    status = cast(TriageQueueStatus, str(row[1]))
    ev_id = (
        (row[2] if isinstance(row[2], UUID) else UUID(str(row[2]))) if row[2] is not None else None
    )
    agr_id = (
        (row[3] if isinstance(row[3], UUID) else UUID(str(row[3]))) if row[3] is not None else None
    )
    raw_pay = row[5]
    proposed_payload = raw_pay if isinstance(raw_pay, dict) else json.loads(str(raw_pay))
    res_tx_id = (
        (row[6] if isinstance(row[6], UUID) else UUID(str(row[6]))) if row[6] is not None else None
    )
    res_rule_uid = (
        (row[7] if isinstance(row[7], UUID) else UUID(str(row[7]))) if row[7] is not None else None
    )

    if status != "OPEN":
        if (request.action == "APPROVE" and status in ("APPROVED", "AUTO_COMMITTED")) or (
            request.action == "REJECT" and status == "REJECTED"
        ):
            return TriageResolveResponse(
                triage_id=triage_id,
                tenant_id=tid,
                queue_kind=q_kind,
                status=status,
                already_resolved=True,
                resolved_tx_batch_id=res_tx_id,
                resolved_rule_entity_uid=res_rule_uid,
                latency_us=max(1, int((time.perf_counter() - t0) * 1_000_000)),
            )
        return JSONResponse(
            status_code=409,
            content={"detail": f"Conflicting transition {request.action} on status {status!r}"},
        )

    # 2. REJECT compare-and-swap
    if request.action == "REJECT":
        with pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '250ms';")
                cur.execute("SET LOCAL statement_timeout = '2s';")
                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                    (tid,),
                )
                cur.execute(
                    """
                    UPDATE graphlode_ops.triage_queue
                       SET status = 'REJECTED',
                           resolution_actor = %s,
                           resolution_notes = %s,
                           updated_at = now(),
                           resolved_at = now()
                     WHERE tenant_id = %s AND triage_id = %s AND status = 'OPEN'
                    RETURNING triage_id;
                    """,
                    (request.actor, request.notes, tid, triage_id),
                )
                updated = cur.fetchone()
            if updated is None:
                conn.rollback()
                return JSONResponse(
                    status_code=409,
                    content={"detail": "Triage row transitioned concurrently before REJECT"},
                )
            conn.commit()
        return TriageResolveResponse(
            triage_id=triage_id,
            tenant_id=tid,
            queue_kind=q_kind,
            status="REJECTED",
            already_resolved=False,
            latency_us=max(1, int((time.perf_counter() - t0) * 1_000_000)),
        )

    # 3. APPROVE on HARNESS2_RULE_PROPOSAL (ZERO outer connection checked out -> zero deadlock!)
    if q_kind == "HARNESS2_RULE_PROPOSAL":
        rule_obj = CandidateRuleSpec.model_validate(proposed_payload["rule"])
        prom = orchestrator.promote_rule(
            RulePromoteRequest(
                tenant_id=tid,
                rule=rule_obj,
                actor=request.actor,
            )
        )
        if not prom.promoted or prom.rule_entity_uid is None:
            return JSONResponse(
                status_code=409,
                content={"detail": "Harness2 rule promotion rejected by 50-ticket probe gate"},
            )
        with pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout = '250ms';")
                cur.execute("SET LOCAL statement_timeout = '2s';")
                cur.execute(
                    "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                    (tid,),
                )
                cur.execute(
                    """
                    UPDATE graphlode_ops.triage_queue
                       SET status = 'APPROVED',
                           resolution_actor = %s,
                           resolution_notes = %s,
                           resolved_rule_entity_uid = %s,
                           updated_at = now(),
                           resolved_at = now()
                     WHERE tenant_id = %s AND triage_id = %s AND status = 'OPEN'
                    RETURNING triage_id;
                    """,
                    (request.actor, request.notes, prom.rule_entity_uid, tid, triage_id),
                )
                upd = cur.fetchone()
            if upd is None:
                conn.rollback()
                return JSONResponse(
                    status_code=409,
                    content={"detail": "Triage row transitioned concurrently during promote_rule"},
                )
            conn.commit()
        return TriageResolveResponse(
            triage_id=triage_id,
            tenant_id=tid,
            queue_kind=q_kind,
            status="APPROVED",
            already_resolved=False,
            resolved_rule_entity_uid=prom.rule_entity_uid,
            latency_us=max(1, int((time.perf_counter() - t0) * 1_000_000)),
        )

    assert ev_id is not None and agr_id is not None

    # 4. APPROVE on EGM_CHECK_REQUIRED (or P1/P2 with explicit settlement_request)
    if q_kind == "EGM_CHECK_REQUIRED" or request.settlement_request is not None:
        cand_req: DryRunRequest | None = request.settlement_request
        if cand_req is None:
            stored = proposed_payload.get("candidate_dry_run_request")
            if isinstance(stored, dict):
                loaded_req = DryRunRequest.model_validate(stored)
                refreshed_legs = [
                    leg.model_copy(update={"economic_value": None})
                    if (
                        (
                            leg.bucket in ("VARIATION_DRAFT_OR_APPROVED", "QBR_GOODWILL_LEDGER")
                            or (
                                leg.bucket in ("COVERED_AYCE_DELIVERY", "PREPAID_BLOCK_BURNDOWN")
                                and leg.realization_class is not None
                            )
                        )
                        and leg.debit_hours > Decimal("0.00")
                    )
                    else leg
                    for leg in loaded_req.ledger_entries
                ]
                cand_req = loaded_req.model_copy(update={"ledger_entries": refreshed_legs})
        if cand_req is None:
            return JSONResponse(
                status_code=409,
                content={
                    "detail": (
                        "Batchless EGM_CHECK_REQUIRED row requires an explicit settlement_request"
                    )
                },
            )
        return _commit_explicit_settlement(
            pool=pool,
            sandbox_engine=sandbox_engine,
            triage_id=triage_id,
            tenant_id=tid,
            queue_kind=q_kind,
            event_id=ev_id,
            agreement_id=agr_id,
            actor=request.actor,
            notes=request.notes,
            candidate_request=cand_req,
            t0=t0,
        )

    # 5. APPROVE on P1_P2_DEFERRED_SETTLEMENT via EgmRuntimeEngine.triage_event
    te_resp = egm_engine.triage_event(
        TriageEventRequest(tenant_id=tid, event_id=ev_id, defer_settlement=False)
    )
    if te_resp.outcome not in ("COMMITTED", "ALREADY_SETTLED"):
        return JSONResponse(
            status_code=409,
            content={
                "detail": (
                    f"Deferred P1/P2 settlement cannot auto-resolve in state {te_resp.outcome!r}"
                )
            },
        )

    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SET LOCAL lock_timeout = '250ms';")
            cur.execute("SET LOCAL statement_timeout = '2s';")
            cur.execute(
                "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                (tid,),
            )
            cur.execute(
                """
                UPDATE graphlode_ops.triage_queue
                   SET status = 'APPROVED',
                       resolution_actor = %s,
                       resolution_notes = %s,
                       resolved_tx_batch_id = COALESCE(%s, resolved_tx_batch_id),
                       updated_at = now(),
                       resolved_at = COALESCE(resolved_at, now())
                 WHERE tenant_id = %s
                   AND triage_id = %s
                   AND status IN ('OPEN', 'AUTO_COMMITTED');
                """,
                (request.actor, request.notes, te_resp.tx_batch_id, tid, triage_id),
            )
        conn.commit()

    return TriageResolveResponse(
        triage_id=triage_id,
        tenant_id=tid,
        queue_kind=q_kind,
        status="APPROVED",
        already_resolved=False,
        resolved_tx_batch_id=te_resp.tx_batch_id,
        outbox_ids=te_resp.outbox_ids,
        latency_us=max(1, int((time.perf_counter() - t0) * 1_000_000)),
    )


def create_runtime_router(
    *,
    pool: ConnectionCheckoutPool | Callable[[], ConnectionCheckoutPool],
    runtime_dir: Path,
    trajectory_sink: TrajectorySink | None = None,
    skill_store: SkillProjectionStore | None = None,
    default_grace_seconds: int = 60,
    embedding_provider: EmbeddingProvider | None = None,
    vllm_client: VllmInferenceClient | None = None,
    internal_rpc_token: str | None = None,
    allow_unauthenticated: bool = False,
) -> APIRouter:
    """Build composable /rpc/v1/runtime/* FastAPI router for standalone or Module 05 mounting."""
    token_dep = build_internal_token_guard(
        internal_rpc_token,
        allow_unauthenticated=allow_unauthenticated,
    )
    router = APIRouter(prefix="/rpc/v1/runtime", dependencies=[Depends(token_dep)])

    resolved_sink = trajectory_sink or TrajectorySink(runtime_dir=runtime_dir)
    resolved_skills = skill_store or SkillProjectionStore(runtime_dir=runtime_dir)
    planner: PlannerBackend = (
        VllmElephantPlanner(vllm_client) if vllm_client is not None else DeterministicRulePlanner()
    )
    critic: CriticBackend = (
        VllmGoldfishCritic(vllm_client)
        if vllm_client is not None
        else DeterministicGoldfishCritic()
    )

    def _get_pool() -> ConnectionCheckoutPool:
        return pool() if callable(pool) else pool

    svc_cache: dict[
        int,
        tuple[
            SandboxEngine,
            RuleUndoOrchestrator,
            FastCardService,
            EgmRuntimeEngine,
            Harness2Compiler,
        ],
    ] = {}
    svc_lock = threading.Lock()

    def _get_services() -> tuple[
        SandboxEngine,
        RuleUndoOrchestrator,
        FastCardService,
        EgmRuntimeEngine,
        Harness2Compiler,
    ]:
        p_inst = _get_pool()
        pid = id(p_inst)
        with svc_lock:
            cached = svc_cache.get(pid)
            if cached is None:
                sbx = SandboxEngine(
                    pool=p_inst,
                    trajectory_sink=resolved_sink,
                    default_grace_seconds=default_grace_seconds,
                    require_timesheets_on_commit=True,
                    forbid_commit_domain_entities=True,
                )
                prb = BehavioralProbeRunner(pool=p_inst)
                orc = RuleUndoOrchestrator(
                    pool=p_inst,
                    probe_runner=prb,
                    skill_store=resolved_skills,
                )
                fc_svc = FastCardService(
                    p_inst,
                    embedding_provider=embedding_provider,
                )
                egm = EgmRuntimeEngine(
                    p_inst,
                    sandbox_engine=sbx,
                    trajectory_sink=resolved_sink,
                    planner=planner,
                    critic=critic,
                    embedding_provider=embedding_provider,
                    fast_card_service=fc_svc,
                )
                h2 = Harness2Compiler(
                    p_inst,
                    probe_runner=prb,
                    critic=critic,
                )
                cached = (sbx, orc, fc_svc, egm, h2)
                svc_cache[pid] = cached
            return cached

    @router.post("/runbooks", response_model=RunbookBatchUpsertResponse)
    def post_runbooks(
        request: RunbookBatchUpsertRequest,
    ) -> RunbookBatchUpsertResponse | JSONResponse:
        try:
            _, _, fc_svc, _, _ = _get_services()
            return fc_svc.upsert_runbooks(request)
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)
        except (VllmOriginSecurityError, ValidationError, ValueError) as exc:
            return JSONResponse(status_code=400, content={"detail": str(exc)})

    @router.post("/fast_card", response_model=FastCardResponse)
    def post_fast_card(request: FastCardRequest) -> FastCardResponse | JSONResponse:
        try:
            _, _, fc_svc, _, _ = _get_services()
            return fc_svc.generate_fast_card(request)
        except LookupError as exc:
            return JSONResponse(status_code=404, content={"detail": str(exc)})
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)
        except (VllmOriginSecurityError, ValidationError, ValueError) as exc:
            return JSONResponse(status_code=400, content={"detail": str(exc)})

    @router.post("/triage_event", response_model=TriageEventResponse)
    def post_triage_event(request: TriageEventRequest) -> TriageEventResponse | JSONResponse:
        try:
            _, _, _, egm, _ = _get_services()
            return egm.triage_event(request)
        except LookupError as exc:
            return JSONResponse(status_code=404, content={"detail": str(exc)})
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)
        except (VllmOriginSecurityError, ValidationError, ValueError) as exc:
            return JSONResponse(status_code=400, content={"detail": str(exc)})

    @router.post("/triage_batch", response_model=TriageBatchResponse)
    def post_triage_batch(request: TriageBatchRequest) -> TriageBatchResponse | JSONResponse:
        try:
            _, _, _, egm, _ = _get_services()
            return egm.triage_batch(request)
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)
        except (VllmOriginSecurityError, ValidationError, ValueError) as exc:
            return JSONResponse(status_code=400, content={"detail": str(exc)})

    @router.post("/harness2/compile", response_model=Harness2CompileResponse)
    def post_harness2_compile(
        request: Harness2CompileRequest,
    ) -> Harness2CompileResponse | JSONResponse:
        try:
            _, _, _, _, h2 = _get_services()
            return h2.compile_proposal(request)
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)
        except (VllmOriginSecurityError, ValidationError, ValueError) as exc:
            return JSONResponse(status_code=400, content={"detail": str(exc)})

    @router.post("/triage_queue/stage", response_model=TriageQueueStageResponse)
    def post_stage_triage_queue(
        request: TriageQueueStageRequest,
    ) -> TriageQueueStageResponse | JSONResponse:
        try:
            _, _, _, egm, _ = _get_services()
            return egm.stage_triage_events(request)
        except LookupError as exc:
            return JSONResponse(status_code=404, content={"detail": str(exc)})
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)
        except (VllmOriginSecurityError, ValidationError, ValueError) as exc:
            return JSONResponse(status_code=400, content={"detail": str(exc)})

    @router.get("/triage_queue", response_model=TriageQueueListResponse)
    def get_triage_queue(
        tenant_id: Annotated[str, Query()],
        status: Annotated[TriageQueueStatus | None, Query()] = None,
        queue_kind: Annotated[TriageQueueKind | None, Query()] = None,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
    ) -> TriageQueueListResponse | JSONResponse:
        try:
            return _list_triage_queue(
                _get_pool(),
                tenant_id=tenant_id,
                status=status,
                queue_kind=queue_kind,
                limit=limit,
            )
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)
        except (ValidationError, ValueError) as exc:
            return JSONResponse(status_code=400, content={"detail": str(exc)})

    @router.post("/triage_queue/{triage_id}/resolve", response_model=TriageResolveResponse)
    def post_resolve_triage(
        triage_id: UUID,
        request: TriageResolveRequest,
    ) -> TriageResolveResponse | JSONResponse:
        try:
            sbx, orc, _, egm, _ = _get_services()
            return _resolve_triage_item(
                pool=_get_pool(),
                sandbox_engine=sbx,
                orchestrator=orc,
                egm_engine=egm,
                triage_id=triage_id,
                request=request,
            )
        except LookupError as exc:
            return JSONResponse(status_code=404, content={"detail": str(exc)})
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)
        except (VllmOriginSecurityError, ValidationError, ValueError) as exc:
            return JSONResponse(status_code=400, content={"detail": str(exc)})

    return router


def retrieve_context(
    pool: ConnectionCheckoutPool,
    request: ContextRetrieveRequest,
) -> ContextRetrieveResponse:
    """Retrieve grounded tenant/event/agreement/clause/waiver & active SOP predicate context."""
    t0 = time.perf_counter()
    tid = validate_tenant_slug(request.tenant_id)

    try:
        with pool.connection() as conn, conn.cursor() as cur:
            cur.execute("SET LOCAL statement_timeout = '2s';")
            cur.execute(
                "SELECT pg_catalog.set_config('graphlode.tenant_id', %s, true);",
                (tid,),
            )
            cur.execute(
                """
                SELECT currency_code,
                       work_calendar_code,
                       timezone_iana,
                       COALESCE(required_clearances, '{}'::text[])
                  FROM graphlode.tenants
                 WHERE tenant_id = %s;
                """,
                (tid,),
            )
            t_row = cur.fetchone()
            if t_row is None:
                conn.rollback()
                raise LookupError(f"Tenant {tid!r} not found")

            currency_code = str(t_row[0]).strip()
            work_calendar_code = str(t_row[1]).strip()
            timezone_iana = str(t_row[2]).strip()
            required_clearances = [str(c) for c in (t_row[3] or [])]

            target_agr_id: UUID | None = request.agreement_id
            work_event_summary: ContextWorkEventSummary | None = None
            ref_service_ts: Any = None
            target_ext_ev_ref: str | None = None

            if request.event_id is not None:
                cur.execute(
                    """
                    SELECT event_id,
                           agreement_id,
                           external_source_model,
                           external_event_ref,
                           priority_level,
                           escalation_tier,
                           service_timestamp,
                           shift_start_ts,
                           shift_end_ts,
                           COALESCE(ci_asset_refs, '{}'::text[]),
                           COALESCE(custom_fields, '{}'::jsonb),
                           graphlode.classify_rate_tier(tenant_id, service_timestamp)
                      FROM graphlode.work_events
                     WHERE tenant_id = %s AND event_id = %s;
                    """,
                    (tid, request.event_id),
                )
                we_row = cur.fetchone()
                if we_row is None:
                    conn.rollback()
                    raise LookupError(f"work_event {request.event_id} not found for tenant {tid!r}")
                we_agr_id = we_row[1] if isinstance(we_row[1], UUID) else UUID(str(we_row[1]))
                if target_agr_id is not None and target_agr_id != we_agr_id:
                    conn.rollback()
                    raise ValueError("Provided agreement_id does not match work_event.agreement_id")
                target_agr_id = we_agr_id
                ref_service_ts = we_row[6]
                target_ext_ev_ref = str(we_row[3])
                cf_raw = we_row[10]
                cf_dict = cf_raw if isinstance(cf_raw, dict) else json.loads(str(cf_raw))
                work_event_summary = ContextWorkEventSummary(
                    event_id=we_row[0] if isinstance(we_row[0], UUID) else UUID(str(we_row[0])),
                    agreement_id=we_agr_id,
                    external_source_model=str(we_row[2]),
                    external_event_ref=target_ext_ev_ref,
                    priority_level=str(we_row[4]),
                    escalation_tier=str(we_row[5]),
                    service_timestamp=we_row[6],
                    shift_start_ts=we_row[7],
                    shift_end_ts=we_row[8],
                    ci_asset_refs=[str(x) for x in (we_row[9] or [])],
                    custom_fields=cf_dict,
                    rate_tier=str(we_row[11]),
                )

            cur.execute(
                """
                SELECT a.agreement_id,
                       a.external_agreement_ref,
                       a.archetype,
                       a.ruleset_status,
                       CASE
                           WHEN pg_catalog.lower_inf(a.valid_window)
                             OR pg_catalog.lower(a.valid_window) = '-infinity'::timestamptz
                           THEN NULL
                           ELSE pg_catalog.lower(a.valid_window)
                       END AS valid_from,
                       CASE
                           WHEN pg_catalog.upper_inf(a.valid_window)
                             OR pg_catalog.upper(a.valid_window) = 'infinity'::timestamptz
                           THEN NULL
                           ELSE pg_catalog.upper(a.valid_window)
                       END AS valid_to,
                       a.rate_card_matrix,
                       COALESCE(a.rate_schedule, '[]'::jsonb),
                       COALESCE(a.realization_routing, '{}'::jsonb),
                       a.prepaid_hours_cap,
                       a.prepaid_reset_cadence,
                       a.b1_value_covered_delivery,
                       a.b1_covered_salaried_rate
                  FROM graphlode.agreements a
                 WHERE a.tenant_id = %s
                   AND (%s::uuid IS NULL OR a.agreement_id = %s::uuid)
                 ORDER BY a.external_agreement_ref ASC, a.agreement_id ASC;
                """,
                (tid, target_agr_id, target_agr_id),
            )
            agr_rows = cur.fetchall()
            if target_agr_id is not None and not agr_rows:
                conn.rollback()
                raise LookupError(f"Agreement {target_agr_id} not found for tenant {tid!r}")

            agr_summaries: list[ContextAgreementSummary] = []
            target_ext_agr_refs: list[str] = []
            for a_row in agr_rows:
                a_uid = a_row[0] if isinstance(a_row[0], UUID) else UUID(str(a_row[0]))
                a_ext_ref = str(a_row[1])
                target_ext_agr_refs.append(a_ext_ref)
                rc_raw = a_row[6] if isinstance(a_row[6], dict) else json.loads(str(a_row[6]))
                rs_raw = a_row[7] if isinstance(a_row[7], list) else json.loads(str(a_row[7]))
                rr_raw = a_row[8] if isinstance(a_row[8], dict) else json.loads(str(a_row[8]))
                cap_dec = Decimal(str(a_row[9])).quantize(_TWO_DEC)
                cadence_str = str(a_row[10] or "MONTHLY")

                rem_pool: Decimal | None = None
                if str(a_row[2]) == "PREPAID_BLOCK" and cap_dec > Decimal("0.00"):
                    if ref_service_ts is not None and cadence_str == "MONTHLY":
                        cur.execute(
                            """
                            SELECT COALESCE(SUM(cl.debit_hours - cl.credit_hours), 0.00)
                              FROM graphlode.conservation_ledger cl
                              JOIN graphlode.work_events we2
                                ON we2.tenant_id = cl.tenant_id
                               AND we2.event_id = cl.event_id
                             WHERE cl.tenant_id = %s
                               AND cl.agreement_id = %s
                               AND cl.bucket = 'PREPAID_BLOCK_BURNDOWN'
                               AND we2.service_timestamp >= (
                                   pg_catalog.date_trunc(
                                       'month',
                                       %s::timestamptz AT TIME ZONE %s
                                   ) AT TIME ZONE %s
                               )
                               AND we2.service_timestamp <= %s::timestamptz;
                            """,
                            (
                                tid,
                                a_uid,
                                ref_service_ts,
                                timezone_iana,
                                timezone_iana,
                                ref_service_ts,
                            ),
                        )
                    elif ref_service_ts is not None:
                        cur.execute(
                            """
                            SELECT COALESCE(SUM(cl.debit_hours - cl.credit_hours), 0.00)
                              FROM graphlode.conservation_ledger cl
                              JOIN graphlode.work_events we2
                                ON we2.tenant_id = cl.tenant_id
                               AND we2.event_id = cl.event_id
                             WHERE cl.tenant_id = %s
                               AND cl.agreement_id = %s
                               AND cl.bucket = 'PREPAID_BLOCK_BURNDOWN'
                               AND we2.service_timestamp <= %s::timestamptz;
                            """,
                            (tid, a_uid, ref_service_ts),
                        )
                    else:
                        cur.execute(
                            """
                            SELECT COALESCE(SUM(cl.debit_hours - cl.credit_hours), 0.00)
                              FROM graphlode.conservation_ledger cl
                             WHERE cl.tenant_id = %s
                               AND cl.agreement_id = %s
                               AND cl.bucket = 'PREPAID_BLOCK_BURNDOWN';
                            """,
                            (tid, a_uid),
                        )
                    used_row = cur.fetchone()
                    used_hrs = (
                        Decimal(str(used_row[0])).quantize(_TWO_DEC)
                        if used_row is not None
                        else Decimal("0.00")
                    )
                    rem_pool = max(Decimal("0.00"), cap_dec - max(Decimal("0.00"), used_hrs))

                agr_summaries.append(
                    ContextAgreementSummary(
                        agreement_id=a_uid,
                        external_agreement_ref=a_ext_ref,
                        archetype=str(a_row[2]),
                        ruleset_status=str(a_row[3]),
                        valid_from=a_row[4],
                        valid_to=a_row[5],
                        rate_card_matrix={
                            str(k): Decimal(str(v)).quantize(_TWO_DEC) for k, v in rc_raw.items()
                        },
                        rate_schedule=[dict(x) for x in rs_raw if isinstance(x, dict)],
                        realization_routing={str(k): str(v) for k, v in rr_raw.items()},
                        prepaid_hours_cap=cap_dec,
                        prepaid_reset_cadence=cadence_str,
                        b1_value_covered_delivery=bool(a_row[11]),
                        b1_covered_salaried_rate=(
                            Decimal(str(a_row[12])).quantize(_TWO_DEC)
                            if a_row[12] is not None
                            else None
                        ),
                        remaining_pool_hours=rem_pool,
                    )
                )

            clauses_out: list[ContextClauseSummary] = []
            if request.include_clauses:
                cur.execute(
                    """
                    SELECT entity_uid, external_entity_ref, canonical_payload, clause_role
                      FROM graphlode.domain_entities
                     WHERE tenant_id = %s
                       AND entity_type = 'contract_clause'
                       AND tx_superseded_at IS NULL
                       AND (%s::timestamptz IS NULL OR %s::timestamptz <@ valid_window)
                       AND (
                           cardinality(%s::text[]) = 0
                           OR canonical_payload->>'external_agreement_ref' IS NULL
                           OR canonical_payload->>'external_agreement_ref' = ANY(%s::text[])
                       )
                     ORDER BY external_entity_ref ASC, entity_uid ASC
                     LIMIT 64;
                    """,
                    (
                        tid,
                        ref_service_ts,
                        ref_service_ts,
                        target_ext_agr_refs if target_agr_id is not None else [],
                        target_ext_agr_refs if target_agr_id is not None else [],
                    ),
                )
                for crow in cur.fetchall():
                    cpay = crow[2] if isinstance(crow[2], dict) else json.loads(str(crow[2]))
                    ro_raw = cpay.get("rate_overrides")
                    ro_map = (
                        {str(k): Decimal(str(v)).quantize(_TWO_DEC) for k, v in ro_raw.items()}
                        if isinstance(ro_raw, dict)
                        else {}
                    )
                    crole = crow[3] if crow[3] is not None else cpay.get("clause_role")
                    clauses_out.append(
                        ContextClauseSummary(
                            entity_uid=(
                                crow[0] if isinstance(crow[0], UUID) else UUID(str(crow[0]))
                            ),
                            external_entity_ref=str(crow[1]) if crow[1] is not None else None,
                            external_agreement_ref=(
                                str(cpay["external_agreement_ref"])
                                if cpay.get("external_agreement_ref") is not None
                                else None
                            ),
                            clause_code=str(cpay.get("clause_code") or crow[1] or ""),
                            clause_category=str(cpay.get("clause_category") or "general"),
                            clause_role=str(crole) if crole is not None else None,
                            sanitized_text=str(cpay.get("sanitized_text") or ""),
                            rate_overrides=ro_map,
                        )
                    )

            waivers_out: list[ContextWaiverSummary] = []
            if request.include_waivers:
                cur.execute(
                    """
                    SELECT entity_uid,
                           entity_type,
                           external_entity_ref,
                           canonical_payload,
                           valid_window::text,
                           CASE
                               WHEN %s::timestamptz IS NULL THEN true
                               ELSE (%s::timestamptz <@ valid_window)
                           END AS in_win
                      FROM graphlode.domain_entities
                     WHERE tenant_id = %s
                       AND entity_type IN ('waiver', 'chatter_promise')
                       AND tx_superseded_at IS NULL
                       AND COALESCE(canonical_payload->'superseded', 'false'::jsonb)
                           IS DISTINCT FROM 'true'::jsonb
                       AND (
                           (
                               %s::text IS NULL
                               AND (
                                   cardinality(%s::text[]) = 0
                                   OR canonical_payload->>'external_agreement_ref' IS NULL
                                   OR canonical_payload->>'external_agreement_ref' = ANY(%s::text[])
                               )
                           )
                           OR canonical_payload->>'external_event_ref' = %s::text
                           OR canonical_payload->>'event_id' = %s::text
                           OR (
                               (
                                   COALESCE(
                                       canonical_payload->'applies_to_agreement',
                                       'false'::jsonb
                                   ) = 'true'::jsonb
                                   OR (
                                       NULLIF(canonical_payload->>'event_id', '') IS NULL
                                       AND NULLIF(canonical_payload->>'external_event_ref', '')
                                           IS NULL
                                   )
                               )
                               AND (
                                   cardinality(%s::text[]) = 0
                                   OR canonical_payload->>'external_agreement_ref' = ANY(%s::text[])
                               )
                           )
                       )
                     ORDER BY tx_recorded_at DESC, entity_uid ASC
                     LIMIT 32;
                    """,
                    (
                        ref_service_ts,
                        ref_service_ts,
                        tid,
                        target_ext_ev_ref,
                        target_ext_agr_refs if target_agr_id is not None else [],
                        target_ext_agr_refs if target_agr_id is not None else [],
                        target_ext_ev_ref,
                        str(request.event_id) if request.event_id is not None else None,
                        target_ext_agr_refs if target_agr_id is not None else [],
                        target_ext_agr_refs if target_agr_id is not None else [],
                    ),
                )
                for wrow in cur.fetchall():
                    wpay = wrow[3] if isinstance(wrow[3], dict) else json.loads(str(wrow[3]))
                    raw_auth = wpay.get("author_is_internal_staff")
                    waivers_out.append(
                        ContextWaiverSummary(
                            entity_uid=(
                                wrow[0] if isinstance(wrow[0], UUID) else UUID(str(wrow[0]))
                            ),
                            entity_type=str(wrow[1]),
                            external_entity_ref=str(wrow[2]) if wrow[2] is not None else None,
                            external_agreement_ref=(
                                str(wpay["external_agreement_ref"])
                                if wpay.get("external_agreement_ref") is not None
                                else None
                            ),
                            external_event_ref=(
                                str(wpay["external_event_ref"])
                                if wpay.get("external_event_ref") is not None
                                else None
                            ),
                            author_is_internal_staff=(
                                raw_auth if isinstance(raw_auth, bool) else None
                            ),
                            in_service_window=bool(wrow[5]),
                            sanitized_text=str(wpay.get("sanitized_text") or ""),
                            valid_window=str(wrow[4]),
                        )
                    )

            # Strictly active SDM_SIGNED_OFF, hash-verified SOP predicates (100% SQL GL010 parity)
            cur.execute(
                """
                SELECT predicate_id,
                       agreement_id,
                       sop_rule_code,
                       source_doc_sha256,
                       signed_doc_sha256,
                       applies_to_buckets,
                       condition_ast,
                       effect,
                       effect_params,
                       remediation_hint
                  FROM graphlode.tenant_sop_predicates
                 WHERE tenant_id = %s
                   AND status = 'SDM_SIGNED_OFF'
                   AND signed_doc_sha256 IS NOT NULL
                   AND signed_doc_sha256 = source_doc_sha256
                   AND (
                       %s::uuid IS NULL
                       OR agreement_id IS NULL
                       OR agreement_id = %s::uuid
                   )
                 ORDER BY agreement_id NULLS LAST, sop_rule_code ASC;
                """,
                (tid, target_agr_id, target_agr_id),
            )
            sop_out: list[ContextSopPredicateSummary] = []
            for srow in cur.fetchall():
                sop_out.append(
                    ContextSopPredicateSummary(
                        predicate_id=(srow[0] if isinstance(srow[0], UUID) else UUID(str(srow[0]))),
                        agreement_id=(
                            (srow[1] if isinstance(srow[1], UUID) else UUID(str(srow[1])))
                            if srow[1] is not None
                            else None
                        ),
                        sop_rule_code=str(srow[2]),
                        status="SDM_SIGNED_OFF",
                        source_doc_sha256=str(srow[3]).strip(),
                        signed_doc_sha256=str(srow[4]).strip() if srow[4] is not None else None,
                        applies_to_buckets=[cast(SinkBucket, str(b)) for b in (srow[5] or [])],
                        condition_ast=(
                            srow[6] if isinstance(srow[6], dict) else json.loads(str(srow[6]))
                        ),
                        effect=str(srow[7]),
                        effect_params=(
                            srow[8] if isinstance(srow[8], dict) else json.loads(str(srow[8]))
                        ),
                        remediation_hint=str(srow[9]),
                    )
                )
            conn.rollback()
    except psycopg.Error as exc:
        mapped = map_psycopg_error(exc)
        if mapped is not None:
            raise mapped from exc
        raise

    return ContextRetrieveResponse(
        tenant_id=tid,
        currency_code=currency_code,
        work_calendar_code=work_calendar_code,
        timezone_iana=timezone_iana,
        required_clearances=required_clearances,
        work_event=work_event_summary,
        agreements=agr_summaries,
        clauses=clauses_out,
        waivers=waivers_out,
        sop_predicates=sop_out,
        latency_us=max(1, int((time.perf_counter() - t0) * 1_000_000)),
    )


def create_context_router(
    *,
    pool: ConnectionCheckoutPool | Callable[[], ConnectionCheckoutPool],
    internal_rpc_token: str | None = None,
    allow_unauthenticated: bool = False,
) -> APIRouter:
    """Build composable /rpc/v1/context/retrieve FastAPI router aligned with SQL GL010 rules."""
    token_dep = build_internal_token_guard(
        internal_rpc_token,
        allow_unauthenticated=allow_unauthenticated,
    )
    router = APIRouter(prefix="/rpc/v1/context", dependencies=[Depends(token_dep)])

    def _get_pool() -> ConnectionCheckoutPool:
        return pool() if callable(pool) else pool

    @router.post("/retrieve", response_model=ContextRetrieveResponse)
    def post_context_retrieve(
        request: ContextRetrieveRequest,
    ) -> ContextRetrieveResponse | JSONResponse:
        try:
            return retrieve_context(_get_pool(), request)
        except LookupError as exc:
            return JSONResponse(status_code=404, content={"detail": str(exc)})
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)
        except (ValidationError, ValueError) as exc:
            return JSONResponse(status_code=400, content={"detail": str(exc)})

    @router.get("/retrieve", response_model=ContextRetrieveResponse)
    def get_context_retrieve(
        tenant_id: Annotated[str, Query()],
        event_id: Annotated[UUID | None, Query()] = None,
        agreement_id: Annotated[UUID | None, Query()] = None,
        include_clauses: Annotated[bool, Query()] = True,
        include_waivers: Annotated[bool, Query()] = True,
    ) -> ContextRetrieveResponse | JSONResponse:
        try:
            req = ContextRetrieveRequest(
                tenant_id=tenant_id,
                event_id=event_id,
                agreement_id=agreement_id,
                include_clauses=include_clauses,
                include_waivers=include_waivers,
            )
            return retrieve_context(_get_pool(), req)
        except LookupError as exc:
            return JSONResponse(status_code=404, content={"detail": str(exc)})
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)
        except (ValidationError, ValueError) as exc:
            return JSONResponse(status_code=400, content={"detail": str(exc)})

    return router


list_triage_queue = _list_triage_queue
resolve_triage_item = _resolve_triage_item

__all__ = [
    "create_context_router",
    "create_runtime_router",
    "list_triage_queue",
    "resolve_triage_item",
    "retrieve_context",
]
