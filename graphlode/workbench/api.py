"""Composable FastAPI router (/workbench/* & /rpc/v1/workbench/*), HMAC cookie & CSRF/CSP guards."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import psycopg
from fastapi import APIRouter, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, TypeAdapter, ValidationError

from graphlode.adapters.embeddings import EmbeddingProvider
from graphlode.adapters.models import StudioMappingSpec
from graphlode.brain.models import (
    BrainHumanCorrectionRequest,
    BrainMineBacktestRequest,
    DocClassificationRequest,
    ProcessDecisionRequest,
    RuleDecisionRequest,
    SkillDecisionRequest,
    SkillUpsertRequest,
)
from graphlode.db.errors import GraphlodeConstraintError
from graphlode.db.tx import audit_log, read_env_or_file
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
    WorkbenchOperatorRole,
    WorkbenchSessionLoginRequest,
    WorkbenchSessionResponse,
    WorkbenchUndoRequest,
)
from graphlode.workbench.scorecard import QBR_REPORT_STYLE_SHA256_B64, ScorecardService
from graphlode.workbench.service import WorkbenchService
from graphlode.workbench.templates import (
    render_brain_diagnostic_html,
    render_brain_diagnostic_markdown,
    render_brain_page,
    render_directory_page,
    render_login_page,
    render_onboarding_page,
    render_scorecard_page,
    render_triage_page,
)

_LOGGER = logging.getLogger("graphlode.workbench")

SESSION_COOKIE_NAME = "graphlode_wb_session"
SESSION_MAX_AGE_SECONDS = 3600
_COOKIE_KDF_DOMAIN = b"graphlode-wb-session-v3"
_MAX_JSON_BODY_BYTES = 600_000
_MAX_REVOKED_JTI_ENTRIES = 4_096
_JTI_RE = re.compile(r"^[0-9a-f]{32}$")
_VALID_OPERATOR_ROLES: frozenset[str] = frozenset({"SDM_ADMIN", "AUDITOR"})

WORKBENCH_HTML_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; "
    "img-src 'self' data:; connect-src 'self'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'none'"
)
QBR_EXPORT_HTML_CSP = (
    f"default-src 'none'; style-src 'sha256-{QBR_REPORT_STYLE_SHA256_B64}'; img-src data:; "
    "script-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_STATIC_ALLOWLIST: dict[str, str] = {
    "workbench.css": "text/css; charset=utf-8",
    "workbench.js": "application/javascript; charset=utf-8",
    "htmx.min.js": "application/javascript; charset=utf-8",
}
_VALID_TRIAGE_STATUSES: frozenset[str] = frozenset(
    {"OPEN", "PROMOTING", "AUTO_COMMITTED", "APPROVED", "REJECTED", "SUPERSEDED"}
)
_VALID_SOP_STATUSES: frozenset[str] = frozenset({"DRAFT", "SDM_SIGNED_OFF", "REVOKED"})
_RUNBOOK_LIST_ADAPTER: TypeAdapter[list[RunbookUpsertSpec]] = TypeAdapter(list[RunbookUpsertSpec])


@dataclass(frozen=True)
class _OperatorIdentity:
    actor: str
    role: WorkbenchOperatorRole
    is_named_operator: bool = False


@dataclass(frozen=True)
class _OperatorCredential:
    username: str
    role: WorkbenchOperatorRole
    password_plain: str | None = None
    password_sha256: str | None = None
    password_pbkdf2: str | None = None


def _verify_operator_password(cred: _OperatorCredential, supplied: str) -> bool:
    if cred.password_pbkdf2:
        parts = cred.password_pbkdf2.split("$")
        if len(parts) == 4 and parts[0] == "pbkdf2_sha256":
            try:
                iters = int(parts[1])
                salt = bytes.fromhex(parts[2])
                expected = bytes.fromhex(parts[3])
            except ValueError:
                return False
            derived = hashlib.pbkdf2_hmac("sha256", supplied.encode("utf-8"), salt, iters)
            return hmac.compare_digest(derived, expected)
        return False
    if cred.password_sha256:
        digest = hashlib.sha256(supplied.encode("utf-8")).hexdigest()
        return hmac.compare_digest(
            digest.encode("ascii"), cred.password_sha256.lower().encode("ascii")
        )
    if cred.password_plain is not None:
        return hmac.compare_digest(supplied.encode("utf-8"), cred.password_plain.encode("utf-8"))
    return False


def _load_workbench_operators(
    explicit_operators: list[dict[str, Any]] | None = None,
) -> dict[str, _OperatorCredential]:
    """Load Workbench operators from explicit config or GRAPHLODE_WORKBENCH_OPERATORS_JSON."""
    raw_items: list[dict[str, Any]] = []
    if explicit_operators is not None:
        raw_items.extend(explicit_operators)
    else:
        raw_json = read_env_or_file("GRAPHLODE_WORKBENCH_OPERATORS_JSON", "")
        if raw_json:
            parsed = json.loads(raw_json)
            if not isinstance(parsed, list):
                raise ValueError("GRAPHLODE_WORKBENCH_OPERATORS_JSON must be a JSON array")
            raw_items.extend(parsed)
        admin_pw = read_env_or_file("GRAPHLODE_WORKBENCH_ADMIN_PASSWORD", "")
        if admin_pw:
            admin_user = os.environ.get("GRAPHLODE_WORKBENCH_ADMIN_USERNAME", "sdm_admin").strip()
            raw_items.append(
                {
                    "username": admin_user or "sdm_admin",
                    "password": admin_pw,
                    "role": "SDM_ADMIN",
                }
            )

    result: dict[str, _OperatorCredential] = {}
    for entry in raw_items:
        if not isinstance(entry, dict):
            raise ValueError("Workbench operator entry must be a JSON object")
        uname = str(entry.get("username") or "").strip()
        if not uname or len(uname) > 128 or "\n" in uname or "\r" in uname:
            raise ValueError(f"Invalid Workbench operator username: {uname!r}")
        role_raw = str(entry.get("role") or "SDM_ADMIN").strip().upper()
        if role_raw not in _VALID_OPERATOR_ROLES:
            raise ValueError(f"Invalid Workbench operator role for {uname!r}: {role_raw!r}")
        pw_pbkdf2 = str(entry.get("password_pbkdf2") or "").strip() or None
        pw_sha = str(entry.get("password_sha256") or "").strip() or None
        pw_plain = str(entry["password"]) if entry.get("password") is not None else None
        if pw_pbkdf2 is None and pw_sha is None and not pw_plain:
            raise ValueError(
                f"Operator {uname!r} must configure password, password_sha256, or password_pbkdf2"
            )
        result[uname] = _OperatorCredential(
            username=uname,
            role=cast(WorkbenchOperatorRole, role_raw),
            password_plain=pw_plain,
            password_sha256=pw_sha,
            password_pbkdf2=pw_pbkdf2,
        )
    return result


class _LoginRateLimiter:
    """Thread-safe sliding-window per-IP login failure rate limiter (Retry-After seconds)."""

    def __init__(self, *, max_attempts: int = 10, window_seconds: int = 60) -> None:
        self._max_attempts = max(1, max_attempts)
        self._window_seconds = max(1, window_seconds)
        self._lock = threading.Lock()
        self._failures: dict[str, deque[float]] = {}

    def check_retry_after(self, client_key: str) -> int | None:
        now = time.monotonic()
        cutoff = now - self._window_seconds
        with self._lock:
            dq = self._failures.get(client_key)
            if not dq:
                return None
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if not dq:
                self._failures.pop(client_key, None)
                return None
            if len(dq) >= self._max_attempts:
                retry_sec = max(1, int(self._window_seconds - (now - dq[0])) + 1)
                return retry_sec
            return None

    def record_failure(self, client_key: str) -> None:
        now = time.monotonic()
        cutoff = now - self._window_seconds
        with self._lock:
            if len(self._failures) > 4096:
                stale = [k for k, v in self._failures.items() if not v or v[-1] <= cutoff]
                for k in stale:
                    self._failures.pop(k, None)
            dq = self._failures.setdefault(client_key, deque())
            while dq and dq[0] <= cutoff:
                dq.popleft()
            dq.append(now)

    def clear(self, client_key: str) -> None:
        with self._lock:
            self._failures.pop(client_key, None)


class _DbRevokedSessionStore:
    """PostgreSQL-backed fail-closed jti revocation store shared across all worker processes."""

    def __init__(
        self,
        pool: ConnectionCheckoutPool | Callable[[], ConnectionCheckoutPool],
    ) -> None:
        self._pool = pool

    def _get_pool(self) -> ConnectionCheckoutPool:
        return self._pool() if callable(self._pool) else self._pool

    def min_valid_issued_us(self) -> int:
        try:
            with self._get_pool().connection() as conn, conn.cursor() as cur:
                cur.execute("SET LOCAL statement_timeout = '1s';")
                cur.execute(
                    "SELECT min_valid_issued_us FROM graphlode_ops.wb_session_watermark "
                    "WHERE id = 1;"
                )
                row = cur.fetchone()
                conn.rollback()
                return max(0, int(row[0])) if row is not None else 0
        except Exception:
            _LOGGER.exception(
                "Failed reading wb_session_watermark; using current microsecond floor"
            )
            return time.time_ns() // 1_000

    def is_revoked_or_watermarked(self, jti: str, issued_us: int) -> bool:
        try:
            with self._get_pool().connection() as conn, conn.cursor() as cur:
                cur.execute("SET LOCAL statement_timeout = '1s';")
                cur.execute(
                    """
                    SELECT
                        COALESCE(
                            (SELECT min_valid_issued_us
                               FROM graphlode_ops.wb_session_watermark
                              WHERE id = 1),
                            0
                        ) AS min_us,
                        EXISTS(
                            SELECT 1
                              FROM graphlode_ops.wb_revoked_sessions
                             WHERE jti = %s
                               AND expires_at >= now()
                        ) AS is_revoked;
                    """,
                    (jti,),
                )
                row = cur.fetchone()
                conn.rollback()
                if row is None:
                    return True
                min_us = max(0, int(row[0]))
                if issued_us <= min_us:
                    return True
                return bool(row[1])
        except Exception:
            # Fail closed on DB error so a transient DB outage never bypasses logout revocation!
            _LOGGER.exception(
                "Session revocation DB check failed; failing closed (session rejected)"
            )
            return True

    def revoke(self, jti: str, *, issued_us: int, exp_ts: int) -> None:
        exp_dt = datetime.fromtimestamp(exp_ts, tz=UTC)
        with self._get_pool().connection() as conn, conn.cursor() as cur:
            cur.execute("SET LOCAL lock_timeout = '500ms';")
            cur.execute("SET LOCAL statement_timeout = '2s';")
            cur.execute("DELETE FROM graphlode_ops.wb_revoked_sessions WHERE expires_at < now();")
            if exp_ts >= int(time.time()):
                cur.execute(
                    """
                    INSERT INTO graphlode_ops.wb_revoked_sessions (jti, issued_us, expires_at)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (jti) DO NOTHING;
                    """,
                    (jti, issued_us, exp_dt),
                )
            cur.execute("SELECT COUNT(*)::int FROM graphlode_ops.wb_revoked_sessions;")
            cnt_row = cur.fetchone()
            total = int(cnt_row[0]) if cnt_row is not None else 0
            if total > _MAX_REVOKED_JTI_ENTRIES:
                overflow = total - _MAX_REVOKED_JTI_ENTRIES
                cur.execute(
                    """
                    WITH victims AS (
                        SELECT jti, issued_us
                          FROM graphlode_ops.wb_revoked_sessions
                         ORDER BY issued_us ASC, jti ASC
                         LIMIT %s
                    ),
                    max_v AS (
                        SELECT COALESCE(MAX(issued_us), 0) AS new_min_us FROM victims
                    ),
                    upd_wm AS (
                        UPDATE graphlode_ops.wb_session_watermark
                           SET min_valid_issued_us = GREATEST(
                                   min_valid_issued_us,
                                   (SELECT new_min_us FROM max_v)
                               ),
                               updated_at = now()
                         WHERE id = 1
                        RETURNING min_valid_issued_us
                    )
                    DELETE FROM graphlode_ops.wb_revoked_sessions
                     WHERE issued_us <= (SELECT min_valid_issued_us FROM upd_wm);
                    """,
                    (overflow,),
                )
            conn.commit()


def _resolve_session_ttl(explicit_ttl: int | None) -> int:
    if explicit_ttl is not None:
        raw = explicit_ttl
    else:
        env_val = os.environ.get("GRAPHLODE_WB_SESSION_TTL_SECONDS", "").strip()
        raw = int(env_val) if env_val else SESSION_MAX_AGE_SECONDS
    return max(300, min(28800, raw))


def _derive_cookie_key(secret: str) -> bytes:
    return hmac.new(_COOKIE_KDF_DOMAIN, secret.encode("utf-8"), hashlib.sha256).digest()


def _b64url_encode(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


def _b64url_decode(encoded: str) -> str | None:
    if not encoded or len(encoded) > 256:
        return None
    pad = "=" * ((4 - (len(encoded) % 4)) % 4)
    try:
        return base64.urlsafe_b64decode(encoded + pad).decode("utf-8")
    except Exception:
        return None


def _mint_session_cookie(
    signing_secret: str,
    *,
    actor: str = "sdm_rpc_admin",
    role: WorkbenchOperatorRole = "SDM_ADMIN",
    is_named_operator: bool = False,
    now_ts: int | None = None,
    ttl_seconds: int = SESSION_MAX_AGE_SECONDS,
    min_valid_issued_us: int = 0,
) -> tuple[str, datetime]:
    base_ts = int(time.time()) if now_ts is None else now_ts
    raw_us = (time.time_ns() // 1_000) if now_ts is None else (now_ts * 1_000_000)
    issued_us = max(raw_us, min_valid_issued_us + 1)
    exp_ts = base_ts + ttl_seconds
    jti = secrets.token_hex(16)
    named_flag = "1" if is_named_operator else "0"
    actor_b64 = _b64url_encode(actor)
    key = _derive_cookie_key(signing_secret)
    msg = (
        f"{SESSION_COOKIE_NAME}:v3:{issued_us}:{exp_ts}:{jti}:{role}:{named_flag}:{actor_b64}"
    ).encode("ascii")
    sig_hex = hmac.new(key, msg, hashlib.sha256).hexdigest()
    return (
        f"v3.{issued_us}.{exp_ts}.{jti}.{role}.{named_flag}.{actor_b64}.{sig_hex}",
        datetime.fromtimestamp(exp_ts, tz=UTC),
    )


def _verify_and_parse_session_cookie(
    cookie_value: str | None,
    signing_secret: str,
    *,
    revoked_store: _DbRevokedSessionStore | None = None,
) -> tuple[int, int, str, _OperatorIdentity] | None:
    if not cookie_value or not signing_secret:
        return None
    parts = cookie_value.split(".")
    if len(parts) != 8 or parts[0] != "v3":
        return None
    _ver, issued_raw, exp_raw, jti, role_raw, named_raw, actor_b64, sig_hex = parts
    if (
        not (issued_raw.isdigit() and exp_raw.isdigit())
        or not _JTI_RE.fullmatch(jti)
        or role_raw not in _VALID_OPERATOR_ROLES
        or named_raw not in {"0", "1"}
        or len(sig_hex) != 64
    ):
        return None
    actor = _b64url_decode(actor_b64)
    if not actor or not actor.strip():
        return None
    key = _derive_cookie_key(signing_secret)
    msg = (
        f"{SESSION_COOKIE_NAME}:v3:{issued_raw}:{exp_raw}:{jti}:{role_raw}:{named_raw}:{actor_b64}"
    ).encode("ascii")
    expected_hex = hmac.new(key, msg, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig_hex.encode("ascii"), expected_hex.encode("ascii")):
        return None
    issued_us = int(issued_raw)
    exp_ts = int(exp_raw)
    if int(time.time()) > exp_ts:
        return None
    if revoked_store is not None and revoked_store.is_revoked_or_watermarked(jti, issued_us):
        return None
    return (
        issued_us,
        exp_ts,
        jti,
        _OperatorIdentity(
            actor=actor,
            role=cast(WorkbenchOperatorRole, role_raw),
            is_named_operator=(named_raw == "1"),
        ),
    )


def _resolve_request_identity(
    request: Request,
    resolved_token: str | None,
    signing_secret: str | None,
    *,
    allow_unauthenticated: bool = False,
    revoked_store: _DbRevokedSessionStore | None = None,
) -> tuple[_OperatorIdentity | None, bool]:
    """Resolve authenticated identity and whether request used direct header-token auth."""
    if _has_valid_header_token(request, resolved_token):
        return _OperatorIdentity(actor="rpc_admin", role="SDM_ADMIN", is_named_operator=False), True
    if signing_secret:
        cookie_val = request.cookies.get(SESSION_COOKIE_NAME)
        parsed = _verify_and_parse_session_cookie(
            cookie_val,
            signing_secret,
            revoked_store=revoked_store,
        )
        if parsed is not None:
            return parsed[3], False
    if resolved_token is None and signing_secret is None and allow_unauthenticated:
        return _OperatorIdentity(actor="uds_dev", role="SDM_ADMIN", is_named_operator=False), False
    return None, False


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


def _has_csrf_header(request: Request) -> bool:
    return request.headers.get("x-graphlode-request", "").strip() == "1"


def _authorize_rpc_request(
    request: Request,
    resolved_token: str | None,
    signing_secret: str | None,
    *,
    mutating: bool,
    allow_unauthenticated: bool = False,
    revoked_store: _DbRevokedSessionStore | None = None,
) -> tuple[_OperatorIdentity | None, JSONResponse | None]:
    identity, header_authed = _resolve_request_identity(
        request,
        resolved_token,
        signing_secret,
        allow_unauthenticated=allow_unauthenticated,
        revoked_store=revoked_store,
    )
    if identity is None:
        return None, JSONResponse(
            status_code=401,
            content={"detail": "Invalid or missing Workbench authentication"},
        )
    if mutating and not header_authed and not _has_csrf_header(request):
        return None, JSONResponse(
            status_code=403,
            content={"detail": "Missing required X-Graphlode-Request: 1 CSRF header"},
        )
    if mutating and identity.role != "SDM_ADMIN":
        return None, JSONResponse(
            status_code=403,
            content={"detail": "Forbidden: AUDITOR role is read-only; SDM_ADMIN role required"},
        )
    return identity, None


def _html_response(html_body: str, *, status_code: int = 200) -> HTMLResponse:
    return HTMLResponse(
        content=html_body,
        status_code=status_code,
        headers={
            "Content-Security-Policy": WORKBENCH_HTML_CSP,
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Cross-Origin-Opener-Policy": "same-origin",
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
    if isinstance(exc, PermissionError):
        return _json_error(403, str(exc))
    if isinstance(exc, LookupError):
        return _json_error(404, str(exc))
    if isinstance(exc, GraphlodeConstraintError):
        return _json_error(400, str(exc), sqlstate=exc.detail.code)
    if isinstance(exc, psycopg.errors.UniqueViolation):
        return _json_error(409, "Conflicting active version state for domain artifact")
    if isinstance(exc, psycopg.errors.CheckViolation):
        return _json_error(400, "Request violated database check constraint")
    if isinstance(
        exc,
        (ValidationError, ValueError, VllmOriginSecurityError),
    ):
        return _json_error(400, str(exc))
    raise exc


async def _parse_json_body(request: Request) -> Any:
    raw = await request.body()
    if len(raw) > _MAX_JSON_BODY_BYTES:
        raise ValueError("JSON request payload exceeds size ceiling")
    if not raw.strip():
        return {}
    try:
        return json.loads(
            raw.decode("utf-8"),
            parse_constant=lambda tok: (_ for _ in ()).throw(
                ValueError(f"Non-finite JSON constant {tok!r} rejected")
            ),
        )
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
    workbench_operators: list[dict[str, Any]] | None = None,
    workbench_session_secret: str | None = None,
    login_rate_limit_max_attempts: int = 10,
    login_rate_limit_window_seconds: int = 60,
) -> APIRouter:
    """Create composable FastAPI router serving /workbench/* SSR UI and /rpc/v1/workbench/* APIs."""
    resolved_token = (internal_rpc_token or "").strip() or None
    env_session_secret = (
        workbench_session_secret
        if workbench_session_secret is not None
        else read_env_or_file("GRAPHLODE_WORKBENCH_SESSION_SECRET", "")
    ).strip()
    operators_map = _load_workbench_operators(workbench_operators)
    signing_secret: str | None = env_session_secret or resolved_token
    if signing_secret is None and operators_map:
        signing_secret = secrets.token_hex(32)
    disable_token_login = os.environ.get(
        "GRAPHLODE_WORKBENCH_DISABLE_RPC_TOKEN_LOGIN", ""
    ).strip().lower() in {"1", "true", "yes"}
    resolved_trust_proto = (
        trust_forwarded_proto
        if trust_forwarded_proto is not None
        else (
            os.environ.get("GRAPHLODE_TRUST_X_FORWARDED_PROTO", "").strip().lower()
            in {"1", "true", "yes"}
        )
    )
    resolved_ttl = _resolve_session_ttl(session_max_age_seconds)
    revoked_store = _DbRevokedSessionStore(pool)
    rate_limiter = _LoginRateLimiter(
        max_attempts=login_rate_limit_max_attempts,
        window_seconds=login_rate_limit_window_seconds,
    )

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
        vllm_client=vllm_client,
    )

    router = APIRouter(tags=["workbench"])

    def _effective_actor(identity: _OperatorIdentity, supplied_actor: str) -> str:
        if identity.is_named_operator:
            return identity.actor
        return supplied_actor.strip() or identity.actor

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
                "X-Frame-Options": "DENY",
                "Cross-Origin-Opener-Policy": "same-origin",
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
            },
        )

    @router.post("/rpc/v1/workbench/session")
    async def post_session_login(request: Request) -> Response:
        header_authed = _has_valid_header_token(request, resolved_token)
        if not header_authed and not _has_csrf_header(request):
            return _json_error(403, "Missing required X-Graphlode-Request: 1 CSRF header")
        client_ip = request.client.host if request.client else "unknown"
        retry_after = rate_limiter.check_retry_after(client_ip)
        if retry_after is not None:
            return JSONResponse(
                status_code=429,
                content={"detail": "Too many failed Workbench login attempts; retry later"},
                headers={"Retry-After": str(retry_after)},
            )
        try:
            body = await _parse_json_body(request)
            login_req = WorkbenchSessionLoginRequest.model_validate(body)
        except (ValidationError, ValueError) as exc:
            return _json_error(400, str(exc))

        if signing_secret is None and resolved_token is None and not operators_map:
            if not allow_unauthenticated:
                return _json_error(401, "Invalid or missing Workbench authentication")
            resp_obj = WorkbenchSessionResponse(
                authenticated=True,
                auth_required=False,
                actor="uds_dev",
                role="SDM_ADMIN",
            )
            return JSONResponse(status_code=200, content=resp_obj.model_dump(mode="json"))

        authed_identity: _OperatorIdentity | None = None
        if login_req.username is not None and login_req.password is not None:
            cred = operators_map.get(login_req.username.strip())
            if cred is not None and _verify_operator_password(cred, login_req.password):
                authed_identity = _OperatorIdentity(
                    actor=cred.username,
                    role=cred.role,
                    is_named_operator=True,
                )
        elif (
            login_req.token is not None
            and not disable_token_login
            and resolved_token is not None
            and hmac.compare_digest(
                login_req.token.encode("utf-8"),
                resolved_token.encode("utf-8"),
            )
        ):
            authed_identity = _OperatorIdentity(
                actor="sdm_rpc_admin",
                role="SDM_ADMIN",
                is_named_operator=False,
            )

        if authed_identity is None:
            rate_limiter.record_failure(client_ip)
            audit_log(
                _LOGGER,
                "workbench_login_failed",
                client_ip=client_ip,
                username=login_req.username or "<token>",
            )
            return _json_error(401, "Invalid Workbench credentials or internal RPC token")

        rate_limiter.clear(client_ip)
        assert signing_secret is not None
        min_us = await run_in_threadpool(revoked_store.min_valid_issued_us)
        cookie_val, exp_dt = _mint_session_cookie(
            signing_secret,
            actor=authed_identity.actor,
            role=authed_identity.role,
            is_named_operator=authed_identity.is_named_operator,
            ttl_seconds=resolved_ttl,
            min_valid_issued_us=min_us,
        )
        audit_log(
            _LOGGER,
            "workbench_login_success",
            actor=authed_identity.actor,
            role=authed_identity.role,
            client_ip=client_ip,
        )
        resp_obj = WorkbenchSessionResponse(
            authenticated=True,
            auth_required=True,
            actor=authed_identity.actor,
            role=authed_identity.role,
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
        if signing_secret is not None:
            presented = request.cookies.get(SESSION_COOKIE_NAME)
            parsed_cookie = _verify_and_parse_session_cookie(
                presented,
                signing_secret,
                revoked_store=None,
            )
            if parsed_cookie is not None:
                c_issued_us, c_exp_ts, c_jti, c_ident = parsed_cookie
                try:
                    await run_in_threadpool(
                        lambda: revoked_store.revoke(
                            c_jti,
                            issued_us=c_issued_us,
                            exp_ts=c_exp_ts,
                        )
                    )
                    audit_log(_LOGGER, "workbench_logout", actor=c_ident.actor, role=c_ident.role)
                except psycopg.Error:
                    _LOGGER.exception("Failed persisting revoked session jti during logout")
                    return _json_error(503, "Session revocation store temporarily unavailable")
        resp_obj = WorkbenchSessionResponse(
            authenticated=False,
            auth_required=(signing_secret is not None) or (not allow_unauthenticated),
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
        work: Callable[[_OperatorIdentity], Awaitable[BaseModel | Response]],
    ) -> Response:
        identity, denied = await run_in_threadpool(
            lambda: _authorize_rpc_request(
                request,
                resolved_token,
                signing_secret,
                mutating=mutating,
                allow_unauthenticated=allow_unauthenticated,
                revoked_store=revoked_store,
            )
        )
        if denied is not None or identity is None:
            return denied or _json_error(401, "Invalid or missing Workbench authentication")
        try:
            result = await work(identity)
            if isinstance(result, Response):
                return result
            return JSONResponse(status_code=200, content=result.model_dump(mode="json"))
        except Exception as exc:
            return _map_service_exception(exc)

    async def _exec_ssr(
        request: Request,
        render_fn: Callable[[bool, _OperatorIdentity], str],
    ) -> Response:
        identity, _ = await run_in_threadpool(
            lambda: _resolve_request_identity(
                request,
                resolved_token,
                signing_secret,
                allow_unauthenticated=allow_unauthenticated,
                revoked_store=revoked_store,
            )
        )
        if identity is None:
            return _html_response(render_login_page(next_path=request.url.path))
        try:
            html_body = await run_in_threadpool(
                render_fn,
                (signing_secret is not None) or (not allow_unauthenticated),
                identity,
            )
            return _html_response(html_body)
        except Exception as exc:
            return _map_service_exception(exc)

    @router.get("/rpc/v1/workbench/tenants")
    async def get_tenants(request: Request) -> Response:
        return await _exec_rpc(
            request,
            mutating=False,
            work=lambda _id: run_in_threadpool(wb_service.list_tenants),
        )

    @router.get("/rpc/v1/workbench/tenants/{tenant_id}/scorecard")
    async def get_tenant_scorecard(tenant_id: str, request: Request) -> Response:
        async def _work(_id: _OperatorIdentity) -> BaseModel:
            query = _build_scorecard_query(tenant_id, request)
            return await run_in_threadpool(scorecard_service.compute_scorecard, query)

        return await _exec_rpc(request, mutating=False, work=_work)

    @router.get("/rpc/v1/workbench/tenants/{tenant_id}/qbr_pack.json")
    async def get_qbr_pack_json(tenant_id: str, request: Request) -> Response:
        async def _work(_id: _OperatorIdentity) -> BaseModel:
            query = _build_scorecard_query(tenant_id, request)
            return await run_in_threadpool(scorecard_service.build_qbr_json_pack, query)

        return await _exec_rpc(request, mutating=False, work=_work)

    @router.get("/rpc/v1/workbench/tenants/{tenant_id}/qbr_pack.html")
    async def get_qbr_pack_html(tenant_id: str, request: Request) -> Response:
        async def _work(_id: _OperatorIdentity) -> Response:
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
                    "Cross-Origin-Opener-Policy": "same-origin",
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
            work=lambda _id: run_in_threadpool(wb_service.get_onboarding_state, tenant_id),
        )

    @router.post("/rpc/v1/workbench/tenants/{tenant_id}/riders")
    async def post_contract_rider(tenant_id: str, request: Request) -> Response:
        async def _work(_id: _OperatorIdentity) -> BaseModel:
            req = ContractRiderUploadRequest.model_validate(await _parse_json_body(request))
            return await run_in_threadpool(wb_service.upload_contract_rider, tenant_id, req)

        return await _exec_rpc(request, mutating=True, work=_work)

    @router.post("/rpc/v1/workbench/tenants/{tenant_id}/diagnostics/dismiss")
    async def post_dismiss_diagnostics(tenant_id: str, request: Request) -> Response:
        async def _work(_id: _OperatorIdentity) -> BaseModel:
            req = DiagnosticDismissRequest.model_validate(await _parse_json_body(request))
            return await run_in_threadpool(wb_service.dismiss_diagnostics, tenant_id, req)

        return await _exec_rpc(request, mutating=True, work=_work)

    @router.put("/rpc/v1/workbench/tenants/{tenant_id}/studio_mapping")
    async def put_studio_mapping(tenant_id: str, request: Request) -> Response:
        async def _work(_id: _OperatorIdentity) -> BaseModel:
            spec = StudioMappingSpec.model_validate(await _parse_json_body(request))
            return await run_in_threadpool(wb_service.upsert_studio_mapping, tenant_id, spec)

        return await _exec_rpc(request, mutating=True, work=_work)

    @router.post("/rpc/v1/workbench/tenants/{tenant_id}/runbooks")
    async def post_runbooks(tenant_id: str, request: Request) -> Response:
        async def _work(_id: _OperatorIdentity) -> BaseModel:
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
        async def _work(identity: _OperatorIdentity) -> BaseModel:
            agr_uuid = _parse_uuid_param(agreement_id, "agreement_id")
            req = AgreementSignOffRequest.model_validate(await _parse_json_body(request))
            req = req.model_copy(update={"actor": _effective_actor(identity, req.actor)})
            res = await run_in_threadpool(
                wb_service.sign_off_agreement,
                tenant_id,
                agr_uuid,
                req,
            )
            audit_log(
                _LOGGER,
                "agreement_sign_off",
                tenant_id=tenant_id,
                agreement_id=str(agr_uuid),
                actor=req.actor,
            )
            return res

        return await _exec_rpc(request, mutating=True, work=_work)

    @router.put("/rpc/v1/workbench/tenants/{tenant_id}/agreements/{agreement_id}/terms")
    async def put_agreement_terms(
        tenant_id: str,
        agreement_id: str,
        request: Request,
    ) -> Response:
        async def _work(identity: _OperatorIdentity) -> BaseModel:
            agr_uuid = _parse_uuid_param(agreement_id, "agreement_id")
            req = AgreementTermsUpdateRequest.model_validate(await _parse_json_body(request))
            res = await run_in_threadpool(
                wb_service.update_agreement_terms,
                tenant_id,
                agr_uuid,
                req,
            )
            audit_log(
                _LOGGER,
                "agreement_terms_updated",
                tenant_id=tenant_id,
                agreement_id=str(agr_uuid),
                actor=identity.actor,
                sign_off_demoted=res.sign_off_demoted,
            )
            return res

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
        async def _work(_id: _OperatorIdentity) -> BaseModel:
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
        async def _work(_id: _OperatorIdentity) -> BaseModel:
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
        async def _work(identity: _OperatorIdentity) -> BaseModel:
            pred_uuid = _parse_uuid_param(predicate_id, "predicate_id")
            body = await _parse_json_body(request)
            if (
                isinstance(body, dict)
                and body.get("tenant_id") is not None
                and str(body["tenant_id"]).strip() != tenant_id
            ):
                raise ValueError("Body tenant_id does not match path tenant_id")
            req = SopPredicateApproveRequest.model_validate(body)
            req = req.model_copy(update={"actor": _effective_actor(identity, req.actor)})
            res = await run_in_threadpool(
                wb_service.approve_sop_predicate,
                tenant_id,
                pred_uuid,
                req,
            )
            audit_log(
                _LOGGER,
                "sop_predicate_approved",
                tenant_id=tenant_id,
                predicate_id=str(pred_uuid),
                actor=req.actor,
            )
            return res

        return await _exec_rpc(request, mutating=True, work=_work)

    @router.post("/rpc/v1/workbench/tenants/{tenant_id}/sop_predicates/{predicate_id}/revoke")
    async def post_workbench_revoke_sop_predicate(
        tenant_id: str,
        predicate_id: str,
        request: Request,
    ) -> Response:
        async def _work(identity: _OperatorIdentity) -> BaseModel:
            pred_uuid = _parse_uuid_param(predicate_id, "predicate_id")
            body = await _parse_json_body(request)
            if (
                isinstance(body, dict)
                and body.get("tenant_id") is not None
                and str(body["tenant_id"]).strip() != tenant_id
            ):
                raise ValueError("Body tenant_id does not match path tenant_id")
            req = SopPredicateRevokeRequest.model_validate(body)
            req = req.model_copy(update={"actor": _effective_actor(identity, req.actor)})
            res = await run_in_threadpool(
                wb_service.revoke_sop_predicate,
                tenant_id,
                pred_uuid,
                req,
            )
            audit_log(
                _LOGGER,
                "sop_predicate_revoked",
                tenant_id=tenant_id,
                predicate_id=str(pred_uuid),
                actor=req.actor,
            )
            return res

        return await _exec_rpc(request, mutating=True, work=_work)

    @router.get("/rpc/v1/onboarding/sop_predicates")
    async def get_onboarding_sop_predicates(request: Request) -> Response:
        async def _work(_id: _OperatorIdentity) -> BaseModel:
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
        async def _work(_id: _OperatorIdentity) -> BaseModel:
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
        async def _work(identity: _OperatorIdentity) -> BaseModel:
            pred_uuid = _parse_uuid_param(predicate_id, "predicate_id")
            body = await _parse_json_body(request)
            tid = _resolve_onboarding_tenant_id(request, body)
            req = SopPredicateApproveRequest.model_validate(body)
            req = req.model_copy(update={"actor": _effective_actor(identity, req.actor)})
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
        async def _work(identity: _OperatorIdentity) -> BaseModel:
            pred_uuid = _parse_uuid_param(predicate_id, "predicate_id")
            body = await _parse_json_body(request)
            tid = _resolve_onboarding_tenant_id(request, body)
            req = SopPredicateRevokeRequest.model_validate(body)
            req = req.model_copy(update={"actor": _effective_actor(identity, req.actor)})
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
        async def _work(_id: _OperatorIdentity) -> BaseModel:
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
        async def _work(_id: _OperatorIdentity) -> BaseModel:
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
        async def _work(identity: _OperatorIdentity) -> BaseModel:
            req = BatchTriageResolveRequest.model_validate(await _parse_json_body(request))
            req = req.model_copy(update={"actor": _effective_actor(identity, req.actor)})
            res = await run_in_threadpool(wb_service.batch_resolve_triage, tenant_id, req)
            audit_log(
                _LOGGER,
                "triage_batch_resolved",
                tenant_id=tenant_id,
                actor=req.actor,
                action=req.action,
                succeeded=res.succeeded_count,
                failed=res.failed_count,
            )
            return res

        return await _exec_rpc(request, mutating=True, work=_work)

    @router.post("/rpc/v1/workbench/tenants/{tenant_id}/discovery/mine")
    async def post_discovery_mine(tenant_id: str, request: Request) -> Response:
        async def _work(_id: _OperatorIdentity) -> BaseModel:
            req = ProcessDiscoveryRequest.model_validate(await _parse_json_body(request))
            return await run_in_threadpool(discovery_miner.mine_proposals, tenant_id, req)

        return await _exec_rpc(request, mutating=True, work=_work)

    @router.post("/rpc/v1/workbench/tenants/{tenant_id}/rules/{rule_slug}/undo")
    async def post_undo_rule(tenant_id: str, rule_slug: str, request: Request) -> Response:
        async def _work(identity: _OperatorIdentity) -> BaseModel:
            req = WorkbenchUndoRequest.model_validate(await _parse_json_body(request))
            req = req.model_copy(update={"actor": _effective_actor(identity, req.actor)})
            res = await run_in_threadpool(
                wb_service.undo_promoted_rule,
                tenant_id,
                rule_slug,
                req,
            )
            audit_log(
                _LOGGER,
                "rule_undone",
                tenant_id=tenant_id,
                rule_slug=rule_slug,
                actor=req.actor,
            )
            return res

        return await _exec_rpc(request, mutating=True, work=_work)

    @router.post("/rpc/v1/workbench/tenants/{tenant_id}/outbox/drain")
    async def post_drain_outbox(tenant_id: str, request: Request) -> Response:
        async def _work(_id: _OperatorIdentity) -> BaseModel:
            limit_val = _parse_int_query(request, "limit", default=25, minimum=1, maximum=100)
            return await run_in_threadpool(
                lambda: wb_service.drain_outbox(tenant_id, limit=limit_val)
            )

        return await _exec_rpc(request, mutating=True, work=_work)

    # ------------------------------------------------------------------
    # Screen D: v2.0.0 Sovereign Company Brain Validation RPCs & Export
    # ------------------------------------------------------------------

    @router.get("/rpc/v1/workbench/tenants/{tenant_id}/brain")
    async def get_tenant_brain_state(tenant_id: str, request: Request) -> Response:
        return await _exec_rpc(
            request,
            mutating=False,
            work=lambda _id: run_in_threadpool(wb_service.get_brain_workbench_state, tenant_id),
        )

    @router.post("/rpc/v1/workbench/tenants/{tenant_id}/brain/mine_and_backtest")
    async def post_brain_mine_and_backtest(tenant_id: str, request: Request) -> Response:
        async def _work(identity: _OperatorIdentity) -> BaseModel:
            body = await _parse_json_body(request)
            req = BrainMineBacktestRequest.model_validate(body)
            res = await run_in_threadpool(
                lambda: wb_service.mine_and_backtest_brain(
                    tenant_id,
                    actor=identity.actor,
                    run_backtest=req.run_backtest,
                )
            )
            audit_log(
                _LOGGER,
                "brain_mine_and_backtest",
                tenant_id=tenant_id,
                actor=identity.actor,
                rules_upserted=res.rules_upserted,
                processes_upserted=res.processes_upserted,
            )
            return res

        return await _exec_rpc(request, mutating=True, work=_work)

    @router.post("/rpc/v1/workbench/tenants/{tenant_id}/brain/rules/{rule_id}/decision")
    async def post_brain_rule_decision(
        tenant_id: str,
        rule_id: str,
        request: Request,
    ) -> Response:
        async def _work(identity: _OperatorIdentity) -> BaseModel:
            body = await _parse_json_body(request)
            req = RuleDecisionRequest.model_validate(body)
            res = await run_in_threadpool(
                lambda: wb_service.decide_brain_rule(
                    tenant_id,
                    rule_id,
                    req,
                    actor=identity.actor,
                )
            )
            audit_log(
                _LOGGER,
                "brain_rule_decision",
                tenant_id=tenant_id,
                rule_id=rule_id,
                actor=identity.actor,
                decision=res.rule.status,
            )
            return res

        return await _exec_rpc(request, mutating=True, work=_work)

    @router.post("/rpc/v1/workbench/tenants/{tenant_id}/brain/processes/{process_id}/decision")
    async def post_brain_process_decision(
        tenant_id: str,
        process_id: str,
        request: Request,
    ) -> Response:
        async def _work(identity: _OperatorIdentity) -> BaseModel:
            body = await _parse_json_body(request)
            req = ProcessDecisionRequest.model_validate(body)
            res = await run_in_threadpool(
                lambda: wb_service.decide_brain_process(
                    tenant_id,
                    process_id,
                    req,
                    actor=identity.actor,
                )
            )
            audit_log(
                _LOGGER,
                "brain_process_decision",
                tenant_id=tenant_id,
                process_id=process_id,
                actor=identity.actor,
                decision=res.process.status,
            )
            return res

        return await _exec_rpc(request, mutating=True, work=_work)

    @router.post("/rpc/v1/workbench/tenants/{tenant_id}/brain/docs/classification")
    async def post_brain_doc_classification_body(
        tenant_id: str,
        request: Request,
    ) -> Response:
        """Fixed-path doc classification endpoint (immune to browser URL `..` normalization)."""

        async def _work(identity: _OperatorIdentity) -> BaseModel:
            body = await _parse_json_body(request)
            req = DocClassificationRequest.model_validate(body)
            if not req.evidence_id:
                raise ValueError("evidence_id is required in request body")
            ev_id = req.evidence_id
            res = await run_in_threadpool(
                lambda: wb_service.classify_brain_doc(
                    tenant_id,
                    ev_id,
                    req,
                    actor=identity.actor,
                )
            )
            audit_log(
                _LOGGER,
                "brain_doc_classification",
                tenant_id=tenant_id,
                evidence_id=ev_id,
                actor=identity.actor,
                is_internal_only=res.is_internal_only,
            )
            return res

        return await _exec_rpc(request, mutating=True, work=_work)

    @router.post("/rpc/v1/workbench/tenants/{tenant_id}/brain/skills/upsert")
    async def post_brain_skill_upsert(
        tenant_id: str,
        request: Request,
    ) -> Response:
        async def _work(identity: _OperatorIdentity) -> BaseModel:
            body = await _parse_json_body(request)
            if not isinstance(body, dict):
                raise ValueError("Request body must be a JSON object")
            req = SkillUpsertRequest.model_validate(body)
            res = await run_in_threadpool(
                lambda: wb_service.upsert_brain_skill(
                    tenant_id,
                    req,
                    actor=identity.actor,
                )
            )
            audit_log(
                _LOGGER,
                "brain_skill_upsert",
                tenant_id=tenant_id,
                skill_id=res.skill.skill_id,
                version=res.skill.version,
                actor=identity.actor,
            )
            return res

        return await _exec_rpc(request, mutating=True, work=_work)

    @router.post("/rpc/v1/workbench/tenants/{tenant_id}/brain/skills/{skill_id}/decision")
    async def post_brain_skill_decision(
        tenant_id: str,
        skill_id: str,
        request: Request,
    ) -> Response:
        async def _work(identity: _OperatorIdentity) -> BaseModel:
            body = await _parse_json_body(request)
            if not isinstance(body, dict):
                raise ValueError("Request body must be a JSON object")
            req = SkillDecisionRequest.model_validate(body)
            res = await run_in_threadpool(
                lambda: wb_service.decide_brain_skill(
                    tenant_id,
                    skill_id,
                    req,
                    actor=identity.actor,
                )
            )
            audit_log(
                _LOGGER,
                "brain_skill_decision",
                tenant_id=tenant_id,
                skill_id=skill_id,
                version=res.skill.version,
                actor=identity.actor,
                decision=res.skill.status,
                autonomy_tier=res.skill.autonomy_tier,
                lora_adapter_id=res.skill.lora_adapter_id,
            )
            return res

        return await _exec_rpc(request, mutating=True, work=_work)

    @router.post("/rpc/v1/workbench/tenants/{tenant_id}/brain/corrections")
    async def post_brain_human_correction(
        tenant_id: str,
        request: Request,
    ) -> Response:
        async def _work(identity: _OperatorIdentity) -> BaseModel:
            body = await _parse_json_body(request)
            if not isinstance(body, dict):
                raise ValueError("Request body must be a JSON object")
            req = BrainHumanCorrectionRequest.model_validate(body)
            res = await run_in_threadpool(
                lambda: wb_service.record_brain_human_correction(
                    tenant_id,
                    req,
                    actor=identity.actor,
                )
            )
            audit_log(
                _LOGGER,
                "brain_human_correction",
                tenant_id=tenant_id,
                episode_id=res.episode_id,
                actor=identity.actor,
                was_false_hold=res.was_false_hold,
            )
            return res

        return await _exec_rpc(request, mutating=True, work=_work)

    @router.get("/workbench/tenants/{tenant_id}/brain/skill.md")
    async def get_brain_skill_markdown(tenant_id: str, request: Request) -> Response:
        async def _work(_id: _OperatorIdentity) -> Response:
            clean_tid, md_text = await run_in_threadpool(
                wb_service.export_brain_skill_markdown,
                tenant_id,
            )
            return Response(
                content=md_text,
                status_code=200,
                media_type="text/markdown; charset=utf-8",
                headers={
                    "Content-Security-Policy": "default-src 'none'; sandbox",
                    "Content-Disposition": f'attachment; filename="company_brain_{clean_tid}.md"',
                    "X-Content-Type-Options": "nosniff",
                    "X-Frame-Options": "DENY",
                    "Cross-Origin-Opener-Policy": "same-origin",
                    "Referrer-Policy": "no-referrer",
                    "Cache-Control": "no-store",
                },
            )

        return await _exec_rpc(request, mutating=False, work=_work)

    @router.get("/workbench/tenants/{tenant_id}/brain/diagnostic_report.html")
    async def get_brain_diagnostic_html(tenant_id: str, request: Request) -> Response:
        async def _work(_id: _OperatorIdentity) -> Response:
            state = await run_in_threadpool(wb_service.get_brain_workbench_state, tenant_id)
            html_doc = render_brain_diagnostic_html(state)
            return HTMLResponse(
                content=html_doc,
                status_code=200,
                headers={
                    "Content-Security-Policy": QBR_EXPORT_HTML_CSP,
                    "Content-Disposition": (
                        f'attachment; filename="company_brain_diagnostic_{state.tenant_id}.html"'
                    ),
                    "X-Content-Type-Options": "nosniff",
                    "X-Frame-Options": "DENY",
                    "Cross-Origin-Opener-Policy": "same-origin",
                    "Referrer-Policy": "no-referrer",
                    "Cache-Control": "no-store",
                },
            )

        return await _exec_rpc(request, mutating=False, work=_work)

    @router.get("/workbench/tenants/{tenant_id}/brain/diagnostic_report.md")
    async def get_brain_diagnostic_markdown(tenant_id: str, request: Request) -> Response:
        async def _work(_id: _OperatorIdentity) -> Response:
            state = await run_in_threadpool(wb_service.get_brain_workbench_state, tenant_id)
            md_doc = render_brain_diagnostic_markdown(state)
            return Response(
                content=md_doc,
                status_code=200,
                media_type="text/markdown; charset=utf-8",
                headers={
                    "Content-Security-Policy": "default-src 'none'; sandbox",
                    "Content-Disposition": (
                        f'attachment; filename="company_brain_diagnostic_{state.tenant_id}.md"'
                    ),
                    "X-Content-Type-Options": "nosniff",
                    "X-Frame-Options": "DENY",
                    "Cross-Origin-Opener-Policy": "same-origin",
                    "Referrer-Policy": "no-referrer",
                    "Cache-Control": "no-store",
                },
            )

        return await _exec_rpc(request, mutating=False, work=_work)

    # ------------------------------------------------------------------
    # Browser Server-Side Rendered (SSR) HTML Views (/workbench/*)
    # ------------------------------------------------------------------

    @router.get("/workbench")
    async def view_directory(request: Request) -> Response:
        return await _exec_ssr(
            request,
            lambda auth_req, ident: render_directory_page(
                wb_service.list_tenants(),
                auth_required=auth_req,
                operator_actor=ident.actor if ident.is_named_operator else None,
                operator_role=ident.role,
            ),
        )

    @router.get("/workbench/tenants/{tenant_id}/scorecard")
    async def view_scorecard(tenant_id: str, request: Request) -> Response:
        return await _exec_ssr(
            request,
            lambda auth_req, ident: render_scorecard_page(
                scorecard_service.compute_scorecard(_build_scorecard_query(tenant_id, request)),
                auth_required=auth_req,
                operator_actor=ident.actor if ident.is_named_operator else None,
                operator_role=ident.role,
            ),
        )

    @router.get("/workbench/tenants/{tenant_id}/onboarding")
    async def view_onboarding(tenant_id: str, request: Request) -> Response:
        return await _exec_ssr(
            request,
            lambda auth_req, ident: render_onboarding_page(
                wb_service.get_onboarding_state(tenant_id),
                auth_required=auth_req,
                operator_actor=ident.actor if ident.is_named_operator else None,
                operator_role=ident.role,
            ),
        )

    @router.get("/workbench/tenants/{tenant_id}/triage")
    async def view_triage(tenant_id: str, request: Request) -> Response:
        return await _exec_ssr(
            request,
            lambda auth_req, ident: render_triage_page(
                wb_service.get_triage_workbench_state(tenant_id),
                auth_required=auth_req,
                operator_actor=ident.actor if ident.is_named_operator else None,
                operator_role=ident.role,
            ),
        )

    @router.get("/workbench/tenants/{tenant_id}/brain")
    async def view_brain(tenant_id: str, request: Request) -> Response:
        return await _exec_ssr(
            request,
            lambda auth_req, ident: render_brain_page(
                wb_service.get_brain_workbench_state(tenant_id),
                auth_required=auth_req,
                operator_actor=ident.actor if ident.is_named_operator else None,
                operator_role=ident.role,
            ),
        )

    return router
