"""Composable FastAPI /rpc/v1/ingest/* router and staged archive containment guard."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse

from graphlode.adapters.archive_bundle import (
    ArchiveBundleAdapter,
    ArchiveSecurityError,
    validate_staged_archive_path,
)
from graphlode.adapters.embeddings import EmbeddingProvider
from graphlode.adapters.ingestion import (
    AgreementWindowConflictError,
    IngestionCoordinator,
)
from graphlode.adapters.models import (
    ArchiveIngestRequest,
    ArchiveIngestResponse,
    OdooSyncRequest,
    OdooSyncResponse,
    StudioMappingSpec,
    StudioMappingUpsertRequest,
    StudioMappingUpsertResponse,
    SyncCursorsResponse,
)
from graphlode.adapters.odoo_rpc import (
    ExternalOdooAdapter,
    OdooOriginSecurityError,
    OdooPayloadTooLargeError,
    OdooRpcClient,
    OdooRpcError,
)
from graphlode.adapters.studio_mapper import load_tenant_mappings
from graphlode.db.errors import GraphlodeConstraintError
from graphlode.sandbox.api import build_internal_token_guard, constraint_error_json
from graphlode.sandbox.engine import ConnectionCheckoutPool
from graphlode.sandbox.outbox import validate_tenant_slug


def create_ingest_router(
    *,
    pool: ConnectionCheckoutPool | Callable[[], ConnectionCheckoutPool],
    control_dsn: str | None,
    runtime_dir: Path,
    odoo_client: OdooRpcClient | None = None,
    embedding_provider: EmbeddingProvider | None = None,
    internal_rpc_token: str | None = None,
    allow_unauthenticated: bool = False,
) -> APIRouter:
    """Build composable /rpc/v1/ingest/* FastAPI router for standalone or Module 05 mounting."""
    token_dep = build_internal_token_guard(
        internal_rpc_token,
        allow_unauthenticated=allow_unauthenticated,
    )
    router = APIRouter(prefix="/rpc/v1/ingest", dependencies=[Depends(token_dep)])

    staging_root = runtime_dir / ".graphlode" / "runtime" / "staging_archives"
    archive_adapter = ArchiveBundleAdapter()
    odoo_adapter = ExternalOdooAdapter(odoo_client) if odoo_client is not None else None
    coordinator = IngestionCoordinator(
        pool=pool,
        control_dsn=control_dsn,
        embedding_provider=embedding_provider,
    )

    @router.post("/archive", response_model=ArchiveIngestResponse)
    def post_ingest_archive(
        request: ArchiveIngestRequest,
    ) -> ArchiveIngestResponse | JSONResponse:
        try:
            expected_tid = (
                validate_tenant_slug(request.tenant_id) if request.tenant_id is not None else None
            )
            verified_path = validate_staged_archive_path(
                Path(request.archive_relpath),
                staging_root=staging_root,
                tenant_id=expected_tid,
            )
            p_inst = pool() if callable(pool) else pool
            existing_mappings: dict[tuple[str, str], StudioMappingSpec] = {}
            with p_inst.connection() as conn:
                if expected_tid is not None:
                    target_tids = [expected_tid]
                else:
                    with conn.cursor() as cur:
                        cur.execute("SELECT tenant_id FROM graphlode_ops.list_tenant_directory();")
                        target_tids = [str(r[0]) for r in cur.fetchall()]
                    conn.rollback()
                for m_tid in target_tids:
                    t_map = load_tenant_mappings(conn, m_tid)
                    conn.rollback()
                    for src_model, m_spec in t_map.items():
                        existing_mappings[(m_tid, src_model)] = m_spec

            bundle = archive_adapter.load_bundle(
                verified_path,
                staging_root=staging_root,
                expected_tenant_id=expected_tid,
                existing_studio_mappings=existing_mappings,
            )
            if request.sync_engineers and bundle.engineers and not control_dsn:
                return JSONResponse(
                    status_code=503,
                    content={"detail": "GRAPHLODE_CONTROL_DSN is not configured for engineer sync"},
                )
            resp = coordinator.ingest_bundle(
                bundle,
                archive_relpath=request.archive_relpath,
                sync_engineers=request.sync_engineers,
                refresh_hourly_costs=request.refresh_hourly_costs,
            )
            if request.unlink_after_ingest:
                verified_path.unlink(missing_ok=True)
            return resp
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)
        except ArchiveSecurityError as exc:
            return JSONResponse(status_code=400, content={"detail": str(exc)})
        except AgreementWindowConflictError as exc:
            return JSONResponse(status_code=409, content={"detail": str(exc)})

    @router.post("/odoo/sync", response_model=OdooSyncResponse)
    def post_odoo_sync(
        request: OdooSyncRequest,
    ) -> OdooSyncResponse | JSONResponse:
        try:
            _ = validate_tenant_slug(request.tenant_id)
            if odoo_adapter is None:
                return JSONResponse(
                    status_code=503,
                    content={"detail": "External-Odoo RPC client is not configured"},
                )
            if request.sync_engineers and not control_dsn:
                return JSONResponse(
                    status_code=503,
                    content={"detail": "GRAPHLODE_CONTROL_DSN is not configured for engineer sync"},
                )
            return coordinator.sync_from_external_odoo(odoo_adapter, request)
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)
        except OdooOriginSecurityError as exc:
            return JSONResponse(status_code=400, content={"detail": str(exc)})
        except AgreementWindowConflictError as exc:
            return JSONResponse(status_code=409, content={"detail": str(exc)})
        except (OdooPayloadTooLargeError, OdooRpcError) as exc:
            return JSONResponse(status_code=502, content={"detail": str(exc)})

    @router.put("/studio_mapping", response_model=StudioMappingUpsertResponse)
    def put_studio_mapping(
        request: StudioMappingUpsertRequest,
    ) -> StudioMappingUpsertResponse | JSONResponse:
        try:
            return coordinator.upsert_studio_mapping(request)
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)

    @router.get("/cursors", response_model=SyncCursorsResponse)
    def get_cursors(
        tenant_id: Annotated[str, Query()],
        external_system: Annotated[str | None, Query()] = None,
    ) -> SyncCursorsResponse | JSONResponse:
        try:
            return coordinator.get_sync_cursors(
                tenant_id,
                external_system=external_system,
            )
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)

    return router
