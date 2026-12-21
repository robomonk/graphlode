"""Composable FastAPI `/rpc/v1/brain/*` Firewall & Sidecar Ingestion RPC router."""

from __future__ import annotations

import hmac
import json
from collections.abc import Callable, Sequence
from typing import Annotated, Any

import psycopg
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from graphlode.brain.miner import mine_and_backtest_company_brain
from graphlode.brain.models import (
    MAX_BRAIN_INGEST_BYTES,
    MAX_BRAIN_RPC_BYTES,
    BrainAccessCheckRequest,
    BrainGatewayCheckRequest,
    BrainHumanCorrectionRequest,
    BrainMineRpcRequest,
    BrainRecommendRequest,
    BrainRetrieveRequest,
    BrainRouteRequest,
    BrainSkillUpsertResponse,
    BrainVerifyRequest,
    CanonicalBrainIngestionBundle,
    SkillUpsertRequest,
)
from graphlode.brain.runtime import (
    build_verify_trace_tags,
    check_hard_gateway,
    recommend_brain_action,
    record_brain_trajectory,
    record_human_correction,
    route_from_process_map,
)
from graphlode.brain.savepoint import (
    verify_data_access_savepoint,
    verify_payload_savepoint,
)
from graphlode.brain.store import (
    retrieve_evidence_docs,
    upsert_brain_bundle,
    upsert_domain_skill_draft,
)
from graphlode.db.errors import GraphlodeConstraintError
from graphlode.db.tx import validate_access_scopes
from graphlode.runtime.vllm_client import VllmInferenceClient
from graphlode.sandbox.api import build_internal_token_guard, constraint_error_json
from graphlode.sandbox.engine import ConnectionCheckoutPool
from graphlode.sandbox.trajectory import TrajectorySink

PoolProvider = ConnectionCheckoutPool | Callable[[], ConnectionCheckoutPool]


def _validation_error_response(exc: ValidationError) -> JSONResponse:
    """Serialize Pydantic v2 validation errors safely even when ctx holds a ValueError."""
    return JSONResponse(
        status_code=400, content={"detail": json.loads(exc.json(include_url=False))}
    )


def _resolve_pool(pool: PoolProvider) -> ConnectionCheckoutPool:
    return pool() if callable(pool) else pool


async def _read_bounded_json_object(
    request: Request,
    *,
    max_bytes: int,
) -> tuple[dict[str, Any] | None, JSONResponse | None]:
    """Stream request body enforcing a strict byte ceiling before JSON decode."""
    content_len = request.headers.get("content-length")
    if content_len is not None:
        try:
            parsed_len = int(content_len)
        except ValueError:
            return None, JSONResponse(
                status_code=400, content={"detail": "Invalid Content-Length header"}
            )
        if parsed_len < 0:
            return None, JSONResponse(
                status_code=400, content={"detail": "Negative Content-Length header"}
            )
        if parsed_len > max_bytes:
            return None, JSONResponse(
                status_code=413,
                content={"detail": f"Payload exceeds {max_bytes} byte request ceiling"},
            )

    buf = bytearray()
    async for chunk in request.stream():
        if not chunk:
            continue
        if len(buf) + len(chunk) > max_bytes:
            return None, JSONResponse(
                status_code=413,
                content={"detail": f"Payload exceeds {max_bytes} byte request ceiling"},
            )
        buf.extend(chunk)

    try:
        decoded: Any = json.loads(
            bytes(buf).decode("utf-8"),
            parse_constant=lambda tok: (_ for _ in ()).throw(
                ValueError(f"Non-finite JSON constant {tok!r} rejected")
            ),
        )
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None, JSONResponse(status_code=400, content={"detail": "Invalid UTF-8 JSON body"})

    if not isinstance(decoded, dict):
        return None, JSONResponse(
            status_code=400, content={"detail": "Request body must be a JSON object"}
        )
    return decoded, None


def build_ingest_sidecar_token_guard(
    ingest_sidecar_token: str | None,
    *,
    fallback_internal_token: str | None = None,
    allow_unauthenticated: bool = False,
) -> Callable[..., None]:
    """Fail-closed constant-time guard for `/rpc/v1/brain/ingest` (ESC-11 token isolation).

    When `ingest_sidecar_token` is configured, ONLY `X-Graphlode-Ingest-Token` matching that
    dedicated token is accepted (`X-Graphlode-Internal-Token` is rejected). Fallback to
    `fallback_internal_token` is passed ONLY in `archive-pov` profile.
    """
    sidecar = ingest_sidecar_token.strip() if ingest_sidecar_token else ""
    fallback = fallback_internal_token.strip() if fallback_internal_token else ""

    def _verify_ingest_token(
        x_graphlode_ingest_token: Annotated[str | None, Header()] = None,
        x_graphlode_internal_token: Annotated[str | None, Header()] = None,
    ) -> None:
        if sidecar:
            supplied = x_graphlode_ingest_token or ""
            if not hmac.compare_digest(supplied.encode("utf-8"), sidecar.encode("utf-8")):
                raise HTTPException(
                    status_code=401,
                    detail="Missing or invalid X-Graphlode-Ingest-Token header",
                )
            return

        if fallback:
            supplied = (
                x_graphlode_ingest_token
                if x_graphlode_ingest_token is not None
                else (x_graphlode_internal_token or "")
            )
            if not hmac.compare_digest(supplied.encode("utf-8"), fallback.encode("utf-8")):
                raise HTTPException(
                    status_code=401,
                    detail="Missing or invalid X-Graphlode-Ingest-Token header",
                )
            return

        if allow_unauthenticated:
            return
        raise HTTPException(
            status_code=401,
            detail="GRAPHLODE_INGEST_SIDECAR_TOKEN is not configured for brain ingestion",
        )

    return _verify_ingest_token


def create_brain_router(
    *,
    pool: PoolProvider,
    internal_rpc_token: str | None = None,
    ingest_sidecar_token: str | None = None,
    allow_internal_ingest_fallback: bool = False,
    require_scrub_attestation: bool = False,
    allowed_ingest_scopes: Sequence[str] = ("org:default",),
    allowed_rpc_scopes: Sequence[str] = ("org:default",),
    allow_unauthenticated: bool = False,
    trajectory_sink: TrajectorySink | None = None,
    vllm_client: VllmInferenceClient | None = None,
) -> APIRouter:
    """Create FastAPI router exposing `/rpc/v1/brain/{ingest,mine_and_backtest,verify,...}`."""
    router = APIRouter(prefix="/rpc/v1/brain", tags=["brain"])
    norm_sidecar = ingest_sidecar_token.strip() if ingest_sidecar_token else None
    server_ingest_scopes = validate_access_scopes(allowed_ingest_scopes)
    server_rpc_scopes = validate_access_scopes(allowed_rpc_scopes)

    internal_token_dep = build_internal_token_guard(
        internal_rpc_token,
        allow_unauthenticated=allow_unauthenticated,
    )
    ingest_token_dep = build_ingest_sidecar_token_guard(
        norm_sidecar,
        fallback_internal_token=internal_rpc_token if allow_internal_ingest_fallback else None,
        allow_unauthenticated=allow_unauthenticated,
    )

    @router.post("/ingest", dependencies=[Depends(ingest_token_dep)])
    async def post_brain_ingest(request: Request) -> JSONResponse:
        decoded, err_resp = await _read_bounded_json_object(
            request, max_bytes=MAX_BRAIN_INGEST_BYTES
        )
        if err_resp is not None:
            return err_resp
        assert decoded is not None

        try:
            bundle = CanonicalBrainIngestionBundle.model_validate(decoded)
        except ValidationError as exc:
            return _validation_error_response(exc)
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

        actor = "ingest:sidecar" if norm_sidecar else "ingest:brain_api"
        try:
            resp = await run_in_threadpool(
                upsert_brain_bundle,
                _resolve_pool(pool),
                bundle,
                actor=actor,
                access_scopes=server_ingest_scopes,
            )
        except PermissionError as exc:
            return JSONResponse(status_code=403, content={"detail": str(exc)})
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)
        except psycopg.errors.ForeignKeyViolation as exc:
            constraint = getattr(getattr(exc, "diag", None), "constraint_name", "") or ""
            if constraint.endswith("_tenant_id_fkey"):
                return JSONResponse(
                    status_code=404,
                    content={"detail": f"Unknown tenant_id {bundle.tenant_id!r}"},
                )
            return JSONResponse(
                status_code=400,
                content={"detail": "Foreign key reference error in ingestion bundle"},
            )
        except psycopg.errors.UniqueViolation:
            return JSONResponse(
                status_code=409,
                content={"detail": "Natural-key conflict in ingestion bundle"},
            )
        except (psycopg.errors.CheckViolation, ValueError) as exc:
            return JSONResponse(status_code=400, content={"detail": str(exc)})

        return JSONResponse(status_code=200, content=resp.model_dump(mode="json"))

    @router.post("/verify", dependencies=[Depends(internal_token_dep)])
    async def post_brain_verify(request: Request) -> JSONResponse:
        decoded, err_resp = await _read_bounded_json_object(request, max_bytes=MAX_BRAIN_RPC_BYTES)
        if err_resp is not None:
            return err_resp
        assert decoded is not None
        try:
            req = BrainVerifyRequest.model_validate(decoded)
            resp = await run_in_threadpool(
                verify_payload_savepoint,
                _resolve_pool(pool),
                req,
                access_scopes=server_rpc_scopes,
            )
            tags = build_verify_trace_tags(req, resp)
            resp = resp.model_copy(update={"trace_tags": tags})
            if trajectory_sink is not None and (req.record_trace or req.episode_id is not None):
                ep_id = req.episode_id or f"verify_{req.tenant_id}_{req.attempt_index}"
                await run_in_threadpool(
                    record_brain_trajectory,
                    trajectory_sink,
                    tenant_id=req.tenant_id,
                    episode_id=ep_id,
                    attempt_index=req.attempt_index,
                    passed=resp.allowed,
                    action_payload=req.payload,
                    trace_tags=tags,
                    latency_ms=resp.latency_ms,
                    remediation_hint=(
                        "; ".join(f"{v.violation_code} ({v.rule_tag})" for v in resp.violations)
                        if resp.violations
                        else None
                    ),
                )
        except ValidationError as exc:
            return _validation_error_response(exc)
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)
        except ValueError as exc:
            return JSONResponse(status_code=400, content={"detail": str(exc)})
        return JSONResponse(status_code=200, content=resp.model_dump(mode="json"))

    @router.post("/mine_and_backtest", dependencies=[Depends(internal_token_dep)])
    async def post_brain_mine_and_backtest(request: Request) -> JSONResponse:
        decoded, err_resp = await _read_bounded_json_object(request, max_bytes=MAX_BRAIN_RPC_BYTES)
        if err_resp is not None:
            return err_resp
        assert decoded is not None
        try:
            req = BrainMineRpcRequest.model_validate(decoded)
            resp = await run_in_threadpool(
                mine_and_backtest_company_brain,
                _resolve_pool(pool),
                req.tenant_id,
                actor="rpc:brain_miner",
                access_scopes=server_rpc_scopes,
                run_backtest=bool(req.run_backtest),
            )
        except ValidationError as exc:
            return _validation_error_response(exc)
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)
        except ValueError as exc:
            return JSONResponse(status_code=400, content={"detail": str(exc)})
        return JSONResponse(status_code=200, content=resp.model_dump(mode="json"))

    @router.post("/route", dependencies=[Depends(internal_token_dep)])
    async def post_brain_route(request: Request) -> JSONResponse:
        decoded, err_resp = await _read_bounded_json_object(request, max_bytes=MAX_BRAIN_RPC_BYTES)
        if err_resp is not None:
            return err_resp
        assert decoded is not None
        try:
            req = BrainRouteRequest.model_validate(decoded)
            resp = await run_in_threadpool(
                route_from_process_map,
                _resolve_pool(pool),
                req,
                access_scopes=server_rpc_scopes,
            )
        except ValidationError as exc:
            return _validation_error_response(exc)
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)
        except ValueError as exc:
            return JSONResponse(status_code=400, content={"detail": str(exc)})
        return JSONResponse(status_code=200, content=resp.model_dump(mode="json"))

    @router.post("/recommend", dependencies=[Depends(internal_token_dep)])
    async def post_brain_recommend(request: Request) -> JSONResponse:
        decoded, err_resp = await _read_bounded_json_object(request, max_bytes=MAX_BRAIN_RPC_BYTES)
        if err_resp is not None:
            return err_resp
        assert decoded is not None
        try:
            req = BrainRecommendRequest.model_validate(decoded)
            resp = await run_in_threadpool(
                recommend_brain_action,
                _resolve_pool(pool),
                req,
                access_scopes=server_rpc_scopes,
                vllm_client=vllm_client,
                trajectory_sink=trajectory_sink,
            )
        except ValidationError as exc:
            return _validation_error_response(exc)
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)
        except ValueError as exc:
            return JSONResponse(status_code=400, content={"detail": str(exc)})
        return JSONResponse(status_code=200, content=resp.model_dump(mode="json"))

    @router.post("/gateway_check", dependencies=[Depends(internal_token_dep)])
    async def post_brain_gateway_check(request: Request) -> JSONResponse:
        decoded, err_resp = await _read_bounded_json_object(request, max_bytes=MAX_BRAIN_RPC_BYTES)
        if err_resp is not None:
            return err_resp
        assert decoded is not None
        try:
            req = BrainGatewayCheckRequest.model_validate(decoded)
            resp = await run_in_threadpool(
                check_hard_gateway,
                _resolve_pool(pool),
                req,
                access_scopes=server_rpc_scopes,
            )
        except ValidationError as exc:
            return _validation_error_response(exc)
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)
        except ValueError as exc:
            return JSONResponse(status_code=400, content={"detail": str(exc)})
        return JSONResponse(status_code=200, content=resp.model_dump(mode="json"))

    @router.post("/skills/upsert", dependencies=[Depends(internal_token_dep)])
    async def post_brain_skills_upsert(request: Request) -> JSONResponse:
        decoded, err_resp = await _read_bounded_json_object(request, max_bytes=MAX_BRAIN_RPC_BYTES)
        if err_resp is not None:
            return err_resp
        assert decoded is not None
        try:
            req = SkillUpsertRequest.model_validate(decoded)
            if req.tenant_id is None:
                return JSONResponse(
                    status_code=400,
                    content={"detail": "tenant_id is required on /rpc/v1/brain/skills/upsert"},
                )
            skill_rec = await run_in_threadpool(
                upsert_domain_skill_draft,
                _resolve_pool(pool),
                tenant_id=req.tenant_id,
                skill=req.skill,
                actor=req.actor,
                policy_fingerprint_sha256=req.policy_fingerprint_sha256,
                note=req.note,
                access_scopes=server_rpc_scopes,
            )
            resp = BrainSkillUpsertResponse(skill=skill_rec)
        except ValidationError as exc:
            return _validation_error_response(exc)
        except PermissionError as exc:
            return JSONResponse(status_code=403, content={"detail": str(exc)})
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)
        except psycopg.errors.ForeignKeyViolation as exc:
            constraint = getattr(getattr(exc, "diag", None), "constraint_name", "") or ""
            if constraint.endswith("_tenant_id_fkey"):
                return JSONResponse(
                    status_code=404,
                    content={"detail": "Unknown tenant_id"},
                )
            return JSONResponse(
                status_code=400,
                content={"detail": "Foreign key reference error in skill upsert"},
            )
        except psycopg.errors.CheckViolation:
            return JSONResponse(
                status_code=422,
                content={"detail": "Domain skill violated database check constraint"},
            )
        except ValueError as exc:
            return JSONResponse(status_code=400, content={"detail": str(exc)})
        return JSONResponse(status_code=200, content=resp.model_dump(mode="json"))

    @router.post("/corrections", dependencies=[Depends(internal_token_dep)])
    async def post_brain_corrections(request: Request) -> JSONResponse:
        decoded, err_resp = await _read_bounded_json_object(request, max_bytes=MAX_BRAIN_RPC_BYTES)
        if err_resp is not None:
            return err_resp
        assert decoded is not None
        if trajectory_sink is None:
            return JSONResponse(
                status_code=503,
                content={"detail": "TrajectorySink is not configured for human corrections"},
            )
        try:
            req = BrainHumanCorrectionRequest.model_validate(decoded)
            resp = await run_in_threadpool(
                record_human_correction,
                _resolve_pool(pool),
                req,
                actor="rpc:brain_correction",
                trajectory_sink=trajectory_sink,
                access_scopes=server_rpc_scopes,
            )
        except ValidationError as exc:
            return _validation_error_response(exc)
        except PermissionError as exc:
            return JSONResponse(status_code=403, content={"detail": str(exc)})
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)
        except psycopg.errors.ForeignKeyViolation as exc:
            constraint = getattr(getattr(exc, "diag", None), "constraint_name", "") or ""
            if not constraint or constraint.endswith("_tenant_id_fkey"):
                return JSONResponse(
                    status_code=404,
                    content={"detail": "Unknown tenant_id"},
                )
            return JSONResponse(
                status_code=400,
                content={"detail": "Foreign key reference error in human correction"},
            )
        except ValueError as exc:
            return JSONResponse(status_code=400, content={"detail": str(exc)})
        return JSONResponse(status_code=200, content=resp.model_dump(mode="json"))

    @router.post("/access_check", dependencies=[Depends(internal_token_dep)])
    async def post_brain_access_check(request: Request) -> JSONResponse:
        decoded, err_resp = await _read_bounded_json_object(request, max_bytes=MAX_BRAIN_RPC_BYTES)
        if err_resp is not None:
            return err_resp
        assert decoded is not None
        try:
            req = BrainAccessCheckRequest.model_validate(decoded)
            resp = await run_in_threadpool(
                verify_data_access_savepoint,
                _resolve_pool(pool),
                req,
                access_scopes=server_rpc_scopes,
            )
        except ValidationError as exc:
            return _validation_error_response(exc)
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)
        except ValueError as exc:
            return JSONResponse(status_code=400, content={"detail": str(exc)})
        return JSONResponse(status_code=200, content=resp.model_dump(mode="json"))

    @router.post("/retrieve", dependencies=[Depends(internal_token_dep)])
    async def post_brain_retrieve(request: Request) -> JSONResponse:
        decoded, err_resp = await _read_bounded_json_object(request, max_bytes=MAX_BRAIN_RPC_BYTES)
        if err_resp is not None:
            return err_resp
        assert decoded is not None
        try:
            req = BrainRetrieveRequest.model_validate(decoded)
            resp = await run_in_threadpool(
                retrieve_evidence_docs,
                _resolve_pool(pool),
                req,
                access_scopes=server_rpc_scopes,
            )
        except ValidationError as exc:
            return _validation_error_response(exc)
        except GraphlodeConstraintError as exc:
            return constraint_error_json(exc)
        except ValueError as exc:
            return JSONResponse(status_code=400, content={"detail": str(exc)})
        return JSONResponse(status_code=200, content=resp.model_dump(mode="json"))

    return router
