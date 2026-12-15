"""Composable FastAPI router (/workbench/* & /rpc/v1/workbench/*), HMAC cookie & CSRF/CSP guards."""

from __future__ import annotations

import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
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
    AgreementTermsUpdateRequest,
    BatchTriageResolveRequest,
    ContractRiderUploadRequest,
    DiagnosticDismissRequest,
    ProcessDiscoveryRequest,
    ScorecardQuery,
    SopPredicateApproveRequest,
    SopPredicateRevokeRequest,
    SopPredicateStatus,
    SopPredicateUpsertRequest,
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
SESSION_MAX_AGE_SECONDS = 3600
_COOKIE_KDF_DOMAIN = b"graphlode-wb-session-v2"
_MAX_JSON_BODY_BYTES = 600_000
_MAX_REVOKED_JTI_ENTRIES = 4_096
_JTI_RE = re.compile(r"^[0-9a-f]{32}$")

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
_VALID_SOP_STATUSES: frozenset[str] = frozenset({"DRAFT", "SDM_SIGNED_OFF", "REVOKED"})
_RUNBOOK_LIST_ADAPTER: TypeAdapter[list[RunbookUpsertSpec]] = TypeAdapter(list[RunbookUpsertSpec])


class _RevokedSessionStore:
    """File-backed 0600 jti revocation store with microsecond watermark & cross-instance reload."""

    def __init__(self, runtime_dir: Path) -> None:
        self._dir = runtime_dir / ".graphlode" / "runtime"
        self._path = self._dir / "wb_revoked_sessions.json"
        self._lock_path = self._dir / ".wb_revoked_sessions.lock"
        self._lock = threading.Lock()
        self._stat_sig: tuple[int, int] | None = None
        self._min_valid_issued_us: int = 0
        self._revoked: dict[str, tuple[int, int]] = {}

    def _refresh_unlocked(self) -> None:
        try:
            st = os.stat(self._path)
        except FileNotFoundError:
            self._stat_sig = None
            self._min_valid_issued_us = 0
            self._revoked = {}
            return
        sig = (st.st_ino, st.st_mtime_ns)
        if sig == self._stat_sig:
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return
        if not isinstance(raw, dict):
            return
        min_us = int(raw.get("min_valid_issued_us") or 0)
        rev_raw = raw.get("revoked")
        parsed_rev: dict[str, tuple[int, int]] = {}
        if isinstance(rev_raw, dict):
            for k, pair in rev_raw.items():
                if (
                    isinstance(k, str)
                    and isinstance(pair, list)
                    and len(pair) == 2
                    and isinstance(pair[0], int)
                    and isinstance(pair[1], int)
                ):
                    parsed_rev[k] = (pair[0], pair[1])
        self._min_valid_issued_us = max(0, min_us)
        self._revoked = parsed_rev
        self._stat_sig = sig

    def min_valid_issued_us(self) -> int:
        with self._lock:
            self._refresh_unlocked()
            return self._min_valid_issued_us

    def is_revoked_or_watermarked(self, jti: str, issued_us: int) -> bool:
        with self._lock:
            self._refresh_unlocked()
            if issued_us <= self._min_valid_issued_us:
                return True
            return jti in self._revoked

    def revoke(self, jti: str, *, issued_us: int, exp_ts: int) -> None:
        now_ts = int(time.time())
        with self._lock:
            self._dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(self._dir, 0o700)
            lock_fd = os.open(
                self._lock_path,
                os.O_CREAT | os.O_RDWR,
                0o600,
            )
            try:
                os.fchmod(lock_fd, 0o600)
                fcntl.flock(lock_fd, fcntl.LOCK_EX)
                self._stat_sig = None
                self._refresh_unlocked()

                min_us = self._min_valid_issued_us
                active: dict[str, tuple[int, int]] = {
                    k: v for k, v in self._revoked.items() if v[1] >= now_ts
                }
                if exp_ts >= now_ts:
                    active[jti] = (issued_us, exp_ts)

                if len(active) > _MAX_REVOKED_JTI_ENTRIES:
                    ordered = sorted(active.items(), key=lambda kv: (kv[1][0], kv[0]))
                    overflow = len(ordered) - _MAX_REVOKED_JTI_ENTRIES
                    for _, (ev_issued_us, _) in ordered[:overflow]:
                        if ev_issued_us > min_us:
                            min_us = ev_issued_us
                    active = {k: v for k, v in ordered[overflow:] if v[0] > min_us}

                payload_bytes = (
                    json.dumps(
                        {
                            "min_valid_issued_us": min_us,
                            "revoked": {k: [v[0], v[1]] for k, v in sorted(active.items())},
                        },
                        sort_keys=True,
                    )
                    + "\n"
                ).encode("utf-8")
                tmp_file = self._dir / f".wb_revoked_{secrets.token_hex(8)}.tmp"
                tmp_fd = os.open(
                    tmp_file,
                    os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                    0o600,
                )
                try:
                    os.fchmod(tmp_fd, 0o600)
                    os.write(tmp_fd, payload_bytes)
                    os.fsync(tmp_fd)
                finally:
                    os.close(tmp_fd)
                os.replace(tmp_file, self._path)
                os.chmod(self._path, 0o600)
                st = os.stat(self._path)
                self._min_valid_issued_us = min_us
                self._revoked = active
                self._stat_sig = (st.st_ino, st.st_mtime_ns)
            finally:
                try:
                    fcntl.flock(lock_fd, fcntl.LOCK_UN)
                finally:
                    os.close(lock_fd)


def _resolve_session_ttl(explicit_ttl: int | None) -> int:
    if explicit_ttl is not None:
        raw = explicit_ttl
    else:
        env_val = os.environ.get("GRAPHLODE_WB_SESSION_TTL_SECONDS", "").strip()
        raw = int(env_val) if env_val else SESSION_MAX_AGE_SECONDS
    return max(300, min(28800, raw))


def _derive_cookie_key(token: str) -> bytes:
    return hmac.new(_COOKIE_KDF_DOMAIN, token.encode("utf-8"), hashlib.sha256).digest()


def _mint_session_cookie(
    token: str,
    *,
    now_ts: int | None = None,
    ttl_seconds: int = SESSION_MAX_AGE_SECONDS,
    min_valid_issued_us: int = 0,
) -> tuple[str, datetime]:
    base_ts = int(time.time()) if now_ts is None else now_ts
    raw_us = (time.time_ns() // 1_000) if now_ts is None else (now_ts * 1_000_000)
    issued_us = max(raw_us, min_valid_issued_us + 1)
    exp_ts = base_ts + ttl_seconds
    jti = secrets.token_hex(16)
    key = _derive_cookie_key(token)
    msg = f"{SESSION_COOKIE_NAME}:{issued_us}:{exp_ts}:{jti}".encode("ascii")
    sig_hex = hmac.new(key, msg, hashlib.sha256).hexdigest()
    return f"{issued_us}.{exp_ts}.{jti}.{sig_hex}", datetime.fromtimestamp(exp_ts, tz=UTC)


def _verify_and_parse_session_cookie(
    cookie_value: str | None,
    token: str,
    *,
    revoked_store: _RevokedSessionStore | None = None,
) -> tuple[int, int, str] | None:
    if not cookie_value or not token:
        return None
    parts = cookie_value.split(".")
    if len(parts) != 4:
        return None
    issued_raw, exp_raw, jti, sig_hex = parts
    if (
        not (issued_raw.isdigit() and exp_raw.isdigit())
        or not _JTI_RE.fullmatch(jti)
        or len(sig_hex) != 64
    ):
        return None
    key = _derive_cookie_key(token)
    msg = f"{SESSION_COOKIE_NAME}:{issued_raw}:{exp_raw}:{jti}".encode("ascii")
    expected_hex = hmac.new(key, msg, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig_hex.encode("ascii"), expected_hex.encode("ascii")):
        return None
    issued_us = int(issued_raw)
    exp_ts = int(exp_raw)
    if int(time.time()) > exp_ts:
        return None
    if revoked_store is not None and revoked_store.is_revoked_or_watermarked(jti, issued_us):
        return None
    return (issued_us, exp_ts, jti)


def _verify_session_cookie(
    cookie_value: str | None,
    token: str,
    *,
    revoked_store: _RevokedSessionStore | None = None,
) -> bool:
    return (
        _verify_and_parse_session_cookie(
            cookie_value,
            token,
            revoked_store=revoked_store,
        )
        is not None
    )


def _is_https_request(request: Request, *, trust_forwarded_proto: bool = False) -> bool:
    if request.url.scheme.lower() == "https":
        return True
    if not trust_forwarded_proto:
        return False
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


def _is_authenticated(
    request: Request,
    resolved_token: str | None,
    *,
    allow_unauthenticated: bool = False,
    revoked_store: _RevokedSessionStore | None = None,
) -> bool:
    if not resolved_token:
        return allow_unauthenticated
    if _has_valid_header_token(request, resolved_token):
        return True
    cookie_val = request.cookies.get(SESSION_COOKIE_NAME)
    return _verify_session_cookie(cookie_val, resolved_token, revoked_store=revoked_store)


def _has_csrf_header(request: Request) -> bool:
    return request.headers.get("x-graphlode-request", "").strip() == "1"


def _authorize_rpc_request(
    request: Request,
    resolved_token: str | None,
    *,
    mutating: bool,
    allow_unauthenticated: bool = False,
    revoked_store: _RevokedSessionStore | None = None,
) -> JSONResponse | None:
    if resolved_token is None and not allow_unauthenticated:
        return JSONResponse(
            status_code=401,
            content={"detail": "Invalid or missing Workbench authentication"},
        )
    header_authed = _has_valid_header_token(request, resolved_token)
    if resolved_token and not header_authed:
        cookie_val = request.cookies.get(SESSION_COOKIE_NAME)
        if not _verify_session_cookie(
            cookie_val,
            resolved_token,
            revoked_store=revoked_store,
        ):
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
    allow_unauthenticated: bool = False,
    trust_forwarded_proto: bool | None = None,
    session_max_age_seconds: int | None = None,
    max_undo_window_seconds: int | None = None,
) -> APIRouter:
    """Create composable FastAPI router serving /workbench/* SSR UI and /rpc/v1/workbench/* APIs."""
    resolved_token = (internal_rpc_token or "").strip() or None
    resolved_trust_proto = (
        trust_forwarded_proto
        if trust_forwarded_proto is not None
        else (
            os.environ.get("GRAPHLODE_TRUST_X_FORWARDED_PROTO", "").strip().lower()
            in {"1", "true", "yes"}
        )
    )
    resolved_ttl = _resolve_session_ttl(session_max_age_seconds)
    revoked_store = _RevokedSessionStore(runtime_dir)

    wb_service = WorkbenchService(
        pool,
        runtime_dir=runtime_dir,
        trajectory_sink=trajectory_sink,
        skill_store=skill_store,
        default_grace_seconds=default_grace_seconds,
        outbox_transport=outbox_transport,
        embedding_provider=embedding_provider,
        vllm_client=vllm_client,
        max_undo_window_seconds=max_undo_window_seconds,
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
            if not allow_unauthenticated:
                return _json_error(401, "Invalid or missing Workbench authentication")
            resp_obj = WorkbenchSessionResponse(authenticated=True, auth_required=False)
            return JSONResponse(status_code=200, content=resp_obj.model_dump(mode="json"))

        if not hmac.compare_digest(
            login_req.token.encode("utf-8"),
            resolved_token.encode("utf-8"),
        ):
            return _json_error(401, "Invalid internal RPC token")

        cookie_val, exp_dt = _mint_session_cookie(
            resolved_token,
            ttl_seconds=resolved_ttl,
            min_valid_issued_us=revoked_store.min_valid_issued_us(),
        )
        resp_obj = WorkbenchSessionResponse(
            authenticated=True,
            auth_required=True,
            expires_at=exp_dt,
        )
        response = JSONResponse(status_code=200, content=resp_obj.model_dump(mode="json"))
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=cookie_val,
            max_age=resolved_ttl,
            path="/",
            httponly=True,
            samesite="strict",
            secure=_is_https_request(request, trust_forwarded_proto=resolved_trust_proto),
        )
        return response

    @router.post("/rpc/v1/workbench/session/logout")
    async def post_session_logout(request: Request) -> Response:
        header_authed = _has_valid_header_token(request, resolved_token)
        if not header_authed and not _has_csrf_header(request):
            return _json_error(403, "Missing required X-Graphlode-Request: 1 CSRF header")
        if resolved_token is not None:
            presented = request.cookies.get(SESSION_COOKIE_NAME)
            parsed_cookie = _verify_and_parse_session_cookie(
                presented,
                resolved_token,
                revoked_store=None,
            )
            if parsed_cookie is not None:
                c_issued_us, c_exp_ts, c_jti = parsed_cookie
                await run_in_threadpool(
                    lambda: revoked_store.revoke(
                        c_jti,
                        issued_us=c_issued_us,
                        exp_ts=c_exp_ts,
                    )
                )
        resp_obj = WorkbenchSessionResponse(
            authenticated=False,
            auth_required=(resolved_token is not None) or (not allow_unauthenticated),
        )
        response = JSONResponse(status_code=200, content=resp_obj.model_dump(mode="json"))
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value="",
            max_age=0,
            path="/",
            httponly=True,
            samesite="strict",
            secure=_is_https_request(request, trust_forwarded_proto=resolved_trust_proto),
        )
        return response

    async def _exec_rpc(
        request: Request,
        *,
        mutating: bool,
        work: Callable[[], Awaitable[BaseModel | Response]],
    ) -> Response:
        denied = _authorize_rpc_request(
            request,
            resolved_token,
            mutating=mutating,
            allow_unauthenticated=allow_unauthenticated,
            revoked_store=revoked_store,
        )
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
        if not _is_authenticated(
            request,
            resolved_token,
            allow_unauthenticated=allow_unauthenticated,
            revoked_store=revoked_store,
        ):
            return _html_response(render_login_page(next_path=request.url.path))
        try:
            html_body = await run_in_threadpool(
                render_fn,
                (resolved_token is not None) or (not allow_unauthenticated),
            )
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

    @router.put("/rpc/v1/workbench/tenants/{tenant_id}/agreements/{agreement_id}/terms")
    async def put_agreement_terms(
        tenant_id: str,
        agreement_id: str,
        request: Request,
    ) -> Response:
        async def _work() -> BaseModel:
            agr_uuid = _parse_uuid_param(agreement_id, "agreement_id")
            req = AgreementTermsUpdateRequest.model_validate(await _parse_json_body(request))
            return await run_in_threadpool(
                wb_service.update_agreement_terms,
                tenant_id,
                agr_uuid,
                req,
            )

        return await _exec_rpc(request, mutating=True, work=_work)

    def _resolve_onboarding_tenant_id(request: Request, body: Any = None) -> str:
        q_tid = (request.query_params.get("tenant_id") or "").strip()
        b_tid = ""
        if isinstance(body, dict) and body.get("tenant_id") is not None:
            b_tid = str(body.get("tenant_id") or "").strip()
        if q_tid and b_tid and q_tid != b_tid:
            raise ValueError(f"Mismatched tenant_id between query ({q_tid!r}) and body ({b_tid!r})")
        tid = q_tid or b_tid
        if not tid:
            raise ValueError("tenant_id is required")
        return tid

    def _parse_sop_filters(
        request: Request,
    ) -> tuple[SopPredicateStatus | None, UUID | None]:
        raw_st = (request.query_params.get("status") or "").strip()
        status_val: SopPredicateStatus | None = None
        if raw_st and raw_st.upper() != "ALL":
            if raw_st not in _VALID_SOP_STATUSES:
                raise ValueError(f"Invalid SOP predicate status filter: {raw_st!r}")
            status_val = cast(SopPredicateStatus, raw_st)
        raw_agr = (request.query_params.get("agreement_id") or "").strip()
        agr_uuid = _parse_uuid_param(raw_agr, "agreement_id") if raw_agr else None
        return status_val, agr_uuid

    @router.get("/rpc/v1/workbench/tenants/{tenant_id}/sop_predicates")
    async def get_workbench_sop_predicates(tenant_id: str, request: Request) -> Response:
        async def _work() -> BaseModel:
            status_val, agr_uuid = _parse_sop_filters(request)
            return await run_in_threadpool(
                lambda: wb_service.list_sop_predicates(
                    tenant_id,
                    status=status_val,
                    agreement_id=agr_uuid,
                )
            )

        return await _exec_rpc(request, mutating=False, work=_work)

    @router.post("/rpc/v1/workbench/tenants/{tenant_id}/sop_predicates")
    async def post_workbench_sop_predicate(tenant_id: str, request: Request) -> Response:
        async def _work() -> BaseModel:
            body = await _parse_json_body(request)
            if (
                isinstance(body, dict)
                and body.get("tenant_id") is not None
                and str(body["tenant_id"]).strip() != tenant_id
            ):
                raise ValueError("Body tenant_id does not match path tenant_id")
            req = SopPredicateUpsertRequest.model_validate(body)
            return await run_in_threadpool(wb_service.upsert_sop_predicate, tenant_id, req)

        return await _exec_rpc(request, mutating=True, work=_work)

    @router.post("/rpc/v1/workbench/tenants/{tenant_id}/sop_predicates/{predicate_id}/approve")
    async def post_workbench_approve_sop_predicate(
        tenant_id: str,
        predicate_id: str,
        request: Request,
    ) -> Response:
        async def _work() -> BaseModel:
            pred_uuid = _parse_uuid_param(predicate_id, "predicate_id")
            body = await _parse_json_body(request)
            if (
                isinstance(body, dict)
                and body.get("tenant_id") is not None
                and str(body["tenant_id"]).strip() != tenant_id
            ):
                raise ValueError("Body tenant_id does not match path tenant_id")
            req = SopPredicateApproveRequest.model_validate(body)
            return await run_in_threadpool(
                wb_service.approve_sop_predicate,
                tenant_id,
                pred_uuid,
                req,
            )

        return await _exec_rpc(request, mutating=True, work=_work)

    @router.post("/rpc/v1/workbench/tenants/{tenant_id}/sop_predicates/{predicate_id}/revoke")
    async def post_workbench_revoke_sop_predicate(
        tenant_id: str,
        predicate_id: str,
        request: Request,
    ) -> Response:
        async def _work() -> BaseModel:
            pred_uuid = _parse_uuid_param(predicate_id, "predicate_id")
            body = await _parse_json_body(request)
            if (
                isinstance(body, dict)
                and body.get("tenant_id") is not None
                and str(body["tenant_id"]).strip() != tenant_id
            ):
                raise ValueError("Body tenant_id does not match path tenant_id")
            req = SopPredicateRevokeRequest.model_validate(body)
            return await run_in_threadpool(
                wb_service.revoke_sop_predicate,
                tenant_id,
                pred_uuid,
                req,
            )

        return await _exec_rpc(request, mutating=True, work=_work)

    @router.get("/rpc/v1/onboarding/sop_predicates")
    async def get_onboarding_sop_predicates(request: Request) -> Response:
        async def _work() -> BaseModel:
            tid = _resolve_onboarding_tenant_id(request)
            status_val, agr_uuid = _parse_sop_filters(request)
            return await run_in_threadpool(
                lambda: wb_service.list_sop_predicates(
                    tid,
                    status=status_val,
                    agreement_id=agr_uuid,
                )
            )

        return await _exec_rpc(request, mutating=False, work=_work)

    @router.post("/rpc/v1/onboarding/sop_predicates")
    async def post_onboarding_sop_predicate(request: Request) -> Response:
        async def _work() -> BaseModel:
            body = await _parse_json_body(request)
            tid = _resolve_onboarding_tenant_id(request, body)
            req = SopPredicateUpsertRequest.model_validate(body)
            return await run_in_threadpool(wb_service.upsert_sop_predicate, tid, req)

        return await _exec_rpc(request, mutating=True, work=_work)

    @router.post("/rpc/v1/onboarding/sop_predicates/{predicate_id}/approve")
    async def post_onboarding_approve_sop_predicate(
        predicate_id: str,
        request: Request,
    ) -> Response:
        async def _work() -> BaseModel:
            pred_uuid = _parse_uuid_param(predicate_id, "predicate_id")
            body = await _parse_json_body(request)
            tid = _resolve_onboarding_tenant_id(request, body)
            req = SopPredicateApproveRequest.model_validate(body)
            return await run_in_threadpool(
                wb_service.approve_sop_predicate,
                tid,
                pred_uuid,
                req,
            )

        return await _exec_rpc(request, mutating=True, work=_work)

    @router.post("/rpc/v1/onboarding/sop_predicates/{predicate_id}/revoke")
    async def post_onboarding_revoke_sop_predicate(
        predicate_id: str,
        request: Request,
    ) -> Response:
        async def _work() -> BaseModel:
            pred_uuid = _parse_uuid_param(predicate_id, "predicate_id")
            body = await _parse_json_body(request)
            tid = _resolve_onboarding_tenant_id(request, body)
            req = SopPredicateRevokeRequest.model_validate(body)
            return await run_in_threadpool(
                wb_service.revoke_sop_predicate,
                tid,
                pred_uuid,
                req,
            )

        return await _exec_rpc(request, mutating=True, work=_work)

    @router.put("/rpc/v1/onboarding/agreements/{agreement_id}/terms")
    async def put_onboarding_agreement_terms(
        agreement_id: str,
        request: Request,
    ) -> Response:
        async def _work() -> BaseModel:
            agr_uuid = _parse_uuid_param(agreement_id, "agreement_id")
            body = await _parse_json_body(request)
            tid = _resolve_onboarding_tenant_id(request, body)
            if isinstance(body, dict) and "tenant_id" in body:
                body = {k: v for k, v in body.items() if k != "tenant_id"}
            req = AgreementTermsUpdateRequest.model_validate(body)
            return await run_in_threadpool(
                wb_service.update_agreement_terms,
                tid,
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
