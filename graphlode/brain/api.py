"""Composable FastAPI `/rpc/v1/brain/*` Firewall & Sidecar Ingestion RPC router."""

from __future__ import annotations

import hmac
import json
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from graphlode.brain.models import (
    MAX_BRAIN_INGEST_BYTES,
    BrainAccessCheckRequest,
    BrainRetrieveRequest,
    BrainVerifyRequest,
    CanonicalBrainIngestionBundle,
)
from graphlode.brain.savepoint import (
    verify_data_access_savepoint,
    verify_payload_savepoint,
)
from graphlode.brain.store import retrieve_evidence_docs, upsert_brain_bundle
from graphlode.db.errors import GraphlodeConstraintError
from graphlode.sandbox.api import build_internal_token_guard, constraint_error_json
from graphlode.sandbox.engine import ConnectionCheckoutPool

PoolProvider = ConnectionCheckoutPool | Callable[[], ConnectionCheckoutPool]


def _resolve_pool(pool: PoolProvider) -> ConnectionCheckoutPool:
    return pool() if callable(pool) else pool


def build_ingest_sidecar_token_guard(
    ingest_sidecar_token: str | None,
    *,
    fallback_internal_token: str | None = None,
    allow_unauthenticated: bool = False,
) -> Callable[..., None]:
    """Fail-closed constant-time guard for `/rpc/v1/brain/ingest` (ESC-11 token isolation).

    When `ingest_sidecar_token` is configured, ONLY that dedicated token is accepted on ingest
    (and it is never accepted on Workbench, Sandbox, or Firewall verify routes). When unset,
    falls back to `fallback_internal_token` (or `allow_unauthenticated` in UDS dev mode).
    """
    sidecar = ingest_sidecar_token.strip() if ingest_sidecar_token else ""
    fallback = fallback_internal_token.strip() if fallback_internal_token else ""
    expected = sidecar or fallback

    def _verify_ingest_token(
        x_graphlode_ingest_token: Annotated[str | None, Header()] = None,
        x_graphlode_internal_token: Annotated[str | None, Header()] = None,
    ) -> None:
        if not expected:
            if allow_unauthenticated:
                return
            raise HTTPException(
                status_code=401,
                detail="Missing or invalid X-Graphlode-Ingest-Token header",
            )
        supplied = (
            x_graphlode_ingest_token
            if x_graphlode_ingest_token is not None
            else (x_graphlode_internal_token or "")
        )
        if sidecar and x_graphlode_ingest_token is None and x_graphlode_internal_token is not None:
            # Sidecar token may still be passed via X-Graphlode-Ingest-Token (preferred);
            # reject internal token unless it literally matches sidecar token.
            supplied = x_graphlode_internal_token
        if not hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8")):
            raise HTTPException(
                status_code=401,
                detail="Missing or invalid X-Graphlode-Ingest-Token header",
            )

    return _verify_ingest_token


def create_brain_router(
    *,
    pool: PoolProvider,
    internal_rpc_token: str | None = None,
    ingest_sidecar_token: str | None = None,
    require_scrub_attestation: bool = False,
    allow_unauthenticated: bool = False,
) -> APIRouter:
    """Create FastAPI router exposing `/rpc/v1/brain/{ingest,verify,access_check,retrieve}`."""
    router = APIRouter(prefix="/rpc/v1/brain", tags=["brain"])

    internal_token_dep = build_internal_token_guard(
        internal_rpc_token,
        allow_unauthenticated=allow_unauthenticated,
    )
    ingest_token_dep = build_ingest_sidecar_token_guard(
        ingest_sidecar_token,
        fallback_internal_token=internal_rpc_token,
        allow_unauthenticated=allow_unauthenticated,
    )

    @router.post("/ingest", dependencies=[Depends(ingest_token_dep)])
    async def post_brain_ingest(request: Request) -> JSONResponse:
        content_len = request.headers.get("content-length")
        if content_len is not None:
            try:
                if int(content_len) > MAX_BRAIN_INGEST_BYTES:
                    return JSONResponse(
                        status_code=413,
                        content={
                            "detail": (
                                f"Payload exceeds {MAX_BRAIN_INGEST_BYTES} byte ingestion ceiling"
                            )
                        },
                    )
            except ValueError:
                return JSONResponse(
                    status_code=400,
                    content={"detail": "Invalid Content-Length header"},
                )

        raw_body = await request.body()
        if len(raw_body) > MAX_BRAIN_INGEST_BYTES:
            return JSONResponse(
                status_code=413,
                content={
                    "detail": f"Payload exceeds {MAX_BRAIN_INGEST_BYTES} byte ingestion ceiling"
                },
            )

        try:
            decoded: Any = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return JSONResponse(status_code=400, content={"detail": "Invalid UTF-8 JSON body"})

        if not isinstance(decoded, dict):
            return JSONResponse(
                status_code=400,
                content={"detail": "Ingestion request body must be a JSON object"},
            )

        try:
            bundle = CanonicalBrainIngestionBundle.model_validate(decoded)
        except ValidationError as exc:
            return JSONResponse(
                status_code=400,
                content={"detail": exc.errors(include_url=False)},
            )
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)

        if require_scrub_attestation and bundle.scrub_attestation is None:
            return JSONResponse(
                status_code=400,
                content={
                    "detail": (
                        "scrub_attestation is required for sidecar or archive-pov brain ingestion"
                    )
                },
            )

        actor = "ingest:sidecar" if ingest_sidecar_token else "ingest:brain_api"
        try:
            resp = upsert_brain_bundle(_resolve_pool(pool), bundle, actor=actor)
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)

        return JSONResponse(status_code=200, content=resp.model_dump(mode="json"))

    @router.post("/verify", dependencies=[Depends(internal_token_dep)])
    def post_brain_verify(req: BrainVerifyRequest) -> JSONResponse:
        try:
            resp = verify_payload_savepoint(_resolve_pool(pool), req)
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)
        return JSONResponse(status_code=200, content=resp.model_dump(mode="json"))

    @router.post("/access_check", dependencies=[Depends(internal_token_dep)])
    def post_brain_access_check(req: BrainAccessCheckRequest) -> JSONResponse:
        try:
            resp = verify_data_access_savepoint(_resolve_pool(pool), req)
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)
        return JSONResponse(status_code=200, content=resp.model_dump(mode="json"))

    @router.post("/retrieve", dependencies=[Depends(internal_token_dep)])
    def post_brain_retrieve(req: BrainRetrieveRequest) -> JSONResponse:
        try:
            resp = retrieve_evidence_docs(_resolve_pool(pool), req)
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)
        return JSONResponse(status_code=200, content=resp.model_dump(mode="json"))

    return router
