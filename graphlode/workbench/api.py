"""Composable FastAPI router (/workbench/* & /rpc/v1/workbench/*), HMAC cookie & CSRF/CSP guards."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, cast
from uuid import UUID

from fastapi import APIRouter, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, TypeAdapter, ValidationError

from graphlode.adapters.embeddings import EmbeddingProvider
from graphlode.adapters.models import StudioMappingSpec
from graphlode.db.errors import GraphlodeConstraintError
from graphlode.runtime.models import RunbookUpsertSpec, TriageQueueStatus
from graphlode.runtime.vllm_client import VllmInferenceClient, VllmOriginSecurityError
from graphlode.sandbox.engine import ConnectionCheckoutPool
from graphlode.sandbox.outbox import OutboxTransport
from graphlode.sandbox.skill_store import SkillProjectionStore
from graphlode.sandbox.trajectory import TrajectorySink
from graphlode.workbench.discovery import ProcessDiscoveryMiner
from graphlode.workbench.models import (
    AgreementSignOffRequest,
    BatchTriageResolveRequest,
    ContractRiderUploadRequest,
    DiagnosticDismissRequest,
    ProcessDiscoveryRequest,
    ScorecardQuery,
    WorkbenchSessionLoginRequest,
    WorkbenchSessionResponse,
    WorkbenchUndoRequest,
)
from graphlode.workbench.scorecard import ScorecardService
from graphlode.workbench.service import WorkbenchService
from graphlode.workbench.templates import (
    render_directory_page,
    render_login_page,
    render_onboarding_page,
    render_scorecard_page,
    render_triage_page,
)

SESSION_COOKIE_NAME = "graphlode_wb_session"
SESSION_MAX_AGE_SECONDS = 28800
_COOKIE_KDF_DOMAIN = b"graphlode-wb-session-v1"
_MAX_JSON_BODY_BYTES = 600_000

WORKBENCH_HTML_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data:; connect-src 'self'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'none'"
)
QBR_EXPORT_HTML_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
    "script-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_STATIC_ALLOWLIST: dict[str, str] = {
    "workbench.css": "text/css; charset=utf-8",
    "workbench.js": "application/javascript; charset=utf-8",
}
_VALID_TRIAGE_STATUSES: frozenset[str] = frozenset({"OPEN", "APPROVED", "REJECTED"})
_RUNBOOK_LIST_ADAPTER: TypeAdapter[list[RunbookUpsertSpec]] = TypeAdapter(
    list[RunbookUpsertSpec]
)


def _derive_cookie_key(token: str) -> bytes:
    return hmac.new(_COOKIE_KDF_DOMAIN, token.encode("utf-8"), hashlib.sha256).digest()


def _mint_session_cookie(token: str, *, now_ts: int | None = None) -> tuple[str, datetime]:
    issued_ts = int(time.time()) if now_ts is None else now_ts
    exp_ts = issued_ts + SESSION_MAX_AGE_SECONDS
    key = _derive_cookie_key(token)
    msg = f"{SESSION_COOKIE_NAME}:{issued_ts}:{exp_ts}".encode("ascii")
    sig_hex = hmac.new(key, msg, hashlib.sha256).hexdigest()
    return f"{issued_ts}.{exp_ts}.{sig_hex}", datetime.fromtimestamp(exp_ts, tz=UTC)


def _verify_session_cookie(cookie_value: str | None, token: str) -> bool:
    if not cookie_value or not token:
        return False
    parts = cookie_value.split(".")
    if len(parts) != 3:
        return False
    issued_raw, exp_raw, sig_hex = parts
    if not (issued_raw.isdigit() and exp_raw.isdigit()) or len(sig_hex) != 64:
        return False
    exp_ts = int(exp_raw)
    if int(time.time()) > exp_ts:
        return False
    key = _derive_cookie_key(token)
    msg = f"{SESSION_COOKIE_NAME}:{issued_raw}:{exp_raw}".encode("ascii")
    expected_hex = hmac.new(key, msg, hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig_hex.encode("ascii"), expected_hex.encode("ascii"))


def _is_https_request(request: Request) -> bool:
    if request.url.scheme.lower() == "https":
        return True
    fwd = request.headers.get("x-forwarded-proto", "")
    first = fwd.split(",", 1)[0].strip().lower()
    return first == "https"


def _has_valid_header_token(request: Request, resolved_token: str | None) -> bool:
    if not resolved_token:
        return False
    supplied = request.headers.get("x-graphlode-internal-token", "")
    if not supplied:
        return False
    return hmac.compare_digest(
        supplied.encode("utf-8"),
        resolved_token.encode("utf-8"),
    )


def _is_authenticated(request: Request, resolved_token: str | None) -> bool:
    if not resolved_token:
        return True
    if _has_valid_header_token(request, resolved_token):
        return True
    cookie_val = request.cookies.get(SESSION_COOKIE_NAME)
    return _verify_session_cookie(cookie_val, resolved_token)


def _has_csrf_header(request: Request) -> bool:
    return request.headers.get("x-graphlode-request", "").strip() == "1"


def _authorize_rpc_request(
    request: Request,
    resolved_token: str | None,
    *,
    mutating: bool,
) -> JSONResponse | None:
    header_authed = _has_valid_header_token(request, resolved_token)
    if resolved_token and not header_authed:
        cookie_val = request.cookies.get(SESSION_COOKIE_NAME)
        if not _verify_session_cookie(cookie_val, resolved_token):
            return JSONResponse(
                status_code=401,
                content={"detail": "Invalid or missing Workbench authentication"},
            )
    if mutating and not header_authed and not _has_csrf_header(request):
        return JSONResponse(
            status_code=403,
            content={"detail": "Missing required X-Graphlode-Request: 1 CSRF header"},
        )
    return None


def _html_response(html_body: str, *, status_code: int = 200) -> HTMLResponse:
    return HTMLResponse(
        content=html_body,
        status_code=status_code,
        headers={
            "Content-Security-Policy": WORKBENCH_HTML_CSP,
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
            "Cache-Control": "no-store",
        },
    )


def _json_error(status_code: int, detail: str, *, sqlstate: str | None = None) -> JSONResponse:
    payload: dict[str, Any] = {"detail": detail}
    if sqlstate is not None:
        payload["sqlstate"] = sqlstate
    return JSONResponse(status_code=status_code, content=payload)


def _map_service_exception(exc: Exception) -> JSONResponse:
    if isinstance(exc, LookupError):
        return _json_error(404, str(exc))
    if isinstance(exc, GraphlodeConstraintError):
        return _json_error(400, str(exc), sqlstate=exc.detail.code)
    if isinstance(exc, (ValidationError, ValueError, VllmOriginSecurityError)):
        return _json_error(400, str(exc))
    raise exc


async def _parse_json_body(request: Request) -> Any:
    raw = await request.body()
    if len(raw) > _MAX_JSON_BODY_BYTES:
        raise ValueError("JSON request payload exceeds size ceiling")
    if not raw.strip():
        return {}
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Malformed UTF-8 JSON body: {exc}") from exc


def _parse_uuid_param(raw_val: str, field_name: str) -> UUID:
    try:
        return UUID(raw_val)
    except ValueError as exc:
        raise ValueError(f"Invalid UUID for {field_name}: {raw_val!r}") from exc


def _build_scorecard_query(tenant_id: str, request: Request) -> ScorecardQuery:
    qp = request.query_params
    raw_start = qp.get("period_start")
    raw_end = qp.get("period_end")
    raw_fee = qp.get("monthly_charter_fee")
    payload: dict[str, Any] = {"tenant_id": tenant_id}
    if raw_start is not None and raw_start != "":
        payload["period_start"] = raw_start
    if raw_end is not None and raw_end != "":
        payload["period_end"] = raw_end
    if raw_fee is not None and raw_fee != "":
        try:
            payload["monthly_charter_fee"] = Decimal(raw_fee)
        except InvalidOperation as exc:
            raise ValueError(f"Invalid monthly_charter_fee: {raw_fee!r}") from exc
    return ScorecardQuery.model_validate(payload)


def _parse_int_query(
    request: Request,
    name: str,
    *,
    default: int,
    minimum: int,
    maximum: int,
) -> int:
    raw = request.query_params.get(name)
    if raw is None or raw == "":
        return default
    try:
        parsed = int(raw)
    except ValueError as exc:
        raise ValueError(f"Query parameter {name} must be an integer") from exc
    if parsed < minimum or parsed > maximum:
        raise ValueError(f"Query parameter {name} must be between {minimum} and {maximum}")
    return parsed


def create_workbench_router(
    *,
    pool: ConnectionCheckoutPool | Callable[[], ConnectionCheckoutPool],
    runtime_dir: Path,
    trajectory_sink: TrajectorySink | None = None,
    skill_store: SkillProjectionStore | None = None,
    default_grace_seconds: int = 60,
    outbox_transport: OutboxTransport | None = None,
    embedding_provider: EmbeddingProvider | None = None,
    vllm_client: VllmInferenceClient | None = None,
    internal_rpc_token: str | None = None,
) -> APIRouter:
    """Create composable FastAPI router serving /workbench/* SSR UI and /rpc/v1/workbench/* APIs."""
    resolved_token = (internal_rpc_token or "").strip() or None
    wb_service = WorkbenchService(
        pool,
        runtime_dir=runtime_dir,
        trajectory_sink=trajectory_sink,
        skill_store=skill_store,
        default_grace_seconds=default_grace_seconds,
        outbox_transport=outbox_transport,
        embedding_provider=embedding_provider,
        vllm_client=vllm_client,
    )
    scorecard_service = ScorecardService(pool)
    discovery_miner = ProcessDiscoveryMiner(
        pool,
        runtime_dir=runtime_dir,
        trajectory_sink=trajectory_sink,
        vllm_client=vllm_client,
    )

    router = APIRouter(tags=["workbench"])

    @router.get("/workbench/static/{asset_name}")
    async def get_static_asset(asset_name: str) -> Response:
        media_type = _STATIC_ALLOWLIST.get(asset_name)
        if media_type is None:
            return _json_error(404, "Static asset not found")
        asset_path = _STATIC_DIR / asset_name
        if not asset_path.is_file():
            return _json_error(404, "Static asset missing on disk")
        content = await run_in_threadpool(asset_path.read_bytes)
        return Response(
            content=content,
            status_code=200,
            media_type=media_type,
            headers={
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
            },
        )

    @router.post("/rpc/v1/workbench/session")
    async def post_session_login(request: Request) -> Response:
        header_authed = _has_valid_header_token(request, resolved_token)
        if not header_authed and not _has_csrf_header(request):
            return _json_error(403, "Missing required X-Graphlode-Request: 1 CSRF header")
        try:
            body = await _parse_json_body(request)
            login_req = WorkbenchSessionLoginRequest.model_validate(body)
        except (ValidationError, ValueError) as exc:
            return _json_error(400, str(exc))

        if resolved_token is None:
            resp_obj = WorkbenchSessionResponse(authenticated=True, auth_required=False)
            return JSONResponse(status_code=200, content=resp_obj.model_dump(mode="json"))

        if not hmac.compare_digest(
            login_req.token.encode("utf-8"),
            resolved_token.encode("utf-8"),
        ):
            return _json_error(401, "Invalid internal RPC token")

        cookie_val, exp_dt = _mint_session_cookie(resolved_token)
        resp_obj = WorkbenchSessionResponse(
            authenticated=True,
            auth_required=True,
            expires_at=exp_dt,
        )
        response = JSONResponse(status_code=200, content=resp_obj.model_dump(mode="json"))
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=cookie_val,
            max_age=SESSION_MAX_AGE_SECONDS,
            path="/",
            httponly=True,
            samesite="strict",
            secure=_is_https_request(request),
        )
        return response

    @router.post("/rpc/v1/workbench/session/logout")
    async def post_session_logout(request: Request) -> Response:
        header_authed = _has_valid_header_token(request, resolved_token)
        if not header_authed and not _has_csrf_header(request):
            return _json_error(403, "Missing required X-Graphlode-Request: 1 CSRF header")
        resp_obj = WorkbenchSessionResponse(
            authenticated=False,
            auth_required=resolved_token is not None,
        )
        response = JSONResponse(status_code=200, content=resp_obj.model_dump(mode="json"))
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value="",
            max_age=0,
            path="/",
            httponly=True,
            samesite="strict",
            secure=_is_https_request(request),
        )
        return response

    async def _exec_rpc(
        request: Request,
        *,
        mutating: bool,
        work: Callable[[], Awaitable[BaseModel | Response]],
    ) -> Response:
        denied = _authorize_rpc_request(request, resolved_token, mutating=mutating)
        if denied is not None:
            return denied
        try:
            result = await work()
            if isinstance(result, Response):
                return result
            return JSONResponse(status_code=200, content=result.model_dump(mode="json"))
        except Exception as exc:
            return _map_service_exception(exc)

    async def _exec_ssr(
        request: Request,
        render_fn: Callable[[bool], str],
    ) -> Response:
        if not _is_authenticated(request, resolved_token):
            return _html_response(render_login_page(next_path=request.url.path))
        try:
            html_body = await run_in_threadpool(render_fn, resolved_token is not None)
            return _html_response(html_body)
        except Exception as exc:
            return _map_service_exception(exc)

    @router.get("/rpc/v1/workbench/tenants")
    async def get_tenants(request: Request) -> Response:
        return await _exec_rpc(
            request,
            mutating=False,
            work=lambda: run_in_threadpool(wb_service.list_tenants),
        )

    @router.get("/rpc/v1/workbench/tenants/{tenant_id}/scorecard")
    async def get_tenant_scorecard(tenant_id: str, request: Request) -> Response:
        async def _work() -> BaseModel:
            query = _build_scorecard_query(tenant_id, request)
            return await run_in_threadpool(scorecard_service.compute_scorecard, query)

        return await _exec_rpc(request, mutating=False, work=_work)

    @router.get("/rpc/v1/workbench/tenants/{tenant_id}/qbr_pack.json")
    async def get_qbr_pack_json(tenant_id: str, request: Request) -> Response:
        async def _work() -> BaseModel:
            query = _build_scorecard_query(tenant_id, request)
            return await run_in_threadpool(scorecard_service.build_qbr_json_pack, query)

        return await _exec_rpc(request, mutating=False, work=_work)

    @router.get("/rpc/v1/workbench/tenants/{tenant_id}/qbr_pack.html")
    async def get_qbr_pack_html(tenant_id: str, request: Request) -> Response:
        async def _work() -> Response:
            query = _build_scorecard_query(tenant_id, request)

            def _build_html() -> tuple[str, str]:
                pack = scorecard_service.build_qbr_json_pack(query)
                return pack.scorecard.tenant_id, scorecard_service.render_qbr_html_pack(pack)

            clean_tid, html_doc = await run_in_threadpool(_build_html)
            return HTMLResponse(
                content=html_doc,
                status_code=200,
                headers={
                    "Content-Security-Policy": QBR_EXPORT_HTML_CSP,
                    "Content-Disposition": f'attachment; filename="qbr_pack_{clean_tid}.html"',
                    "X-Content-Type-Options": "nosniff",
                    "X-Frame-Options": "DENY",
                    "Referrer-Policy": "no-referrer",
                    "Cache-Control": "no-store",
                },
            )

        return await _exec_rpc(request, mutating=False, work=_work)

    @router.get("/rpc/v1/workbench/tenants/{tenant_id}/onboarding")
    async def get_tenant_onboarding(tenant_id: str, request: Request) -> Response:
        return await _exec_rpc(
            request,
            mutating=False,
            work=lambda: run_in_threadpool(wb_service.get_onboarding_state, tenant_id),
        )

    @router.post("/rpc/v1/workbench/tenants/{tenant_id}/riders")
    async def post_contract_rider(tenant_id: str, request: Request) -> Response:
        async def _work() -> BaseModel:
            req = ContractRiderUploadRequest.model_validate(await _parse_json_body(request))
            return await run_in_threadpool(wb_service.upload_contract_rider, tenant_id, req)

        return await _exec_rpc(request, mutating=True, work=_work)

    @router.post("/rpc/v1/workbench/tenants/{tenant_id}/diagnostics/dismiss")
    async def post_dismiss_diagnostics(tenant_id: str, request: Request) -> Response:
        async def _work() -> BaseModel:
            req = DiagnosticDismissRequest.model_validate(await _parse_json_body(request))
            return await run_in_threadpool(wb_service.dismiss_diagnostics, tenant_id, req)

        return await _exec_rpc(request, mutating=True, work=_work)

    @router.put("/rpc/v1/workbench/tenants/{tenant_id}/studio_mapping")
    async def put_studio_mapping(tenant_id: str, request: Request) -> Response:
        async def _work() -> BaseModel:
            spec = StudioMappingSpec.model_validate(await _parse_json_body(request))
            return await run_in_threadpool(wb_service.upsert_studio_mapping, tenant_id, spec)

        return await _exec_rpc(request, mutating=True, work=_work)

    @router.post("/rpc/v1/workbench/tenants/{tenant_id}/runbooks")
    async def post_runbooks(tenant_id: str, request: Request) -> Response:
        async def _work() -> BaseModel:
            body = await _parse_json_body(request)
            if not isinstance(body, list) or not (1 <= len(body) <= 200):
                raise ValueError("Runbook upload body must be a JSON array of 1..200 items")
            specs = _RUNBOOK_LIST_ADAPTER.validate_python(body)
            return await run_in_threadpool(wb_service.upload_runbooks, tenant_id, specs)

        return await _exec_rpc(request, mutating=True, work=_work)

    @router.post("/rpc/v1/workbench/tenants/{tenant_id}/agreements/{agreement_id}/sign_off")
    async def post_sign_off_agreement(
        tenant_id: str,
        agreement_id: str,
        request: Request,
    ) -> Response:
        async def _work() -> BaseModel:
            agr_uuid = _parse_uuid_param(agreement_id, "agreement_id")
            req = AgreementSignOffRequest.model_validate(await _parse_json_body(request))
            return await run_in_threadpool(
                wb_service.sign_off_agreement,
                tenant_id,
                agr_uuid,
                req,
            )

        return await _exec_rpc(request, mutating=True, work=_work)

    @router.get("/rpc/v1/workbench/tenants/{tenant_id}/triage")
    async def get_tenant_triage(tenant_id: str, request: Request) -> Response:
        async def _work() -> BaseModel:
            raw_status = request.query_params.get("status", "OPEN")
            status_val: TriageQueueStatus | None
            if raw_status == "" or raw_status.upper() == "ALL":
                status_val = None
            elif raw_status in _VALID_TRIAGE_STATUSES:
                status_val = cast(TriageQueueStatus, raw_status)
            else:
                raise ValueError(f"Invalid triage status filter: {raw_status!r}")
            limit_val = _parse_int_query(request, "limit", default=50, minimum=1, maximum=200)
            return await run_in_threadpool(
                lambda: wb_service.get_triage_workbench_state(
                    tenant_id,
                    status=status_val,
                    limit=limit_val,
                )
            )

        return await _exec_rpc(request, mutating=False, work=_work)

    @router.post("/rpc/v1/workbench/tenants/{tenant_id}/triage/batch_resolve")
    async def post_batch_resolve_triage(tenant_id: str, request: Request) -> Response:
        async def _work() -> BaseModel:
            req = BatchTriageResolveRequest.model_validate(await _parse_json_body(request))
            return await run_in_threadpool(wb_service.batch_resolve_triage, tenant_id, req)

        return await _exec_rpc(request, mutating=True, work=_work)

    @router.post("/rpc/v1/workbench/tenants/{tenant_id}/discovery/mine")
    async def post_discovery_mine(tenant_id: str, request: Request) -> Response:
        async def _work() -> BaseModel:
            req = ProcessDiscoveryRequest.model_validate(await _parse_json_body(request))
            return await run_in_threadpool(discovery_miner.mine_proposals, tenant_id, req)

        return await _exec_rpc(request, mutating=True, work=_work)

    @router.post("/rpc/v1/workbench/tenants/{tenant_id}/rules/{rule_slug}/undo")
    async def post_undo_rule(tenant_id: str, rule_slug: str, request: Request) -> Response:
        async def _work() -> BaseModel:
            req = WorkbenchUndoRequest.model_validate(await _parse_json_body(request))
            return await run_in_threadpool(
                wb_service.undo_promoted_rule,
                tenant_id,
                rule_slug,
                req,
            )

        return await _exec_rpc(request, mutating=True, work=_work)

    @router.post("/rpc/v1/workbench/tenants/{tenant_id}/outbox/drain")
    async def post_drain_outbox(tenant_id: str, request: Request) -> Response:
        async def _work() -> BaseModel:
            limit_val = _parse_int_query(request, "limit", default=25, minimum=1, maximum=100)
            return await run_in_threadpool(
                lambda: wb_service.drain_outbox(tenant_id, limit=limit_val)
            )

        return await _exec_rpc(request, mutating=True, work=_work)

    # ------------------------------------------------------------------
    # Browser Server-Side Rendered (SSR) HTML Views (/workbench/*)
    # ------------------------------------------------------------------

    @router.get("/workbench")
    async def view_directory(request: Request) -> Response:
        return await _exec_ssr(
            request,
            lambda auth_req: render_directory_page(
                wb_service.list_tenants(),
                auth_required=auth_req,
            ),
        )

    @router.get("/workbench/tenants/{tenant_id}/scorecard")
    async def view_scorecard(tenant_id: str, request: Request) -> Response:
        return await _exec_ssr(
            request,
            lambda auth_req: render_scorecard_page(
                scorecard_service.compute_scorecard(_build_scorecard_query(tenant_id, request)),
                auth_required=auth_req,
            ),
        )

    @router.get("/workbench/tenants/{tenant_id}/onboarding")
    async def view_onboarding(tenant_id: str, request: Request) -> Response:
        return await _exec_ssr(
            request,
            lambda auth_req: render_onboarding_page(
                wb_service.get_onboarding_state(tenant_id),
                auth_required=auth_req,
            ),
        )

    @router.get("/workbench/tenants/{tenant_id}/triage")
    async def view_triage(tenant_id: str, request: Request) -> Response:
        return await _exec_ssr(
            request,
            lambda auth_req: render_triage_page(
                wb_service.get_triage_workbench_state(tenant_id),
                auth_required=auth_req,
            ),
        )

    return router
