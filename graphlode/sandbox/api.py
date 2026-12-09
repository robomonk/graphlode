"""Composable FastAPI /rpc/v1/sandbox/* router, lifespan manager, and UDS/HTTP health CLI."""

from __future__ import annotations

import argparse
import hmac
import http.client
import json
import os
import socket
import threading
import time
import urllib.request
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

import psycopg
import uvicorn
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from graphlode.db.errors import GraphlodeConstraintError, map_psycopg_error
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
    LocalSpoolTransport,
    OutboxTransport,
    OutboxWorker,
    validate_tenant_slug,
)
from graphlode.sandbox.probe import BehavioralProbeRunner
from graphlode.sandbox.skill_store import SkillProjectionStore
from graphlode.sandbox.trajectory import TrajectorySink
from graphlode.sandbox.undo import RuleUndoOrchestrator

_CHAIN_CACHE_TTL_SEC = 60.0


class _ChainIntegrityMemo:
    """Thread-safe 60-second memoizer keyed by (tenant_id, tail_seq, tail_hash)."""

    def __init__(self, ttl_sec: float = _CHAIN_CACHE_TTL_SEC) -> None:
        self._ttl_sec = ttl_sec
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[int, str, bool, int, float]] = {}

    def get(
        self,
        tenant_id: str,
        tail_seq: int,
        tail_hash: str,
    ) -> tuple[bool, int] | None:
        now = time.monotonic()
        with self._lock:
            entry = self._entries.get(tenant_id)
            if entry is None:
                return None
            cached_seq, cached_hash, is_valid, checked_rows, expires_at = entry
            if cached_seq == tail_seq and cached_hash == tail_hash and now < expires_at:
                return is_valid, checked_rows
            return None

    def put(
        self,
        tenant_id: str,
        tail_seq: int,
        tail_hash: str,
        *,
        is_valid: bool,
        checked_rows: int,
    ) -> None:
        expires_at = time.monotonic() + self._ttl_sec
        with self._lock:
            self._entries[tenant_id] = (
                tail_seq,
                tail_hash,
                is_valid,
                checked_rows,
                expires_at,
            )


def constraint_error_json(exc: GraphlodeConstraintError) -> JSONResponse:
    """Serialize a typed GL001-GL009 exception into a standard HTTP 400 JSONResponse."""
    return JSONResponse(
        status_code=400,
        content={
            "detail": exc.detail.model_dump(mode="json"),
            "explanation": exc.explain(),
        },
    )


_constraint_error_json = constraint_error_json


def build_internal_token_guard(expected_token: str | None) -> Callable[..., None]:
    """Build a constant-time X-Graphlode-Internal-Token FastAPI dependency."""
    normalized = expected_token.strip() if expected_token else ""

    def _verify_internal_token(
        x_graphlode_internal_token: Annotated[str | None, Header()] = None,
    ) -> None:
        if not normalized:
            return
        supplied = x_graphlode_internal_token or ""
        if not hmac.compare_digest(supplied.encode("utf-8"), normalized.encode("utf-8")):
            raise HTTPException(
                status_code=401,
                detail="Missing or invalid X-Graphlode-Internal-Token header",
            )

    return _verify_internal_token


_build_token_guard = build_internal_token_guard


def _query_health(
    pool: ConnectionCheckoutPool,
    memo: _ChainIntegrityMemo,
    *,
    tenant_id: str | None,
    verify_chain: bool,
    force_verify_chain: bool,
) -> SandboxHealthResponse:
    if tenant_id is None:
        with pool.connection() as conn:
            with conn.cursor() as cur:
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
                if verify_chain:
                    cur.execute(
                        """
                        SELECT tenant_seq, row_hash
                          FROM graphlode.conservation_ledger
                         WHERE tenant_id = %s
                         ORDER BY tenant_seq DESC
                         LIMIT 1;
                        """,
                        (tid,),
                    )
                    tail = cur.fetchone()
                    tail_seq = int(tail[0]) if tail is not None else 0
                    tail_hash = str(tail[1]).strip() if tail is not None else ""

                    cached = (
                        None
                        if force_verify_chain
                        else memo.get(tid, tail_seq=tail_seq, tail_hash=tail_hash)
                    )
                    if cached is not None:
                        chain_valid, chain_rows = cached
                    else:
                        cur.execute(
                            "SELECT * FROM graphlode.verify_chain_integrity(%s);",
                            (tid,),
                        )
                        v_row = cur.fetchone()
                        assert v_row is not None
                        chain_valid = bool(v_row[0])
                        chain_rows = int(v_row[1])
                        memo.put(
                            tid,
                            tail_seq=tail_seq,
                            tail_hash=tail_hash,
                            is_valid=chain_valid,
                            checked_rows=chain_rows,
                        )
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
) -> APIRouter:
    """Build composable /rpc/v1/sandbox/* FastAPI router for standalone or Module 05 mounting."""
    token_dep = _build_token_guard(internal_rpc_token)
    router = APIRouter(prefix="/rpc/v1/sandbox", dependencies=[Depends(token_dep)])

    resolved_sink = trajectory_sink or TrajectorySink(runtime_dir=runtime_dir)
    resolved_skills = skill_store or SkillProjectionStore(runtime_dir=runtime_dir)
    transport = outbox_transport or LocalSpoolTransport(runtime_dir=runtime_dir)
    chain_memo = _ChainIntegrityMemo()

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
                )
                prb = BehavioralProbeRunner(pool=p_inst)
                orc = RuleUndoOrchestrator(
                    pool=p_inst,
                    probe_runner=prb,
                    skill_store=resolved_skills,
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
            return _constraint_error_json(exc)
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
            return _constraint_error_json(exc)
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
            return _constraint_error_json(exc)

    @router.post("/outbox/drain", response_model=OutboxDrainResponse)
    def post_outbox_drain(
        request: OutboxDrainRequest,
    ) -> OutboxDrainResponse | JSONResponse:
        try:
            worker = OutboxWorker(app_dsn=_get_pool().dsn, transport=transport)
            return worker.drain_tenant_batch(request.tenant_id, limit=request.limit)
        except GraphlodeConstraintError as exc:
            return _constraint_error_json(exc)

    @router.get("/health", response_model=SandboxHealthResponse)
    def get_health(
        tenant_id: Annotated[str | None, Query()] = None,
        verify_chain: Annotated[bool, Query()] = True,
        force_verify_chain: Annotated[bool, Query()] = False,
    ) -> SandboxHealthResponse | JSONResponse:
        try:
            return _query_health(
                _get_pool(),
                chain_memo,
                tenant_id=tenant_id,
                verify_chain=verify_chain,
                force_verify_chain=force_verify_chain,
            )
        except GraphlodeConstraintError as exc:
            return _constraint_error_json(exc)

    return router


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
) -> FastAPI:
    """Create standalone FastAPI application with LifoQueue pool lifespan and skill heal."""
    from graphlode.adapters.api import create_ingest_router
    from graphlode.adapters.odoo_rpc import (
        ExternalOdooRpcTransport,
        OdooRpcClient,
        OdooRpcConfig,
    )
    from graphlode.runtime.api import create_runtime_router
    from graphlode.runtime.vllm_client import (
        VllmConfig,
        VllmEmbeddingProvider,
        VllmInferenceClient,
    )
    from graphlode.workbench.api import create_workbench_router

    resolved_dsn = (app_dsn or os.environ.get("GRAPHLODE_APP_DSN", "")).strip()
    if not resolved_dsn:
        raise ValueError("GRAPHLODE_APP_DSN is required to initialize sandbox app")

    resolved_control_dsn = (
        control_dsn
        if control_dsn is not None
        else (os.environ.get("GRAPHLODE_CONTROL_DSN", "").strip() or None)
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
        internal_rpc_token
        if internal_rpc_token is not None
        else os.environ.get("GRAPHLODE_INTERNAL_RPC_TOKEN", "").strip() or None
    )

    resolved_odoo_client: OdooRpcClient | None = odoo_client
    if resolved_odoo_client is None:
        env_odoo_url = os.environ.get("GRAPHLODE_ODOO_BASE_URL", "").strip()
        if env_odoo_url:
            raw_origins = os.environ.get("GRAPHLODE_ODOO_ALLOWED_ORIGINS", "")
            origins = frozenset(
                part.strip() for part in raw_origins.split(",") if part.strip()
            )
            proto_raw = os.environ.get("GRAPHLODE_ODOO_PROTOCOL", "json2").strip().lower()
            proto = "jsonrpc" if proto_raw == "jsonrpc" else "json2"
            uid_raw = os.environ.get("GRAPHLODE_ODOO_UID", "").strip()
            ca_raw = os.environ.get("GRAPHLODE_ODOO_CA_BUNDLE", "").strip()
            resolved_odoo_client = OdooRpcClient(
                OdooRpcConfig(
                    base_url=env_odoo_url,
                    allowed_origins=origins,
                    api_key=os.environ.get("GRAPHLODE_ODOO_API_KEY", ""),
                    protocol=proto,  # type: ignore[arg-type]
                    db_name=os.environ.get("GRAPHLODE_ODOO_DB", "").strip() or None,
                    uid=int(uid_raw) if uid_raw else None,
                    ca_bundle_path=Path(ca_raw) if ca_raw else None,
                )
            )

    resolved_transport: OutboxTransport = outbox_transport or (
        ExternalOdooRpcTransport(resolved_odoo_client)
        if resolved_odoo_client is not None
        else LocalSpoolTransport(runtime_dir=resolved_dir)
    )

    pool_holder: dict[str, ConnectionCheckoutPool] = {}
    pool_lock = threading.Lock()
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

    def _ensure_pool() -> ConnectionCheckoutPool:
        with pool_lock:
            existing = pool_holder.get("pool")
            if existing is None:
                existing = ConnectionCheckoutPool(
                    dsn=resolved_dsn,
                    min_size=pool_min_size,
                    max_size=pool_max_size,
                )
                pool_holder["pool"] = existing
            return existing

    @asynccontextmanager
    async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
        active_pool = _ensure_pool()
        skills_root = resolved_dir / ".graphlode" / "skills"
        if skills_root.exists():
            for child in sorted(skills_root.iterdir()):
                if not child.is_dir():
                    continue
                try:
                    tid = validate_tenant_slug(child.name)
                except GraphlodeConstraintError:
                    continue
                with active_pool.connection() as conn:
                    skill_store.reconcile_tenant_skills(conn, tid)
                    conn.rollback()
        try:
            yield
        finally:
            with pool_lock:
                closing = pool_holder.pop("pool", None)
            if closing is not None:
                closing.close()

    app = FastAPI(
        title="Graphlode Savepoint Sandbox & 60s Undo RPC",
        version="0.2.0",
        lifespan=_lifespan,
    )

    @app.get("/healthz")
    def get_healthz() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(
        create_sandbox_router(
            pool=_ensure_pool,
            runtime_dir=resolved_dir,
            trajectory_sink=trajectory_sink,
            skill_store=skill_store,
            default_grace_seconds=resolved_grace,
            outbox_transport=resolved_transport,
            internal_rpc_token=resolved_token,
        )
    )
    app.include_router(
        create_ingest_router(
            pool=_ensure_pool,
            control_dsn=resolved_control_dsn,
            runtime_dir=resolved_dir,
            odoo_client=resolved_odoo_client,
            embedding_provider=resolved_embedder,
            internal_rpc_token=resolved_token,
        )
    )
    app.include_router(
        create_runtime_router(
            pool=_ensure_pool,
            runtime_dir=resolved_dir,
            trajectory_sink=trajectory_sink,
            skill_store=skill_store,
            default_grace_seconds=resolved_grace,
            embedding_provider=resolved_embedder,
            vllm_client=resolved_vllm_client,
            internal_rpc_token=resolved_token,
        )
    )
    app.include_router(
        create_workbench_router(
            pool=_ensure_pool,
            runtime_dir=resolved_dir,
            trajectory_sink=trajectory_sink,
            skill_store=skill_store,
            default_grace_seconds=resolved_grace,
            outbox_transport=resolved_transport,
            embedding_provider=resolved_embedder,
            vllm_client=resolved_vllm_client,
            internal_rpc_token=resolved_token,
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
        else os.environ.get("GRAPHLODE_INTERNAL_RPC_TOKEN", "").strip()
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

    app = create_sandbox_app()
    uds_target = args.uds or os.environ.get("GRAPHLODE_SANDBOX_UDS", "").strip() or None
    if uds_target and args.host is None and args.port is None:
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
