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
    FastCardRequest,
    FastCardResponse,
    Harness2CompileRequest,
    Harness2CompileResponse,
    RunbookBatchUpsertRequest,
    RunbookBatchUpsertResponse,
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
                        leg.bucket in ("VARIATION_DRAFT_OR_APPROVED", "QBR_GOODWILL_LEDGER")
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


list_triage_queue = _list_triage_queue
resolve_triage_item = _resolve_triage_item

__all__ = [
    "create_runtime_router",
    "list_triage_queue",
    "resolve_triage_item",
]
