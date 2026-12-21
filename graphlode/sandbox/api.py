"""Composable FastAPI /rpc/v1/sandbox/* router, lifespan manager, and UDS/HTTP health CLI."""

from __future__ import annotations

import argparse
import hmac
import http.client
import json
import logging
import os
import re
import socket
import threading
import urllib.parse
import urllib.request
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID, uuid4

import psycopg
import uvicorn
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from graphlode.db.errors import GraphlodeConstraintError, map_psycopg_error
from graphlode.db.tx import (
    audit_log,
    configure_json_logging,
    read_env_or_file,
    resolve_role_dsn,
    validate_cli_dsn,
    validate_secret_value,
)
from graphlode.sandbox.engine import ConnectionCheckoutPool, SandboxEngine
from graphlode.sandbox.models import (
    BehavioralContrastReport,
    DryRunRequest,
    DryRunResponse,
    OutboxDrainRequest,
    OutboxDrainResponse,
    ProbeRequest,
    RulePromoteRequest,
    RulePromoteResponse,
    SandboxHealthResponse,
    UndoRequest,
    UndoResponse,
)
from graphlode.sandbox.outbox import (
    CompositeOutboxTransport,
    LocalSpoolTransport,
    OutboxTransport,
    OutboxWorker,
    validate_tenant_slug,
)
from graphlode.sandbox.probe import BehavioralProbeRunner
from graphlode.sandbox.skill_store import SkillProjectionStore
from graphlode.sandbox.trajectory import TrajectorySink, purge_tenant_runtime_artifacts
from graphlode.sandbox.undo import RuleUndoOrchestrator

_LOGGER = logging.getLogger("graphlode.sandbox.api")
_SAFE_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_TRANSIENT_PG_SQLSTATES = frozenset({"55P03", "40P01", "57014"})


class _RequestIdMiddleware:
    """Zero-overhead pure ASGI middleware echoing safe X-Request-ID without BaseHTTPMiddleware."""

    def __init__(self, app: Any) -> None:
        self._app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self._app(scope, receive, send)
            return
        supplied = ""
        for k, v in scope.get("headers") or ():
            if k == b"x-request-id":
                supplied = v.decode("latin1").strip()
                break
        req_id = supplied if _SAFE_REQUEST_ID_RE.fullmatch(supplied) else uuid4().hex
        scope.setdefault("state", {})["request_id"] = req_id

        async def _send_with_request_id(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                headers = list(message.get("headers") or ())
                headers.append((b"x-request-id", req_id.encode("ascii")))
                message["headers"] = headers
            await send(message)

        await self._app(scope, receive, _send_with_request_id)


def _validate_cli_dsn(dsn: str, env_label: str) -> None:
    try:
        validate_cli_dsn(dsn, env_name=env_label)
    except RuntimeError as exc:
        raise ValueError(str(exc)) from exc


def constraint_error_json(exc: GraphlodeConstraintError) -> JSONResponse:
    """Serialize a typed GL001-GL010 exception into a standard HTTP 400 JSONResponse."""
    return JSONResponse(
        status_code=400,
        content={
            "detail": exc.detail.model_dump(mode="json"),
            "explanation": exc.explain(),
        },
    )


def build_internal_token_guard(
    expected_token: str | None,
    *,
    allow_unauthenticated: bool = False,
) -> Callable[..., None]:
    """Build a fail-closed constant-time X-Graphlode-Internal-Token FastAPI dependency."""
    normalized = expected_token.strip() if expected_token else ""

    def _verify_internal_token(
        x_graphlode_internal_token: Annotated[str | None, Header()] = None,
    ) -> None:
        if not normalized:
            if allow_unauthenticated:
                return
            raise HTTPException(
                status_code=401,
                detail="Missing or invalid X-Graphlode-Internal-Token header",
            )
        supplied = x_graphlode_internal_token or ""
        if not hmac.compare_digest(supplied.encode("utf-8"), normalized.encode("utf-8")):
            raise HTTPException(
                status_code=401,
                detail="Missing or invalid X-Graphlode-Internal-Token header",
            )

    return _verify_internal_token


def _query_health(
    pool: ConnectionCheckoutPool,
    *,
    tenant_id: str | None,
    verify_chain: bool,
    force_verify_chain: bool = False,
) -> SandboxHealthResponse:
    if tenant_id is None:
        with pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SET LOCAL statement_timeout = '1s';")
                cur.execute("SELECT 1;")
                _ = cur.fetchone()
            conn.rollback()
        return SandboxHealthResponse(status="ok", db_reachable=True)

    tid = validate_tenant_slug(tenant_id)
    try:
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
                    SELECT
                        count(*) FILTER (WHERE status = 'PENDING'),
                        max(extract(epoch FROM (now() - created_at)))
                            FILTER (WHERE status = 'PENDING'),
                        count(*) FILTER (WHERE status = 'DEAD_LETTER'),
                        (
                            SELECT o2.last_error
                              FROM graphlode_ops.outbox_queue o2
                             WHERE o2.tenant_id = %s
                               AND o2.status IN (
                                   'PENDING', 'DEAD_LETTER', 'IN_FLIGHT', 'UNDO_REQUESTED'
                               )
                               AND o2.last_error IS NOT NULL
                             ORDER BY o2.created_at DESC
                             LIMIT 1
                        )
                      FROM graphlode_ops.outbox_queue
                     WHERE tenant_id = %s;
                    """,
                    (tid, tid),
                )
                obx_row = cur.fetchone()
                assert obx_row is not None
                pending_cnt = int(obx_row[0] or 0)
                oldest_age = float(obx_row[1]) if obx_row[1] is not None else None
                dead_cnt = int(obx_row[2] or 0)
                last_err = str(obx_row[3]) if obx_row[3] is not None else None

                cur.execute(
                    """
                    SELECT count(*)
                      FROM graphlode.domain_entities
                     WHERE tenant_id = %s
                       AND external_system = 'graphlode_local'
                       AND entity_type = 'rule_revision'
                       AND tx_superseded_at IS NULL;
                    """,
                    (tid,),
                )
                rules_row = cur.fetchone()
                active_rules = int(rules_row[0] or 0) if rules_row else 0

                chain_valid: bool | None = None
                chain_rows: int | None = None
                if force_verify_chain:
                    cur.execute(
                        "SELECT * FROM graphlode.verify_chain_integrity(%s);",
                        (tid,),
                    )
                    v_row = cur.fetchone()
                    assert v_row is not None
                    chain_valid = bool(v_row[0])
                    chain_rows = int(v_row[1])
                elif verify_chain:
                    cur.execute(
                        "SELECT * FROM graphlode.verify_chain_integrity_tail(%s);",
                        (tid,),
                    )
                    v_row = cur.fetchone()
                    assert v_row is not None
                    chain_valid = bool(v_row[0])
                    chain_rows = int(v_row[1])
            conn.rollback()
    except psycopg.Error as exc:
        mapped = map_psycopg_error(exc)
        if mapped is not None:
            raise mapped from exc
        raise

    is_healthy = dead_cnt == 0 and (chain_valid is not False)
    return SandboxHealthResponse(
        status="ok" if is_healthy else "degraded",
        db_reachable=True,
        tenant_id=tid,
        pending_outbox_count=pending_cnt,
        oldest_pending_age_seconds=oldest_age,
        dead_letter_count=dead_cnt,
        last_outbox_error=last_err,
        active_rules_count=active_rules,
        chain_valid=chain_valid,
        chain_checked_rows=chain_rows,
    )


def create_sandbox_router(
    *,
    pool: ConnectionCheckoutPool | Callable[[], ConnectionCheckoutPool],
    runtime_dir: Path,
    trajectory_sink: TrajectorySink | None = None,
    skill_store: SkillProjectionStore | None = None,
    default_grace_seconds: int = 60,
    outbox_transport: OutboxTransport | None = None,
    internal_rpc_token: str | None = None,
    allow_unauthenticated: bool = False,
    require_timesheets_on_commit: bool = True,
    forbid_commit_domain_entities: bool = True,
    max_undo_window_seconds: int | None = None,
) -> APIRouter:
    """Build composable /rpc/v1/sandbox/* FastAPI router for standalone or Module 05 mounting."""
    token_dep = build_internal_token_guard(
        internal_rpc_token,
        allow_unauthenticated=allow_unauthenticated,
    )
    router = APIRouter(prefix="/rpc/v1/sandbox", dependencies=[Depends(token_dep)])

    resolved_sink = trajectory_sink or TrajectorySink(runtime_dir=runtime_dir)
    resolved_skills = skill_store or SkillProjectionStore(runtime_dir=runtime_dir)
    transport = outbox_transport or LocalSpoolTransport(runtime_dir=runtime_dir)

    def _get_pool() -> ConnectionCheckoutPool:
        return pool() if callable(pool) else pool

    svc_cache: dict[int, tuple[SandboxEngine, BehavioralProbeRunner, RuleUndoOrchestrator]] = {}
    svc_lock = threading.Lock()

    def _get_services() -> tuple[SandboxEngine, BehavioralProbeRunner, RuleUndoOrchestrator]:
        p_inst = _get_pool()
        pid = id(p_inst)
        with svc_lock:
            cached = svc_cache.get(pid)
            if cached is None:
                eng = SandboxEngine(
                    pool=p_inst,
                    trajectory_sink=resolved_sink,
                    default_grace_seconds=default_grace_seconds,
                    require_timesheets_on_commit=require_timesheets_on_commit,
                    forbid_commit_domain_entities=forbid_commit_domain_entities,
                    forbid_cypher_calls=True,
                )
                prb = BehavioralProbeRunner(pool=p_inst)
                orc = RuleUndoOrchestrator(
                    pool=p_inst,
                    probe_runner=prb,
                    skill_store=resolved_skills,
                    max_undo_window_seconds=max_undo_window_seconds,
                )
                cached = (eng, prb, orc)
                svc_cache[pid] = cached
            return cached

    @router.post("/dry_run", response_model=DryRunResponse)
    def post_dry_run(request: DryRunRequest) -> DryRunResponse:
        engine, _, _ = _get_services()
        return engine.dry_run(request)

    @router.post("/probe", response_model=BehavioralContrastReport)
    def post_probe(request: ProbeRequest) -> BehavioralContrastReport | JSONResponse:
        try:
            _, runner, _ = _get_services()
            return runner.run_probe(request)
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)
        except (ValidationError, ValueError) as exc:
            return JSONResponse(status_code=400, content={"detail": str(exc)})

    @router.post("/rules/promote", response_model=RulePromoteResponse)
    def post_promote_rule(
        request: RulePromoteRequest,
    ) -> RulePromoteResponse | JSONResponse:
        try:
            _, _, orchestrator = _get_services()
            return orchestrator.promote_rule(request)
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)
        except (ValidationError, ValueError) as exc:
            return JSONResponse(status_code=400, content={"detail": str(exc)})

    @router.post("/undo", response_model=UndoResponse)
    def post_undo(request: UndoRequest) -> UndoResponse | JSONResponse:
        try:
            _, _, orchestrator = _get_services()
            return orchestrator.undo_rule(request)
        except LookupError as exc:
            return JSONResponse(status_code=404, content={"detail": str(exc)})
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)
        except (ValidationError, ValueError) as exc:
            return JSONResponse(status_code=400, content={"detail": str(exc)})

    @router.post("/outbox/drain", response_model=OutboxDrainResponse)
    def post_outbox_drain(
        request: OutboxDrainRequest,
    ) -> OutboxDrainResponse | JSONResponse:
        try:
            p_inst = _get_pool()
            worker = OutboxWorker(app_dsn=p_inst.dsn, transport=transport, pool=p_inst)
            return worker.drain_tenant_batch(request.tenant_id, limit=request.limit)
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)

    @router.get("/outbox/dead_letters")
    def get_dead_letters(
        tenant_id: Annotated[str, Query()],
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ) -> JSONResponse:
        try:
            p_inst = _get_pool()
            worker = OutboxWorker(app_dsn=p_inst.dsn, transport=transport, pool=p_inst)
            items = worker.list_dead_letters(tenant_id, limit=limit)
            return JSONResponse(status_code=200, content={"tenant_id": tenant_id, "items": items})
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)

    @router.post("/outbox/dead_letters/{outbox_id}/requeue")
    def post_requeue_dead_letter(
        outbox_id: UUID,
        tenant_id: Annotated[str, Query()],
    ) -> JSONResponse:
        try:
            p_inst = _get_pool()
            worker = OutboxWorker(app_dsn=p_inst.dsn, transport=transport, pool=p_inst)
            updated = worker.requeue_dead_letter(tenant_id, outbox_id)
            if not updated:
                return JSONResponse(
                    status_code=404,
                    content={"detail": f"DEAD_LETTER outbox_id {outbox_id} not found"},
                )
            return JSONResponse(
                status_code=200,
                content={"tenant_id": tenant_id, "outbox_id": str(outbox_id), "status": "PENDING"},
            )
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)

    @router.post("/outbox/dead_letters/{outbox_id}/dismiss")
    def post_dismiss_dead_letter(
        outbox_id: UUID,
        tenant_id: Annotated[str, Query()],
    ) -> JSONResponse:
        try:
            p_inst = _get_pool()
            worker = OutboxWorker(app_dsn=p_inst.dsn, transport=transport, pool=p_inst)
            updated = worker.dismiss_dead_letter(tenant_id, outbox_id)
            if not updated:
                return JSONResponse(
                    status_code=404,
                    content={"detail": f"DEAD_LETTER outbox_id {outbox_id} not found"},
                )
            return JSONResponse(
                status_code=200,
                content={
                    "tenant_id": tenant_id,
                    "outbox_id": str(outbox_id),
                    "status": "CANCELLED_BY_UNDO",
                },
            )
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)

    @router.get("/health", response_model=SandboxHealthResponse)
    def get_health(
        tenant_id: Annotated[str | None, Query()] = None,
        verify_chain: Annotated[bool, Query()] = True,
        force_verify_chain: Annotated[bool, Query()] = False,
    ) -> SandboxHealthResponse | JSONResponse:
        try:
            return _query_health(
                _get_pool(),
                tenant_id=tenant_id,
                verify_chain=verify_chain,
                force_verify_chain=force_verify_chain,
            )
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)
        except (psycopg.Error, TimeoutError, OSError):
            _LOGGER.exception("Sandbox health check failed against PostgreSQL")
            return JSONResponse(
                status_code=503,
                content={
                    "status": "unhealthy",
                    "db_reachable": False,
                    "detail": "Database health probe failed",
                },
            )

    return router


@dataclass
class _AppContainer:
    """Unified shared container holding pool, sinks, and config across all mounted routers."""

    app_dsn: str
    control_dsn: str | None
    runtime_dir: Path
    default_grace_seconds: int
    pool_min_size: int
    pool_max_size: int
    trajectory_sink: TrajectorySink
    skill_store: SkillProjectionStore
    outbox_transport: OutboxTransport
    odoo_client: Any | None
    vllm_client: Any | None
    embedding_provider: Any | None
    internal_rpc_token: str | None
    allow_unauthenticated: bool
    max_undo_window_seconds: int | None
    _pool_lock: threading.Lock
    _pool: ConnectionCheckoutPool | None = None

    def get_pool(self) -> ConnectionCheckoutPool:
        with self._pool_lock:
            if self._pool is None:
                self._pool = ConnectionCheckoutPool(
                    dsn=self.app_dsn,
                    min_size=self.pool_min_size,
                    max_size=self.pool_max_size,
                )
            return self._pool

    def close(self) -> None:
        with self._pool_lock:
            closing = self._pool
            self._pool = None
        if closing is not None:
            closing.close()


def create_sandbox_app(
    *,
    app_dsn: str | None = None,
    control_dsn: str | None = None,
    runtime_dir: Path | None = None,
    default_grace_seconds: int | None = None,
    pool_min_size: int = 2,
    pool_max_size: int = 8,
    outbox_transport: OutboxTransport | None = None,
    odoo_client: Any | None = None,
    vllm_client: Any | None = None,
    embedding_provider: Any | None = None,
    internal_rpc_token: str | None = None,
    ingest_sidecar_token: str | None = None,
    require_brain_scrub_attestation: bool | None = None,
    allow_unauthenticated_uds_dev: bool | None = None,
    trust_forwarded_proto: bool | None = None,
    session_max_age_seconds: int | None = None,
    max_undo_window_seconds: int | None = None,
) -> FastAPI:
    """Create standalone FastAPI application with psycopg_pool lifespan and skill heal."""
    from graphlode.adapters.api import create_ingest_router
    from graphlode.adapters.odoo_rpc import (
        ExternalOdooRpcTransport,
        OdooRpcClient,
        OdooRpcConfig,
    )
    from graphlode.brain.api import create_brain_router
    from graphlode.runtime.api import create_context_router, create_runtime_router
    from graphlode.runtime.vllm_client import (
        VllmConfig,
        VllmEmbeddingProvider,
        VllmInferenceClient,
    )
    from graphlode.workbench.api import create_workbench_router

    resolved_dsn = (
        app_dsn
        or resolve_role_dsn(
            "GRAPHLODE_APP_DSN",
            role_user="graphlode_app",
            password_env="GRAPHLODE_APP_PASSWORD",
        )
    ).strip()
    if not resolved_dsn:
        raise ValueError("GRAPHLODE_APP_DSN is required to initialize sandbox app")

    resolved_control_dsn = (
        control_dsn
        if control_dsn is not None
        else (
            resolve_role_dsn(
                "GRAPHLODE_CONTROL_DSN",
                role_user="graphlode_control",
                password_env="GRAPHLODE_CONTROL_PASSWORD",
            )
            or None
        )
    )
    resolved_dir = runtime_dir or Path(
        os.environ.get("GRAPHLODE_RUNTIME_DIR", "/var/lib/graphlode")
    )
    resolved_grace = (
        default_grace_seconds
        if default_grace_seconds is not None
        else int(os.environ.get("GRAPHLODE_OUTBOX_GRACE_SECONDS", "60"))
    )
    resolved_token = (
        (internal_rpc_token.strip() or None)
        if internal_rpc_token is not None
        else (read_env_or_file("GRAPHLODE_INTERNAL_RPC_TOKEN", "") or None)
    )
    resolved_ingest_sidecar_token = (
        (ingest_sidecar_token.strip() or None)
        if ingest_sidecar_token is not None
        else (read_env_or_file("GRAPHLODE_INGEST_SIDECAR_TOKEN", "") or None)
    )
    network_profile = os.environ.get("GRAPHLODE_NETWORK_PROFILE", "").strip().lower()
    allow_internal_ingest_fallback = network_profile == "archive-pov"
    resolved_require_scrub = (
        require_brain_scrub_attestation
        if require_brain_scrub_attestation is not None
        else (resolved_ingest_sidecar_token is not None or network_profile == "archive-pov")
    )
    resolved_allow_unauth = (
        allow_unauthenticated_uds_dev
        if allow_unauthenticated_uds_dev is not None
        else (
            os.environ.get("GRAPHLODE_ALLOW_INSECURE_UDS_DEV", "").strip().lower()
            in {"1", "true", "yes"}
        )
    )
    if resolved_token is None and not resolved_allow_unauth:
        raise ValueError(
            "internal_rpc_token (or GRAPHLODE_INTERNAL_RPC_TOKEN) is required unless "
            "allow_unauthenticated_uds_dev=True"
        )
    if (
        resolved_ingest_sidecar_token is not None
        and resolved_token is not None
        and hmac.compare_digest(
            resolved_ingest_sidecar_token.encode("utf-8"),
            resolved_token.encode("utf-8"),
        )
    ):
        raise ValueError(
            "ingest_sidecar_token must be strictly distinct from internal_rpc_token (ESC-11)"
        )
    raw_undo_win = os.environ.get("GRAPHLODE_MAX_UNDO_WINDOW_SECONDS", "").strip()
    resolved_max_undo_window = (
        max_undo_window_seconds
        if max_undo_window_seconds is not None
        else (int(raw_undo_win) if raw_undo_win else None)
    )

    resolved_odoo_client: OdooRpcClient | None = odoo_client
    if resolved_odoo_client is None:
        env_odoo_url = os.environ.get("GRAPHLODE_ODOO_BASE_URL", "").strip()
        if env_odoo_url:
            raw_origins = os.environ.get("GRAPHLODE_ODOO_ALLOWED_ORIGINS", "")
            origins = frozenset(part.strip() for part in raw_origins.split(",") if part.strip())
            proto_raw = os.environ.get("GRAPHLODE_ODOO_PROTOCOL", "json2").strip().lower()
            if proto_raw not in {"json2", "jsonrpc"}:
                raise ValueError(
                    f"Unsupported GRAPHLODE_ODOO_PROTOCOL {proto_raw!r}; "
                    "expected 'json2' or 'jsonrpc'"
                )
            uid_raw = os.environ.get("GRAPHLODE_ODOO_UID", "").strip()
            ca_raw = os.environ.get("GRAPHLODE_ODOO_CA_BUNDLE", "").strip()
            resolved_odoo_client = OdooRpcClient(
                OdooRpcConfig(
                    base_url=env_odoo_url,
                    allowed_origins=origins,
                    api_key=read_env_or_file("GRAPHLODE_ODOO_API_KEY", ""),
                    protocol=proto_raw,  # type: ignore[arg-type]
                    db_name=os.environ.get("GRAPHLODE_ODOO_DB", "").strip() or None,
                    uid=int(uid_raw) if uid_raw else None,
                    ca_bundle_path=Path(ca_raw) if ca_raw else None,
                )
            )

    resolved_transport: OutboxTransport = outbox_transport or (
        CompositeOutboxTransport(
            odoo_transport=ExternalOdooRpcTransport(resolved_odoo_client),
            spool_transport=LocalSpoolTransport(runtime_dir=resolved_dir),
        )
        if resolved_odoo_client is not None
        else LocalSpoolTransport(runtime_dir=resolved_dir)
    )

    trajectory_sink = TrajectorySink(runtime_dir=resolved_dir)
    skill_store = SkillProjectionStore(runtime_dir=resolved_dir)

    resolved_vllm_client = vllm_client
    resolved_embedder = embedding_provider
    if resolved_vllm_client is None or resolved_embedder is None:
        env_vllm_cfg = VllmConfig.from_env(runtime_dir=resolved_dir)
        if env_vllm_cfg is not None:
            if resolved_vllm_client is None:
                resolved_vllm_client = VllmInferenceClient(env_vllm_cfg)
            if resolved_embedder is None:
                resolved_embedder = VllmEmbeddingProvider(env_vllm_cfg)

    container = _AppContainer(
        app_dsn=resolved_dsn,
        control_dsn=resolved_control_dsn,
        runtime_dir=resolved_dir,
        default_grace_seconds=resolved_grace,
        pool_min_size=pool_min_size,
        pool_max_size=pool_max_size,
        trajectory_sink=trajectory_sink,
        skill_store=skill_store,
        outbox_transport=resolved_transport,
        odoo_client=resolved_odoo_client,
        vllm_client=resolved_vllm_client,
        embedding_provider=resolved_embedder,
        internal_rpc_token=resolved_token,
        allow_unauthenticated=resolved_allow_unauth,
        max_undo_window_seconds=resolved_max_undo_window,
        _pool_lock=threading.Lock(),
    )

    @asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
        active_pool = container.get_pool()
        tenant_ids_to_heal: set[str] = set()
        try:
            with active_pool.connection() as conn, conn.cursor() as cur:
                cur.execute("SET LOCAL statement_timeout = '2s';")
                cur.execute("SELECT tenant_id FROM graphlode_ops.list_tenant_directory();")
                for row in cur.fetchall():
                    if row and row[0]:
                        tenant_ids_to_heal.add(str(row[0]))
                conn.rollback()
        except Exception:
            _LOGGER.exception(
                "Startup tenant directory enumeration failed; falling back to disk scan"
            )

        skills_root = resolved_dir / ".graphlode" / "skills"
        if skills_root.exists():
            for child in sorted(skills_root.iterdir()):
                if not child.is_dir():
                    continue
                try:
                    tenant_ids_to_heal.add(validate_tenant_slug(child.name))
                except GraphlodeConstraintError:
                    continue

        from graphlode.brain.store import project_brain_skill_md

        for tid in sorted(tenant_ids_to_heal):
            try:
                with active_pool.connection() as conn:
                    skill_store.reconcile_tenant_skills(conn, tid)
                    conn.rollback()
                project_brain_skill_md(active_pool, tid, skill_store=skill_store)
            except Exception:
                _LOGGER.exception("Startup skill reconciliation failed for tenant %s", tid)
                audit_log(_LOGGER, "startup_skill_reconcile_failed", tenant_id=tid)

        try:
            yield
        finally:
            container.close()

    app = FastAPI(
        title="Graphlode Sovereign Company Brain & Savepoint Sandbox RPC",
        version="2.2.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=_lifespan,
    )
    app.add_middleware(_RequestIdMiddleware)

    @app.exception_handler(GraphlodeConstraintError)
    async def _gl_constraint_error_handler(
        _request: Request, exc: GraphlodeConstraintError
    ) -> JSONResponse:
        return constraint_error_json(exc)

    @app.exception_handler(psycopg.Error)
    async def _pg_error_handler(request: Request, exc: psycopg.Error) -> JSONResponse:
        req_id = getattr(request.state, "request_id", uuid4().hex)
        sqlstate = getattr(exc, "sqlstate", None)
        if sqlstate in _TRANSIENT_PG_SQLSTATES:
            _LOGGER.warning("Transient PostgreSQL contention (%s) req_id=%s", sqlstate, req_id)
            return JSONResponse(
                status_code=503,
                content={
                    "detail": "Database busy or lock contention; retry shortly",
                    "sqlstate": sqlstate,
                    "request_id": req_id,
                },
                headers={"Retry-After": "1", "X-Request-ID": req_id},
            )
        _LOGGER.exception("Unhandled PostgreSQL error req_id=%s", req_id)
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error", "request_id": req_id},
            headers={"X-Request-ID": req_id},
        )

    @app.exception_handler(Exception)
    async def _unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
        req_id = getattr(request.state, "request_id", uuid4().hex)
        _LOGGER.exception("Unhandled application error (%s) req_id=%s", type(exc).__name__, req_id)
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error", "request_id": req_id},
            headers={"X-Request-ID": req_id},
        )

    @app.get("/healthz")
    def get_healthz() -> dict[str, str]:
        return {"status": "ok"}

    admin_token_dep = build_internal_token_guard(
        resolved_token,
        allow_unauthenticated=resolved_allow_unauth,
    )

    @app.post(
        "/rpc/v1/admin/tenants/{tenant_id}/offboard",
        dependencies=[Depends(admin_token_dep)],
    )
    async def post_offboard_tenant(tenant_id: str, request: Request) -> JSONResponse:
        if not resolved_control_dsn:
            return JSONResponse(
                status_code=503,
                content={
                    "detail": (
                        "GRAPHLODE_CONTROL_DSN is not configured on this service; "
                        "run graphlode-offboard on worker-vlan."
                    )
                },
            )
        try:
            tid = validate_tenant_slug(tenant_id)
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)
        actor = "admin_rpc"
        raw_body = (await request.body()).strip()
        if raw_body:
            try:
                body_obj = json.loads(raw_body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return JSONResponse(status_code=400, content={"detail": "Invalid JSON body"})
            if not isinstance(body_obj, dict):
                return JSONResponse(status_code=400, content={"detail": "Body must be JSON object"})
            confirm_tid = body_obj.get("confirm_tenant_id")
            if confirm_tid is not None and str(confirm_tid).strip() != tid:
                return JSONResponse(
                    status_code=400,
                    content={"detail": "confirm_tenant_id does not match tenant_id"},
                )
            raw_actor = str(body_obj.get("actor") or "").strip()
            if raw_actor:
                actor = raw_actor
        with (
            psycopg.connect(resolved_control_dsn, autocommit=True) as cconn,
            cconn.cursor() as ccur,
        ):
            ccur.execute("SELECT graphlode.deprovision_tenant_graph(%s);", (tid,))
        purge_tenant_runtime_artifacts(resolved_dir, tid)
        audit_log(_LOGGER, "tenant_offboarded", tenant_id=tid, actor=actor)
        return JSONResponse(status_code=200, content={"tenant_id": tid, "offboarded": True})

    app.include_router(
        create_sandbox_router(
            pool=container.get_pool,
            runtime_dir=resolved_dir,
            trajectory_sink=trajectory_sink,
            skill_store=skill_store,
            default_grace_seconds=resolved_grace,
            outbox_transport=resolved_transport,
            internal_rpc_token=resolved_token,
            allow_unauthenticated=resolved_allow_unauth,
            max_undo_window_seconds=resolved_max_undo_window,
        )
    )
    app.include_router(
        create_ingest_router(
            pool=container.get_pool,
            control_dsn=resolved_control_dsn,
            runtime_dir=resolved_dir,
            odoo_client=resolved_odoo_client,
            embedding_provider=resolved_embedder,
            internal_rpc_token=resolved_token,
            allow_unauthenticated=resolved_allow_unauth,
        )
    )
    app.include_router(
        create_runtime_router(
            pool=container.get_pool,
            runtime_dir=resolved_dir,
            trajectory_sink=trajectory_sink,
            skill_store=skill_store,
            default_grace_seconds=resolved_grace,
            embedding_provider=resolved_embedder,
            vllm_client=resolved_vllm_client,
            internal_rpc_token=resolved_token,
            allow_unauthenticated=resolved_allow_unauth,
            max_undo_window_seconds=resolved_max_undo_window,
        )
    )
    app.include_router(
        create_context_router(
            pool=container.get_pool,
            internal_rpc_token=resolved_token,
            allow_unauthenticated=resolved_allow_unauth,
        )
    )
    app.include_router(
        create_brain_router(
            pool=container.get_pool,
            internal_rpc_token=resolved_token,
            ingest_sidecar_token=resolved_ingest_sidecar_token,
            allow_internal_ingest_fallback=allow_internal_ingest_fallback,
            require_scrub_attestation=resolved_require_scrub,
            allow_unauthenticated=resolved_allow_unauth,
            trajectory_sink=trajectory_sink,
            vllm_client=resolved_vllm_client,
        )
    )
    app.include_router(
        create_workbench_router(
            pool=container.get_pool,
            runtime_dir=resolved_dir,
            trajectory_sink=trajectory_sink,
            skill_store=skill_store,
            default_grace_seconds=resolved_grace,
            outbox_transport=resolved_transport,
            embedding_provider=resolved_embedder,
            vllm_client=resolved_vllm_client,
            internal_rpc_token=resolved_token,
            allow_unauthenticated=resolved_allow_unauth,
            trust_forwarded_proto=trust_forwarded_proto,
            session_max_age_seconds=session_max_age_seconds,
            max_undo_window_seconds=resolved_max_undo_window,
        )
    )
    return app


class _UnixHTTPConnection(http.client.HTTPConnection):
    """Minimal stdlib HTTP/1.1 connection over an AF_UNIX domain socket."""

    def __init__(self, uds_path: str, timeout: float = 3.0) -> None:
        super().__init__("localhost", timeout=timeout)
        self._uds_path = uds_path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._uds_path)
        self.sock = sock


def check_sandbox_health(
    *,
    uds_path: str | None = None,
    url: str | None = None,
    internal_rpc_token: str | None = None,
    timeout_sec: float = 3.0,
) -> bool:
    """Stdlib zero-dependency health probe supporting both AF_UNIX UDS and TCP HTTP URLs."""
    token = (
        internal_rpc_token
        if internal_rpc_token is not None
        else read_env_or_file("GRAPHLODE_INTERNAL_RPC_TOKEN", "")
    )
    headers: dict[str, str] = {"Accept": "application/json"}
    if token:
        headers["X-Graphlode-Internal-Token"] = token

    try:
        if uds_path:
            conn = _UnixHTTPConnection(uds_path=uds_path, timeout=timeout_sec)
            try:
                conn.request("GET", "/rpc/v1/sandbox/health", headers=headers)
                resp = conn.getresponse()
                raw_body = resp.read().decode("utf-8")
                status_code = resp.status
            finally:
                conn.close()
        else:
            target_url = url or "http://127.0.0.1:8000/rpc/v1/sandbox/health"
            req = urllib.request.Request(target_url, headers=headers, method="GET")
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=timeout_sec) as http_resp:
                status_code = int(http_resp.status)
                raw_body = http_resp.read().decode("utf-8")

        if status_code != 200:
            return False
        parsed: Any = json.loads(raw_body)
        return isinstance(parsed, dict) and parsed.get("db_reachable") is True
    except Exception:
        return False


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for Uvicorn UDS/TCP serving and container healthcheck probes."""
    parser = argparse.ArgumentParser(prog="python -m graphlode.sandbox.api")
    parser.add_argument("--uds", type=str, default=None, help="Unix domain socket path")
    parser.add_argument("--host", type=str, default=None, help="Bind host for TCP HTTP")
    parser.add_argument("--port", type=int, default=None, help="Bind port for TCP HTTP")
    parser.add_argument(
        "--check-health",
        action="store_true",
        help="Probe /rpc/v1/sandbox/health via --uds or --url and exit 0 if healthy",
    )
    parser.add_argument(
        "--url",
        type=str,
        default=None,
        help="HTTP healthcheck URL when --check-health is used over TCP",
    )
    args = parser.parse_args(argv)

    if args.check_health:
        healthy = check_sandbox_health(uds_path=args.uds, url=args.url)
        return 0 if healthy else 1

    uds_target = args.uds or os.environ.get("GRAPHLODE_SANDBOX_UDS", "").strip() or None
    is_uds_mode = bool(uds_target and args.host is None and args.port is None)
    allow_unauth_env = os.environ.get("GRAPHLODE_ALLOW_INSECURE_UDS_DEV", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }
    if allow_unauth_env and not is_uds_mode:
        raise ValueError(
            "GRAPHLODE_ALLOW_INSECURE_UDS_DEV=1 is strictly forbidden in TCP --host/--port mode"
        )

    configure_json_logging()
    env_app_dsn = resolve_role_dsn(
        "GRAPHLODE_APP_DSN",
        role_user="graphlode_app",
        password_env="GRAPHLODE_APP_PASSWORD",
    )
    if env_app_dsn:
        _validate_cli_dsn(env_app_dsn, "GRAPHLODE_APP_DSN")
    env_ctrl_dsn = resolve_role_dsn(
        "GRAPHLODE_CONTROL_DSN",
        role_user="graphlode_control",
        password_env="GRAPHLODE_CONTROL_PASSWORD",
    )
    if env_ctrl_dsn:
        _validate_cli_dsn(env_ctrl_dsn, "GRAPHLODE_CONTROL_DSN")

    cli_token = read_env_or_file("GRAPHLODE_INTERNAL_RPC_TOKEN", "")
    if not (is_uds_mode and allow_unauth_env) and len(cli_token.encode("utf-8")) < 32:
        raise ValueError(
            "GRAPHLODE_INTERNAL_RPC_TOKEN must be at least 32 UTF-8 bytes for CLI startup"
        )
    cli_sidecar_token = read_env_or_file("GRAPHLODE_INGEST_SIDECAR_TOKEN", "")
    if cli_sidecar_token:
        validate_secret_value(cli_sidecar_token, env_name="GRAPHLODE_INGEST_SIDECAR_TOKEN")
        if len(cli_sidecar_token.encode("utf-8")) < 32:
            raise ValueError(
                "GRAPHLODE_INGEST_SIDECAR_TOKEN must be at least 32 UTF-8 bytes for CLI startup"
            )
        if cli_token and hmac.compare_digest(
            cli_sidecar_token.encode("utf-8"), cli_token.encode("utf-8")
        ):
            raise ValueError(
                "GRAPHLODE_INGEST_SIDECAR_TOKEN must not equal GRAPHLODE_INTERNAL_RPC_TOKEN"
            )

    app = create_sandbox_app(
        allow_unauthenticated_uds_dev=allow_unauth_env if is_uds_mode else False
    )
    if is_uds_mode and uds_target is not None:
        uds_file = Path(uds_target)
        uds_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        uds_file.unlink(missing_ok=True)
        uvicorn.run(app, uds=str(uds_file), log_level="info")
        return 0

    host = args.host or os.environ.get("GRAPHLODE_SANDBOX_HOST", "0.0.0.0")
    port = args.port or int(os.environ.get("GRAPHLODE_SANDBOX_PORT", "8000"))
    uvicorn.run(app, host=host, port=port, log_level="info")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
